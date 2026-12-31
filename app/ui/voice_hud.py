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


class VoiceVisualizerWidget(QWidget):
    """Animated state orb + 7-bar reactive microphone waveform (Skydive/Freefall vibe)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(68, 36)
        self._state = "idle"
        self._rms = 0.0
        self._phase = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(45)

    def set_state(self, state: str) -> None:
        self._state = state if state in STATE_COLORS else "idle"
        if self._state != "listening":
            self._rms = 0.0
        self.update()

    def set_level(self, rms: float) -> None:
        self._rms = max(0.0, min(1.0, rms))
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.18) % (math.tau * 10)
        if self._state in {"listening", "thinking", "acting", "speaking", "approval"}:
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        base = QColor(STATE_COLORS.get(self._state, "#3b82f6"))

        # Glowing status orb on the left
        pulse = 0.5 + 0.5 * math.sin(self._phase)
        glow = QColor(base)
        glow.setAlpha(int(65 + 75 * (self._rms if self._state == "listening" else pulse)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        orb_r = 12 + (2.5 * self._rms if self._state == "listening" else 1.5 * pulse)
        painter.drawEllipse(
            int(16 - orb_r), int(18 - orb_r), int(orb_r * 2), int(orb_r * 2)
        )

        painter.setBrush(base)
        painter.drawEllipse(9, 11, 14, 14)

        # 7 animated audio bars on the right
        bar_x0 = 32
        bar_w = 3
        gap = 2
        for i in range(7):
            wave = abs(math.sin(self._phase * 1.4 + i * 0.7))
            if self._state == "listening":
                energy = max(0.18, min(1.0, self._rms * 1.25 * (0.55 + 0.65 * wave)))
            elif self._state == "speaking":
                energy = 0.25 + 0.65 * wave
            elif self._state in {"thinking", "acting", "approval"}:
                energy = 0.18 + 0.35 * wave
            else:
                energy = 0.16
            bar_h = max(4, int(energy * 22))
            x = bar_x0 + i * (bar_w + gap)
            y = int(18 - bar_h / 2)
            bar_color = QColor(base)
            bar_color.setAlpha(220 if self._state != "idle" else 120)
            painter.setBrush(bar_color)
            painter.drawRoundedRect(x, y, bar_w, bar_h, 1.5, 1.5)

        painter.end()


class FloatingVoiceHUD(QWidget):
    """Always-on-top Skydive-style floating voice & computer-handoff companion pill."""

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

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        self.pill = QFrame()
        self.pill.setObjectName("voicePill")
        self.pill.setStyleSheet(
            f"""
            QFrame#voicePill {{
                background-color: rgba(13, 17, 24, 244);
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
                color: #041A13;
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
            QFrame#voicePill QPushButton#takeoverBtn:hover {{ background-color: #FBBF24; }}
            QFrame#voicePill QPushButton#resumeBtn {{
                background-color: {RivoTokens.DEEP_FOCUS};
                border: none;
                color: #ffffff;
            }}
            QFrame#voicePill QPushButton#resumeBtn:hover {{ background-color: #4F46E5; }}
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
        self.state_label = QLabel("RIVO • READY")
        self.state_label.setStyleSheet(f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px; color: {RivoTokens.FLOW_CYAN};")
        self.transcript_label = QLabel('Say "Hey Rivo" or press Ctrl+Space…')
        self.transcript_label.setStyleSheet(f"font-size: 13px; color: {RivoTokens.TEXT_PRIMARY};")
        self.transcript_label.setMinimumWidth(260)
        self.transcript_label.setMaximumWidth(380)
        text_col.addWidget(self.state_label)
        text_col.addWidget(self.transcript_label)
        row.addLayout(text_col, stretch=1)

        # Inline approval buttons
        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setObjectName("approveBtn")
        self.approve_btn.setVisible(False)
        self.approve_btn.clicked.connect(lambda: self.approval_decided.emit(True))

        self.deny_btn = QPushButton("Deny")
        self.deny_btn.setObjectName("denyBtn")
        self.deny_btn.setVisible(False)
        self.deny_btn.clicked.connect(lambda: self.approval_decided.emit(False))

        # SkyDive computer handoff buttons (Take Over <-> Hand Back)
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

        self.cancel_btn = QPushButton("Stop Task")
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

        self.expand_btn = QPushButton("Panel")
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
        self._listening = state == "listening"
        titles = {
            "idle": "Rivo • Ready",
            "listening": "LISTENING • Speak command or live redirect…",
            "thinking": "RIVO ACTING • Move mouse or say 'pause' to take over",
            "acting": "RIVO ACTING • Click Talk to redirect live • Esc to take over",
            "human_control": "YOU HAVE CONTROL • Say 'continue' or click Hand Back",
            "speaking": "SPEAKING • Click Talk or Esc to interrupt",
            "approval": "APPROVAL REQUIRED • Say approve/deny or click",
            "error": "VOICE ERROR",
        }
        self.state_label.setText(titles.get(state, "Rivo"))
        color = STATE_COLORS.get(state, "#93c5fd")
        self.state_label.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {color};")
        if subtitle:
            trimmed = subtitle if len(subtitle) <= 68 else subtitle[:65] + "…"
            self.transcript_label.setText(trimmed)

        self.talk_btn.setText("Stop" if self._listening else ("Redirect" if state in {"thinking", "acting"} else "Talk"))
        self.approve_btn.setVisible(state == "approval")
        self.deny_btn.setVisible(state == "approval")
        self.takeover_btn.setVisible(state in {"thinking", "acting"})
        self.resume_btn.setVisible(state == "human_control")
        self.cancel_btn.setVisible(state in {"thinking", "acting", "human_control"})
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
