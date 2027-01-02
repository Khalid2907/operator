import math
from dataclasses import dataclass, field
from typing import Literal

from PySide6.QtCore import QLineF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen, QShowEvent
from PySide6.QtWidgets import QApplication, QWidget

from app.computer.handoff import HandoffState
from app.computer.navigation_mode import NavigationMode
from app.ui.macos_window import configure_macos_floating_panel
from app.ui.theme import RivoTokens

_BORDER_COLORS: dict[HandoffState, str] = {
    "idle": "#000000",
    "agent_acting": RivoTokens.DEEP_FOCUS,
    "paused_human": RivoTokens.SIGNAL_MINT,
    "waiting_approval": RivoTokens.SIGNAL_AMBER,
    "cancelled": RivoTokens.SIGNAL_ROSE,
}

# Freefall companion states: Idle / Listening / Thinking / Working / Paused / Error / Done.
CompanionState = Literal["idle", "listening", "thinking", "working", "paused", "error", "done"]

_COMPANION_COLORS: dict[CompanionState, str] = {
    "idle": RivoTokens.TEXT_SECONDARY,
    "listening": RivoTokens.SIGNAL_MINT_BRIGHT,
    "thinking": RivoTokens.DEEP_FOCUS_LIGHT,
    "working": RivoTokens.DEEP_FOCUS,
    "paused": RivoTokens.SIGNAL_AMBER,
    "error": RivoTokens.SIGNAL_ROSE,
    "done": "#22c55e",
}


@dataclass
class OverlayMarker:
    x: float
    y: float
    width: float
    height: float
    label: str
    color: str = "#38bdf8"


@dataclass
class InkDrawing:
    """A single Freefall-style Guide ink primitive drawn on the overlay."""

    kind: Literal["circle", "arrow", "highlight", "clear"]
    x: float = 0.0
    y: float = 0.0
    radius: float = 0.0
    width: float = 0.0
    height: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    color: str = "#38bdf8"
    label: str = ""
    ttl_ms: int = 4000
    created_at: float = field(default_factory=lambda: __import__("time").monotonic())


