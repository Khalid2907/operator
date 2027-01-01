"""Structured Task Management & Execution History View with Pause/Resume/Stop/Cancel controls."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.ui.components import StatusBadge
from app.ui.theme import RivoTokens


class TasksView(QWidget):
    """Real-time task execution console & SQLite workflow audit browser."""

    pause_requested = Signal()
    resume_requested = Signal()
    stop_requested = Signal()
    resume_interrupted_requested = Signal()

    def __init__(self, get_runtime: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_runtime = get_runtime
        self._status_filter = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Live Active Task Control Card
        active_card = QFrame()
        active_card.setObjectName("surfaceCard")
        ac = QVBoxLayout(active_card)
        ac.setContentsMargins(14, 12, 14, 12)
        ac.setSpacing(8)

        row1 = QHBoxLayout()
        lbl = QLabel("ACTIVE TASK")
        lbl.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.9px; color: {RivoTokens.TEXT_MUTED};")
        self.active_badge = StatusBadge("ready", "Idle")
        self.active_counts_lbl = QLabel("")
        self.active_counts_lbl.setStyleSheet(f"font-size: 11.5px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};")
        row1.addWidget(lbl)
        row1.addSpacing(6)
        row1.addWidget(self.active_badge)
        row1.addStretch()
        row1.addWidget(self.active_counts_lbl)
        ac.addLayout(row1)

        self.active_goal_lbl = QLabel("No task currently running.")
        self.active_goal_lbl.setWordWrap(True)
        self.active_goal_lbl.setStyleSheet("font-size: 13.5px; font-weight: 600;")
        ac.addWidget(self.active_goal_lbl)

        self.active_step_lbl = QLabel("")
        self.active_step_lbl.setVisible(False)
        self.active_step_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.FLOW_CYAN};")
        ac.addWidget(self.active_step_lbl)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(8)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("secondaryBtn")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.pause_requested.emit)

        self.resume_btn = QPushButton("Resume")
        self.resume_btn.setEnabled(False)
        self.resume_btn.clicked.connect(self.resume_requested.emit)

        self.stop_btn = QPushButton("Stop / Cancel")
        self.stop_btn.setObjectName("dangerBtn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_requested.emit)

        self.resume_cp_btn = QPushButton("Resume Last Interrupted Task")
        self.resume_cp_btn.setObjectName("secondaryBtn")
        self.resume_cp_btn.setVisible(False)
        self.resume_cp_btn.clicked.connect(self.resume_interrupted_requested.emit)

        ctrl_row.addWidget(self.pause_btn)
        ctrl_row.addWidget(self.resume_btn)
        ctrl_row.addWidget(self.stop_btn)
        ctrl_row.addWidget(self.resume_cp_btn)
        ctrl_row.addStretch()
        ac.addLayout(ctrl_row)
        root.addWidget(active_card)

        # Filter bar
        filt_row = QHBoxLayout()
        filt_row.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, text in (
            ("all", "All"),
            ("running", "Running"),
            ("completed", "Completed"),
            ("partial", "Partial"),
            ("blocked", "Blocked"),
            ("failed", "Failed"),
            ("cancelled", "Cancelled"),
            ("interrupted", "Interrupted"),
        ):
            b = QPushButton(text)
            b.setObjectName("chipBtn")
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.clicked.connect(lambda _c=False, k=key: self._set_filter(k))
            filt_row.addWidget(b)
            self._filter_btns[key] = b
        filt_row.addStretch()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("secondaryBtn")
        refresh_btn.clicked.connect(self.refresh)
        filt_row.addWidget(refresh_btn)
        root.addLayout(filt_row)

        # Split: Tasks Table (left) + Task Detail & Step Execution Log (right)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        self.table = QTableWidget(0, 6)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setHorizontalHeaderLabels(["ID", "Status", "Model", "Steps", "Duration", "Objective"])
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 48)
        self.table.setColumnWidth(1, 96)
        self.table.setColumnWidth(2, 108)
        self.table.setColumnWidth(3, 56)
        self.table.setColumnWidth(4, 84)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_row_selected)

        detail_card = QFrame()
        detail_card.setObjectName("surfaceCard")
        dl = QVBoxLayout(detail_card)
        dl.setContentsMargins(14, 12, 14, 12)
        dl.setSpacing(6)
        dh = QLabel("TASK DETAILS, STEPS & VERIFICATION")
        dh.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.detail_view = QTextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText("Select a task on the left to inspect its plan, tool executions, errors, and verification results.")
        self.detail_view.setStyleSheet(f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px;")
        dl.addWidget(dh)
        dl.addWidget(self.detail_view, stretch=1)

        splitter.addWidget(self.table)
        splitter.addWidget(detail_card)
        splitter.setSizes([560, 400])
        root.addWidget(splitter, stretch=1)

    def set_active_task_state(
        self,
        *,
        status: str,
        goal: str = "",
        step_text: str = "",
        counts_text: str = "",
    ) -> None:
        self.active_badge.set_status(status)
        if goal:
            self.active_goal_lbl.setText(goal)
        elif status in {"ready", "idle"}:
            self.active_goal_lbl.setText("No task currently running.")
        self.active_step_lbl.setText(step_text)
        self.active_step_lbl.setVisible(bool(step_text))
        self.active_counts_lbl.setText(counts_text)

        running = status in {"running", "waiting_approval"}
        paused = status == "paused"
        self.pause_btn.setEnabled(running)
        self.resume_btn.setEnabled(paused)
        self.stop_btn.setEnabled(running or paused)

    def _set_filter(self, key: str) -> None:
        self._status_filter = key
        for k, btn in self._filter_btns.items():
            btn.setChecked(k == key)
        self.refresh()

    def refresh(self) -> None:
        rt = self._get_runtime()
        store = rt.get("store") if rt else None
        if store is None:
            return

        cp = store.get_latest_resumable_checkpoint()
        self.resume_cp_btn.setVisible(cp is not None)
        if cp is not None:
            self.resume_cp_btn.setToolTip(f"Resume: {str(cp.get('goal', ''))[:100]}")

        tasks = store.get_recent_tasks(limit=60)
        if self._status_filter != "all":
            tasks = [t for t in tasks if str(t.get("status", "")).lower() == self._status_filter]

        self.table.setRowCount(len(tasks))
        for idx, t in enumerate(tasks):
            dur_ms = int(t.get("duration_ms", 0))
            dur_str = f"{dur_ms / 1000:.1f}s" if dur_ms >= 1000 else f"{dur_ms}ms"
            vals = [
                str(t["id"]),
                str(t["status"]),
                str(t["model"]),
                str(t["total_steps"]),
                dur_str,
                str(t["goal"]),
            ]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c in {0, 3, 4}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(idx, c, item)

    def _on_row_selected(self) -> None:
        rt = self._get_runtime()
        store = rt.get("store") if rt else None
        if store is None:
            return
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        id_item = self.table.item(rows[0].row(), 0)
        if id_item is None:
            return
        task_id = int(id_item.text())
        steps = store.get_task_steps(task_id)
        events = store.get_task_events(task_id)
        ok_n = sum(1 for e in events if e["ok"])
        err_n = sum(1 for e in events if not e["ok"])
        lines = [
            f"Task #{task_id}  ·  {len(events)} tool calls  ({ok_n} ok, {err_n} errors)",
            "=" * 64,
        ]
        if steps:
            lines.append("PLAN GRAPH & STEP EVIDENCE:")
            for s in steps:
                deps = f" (deps={','.join(s['dependencies'])})" if s.get("dependencies") else ""
                ev_txt = f" — {s['evidence']}" if s.get("evidence") else ""
                lines.append(
                    f"  {s['step_id']} [{s['status']}] {s['objective']}{deps} (attempts={s['attempts']}){ev_txt}"
                )
            lines.append("-" * 64)
        if not events:
            lines.append("No tool calls recorded for this task (direct response or fast-path).")
        for ev in events:
            rec = ev.get("receipt") or {}
            if not ev["ok"]:
                st = "BLOCKED" if ev["decision"] in {"user_denied", "policy_blocked"} else "ERROR"
            elif rec.get("verification_required") and not rec.get("verified"):
                st = "UNVERIFIED"
            elif rec.get("verified"):
                st = "VERIFIED"
            else:
                st = "OK"
            lines.append(
                f"Step {ev['step_number']} [{st}] {ev['tool_name']} ({ev['duration_ms']}ms • {ev['decision']})"
            )
            if rec.get("evidence"):
                lines.append(f"  evidence: {rec['evidence']}")
            lines.append(f"  args:   {ev['arguments_json']}")
            res_preview = str(ev["result_json"])
            if len(res_preview) > 360:
                res_preview = res_preview[:357] + "…"
            lines.append(f"  result: {res_preview}")
            lines.append("")
        self.detail_view.setPlainText("\n".join(lines))
