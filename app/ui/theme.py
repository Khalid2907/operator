"""Centralized Rivo Visual Identity, Design Tokens, Stylesheet & HiDPI SVG Asset Helpers."""

from pathlib import Path
from typing import Final

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

BRAND_ASSETS_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "assets" / "brand"
APP_ICON_SVG: Final[Path] = BRAND_ASSETS_DIR / "rivo-app-icon.svg"
MARK_SVG: Final[Path] = BRAND_ASSETS_DIR / "rivo-mark.svg"


class RivoTokens:
    """Single source of truth for Rivo's Obsidian & Kinetic Signal palette."""

    # Surfaces (4-tier obsidian elevation)
    BG_CANVAS: Final[str] = "#0A0C10"
    BG_SIDEBAR: Final[str] = "#0E1117"
    BG_SURFACE: Final[str] = "#131720"
    BG_ELEVATED: Final[str] = "#191F2C"
    BG_HOVER: Final[str] = "#202838"
    BG_INSET: Final[str] = "#0C0F15"

    # Hairline Borders
    BORDER_SUBTLE: Final[str] = "#1E2534"
    BORDER_DEFAULT: Final[str] = "#283144"
    BORDER_STRONG: Final[str] = "#36425A"

    # Typography
    TEXT_PRIMARY: Final[str] = "#F3F6FA"
    TEXT_SECONDARY: Final[str] = "#9BA6BC"
    TEXT_MUTED: Final[str] = "#636E85"

    # Semantic Signal Accents
    SIGNAL_MINT: Final[str] = "#10B981"
    SIGNAL_MINT_BRIGHT: Final[str] = "#34D399"
    SIGNAL_MINT_DARK: Final[str] = "#059669"
    FLOW_CYAN: Final[str] = "#06B6D4"
    FLOW_CYAN_LIGHT: Final[str] = "#67E8F9"
    DEEP_FOCUS: Final[str] = "#6366F1"
    DEEP_FOCUS_LIGHT: Final[str] = "#A5B4FC"
    SIGNAL_AMBER: Final[str] = "#F59E0B"
    SIGNAL_AMBER_LIGHT: Final[str] = "#FDE68A"
    SIGNAL_ROSE: Final[str] = "#F43F5E"
    SIGNAL_ROSE_LIGHT: Final[str] = "#FDA4AF"

    # Font Stacks
    FONT_UI: Final[str] = '"SF Pro Text", "SF Pro Display", -apple-system, "Helvetica Neue", Arial, sans-serif'
    FONT_MONO: Final[str] = '"SF Mono", "JetBrains Mono", Menlo, Monaco, monospace'


VOICE_STATE_COLORS: Final[dict[str, str]] = {
    "idle": RivoTokens.FLOW_CYAN,
    "listening": RivoTokens.SIGNAL_MINT,
    "thinking": RivoTokens.DEEP_FOCUS,
    "acting": RivoTokens.DEEP_FOCUS,
    "human_control": RivoTokens.SIGNAL_MINT,
    "speaking": RivoTokens.FLOW_CYAN,
    "approval": RivoTokens.SIGNAL_AMBER,
    "error": RivoTokens.SIGNAL_ROSE,
}


def render_svg_pixmap(svg_path: Path, size: int, *, dpr: float = 2.0) -> QPixmap:
    """Render any vector SVG brand mark into a crisp HiDPI QPixmap."""
    px = max(16, int(size * dpr))
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    if svg_path.exists():
        renderer = QSvgRenderer(str(svg_path))
        if renderer.isValid():
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            renderer.render(painter, QRectF(0, 0, float(px), float(px)))
            painter.end()
    pix.setDevicePixelRatio(dpr)
    return pix


def load_app_icon() -> QIcon:
    """Load Rivo's vector app icon across standard macOS UI sizes."""
    icon = QIcon()
    for sz in (32, 64, 128, 256):
        icon.addPixmap(render_svg_pixmap(APP_ICON_SVG, sz, dpr=1.0))
    return icon


