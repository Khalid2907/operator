"""Categorized 6-Section Settings & Personalization Experience backed 100% by real runtime state."""

from __future__ import annotations

from functools import partial
import json
import subprocess
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.personal_voice.trainer import (
    build_personalized_ollama_model,
    export_sft_dataset,
)
from app.security.permissions import (
    ApprovalMode,
    CategoryPolicy,
    PermissionCategory,
    PermissionChecker,
)
from app.ui.components import StatusBadge
from app.ui.theme import RivoTokens
from app.voice.background import is_launch_at_login_enabled
from app.voice.tts import list_available_voices

_EDITABLE_CATEGORIES: tuple[tuple[PermissionCategory, str], ...] = (
    ("filesystem_read", "Filesystem Read"),
    ("filesystem_write", "Filesystem Write / Move"),
    ("downloads", "Bulk Folder Organization"),
    ("filesystem_delete", "File Deletion"),
    ("app_launch", "Application Launch / Focus"),
    ("browser_interaction", "Browser Navigation && Reading"),
    ("input_control", "Mouse && Keyboard Input"),
)


class SettingsView(QWidget):
    """6-section Settings hub: General, AI Models, Voice, Autonomy, Memory, Computer Access."""

    settings_applied = Signal(dict)
    autonomy_mode_changed = Signal(str)
    grant_permissions_requested = Signal()

    SECTIONS: tuple[str, ...] = (
        "General",
        "AI Models",
        "Voice",
        "Autonomy",
        "Memory & Style",
        "Computer Access",
    )

    def __init__(self, get_runtime: Any, initial_prefs: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_runtime = get_runtime
        self._prefs = dict(initial_prefs)
        self._category_combos: dict[PermissionCategory, QComboBox] = {}

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # Left sub-navigation list
        nav_card = QFrame()
        nav_card.setObjectName("surfaceCard")
        nav_card.setFixedWidth(180)
        nl = QVBoxLayout(nav_card)
        nl.setContentsMargins(8, 10, 8, 10)
        nl.setSpacing(4)
        self.section_list = QListWidget()
        self.section_list.setObjectName("conversationList")
        self.section_list.addItems(list(self.SECTIONS))
        self.section_list.setCurrentRow(0)
        self.section_list.currentRowChanged.connect(self._on_section_changed)
        nl.addWidget(self.section_list)
        root.addWidget(nav_card)

        # Right stacked section pages + shared Apply bar
        right_col = QVBoxLayout()
        right_col.setSpacing(10)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._wrap_scroll(self._build_general_page()))
        self.stack.addWidget(self._wrap_scroll(self._build_models_page()))
        self.stack.addWidget(self._wrap_scroll(self._build_voice_page()))
        self.stack.addWidget(self._wrap_scroll(self._build_autonomy_page()))
        self.stack.addWidget(self._wrap_scroll(self._build_memory_page()))
        self.stack.addWidget(self._wrap_scroll(self._build_computer_access_page()))
        right_col.addWidget(self.stack, stretch=1)

        footer = QHBoxLayout()
        self.apply_btn = QPushButton("Save && Apply Settings")
        self.apply_btn.clicked.connect(self._emit_apply)
        footer.addStretch()
        footer.addWidget(self.apply_btn)
        right_col.addLayout(footer)

        root.addLayout(right_col, stretch=1)

    def open_section(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.section_list.setCurrentRow(index)

    def _on_section_changed(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
            if row == 1:
                self.refresh_model_status()
            elif row == 2:
                self.refresh_voice_hardware()
            elif row == 3:
                self.refresh_autonomy_state()
            elif row == 4:
                self.refresh_memory_and_voice()
            elif row == 5:
                self.refresh_computer_access()

    def _wrap_scroll(self, widget: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(widget)
        return sc

    def _section_card(self, title: str, subtitle: str) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("surfaceCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        t = QLabel(title)
        t.setStyleSheet("font-size: 15px; font-weight: 700;")
        s = QLabel(subtitle)
        s.setWordWrap(True)
        s.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        lay.addWidget(t)
        lay.addWidget(s)
        return card, lay

    # --- 1. General ---
    def _build_general_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        card, cl = self._section_card("General", "Appearance, accessibility motion, startup behavior, and workspace path.")
        form = QFormLayout()
        form.setSpacing(10)

        self.appearance_combo = QComboBox()
        self.appearance_combo.addItems(["Dark (Obsidian)", "Light (Porcelain)"])
        self.appearance_combo.setCurrentIndex(1 if self._prefs.get("appearance") == "light" else 0)

        self.reduced_motion_cb = QCheckBox("Reduce motion (disable waveform pulse & sidebar slide animations)")
        self.reduced_motion_cb.setChecked(bool(self._prefs.get("reduced_motion", False)))

        self.background_cb = QCheckBox("Keep running in macOS menu bar when window is closed")
        self.background_cb.setChecked(bool(self._prefs.get("run_in_background", True)))

        self.login_cb = QCheckBox("Start Rivo automatically at Mac login (macOS LaunchAgent)")
        self.login_cb.setChecked(is_launch_at_login_enabled())

        self.notifications_cb = QCheckBox("Show menu-bar status notifications")
        self.notifications_cb.setChecked(bool(self._prefs.get("notifications_enabled", True)))

        rt = self._get_runtime()
        self.workspace_input = QLineEdit(str(rt["workspace"]) if rt else "workspace")

        form.addRow("Appearance:", self.appearance_combo)
        form.addRow("Accessibility:", self.reduced_motion_cb)
        form.addRow("Menu Bar Mode:", self.background_cb)
        form.addRow("Startup:", self.login_cb)
        form.addRow("Notifications:", self.notifications_cb)
        form.addRow("Workspace Folder:", self.workspace_input)
        cl.addLayout(form)
        lay.addWidget(card)
        lay.addStretch()
        return page

    # --- 2. AI Models ---
    def _build_models_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        card, cl = self._section_card("AI Models & Inference", "Configure local Ollama models, RAM-aware routing, and execution budgets.")
        form = QFormLayout()
        form.setSpacing(10)

        rt = self._get_runtime()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.addItems(["qwen3.5:4b", "rivo-personal:latest", "qwen3.5:9b", "qwen3.5:2b"])
        if rt:
            self.model_combo.setCurrentText(str(rt.get("model", "qwen3.5:4b")))

        self.routing_combo = QComboBox()
        self.routing_combo.addItems(["Pinned (Single Resident Model)", "Auto (RAM-Aware Multi-Model Router)"])
        mr = rt.get("model_router") if rt else None
        is_auto = (mr is not None and mr.mode == "auto") or self._prefs.get("model_routing") == "auto"
        self.routing_combo.setCurrentIndex(1 if is_auto else 0)

        self.url_input = QLineEdit(str(rt.get("base_url", "http://localhost:11434")) if rt else "http://localhost:11434")

        self.max_steps_spin = QSpinBox()
        self.max_steps_spin.setRange(4, 30)
        self.max_steps_spin.setValue(int(self._prefs.get("max_steps", 14)))
        self.max_steps_spin.setSuffix(" steps")

        self.ctx_info_lbl = QLabel("16,384 tokens · repeat_penalty=1.0 (Qwen 3.5 XML-safe) · keep_alive=15m")
        self.ctx_info_lbl.setStyleSheet(f"font-size: 11.5px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};")

        form.addRow("Active Model:", self.model_combo)
        form.addRow("Model Routing:", self.routing_combo)
        form.addRow("Ollama Endpoint:", self.url_input)
        form.addRow("Max Steps / Task:", self.max_steps_spin)
        form.addRow("Inference Profile:", self.ctx_info_lbl)
        cl.addLayout(form)

        row_btns = QHBoxLayout()
        check_btn = QPushButton("Check Live Ollama Status")
        check_btn.setObjectName("secondaryBtn")
        check_btn.clicked.connect(self.refresh_model_status)

        idx_btn = QPushButton("Re-Index Workspace Docs (RAG)")
        idx_btn.setObjectName("secondaryBtn")
        idx_btn.clicked.connect(self._on_index_docs)
        row_btns.addWidget(check_btn)
        row_btns.addWidget(idx_btn)
        row_btns.addStretch()
        cl.addLayout(row_btns)

        self.model_status_box = QTextEdit()
        self.model_status_box.setReadOnly(True)
        self.model_status_box.setMaximumHeight(150)
        self.model_status_box.setStyleSheet(f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px;")
        cl.addWidget(self.model_status_box)

        lay.addWidget(card)
        lay.addStretch()
        return page

    # --- 3. Voice ---
    def _build_voice_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 8, 12)
        lay.setSpacing(12)

        card, cl = self._section_card(
            "Voice Capture, Addressing & Long-Form Speech",
            "Adaptive noise-floor VAD, clause-aware endpointing (no premature cutoffs), CoreAudio microphone selection, and bilingual EN + Egyptian Arabic support.",
        )
        form = QFormLayout()
        form.setSpacing(9)

        # Microphone selector (real CoreAudio devices)
        mic_row = QHBoxLayout()
        self.mic_combo = QComboBox()
        self.mic_combo.addItem("System Default Microphone", "")
        self.mic_refresh_btn = QPushButton("Refresh")
        self.mic_refresh_btn.setObjectName("secondaryBtn")
        self.mic_refresh_btn.clicked.connect(self.refresh_voice_hardware)
        mic_row.addWidget(self.mic_combo, stretch=1)
        mic_row.addWidget(self.mic_refresh_btn)

        # Voice Interaction Mode
        self.interaction_mode_combo = QComboBox()
        self.interaction_mode_combo.addItem("Wake + Follow-Up Session (Recommended — ignores ambient chat)", "wake_session")
        self.interaction_mode_combo.addItem("Always-On Addressed (command filter gated)", "always_on_addressed")
        self.interaction_mode_combo.addItem("Push-to-Talk Only (Ctrl+Space / Talk button)", "push_to_talk")
        cur_imode = str(self._prefs.get("voice_interaction_mode", "wake_session"))
        idx_im = self.interaction_mode_combo.findData(cur_imode)
        if idx_im >= 0:
            self.interaction_mode_combo.setCurrentIndex(idx_im)

        # Language Mode
        self.language_mode_combo = QComboBox()
        self.language_mode_combo.addItem("Bilingual: English + Egyptian Arabic (Code-Switching)", "bilingual")
        self.language_mode_combo.addItem("English Only (en-US — fastest on-device)", "en-US")
        self.language_mode_combo.addItem("Egyptian Arabic (ar-EG)", "ar-EG")
        cur_lmode = str(self._prefs.get("language_mode", "bilingual"))
        idx_lm = self.language_mode_combo.findData(cur_lmode)
        if idx_lm >= 0:
            self.language_mode_combo.setCurrentIndex(idx_lm)

        # Wake word & sensitivity
        self.wake_word_input = QLineEdit(str(self._prefs.get("wake_word", "Rivo")))
        self.wake_word_input.setPlaceholderText("Rivo")

        self.wake_sens_combo = QComboBox()
        self.wake_sens_combo.addItem("Strict (requires 'Hey Rivo' / 'يا ريفو')", "strict")
        self.wake_sens_combo.addItem("Balanced (default — 'Rivo' or 'Hey Rivo')", "balanced")
        self.wake_sens_combo.addItem("Sensitive (also detects mid-sentence 'Rivo')", "sensitive")
        cur_sens = str(self._prefs.get("wake_sensitivity", "balanced"))
        idx_ws = self.wake_sens_combo.findData(cur_sens)
        if idx_ws >= 0:
            self.wake_sens_combo.setCurrentIndex(idx_ws)

        # Adaptive VAD & Long-Command Timing Controls
        self.vad_db_spin = QDoubleSpinBox()
        self.vad_db_spin.setRange(-60.0, -25.0)
        self.vad_db_spin.setSingleStep(1.0)
        self.vad_db_spin.setDecimals(1)
        self.vad_db_spin.setValue(float(self._prefs.get("vad_min_db", -42.0)))
        self.vad_db_spin.setSuffix(" dBFS")
        self.vad_db_spin.setToolTip("Lower values hear quieter speech; noise floor adapts automatically above this floor.")

        self.silence_spin = QDoubleSpinBox()
        self.silence_spin.setRange(1.0, 4.5)
        self.silence_spin.setSingleStep(0.2)
        self.silence_spin.setDecimals(1)
        self.silence_spin.setValue(float(self._prefs.get("silence_endpoint_s", 2.0)))
        self.silence_spin.setSuffix(" s (+1.2s mid-clause)")
        self.silence_spin.setToolTip("How long Rivo waits in silence before finishing your command (auto-extends +1.2s if you pause mid-clause).")

        self.max_cmd_spin = QSpinBox()
        self.max_cmd_spin.setRange(30, 300)
        self.max_cmd_spin.setSingleStep(15)
        self.max_cmd_spin.setValue(int(self._prefs.get("max_command_seconds", 180)))
        self.max_cmd_spin.setSuffix(" s")

        self.chunk_spin = QSpinBox()
        self.chunk_spin.setRange(15, 35)
        self.chunk_spin.setSingleStep(5)
        self.chunk_spin.setValue(int(self._prefs.get("chunk_seconds", 25)))
        self.chunk_spin.setSuffix(" s (3s overlap)")

        self.session_ttl_spin = QSpinBox()
        self.session_ttl_spin.setRange(5, 90)
        self.session_ttl_spin.setSingleStep(5)
        self.session_ttl_spin.setValue(int(self._prefs.get("session_ttl_s", 20)))
        self.session_ttl_spin.setSuffix(" s")
        self.session_ttl_spin.setToolTip("After Rivo replies, follow-up commands work without repeating 'Rivo' during this window.")

        # Legacy-compatible checkboxes mapped cleanly
        self.always_on_cb = QCheckBox("Keep continuous listener active (required for Wake + Follow-Up or Always-On)")
        self.always_on_cb.setChecked(bool(self._prefs.get("always_on_voice", False)))

        self.bg_wake_only_cb = QCheckBox('Switch to wake-only when hidden in menu bar')
        self.bg_wake_only_cb.setChecked(bool(self._prefs.get("background_wake_only", True)))

        self.wake_cb = QCheckBox('Enable background voice wake ("Rivo" / "Hey Rivo" / "يا ريفو")')
        self.wake_cb.setChecked(bool(self._prefs.get("wake_word_enabled", True)))

        self.wake_prefix_cb = QCheckBox('Require explicit prefix ("Hey Rivo" / "OK Rivo")')
        self.wake_prefix_cb.setChecked(bool(self._prefs.get("require_wake_prefix", False)))

        self.barge_in_cb = QCheckBox('Allow spoken barge-in during replies ("Stop", "Wait", "استنى", "Stop, change the plan")')
        self.barge_in_cb.setChecked(bool(self._prefs.get("barge_in_enabled", True)))

        self.hands_free_cb = QCheckBox("Hands-free auto-send after pause")
        self.hands_free_cb.setChecked(bool(self._prefs.get("hands_free", True)))

        self.tts_cb = QCheckBox("Speak Rivo responses aloud (auto-selects English or Arabic voice)")
        self.tts_cb.setChecked(bool(self._prefs.get("tts_enabled", True)))

        self.speak_replies_cb = QCheckBox("Speak assistant replies aloud (off by default; replies still appear on screen)")
        self.speak_replies_cb.setChecked(bool(self._prefs.get("speak_replies", False)))

        self.locale_combo = QComboBox()
        self.locale_combo.setEditable(True)
        self.locale_combo.addItems(["en-US", "en-GB", "ar-EG", "ar-SA"])
        self.locale_combo.setCurrentText(str(self._prefs.get("locale", "en-US")))

        self.voice_combo = QComboBox()
        voices = list_available_voices()
        self.voice_combo.addItems(voices)
        cur_voice = str(self._prefs.get("voice", "Samantha"))
        if cur_voice in voices:
            self.voice_combo.setCurrentText(cur_voice)

        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(120, 300)
        self.rate_spin.setSingleStep(10)
        self.rate_spin.setValue(int(self._prefs.get("rate_wpm", 195)))
        self.rate_spin.setSuffix(" wpm")

        # Voice Personality controls (persisted in VoicePersonalityStore)
        rt = self._get_runtime()
        vc = rt.get("voice_coordinator") if rt else None
        cur_p = vc.personality if vc is not None else None

        self.voice_tone_combo = QComboBox()
        for val, lbl in (
            ("calm", "Calm (default)"),
            ("professional", "Professional"),
            ("friendly", "Friendly"),
            ("concise", "Concise"),
            ("direct", "Direct"),
        ):
            self.voice_tone_combo.addItem(lbl, val)
        cur_tone = str(self._prefs.get("voice_tone") or (cur_p.tone if cur_p else "calm"))
        idx_t = self.voice_tone_combo.findData(cur_tone)
        if idx_t >= 0:
            self.voice_tone_combo.setCurrentIndex(idx_t)

        self.voice_verbosity_combo = QComboBox()
        for val, lbl in (
            ("minimal", "Minimal (1 sentence)"),
            ("balanced", "Balanced (concise summary)"),
            ("detailed", "Detailed"),
        ):
            self.voice_verbosity_combo.addItem(lbl, val)
        cur_verb = str(self._prefs.get("voice_verbosity") or (cur_p.verbosity if cur_p else "balanced"))
        idx_v = self.voice_verbosity_combo.findData(cur_verb)
        if idx_v >= 0:
            self.voice_verbosity_combo.setCurrentIndex(idx_v)

        self.voice_progress_combo = QComboBox()
        for val, lbl in (
            ("milestones", "Milestones Only (never mouse clicks)"),
            ("summary_only", "Final Summary & Approvals Only"),
            ("silent", "Silent Progress"),
        ):
            self.voice_progress_combo.addItem(lbl, val)
        cur_prog = str(self._prefs.get("voice_progress_style") or (cur_p.progress_style if cur_p else "milestones"))
        idx_p = self.voice_progress_combo.findData(cur_prog)
        if idx_p >= 0:
            self.voice_progress_combo.setCurrentIndex(idx_p)

        form.addRow("Microphone:", mic_row)
        form.addRow("Interaction Mode:", self.interaction_mode_combo)
        form.addRow("Language Profile:", self.language_mode_combo)
        form.addRow("Wake Word:", self.wake_word_input)
        form.addRow("Wake Sensitivity:", self.wake_sens_combo)
        form.addRow("VAD Floor Threshold:", self.vad_db_spin)
        form.addRow("Silence Endpoint:", self.silence_spin)
        form.addRow("Max Command Duration:", self.max_cmd_spin)
        form.addRow("Long-Form Chunk Size:", self.chunk_spin)
        form.addRow("Follow-Up Window:", self.session_ttl_spin)
        form.addRow("Voice Barge-In:", self.barge_in_cb)
        form.addRow("Background Wake:", self.wake_cb)
        form.addRow("Hidden Wake Guard:", self.bg_wake_only_cb)
        form.addRow("Auto-Send:", self.hands_free_cb)
        form.addRow("Text-to-Speech:", self.tts_cb)
        form.addRow("Speak Replies:", self.speak_replies_cb)
        form.addRow("Streaming Locale:", self.locale_combo)
        form.addRow("TTS Voice:", self.voice_combo)
        form.addRow("Speaking Speed:", self.rate_spin)
        form.addRow("Voice Tone:", self.voice_tone_combo)
        form.addRow("Spoken Verbosity:", self.voice_verbosity_combo)
        form.addRow("Progress Narration:", self.voice_progress_combo)
        cl.addLayout(form)
        lay.addWidget(card)

        # Card 2: Optional Opt-In Speaker Verification & Local ASR Status
        sp_card, sp_lay = self._section_card(
            "Optional Speaker Verification && Local ASR Engine",
            "Speaker verification is strictly optional and disabled by default. Only compact numeric embeddings are stored (~/.rivo-private/voiceprints.json) — raw audio recordings are never kept.",
        )
        sp_form = QFormLayout()
        sp_form.setSpacing(9)

        self.speaker_verify_cb = QCheckBox("Verify my enrolled voice before executing commands (optional)")
        self.speaker_verify_cb.setChecked(bool(self._prefs.get("speaker_verification_enabled", False)))

        self.speaker_thresh_spin = QDoubleSpinBox()
        self.speaker_thresh_spin.setRange(0.50, 0.92)
        self.speaker_thresh_spin.setSingleStep(0.02)
        self.speaker_thresh_spin.setDecimals(2)
        self.speaker_thresh_spin.setValue(float(self._prefs.get("speaker_verification_threshold", 0.72)))

        self.speaker_status_lbl = QLabel("Voiceprint: Not enrolled · Disabled")
        self.speaker_status_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};")

        self.asr_status_lbl = QLabel("Checking local ASR engines…")
        self.asr_status_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};")

        sp_form.addRow("Speaker Verification:", self.speaker_verify_cb)
        sp_form.addRow("Match Threshold:", self.speaker_thresh_spin)
        sp_form.addRow("Voiceprint Status:", self.speaker_status_lbl)
        sp_form.addRow("Local ASR Engine:", self.asr_status_lbl)
        sp_lay.addLayout(sp_form)

        sp_btns = QHBoxLayout()
        self.enroll_voice_btn = QPushButton("Enroll My Voice (3 Samples)")
        self.enroll_voice_btn.setObjectName("secondaryBtn")
        self.enroll_voice_btn.clicked.connect(self._on_enroll_speaker_voice)

        self.delete_voice_btn = QPushButton("Delete Voiceprint")
        self.delete_voice_btn.setObjectName("dangerBtn")
        self.delete_voice_btn.clicked.connect(self._on_delete_speaker_voice)

        test_btn = QPushButton("Check Mic && Speech Readiness")
        test_btn.setObjectName("secondaryBtn")
        test_btn.clicked.connect(self._on_check_voice_readiness)

        sp_btns.addWidget(self.enroll_voice_btn)
        sp_btns.addWidget(self.delete_voice_btn)
        sp_btns.addWidget(test_btn)
        sp_btns.addStretch()
        sp_lay.addLayout(sp_btns)

        lay.addWidget(sp_card)
        lay.addStretch()
        return page

    # --- 4. Autonomy ---
    def _build_autonomy_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        card, cl = self._section_card(
            "Autonomy & Tool Permissions",
            "Security is enforced deterministically in Python outside the LLM. Shell execution and system config stay denied.",
        )
        form = QFormLayout()
        form.setSpacing(10)

        self.autonomy_combo = QComboBox()
        self.autonomy_combo.addItems(["Balanced", "Autonomous", "Assisted"])
        mode_str = str(self._prefs.get("autonomy_mode", "balanced")).lower()
        idx_map = {"balanced": 0, "standard": 0, "autonomous": 1, "auto": 1, "assisted": 2, "strict": 2}
        self.autonomy_combo.setCurrentIndex(idx_map.get(mode_str, 0))
        self.autonomy_combo.currentTextChanged.connect(self._on_autonomy_combo_changed)
        form.addRow("Autonomy Mode:", self.autonomy_combo)

        for cat, label in _EDITABLE_CATEGORIES:
            cb = QComboBox()
            cb.addItems(["allow", "ask", "deny"])
            cb.currentTextChanged.connect(partial(self._on_cat_policy_changed, cat))
            self._category_combos[cat] = cb
            form.addRow(f"{label}:", cb)

        hard_lbl = QLabel("shell_execution = deny (locked)   ·   system_config = deny (locked)   ·   Delete/Send/Buy/Cmd+Q always ask")
        hard_lbl.setWordWrap(True)
        hard_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED}; font-family: {RivoTokens.FONT_MONO};")
        form.addRow("Security Boundaries:", hard_lbl)

        self.trusted_lbl = QLabel("Session-trusted tools: none")
        self.trusted_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        clear_trust_btn = QPushButton("Clear Session-Trusted Tools")
        clear_trust_btn.setObjectName("secondaryBtn")
        clear_trust_btn.clicked.connect(self._on_clear_trusted)
        cl.addLayout(form)
        cl.addWidget(self.trusted_lbl)
        cl.addWidget(clear_trust_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        lay.addWidget(card)
        lay.addStretch()
        return page

    # --- 5. Memory & Personal Voice ---
    def _build_memory_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        # Personal Memory card
        mem_card, ml = self._section_card("Personal Memory", "Structured local facts, projects & preferences stored privately in ~/.rivo-private/.")
        top = QHBoxLayout()
        self.mem_category_combo = QComboBox()
        self.mem_category_combo.addItems([
            "all", "identity", "education", "career", "skills", "communication_style",
            "preferences", "projects", "business", "technical_environment", "goals", "historical_context",
        ])
        self.mem_category_combo.currentTextChanged.connect(self.refresh_memory_and_voice)
        self.mem_query_input = QLineEdit()
        self.mem_query_input.setPlaceholderText("Test semantic retrieval…")
        self.mem_query_input.returnPressed.connect(self._on_test_memory_retrieval)
        test_mem_btn = QPushButton("Search")
        test_mem_btn.clicked.connect(self._on_test_memory_retrieval)
        top.addWidget(self.mem_category_combo)
        top.addWidget(self.mem_query_input, stretch=1)
        top.addWidget(test_mem_btn)
        ml.addLayout(top)

        self.memory_table = QTableWidget(0, 5)
        self.memory_table.setAlternatingRowColors(True)
        self.memory_table.verticalHeader().setVisible(False)
        self.memory_table.setMinimumHeight(200)
        self.memory_table.setHorizontalHeaderLabels(["ID", "Category", "Status", "Title", "Content"])
        self.memory_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.memory_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        ml.addWidget(self.memory_table)

        m_btns = QHBoxLayout()
        conf_btn = QPushButton("Confirm")
        conf_btn.clicked.connect(self._on_confirm_memory)
        del_btn = QPushButton("Delete")
        del_btn.setObjectName("dangerBtn")
        del_btn.clicked.connect(self._on_delete_memory)
        exp_btn = QPushButton("Export JSON…")
        exp_btn.setObjectName("secondaryBtn")
        exp_btn.clicked.connect(self._on_export_memories)
        self.mem_summary_lbl = QLabel("")
        self.mem_summary_lbl.setStyleSheet(f"font-size: 11.5px; color: {RivoTokens.TEXT_MUTED};")
        m_btns.addWidget(conf_btn)
        m_btns.addWidget(del_btn)
        m_btns.addWidget(exp_btn)
        m_btns.addStretch()
        m_btns.addWidget(self.mem_summary_lbl)
        ml.addLayout(m_btns)
        lay.addWidget(mem_card)

        # Personal Voice Engine card
        pv_card, pl = self._section_card("Personal Voice Engine", "Local communication style corpus, SFT dataset exporter, and rivo-personal Ollama builder.")
        self.pv_stats_lbl = QLabel("")
        self.pv_stats_lbl.setWordWrap(True)
        self.pv_stats_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        pl.addWidget(self.pv_stats_lbl)

        pv_row = QHBoxLayout()
        self.pv_learning_cb = QCheckBox("Continuous Style Learning")
        self.pv_learning_cb.setChecked(True)
        self.pv_learning_cb.toggled.connect(self._on_toggle_pv_learning)
        reanalyze_btn = QPushButton("Re-Analyze Profile")
        reanalyze_btn.setObjectName("secondaryBtn")
        reanalyze_btn.clicked.connect(self._on_reanalyze_pv)
        sft_btn = QPushButton("Export SFT JSONL")
        sft_btn.setObjectName("secondaryBtn")
        sft_btn.clicked.connect(self._on_export_sft)
        build_btn = QPushButton("Rebuild rivo-personal")
        build_btn.clicked.connect(self._on_rebuild_personal_model)
        pv_row.addWidget(self.pv_learning_cb)
        pv_row.addStretch()
        pv_row.addWidget(reanalyze_btn)
        pv_row.addWidget(sft_btn)
        pv_row.addWidget(build_btn)
        pl.addLayout(pv_row)
        lay.addWidget(pv_card)

        lay.addStretch()
        return page

    # --- 6. Computer Access ---
    def _build_computer_access_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(12)

        card, cl = self._section_card(
            "Computer Access & macOS Permissions",
            "Live OS privacy status, browser engine availability, and authorized filesystem roots.",
        )
        form = QFormLayout()
        form.setSpacing(10)
        self.ca_ax_badge = StatusBadge("pending", "Checking…")
        self.ca_sr_badge = StatusBadge("pending", "Checking…")
        self.ca_auto_badge = StatusBadge("pending", "Checking…")
        self.ca_mic_badge = StatusBadge("pending", "Checking…")
        self.ca_speech_badge = StatusBadge("pending", "Checking…")
        self.ca_browser_lbl = QLabel("—")
        self.ca_roots_lbl = QLabel("—")
        self.ca_roots_lbl.setWordWrap(True)
        self.ca_roots_lbl.setStyleSheet(f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px; color: {RivoTokens.TEXT_SECONDARY};")

        form.addRow("macOS Accessibility:", self.ca_ax_badge)
        form.addRow("Screen Recording:", self.ca_sr_badge)
        form.addRow("Automation (System Events):", self.ca_auto_badge)
        form.addRow("Microphone:", self.ca_mic_badge)
        form.addRow("Speech Recognition:", self.ca_speech_badge)
        form.addRow("Browser Backend:", self.ca_browser_lbl)
        form.addRow("Authorized File Roots:", self.ca_roots_lbl)
        cl.addLayout(form)

        row = QHBoxLayout()
        grant_btn = QPushButton("Grant / Reset Stale macOS Permissions…")
        grant_btn.clicked.connect(self.grant_permissions_requested.emit)
        ref_btn = QPushButton("Re-Check Now")
        ref_btn.setObjectName("secondaryBtn")
        ref_btn.clicked.connect(self.refresh_computer_access)
        row.addWidget(grant_btn)
        row.addWidget(ref_btn)
        row.addStretch()
        cl.addLayout(row)

        lay.addWidget(card)
        lay.addStretch()
        return page

    # --- Real Backend Actions ---

    def _emit_apply(self) -> None:
        imode = str(self.interaction_mode_combo.currentData() or "wake_session")
        lmode = str(self.language_mode_combo.currentData() or "bilingual")
        wsens = str(self.wake_sens_combo.currentData() or "balanced")
        mic_uid = str(self.mic_combo.currentData() or "")
        self.settings_applied.emit(
            {
                "appearance": "light" if self.appearance_combo.currentIndex() == 1 else "dark",
                "reduced_motion": self.reduced_motion_cb.isChecked(),
                "run_in_background": self.background_cb.isChecked(),
                "launch_at_login": self.login_cb.isChecked(),
                "notifications_enabled": self.notifications_cb.isChecked(),
                "workspace": self.workspace_input.text().strip() or "workspace",
                "model": self.model_combo.currentText().strip() or "qwen3.5:4b",
                "model_routing": "auto" if self.routing_combo.currentIndex() == 1 else "pinned",
                "base_url": self.url_input.text().strip() or "http://localhost:11434",
                "max_steps": self.max_steps_spin.value(),
                "voice_interaction_mode": imode,
                "language_mode": lmode,
                "wake_word": self.wake_word_input.text().strip() or "Rivo",
                "wake_sensitivity": wsens,
                "mic_uid": mic_uid,
                "vad_min_db": round(self.vad_db_spin.value(), 1),
                "silence_endpoint_s": round(self.silence_spin.value(), 1),
                "max_command_seconds": self.max_cmd_spin.value(),
                "chunk_seconds": self.chunk_spin.value(),
                "session_ttl_s": self.session_ttl_spin.value(),
                "barge_in_enabled": self.barge_in_cb.isChecked(),
                "speaker_verification_enabled": self.speaker_verify_cb.isChecked(),
                "speaker_verification_threshold": round(self.speaker_thresh_spin.value(), 2),
                "always_on_voice": imode == "always_on_addressed",
                "background_wake_only": self.bg_wake_only_cb.isChecked(),
                "wake_word_enabled": self.wake_cb.isChecked() and imode != "push_to_talk",
                "require_wake_prefix": (wsens == "strict") or self.wake_prefix_cb.isChecked(),
                "hands_free": self.hands_free_cb.isChecked(),
                "tts_enabled": self.tts_cb.isChecked(),
                "speak_replies": self.speak_replies_cb.isChecked(),
                "locale": self.locale_combo.currentText().strip() or "en-US",
                "voice": self.voice_combo.currentText(),
                "rate_wpm": self.rate_spin.value(),
                "voice_tone": str(self.voice_tone_combo.currentData() or "calm"),
                "voice_verbosity": str(self.voice_verbosity_combo.currentData() or "balanced"),
                "voice_progress_style": str(self.voice_progress_combo.currentData() or "milestones"),
                "autonomy_mode": self.autonomy_combo.currentText().lower(),
            }
        )

    def refresh_voice_hardware(self) -> None:
        """Populate real CoreAudio microphones, local ASR availability, and voiceprint status."""
        win = self.window()
        rec = getattr(win, "recognizer", None)
        cur_uid = str(self._prefs.get("mic_uid", ""))
        if rec is not None:
            devs = rec.list_input_devices()
            self.mic_combo.blockSignals(True)
            self.mic_combo.clear()
            self.mic_combo.addItem("System Default Microphone", "")
            for d in devs:
                label = str(d.get("name", "Microphone"))
                if d.get("is_default"):
                    label += " (Default)"
                self.mic_combo.addItem(label, str(d.get("uid", "")))
            idx = self.mic_combo.findData(cur_uid)
            if idx >= 0:
                self.mic_combo.setCurrentIndex(idx)
            self.mic_combo.blockSignals(False)

        daemon = getattr(win, "wake_daemon", None)
        if daemon is not None and hasattr(daemon, "asr_engine"):
            st = daemon.asr_engine.status()
            if st.get("whisper_available"):
                model_name = Path(str(st.get("whisper_model") or "")).name
                if st.get("whisper_server_running"):
                    self.asr_status_lbl.setText(
                        f"whisper-server warm Metal ({model_name} @ 127.0.0.1) + Apple Speech"
                    )
                else:
                    self.asr_status_lbl.setText(f"whisper.cpp Metal ({model_name}) + Apple Speech on-device")
            else:
                self.asr_status_lbl.setText("Apple Speech on-device (install whisper-cpp for offline EN+ar-EG)")

        verifier = getattr(win, "speaker_verifier", None)
        if verifier is not None:
            vs = verifier.status_summary()
            enr = f"Enrolled ({vs['sample_count']} samples)" if vs["enrolled"] else "Not enrolled"
            state_str = "Enabled" if vs["enabled"] else "Disabled"
            self.speaker_status_lbl.setText(f"{enr} · {state_str} · Threshold {vs['threshold']:.2f} · Raw audio never stored")

    def _on_enroll_speaker_voice(self) -> None:
        win = self.window()
        rec = getattr(win, "recognizer", None)
        verifier = getattr(win, "speaker_verifier", None)
        daemon = getattr(win, "wake_daemon", None)
        if rec is None or verifier is None:
            return
        from app.voice.speaker import ENROLLMENT_PROMPTS

        reply = QMessageBox.question(
            self,
            "Enroll Authorized Voiceprint",
            "Rivo will capture 3 short spoken samples (~4 seconds each) to create a local numeric voiceprint.\n\n"
            "• Raw audio is discarded immediately after enrollment.\n"
            "• Only the numeric embedding is saved privately on your Mac.\n\n"
            "Proceed?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if daemon is not None:
            daemon.pause()
        clips: list[bytes] = []
        try:
            for idx, prompt in enumerate(ENROLLMENT_PROMPTS, start=1):
                QMessageBox.information(
                    self,
                    f"Voice Sample {idx} of {len(ENROLLMENT_PROMPTS)}",
                    f"Click OK, then read aloud naturally:\n\n\"{prompt}\"",
                )
                clips.append(rec.record_clip_pcm(seconds=4.5))
            verifier.enroll_from_pcm_clips(clips)
            self.refresh_voice_hardware()
            QMessageBox.information(
                self,
                "Voiceprint Enrolled",
                "Your local numeric voiceprint has been saved (raw audio discarded). "
                "Toggle 'Verify my enrolled voice' ON and click Save && Apply Settings to activate.",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Enrollment Failed", str(exc))
        finally:
            if daemon is not None:
                daemon.resume()

    def _on_delete_speaker_voice(self) -> None:
        win = self.window()
        verifier = getattr(win, "speaker_verifier", None)
        if verifier is None:
            return
        verifier.delete_enrollment()
        self.speaker_verify_cb.setChecked(False)
        self.refresh_voice_hardware()
        QMessageBox.information(self, "Voiceprint Deleted", "Stored voiceprint deleted. Speaker verification disabled.")

    def refresh_model_status(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        mr = rt.get("model_router")
        installed = mr.refresh_installed() if mr is not None else []
        ps_out = ""
        try:
            proc = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=4, check=False)
            ps_out = proc.stdout.strip()
        except Exception:
            ps_out = "(ollama CLI unavailable)"
        self.model_status_box.setPlainText(
            f"Active model: {rt.get('model')} | Routing: {mr.mode if mr else 'pinned'}\n"
            f"Installed ({len(installed)}): {', '.join(installed)}\n\n"
            f"Loaded in memory (ollama ps):\n{ps_out or '(none currently loaded)'}"
        )

    def refresh_autonomy_state(self) -> None:
        rt = self._get_runtime()
        perms: PermissionChecker | None = rt.get("permissions") if rt else None
        if perms is None:
            return
        eff = perms.effective_policies()
        for cat, cb in self._category_combos.items():
            cb.blockSignals(True)
            cb.setCurrentText(eff.get(cat, "ask"))
            cb.blockSignals(False)
        trusted = perms.trusted_tools()
        self.trusted_lbl.setText(f"Session-trusted tools: {', '.join(trusted) if trusted else 'none'}")

    def _on_autonomy_combo_changed(self, text: str) -> None:
        self.autonomy_mode_changed.emit(text)
        self.refresh_autonomy_state()

    def _on_cat_policy_changed(self, category: PermissionCategory, policy: str) -> None:
        rt = self._get_runtime()
        perms: PermissionChecker | None = rt.get("permissions") if rt else None
        if perms is not None and policy in {"allow", "ask", "deny"}:
            perms.set_category_policy(category, policy)  # type: ignore[arg-type]

    def _on_clear_trusted(self) -> None:
        rt = self._get_runtime()
        perms: PermissionChecker | None = rt.get("permissions") if rt else None
        if perms is not None:
            perms.clear_trusted_tools()
            self.refresh_autonomy_state()

    def refresh_memory_and_voice(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        memory = rt.get("memory")
        if memory is not None:
            cat = self.mem_category_combo.currentText()
            records = memory.personal.list_records(category=None if cat == "all" else cat, include_inactive=False, limit=120)
            self.memory_table.setRowCount(len(records))
            for idx, r in enumerate(records):
                vals = [r.id, r.category, r.status, r.title, r.content[:220]]
                for c, v in enumerate(vals):
                    self.memory_table.setItem(idx, c, QTableWidgetItem(v))
            self.mem_summary_lbl.setText(f"{len(records)} active records")

        pv = rt.get("personal_voice")
        if pv is not None:
            st = pv.status()
            self.pv_learning_cb.blockSignals(True)
            self.pv_learning_cb.setChecked(bool(st.get("learning_enabled", True)))
            self.pv_learning_cb.blockSignals(False)
            self.pv_stats_lbl.setText(
                f"Conversations: {st.get('conversations', 0):,}  ·  Turns: {st.get('turns', 0):,}  ·  "
                f"Profile v{st.get('profile_version', 1)}  ·  "
                f"Language mix: {st.get('english_ratio', 0) * 100:.0f}% EN / {st.get('arabic_ratio', 0) * 100:.0f}% AR"
            )

    def _on_test_memory_retrieval(self) -> None:
        rt = self._get_runtime()
        memory = rt.get("memory") if rt else None
        q = self.mem_query_input.text().strip()
        if memory is None or not q:
            self.refresh_memory_and_voice()
            return
        hits = memory.retrieve_relevant(q, top_k=12)
        self.memory_table.setRowCount(len(hits))
        for idx, h in enumerate(hits):
            r = h.record
            vals = [r.id, r.category, f"{r.status} ({h.score:.2f})", r.title, r.content[:220]]
            for c, v in enumerate(vals):
                self.memory_table.setItem(idx, c, QTableWidgetItem(v))
        self.mem_summary_lbl.setText(f"{len(hits)} matches for '{q}'")

    def _on_confirm_memory(self) -> None:
        rt = self._get_runtime()
        rows = self.memory_table.selectionModel().selectedRows()
        if not rt or not rows:
            return
        item = self.memory_table.item(rows[0].row(), 0)
        if item is None:
            return
        rt["memory"].personal.confirm_record(item.text())
        self.refresh_memory_and_voice()

    def _on_delete_memory(self) -> None:
        rt = self._get_runtime()
        rows = self.memory_table.selectionModel().selectedRows()
        if not rt or not rows:
            return
        item = self.memory_table.item(rows[0].row(), 0)
        if item is None:
            return
        rt["memory"].personal.delete_record(item.text())
        self.refresh_memory_and_voice()

    def _on_export_memories(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Personal Memory JSON", "personal_memory_export.json", "JSON (*.json)")
        if path:
            rt["memory"].personal.export_json(Path(path))

    def _on_toggle_pv_learning(self, checked: bool) -> None:
        rt = self._get_runtime()
        if rt and rt.get("personal_voice"):
            rt["personal_voice"].set_learning_enabled(checked)

    def _on_reanalyze_pv(self) -> None:
        rt = self._get_runtime()
        if rt and rt.get("personal_voice"):
            rt["personal_voice"].refresh_profile()
            self.refresh_memory_and_voice()
            QMessageBox.information(self, "Profile Updated", "Personal Voice profile re-analyzed from local history.")

    def _on_export_sft(self) -> None:
        rt = self._get_runtime()
        if not rt or not rt.get("personal_voice") or not rt.get("vault"):
            return
        pv = rt["personal_voice"]
        stats = export_sft_dataset(pv.store, rt["vault"].sft_dir)
        QMessageBox.information(self, "SFT Dataset Exported", f"Exported {stats['train_examples']} train + {stats['valid_examples']} valid pairs to ~/.rivo-private/.")

    def _on_rebuild_personal_model(self) -> None:
        rt = self._get_runtime()
        if not rt or not rt.get("personal_voice") or not rt.get("vault"):
            return
        pv = rt["personal_voice"]
        pv.refresh_profile()
        res = build_personalized_ollama_model(pv.profile, rt["vault"].modelfile_path)
        if res.get("ok"):
            QMessageBox.information(self, "Model Rebuilt", f"Local Ollama model '{res['model_name']}' updated.")
        else:
            QMessageBox.warning(self, "Build Failed", str(res.get("error", "Unknown error")))

    def _on_index_docs(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        stats = rt["kb"].index_directory(rt["workspace"])
        QMessageBox.information(self, "RAG Index Updated", f"Indexed {stats['files_indexed']} files ({stats['chunks_indexed']} chunks).")

    def _on_check_voice_readiness(self) -> None:
        win = self.window()
        rec = getattr(win, "recognizer", None)
        if rec is None:
            return
        QMessageBox.information(self, "Voice Readiness", json.dumps(rec.check_status(), indent=2))

    def refresh_computer_access(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        perception = rt.get("perception")
        if perception is not None:
            try:
                st = perception.check_permissions(prompt=False)
                ax = bool(st.get("accessibility"))
                sr = bool(st.get("screen_recording"))
                auto = bool(st.get("automation_system_events"))
                pw = bool(st.get("playwright_installed"))
                self.ca_ax_badge.set_status("ready" if ax else "failed", "Granted" if ax else "Not Granted")
                self.ca_sr_badge.set_status("ready" if sr else "failed", "Granted" if sr else "Not Granted")
                self.ca_auto_badge.set_status("ready" if auto else "failed", "Granted" if auto else "Not Granted")
                self.ca_browser_lbl.setText("Playwright (installed)" if pw else "Chrome CDP (zero-dep fallback)")
            except Exception:
                pass
        scope = rt.get("file_scope")
        if scope is not None:
            self.ca_roots_lbl.setText("\n".join(str(r) for r in scope.roots))

        win = self.window()
        rec = getattr(win, "recognizer", None)
        if rec is not None:
            try:
                vst = rec.check_status()
                mic_ok = vst.get("mic_auth") == "authorized"
                sp_ok = vst.get("speech_auth") == "authorized"
                self.ca_mic_badge.set_status("ready" if mic_ok else "waiting_approval", str(vst.get("mic_auth", "unknown")))
                self.ca_speech_badge.set_status("ready" if sp_ok else "waiting_approval", str(vst.get("speech_auth", "unknown")))
            except Exception:
                pass
