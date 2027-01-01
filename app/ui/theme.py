"""Rivo Design System — Color Tokens (Dark & Light), Typography, Motion, Icons & Stylesheet."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

BRAND_ASSETS_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "assets" / "brand"
APP_ICON_SVG: Final[Path] = BRAND_ASSETS_DIR / "rivo-app-icon.svg"
MARK_SVG: Final[Path] = BRAND_ASSETS_DIR / "rivo-mark.svg"

ThemeMode = Literal["dark", "light"]


@dataclass(frozen=True)
class ThemePalette:
    mode: ThemeMode
    bg_canvas: str
    bg_sidebar: str
    bg_surface: str
    bg_elevated: str
    bg_hover: str
    bg_inset: str
    bg_user_msg: str
    bg_code: str
    border_subtle: str
    border_default: str
    border_strong: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_bright: str
    accent_dark: str
    accent_soft: str
    cyan: str
    cyan_light: str
    indigo: str
    indigo_light: str
    amber: str
    amber_light: str
    rose: str
    rose_light: str
    btn_primary_fg: str
    table_alt: str


DARK_PALETTE: Final[ThemePalette] = ThemePalette(
    mode="dark",
    bg_canvas="#0B0D11",
    bg_sidebar="#0F1218",
    bg_surface="#141821",
    bg_elevated="#1B212E",
    bg_hover="#222A3A",
    bg_inset="#0E1117",
    bg_user_msg="#171C26",
    bg_code="#0D1016",
    border_subtle="#1D2330",
    border_default="#273042",
    border_strong="#37435B",
    text_primary="#F2F5FA",
    text_secondary="#9CA7BC",
    text_muted="#667188",
    accent="#10B981",
    accent_bright="#34D399",
    accent_dark="#059669",
    accent_soft="rgba(16, 185, 129, 0.13)",
    cyan="#06B6D4",
    cyan_light="#67E8F9",
    indigo="#6366F1",
    indigo_light="#A5B4FC",
    amber="#F59E0B",
    amber_light="#FDE68A",
    rose="#F43F5E",
    rose_light="#FDA4AF",
    btn_primary_fg="#031912",
    table_alt="#11151E",
)

LIGHT_PALETTE: Final[ThemePalette] = ThemePalette(
    mode="light",
    bg_canvas="#FAFAFC",
    bg_sidebar="#F3F4F7",
    bg_surface="#FFFFFF",
    bg_elevated="#F0F2F6",
    bg_hover="#E5E8F0",
    bg_inset="#F7F8FA",
    bg_user_msg="#EEF1F6",
    bg_code="#F4F6FA",
    border_subtle="#E6E9F0",
    border_default="#D7DCE6",
    border_strong="#BDC5D4",
    text_primary="#111827",
    text_secondary="#4B5563",
    text_muted="#6B7280",
    accent="#059669",
    accent_bright="#10B981",
    accent_dark="#047857",
    accent_soft="rgba(5, 150, 105, 0.10)",
    cyan="#0891B2",
    cyan_light="#0E7490",
    indigo="#4F46E5",
    indigo_light="#4338CA",
    amber="#D97706",
    amber_light="#B45309",
    rose="#E11D48",
    rose_light="#BE123C",
    btn_primary_fg="#FFFFFF",
    table_alt="#F8F9FB",
)


def get_palette(mode: str = "dark") -> ThemePalette:
    return LIGHT_PALETTE if str(mode).lower() == "light" else DARK_PALETTE


class RivoTokens:
    """Design system tokens: colors, typography, spacing, radii, and motion durations."""

    # Surfaces (dark defaults kept for backwards compatibility)
    BG_CANVAS: Final[str] = DARK_PALETTE.bg_canvas
    BG_SIDEBAR: Final[str] = DARK_PALETTE.bg_sidebar
    BG_SURFACE: Final[str] = DARK_PALETTE.bg_surface
    BG_ELEVATED: Final[str] = DARK_PALETTE.bg_elevated
    BG_HOVER: Final[str] = DARK_PALETTE.bg_hover
    BG_INSET: Final[str] = DARK_PALETTE.bg_inset

    # Hairline Borders
    BORDER_SUBTLE: Final[str] = DARK_PALETTE.border_subtle
    BORDER_DEFAULT: Final[str] = DARK_PALETTE.border_default
    BORDER_STRONG: Final[str] = DARK_PALETTE.border_strong

    # Typography
    TEXT_PRIMARY: Final[str] = DARK_PALETTE.text_primary
    TEXT_SECONDARY: Final[str] = DARK_PALETTE.text_secondary
    TEXT_MUTED: Final[str] = DARK_PALETTE.text_muted

    # Semantic Signal Accents
    SIGNAL_MINT: Final[str] = DARK_PALETTE.accent
    SIGNAL_MINT_BRIGHT: Final[str] = DARK_PALETTE.accent_bright
    SIGNAL_MINT_DARK: Final[str] = DARK_PALETTE.accent_dark
    FLOW_CYAN: Final[str] = DARK_PALETTE.cyan
    FLOW_CYAN_LIGHT: Final[str] = DARK_PALETTE.cyan_light
    DEEP_FOCUS: Final[str] = DARK_PALETTE.indigo
    DEEP_FOCUS_LIGHT: Final[str] = DARK_PALETTE.indigo_light
    SIGNAL_AMBER: Final[str] = DARK_PALETTE.amber
    SIGNAL_AMBER_LIGHT: Final[str] = DARK_PALETTE.amber_light
    SIGNAL_ROSE: Final[str] = DARK_PALETTE.rose
    SIGNAL_ROSE_LIGHT: Final[str] = DARK_PALETTE.rose_light

    # Font Stacks
    FONT_UI: Final[str] = '"SF Pro Text", "SF Pro Display", -apple-system, "Helvetica Neue", Arial, sans-serif'
    FONT_MONO: Final[str] = '"SF Mono", "JetBrains Mono", Menlo, Monaco, monospace'

    # Spacing Scale (px)
    SPACE_XS: Final[int] = 4
    SPACE_SM: Final[int] = 8
    SPACE_MD: Final[int] = 14
    SPACE_LG: Final[int] = 20
    SPACE_XL: Final[int] = 28

    # Radius Scale (px)
    RADIUS_SM: Final[int] = 6
    RADIUS_MD: Final[int] = 10
    RADIUS_LG: Final[int] = 14
    RADIUS_PILL: Final[int] = 18

    # Motion Durations (ms)
    DURATION_FAST_MS: Final[int] = 120
    DURATION_BASE_MS: Final[int] = 180
    DURATION_SLOW_MS: Final[int] = 260


# All 11 explicit voice states + legacy handoff aliases
VOICE_STATE_COLORS: Final[dict[str, str]] = {
    "idle": RivoTokens.FLOW_CYAN,
    "wake_word_detected": RivoTokens.SIGNAL_MINT_BRIGHT,
    "listening": RivoTokens.SIGNAL_MINT,
    "speech_detected": RivoTokens.SIGNAL_MINT_BRIGHT,
    "transcribing": RivoTokens.SIGNAL_MINT_BRIGHT,
    "finalizing": RivoTokens.FLOW_CYAN_LIGHT,
    "understanding": RivoTokens.DEEP_FOCUS_LIGHT,
    "executing": RivoTokens.DEEP_FOCUS,
    "thinking": RivoTokens.DEEP_FOCUS,
    "acting": RivoTokens.DEEP_FOCUS,
    "human_control": RivoTokens.SIGNAL_MINT,
    "speaking": RivoTokens.FLOW_CYAN,
    "interrupted": RivoTokens.SIGNAL_AMBER,
    "approval": RivoTokens.SIGNAL_AMBER,
    "error": RivoTokens.SIGNAL_ROSE,
}

# Minimal 16px Lucide-style monochrome stroke SVG icon paths (consistent 1.7px stroke)
_ICON_PATHS: Final[dict[str, str]] = {
    "chat": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "tasks": '<path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
    "computer": '<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
    "files": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
    "memory": '<circle cx="12" cy="12" r="9"/><path d="M12 8v4l3 3"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
    "sidebar": '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/>',
    "activity": '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
    "mic": '<path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/>',
    "paperclip": '<path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
    "send": '<line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>',
    "copy": '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    "search": '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
}


def make_glyph_icon(name: str, color: str = "#9CA7BC", size: int = 16) -> QIcon:
    """Render a crisp 2x HiDPI monochrome SVG icon from the design system library."""
    body = _ICON_PATHS.get(name, _ICON_PATHS["chat"])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )
    px = max(16, int(size * 2))
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    if renderer.isValid():
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, float(px), float(px)))
        painter.end()
    pix.setDevicePixelRatio(2.0)
    return QIcon(pix)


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
        "transcribing": RivoTokens.SIGNAL_MINT_BRIGHT,
        "acting": RivoTokens.DEEP_FOCUS,
        "executing": RivoTokens.DEEP_FOCUS,
        "paused": RivoTokens.SIGNAL_AMBER,
        "interrupted": RivoTokens.SIGNAL_AMBER,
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

    dot = QColor(dot_colors.get(state, RivoTokens.FLOW_CYAN))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(RivoTokens.BG_CANVAS))
    painter.drawEllipse(28, 28, 15, 15)
    painter.setBrush(dot)
    painter.drawEllipse(30, 30, 11, 11)
    painter.end()
    return QIcon(pix)


def build_stylesheet(mode: str = "dark") -> str:
    """Generate the calm, minimal, high-contrast QSS stylesheet for Dark or Light mode."""
    p = get_palette(mode)
    return f"""
