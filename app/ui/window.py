import html
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.computer.handoff import HandoffController, HandoffState
from app.main import build_runtime
from app.personal_voice.trainer import (
    build_personalized_ollama_model,
    export_sft_dataset,
)
from app.security.permissions import ApprovalMode, PermissionChecker
from app.ui.markdown_render import markdown_to_html
from app.ui.screen_overlay import ScreenOverlayHUD
from app.ui.theme import (
    APP_ICON_SVG,
    MARK_SVG,
    RIVO_STYLESHEET,
    RivoTokens,
    build_tray_status_icon,
    load_app_icon,
    render_svg_pixmap,
)
from app.ui.voice_hud import FloatingVoiceHUD
from app.voice.background import (
    VoicePreferencesStore,
    is_launch_at_login_enabled,
    set_launch_at_login,
)
from app.voice.commands import (
    detect_handoff_command,
    is_stop_command,
    parse_voice_approval,
    play_sound_cue,
)
from app.voice.fast_path import normalize_voice_transcript, try_instant_command
from app.voice.stt import MacOSSpeechRecognizer, VoiceEvent
from app.voice.tts import VoiceSpeaker, list_available_voices
from app.voice.wake import WakeWordDaemon

DARK_STYLESHEET = RIVO_STYLESHEET


def _format_monitor_result(outcome: dict[str, Any]) -> str:
    """Render a tool outcome cleanly for the Execution Monitor (no giant single-line JSON)."""
    result = outcome.get("result") if outcome.get("ok") else outcome.get("error")
    if isinstance(result, dict):
        if isinstance(result.get("networks"), list):
            preview = {
                "count": result.get("count", len(result["networks"])),
                "ssids_redacted_by_macos": result.get("ssids_redacted_by_macos"),
                "sample": result["networks"][:4],
            }
            pretty = json.dumps(preview, indent=2, ensure_ascii=False)
            if len(result["networks"]) > 4:
                pretty += f"\n... ({len(result['networks']) - 4} more networks)"
            return pretty
        pretty = json.dumps(result, indent=2, ensure_ascii=False)
    elif isinstance(result, list):
        pretty = json.dumps(result[:12], indent=2, ensure_ascii=False)
        if len(result) > 12:
            pretty += f"\n... ({len(result) - 12} more items)"
    else:
        pretty = str(result)

    if len(pretty) > 1400:
        pretty = pretty[:1400] + "\n... [truncated]"
    return pretty


