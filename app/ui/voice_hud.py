"""Minimal, high-clarity Floating Voice HUD pill and reactive voice visualizer."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.macos_window import configure_macos_floating_panel
from app.ui.theme import VOICE_STATE_COLORS, RivoTokens, get_palette, make_glyph_icon

STATE_COLORS: dict[str, str] = dict(VOICE_STATE_COLORS)

# Concise human-friendly state labels (zero loud ALL-CAPS essays)
VOICE_STATE_TITLES: dict[str, str] = {
    "idle": "Ready",
    "wake_word_detected": "Listening",
    "listening": "Listening",
    "speech_detected": "Listening",
    "transcribing": "Listening",
    "finalizing": "Finishing",
    "understanding": "Thinking",
    "executing": "Working",
    "thinking": "Thinking",
    "acting": "Working",
    "human_control": "Paused",
    "speaking": "Speaking",
    "interrupted": "Interrupted",
    "approval": "Approval",
    "error": "Error",
}


class VoiceVisualizerWidget(QWidget):
    """Restrained status dot + 7-bar audio visualizer driven strictly by real mic RMS."""

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self._compact = compact
        self.setFixedSize(46 if compact else 54, 24 if compact else 28)
        self._state = "idle"
        self._rms = 0.0
        self._phase = 0.0
        self._reduced_motion = False

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(45)

    def set_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = enabled
        self.update()

    def set_state(self, state: str) -> None:
        self._state = state if state in STATE_COLORS else "idle"
        if self._state not in {"listening", "wake_word_detected", "speech_detected", "transcribing", "finalizing"}:
            self._rms = 0.0
        self.update()

    def set_level(self, rms: float) -> None:
        self._rms = max(0.0, min(1.0, rms))
        self.update()

    def _tick(self) -> None:
        if self._reduced_motion:
            return
        self._phase = (self._phase + 0.16) % (math.tau * 10)
        if self._state in {
            "wake_word_detected",
            "listening",
            "speech_detected",
            "transcribing",
            "finalizing",
            "understanding",
            "executing",
            "thinking",
            "acting",
            "speaking",
            "approval",
        }:
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        base = QColor(STATE_COLORS.get(self._state, RivoTokens.TEXT_MUTED))
        cy = self.height() / 2.0
        cx = 9.0 if self._compact else 11.0
        is_mic_live = self._state in {"listening", "wake_word_detected", "speech_detected", "transcribing"}
        is_active = self._state != "idle"

        # Subtle halo ONLY when active (quiet dot when idle)
        pulse = 0.5 if self._reduced_motion else (0.5 + 0.5 * math.sin(self._phase))
        painter.setPen(Qt.PenStyle.NoPen)
        if is_active:
            glow = QColor(base)
            glow.setAlpha(int(42 + 65 * (self._rms if is_mic_live else pulse)))
            painter.setBrush(glow)
            r_halo = (7.5 if self._compact else 9.0) + (2.0 * self._rms if is_mic_live else 1.0 * pulse)
            painter.drawEllipse(int(cx - r_halo), int(cy - r_halo), int(r_halo * 2), int(r_halo * 2))

        core_r = 4.0 if self._compact else 4.5
        painter.setBrush(base)
        painter.drawEllipse(int(cx - core_r), int(cy - core_r), int(core_r * 2), int(core_r * 2))

        # 7 minimal vertical bars with equal 2px spacing
        bar_x0 = 20 if self._compact else 24
        bar_w = 2
        gap = 2
        max_h = 14 if self._compact else 18
        for i in range(7):
            wave = 0.55 if self._reduced_motion else abs(math.sin(self._phase * 1.4 + i * 0.7))
            if is_mic_live:
                energy = max(0.16, min(1.0, self._rms * 1.35 * (0.55 + 0.65 * wave)))
            elif self._state == "speaking":
                energy = 0.22 + 0.56 * wave
            elif self._state in {"understanding", "executing", "thinking", "acting", "approval"}:
                energy = 0.18 + 0.28 * wave
            else:
                energy = 0.16
            bar_h = max(3, int(energy * max_h))
            x = bar_x0 + i * (bar_w + gap)
            y = int(cy - bar_h / 2)
            bar_color = QColor(base)
            bar_color.setAlpha(215 if is_active else 90)
            painter.setBrush(bar_color)
            painter.drawRoundedRect(x, y, bar_w, bar_h, 1.0, 1.0)

        painter.end()


class FloatingVoiceHUD(QWidget):
    """Non-activating always-on-top floating voice & hands-free approval overlay."""

    talk_toggled = Signal()
    stop_requested = Signal()
    mute_toggled = Signal()
    open_window_requested = Signal()
    approval_decided = Signal(bool)
    approval_task_trusted = Signal()
    takeover_requested = Signal()
    resume_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setWindowTitle("Rivo Voice")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setObjectName("voiceHudRoot")
        self.setStyleSheet("QWidget#voiceHudRoot { background: transparent; }")
        self._drag_offset: QPoint | None = None
        self._muted = False
        self._listening = False
        self._approval_active = False
        self._approval_allow_task = False
        self._theme = theme
        self._state = "idle"

        self._build_ui()
        self.apply_theme(theme)
        self._position_bottom_center()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        configure_macos_floating_panel(self, click_through=False)

    def set_reduced_motion(self, enabled: bool) -> None:
        self.visualizer.set_reduced_motion(enabled)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)

        # Collapsible floating approval card (auto-appears over all apps during approvals)
        self.approval_card = QFrame()
        self.approval_card.setObjectName("hudApprovalCard")
        self.approval_card.setVisible(False)
        card_lay = QVBoxLayout(self.approval_card)
        card_lay.setContentsMargins(14, 10, 14, 10)
        card_lay.setSpacing(3)

        self.approval_headline_label = QLabel("")
        self.approval_headline_label.setObjectName("hudApprovalHeadline")
        self.approval_headline_label.setWordWrap(True)
        self.approval_detail_label = QLabel("")
        self.approval_detail_label.setObjectName("hudApprovalDetail")
        self.approval_detail_label.setWordWrap(True)
        card_lay.addWidget(self.approval_headline_label)
        card_lay.addWidget(self.approval_detail_label)
        outer.addWidget(self.approval_card)

        self.pill = QFrame()
        self.pill.setObjectName("voicePill")

        row = QHBoxLayout(self.pill)
        row.setContentsMargins(16, 8, 12, 8)
        row.setSpacing(12)

        self.visualizer = VoiceVisualizerWidget()
        row.addWidget(self.visualizer)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self.state_label = QLabel("Ready")
        self.transcript_label = QLabel("Say 'Rivo' or press Ctrl+Space")
        self.transcript_label.setMinimumWidth(180)
        self.transcript_label.setMaximumWidth(280)
        text_col.addWidget(self.state_label)
        text_col.addWidget(self.transcript_label)
        row.addLayout(text_col, stretch=1)

        # Compact, equally-spaced control cluster (6px gap)
        ctrls = QHBoxLayout()
        ctrls.setContentsMargins(0, 0, 0, 0)
        ctrls.setSpacing(6)

        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setObjectName("hudApproveBtn")
        self.approve_btn.setFixedHeight(28)
        self.approve_btn.setVisible(False)
        self.approve_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.approve_btn.clicked.connect(lambda: self.approval_decided.emit(True))

        self.allow_task_btn = QPushButton("Allow Task")
        self.allow_task_btn.setObjectName("hudTalkBtn")
        self.allow_task_btn.setFixedHeight(28)
        self.allow_task_btn.setToolTip("Allow routine moves for the rest of this task")
        self.allow_task_btn.setVisible(False)
        self.allow_task_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.allow_task_btn.clicked.connect(self.approval_task_trusted.emit)

        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("hudDangerBtn")
        self.deny_btn.setFixedHeight(28)
        self.deny_btn.setVisible(False)
        self.deny_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.deny_btn.clicked.connect(lambda: self.approval_decided.emit(False))

        self.takeover_btn = QPushButton("")
        self.takeover_btn.setObjectName("hudIconBtn")
        self.takeover_btn.setFixedSize(28, 28)
        self.takeover_btn.setIconSize(QSize(13, 13))
        self.takeover_btn.setToolTip("Pause task (Esc)")
        self.takeover_btn.setVisible(False)
        self.takeover_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.takeover_btn.clicked.connect(self.takeover_requested.emit)

        self.resume_btn = QPushButton("")
        self.resume_btn.setObjectName("hudIconBtn")
        self.resume_btn.setFixedSize(28, 28)
        self.resume_btn.setIconSize(QSize(13, 13))
        self.resume_btn.setToolTip("Resume task")
        self.resume_btn.setVisible(False)
        self.resume_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.resume_btn.clicked.connect(self.resume_requested.emit)

        self.cancel_btn = QPushButton("")
        self.cancel_btn.setObjectName("hudDangerIconBtn")
        self.cancel_btn.setFixedSize(28, 28)
        self.cancel_btn.setIconSize(QSize(13, 13))
        self.cancel_btn.setToolTip("Stop task")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)

        self.talk_btn = QPushButton("Talk")
        self.talk_btn.setObjectName("hudTalkBtn")
        self.talk_btn.setFixedHeight(28)
        self.talk_btn.setIconSize(QSize(13, 13))
        self.talk_btn.setToolTip("Speak or redirect (Ctrl+Space)")
        self.talk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.talk_btn.clicked.connect(self.talk_toggled.emit)

        self.mute_btn = QPushButton("")
        self.mute_btn.setObjectName("hudIconBtn")
        self.mute_btn.setFixedSize(28, 28)
        self.mute_btn.setIconSize(QSize(14, 14))
        self.mute_btn.setToolTip("Mute / unmute voice replies")
        self.mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mute_btn.clicked.connect(self.mute_toggled.emit)

        self.expand_btn = QPushButton("")
        self.expand_btn.setObjectName("hudIconBtn")
        self.expand_btn.setFixedSize(28, 28)
        self.expand_btn.setIconSize(QSize(14, 14))
        self.expand_btn.setToolTip("Open Rivo")
        self.expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_btn.clicked.connect(self.open_window_requested.emit)

        for btn in (
            self.approve_btn,
            self.allow_task_btn,
            self.deny_btn,
            self.takeover_btn,
            self.resume_btn,
            self.cancel_btn,
            self.talk_btn,
            self.mute_btn,
            self.expand_btn,
        ):
            ctrls.addWidget(btn)

        row.addLayout(ctrls)
        outer.addWidget(self.pill)
        self.pill.setFixedHeight(48)
        self.adjustSize()

    def apply_theme(self, mode: str) -> None:
        self._theme = "light" if mode.lower() == "light" else "dark"
        p = get_palette(self._theme)
        pill_bg = "rgba(255, 255, 255, 246)" if self._theme == "light" else "rgba(18, 18, 22, 244)"
        self.pill.setStyleSheet(
            f"""
            QFrame#voicePill {{
                background-color: {pill_bg};
                border: 1px solid {p.border_default};
                border-radius: 24px;
            }}
            QLabel {{
                background: transparent;
                color: {p.text_primary};
                font-family: {RivoTokens.FONT_UI};
            }}
            QPushButton#hudTalkBtn {{
                background-color: {p.bg_elevated};
                color: {p.text_primary};
                border: 1px solid {p.border_default};
                border-radius: 14px;
                padding: 0 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#hudTalkBtn:hover {{
                background-color: {p.bg_hover};
                border-color: {p.border_strong};
            }}
            QPushButton#hudTalkBtn[listening="true"] {{
                background-color: {p.accent};
                color: {p.btn_primary_fg};
                border: none;
            }}
            QPushButton#hudIconBtn {{
                background-color: transparent;
                border: none;
                border-radius: 14px;
                padding: 0px;
            }}
            QPushButton#hudIconBtn:hover {{
                background-color: {p.bg_hover};
            }}
            QPushButton#hudDangerIconBtn {{
                background-color: transparent;
                border: none;
                border-radius: 14px;
                padding: 0px;
            }}
            QPushButton#hudDangerIconBtn:hover {{
                background-color: rgba(244, 63, 94, 0.22);
            }}
            QPushButton#hudApproveBtn {{
                background-color: {p.accent};
                color: {p.btn_primary_fg};
                border: none;
                border-radius: 14px;
                padding: 0 12px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#hudDangerBtn {{
                background-color: rgba(244, 63, 94, 0.16);
                color: {p.rose_light if self._theme == "dark" else p.rose};
                border: 1px solid rgba(244, 63, 94, 0.34);
                border-radius: 14px;
                padding: 0 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            """
        )
        self.approval_card.setStyleSheet(
            f"""
            QFrame#hudApprovalCard {{
                background-color: {pill_bg};
                border: 1px solid {p.amber};
                border-radius: 14px;
            }}
            QLabel#hudApprovalHeadline {{
                background: transparent;
                color: {p.text_primary};
                font-family: {RivoTokens.FONT_UI};
                font-size: 13px;
                font-weight: 600;
            }}
            QLabel#hudApprovalDetail {{
                background: transparent;
                color: {p.text_secondary};
                font-family: {RivoTokens.FONT_UI};
                font-size: 11.5px;
            }}
            """
        )
        self.transcript_label.setStyleSheet(f"font-size: 12.5px; color: {p.text_primary};")
        self.takeover_btn.setIcon(make_glyph_icon("pause", p.amber, 13))
        self.resume_btn.setIcon(make_glyph_icon("play", p.accent, 13))
        self.cancel_btn.setIcon(make_glyph_icon("stop", p.rose_light if self._theme == "dark" else p.rose, 12))
        self.expand_btn.setIcon(make_glyph_icon("maximize", p.text_secondary, 13))
        self._sync_hud_icons()
        self._refresh_state_label()

    def _sync_hud_icons(self) -> None:
        p = get_palette(self._theme)
        self.mute_btn.setIcon(
            make_glyph_icon("volume_off" if self._muted else "volume", p.text_muted if self._muted else p.text_secondary, 14)
        )
        self.mute_btn.setToolTip("Voice muted — click to unmute" if self._muted else "Voice on — click to mute")
        mic_col = p.btn_primary_fg if self._listening else p.text_secondary
        self.talk_btn.setIcon(make_glyph_icon("mic", mic_col, 13))

    def _refresh_state_label(self) -> None:
        color = STATE_COLORS.get(self._state, RivoTokens.TEXT_MUTED)
        self.state_label.setText(VOICE_STATE_TITLES.get(self._state, "Ready"))
        self.state_label.setStyleSheet(
            f"font-size: 10.5px; font-weight: 600; letter-spacing: 0.3px; color: {color};"
        )

    def _position_bottom_center(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + geo.height() - self.height() - 28
        self.move(x, y)

    def show_approval_prompt(
        self,
        *,
        headline: str,
        detail: str = "",
        allow_task_trust: bool = False,
        voice_listening: bool = True,
    ) -> None:
        """Display the floating approval overlay over all apps without stealing focus."""
        self._approval_active = True
        self._approval_allow_task = allow_task_trust
        self.approval_headline_label.setText(headline.strip() or "Approve action")
        hint = (
            'Say "Approve", "Allow task", or "Deny"'
            if allow_task_trust
            else 'Say "Approve", "Send", or "Deny"'
        )
        detail_parts = [p for p in (detail.strip(), hint if voice_listening else "") if p]
        self.approval_detail_label.setText(" · ".join(detail_parts))
        self.approval_card.setVisible(True)
        self.set_voice_state(
            "approval",
            "Listening for voice approval…" if voice_listening else headline,
        )
        self.adjustSize()
        self._position_bottom_center()
        # Non-activating show: stays above Discord / Chrome / Safari without stealing focus!
        self.show()
        self.raise_()
        configure_macos_floating_panel(self, click_through=False)

    def clear_approval_prompt(self) -> None:
        """Collapse the floating approval card back to the compact voice pill."""
        self._approval_active = False
        self._approval_allow_task = False
        self.approval_card.setVisible(False)
        self.approve_btn.setVisible(False)
        self.allow_task_btn.setVisible(False)
        self.deny_btn.setVisible(False)
        self.adjustSize()
        self._position_bottom_center()

    def set_voice_state(self, state: str, subtitle: str = "") -> None:
        self._state = state
        self.visualizer.set_state(state)
        self._listening = state in {"listening", "wake_word_detected", "speech_detected", "transcribing", "finalizing"}
        self._refresh_state_label()
        if subtitle:
            trimmed = subtitle if len(subtitle) <= 46 else subtitle[:43] + "…"
            self.transcript_label.setText(trimmed)

        working = state in {"understanding", "executing", "thinking", "acting"}
        in_approval = state == "approval" or self._approval_active
        self.talk_btn.setProperty("listening", self._listening)
        self.talk_btn.setText("Stop" if self._listening else ("Steer" if working else "Talk"))
        self.talk_btn.style().unpolish(self.talk_btn)
        self.talk_btn.style().polish(self.talk_btn)
        self._sync_hud_icons()

        self.approve_btn.setVisible(in_approval)
        self.allow_task_btn.setVisible(in_approval and self._approval_allow_task)
        self.deny_btn.setVisible(in_approval)
        self.takeover_btn.setVisible(working and not in_approval)
        self.resume_btn.setVisible(state == "human_control" and not in_approval)
        self.cancel_btn.setVisible((working or state == "human_control") and not in_approval)
        self.adjustSize()

    def set_level(self, rms: float) -> None:
        self.visualizer.set_level(rms)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self._sync_hud_icons()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.stop_requested.emit()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
