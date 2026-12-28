import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import BaseModel

from app.agent.orchestrator import Orchestrator
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.filesystem import _resolve_safe_path, register_filesystem_tools
from app.tools.registry import ToolRegistry, ToolSpec


class EmptyArgs(BaseModel):
    pass


class FakeClient:
    """Scripted stand-in for OllamaClient so tests run offline in milliseconds."""

    def __init__(self, replies: list[dict]) -> None:
        self.model = "fake-model"
        self._replies = list(replies)
        self.calls = 0

    def chat_messages(self, messages, *, think=None, format=None, tools=None):
        self.calls += 1
        return self._replies.pop(0)


class TestSecurityAndFilesystem(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "notes.txt").write_text("hello", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_blocks_parent_traversal(self) -> None:
        with self.assertRaises(PermissionError):
            _resolve_safe_path("../../.zshrc", self.root)

    def test_blocks_absolute_escape(self) -> None:
        with self.assertRaises(PermissionError):
            _resolve_safe_path("/etc/passwd", self.root)

    def test_allows_nested_workspace_path(self) -> None:
        target = _resolve_safe_path("sub/file.txt", self.root)
        self.assertTrue(target.is_relative_to(self.root.resolve()))

    def test_blocked_symlink_escape(self) -> None:
        outside = Path(self.tmp.name) / "secret.txt"
        outside.write_text("top secret", encoding="utf-8")
        link = self.root / "evil_link.txt"
        link.symlink_to(outside)
        with self.assertRaises(PermissionError):
            _resolve_safe_path("evil_link.txt", self.root)


class TestPermissionsAndRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.permissions = PermissionChecker()
        self.registry = ToolRegistry()

    def test_safe_tool_auto_allowed(self) -> None:
        self.registry.register(
            ToolSpec(
                name="ping",
                description="Return pong.",
                args_model=EmptyArgs,
                handler=lambda: "pong",
                risk_level="safe",
            )
        )
        out = self.registry.execute("ping", {}, self.permissions)
        self.assertTrue(out["ok"])
        self.assertEqual(out["result"], "pong")
        self.assertEqual(out["decision"], "auto_allowed")
        self.assertIsInstance(out["duration_ms"], int)

    def test_blocked_tool_never_runs(self) -> None:
        called = False

        def dangerous() -> str:
            nonlocal called
            called = True
            return "boom"

        self.registry.register(
            ToolSpec(
                name="shell",
                description="Blocked shell tool.",
                args_model=EmptyArgs,
                handler=dangerous,
                risk_level="blocked",
            )
        )
        out = self.registry.execute("shell", {}, self.permissions)
        self.assertFalse(out["ok"])
        self.assertEqual(out["decision"], "policy_blocked")
        self.assertFalse(called)

    def test_approval_required_denied_and_approved(self) -> None:
        self.registry.register(
            ToolSpec(
                name="risky",
                description="Needs approval.",
                args_model=EmptyArgs,
                handler=lambda: "done",
                risk_level="approval_required",
            )
        )
        with patch("builtins.input", return_value="n"):
            denied = self.registry.execute("risky", {}, self.permissions)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["decision"], "user_denied")

        with patch("builtins.input", return_value="y"):
            approved = self.registry.execute("risky", {}, self.permissions)
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["decision"], "user_approved")

    def test_unknown_tool_returns_error(self) -> None:
        out = self.registry.execute("ghost", {}, self.permissions)
        self.assertFalse(out["ok"])
        self.assertIn("Unknown tool", out["error"])


class TestOrchestratorAndStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name) / "ws"
        self.workspace.mkdir()
        (self.workspace / "a.txt").write_text("alpha", encoding="utf-8")
        self.store = TaskStore(":memory:")
        self.permissions = PermissionChecker()
        self.registry = ToolRegistry()
        register_filesystem_tools(self.registry, self.workspace)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_multi_step_loop_and_audit_log(self) -> None:
        client = FakeClient(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "list_directory", "arguments": {"path": "."}}}
                    ],
                },
                {"role": "assistant", "content": "Found a.txt in workspace."},
            ]
        )
        agent = Orchestrator(
            client=client,
            registry=self.registry,
            permissions=self.permissions,
            system_prompt="You are OPERATOR.",
            store=self.store,
        )
        answer = agent.run("List files")
        self.assertEqual(answer, "Found a.txt in workspace.")

        tasks = self.store.get_recent_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "completed")
        self.assertEqual(tasks[0]["total_steps"], 2)

        events = self.store.get_task_events(tasks[0]["id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["tool_name"], "list_directory")
        self.assertEqual(events[0]["decision"], "auto_allowed")
        self.assertEqual(events[0]["ok"], 1)

    def test_duplicate_failed_call_triggers_loop_guard(self) -> None:
        bad_call = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "read_file", "arguments": {"path": "missing.txt"}}}
            ],
        }
        client = FakeClient(
            [bad_call, bad_call, {"role": "assistant", "content": "File is missing."}]
        )
        agent = Orchestrator(
            client=client,
            registry=self.registry,
            permissions=self.permissions,
            system_prompt="You are OPERATOR.",
            store=self.store,
        )
        agent.run("Read missing.txt")
        events = self.store.get_task_events(self.store.get_recent_tasks()[0]["id"])
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1]["decision"], "loop_guard_blocked")

    def test_max_steps_stops_safely(self) -> None:
        infinite_call = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "list_directory", "arguments": {"path": "."}}}
            ],
        }
        client = FakeClient([infinite_call, infinite_call])
        agent = Orchestrator(
            client=client,
            registry=self.registry,
            permissions=self.permissions,
            system_prompt="You are OPERATOR.",
            store=self.store,
            max_steps=2,
        )
        result = agent.run("Loop forever")
        self.assertIn("Stopped after 2 steps", result)
        self.assertEqual(self.store.get_recent_tasks()[0]["status"], "max_steps")


if __name__ == "__main__":
    unittest.main()