QMainWindow, QWidget {{
    background-color: {p.bg_canvas};
    color: {p.text_primary};
    font-family: {RivoTokens.FONT_UI};
    font-size: 13px;
}}
QLabel {{
    background-color: transparent;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}

/* Collapsible Navigation Sidebar */
QFrame#sidebarRail {{
    background-color: {p.bg_sidebar};
    border-right: 1px solid {p.border_subtle};
}}
QFrame#sidebarFooterCard {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_subtle};
    border-radius: 10px;
}}
QPushButton[navItem="true"] {{
    background-color: transparent;
    color: {p.text_secondary};
    border: none;
    border-radius: 8px;
    padding: 8px 10px;
    text-align: left;
    font-weight: 500;
    font-size: 13px;
}}
QPushButton[navItem="true"]:hover {{
    background-color: {p.bg_hover};
    color: {p.text_primary};
}}
QPushButton[navItem="true"][active="true"] {{
    background-color: {p.accent_soft};
    color: {p.text_primary};
    font-weight: 600;
}}
QPushButton#newChatBtn {{
    background-color: {p.bg_elevated};
    color: {p.text_primary};
    border: 1px solid {p.border_default};
    border-radius: 9px;
    padding: 8px 12px;
    text-align: left;
    font-weight: 600;
}}
QPushButton#newChatBtn:hover {{
    background-color: {p.bg_hover};
    border-color: {p.accent};
}}
QListWidget#conversationList {{
    background-color: transparent;
    border: none;
    outline: none;
    padding: 2px 0;
}}
QListWidget#conversationList::item {{
    color: {p.text_secondary};
    padding: 7px 10px;
    border-radius: 7px;
    margin: 1px 0;
}}
QListWidget#conversationList::item:hover {{
    background-color: {p.bg_hover};
    color: {p.text_primary};
}}
QListWidget#conversationList::item:selected {{
    background-color: {p.bg_elevated};
    color: {p.text_primary};
    font-weight: 600;
}}

