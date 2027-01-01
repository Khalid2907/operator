"""Reusable Rivo Design System Components (Badges, Messages, Voice Bar, Inline Approval)."""

from __future__ import annotations

from typing import Any, ClassVar

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.ui.markdown_render import extract_code_blocks, markdown_to_html
from app.ui.theme import (
    VOICE_STATE_COLORS,
    RivoTokens,
    get_palette,
    make_glyph_icon,
    render_brand_mark,
)
from app.ui.voice_hud import VOICE_STATE_TITLES, VoiceVisualizerWidget


class StatusBadge(QLabel):
    """Semantic status pill for tasks, verification, permissions, and voice state."""

    # High-contrast badges readable on BOTH Obsidian Dark and Porcelain Light surfaces
    _STYLES: ClassVar[dict[str, tuple[str, str, str]]] = {
        "pending": ("rgba(100,116,139,0.16)", "#64748B", "rgba(100,116,139,0.34)"),
        "running": ("rgba(79,70,229,0.16)", "#6366F1", "rgba(79,70,229,0.38)"),
        "completed": ("rgba(16,185,129,0.16)", "#10B981", "rgba(16,185,129,0.38)"),
        "verified": ("rgba(16,185,129,0.16)", "#10B981", "rgba(16,185,129,0.38)"),
        "ready": ("rgba(16,185,129,0.16)", "#10B981", "rgba(16,185,129,0.38)"),
        "failed": ("rgba(225,29,72,0.15)", "#F43F5E", "rgba(225,29,72,0.38)"),
        "error": ("rgba(225,29,72,0.15)", "#F43F5E", "rgba(225,29,72,0.38)"),
        "waiting_approval": ("rgba(217,119,6,0.16)", "#D97706", "rgba(217,119,6,0.40)"),
        "paused": ("rgba(217,119,6,0.16)", "#D97706", "rgba(217,119,6,0.40)"),
        "cancelled": ("rgba(100,116,139,0.15)", "#64748B", "rgba(100,116,139,0.32)"),
        "interrupted": ("rgba(217,119,6,0.15)", "#D97706", "rgba(217,119,6,0.35)"),
        "max_steps": ("rgba(217,119,6,0.15)", "#D97706", "rgba(217,119,6,0.35)"),
        "partial": ("rgba(217,119,6,0.16)", "#D97706", "rgba(217,119,6,0.40)"),
        "blocked": ("rgba(225,29,72,0.15)", "#F43F5E", "rgba(225,29,72,0.38)"),
        "unverified": ("rgba(217,119,6,0.16)", "#D97706", "rgba(217,119,6,0.40)"),
        "budget_exceeded": ("rgba(217,119,6,0.16)", "#D97706", "rgba(217,119,6,0.40)"),
        "not_configured": ("rgba(100,116,139,0.16)", "#64748B", "rgba(100,116,139,0.34)"),
    }

    def __init__(self, status: str = "pending", label: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_status(status, label)

    def set_status(self, status: str, label: str | None = None) -> None:
        key = status.strip().lower().replace(" ", "_")
        bg, fg, bd = self._STYLES.get(key, self._STYLES["pending"])
        text = label if label is not None else status.replace("_", " ").title()
        self.setText(text)
        self.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )


