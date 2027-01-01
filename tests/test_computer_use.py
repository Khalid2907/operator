import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.agent.orchestrator import Orchestrator
from app.computer.controllers import (
    ApplicationController,
    BrowserController,
    DesktopController,
)
from app.computer.fs_index import FilesystemIndex, is_sensitive_path
from app.computer.native import NativeError
from app.computer.perception import PerceptionEngine
from app.computer.session_state import ComputerSessionState
from app.computer.system_info import categorize_app
from app.security.permissions import PermissionChecker
from app.tools.computer import register_computer_tools
from app.tools.registry import ToolRegistry


class _FakeNative:
    def __init__(self, *, ax_granted: bool = True, screen_granted: bool = True) -> None:
        self.ax_granted = ax_granted
        self.screen_granted = screen_granted
        self.frontmost_name = "Finder"
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        p = params or {}
        self.calls.append((command, p))
        if command == "status":
            return {
                "ok": True,
                "accessibility": self.ax_granted,
                "screen_recording": self.screen_granted,
                "process": "rivo-computer",
                "display": {"width_points": 1710, "height_points": 1112, "scale": 2, "display_count": 1},
            }
        if command == "frontmost":
            return {
                "ok": True,
                "app": {"name": self.frontmost_name, "pid": 100, "active": True},
                "window_title": f"{self.frontmost_name} Window",
            }
        if command == "windows":
            return {
                "ok": True,
                "titles_visible": self.screen_granted,
                "windows": [{"window_id": 42, "app": self.frontmost_name, "title": "Main", "bounds": {"x": 0, "y": 0, "width": 800, "height": 600}}],
            }
        if command == "activate":
            self.frontmost_name = str(p.get("app", self.frontmost_name))
            return {"ok": True, "frontmost": {"name": self.frontmost_name}}
        if command in {"tree", "find", "press", "set_value", "click", "type", "key", "scroll"} and not self.ax_granted:
            raise NativeError("Accessibility permission required.", code="permission_required")
        if command == "tree":
            return {
                "ok": True,
                "app": {"name": self.frontmost_name},
                "count": 1,
                "elements": [{"id": "w0.1", "role": "AXButton", "title": "Submit", "actions": ["AXPress"]}],
            }
        if command == "find":
            return {
                "ok": True,
                "matches": [{"id": "w0.1", "role": "AXButton", "title": p.get("query", ""), "actions": ["AXPress"]}],
            }
        if command == "press":
            return {"ok": True, "action": p.get("action", "AXPress"), "element": {"id": p.get("id")}}
        if command == "click":
            return {"ok": True, "x": p["x"], "y": p["y"]}
        if command == "type":
            return {"ok": True, "chars": len(str(p.get("text", "")))}
        if command == "key":
            return {"ok": True, "key": p["key"], "modifiers": p.get("modifiers", [])}
        if command == "scroll":
            return {"ok": True}
        if command == "ocr":
            return {
                "ok": True,
                "image_width": 1280,
                "image_height": 800,
                "lines": [{"text": "Example Domain", "confidence": 0.99, "box_px": {"x": 10, "y": 20, "width": 200, "height": 30}}],
            }
        raise NativeError(f"Unknown mock command {command}")


class _FakeVLM:
    model = "qwen3.5:4b"
    base_url = "http://localhost:11434"
    timeout = 60
    keep_alive = "5m"

    def chat(self, message: str, *, images: list[str] | None = None, **kwargs: Any) -> str:
        assert images and len(images) == 1
        return f"Saw screenshot ({len(images[0])} b64 chars): Example Domain page."


class _FakeOrchestratorLLM:
    model = "fake-vlm"

    def __init__(self) -> None:
        self.turn = 0
        self.seen_messages: list[list[dict[str, Any]]] = []

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.seen_messages.append(list(messages))
        self.turn += 1
        if self.turn == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "focus_window", "arguments": {"app_name": "Calculator"}}}],
            }
        return {"role": "assistant", "content": "Calculator focused and verified."}


