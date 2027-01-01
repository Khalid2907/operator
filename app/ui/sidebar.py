"""Clean, sectioned collapsible sidebar with compact header and bottom profile + gear bar."""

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
    """Minimal, sectioned left sidebar (236 px expanded <-> 56 px icon rail)."""

    nav_selected = Signal(int)
    new_conversation_requested = Signal()
    conversation_selected = Signal(int)
    conversation_renamed = Signal(int, str)
    conversation_deleted = Signal(int)
    conversation_search_changed = Signal(str)
    mic_toggled = Signal()

    EXPANDED_WIDTH = 236
    COLLAPSED_WIDTH = 56

    # (nav_index, label, icon_key, tooltip)
    WORKSPACE_NAV: tuple[tuple[int, str, str, str], ...] = (
        (0, "Chat", "chat", "Workspace & conversation"),
        (1, "Tasks", "tasks", "Active & past tasks"),
        (2, "Computer", "computer", "Live screen & desktop activity"),
        (3, "Files", "files", "Browse & organize files"),
    )
    SYSTEM_NAV: tuple[tuple[int, str, str, str], ...] = (
        (6, "Integrations", "plug", "Gmail, Calendar & connectors"),
        (4, "Memory", "memory", "Personal memory & style"),
    )

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("sidebarRail")
        self._theme = theme
        self._collapsed = False
        self._reduced_motion = False
        self._active_idx = 0
        self._mic_active = False
        self._anim: QPropertyAnimation | None = None
        self.setFixedWidth(self.EXPANDED_WIDTH)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        # ── Top Header: Brand mark + compact '+' and collapse icon buttons ─
        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 0)
        hdr.setSpacing(6)

        self.logo_lbl = QLabel()
        self.logo_lbl.setFixedSize(22, 22)
        self.logo_lbl.setPixmap(render_svg_pixmap(APP_ICON_SVG, 22))
        hdr.addWidget(self.logo_lbl)

        self.wordmark_lbl = QLabel("RIVO")
        hdr.addWidget(self.wordmark_lbl)
        hdr.addStretch()

        self.new_chat_btn = QPushButton("")
        self.new_chat_btn.setObjectName("iconBtn")
        self.new_chat_btn.setFixedSize(28, 28)
        self.new_chat_btn.setIconSize(QSize(15, 15))
        self.new_chat_btn.setToolTip("New chat (Cmd+N)")
        self.new_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_chat_btn.clicked.connect(self.new_conversation_requested.emit)
        hdr.addWidget(self.new_chat_btn)

        self.collapse_btn = QPushButton("")
        self.collapse_btn.setObjectName("iconBtn")
        self.collapse_btn.setFixedSize(28, 28)
        self.collapse_btn.setIconSize(QSize(15, 15))
        self.collapse_btn.setToolTip("Toggle sidebar (Cmd+\\)")
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.clicked.connect(self.toggle_collapsed)
        hdr.addWidget(self.collapse_btn)
        lay.addLayout(hdr)

        # ── Navigation Sections (Workspace + System) ──────────────────────
        self._nav_buttons: dict[int, QPushButton] = {}
        self._section_labels: list[QLabel] = []
        self._dividers: list[QFrame] = []

        self._add_nav_section(lay, "WORKSPACE", self.WORKSPACE_NAV)
        self._add_divider(lay)
        self._add_nav_section(lay, "SYSTEM", self.SYSTEM_NAV)
        self._add_divider(lay)

        # ── Recent Conversations Section ──────────────────────────────────
        self.recent_container = QWidget()
        self.recent_container.setObjectName("transparentContainer")
        rec_lay = QVBoxLayout(self.recent_container)
        rec_lay.setContentsMargins(0, 0, 0, 0)
        rec_lay.setSpacing(8)

        self.recent_hdr = QLabel("RECENT")
        self.recent_hdr.setProperty("sectionHeader", True)
        rec_lay.addWidget(self.recent_hdr)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("sidebarSearch")
        self.search_input.setPlaceholderText("Search…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedHeight(28)
        self.search_input.textChanged.connect(self.conversation_search_changed.emit)
        rec_lay.addWidget(self.search_input)

        self.conv_list = QListWidget()
        self.conv_list.setObjectName("conversationList")
        self.conv_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.conv_list.customContextMenuRequested.connect(self._on_conv_context_menu)
        self.conv_list.itemClicked.connect(self._on_conv_clicked)
        rec_lay.addWidget(self.conv_list, stretch=1)

        lay.addWidget(self.recent_container, stretch=1)

        # Spacer keeps the bottom utility bar pinned when the sidebar is collapsed
        self._collapse_spacer = QWidget()
        self._collapse_spacer.setObjectName("transparentContainer")
        self._collapse_spacer.setVisible(False)
        lay.addWidget(self._collapse_spacer, stretch=1)

        # ── Compact Bottom Bar: Profile + Mic Icon + Settings Gear Icon ───
        self.footer_card = QFrame()
        self.footer_card.setObjectName("sidebarFooterBar")
        fc_lay = QHBoxLayout(self.footer_card)
        fc_lay.setContentsMargins(0, 10, 0, 0)
        fc_lay.setSpacing(4)

        self.profile_btn = QPushButton("  Profile")
        self.profile_btn.setObjectName("profileBtn")
        self.profile_btn.setIconSize(QSize(15, 15))
        self.profile_btn.setFixedHeight(30)
        self.profile_btn.setToolTip("Profile, memory & personal voice")
        self.profile_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.profile_btn.clicked.connect(lambda: self._on_nav_clicked(4))
        fc_lay.addWidget(self.profile_btn, stretch=1)

        self.mic_pill_btn = QPushButton("")
        self.mic_pill_btn.setObjectName("iconBtn")
        self.mic_pill_btn.setFixedSize(28, 28)
        self.mic_pill_btn.setIconSize(QSize(14, 14))
        self.mic_pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_pill_btn.setToolTip("Toggle always-on voice")
        self.mic_pill_btn.clicked.connect(self.mic_toggled.emit)
        fc_lay.addWidget(self.mic_pill_btn)

        self.settings_btn = QPushButton("")
        self.settings_btn.setObjectName("iconBtn")
        self.settings_btn.setFixedSize(28, 28)
        self.settings_btn.setIconSize(QSize(15, 15))
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.setToolTip("Settings (Cmd+,)")
        self.settings_btn.clicked.connect(lambda: self._on_nav_clicked(5))
        fc_lay.addWidget(self.settings_btn)

        lay.addWidget(self.footer_card)
        self.apply_theme(theme)

    def _add_divider(self, parent_lay: QVBoxLayout) -> None:
        line = QFrame()
        line.setObjectName("sidebarDivider")
        parent_lay.addWidget(line)
        self._dividers.append(line)

    def _add_nav_section(
        self,
        parent_lay: QVBoxLayout,
        title: str,
        items: tuple[tuple[int, str, str, str], ...],
    ) -> None:
        sec_lay = QVBoxLayout()
        sec_lay.setContentsMargins(0, 0, 0, 0)
        sec_lay.setSpacing(2)

        hdr = QLabel(title)
        hdr.setProperty("sectionHeader", True)
        sec_lay.addWidget(hdr)
        sec_lay.addSpacing(2)
        self._section_labels.append(hdr)

        for idx, label, icon_key, tip in items:
            btn = QPushButton(f"  {label}")
            btn.setProperty("navItem", True)
            btn.setProperty("active", idx == 0)
            btn.setProperty("iconKey", icon_key)
            btn.setProperty("fullLabel", label)
            btn.setIconSize(QSize(15, 15))
            btn.setFixedHeight(32)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, i=idx: self._on_nav_clicked(i))
            sec_lay.addWidget(btn)
            self._nav_buttons[idx] = btn

        parent_lay.addLayout(sec_lay)

    def apply_theme(self, theme: str) -> None:
        self._theme = theme
        p = get_palette(theme)
        self.wordmark_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; letter-spacing: 2.2px; color: {p.text_primary};"
        )
        self.collapse_btn.setIcon(make_glyph_icon("sidebar", p.text_secondary, 15))
        self.new_chat_btn.setIcon(make_glyph_icon("plus", p.text_secondary, 15))
        self.profile_btn.setIcon(
            make_glyph_icon("user", p.accent if self._active_idx == 4 else p.text_secondary, 15)
        )
        self.settings_btn.setIcon(
            make_glyph_icon("settings", p.accent if self._active_idx == 5 else p.text_secondary, 15)
        )
        self._refresh_mic_icon()
        for idx, btn in self._nav_buttons.items():
            ic_color = p.accent if idx == self._active_idx else p.text_secondary
            btn.setIcon(make_glyph_icon(str(btn.property("iconKey")), ic_color, 15))

    def _refresh_mic_icon(self) -> None:
        p = get_palette(self._theme)
        if self._mic_active:
            self.mic_pill_btn.setIcon(make_glyph_icon("mic", p.accent, 14))
        else:
            self.mic_pill_btn.setIcon(make_glyph_icon("mic_off", p.text_muted, 14))
        self.mic_pill_btn.setStyleSheet("")

    def set_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = enabled

    def _on_nav_clicked(self, index: int) -> None:
        self.set_active_nav(index)
        self.nav_selected.emit(index)

    def set_active_nav(self, index: int) -> None:
        self._active_idx = index
        p = get_palette(self._theme)
        for idx, btn in self._nav_buttons.items():
            active = idx == index
            btn.setProperty("active", active)
            btn.setIcon(make_glyph_icon(str(btn.property("iconKey")), p.accent if active else p.text_secondary, 15))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        settings_active = index == 5
        self.settings_btn.setProperty("active", settings_active)
        self.settings_btn.setIcon(make_glyph_icon("settings", p.accent if settings_active else p.text_secondary, 15))
        self.settings_btn.style().unpolish(self.settings_btn)
        self.settings_btn.style().polish(self.settings_btn)

        profile_active = index == 4
        self.profile_btn.setProperty("active", profile_active)
        self.profile_btn.setIcon(make_glyph_icon("user", p.accent if profile_active else p.text_secondary, 15))
        self.profile_btn.style().unpolish(self.profile_btn)
        self.profile_btn.style().polish(self.profile_btn)

    def toggle_collapsed(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        target_w = self.COLLAPSED_WIDTH if collapsed else self.EXPANDED_WIDTH

        self.logo_lbl.setVisible(not collapsed)
        self.wordmark_lbl.setVisible(not collapsed)
        self.new_chat_btn.setVisible(not collapsed)
        self.recent_container.setVisible(not collapsed)
        self._collapse_spacer.setVisible(collapsed)
        self.profile_btn.setVisible(not collapsed)
        self.mic_pill_btn.setVisible(not collapsed)
        for lbl in self._section_labels:
            lbl.setVisible(not collapsed)
        for btn in self._nav_buttons.values():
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
        self._mic_active = mic_active
        self.mic_pill_btn.setToolTip(f"{mic_text} — click to toggle always-on voice")
        self._refresh_mic_icon()
        self.profile_btn.setText("  Profile")
        self.profile_btn.setToolTip(f"Profile & Memory ({model_summary})")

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
        ren = menu.addAction("Rename Chat…")
        dl = menu.addAction("Delete Chat")
        chosen = menu.exec(self.conv_list.mapToGlobal(pos))
        if chosen is ren:
            new_title, ok = QInputDialog.getText(
                self,
                "Rename Chat",
                "Title:",
                text=item.text(),
            )
            if ok and new_title.strip():
                self.conversation_renamed.emit(cid, new_title.strip())
        elif chosen is dl:
            self.conversation_deleted.emit(cid)
