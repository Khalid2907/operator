"""Reproducible Rivo transformation benchmark (deterministic offline + optional live Ollama check).

Measures real execution latency, schema compression, SQLite/trace overhead, memory retrieval,
closed-loop computer-use engine timing, mocked Gmail approval/send flow, voice chunk merge,
and process RSS memory on the current host. Every section is explicitly labeled
``deterministic_offline`` or ``live_ollama``.

Usage:
    .venv/bin/python scripts/benchmark_transformation.py --out docs/benchmarks/transformation_benchmark.json
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import resource
import statistics
import sys
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agent.memory import MemoryManager  # noqa: E402
from app.agent.task_runtime import TaskGraph, TaskStepNode  # noqa: E402
from app.agent.trace import TraceRecorder  # noqa: E402
from app.computer.engine import ComputerUseEngine, EngineConfig  # noqa: E402
from app.computer.handoff import HandoffController  # noqa: E402
from app.computer.navigation_mode import NavigationController  # noqa: E402
from app.integrations import (  # noqa: E402
    GMAIL_SCOPES,
    GmailService,
    GoogleOAuthClient,
    GoogleOAuthConfig,
    IntegrationCredentialStore,
)
from app.integrations.http import HttpTransport  # noqa: E402
from app.main import build_runtime  # noqa: E402
from app.memory.models import MemoryRecord  # noqa: E402
from app.security.permissions import PermissionChecker  # noqa: E402
from app.storage.database import TaskStore  # noqa: E402
from app.voice.coordinator import VoiceSessionCoordinator  # noqa: E402
from tests.test_integrations import FakeGoogleServer  # noqa: E402


def _rss_mb() -> float:
    # macOS ru_maxrss is in bytes; Linux is in KiB.
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
    return round(raw / divisor, 2)


def _median_ms(samples: list[float]) -> float:
    return round(statistics.median(samples) * 1000.0, 3)


def bench_runtime_and_routing(tmp_dir: Path) -> dict[str, Any]:
    t0 = time.perf_counter()
    rt = build_runtime(
        workspace=tmp_dir / "ws",
        db_path=tmp_dir / "bench.db",
        permissions=PermissionChecker(mode="balanced"),
    )
    cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    t1 = time.perf_counter()
    rt2 = build_runtime(
        workspace=tmp_dir / "ws2",
        db_path=tmp_dir / "bench2.db",
        permissions=PermissionChecker(mode="balanced"),
    )
    warm_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    reg = rt["registry"]
    router = rt["tool_router"]
    all_tools = reg.to_ollama_tools()
    full_bytes = len(json.dumps(all_tools))
    prompts = [
        "Organize my Downloads folder by file type",
        "Find the latest client email about the branding project and draft a reply",
        "Open Safari and search for design studios",
        "Check my upcoming calendar meetings",
    ]
    route_times: list[float] = []
    routed_sizes: list[int] = []
    routed_counts: list[int] = []
    for p in prompts:
        s0 = time.perf_counter()
        names = router.route(p)
        route_times.append(time.perf_counter() - s0)
        routed_counts.append(len(names))
        routed_sizes.append(len(json.dumps(reg.to_ollama_tools(names))))

    avg_routed_bytes = sum(routed_sizes) / len(routed_sizes)
    reduction_pct = round((1.0 - (avg_routed_bytes / max(1, full_bytes))) * 100.0, 1)

    for r in (rt, rt2):
        r["browser"].close()
        r["fs_index"].close()
        r["personal_voice"].close()
        r["store"].close()
        r["memory"].close()
        r["kb"].close()

    return {
        "mode": "deterministic_offline",
        "build_runtime_cold_ms": cold_ms,
        "build_runtime_warm_ms": warm_ms,
        "total_registered_tools": len(all_tools),
        "full_schema_bytes": full_bytes,
        "avg_routed_tools": round(sum(routed_counts) / len(routed_counts), 1),
        "avg_routed_schema_bytes": int(avg_routed_bytes),
        "schema_reduction_pct": reduction_pct,
        "median_route_ms": _median_ms(route_times),
    }


def bench_task_runtime_and_sqlite(tmp_dir: Path) -> dict[str, Any]:
    store = TaskStore(tmp_dir / "task_bench.db")
    samples: list[float] = []
    for i in range(15):
        t0 = time.perf_counter()
        tid = store.start_task(f"Benchmark task {i}", "qwen3.5:4b")
        graph = TaskGraph(
            goal=f"Benchmark task {i}",
            steps=[
                TaskStepNode(step_id="s1", step_number=1, objective="Search", tool="email"),
                TaskStepNode(step_id="s2", step_number=2, objective="Inspect", tool="filesystem", dependencies=["s1"]),
                TaskStepNode(step_id="s3", step_number=3, objective="Draft", tool="email", dependencies=["s2"]),
            ],
        )
        trace = TraceRecorder(f"Benchmark task {i}")
        for sid in ("s1", "s2", "s3"):
            graph.record_step_outcome(sid, ok=True, verified=True, evidence="ok")
            trace.record({"type": "tool_result", "tool": sid, "ok": True})
        store.upsert_task_steps(tid, graph.to_dict()["steps"])
        trace.finish(status="completed", answer="done", metrics={"steps": 3})
        store.save_task_trace(tid, trace.to_dict())
        store.finish_task(task_id=tid, status="completed", final_answer="done", total_steps=3, duration_ms=10)
        samples.append(time.perf_counter() - t0)
    summary = store.get_metrics_summary()
    store.close()
    return {
        "mode": "deterministic_offline",
        "iterations": len(samples),
        "median_full_task_persist_ms": _median_ms(samples),
        "metrics_summary_task_count": summary["task_count"],
    }


def bench_memory_retrieval(tmp_dir: Path) -> dict[str, Any]:
    mem = MemoryManager(db_path=tmp_dir / "mem_bench.db", memory_dir=tmp_dir / "pm")
    now = datetime.now(timezone.utc).isoformat()
    for i in range(40):
        mem.personal.upsert(
            MemoryRecord(
                memory_id=f"bench_rec_{i}",
                memory_scope="project" if i % 2 == 0 else "personal",
                category="projects" if i % 2 == 0 else "preferences",
                classification="PROJECT" if i % 2 == 0 else "PREFERENCE",
                title=f"Nova Branding Deliverable #{i}",
                content=f"Client branding milestone {i}: logo concepts, palette tokens, typography specs.",
                source="benchmark",
                source_reference=f"bench:{i}",
                verification_state="USER_CONFIRMED",
                created_at=now,
                status="active",
                tags=["branding", "nova", f"item{i}"],
                project_name="Nova Branding" if i % 2 == 0 else None,
            )
        )
    samples: list[float] = []
    hits_count = 0
    for _ in range(25):
        t0 = time.perf_counter()
        hits = mem.retrieve_relevant("Nova branding client logo concepts update", top_k=6)
        samples.append(time.perf_counter() - t0)
        hits_count = len(hits)
    mem.close()
    return {
        "mode": "deterministic_offline",
        "corpus_records": 40,
        "hits_returned": hits_count,
        "median_retrieval_ms": _median_ms(samples),
    }


def bench_gmail_mock_flow(tmp_dir: Path) -> dict[str, Any]:
    server = FakeGoogleServer()
    store = IntegrationCredentialStore.for_vault(tmp_dir, "google")
    oauth = GoogleOAuthClient(
        GoogleOAuthConfig(client_id="bench-cid"),
        store,
        transport=HttpTransport(server),
    )
    store.save(
        {
            "access_token": "ya29.bench_token_12345678",
            "refresh_token": "1//bench_refresh_12345678",
            "scopes": list(GMAIL_SCOPES),
            "account_email": server.account_email,
        }
    )
    gmail = GmailService(oauth)
    samples: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        found = gmail.search_threads(query="branding")
        tid = found["threads"][0]["thread_id"]
        gmail.read_thread(tid)
        draft = gmail.create_reply_draft(thread_id=tid, body="Initial progress summary.")
        gmail.update_draft(draft_id=draft["draft_id"], body="Revised concise progress summary.")
        gmail.build_send_preview(draft["draft_id"])
        sent = gmail.send_draft(draft["draft_id"])
        assert sent["verified"] is True
        samples.append(time.perf_counter() - t0)
    return {
        "mode": "deterministic_offline_mock_http",
        "iterations": len(samples),
        "median_full_email_lifecycle_ms": _median_ms(samples),
    }


def bench_computer_engine_and_voice() -> dict[str, Any]:
    class _FakePerception:
        def __init__(self) -> None:
            self._tick = 0

        def get_active_window(self) -> dict[str, Any]:
            return {"app": {"name": "Safari"}, "window_title": f"Tab {self._tick}"}

        def inspect_accessibility_tree(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "app": "Safari",
                "elements": [
                    {
                        "role": "AXTextField",
                        "title": f"Search-{self._tick}",
                        "frame": {"x": 300, "y": 65, "width": 200, "height": 30},
                    }
                ],
            }

        def capture_screen(self, filename: str = "") -> dict[str, Any]:
            return {"saved_path": f"shot_{self._tick}.png", "sha256": f"hash_{self._tick}"}

        def ground_target(self, target: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "found": True,
                "method": "accessibility",
                "element_id": "ax_1",
                "center": {"x": 400.0, "y": 80.0},
                "frame": {"x": 300.0, "y": 65.0, "width": 200.0, "height": 30.0},
            }

    perception = _FakePerception()

    class _FakeDesktop:
        def click_coordinates(self, x: float, y: float, **kwargs: Any) -> dict[str, Any]:
            perception._tick += 1
            return {"clicked": True, "x": x, "y": y}

        def click_element(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            perception._tick += 1
            return {"clicked": True, "verified": True}

    engine = ComputerUseEngine(
        perception=perception,  # type: ignore[arg-type]
        desktop=_FakeDesktop(),  # type: ignore[arg-type]
        handoff=HandoffController(),
        navigation=NavigationController("background"),
        config=EngineConfig(settle_ms=0, verify_timeout_ms=50, poll_interval_ms=5, visual_verify=False),
    )
    cu_samples: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        res = engine.click_target("Search")
        assert res["verified"] is True
        cu_samples.append(time.perf_counter() - t0)

    coord = VoiceSessionCoordinator(run_goal=lambda g: "ok")
    v_samples: list[float] = []
    for _ in range(25):
        t0 = time.perf_counter()
        g = coord.begin_listening()
        coord.feed_chunk("Hey Rivo, inspect the nova branding folder and check the logo files", generation=g)
        coord.feed_chunk("check the logo files then draft an update email", generation=g)
        coord.finalize_utterance("", generation=g)
        v_samples.append(time.perf_counter() - t0)

    return {
        "mode": "deterministic_offline_mock_backend",
        "median_computer_use_cycle_ms": _median_ms(cu_samples),
        "median_voice_merge_and_dispatch_ms": _median_ms(v_samples),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Rivo transformation benchmarks")
    parser.add_argument("--out", type=str, default="docs/benchmarks/transformation_benchmark.json")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="rivo_bench_") as td:
        tmp_dir = Path(td)
        results: dict[str, Any] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "host": {
                "platform": platform.platform(),
                "machine": platform.machine(),
                "python": platform.python_version(),
            },
            "runtime_and_routing": bench_runtime_and_routing(tmp_dir),
            "task_runtime_sqlite": bench_task_runtime_and_sqlite(tmp_dir),
            "memory_retrieval": bench_memory_retrieval(tmp_dir),
            "gmail_mock_lifecycle": bench_gmail_mock_flow(tmp_dir),
            "computer_engine_and_voice": bench_computer_engine_and_voice(),
            "process_peak_rss_mb": _rss_mb(),
        }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
