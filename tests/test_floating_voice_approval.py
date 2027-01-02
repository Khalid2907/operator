"""Tests for non-activating floating approval overlay, hands-free voice approval over all apps,
task-scoped routine permission trust, and hard security boundary preservation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.security.permissions import PermissionChecker, format_approval_action_summary
from app.voice.addressing import CommandAddressingEngine, VoiceConversationSession
from app.voice.commands import (
    detect_task_approval_command,
    parse_voice_approval_intent,
)
from app.voice.speaker import VerificationResult

# ── 1. Bilingual Voice Approval & Task-Approval Parsing ──────────────────────


def test_voice_approval_intent_english_and_arabic() -> None:
    for phrase in (
        "approve",
        "send",
        "send it",
        "yes",
        "go ahead",
        "do it",
        "click it",
        "ok send it",
        "ابعت",
        "ابعته",
        "موافق",
        "تمام",
        "يلا",
        "ايوه ابعته",
    ):
        assert parse_voice_approval_intent(phrase) == "approve", phrase

    for phrase in (
        "approve all",
        "allow all",
        "allow task",
        "allow this task",
        "approve for this task",
        "don't ask again",
        "وافق على الكل",
        "كمل لوحدك",
    ):
        assert detect_task_approval_command(phrase) is True, phrase
        assert parse_voice_approval_intent(phrase) == "approve_task", phrase

    for phrase in ("deny", "no", "cancel", "don't send", "stop", "لا", "بلاش", "متبعتش", "الغي"):
        assert parse_voice_approval_intent(phrase) == "deny", phrase

    # Safety: revision requests MUST NOT be misclassified as approve or approve_task!
    assert parse_voice_approval_intent("yes, but make it shorter") == "unknown"
    assert parse_voice_approval_intent("send it with Friday instead") == "unknown"
    assert parse_voice_approval_intent("تمام بس خليه اقصر") == "unknown"


# ── 2. Addressing Engine Hands-Free Approval Mode ────────────────────────────


def test_addressing_engine_accepts_short_approval_only_when_pending() -> None:
    eng = CommandAddressingEngine(VoiceConversationSession(), mode="wake_session")

    # Outside an approval prompt, plain "send" or "approve" is ignored (0 ambient false triggers!)
    assert eng.evaluate("approve", approval_pending=False).addressed is False
    assert eng.evaluate("send", approval_pending=False).addressed is False

    # During an active floating approval prompt, short spoken verdicts pass without wake word!
    for word in ("approve", "send", "send it", "deny", "approve all", "ابعته", "موافق"):
        dec = eng.evaluate(word, approval_pending=True)
        assert dec.addressed is True, word
        assert dec.reason == "pending_approval_response"

    # Even in push_to_talk mode, hands-free approval works while still honoring speaker verification!
    eng_ptt = CommandAddressingEngine(VoiceConversationSession(), mode="push_to_talk")
    assert eng_ptt.evaluate("send it", approval_pending=True).addressed is True
    rejected_verif = VerificationResult(
        status="rejected",
        score=0.2,
        threshold=0.72,
        voiced_seconds=1.2,
        reason="mismatch",
    )
    assert eng_ptt.evaluate("send it", approval_pending=True, verification=rejected_verif).addressed is False
    assert eng_ptt.evaluate("send it", approval_pending=True, other_speaker_detected=True).addressed is False


# ── 3. Task-Scoped Trust & Action Summary Formatting ─────────────────────────


def test_task_scoped_trust_reduces_prompts_without_bypassing_hard_gates() -> None:
    prompts: list[str] = []

    def _approve_once(tool: str, _args: dict[str, object]) -> bool:
        prompts.append(tool)
        return True

    perms = PermissionChecker(approval_handler=_approve_once, mode="balanced")

    # 1. Routine input_control asks initially and advertises allow_task_trust=True
    captured_req: dict[str, object] = {}

    def _capture_and_trust(tool: str, _args: dict[str, object]) -> bool:
        prompts.append(tool)
        captured_req.update(perms.active_approval_request())
        perms.trust_category_for_task("input_control")
        return True

    perms._approval_handler = _capture_and_trust
    d1 = perms.check("type_text", "approval_required", {"text": "hi", "app_name": "Discord"}, category="input_control")
    assert d1.allowed is True
    assert captured_req["allow_task_trust"] is True
    assert captured_req["category"] == "input_control"

    # 2. Subsequent routine input_control in the SAME task runs smoothly with ZERO extra prompt!
    d2 = perms.check("press_key", "approval_required", {"key": "return", "app_name": "Discord"}, category="input_control")
    assert d2.allowed is True
    assert d2.decision == "session_trusted"
    assert prompts == ["type_text"]

    # 3. Hard security gates STILL prompt explicitly even while input_control is task-trusted!
    d3 = perms.check(
        "click_on_screen",
        "approval_required",
        {"target": "Delete Account", "app_name": "Discord"},
        category="input_control",
    )
    assert d3.allowed is True
    assert d3.decision == "user_approved"
    assert not captured_req["allow_task_trust"]  # semantic UI risk cannot be task-trusted!
    assert len(prompts) == 2

    d4 = perms.check(
        "gmail_send_draft",
        "approval_required",
        {"draft_id": "d1"},
        capabilities=("external_send",),
    )
    assert d4.decision == "user_approved"
    assert not captured_req["allow_task_trust"]

    # 4. Hard boundaries refuse task-trust outright
    assert perms.trust_category_for_task("shell_execution") is False
    assert perms.trust_category_for_task("system_config") is False
    assert perms.trust_category_for_task("filesystem_delete") is False

    # 5. Task completion clears task trust so next task asks again cleanly
    perms.clear_task_trust()
    assert perms.task_trusted_categories() == []
    perms._approval_handler = _approve_once
    d5 = perms.check("type_text", "approval_required", {"text": "hello"}, category="input_control")
    assert d5.decision == "user_approved"


def test_format_approval_action_summary_human_readable() -> None:
    h1, d1 = format_approval_action_summary("type_text", {"text": "hi", "app_name": "Discord"})
    assert h1 == 'Type "hi"' and d1 == "in Discord"

    h2, _ = format_approval_action_summary("type_text", {"text": "s3cr3t", "sensitive": True})
    assert "s3cr3t" not in h2

    h3, d3 = format_approval_action_summary("click_on_screen", {"target": "Send", "app_name": "Discord"})
    assert h3 == 'Click "Send"' and d3 == "in Discord"

    h4, d4 = format_approval_action_summary("press_key", {"key": "return", "app_name": "Discord"})
    assert h4 == "Press Return" and d4 == "in Discord"


# ── 4. Floating Non-Activating Approval Overlay Over Discord (UI End-to-End) ─


def test_floating_hud_non_activating_voice_approval_over_other_apps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)

    monkeypatch.setenv("RIVO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("RIVO_DB_PATH", str(tmp_path / "floating_approval.db"))
    monkeypatch.setenv("RIVO_FS_ROOTS", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)

    from app.ui.window import RivoMainWindow

    win = RivoMainWindow(show_hud=False, start_in_background=False)
    try:
        # 1. FloatingVoiceHUD MUST be non-activating & always visible over other apps on macOS!
        flags = win.hud.windowFlags()
        assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
        assert bool(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        assert win.hud.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert win.hud.testAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow) is True
        assert win.hud.isVisible() is False

        resolved: list[bool] = []
        monkeypatch.setattr(win.approval_bridge, "resolve", lambda ok: resolved.append(ok))
        win.speaker.configure(enabled=False)

        # 2. Discord step triggers approval -> floating overlay auto-appears over all apps!
        win.approval_bridge.last_request = {
            "tool": "type_text",
            "arguments": {"text": "hi", "app_name": "Discord"},
            "preview": {},
            "digest": "disc01",
            "reason": "category:input_control=ask",
            "category": "input_control",
            "allow_task_trust": True,
        }
        win._on_approval_requested("type_text", json.dumps({"text": "hi", "app_name": "Discord"}))
        app.processEvents()

        assert win.hud.isVisible() is True
        assert win.hud.approval_card.isVisibleTo(win.hud) is True
        assert win.hud.approval_headline_label.text() == 'Type "hi"'
        assert "Discord" in win.hud.approval_detail_label.text()
        assert win.hud.approve_btn.isVisibleTo(win.hud) is True
        assert win.hud.allow_task_btn.isVisibleTo(win.hud) is True
        assert win.hud.deny_btn.isVisibleTo(win.hud) is True

        # 3. User watches Discord and simply says "send it" (no wake word, no app switch!)
        win._on_live_utterance("send it")
        assert resolved == [True]
        assert not win._pending_approval
        assert win.hud.approval_card.isVisibleTo(win.hud) is False

        # 4. Next step: user says "approve all" -> approves AND grants input_control task trust!
        resolved.clear()
        win.approval_bridge.last_request = {
            "tool": "press_key",
            "arguments": {"key": "return", "app_name": "Discord"},
            "preview": {},
            "digest": "disc02",
            "reason": "category:input_control=ask",
            "category": "input_control",
            "allow_task_trust": True,
        }
        win._on_approval_requested("press_key", json.dumps({"key": "return", "app_name": "Discord"}))
        win._on_live_utterance("approve all")
        assert resolved == [True]
        assert "input_control" in win._rt["permissions"].task_trusted_categories()

        # 5. Hard-gated external send hides Allow Task button and never grants task trust
        resolved.clear()
        win._rt["permissions"].clear_task_trust()
        win.approval_bridge.last_request = {
            "tool": "gmail_send_draft",
            "arguments": {"draft_id": "d9"},
            "preview": {"to": "client@example.com", "subject": "Update"},
            "digest": "mail09",
            "reason": "category:browser_interaction=allow+capability:external_send",
            "category": "",
            "allow_task_trust": False,
        }
        win._on_approval_requested("gmail_send_draft", json.dumps({"draft_id": "d9"}))
        app.processEvents()
        assert win.hud.allow_task_btn.isVisibleTo(win.hud) is False
        win._on_live_utterance("approve all")
        assert resolved == [True]
        assert win._rt["permissions"].task_trusted_categories() == []

        # 6. Auto-shown HUD hides cleanly when task worker finishes
        win._on_worker_thread_finished()
        assert win.hud.isVisible() is False
    finally:
        win._force_quit = True
        win.close()
        app.processEvents()