class EmptyStateWidget(QFrame):
    """Calm, minimal empty state with optional action button."""

    action_triggered = Signal()

    def __init__(
        self,
        title: str,
        subtitle: str,
        *,
        action_label: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("subtleCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        t = QLabel(title)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet("font-size: 14px; font-weight: 600;")
        s = QLabel(subtitle)
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        s.setWordWrap(True)
        s.setStyleSheet(f"font-size: 12.5px; color: {RivoTokens.TEXT_SECONDARY};")
        lay.addWidget(t)
        lay.addWidget(s)

        if action_label:
            btn = QPushButton(action_label)
            btn.setObjectName("secondaryBtn")
            btn.clicked.connect(self.action_triggered.emit)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            lay.addSpacing(6)
            lay.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)


class VoiceActivityBar(QFrame):
    """Minimal, balanced workspace voice strip driven strictly by real backend voice & agent states."""

    talk_clicked = Signal()
    mute_clicked = Signal()
    stop_speaking_clicked = Signal()
    cancel_task_clicked = Signal()
    audio_settings_clicked = Signal()
    stop_listening_clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("voiceStrip")
        self.setFixedHeight(36)
        self._state = "idle"
        self._theme = theme
        self._muted = False
        self._mic_disabled = False

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 8, 0)
        row.setSpacing(8)

        self.visualizer = VoiceVisualizerWidget(compact=True)
        row.addWidget(self.visualizer)

        self.state_badge = QLabel("Ready")
        row.addWidget(self.state_badge)

        self.transcript_lbl = QLabel("Say 'Rivo' or Ctrl+Space")
        self.transcript_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(self.transcript_lbl, stretch=1)

        self.speaker_pill = StatusBadge("ready", "")
        self.speaker_pill.setVisible(False)
        row.addWidget(self.speaker_pill)

        self.stop_speak_btn = QPushButton("Stop")
        self.stop_speak_btn.setObjectName("ghostBtn")
        self.stop_speak_btn.setFixedHeight(26)
        self.stop_speak_btn.setVisible(False)
        self.stop_speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_speak_btn.clicked.connect(self.stop_speaking_clicked.emit)

        self.cancel_btn = QPushButton("Stop")
        self.cancel_btn.setObjectName("dangerBtn")
        self.cancel_btn.setFixedHeight(26)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.cancel_task_clicked.emit)

        ctrls = QHBoxLayout()
        ctrls.setContentsMargins(0, 0, 0, 0)
        ctrls.setSpacing(4)

        self.mute_btn = QPushButton("")
        self.mute_btn.setObjectName("iconBtn")
        self.mute_btn.setFixedSize(26, 26)
        self.mute_btn.setIconSize(QSize(14, 14))
        self.mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mute_btn.setToolTip("Voice replies on — click to mute")
        self.mute_btn.clicked.connect(self.mute_clicked.emit)

        self.stop_listening_btn = QPushButton("")
        self.stop_listening_btn.setObjectName("iconBtn")
        self.stop_listening_btn.setFixedSize(26, 26)
        self.stop_listening_btn.setIconSize(QSize(14, 14))
        self.stop_listening_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_listening_btn.setToolTip("Turn off microphone until Talk is pressed")
        self.stop_listening_btn.clicked.connect(self.stop_listening_clicked.emit)

        self.audio_btn = QPushButton("")
        self.audio_btn.setObjectName("iconBtn")
        self.audio_btn.setFixedSize(26, 26)
        self.audio_btn.setIconSize(QSize(14, 14))
        self.audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.audio_btn.setToolTip("Voice & microphone settings")
        self.audio_btn.clicked.connect(self.audio_settings_clicked.emit)

        ctrls.addWidget(self.mute_btn)
        ctrls.addWidget(self.stop_listening_btn)
        ctrls.addWidget(self.audio_btn)

        row.addWidget(self.stop_speak_btn)
        row.addWidget(self.cancel_btn)
        row.addLayout(ctrls)
        self.apply_theme(theme)

    def apply_theme(self, mode: str) -> None:
        self._theme = "light" if str(mode).lower() == "light" else "dark"
        p = get_palette(self._theme)
        self.transcript_lbl.setStyleSheet(f"font-size: 12px; color: {p.text_muted};")
        self.audio_btn.setIcon(make_glyph_icon("sliders", p.text_secondary, 14))
        self._refresh_state_label()
        self._refresh_control_icons()

    def _refresh_state_label(self) -> None:
        p = get_palette(self._theme)
        color = p.text_muted if self._state == "idle" else VOICE_STATE_COLORS.get(self._state, p.text_secondary)
        title = VOICE_STATE_TITLES.get(self._state, "Ready")
        self.state_badge.setText(title)
        self.state_badge.setStyleSheet(f"font-size: 11.5px; font-weight: 600; color: {color};")

    def _refresh_control_icons(self) -> None:
        p = get_palette(self._theme)
        self.mute_btn.setIcon(
            make_glyph_icon(
                "volume_off" if self._muted else "volume",
                p.text_muted if self._muted else p.text_secondary,
                14,
            )
        )
        self.mute_btn.setToolTip("Voice muted — click to unmute" if self._muted else "Voice on — click to mute")
        self.mute_btn.setAccessibleName("Voice Muted" if self._muted else "Voice On")
        if self._mic_disabled:
            rose = p.rose_light if self._theme == "dark" else p.rose
            self.stop_listening_btn.setIcon(make_glyph_icon("mic_off", rose, 14))
            self.stop_listening_btn.setStyleSheet(
                "background-color: rgba(244, 63, 94, 0.14); border: none; border-radius: 7px;"
            )
            self.stop_listening_btn.setAccessibleName("Mic Off")
            self.stop_listening_btn.setToolTip("Microphone off — press Talk to listen again")
        else:
            self.stop_listening_btn.setIcon(make_glyph_icon("mic", p.text_secondary, 14))
            self.stop_listening_btn.setStyleSheet("")
            self.stop_listening_btn.setAccessibleName("Stop Listening")
            self.stop_listening_btn.setToolTip("Turn off microphone until Talk is pressed")

    def set_reduced_motion(self, enabled: bool) -> None:
        self.visualizer.set_reduced_motion(enabled)

    def set_voice_state(self, state: str, subtitle: str = "") -> None:
        self._state = state
        self.visualizer.set_state(state)
        self._refresh_state_label()
        if subtitle:
            trimmed = subtitle if len(subtitle) <= 92 else subtitle[:89] + "…"
            self.transcript_lbl.setText(trimmed)
        self.stop_speak_btn.setVisible(state == "speaking")
        self.cancel_btn.setVisible(state in {"understanding", "executing", "thinking", "acting", "human_control"})

    def set_speaker_context(self, text: str, status: str = "ready") -> None:
        """Display active session / speaker count / verification indicator cleanly when relevant."""
        clean = (text or "").strip()
        if not clean:
            self.speaker_pill.setVisible(False)
            return
        self.speaker_pill.set_status(status, clean)
        self.speaker_pill.setVisible(True)

    def set_level(self, rms: float) -> None:
        self.visualizer.set_level(rms)

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._refresh_control_icons()

    def set_listening_disabled(self, disabled: bool) -> None:
        self._mic_disabled = bool(disabled)
        self._refresh_control_icons()


