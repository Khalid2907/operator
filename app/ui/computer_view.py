"""Real-Time Computer Activity View — active app/window, browser state, real screenshot & action feed."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.computer.compatibility import get_compatibility_registry
from app.ui.components import StatusBadge
from app.ui.theme import RivoTokens


class ComputerActivityView(QWidget):
    """Live visualization of Rivo's actual computer-use state (never fabricated)."""

    grant_permissions_requested = Signal()
    take_control_requested = Signal()
    resume_control_requested = Signal()
    stop_control_requested = Signal()

    def __init__(self, get_runtime: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_runtime = get_runtime
        self._last_screenshot_abs: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Header & real actions (2 clean rows so badges/text never clip)
        hdr = QHBoxLayout()
        title = QLabel("Computer Activity")
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        sub = QLabel("Live macOS screen, window, browser & verified action state")
        sub.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        tcol.addWidget(title)
        tcol.addWidget(sub)

        self.refresh_btn = QPushButton("Refresh State")
        self.refresh_btn.setObjectName("secondaryBtn")
        self.refresh_btn.clicked.connect(self.refresh_live_state)

        self.capture_btn = QPushButton("Capture Real Screen")
        self.capture_btn.clicked.connect(self._on_capture_screen)

        self.take_control_btn = QPushButton("Pause / Take Control")
        self.take_control_btn.setObjectName("secondaryBtn")
        self.take_control_btn.clicked.connect(self.take_control_requested.emit)

        self.resume_control_btn = QPushButton("Resume")
        self.resume_control_btn.setObjectName("secondaryBtn")
        self.resume_control_btn.clicked.connect(self.resume_control_requested.emit)

        self.stop_control_btn = QPushButton("Stop")
        self.stop_control_btn.setObjectName("dangerBtn")
        self.stop_control_btn.clicked.connect(self.stop_control_requested.emit)

        hdr.addLayout(tcol)
        hdr.addStretch()
        hdr.addWidget(self.take_control_btn)
        hdr.addWidget(self.resume_control_btn)
        hdr.addWidget(self.stop_control_btn)
        hdr.addWidget(self.refresh_btn)
        hdr.addWidget(self.capture_btn)
        root.addLayout(hdr)

        perm_row = QHBoxLayout()
        perm_row.setSpacing(8)
        self.ax_badge = StatusBadge("pending", "Accessibility: —")
        self.sr_badge = StatusBadge("pending", "Screen: —")
        self.auto_badge = StatusBadge("pending", "Automation: —")
        self.perms_btn = QPushButton("Manage Permissions…")
        self.perms_btn.setObjectName("ghostBtn")
        self.perms_btn.clicked.connect(self.grant_permissions_requested.emit)
        perm_row.addWidget(self.ax_badge)
        perm_row.addWidget(self.sr_badge)
        perm_row.addWidget(self.auto_badge)
        perm_row.addWidget(self.perms_btn)
        perm_row.addStretch()
        root.addLayout(perm_row)

        # 4 real-time metric tiles (compact, calm)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.active_app_val = self._make_stat_card(grid, 0, 0, "ACTIVE APPLICATION", "—")
        self.active_win_val = self._make_stat_card(grid, 0, 1, "ACTIVE WINDOW", "—")
        self.browser_val = self._make_stat_card(grid, 0, 2, "BROWSER PAGE", "No active browser session")
        self.last_action_val = self._make_stat_card(grid, 0, 3, "LAST VERIFIED ACTION", "Idle")
        root.addLayout(grid)

        # Main split: Real Screenshot Preview (left) + Live OS Interaction Feed (right)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        shot_card = QFrame()
        shot_card.setObjectName("surfaceCard")
        sc_lay = QVBoxLayout(shot_card)
        sc_lay.setContentsMargins(14, 12, 14, 12)
        sc_lay.setSpacing(8)
        sh = QHBoxLayout()
        s_lbl = QLabel("LATEST REAL SCREENSHOT PREVIEW")
        s_lbl.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.shot_meta_lbl = QLabel("No screenshot captured yet in this session")
        self.shot_meta_lbl.setStyleSheet(f"font-size: 11px; color: {RivoTokens.TEXT_MUTED};")
        sh.addWidget(s_lbl)
        sh.addStretch()
        sh.addWidget(self.shot_meta_lbl)
        sc_lay.addLayout(sh)

        self.screenshot_lbl = QLabel(
            "Screenshots appear here automatically whenever Rivo captures your screen or browser,\n"
            "or click 'Capture Real Screen' above."
        )
        self.screenshot_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screenshot_lbl.setMinimumHeight(280)
        self.screenshot_lbl.setWordWrap(True)
        self.screenshot_lbl.setStyleSheet(
            f"background-color: {RivoTokens.BG_INSET}; border: 1px solid {RivoTokens.BORDER_SUBTLE}; "
            f"border-radius: 10px; color: {RivoTokens.TEXT_MUTED}; padding: 16px;"
        )
        sc_lay.addWidget(self.screenshot_lbl, stretch=1)

        feed_card = QFrame()
        feed_card.setObjectName("surfaceCard")
        fc_lay = QVBoxLayout(feed_card)
        fc_lay.setContentsMargins(14, 12, 14, 12)
        fc_lay.setSpacing(8)
        fh = QHBoxLayout()
        f_lbl = QLabel("LIVE INTERACTION & VERIFICATION FEED")
        f_lbl.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.ver_status_badge = StatusBadge("ready", "Ready")
        fh.addWidget(f_lbl)
        fh.addStretch()
        fh.addWidget(self.ver_status_badge)
        fc_lay.addLayout(fh)

        self.feed_list = QListWidget()
        self.feed_list.setStyleSheet(f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px;")
        fc_lay.addWidget(self.feed_list, stretch=1)

        splitter.addWidget(shot_card)
        splitter.addWidget(feed_card)
        splitter.setSizes([580, 380])
        root.addWidget(splitter, stretch=1)

    def _make_stat_card(self, grid: QGridLayout, r: int, c: int, heading: str, initial: str) -> QLabel:
        card = QFrame()
        card.setObjectName("subtleCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(3)
        h = QLabel(heading)
        h.setStyleSheet(f"font-size: 9.5px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        v = QLabel(initial)
        v.setWordWrap(True)
        v.setStyleSheet("font-size: 12.5px; font-weight: 600;")
        lay.addWidget(h)
        lay.addWidget(v)
        grid.addWidget(card, r, c)
        return v

    def refresh_live_state(self) -> None:
        rt = self._get_runtime()
        if not rt:
            return
        perception = rt.get("perception")
        session = rt.get("session_state")
        if perception is not None:
            try:
                st = perception.check_permissions(prompt=False)
                ax = bool(st.get("accessibility"))
                sr = bool(st.get("screen_recording"))
                auto = bool(st.get("automation_system_events"))
                self.ax_badge.set_status("ready" if ax else "failed", "Accessibility: On" if ax else "Accessibility: Off")
                self.sr_badge.set_status("ready" if sr else "failed", "Screen: On" if sr else "Screen: Off")
                self.auto_badge.set_status("ready" if auto else "failed", "Automation: On" if auto else "Automation: Off")
            except Exception:
                pass
            try:
                front = perception.get_active_window()
                behind = front.get("target_app_behind_rivo")
                if front.get("is_rivo_self") and isinstance(behind, dict) and behind.get("app"):
                    app_nm = str(behind["app"])
                    prof = get_compatibility_registry().get(app_nm)
                    self.active_app_val.setText(f"{app_nm} (behind Rivo · {prof.category})")
                    self.active_win_val.setText(str(behind.get("title") or "—"))
                else:
                    app = front.get("app") or {}
                    app_nm = str(app.get("name") or "—")
                    prof = get_compatibility_registry().get(app_nm) if app_nm != "—" else None
                    tag = f" ({prof.category})" if prof is not None else ""
                    self.active_app_val.setText(f"{app_nm}{tag}")
                    self.active_win_val.setText(str(front.get("window_title") or "—"))
            except Exception:
                pass

        if session is not None:
            if session.last_browser_url:
                self.browser_val.setText(f"{session.last_browser_title or 'Page'}\n{session.last_browser_url[:64]}")
            else:
                self.browser_val.setText("No active browser session")
            if session.last_screenshot_path:
                ws: Path = rt["workspace"]
                cand = (ws / session.last_screenshot_path).resolve()
                if cand.is_file():
                    self._render_screenshot(cand, f"Session capture · {session.last_screenshot_path}")

    def _on_capture_screen(self) -> None:
        rt = self._get_runtime()
        perception = rt.get("perception") if rt else None
        if perception is None:
            return
        try:
            res = perception.capture_screen()
            p = Path(res["absolute_path"])
            self._render_screenshot(p, f"Captured {res.get('width_px', '?')}×{res.get('height_px', '?')} · {res.get('saved_path', '')}")
            self.record_event("capture_screen", {"ok": True, "verified": True, "duration_ms": 0, "result": res})
        except Exception as exc:
            self.shot_meta_lbl.setText("Capture blocked — check Screen Recording permission")
            self.screenshot_lbl.setText(str(exc))

    def _render_screenshot(self, path: Path, caption: str) -> None:
        if not path.is_file():
            return
        self._last_screenshot_abs = path
        pix = QPixmap(str(path))
        if pix.isNull():
            return
        target_w = max(420, self.screenshot_lbl.width() - 20)
        target_h = max(240, self.screenshot_lbl.height() - 20)
        scaled = pix.scaled(target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.screenshot_lbl.setPixmap(scaled)
        self.shot_meta_lbl.setText(caption)

    def record_event(self, tool_name: str, outcome: dict[str, Any]) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        ok = bool(outcome.get("ok"))
        ver = bool(outcome.get("verified"))
        ms = int(outcome.get("duration_ms", 0))
        tag = "VERIFIED" if (ok and ver) else ("OK" if ok else "ERROR")
        item = QListWidgetItem(f"[{ts}] {tag:8s}  {tool_name} ({ms}ms)")
        self.feed_list.insertItem(0, item)
        while self.feed_list.count() > 80:
            self.feed_list.takeItem(self.feed_list.count() - 1)

        if ok:
            self.last_action_val.setText(f"{tool_name} ({'verified' if ver else 'ok'} · {ms}ms)")
            self.ver_status_badge.set_status("verified" if ver else "completed", "Verified" if ver else "OK")
            res = outcome.get("result")
            if isinstance(res, dict):
                if res.get("absolute_path") and str(res["absolute_path"]).lower().endswith(".png"):
                    self._render_screenshot(Path(res["absolute_path"]), f"{tool_name} · {res.get('saved_path', '')}")
                if res.get("frontmost_after"):
                    self.active_app_val.setText(str(res["frontmost_after"]))
                if res.get("url") and str(res["url"]).startswith("http"):
                    self.browser_val.setText(f"{res.get('title') or 'Page'}\n{str(res['url'])[:64]}")
        else:
            self.ver_status_badge.set_status("failed", f"Error in {tool_name}")

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._last_screenshot_abs is not None and self._last_screenshot_abs.is_file():
            self._render_screenshot(self._last_screenshot_abs, self.shot_meta_lbl.text())
