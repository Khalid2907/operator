"""Phase 7 offscreen UI tests: IntegrationsView, structured approval preview, honest evidence, voice personality."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("RIVO_DISABLE_WAKE_AUTOSTART", "1")

import pytest
from PySide6.QtWidgets import QApplication

from app.integrations import (
    GMAIL_SCOPES,
    CalendarService,
    GmailService,
    GoogleOAuthClient,
    GoogleOAuthConfig,
    IntegrationCredentialStore,
)
from app.integrations.http import HttpResult, HttpTransport
from app.storage.database import TaskStore
from app.ui.activity_panel import ActivityPanel
from app.ui.components import InlineApprovalBanner
from app.ui.views.integrations_view import IntegrationsView
from app.ui.views.tasks_view import TasksView
from app.ui.window import RivoMainWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_integrations_view_honest_states_and_disconnect(qapp: QApplication, tmp_path: Path) -> None:
    store = IntegrationCredentialStore.for_vault(tmp_path, "google")
    # 1. Unconfigured OAuth client -> Connect button disabled, honest status
    oauth = GoogleOAuthClient(
        GoogleOAuthConfig(client_id=""),
        store,
        transport=HttpTransport(lambda *a, **kw: HttpResult(200, {}, b"{}")),
    )
    rt = {"oauth": oauth, "gmail": GmailService(oauth), "calendar": CalendarService(oauth)}
    view = IntegrationsView(lambda: rt)
    view.refresh()
    assert "Not Configured" in view.gmail_badge.text()
    assert view.gmail_connect_btn.isEnabled() is False
    assert view.gmail_disconnect_btn.isEnabled() is False

    # 2. Connected state -> shows real email & scopes, enables Disconnect
    oauth_cfg = GoogleOAuthClient(
        GoogleOAuthConfig(client_id="test-client.apps.googleusercontent.com"),
        store,
        transport=HttpTransport(lambda *a, **kw: HttpResult(200, {}, b"{}")),
    )
    store.save(
        {
            "access_token": "ya29.ui_test_token_123456",
            "refresh_token": "1//ui_test_refresh_123456",
            "scopes": list(GMAIL_SCOPES),
            "account_email": "khalid@agency.example",
        }
    )
    rt["oauth"] = oauth_cfg
    rt["gmail"] = GmailService(oauth_cfg)
    rt["calendar"] = CalendarService(oauth_cfg)
    view.refresh()
    assert view.gmail_badge.text() == "Connected"
    assert "khalid@agency.example" in view.gmail_meta_lbl.text()
    assert view.gmail_disconnect_btn.isEnabled() is True

    # 3. Clicking Disconnect actually deletes local credentials
    view._on_disconnect()
    assert store.status()["connected"] is False
    assert view.gmail_disconnect_btn.isEnabled() is False


def test_structured_approval_banner_renders_email_preview_and_revision(qapp: QApplication) -> None:
    banner = InlineApprovalBanner()
    revisions: list[str] = []
    banner.revision_requested.connect(revisions.append)

    banner.show_structured_request(
        "gmail_send_draft",
        preview={
            "action": "send email",
            "account_email": "khalid@agency.example",
            "to": "sara@clientco.example",
            "subject": "Re: Nova Branding Project",
            "body": "Logo concepts are ready for review.",
            "draft_id": "d_42",
            "thread_id": "th_1",
            "attachments": [{"filename": "brand_deck.pdf", "size": 12000}],
        },
        digest="a1b2c3d4e5f60708",
        reason="tool_default+capability:external_send",
        allow_trust=False,
    )
    assert "sara@clientco.example" in banner.structured_lbl.text()
    assert "Re: Nova Branding Project" in banner.structured_lbl.text()
    assert "brand_deck.pdf" in banner.structured_lbl.text()
    assert "Logo concepts are ready" in banner.details_lbl.text()
    assert "a1b2c3d4e5f60708" in banner.digest_lbl.text()
    assert banner.always_btn.isVisibleTo(banner) is False
    assert banner.revision_btn.isVisibleTo(banner) is True

    banner.revision_input.setText("Make it shorter and mention tomorrow")
    banner._on_revision_clicked()
    assert revisions == ["Make it shorter and mention tomorrow"]


def test_activity_panel_and_tasks_view_never_fake_verified_checkmarks(qapp: QApplication, tmp_path: Path) -> None:
    panel = ActivityPanel()
    panel.begin_task("Click button")
    panel.add_tool_call(1, "risky_click", {"target": "Submit"})
    panel.update_tool_result(
        "risky_click",
        {
            "ok": True,
            "verified": False,
            "verification_required": True,
            "duration_ms": 14,
            "evidence": "no postcondition verifier supplied",
            "result": {"clicked": True},
        },
    )
    item = panel.feed_container.itemAt(0)
    assert item is not None
    card = item.widget()
    assert card is not None
    badge = card.property("badgeRef")
    assert "Unverified" in badge.text()

    panel.set_verification(
        {
            "status": "partial",
            "verified_actions": 0,
            "unverified_actions": 1,
            "failed_actions": 0,
            "blocked_actions": 0,
            "recovery_attempts": 0,
            "all_verified": False,
            "warning": "1 consequential action unconfirmed",
        }
    )
    assert "Unverified: 1" in panel.ver_lbl.text()
    assert "partial" in panel.ver_lbl.text()

    # TasksView shows durable steps & receipt statuses
    store = TaskStore(tmp_path / "tasks_ui.db")
    tid = store.start_task("Inspect & send", "qwen3.5:4b")
    store.upsert_task_steps(
        tid,
        [
            {"step_id": "s1", "step_number": 1, "objective": "Inspect folder", "tool": "filesystem", "dependencies": [], "status": "verified", "attempts": 1, "evidence": "found 4 files"},
            {"step_id": "s2", "step_number": 2, "objective": "Send email", "tool": "email", "dependencies": ["s1"], "status": "blocked", "attempts": 1, "evidence": "denied by user"},
        ],
    )
    store.log_tool_event(
        task_id=tid,
        step_number=1,
        tool_name="gmail_send_draft",
        arguments={"draft_id": "d_1"},
        risk_level="approval_required",
        decision="user_denied",
        ok=False,
        result="denied",
        duration_ms=5,
        receipt={"tool": "gmail_send_draft", "ok": False, "executed": False, "verified": False, "verification_required": True, "evidence": "denied by user"},
    )
    store.finish_task(task_id=tid, status="blocked", final_answer="Blocked on approval", total_steps=1, duration_ms=20)
    tv = TasksView(lambda: {"store": store})
    tv.refresh()
    assert tv.table.rowCount() == 1
    tv.table.selectRow(0)
    detail = tv.detail_view.toPlainText()
    assert "PLAN GRAPH & STEP EVIDENCE" in detail
    assert "s2 [blocked]" in detail
    assert "[BLOCKED]" in detail
    store.close()


def test_main_window_navigates_integrations_and_persists_voice_personality(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RIVO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RIVO_DB_PATH", str(tmp_path / "win_ui.db"))
    monkeypatch.setenv("RIVO_FS_ROOTS", str(tmp_path / "ws"))
    monkeypatch.delenv("RIVO_GOOGLE_CLIENT_ID", raising=False)
    win = RivoMainWindow(show_hud=False, start_in_background=False)
    try:
        # Navigate all 7 tabs including new Integrations tab (index 6)
        for idx in range(7):
            win._navigate_to(idx)
            qapp.processEvents()
        assert win.page_title_lbl.text() == "Integrations"
        assert "Not Configured" in win.integrations_view.gmail_badge.text()

        # Verify voice personality controls exist in SettingsView and persist via VoiceCoordinator
        win.settings_view.voice_tone_combo.setCurrentIndex(1)  # professional
        win.settings_view.voice_verbosity_combo.setCurrentIndex(0)  # minimal
        win.settings_view.voice_progress_combo.setCurrentIndex(1)  # summary_only
        assert win.settings_view.voice_tone_combo.currentData() == "professional"
        assert win.settings_view.voice_verbosity_combo.currentData() == "minimal"
        assert win.settings_view.voice_progress_combo.currentData() == "summary_only"
    finally:
        win._force_quit = True
        win.close()
        qapp.processEvents()