class TestComputerUseSubsystem(unittest.TestCase):
    def test_sensitive_path_exclusions_and_fs_index(self) -> None:
        self.assertTrue(is_sensitive_path(Path("/Users/demo/.ssh/id_rsa")))
        self.assertTrue(is_sensitive_path(Path("/Users/demo/project/.env.local")))
        self.assertTrue(is_sensitive_path(Path("/Users/demo/Library/Keychains/login.keychain-db")))
        self.assertTrue(is_sensitive_path(Path("/Users/demo/docs/bank_statement_2026.pdf")))
        self.assertFalse(is_sensitive_path(Path("/Users/demo/workspace/notes.md")))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            (ws / "roadmap.md").write_text("Autonomous perception roadmap for desktop agent.", encoding="utf-8")
            (ws / "script.py").write_text("print('hello world')", encoding="utf-8")
            (ws / ".env").write_text("API_KEY=secret123", encoding="utf-8")
            (ws / "private.pem").write_text("PRIVATE KEY", encoding="utf-8")
            ssh_dir = ws / ".ssh"
            ssh_dir.mkdir()
            (ssh_dir / "id_ed25519").write_text("PRIVATE", encoding="utf-8")

            idx = FilesystemIndex(root / "index.db", authorized_roots=[ws])
            try:
                stats = idx.index_directory(ws)
                self.assertEqual(stats["files_indexed"], 2)
                self.assertGreaterEqual(stats["skipped_sensitive"], 3)

                by_ext = idx.search(extension="py")
                self.assertEqual([r["filename"] for r in by_ext], ["script.py"])

                by_content = idx.search(content_query="perception roadmap")
                self.assertEqual([r["filename"] for r in by_content], ["roadmap.md"])

                # Unauthorized root must be refused
                outside = root / "outside"
                outside.mkdir()
                with self.assertRaises(PermissionError):
                    idx.index_directory(outside)
            finally:
                idx.close()

    def test_autonomy_levels_and_category_policies(self) -> None:
        # Balanced: app_launch allowed, input_control asks, shell_execution denied
        bal = PermissionChecker(approval_handler=lambda name, args: False, mode="balanced")
        self.assertEqual(bal.autonomy_level, "balanced")
        self.assertTrue(bal.check("focus_window", "safe", {}, category="app_launch").allowed)
        self.assertFalse(bal.check("click_element", "approval_required", {}, category="input_control").allowed)
        self.assertEqual(
            bal.check("shell_cmd", "safe", {}, category="shell_execution").decision,
            "policy_blocked",
        )

        # Autonomous: input_control auto-allowed, filesystem_delete STILL asks, shell_execution STILL denied
        auto = PermissionChecker(approval_handler=lambda name, args: False, mode="autonomous")
        self.assertTrue(auto.check("click_element", "approval_required", {}, category="input_control").allowed)
        self.assertFalse(auto.check("delete_file", "approval_required", {}, category="filesystem_delete").allowed)
        self.assertEqual(
            auto.check("shell_cmd", "safe", {}, category="shell_execution").decision,
            "policy_blocked",
        )

        # Assisted: browser_interaction asks, screen_observation still allowed
        asst = PermissionChecker(approval_handler=lambda name, args: False, mode="assisted")
        self.assertTrue(asst.check("get_active_window", "safe", {}, category="screen_observation").allowed)
        self.assertFalse(asst.check("browser_navigate", "safe", {}, category="browser_interaction").allowed)

        # External JSON policy loading
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "policy.json"
            pfile.write_text(
                json.dumps({"autonomy_level": "autonomous", "category_overrides": {"browser_interaction": "ask"}}),
                encoding="utf-8",
            )
            loaded = PermissionChecker(approval_handler=lambda n, a: False, policy_file=pfile)
            self.assertEqual(loaded.autonomy_level, "autonomous")
            self.assertFalse(loaded.check("browser_navigate", "safe", {}, category="browser_interaction").allowed)

    def test_perception_controllers_and_verified_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()

            def fake_runner(cmd: list[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
                if cmd[0] == "screencapture":
                    Path(cmd[-1]).write_bytes(b"PNG_FAKE_IMAGE_DATA_" + cmd[-1].encode("utf-8"))
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if cmd[0] == "sips":
                    return subprocess.CompletedProcess(cmd, 0, "pixelWidth: 1280\npixelHeight: 800\n", "")
                return subprocess.CompletedProcess(cmd, 0, "Finder\n", "")

            native = _FakeNative(ax_granted=True, screen_granted=True)
            perception = PerceptionEngine(
                ws,
                native=native,
                ollama_client=_FakeVLM(),  # type: ignore[arg-type]
                runner=fake_runner,
            )
            desktop = DesktopController(native=native, runner=fake_runner)
            browser = BrowserController(ws, headless=True)
            fs_index = FilesystemIndex(root / "rivo.db", authorized_roots=[ws])
            try:
                shot1 = perception.capture_screen(filename="screenshots/a.png")
                shot2 = perception.capture_screen(filename="screenshots/b.png", region=(0, 0, 400, 300))
                self.assertEqual(shot1["width_px"], 1280)
                self.assertEqual(shot2["mode"], "region")
                diff = perception.compare_screenshots("screenshots/a.png", "screenshots/b.png")
                self.assertTrue(diff["changed"])

                ocr = perception.ocr_screenshot("screenshots/a.png")
                self.assertIn("Example Domain", ocr["full_text"])

                vlm = perception.analyze_image_with_vlm("screenshots/a.png", "What is on screen?")
                self.assertIn("Example Domain", vlm["analysis"])

                # Semantic click_element prefers AX find -> AXPress
                click_res = desktop.click_element(query="Submit", app_name="Finder")
                self.assertEqual(click_res["method"], "accessibility")
                self.assertTrue(click_res["verified"])

                # Register all computer tools and verify verifier evidence on focus_window + copy/delete
                registry = ToolRegistry()
                register_computer_tools(
                    registry,
                    workspace_root=ws,
                    perception=perception,
                    desktop=desktop,
                    browser=browser,
                    fs_index=fs_index,
                )
                perms = PermissionChecker(approval_handler=lambda n, a: True, mode="balanced")

                (ws / "orig.txt").write_text("hello", encoding="utf-8")
                cp = registry.execute("copy_file", {"source": "orig.txt", "destination": "copy.txt"}, perms)
                self.assertTrue(cp["ok"])
                self.assertTrue(cp["verified"])

                dl = registry.execute("delete_file", {"path": "copy.txt"}, perms)
                self.assertTrue(dl["ok"])
                self.assertTrue(dl["verified"])
                self.assertFalse((ws / "copy.txt").exists())

                # Orchestrator updates temporary session state without saving screenshots to personal memory
                session = ComputerSessionState()
                llm = _FakeOrchestratorLLM()
                orch = Orchestrator(
                    client=llm,
                    registry=registry,
                    permissions=perms,
                    system_prompt="You are Rivo.",
                    session_state=session,
                )
                reply = orch.run("Open Calculator")
                self.assertIn("Calculator", reply)
                self.assertEqual(session.active_app, "Calculator")
                self.assertIn("Calculator", session.opened_apps)
                self.assertIn("Calculator", session.format_prompt_context())
            finally:
                browser.close()
                fs_index.close()

    def test_app_categorization_and_permission_denied_ax(self) -> None:
        self.assertEqual(categorize_app("Google Chrome", "com.google.Chrome", ""), "browsers")
        self.assertEqual(categorize_app("OPERATOR", "com.khalid.operator", ""), "ai_assistants")
        self.assertEqual(
            categorize_app("Grammarly for Safari", "com.grammarly.safari.extension", ""),
            "productivity",
        )
        self.assertEqual(categorize_app("Figma", "com.figma.Desktop", ""), "design")
        self.assertEqual(categorize_app("Visual Studio Code", "com.microsoft.VSCode", ""), "development")

        with tempfile.TemporaryDirectory() as tmp:
            native = _FakeNative(ax_granted=False, screen_granted=False)
            perception = PerceptionEngine(Path(tmp), native=native)
            status = perception.check_permissions()
            self.assertFalse(status["accessibility"])
            self.assertFalse(status["screen_recording"])
            self.assertEqual(len(status["remediation"]), 2)
            with self.assertRaises(NativeError) as ctx:
                perception.inspect_accessibility_tree()
            self.assertEqual(ctx.exception.code, "permission_required")

            app_ctrl = ApplicationController(perception, DesktopController(native=native))
            res = app_ctrl.open_and_verify("Calculator")
            self.assertTrue(res["verified"])


if __name__ == "__main__":
    unittest.main()
