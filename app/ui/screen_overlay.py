import math
from dataclasses import dataclass

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QApplication, QWidget

from app.computer.handoff import HandoffState
from app.ui.theme import RivoTokens

_BORDER_COLORS: dict[HandoffState, str] = {
    "idle": "#000000",
    "agent_acting": RivoTokens.DEEP_FOCUS,
    "paused_human": RivoTokens.SIGNAL_MINT,
    "waiting_approval": RivoTokens.SIGNAL_AMBER,
    "cancelled": RivoTokens.SIGNAL_ROSE,
}


@dataclass
class OverlayMarker:
    x: float
    y: float
    width: float
    height: float
    label: str
    color: str = "#38bdf8"


class ScreenOverlayHUD(QWidget):
    """Click-through transparent full-screen macOS overlay (SkyDive visual handoff & annotations).

    Never intercepts mouse or keyboard input (`WindowTransparentForInput`):
    - Draws a subtle glowing screen edge when Rivo has computer control (`agent_acting`),
      amber when awaiting approval, or a brief green flash on human takeover.
    - Draws an animated target ring / bounding box + floating label over buttons and UI
      elements Rivo is clicking or highlighting (`click_on_screen` / `annotate_screen`).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rivo Screen Overlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self._handoff_state: HandoffState = "idle"
        self._banner_text: str = ""
        self._marker: OverlayMarker | None = None
        self._phase: float = 0.0
        self._capture_paused: bool = False

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick)

        self._clear_marker_timer = QTimer(self)
        self._clear_marker_timer.setSingleShot(True)
        self._clear_marker_timer.timeout.connect(self.clear_marker)

        self._hide_flash_timer = QTimer(self)
        self._hide_flash_timer.setSingleShot(True)
        self._hide_flash_timer.timeout.connect(self._maybe_hide)

        self._fit_primary_screen()

    def _fit_primary_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def set_capture_paused(self, paused: bool) -> None:
        """Temporarily hide overlay during capture_screen so Rivo's own banner never pollutes Vision OCR."""
        self._capture_paused = paused
        if paused:
            self.hide()
            return
        if self._marker is not None or self._handoff_state in {"agent_acting", "waiting_approval"}:
            self._fit_primary_screen()
            self.show()
            self.update()

    def set_handoff_state(self, state: HandoffState, reason: str = "") -> None:
        self._handoff_state = state
        self._banner_text = reason
        self._fit_primary_screen()

        if self._capture_paused:
            self.hide()
            return

        if state in {"agent_acting", "waiting_approval"}:
            self._hide_flash_timer.stop()
            if not self._anim_timer.isActive():
                self._anim_timer.start(45)
            self.show()
            self.update()
        elif state == "paused_human":
            # Brief green confirmation border so user clearly sees they have control
            self.show()
            self.update()
            self._hide_flash_timer.start(1600)
        else:
            if self._marker is None:
                self._anim_timer.stop()
                self.hide()
            else:
                self.update()

    def show_target(
        self,
        *,
        x: float,
        y: float,
        label: str,
        width: float = 0.0,
        height: float = 0.0,
        color: str = "#38bdf8",
        duration_ms: int = 3200,
    ) -> None:
        """Display an animated target ring / highlight box + caption at logical screen points."""
        self._fit_primary_screen()
        self._marker = OverlayMarker(
            x=float(x),
            y=float(y),
            width=max(0.0, float(width)),
            height=max(0.0, float(height)),
            label=label.strip()[:90],
            color=color,
        )
        if not self._anim_timer.isActive():
            self._anim_timer.start(45)
        self.show()
        self.update()
        self._clear_marker_timer.start(max(600, min(duration_ms, 15000)))

    def clear_marker(self) -> None:
        self._marker = None
        self._maybe_hide()

    def _maybe_hide(self) -> None:
        if self._marker is None and self._handoff_state not in {"agent_acting", "waiting_approval"}:
            self._anim_timer.stop()
            self.hide()
        else:
            self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.22) % (math.tau * 20)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        # 1. Subtle glowing screen border during active handoff / approval / takeover flash
        if self._handoff_state in {"agent_acting", "waiting_approval", "paused_human"}:
            base = QColor(_BORDER_COLORS[self._handoff_state])
            border = QColor(base)
            border.setAlpha(int(120 + 80 * pulse))
            pen = QPen(border, 4.0)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(2, 2, rect.width() - 4, rect.height() - 4), 12, 12)

            # Top-center compact handoff status badge
            badge_text = {
                "agent_acting": "RIVO CONTROLLING SCREEN • Move mouse or press Esc to take over",
                "waiting_approval": "RIVO PAUSED • Waiting for your approval",
                "paused_human": "YOU HAVE CONTROL • Say 'continue' or click Hand Back",
            }[self._handoff_state]
            font = QFont("SF Pro Text", 12)
            font.setBold(True)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(badge_text) + 28
            bx = (rect.width() - tw) / 2.0
            by = 34.0
            bg = QColor(11, 14, 21, 232)
            painter.setPen(QPen(base, 1.5))
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(bx, by, tw, 30), 15, 15)
            painter.setPen(QColor(RivoTokens.TEXT_PRIMARY))
            painter.drawText(QRectF(bx, by, tw, 30), Qt.AlignmentFlag.AlignCenter, badge_text)

        # 2. Animated SkyDive CUA target ring / highlight box + floating caption
        if self._marker is not None:
            m = self._marker
            accent = QColor(m.color)
            glow = QColor(accent)
            glow.setAlpha(int(45 + 55 * pulse))

            if m.width >= 16 and m.height >= 16:
                box = QRectF(m.x, m.y, m.width, m.height)
                painter.setBrush(glow)
                painter.setPen(QPen(accent, 2.5))
                painter.drawRoundedRect(box, 8, 8)
                anchor_x = m.x + m.width / 2.0
                anchor_y = m.y
            else:
                r_outer = 18.0 + 7.0 * pulse
                painter.setBrush(glow)
                painter.setPen(QPen(accent, 2.5))
                painter.drawEllipse(QRectF(m.x - r_outer, m.y - r_outer, r_outer * 2, r_outer * 2))
                painter.setBrush(accent)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QRectF(m.x - 5, m.y - 5, 10, 10))
                anchor_x = m.x
                anchor_y = m.y - r_outer

            if m.label:
                font = QFont("SF Pro Text", 12)
                font.setBold(True)
                painter.setFont(font)
                fm = painter.fontMetrics()
                lw = fm.horizontalAdvance(m.label) + 22
                lh = 26.0
                lx = max(12.0, min(rect.width() - lw - 12.0, anchor_x - lw / 2.0))
                ly = max(72.0, anchor_y - lh - 8.0)
                painter.setBrush(QColor(15, 19, 28, 235))
                painter.setPen(QPen(accent, 1.5))
                painter.drawRoundedRect(QRectF(lx, ly, lw, lh), 10, 10)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(QRectF(lx, ly, lw, lh), Qt.AlignmentFlag.AlignCenter, m.label)

        painter.end()
