"""Rivo Desktop Application Shell — modular PySide6 coordinator connecting all views to real backend state."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.computer.handoff import HandoffController, HandoffState
from app.computer.navigation_mode import NavigationMode
from app.runtime import build_runtime, close_runtime
from app.security.permissions import (
    ApprovalMode,
    PermissionCategory,
    PermissionChecker,
    format_approval_action_summary,
)
from app.ui.activity_panel import ActivityPanel
from app.ui.components import (
    EditorialMessageWidget,
    InlineApprovalBanner,
    VoiceActivityBar,
)
from app.ui.screen_overlay import ScreenOverlayHUD
from app.ui.sidebar import CollapsibleSidebar
from app.ui.theme import (
    RIVO_STYLESHEET,
    RivoTokens,
    build_stylesheet,
    build_tray_status_icon,
    get_palette,
    load_app_icon,
    make_glyph_icon,
    render_brand_mark,
)
from app.ui.views import (
    ComputerActivityView,
    FilesWorkspaceView,
    IntegrationsView,
    SettingsView,
    TasksView,
)
from app.ui.voice_hud import FloatingVoiceHUD
from app.ui.workers import (
    AgentWorker,
    AppQuitFilter,
    ApprovalBridge,
    HandoffSignalBridge,
    SpeakerSignalBridge,
    VoiceListenerWorker,
    WakeSignalBridge,
)
from app.voice.addressing import (
    VoiceConversationSession,
    VoiceInteractionMode,
    WakeSensitivity,
)
from app.voice.background import (
    VoicePreferencesStore,
    is_launch_at_login_enabled,
    set_launch_at_login,
)
from app.voice.bilingual import LanguageMode
from app.voice.commands import (
    classify_interruption,
    detect_handoff_command,
    parse_voice_approval_intent,
    play_sound_cue,
)
from app.voice.coordinator import VoiceSessionCoordinator
from app.voice.fast_path import normalize_voice_transcript, try_instant_command
from app.voice.semantic_vad import is_backchannel_filler, parse_navigation_mode_voice
from app.voice.speaker import SpeakerVerifier
from app.voice.state_machine import VoiceStateMachine, VoiceStateTransition
from app.voice.stt import MacOSSpeechRecognizer
from app.voice.tts import VoiceSpeaker
from app.voice.wake import ProcessedVoiceTurn, WakeWordDaemon

DARK_STYLESHEET = RIVO_STYLESHEET
_build_tray_icon = build_tray_status_icon


class RivoMainWindow(QMainWindow):
    """Rivo 2.1 Desktop Control Center — calm, modular, voice-first computer-use experience."""

    def __init__(self, *, show_hud: bool = False, start_in_background: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("Rivo — Autonomous Computer-Use Assistant")
        self.setWindowIcon(load_app_icon())
        self.resize(1320, 840)
        self.setMinimumSize(940, 620)

        # Thread-safe Qt signal bridges
        self.approval_bridge = ApprovalBridge()
        self.approval_bridge.approval_requested.connect(self._on_approval_requested)

        self.speaker_bridge = SpeakerSignalBridge()
        self.speaker_bridge.speaking_changed.connect(self._on_speaking_changed)

        self.handoff_bridge = HandoffSignalBridge()
        self.handoff_bridge.state_changed.connect(self._on_handoff_state_changed)

        self.wake_bridge = WakeSignalBridge()
        self.wake_bridge.wake_detected.connect(self._on_wake_word_triggered)
        self.wake_bridge.utterance_detected.connect(self._on_live_utterance)
        self.wake_bridge.barge_in_received.connect(self._on_barge_in_received)
        self.wake_bridge.partial_received.connect(self._on_live_partial)
        self.wake_bridge.level_received.connect(self._on_live_level)
        self.wake_bridge.state_changed.connect(self._on_wake_state_changed)
        self.wake_bridge.fsm_state_changed.connect(self._on_fsm_state_changed)
        self.wake_bridge.speaker_badge_changed.connect(self._on_speaker_badge_changed)
        self.wake_bridge.wake_error.connect(self._on_wake_error)

        self.overlay = ScreenOverlayHUD()
        self._mouse_takeover_timer = QTimer(self)
        self._mouse_takeover_timer.setInterval(150)
        self._mouse_takeover_timer.timeout.connect(self._poll_human_mouse_takeover)

        self._worker: AgentWorker | None = None
        self._voice_worker: VoiceListenerWorker | None = None
        self._mic_disabled_by_user = False
        self._task_audio_blocked = False
        self._last_esc_ts: float = 0.0
        self._rt: dict[str, Any] = {}
        self.voice_coordinator: VoiceSessionCoordinator | None = None
        self._pending_approval = False
        self._pending_tool_name = ""
        self._pending_approval_category = ""
        self._pending_allow_task_trust = False
        self._hud_was_visible_before_approval = False
        self._hud_auto_shown_for_approval = False
        self._approval_voice_worker_active = False
        self._force_quit = False
        self._bg_notice_shown = False
        self._screen_perms_ready = False
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_status_action: QAction | None = None
        self._tray_wake_action: QAction | None = None
        self._tray_bg_action: QAction | None = None

        # Active conversation & message stream state
        self._active_conversation_id: int | None = None
        self._active_assistant_msg: EditorialMessageWidget | None = None
        self._turn_tools_buffer: list[dict[str, Any]] = []
        self._pending_attachments: list[str] = []
        self._message_widgets: list[EditorialMessageWidget] = []

        # Bootstrap runtime & preferences
        self._approval_mode: ApprovalMode = "balanced"
        self._init_runtime()
        self._prefs_store = VoicePreferencesStore(self._rt["vault"].voice_settings_path)
        prefs = self._prefs_store.load()

        self._theme_mode: str = str(prefs.get("appearance", "dark"))
        self._reduced_motion: bool = bool(prefs.get("reduced_motion", False))
        self._notifications_enabled: bool = bool(prefs.get("notifications_enabled", True))
        self._run_in_background: bool = bool(prefs.get("run_in_background", True))
        _imode_map: dict[str, VoiceInteractionMode] = {
            "wake_session": "wake_session",
            "always_on_addressed": "always_on_addressed",
            "push_to_talk": "push_to_talk",
        }
        self._voice_interaction_mode: VoiceInteractionMode = _imode_map.get(
            str(prefs.get("voice_interaction_mode", "wake_session")), "wake_session"
        )
        self._language_mode: LanguageMode = str(prefs.get("language_mode", "bilingual"))  # type: ignore[assignment]
        self._wake_sensitivity: WakeSensitivity = str(prefs.get("wake_sensitivity", "balanced"))  # type: ignore[assignment]
        self._wake_word: str = str(prefs.get("wake_word", "Rivo"))
        self._barge_in_enabled: bool = bool(prefs.get("barge_in_enabled", True))
        self._always_on_voice: bool = self._voice_interaction_mode == "always_on_addressed"
        self._speak_replies: bool = bool(prefs.get("speak_replies", False))
        self._background_wake_only: bool = bool(prefs.get("background_wake_only", True))
        self._wake_enabled: bool = (
            bool(prefs.get("wake_word_enabled", True))
            and self._voice_interaction_mode != "push_to_talk"
        )
        self._require_wake_prefix: bool = bool(prefs.get("require_wake_prefix", False))
        self._auto_send_voice: bool = bool(prefs.get("hands_free", True))
        self._wake_state: str = "stopped"

        # Apply persisted autonomy, model routing, and max_steps immediately to real backend
        saved_mode = str(prefs.get("autonomy_mode", "balanced")).lower()
        if saved_mode in {"assisted", "balanced", "autonomous", "standard", "auto", "strict"}:
            self._approval_mode = saved_mode  # type: ignore[assignment]
            self._rt["permissions"].set_mode(self._approval_mode)
        mr = self._rt.get("model_router")
        if mr is not None:
            mr.mode = "auto" if prefs.get("model_routing") == "auto" else "pinned"
        agent = self._rt.get("agent")
        if agent is not None:
            agent.max_steps = int(prefs.get("max_steps", 14))

        # Explicit 11-state Voice FSM, Conversational Turn Session & Optional Speaker Verifier
        self.voice_fsm = VoiceStateMachine("idle")
        self.voice_fsm.subscribe(self._on_fsm_transition_threadsafe)
        self.voice_session = VoiceConversationSession(ttl_seconds=float(prefs.get("session_ttl_s", 20)))
        self.speaker_verifier = SpeakerVerifier(
            self._rt["vault"].root / "voiceprints.json",
            enabled=bool(prefs.get("speaker_verification_enabled", False)),
            threshold=float(prefs.get("speaker_verification_threshold", 0.72)),
        )

        self.speaker = VoiceSpeaker(
            enabled=bool(prefs.get("tts_enabled", True)),
            voice=str(prefs.get("voice", "Samantha")),
            arabic_voice=str(prefs.get("arabic_voice", "Majed")),
            rate_wpm=int(prefs.get("rate_wpm", 195)),
            on_state_change=self.speaker_bridge.speaking_changed.emit,
        )
        self._bind_voice_coordinator()
        self.recognizer = MacOSSpeechRecognizer(
            locale=str(prefs.get("locale", "en-US")),
            silence_seconds=float(prefs.get("silence_endpoint_s", 2.0)),
            max_seconds=float(prefs.get("max_command_seconds", 180)),
            vad_min_db=float(prefs.get("vad_min_db", -42.0)),
            mic_uid=str(prefs.get("mic_uid", "")),
        )
        start_mode = (
            "open"
            if (self._always_on_voice and not (start_in_background and self._background_wake_only))
            else "wake"
        )
        self.wake_daemon = WakeWordDaemon(
            self.recognizer,
            on_wake=lambda m: self.wake_bridge.wake_detected.emit(m.matched_phrase, m.command, m.transcript),
            on_utterance=self.wake_bridge.utterance_detected.emit,
            on_barge_in=self.wake_bridge.barge_in_received.emit,
            on_turn_processed=self._on_voice_turn_processed_bg,
            on_partial=self.wake_bridge.partial_received.emit,
            on_level=self.wake_bridge.level_received.emit,
            on_state=self.wake_bridge.state_changed.emit,
            on_error=self.wake_bridge.wake_error.emit,
            echo_checker=self.speaker.is_own_echo,
            require_prefix=self._require_wake_prefix,
            wake_sensitivity=self._wake_sensitivity,
            custom_wake_word=self._wake_word,
            interaction_mode=self._voice_interaction_mode,
            language_mode=self._language_mode,
            initial_mode=start_mode,
            session=self.voice_session,
            verifier=self.speaker_verifier,
            state_machine=self.voice_fsm,
            chunk_seconds=float(prefs.get("chunk_seconds", 25)),
            barge_in_enabled=self._barge_in_enabled,
        )

        self._build_ui(prefs)
        self._init_hud()
        self._init_tray()
        self._init_shortcuts()
        self._apply_theme(self._theme_mode)
        self._apply_reduced_motion(self._reduced_motion)
        self._refresh_conversations_list()
        self._refresh_screen_permission_badge()
        self._sync_wake_indicators()
        self._warm_up_model_async()

        if (
            self._wake_enabled
            and os.getenv("QT_QPA_PLATFORM") != "offscreen"
            and os.getenv("RIVO_DISABLE_WAKE_AUTOSTART") != "1"
        ):
            self.wake_daemon.start()
        elif start_in_background and not self._wake_enabled:
            self._set_wake_enabled(True)

        if show_hud and not start_in_background:
            self.hud.show()

    # --- Runtime Management ---

    def _get_runtime(self) -> dict[str, Any]:
        return self._rt

    def _warm_up_model_async(self) -> None:
        client = self._rt.get("client")
        if client is not None:
            threading.Thread(target=client.warm_up, name="ollama-warmup", daemon=True).start()

    def _init_runtime(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        workspace: Path | None = None,
    ) -> None:
        self._close_runtime()
        permissions = PermissionChecker(
            approval_handler=self.approval_bridge.request_from_worker,
            mode=self._approval_mode,
        )
        self.approval_bridge.permissions = permissions
        self._rt = build_runtime(
            model=model,
            base_url=base_url,
            workspace=workspace,
            permissions=permissions,
            on_event=self._handle_agent_event_from_worker,
        )
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.set_state_callback(self.handoff_bridge.state_changed.emit)
        self._bind_voice_coordinator()

    def _bind_voice_coordinator(self) -> None:
        coord: VoiceSessionCoordinator | None = self._rt.get("voice_coordinator")
        self.voice_coordinator = coord
        if coord is None:
            return
        if hasattr(self, "voice_fsm"):
            coord.fsm = self.voice_fsm
        if hasattr(self, "speaker"):
            coord.speaker = self.speaker
        if hasattr(self, "_speak_replies"):
            coord.personality.speak_replies = self._speak_replies

    def _trigger_screen_prefetch(self) -> None:
        prefetcher = self._rt.get("prefetcher")
        if prefetcher is None:
            return
        if os.getenv("QT_QPA_PLATFORM") == "offscreen" and not getattr(prefetcher, "_allow_in_offscreen", False):
            return
        try:
            prefetcher.trigger_async()
        except Exception:
            pass

    def _apply_navigation_mode(self, mode: NavigationMode, *, reason: str = "switched by voice command") -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.set_navigation_mode(mode, reason=reason)
        label = {"dry-run": "Dry-run", "background": "Background", "drive": "Drive", "guide": "Guide"}[mode]
        if hasattr(self, "mode_btn"):
            self.mode_btn.setText(label)
        self.overlay.set_navigation_mode(mode)
        play_sound_cue("click")

    def _close_runtime(self) -> None:
        close_runtime(self._rt)

    def _handle_agent_event_from_worker(self, event: dict[str, Any]) -> None:
        if self._worker is not None:
            self._worker.event_emitted.emit(event)

    # --- Build Modular Shell ---

    def _build_ui(self, prefs: dict[str, Any]) -> None:
        central = QWidget()
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # 1. Collapsible Left Sidebar
        self.sidebar = CollapsibleSidebar(theme=self._theme_mode)
        self.sidebar.nav_selected.connect(self._navigate_to)
        self.sidebar.new_conversation_requested.connect(self._on_new_conversation)
        self.sidebar.conversation_selected.connect(self._on_load_conversation)
        self.sidebar.conversation_renamed.connect(self._on_rename_conversation)
        self.sidebar.conversation_deleted.connect(self._on_delete_conversation)
        self.sidebar.conversation_search_changed.connect(self._refresh_conversations_list)
        self.sidebar.mic_toggled.connect(lambda: self._set_always_on_voice(not self._always_on_voice))
        shell.addWidget(self.sidebar)

        # 2. Main Right Column (Top Header + View Stack)
        main_col = QWidget()
        main_lay = QVBoxLayout(main_col)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        # Calm Minimal Top Header Bar (48px height, uniform 8px spacing)
        top_bar = QFrame()
        top_bar.setObjectName("topHeaderBar")
        top_bar.setFixedHeight(48)
        top_row = QHBoxLayout(top_bar)
        top_row.setContentsMargins(16, 0, 16, 0)
        top_row.setSpacing(8)

        self.page_title_lbl = QLabel("Chat")
        self.page_title_lbl.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.status_label = QLabel("Ready")
        self.status_label.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_MUTED};")

        self.quick_model_combo = QComboBox()
        self.quick_model_combo.setObjectName("headerCombo")
        self.quick_model_combo.setFixedHeight(30)
        self.quick_model_combo.setMinimumWidth(128)
        self.quick_model_combo.addItems(["qwen3.5:4b", "rivo-personal:latest", "qwen3.5:9b", "qwen3.5:2b"])
        self.quick_model_combo.setCurrentText(str(self._rt["model"]))
        self.quick_model_combo.setToolTip("Switch active local Ollama model")
        self.quick_model_combo.currentTextChanged.connect(self._on_quick_model_changed)

        self.mode_btn = QPushButton("Background")
        self.mode_btn.setObjectName("ghostBtn")
        self.mode_btn.setFixedHeight(30)
        self.mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mode_btn.setToolTip("Navigation mode: Dry-run / Background / Drive / Guide (click to cycle)")
        self.mode_btn.clicked.connect(self._cycle_navigation_mode)
        self._mode_order: tuple[NavigationMode, ...] = ("background", "drive", "guide", "dry-run")

        self.perms_btn = QPushButton("Permissions")
        self.perms_btn.setObjectName("ghostBtn")
        self.perms_btn.setFixedHeight(30)
        self.perms_btn.setVisible(False)
        self.perms_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.perms_btn.setToolTip("Grant missing macOS Accessibility or Screen Recording permissions")
        self.perms_btn.clicked.connect(self._on_grant_screen_permissions)

        self.hud_btn = QPushButton("")
        self.hud_btn.setObjectName("iconBtn")
        self.hud_btn.setFixedSize(30, 30)
        self.hud_btn.setIconSize(QSize(15, 15))
        self.hud_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hud_btn.setToolTip("Toggle floating voice control")
        self.hud_btn.clicked.connect(self._toggle_hud)

        self.activity_toggle_btn = QPushButton("")
        self.activity_toggle_btn.setObjectName("iconBtn")
        self.activity_toggle_btn.setFixedSize(30, 30)
        self.activity_toggle_btn.setIconSize(QSize(15, 15))
        self.activity_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.activity_toggle_btn.setToolTip("Toggle live Activity Panel (Cmd+Shift+A)")
        self.activity_toggle_btn.clicked.connect(self._toggle_activity_panel)

        top_row.addWidget(self.page_title_lbl)
        top_row.addWidget(self.status_label)
        top_row.addStretch()
        top_row.addWidget(self.quick_model_combo)
        top_row.addWidget(self.mode_btn)
        top_row.addWidget(self.perms_btn)
        top_row.addWidget(self.hud_btn)
        top_row.addWidget(self.activity_toggle_btn)
        main_lay.addWidget(top_bar)

        # Stacked Pages: 0=Workspace, 1=Tasks, 2=Computer, 3=Files, 4=Settings/Memory, 5=Integrations
        page_wrap = QWidget()
        pw_lay = QVBoxLayout(page_wrap)
        pw_lay.setContentsMargins(16, 16, 16, 16)
        pw_lay.setSpacing(0)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_workspace_view())

        self.tasks_view = TasksView(self._get_runtime)
        self.tasks_view.pause_requested.connect(self._on_takeover_requested)
        self.tasks_view.resume_requested.connect(self._on_resume_requested)
        self.tasks_view.stop_requested.connect(self._on_cancel_task_requested)
        self.tasks_view.resume_interrupted_requested.connect(self._on_resume_checkpoint)
        self.pages.addWidget(self.tasks_view)

        self.computer_view = ComputerActivityView(self._get_runtime)
        self.computer_view.grant_permissions_requested.connect(self._on_grant_screen_permissions)
        self.computer_view.take_control_requested.connect(self._on_takeover_requested)
        self.computer_view.resume_control_requested.connect(self._on_resume_requested)
        self.computer_view.stop_control_requested.connect(self._on_cancel_task_requested)
        self.pages.addWidget(self.computer_view)

        self.files_view = FilesWorkspaceView(self._get_runtime)
        self.files_view.status_message.connect(lambda m: self.status_label.setText(m))
        self.pages.addWidget(self.files_view)

        self.settings_view = SettingsView(self._get_runtime, prefs)
        self.settings_view.settings_applied.connect(self._on_apply_settings_dict)
        self.settings_view.autonomy_mode_changed.connect(self._on_approval_mode_changed)
        self.settings_view.grant_permissions_requested.connect(self._on_grant_screen_permissions)
        self.pages.addWidget(self.settings_view)

        self.integrations_view = IntegrationsView(self._get_runtime)
        self.integrations_view.status_message.connect(lambda m: self.status_label.setText(m))
        self.pages.addWidget(self.integrations_view)

        pw_lay.addWidget(self.pages)
        main_lay.addWidget(page_wrap, stretch=1)

        shell.addWidget(main_col, stretch=1)
        self.setCentralWidget(central)

    def _build_workspace_view(self) -> QWidget:
        view = QWidget()
        outer = QHBoxLayout(view)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(12)

        # Left/Center: Conversation + Voice Strip + Inline Approval + Composer
        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(12)

        # Minimal Voice Strip
        self.voice_bar = VoiceActivityBar(theme=self._theme_mode)
        self.voice_bar.mute_clicked.connect(self._on_mute_toggled)
        self.voice_bar.stop_speaking_clicked.connect(self._on_stop_speaking)
        self.voice_bar.cancel_task_clicked.connect(self._on_cancel_task_requested)
        self.voice_bar.stop_listening_clicked.connect(self._on_stop_listening_clicked)
        self.voice_bar.audio_settings_clicked.connect(self._open_voice_settings)
        self.voice_bar.set_muted(not self.speaker.enabled)
        cl.addWidget(self.voice_bar)

        # Inline Approval Banner (appears right in context when needed)
        self.approval_banner = InlineApprovalBanner()
        self.approval_banner.decided.connect(self._resolve_approval)
        self.approval_banner.always_allow.connect(self._on_always_allow_clicked)
        self.approval_banner.revision_requested.connect(self._on_approval_revision_requested)
        cl.addWidget(self.approval_banner)

        # Scrollable Editorial Conversation Area
        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_container = QWidget()
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(12, 8, 12, 12)
        self.chat_layout.setSpacing(12)

        # Calm Minimal Welcome Hero (disappears as soon as messages arrive)
        self.welcome_hero = QWidget()
        wh = QVBoxLayout(self.welcome_hero)
        wh.setContentsMargins(24, 64, 24, 24)
        wh.setSpacing(16)
        wh.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.hero_mark = QLabel()
        self.hero_mark.setFixedSize(36, 36)
        self.hero_mark.setPixmap(render_brand_mark(36, theme=self._theme_mode))
        wh.addWidget(self.hero_mark, alignment=Qt.AlignmentFlag.AlignCenter)

        h1 = QLabel("How can I help?")
        h1.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h1.setStyleSheet("font-size: 20px; font-weight: 600; letter-spacing: -0.3px;")
        wh.addWidget(h1)

        chips_grid = QGridLayout()
        chips_grid.setContentsMargins(0, 4, 0, 0)
        chips_grid.setSpacing(8)
        chips_data = (
            ("Organize Downloads", "Organize my Downloads folder (dry run only)"),
            ("Inspect active window", "What app and window are currently open on my screen?"),
            ("Find duplicates", "Find duplicate files in Downloads"),
            ("Check readiness", "check now"),
        )
        for idx, (label, prompt) in enumerate(chips_data):
            chip = QPushButton(label)
            chip.setObjectName("chipBtn")
            chip.setFixedHeight(36)
            chip.setFixedWidth(200)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, p=prompt: self._run_quick_prompt(p))
            chips_grid.addWidget(chip, idx // 2, idx % 2)
        wh.addLayout(chips_grid)

        self.chat_layout.addWidget(self.welcome_hero)
        self.chat_layout.addStretch()
        self.chat_scroll.setWidget(self.chat_container)
        cl.addWidget(self.chat_scroll, stretch=1)

        # Attachment Chips Strip (visible only when files/images are attached)
        self.attach_strip = QWidget()
        self.attach_strip.setVisible(False)
        self.attach_strip_lay = QHBoxLayout(self.attach_strip)
        self.attach_strip_lay.setContentsMargins(4, 0, 4, 0)
        self.attach_strip_lay.setSpacing(8)
        cl.addWidget(self.attach_strip)

        # Unified Minimal Composer Dock (equal 8px padding & gaps, icon-first controls)
        composer = QFrame()
        composer.setObjectName("composerDock")
        crow = QHBoxLayout(composer)
        crow.setContentsMargins(8, 8, 8, 8)
        crow.setSpacing(8)

        self.attach_btn = QPushButton("")
        self.attach_btn.setObjectName("iconBtn")
        self.attach_btn.setFixedSize(32, 32)
        self.attach_btn.setIconSize(QSize(15, 15))
        self.attach_btn.setToolTip("Attach a local file or image")
        self.attach_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attach_btn.clicked.connect(self._on_attach_file)

        self.prompt_input = QLineEdit()
        self.prompt_input.setObjectName("composerInput")
        self.prompt_input.setPlaceholderText("Message Rivo…")
        self.prompt_input.returnPressed.connect(self._on_send_clicked)

        self._talk_listening = False
        self.talk_btn = QPushButton("")
        self.talk_btn.setObjectName("talkMainBtn")
        self.talk_btn.setFixedSize(32, 32)
        self.talk_btn.setIconSize(QSize(15, 15))
        self.talk_btn.setToolTip("Voice input (Ctrl+Space)")
        self.talk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.talk_btn.clicked.connect(self._on_talk_toggled)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("secondaryBtn")
        self.pause_btn.setFixedHeight(30)
        self.pause_btn.setVisible(False)
        self.pause_btn.clicked.connect(self._on_pause_resume_toggled)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("dangerBtn")
        self.stop_btn.setFixedHeight(30)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._on_cancel_task_requested)

        self.send_btn = QPushButton("")
        self.send_btn.setObjectName("sendMainBtn")
        self.send_btn.setFixedSize(32, 32)
        self.send_btn.setIconSize(QSize(15, 15))
        self.send_btn.setToolTip("Send (Enter)")
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.clicked.connect(self._on_send_clicked)

        crow.addWidget(self.attach_btn)
        crow.addWidget(self.prompt_input, stretch=1)
        crow.addWidget(self.talk_btn)
        crow.addWidget(self.pause_btn)
        crow.addWidget(self.stop_btn)
        crow.addWidget(self.send_btn)
        cl.addWidget(composer)

        # Right: Expandable Activity Panel (hidden until toggled or a task runs)
        self.activity_panel = ActivityPanel(theme=self._theme_mode)
        self.activity_panel.close_requested.connect(self._toggle_activity_panel)
        self.activity_panel.setVisible(False)

        splitter.addWidget(center)
        splitter.addWidget(self.activity_panel)
        splitter.setSizes([760, 320])
        outer.addWidget(splitter)
        return view

    # --- Theme, Motion & Navigation ---

    def _set_talk_btn_listening(self, listening: bool) -> None:
        self._talk_listening = listening
        p = get_palette(self._theme_mode)
        self.talk_btn.setProperty("listening", self._talk_listening)
        self.talk_btn.setIcon(
            make_glyph_icon("mic", p.accent_bright if self._talk_listening else p.text_secondary, 15)
        )
        self.talk_btn.setToolTip(
            "Stop voice input (Ctrl+Space)" if self._talk_listening else "Voice input (Ctrl+Space)"
        )
        self.talk_btn.style().unpolish(self.talk_btn)
        self.talk_btn.style().polish(self.talk_btn)

    def _sync_activity_toggle_state(self) -> None:
        p = get_palette(self._theme_mode)
        visible = self.activity_panel.isVisible()
        self.activity_toggle_btn.setProperty("active", visible)
        self.activity_toggle_btn.setIcon(
            make_glyph_icon("activity", p.accent if visible else p.text_secondary, 15)
        )
        self.activity_toggle_btn.style().unpolish(self.activity_toggle_btn)
        self.activity_toggle_btn.style().polish(self.activity_toggle_btn)

    def _apply_theme(self, mode: str) -> None:
        self._theme_mode = "light" if mode.lower() == "light" else "dark"
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(build_stylesheet(self._theme_mode))
        p = get_palette(self._theme_mode)
        self.status_label.setStyleSheet(f"font-size: 12px; color: {p.text_muted};")
        self.hero_mark.setPixmap(render_brand_mark(36, theme=self._theme_mode))
        self.sidebar.apply_theme(self._theme_mode)
        self.activity_panel.apply_theme(self._theme_mode)
        self.voice_bar.apply_theme(self._theme_mode)
        if hasattr(self, "hud"):
            self.hud.apply_theme(self._theme_mode)
        self.attach_btn.setIcon(make_glyph_icon("paperclip", p.text_secondary, 15))
        self.hud_btn.setIcon(make_glyph_icon("wave", p.text_secondary, 15))
        self.send_btn.setIcon(make_glyph_icon("send", p.bg_canvas, 15))
        self._set_talk_btn_listening(self._talk_listening)
        self._sync_activity_toggle_state()
        for msg in self._message_widgets:
            msg.set_content(msg._raw_content, theme=self._theme_mode)
        self._refresh_screen_permission_badge()

    def _apply_reduced_motion(self, enabled: bool) -> None:
        self._reduced_motion = enabled
        self.sidebar.set_reduced_motion(enabled)
        self.voice_bar.set_reduced_motion(enabled)
        if hasattr(self, "hud"):
            self.hud.set_reduced_motion(enabled)

    def _navigate_to(self, nav_index: int) -> None:
        self.sidebar.set_active_nav(nav_index)
        titles = (
            "Chat",
            "Tasks",
            "Computer",
            "Files",
            "Memory",
            "Settings",
            "Integrations",
        )
        if 0 <= nav_index < len(titles):
            self.page_title_lbl.setText(titles[nav_index])

        self.activity_toggle_btn.setVisible(nav_index == 0)
        if nav_index == 0:
            self.pages.setCurrentIndex(0)
        elif nav_index == 1:
            self.pages.setCurrentIndex(1)
            self.tasks_view.refresh()
        elif nav_index == 2:
            self.pages.setCurrentIndex(2)
            self.computer_view.refresh_live_state()
        elif nav_index == 3:
            self.pages.setCurrentIndex(3)
            self.files_view.refresh()
        elif nav_index == 4:
            self.pages.setCurrentIndex(4)
            self.settings_view.open_section(4)
        elif nav_index == 5:
            self.pages.setCurrentIndex(4)
            self.settings_view.open_section(0)
        elif nav_index == 6:
            self.pages.setCurrentIndex(5)
            self.integrations_view.refresh()

    def _open_voice_settings(self) -> None:
        self._navigate_to(5)
        self.settings_view.open_section(2)

    def _toggle_activity_panel(self) -> None:
        self.activity_panel.setVisible(not self.activity_panel.isVisible())
        self._sync_activity_toggle_state()

    # --- Persistent Conversations ---

    def _refresh_conversations_list(self, query: str = "") -> None:
        store = self._rt.get("store")
        if store is None:
            return
        convs = store.list_conversations(query=query, limit=40)
        self.sidebar.set_conversations(convs, self._active_conversation_id)

    def _clear_chat_widgets(self) -> None:
        for w in self._message_widgets:
            self.chat_layout.removeWidget(w)
            w.deleteLater()
        self._message_widgets.clear()
        self._active_assistant_msg = None
        self.welcome_hero.setVisible(True)

    def _on_new_conversation(self) -> None:
        self._active_conversation_id = None
        self._clear_chat_widgets()
        agent = self._rt.get("agent")
        if agent is not None:
            agent.reset_conversation()
        self._navigate_to(0)
        self.prompt_input.setFocus()
        self._refresh_conversations_list()

    def _on_load_conversation(self, conversation_id: int) -> None:
        store = self._rt.get("store")
        if store is None:
            return
        self._active_conversation_id = conversation_id
        self._clear_chat_widgets()
        msgs = store.get_conversation_messages(conversation_id)
        agent = self._rt.get("agent")
        if agent is not None:
            agent.reset_conversation()
        if msgs:
            self.welcome_hero.setVisible(False)
            last_user = ""
            for m in msgs:
                self._append_message_widget(
                    m["role"],
                    m["content"],
                    tools=m.get("tools") or [],
                    attachments=m.get("attachments") or [],
                )
                if m["role"] == "user":
                    last_user = m["content"]
                elif m["role"] == "assistant" and agent is not None and last_user:
                    agent.conversation.add_turn(last_user, m["content"])
                    last_user = ""
        self._navigate_to(0)
        self._scroll_chat_to_bottom()

    def _on_rename_conversation(self, conversation_id: int, new_title: str) -> None:
        store = self._rt.get("store")
        if store is not None:
            store.rename_conversation(conversation_id, new_title)
            self._refresh_conversations_list(self.sidebar.search_input.text())

    def _on_delete_conversation(self, conversation_id: int) -> None:
        store = self._rt.get("store")
        if store is None:
            return
        store.delete_conversation(conversation_id)
        if self._active_conversation_id == conversation_id:
            self._on_new_conversation()
        else:
            self._refresh_conversations_list(self.sidebar.search_input.text())

    def _append_message_widget(
        self,
        role: str,
        content: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        attachments: list[str] | None = None,
    ) -> EditorialMessageWidget:
        self.welcome_hero.setVisible(False)
        widget = EditorialMessageWidget(
            role,
            content,
            theme=self._theme_mode,
            tools=tools,
            attachments=attachments,
        )
        # Insert before the bottom stretch item
        idx = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(idx, widget)
        self._message_widgets.append(widget)
        self._scroll_chat_to_bottom()
        return widget

    def _scroll_chat_to_bottom(self) -> None:
        QTimer.singleShot(
            20,
            lambda: self.chat_scroll.verticalScrollBar().setValue(
                self.chat_scroll.verticalScrollBar().maximum()
            ),
        )

    # --- Attachments ---

    def _on_attach_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Attach File or Image",
            str(Path.home() / "Downloads"),
            "All Files (*)",
        )
        for p in paths:
            if p and p not in self._pending_attachments:
                self._pending_attachments.append(p)
        self._render_attachment_strip()

    def _render_attachment_strip(self) -> None:
        while self.attach_strip_lay.count():
            item = self.attach_strip_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        if not self._pending_attachments:
            self.attach_strip.setVisible(False)
            return
        self.attach_strip.setVisible(True)
        for p in list(self._pending_attachments):
            chip = QPushButton(f"📎 {Path(p).name}  ×")
            chip.setObjectName("chipBtn")
            chip.clicked.connect(lambda _c=False, target=p: self._remove_attachment(target))
            self.attach_strip_lay.addWidget(chip)
        self.attach_strip_lay.addStretch()

    def _remove_attachment(self, path: str) -> None:
        if path in self._pending_attachments:
            self._pending_attachments.remove(path)
        self._render_attachment_strip()

    # --- Task Submission & Event Handling ---

    def _run_quick_prompt(self, text: str) -> None:
        self._navigate_to(0)
        self.prompt_input.setText(text)
        self._on_send_clicked()

    def _on_resume_checkpoint(self) -> None:
        self._run_quick_prompt("continue where you stopped")

    def _on_send_clicked(self, *, voice_origin: bool = False) -> None:
        raw_goal = self.prompt_input.text().strip()
        if not raw_goal and not self._pending_attachments:
            return
        if self._worker is not None and self._worker.isRunning():
            handoff: HandoffController | None = self._rt.get("handoff")
            if handoff is not None and raw_goal:
                handoff.inject_redirect(raw_goal)
                self.prompt_input.clear()
                self._append_message_widget("user", f"[Redirect] {raw_goal}")
            return

        attachments = list(self._pending_attachments)
        self._pending_attachments.clear()
        self._render_attachment_strip()
        self.prompt_input.clear()

        display_goal = raw_goal or f"Inspect attached file(s): {', '.join(Path(a).name for a in attachments)}"
        goal_for_agent = display_goal
        if attachments:
            att_lines = "\n".join(f"- {a}" for a in attachments)
            goal_for_agent = f"{display_goal}\n\n[Attached local files]:\n{att_lines}"

        # Persist conversation & user turn
        store = self._rt.get("store")
        if store is not None:
            if self._active_conversation_id is None:
                title = display_goal[:56] + ("…" if len(display_goal) > 56 else "")
                self._active_conversation_id = store.create_conversation(title)
            store.append_conversation_message(
                self._active_conversation_id,
                "user",
                display_goal,
                attachments=[Path(a).name for a in attachments],
            )
            self._refresh_conversations_list(self.sidebar.search_input.text())

        self._append_message_widget("user", display_goal, attachments=[Path(a).name for a in attachments])
        self._turn_tools_buffer = []

        # Zero-LLM instant fast-path (SkyDive/Freefall reflex grammar)
        instant = try_instant_command(
            goal_for_agent,
            desktop=self._rt.get("desktop_ctrl"),
            perception=self._rt.get("perception"),
            permissions=self._rt.get("permissions"),
            handoff=self._rt.get("handoff"),
            prefetcher=self._rt.get("prefetcher"),
        )
        if instant is not None:
            action = str(instant.get("action") or "")
            if action == "instant_handoff_check":
                self._refresh_screen_permission_badge()
            elif action == "instant_navigation_mode":
                mode_val = str(instant.get("mode") or "background")
                nav_map: dict[str, NavigationMode] = {
                    "dry-run": "dry-run",
                    "background": "background",
                    "drive": "drive",
                    "guide": "guide",
                }
                self._apply_navigation_mode(nav_map.get(mode_val, "background"), reason="switched by voice command")
            self._active_assistant_msg = self._append_message_widget("assistant", "")
            self._active_assistant_msg.add_tool_activity(action, ok=True, verified=True, duration_ms=0)
            self._on_agent_finished(str(instant["answer"]))
            return

        # Prepare live UI state
        self._active_assistant_msg = self._append_message_widget("assistant", "")
        self.activity_panel.begin_task(display_goal)
        self.activity_panel.setVisible(True)
        self._sync_activity_toggle_state()
        self.tasks_view.set_active_task_state(status="running", goal=display_goal, step_text="Understanding request…")
        self.send_btn.setEnabled(False)
        self.pause_btn.setText("Pause")
        self.pause_btn.setVisible(True)
        self.stop_btn.setVisible(True)
        self.status_label.setText("Working…")
        self._set_voice_visual_state("understanding", display_goal)

        self._worker = AgentWorker(self._rt["agent"], goal_for_agent, voice_origin=voice_origin)
        self._worker.event_emitted.connect(self._on_agent_event)
        self._worker.finished_answer.connect(self._on_agent_finished)
        self._worker.failed.connect(self._on_agent_failed)
        self._worker.finished.connect(self._on_worker_thread_finished)
        # Pause ambient open-mic during execution so room chatter does not inject false
        # commands, while intentional Push-to-Talk (Steer / Ctrl+Space), explicit barge-in,
        # and pending-approval voice responses remain live!
        self._task_audio_blocked = True
        self._pause_voice_for_work()
        self._worker.start()

    def _on_agent_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        if etype == "plan_progress":
            self.activity_panel.update_plan_progress(event)
            self.tasks_view.set_active_task_state(
                status="running",
                step_text=f"Plan progress: {event.get('completed', 0)}/{event.get('total', 0)} steps",
            )
            if self.voice_coordinator is not None and self._speak_replies and self.speaker.enabled:
                self.voice_coordinator.handle_agent_event(event)
        elif etype == "tool_call":
            step = int(event.get("step", 1))
            tool = str(event.get("tool", ""))
            args = event.get("args") or {}
            self.activity_panel.add_tool_call(step, tool, args)
            if self._active_assistant_msg is not None:
                self._active_assistant_msg.add_tool_activity(tool, ok=None)
            self._set_voice_visual_state("executing", f"Step {step}: {tool}")
            self.tasks_view.set_active_task_state(status="running", step_text=f"Step {step}: running {tool}")
        elif etype == "tool_result":
            tool = str(event.get("tool", ""))
            outcome = event.get("outcome") or {}
            self.activity_panel.update_tool_result(tool, outcome)
            self.computer_view.record_event(tool, outcome)
            self._turn_tools_buffer.append(
                {
                    "tool": tool,
                    "ok": bool(outcome.get("ok")),
                    "verified": bool(outcome.get("verified")),
                    "duration_ms": int(outcome.get("duration_ms", 0)),
                }
            )
            if self._active_assistant_msg is not None:
                self._active_assistant_msg.add_tool_activity(
                    tool,
                    ok=bool(outcome.get("ok")),
                    verified=bool(outcome.get("verified")),
                    duration_ms=int(outcome.get("duration_ms", 0)),
                )
        elif etype == "recovery":
            self.activity_panel.add_recovery(event)
            if self.voice_coordinator is not None and self._speak_replies and self.speaker.enabled:
                self.voice_coordinator.handle_agent_event(event)
        elif etype == "redirect":
            instr = str(event.get("instruction") or "").strip()
            if instr:
                self._set_voice_visual_state("executing", f"Steering: {instr[:72]}")
                self.tasks_view.set_active_task_state(status="running", step_text=f"Redirected: {instr[:96]}")
        elif etype == "verification":
            self.activity_panel.set_verification(event)
            self.tasks_view.set_active_task_state(
                status="running",
                counts_text=f"{event.get('verified_actions', 0)} verified · {event.get('failed_actions', 0)} failed · {event.get('recovery_attempts', 0)} recoveries",
            )
        elif etype == "metrics":
            self.activity_panel.set_metrics(event)
        elif etype == "token":
            chunk = str(event.get("text", ""))
            if chunk and self._active_assistant_msg is not None:
                self._active_assistant_msg.append_stream_chunk(chunk)
                self._scroll_chat_to_bottom()
        elif etype == "overlay_capture_pause":
            self.overlay.set_capture_paused(bool(event.get("paused", False)))
        elif etype == "overlay_highlight":
            play_sound_cue("click")
            self.overlay.show_target(
                x=float(event.get("x", 0)),
                y=float(event.get("y", 0)),
                width=float(event.get("width", 0)),
                height=float(event.get("height", 0)),
                label=str(event.get("label", "")),
                color=str(event.get("color", "#38bdf8")),
                duration_ms=int(event.get("duration_ms", 3200)),
            )
        elif etype == "navigation_mode_changed":
            raw_mode = str(event.get("new_mode", "background"))
            nav_map: dict[str, NavigationMode] = {
                "dry-run": "dry-run",
                "background": "background",
                "drive": "drive",
                "guide": "guide",
            }
            self.overlay.set_navigation_mode(nav_map.get(raw_mode, "background"))
            mode_labels = {"dry-run": "Dry-run", "background": "Background", "drive": "Drive", "guide": "Guide"}
            self.mode_btn.setText(mode_labels.get(raw_mode, raw_mode.title()))

    def _on_agent_finished(self, answer: str) -> None:
        if self._active_assistant_msg is None:
            self._active_assistant_msg = self._append_message_widget("assistant", answer)
        else:
            self._active_assistant_msg.set_content(answer, theme=self._theme_mode)

        store = self._rt.get("store")
        if store is not None and self._active_conversation_id is not None:
            store.append_conversation_message(
                self._active_conversation_id,
                "assistant",
                answer,
                tools=self._turn_tools_buffer,
            )

        self._active_assistant_msg = None
        self.send_btn.setEnabled(True)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.activity_panel.set_status("completed", "Completed")
        self.tasks_view.set_active_task_state(status="completed", step_text="Completed")
        self.status_label.setText("Ready")
        self._scroll_chat_to_bottom()
        self.tasks_view.refresh()

        self.voice_session.record_assistant_reply(answer)
        if self._speak_replies and self.speaker.enabled:
            self.speaker.speak(answer)
        else:
            self.voice_fsm.transition("listening" if self.voice_session.is_active() else "idle", "Ready for follow-up")
            self._set_voice_visual_state("idle", "Ready — speak a follow-up or type a command")
            self._maybe_resume_wake_daemon()

    def _on_worker_thread_finished(self) -> None:
        # `finished_answer` is emitted just before the worker thread exits. Retry
        # wake resumption after Qt confirms the thread is no longer running.
        self._task_audio_blocked = False
        if self._hud_auto_shown_for_approval and not self._hud_was_visible_before_approval:
            self._hud_auto_shown_for_approval = False
            self.hud.hide()
        self._maybe_resume_wake_daemon()

    def _pause_voice_for_work(self) -> None:
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.cancel_immediately()
        if self._wake_enabled:
            self.wake_daemon.pause()
        self.voice_bar.set_level(0.0)
        self.hud.set_level(0.0)

    def _on_agent_failed(self, error: str) -> None:
        if self._active_assistant_msg is not None:
            self._active_assistant_msg.set_content(f"**Error:** {error}", theme=self._theme_mode)
            self._active_assistant_msg = None
        else:
            self._append_message_widget("assistant", f"**Error:** {error}")
        self.send_btn.setEnabled(True)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.activity_panel.set_status("failed", "Failed")
        self.tasks_view.set_active_task_state(status="failed", step_text=error[:120])
        self.status_label.setText("Error")
        self._set_voice_visual_state("error", error)
        self.tasks_view.refresh()
        self._maybe_resume_wake_daemon()

    # --- Inline Approvals ---

    def _on_approval_requested(self, tool_name: str, args_json: str) -> None:
        self._pending_approval = True
        self._pending_tool_name = tool_name
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.enter_approval_wait(tool_name)
        play_sound_cue("approve")

        summary = args_json
        if tool_name == "execute_directory_organization":
            try:
                plan_id = str(json.loads(args_json).get("plan_id", ""))
                tx_store = self._rt.get("tx_store")
                if plan_id and tx_store is not None:
                    tx = tx_store.load(plan_id)
                    cats = ", ".join(f"{k}: {v}" for k, v in (tx.summary.get("categories") or {}).items())
                    sample = "\n".join(
                        f"  • {Path(op.source).name}  →  {op.category}/{Path(op.destination).name}"
                        for op in tx.operations[:10]
                    )
                    more = f"\n  … (+{len(tx.operations) - 10} more)" if len(tx.operations) > 10 else ""
                    summary = (
                        f"Dry-run Plan {plan_id} · Target: {tx.root_dir}\n"
                        f"Planned moves: {len(tx.operations)} (SHA-256 verified, full rollback saved)\n"
                        f"Categories: {cats}\n"
                        f"Conflicts renamed: {tx.summary.get('conflicts_resolved', 0)} · "
                        f"Duplicates preserved: {len(tx.duplicates)} · Ambiguous: {len(tx.ambiguous)} · Skipped: {len(tx.skipped)}\n"
                        f"{sample}{more}"
                    )
            except Exception:
                pass

        req = getattr(self.approval_bridge, "last_request", {}) or {}
        preview = req.get("preview") or {}
        digest = str(req.get("digest") or "")
        reason = str(req.get("reason") or "")
        category = str(req.get("category") or "")
        allow_task_trust = bool(req.get("allow_task_trust", False))
        self._pending_approval_category = category
        self._pending_allow_task_trust = allow_task_trust

        args_dict: dict[str, Any] = {}
        try:
            parsed_args = json.loads(args_json)
            if isinstance(parsed_args, dict):
                args_dict = parsed_args
        except Exception:
            pass
        headline, detail = format_approval_action_summary(
            tool_name,
            args_dict,
            preview if isinstance(preview, dict) else None,
        )

        if preview:
            lines = [summary] if summary != args_json and summary.strip() else []
            for key, value in preview.items():
                if isinstance(value, (dict, list)):
                    val_text = json.dumps(value, ensure_ascii=False, default=str)
                else:
                    val_text = str(value)
                lines.append(f"{key}: {val_text}")
            summary = "\n".join(lines) if lines else summary
        if digest:
            summary = f"{summary}\nApproval ID: {digest}" + (f" · {reason}" if reason else "")
        allow_trust = "capability:" not in reason
        if preview or digest:
            self.approval_banner.show_structured_request(
                tool_name,
                preview=preview,
                digest=digest,
                reason=reason,
                summary_text=summary,
                allow_trust=allow_trust,
            )
        else:
            self.approval_banner.show_request(tool_name, summary, allow_trust=allow_trust)
        self.activity_panel.set_status("waiting_approval", "Waiting Approval")
        self.tasks_view.set_active_task_state(status="waiting_approval", step_text=f"Waiting approval: {headline}")

        # Pop up the non-activating Floating Approval Overlay above ALL apps (Discord, Chrome, etc.)
        # so the user NEVER has to switch back to Rivo's main window to review or approve!
        if not self._hud_auto_shown_for_approval:
            self._hud_was_visible_before_approval = self.hud.isVisible()
            if not self._hud_was_visible_before_approval:
                self._hud_auto_shown_for_approval = True
        self.hud.show_approval_prompt(
            headline=headline,
            detail=detail,
            allow_task_trust=allow_task_trust,
            voice_listening=not self._mic_disabled_by_user,
        )
        self.voice_bar.set_voice_state("approval", f"{headline} — say Approve or Deny")

        if self.voice_coordinator is not None:
            pending_digest = digest or f"ui_{tool_name}"

            def _revise_from_voice(note: str, prev: dict[str, Any]) -> tuple[dict[str, Any], str]:
                self._on_approval_revision_requested(note)
                return ({**prev, "revision_note": note}, f"{pending_digest}_rev")

            self.voice_coordinator.set_pending_approval(
                tool=tool_name,
                preview=dict(preview) if isinstance(preview, dict) else {"summary": summary, "headline": headline},
                digest=pending_digest,
                allow_task_trust=allow_task_trust,
                on_approve=lambda _d: self._resolve_approval(True),
                on_approve_task=lambda _d: self._resolve_approval(True, trust_task=True),
                on_deny=lambda: self._resolve_approval(False),
                on_revise=_revise_from_voice,
            )

        spoken_prompt = (
            f"{headline}. Say approve, allow task, or deny."
            if allow_task_trust
            else f"{headline}. Say approve or deny."
        )
        if self.speaker.enabled:
            if (
                self._wake_enabled
                and self._barge_in_enabled
                and not self._mic_disabled_by_user
                and os.getenv("QT_QPA_PLATFORM") != "offscreen"
            ):
                self.wake_daemon.set_approval_listening(True)
                self.wake_daemon.enter_barge_in_mode()
            self.speaker.speak(spoken_prompt)
        else:
            self._start_hands_free_approval_listening()

    def _start_hands_free_approval_listening(self) -> None:
        """Automatically arm hands-free voice approval without needing wake word or app switching."""
        if not self._pending_approval or self._mic_disabled_by_user:
            return
        self.voice_session.activate(user_command=f"approve {self._pending_tool_name}")
        hint = (
            'Listening · Say "Approve", "Allow task", or "Deny"'
            if self._pending_allow_task_trust
            else 'Listening · Say "Approve", "Send", or "Deny"'
        )
        self.hud.set_voice_state("approval", hint)
        self.voice_bar.set_voice_state("approval", hint)

        if os.getenv("QT_QPA_PLATFORM") == "offscreen":
            return

        if self._wake_enabled and self.wake_daemon.is_running:
            self.wake_daemon.set_approval_listening(True)
            return

        # Fallback for Push-to-Talk mode (wake daemon off): start a hands-free listener automatically
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        self._approval_voice_worker_active = True
        self.voice_fsm.force_claim_mic("approval_listen")
        self.voice_fsm.transition("listening", "Hands-free approval listening")
        self._voice_worker = VoiceListenerWorker(
            self.recognizer,
            hands_free=True,
            wake_daemon=self.wake_daemon,
        )
        self._voice_worker.level_updated.connect(lambda r: (self.voice_bar.set_level(r), self.hud.set_level(r)))
        self._voice_worker.partial_transcript.connect(lambda t: self.hud.set_voice_state("approval", f"Heard: {t}"))
        self._voice_worker.final_transcript.connect(self._on_voice_final)
        self._voice_worker.voice_error.connect(self._on_voice_error)
        self._voice_worker.finished.connect(self._on_voice_worker_finished)
        self._voice_worker.start()

    def _stop_hands_free_approval_listening(self) -> None:
        if self._approval_voice_worker_active:
            self._approval_voice_worker_active = False
            if self._voice_worker is not None and self._voice_worker.isRunning():
                self._voice_worker.cancel_immediately()
            self.voice_fsm.release_mic("approval_listen")
        self.wake_daemon.set_approval_listening(False)
        if self._wake_enabled and self._worker is not None and self._worker.isRunning():
            self.wake_daemon.pause()

    def _on_approval_revision_requested(self, revision_note: str) -> None:
        """Invalidate the pending send approval and redirect the agent with the user's revision."""
        if not revision_note.strip():
            return
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.inject_redirect(
                f"Do not send yet — revise the draft first according to user feedback: {revision_note.strip()}"
            )
        self._resolve_approval(False)

    def _on_always_allow_clicked(self) -> None:
        if self._pending_tool_name:
            self._rt["permissions"].trust_tool(self._pending_tool_name)
        self._resolve_approval(True)

    def _resolve_approval(self, approved: bool, *, trust_task: bool = False) -> None:
        if not self._pending_approval:
            return
        category = self._pending_approval_category
        allow_task_trust = self._pending_allow_task_trust
        self._pending_approval = False
        self._pending_tool_name = ""
        self._pending_approval_category = ""
        self._pending_allow_task_trust = False

        if approved and trust_task and allow_task_trust and category:
            perms = self._rt.get("permissions")
            if perms is not None:
                cat_typed: PermissionCategory = category  # type: ignore[assignment]
                perms.trust_category_for_task(cat_typed)

        if self.voice_coordinator is not None:
            self.voice_coordinator.clear_pending_approval()
        self._stop_hands_free_approval_listening()
        self.speaker.stop()
        self.approval_banner.clear_request()
        self.hud.clear_approval_prompt()
        self.activity_panel.set_status("running", "Running" if approved else "Denied")
        status_note = (
            "Allowed for this task — executing…"
            if (approved and trust_task and allow_task_trust)
            else ("Approved — executing…" if approved else "Action denied")
        )
        self._set_voice_visual_state("executing" if approved else "interrupted", status_note)
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.exit_approval_wait()
        self.approval_bridge.resolve(approved)

    # --- Voice, Handoff, Pause/Resume/Cancel ---

    def _set_voice_visual_state(self, state: str, subtitle: str = "") -> None:
        self.voice_bar.set_voice_state(state, subtitle)
        if hasattr(self, "hud"):
            self.hud.set_voice_state(state, subtitle)

    def _init_hud(self) -> None:
        self.hud = FloatingVoiceHUD(theme=self._theme_mode)
        self.hud.set_reduced_motion(self._reduced_motion)
        self.hud.talk_toggled.connect(self._on_talk_toggled)
        self.hud.stop_requested.connect(self._on_interrupt)
        self.hud.mute_toggled.connect(self._on_mute_toggled)
        self.hud.open_window_requested.connect(self._bring_to_front)
        self.hud.approval_decided.connect(self._resolve_approval)
        self.hud.approval_task_trusted.connect(lambda: self._resolve_approval(True, trust_task=True))
        self.hud.takeover_requested.connect(self._on_takeover_requested)
        self.hud.resume_requested.connect(self._on_resume_requested)
        self.hud.cancel_requested.connect(self._on_cancel_task_requested)

    def _init_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(_build_tray_icon("listening" if self._wake_enabled else "ready"), self)
        tray.setToolTip("Rivo — Say 'Hey Rivo' to activate")
        menu = QMenu(self)
        status_act = QAction("Rivo · Ready", menu)
        status_act.setEnabled(False)
        menu.addAction(status_act)
        menu.addSeparator()

        show_act = QAction("Open Rivo", menu)
        show_act.triggered.connect(self._bring_to_front)
        menu.addAction(show_act)

        hud_act = QAction("Toggle Floating Voice HUD", menu)
        hud_act.triggered.connect(self._toggle_hud)
        menu.addAction(hud_act)

        wake_act = QAction("Always-On Live Voice", menu)
        wake_act.setCheckable(True)
        wake_act.setChecked(self._always_on_voice)
        wake_act.triggered.connect(self._set_always_on_voice)
        menu.addAction(wake_act)

        bg_act = QAction("Keep Running in Menu Bar", menu)
        bg_act.setCheckable(True)
        bg_act.setChecked(self._run_in_background)
        bg_act.triggered.connect(self._set_background_mode)
        menu.addAction(bg_act)
        menu.addSeparator()

        quit_act = QAction("Quit Rivo", menu)
        quit_act.triggered.connect(self._quit_completely)
        menu.addAction(quit_act)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_icon = tray
        self._tray_status_action = status_act
        self._tray_wake_action = wake_act
        self._tray_bg_action = bg_act

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {QSystemTrayIcon.ActivationReason.DoubleClick, QSystemTrayIcon.ActivationReason.MiddleClick}:
            self._bring_to_front()

    def _init_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+Space"), self).activated.connect(self._on_talk_toggled)
        QShortcut(QKeySequence("Escape"), self).activated.connect(self._on_interrupt)
        QShortcut(QKeySequence("Ctrl+N"), self).activated.connect(self._on_new_conversation)
        QShortcut(QKeySequence("Ctrl+\\"), self).activated.connect(self.sidebar.toggle_collapsed)
        QShortcut(QKeySequence("Ctrl+Shift+A"), self).activated.connect(self._toggle_activity_panel)
        QShortcut(QKeySequence("Ctrl+,"), self).activated.connect(lambda: self._navigate_to(5))

    def _bring_to_front(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        if self._always_on_voice and self._wake_enabled:
            self.wake_daemon.set_mode("open")
            self._sync_wake_indicators()

    def _toggle_hud(self) -> None:
        if self.hud.isVisible():
            self.hud.hide()
        else:
            self.hud.show()
            self.hud.raise_()
            if self._always_on_voice and self._wake_enabled:
                self.wake_daemon.set_mode("open")
                self._sync_wake_indicators()

    def _on_mute_toggled(self) -> None:
        new_enabled = not self.speaker.enabled
        self.speaker.configure(enabled=new_enabled)
        self.voice_bar.set_muted(not new_enabled)
        self.hud.set_muted(not new_enabled)
        self._prefs_store.save({"tts_enabled": new_enabled})

    def _on_stop_speaking(self) -> None:
        self.speaker.stop()
        self._set_voice_visual_state("interrupted", "Stopped speaking")

    def _set_background_mode(self, enabled: bool) -> None:
        self._run_in_background = enabled
        if self._tray_bg_action is not None:
            self._tray_bg_action.setChecked(self._run_in_background)
        self._prefs_store.save({"run_in_background": self._run_in_background})

    def _set_always_on_voice(self, enabled: bool) -> None:
        self._always_on_voice = enabled
        if self._always_on_voice:
            self._wake_enabled = True
        if self._tray_wake_action is not None:
            self._tray_wake_action.setChecked(self._always_on_voice)
        self._prefs_store.save({"always_on_voice": self._always_on_voice, "wake_word_enabled": self._wake_enabled})
        if self._always_on_voice:
            self.wake_daemon.set_mode("open")
            if os.getenv("QT_QPA_PLATFORM") != "offscreen":
                self.wake_daemon.start()
        else:
            if self._wake_enabled:
                self.wake_daemon.set_mode("wake")
            else:
                self.wake_daemon.stop()
        self._sync_wake_indicators()

    def _set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = enabled
        if not self._wake_enabled:
            self._always_on_voice = False
        self._prefs_store.save({"wake_word_enabled": self._wake_enabled, "always_on_voice": self._always_on_voice})
        if self._wake_enabled and os.getenv("QT_QPA_PLATFORM") != "offscreen":
            self.wake_daemon.set_mode("open" if self._always_on_voice else "wake")
            self.wake_daemon.start()
        else:
            self.wake_daemon.stop()
        self._sync_wake_indicators()

    def _sync_wake_indicators(self) -> None:
        is_open = (
            not self._mic_disabled_by_user
            and self._always_on_voice
            and self._wake_enabled
            and self.wake_daemon.mode == "open"
        )
        if is_open:
            mic_txt = "Mic: Always On"
            tray_state = "listening"
        elif self._mic_disabled_by_user:
            mic_txt = "Mic: Off"
            tray_state = "off"
        elif self._wake_enabled:
            mic_txt = 'Wake: "Hey Rivo"'
            tray_state = "listening"
        else:
            mic_txt = "Mic: Off"
            tray_state = "off"

        model_name = str(self._rt.get("model", "qwen3.5:4b"))
        auto_lbl = self._rt["permissions"].autonomy_level.title() if self._rt.get("permissions") else "Balanced"
        self.sidebar.set_footer_status(
            mic_text=mic_txt,
            mic_active=(self._wake_enabled and self._wake_state != "error"),
            model_summary=f"{model_name} · {auto_lbl}",
        )
        if self._tray_icon is not None:
            self._tray_icon.setIcon(_build_tray_icon(tray_state))
        if self._tray_status_action is not None:
            self._tray_status_action.setText(f"Rivo · {mic_txt}")

    def _maybe_resume_wake_daemon(self) -> None:
        if (
            self._wake_enabled
            and not self._mic_disabled_by_user
            and not self._task_audio_blocked
            and (self._worker is None or not self._worker.isRunning())
            and not self.speaker.is_speaking
            and (self._voice_worker is None or not self._voice_worker.isRunning())
            and os.getenv("QT_QPA_PLATFORM") != "offscreen"
        ):
            self.wake_daemon.resume()
            if self._always_on_voice and self.wake_daemon.mode == "open":
                self._set_voice_visual_state("listening", "Always-on mic live — speak anytime")

    def _on_wake_state_changed(self, state: str) -> None:
        self._wake_state = state
        self._sync_wake_indicators()
        if state == "mic_stalled":
            self._set_voice_visual_state("error", "Microphone audio stalled — restarting capture automatically…")
        elif state == "live" and (self._worker is None or not self._worker.isRunning()) and not self.speaker.is_speaking:
            self._set_voice_visual_state("listening", "Always-on mic live — speak anytime")
        elif state == "listening" and (self._worker is None or not self._worker.isRunning()) and not self.speaker.is_speaking:
            self._set_voice_visual_state("listening", 'Wake listening active — say "Hey Rivo"')

    def _on_wake_error(self, message: str) -> None:
        self._wake_state = "error"
        self._sync_wake_indicators()
        self._set_voice_visual_state("error", message)

    def _on_live_level(self, rms: float) -> None:
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        self.voice_bar.set_level(rms)
        self.hud.set_level(rms)

    def _on_live_partial(self, text: str) -> None:
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        if text.strip():
            self._trigger_screen_prefetch()
            self._set_voice_visual_state("transcribing", text)

    def _on_live_utterance(self, transcript: str) -> None:
        if self._voice_input_blocked():
            return
        cleaned = normalize_voice_transcript(transcript)
        if not cleaned:
            return
        self._route_spoken_command(cleaned)

    def _on_wake_word_triggered(self, _phrase: str, command: str, _transcript: str) -> None:
        if self._voice_input_blocked():
            return
        play_sound_cue("start")
        if self._always_on_voice:
            self.wake_daemon.set_mode("open")
            self._sync_wake_indicators()
        self.hud.show()
        self.hud.raise_()
        if command.strip():
            self._route_spoken_command(command.strip())
        else:
            self._set_voice_visual_state("listening", "Listening…")

    def _on_fsm_transition_threadsafe(self, ev: VoiceStateTransition) -> None:
        self.wake_bridge.fsm_state_changed.emit(ev.new_state, ev.reason)

    def _on_fsm_state_changed(self, state: str, reason: str) -> None:
        if state in {"wake_word_detected", "speech_detected"}:
            self._trigger_screen_prefetch()
        if state in {"wake_word_detected", "speech_detected", "finalizing"}:
            self._set_voice_visual_state(state, reason)

    def _on_voice_turn_processed_bg(self, turn: ProcessedVoiceTurn) -> None:
        parts: list[str] = []
        status = "ready"
        if turn.diarization is not None and turn.diarization.speaker_count > 1:
            parts.append(f"{turn.diarization.speaker_count} speakers")
            status = "waiting_approval"
        if turn.verification is not None and turn.verification.status == "verified":
            parts.append("Verified")
        elif turn.verification is not None and turn.verification.status == "rejected":
            parts.append("Other speaker")
            status = "paused"
        elif self.voice_session.is_active():
            parts.append("Session active")
        self.wake_bridge.speaker_badge_changed.emit(" · ".join(parts), status)

    def _on_speaker_badge_changed(self, text: str, status: str) -> None:
        self.voice_bar.set_speaker_context(text, status)

    def _on_barge_in_received(self, transcript: str) -> None:
        """Real-time spoken barge-in during TTS, active execution, or pending approval."""
        if self._mic_disabled_by_user:
            return
        cleaned = normalize_voice_transcript(transcript)
        if not cleaned:
            return
        # Never let casual backchannel fillers ("uh-huh", "yeah", "تمام") interrupt active work
        # unless a confirmation banner is explicitly waiting for a yes/no response.
        if not self._pending_approval and is_backchannel_filler(cleaned):
            return
        self.speaker.stop()
        if self._pending_approval:
            self._route_spoken_command(cleaned, explicit_steer=True)
            return
        intr = classify_interruption(cleaned)
        if intr.kind == "cancel":
            self.voice_fsm.interrupt(f"Barge-in cancel: {cleaned}")
            if self.voice_coordinator is not None:
                self.voice_coordinator.handle_barge_in(f"Barge-in cancel: {cleaned}")
            self._on_cancel_task_requested()
            return
        if intr.kind == "pause":
            self.voice_fsm.interrupt(f"Barge-in pause: {cleaned}")
            handoff: HandoffController | None = self._rt.get("handoff")
            if handoff is not None and handoff.is_acting():
                handoff.human_takeover(f"Voice pause ('{cleaned}')")
            else:
                self._set_voice_visual_state("interrupted", "Paused — listening for your next instruction")
            return
        if intr.kind == "correction" and intr.replacement_command:
            self.voice_fsm.interrupt(f"Correction: {intr.replacement_command}")
            handoff_c: HandoffController | None = self._rt.get("handoff")
            if (
                self._worker is not None
                and self._worker.isRunning()
                and handoff_c is not None
                and (handoff_c.is_acting() or handoff_c.is_paused())
            ):
                handoff_c.inject_redirect(intr.replacement_command)
                if handoff_c.is_paused():
                    handoff_c.resume_agent_control()
                self._append_message_widget("user", f"[Voice Steer] {intr.replacement_command}")
                self._set_voice_visual_state("executing", f"Steering: {intr.replacement_command[:72]}")
                return
            if self._worker is not None and self._worker.isRunning():
                self._on_cancel_task_requested()
            self._route_spoken_command(intr.replacement_command, explicit_steer=True)
            return
        self._route_spoken_command(cleaned, explicit_steer=True)

    def _route_spoken_command(self, cleaned: str, *, explicit_steer: bool = False) -> None:
        if self._mic_disabled_by_user:
            return
        worker_running = self._worker is not None and self._worker.isRunning()
        if not explicit_steer and not self._pending_approval and self._voice_input_blocked():
            return

        # 1. Active approval banner / floating overlay: support approve, allow task, deny, AND live voice revision!
        if self._pending_approval:
            if self.voice_coordinator is not None and self.voice_coordinator.pending_approval() is not None:
                outcome = self.voice_coordinator.finalize_utterance(cleaned, push_to_talk=True)
                if outcome.action in {
                    "approval_approved",
                    "approval_task_approved",
                    "approval_denied",
                    "approval_revised",
                }:
                    return
                self._set_voice_visual_state("approval", "Say approve, send, allow task, deny, or revise.")
                return
            intent = parse_voice_approval_intent(cleaned)
            if intent == "approve_task":
                self._resolve_approval(True, trust_task=True)
                return
            if intent in {"approve", "deny"}:
                self._resolve_approval(intent == "approve")
                return
            self._set_voice_visual_state("approval", "Say approve, send, allow task, deny, or revise.")
            return

        # 2. Ignore casual backchannels during active execution ("uh-huh", "yeah", "تمام")
        if worker_running and not explicit_steer and is_backchannel_filler(cleaned):
            return

        # 3. Instant SkyDive navigation mode switching works even mid-task ("guide mode", "drive mode")
        nav_mode = parse_navigation_mode_voice(cleaned)
        if nav_mode is not None:
            self._apply_navigation_mode(nav_mode, reason="switched by voice command")
            self._set_voice_visual_state("listening" if not worker_running else "executing", f"Mode: {nav_mode.title()}")
            return

        # 4. Structured bilingual interruption & correction classifier (pure cancel / pause / pivot)
        intr = classify_interruption(cleaned)
        if intr.kind == "cancel":
            self.voice_fsm.interrupt(f"Cancel: {cleaned}")
            self._on_cancel_task_requested()
            return
        if intr.kind == "pause":
            self.speaker.stop()
            handoff_p: HandoffController | None = self._rt.get("handoff")
            if handoff_p is not None and handoff_p.is_acting():
                handoff_p.human_takeover(f"Voice hold ('{cleaned}')")
            else:
                self._set_voice_visual_state("interrupted", "Holding — say continue or give a new instruction")
            return
        if intr.kind == "correction" and intr.replacement_command:
            self.speaker.stop()
            self.voice_fsm.interrupt(f"Pivot: {intr.replacement_command}")
            handoff_corr: HandoffController | None = self._rt.get("handoff")
            if worker_running and handoff_corr is not None and (handoff_corr.is_acting() or handoff_corr.is_paused()):
                handoff_corr.inject_redirect(intr.replacement_command)
                if handoff_corr.is_paused():
                    handoff_corr.resume_agent_control()
                self._append_message_widget("user", f"[Voice Steer] {intr.replacement_command}")
                self._set_voice_visual_state("executing", f"Steering: {intr.replacement_command[:72]}")
                return
            if worker_running:
                self._on_cancel_task_requested()
            cleaned = intr.replacement_command

        if not self.voice_fsm.should_accept_final(cleaned):
            return

        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None and (handoff.is_acting() or handoff.is_paused() or worker_running):
            h_cmd = detect_handoff_command(cleaned)
            if h_cmd == "takeover":
                handoff.human_takeover(f"Voice takeover ('{cleaned}')")
                return
            if h_cmd == "resume":
                handoff.resume_agent_control()
                return
            if h_cmd == "cancel":
                self._on_cancel_task_requested()
                return
            handoff.inject_redirect(cleaned)
            if handoff.is_paused():
                handoff.resume_agent_control()
            self._append_message_widget("user", f"[Voice Steer] {cleaned}")
            self._set_voice_visual_state("executing", f"Steering: {cleaned[:72]}")
            return

        self.voice_fsm.transition("understanding", cleaned[:80])
        self.prompt_input.setText(cleaned)
        self._on_send_clicked(voice_origin=True)

    def _on_talk_toggled(self) -> None:
        self._mic_disabled_by_user = False
        self.voice_bar.set_listening_disabled(False)
        if self.speaker.is_speaking:
            self.speaker.stop()
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.stop_gracefully()
            return
        if self._wake_enabled:
            self.wake_daemon.pause()
        self._trigger_screen_prefetch()
        worker_running = self._worker is not None and self._worker.isRunning()
        self.voice_fsm.force_claim_mic("push_to_talk")
        self.voice_fsm.transition("listening", "Push-to-Talk Steer" if worker_running else "Push-to-Talk active")
        play_sound_cue("start")
        self._set_talk_btn_listening(True)
        if self._pending_approval:
            self._set_voice_visual_state("listening", "Listening for approval or revision…")
        elif worker_running:
            self._set_voice_visual_state("listening", "Listening to steer active task…")
        else:
            self._set_voice_visual_state("listening", "Listening…")
        self._voice_worker = VoiceListenerWorker(
            self.recognizer,
            hands_free=self._auto_send_voice,
            wake_daemon=self.wake_daemon,
        )
        self._voice_worker.level_updated.connect(lambda r: (self.voice_bar.set_level(r), self.hud.set_level(r)))
        self._voice_worker.partial_transcript.connect(lambda t: self._set_voice_visual_state("transcribing", t))
        self._voice_worker.final_transcript.connect(self._on_voice_final)
        self._voice_worker.voice_error.connect(self._on_voice_error)
        self._voice_worker.finished.connect(self._on_voice_worker_finished)
        self._voice_worker.start()

    def _on_voice_worker_finished(self) -> None:
        self._maybe_resume_wake_daemon()

    def _on_voice_final(self, transcript: str) -> None:
        self._set_talk_btn_listening(False)
        was_approval_worker = self._approval_voice_worker_active
        self._approval_voice_worker_active = False
        self.voice_fsm.release_mic("approval_listen" if was_approval_worker else "push_to_talk")
        if self._mic_disabled_by_user:
            return
        cleaned = normalize_voice_transcript(transcript)
        if not cleaned:
            if self._pending_approval:
                self._set_voice_visual_state("approval", "Still waiting — say Approve or click the overlay.")
            elif self._worker is not None and self._worker.isRunning():
                self._set_voice_visual_state("executing", "Task still running")
            else:
                self.voice_fsm.transition("idle", "No speech detected")
                self._set_voice_visual_state("idle", "No speech detected. Press Talk to try again.")
            self._maybe_resume_wake_daemon()
            return
        self._route_spoken_command(cleaned, explicit_steer=True)
        self._maybe_resume_wake_daemon()

    def _on_voice_error(self, msg: str) -> None:
        self._set_talk_btn_listening(False)
        self.voice_fsm.release_mic("push_to_talk")
        if self._mic_disabled_by_user:
            self._set_voice_visual_state("idle", "Mic off. Press Talk to listen again.")
            return
        self.voice_fsm.transition("error", msg)
        self._set_voice_visual_state("error", msg)
        self._maybe_resume_wake_daemon()

    def _voice_input_blocked(self) -> bool:
        if self._mic_disabled_by_user:
            return True
        if self._pending_approval:
            return False
        return self._task_audio_blocked or (self._worker is not None and self._worker.isRunning())

    def _on_stop_listening_clicked(self) -> None:
        """Hard-disable voice input until the user explicitly presses Talk."""
        self._mic_disabled_by_user = True
        self._set_talk_btn_listening(False)
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.cancel_immediately()
        if self._wake_enabled:
            self.wake_daemon.pause()
        self.voice_bar.set_listening_disabled(True)
        self.voice_bar.set_level(0.0)
        self.hud.set_level(0.0)
        self.voice_fsm.release_mic("push_to_talk")
        self.voice_fsm.transition("idle", "Microphone disabled by user")
        self._set_voice_visual_state("idle", "Mic off. Press Talk to listen again.")
        self._sync_wake_indicators()

    def _on_speaking_changed(self, speaking: bool) -> None:
        if speaking:
            self.voice_fsm.transition("speaking", "Speaking reply")
            if self._wake_enabled:
                if self._barge_in_enabled and not self._mic_disabled_by_user and os.getenv("QT_QPA_PLATFORM") != "offscreen":
                    self.wake_daemon.enter_barge_in_mode()
                else:
                    self.wake_daemon.pause()
            self._set_voice_visual_state("speaking", "Speaking. Press Stop or Esc to interrupt.")
        else:
            self.voice_session.touch()
            if self._wake_enabled and self._barge_in_enabled and self.wake_daemon.mode == "barge_in":
                self.wake_daemon.exit_barge_in_mode()
            # If waiting for voice approval, immediately arm hands-free approval listening!
            if self._pending_approval and not self._mic_disabled_by_user:
                self._start_hands_free_approval_listening()
                return
            # Wake listening resumes through _maybe_resume_wake_daemon only after
            # the task worker has exited and only when the user has not muted mic.
            if self._mic_disabled_by_user:
                self.voice_fsm.transition("idle", "Microphone disabled by user")
                self._set_voice_visual_state("idle", "Mic off. Press Talk to listen again.")
            elif self.voice_session.is_active():
                self.voice_fsm.transition("listening", "Follow-up session active")
                self._set_voice_visual_state("listening", "Follow-up active. Speak without saying 'Rivo'.")
                self.voice_bar.set_speaker_context("Session active", "ready")
            else:
                self.voice_fsm.transition("idle", "Ready")
                self._set_voice_visual_state("idle", "Ready")
                self.voice_bar.set_speaker_context("")
            self._maybe_resume_wake_daemon()

    def _on_handoff_state_changed(self, state_str: str, reason: str) -> None:
        state: HandoffState = state_str  # type: ignore[assignment]
        handoff: HandoffController | None = self._rt.get("handoff")
        screen_active = handoff.screen_control_active if handoff is not None else False
        self.overlay.set_handoff_state("idle" if (state == "agent_acting" and not screen_active) else state, reason)
        if state == "agent_acting":
            if screen_active and not self._mouse_takeover_timer.isActive():
                self._mouse_takeover_timer.start()
            self.pause_btn.setText("Pause")
            self.tasks_view.set_active_task_state(status="running", step_text=reason)
        elif state == "paused_human":
            self._mouse_takeover_timer.stop()
            play_sound_cue("handoff")
            self.pause_btn.setText("Resume")
            self.activity_panel.set_status("paused", "Paused")
            self.tasks_view.set_active_task_state(status="paused", step_text=reason or "Paused. Click Resume to continue.")
            self._set_voice_visual_state("human_control", reason or "Paused. Click Resume to continue.")
        elif state in {"idle", "cancelled"}:
            self._mouse_takeover_timer.stop()
            self.overlay.set_handoff_state("idle", "")

    def _cycle_navigation_mode(self) -> None:
        """Cycle the Freefall navigation mode (Dry-run / Background / Drive / Guide)."""
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is None:
            return
        current = handoff.navigation_mode or "background"
        try:
            nxt: NavigationMode = self._mode_order[(self._mode_order.index(current) + 1) % len(self._mode_order)]
        except ValueError:
            nxt = "background"
        change = handoff.set_navigation_mode(nxt, reason="switched from the menu bar")
        label = {"dry-run": "Dry-run", "background": "Background", "drive": "Drive", "guide": "Guide"}[nxt]
        self.mode_btn.setText(label)
        if change is not None:
            self.overlay.set_navigation_mode(nxt)
            play_sound_cue("click")

    def _poll_human_mouse_takeover(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is None or not handoff.is_acting():
            self._mouse_takeover_timer.stop()
            return
        pos = QCursor.pos()
        handoff.check_human_mouse_takeover(float(pos.x()), float(pos.y()))

    def _on_takeover_requested(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.human_takeover("Paused by user — you have control")

    def _on_resume_requested(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            play_sound_cue("start")
            handoff.resume_agent_control()

    def _on_pause_resume_toggled(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is None:
            return
        if handoff.is_paused():
            self._on_resume_requested()
        elif handoff.is_acting():
            self._on_takeover_requested()

    def _on_cancel_task_requested(self) -> None:
        self.speaker.stop()
        agent = self._rt.get("agent")
        if agent is not None and hasattr(agent, "cancel_current_task"):
            agent.cancel_current_task("Cancelled by user")
        if self._pending_approval:
            self._resolve_approval(False)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.activity_panel.set_status("cancelled", "Cancelled")
        self.tasks_view.set_active_task_state(status="cancelled", step_text="Cancelled (checkpoint saved)")
        self._set_voice_visual_state("interrupted", "Task cancelled")
        self.status_label.setText("Ready")
        self.tasks_view.refresh()

    def _on_interrupt(self) -> None:
        now = time.monotonic()
        is_double_esc = (now - self._last_esc_ts) <= 1.0
        self._last_esc_ts = now

        self.speaker.stop()
        handoff: HandoffController | None = self._rt.get("handoff")
        worker_running = self._worker is not None and self._worker.isRunning()

        # SkyDive Hardware Kill Switch: double-press Esc within 1.0 s immediately hard-stops
        # any running task, voice listener, or pending approval and strips screen control.
        if is_double_esc and (
            worker_running
            or self._pending_approval
            or (handoff is not None and (handoff.is_acting() or handoff.is_paused()))
            or (self._voice_worker is not None and self._voice_worker.isRunning())
        ):
            if self._voice_worker is not None and self._voice_worker.isRunning():
                self._voice_worker.cancel_immediately()
                self._set_talk_btn_listening(False)
            self._on_cancel_task_requested()
            self.overlay.set_handoff_state("idle", "")
            self._set_voice_visual_state("interrupted", "Emergency stop (double Esc) — you have full control")
            self._maybe_resume_wake_daemon()
            return

        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.cancel_immediately()
            self._set_talk_btn_listening(False)
            self._set_voice_visual_state("interrupted", "Listening cancelled")
            self._maybe_resume_wake_daemon()
            return
        if handoff is not None:
            if handoff.is_acting():
                handoff.human_takeover("Paused via Esc — press Esc again within 1s to hard-stop")
                return
            if handoff.is_paused():
                self._on_cancel_task_requested()

    # --- Settings & Permissions Handlers ---

    def _on_quick_model_changed(self, model_name: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        cleaned = model_name.strip()
        if not cleaned or cleaned == self._rt.get("model"):
            return
        self._init_runtime(model=cleaned, base_url=self._rt.get("base_url"), workspace=self._rt.get("workspace"))
        self.settings_view.model_combo.setCurrentText(cleaned)
        self.status_label.setText("Ready")
        self._sync_wake_indicators()
        self._warm_up_model_async()

    def _on_approval_mode_changed(self, label: str) -> None:
        mapping: dict[str, ApprovalMode] = {
            "Balanced": "balanced", "balanced": "balanced",
            "Autonomous": "autonomous", "autonomous": "autonomous",
            "Assisted": "assisted", "assisted": "assisted",
        }
        self._approval_mode = mapping.get(label, "balanced")
        self._rt["permissions"].set_mode(self._approval_mode)
        self._prefs_store.save({"autonomy_mode": self._approval_mode})
        self._sync_wake_indicators()

    def _on_apply_settings_dict(self, cfg: dict[str, Any]) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.warning(self, "Task Running", "Wait for the current task to finish or stop it first.")
            return

        new_model = str(cfg.get("model") or "qwen3.5:4b")
        new_url = str(cfg.get("base_url") or "http://localhost:11434")
        new_ws = Path(str(cfg.get("workspace") or "workspace"))
        self._approval_mode = str(cfg.get("autonomy_mode") or "balanced")  # type: ignore[assignment]
        self._init_runtime(model=new_model, base_url=new_url, workspace=new_ws)

        mr = self._rt.get("model_router")
        if mr is not None:
            mr.mode = "auto" if cfg.get("model_routing") == "auto" else "pinned"
        if self._rt.get("agent") is not None:
            self._rt["agent"].max_steps = int(cfg.get("max_steps", 14))

        self._apply_theme(str(cfg.get("appearance", "dark")))
        self._apply_reduced_motion(bool(cfg.get("reduced_motion", False)))
        self._notifications_enabled = bool(cfg.get("notifications_enabled", True))
        self._run_in_background = bool(cfg.get("run_in_background", True))
        self._voice_interaction_mode = str(cfg.get("voice_interaction_mode", "wake_session"))  # type: ignore[assignment]
        self._language_mode = str(cfg.get("language_mode", "bilingual"))  # type: ignore[assignment]
        self._wake_sensitivity = str(cfg.get("wake_sensitivity", "balanced"))  # type: ignore[assignment]
        self._wake_word = str(cfg.get("wake_word", "Rivo"))
        self._barge_in_enabled = bool(cfg.get("barge_in_enabled", True))
        self._always_on_voice = self._voice_interaction_mode == "always_on_addressed"
        self._background_wake_only = bool(cfg.get("background_wake_only", True))
        self._require_wake_prefix = bool(cfg.get("require_wake_prefix", False))
        self._auto_send_voice = bool(cfg.get("hands_free", True))
        new_wake = bool(cfg.get("wake_word_enabled", True)) and self._voice_interaction_mode != "push_to_talk"

        new_locale = str(cfg.get("locale") or "en-US")
        new_silence = float(cfg.get("silence_endpoint_s", 2.0))
        new_max_secs = float(cfg.get("max_command_seconds", 180))
        new_vad_db = float(cfg.get("vad_min_db", -42.0))
        new_mic_uid = str(cfg.get("mic_uid", ""))
        audio_restart_needed = (
            new_locale != self.recognizer.locale
            or abs(new_silence - self.recognizer.silence_seconds) > 0.05
            or abs(new_max_secs - self.recognizer.max_seconds) > 1.0
            or abs(new_vad_db - self.recognizer.vad_min_db) > 0.5
            or new_mic_uid != self.recognizer.mic_uid
        )
        self.recognizer.locale = new_locale
        self.recognizer.silence_seconds = new_silence
        self.recognizer.max_seconds = new_max_secs
        self.recognizer.vad_min_db = new_vad_db
        self.recognizer.mic_uid = new_mic_uid

        self.wake_daemon.require_prefix = self._require_wake_prefix
        self.wake_daemon.configure_intelligence(
            interaction_mode=self._voice_interaction_mode,
            language_mode=self._language_mode,
            wake_sensitivity=self._wake_sensitivity,
            custom_wake_word=self._wake_word,
            session_ttl_s=float(cfg.get("session_ttl_s", 20)),
            chunk_seconds=float(cfg.get("chunk_seconds", 25)),
            barge_in_enabled=self._barge_in_enabled,
        )
        self.speaker_verifier.configure(
            enabled=bool(cfg.get("speaker_verification_enabled", False)),
            threshold=float(cfg.get("speaker_verification_threshold", 0.72)),
        )
        self.speaker.configure(
            enabled=bool(cfg.get("tts_enabled", True)),
            voice=str(cfg.get("voice") or "Samantha"),
            arabic_voice=str(cfg.get("arabic_voice") or "Majed"),
            rate_wpm=int(cfg.get("rate_wpm", 195)),
        )
        vc = self._rt.get("voice_coordinator")
        if vc is not None:
            from app.voice.personality import VoicePersonality

            vc.update_personality(
                VoicePersonality.from_dict(
                    {
                        "tone": cfg.get("voice_tone", "calm"),
                        "verbosity": cfg.get("voice_verbosity", "balanced"),
                        "progress_style": cfg.get("voice_progress_style", "milestones"),
                        "speaking_rate_wpm": int(cfg.get("rate_wpm", 195)),
                        "language_mode": self._language_mode if self._language_mode in {"bilingual", "en", "ar"} else "bilingual",
                        "english_voice": str(cfg.get("voice") or "Samantha"),
                        "arabic_voice": str(cfg.get("arabic_voice") or "Majed"),
                        "speak_replies": bool(cfg.get("speak_replies", False)),
                    }
                )
            )
        self.voice_bar.set_muted(not self.speaker.enabled)
        self.hud.set_muted(not self.speaker.enabled)

        want_login = bool(cfg.get("launch_at_login", False))
        if want_login != is_launch_at_login_enabled():
            try:
                set_launch_at_login(want_login)
            except Exception as exc:
                QMessageBox.warning(self, "Launch at Login", str(exc))

        self._prefs_store.save(cfg)
        self.wake_daemon.set_mode("open" if self._always_on_voice else "wake")
        if new_wake != self._wake_enabled:
            self._set_wake_enabled(new_wake)
        elif new_wake and audio_restart_needed and os.getenv("QT_QPA_PLATFORM") != "offscreen":
            self.wake_daemon.restart()

        self.quick_model_combo.blockSignals(True)
        self.quick_model_combo.setCurrentText(new_model)
        self.quick_model_combo.blockSignals(False)
        self.status_label.setText("Ready")
        self._sync_wake_indicators()
        self._warm_up_model_async()
        QMessageBox.information(self, "Settings Saved", "Configuration updated and applied.")

    def _refresh_screen_permission_badge(self) -> None:
        perception = self._rt.get("perception")
        if perception is None:
            return
        try:
            st = perception.check_permissions(prompt=False)
            ax = bool(st.get("accessibility"))
            sr = bool(st.get("screen_recording"))
        except Exception:
            ax, sr = False, False
        self._screen_perms_ready = ax and sr
        dark = self._theme_mode != "light"
        if ax and sr:
            # Hide permission pill when macOS permissions are granted so header stays uncluttered
            self.perms_btn.setVisible(False)
        else:
            missing = ([] if ax else ["Accessibility"]) + ([] if sr else ["Screen"])
            self.perms_btn.setText("Permissions")
            self.perms_btn.setToolTip(f"Missing macOS permissions: {', '.join(missing)} (click to grant)")
            fg = "#FCD34D" if dark else "#B45309"
            self.perms_btn.setStyleSheet(
                f"background-color: rgba(245,158,11,0.12); color: {fg}; "
                "border: 1px solid rgba(245,158,11,0.34); border-radius: 7px; padding: 0 10px; "
                "font-size: 12px; font-weight: 600;"
            )
            self.perms_btn.setVisible(True)

    def _on_grant_screen_permissions(self) -> None:
        perception = self._rt.get("perception")
        if perception is None:
            return
        st = perception.check_permissions(prompt=True)
        self._refresh_screen_permission_badge()
        ax = bool(st.get("accessibility"))
        sr = bool(st.get("screen_recording"))
        if ax and sr:
            QMessageBox.information(
                self,
                "Screen Control Ready",
                "Both macOS Accessibility and Screen Recording permissions are granted for Rivo.",
            )
            return

        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Icon.Information)
        msg.setWindowTitle("Enable Screen Control in macOS Settings")
        msg.setText(
            f"• Accessibility: {'Granted' if ax else 'NOT GRANTED'}\n"
            f"• Screen Recording: {'Granted' if sr else 'NOT GRANTED'}"
        )
        msg.setInformativeText(
            "If Rivo is ALREADY checked ON in System Settings but still shows missing, "
            "click 'Reset Stale Cache & Open Settings' to clear stale macOS signature entries "
            "(Microphone & Speech remain intact), then enable Rivo once."
        )
        reset_btn = msg.addButton("Reset Stale Cache && Open Settings", QMessageBox.ButtonRole.ActionRole)
        open_btn = msg.addButton("Open Settings", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked is reset_btn:
            if not ax:
                subprocess.run(["tccutil", "reset", "Accessibility", "com.khalid.rivo"], capture_output=True, check=False, timeout=5)
            if not sr:
                subprocess.run(["tccutil", "reset", "ScreenCapture", "com.khalid.rivo"], capture_output=True, check=False, timeout=5)
            perception.check_permissions(prompt=True)
        if clicked in (reset_btn, open_btn):
            if not ax:
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not sr:
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _quit_completely(self) -> None:
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def changeEvent(self, event: Any) -> None:
        super().changeEvent(event)
        if (
            event is not None
            and event.type() == QEvent.Type.ActivationChange
            and self.isActiveWindow()
            and not self._screen_perms_ready
        ):
            self._refresh_screen_permission_badge()

    def closeEvent(self, event: Any) -> None:
        if (
            self._run_in_background
            and not self._force_quit
            and self._tray_icon is not None
            and self._tray_icon.isVisible()
            and os.getenv("QT_QPA_PLATFORM") != "offscreen"
        ):
            event.ignore()
            self.hide()
            self.hud.hide()
            if self._background_wake_only and self._wake_enabled:
                self.wake_daemon.set_mode("wake")
                self._sync_wake_indicators()
            if not self._bg_notice_shown and self._notifications_enabled:
                self._bg_notice_shown = True
                self._tray_icon.showMessage(
                    "Rivo is running in the menu bar",
                    'Say "Hey Rivo" anytime to wake it, or click the Rivo menu bar icon.',
                    QSystemTrayIcon.MessageIcon.Information,
                    3500,
                )
            return

        self._mouse_takeover_timer.stop()
        self.overlay.close()
        self.wake_daemon.stop()
        if self._tray_icon is not None:
            self._tray_icon.hide()
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.cancel("Window closed")
        self.speaker.close()
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.cancel_immediately()
            self._voice_worker.wait(1000)
        self.hud.close()
        self._close_runtime()
        super().closeEvent(event)


OperatorMainWindow = RivoMainWindow


def launch_desktop_ui(*, hud_only: bool = False, background: bool = False) -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(load_app_icon())
    app.setStyleSheet(RIVO_STYLESHEET)
    window = RivoMainWindow(show_hud=(not background), start_in_background=background)
    quit_filter = AppQuitFilter(window)
    app.installEventFilter(quit_filter)
    if not hud_only and not background:
        window.show()
    sys.exit(app.exec())