class InlineApprovalBanner(QFrame):
    """Non-disruptive inline approval card rendered directly in the workspace when authorization is needed.

    Displays structured previews (recipients, subject, body, attachments, risk rationale,
    approval digest) and supports explicit revision requests that invalidate stale digests.
    """

    decided = Signal(bool)
    always_allow = Signal()
    revision_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("approvalBanner")
        self.setVisible(False)
        self.current_digest: str = ""
        self.current_preview: dict[str, Any] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.badge = StatusBadge("waiting_approval", "Approval Required")
        self.title_lbl = QLabel("Authorization required")
        self.title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        self.digest_lbl = QLabel("")
        self.digest_lbl.setVisible(False)
        self.digest_lbl.setStyleSheet(
            f"font-family: {RivoTokens.FONT_MONO}; font-size: 10.5px; color: {RivoTokens.TEXT_MUTED};"
        )
        hdr.addWidget(self.badge)
        hdr.addWidget(self.title_lbl)
        hdr.addStretch()
        hdr.addWidget(self.digest_lbl)
        lay.addLayout(hdr)

        self.structured_lbl = QLabel("")
        self.structured_lbl.setWordWrap(True)
        self.structured_lbl.setVisible(False)
        self.structured_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.structured_lbl.setStyleSheet("font-size: 12.5px;")
        lay.addWidget(self.structured_lbl)

        self.details_lbl = QLabel("")
        self.details_lbl.setWordWrap(True)
        self.details_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details_lbl.setStyleSheet(
            f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px; color: {RivoTokens.TEXT_SECONDARY};"
        )
        lay.addWidget(self.details_lbl)

        self.digest_notice_lbl = QLabel("Any edit or revision invalidates this approval digest and requires fresh confirmation.")
        self.digest_notice_lbl.setVisible(False)
        self.digest_notice_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED};")
        lay.addWidget(self.digest_notice_lbl)

        # Inline revision box (for draft/email previews)
        rev_row = QHBoxLayout()
        rev_row.setSpacing(8)
        self.revision_input = QLineEdit()
        self.revision_input.setPlaceholderText("Ask for a change before sending…")
        self.revision_input.setVisible(False)
        self.revision_btn = QPushButton("Request Revision")
        self.revision_btn.setObjectName("secondaryBtn")
        self.revision_btn.setVisible(False)
        self.revision_btn.clicked.connect(self._on_revision_clicked)
        rev_row.addWidget(self.revision_input, stretch=1)
        rev_row.addWidget(self.revision_btn)
        lay.addLayout(rev_row)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.approve_btn = QPushButton("Approve Once")
        self.approve_btn.clicked.connect(lambda: self.decided.emit(True))

        self.always_btn = QPushButton("Trust for Session")
        self.always_btn.setObjectName("secondaryBtn")
        self.always_btn.clicked.connect(self.always_allow.emit)

        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("dangerBtn")
        self.deny_btn.clicked.connect(lambda: self.decided.emit(False))

        btns.addWidget(self.approve_btn)
        btns.addWidget(self.always_btn)
        btns.addWidget(self.deny_btn)
        btns.addStretch()
        lay.addLayout(btns)

    def _on_revision_clicked(self) -> None:
        note = self.revision_input.text().strip()
        if not note:
            return
        self.revision_input.clear()
        self.revision_requested.emit(note)

    def show_request(self, tool_name: str, summary_text: str, *, allow_trust: bool = True) -> None:
        self.current_digest = ""
        self.current_preview = {}
        self.title_lbl.setText(f"Allow '{tool_name}'?")
        self.structured_lbl.setVisible(False)
        self.digest_lbl.setVisible(False)
        self.digest_notice_lbl.setVisible(False)
        self.revision_input.setVisible(False)
        self.revision_btn.setVisible(False)
        self.details_lbl.setText(summary_text[:2400])
        self.always_btn.setVisible(allow_trust)
        self.setVisible(True)

    def show_structured_request(
        self,
        tool_name: str,
        *,
        preview: dict[str, Any] | None = None,
        digest: str = "",
        reason: str = "",
        summary_text: str = "",
        allow_trust: bool = True,
    ) -> None:
        prev = dict(preview or {})
        self.current_digest = digest
        self.current_preview = prev
        is_email = tool_name in {"gmail_send_draft", "gmail_send_email"} or prev.get("action") == "send email"
        self.title_lbl.setText("Review & Approve Email Send" if is_email else f"Allow '{tool_name}'?")
        if digest:
            self.digest_lbl.setText(f"Digest: {digest}")
            self.digest_lbl.setVisible(True)
            self.digest_notice_lbl.setVisible(True)
        else:
            self.digest_lbl.setVisible(False)
            self.digest_notice_lbl.setVisible(False)

        if is_email and prev:
            lines: list[str] = []
            if prev.get("account_email"):
                lines.append(f"From Account: {prev['account_email']}")
            if prev.get("to"):
                lines.append(f"To: {prev['to']}")
            if prev.get("cc"):
                lines.append(f"Cc: {prev['cc']}")
            if prev.get("bcc"):
                lines.append(f"Bcc: {prev['bcc']}")
            if prev.get("subject"):
                lines.append(f"Subject: {prev['subject']}")
            atts = prev.get("attachments") or []
            if atts:
                names = ", ".join(str(a.get("filename", a)) if isinstance(a, dict) else str(a) for a in atts)
                lines.append(f"Attachments: {names}")
            if prev.get("thread_id"):
                lines.append(f"Thread: {prev['thread_id']} · Draft: {prev.get('draft_id', '')}")
            if reason:
                lines.append(f"Policy: {reason}")
            self.structured_lbl.setText("\n".join(lines))
            self.structured_lbl.setVisible(True)
            body_text = str(prev.get("body") or summary_text or "")
            self.details_lbl.setText(body_text[:2400])
            self.approve_btn.setText("Approve && Send")
            self.revision_input.setVisible(True)
            self.revision_btn.setVisible(True)
        else:
            self.approve_btn.setText("Approve Once")
            self.revision_input.setVisible(False)
            self.revision_btn.setVisible(False)
            if prev:
                hdr_lines = [f"{k}: {v}" for k, v in prev.items() if k != "body"]
                if reason:
                    hdr_lines.append(f"Policy: {reason}")
                self.structured_lbl.setText("\n".join(hdr_lines[:10]))
                self.structured_lbl.setVisible(True)
            else:
                self.structured_lbl.setVisible(False)
            self.details_lbl.setText((summary_text or "")[:2400])

        self.always_btn.setVisible(allow_trust and not is_email)
        self.setVisible(True)

    def clear_request(self) -> None:
        self.current_digest = ""
        self.current_preview = {}
        self.setVisible(False)
        self.structured_lbl.clear()
        self.details_lbl.clear()
        self.revision_input.clear()