def build_tray_status_icon(state: str = "ready") -> QIcon:
    """Render a Retina macOS menu-bar icon using Rivo's real mark + subtle status indicator dot."""
    dot_colors = {
        "listening": RivoTokens.SIGNAL_MINT,
        "acting": RivoTokens.DEEP_FOCUS,
        "paused": RivoTokens.SIGNAL_AMBER,
        "error": RivoTokens.SIGNAL_ROSE,
        "off": RivoTokens.TEXT_MUTED,
        "ready": RivoTokens.FLOW_CYAN,
    }
    pix = QPixmap(44, 44)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    if APP_ICON_SVG.exists():
        renderer = QSvgRenderer(str(APP_ICON_SVG))
        if renderer.isValid():
            renderer.render(painter, QRectF(2, 2, 38, 38))
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(RivoTokens.BG_ELEVATED))
        painter.drawRoundedRect(4, 4, 34, 34, 9, 9)

    # Bottom-right live status indicator dot with dark halo cutout
    dot = QColor(dot_colors.get(state, RivoTokens.FLOW_CYAN))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(RivoTokens.BG_CANVAS))
    painter.drawEllipse(28, 28, 15, 15)
    painter.setBrush(dot)
    painter.drawEllipse(30, 30, 11, 11)
    painter.end()
    return QIcon(pix)


