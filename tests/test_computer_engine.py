"""Tests for the closed-loop ComputerUseEngine (Phase 2).

Covers observe -> ground -> precheck -> act -> wait -> verify -> recover,
navigation-mode gating, persistent pause/resume/cancel, browser verification,
VLM coordinate grounding, compatibility profiles, and tool registry integration.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.computer.compatibility import CompatibilityRegistry, get_compatibility_registry
from app.computer.controllers import DesktopController
from app.computer.engine import ComputerUseEngine, ComputerUseError, EngineConfig
from app.computer.fs_index import FilesystemIndex
from app.computer.handoff import HandoffController
from app.computer.native import NativeError
from app.computer.navigation_mode import NavigationController
from app.computer.perception import PerceptionEngine
from app.fs.scope import FileScope
from app.security.permissions import PermissionChecker
from app.tools.computer import register_computer_tools
from app.tools.registry import ToolRegistry


class _FakePerception:
    def __init__(self) -> None:
        self.revision = 0
        self.ground_results: list[dict[str, Any]] = []
        self.ground_calls: list[dict[str, Any]] = []
        self.screenshots: list[str] = []
        self.front = {"app": {"name": "Notes"}, "window_title": f"Doc {self.revision}"}
        self.ax_error = ""

    def get_active_window(self) -> dict[str, Any]:
        return {**self.front, "window_title": f"Doc {self.revision}"}

    def inspect_accessibility_tree(self, **kwargs: Any) -> dict[str, Any]:
        if self.ax_error:
            raise NativeError(self.ax_error)
        return {
            "elements": [
                {
                    "role": "AXButton",
                    "title": f"Save-{self.revision}",
                    "frame": {"x": 10, "y": 20, "width": 80, "height": 30},
                }
            ]
        }

    def capture_screen(self, filename: str = "") -> dict[str, Any]:
        name = filename or f"screenshots/rec_{self.revision}.png"
        self.screenshots.append(name)
        return {"saved_path": name, "absolute_path": str(Path("/tmp") / Path(name).name), "sha256": f"hash{self.revision}"}

    def ground_target(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.ground_calls.append({"target": target, **kwargs})
        if self.ground_results:
            nxt = self.ground_results.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return dict(nxt)
        return {
            "found": True,
            "method": "accessibility",
            "element_id": "w0.1.3",
            "role": "AXButton",
            "label": target,
            "center_points": {"x": 50.0, "y": 35.0},
            "frame_points": {"x": 10, "y": 20, "width": 80, "height": 30},
            "actions": ["AXPress"],
        }


class _FakeDesktop:
    def __init__(self, perception: _FakePerception) -> None:
        self.perception = perception
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.mutate_on_click = True
        self.mutate_on_type = True

    def focus_window(self, app_name: str, *, launch_if_closed: bool = True) -> dict[str, Any]:
        self.calls.append(("focus_window", {"app": app_name}))
        self.perception.front = {"app": {"name": app_name}, "window_title": "Doc"}
        return {"app": app_name, "activated": True, "frontmost_after": app_name, "verified": True}

    def click_element(self, *, element_id: str = "", query: str = "", app_name: str = "", role: str = "", action: str = "AXPress") -> dict[str, Any]:
        self.calls.append(("click_element", {"element_id": element_id, "query": query, "app_name": app_name}))
        if self.mutate_on_click:
            self.perception.revision += 1
        return {"ok": True, "verified": True}

    def click_coordinates(self, x: float, y: float, *, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        self.calls.append(("click_coordinates", {"x": x, "y": y, "button": button, "clicks": clicks}))
        if self.mutate_on_click:
            self.perception.revision += 1
        return {"ok": True}

    def type_text(self, text: str, *, multiline_safe: bool = False) -> dict[str, Any]:
        self.calls.append(("type_text", {"text": text, "multiline_safe": multiline_safe}))
        if self.mutate_on_type:
            self.perception.revision += 1
        return {"ok": True, "chars_typed": len(text), "method": "cgevent_unicode"}

    def press_key(self, key: str, modifiers: list[str] | None = None) -> dict[str, Any]:
        self.calls.append(("press_key", {"key": key, "modifiers": modifiers}))
        self.perception.revision += 1
        return {"ok": True, "key": key, "modifiers": modifiers or []}

    def scroll(self, *, dx: int = 0, dy: int = 0, x: float | None = None, y: float | None = None) -> dict[str, Any]:
        self.calls.append(("scroll", {"dx": dx, "dy": dy}))
        self.perception.revision += 1
        return {"ok": True}


class _FakeBrowser:
    def __init__(self) -> None:
        self.url = "https://example.com"
        self.title = "Example"
        self.revision = 0
        self.filled: dict[str, str] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.auth_wall = {"detected": False, "reason": "", "url": self.url}

    def navigate(self, url: str) -> dict[str, Any]:
        self.calls.append(("navigate", {"url": url}))
        self.url = url
        self.title = "Loaded"
        return {"url": url, "title": "Loaded", "http_status": 200, "backend": "fake"}

    def search(self, query: str, engine: str = "duckduckgo") -> dict[str, Any]:
        self.calls.append(("search", {"query": query, "engine": engine}))
        self.url = "https://duckduckgo.com/?q=test"
        self.title = f"{query} results"
        return {"url": self.url, "title": self.title, "links": [{"text": "A", "href": "https://a"}], "text": "results"}

    def click(self, selector: str = "", text: str = "") -> dict[str, Any]:
        self.calls.append(("click", {"selector": selector, "text": text}))
        self.revision += 1
        self.title = f"Clicked {self.revision}"
        return {"clicked": selector or text, "url_after": self.url}

    def fill(self, selector: str, value: str, *, submit: bool = False) -> dict[str, Any]:
        self.calls.append(("fill", {"selector": selector, "value": value, "submit": submit}))
        self.filled[selector] = value
        if submit:
            self.revision += 1
            self.url = f"{self.url}?submitted=1"
        return {"selector": selector, "verified": True, "verified_value_match": True}

    def read_page(self, max_chars: int = 6000) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "text": f"content-{self.revision}", "backend": "fake"}

    def scroll_page(self, dy: int = 500) -> dict[str, Any]:
        self.calls.append(("scroll", {"dy": dy}))
        return {"scroll": {"x": 0, "y": dy}, "verified": True}

    def new_tab(self, url: str = "") -> dict[str, Any]:
        if url:
            self.url = url
        return {"url": self.url, "tabs": [{"url": self.url, "title": self.title}], "active_index": 0}

    def switch_tab(self, index: int = 0) -> dict[str, Any]:
        return {"active_index": index, "url": self.url}

    def list_tabs(self) -> list[dict[str, Any]]:
        return [{"index": 0, "url": self.url, "title": self.title}]

    def wait_for(self, *, url_contains: str = "", text_contains: str = "", selector: str = "", timeout_ms: int = 8000) -> dict[str, Any]:
        return {"found": True, "verified": True, "url": self.url, "title": self.title, "elapsed_ms": 1}

    def upload_file(self, selector: str, file_path: str) -> dict[str, Any]:
        self.calls.append(("upload", {"selector": selector, "path": file_path}))
        return {"verified": True, "attached": [Path(file_path).name], "evidence": "input.files=1"}

    def download_file(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("download", kwargs))
        return {"verified": True, "saved_path": "downloads/x.txt", "evidence": "downloads/x.txt exists"}

    def detect_auth_wall(self) -> dict[str, Any]:
        return dict(self.auth_wall)

    def semantic_snapshot(self, max_elements: int = 40) -> dict[str, Any]:
        return {"url": self.url, "title": self.title, "elements": [{"index": 0, "tag": "button", "text": "Go"}]}


def _build_engine(
    tmp_path: Path,
    *,
    config: EngineConfig | None = None,
) -> tuple[ComputerUseEngine, _FakePerception, _FakeDesktop, _FakeBrowser, HandoffController, NavigationController]:
    perception = _FakePerception()
    desktop = _FakeDesktop(perception)
    browser = _FakeBrowser()
    handoff = HandoffController()
    handoff.begin_agent_control("test")
    navigation = NavigationController(initial_mode="background")
    handoff.set_navigation_controller(navigation)
    engine = ComputerUseEngine(
        perception,  # type: ignore[arg-type]
        desktop,  # type: ignore[arg-type]
        browser=browser,  # type: ignore[arg-type]
        navigation=navigation,
        handoff=handoff,
        config=config or EngineConfig(settle_ms=0, verify_timeout_ms=120, poll_interval_ms=20, visual_verify=False),
    )
    return engine, perception, desktop, browser, handoff, navigation


def test_click_target_grounds_via_ax_waits_verifies_and_emits_overlay(tmp_path: Path) -> None:
    overlays: list[dict[str, Any]] = []
    engine, _p, desktop, _b, _h, _n = _build_engine(tmp_path)
    engine._overlay_callback = overlays.append

    result = engine.click_target("Save", app_name="Notes")

    assert result["ok"] is True
    assert result["method"] == "accessibility"
    assert result["verified"] is True
    assert result["verification"]["changed"] is True
    assert "observable UI state changed" in result["evidence"]
    assert desktop.calls[0] == ("focus_window", {"app": "Notes"})
    assert desktop.calls[-1][0] == "click_element"
    assert len(overlays) == 1
    assert overlays[0]["label"] == "Clicking 'Save'"


def test_grounding_recovers_with_fresh_screenshot_after_first_failure(tmp_path: Path) -> None:
    engine, perception, _d, _b, _h, _n = _build_engine(tmp_path)
    perception.ground_results = [
        {"found": False, "method": "none", "ax_note": "not found"},
        {"found": True, "method": "vision_ocr", "center_points": {"x": 5, "y": 6}, "box_px": {}},
    ]

    result = engine.ground("Save", app_name="Notes")

    assert result["found"] is True
    assert result["attempts"] == 2
    assert len(result["history"]) == 2
    assert perception.screenshots == ["screenshots/rec_0.png"]
    # Second attempt passes the fresh screenshot path through to grounding.
    assert perception.ground_calls[1]["image_path"] == "screenshots/rec_0.png"


def test_honest_failure_when_click_produces_no_observable_change(tmp_path: Path) -> None:
    engine, _p, desktop, _b, _h, _n = _build_engine(tmp_path)
    desktop.mutate_on_click = False

    result = engine.click_target("Save", app_name="Notes")

    assert result["ok"] is True
    assert result["verified"] is False
    assert "could not be confirmed" in result["evidence"]


def test_dry_run_mode_plans_without_posting(tmp_path: Path) -> None:
    engine, _p, desktop, _b, _h, navigation = _build_engine(tmp_path)
    navigation.set_mode("dry-run", reason="test")

    result = engine.click_target("Save", app_name="Notes")

    assert result["dry_run"] is True
    assert result["executed"] is False
    assert result["verified"] is False
    assert "not posted" in result["evidence"]
    assert desktop.calls == []


def test_guide_mode_refuses_mutating_actions(tmp_path: Path) -> None:
    engine, _p, desktop, _b, _h, navigation = _build_engine(tmp_path)
    navigation.set_mode("guide", reason="test")

    with pytest.raises(ComputerUseError) as excinfo:
        engine.type_text("hello")

    assert excinfo.value.error_type == "mode_refused"
    assert desktop.calls == []


def test_pause_blocks_action_until_resume_then_completes(tmp_path: Path) -> None:
    engine, _p, desktop, _b, handoff, _n = _build_engine(tmp_path)
    handoff.human_takeover("user typing password")
    results: list[dict[str, Any]] = []

    t = threading.Thread(target=lambda: results.append(engine.type_text("012345", sensitive=True)))
    t.start()
    time.sleep(0.12)
    assert t.is_alive()
    assert desktop.calls == []

    assert engine.resume("continue")["ok"] is True
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert results and results[0]["verified"] is True
    assert results[0]["sensitive"] is True
    assert "not read back" in results[0]["evidence"]


def test_cancel_unblocks_paused_worker_and_prevents_actions(tmp_path: Path) -> None:
    engine, _p, desktop, _b, handoff, _n = _build_engine(tmp_path)
    handoff.human_takeover("paused")
    errors: list[ComputerUseError] = []

    def _work() -> None:
        try:
            engine.press_key("return")
        except ComputerUseError as exc:
            errors.append(exc)

    t = threading.Thread(target=_work)
    t.start()
    time.sleep(0.1)
    assert engine.stop("stop now")["cancelled"] is True
    t.join(timeout=2.0)
    assert errors and errors[0].error_type == "cancelled"
    assert desktop.calls == []


def test_browser_fill_submit_and_click_verify_dom_change(tmp_path: Path) -> None:
    engine, _p, _d, browser, _h, _n = _build_engine(tmp_path)

    fill = engine.browser_fill("#q", "hello", submit=True)
    assert fill["verified"] is True
    assert "submitted=True state_changed=True" in fill["evidence"]
    assert browser.filled["#q"] == "hello"

    click = engine.browser_click(selector="#go")
    assert click["verified"] is True
    assert "changed=True" in click["evidence"]

    search = engine.browser_search("rivo")
    assert search["verified"] is True
    assert search["title"] == "rivo results"


def test_browser_upload_download_auth_and_snapshot_via_registry(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "report.txt").write_text("hi", encoding="utf-8")
    engine, _p, _d, browser, handoff, navigation = _build_engine(tmp_path)
    reg = ToolRegistry()
    fs_index = FilesystemIndex(tmp_path / "idx.db", authorized_roots=[ws])
    try:
        register_computer_tools(
            reg,
            workspace_root=ws,
            perception=engine.perception,
            desktop=engine.desktop,
            browser=browser,  # type: ignore[arg-type]
            fs_index=fs_index,
            scope=FileScope(workspace=ws),
            handoff=handoff,
            navigation=navigation,
            cua=engine,
        )
        perms = PermissionChecker(
            approval_handler=lambda tool, args: True, mode="autonomous"
        )

        upload = reg.execute("browser_upload_file", {"selector": "#file", "path": "report.txt"}, perms)
        assert upload["ok"] is True
        assert upload["verified"] is True
        assert upload["executed"] is True

        download = reg.execute("browser_download_file", {"text": "Download"}, perms)
        assert download["ok"] is True
        assert download["verified"] is True

        snap = reg.execute("browser_semantic_snapshot", {"max_elements": 10}, perms)
        assert snap["ok"] is True and snap["result"]["elements"][0]["text"] == "Go"

        auth = reg.execute("browser_auth_check", {}, perms)
        assert auth["ok"] is True and auth["result"]["detected"] is False

        wait = reg.execute("browser_wait_for", {"text_contains": "x"}, perms)
        assert wait["ok"] is True and wait["result"]["found"] is True

        status = reg.execute("computer_session_control", {"action": "status"}, perms)
        assert status["ok"] is True and status["result"]["paused"] is False

        profile = reg.execute("get_app_profile", {"app_name": "Visual Studio Code"}, perms)
        assert profile["ok"] is True and profile["result"]["profile"]["key"] == "vscode"

        # Dry-run through the registry must never count as executed/verified.
        navigation.set_mode("dry-run", reason="test")
        dry = reg.execute("click_on_screen", {"target": "Save", "app_name": "Notes"}, perms)
        assert dry["ok"] is True
        assert dry["executed"] is False
        assert dry["verified"] is False
        assert dry["result"]["dry_run"] is True
    finally:
        fs_index.close()


def test_browser_upload_requires_hard_approval_even_in_autonomous_mode(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    engine, _p, _d, _b, handoff, navigation = _build_engine(tmp_path)
    reg = ToolRegistry()
    fs_index = FilesystemIndex(tmp_path / "idx.db", authorized_roots=[ws])
    try:
        register_computer_tools(
            reg,
            workspace_root=ws,
            perception=engine.perception,
            desktop=engine.desktop,
            browser=_FakeBrowser(),  # type: ignore[arg-type]
            fs_index=fs_index,
            scope=FileScope(workspace=ws),
            handoff=handoff,
            navigation=navigation,
            cua=engine,
        )
        perms = PermissionChecker(
            approval_handler=lambda tool, args: False, mode="autonomous"
        )
        # No approval: hard capability forces a fresh explicit approval and denial.
        out = reg.execute(
            "browser_upload_file", {"selector": "#file", "path": "report.txt"}, perms
        )
        assert out["ok"] is False
        assert out["error_type"] == "permission_denied"
        assert "sensitive_upload" in " ".join(out.get("capabilities", []))
    finally:
        fs_index.close()


def test_compatibility_registry_profiles_and_fallbacks() -> None:
    registry = CompatibilityRegistry()
    vscode = registry.get("Visual Studio Code")
    assert vscode.key == "vscode"
    assert "command_palette" in vscode.shortcuts
    assert "accessibility" in vscode.grounding_order

    safari = registry.get("Safari")
    assert safari.key == "safari"
    assert safari.grounding_order[0] == "dom_cdp"
    assert "Safari AppleScript JS execution is disabled" in " ".join(safari.limitations)

    finder = registry.get("Finder")
    assert finder.shortcuts["go_to_folder"] == "command+shift+g"

    generic = registry.get("Some Unknown App XYZ")
    assert generic.key == "generic"
    assert registry.get("Terminal").key == "terminal"
    assert len(registry.list_profiles()) >= 14
    assert get_compatibility_registry() is get_compatibility_registry()


def test_engine_observe_snapshot_includes_profile_and_browser(tmp_path: Path) -> None:
    engine, _p, _d, _b, _h, _n = _build_engine(tmp_path)
    snap = engine.observe(app_name="Safari", include_tree=True, include_screenshot=True, include_browser=True)
    assert snap["app_profile"]["key"] == "safari"
    assert snap["desktop"]["app"] == "Notes"
    assert snap["accessibility"]["elements"]
    assert snap["screenshot"]["saved_path"].startswith("screenshots/")
    assert snap["browser"]["elements"][0]["text"] == "Go"


def test_engine_visual_verification_falls_back_when_ax_unavailable(tmp_path: Path) -> None:
    engine, perception, _d, _b, _h, _n = _build_engine(tmp_path)
    perception.ax_error = "Accessibility permission required."
    engine._visual_enabled = True
    with patch.object(perception, "capture_screen", side_effect=RuntimeError("no screen recording")):
        state = engine._desktop_state("Notes")
    assert state["ax_digest"] == ""
    assert state["visual_digest"] == ""
    assert engine._visual_enabled is False


def test_perception_vlm_grounding_parses_coordinates_and_rejects_garbage(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    class _NoAxNative:
        def call(self, command: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
            if command == "find":
                raise NativeError("Accessibility permission required.", code="permission_required")
            if command == "status":
                return {"ok": True, "display": {"scale": 2.0}}
            if command == "ocr":
                return {"ok": True, "lines": []}
            raise NativeError(f"unsupported: {command}")

    class _FakeOllama:
        model = "fake-vlm"
        base_url = "http://localhost:11434"
        timeout = 5
        keep_alive = "5m"

        def __init__(self, analysis: str) -> None:
            self.analysis = analysis

        def chat(self, prompt: str, **kwargs: Any) -> str:
            return self.analysis

    shot = ws / "screenshots" / "shot.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"\x89PNG fake")
    perception = PerceptionEngine(ws, native=_NoAxNative(), ollama_client=None)  # type: ignore[arg-type]
    perception.ollama = _FakeOllama('Here: {"found": true, "x": 500, "y": 250, "confidence": 0.8, "text": "Save"}')  # type: ignore[assignment]

    with patch("app.computer.perception._image_dimensions", return_value={"width_px": 2000, "height_px": 1000}):
        found = perception.ground_target(
            "Save",
            image_path="screenshots/shot.png",
            allow_vlm_fallback=True,
        )
    assert found["found"] is True
    assert found["method"] == "vlm"
    # 1000x1000 grid over 2000x1000 px -> (1000, 250) px -> /2.0 scale -> (500, 125) points
    assert found["center_points"] == {"x": 500.0, "y": 125.0}

    perception.ollama = _FakeOllama("I cannot find it.")  # type: ignore[assignment]
    with patch("app.computer.perception._image_dimensions", return_value={"width_px": 2000, "height_px": 1000}):
        miss = perception.ground_target(
            "Save",
            image_path="screenshots/shot.png",
            allow_vlm_fallback=True,
        )
    assert miss["found"] is False
    assert miss["method"] == "vlm_hint"