class ScreenOverlayHUD(QWidget):
    """Click-through transparent full-screen macOS overlay (Freefall visual handoff & annotations).

    Never intercepts mouse or keyboard input (`WindowTransparentForInput`):
    - Draws a subtle glowing screen edge when Rivo has computer control
      (`agent_acting`), amber when awaiting approval, or a brief green flash on
      human takeover.
    - Draws the Freefall companion dot (Idle / Listening / Thinking / Working /
      Paused / Error / Done) that flies to the target Rivo is acting on.
    - Draws an animated target ring / bounding box + floating label over buttons
      and UI elements (`click_on_screen` / `annotate_screen`).
    - Draws Guide-mode ink primitives (circle, arrow, highlight) that never act,
      plus `clear` to remove them.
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
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)

        self._handoff_state: HandoffState = "idle"
        self._navigation_mode: NavigationMode = "background"
        self._banner_text: str = ""
        self._marker: OverlayMarker | None = None
        self._companion: CompanionState = "idle"
        self._companion_point: tuple[float, float] | None = None
        self._companion_label: str = ""
        self._ink: list[InkDrawing] = []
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

        self._ink_ttl_timer = QTimer(self)
        self._ink_ttl_timer.setInterval(250)
        self._ink_ttl_timer.timeout.connect(self._expire_ink)
        self._ink_ttl_timer.start()

        self._fit_primary_screen()

    # ------------------------------------------------------------------ setup
    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        configure_macos_floating_panel(self, click_through=True)

    def _fit_primary_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    # ------------------------------------------------------------------ handoff / mode
    def set_capture_paused(self, paused: bool) -> None:
        """Temporarily hide overlay during capture_screen so Rivo's own banner never pollutes Vision OCR."""
        self._capture_paused = paused
        if paused:
            self.hide()
            return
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
            self.show()
            self.update()
            self._hide_flash_timer.start(1600)
        else:
            if self._marker is None and self._companion == "idle" and not self._ink:
                self._anim_timer.stop()
                self.hide()
            else:
                self.update()

    def set_navigation_mode(self, mode: NavigationMode) -> None:
        self._navigation_mode = mode
        self.update()

    # ------------------------------------------------------------------ companion
    def set_companion_state(
        self,
        state: CompanionState,
        *,
        x: float | None = None,
        y: float | None = None,
        label: str = "",
    ) -> None:
        """Move the Freefall companion to a screen point and set its state."""
        self._companion = state
        if x is not None and y is not None:
            self._companion_point = (float(x), float(y))
        self._companion_label = label.strip()[:90]
        if self._capture_paused:
            self.hide()
            return
        if not self._anim_timer.isActive():
            self._anim_timer.start(45)
        self._fit_primary_screen()
        self.show()
        self.update()

    def clear_companion(self) -> None:
        self._companion = "idle"
        self._companion_point = None
        self._companion_label = ""
        self._maybe_hide()

    # ------------------------------------------------------------------ ink / annotations
    def draw_circle(
        self,
        *,
        x: float,
        y: float,
        radius: float,
        color: str = "#38bdf8",
        label: str = "",
        ttl_ms: int = 4000,
    ) -> None:
        """Draw a Guide-mode circle (shows, never acts)."""
        self._ink.append(
            InkDrawing(
                kind="circle", x=float(x), y=float(y), radius=max(8.0, float(radius)),
                color=color, label=label.strip()[:90], ttl_ms=ttl_ms,
            )
        )
        self._show_ink()

    def draw_arrow(
        self,
        *,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color: str = "#38bdf8",
        label: str = "",
        ttl_ms: int = 4000,
    ) -> None:
        """Draw a Guide-mode arrow (shows, never acts)."""
        self._ink.append(
            InkDrawing(
                kind="arrow", x=float(x1), y=float(y1), x2=float(x2), y2=float(y2),
                color=color, label=label.strip()[:90], ttl_ms=ttl_ms,
            )
        )
        self._show_ink()

    def draw_highlight(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        color: str = "#38bdf8",
        label: str = "",
        ttl_ms: int = 4000,
    ) -> None:
        """Draw a Guide-mode highlight box (shows, never acts)."""
        self._ink.append(
            InkDrawing(
                kind="highlight", x=float(x), y=float(y), width=max(8.0, float(width)),
                height=max(8.0, float(height)), color=color,
                label=label.strip()[:90], ttl_ms=ttl_ms,
            )
        )
        self._show_ink()

    def clear_ink(self) -> None:
        """Remove all Guide ink drawings from the overlay."""
        self._ink.clear()
        self._maybe_hide()

    def _show_ink(self) -> None:
        if self._capture_paused:
            self.hide()
            return
        if not self._anim_timer.isActive():
            self._anim_timer.start(45)
        self._fit_primary_screen()
        self.show()
        self.update()

    def _expire_ink(self) -> None:
        now = __import__("time").monotonic()
        alive = [d for d in self._ink if (now - d.created_at) * 1000 < d.ttl_ms]
        if len(alive) != len(self._ink):
            self._ink = alive
            self.update()

    # ------------------------------------------------------------------ markers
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
        if (
            self._marker is None
            and self._companion == "idle"
            and not self._ink
            and self._handoff_state not in {"agent_acting", "waiting_approval"}
        ):
            self._anim_timer.stop()
            self.hide()
        else:
            self.update()

    # ------------------------------------------------------------------ animation
    def _tick(self) -> None:
        self._phase = (self._phase + 0.22) % (math.tau * 20)
        self.update()

    # ------------------------------------------------------------------ paint
    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        # 1. Glowing screen border during active handoff / approval / takeover flash
        if self._handoff_state in {"agent_acting", "waiting_approval", "paused_human"}:
            base = QColor(_BORDER_COLORS[self._handoff_state])
            border = QColor(base)
            border.setAlpha(int(120 + 80 * pulse))
            pen = QPen(border, 4.0)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(2, 2, rect.width() - 4, rect.height() - 4), 12, 12)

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

        # 2. Freefall companion dot: flies to target, colored by state
        if self._companion_point is not None and self._companion != "idle":
            cx, cy = self._companion_point
            color = QColor(_COMPANION_COLORS[self._companion])
            r_inner = 7.0
            r_outer = 14.0 + 6.0 * pulse
            # pulsing outer ring
            glow = QColor(color)
            glow.setAlpha(int(60 + 70 * pulse))
            painter.setBrush(glow)
            painter.setPen(QPen(color, 2.0))
            painter.drawEllipse(QRectF(cx - r_outer, cy - r_outer, r_outer * 2, r_outer * 2))
            # inner dot
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QRectF(cx - r_inner, cy - r_inner, r_inner * 2, r_inner * 2))
            # state label above
            if self._companion_label:
                font = QFont("SF Pro Text", 11)
                font.setBold(True)
                painter.setFont(font)
                fm = painter.fontMetrics()
                lw = fm.horizontalAdvance(self._companion_label) + 18
                lh = 22.0
                lx = max(12.0, min(rect.width() - lw - 12.0, cx - lw / 2.0))
                ly = max(60.0, cy - r_outer - lh - 8.0)
                painter.setBrush(QColor(15, 19, 28, 235))
                painter.setPen(QPen(color, 1.5))
                painter.drawRoundedRect(QRectF(lx, ly, lw, lh), 8, 8)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(QRectF(lx, ly, lw, lh), Qt.AlignmentFlag.AlignCenter, self._companion_label)

        # 3. Guide ink primitives (circle / arrow / highlight) — show, never act
        for d in self._ink:
            accent = QColor(d.color)
            glow = QColor(accent)
            glow.setAlpha(int(40 + 50 * pulse))
            painter.setBrush(glow)
            painter.setPen(QPen(accent, 2.0))
            if d.kind == "circle":
                painter.drawEllipse(QRectF(d.x - d.radius, d.y - d.radius, d.radius * 2, d.radius * 2))
            elif d.kind == "arrow":
                painter.drawLine(QLineF(d.x, d.y, d.x2, d.y2))
                head = 9.0
                dx = d.x2 - d.x
                dy = d.y2 - d.y
                length = math.hypot(dx, dy)
                if length > 0:
                    ux, uy = dx / length, dy / length
                    nx, ny = -uy, ux
                    painter.drawLine(QLineF(d.x2, d.y2, d.x2 - head * ux + head * 0.38 * nx, d.y2 - head * uy - head * 0.38 * ny))
                    painter.drawLine(QLineF(d.x2, d.y2, d.x2 - head * ux - head * 0.38 * nx, d.y2 - head * uy + head * 0.38 * ny))
            elif d.kind == "highlight":
                painter.drawRoundedRect(QRectF(d.x, d.y, d.width, d.height), 8, 8)
            if d.label:
                font = QFont("SF Pro Text", 11)
                font.setBold(True)
                painter.setFont(font)
                fm = painter.fontMetrics()
                lw = fm.horizontalAdvance(d.label) + 16
                lh = 22.0
                lx = max(12.0, min(rect.width() - lw - 12.0, d.x - lw / 2.0))
                ly = max(60.0, d.y - 10 - lh)
                painter.setBrush(QColor(15, 19, 28, 235))
                painter.setPen(QPen(accent, 1.5))
                painter.drawRoundedRect(QRectF(lx, ly, lw, lh), 8, 8)
                painter.setPen(QColor("#f8fafc"))
                painter.drawText(QRectF(lx, ly, lw, lh), Qt.AlignmentFlag.AlignCenter, d.label)

        # 4. Animated SkyDive target ring / highlight box + floating caption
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
