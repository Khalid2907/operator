"""Empirical local model benchmark across installed Ollama models on this machine.

Measures real instruction following, JSON structured planning, native tool calling,
argument validity, coding accuracy, latency, tokens/sec, and RAM footprint (`ollama ps`).

Usage:
    .venv/bin/python scripts/eval/benchmark_models.py --out docs/benchmarks/model_benchmark.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.llm.ollama_client import OllamaClient
from app.llm.prompts import PLANNER_SYSTEM_PROMPT
from app.llm.schemas import PlannerDraft

SAMPLE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "plan_directory_organization",
            "description": "Build a dry-run organization plan for a directory (e.g. Downloads).",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Directory path"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search files by pattern inside a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "directory": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_window",
            "description": "Focus or launch a macOS application window.",
            "parameters": {
                "type": "object",
                "properties": {"app_name": {"type": "string"}},
                "required": ["app_name"],
            },
        },
    },
]


def _ollama_ps_ram(model: str) -> str:
    try:
        proc = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=5, check=False)
        for line in proc.stdout.splitlines():
            if line.strip().startswith(model.split(":")[0]) and model.split(":")[-1] in line:
                parts = line.split()
                if len(parts) >= 4:
                    return f"{parts[2]} {parts[3]}"
    except Exception:
        pass
    return "unknown"


def _unload_model(base_url: str, model: str) -> None:
    try:
        requests.post(
            f"{base_url}/api/chat",
            json={"model": model, "messages": [], "keep_alive": 0},
            timeout=10,
        )
    except Exception:
        pass


def bench_model(model: str, base_url: str = "http://localhost:11434") -> dict[str, Any]:
    client = OllamaClient(model=model, base_url=base_url, timeout=90, keep_alive="2m")
    client.warm_up()
    ram = _ollama_ps_ram(model)
    out: dict[str, Any] = {"model": model, "ram_loaded": ram, "tests": {}}

    # 1. Instruction following (strict format)
    t0 = time.perf_counter()
    try:
        ans = client.chat(
            "Reply with ONLY the exact word READY and nothing else.",
            think=False,
            options={"temperature": 0.0, "repeat_penalty": 1.0, "num_ctx": 4096},
        ).strip()
        ok = ans.upper().strip(".! ") == "READY"
        m = client.last_metrics
        out["tests"]["instruction_following"] = {
            "passed": ok,
            "ms": int((time.perf_counter() - t0) * 1000),
            "tps": m.tokens_per_sec if m else 0.0,
            "output": ans[:60],
        }
    except Exception as exc:
        out["tests"]["instruction_following"] = {"passed": False, "error": str(exc)[:160]}

    # 2. Structured JSON planning
    t0 = time.perf_counter()
    try:
        reply = client.chat_messages(
            [
                {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
                {"role": "user", "content": "Find all PDFs in Downloads and organize them into folders."},
            ],
            format=PlannerDraft.model_json_schema(),
            think=False,
            options={"temperature": 0.1, "repeat_penalty": 1.0, "num_ctx": 8192},
        )
        draft = PlannerDraft.model_validate_json(reply.get("content", ""))
        ok = len(draft.steps) >= 1 and any(s.tool == "filesystem" for s in draft.steps)
        m = client.last_metrics
        out["tests"]["structured_planning"] = {
            "passed": ok,
            "steps": len(draft.steps),
            "ms": int((time.perf_counter() - t0) * 1000),
            "tps": m.tokens_per_sec if m else 0.0,
        }
    except Exception as exc:
        out["tests"]["structured_planning"] = {"passed": False, "error": str(exc)[:160]}

    # 3. Native tool selection + valid arguments
    t0 = time.perf_counter()
    try:
        reply = client.chat_messages(
            [
                {"role": "system", "content": "You are a computer-use agent. Use the best tool."},
                {"role": "user", "content": "Organize my Downloads folder."},
            ],
            tools=SAMPLE_TOOLS,
            think=False,
            options={"temperature": 0.1, "repeat_penalty": 1.0, "num_ctx": 8192},
        )
        calls = reply.get("tool_calls") or []
        fn = calls[0]["function"] if calls else {}
        name = fn.get("name", "")
        args = fn.get("arguments") or {}
        ok = name == "plan_directory_organization" and isinstance(args, dict) and "download" in str(args.get("path", "")).lower()
        m = client.last_metrics
        out["tests"]["tool_calling"] = {
            "passed": ok,
            "tool": name,
            "args": args,
            "ms": int((time.perf_counter() - t0) * 1000),
            "tps": m.tokens_per_sec if m else 0.0,
        }
    except Exception as exc:
        out["tests"]["tool_calling"] = {"passed": False, "error": str(exc)[:160]}

    # 4. Coding accuracy
    t0 = time.perf_counter()
    try:
        ans = client.chat(
            "Write ONLY a Python function `def dedupe_preserve(xs):` that removes duplicates while preserving order. No markdown fences.",
            think=False,
            options={"temperature": 0.1, "repeat_penalty": 1.0, "num_ctx": 4096},
        )
        cleaned = ans.replace("```python", "").replace("```", "").strip()
        ns: dict[str, Any] = {}
        exec(cleaned, {}, ns)  # noqa: S102 - isolated benchmark verification of generated function
        fn_code = ns.get("dedupe_preserve")
        ok = callable(fn_code) and fn_code([3, 1, 2, 1, 3, 4]) == [3, 1, 2, 4]
        m = client.last_metrics
        out["tests"]["coding"] = {
            "passed": ok,
            "ms": int((time.perf_counter() - t0) * 1000),
            "tps": m.tokens_per_sec if m else 0.0,
        }
    except Exception as exc:
        out["tests"]["coding"] = {"passed": False, "error": str(exc)[:160]}

    # Unload heavier models so 16 GB RAM stays clean between models
    _unload_model(base_url, model)
    passed_n = sum(1 for v in out["tests"].values() if v.get("passed"))
    out["score"] = f"{passed_n}/{len(out['tests'])}"
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--models",
        default="qwen3.5:2b,qwen3.5:4b,rivo-personal:latest,qwen3.5:9b,deepseek-coder-v2:latest",
    )
    ap.add_argument("--out", default="docs/benchmarks/model_benchmark.json")
    args = ap.parse_args()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    results: list[dict[str, Any]] = []
    for m in models:
        print(f"Benchmarking {m}...", flush=True)
        res = bench_model(m)
        results.append(res)
        print(
            f"  {m:26s} score={res['score']} ram={res['ram_loaded']} "
            + " ".join(f"{k}={'OK' if v.get('passed') else 'FAIL'}({v.get('ms', '-')}ms)" for k, v in res["tests"].items()),
            flush=True,
        )
    # Reload primary qwen3.5:4b into memory so subsequent runs are warm
    OllamaClient(model="qwen3.5:4b").warm_up()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({"models": results}, indent=2), encoding="utf-8")
    print(f"Saved -> {args.out}")


if __name__ == "__main__":
    main()
