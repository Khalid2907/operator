"""Expandable right-hand Activity Panel showing live objective, plan, tools, verification & recovery."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.ui.components import StatusBadge
from app.ui.theme import RivoTokens, get_palette


class ActivityPanel(QFrame):
    """Structured real-time agent activity inspector (collapsible without cluttering chat)."""

    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, theme: str = "dark") -> None:
        super().__init__(parent)
        self.setObjectName("activityPanel")
        self.setMinimumWidth(310)
        self.setMaximumWidth(420)
        self._theme = theme

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("ACTIVITY")
        title.setStyleSheet(
            f"font-size: 10.5px; font-weight: 700; letter-spacing: 1px; color: {RivoTokens.TEXT_MUTED};"
        )
        self.status_badge = StatusBadge("ready", "Idle")
        close_btn = QPushButton("Hide")
        close_btn.setObjectName("ghostBtn")
        close_btn.clicked.connect(self.close_requested.emit)
        hdr.addWidget(title)
        hdr.addSpacing(6)
        hdr.addWidget(self.status_badge)
        hdr.addStretch()
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        # Objective card
        obj_card = QFrame()
        obj_card.setObjectName("subtleCard")
        oc_lay = QVBoxLayout(obj_card)
        oc_lay.setContentsMargins(11, 9, 11, 9)
        oc_lay.setSpacing(3)
        lbl_o = QLabel("CURRENT OBJECTIVE")
        lbl_o.setStyleSheet(f"font-size: 9.5px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.objective_lbl = QLabel("No active task — ask Rivo to inspect files, organize folders, or control apps.")
        self.objective_lbl.setWordWrap(True)
        self.objective_lbl.setStyleSheet("font-size: 12.5px; font-weight: 500;")
        self.active_tool_lbl = QLabel("")
        self.active_tool_lbl.setVisible(False)
        self.active_tool_lbl.setStyleSheet(
            f"font-size: 11.5px; color: {RivoTokens.FLOW_CYAN}; font-family: {RivoTokens.FONT_MONO};"
        )
        oc_lay.addWidget(lbl_o)
        oc_lay.addWidget(self.objective_lbl)
        oc_lay.addWidget(self.active_tool_lbl)
        root.addWidget(obj_card)

        # Scrollable live cards
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 2, 0)
        self._body_lay.setSpacing(10)

        # 1. Execution Plan card
        self.plan_card = QFrame()
        self.plan_card.setObjectName("subtleCard")
        self.plan_card.setVisible(False)
        pl = QVBoxLayout(self.plan_card)
        pl.setContentsMargins(11, 9, 11, 9)
        pl.setSpacing(5)
        self.plan_hdr = QLabel("EXECUTION PLAN")
        self.plan_hdr.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.DEEP_FOCUS_LIGHT};")
        self.plan_steps_lay = QVBoxLayout()
        self.plan_steps_lay.setSpacing(4)
        pl.addWidget(self.plan_hdr)
        pl.addLayout(self.plan_steps_lay)
        self._body_lay.addWidget(self.plan_card)

        # 2. Verification & Telemetry summary card
        self.ver_card = QFrame()
        self.ver_card.setObjectName("subtleCard")
        self.ver_card.setVisible(False)
        vl = QVBoxLayout(self.ver_card)
        vl.setContentsMargins(11, 9, 11, 9)
        vl.setSpacing(3)
        vh = QLabel("VERIFICATION & TELEMETRY")
        vh.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.SIGNAL_MINT_BRIGHT};")
        self.ver_lbl = QLabel("")
        self.ver_lbl.setWordWrap(True)
        self.ver_lbl.setStyleSheet("font-size: 12px;")
        self.metrics_lbl = QLabel("")
        self.metrics_lbl.setWordWrap(True)
        self.metrics_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED}; font-family: {RivoTokens.FONT_MONO};")
        vl.addWidget(vh)
        vl.addWidget(self.ver_lbl)
        vl.addWidget(self.metrics_lbl)
        self._body_lay.addWidget(self.ver_card)

        # 3. Tool Activity & Observations feed
        feed_hdr = QLabel("LIVE TOOL EXECUTION & OBSERVATIONS")
        feed_hdr.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self._body_lay.addWidget(feed_hdr)

        self.feed_container = QVBoxLayout()
        self.feed_container.setSpacing(6)
        self._body_lay.addLayout(self.feed_container)
        self._body_lay.addStretch()

        scroll.setWidget(self._body)
        root.addWidget(scroll, stretch=1)

    def apply_theme(self, theme: str) -> None:
        self._theme = theme

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()

    def begin_task(self, objective: str) -> None:
        self.status_badge.set_status("running", "Running")
        self.objective_lbl.setText(objective.strip())
        self.active_tool_lbl.setVisible(False)
        self.plan_card.setVisible(False)
        self.ver_card.setVisible(False)
        self.metrics_lbl.setText("")
        self._clear_layout(self.plan_steps_lay)
        self._clear_layout(self.feed_container)

    def set_status(self, status: str, label: str | None = None) -> None:
        self.status_badge.set_status(status, label)
        if status in {"completed", "failed", "cancelled", "ready"}:
            self.active_tool_lbl.setVisible(False)

    def update_plan_progress(self, event: dict[str, Any]) -> None:
        steps = event.get("steps") or []
        if not steps:
            return
        self.plan_card.setVisible(True)
        self.plan_hdr.setText(f"EXECUTION PLAN ({event.get('completed', 0)}/{event.get('total', len(steps))})")
        self._clear_layout(self.plan_steps_lay)
        for s in steps:
            st = str(s.get("status", "pending"))
            icon = {
                "verified": "●",
                "completed": "◐",
                "failed": "✕",
                "blocked": "⊘",
                "in_progress": "▶",
                "ready": "◌",
            }.get(st, "○")
            col = {
                "verified": RivoTokens.SIGNAL_MINT_BRIGHT,
                "completed": RivoTokens.FLOW_CYAN_LIGHT,
                "failed": RivoTokens.SIGNAL_ROSE_LIGHT,
                "blocked": RivoTokens.SIGNAL_AMBER_LIGHT if hasattr(RivoTokens, "SIGNAL_AMBER_LIGHT") else "#F59E0B",
                "in_progress": RivoTokens.FLOW_CYAN_LIGHT,
                "ready": RivoTokens.TEXT_SECONDARY,
            }.get(st, RivoTokens.TEXT_MUTED)
            ev = str(s.get("evidence") or "").strip()
            ev_part = f"<br><span style='color:{RivoTokens.TEXT_MUTED}; font-size:10.5px;'>{ev[:110]}</span>" if ev else ""
            lbl = QLabel(f"<span style='color:{col}; font-weight:700;'>{icon}</span> [{st}] {s.get('action', '')}{ev_part}")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 12px;")
            self.plan_steps_lay.addWidget(lbl)

    def add_tool_call(self, step: int, tool: str, args: dict[str, Any]) -> None:
        self.active_tool_lbl.setText(f"▶ Step {step}: {tool}")
        self.active_tool_lbl.setVisible(True)
        card = QFrame()
        card.setObjectName("subtleCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        h = QHBoxLayout()
        step_lbl = QLabel(f"Step {step}")
        step_lbl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {RivoTokens.TEXT_MUTED};")
        badge = StatusBadge("running", "Running")
        h.addWidget(step_lbl)
        h.addStretch()
        h.addWidget(badge)
        lay.addLayout(h)

        lbl = QLabel(tool)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"font-size: 12px; font-weight: 600; font-family: {RivoTokens.FONT_MONO};")
        lay.addWidget(lbl)

        args_txt = json.dumps(args, ensure_ascii=False)
        if len(args_txt) > 140:
            args_txt = args_txt[:137] + "…"
        a_lbl = QLabel(args_txt)
        a_lbl.setWordWrap(True)
        a_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED}; font-family: {RivoTokens.FONT_MONO};")
        lay.addWidget(a_lbl)

        res_lbl = QLabel("")
        res_lbl.setWordWrap(True)
        res_lbl.setVisible(False)
        res_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_SECONDARY}; font-family: {RivoTokens.FONT_MONO};")
        lay.addWidget(res_lbl)

        card.setProperty("toolName", tool)
        card.setProperty("badgeRef", badge)
        card.setProperty("resLblRef", res_lbl)
        self.feed_container.addWidget(card)

    def update_tool_result(self, tool: str, outcome: dict[str, Any]) -> None:
        ok = bool(outcome.get("ok"))
        verified = bool(outcome.get("verified"))
        ver_req = bool(outcome.get("verification_required"))
        ms = int(outcome.get("duration_ms", 0))
        decision = str(outcome.get("decision") or "")
        evidence = str(outcome.get("evidence") or "")

        # Update the latest matching tool card in-place — NEVER show green verified for unverified side effects!
        for i in range(self.feed_container.count() - 1, -1, -1):
            item = self.feed_container.itemAt(i)
            w = item.widget() if item is not None else None
            if w is not None and w.property("toolName") == tool:
                badge: StatusBadge = w.property("badgeRef")
                res_lbl: QLabel = w.property("resLblRef")
                if not ok:
                    st_key = "blocked" if decision in {"user_denied", "policy_blocked"} else "failed"
                    badge.set_status(st_key, f"{'Blocked' if st_key == 'blocked' else 'Error'} · {ms}ms")
                elif ver_req and not verified:
                    badge.set_status("unverified", f"Unverified · {ms}ms")
                elif verified:
                    badge.set_status("verified", f"Verified · {ms}ms")
                else:
                    badge.set_status("completed", f"OK · {ms}ms")
                payload = outcome.get("result") if ok else outcome.get("error")
                preview = json.dumps(payload, ensure_ascii=False, default=str) if isinstance(payload, (dict, list)) else str(payload)
                if len(preview) > 220:
                    preview = preview[:217] + "…"
                prefix_parts = []
                if decision:
                    prefix_parts.append(f"[{decision}]")
                if evidence:
                    prefix_parts.append(f"evidence: {evidence[:120]}")
                if prefix_parts:
                    preview = f"{' · '.join(prefix_parts)}\n{preview}"
                res_lbl.setText(preview)
                res_lbl.setVisible(True)
                return

    def add_recovery(self, event: dict[str, Any]) -> None:
        p = get_palette(self._theme)
        card = QFrame()
        card.setStyleSheet(
            f"background-color: rgba(245, 158, 11, 0.10); border: 1px solid {p.amber}; border-radius: 9px;"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 7, 10, 7)
        lbl = QLabel(
            f"<b>Recovery #{event.get('attempt', 1)}</b> · {event.get('tool', '')} ({event.get('error_type', '')})<br>"
            f"{event.get('hint', '')}"
        )
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"font-size: 11.5px; color: {p.amber_light};")
        lay.addWidget(lbl)
        self.feed_container.addWidget(card)

    def set_verification(self, event: dict[str, Any]) -> None:
        self.ver_card.setVisible(True)
        ver_n = int(event.get("verified_actions", 0))
        unver_n = int(event.get("unverified_actions", 0))
        fail_n = int(event.get("failed_actions", 0))
        blk_n = int(event.get("blocked_actions", 0))
        rec_n = int(event.get("recovery_attempts", 0))
        status = str(event.get("status") or ("completed" if event.get("all_verified") else "partial"))
        warn = str(event.get("warning") or "").strip()
        line = (
            f"Status: {status} · Verified: {ver_n} · Unverified: {unver_n} · "
            f"Failed: {fail_n} · Blocked: {blk_n} · Recoveries: {rec_n}"
        )
        if warn:
            line += f"\nWarning: {warn}"
        self.ver_lbl.setText(line)

    def set_metrics(self, event: dict[str, Any]) -> None:
        self.ver_card.setVisible(True)
        self.metrics_lbl.setText(
            f"Model: {event.get('model', '')} · Routed {event.get('tools_routed', 0)}/{event.get('tools_total', 0)} tools · "
            f"{int(event.get('prompt_tokens', 0)):,} in / {int(event.get('eval_tokens', 0)):,} out · "
            f"{event.get('tokens_per_sec', 0)} tok/s · {int(event.get('duration_ms', 0)):,}ms"
        )
