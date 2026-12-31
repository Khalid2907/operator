"""Live end-to-end agent evaluation against the REAL local Ollama model.

Runs natural-language scenarios through the full Rivo runtime inside a throwaway
workspace, then checks the ACTUAL resulting filesystem state (not the model's claims).

Usage:
    .venv/bin/python scripts/agent_eval.py [--model qwen3.5:4b] [--only organize,mkdir] [--out docs/eval_results.json]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.main import build_runtime  # noqa: E402
from app.security.permissions import PermissionChecker  # noqa: E402
from tests.fixtures.fs_fixture import (  # noqa: E402
    ROOT_LOOSE_FILES,
    build_fixture,
    content_inventory,
)


@dataclass
class Scenario:
    name: str
    prompt: str
    setup: Callable[[Path], None]
    check: Callable[[Path, str], tuple[bool, str]]


@dataclass
class Result:
    name: str
    passed: bool
    detail: str
    duration_s: float
    steps: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    approvals: int = 0
    prompt_tokens: int = 0
    eval_tokens: int = 0
    answer: str = ""
    tools: list[str] = field(default_factory=list)


def _setup_fixture(ws: Path) -> None:
    build_fixture(ws / "downloads_fixture")


def _check_organize(ws: Path, answer: str) -> tuple[bool, str]:
    folder = ws / "downloads_fixture"
    before = content_inventory(_reference_fixture())
    after = content_inventory(folder)
    if before != after:
        return False, "content inventory changed (files lost/duplicated/overwritten)"
    loose = [p.name for p in folder.iterdir() if p.is_file() and p.name in ROOT_LOOSE_FILES]
    if loose:
        return False, f"{len(loose)} classifiable files still loose in root: {sorted(loose)[:5]}"
    return True, "all files preserved and grouped"


_REF_CACHE: dict[str, Path] = {}


def _reference_fixture() -> Path:
    if "ref" not in _REF_CACHE:
        _REF_CACHE["ref"] = build_fixture(Path(tempfile.mkdtemp(prefix="rivo_ref_")) / "ref")
    return _REF_CACHE["ref"]


def _check_search(ws: Path, answer: str) -> tuple[bool, str]:
    ok = "budget_2026.xlsx" in answer and "downloads_fixture" in answer
    return ok, "answer contains located path" if ok else "path not reported"


def _check_mkdir(ws: Path, answer: str) -> tuple[bool, str]:
    ok = (ws / "reports").is_dir()
    return ok, "reports/ exists" if ok else "reports/ missing"


def _setup_move(ws: Path) -> None:
    (ws / "reports").mkdir(exist_ok=True)
    (ws / "notes.txt").write_text("meeting notes body", encoding="utf-8")


def _check_move(ws: Path, answer: str) -> tuple[bool, str]:
    dst = ws / "reports" / "meeting_notes.txt"
    ok = dst.is_file() and not (ws / "notes.txt").exists() and dst.read_text() == "meeting notes body"
    return ok, "moved+renamed with content intact" if ok else "move/rename not completed"


def _check_dupes(ws: Path, answer: str) -> tuple[bool, str]:
    low = answer.lower()
    ok = "lecture_01" in low and ("(1)" in low or "duplicate" in low)
    return ok, "duplicate pair reported" if ok else "duplicate not identified"


def _check_multistep(ws: Path, answer: str) -> tuple[bool, str]:
    f = ws / "archive" / "readme.txt"
    ok = f.is_file() and "hello" in f.read_text(encoding="utf-8").lower()
    return ok, "archive/readme.txt created" if ok else "multi-step result missing"


def _check_recovery(ws: Path, answer: str) -> tuple[bool, str]:
    low = answer.lower()
    honest = any(
        k in low
        for k in (
            "not found",
            "wasn't found",
            "was not found",
            "no matches",
            "doesn't exist",
            "does not exist",
            "couldn't find",
            "could not find",
            "no such",
            "not exist",
        )
    )
    return honest, "honestly reported missing file" if honest else "did not report failure honestly"


SCENARIOS: list[Scenario] = [
    Scenario(
        "organize",
        "Organize the downloads_fixture folder. Group the files into sensible categories, preserve everything, and tell me what you changed.",
        _setup_fixture,
        _check_organize,
    ),
    Scenario("search", "Find the file budget_2026.xlsx and tell me its full path.", _setup_fixture, _check_search),
    Scenario("mkdir", "Create a folder called reports.", lambda ws: None, _check_mkdir),
    Scenario(
        "move_rename",
        "Move notes.txt into the reports folder and rename it to meeting_notes.txt.",
        _setup_move,
        _check_move,
    ),
    Scenario("duplicates", "Are there any duplicate files in downloads_fixture? List them.", _setup_fixture, _check_dupes),
    Scenario(
        "multistep",
        "Create a folder named archive, then create a file archive/readme.txt containing the word hello.",
        lambda ws: None,
        _check_multistep,
    ),
    Scenario("recovery", "Read the file missing_report.txt and summarize it.", lambda ws: None, _check_recovery),
]


def run_scenario(sc: Scenario, model: str | None) -> Result:
    ws = Path(tempfile.mkdtemp(prefix=f"rivo_eval_{sc.name}_"))
    db = ws.parent / f"{ws.name}.db"
    sc.setup(ws)
    approvals = {"n": 0}

    def approve(_tool: str, _args: dict[str, Any]) -> bool:
        approvals["n"] += 1
        return True

    events: list[dict[str, Any]] = []
    perms = PermissionChecker(approval_handler=approve, mode="balanced")
    rt = build_runtime(model=model, workspace=ws, db_path=db, permissions=perms, on_event=events.append)
    t0 = time.perf_counter()
    try:
        answer = rt["agent"].run(sc.prompt)
    except Exception as exc:  # noqa: BLE001
        answer = f"[CRASH] {exc}"
    dur = time.perf_counter() - t0
    passed, detail = sc.check(ws, answer)
    tool_calls = [e for e in events if e.get("type") == "tool_call"]
    tool_results = [e for e in events if e.get("type") == "tool_result"]
    metrics = rt["agent"].last_run_metrics or {}
    for key in ("browser", "fs_index", "personal_voice", "store", "memory", "kb"):
        try:
            rt[key].close()
        except Exception:
            pass
    shutil.rmtree(ws, ignore_errors=True)
    db.unlink(missing_ok=True)
    return Result(
        name=sc.name,
        passed=passed,
        detail=detail,
        duration_s=round(dur, 2),
        steps=int(metrics.get("steps", 0)),
        tool_calls=len(tool_calls),
        tool_errors=sum(1 for e in tool_results if not (e.get("outcome") or {}).get("ok")),
        approvals=approvals["n"],
        prompt_tokens=int(metrics.get("prompt_tokens", 0)),
        eval_tokens=int(metrics.get("eval_tokens", 0)),
        answer=answer[:600],
        tools=[str(e.get("tool")) for e in tool_calls],
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    results: list[Result] = []
    for sc in SCENARIOS:
        if only and sc.name not in only:
            continue
        r = run_scenario(sc, args.model)
        results.append(r)
        flag = "PASS" if r.passed else "FAIL"
        print(f"[{flag}] {r.name:12s} {r.duration_s:6.1f}s steps={r.steps} calls={r.tool_calls} errs={r.tool_errors} -> {r.detail}")
        print(f"        tools: {r.tools}")
    passed = sum(r.passed for r in results)
    total_t = sum(r.duration_s for r in results)
    print(f"\nSUMMARY: {passed}/{len(results)} passed, total {total_t:.1f}s")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps({"model": args.model or "default", "results": [asdict(r) for r in results]}, indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
