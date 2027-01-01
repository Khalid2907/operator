"""Phase 1 agent-core regression tests: permissions, previews, receipts, budgets, trace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.agent.orchestrator import Orchestrator
from app.agent.receipts import ActionReceipt
from app.llm.profiles import InferenceProfile
from app.llm.provider import OllamaProvider
from app.security.permissions import PermissionChecker
from app.storage.database import TaskStore
from app.tools.registry import ToolRegistry, ToolSpec


class _NoArgs(BaseModel):
    value: str = ""


class _FakeClient:
    model = "fake-model"

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.calls = 0

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        if self.replies:
            return self.replies.pop(0)
        return {"role": "assistant", "content": "done"}


class _FakeProvider:
    model = "provider-model"

    def __init__(self, replies: list[dict[str, Any]], metrics: dict[str, Any] | None = None) -> None:
        self.replies = list(replies)
        self.metrics = metrics or {"prompt_tokens": 5, "eval_tokens": 7, "tokens_per_sec": 12.5}
        self.calls: list[dict[str, Any]] = []

    def capabilities(self) -> dict[str, bool]:
        return {"tools": True, "streaming": True, "profiles": True}

    def chat_with_profile(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        profile: InferenceProfile,
        model: str | None = None,
        on_token: Any = None,
    ) -> dict[str, Any]:
        self.calls.append({"messages": list(messages), "tools": tools, "profile": profile, "model": model})
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "done"}

    def last_metrics_dict(self) -> dict[str, Any] | None:
        return dict(self.metrics)


def _tool_call(name: str, arguments: dict[str, Any], call_id: str = "c1") -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": call_id, "function": {"name": name, "arguments": arguments}}],
    }


def test_capability_forces_fresh_approval_even_autonomous_and_trusted() -> None:
    reg = ToolRegistry()
    prompts: list[str] = []

    def handler(_tool: str, _args: dict[str, Any]) -> bool:
        prompts.append("asked")
        return True

    def send(**_kwargs: Any) -> dict[str, Any]:
        return {"sent": True}

    reg.register(
        ToolSpec(
            name="send_email_like",
            description="test send",
            args_model=_NoArgs,
            handler=send,
            risk_level="safe",
            capabilities=("external_send",),
        )
    )
    checker = PermissionChecker(approval_handler=handler, mode="autonomous")
    checker.trust_tool("send_email_like")
    out = reg.execute("send_email_like", {"value": "hello"}, checker)
    assert out["ok"] is True
    assert out["decision"] == "user_approved"
    assert prompts == ["asked"]
    assert "external_send" in out["capabilities"]


def test_approval_digest_binds_arguments_and_preview() -> None:
    checker = PermissionChecker(approval_handler=lambda _t, _a: False, mode="assisted")
    d1 = checker.check(
        "browser_fill",
        "approval_required",
        {"selector": "#q", "text": "one", "submit": True},
        capabilities=("browser_control", "external_submit"),
        preview={"action": "fill + submit", "text": "one"},
    )
    d2 = checker.check(
        "browser_fill",
        "approval_required",
        {"selector": "#q", "text": "two", "submit": True},
        capabilities=("browser_control", "external_submit"),
        preview={"action": "fill + submit", "text": "two"},
    )
    assert d1.approval_digest != d2.approval_digest
    assert d1.preview["text"] == "one"
    assert d1.decision == "user_denied"


def test_command_line_semantic_risk_gate_cannot_bypass_autonomy() -> None:
    seen: list[str] = []
    checker = PermissionChecker(approval_handler=lambda t, _a: (seen.append(t), False)[1], mode="autonomous")
    for cmd in ('click "Send"', "press cmd+q\nwait 100", 'type "buy now"'):
        out = checker.check(
            "execute_command_line",
            "approval_required",
            {"command_line": cmd},
            category="input_control",
            capabilities=("ui_control",),
        )
        assert out.decision == "user_denied", cmd
    assert len(seen) == 3


def test_unverified_consequential_action_is_reported_honestly() -> None:
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            name="risky_click",
            description="click without verifier",
            args_model=_NoArgs,
            handler=lambda **_: {"clicked": True},
            risk_level="approval_required",
            capabilities=("ui_control",),
        )
    )
    checker = PermissionChecker(approval_handler=lambda _t, _a: True, mode="autonomous")
    client = _FakeClient([_tool_call("risky_click", {"value": "ok"}), {"role": "assistant", "content": "Clicked it."}])
    events: list[dict[str, Any]] = []
    orch = Orchestrator(client=client, registry=reg, permissions=checker, system_prompt="s", on_event=events.append)
    answer = orch.run("click the thing")
    assert "Verification note" in answer
    ver = [e for e in events if e.get("type") == "verification"][-1]
    assert ver["unverified_actions"] == 1
    assert ver["all_verified"] is False
    outcomes = [e for e in events if e.get("type") == "tool_result"]
    receipt = outcomes[-1]["outcome"]["receipt"]
    assert ActionReceipt(**receipt).status == "unverified"


def test_orchestrator_uses_provider_adapter_and_metrics() -> None:
    reg = ToolRegistry()
    provider = _FakeProvider(
        [
            {"role": "assistant", "content": "Hello from provider."},
        ]
    )
    orch = Orchestrator(
        client=_FakeClient([]),
        provider=provider,
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="s",
    )
    answer = orch.run("say hello")
    assert answer == "Hello from provider."
    assert provider.calls
    assert provider.calls[0]["profile"].name == "tool_call"
    assert orch.last_run_metrics["prompt_tokens"] == 5
    assert orch.last_run_metrics["eval_tokens"] == 7
    assert orch.last_run_metrics["tokens_per_sec"] == 12.5


def test_trace_records_stages_and_redacts_secrets() -> None:
    reg = ToolRegistry()

    def echo(args: dict[str, Any]) -> str:
        return f"token={args['value']}"

    reg.register(
        ToolSpec(
            name="echo_secret",
            description="echo",
            args_model=_NoArgs,
            handler=echo,
            risk_level="safe",
            read_only=True,
        )
    )
    checker = PermissionChecker(mode="balanced")
    client = _FakeClient([_tool_call("echo_secret", {"value": "super-secret-value-123"}), {"role": "assistant", "content": "ok"}])
    orch = Orchestrator(client=client, registry=reg, permissions=checker, system_prompt="s")
    secret = "super-secret-value-123"
    orch.redactor.register_secret(secret)
    orch.run(f"echo {secret}")
    trace = orch.last_trace
    assert trace is not None
    summary = trace.summary()
    assert summary["status"] == "completed"
    assert {"act", "observe", "verify", "finalize"} <= set(summary["stages"])
    serialized = str(trace.to_dict())
    assert secret not in serialized
    assert "REDACTED" in serialized


def test_deadline_budget_stops_before_model_call(tmp_path: Path) -> None:
    reg = ToolRegistry()
    store = TaskStore(tmp_path / "tasks.db")
    client = _FakeClient([{"role": "assistant", "content": "should not run"}])
    orch = Orchestrator(
        client=client,
        registry=reg,
        permissions=PermissionChecker(mode="balanced"),
        system_prompt="s",
        store=store,
        deadline_seconds=0.000001,
    )
    answer = orch.run("anything")
    assert "deadline" in answer.lower()
    assert client.calls == 0
    recent = store.get_recent_tasks()
    assert recent[0]["status"] == "budget_exceeded"
    assert orch.last_run_metrics["steps"] == 0
    store.close()


def test_ollama_provider_adapter_wraps_client() -> None:
    class _MiniOllama:
        model = "qwen3.5:4b"

        def __init__(self) -> None:
            self.last_metrics = None
            self.kwargs: dict[str, Any] = {}

        def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            self.kwargs = kwargs
            return {"role": "assistant", "content": "hi"}

    raw = _MiniOllama()
    provider = OllamaProvider(raw)  # type: ignore[arg-type]
    assert provider.capabilities()["tools"] is True
    profile = InferenceProfile(name="conversational", temperature=0.2, top_p=0.9, repeat_penalty=1.0, num_ctx=2048, think=False)
    provider.chat_with_profile([{"role": "user", "content": "hi"}], tools=None, profile=profile)
    assert raw.kwargs["model"] == "qwen3.5:4b"
    assert provider.last_metrics_dict() is None