RIVO_STYLESHEET: Final[str] = f"""
QMainWindow, QWidget {{
    background-color: {RivoTokens.BG_CANVAS};
    color: {RivoTokens.TEXT_PRIMARY};
    font-family: {RivoTokens.FONT_UI};
    font-size: 13px;
}}
QLabel {{
    background-color: transparent;
}}

/* Left Navigation Rail */
QFrame#sidebarRail {{
    background-color: {RivoTokens.BG_SIDEBAR};
    border-right: 1px solid {RivoTokens.BORDER_SUBTLE};
}}
QFrame#brandHeaderCard {{
    background-color: transparent;
    border-bottom: 1px solid {RivoTokens.BORDER_SUBTLE};
}}
QFrame#sidebarFooterCard {{
    background-color: {RivoTokens.BG_SURFACE};
    border: 1px solid {RivoTokens.BORDER_SUBTLE};
    border-radius: 10px;
}}
QPushButton[navItem="true"] {{
    background-color: transparent;
    color: {RivoTokens.TEXT_SECONDARY};
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 9px 12px;
    text-align: left;
    font-weight: 500;
    font-size: 13px;
}}
QPushButton[navItem="true"]:hover {{
    background-color: {RivoTokens.BG_SURFACE};
    color: {RivoTokens.TEXT_PRIMARY};
}}
QPushButton[navItem="true"][active="true"] {{
    background-color: rgba(16, 185, 129, 0.12);
    color: {RivoTokens.TEXT_PRIMARY};
    border: 1px solid rgba(16, 185, 129, 0.32);
    font-weight: 600;
}}

/* Top Bar & Surface Cards */
QFrame#topHeaderBar {{
    background-color: {RivoTokens.BG_SIDEBAR};
    border-bottom: 1px solid {RivoTokens.BORDER_SUBTLE};
}}
QFrame#surfaceCard {{
    background-color: {RivoTokens.BG_SURFACE};
    border: 1px solid {RivoTokens.BORDER_SUBTLE};
    border-radius: 12px;
}}
QFrame#composerDock {{
    background-color: {RivoTokens.BG_SURFACE};
    border: 1px solid {RivoTokens.BORDER_DEFAULT};
    border-radius: 14px;
}}
QFrame#welcomeHero {{
    background-color: {RivoTokens.BG_SURFACE};
    border: 1px solid {RivoTokens.BORDER_SUBTLE};
    border-radius: 12px;
}}

/* Text Displays, Inputs, Dropdowns & Tables */
QTextEdit, QLineEdit, QComboBox, QSpinBox, QTableWidget {{
    background-color: {RivoTokens.BG_INSET};
    border: 1px solid {RivoTokens.BORDER_DEFAULT};
    border-radius: 8px;
    padding: 7px 10px;
    color: {RivoTokens.TEXT_PRIMARY};
    selection-background-color: rgba(16, 185, 129, 0.35);
}}
QLineEdit#composerInput {{
    background-color: transparent;
    border: none;
    padding: 8px 6px;
    font-size: 13.5px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border: 1px solid {RivoTokens.SIGNAL_MINT};
}}
QLineEdit#composerInput:focus {{
    border: none;
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {RivoTokens.BG_ELEVATED};
    border: 1px solid {RivoTokens.BORDER_STRONG};
    color: {RivoTokens.TEXT_PRIMARY};
    selection-background-color: rgba(16, 185, 129, 0.25);
}}

QTableWidget {{
    alternate-background-color: #11151E;
    gridline-color: {RivoTokens.BORDER_SUBTLE};
    border-radius: 10px;
}}
QTableWidget::item {{
    padding: 6px 8px;
}}
QTableWidget::item:selected {{
    background-color: rgba(16, 185, 129, 0.18);
    color: {RivoTokens.TEXT_PRIMARY};
}}
QHeaderView::section {{
    background-color: {RivoTokens.BG_SURFACE};
    color: {RivoTokens.TEXT_SECONDARY};
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid {RivoTokens.BORDER_DEFAULT};
    font-weight: 600;
    font-size: 12px;
}}

/* Buttons */
QPushButton {{
    background-color: {RivoTokens.SIGNAL_MINT};
    color: #041A13;
    border: none;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: {RivoTokens.SIGNAL_MINT_BRIGHT};
}}
QPushButton:disabled {{
    background-color: {RivoTokens.BG_ELEVATED};
    color: {RivoTokens.TEXT_MUTED};
}}
QPushButton#talkMainBtn {{
    background-color: {RivoTokens.SIGNAL_MINT};
    color: #041A13;
    border-radius: 10px;
    padding: 8px 16px;
    font-weight: 700;
}}
QPushButton#talkMainBtn:hover {{
    background-color: {RivoTokens.SIGNAL_MINT_BRIGHT};
}}
QPushButton#sendMainBtn {{
    background-color: {RivoTokens.BG_ELEVATED};
    color: {RivoTokens.TEXT_PRIMARY};
    border: 1px solid {RivoTokens.BORDER_STRONG};
    border-radius: 10px;
    padding: 8px 16px;
}}
QPushButton#sendMainBtn:hover {{
    background-color: {RivoTokens.BG_HOVER};
    border-color: {RivoTokens.SIGNAL_MINT};
}}
QPushButton#dangerBtn {{
    background-color: {RivoTokens.SIGNAL_ROSE};
    color: #ffffff;
}}
QPushButton#dangerBtn:hover {{
    background-color: #E11D48;
}}
QPushButton#secondaryBtn {{
    background-color: {RivoTokens.BG_ELEVATED};
    color: {RivoTokens.TEXT_PRIMARY};
    border: 1px solid {RivoTokens.BORDER_DEFAULT};
}}
QPushButton#secondaryBtn:hover {{
    background-color: {RivoTokens.BG_HOVER};
    border-color: {RivoTokens.BORDER_STRONG};
}}
QPushButton#chipBtn {{
    background-color: {RivoTokens.BG_ELEVATED};
    color: {RivoTokens.TEXT_SECONDARY};
    border: 1px solid {RivoTokens.BORDER_DEFAULT};
    border-radius: 14px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#chipBtn:hover {{
    background-color: rgba(16, 185, 129, 0.12);
    color: {RivoTokens.TEXT_PRIMARY};
    border-color: rgba(16, 185, 129, 0.45);
}}

/* Checkboxes & Scrollbars */
QCheckBox {{
    spacing: 8px;
    color: {RivoTokens.TEXT_PRIMARY};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {RivoTokens.BORDER_STRONG};
    background-color: {RivoTokens.BG_INSET};
}}
QCheckBox::indicator:checked {{
    background-color: {RivoTokens.SIGNAL_MINT};
    border-color: {RivoTokens.SIGNAL_MINT};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {RivoTokens.BORDER_STRONG};
    border-radius: 4px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QSplitter::handle {{
    background-color: {RivoTokens.BORDER_SUBTLE};
    width: 1px;
}}
"""