class _AutoHeightBrowser(QTextBrowser):
    """Editorial rich-text view that expands naturally to its rendered HTML height without inner scrollbars."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("background: transparent; border: none; padding: 0;")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._sync_height)

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._sync_height()

    def _sync_height(self) -> None:
        w = max(240, self.viewport().width())
        self.document().setTextWidth(float(w))
        h = int(self.document().size().height()) + 8
        self.setFixedHeight(max(26, h))


class EditorialMessageWidget(QFrame):
    """Clean editorial message item (OpenAI-desktop aesthetic) with Copy, Copy Code, streaming & tool chips."""

    def __init__(
        self,
        role: str,
        content: str,
        *,
        theme: str = "dark",
        tools: list[dict[str, Any]] | None = None,
        attachments: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.role = role
        self._raw_content = content
        self._theme = theme
        self._tools = list(tools or [])
        self._attachments = list(attachments or [])

        is_user = role == "user"
        self.setObjectName("userMessageCard" if is_user else "assistantMessageBlock")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16 if is_user else 4, 12 if is_user else 8, 16 if is_user else 4, 12 if is_user else 8)
        outer.setSpacing(8)

        # Header row (clean subtle role indicator + Copy actions)
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._mark_lbl: QLabel | None = None
        if not is_user:
            self._mark_lbl = QLabel()
            self._mark_lbl.setFixedSize(18, 18)
            self._mark_lbl.setPixmap(render_brand_mark(18, theme=theme))
            hdr.addWidget(self._mark_lbl)
            self.name_lbl = QLabel("Rivo")
        else:
            self.name_lbl = QLabel("You")
        hdr.addWidget(self.name_lbl)
        hdr.addStretch()

        self.copy_code_btn = QPushButton("Copy Code")
        self.copy_code_btn.setObjectName("ghostBtn")
        self.copy_code_btn.setVisible(False)
        self.copy_code_btn.clicked.connect(self._copy_first_code_block)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setObjectName("ghostBtn")
        self.copy_btn.clicked.connect(self._copy_all)

        hdr.addWidget(self.copy_code_btn)
        hdr.addWidget(self.copy_btn)
        outer.addLayout(hdr)

        # Attachment pills (if user attached files/images)
        self._att_pills: list[QLabel] = []
        if self._attachments:
            att_row = QHBoxLayout()
            att_row.setSpacing(6)
            for a in self._attachments[:6]:
                pill = QLabel(f"📎 {a}")
                att_row.addWidget(pill)
                self._att_pills.append(pill)
            att_row.addStretch()
            outer.addLayout(att_row)

        # Inline compact tool-activity bar
        self.tools_strip = QLabel("")
        self.tools_strip.setWordWrap(True)
        self.tools_strip.setVisible(False)
        outer.addWidget(self.tools_strip)

        # Content view
        self.browser = _AutoHeightBrowser()
        outer.addWidget(self.browser)

        self._apply_chrome_theme(theme)
        self._render_tools()
        self.set_content(content)

    def _apply_chrome_theme(self, theme: str) -> None:
        p = get_palette(theme)
        if self._mark_lbl is not None:
            self._mark_lbl.setPixmap(render_brand_mark(18, theme=theme))
        if self.role == "user":
            self.name_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 700; color: {p.accent};")
        else:
            self.name_lbl.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {p.text_primary};")
        self.copy_btn.setIcon(make_glyph_icon("copy", p.text_muted, 13))
        for pill in self._att_pills:
            pill.setStyleSheet(
                f"background:{p.bg_elevated}; color:{p.text_secondary}; border:1px solid {p.border_default}; "
                "border-radius:8px; padding:2px 8px; font-size:11px;"
            )
        self.tools_strip.setStyleSheet(
            f"background:{p.bg_surface}; color:{p.text_secondary}; border:1px solid {p.border_subtle}; "
            f"border-radius:8px; padding:5px 10px; font-size:11.5px; font-family:{RivoTokens.FONT_MONO};"
        )

    def _render_tools(self) -> None:
        if not self._tools:
            self.tools_strip.setVisible(False)
            return
        chips = []
        for t in self._tools[-8:]:
            name = str(t.get("tool", "tool"))
            ok = t.get("ok")
            ver = t.get("verified")
            ms = t.get("duration_ms", 0)
            icon = "✓" if ok else ("…" if ok is None else "✕")
            vtag = " verified" if ver else ""
            chips.append(f"{icon} {name} ({ms}ms{vtag})" if ok is not None else f"{icon} {name}")
        self.tools_strip.setText("  ·  ".join(chips))
        self.tools_strip.setVisible(True)

    def add_tool_activity(self, tool: str, *, ok: bool | None = None, verified: bool = False, duration_ms: int = 0) -> None:
        # Update matching in-progress entry if present
        if ok is not None:
            for entry in reversed(self._tools):
                if entry.get("tool") == tool and entry.get("ok") is None:
                    entry["ok"] = ok
                    entry["verified"] = verified
                    entry["duration_ms"] = duration_ms
                    self._render_tools()
                    return
        self._tools.append({"tool": tool, "ok": ok, "verified": verified, "duration_ms": duration_ms})
        self._render_tools()

    def set_content(self, content: str, *, theme: str | None = None) -> None:
        if theme is not None:
            self._theme = theme
            self._apply_chrome_theme(theme)
        self._raw_content = content
        p = get_palette(self._theme)
        if not content.strip():
            self.browser.setHtml(
                f"<div style='color:{p.text_muted}; font-style:italic;'>Working…</div>"
            )
            self.copy_code_btn.setVisible(False)
            return
        rendered = markdown_to_html(content, theme=self._theme)
        self.browser.setHtml(
            f"<div style='color:{p.text_primary}; font-family:{RivoTokens.FONT_UI}; font-size:13.5px;'>{rendered}</div>"
        )
        blocks = extract_code_blocks(content)
        self.copy_code_btn.setVisible(bool(blocks))

    def append_stream_chunk(self, chunk: str) -> None:
        self.set_content(self._raw_content + chunk)

    def _copy_all(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._raw_content)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1400, lambda: self.copy_btn.setText("Copy"))

    def _copy_first_code_block(self) -> None:
        blocks = extract_code_blocks(self._raw_content)
        if not blocks:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(blocks[0][1])
        self.copy_code_btn.setText("Code Copied")
        QTimer.singleShot(1400, lambda: self.copy_code_btn.setText("Copy Code"))
