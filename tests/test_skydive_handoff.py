import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from app.agent.orchestrator import Orchestrator
from app.computer.controllers import BrowserController, DesktopController
from app.computer.fs_index import FilesystemIndex
from app.computer.handoff import HandoffController
from app.computer.native import NativeError
from app.computer.perception import PerceptionEngine
from app.security.permissions import PermissionChecker
from app.tools.computer import register_computer_tools
from app.tools.registry import ToolRegistry
from app.voice.commands import detect_handoff_command


class _SkyDiveMockNative:
    def __init__(self, *, ax_available: bool = True) -> None:
        self.ax_available = ax_available
        self.pressed_ids: list[str] = []
        self.clicked_coords: list[tuple[float, float]] = []

    def call(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        p = params or {}
        if command == "status":
            return {"ok": True, "display": {"scale": 2.0, "width_points": 1710, "height_points": 1112}}
        if command == "frontmost":
            return {
                "ok": True,
                "app": {"name": "Notes", "pid": 42, "active": True},
                "window_title": "Project Plan",
            }
        if command == "activate":
            return {"ok": True, "frontmost": {"name": p.get("app", "Notes")}}
        if command == "find":
            if not self.ax_available:
                raise NativeError("Accessibility permission required.", code="permission_required")
            return {
                "ok": True,
                "matches": [
                    {
                        "id": "w0.1.3",
                        "role": "AXButton",
                        "title": p.get("query", "Save"),
                        "frame": {"x": 300, "y": 120, "width": 90, "height": 32},
                        "actions": ["AXPress"],
                    }
                ],
            }
        if command == "press":
            self.pressed_ids.append(str(p.get("id", "")))
            return {"ok": True, "action": "AXPress", "element": {"id": p.get("id")}}
        if command == "click":
            self.clicked_coords.append((float(p["x"]), float(p["y"])))
            return {"ok": True, "x": p["x"], "y": p["y"]}
        raise NativeError(f"Unsupported mock command: {command}")


class _RedirectAwareLLM:
    model = "fake-skydive-4b"

    def __init__(self, handoff: HandoffController) -> None:
        self.handoff = handoff
        self.step = 0
        self.seen_redirect = False
        self.seen_frontmost_context = False

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.step += 1
        joined = "\n".join(str(m.get("content", "")) for m in messages)
        if "Live desktop focus right now: App=Notes | Window: Project Plan" in joined:
            self.seen_frontmost_context = True
        if not self.seen_redirect and "[LIVE VOICE REDIRECT]: Actually highlight the button instead of clicking" in joined:
            self.seen_redirect = True
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": "annotate_screen",
                            "arguments": {"label": "Here is the Save button", "x": 345, "y": 136},
                        }
                    }
                ],
            }
        if self.step == 1:
            # Simulate user speaking a live mid-action redirection during step 1
            self.handoff.inject_redirect("Actually highlight the button instead of clicking")
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "get_active_window", "arguments": {}}}],
            }
        return {"role": "assistant", "content": "Highlighted the Save button per your live redirect."}


