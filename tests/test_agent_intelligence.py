import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.agent.context import ConversationBuffer, compact_tool_outcome
from app.agent.orchestrator import Orchestrator
from app.computer.native import NativeError
from app.computer.perception import PerceptionEngine
from app.computer.session_state import ComputerSessionState
from app.llm.profiles import get_profile
from app.llm.schemas import ExecutionPlan, PlanStep
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry, ToolSpec
from app.tools.router import ToolRouter


class _DemoPathArgs(BaseModel):
    path: str = Field(..., min_length=1)


class _DemoAppArgs(BaseModel):
    app_name: str = Field(..., min_length=1)


class _EmptyArgs(BaseModel):
    pass


class _DiscoverArgs(BaseModel):
    query: str = Field(..., min_length=1)


class _MultiTurnFakeLLM:
    model = "fake-4b"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.turn = 0

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"messages": list(messages), "tools": [t["function"]["name"] for t in (tools or [])]})
        self.turn += 1
        if self.turn == 1:
            return {"role": "assistant", "content": "Found notes.txt in workspace."}
        # Second turn: verify prior turn is present in messages
        return {"role": "assistant", "content": "Read notes.txt based on prior turn."}


class _DiscoverAndUseLLM:
    model = "fake-4b"

    def __init__(self) -> None:
        self.step = 0
        self.tool_lists: list[list[str]] = []

    def chat_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        think: bool | None = None,
        format: str | dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.tool_lists.append([t["function"]["name"] for t in (tools or [])])
        self.step += 1
        if self.step == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "discover_tools", "arguments": {"query": "wifi"}}}],
            }
        if self.step == 2:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "scan_wifi_networks", "arguments": {}}}],
            }
        return {"role": "assistant", "content": "Scanned Wi-Fi networks after dynamic discovery."}


class _FakePlanner:
    def __init__(self) -> None:
        self.replan_called = False

    def create_plan(self, goal: str) -> ExecutionPlan:
        return ExecutionPlan(
            goal=goal,
            steps=[
                PlanStep(step_number=1, action="Read missing file", tool="filesystem", requires_approval=False),
                PlanStep(step_number=2, action="Summarize", tool="none", requires_approval=False),
            ],
            summary="Read and summarize.",
        )

    def replan(self, goal: str, *, completed_steps: list[str], failure_reason: str) -> ExecutionPlan:
        self.replan_called = True
        return ExecutionPlan(
            goal=goal,
            steps=[PlanStep(step_number=1, action="Report file missing cleanly", tool="none", requires_approval=False)],
            summary="Recovered after missing file.",
        )


class _ReplanLLM:
    model = "fake-4b"

    def __init__(self) -> None:
        self.step = 0
        self.saw_revised_plan = False

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.step += 1
        if self.step == 1:
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "missing.txt"}}}],
            }
        if any("Revised plan after error" in str(m.get("content", "")) for m in messages):
            self.saw_revised_plan = True
        return {"role": "assistant", "content": "missing.txt does not exist."}


