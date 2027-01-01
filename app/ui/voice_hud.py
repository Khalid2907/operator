import math

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.theme import APP_ICON_SVG, VOICE_STATE_COLORS, RivoTokens, render_svg_pixmap

STATE_COLORS: dict[str, str] = dict(VOICE_STATE_COLORS)

# Canonical 11 voice states plus legacy aliases mapped cleanly
VOICE_STATE_TITLES: dict[str, str] = {
    "idle": "IDLE • Ready",
    "wake_word_detected": "WAKE DETECTED • Listening for command…",
    "listening": "LISTENING • Speak naturally…",
    "speech_detected": "SPEECH DETECTED • Capturing audio…",
    "transcribing": "TRANSCRIBING • Live streaming…",
    "finalizing": "FINALIZING • Verifying complete command…",
    "understanding": "UNDERSTANDING • Planning response…",
    "executing": "EXECUTING • Controlling tools…",
    "thinking": "UNDERSTANDING • Reasoning…",
    "acting": "EXECUTING • Esc or mouse move to take over",
    "human_control": "YOU HAVE CONTROL • Say 'continue' or click Hand Back",
    "speaking": "SPEAKING • Say 'Stop' or press Esc to interrupt",
    "interrupted": "INTERRUPTED • Ready for next instruction",
    "approval": "WAITING APPROVAL • Say approve/deny or click",
    "error": "ERROR • Check microphone or permissions",
}


class VoiceVisualizerWidget(QWidget):
    """Reactive 8-state status orb + 7-bar audio waveform connected to real mic RMS."""

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self._compact = compact
        self.setFixedSize(56 if compact else 68, 28 if compact else 36)
        self._state = "idle"
        self._rms = 0.0
        self._phase = 0.0
        self._reduced_motion = False

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(45)

    def set_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = bool(enabled)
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
        self._phase = (self._phase + 0.18) % (math.tau * 10)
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

        base = QColor(STATE_COLORS.get(self._state, RivoTokens.FLOW_CYAN))
        cy = self.height() / 2.0
        cx = 13.0 if self._compact else 16.0
        is_mic_live = self._state in {"listening", "wake_word_detected", "speech_detected", "transcribing"}

        # Status orb with subtle halo (zero fake bounce when idle/interrupted/error)
        pulse = 0.5 if self._reduced_motion else (0.5 + 0.5 * math.sin(self._phase))
        glow = QColor(base)
        glow_alpha = int(50 + 85 * (self._rms if is_mic_live else (pulse if self._state != "idle" else 0.15)))
        glow.setAlpha(glow_alpha)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        base_r = 9.0 if self._compact else 11.5
        orb_r = base_r + (2.5 * self._rms if is_mic_live else (1.2 * pulse if self._state != "idle" else 0.0))
        painter.drawEllipse(int(cx - orb_r), int(cy - orb_r), int(orb_r * 2), int(orb_r * 2))

        core_r = 5.5 if self._compact else 7.0
        painter.setBrush(base)
        painter.drawEllipse(int(cx - core_r), int(cy - core_r), int(core_r * 2), int(core_r * 2))

        # 7 reactive bars driven by actual mic RMS (when listening/transcribing) or subtle state pulse
        bar_x0 = 26 if self._compact else 32
        bar_w = 2 if self._compact else 3
        gap = 2
        max_h = 16 if self._compact else 22
        for i in range(7):
            wave = 0.55 if self._reduced_motion else abs(math.sin(self._phase * 1.4 + i * 0.7))
            if is_mic_live:
                # Directly driven by real mic RMS — stays flat when room is silent
                energy = max(0.14, min(1.0, self._rms * 1.35 * (0.55 + 0.65 * wave)))
            elif self._state == "speaking":
                energy = 0.25 + 0.60 * wave
            elif self._state in {"understanding", "executing", "thinking", "acting", "approval"}:
                energy = 0.18 + 0.30 * wave
            else:
                energy = 0.14
            bar_h = max(3, int(energy * max_h))
            x = bar_x0 + i * (bar_w + gap)
            y = int(cy - bar_h / 2)
            bar_color = QColor(base)
            bar_color.setAlpha(220 if self._state not in {"idle", "interrupted"} else 110)
            painter.setBrush(bar_color)
            painter.drawRoundedRect(x, y, bar_w, bar_h, 1.5, 1.5)

        painter.end()


