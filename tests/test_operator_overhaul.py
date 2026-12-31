"""Comprehensive pytest suite for OPERATOR / Rivo 2.0 overhaul.

Covers all 12 required scenarios plus security scope, transaction rollback,
loop breaker, parallel safe reads, key/app normalization, and model routing.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from app.agent.orchestrator import Orchestrator
from app.computer.controllers import (
    ApplicationController,
    BrowserController,
    DesktopController,
    normalize_key_and_modifiers,
)
from app.computer.handoff import HandoffController
from app.computer.perception import PerceptionEngine
from app.computer.session_state import ComputerSessionState
from app.fs.organizer import DirectoryOrganizer
from app.fs.scope import FileScope, ScopeError
from app.fs.transactions import TransactionStore
from app.llm.router import ModelRouter
from app.llm.schemas import ExecutionPlan, PlanStep
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.filesystem import register_filesystem_tools
from app.tools.registry import ToolRegistry, ToolSpec
from app.tools.router import ToolRouter
from tests.fixtures.fs_fixture import (
    EXPECTED_SKIPPED,
    ROOT_LOOSE_FILES,
    build_fixture,
    content_inventory,
)


class _ScriptedClient:
    def __init__(self, responses: list[dict[str, Any]], model: str = "qwen3.5:4b") -> None:
        self.model = model
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"messages": list(messages), "tools": tools})
        if not self._responses:
            return {"role": "assistant", "content": "Done."}
        return self._responses.pop(0)


class _FakeNative:
    def __init__(self, frontmost_name: str = "Code") -> None:
        self.frontmost_name = frontmost_name
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, command: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
        p = dict(params or {})
        self.calls.append((command, p))
        if command == "frontmost":
            return {"ok": True, "app": {"name": self.frontmost_name, "bundle_id": "com.microsoft.VSCode", "pid": 42}, "window_title": "main.py"}
        if command == "activate":
            return {"ok": True, "frontmost": {"name": self.frontmost_name}}
        if command == "key":
            return {"ok": True, "key": p["key"], "modifiers": p["modifiers"]}
        if command == "status":
            return {"ok": True, "accessibility": True, "screen_recording": True, "display": {"width_points": 1710}}
        if command == "windows":
            return {"ok": True, "windows": [{"app": self.frontmost_name, "title": "main.py"}]}
        return {"ok": True}


class _FakeCDP:
    def __init__(self) -> None:
        self.url = "https://example.com"
        self.title = "Example Domain"
        self.field_values: dict[str, str] = {}
        self.scroll_y = 0

    def navigate(self, url: str) -> dict[str, Any]:
        self.url = url
        self.title = "Loaded Page"
        return {"url": self.url, "title": self.title}

    def evaluate(self, js: str) -> Any:
        if "window.location.href" in js and "document.title" not in js:
            return self.url
        if "document.title" in js and "window.location.href" not in js:
            return self.title
        if "scrollBy" in js:
            self.scroll_y += 500
            return {"x": 0, "y": self.scroll_y}
        if "readBack" in js:
            return "hello world"
        return {}

    def wait_for_load(self, timeout: float = 10.0) -> None:
        return None

    def list_tabs(self) -> list[dict[str, Any]]:
        return [{"index": 0, "url": self.url, "title": self.title, "active": True}]

    def close(self) -> None:
        return None


# ── Scenario 1: Organize a Downloads test directory (+ conflict, duplicates, rollback) ──


def test_organize_downloads_fixture_end_to_end_and_rollback(tmp_path: Path) -> None:
    downloads = build_fixture(tmp_path / "Downloads")
    ws = tmp_path / "workspace"
    ws.mkdir()
    tx_dir = tmp_path / "tx"

    scope = FileScope(workspace=ws, extra_roots=[downloads])
    tx_store = TransactionStore(tx_dir)
    organizer = DirectoryOrganizer(scope, tx_store)

    before_inv = content_inventory(downloads)

    # Dry-run plan must NOT move anything
    plan = organizer.plan_organization(str(downloads))
    assert plan["dry_run"] is True
    assert plan["planned_moves_count"] == len(ROOT_LOOSE_FILES)
    assert plan["exact_duplicates_preserved"]  # lecture_01.pdf + lecture_01 (1).pdf
    assert plan["conflicts_to_rename_safely"]  # photo.jpg collides with Images/photo.jpg
    assert "mystery_file" in plan["ambiguous_files"]
    assert content_inventory(downloads) == before_inv

    # Execute & verify every move
    res = organizer.execute_plan(plan["plan_id"])
    assert res["status"] == "completed"
    assert res["verified"] is True
    assert res["verified_count"] == len(ROOT_LOOSE_FILES)
    assert res["failed_count"] == 0

    # Zero data loss: exact SHA-256 multiset preserved!
    assert content_inventory(downloads) == before_inv

    # Existing Images/photo.jpg was NOT overwritten; conflicting root photo was safely renamed
    assert (downloads / "Images" / "photo.jpg").read_bytes() == b"\xff\xd8 a DIFFERENT photo already inside Images"
    assert (downloads / "Images" / "photo (conflict 1).jpg").read_bytes() == b"\xff\xd8 photo root version"

    # Hidden files, partial downloads, and project subdirectories untouched
    for skipped_name in EXPECTED_SKIPPED:
        assert (downloads / skipped_name).exists()
    assert (downloads / "my-project-main" / "main.py").exists()

    # Exact duplicates preserved (never auto-deleted)
    assert (downloads / "Documents" / "PDF" / "lecture_01.pdf").exists()
    assert (downloads / "Documents" / "PDF" / "lecture_01 (1).pdf").exists()

    # Rollback reverses every move & removes empty created folders while keeping pre-existing Images/
    rb = tx_store.rollback(plan["plan_id"])
    assert rb["verified"] is True
    assert rb["restored_count"] == len(ROOT_LOOSE_FILES)
    assert content_inventory(downloads) == before_inv
    assert (downloads / "photo.jpg").exists()
    assert (downloads / "Images" / "photo.jpg").exists()
    assert not (downloads / "Documents").exists()


# ── Scenarios 2, 3, 4, 5: Search, Create Dir, Move & Rename, Duplicate Detection ──


def test_filesystem_tools_search_mkdir_move_rename_duplicates_and_verification(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    downloads = build_fixture(ws / "downloads_fixture")
    scope = FileScope(workspace=ws)
    reg = ToolRegistry()
    register_filesystem_tools(reg, ws, scope=scope, tx_store=TransactionStore(tmp_path / "tx"))
    perms = PermissionChecker(mode="balanced")

    # Search
    search_out = reg.execute("search_files", {"pattern": "budget_2026.xlsx", "directory": "."}, perms)
    assert search_out["ok"] is True
    assert any("budget_2026.xlsx" in p for p in search_out["result"])

    # Create directory (post-verified)
    mkdir_out = reg.execute("create_directory", {"path": "reports"}, perms)
    assert mkdir_out["ok"] is True and mkdir_out["verified"] is True
    assert (ws / "reports").is_dir()

    # Create file + move + rename (all post-verified, never overwrite)
    cf = reg.execute("create_file", {"path": "notes.txt", "content": "hello"}, perms)
    assert cf["ok"] is True and cf["verified"] is True

    mv = reg.execute("move_file", {"source": "notes.txt", "destination": "reports/notes.txt"}, perms)
    assert mv["ok"] is True and mv["verified"] is True
    assert (ws / "reports" / "notes.txt").is_file()

    rn = reg.execute("rename_file", {"path": "reports/notes.txt", "new_name": "meeting_notes.txt"}, perms)
    assert rn["ok"] is True and rn["verified"] is True
    assert (ws / "reports" / "meeting_notes.txt").read_text() == "hello"

    # Duplicate detection (exact SHA-256)
    dups = reg.execute("find_duplicate_files", {"path": str(downloads.relative_to(ws))}, perms)
    assert dups["ok"] is True
    assert dups["result"]["exact_duplicate_group_count"] == 1
    assert set(dups["result"]["exact_duplicate_groups"][0]["files"]) == {"lecture_01.pdf", "lecture_01 (1).pdf"}


def test_file_scope_blocks_sensitive_and_outside_paths(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    scope = FileScope(workspace=ws)
    with pytest.raises(ScopeError):
        scope.resolve("/etc/passwd")
    with pytest.raises(ScopeError):
        scope.resolve("~/.ssh/id_rsa")
    secret_env = ws / ".env"
    secret_env.write_text("SECRET=1", encoding="utf-8")
    with pytest.raises(ScopeError):
        scope.resolve(".env")


# ── Scenarios 6 & 7: Browser navigate/fill/scroll/tabs + Active window & key normalization ──


def test_browser_navigate_verified_fill_scroll_and_tabs(tmp_path: Path) -> None:
    ctrl = BrowserController(tmp_path, headless=True)
    fake_cdp = _FakeCDP()
    ctrl._backend = "chrome_cdp"
    ctrl._cdp = fake_cdp  # type: ignore[assignment]

    nav = ctrl.navigate("https://example.com")
    assert nav["verified"] is True and nav["url"] == "https://example.com"

    fill_res = ctrl.fill("#search", "hello world")
    assert fill_res["verified"] is True and fill_res["verified_value_match"] is True

    scr = ctrl.scroll_page(500)
    assert scr["verified"] is True and scr["scroll"]["y"] == 500

    tabs = ctrl.list_tabs()
    assert len(tabs) == 1 and tabs[0]["active"] is True


def test_active_window_focus_alias_and_key_normalization(tmp_path: Path) -> None:
    native = _FakeNative(frontmost_name="Code")
    perception = PerceptionEngine(tmp_path, native=native)
    desktop = DesktopController(native=native)
    app_ctrl = ApplicationController(perception, desktop)

    # Identify active window
    active = perception.get_active_window()
    assert active["app"]["name"] == "Code"

    # Visual Studio Code -> process name "Code" must verify True!
    res = app_ctrl.open_and_verify("Visual Studio Code")
    assert res["verified"] is True

    # Key aliases & inline combos
    assert normalize_key_and_modifiers("down_arrow") == ("down", [])
    assert normalize_key_and_modifiers("Command+L") == ("l", ["command"])
    assert normalize_key_and_modifiers("Cmd+Shift+G") == ("g", ["command", "shift"])
    kp = desktop.press_key("Command+L")
    assert kp["key"] == "l" and kp["modifiers"] == ["command"]


# ── Scenarios 8, 9, 10, 11: Multi-step, Recovery, Loop Breaker, Cancel, Resume ──


def test_multistep_plan_progress_and_verification_events(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    reg = ToolRegistry()
    register_filesystem_tools(reg, ws, scope=FileScope(workspace=ws), tx_store=TransactionStore(tmp_path / "tx"))
    events: list[dict[str, Any]] = []
    client = _ScriptedClient(
        [
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "create_directory", "arguments": {"path": "out"}}}]},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "create_file", "arguments": {"path": "out/hi.txt", "content": "ok"}}}]},
            {"role": "assistant", "content": "Created out/hi.txt."},
        ]
    )
    orch = Orchestrator(
        client=client,
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="You are Rivo.",
        on_event=events.append,
    )
    ans = orch.run("Create folder out and file out/hi.txt")
    assert "out/hi.txt" in ans
    assert (ws / "out" / "hi.txt").read_text() == "ok"
    ver = [e for e in events if e.get("type") == "verification"]
    assert ver and ver[-1]["verified_actions"] == 2 and ver[-1]["all_verified"] is True


def test_recovery_and_loop_guard_hard_breaker(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    reg = ToolRegistry()
    register_filesystem_tools(reg, ws, scope=FileScope(workspace=ws), tx_store=TransactionStore(tmp_path / "tx"))
    bad = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "nope.txt"}}}]}
    client = _ScriptedClient(
        [bad, bad, bad, {"role": "assistant", "content": "nope.txt does not exist."}]
    )
    events: list[dict[str, Any]] = []
    orch = Orchestrator(
        client=client,
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="You are Rivo.",
        on_event=events.append,
        max_steps=10,
    )
    ans = orch.run("Read nope.txt")
    assert "does not exist" in ans
    # Stopped after 3 turns + 1 synthesis turn instead of burning all 10 steps!
    assert len(client.calls) == 4
    assert any(e.get("type") == "recovery" and e.get("error_type") == "not_found" for e in events)


def test_cancel_running_task_and_resume_from_checkpoint(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "rivo.db")
    reg = ToolRegistry()
    started = threading.Event()

    class _Empty(BaseModel):
        pass

    def _slow_step() -> str:
        started.set()
        time.sleep(2.0)
        return "finished"

    reg.register(ToolSpec(name="slow_step", description="Slow", args_model=_Empty, handler=_slow_step, risk_level="safe"))
    handoff = HandoffController()
    client = _ScriptedClient(
        [
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "slow_step", "arguments": {}}}]},
            {"role": "assistant", "content": "Resumed and completed cleanly."},
        ]
    )
    orch = Orchestrator(
        client=client,
        registry=reg,
        permissions=PermissionChecker(mode="autonomous"),
        system_prompt="You are Rivo.",
        store=store,
        handoff=handoff,
    )

    result_box: dict[str, str] = {}

    def _worker() -> None:
        result_box["ans"] = orch.run("Do a long workflow")

    t = threading.Thread(target=_worker)
    t.start()
    assert started.wait(timeout=2.0)
    t0 = time.perf_counter()
    orch.cancel_current_task("Cancelled in test")
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert (time.perf_counter() - t0) < 1.5  # Cancelled promptly without waiting full 2s
    assert "Stopped" in result_box["ans"]

    # Checkpoint persisted & resumable via "continue where you stopped"
    cp = store.get_latest_resumable_checkpoint()
    assert cp is not None and cp["status"] == "cancelled"
    resumed = orch.run("continue where you stopped")
    assert "Resumed" in resumed
    store.close()


# ── Parallel safe reads, ToolRouter filename collision, and ModelRouter ──


def test_parallel_safe_batch_and_router_no_notes_app_collision(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    reg = ToolRegistry()
    register_filesystem_tools(reg, ws, scope=FileScope(workspace=ws), tx_store=TransactionStore(tmp_path / "tx"))
    perms = PermissionChecker(mode="balanced")

    assert reg.can_run_parallel(["list_directory", "inspect_directory"]) is True
    outs = reg.execute_batch([("list_directory", {"path": "."}), ("inspect_directory", {"path": "."})], perms)
    assert len(outs) == 2 and all(o["ok"] for o in outs)

    # Router must route filesystem (NOT Notes.app desktop_screen!) for "Move notes.txt into reports"
    class _Empty(BaseModel):
        pass

    for extra in ("focus_window", "click_on_screen", "capture_screen", "discover_tools"):
        reg.register(ToolSpec(name=extra, description=extra, args_model=_Empty, handler=lambda: {}, risk_level="safe"))
    router = ToolRouter(reg, max_tools=12)
    routed = router.route("Move notes.txt into the reports folder and rename it to meeting_notes.txt")
    assert "move_file" in routed and "rename_file" in routed
    assert "focus_window" not in routed

    # ModelRouter never routes deepseek-coder-v2 (scored 2/4, no native tool calling)
    mr = ModelRouter(
        primary_model="qwen3.5:4b",
        mode="auto",
        installed_models=["qwen3.5:2b", "qwen3.5:4b", "qwen3.5:9b", "deepseek-coder-v2:latest"],
    )
    assert mr.select("tool_call", goal="Write a Python script and save it", tools_attached=True).model == "qwen3.5:4b"
    assert mr.select("coding", goal="Write a Python algorithm", tools_attached=False).model == "qwen3.5:9b"
    assert mr.select("fast", goal="hi", tools_attached=False).model == "qwen3.5:2b"

    # ExecutionPlan progress tracking
    plan = ExecutionPlan(
        goal="Organize",
        summary="Organize files",
        steps=[PlanStep(step_number=1, action="Plan", tool="filesystem", requires_approval=False)],
    )
    assert plan.steps[0].step_id == "s1"
    plan.mark_step(1, "verified")
    assert plan.progress_dict()["completed"] == 1