class TestSkyDiveVoiceHandoff(unittest.TestCase):
    def test_bilingual_handoff_voice_commands(self) -> None:
        self.assertEqual(detect_handoff_command("take over"), "takeover")
        self.assertEqual(detect_handoff_command("Pause please"), "takeover")
        self.assertEqual(detect_handoff_command("استنى"), "takeover")
        self.assertEqual(detect_handoff_command("continue"), "resume")
        self.assertEqual(detect_handoff_command("your turn"), "resume")
        self.assertEqual(detect_handoff_command("كمل"), "resume")
        self.assertEqual(detect_handoff_command("cancel task"), "cancel")
        self.assertEqual(detect_handoff_command("الغي"), "cancel")
        self.assertIsNone(detect_handoff_command("actually put the legend on the right side of the chart"))

    def test_mouse_takeover_ignores_agent_moves_and_detects_human_move(self) -> None:
        transitions: list[tuple[str, str]] = []
        hc = HandoffController(
            on_state_change=lambda st, r: transitions.append((st, r)),
            mouse_takeover_px=50.0,
            agent_move_grace_s=0.05,
        )
        hc.begin_agent_control("Click button")
        self.assertEqual(hc.state, "agent_acting")

        # Moving mouse while LLM is thinking (BEFORE Rivo moves cursor) must NOT falsely pause!
        time.sleep(0.06)
        self.assertFalse(hc.check_human_mouse_takeover(900, 500))
        self.assertEqual(hc.state, "agent_acting")

        # Rivo's own cursor move within grace window must NOT trigger takeover
        hc.mark_agent_cursor_move(400, 300)
        self.assertFalse(hc.check_human_mouse_takeover(405, 302))
        self.assertEqual(hc.state, "agent_acting")

        # After grace period, a large physical human mouse move pauses Rivo immediately
        time.sleep(0.06)
        self.assertTrue(hc.check_human_mouse_takeover(520, 300))
        self.assertEqual(hc.state, "paused_human")

        # Hand back resumes cleanly
        self.assertTrue(hc.resume_agent_control("Continue now"))
        self.assertEqual(hc.state, "agent_acting")
        self.assertEqual(hc.pop_redirects(), ["Continue now"])

    def test_desktop_first_routing_and_repeat_success_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            native = _SkyDiveMockNative(ax_available=True)
            perception = PerceptionEngine(ws, native=native)
            desktop = DesktopController(native=native)
            browser = BrowserController(ws, headless=True)
            fs_index = FilesystemIndex(root / "rivo.db", authorized_roots=[ws])
            handoff = HandoffController()
            try:
                from app.tools.router import ToolRouter

                reg = ToolRegistry()
                register_computer_tools(
                    reg,
                    workspace_root=ws,
                    perception=perception,
                    desktop=desktop,
                    browser=browser,
                    fs_index=fs_index,
                    handoff=handoff,
                )
                router = ToolRouter(reg, max_tools=12)

                # Real app & handoff requests route desktop tools, NEVER invisible headless browser_navigate!
                discord_tools = router.route("Go to Discord and open a chat then send hi")
                self.assertIn("focus_window", discord_tools)
                self.assertIn("click_on_screen", discord_tools)
                self.assertNotIn("browser_navigate", discord_tools)

                handoff_tools = router.route("OK run the hand off")
                self.assertIn("check_computer_permissions", handoff_tools)
                self.assertNotIn("request_human_handoff", handoff_tools)
                self.assertNotIn("browser_navigate", handoff_tools)

                login_tools = router.route("Sign in with password and 2fa")
                self.assertIn("request_human_handoff", login_tools)

                # Conversational misuse of request_human_handoff is rejected cleanly (never freezes!)
                perms = PermissionChecker(mode="autonomous")
                misuse_out = reg.execute(
                    "request_human_handoff",
                    {
                        "reason": (
                            "System permissions verified (Accessibility and Screen Recording enabled). "
                            "Ready to assist with tasks on your screen. What would you like me to do?"
                        )
                    },
                    perms,
                )
                self.assertFalse(misuse_out["ok"])
                self.assertIn("plain text", misuse_out["error"].lower())

                # Legitimate login blocker pauses until resumed
                handoff.begin_agent_control("Sign in flow")
                res_holder: list[dict[str, Any]] = []

                def _run_handoff_tool() -> None:
                    res_holder.append(
                        reg.execute("request_human_handoff", {"reason": "Sign in to account"}, perms)
                    )

                t = threading.Thread(target=_run_handoff_tool)
                t.start()
                time.sleep(0.08)
                self.assertEqual(handoff.state, "paused_human")
                handoff.resume_agent_control()
                t.join(timeout=2.0)
                self.assertTrue(res_holder[0]["ok"])
                self.assertTrue(res_holder[0]["result"]["resumed"])

                # Universal repeat-call loop guard stops repeated identical ok=True tool calls
                class _RepeatingLLM:
                    model = "fake-loop"
                    def __init__(self) -> None:
                        self.seen_guard = False
                        self.n = 0
                    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
                        self.n += 1
                        if any("loop_guard_blocked" in str(m.get("content", "")) for m in messages):
                            self.seen_guard = True
                            return {"role": "assistant", "content": "Stopped repeating."}
                        return {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{"function": {"name": "get_active_window", "arguments": {}}}],
                        }

                loop_llm = _RepeatingLLM()
                orch = Orchestrator(
                    client=loop_llm,
                    registry=reg,
                    permissions=perms,
                    system_prompt="You are Rivo.",
                    max_steps=6,
                )
                ans = orch.run("Check window")
                self.assertTrue(loop_llm.seen_guard)
                self.assertIn("Stopped repeating", ans)
            finally:
                browser.close()
                fs_index.close()

    def test_threaded_pause_and_resume_handoff(self) -> None:
        hc = HandoffController()
        hc.begin_agent_control("Demo")
        hc.human_takeover("User typing password")

        resumed_ok: list[bool] = []

        def _worker() -> None:
            resumed_ok.append(hc.wait_if_paused(timeout_s=5.0))

        t = threading.Thread(target=_worker)
        t.start()
        time.sleep(0.08)
        self.assertTrue(t.is_alive())  # cleanly blocked while human has control

        hc.resume_agent_control()
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(resumed_ok, [True])

    def test_click_on_screen_annotate_and_live_mid_action_redirect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()

            native = _SkyDiveMockNative(ax_available=True)
            perception = PerceptionEngine(ws, native=native)
            desktop = DesktopController(native=native)
            browser = BrowserController(ws, headless=True)
            fs_index = FilesystemIndex(root / "rivo.db", authorized_roots=[ws])
            handoff = HandoffController()
            overlay_events: list[dict[str, Any]] = []
            agent_events: list[dict[str, Any]] = []

            try:
                reg = ToolRegistry()
                register_computer_tools(
                    reg,
                    workspace_root=ws,
                    perception=perception,
                    desktop=desktop,
                    browser=browser,
                    fs_index=fs_index,
                    handoff=handoff,
                    on_overlay=lambda ev: overlay_events.append(ev),
                )
                perms = PermissionChecker(mode="autonomous")

                # 1. click_on_screen grounds via AX, emits overlay highlight, marks cursor, presses AXPress
                click_out = reg.execute("click_on_screen", {"target": "Save", "app_name": "Notes"}, perms)
                self.assertTrue(click_out["ok"])
                self.assertEqual(click_out["result"]["method"], "accessibility")
                self.assertEqual(native.pressed_ids, ["w0.1.3"])
                self.assertEqual(len(overlay_events), 1)
                self.assertEqual(overlay_events[0]["label"], "Clicking 'Save'")

                # 2. Orchestrator captures live frontmost window AND obeys live mid-action voice redirect
                llm = _RedirectAwareLLM(handoff)
                orch = Orchestrator(
                    client=llm,
                    registry=reg,
                    permissions=perms,
                    system_prompt="You are Rivo.",
                    handoff=handoff,
                    perception=perception,
                    on_event=lambda ev: agent_events.append(ev),
                )
                reply = orch.run("Click the Save button in Notes")
                self.assertIn("Highlighted", reply)
                self.assertTrue(llm.seen_frontmost_context)
                self.assertTrue(llm.seen_redirect)
                self.assertEqual(handoff.state, "idle")
                self.assertTrue(any(e.get("type") == "redirect" for e in agent_events))
                self.assertTrue(any(ev.get("label") == "Here is the Save button" for ev in overlay_events))
            finally:
                browser.close()
                fs_index.close()

    def test_self_window_detection_focus_guard_recall_cap_and_handoff_fast_path(self) -> None:
        from pydantic import BaseModel

        from app.tools.registry import ToolSpec
        from app.voice.fast_path import try_instant_command

        class _RivoSelfMockNative:
            def call(
                self,
                command: str,
                params: dict[str, Any] | None = None,
                *,
                timeout: float = 15.0,
            ) -> dict[str, Any]:
                if command == "status":
                    return {
                        "ok": True,
                        "accessibility": True,
                        "screen_recording": True,
                        "display": {"scale": 2.0, "width_points": 1710, "height_points": 1112},
                    }
                if command == "frontmost":
                    return {
                        "ok": True,
                        "app": {"name": "Python", "bundle_id": "org.python.python", "pid": 99999, "active": True},
                        "window_title": "Rivo Voice HUD",
                    }
                if command == "windows":
                    return {
                        "ok": True,
                        "windows": [
                            {"app": "Python", "title": "Rivo Voice HUD", "window_id": 1},
                            {"app": "Discord", "title": "#general", "window_id": 2},
                        ],
                    }
                raise NativeError(f"Unsupported: {command}")

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            native = _RivoSelfMockNative()
            perception = PerceptionEngine(ws, native=native)
            desktop = DesktopController(native=native)

            # 1. Self-window detection identifies Rivo HUD and finds Discord behind it
            front = perception.get_active_window()
            self.assertTrue(front.get("is_rivo_self"))
            self.assertEqual(front["target_app_behind_rivo"]["app"], "Discord")

            # 2. Refusing to focus Python/Rivo itself
            with self.assertRaises(ValueError):
                desktop.focus_window("Python")
            with self.assertRaises(ValueError):
                desktop.focus_window("Rivo")

            # 3. Deterministic instant readiness check (0 LLM tokens!)
            for phrase in ("OK can you check now", "OK can you use a handoff"):
                fast = try_instant_command(phrase, perception=perception)
                self.assertIsNotNone(fast)
                assert fast is not None
                self.assertEqual(fast["action"], "instant_handoff_check")
                self.assertIn("ready", fast["answer"].lower())
                self.assertIn("Discord", fast["answer"])

            # Concrete task MUST NOT be caught by readiness fast-path
            self.assertIsNone(
                try_instant_command("use handoff to open Discord and click Settings", perception=perception)
            )

            # 4. Per-tool cap stops varied recall_memory hallucination spam AND emits visible monitor events
            class _QueryArgs(BaseModel):
                query: str

            reg = ToolRegistry()
            reg.register(
                ToolSpec(
                    name="recall_memory",
                    description="Recall memory",
                    args_model=_QueryArgs,
                    handler=lambda query: [{"query": query}],
                    risk_level="safe",
                )
            )
            monitor_events: list[dict[str, Any]] = []

            class _SpammyMemoryLLM:
                model = "fake-spam"
                def __init__(self) -> None:
                    self.n = 0
                def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
                    self.n += 1
                    if any("loop_guard_blocked" in str(m.get("content", "")) for m in messages):
                        return {"role": "assistant", "content": "Done without spamming memory."}
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "recall_memory", "arguments": {"query": f"random topic {self.n}"}}}
                        ],
                    }

            orch = Orchestrator(
                client=_SpammyMemoryLLM(),
                registry=reg,
                permissions=PermissionChecker(mode="autonomous"),
                system_prompt="SYS",
                on_event=monitor_events.append,
                max_steps=8,
            )
            ans = orch.run("Check now")
            self.assertEqual(ans, "Done without spamming memory.")
            blocked_events = [
                e for e in monitor_events
                if e.get("type") == "tool_result" and (e.get("outcome") or {}).get("decision") == "loop_guard_blocked"
            ]
            self.assertEqual(len(blocked_events), 1)
            self.assertEqual(blocked_events[0]["step"], 3)


if __name__ == "__main__":
    unittest.main()