class ApprovalBridge(QObject):
    """Thread-safe bridge from worker thread PermissionChecker to Qt main thread."""

    approval_requested = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self._event = threading.Event()
        self._decision = False

    def request_from_worker(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        self._event.clear()
        self._decision = False
        args_json = json.dumps(arguments, indent=2, ensure_ascii=False)
        self.approval_requested.emit(tool_name, args_json)
        self._event.wait()
        return self._decision

    def resolve(self, approved: bool) -> None:
        self._decision = approved
        self._event.set()


class AgentWorker(QThread):
    """Runs Orchestrator.run(goal) off the UI thread and streams structured events."""

    event_emitted = Signal(dict)
    finished_answer = Signal(str)
    failed = Signal(str)

    def __init__(self, agent: Any, goal: str) -> None:
        super().__init__()
        self.agent = agent
        self.goal = goal

    def run(self) -> None:
        try:
            answer = self.agent.run(self.goal)
            self.finished_answer.emit(answer)
        except Exception as exc:
            self.failed.emit(str(exc))


class VoiceListenerWorker(QThread):
    """Streams live RMS audio levels and partial/final transcripts off the UI thread."""

    ready = Signal(str, bool)
    level_updated = Signal(float)
    partial_transcript = Signal(str)
    final_transcript = Signal(str)
    voice_error = Signal(str)

    def __init__(
        self,
        recognizer: MacOSSpeechRecognizer,
        *,
        hands_free: bool = True,
    ) -> None:
        super().__init__()
        self.recognizer = recognizer
        self.hands_free = hands_free

    def run(self) -> None:
        error_seen = False

        def _on_event(ev: VoiceEvent) -> None:
            nonlocal error_seen
            if ev.type == "ready":
                on_device = bool((ev.raw or {}).get("on_device", False))
                locale = str((ev.raw or {}).get("locale", self.recognizer.locale))
                self.ready.emit(locale, on_device)
            elif ev.type == "level":
                self.level_updated.emit(ev.rms)
            elif ev.type == "partial":
                self.partial_transcript.emit(ev.text)
            elif ev.type == "error":
                error_seen = True
                self.voice_error.emit(ev.message or "Speech recognition error.")

        try:
            text = self.recognizer.listen(on_event=_on_event, hands_free=self.hands_free)
            if not error_seen:
                self.final_transcript.emit(text)
        except Exception as exc:
            self.voice_error.emit(str(exc))

    def stop_gracefully(self) -> None:
        self.recognizer.stop()

    def cancel_immediately(self) -> None:
        self.recognizer.cancel()


class SpeakerSignalBridge(QObject):
    speaking_changed = Signal(bool)


class HandoffSignalBridge(QObject):
    state_changed = Signal(str, str)


class WakeSignalBridge(QObject):
    wake_detected = Signal(str, str, str)
    utterance_detected = Signal(str)
    partial_received = Signal(str)
    level_received = Signal(float)
    state_changed = Signal(str)
    wake_error = Signal(str)


_build_tray_icon = build_tray_status_icon


class RivoMainWindow(QMainWindow):
    """Rivo v2.1 PySide6 Smart Visual System, Background Wake & Local AI Control Center."""

    _NAV_ITEMS: tuple[tuple[str, str], ...] = (
        ("Command Center", "Live workspace, voice control & screen handoff"),
        ("Approvals", "Explicit permission gates & high-impact UI confirmations"),
        ("Task History", "SQLite audit trail, tool timings & token telemetry"),
        ("Personal Memory", "Structured local facts, projects & contextual retrieval"),
        ("Personal Voice", "Local style corpus, SFT exporter & rivo-personal model"),
        ("Settings & Voice", "Ollama models, 'Hey Rivo' wake, background & macOS permissions"),
    )

    def __init__(self, *, show_hud: bool = False, start_in_background: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("Rivo — Local macOS AI Computer-Use Agent")
        self.setWindowIcon(load_app_icon())
        self.resize(1240, 800)
        self.setMinimumSize(980, 660)

        self.approval_bridge = ApprovalBridge()
        self.approval_bridge.approval_requested.connect(self._on_approval_requested)

        self.speaker_bridge = SpeakerSignalBridge()
        self.speaker_bridge.speaking_changed.connect(self._on_speaking_changed)

        self.handoff_bridge = HandoffSignalBridge()
        self.handoff_bridge.state_changed.connect(self._on_handoff_state_changed)

        self.wake_bridge = WakeSignalBridge()
        self.wake_bridge.wake_detected.connect(self._on_wake_word_triggered)
        self.wake_bridge.utterance_detected.connect(self._on_live_utterance)
        self.wake_bridge.partial_received.connect(self._on_live_partial)
        self.wake_bridge.level_received.connect(self._on_live_level)
        self.wake_bridge.state_changed.connect(self._on_wake_state_changed)
        self.wake_bridge.wake_error.connect(self._on_wake_error)

        self.overlay = ScreenOverlayHUD()
        self._mouse_takeover_timer = QTimer(self)
        self._mouse_takeover_timer.setInterval(150)
        self._mouse_takeover_timer.timeout.connect(self._poll_human_mouse_takeover)

        self._worker: AgentWorker | None = None
        self._voice_worker: VoiceListenerWorker | None = None
        self._rt: dict[str, Any] = {}
        self._approval_mode: ApprovalMode = "standard"
        self._pending_approval = False
        self._pending_tool_name = ""
        self._force_quit = False
        self._bg_notice_shown = False
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_status_action: QAction | None = None
        self._tray_wake_action: QAction | None = None
        self._tray_bg_action: QAction | None = None

        self._init_runtime()
        self._prefs_store = VoicePreferencesStore(self._rt["vault"].voice_settings_path)
        prefs = self._prefs_store.load()

        self._run_in_background: bool = bool(prefs.get("run_in_background", True))
        self._always_on_voice: bool = bool(prefs.get("always_on_voice", True))
        self._background_wake_only: bool = bool(prefs.get("background_wake_only", True))
        self._wake_enabled: bool = bool(prefs.get("wake_word_enabled", True)) or self._always_on_voice
        self._require_wake_prefix: bool = bool(prefs.get("require_wake_prefix", False))
        self._auto_send_voice: bool = bool(prefs.get("hands_free", True))
        self._wake_state: str = "stopped"

        self.speaker = VoiceSpeaker(
            enabled=bool(prefs.get("tts_enabled", True)),
            voice=str(prefs.get("voice", "Samantha")),
            rate_wpm=int(prefs.get("rate_wpm", 195)),
            on_state_change=self.speaker_bridge.speaking_changed.emit,
        )
        self.recognizer = MacOSSpeechRecognizer(
            locale=str(prefs.get("locale", "en-US")),
            silence_seconds=1.1,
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
            on_partial=self.wake_bridge.partial_received.emit,
            on_level=self.wake_bridge.level_received.emit,
            on_state=self.wake_bridge.state_changed.emit,
            on_error=self.wake_bridge.wake_error.emit,
            echo_checker=self.speaker.is_own_echo,
            require_prefix=self._require_wake_prefix,
            initial_mode=start_mode,
        )

        self._build_ui()
        self._init_hud()
        self._init_tray()
        self._init_shortcuts()
        self._refresh_history()
        self._refresh_memory_table()
        self._refresh_personal_voice_view()
        self._refresh_settings_info()
        self._warm_up_model_async()

        # Start always-on background 'Hey Rivo' wake listener when enabled (skip in offscreen tests)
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

    def _warm_up_model_async(self) -> None:
        client = self._rt.get("client")
        if client is not None:
            threading.Thread(
                target=client.warm_up,
                name="ollama-warmup",
                daemon=True,
            ).start()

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

    def _close_runtime(self) -> None:
        for key in ("browser", "fs_index", "personal_voice", "store", "memory", "kb"):
            obj = self._rt.get(key)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass

    def _handle_agent_event_from_worker(self, event: dict[str, Any]) -> None:
        if self._worker is not None:
            self._worker.event_emitted.emit(event)

    def _init_hud(self) -> None:
        self.hud = FloatingVoiceHUD()
        self.hud.talk_toggled.connect(self._on_talk_toggled)
        self.hud.stop_requested.connect(self._on_interrupt)
        self.hud.mute_toggled.connect(self._on_mute_toggled)
        self.hud.open_window_requested.connect(self._bring_to_front)
        self.hud.approval_decided.connect(self._resolve_approval)
        self.hud.takeover_requested.connect(self._on_takeover_requested)
        self.hud.resume_requested.connect(self._on_resume_requested)
        self.hud.cancel_requested.connect(self._on_cancel_task_requested)

    def _init_tray(self) -> None:
        """Create the persistent macOS menu-bar icon so Rivo can run silently in the background."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(_build_tray_icon("listening" if self._wake_enabled else "ready"), self)
        tray.setToolTip("Rivo — Say 'Hey Rivo' to activate")

        menu = QMenu(self)
        status_act = QAction("Rivo • Background Wake: Starting…", menu)
        status_act.setEnabled(False)
        menu.addAction(status_act)
        menu.addSeparator()

        show_act = QAction("Open Control Center", menu)
        show_act.triggered.connect(self._bring_to_front)
        menu.addAction(show_act)

        hud_act = QAction("Show / Hide Floating Voice HUD", menu)
        hud_act.triggered.connect(self._toggle_hud)
        menu.addAction(hud_act)

        talk_act = QAction("Talk Now (Listen)", menu)
        talk_act.triggered.connect(self._activate_hud_and_talk)
        menu.addAction(talk_act)
        menu.addSeparator()

        wake_act = QAction("Always-On Live Voice (No Talk Button)", menu)
        wake_act.setCheckable(True)
        wake_act.setChecked(self._always_on_voice)
        wake_act.triggered.connect(self._set_always_on_voice)
        menu.addAction(wake_act)

        bg_act = QAction("Keep Running in Background When Closed", menu)
        bg_act.setCheckable(True)
        bg_act.setChecked(self._run_in_background)
        bg_act.triggered.connect(self._set_background_mode)
        menu.addAction(bg_act)
        menu.addSeparator()

        quit_act = QAction("Quit Rivo Completely", menu)
        quit_act.triggered.connect(self._quit_completely)
        menu.addAction(quit_act)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()

        self._tray_icon = tray
        self._tray_status_action = status_act
        self._tray_wake_action = wake_act
        self._tray_bg_action = bg_act
        self._sync_wake_indicators()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.MiddleClick,
        }:
            self._bring_to_front()

    def _activate_hud_and_talk(self) -> None:
        self.hud.show()
        self.hud.raise_()
        if self._voice_worker is None or not self._voice_worker.isRunning():
            self._on_talk_toggled()

    def _quit_completely(self) -> None:
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _init_shortcuts(self) -> None:
        talk_shortcut = QShortcut(QKeySequence("Ctrl+Space"), self)
        talk_shortcut.activated.connect(self._on_talk_toggled)

        esc_shortcut = QShortcut(QKeySequence("Escape"), self)
        esc_shortcut.activated.connect(self._on_interrupt)

    def _bring_to_front(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        if self._always_on_voice and self._wake_enabled:
            self.wake_daemon.set_mode("open")
            self._sync_wake_indicators()

    def _build_ui(self) -> None:
        central = QWidget()
        shell_layout = QHBoxLayout(central)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # --- Left Navigation Rail (Obsidian Sidebar) ---
        sidebar = QFrame()
        sidebar.setObjectName("sidebarRail")
        sidebar.setFixedWidth(232)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(14, 16, 14, 14)
        side_layout.setSpacing(10)

        # Brand Identity Lockup
        brand_frame = QFrame()
        brand_frame.setObjectName("brandHeaderCard")
        brand_row = QHBoxLayout(brand_frame)
        brand_row.setContentsMargins(4, 2, 4, 14)
        brand_row.setSpacing(10)

        logo_lbl = QLabel()
        logo_lbl.setFixedSize(36, 36)
        logo_lbl.setPixmap(render_svg_pixmap(APP_ICON_SVG, 36))
        brand_row.addWidget(logo_lbl)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        wordmark_row = QHBoxLayout()
        wordmark_row.setSpacing(6)
        wm = QLabel("RIVO")
        wm.setStyleSheet(
            f"font-size: 16px; font-weight: 800; letter-spacing: 3px; color: {RivoTokens.TEXT_PRIMARY};"
        )
        ver_pill = QLabel("v2.1")
        ver_pill.setStyleSheet(
            f"background-color: rgba(16, 185, 129, 0.14); color: {RivoTokens.SIGNAL_MINT_BRIGHT}; "
            "border: 1px solid rgba(16, 185, 129, 0.35); border-radius: 8px; "
            f"padding: 1px 6px; font-size: 10px; font-weight: 700; font-family: {RivoTokens.FONT_MONO};"
        )
        wordmark_row.addWidget(wm)
        wordmark_row.addWidget(ver_pill)
        wordmark_row.addStretch()
        brand_sub = QLabel("Local Computer-Use Agent")
        brand_sub.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED};")
        brand_text.addLayout(wordmark_row)
        brand_text.addWidget(brand_sub)
        brand_row.addLayout(brand_text)
        side_layout.addWidget(brand_frame)

        # Navigation Buttons
        self._nav_buttons: list[QPushButton] = []
        for idx, (label, tip) in enumerate(self._NAV_ITEMS):
            btn = QPushButton(label.replace("&", "&&"))
            btn.setProperty("navItem", True)
            btn.setProperty("active", idx == 0)
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, i=idx: self._navigate_to(i))
            side_layout.addWidget(btn)
            self._nav_buttons.append(btn)

        side_layout.addStretch()

        # Compact System & Autonomy Control Card (Bottom of Sidebar)
        footer_card = QFrame()
        footer_card.setObjectName("sidebarFooterCard")
        fc_layout = QVBoxLayout(footer_card)
        fc_layout.setContentsMargins(10, 10, 10, 10)
        fc_layout.setSpacing(7)

        lbl_model = QLabel("ACTIVE MODEL")
        lbl_model.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.quick_model_combo = QComboBox()
        self.quick_model_combo.addItems(["rivo-personal", "qwen3.5:4b", "qwen3.5:2b", "qwen3.5:9b"])
        self.quick_model_combo.setCurrentText(self._rt["model"])
        self.quick_model_combo.setToolTip("Switch local Ollama model (rivo-personal is tuned to your style)")
        self.quick_model_combo.currentTextChanged.connect(self._on_quick_model_changed)

        lbl_auto = QLabel("AUTONOMY POLICY")
        lbl_auto.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.approval_mode_combo = QComboBox()
        self.approval_mode_combo.addItems(["Balanced", "Autonomous", "Assisted"])
        self.approval_mode_combo.setToolTip(
            "Balanced: routine actions run automatically; sensitive ask once.\n"
            "Autonomous: runs permitted multi-step tasks (Delete/Send/Cmd+Q still ask; shell stays blocked).\n"
            "Assisted: asks approval for mutating/interactive actions."
        )
        self.approval_mode_combo.currentTextChanged.connect(self._on_approval_mode_changed)

        self.perms_btn = QPushButton("Screen Access")
        self.perms_btn.setObjectName("secondaryBtn")
        self.perms_btn.setToolTip(
            "Check or grant macOS Accessibility & Screen Recording permissions so Rivo can click and read your real screen."
        )
        self.perms_btn.clicked.connect(self._on_grant_screen_permissions)

        self.wake_btn = QPushButton("Mic: Always On" if self._always_on_voice else ('Wake: "Hey Rivo"' if self._wake_enabled else "Mic: Off"))
        self.wake_btn.setObjectName("secondaryBtn")
        self.wake_btn.setToolTip(
            "Toggle continuous Always-On Voice Control (just speak naturally without pressing Talk)."
        )
        self.wake_btn.clicked.connect(lambda: self._set_always_on_voice(not self._always_on_voice))

        fc_layout.addWidget(lbl_model)
        fc_layout.addWidget(self.quick_model_combo)
        fc_layout.addWidget(lbl_auto)
        fc_layout.addWidget(self.approval_mode_combo)
        fc_layout.addWidget(self.perms_btn)
        fc_layout.addWidget(self.wake_btn)
        side_layout.addWidget(footer_card)
        shell_layout.addWidget(sidebar)

        # --- Right Main Content Column ---
        main_col = QWidget()
        main_layout = QVBoxLayout(main_col)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Top Context Header Bar
        top_bar = QFrame()
        top_bar.setObjectName("topHeaderBar")
        top_row = QHBoxLayout(top_bar)
        top_row.setContentsMargins(20, 12, 20, 12)
        top_row.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.page_title_label = QLabel("Command Center")
        self.page_title_label.setStyleSheet(
            f"font-size: 16px; font-weight: 700; color: {RivoTokens.TEXT_PRIMARY};"
        )
        self.status_label = QLabel(f"Ready • Model: {self._rt['model']}")
        self.status_label.setStyleSheet(f"font-size: 12px; color: {RivoTokens.FLOW_CYAN}; font-weight: 500;")
        title_col.addWidget(self.page_title_label)
        title_col.addWidget(self.status_label)

        self.inspector_toggle_btn = QPushButton("Inspector: On")
        self.inspector_toggle_btn.setObjectName("secondaryBtn")
        self.inspector_toggle_btn.setToolTip("Show or hide the live Execution Inspector panel")
        self.inspector_toggle_btn.clicked.connect(self._toggle_inspector)

        self.mute_btn = QPushButton("Voice: On" if self.speaker.enabled else "Voice: Muted")
        self.mute_btn.setObjectName("secondaryBtn")
        self.mute_btn.clicked.connect(self._on_mute_toggled)

        self.hud_btn = QPushButton("Floating HUD")
        self.hud_btn.setObjectName("secondaryBtn")
        self.hud_btn.clicked.connect(self._toggle_hud)

        self.clear_btn = QPushButton("New Chat")
        self.clear_btn.setObjectName("secondaryBtn")
        self.clear_btn.clicked.connect(self._on_clear_clicked)

        self.resume_cp_btn = QPushButton("Resume Interrupted")
        self.resume_cp_btn.setObjectName("secondaryBtn")
        self.resume_cp_btn.setToolTip("Resume the last interrupted or cancelled task from its saved SQLite checkpoint.")
        self.resume_cp_btn.clicked.connect(self._on_resume_checkpoint_clicked)
        self.resume_cp_btn.setVisible(False)

        top_row.addLayout(title_col)
        top_row.addStretch()
        top_row.addWidget(self.resume_cp_btn)
        top_row.addWidget(self.inspector_toggle_btn)
        top_row.addWidget(self.mute_btn)
        top_row.addWidget(self.hud_btn)
        top_row.addWidget(self.clear_btn)
        main_layout.addWidget(top_bar)

        # Stacked Page Area
        page_wrap = QWidget()
        page_wrap_layout = QVBoxLayout(page_wrap)
        page_wrap_layout.setContentsMargins(18, 14, 18, 16)
        page_wrap_layout.setSpacing(0)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_workspace_tab())
        self.pages.addWidget(self._build_approval_tab())
        self.pages.addWidget(self._build_history_tab())
        self.pages.addWidget(self._build_memory_tab())
        self.pages.addWidget(self._build_personal_voice_tab())
        self.pages.addWidget(self._build_settings_tab())
        page_wrap_layout.addWidget(self.pages)
        main_layout.addWidget(page_wrap, stretch=1)

        shell_layout.addWidget(main_col, stretch=1)
        self.setCentralWidget(central)

        self._refresh_screen_permission_badge()
        self._sync_wake_indicators()
        self._refresh_resume_checkpoint_button()

    def _navigate_to(self, index: int) -> None:
        if index < 0 or index >= self.pages.count():
            return
        self.pages.setCurrentIndex(index)
        self.page_title_label.setText(self._NAV_ITEMS[index][0])
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.inspector_toggle_btn.setVisible(index == 0)

    def _toggle_inspector(self) -> None:
        if not hasattr(self, "inspector_panel"):
            return
        visible = not self.inspector_panel.isVisible()
        self.inspector_panel.setVisible(visible)
        self.inspector_toggle_btn.setText("Inspector: On" if visible else "Inspector: Off")

    def _run_quick_prompt(self, text: str) -> None:
        self._navigate_to(0)
        self.prompt_input.setText(text)
        self._on_send_clicked()

    def _build_workspace_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Smart Welcome Hero + 1-Click Action Chips (hides smoothly once chat begins)
        self.welcome_hero = QFrame()
        self.welcome_hero.setObjectName("welcomeHero")
        hero_layout = QVBoxLayout(self.welcome_hero)
        hero_layout.setContentsMargins(18, 16, 18, 16)
        hero_layout.setSpacing(10)

        hero_top = QHBoxLayout()
        hero_top.setSpacing(12)
        hero_mark = QLabel()
        hero_mark.setFixedSize(40, 40)
        hero_mark.setPixmap(render_svg_pixmap(MARK_SVG, 40))
        hero_top.addWidget(hero_mark)

        hero_txt = QVBoxLayout()
        hero_txt.setSpacing(2)
        hero_h1 = QLabel("What should Rivo handle?")
        hero_h1.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {RivoTokens.TEXT_PRIMARY};")
        hero_sub = QLabel('Say "Hey Rivo", press Ctrl+Space, or click a quick workflow below.')
        hero_sub.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        hero_txt.addWidget(hero_h1)
        hero_txt.addWidget(hero_sub)
        hero_top.addLayout(hero_txt)
        hero_top.addStretch()
        hero_layout.addLayout(hero_top)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(8)
        for chip_label, chip_prompt in (
            ("Organize Downloads (Dry Run)", "Organize my Downloads folder (dry run only)"),
            ("Check screen readiness", "check now"),
            ("Open Calculator && click 7", "Open Calculator and click 7"),
            ("List workspace files", "List files in my workspace"),
        ):
            chip = QPushButton(chip_label)
            chip.setObjectName("chipBtn")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, p=chip_prompt: self._run_quick_prompt(p))
            chips_row.addWidget(chip)
        chips_row.addStretch()
        hero_layout.addLayout(chips_row)
        layout.addWidget(self.welcome_hero)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        left = QFrame()
        left.setObjectName("surfaceCard")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(12, 10, 12, 12)
        left_layout.setSpacing(6)
        chat_hdr = QLabel("CONVERSATION")
        chat_hdr.setStyleSheet(
            f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.9px; color: {RivoTokens.TEXT_MUTED};"
        )
        left_layout.addWidget(chat_hdr)
        self.chat_view = QTextEdit()
        self.chat_view.setReadOnly(True)
        self.chat_view.setStyleSheet("border: none; background: transparent; padding: 2px;")
        self.chat_view.setPlaceholderText(
            'Speak "Hey Rivo", press Ctrl+Space, or type a task below…'
        )
        left_layout.addWidget(self.chat_view)

        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName("surfaceCard")
        right_layout = QVBoxLayout(self.inspector_panel)
        right_layout.setContentsMargins(12, 10, 12, 12)
        right_layout.setSpacing(6)
        mon_hdr = QLabel("EXECUTION INSPECTOR")
        mon_hdr.setStyleSheet(
            f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.9px; color: {RivoTokens.TEXT_MUTED};"
        )
        right_layout.addWidget(mon_hdr)
        self.monitor_view = QTextEdit()
        self.monitor_view.setReadOnly(True)
        self.monitor_view.setStyleSheet("border: none; background: transparent; padding: 2px;")
        self.monitor_view.setPlaceholderText(
            "Live execution plans, routed tools, permissions, and latency metrics appear here."
        )
        right_layout.addWidget(self.monitor_view)

        splitter.addWidget(left)
        splitter.addWidget(self.inspector_panel)
        splitter.setSizes([660, 420])
        layout.addWidget(splitter, stretch=1)

        # Unified Pill Composer Dock
        composer = QFrame()
        composer.setObjectName("composerDock")
        input_row = QHBoxLayout(composer)
        input_row.setContentsMargins(10, 8, 10, 8)
        input_row.setSpacing(8)

        self.talk_btn = QPushButton("Talk")
        self.talk_btn.setObjectName("talkMainBtn")
        self.talk_btn.setToolTip("Start/stop voice input (Ctrl+Space). Esc interrupts.")
        self.talk_btn.clicked.connect(self._on_talk_toggled)

        self.prompt_input = QLineEdit()
        self.prompt_input.setObjectName("composerInput")
        self.prompt_input.setPlaceholderText(
            'Ask Rivo anything or control your Mac — e.g. "Open Safari and open a new tab"…'
        )
        self.prompt_input.returnPressed.connect(self._on_send_clicked)

        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("secondaryBtn")
        self.pause_btn.setToolTip("Pause or resume the currently running task (Esc also pauses).")
        self.pause_btn.setVisible(False)
        self.pause_btn.clicked.connect(self._on_pause_resume_toggled)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("dangerBtn")
        self.stop_btn.setToolTip("Cancel the currently running task and save a resumable checkpoint.")
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._on_cancel_task_requested)

        self.send_btn = QPushButton("Run")
        self.send_btn.setObjectName("sendMainBtn")
        self.send_btn.clicked.connect(self._on_send_clicked)

        input_row.addWidget(self.talk_btn)
        input_row.addWidget(self.prompt_input, stretch=1)
        input_row.addWidget(self.pause_btn)
        input_row.addWidget(self.stop_btn)
        input_row.addWidget(self.send_btn)
        layout.addWidget(composer)
        return tab

    def _build_approval_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                "Sensitive operations require explicit approval before Python executes them. "
                "You can click Approve/Deny here, on the Floating Voice HUD, or say 'approve'/'deny' via Talk."
            )
        )

        self.approval_status = QLabel("No pending approval requests.")
        self.approval_status.setStyleSheet("font-weight: 600; color: #fbbf24;")
        layout.addWidget(self.approval_status)

        self.approval_details = QTextEdit()
        self.approval_details.setReadOnly(True)
        self.approval_details.setPlaceholderText(
            "Pending tool name and arguments will appear here."
        )
        layout.addWidget(self.approval_details)

        btn_row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve Once")
        self.approve_btn.setEnabled(False)
        self.approve_btn.clicked.connect(lambda: self._resolve_approval(True))

        self.always_allow_btn = QPushButton("Always Allow (Session)")
        self.always_allow_btn.setObjectName("secondaryBtn")
        self.always_allow_btn.setEnabled(False)
        self.always_allow_btn.clicked.connect(self._on_always_allow_clicked)

        self.deny_btn = QPushButton("Deny Action")
        self.deny_btn.setObjectName("dangerBtn")
        self.deny_btn.setEnabled(False)
        self.deny_btn.clicked.connect(lambda: self._resolve_approval(False))

        btn_row.addWidget(self.approve_btn)
        btn_row.addWidget(self.always_allow_btn)
        btn_row.addWidget(self.deny_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        layout.addWidget(QLabel("Approval Log"))
        self.approval_log = QTextEdit()
        self.approval_log.setReadOnly(True)
        layout.addWidget(self.approval_log)
        return tab

    def _build_history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Recorded Tasks (SQLite Audit Log)"))
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("secondaryBtn")
        refresh_btn.clicked.connect(self._refresh_history)
        top_row.addStretch()
        top_row.addWidget(refresh_btn)
        layout.addLayout(top_row)

        self.history_table = QTableWidget(0, 6)
        self.history_table.setAlternatingRowColors(True)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.verticalHeader().setDefaultSectionSize(30)
        self.history_table.setHorizontalHeaderLabels(
            ["ID", "Status", "Model", "Steps", "Duration (ms)", "Goal"]
        )
        self.history_table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.Stretch
        )
        self.history_table.setColumnWidth(0, 52)
        self.history_table.setColumnWidth(1, 96)
        self.history_table.setColumnWidth(2, 110)
        self.history_table.setColumnWidth(3, 64)
        self.history_table.setColumnWidth(4, 110)
        self.history_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.history_table.itemSelectionChanged.connect(self._on_history_selected)
        layout.addWidget(self.history_table)

        layout.addWidget(QLabel("Selected Task Audit Events"))
        self.history_events_view = QTextEdit()
        self.history_events_view.setReadOnly(True)
        layout.addWidget(self.history_events_view)
        return tab

    def _build_memory_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        top = QHBoxLayout()
        top.addWidget(QLabel("Category:"))
        self.mem_category_combo = QComboBox()
        self.mem_category_combo.addItems(
            [
                "all",
                "identity",
                "education",
                "career",
                "skills",
                "communication_style",
                "preferences",
                "projects",
                "business",
                "technical_environment",
                "financial_context",
                "goals",
                "historical_context",
            ]
        )
        self.mem_category_combo.currentTextChanged.connect(self._refresh_memory_table)

        self.mem_query_input = QLineEdit()
        self.mem_query_input.setPlaceholderText(
            "Test contextual retrieval (e.g. 'agency' or 'debug my Python code')…"
        )
        self.mem_query_input.returnPressed.connect(self._on_test_memory_retrieval)

        search_btn = QPushButton("Test Retrieval")
        search_btn.clicked.connect(self._on_test_memory_retrieval)

        refresh_btn = QPushButton("Show All")
        refresh_btn.setObjectName("secondaryBtn")
        refresh_btn.clicked.connect(self._refresh_memory_table)

        top.addWidget(self.mem_category_combo)
        top.addWidget(self.mem_query_input, stretch=1)
        top.addWidget(search_btn)
        top.addWidget(refresh_btn)
        layout.addLayout(top)

        self.memory_table = QTableWidget(0, 6)
        self.memory_table.setAlternatingRowColors(True)
        self.memory_table.verticalHeader().setVisible(False)
        self.memory_table.verticalHeader().setDefaultSectionSize(28)
        self.memory_table.setHorizontalHeaderLabels(
            ["ID", "Category", "Class", "Status", "Title", "Content"]
        )
        self.memory_table.horizontalHeader().setSectionResizeMode(
            5, QHeaderView.ResizeMode.Stretch
        )
        self.memory_table.setColumnWidth(0, 155)
        self.memory_table.setColumnWidth(1, 130)
        self.memory_table.setColumnWidth(2, 95)
        self.memory_table.setColumnWidth(3, 120)
        self.memory_table.setColumnWidth(4, 180)
        self.memory_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        layout.addWidget(self.memory_table)

        btn_row = QHBoxLayout()
        confirm_btn = QPushButton("Confirm Selected")
        confirm_btn.clicked.connect(self._on_confirm_selected_memory)

        delete_btn = QPushButton("Delete Selected")
        delete_btn.setObjectName("dangerBtn")
        delete_btn.clicked.connect(self._on_delete_selected_memory)

        export_btn = QPushButton("Export JSON…")
        export_btn.setObjectName("secondaryBtn")
        export_btn.clicked.connect(self._on_export_memories)

        self.mem_summary_label = QLabel("")
        self.mem_summary_label.setStyleSheet("color:#94a3b8;")

        btn_row.addWidget(confirm_btn)
        btn_row.addWidget(delete_btn)
        btn_row.addWidget(export_btn)
        btn_row.addStretch()
        btn_row.addWidget(self.mem_summary_label)
        layout.addLayout(btn_row)
        return tab

    def _build_personal_voice_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.pv_stats_label = QLabel("Personal Voice Engine (stored locally in ~/.rivo-private/)")
        self.pv_stats_label.setWordWrap(True)
        self.pv_stats_label.setStyleSheet(
            "background:#111520; border:1px solid #263044; border-radius:6px; padding:8px 10px; color:#cbd5e1;"
        )
        layout.addWidget(self.pv_stats_label)

        top = QHBoxLayout()
        top.addWidget(QLabel("Context:"))
        self.pv_context_combo = QComboBox()
        self.pv_context_combo.addItems(
            ["all", "programming", "technical", "design", "business", "academic", "professional", "casual", "general"]
        )
        self.pv_context_combo.currentTextChanged.connect(self._refresh_personal_voice_view)

        self.pv_search_input = QLineEdit()
        self.pv_search_input.setPlaceholderText("Search local past conversations & style examples…")
        self.pv_search_input.returnPressed.connect(self._on_search_personal_voice)

        search_btn = QPushButton("Search")
        search_btn.clicked.connect(self._on_search_personal_voice)

        self.pv_learning_checkbox = QCheckBox("Continuous Learning")
        self.pv_learning_checkbox.setChecked(True)
        self.pv_learning_checkbox.toggled.connect(self._on_toggle_pv_learning)

        top.addWidget(self.pv_context_combo)
        top.addWidget(self.pv_search_input, stretch=1)
        top.addWidget(search_btn)
        top.addWidget(self.pv_learning_checkbox)
        layout.addLayout(top)

        self.pv_table = QTableWidget(0, 6)
        self.pv_table.setAlternatingRowColors(True)
        self.pv_table.verticalHeader().setVisible(False)
        self.pv_table.verticalHeader().setDefaultSectionSize(28)
        self.pv_table.setHorizontalHeaderLabels(
            ["ID", "Context", "Lang", "Type", "Date", "Example User Message"]
        )
        self.pv_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.pv_table.setColumnWidth(0, 60)
        self.pv_table.setColumnWidth(1, 105)
        self.pv_table.setColumnWidth(2, 65)
        self.pv_table.setColumnWidth(3, 95)
        self.pv_table.setColumnWidth(4, 95)
        self.pv_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self.pv_table)

        btn_row = QHBoxLayout()
        exclude_btn = QPushButton("Exclude Selected")
        exclude_btn.setObjectName("dangerBtn")
        exclude_btn.clicked.connect(self._on_exclude_pv_example)

        reanalyze_btn = QPushButton("Re-Analyze Profile")
        reanalyze_btn.setObjectName("secondaryBtn")
        reanalyze_btn.clicked.connect(self._on_reanalyze_pv_profile)

        export_sft_btn = QPushButton("Export SFT Dataset (JSONL)")
        export_sft_btn.setObjectName("secondaryBtn")
        export_sft_btn.clicked.connect(self._on_export_sft_dataset)

        build_model_btn = QPushButton("Rebuild rivo-personal Model")
        build_model_btn.clicked.connect(self._on_rebuild_personal_model)

        btn_row.addWidget(exclude_btn)
        btn_row.addWidget(reanalyze_btn)
        btn_row.addWidget(export_sft_btn)
        btn_row.addWidget(build_model_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)
        return tab

    def _build_settings_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        form = QFormLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.addItems(["qwen3.5:4b", "rivo-personal", "qwen3.5:9b", "qwen3.5:2b"])
        self.model_combo.setCurrentText(self._rt["model"])

        self.routing_combo = QComboBox()
        self.routing_combo.addItems(["Pinned (Primary Model)", "Auto (RAM-Aware Router)"])
        mr = self._rt.get("model_router")
        self.routing_combo.setCurrentIndex(1 if (mr is not None and mr.mode == "auto") else 0)

        self.url_input = QLineEdit(self._rt["base_url"])
        self.workspace_input = QLineEdit(str(self._rt["workspace"]))

        # Voice & background wake controls
        self.always_on_checkbox = QCheckBox(
            "Always-on live voice (just speak naturally — no need to press Talk)"
        )
        self.always_on_checkbox.setChecked(self._always_on_voice)

        self.bg_wake_only_checkbox = QCheckBox(
            'Switch to "Hey Rivo" wake-only when hidden in macOS menu bar'
        )
        self.bg_wake_only_checkbox.setChecked(self._background_wake_only)

        self.wake_checkbox = QCheckBox(
            'Enable background voice wake ("Hey Rivo" / "Rivo" / "يا ريفو")'
        )
        self.wake_checkbox.setChecked(self._wake_enabled)

        self.wake_prefix_checkbox = QCheckBox(
            'Require prefix in wake-only mode ("Hey Rivo" / "OK Rivo" only)'
        )
        self.wake_prefix_checkbox.setChecked(self._require_wake_prefix)

        self.background_checkbox = QCheckBox(
            "Keep running in macOS menu bar when window is closed"
        )
        self.background_checkbox.setChecked(self._run_in_background)

        self.login_checkbox = QCheckBox(
            "Start Rivo automatically in background on Mac login (macOS LaunchAgent)"
        )
        self.login_checkbox.setChecked(is_launch_at_login_enabled())

        self.tts_checkbox = QCheckBox("Speak Rivo replies aloud (macOS on-device voice)")
        self.tts_checkbox.setChecked(self.speaker.enabled)

        self.hands_free_checkbox = QCheckBox(
            "Hands-free auto-send after pause (uncheck for manual stop)"
        )
        self.hands_free_checkbox.setChecked(self._auto_send_voice)

        self.locale_combo = QComboBox()
        self.locale_combo.setEditable(True)
        self.locale_combo.addItems(["en-US", "en-GB", "ar-EG", "ar-SA"])
        self.locale_combo.setCurrentText(self.recognizer.locale)

        self.voice_combo = QComboBox()
        voices = list_available_voices()
        self.voice_combo.addItems(voices)
        if self.speaker.voice in voices:
            self.voice_combo.setCurrentText(self.speaker.voice)
        elif "Samantha" in voices:
            self.voice_combo.setCurrentText("Samantha")

        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(120, 300)
        self.rate_spin.setSingleStep(10)
        self.rate_spin.setValue(self.speaker.rate_wpm)
        self.rate_spin.setSuffix(" wpm")

        form.addRow("Ollama Model:", self.model_combo)
        form.addRow("Model Routing:", self.routing_combo)
        form.addRow("Ollama Base URL:", self.url_input)
        form.addRow("Workspace Folder:", self.workspace_input)
        form.addRow("Always-On Mic:", self.always_on_checkbox)
        form.addRow("Hidden Wake Guard:", self.bg_wake_only_checkbox)
        form.addRow("Voice Wake:", self.wake_checkbox)
        form.addRow("Wake Strictness:", self.wake_prefix_checkbox)
        form.addRow("Background Mode:", self.background_checkbox)
        form.addRow("Launch at Login:", self.login_checkbox)
        form.addRow("Voice Replies:", self.tts_checkbox)
        form.addRow("Voice Mode:", self.hands_free_checkbox)
        form.addRow("Speech Language:", self.locale_combo)
        form.addRow("TTS Voice:", self.voice_combo)
        form.addRow("Speech Rate:", self.rate_spin)
        layout.addLayout(form)

        actions = QHBoxLayout()
        apply_btn = QPushButton("Apply Settings")
        apply_btn.clicked.connect(self._on_apply_settings)

        index_btn = QPushButton("Re-Index Workspace Docs (RAG)")
        index_btn.setObjectName("secondaryBtn")
        index_btn.clicked.connect(self._on_index_docs)

        check_voice_btn = QPushButton("Check Voice Readiness")
        check_voice_btn.setObjectName("secondaryBtn")
        check_voice_btn.clicked.connect(self._on_check_voice_readiness)

        actions.addWidget(apply_btn)
        actions.addWidget(index_btn)
        actions.addWidget(check_voice_btn)
        actions.addStretch()
        layout.addLayout(actions)

        self.settings_info = QTextEdit()
        self.settings_info.setReadOnly(True)
        layout.addWidget(self.settings_info)
        return tab

    # --- Voice & HUD Control ---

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
        self.tts_checkbox.setChecked(new_enabled)
        self.mute_btn.setText("Voice: On" if new_enabled else "Voice: Muted")
        self.hud.set_muted(not new_enabled)
        self._prefs_store.save({"tts_enabled": new_enabled})

    def _set_background_mode(self, enabled: bool) -> None:
        self._run_in_background = bool(enabled)
        self.background_checkbox.setChecked(self._run_in_background)
        if self._tray_bg_action is not None:
            self._tray_bg_action.setChecked(self._run_in_background)
        self._prefs_store.save({"run_in_background": self._run_in_background})
        self._refresh_settings_info()

    def _set_always_on_voice(self, enabled: bool) -> None:
        self._always_on_voice = bool(enabled)
        if hasattr(self, "always_on_checkbox"):
            self.always_on_checkbox.setChecked(self._always_on_voice)
        if self._tray_wake_action is not None:
            self._tray_wake_action.setChecked(self._always_on_voice)

        if self._always_on_voice:
            self._wake_enabled = True
            if hasattr(self, "wake_checkbox"):
                self.wake_checkbox.setChecked(True)
            self.wake_daemon.set_mode("open")
            if os.getenv("QT_QPA_PLATFORM") != "offscreen":
                self.wake_daemon.start()
        else:
            if self._wake_enabled:
                self.wake_daemon.set_mode("wake")
            else:
                self.wake_daemon.stop()

        self._prefs_store.save(
            {
                "always_on_voice": self._always_on_voice,
                "wake_word_enabled": self._wake_enabled,
            }
        )
        self._sync_wake_indicators()
        self._refresh_settings_info()

    def _set_wake_enabled(self, enabled: bool) -> None:
        self._wake_enabled = bool(enabled)
        if not self._wake_enabled:
            self._always_on_voice = False
            if hasattr(self, "always_on_checkbox"):
                self.always_on_checkbox.setChecked(False)
        self.wake_checkbox.setChecked(self._wake_enabled)
        if self._tray_wake_action is not None:
            self._tray_wake_action.setChecked(self._always_on_voice)
        self._prefs_store.save(
            {
                "wake_word_enabled": self._wake_enabled,
                "always_on_voice": self._always_on_voice,
            }
        )
        if self._wake_enabled:
            self.wake_daemon.set_mode("open" if self._always_on_voice else "wake")
            if os.getenv("QT_QPA_PLATFORM") != "offscreen":
                self.wake_daemon.start()
        else:
            self.wake_daemon.stop()
        self._sync_wake_indicators()
        self._refresh_settings_info()

    def _sync_wake_indicators(self) -> None:
        if not hasattr(self, "wake_btn"):
            return
        if self._wake_enabled:
            if self._wake_state == "live" or (self._always_on_voice and self.wake_daemon.mode == "open" and self._wake_state != "paused"):
                self.wake_btn.setText("Mic: Always On")
                self.wake_btn.setStyleSheet(
                    "background-color:#14532d; color:#86efac; border:1px solid #166534; "
                    "border-radius:8px; padding:7px 12px; font-weight:700;"
                )
                tray_state = "listening"
                tray_label = "Rivo • Always-On Voice: Live (just speak)"
            elif self._wake_state == "listening":
                self.wake_btn.setText('Wake: "Hey Rivo"')
                self.wake_btn.setStyleSheet(
                    "background-color:#0e3a4a; color:#67e8f9; border:1px solid #0e7490; "
                    "border-radius:8px; padding:7px 12px; font-weight:600;"
                )
                tray_state = "ready"
                tray_label = 'Rivo • Background Wake: Listening ("Hey Rivo")'
            elif self._wake_state == "paused":
                self.wake_btn.setText("Mic: Paused")
                self.wake_btn.setStyleSheet(
                    "background-color:#1e293b; color:#cbd5e1; border:1px solid #334155; "
                    "border-radius:8px; padding:7px 12px; font-weight:600;"
                )
                tray_state = "paused"
                tray_label = "Rivo • Mic Paused (Speaking / Manual)"
            else:
                self.wake_btn.setText("Mic: Starting…")
                self.wake_btn.setStyleSheet(
                    "background-color:#1e3a5f; color:#93c5fd; border:1px solid #2563eb; "
                    "border-radius:8px; padding:7px 12px; font-weight:600;"
                )
                tray_state = "ready"
                tray_label = "Rivo • Starting Always-On Voice…"
        else:
            self.wake_btn.setText("Mic: Off")
            self.wake_btn.setStyleSheet("")
            tray_state = "off"
            tray_label = "Rivo • Always-On Mic: Off"

        if self._tray_icon is not None:
            self._tray_icon.setIcon(_build_tray_icon(tray_state))
            self._tray_icon.setToolTip(tray_label)
        if self._tray_status_action is not None:
            self._tray_status_action.setText(tray_label)

    def _on_live_level(self, rms: float) -> None:
        self.hud.set_level(rms)

    def _on_live_partial(self, text: str) -> None:
        if self.speaker.is_speaking:
            return
        self.prompt_input.setText(text)
        self.hud.set_voice_state("listening", text)
        self.status_label.setText(f"Listening live… {text[:40]}")

    def _on_live_utterance(self, text: str) -> None:
        """Handle a complete spoken command from Always-On Live Voice (zero Talk button press!)."""
        if self.speaker.is_speaking:
            return
        self._on_voice_final(text)

    def _on_wake_state_changed(self, state: str) -> None:
        self._wake_state = state
        self._sync_wake_indicators()

    def _on_wake_error(self, message: str) -> None:
        self._wake_state = "stopped"
        self._sync_wake_indicators()
        self.monitor_view.append(
            f"<div style='color:#fbbf24; font-size:12px; margin:4px 0;'><b>[WAKE LISTENER]</b> {html.escape(message)}</div>"
        )

    def _maybe_resume_wake_daemon(self) -> None:
        if not self._wake_enabled or not self.wake_daemon.is_running:
            return
        if self.speaker.is_speaking:
            return
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        # Short grace delay so speaker audio finishes decaying before mic re-arms
        QTimer.singleShot(280, self._resume_wake_if_still_idle)

    def _resume_wake_if_still_idle(self) -> None:
        if not self._wake_enabled or not self.wake_daemon.is_running:
            return
        if self.speaker.is_speaking:
            return
        if self._voice_worker is not None and self._voice_worker.isRunning():
            return
        self.wake_daemon.resume()

    def _on_wake_word_triggered(self, phrase: str, command: str, transcript: str) -> None:
        """Activate Rivo instantly from background when user calls 'Hey Rivo' / 'Rivo'."""
        self.wake_daemon.pause()
        self.speaker.stop()
        play_sound_cue("start")

        # Always reveal the SkyDive floating HUD pill & promote to live open-mic conversation!
        self.hud.show()
        self.hud.raise_()

        safe_t = html.escape(transcript)
        self.monitor_view.append(
            "<div style='background:#0f2922; border-left:3px solid #10b981; "
            "border-radius:6px; padding:6px 10px; margin:6px 0; color:#a7f3d0; font-size:12px;'>"
            f"<b>[VOICE WAKE: {html.escape(phrase)}]</b> {safe_t}</div>"
        )

        if self._always_on_voice:
            self.wake_daemon.set_mode("open")
            self._sync_wake_indicators()

        if command.strip():
            # One-shot wake + command ("Hey Rivo, open Calculator" / "Hey Rivo, check now")
            self.hud.set_voice_state("thinking", command)
            self._on_voice_final(command)
            self._maybe_resume_wake_daemon()
            return

        # Bare wake ("Hey Rivo" / "Rivo") -> pop HUD & resume live listening (or start manual talk if always-on is off)
        self.hud.set_voice_state("listening", "I'm listening… speak your command")
        if self._always_on_voice and self.wake_daemon.is_running:
            self._maybe_resume_wake_daemon()
        elif self._voice_worker is None or not self._voice_worker.isRunning():
            self._on_talk_toggled()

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
        if ax and sr:
            self.perms_btn.setText("Screen: Ready")
            self.perms_btn.setStyleSheet(
                "background-color:#14532d; color:#86efac; border:1px solid #166534; "
                "border-radius:6px; padding:6px 10px; font-weight:600;"
            )
        else:
            missing = []
            if not ax:
                missing.append("AX")
            if not sr:
                missing.append("Screen")
            self.perms_btn.setText(f"Grant {'+'.join(missing)}")
            self.perms_btn.setStyleSheet(
                "background-color:#78350f; color:#fde68a; border:1px solid #b45309; "
                "border-radius:6px; padding:6px 10px; font-weight:600;"
            )

    def _on_grant_screen_permissions(self) -> None:
        """Trigger native macOS TCC permission prompts and open the exact Privacy panes."""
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
                "Both macOS Accessibility and Screen Recording permissions are granted. "
                "Rivo can now inspect, click, and control your real desktop screen.",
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
            "macOS cached an older build's signature (-67050). Click 'Reset Stale Cache & Open Settings' "
            "to clear only the stale entries (Microphone & Speech stay intact), then add/enable Rivo once — "
            "future updates will keep your grants automatically."
        )
        reset_btn = msg.addButton(
            "Reset Stale Cache && Open Settings",
            QMessageBox.ButtonRole.ActionRole,
        )
        open_btn = msg.addButton("Open Settings", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked is reset_btn:
            if not ax:
                subprocess.run(
                    ["tccutil", "reset", "Accessibility", "com.khalid.rivo"],
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
            if not sr:
                subprocess.run(
                    ["tccutil", "reset", "ScreenCapture", "com.khalid.rivo"],
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
            # Re-trigger native registration prompts against the freshly cleared TCC slots
            perception.check_permissions(prompt=True)

        if clicked in (reset_btn, open_btn):
            if not ax:
                subprocess.Popen(
                    ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            if not sr:
                subprocess.Popen(
                    ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

    def _on_handoff_state_changed(self, state_str: str, reason: str) -> None:
        state: HandoffState = state_str  # type: ignore[assignment]
        handoff: HandoffController | None = self._rt.get("handoff")
        screen_active = bool(handoff.screen_control_active) if handoff is not None else False

        # Only show full-screen glowing overlay when actually controlling desktop screen or paused/approval
        if state == "agent_acting" and not screen_active:
            self.overlay.set_handoff_state("idle", "")
        else:
            self.overlay.set_handoff_state(state, reason)

        if state == "agent_acting":
            if screen_active and not self._mouse_takeover_timer.isActive():
                self._mouse_takeover_timer.start()
            hud_mode = "acting" if screen_active else "thinking"
            self.hud.set_voice_state(hud_mode, reason or "Rivo is working…")
            self.status_label.setText(f"{'Controlling Screen' if screen_active else 'Running'} • Model: {self._rt['model']}")
        elif state == "paused_human":
            self._mouse_takeover_timer.stop()
            play_sound_cue("handoff")
            self.hud.set_voice_state("human_control", reason or "You have control.")
            self.status_label.setText(f"Paused (Your Control) • Model: {self._rt['model']}")
            self.monitor_view.append(
                "<div style='color:#34d399; font-size:12px; margin:4px 0;'>"
                f"<b>[HANDOFF → USER]</b> {html.escape(reason or 'User took control')}</div>"
            )
        elif state == "waiting_approval":
            self._mouse_takeover_timer.stop()
        elif state in {"idle", "cancelled"}:
            self._mouse_takeover_timer.stop()
            self.overlay.set_handoff_state("idle", "")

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
            handoff.human_takeover("User clicked Take Over — you have control")

    def _on_resume_requested(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            play_sound_cue("start")
            handoff.resume_agent_control()

    def _on_cancel_task_requested(self) -> None:
        self.speaker.stop()
        agent = self._rt.get("agent")
        if agent is not None and hasattr(agent, "cancel_current_task"):
            agent.cancel_current_task("Stopped by user")
        else:
            handoff: HandoffController | None = self._rt.get("handoff")
            if handoff is not None:
                handoff.cancel("Stopped by user")
        if self._pending_approval:
            self._resolve_approval(False)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.hud.set_voice_state("idle", "Task stopped.")
        self.status_label.setText(f"Ready • Model: {self._rt['model']}")
        self._refresh_resume_checkpoint_button()

    def _on_pause_resume_toggled(self) -> None:
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is None:
            return
        if handoff.is_paused():
            handoff.resume_agent_control()
            self.pause_btn.setText("Pause")
        elif handoff.is_acting():
            handoff.human_takeover("Paused from Workspace controls")
            self.pause_btn.setText("Resume")

    def _refresh_resume_checkpoint_button(self) -> None:
        if not hasattr(self, "resume_cp_btn"):
            return
        store = self._rt.get("store")
        cp = store.get_latest_resumable_checkpoint() if store is not None else None
        self.resume_cp_btn.setVisible(cp is not None)
        if cp is not None:
            self.resume_cp_btn.setToolTip(f"Resume interrupted task: {str(cp.get('goal', ''))[:100]}")

    def _on_resume_checkpoint_clicked(self) -> None:
        self._navigate_to(0)
        self.prompt_input.setText("continue where you stopped")
        self._on_send_clicked()

    def _on_interrupt(self) -> None:
        """Immediate Skydive barge-in: silence TTS, stop listening, or take back computer control."""
        self.speaker.stop()
        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.cancel_immediately()
            self._set_listening_ui(False)
            self.hud.set_voice_state("idle", "Interrupted.")
            self.status_label.setText(f"Ready • Model: {self._rt['model']}")
            self._maybe_resume_wake_daemon()
            return
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            if handoff.is_acting():
                handoff.human_takeover("Pressed Esc — you have control")
                return
            if handoff.is_paused():
                handoff.cancel("Cancelled via Esc")
                return

    def _on_talk_toggled(self) -> None:
        # Barge-in: clicking Talk while Rivo is speaking immediately silences it
        if self.speaker.is_speaking:
            self.speaker.stop()

        if self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.stop_gracefully()
            self.talk_btn.setText("Finishing…")
            return

        # Pause background wake listener so active dictation has clean exclusive mic access
        self.wake_daemon.pause()

        # SkyDive live voice: listening works EVEN while Rivo is actively running (for live redirects/handoff!)
        play_sound_cue("start")
        self._set_listening_ui(True)
        task_active = self._worker is not None and self._worker.isRunning()
        hint = "Listening… say a live redirect, 'pause', or 'continue'" if task_active else "Listening… speak now"
        self.hud.set_voice_state("listening", hint)
        self.status_label.setText(f"Listening ({self.recognizer.locale})…")

        self._voice_worker = VoiceListenerWorker(
            self.recognizer,
            hands_free=self._auto_send_voice,
        )
        self._voice_worker.ready.connect(self._on_voice_ready)
        self._voice_worker.level_updated.connect(self.hud.set_level)
        self._voice_worker.partial_transcript.connect(self._on_voice_partial)
        self._voice_worker.final_transcript.connect(self._on_voice_final)
        self._voice_worker.voice_error.connect(self._on_voice_error)
        self._voice_worker.start()

    def _set_listening_ui(self, listening: bool) -> None:
        if listening:
            self.talk_btn.setText("Stop")
            self.talk_btn.setObjectName("dangerBtn")
        else:
            self.talk_btn.setText("Talk")
            self.talk_btn.setObjectName("talkMainBtn")
        self.talk_btn.style().unpolish(self.talk_btn)
        self.talk_btn.style().polish(self.talk_btn)

    def _on_voice_ready(self, locale: str, on_device: bool) -> None:
        mode = "on-device" if on_device else "Apple speech"
        self.status_label.setText(f"Listening ({locale}, {mode})…")

    def _on_voice_partial(self, text: str) -> None:
        self.prompt_input.setText(text)
        self.hud.set_voice_state("listening", text)

    def _on_voice_final(self, text: str) -> None:
        self._set_listening_ui(False)
        cleaned = normalize_voice_transcript(text)
        if not cleaned:
            self.hud.set_voice_state("idle", "Didn't catch anything — say 'Hey Rivo' or click Talk.")
            self.status_label.setText(f"Ready • Model: {self._rt['model']}")
            self._maybe_resume_wake_daemon()
            return

        # Software echo rejection: drop mic pickup of Rivo's own recent TTS output
        if self.speaker.is_own_echo(cleaned):
            self.hud.set_voice_state("idle", "Ignored speaker echo.")
            self.status_label.setText(f"Ready • Model: {self._rt['model']}")
            self._maybe_resume_wake_daemon()
            return

        # Spoken approval handling while an approval gate is waiting
        if self._pending_approval:
            decision = parse_voice_approval(cleaned)
            if decision == "approve":
                self._resolve_approval(True)
                return
            if decision == "deny":
                self._resolve_approval(False)
                return
            self.hud.set_voice_state(
                "approval",
                f"Heard '{cleaned}' — say 'approve' or 'deny', or click a button.",
            )
            return

        # SkyDive mid-action voice handoff & live steering while Rivo is running
        task_active = self._worker is not None and self._worker.isRunning()
        handoff: HandoffController | None = self._rt.get("handoff")
        if task_active and handoff is not None:
            hcmd = detect_handoff_command(cleaned)
            if hcmd == "takeover":
                handoff.human_takeover(f"Spoken '{cleaned}' — you have control")
                return
            if hcmd == "resume":
                play_sound_cue("start")
                handoff.resume_agent_control()
                return
            if hcmd == "cancel":
                handoff.cancel(f"Cancelled via voice ('{cleaned}')")
                self.hud.set_voice_state("idle", "Task cancelled.")
                return
            # Any other spoken phrase while Rivo is acting becomes a live mid-action redirect!
            handoff.inject_redirect(cleaned)
            play_sound_cue("end")
            self.hud.set_voice_state("acting", f"Redirecting: {cleaned}")
            return

        if is_stop_command(cleaned):
            self.speaker.stop()
            self.hud.set_voice_state("idle", "Stopped.")
            self.status_label.setText(f"Ready • Model: {self._rt['model']}")
            self._maybe_resume_wake_daemon()
            return

        self.prompt_input.setText(cleaned)
        if self._auto_send_voice:
            self._on_send_clicked()
        else:
            self.hud.set_voice_state("idle", f"Ready to run: {cleaned}")
            self.status_label.setText(f"Ready • Model: {self._rt['model']}")
            self._maybe_resume_wake_daemon()

    def _on_voice_error(self, message: str) -> None:
        self._set_listening_ui(False)
        self.hud.set_voice_state("error", message)
        self.status_label.setText("Voice Error")
        self.monitor_view.append(
            f"<div style='color:#fca5a5; margin:4px 0;'><b>[VOICE ERROR]</b> {html.escape(message)}</div>"
        )
        self._maybe_resume_wake_daemon()

    def _on_speaking_changed(self, speaking: bool) -> None:
        if speaking:
            self.wake_daemon.pause()
            self.hud.set_voice_state("speaking", "Speaking response…")
        else:
            self._maybe_resume_wake_daemon()
            if not self._pending_approval and (
                self._worker is None or not self._worker.isRunning()
            ):
                idle_hint = (
                    "Always-On Mic • Just speak anytime…"
                    if self._always_on_voice
                    else 'Say "Hey Rivo" or press Ctrl+Space to speak…'
                )
                self.hud.set_voice_state("idle", idle_hint)

    # --- Task Execution ---

    def _on_send_clicked(self) -> None:
        goal = self.prompt_input.text().strip()
        if not goal or (self._worker is not None and self._worker.isRunning()):
            return

        self.speaker.stop()
        self.prompt_input.clear()
        if hasattr(self, "welcome_hero"):
            self.welcome_hero.setVisible(False)
        safe_goal = html.escape(goal)
        self.chat_view.append(
            "<div style='background:#111920; border-left:3px solid #10B981; "
            "border-radius:8px; padding:9px 13px; margin:6px 0;'>"
            "<div style='font-size:10px; font-weight:700; letter-spacing:0.8px; color:#34D399; margin-bottom:3px;'>YOU</div>"
            f"<div style='color:#F3F6FA;'>{safe_goal}</div>"
            "</div>"
        )
        self.monitor_view.append(
            "<div style='border-top:1px solid #262c3a; padding-top:8px; margin-top:8px;'>"
            f"<b style='color:#93c5fd;'>Task:</b> <span style='color:#f8fafc;'>{safe_goal}</span>"
            "</div>"
        )

        # Zero-LLM instant fast-path (~50-200ms, 0 tokens) for unambiguous clock/handoff-check/app commands
        instant = try_instant_command(
            goal,
            desktop=self._rt.get("desktop_ctrl"),
            perception=self._rt.get("perception"),
            permissions=self._rt.get("permissions"),
        )
        if instant is not None:
            if instant.get("action") == "instant_handoff_check":
                self._refresh_screen_permission_badge()
            self.monitor_view.append(
                "<div style='color:#34d399; font-size:11px; margin:4px 0 8px 0;'>"
                f"⚡ Instant fast-path ({html.escape(str(instant['action']))}) • 0 LLM tokens</div>"
            )
            self._on_agent_finished(str(instant["answer"]))
            return

        self.send_btn.setEnabled(False)
        self.pause_btn.setText("Pause")
        self.pause_btn.setVisible(True)
        self.stop_btn.setVisible(True)
        self.status_label.setText(f"Running… • Model: {self._rt['model']}")
        self.hud.set_voice_state("thinking", goal)

        self._worker = AgentWorker(self._rt["agent"], goal)
        self._worker.event_emitted.connect(self._on_agent_event)
        self._worker.finished_answer.connect(self._on_agent_finished)
        self._worker.failed.connect(self._on_agent_failed)
        self._worker.start()

    def _on_clear_clicked(self) -> None:
        self.chat_view.clear()
        self.monitor_view.clear()
        if hasattr(self, "welcome_hero"):
            self.welcome_hero.setVisible(True)
        agent = self._rt.get("agent")
        if agent is not None:
            agent.reset_conversation()

    def _on_agent_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        if etype == "plan":
            safe_plan = html.escape(str(event.get("plan", "")))
            self.monitor_view.append(
                "<div style='background:#151a26; border:1px solid #263044; "
                "border-radius:6px; padding:8px 10px; margin:6px 0;'>"
                "<div style='font-size:11px; font-weight:700; color:#a78bfa; margin-bottom:4px;'>EXECUTION PLAN</div>"
                f"<pre style='margin:0; font-family:Menlo,Monaco,monospace; font-size:12px; color:#dbe2ef;'>{safe_plan}</pre>"
                "</div>"
            )
        elif etype == "plan_error":
            safe_err = html.escape(str(event.get("error", "")))
            self.monitor_view.append(
                f"<div style='color:#fbbf24; font-size:12px; margin:4px 0;'>Plan skipped: {safe_err}</div>"
            )
        elif etype == "tool_call":
            step = event.get("step")
            tool_raw = str(event.get("tool", ""))
            tool = html.escape(tool_raw)
            args_pretty = html.escape(json.dumps(event.get("args", {}), ensure_ascii=False))
            self.hud.set_voice_state("thinking", f"Running {tool_raw}…")
            self.monitor_view.append(
                "<div style='margin:6px 0 2px 0; font-size:12px;'>"
                f"<span style='background:#1e293b; color:#93c5fd; padding:2px 6px; border-radius:4px; font-weight:600;'>Step {step}</span> "
                f"<b style='color:#f8fafc;'>{tool}</b>"
                f"<span style='color:#94a3b8; font-family:Menlo,Monaco,monospace;'>({args_pretty})</span>"
                "</div>"
            )
        elif etype == "tool_result":
            outcome = event.get("outcome", {})
            ok = bool(outcome.get("ok"))
            badge_bg = "#14532d" if ok else "#7f1d1d"
            badge_fg = "#86efac" if ok else "#fca5a5"
            status_label = "OK" if ok else "ERROR"
            dur = outcome.get("duration_ms", 0)
            decision = html.escape(str(outcome.get("decision") or ""))
            body = html.escape(_format_monitor_result(outcome))
            self.monitor_view.append(
                "<div style='background:#111520; border:1px solid #222838; "
                "border-radius:6px; padding:6px 10px; margin:2px 0 8px 0;'>"
                "<div style='font-size:11px; margin-bottom:4px;'>"
                f"<span style='background:{badge_bg}; color:{badge_fg}; padding:1px 6px; border-radius:4px; font-weight:700;'>{status_label}</span> "
                f"<span style='color:#94a3b8;'>{dur}ms • {decision}</span>"
                "</div>"
                f"<pre style='margin:0; font-family:Menlo,Monaco,monospace; font-size:11px; color:#cbd5e1;'>{body}</pre>"
                "</div>"
            )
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
        elif etype == "redirect":
            instr = html.escape(str(event.get("instruction", "")))
            self.monitor_view.append(
                "<div style='background:#1e1633; border-left:3px solid #a855f7; "
                "border-radius:6px; padding:6px 10px; margin:6px 0; color:#e9d5ff; font-size:12px;'>"
                f"<b>[LIVE VOICE REDIRECT]</b> {instr}</div>"
            )
        elif etype == "plan_progress":
            steps = event.get("steps") or []
            completed = int(event.get("completed", 0))
            total = int(event.get("total", len(steps)))
            items_html = []
            for s in steps:
                st = str(s.get("status", "pending"))
                icon = {"verified": "✅", "completed": "✓", "failed": "❌", "in_progress": "▶"}.get(st, "○")
                items_html.append(
                    f"<div>{icon} <b>{html.escape(str(s.get('step_id', '')))}</b> "
                    f"[{html.escape(str(s.get('tool', '')))}] {html.escape(str(s.get('action', '')))} "
                    f"<span style='color:#94a3b8;'>({html.escape(st)})</span></div>"
                )
            self.monitor_view.append(
                "<div style='background:#101723; border:1px solid #1e293b; border-radius:6px; padding:6px 10px; margin:4px 0; font-size:11.5px; color:#dbe2ef;'>"
                f"<div style='font-weight:700; color:#38bdf8; margin-bottom:3px;'>PLAN PROGRESS ({completed}/{total})</div>"
                + "".join(items_html)
                + "</div>"
            )
        elif etype == "recovery":
            err_type = html.escape(str(event.get("error_type", "error")))
            attempt = event.get("attempt", 1)
            tool_r = html.escape(str(event.get("tool", "")))
            hint = html.escape(str(event.get("hint", "")))
            self.monitor_view.append(
                "<div style='background:#261a10; border-left:3px solid #f59e0b; border-radius:6px; padding:6px 10px; margin:4px 0; font-size:11.5px; color:#fde68a;'>"
                f"<b>[RECOVERY #{attempt}]</b> {tool_r} ({err_type}) — {hint}</div>"
            )
        elif etype == "verification":
            ver_n = int(event.get("verified_actions", 0))
            fail_n = int(event.get("failed_actions", 0))
            rec_n = int(event.get("recovery_attempts", 0))
            ok_all = bool(event.get("all_verified"))
            col = "#34d399" if ok_all else "#fbbf24"
            self.monitor_view.append(
                f"<div style='color:{col}; font-size:11.5px; font-weight:600; margin:4px 0;'>"
                f"✓ Verification: {ver_n} verified • {fail_n} failed • {rec_n} recovery attempts</div>"
            )
        elif etype == "metrics":
            ptok = event.get("prompt_tokens", 0)
            etok = event.get("eval_tokens", 0)
            tps = event.get("tokens_per_sec", 0.0)
            routed = event.get("tools_routed", 0)
            total = event.get("tools_total", 0)
            dur = event.get("duration_ms", 0)
            self.monitor_view.append(
                "<div style='color:#64748b; font-size:11px; margin:4px 0 8px 0;'>"
                f"⚡ Routed <b>{routed}/{total}</b> tools • {ptok:,} prompt tok • {etok:,} eval tok • "
                f"{tps} tok/s • {dur:,}ms"
                "</div>"
            )

    def _on_agent_finished(self, answer: str) -> None:
        rendered_html = markdown_to_html(answer)
        self.chat_view.append(
            "<div style='background:#141924; border:1px solid #1E2534; "
            "border-radius:10px; padding:11px 14px; margin:6px 0 12px 0;'>"
            "<div style='font-size:10px; font-weight:700; letter-spacing:1.0px; color:#67E8F9; margin-bottom:5px;'>RIVO</div>"
            f"{rendered_html}"
            "</div>"
        )
        self.send_btn.setEnabled(True)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.status_label.setText(f"Ready • Model: {self._rt['model']}")
        self._refresh_resume_checkpoint_button()
        self._refresh_history()
        self._refresh_memory_table()
        self._refresh_personal_voice_view()
        self._refresh_settings_info()

        if self.speaker.enabled:
            self.speaker.speak(answer)
        else:
            self.hud.set_voice_state("idle", 'Done. Say "Hey Rivo" or click Talk to continue.')
            self._maybe_resume_wake_daemon()

    def _on_agent_failed(self, error: str) -> None:
        safe_err = html.escape(error)
        self.chat_view.append(
            "<div style='background:#2a1418; border-left:3px solid #ef4444; "
            "border-radius:6px; padding:8px 12px; margin:6px 0; color:#fca5a5;'>"
            f"<b>Error:</b> {safe_err}</div>"
        )
        self.monitor_view.append(
            f"<div style='color:#fca5a5; margin:4px 0;'><b>[ERROR]</b> {safe_err}</div>"
        )
        self.send_btn.setEnabled(True)
        self.pause_btn.setVisible(False)
        self.stop_btn.setVisible(False)
        self.status_label.setText(f"Error • Model: {self._rt['model']}")
        self.hud.set_voice_state("error", error)
        self._refresh_resume_checkpoint_button()
        self._refresh_history()
        self._maybe_resume_wake_daemon()

    def _on_approval_requested(self, tool_name: str, args_json: str) -> None:
        self._pending_approval = True
        self._pending_tool_name = tool_name
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.enter_approval_wait(tool_name)
        play_sound_cue("approve")
        self.approval_status.setText(f"APPROVAL REQUIRED: {tool_name}")
        details_text = f"Tool: {tool_name}\n\nArguments:\n{args_json}"
        if tool_name == "execute_directory_organization":
            try:
                parsed_args = json.loads(args_json)
                plan_id = str(parsed_args.get("plan_id", ""))
                tx_store = self._rt.get("tx_store")
                if plan_id and tx_store is not None:
                    tx = tx_store.load(plan_id)
                    cats = ", ".join(f"{k}: {v}" for k, v in (tx.summary.get("categories") or {}).items())
                    sample = "\n".join(
                        f"  • {Path(op.source).name}  →  {op.category}/{Path(op.destination).name}"
                        for op in tx.operations[:20]
                    )
                    more = f"\n  … (+{len(tx.operations) - 20} more)" if len(tx.operations) > 20 else ""
                    details_text = (
                        f"BULK DIRECTORY ORGANIZATION — DRY-RUN PLAN ({plan_id})\n"
                        f"Target folder: {tx.root_dir}\n"
                        f"Planned moves: {len(tx.operations)} (SHA-256 verified, full rollback available)\n"
                        f"Categories: {cats}\n"
                        f"Conflicts safely renamed: {tx.summary.get('conflicts_resolved', 0)} | "
                        f"Exact duplicates preserved: {len(tx.duplicates)} | "
                        f"Ambiguous (-> Other): {len(tx.ambiguous)} | "
                        f"Skipped (hidden/partial/dirs): {len(tx.skipped)}\n\n"
                        f"Preview:\n{sample}{more}"
                    )
            except Exception:
                pass
        self.approval_details.setPlainText(details_text)
        self.approve_btn.setEnabled(True)
        self.always_allow_btn.setEnabled(True)
        self.deny_btn.setEnabled(True)
        if len(self._nav_buttons) > 1:
            self._nav_buttons[1].setText("Approvals (1)")
        self._navigate_to(1)
        self.hud.set_voice_state("approval", f"Allow {tool_name}?")
        if self.speaker.enabled:
            self.speaker.speak(
                f"Approval required to run {tool_name.replace('_', ' ')}. "
                "Click approve or deny, or click talk and say approve."
            )

    def _on_always_allow_clicked(self) -> None:
        if self._pending_tool_name:
            self._rt["permissions"].trust_tool(self._pending_tool_name)
        self._resolve_approval(True)

    def _resolve_approval(self, approved: bool) -> None:
        if not self._pending_approval:
            return
        self._pending_approval = False
        self._pending_tool_name = ""
        self.speaker.stop()
        label = "APPROVED" if approved else "DENIED"
        self.approval_log.append(f"[{label}] {self.approval_status.text()}")
        self.approval_status.setText("No pending approval requests.")
        self.approval_details.clear()
        self.approve_btn.setEnabled(False)
        self.always_allow_btn.setEnabled(False)
        self.deny_btn.setEnabled(False)
        if len(self._nav_buttons) > 1:
            self._nav_buttons[1].setText("Approvals")
        self._navigate_to(0)
        self.hud.set_voice_state("thinking", f"Action {label.lower()}.")
        handoff: HandoffController | None = self._rt.get("handoff")
        if handoff is not None:
            handoff.exit_approval_wait()
        self.approval_bridge.resolve(approved)

    def _on_approval_mode_changed(self, label: str) -> None:
        mapping: dict[str, ApprovalMode] = {
            "Balanced": "balanced",
            "Standard": "standard",
            "Autonomous": "autonomous",
            "Auto-Approve": "auto",
            "Assisted": "assisted",
            "Strict": "strict",
        }
        mode: ApprovalMode = mapping.get(label, "balanced")
        self._approval_mode = mode
        self._rt["permissions"].set_mode(mode)
        self._refresh_settings_info()

    def _on_quick_model_changed(self, model_name: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        cleaned = model_name.strip()
        if not cleaned or cleaned == self._rt.get("model"):
            return
        self._init_runtime(
            model=cleaned,
            base_url=self._rt.get("base_url"),
            workspace=self._rt.get("workspace"),
        )
        self.model_combo.setCurrentText(cleaned)
        self.status_label.setText(f"Ready • Model: {cleaned}")
        self._refresh_settings_info()
        self._warm_up_model_async()

    def _refresh_history(self) -> None:
        tasks = self._rt["store"].get_recent_tasks(limit=30)
        self.history_table.setRowCount(len(tasks))
        for row_idx, task in enumerate(tasks):
            values = [
                str(task["id"]),
                str(task["status"]),
                str(task["model"]),
                str(task["total_steps"]),
                str(task["duration_ms"]),
                str(task["goal"]),
            ]
            for col_idx, val in enumerate(values):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() ^ Qt.ItemFlag.ItemIsEditable)
                self.history_table.setItem(row_idx, col_idx, item)

    def _on_history_selected(self) -> None:
        rows = self.history_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.history_table.item(rows[0].row(), 0)
        if item is None:
            return
        task_id = int(item.text())
        events = self._rt["store"].get_task_events(task_id)
        if not events:
            self.history_events_view.setPlainText("No tool events recorded for this task.")
            return
        lines = []
        for ev in events:
            status = "OK" if ev["ok"] else "ERROR"
            lines.append(
                f"Step {ev['step_number']} | {ev['tool_name']} | "
                f"risk={ev['risk_level']} | decision={ev['decision']} | "
                f"{status} ({ev['duration_ms']}ms)\n"
                f"  args: {ev['arguments_json']}\n"
                f"  result: {ev['result_json']}\n"
            )
        self.history_events_view.setPlainText("\n".join(lines))

    def _refresh_memory_table(self) -> None:
        cat = self.mem_category_combo.currentText()
        records = self._rt["memory"].personal.list_records(
            category=None if cat == "all" else cat,
            limit=300,
        )
        self._populate_memory_rows(
            [(r.memory_id, r.category, r.classification, r.status, r.title, r.content) for r in records]
        )
        self.mem_summary_label.setText(f"Showing {len(records)} local memory records")

    def _on_test_memory_retrieval(self) -> None:
        query = self.mem_query_input.text().strip()
        if not query:
            self._refresh_memory_table()
            return
        hits = self._rt["memory"].retrieve_relevant(query, top_k=8)
        self._populate_memory_rows(
            [
                (
                    h.record.memory_id,
                    h.record.category,
                    f"{h.record.classification} ({h.score})",
                    h.matched_via,
                    h.record.title,
                    h.record.content,
                )
                for h in hits
            ]
        )
        self.mem_summary_label.setText(f"Retrieved {len(hits)} relevant memories for '{query}'")

    def _populate_memory_rows(self, rows: list[tuple[str, str, str, str, str, str]]) -> None:
        self.memory_table.setRowCount(len(rows))
        for r_idx, vals in enumerate(rows):
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() ^ Qt.ItemFlag.ItemIsEditable)
                self.memory_table.setItem(r_idx, c_idx, item)

    def _selected_memory_id(self) -> str | None:
        rows = self.memory_table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.memory_table.item(rows[0].row(), 0)
        return item.text() if item is not None else None

    def _on_confirm_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id:
            return
        self._rt["memory"].personal.confirm_memory(mem_id)
        self._refresh_memory_table()

    def _on_delete_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id:
            return
        self._rt["memory"].delete(mem_id)
        self._refresh_memory_table()

    def _on_export_memories(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Personal Memory",
            "rivo_personal_memory.json",
            "JSON Files (*.json)",
        )
        if not path:
            return
        bundle = self._rt["memory"].personal.export_json_bundle(include_restricted=False)
        Path(path).write_text(bundle, encoding="utf-8")
        QMessageBox.information(self, "Export Complete", f"Exported personal memory to {path}")

    def _refresh_personal_voice_view(self) -> None:
        pv = self._rt.get("personal_voice")
        if pv is None or not hasattr(self, "pv_table"):
            return
        prof = pv.profile
        corpus = prof.get("corpus_summary") or {}
        metrics = prof.get("measured_metrics") or {}
        lang = metrics.get("language_distribution_pct") or {}
        self.pv_stats_label.setText(
            f"Private Vault Corpus: {corpus.get('conversations', 0):,} conversations • "
            f"{corpus.get('active_interactions', 0):,} active turns ({corpus.get('excluded_interactions', 0)} excluded) | "
            f"Languages: {lang.get('english', 0)}% EN, {lang.get('arabic', 0)}% AR, {lang.get('mixed_or_arabizi', 0)}% Mixed | "
            f"Median prompt: {metrics.get('median_user_words', 0)} words • Short direct: {metrics.get('short_direct_messages_pct', 0)}%"
        )
        ctx = self.pv_context_combo.currentText()
        rows = pv.store.list_interactions(limit=80, context=None if ctx == "all" else ctx)
        self._populate_pv_rows(rows)

    def _populate_pv_rows(self, rows: list[dict[str, Any]]) -> None:
        self.pv_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            vals = [
                str(row.get("id", "")),
                str(row.get("context", "")),
                str(row.get("language_mix", "")),
                str(row.get("message_type", "")),
                str(row.get("created_at", ""))[:10],
                " ".join(str(row.get("user_text", "")).split())[:180],
            ]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() ^ Qt.ItemFlag.ItemIsEditable)
                self.pv_table.setItem(r_idx, c_idx, item)

    def _on_search_personal_voice(self) -> None:
        pv = self._rt.get("personal_voice")
        if pv is None:
            return
        q = self.pv_search_input.text().strip()
        if not q:
            self._refresh_personal_voice_view()
            return
        ctx = self.pv_context_combo.currentText()
        hits = pv.store.search_interactions(q, context=None if ctx == "all" else ctx, limit=30)
        self._populate_pv_rows(hits)

    def _on_toggle_pv_learning(self, enabled: bool) -> None:
        pv = self._rt.get("personal_voice")
        if pv is not None:
            pv.learning_enabled = bool(enabled)

    def _on_exclude_pv_example(self) -> None:
        pv = self._rt.get("personal_voice")
        if pv is None:
            return
        rows = self.pv_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.pv_table.item(rows[0].row(), 0)
        if item is None:
            return
        pv.store.set_excluded(int(item.text()), True)
        pv.refresh_profile()
        self._refresh_personal_voice_view()

    def _on_reanalyze_pv_profile(self) -> None:
        pv = self._rt.get("personal_voice")
        if pv is None:
            return
        pv.refresh_profile()
        self._refresh_personal_voice_view()
        QMessageBox.information(self, "Personal Voice Updated", "Re-analyzed local style profile from active examples.")

    def _on_export_sft_dataset(self) -> None:
        pv = self._rt.get("personal_voice")
        vault = self._rt.get("vault")
        if pv is None or vault is None:
            return
        summary = export_sft_dataset(pv.store, vault.sft_dir)
        QMessageBox.information(
            self,
            "SFT Dataset Exported (Private Vault)",
            f"Exported {summary['train_examples']} train + {summary['valid_examples']} valid ChatML JSONL examples\n"
            f"into isolated vault: {vault.sft_dir} (chmod 700/600, outside Git).",
        )

    def _on_rebuild_personal_model(self) -> None:
        pv = self._rt.get("personal_voice")
        vault = self._rt.get("vault")
        if pv is None or vault is None:
            return
        pv.refresh_profile()
        res = build_personalized_ollama_model(pv.profile, vault.modelfile_path)
        if res.get("ok"):
            QMessageBox.information(
                self,
                "rivo-personal Updated",
                f"Local Ollama model '{res['model_name']}' built from {res['base_model']}.\n"
                "Select 'rivo-personal' from the Model dropdown anytime.",
            )
        else:
            QMessageBox.warning(self, "Model Build Failed", str(res.get("error", "Unknown error")))

    def _on_apply_settings(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.warning(self, "Task Running", "Wait for the current task to finish.")
            return
        self._init_runtime(
            model=self.model_combo.currentText().strip() or "qwen3.5:4b",
            base_url=self.url_input.text().strip() or "http://localhost:11434",
            workspace=Path(self.workspace_input.text().strip() or "workspace"),
        )
        mr = self._rt.get("model_router")
        if mr is not None:
            mr.mode = "auto" if self.routing_combo.currentIndex() == 1 else "pinned"
        self._auto_send_voice = self.hands_free_checkbox.isChecked()
        new_locale = self.locale_combo.currentText().strip() or "en-US"
        locale_changed = new_locale != self.recognizer.locale
        self.recognizer.locale = new_locale
        self._run_in_background = self.background_checkbox.isChecked()
        self._always_on_voice = self.always_on_checkbox.isChecked()
        self._background_wake_only = self.bg_wake_only_checkbox.isChecked()
        self._require_wake_prefix = self.wake_prefix_checkbox.isChecked()
        self.wake_daemon.require_prefix = self._require_wake_prefix
        new_wake = self.wake_checkbox.isChecked() or self._always_on_voice
        self.speaker.configure(
            enabled=self.tts_checkbox.isChecked(),
            voice=self.voice_combo.currentText(),
            rate_wpm=self.rate_spin.value(),
        )
        self._prefs_store.save(
            {
                "run_in_background": self._run_in_background,
                "always_on_voice": self._always_on_voice,
                "background_wake_only": self._background_wake_only,
                "wake_word_enabled": new_wake,
                "require_wake_prefix": self._require_wake_prefix,
                "tts_enabled": self.speaker.enabled,
                "hands_free": self._auto_send_voice,
                "locale": self.recognizer.locale,
                "voice": self.speaker.voice,
                "rate_wpm": self.speaker.rate_wpm,
            }
        )
        if self._tray_bg_action is not None:
            self._tray_bg_action.setChecked(self._run_in_background)
        if self._tray_wake_action is not None:
            self._tray_wake_action.setChecked(self._always_on_voice)

        self.wake_daemon.set_mode("open" if self._always_on_voice else "wake")
        if new_wake != self._wake_enabled:
            self._set_wake_enabled(new_wake)
        elif new_wake and locale_changed and os.getenv("QT_QPA_PLATFORM") != "offscreen":
            self.wake_daemon.restart()
        self._sync_wake_indicators()

        # Optional macOS LaunchAgent for starting silently in background at login
        want_login = self.login_checkbox.isChecked()
        if want_login != is_launch_at_login_enabled():
            try:
                set_launch_at_login(want_login)
            except Exception as exc:
                self.login_checkbox.setChecked(is_launch_at_login_enabled())
                QMessageBox.warning(self, "Launch at Login", str(exc))

        self.mute_btn.setText("Voice: On" if self.speaker.enabled else "Voice: Muted")
        self.hud.set_muted(not self.speaker.enabled)
        self.quick_model_combo.blockSignals(True)
        self.quick_model_combo.setCurrentText(self._rt["model"])
        self.quick_model_combo.blockSignals(False)
        self.status_label.setText(f"Ready • Model: {self._rt['model']}")
        self._refresh_settings_info()
        self._warm_up_model_async()
        QMessageBox.information(self, "Settings Applied", "Runtime & voice settings updated.")

    def _on_index_docs(self) -> None:
        stats = self._rt["kb"].index_directory(self._rt["workspace"])
        self._refresh_settings_info()
        QMessageBox.information(
            self,
            "RAG Index Updated",
            f"Indexed {stats['files_indexed']} files ({stats['chunks_indexed']} chunks).",
        )

    def _on_check_voice_readiness(self) -> None:
        status = self.recognizer.check_status()
        pretty = json.dumps(status, indent=2)
        QMessageBox.information(self, "Voice Readiness (macOS Speech)", pretty)

    def _refresh_settings_info(self) -> None:
        tools = self._rt["registry"].list_tools()
        rag_stats = self._rt["kb"].stats()
        memories = self._rt["memory"].list_all(limit=20)
        perms: PermissionChecker = self._rt["permissions"]
        trusted = perms.trusted_tools()
        vault = self._rt.get("vault")
        vault_line = (
            f"Private Vault: {vault.root} ({vault.status()['permissions']} • outside Git repo)"
            if vault is not None
            else ""
        )
        lines = [
            f"Workspace: {self._rt['workspace'].resolve()}",
            f"Audit DB:  {self._rt['db_path'].resolve()}",
            *( [vault_line] if vault_line else [] ),
            f"Approvals: mode={perms.mode} | Session-trusted: {', '.join(trusted) if trusted else 'none'}",
            f"Voice STT: macOS Speech ({self.recognizer.locale}) | Hands-Free: {self._auto_send_voice}",
            f"Voice Wake: {'Enabled (' + self._wake_state + ')' if self._wake_enabled else 'Disabled'} | Background Menu Bar: {self._run_in_background} | Launch at Login: {is_launch_at_login_enabled()}",
            f"Voice TTS: {self.speaker.voice} @ {self.speaker.rate_wpm} wpm (Enabled: {self.speaker.enabled})",
            f"RAG Index: {rag_stats['documents']} documents, {rag_stats['chunks']} chunks",
            f"Registered Tools ({len(tools)}): {', '.join(tools)}",
            "",
            f"Stored Memories ({len(memories)}):",
        ]
        for mem in memories:
            lines.append(f"  - [{mem['category']}] {mem['key']}: {mem['value']}")
        self.settings_info.setPlainText("\n".join(lines))

    def changeEvent(self, event: Any) -> None:
        super().changeEvent(event)
        if (
            event is not None
            and event.type() == QEvent.Type.ActivationChange
            and self.isActiveWindow()
            and not getattr(self, "_screen_perms_ready", False)
        ):
            self._refresh_screen_permission_badge()

    def closeEvent(self, event: Any) -> None:
        # Minimize to macOS menu bar & keep 'Hey Rivo' listening in background unless explicitly quitting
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
            if not self._bg_notice_shown:
                self._bg_notice_shown = True
                self._tray_icon.showMessage(
                    "Rivo is running in the background",
                    'Say "Hey Rivo" anytime to wake it, or click the Rivo menu bar icon to open/quit.',
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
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


class _AppQuitFilter(QObject):
    """Distinguish macOS Cmd+Q / AppleEvent Quit from clicking the window red X button."""

    def __init__(self, window: "RivoMainWindow") -> None:
        super().__init__(window)
        self._window = window

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit:
            self._window._force_quit = True
        return False


def launch_desktop_ui(*, hud_only: bool = False, background: bool = False) -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(load_app_icon())
    app.setStyleSheet(RIVO_STYLESHEET)
    window = RivoMainWindow(
        show_hud=(not background),
        start_in_background=background,
    )
    quit_filter = _AppQuitFilter(window)
    app.installEventFilter(quit_filter)
    if not hud_only and not background:
        window.show()
    sys.exit(app.exec())
