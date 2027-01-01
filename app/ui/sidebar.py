"""Collapsible, compact navigation sidebar with searchable Recent Conversations."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.theme import (
    APP_ICON_SVG,
    RivoTokens,
    get_palette,
    make_glyph_icon,
    render_svg_pixmap,
)


class CollapsibleSidebar(QFrame):
    """Minimal collapsible left sidebar (244 px expanded <-> 58 px rail)."""

    nav_selected = Signal(int)
    new_conversation_requested = Signal()
    conversation_selected = Signal(int)
    conversation_renamed = Signal(int, str)
    conversation_deleted = Signal(int)
    conversation_search_changed = Signal(str)
    mic_toggled = Signal()

    EXPANDED_WIDTH = 244
    COLLAPSED_WIDTH = 58

    NAV_SPEC: tuple[tuple[str, str, str], ...] = (
        ("Workspace", "chat", "Natural-language chat, voice & live tasks"),
        ("Tasks", "tasks", "Structured tasks, steps, pause/resume & history"),
        ("Computer Activity", "computer", "Live active app, window, browser & screen state"),
        ("Files", "files", "Browse, preview & organize Downloads and workspace"),
        ("Memory", "memory", "Personal memory & Personal Voice Engine"),
        ("Settings", "settings", "General, AI models, voice, autonomy & permissions"),
        ("Integrations", "settings", "Connected accounts (Gmail, Google Calendar) & OAuth scopes"),
    )

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("sidebarRail")
        self._theme = theme
        self._collapsed = False
        self._reduced_motion = False
        self._active_idx = 0
        self._anim: QPropertyAnimation | None = None
        self.setFixedWidth(self.EXPANDED_WIDTH)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 12, 10, 12)
        lay.setSpacing(8)

        # Header: RIVO mark + wordmark + collapse button
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.logo_lbl = QLabel()
        self.logo_lbl.setFixedSize(28, 28)
        self.logo_lbl.setPixmap(render_svg_pixmap(APP_ICON_SVG, 28))
        hdr.addWidget(self.logo_lbl)

        self.wordmark_lbl = QLabel("RIVO")
        self.wordmark_lbl.setStyleSheet(
            f"font-size: 14.5px; font-weight: 800; letter-spacing: 2.6px; color: {get_palette(theme).text_primary};"
        )
        hdr.addWidget(self.wordmark_lbl)
        hdr.addStretch()

        self.collapse_btn = QPushButton("")
        self.collapse_btn.setObjectName("ghostBtn")
        self.collapse_btn.setFixedSize(28, 28)
        self.collapse_btn.setToolTip("Collapse / expand sidebar (Cmd+\\)")
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.clicked.connect(self.toggle_collapsed)
        hdr.addWidget(self.collapse_btn)
        lay.addLayout(hdr)

        # New Conversation primary action
        self.new_chat_btn = QPushButton(" New Conversation")
        self.new_chat_btn.setObjectName("newChatBtn")
        self.new_chat_btn.setToolTip("Start a new conversation (Cmd+N)")
        self.new_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_chat_btn.clicked.connect(self.new_conversation_requested.emit)
        lay.addWidget(self.new_chat_btn)

        # Primary navigation list
        self._nav_buttons: list[QPushButton] = []
        for idx, (label, icon_key, tip) in enumerate(self.NAV_SPEC):
            btn = QPushButton(f"  {label}")
            btn.setProperty("navItem", True)
            btn.setProperty("active", idx == 0)
            btn.setProperty("iconKey", icon_key)
            btn.setProperty("fullLabel", label)
            btn.setIconSize(QSize(16, 16))
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, i=idx: self._on_nav_clicked(i))
            lay.addWidget(btn)
            self._nav_buttons.append(btn)

        # Recent Conversations section (hidden cleanly when collapsed)
        self.recent_container = QWidget()
        rec_lay = QVBoxLayout(self.recent_container)
        rec_lay.setContentsMargins(0, 8, 0, 0)
        rec_lay.setSpacing(6)

        self.recent_hdr = QLabel("RECENT")
        self.recent_hdr.setStyleSheet(
            f"font-size: 10px; font-weight: 700; letter-spacing: 0.9px; color: {RivoTokens.TEXT_MUTED}; padding-left: 4px;"
        )
        rec_lay.addWidget(self.recent_hdr)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("sidebarSearch")
        self.search_input.setPlaceholderText("Search conversations…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.conversation_search_changed.emit)
        rec_lay.addWidget(self.search_input)

        self.conv_list = QListWidget()
        self.conv_list.setObjectName("conversationList")
        self.conv_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.conv_list.customContextMenuRequested.connect(self._on_conv_context_menu)
        self.conv_list.itemClicked.connect(self._on_conv_clicked)
        rec_lay.addWidget(self.conv_list, stretch=1)

        lay.addWidget(self.recent_container, stretch=1)

        # Minimal live status footer (Mic pill + active model)
        self.footer_card = QFrame()
        self.footer_card.setObjectName("sidebarFooterCard")
        fc_lay = QVBoxLayout(self.footer_card)
        fc_lay.setContentsMargins(10, 8, 10, 8)
        fc_lay.setSpacing(5)

        self.mic_pill_btn = QPushButton("Mic: Always On")
        self.mic_pill_btn.setObjectName("secondaryBtn")
        self.mic_pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_pill_btn.setToolTip("Toggle always-on live voice control")
        self.mic_pill_btn.clicked.connect(self.mic_toggled.emit)

        self.model_meta_lbl = QLabel("qwen3.5:4b • Balanced")
        self.model_meta_lbl.setStyleSheet(
            f"font-size: 11px; color: {RivoTokens.TEXT_MUTED}; font-family: {RivoTokens.FONT_MONO};"
        )
        fc_lay.addWidget(self.mic_pill_btn)
        fc_lay.addWidget(self.model_meta_lbl)
        lay.addWidget(self.footer_card)

        self.apply_theme(theme)

    def apply_theme(self, theme: str) -> None:
        self._theme = theme
        p = get_palette(theme)
        self.wordmark_lbl.setStyleSheet(
            f"font-size: 14.5px; font-weight: 800; letter-spacing: 2.6px; color: {p.text_primary};"
        )
        self.collapse_btn.setIcon(make_glyph_icon("sidebar", p.text_secondary, 15))
        self.new_chat_btn.setIcon(make_glyph_icon("plus", p.accent, 15))
        for idx, btn in enumerate(self._nav_buttons):
            ic_color = p.accent if idx == self._active_idx else p.text_secondary
            btn.setIcon(make_glyph_icon(str(btn.property("iconKey")), ic_color, 15))

    def set_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = bool(enabled)

    def _on_nav_clicked(self, index: int) -> None:
        self.set_active_nav(index)
        self.nav_selected.emit(index)

    def set_active_nav(self, index: int) -> None:
        self._active_idx = index
        p = get_palette(self._theme)
        for i, btn in enumerate(self._nav_buttons):
            active = i == index
            btn.setProperty("active", active)
            btn.setIcon(make_glyph_icon(str(btn.property("iconKey")), p.accent if active else p.text_secondary, 15))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        target_w = self.COLLAPSED_WIDTH if collapsed else self.EXPANDED_WIDTH

        self.logo_lbl.setVisible(not collapsed)
        self.wordmark_lbl.setVisible(not collapsed)
        self.recent_container.setVisible(not collapsed)
        self.footer_card.setVisible(not collapsed)
        self.new_chat_btn.setText("" if collapsed else " New Conversation")
        for btn in self._nav_buttons:
            btn.setText("" if collapsed else f"  {btn.property('fullLabel')}")

        if self._reduced_motion:
            self.setMinimumWidth(target_w)
            self.setMaximumWidth(target_w)
            return

        anim = QPropertyAnimation(self, b"maximumWidth", self)
        anim.setDuration(RivoTokens.DURATION_BASE_MS)
        anim.setStartValue(self.width())
        anim.setEndValue(target_w)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self.setMinimumWidth(int(v)))
        self._anim = anim
        anim.start()

    def set_conversations(self, conversations: list[dict[str, Any]], active_id: int | None) -> None:
        self.conv_list.blockSignals(True)
        self.conv_list.clear()
        for conv in conversations:
            cid = int(conv["id"])
            title = str(conv.get("title") or "Untitled")
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, cid)
            item.setToolTip(f"{title} ({conv.get('message_count', 0)} messages)")
            self.conv_list.addItem(item)
            if active_id is not None and cid == active_id:
                self.conv_list.setCurrentItem(item)
        self.conv_list.blockSignals(False)

    def set_footer_status(self, *, mic_text: str, mic_active: bool, model_summary: str) -> None:
        self.mic_pill_btn.setText(mic_text)
        if mic_active:
            self.mic_pill_btn.setStyleSheet(
                "background-color: rgba(16, 185, 129, 0.16); color: #34D399; "
                "border: 1px solid rgba(16, 185, 129, 0.42); border-radius: 8px; padding: 6px 10px; font-weight: 600;"
            )
        else:
            self.mic_pill_btn.setStyleSheet("")
        self.model_meta_lbl.setText(model_summary)

    def _on_conv_clicked(self, item: QListWidgetItem) -> None:
        cid = item.data(Qt.ItemDataRole.UserRole)
        if cid is not None:
            self.conversation_selected.emit(int(cid))

    def _on_conv_context_menu(self, pos: Any) -> None:
        item = self.conv_list.itemAt(pos)
        if item is None:
            return
        cid = int(item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self)
        ren = menu.addAction("Rename Conversation…")
        dl = menu.addAction("Delete Conversation")
        chosen = menu.exec(self.conv_list.mapToGlobal(pos))
        if chosen is ren:
            new_title, ok = QInputDialog.getText(
                self,
                "Rename Conversation",
                "Title:",
                text=item.text(),
            )
            if ok and new_title.strip():
                self.conversation_renamed.emit(cid, new_title.strip())
        elif chosen is dl:
            self.conversation_deleted.emit(cid)
