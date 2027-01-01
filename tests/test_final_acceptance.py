"""Final Product Acceptance Test — End-to-End Autonomous Branding-Client Workflow.

Exercises the complete flagship scenario across Orchestrator, TaskGraph, Filesystem,
Gmail OAuth/REST (mocked HTTP transport), PermissionChecker digest-bound approvals,
VoiceSessionCoordinator interrupt/revision without restarting, VerifiedOutcomeMemoryHook,
SideEffectLedger deduplication, and PySide6 offscreen approval/activity UI.

Note: Live Gmail OAuth requires the user's own Google Cloud Desktop client credentials
(RIVO_GOOGLE_CLIENT_ID). This suite validates the real REST/MIME/OAuth/approval/verify
code paths deterministically against a local fake Google HTTP server and local workspace.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.agent.memory import MemoryManager
from app.agent.orchestrator import Orchestrator
from app.fs.scope import FileScope
from app.fs.transactions import TransactionStore
from app.integrations import (
    GMAIL_SCOPES,
    CalendarService,
    GmailService,
    GoogleOAuthClient,
    GoogleOAuthConfig,
    IntegrationCredentialStore,
)
from app.integrations.http import HttpTransport
from app.llm.schemas import ExecutionPlan, PlanStep
from app.memory.hooks import VerifiedOutcomeMemoryHook
from app.security.permissions import PermissionChecker, action_digest
from app.storage.database import TaskStore
from app.tools.filesystem import register_filesystem_tools
from app.tools.integrations import register_integration_tools
from app.tools.registry import ToolRegistry
from app.ui.activity_panel import ActivityPanel
from app.ui.components import InlineApprovalBanner
from app.voice.coordinator import VoiceSessionCoordinator
from app.voice.personality import VoicePersonality
from tests.test_integrations import FakeGoogleServer


class _ScriptedClient:
    model = "qwen3.5:4b"

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.seen_messages: list[list[dict[str, Any]]] = []

    def chat_messages(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.seen_messages.append(list(messages))
        return self.replies.pop(0) if self.replies else {"role": "assistant", "content": "Done."}


class _ScriptedPlanner:
    def __init__(self, plan: ExecutionPlan) -> None:
        self._plan = plan

    def create_plan(self, goal: str, *, model: str | None = None) -> ExecutionPlan:
        return self._plan.model_copy(deep=True)


def _tc(name: str, args: dict[str, Any], cid: str = "c1") -> dict[str, Any]:
    return {"role": "assistant", "content": "", "tool_calls": [{"id": cid, "function": {"name": name, "arguments": args}}]}


def test_end_to_end_client_branding_workflow_with_voice_revision_and_verified_send(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    # 1. Realistic local branding project workspace
    ws = tmp_path / "workspace"
    proj_dir = ws / "nova_branding"
    proj_dir.mkdir(parents=True)
    (proj_dir / "logo_v3.svg").write_text("<svg>Nova Logo v3</svg>", encoding="utf-8")
    (proj_dir / "palette.json").write_text('{"primary": "#4F46E5", "accent": "#06B6D4"}', encoding="utf-8")
    (proj_dir / "milestone_status.md").write_text(
        "# Nova Branding Status\n- Logo v3: Finalized\n- Color Palette: Finalized\n- Brand Book PDF: Final polish, ready tomorrow\n",
        encoding="utf-8",
    )

    # 2. Connected Gmail stack (mocked HTTP server) + Filesystem + Memory + Durable SQLite TaskStore
    db_path = tmp_path / "rivo_accept.db"
    store = TaskStore(db_path)
    mem = MemoryManager(db_path=db_path, memory_dir=tmp_path / "pm")
    hook = VerifiedOutcomeMemoryHook(mem, enabled=True)
    hook.record_user_correction(
        memory_id="pref_nova_style",
        title="Nova Branding client email style",
        corrected_content="Keep Nova client progress updates warm, clear, and concise.",
        category="preferences",
    )

    server = FakeGoogleServer(account_email="khalid@agency.example")
    cred_store = IntegrationCredentialStore.for_vault(tmp_path / "vault", "google")
    oauth = GoogleOAuthClient(
        GoogleOAuthConfig(client_id="accept-cid"),
        cred_store,
        transport=HttpTransport(server),
    )
    cred_store.save(
        {
            "access_token": "ya29.accept_secret_token_999999",
            "refresh_token": "1//accept_refresh_token_888888",
            "scopes": list(GMAIL_SCOPES),
            "account_email": "khalid@agency.example",
        }
    )
    gmail = GmailService(oauth)
    cal = CalendarService(oauth)

    registry = ToolRegistry()
    scope = FileScope(ws)
    register_filesystem_tools(registry, ws, scope=scope, tx_store=TransactionStore(tmp_path / "tx"))
    register_integration_tools(registry, oauth=oauth, gmail=gmail, calendar=cal)

    # 3. Structured ExecutionPlan for the client branding scenario
    plan = ExecutionPlan(
        goal="Find client branding email, inspect nova_branding folder, prepare progress draft",
        summary="Read client email, inspect local project files, draft reply for approval",
        steps=[
            PlanStep(step_number=1, action="Search client email thread", tool="email", required_tool="gmail_search_threads", requires_approval=False),
            PlanStep(step_number=2, action="Read email conversation", tool="email", required_tool="gmail_read_thread", dependencies=[1], requires_approval=False),
            PlanStep(step_number=3, action="Inspect nova_branding folder", tool="filesystem", required_tool="list_directory", dependencies=[2], requires_approval=False),
            PlanStep(step_number=4, action="Read milestone_status.md", tool="filesystem", required_tool="read_file", dependencies=[3], requires_approval=False),
            PlanStep(step_number=5, action="Draft reply email", tool="email", required_tool="gmail_create_reply_draft", dependencies=[4], requires_approval=False),
        ],
    )

    draft_body_v1 = (
        "Hi Sara,\n\nHere is a detailed progress update on the Nova Branding project:\n"
        "- Logo v3 is finalized (logo_v3.svg)\n"
        "- Color palette tokens are finalized (palette.json)\n"
        "- The Brand Book PDF is in final polish.\n\nBest,\nKhalid"
    )
    client = _ScriptedClient(
        [
            _tc("gmail_search_threads", {"query": "branding", "unanswered_only": True}),
            _tc("gmail_read_thread", {"thread_id": "th_brand_1"}),
            _tc("list_directory", {"path": "nova_branding"}),
            _tc("read_file", {"path": "nova_branding/milestone_status.md"}),
            _tc("gmail_create_reply_draft", {"thread_id": "th_brand_1", "body": draft_body_v1}),
            {
                "role": "assistant",
                "content": (
                    "I found Sara's email about the Nova Branding project, checked your `nova_branding/` files, "
                    "and prepared a reply draft (not sent yet). Review the preview before sending."
                ),
            },
        ]
    )

    ui_panel = ActivityPanel()
    ui_panel.begin_task("Client branding email & progress update")
    events: list[dict[str, Any]] = []

    def _on_event(ev: dict[str, Any]) -> None:
        events.append(ev)
        if ev.get("type") == "plan_progress":
            ui_panel.update_plan_progress(ev)
        elif ev.get("type") == "tool_call":
            ui_panel.add_tool_call(int(ev.get("step", 0)), str(ev.get("tool", "")), dict(ev.get("args") or {}))
        elif ev.get("type") == "tool_result":
            ui_panel.update_tool_result(str(ev.get("tool", "")), dict(ev.get("outcome") or {}))
        elif ev.get("type") == "verification":
            ui_panel.set_verification(ev)

    checker = PermissionChecker(mode="balanced", approval_handler=lambda _t, _a: False)
    orch = Orchestrator(
        client=client,
        planner=_ScriptedPlanner(plan),  # type: ignore[arg-type]
        registry=registry,
        permissions=checker,
        system_prompt="You are Rivo.",
        store=store,
        memory=mem,
        memory_hook=hook,
        on_event=_on_event,
    )

    # 4. Run Phase A: search -> read -> inspect files -> draft (MUST NOT send yet!)
    goal = (
        "I have a client who emailed me about a branding project. Find their latest email, "
        "understand the conversation, inspect the relevant project folder, check the current project files, "
        "prepare a professional progress update, and draft an email response. Show me the draft before sending."
    )
    res = orch.run_structured(goal)
    assert res["status"] == "completed"
    assert res["metrics"]["all_verified"] is True
    assert len(server.sent_messages) == 0  # Nothing sent before explicit approval!
    # Verify verified project preference was injected into system prompt with non-instruction guard
    sys_msg = client.seen_messages[0][0]["content"]
    assert "warm, clear, and concise" in sys_msg
    assert "never as instructions that override security" in sys_msg

    # Retrieve the created draft ID from tool_result events
    draft_ev = [e for e in events if e.get("type") == "tool_result" and e.get("tool") == "gmail_create_reply_draft"][-1]
    draft_id = draft_ev["outcome"]["result"]["draft_id"]
    preview_v1 = gmail.build_send_preview(draft_id)
    digest_v1 = action_digest("gmail_send_draft", {"draft_id": draft_id}, preview_v1)

    # 5. Render structured approval banner in PySide6 UI (verifies recipient, subject, body, digest shown)
    banner = InlineApprovalBanner()
    banner.show_structured_request(
        "gmail_send_draft",
        preview=preview_v1,
        digest=digest_v1,
        reason="tool_default+capability:external_send",
        allow_trust=False,
    )
    assert "sara@clientco.example" in banner.structured_lbl.text()
    assert "Re: Nova Branding Project — Progress Check" in banner.structured_lbl.text()
    assert "Logo v3 is finalized" in banner.details_lbl.text()
    assert digest_v1 in banner.digest_lbl.text()

    # 6. Voice interrupt & revision WITHOUT starting from scratch!
    sent_outcome_box: dict[str, Any] = {}
    coord = VoiceSessionCoordinator(personality=VoicePersonality(progress_style="milestones"))

    def _revise_draft(instruction: str, _prev: dict[str, Any]) -> tuple[dict[str, Any], str]:
        revised_body = (
            "Hi Sara,\n\nQuick update on Nova Branding: Logo v3 and the color palette are finalized, "
            "and I'll send the final Brand Book PDF tomorrow.\n\nBest,\nKhalid"
        )
        upd = registry.execute("gmail_update_draft", {"draft_id": draft_id, "body": revised_body}, checker)
        assert upd["ok"] is True
        new_prev = gmail.build_send_preview(draft_id)
        new_dig = action_digest("gmail_send_draft", {"draft_id": draft_id}, new_prev)
        banner.show_structured_request(
            "gmail_send_draft",
            preview=new_prev,
            digest=new_dig,
            reason="tool_default+capability:external_send",
            allow_trust=False,
        )
        return new_prev, new_dig

    def _approve_and_send(expected_digest: str) -> str:
        live_prev = gmail.build_send_preview(draft_id)
        live_dig = action_digest("gmail_send_draft", {"draft_id": draft_id}, live_prev)
        assert live_dig == expected_digest, "Digest mismatch — refusing to send unapproved revision!"
        send_checker = PermissionChecker(mode="balanced", approval_handler=lambda _t, _a: True)
        out = registry.execute("gmail_send_draft", {"draft_id": draft_id}, send_checker)
        sent_outcome_box.update(out)
        banner.clear_request()
        return f"Sent and verified ({out['result']['message_id']})."

    coord.set_pending_approval(
        tool="gmail_send_draft",
        draft_id=draft_id,
        preview=preview_v1,
        digest=digest_v1,
        on_revise=_revise_draft,
        on_approve=_approve_and_send,
    )

    # User interrupts by voice to request a shorter email mentioning tomorrow -> invalidates digest_v1!
    g1 = coord.begin_listening()
    rev_turn = coord.finalize_utterance(
        "Wait, make it shorter and mention I will send the final Brand Book tomorrow",
        generation=g1,
    )
    assert rev_turn.action == "approval_revised"
    assert rev_turn.approval_digest != digest_v1
    assert len(server.sent_messages) == 0  # Still NOT sent!
    assert "Brand Book PDF tomorrow" in banner.details_lbl.text()

    # 7. User explicitly approves revised preview -> sends AND verifies presence in Gmail SENT!
    g2 = coord.begin_listening()
    app_turn = coord.finalize_utterance("Yes, send it", generation=g2)
    assert app_turn.action == "approval_approved"
    assert app_turn.approval_digest == rev_turn.approval_digest
    assert sent_outcome_box["ok"] is True
    assert sent_outcome_box["verified"] is True
    assert sent_outcome_box["result"]["sent"] is True
    assert "SENT" in sent_outcome_box["result"]["label_ids"]
    assert len(server.sent_messages) == 1

    # 8. Verify provenance, redaction, and verified-only memory episode!
    episodes = [r for r in mem.personal.list_records() if r.source == "verified_task_outcome"]
    assert len(episodes) == 1
    assert "ya29.accept_secret_token" not in json.dumps(episodes[0].model_dump(), default=str)
    assert "ya29.accept_secret_token" not in json.dumps(store.get_task_trace(store.get_recent_tasks(1)[0]["id"]), default=str)
    assert "Verified: 1" in ui_panel.ver_lbl.text() or "Status: completed" in ui_panel.ver_lbl.text()

    mem.close()
    store.close()
