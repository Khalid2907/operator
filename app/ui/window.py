import html
import json
import sys
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.main import build_runtime
from app.security.permissions import PermissionChecker
from app.ui.markdown_render import markdown_to_html

DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #111318;
    color: #e6eaf2;
    font-family: "SF Pro Text", "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #262b36;
    border-radius: 8px;
    background-color: #161922;
}
QTabBar::tab {
    background: #1b1f2a;
    color: #9aa4b8;
    padding: 8px 18px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    min-width: 105px;
}
QTabBar::tab:selected {
    background: #252b3b;
    color: #ffffff;
    font-weight: 600;
}
QTextEdit, QLineEdit, QComboBox, QTableWidget {
    background-color: #0d0f14;
    border: 1px solid #2a3040;
    border-radius: 8px;
    padding: 8px;
    color: #e6eaf2;
}
QTableWidget {
    alternate-background-color: #141822;
    gridline-color: #232938;
}
QTableWidget::item {
    padding: 6px 8px;
}
QPushButton {
    background-color: #3b82f6;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 8px 16px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2563eb;
}
QPushButton:disabled {
    background-color: #2a3040;
    color: #6b7280;
}
QPushButton#dangerBtn {
    background-color: #dc2626;
}
QPushButton#dangerBtn:hover {
    background-color: #b91c1c;
}
QPushButton#secondaryBtn {
    background-color: #252b3b;
}
QPushButton#secondaryBtn:hover {
    background-color: #323a4f;
}
QHeaderView::section {
    background-color: #1b1f2a;
    color: #cbd5e1;
    padding: 8px;
    border: none;
    border-bottom: 1px solid #2a3040;
    font-weight: 600;
}
"""


def _format_monitor_result(outcome: dict[str, Any]) -> str:
    """Render a tool outcome cleanly for the Execution Monitor (no giant single-line JSON)."""
    result = outcome.get("result") if outcome.get("ok") else outcome.get("error")
    if isinstance(result, dict):
        # Compact summary if it holds a large list (e.g. scan_wifi_networks)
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


class OperatorMainWindow(QMainWindow):
    """OPERATOR v1.0 PySide6 Desktop Control Center."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("OPERATOR v1.0 — Local AI Agent Control Center")
        self.resize(1120, 740)

        self.approval_bridge = ApprovalBridge()
        self.approval_bridge.approval_requested.connect(self._on_approval_requested)

        self._worker: AgentWorker | None = None
        self._rt: dict[str, Any] = {}
        self._init_runtime()
        self._build_ui()
        self._refresh_history()
        self._refresh_settings_info()

    def _init_runtime(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        workspace: Path | None = None,
    ) -> None:
        self._close_runtime()
        permissions = PermissionChecker(
            approval_handler=self.approval_bridge.request_from_worker
        )
        self._rt = build_runtime(
            model=model,
            base_url=base_url,
            workspace=workspace,
            permissions=permissions,
            on_event=self._handle_agent_event_from_worker,
        )

    def _close_runtime(self) -> None:
        for key in ("store", "memory", "kb"):
            obj = self._rt.get(key)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass

    def _handle_agent_event_from_worker(self, event: dict[str, Any]) -> None:
        if self._worker is not None:
            self._worker.event_emitted.emit(event)

    def _build_ui(self) -> None:
        central = QWidget()
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(14, 14, 14, 14)
        root_layout.setSpacing(10)

        # Header
        header = QHBoxLayout()
        title = QLabel("OPERATOR v1.0")
        title.setStyleSheet("font-size: 18px; font-weight: 700; color: #ffffff;")
        self.status_label = QLabel(f"Ready • Model: {self._rt['model']}")
        self.status_label.setStyleSheet("color: #60a5fa; font-weight: 500;")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.status_label)
        root_layout.addLayout(header)

        # Main tabs matching the v1.0 specification
        self.tabs = QTabWidget()
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.addTab(self._build_workspace_tab(), "Workspace")
        self.tabs.addTab(self._build_approval_tab(), "Approval Center")
        self.tabs.addTab(self._build_history_tab(), "Task History")
        self.tabs.addTab(self._build_settings_tab(), "Settings & RAG")
        root_layout.addWidget(self.tabs)

        self.setCentralWidget(central)

    def _build_workspace_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: Chat transcript
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("Agent Workspace"))
        self.chat_view = QTextEdit()
        self.chat_view.setReadOnly(True)
        self.chat_view.setPlaceholderText("Enter a task below to start OPERATOR...")
        left_layout.addWidget(self.chat_view)

        # Right: Execution monitor (Plan + live tool events)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(QLabel("Execution Monitor (Plan & Tool Calls)"))
        self.monitor_view = QTextEdit()
        self.monitor_view.setReadOnly(True)
        self.monitor_view.setPlaceholderText("Execution plan and tool audit events appear here.")
        right_layout.addWidget(self.monitor_view)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([600, 480])
        layout.addWidget(splitter)

        # Input bar
        input_row = QHBoxLayout()
        self.prompt_input = QLineEdit()
        self.prompt_input.setPlaceholderText(
            "Ask OPERATOR to organize workspace files, research a URL, inspect macOS apps, or search your docs..."
        )
        self.prompt_input.returnPressed.connect(self._on_send_clicked)

        self.send_btn = QPushButton("Run Task")
        self.send_btn.clicked.connect(self._on_send_clicked)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setObjectName("secondaryBtn")
        self.clear_btn.clicked.connect(self._on_clear_clicked)

        input_row.addWidget(self.prompt_input)
        input_row.addWidget(self.send_btn)
        input_row.addWidget(self.clear_btn)
        layout.addLayout(input_row)
        return tab

    def _build_approval_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                "Sensitive operations require explicit human approval before Python executes them."
            )
        )

        self.approval_status = QLabel("No pending approval requests.")
        self.approval_status.setStyleSheet("font-weight: 600; color: #fbbf24;")
        layout.addWidget(self.approval_status)

        self.approval_details = QTextEdit()
        self.approval_details.setReadOnly(True)
        self.approval_details.setPlaceholderText("Pending tool name and arguments will appear here.")
        layout.addWidget(self.approval_details)

        btn_row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve Action")
        self.approve_btn.setEnabled(False)
        self.approve_btn.clicked.connect(lambda: self._resolve_approval(True))

        self.deny_btn = QPushButton("Deny Action")
        self.deny_btn.setObjectName("dangerBtn")
        self.deny_btn.setEnabled(False)
        self.deny_btn.clicked.connect(lambda: self._resolve_approval(False))

        btn_row.addWidget(self.approve_btn)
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

    def _build_settings_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        form = QFormLayout()
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.addItems(["qwen3.5:4b", "qwen3.5:9b", "qwen3.5:2b"])
        self.model_combo.setCurrentText(self._rt["model"])

        self.url_input = QLineEdit(self._rt["base_url"])
        self.workspace_input = QLineEdit(str(self._rt["workspace"]))

        form.addRow("Ollama Model:", self.model_combo)
        form.addRow("Ollama Base URL:", self.url_input)
        form.addRow("Workspace Folder:", self.workspace_input)
        layout.addLayout(form)

        actions = QHBoxLayout()
        apply_btn = QPushButton("Apply Settings")
        apply_btn.clicked.connect(self._on_apply_settings)

        index_btn = QPushButton("Re-Index Workspace Docs (RAG)")
        index_btn.setObjectName("secondaryBtn")
        index_btn.clicked.connect(self._on_index_docs)

        actions.addWidget(apply_btn)
        actions.addWidget(index_btn)
        actions.addStretch()
        layout.addLayout(actions)

        self.settings_info = QTextEdit()
        self.settings_info.setReadOnly(True)
        layout.addWidget(self.settings_info)
        return tab

    def _on_send_clicked(self) -> None:
        goal = self.prompt_input.text().strip()
        if not goal or (self._worker is not None and self._worker.isRunning()):
            return

        self.prompt_input.clear()
        safe_goal = html.escape(goal)
        self.chat_view.append(
            "<div style='background:#182032; border-left:3px solid #3b82f6; "
            "border-radius:6px; padding:8px 12px; margin:6px 0;'>"
            "<div style='font-size:11px; font-weight:700; color:#60a5fa; margin-bottom:2px;'>YOU</div>"
            f"<div style='color:#f8fafc;'>{safe_goal}</div>"
            "</div>"
        )
        self.monitor_view.append(
            "<div style='border-top:1px solid #262c3a; padding-top:8px; margin-top:8px;'>"
            f"<b style='color:#93c5fd;'>Task:</b> <span style='color:#f8fafc;'>{safe_goal}</span>"
            "</div>"
        )
        self.send_btn.setEnabled(False)
        self.status_label.setText(f"Running… • Model: {self._rt['model']}")

        self._worker = AgentWorker(self._rt["agent"], goal)
        self._worker.event_emitted.connect(self._on_agent_event)
        self._worker.finished_answer.connect(self._on_agent_finished)
        self._worker.failed.connect(self._on_agent_failed)
        self._worker.start()

    def _on_clear_clicked(self) -> None:
        self.chat_view.clear()
        self.monitor_view.clear()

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
            tool = html.escape(str(event.get("tool", "")))
            args_pretty = html.escape(json.dumps(event.get("args", {}), ensure_ascii=False))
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

    def _on_agent_finished(self, answer: str) -> None:
        rendered_html = markdown_to_html(answer)
        self.chat_view.append(
            "<div style='background:#141822; border:1px solid #252c3d; "
            "border-radius:8px; padding:10px 14px; margin:6px 0 12px 0;'>"
            "<div style='font-size:11px; font-weight:700; color:#34d399; margin-bottom:4px;'>OPERATOR</div>"
            f"{rendered_html}"
            "</div>"
        )
        self.send_btn.setEnabled(True)
        self.status_label.setText(f"Ready • Model: {self._rt['model']}")
        self._refresh_history()
        self._refresh_settings_info()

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
        self.status_label.setText(f"Error • Model: {self._rt['model']}")
        self._refresh_history()

    def _on_approval_requested(self, tool_name: str, args_json: str) -> None:
        self.approval_status.setText(f"APPROVAL REQUIRED: {tool_name}")
        self.approval_details.setPlainText(f"Tool: {tool_name}\n\nArguments:\n{args_json}")
        self.approve_btn.setEnabled(True)
        self.deny_btn.setEnabled(True)
        self.tabs.setCurrentIndex(1)

    def _resolve_approval(self, approved: bool) -> None:
        label = "APPROVED" if approved else "DENIED"
        self.approval_log.append(f"[{label}] {self.approval_status.text()}")
        self.approval_status.setText("No pending approval requests.")
        self.approval_details.clear()
        self.approve_btn.setEnabled(False)
        self.deny_btn.setEnabled(False)
        self.tabs.setCurrentIndex(0)
        self.approval_bridge.resolve(approved)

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

    def _on_apply_settings(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.warning(self, "Task Running", "Wait for the current task to finish.")
            return
        self._init_runtime(
            model=self.model_combo.currentText().strip() or "qwen3.5:4b",
            base_url=self.url_input.text().strip() or "http://localhost:11434",
            workspace=Path(self.workspace_input.text().strip() or "workspace"),
        )
        self.status_label.setText(f"Ready • Model: {self._rt['model']}")
        self._refresh_settings_info()
        QMessageBox.information(self, "Settings Applied", "Runtime updated successfully.")

    def _on_index_docs(self) -> None:
        stats = self._rt["kb"].index_directory(self._rt["workspace"])
        self._refresh_settings_info()
        QMessageBox.information(
            self,
            "RAG Index Updated",
            f"Indexed {stats['files_indexed']} files ({stats['chunks_indexed']} chunks).",
        )

    def _refresh_settings_info(self) -> None:
        tools = self._rt["registry"].list_tools()
        rag_stats = self._rt["kb"].stats()
        memories = self._rt["memory"].list_all(limit=20)
        lines = [
            f"Workspace: {self._rt['workspace'].resolve()}",
            f"Audit DB:  {self._rt['db_path'].resolve()}",
            f"RAG Index: {rag_stats['documents']} documents, {rag_stats['chunks']} chunks",
            f"Registered Tools ({len(tools)}): {', '.join(tools)}",
            "",
            f"Stored Memories ({len(memories)}):",
        ]
        for mem in memories:
            lines.append(f"  - [{mem['category']}] {mem['key']}: {mem['value']}")
        self.settings_info.setPlainText("\n".join(lines))

    def closeEvent(self, event: Any) -> None:
        self._close_runtime()
        super().closeEvent(event)


def launch_desktop_ui() -> None:
    app = QApplication(sys.argv)
    app.setStyleSheet(DARK_STYLESHEET)
    window = OperatorMainWindow()
    window.show()
    sys.exit(app.exec())