/* Top Bar, Activity Panel & Calm Surfaces */
QFrame#topHeaderBar {{
    background-color: {p.bg_canvas};
    border-bottom: 1px solid {p.border_subtle};
}}
QFrame#activityPanel {{
    background-color: {p.bg_sidebar};
    border-left: 1px solid {p.border_subtle};
}}
QFrame#surfaceCard {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_subtle};
    border-radius: 12px;
}}
QFrame#subtleCard {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_subtle};
    border-radius: 10px;
}}
QFrame#composerDock {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_default};
    border-radius: 16px;
}}
QFrame#voiceStrip {{
    background-color: {p.bg_surface};
    border: 1px solid {p.border_subtle};
    border-radius: 12px;
}}
QFrame#approvalBanner {{
    background-color: {p.bg_surface};
    border: 1px solid {p.amber};
    border-radius: 12px;
}}
QFrame#userMessageCard {{
    background-color: {p.bg_user_msg};
    border: 1px solid {p.border_subtle};
    border-radius: 14px;
}}
QFrame#assistantMessageBlock {{
    background-color: transparent;
    border: none;
}}

/* Inputs, Dropdowns, Tables */
QTextEdit, QPlainTextEdit, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {{
    background-color: {p.bg_inset};
    border: 1px solid {p.border_default};
    border-radius: 8px;
    padding: 7px 10px;
    color: {p.text_primary};
    selection-background-color: {p.accent_soft};
}}
QLineEdit#sidebarSearch {{
    background-color: {p.bg_inset};
    border: 1px solid {p.border_subtle};
    border-radius: 8px;
    padding: 6px 9px;
    font-size: 12px;
}}
QLineEdit#composerInput {{
    background-color: transparent;
    border: none;
    padding: 8px 6px;
    font-size: 14px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {{
    border: 1px solid {p.accent};
}}
QLineEdit#composerInput:focus {{
    border: none;
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {p.bg_elevated};
    border: 1px solid {p.border_strong};
    color: {p.text_primary};
    selection-background-color: {p.accent_soft};
}}