class FloatingVoiceHUD(QWidget):
    """Always-on-top SkyDive-style floating voice & computer-handoff companion pill."""

    talk_toggled = Signal()
    stop_requested = Signal()
    mute_toggled = Signal()
    open_window_requested = Signal()
    approval_decided = Signal(bool)
    takeover_requested = Signal()
    resume_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rivo Voice HUD")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setObjectName("voiceHudRoot")
        self.setStyleSheet("QWidget#voiceHudRoot { background: transparent; }")
        self._drag_offset: QPoint | None = None
        self._muted = False
        self._listening = False

        self._build_ui()
        self._position_bottom_center()

    def set_reduced_motion(self, enabled: bool) -> None:
        self.visualizer.set_reduced_motion(enabled)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.pill = QFrame()
        self.pill.setObjectName("voicePill")
        self.pill.setStyleSheet(
            f"""
            QFrame#voicePill {{
                background-color: rgba(13, 17, 24, 246);
                border: 1px solid {RivoTokens.BORDER_STRONG};
                border-radius: 28px;
            }}
            QLabel {{
                background: transparent;
                color: {RivoTokens.TEXT_PRIMARY};
                font-family: {RivoTokens.FONT_UI};
            }}
            QFrame#voicePill QPushButton {{
                background-color: {RivoTokens.BG_ELEVATED};
                color: {RivoTokens.TEXT_PRIMARY};
                border: 1px solid {RivoTokens.BORDER_DEFAULT};
                border-radius: 14px;
                padding: 5px 13px;
                font-size: 12px;
                font-weight: 600;
            }}
            QFrame#voicePill QPushButton:hover {{ background-color: {RivoTokens.BG_HOVER}; border-color: {RivoTokens.BORDER_STRONG}; }}
            QFrame#voicePill QPushButton#talkBtn {{
                background-color: {RivoTokens.SIGNAL_MINT};
                border: none;
                color: #031912;
            }}
            QFrame#voicePill QPushButton#talkBtn:hover {{ background-color: {RivoTokens.SIGNAL_MINT_BRIGHT}; }}
            QFrame#voicePill QPushButton#approveBtn {{
                background-color: {RivoTokens.SIGNAL_MINT_DARK};
                border: none;
                color: #ffffff;
            }}
            QFrame#voicePill QPushButton#denyBtn {{
                background-color: {RivoTokens.SIGNAL_ROSE};
                border: none;
                color: #ffffff;
            }}
            QFrame#voicePill QPushButton#takeoverBtn {{
                background-color: {RivoTokens.SIGNAL_AMBER};
                border: none;
                color: #1A1202;
            }}
            QFrame#voicePill QPushButton#resumeBtn {{
                background-color: {RivoTokens.DEEP_FOCUS};
                border: none;
                color: #ffffff;
            }}
            """
        )

        row = QHBoxLayout(self.pill)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)

        self.logo_badge = QLabel()
        self.logo_badge.setFixedSize(30, 30)
        self.logo_badge.setPixmap(render_svg_pixmap(APP_ICON_SVG, 30))
        row.addWidget(self.logo_badge)

        self.visualizer = VoiceVisualizerWidget()
        row.addWidget(self.visualizer)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        self.state_label = QLabel("IDLE • Ready")
        self.state_label.setStyleSheet(
            f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px; color: {RivoTokens.FLOW_CYAN};"
        )
        self.transcript_label = QLabel('Speak naturally or press Ctrl+Space…')
        self.transcript_label.setStyleSheet(f"font-size: 13px; color: {RivoTokens.TEXT_PRIMARY};")
        self.transcript_label.setMinimumWidth(260)
        self.transcript_label.setMaximumWidth(380)
        text_col.addWidget(self.state_label)
        text_col.addWidget(self.transcript_label)
        row.addLayout(text_col, stretch=1)

        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setObjectName("approveBtn")
        self.approve_btn.setVisible(False)
        self.approve_btn.clicked.connect(lambda: self.approval_decided.emit(True))

        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("denyBtn")
        self.deny_btn.setVisible(False)
        self.deny_btn.clicked.connect(lambda: self.approval_decided.emit(False))

        self.takeover_btn = QPushButton("Take Over")
        self.takeover_btn.setObjectName("takeoverBtn")
        self.takeover_btn.setToolTip("Pause Rivo immediately and take back mouse & keyboard control (Esc)")
        self.takeover_btn.setVisible(False)
        self.takeover_btn.clicked.connect(self.takeover_requested.emit)

        self.resume_btn = QPushButton("Hand Back")
        self.resume_btn.setObjectName("resumeBtn")
        self.resume_btn.setToolTip("Hand control back to Rivo so it continues the task")
        self.resume_btn.setVisible(False)
        self.resume_btn.clicked.connect(self.resume_requested.emit)

        self.cancel_btn = QPushButton("Stop")
        self.cancel_btn.setObjectName("denyBtn")
        self.cancel_btn.setToolTip("Cancel the active or paused task cleanly")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)

        self.talk_btn = QPushButton("Talk")
        self.talk_btn.setObjectName("talkBtn")
        self.talk_btn.setToolTip("Speak a command or redirect Rivo live mid-action (Ctrl+Space)")
        self.talk_btn.clicked.connect(self.talk_toggled.emit)

        self.mute_btn = QPushButton("Voice On")
        self.mute_btn.clicked.connect(self.mute_toggled.emit)

        self.expand_btn = QPushButton("Open")
        self.expand_btn.clicked.connect(self.open_window_requested.emit)

        row.addWidget(self.approve_btn)
        row.addWidget(self.deny_btn)
        row.addWidget(self.takeover_btn)
        row.addWidget(self.resume_btn)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.talk_btn)
        row.addWidget(self.mute_btn)
        row.addWidget(self.expand_btn)

        outer.addWidget(self.pill)
        self.setFixedHeight(66)
        self.adjustSize()

    def _position_bottom_center(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + geo.height() - self.height() - 28
        self.move(x, y)

    def set_voice_state(self, state: str, subtitle: str = "") -> None:
        self.visualizer.set_state(state)
        self._listening = state in {"listening", "wake_word_detected", "speech_detected", "transcribing", "finalizing"}
        self.state_label.setText(VOICE_STATE_TITLES.get(state, "Rivo"))
        color = STATE_COLORS.get(state, RivoTokens.FLOW_CYAN)
        self.state_label.setStyleSheet(f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.5px; color: {color};")
        if subtitle:
            trimmed = subtitle if len(subtitle) <= 68 else subtitle[:65] + "…"
            self.transcript_label.setText(trimmed)

        working = state in {"understanding", "executing", "thinking", "acting"}
        self.talk_btn.setText("Stop Mic" if self._listening else ("Redirect" if working else "Talk"))
        self.approve_btn.setVisible(state == "approval")
        self.deny_btn.setVisible(state == "approval")
        self.takeover_btn.setVisible(working)
        self.resume_btn.setVisible(state == "human_control")
        self.cancel_btn.setVisible(working or state == "human_control")
        self.adjustSize()

    def set_level(self, rms: float) -> None:
        self.visualizer.set_level(rms)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self.mute_btn.setText("Muted" if muted else "Voice On")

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