class _MockNativeForGrounding:
    def __init__(self, *, ax_available: bool) -> None:
        self.ax_available = ax_available

    def call(self, command: str, params: dict[str, Any] | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
        if command == "status":
            return {"ok": True, "display": {"scale": 2.0, "width_points": 1710, "height_points": 1112}}
        if command == "find":
            if not self.ax_available:
                raise NativeError("Accessibility permission required.", code="permission_required")
            return {
                "ok": True,
                "matches": [
                    {
                        "id": "w0.2.1",
                        "role": "AXButton",
                        "title": "Learn more",
                        "frame": {"x": 100, "y": 200, "width": 80, "height": 30},
                        "actions": ["AXPress"],
                    }
                ],
            }
        if command == "ocr":
            return {
                "ok": True,
                "image_width": 2560,
                "image_height": 1600,
                "lines": [
                    {
                        "text": "Learn more",
                        "confidence": 0.99,
                        "box_px": {"x": 1000, "y": 800, "width": 200, "height": 40},
                    }
                ],
            }
        raise NativeError(f"Unexpected command {command}")


class TestAgentIntelligenceUpgrades(unittest.TestCase):
    def test_inference_profiles_and_adaptive_think(self) -> None:
        tc = get_profile("tool_call")
        self.assertLessEqual(tc.temperature, 0.15)
        self.assertFalse(tc.think)
        rec_off = get_profile("recovery", adaptive_think=False)
        rec_on = get_profile("recovery", adaptive_think=True)
        self.assertFalse(rec_off.think)
        self.assertTrue(rec_on.think)

    def test_alias_auto_repair_and_concise_validation_error(self) -> None:
        reg = ToolRegistry()
        reg.register(ToolSpec(name="read_file", description="Read", args_model=_DemoPathArgs, handler=lambda path: path, risk_level="safe"))
        reg.register(ToolSpec(name="focus_window", description="Focus", args_model=_DemoAppArgs, handler=lambda app_name: app_name, risk_level="safe"))
        perms = PermissionChecker(mode="auto")

        # Auto-repairs 'file' -> 'path' and 'app' -> 'app_name'
        r1 = reg.execute("read_file", {"file": "notes.txt"}, perms)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["result"], "notes.txt")

        r2 = reg.execute("focus_window", {"app": "Calculator"}, perms)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["result"], "Calculator")

        # Missing required arg produces crisp 1-line error with expected schema
        bad = reg.execute("focus_window", {}, perms)
        self.assertFalse(bad["ok"])
        self.assertIn("app_name*", bad["error"])
        self.assertLess(len(bad["error"]), 240)

    def test_tool_router_prunes_and_expands_via_discover_tools(self) -> None:
        reg = ToolRegistry()
        # Register 20 dummy tools across domains to trigger pruning
        dummy_names = [
            "list_directory", "read_file", "search_files", "create_directory", "create_file",
            "copy_file", "move_file", "delete_file", "browser_navigate", "browser_search",
            "browser_read_page", "browser_click", "browser_screenshot", "ping_host",
            "get_network_info", "scan_wifi_networks", "get_system_info", "list_applications",
            "recall_memory", "save_memory",
        ]
        for name in dummy_names:
            reg.register(
                ToolSpec(
                    name=name,
                    description=f"Tool {name.replace('_', ' ')}",
                    args_model=_EmptyArgs,
                    handler=lambda n=name: f"ran {n}",
                    risk_level="safe",
                )
            )
        router = ToolRouter(reg, max_tools=10)
        reg.register(
            ToolSpec(
                name="discover_tools",
                description="Find more tools",
                args_model=_DiscoverArgs,
                handler=lambda query: router.search_tools(query, limit=5),
                risk_level="safe",
            )
        )

        # Filesystem query gets <= 10 tools and excludes Wi-Fi tools initially
        fs_routed = router.route("List files in my workspace folder")
        self.assertLessEqual(len(fs_routed), 10)
        self.assertIn("list_directory", fs_routed)
        self.assertNotIn("scan_wifi_networks", fs_routed)

        # Arabic query routes cleanly too
        ar_routed = router.route("اقرا ملف في الفولدر")
        self.assertIn("read_file", ar_routed)

        # Mid-loop discover_tools dynamically attaches scan_wifi_networks for step 2
        llm = _DiscoverAndUseLLM()
        orch = Orchestrator(
            client=llm,
            registry=reg,
            permissions=PermissionChecker(mode="auto"),
            system_prompt="You are Rivo.",
            tool_router=router,
        )
        ans = orch.run("Check something unusual in workspace")
        self.assertIn("Wi-Fi", ans)
        self.assertNotIn("scan_wifi_networks", llm.tool_lists[0])
        self.assertIn("scan_wifi_networks", llm.tool_lists[1])

    def test_multi_turn_conversation_and_compactor(self) -> None:
        buf = ConversationBuffer(max_turns=3, max_total_chars=2000)
        buf.add_turn("List workspace", "notes.txt, plan.md", tools_summary="list_directory")
        msgs = buf.to_messages()
        self.assertEqual(len(msgs), 2)
        self.assertIn("notes.txt", msgs[1]["content"])

        # Huge outcome compacts safely below budget
        huge = {"ok": True, "result": {"apps": [f"App_{i}" for i in range(200)], "body": "x" * 10_000}}
        compacted = compact_tool_outcome(huge, max_chars=2_000)
        self.assertLessEqual(len(compacted), 2_100)
        parsed = json.loads(compacted)
        self.assertTrue(parsed["ok"])

        # Multi-turn Orchestrator remembers Turn 1 on Turn 2 and resets cleanly
        reg = ToolRegistry()
        llm = _MultiTurnFakeLLM()
        orch = Orchestrator(
            client=llm,
            registry=reg,
            permissions=PermissionChecker(mode="auto"),
            system_prompt="You are Rivo.",
        )
        orch.run("List workspace files")
        orch.run("Now read the first one")
        turn2_contents = " ".join(str(m.get("content", "")) for m in llm.calls[1]["messages"])
        self.assertIn("Found notes.txt in workspace", turn2_contents)
        orch.reset_conversation()
        self.assertEqual(len(orch.conversation), 0)

    def test_dynamic_replan_and_telemetry_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp) / "rivo.db")
            try:
                reg = ToolRegistry()

                def _fail_read(path: str) -> str:
                    raise FileNotFoundError(f"File not found: '{path}'.")

                reg.register(ToolSpec(name="read_file", description="Read", args_model=_DemoPathArgs, handler=_fail_read, risk_level="safe"))
                planner = _FakePlanner()
                llm = _ReplanLLM()
                orch = Orchestrator(
                    client=llm,
                    registry=reg,
                    permissions=PermissionChecker(mode="auto"),
                    system_prompt="You are Rivo.",
                    planner=planner,  # type: ignore[arg-type]
                    store=store,
                )
                orch.run("First read missing.txt and then summarize it")
                self.assertTrue(planner.replan_called)
                self.assertTrue(llm.saw_revised_plan)

                recent = store.get_recent_tasks(limit=1)
                self.assertEqual(recent[0]["tools_total"], 1)
                self.assertEqual(recent[0]["tools_routed"], 1)
            finally:
                store.close()

    def test_hybrid_grounding_ax_and_retina_ocr_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            shot = ws / "screen.png"
            shot.write_bytes(b"PNG")

            # Tier 1: Accessibility succeeds -> center of (100, 200, 80, 30) = (140.0, 215.0)
            p_ax = PerceptionEngine(ws, native=_MockNativeForGrounding(ax_available=True))
            g1 = p_ax.ground_target("Learn more")
            self.assertTrue(g1["found"])
            self.assertEqual(g1["method"], "accessibility")
            self.assertEqual(g1["center_points"], {"x": 140.0, "y": 215.0})

            # Tier 2: AX denied -> Vision OCR falls back and scales box_px (1000,800,200,40) / 2.0 -> (550.0, 410.0)
            p_ocr = PerceptionEngine(ws, native=_MockNativeForGrounding(ax_available=False))
            g2 = p_ocr.ground_target("Learn more", image_path="screen.png")
            self.assertTrue(g2["found"])
            self.assertEqual(g2["method"], "vision_ocr")
            self.assertEqual(g2["center_points"], {"x": 550.0, "y": 410.0})


if __name__ == "__main__":
    unittest.main()