QTableWidget {{
    alternate-background-color: {p.table_alt};
    gridline-color: {p.border_subtle};
    border-radius: 10px;
}}
QTableWidget::item {{
    padding: 6px 8px;
}}
QTableWidget::item:selected {{
    background-color: {p.accent_soft};
    color: {p.text_primary};
}}
QHeaderView::section {{
    background-color: {p.bg_surface};
    color: {p.text_secondary};
    padding: 8px 10px;
    border: none;
    border-bottom: 1px solid {p.border_default};
    font-weight: 600;
    font-size: 11.5px;
}}

/* Buttons */
QPushButton {{
    background-color: {p.accent};
    color: {p.btn_primary_fg};
    border: none;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: {p.accent_bright};
}}
QPushButton:disabled {{
    background-color: {p.bg_elevated};
    color: {p.text_muted};
}}
QPushButton#ghostBtn {{
    background-color: transparent;
    color: {p.text_secondary};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 5px 9px;
    font-weight: 500;
    font-size: 12px;
}}
QPushButton#ghostBtn:hover {{
    background-color: {p.bg_hover};
    color: {p.text_primary};
}}
QPushButton#secondaryBtn {{
    background-color: {p.bg_elevated};
    color: {p.text_primary};
    border: 1px solid {p.border_default};
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton#secondaryBtn:hover {{
    background-color: {p.bg_hover};
    border-color: {p.border_strong};
}}
QPushButton#dangerBtn {{
    background-color: {p.rose};
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
}}
QPushButton#dangerBtn:hover {{
    background-color: #BE123C;
}}
QPushButton#talkMainBtn {{
    background-color: {p.accent};
    color: {p.btn_primary_fg};
    border-radius: 10px;
    padding: 8px 14px;
    font-weight: 700;
}}
QPushButton#talkMainBtn:hover {{
    background-color: {p.accent_bright};
}}
QPushButton#sendMainBtn {{
    background-color: {p.text_primary};
    color: {p.bg_canvas};
    border: none;
    border-radius: 10px;
    padding: 8px 16px;
    font-weight: 700;
}}
QPushButton#sendMainBtn:hover {{
    background-color: {p.accent};
    color: {p.btn_primary_fg};
}}
QPushButton#sendMainBtn:disabled {{
    background-color: {p.bg_elevated};
    color: {p.text_muted};
}}
QPushButton#chipBtn {{
    background-color: {p.bg_surface};
    color: {p.text_secondary};
    border: 1px solid {p.border_default};
    border-radius: 16px;
    padding: 7px 14px;
    font-size: 12.5px;
    font-weight: 500;
}}
QPushButton#chipBtn:hover {{
    background-color: {p.accent_soft};
    color: {p.text_primary};
    border-color: {p.accent};
}}

/* Checkboxes & Scrollbars */
QCheckBox {{
    spacing: 8px;
    color: {p.text_primary};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {p.border_strong};
    background-color: {p.bg_inset};
}}
QCheckBox::indicator:checked {{
    background-color: {p.accent};
    border-color: {p.accent};
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {p.border_strong};
    border-radius: 3.5px;
    min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {p.border_strong};
    border-radius: 3.5px;
    min-width: 24px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}
QSplitter::handle {{
    background-color: {p.border_subtle};
    width: 1px;
}}
"""


RIVO_STYLESHEET: Final[str] = build_stylesheet("dark")
