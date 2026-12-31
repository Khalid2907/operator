"""Dedicated File Management & Directory Organization Workspace with Before/After preview & Rollback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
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


def _human_size(n: int | None) -> str:
    if n is None:
        return "—"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{n} B"


class FilesWorkspaceView(QWidget):
    """Browse authorized folders, preview files, dry-run organize (Before->After), execute & rollback."""

    status_message = Signal(str)

    def __init__(self, get_runtime: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._get_runtime = get_runtime
        self._current_path: str = "Downloads"
        self._active_plan_id: str = ""
        self._last_executed_tx_id: str = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Toolbar: root picker, search, dry-run organize, rollback
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self.root_combo = QComboBox()
        self.root_combo.addItems(["Downloads", "Workspace", "Desktop", "Documents"])
        self.root_combo.currentTextChanged.connect(self._on_root_changed)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter or search files by name/extension…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)

        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setObjectName("secondaryBtn")
        self.refresh_btn.clicked.connect(self.refresh)

        self.dups_btn = QPushButton("Find Duplicates")
        self.dups_btn.setObjectName("secondaryBtn")
        self.dups_btn.clicked.connect(self._on_find_duplicates)

        self.plan_btn = QPushButton("Plan Organization (Dry Run)")
        self.plan_btn.clicked.connect(self._on_plan_organization)

        bar.addWidget(QLabel("Folder:"))
        bar.addWidget(self.root_combo)
        bar.addWidget(self.search_input, stretch=1)
        bar.addWidget(self.refresh_btn)
        bar.addWidget(self.dups_btn)
        bar.addWidget(self.plan_btn)
        root.addLayout(bar)

        # Summary strip
        info_row = QHBoxLayout()
        self.dir_summary_lbl = QLabel("Loading directory…")
        self.dir_summary_lbl.setStyleSheet(f"font-size: 12px; color: {RivoTokens.TEXT_SECONDARY};")
        self.verify_badge = StatusBadge("ready", "Read-Only")
        info_row.addWidget(self.dir_summary_lbl)
        info_row.addStretch()
        info_row.addWidget(self.verify_badge)
        root.addLayout(info_row)

        # Main split: Left = File Browser Table, Right = Preview + Before/After Organization Planner
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(8)

        # Left pane: files table
        left_card = QFrame()
        left_card.setObjectName("surfaceCard")
        left_card.setMinimumWidth(380)
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(10, 10, 10, 10)
        ll.setSpacing(6)
        self.files_table = QTableWidget(0, 3)
        self.files_table.setAlternatingRowColors(True)
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.verticalHeader().setDefaultSectionSize(28)
        self.files_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.files_table.setHorizontalHeaderLabels(["Name", "Category", "Size"])
        self.files_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.files_table.horizontalHeader().setMinimumSectionSize(60)
        self.files_table.setColumnWidth(1, 136)
        self.files_table.setColumnWidth(2, 68)
        self.files_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.files_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.files_table.itemSelectionChanged.connect(self._on_file_selected)
        ll.addWidget(self.files_table, stretch=1)

        # Right pane: vertical split (Top = Organization Before->After Plan, Bottom = File Preview & Tx History)
        right_split = QSplitter(Qt.Orientation.Vertical)
        right_split.setHandleWidth(8)

        org_card = QFrame()
        org_card.setObjectName("surfaceCard")
        ol = QVBoxLayout(org_card)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(8)
        oh = QHBoxLayout()
        ot = QLabel("ORGANIZATION PLAN (BEFORE → AFTER PREVIEW)")
        ot.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.plan_meta_lbl = QLabel("Click 'Plan Organization (Dry Run)' to preview safe changes")
        self.plan_meta_lbl.setStyleSheet(f"font-size: 11.5px; color: {RivoTokens.TEXT_SECONDARY};")
        oh.addWidget(ot)
        oh.addStretch()
        ol.addLayout(oh)
        ol.addWidget(self.plan_meta_lbl)

        self.plan_table = QTableWidget(0, 3)
        self.plan_table.setAlternatingRowColors(True)
        self.plan_table.verticalHeader().setVisible(False)
        self.plan_table.verticalHeader().setDefaultSectionSize(26)
        self.plan_table.setHorizontalHeaderLabels(["Before (Current)", "After (Proposed)", "Note"])
        self.plan_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.plan_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.plan_table.setColumnWidth(2, 130)
        self.plan_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        ol.addWidget(self.plan_table, stretch=1)

        org_btns = QHBoxLayout()
        self.execute_plan_btn = QPushButton("Approve && Execute Plan")
        self.execute_plan_btn.setEnabled(False)
        self.execute_plan_btn.clicked.connect(self._on_execute_plan)

        self.rollback_btn = QPushButton("Rollback Last Organization")
        self.rollback_btn.setObjectName("dangerBtn")
        self.rollback_btn.setEnabled(False)
        self.rollback_btn.clicked.connect(self._on_rollback_last)

        org_btns.addWidget(self.execute_plan_btn)
        org_btns.addWidget(self.rollback_btn)
        org_btns.addStretch()
        ol.addLayout(org_btns)

        # Bottom right: File Metadata / Preview + Recent Transactions
        prev_card = QFrame()
        prev_card.setObjectName("surfaceCard")
        pl = QVBoxLayout(prev_card)
        pl.setContentsMargins(12, 10, 12, 10)
        pl.setSpacing(6)
        ph = QLabel("FILE PREVIEW & RECENT OPERATIONS")
        ph.setStyleSheet(f"font-size: 10px; font-weight: 700; letter-spacing: 0.8px; color: {RivoTokens.TEXT_MUTED};")
        self.img_preview_lbl = QLabel("")
        self.img_preview_lbl.setVisible(False)
        self.img_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_preview_lbl.setMaximumHeight(160)
        self.preview_text = QTextEdit()
        self.preview_text.setReadOnly(True)
        self.preview_text.setPlaceholderText("Select any file on the left to inspect its metadata or text/image preview.")
        self.preview_text.setStyleSheet(f"font-family: {RivoTokens.FONT_MONO}; font-size: 11.5px;")
        pl.addWidget(ph)
        pl.addWidget(self.img_preview_lbl)
        pl.addWidget(self.preview_text, stretch=1)

        right_split.addWidget(org_card)
        right_split.addWidget(prev_card)
        right_split.setSizes([280, 220])

        splitter.addWidget(left_card)
        splitter.addWidget(right_split)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([500, 540])
        root.addWidget(splitter, stretch=1)

        self._all_entries: list[dict[str, Any]] = []
        self._current_abs_dir: Path | None = None

    def _selected_scope_path(self) -> str:
        name = self.root_combo.currentText()
        return "." if name == "Workspace" else name

    def _on_root_changed(self, _text: str) -> None:
        self._current_path = self._selected_scope_path()
        self._active_plan_id = ""
        self.execute_plan_btn.setEnabled(False)
        self.plan_table.setRowCount(0)
        self.plan_meta_lbl.setText("Click 'Plan Organization (Dry Run)' to preview safe changes")
        self.refresh()

    def refresh(self) -> None:
        rt = self._get_runtime()
        organizer = rt.get("organizer") if rt else None
        tx_store = rt.get("tx_store") if rt else None
        if organizer is None:
            return
        try:
            info = organizer.inspect_directory(self._selected_scope_path(), max_entries=300)
        except Exception as exc:
            self.dir_summary_lbl.setText(f"Unavailable: {exc}")
            self.files_table.setRowCount(0)
            return

        self._current_abs_dir = Path(info["absolute_path"])
        entries: list[dict[str, Any]] = []
        for sub in info.get("subdirectories", []):
            entries.append(
                {
                    "name": f"{sub['name']}/",
                    "category": "Folder",
                    "size_bytes": None,
                    "modified_at": "",
                    "flags": f"{sub.get('child_count', 0)} items",
                    "is_dir": True,
                }
            )
        for f in info.get("files", []):
            flags: list[str] = []
            if f.get("hidden"):
                flags.append("hidden")
            if f.get("partial_download"):
                flags.append("downloading")
            if f.get("recently_modified"):
                flags.append("recent")
            entries.append(
                {
                    "name": str(f.get("name", "")),
                    "category": str(f.get("category", "Other")),
                    "size_bytes": f.get("size_bytes"),
                    "modified_at": str(f.get("modified_at", ""))[:10],
                    "flags": ", ".join(flags) or "ready",
                    "is_dir": False,
                }
            )
        self._all_entries = entries
        self._render_entries()

        cats = ", ".join(f"{k}: {v}" for k, v in list((info.get("category_counts") or {}).items())[:6])
        self.dir_summary_lbl.setText(
            f"{info['directory']}  ·  {info['total_files']} files, {info['total_subdirectories']} folders  "
            f"({_human_size(info['total_size_bytes'])})" + (f"  ·  {cats}" if cats else "")
        )

        # Check latest rollbackable transaction
        if tx_store is not None:
            latest = tx_store.latest(status="completed") or tx_store.latest(status="partial")
            if latest is not None:
                self._last_executed_tx_id = latest.tx_id
                self.rollback_btn.setEnabled(True)
                self.rollback_btn.setToolTip(f"Rollback {latest.tx_id} ({latest.root_dir})")
            else:
                self._last_executed_tx_id = ""
                self.rollback_btn.setEnabled(False)

    def _on_search_changed(self, _text: str) -> None:
        self._render_entries()

    def _render_entries(self) -> None:
        q = self.search_input.text().strip().lower()
        rows = [
            e for e in self._all_entries
            if not q or q in e["name"].lower() or q in e["category"].lower()
        ]
        self.files_table.setRowCount(len(rows))
        for i, e in enumerate(rows):
            vals = [e["name"], e["category"], _human_size(e["size_bytes"])]
            tip = f"{e['name']}  ·  {e['category']}  ·  Modified: {e['modified_at'] or '—'}  ·  {e['flags']}"
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setToolTip(tip)
                if c == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.files_table.setItem(i, c, item)

    def _on_file_selected(self) -> None:
        rows = self.files_table.selectionModel().selectedRows()
        if not rows or self._current_abs_dir is None:
            return
        name_item = self.files_table.item(rows[0].row(), 0)
        if name_item is None:
            return
        name = name_item.text()
        target = self._current_abs_dir / name.rstrip("/")
        rt = self._get_runtime()
        scope = rt.get("file_scope") if rt else None
        self.img_preview_lbl.setVisible(False)

        if target.is_dir():
            try:
                children = sorted(p.name for p in target.iterdir())[:40]
                self.preview_text.setPlainText(f"Directory: {target}\n\nContains ({len(children)} shown):\n" + "\n".join(f"  • {c}" for c in children))
            except Exception as exc:
                self.preview_text.setPlainText(str(exc))
            return

        if scope is not None and scope.is_sensitive(target):
            self.preview_text.setPlainText(f"Protected sensitive file — preview blocked by FileScope:\n{target.name}")
            return

        try:
            st = target.stat()
            meta = f"File: {target.name}\nSize: {_human_size(st.st_size)}\nPath: {target}\n"
            ext = target.suffix.lower()
            if ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
                pix = QPixmap(str(target))
                if not pix.isNull():
                    self.img_preview_lbl.setPixmap(pix.scaled(360, 150, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    self.img_preview_lbl.setVisible(True)
                self.preview_text.setPlainText(meta + "\n[Image preview rendered above]")
            elif ext in {".txt", ".md", ".py", ".json", ".csv", ".js", ".ts", ".html", ".css", ".yaml", ".yml", ".sh", ".swift", ".log"}:
                raw = target.read_bytes()[:12_000].decode("utf-8", errors="replace")
                self.preview_text.setPlainText(meta + "\n" + "-" * 48 + "\n" + raw)
            else:
                self.preview_text.setPlainText(meta + f"\nBinary / non-text file ({ext or 'no extension'}) — metadata only.")
        except Exception as exc:
            self.preview_text.setPlainText(f"Could not inspect file: {exc}")

    def _on_find_duplicates(self) -> None:
        rt = self._get_runtime()
        organizer = rt.get("organizer") if rt else None
        if organizer is None:
            return
        try:
            res = organizer.find_duplicates(self._selected_scope_path(), recursive=False)
            groups = res.get("exact_duplicate_groups", [])
            if not groups:
                self.preview_text.setPlainText(f"Scanned {res['files_scanned']} files in {res['directory']} — no exact SHA-256 duplicates found.")
                return
            lines = [f"Exact SHA-256 duplicate groups ({len(groups)}) in {res['directory']} (read-only, nothing deleted):"]
            for g in groups:
                lines.append(f"\n• {_human_size(g['size_bytes'])} ({g['fingerprint']}):")
                for f in g["files"]:
                    lines.append(f"    - {f}")
            self.preview_text.setPlainText("\n".join(lines))
        except Exception as exc:
            QMessageBox.warning(self, "Duplicate Scan Failed", str(exc))

    def _on_plan_organization(self) -> None:
        rt = self._get_runtime()
        organizer = rt.get("organizer") if rt else None
        tx_store = rt.get("tx_store") if rt else None
        if organizer is None or tx_store is None:
            return
        try:
            plan = organizer.plan_organization(self._selected_scope_path())
            tx = tx_store.load(plan["plan_id"])
            self._active_plan_id = tx.tx_id
            root_p = Path(tx.root_dir)
            self.plan_table.setRowCount(len(tx.operations))
            for idx, op in enumerate(tx.operations):
                before_name = Path(op.source).name
                after_rel = str(Path(op.destination).relative_to(root_p))
                note = "conflict renamed" if op.conflict_resolved else ("ambiguous" if op.is_ambiguous else op.category)
                self.plan_table.setItem(idx, 0, QTableWidgetItem(before_name))
                self.plan_table.setItem(idx, 1, QTableWidgetItem(after_rel))
                self.plan_table.setItem(idx, 2, QTableWidgetItem(note))

            n_ops = len(tx.operations)
            self.plan_meta_lbl.setText(
                f"Dry-run {tx.tx_id}: {n_ops} moves · {len(tx.duplicates)} duplicate groups preserved · "
                f"{len(tx.ambiguous)} ambiguous · {len(tx.skipped)} skipped (hidden/partial/dirs) — NO files moved yet."
            )
            self.execute_plan_btn.setEnabled(n_ops > 0)
            self.verify_badge.set_status("waiting_approval" if n_ops > 0 else "ready", f"Dry Run: {n_ops} moves" if n_ops > 0 else "Already Organized")
        except Exception as exc:
            QMessageBox.warning(self, "Organization Plan Failed", str(exc))

    def _on_execute_plan(self) -> None:
        if not self._active_plan_id:
            return
        rt = self._get_runtime()
        organizer = rt.get("organizer") if rt else None
        if organizer is None:
            return
        ans = QMessageBox.question(
            self,
            "Confirm Bulk File Organization",
            f"Execute verified organization plan '{self._active_plan_id}'?\n\n"
            "• Every move is verified with SHA-256 checksums\n"
            "• Zero files are overwritten or deleted\n"
            "• Full one-click rollback is saved automatically",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            res = organizer.execute_plan(self._active_plan_id)
            ok = bool(res.get("verified"))
            self.verify_badge.set_status("verified" if ok else "failed", f"Verified {res['verified_count']}/{res['total_planned']}")
            self.execute_plan_btn.setEnabled(False)
            self._active_plan_id = ""
            self.preview_text.setPlainText(
                f"Organization {res['status'].upper()} ({res['plan_id']})\n"
                f"Verified moves: {res['verified_count']}/{res['total_planned']}\n"
                f"Failed: {res['failed_count']} | Skipped: {res['skipped_count']}\n"
                f"Categories: {res['categories_organized']}\n"
                f"Rollback available: {res['rollback_available']}"
            )
            self.refresh()
            self.status_message.emit(f"Organized {res['verified_count']} files (SHA-256 verified).")
        except Exception as exc:
            QMessageBox.warning(self, "Execution Failed", str(exc))

    def _on_rollback_last(self) -> None:
        if not self._last_executed_tx_id:
            return
        rt = self._get_runtime()
        tx_store = rt.get("tx_store") if rt else None
        if tx_store is None:
            return
        ans = QMessageBox.question(
            self,
            "Confirm Rollback",
            f"Restore all verified file moves from transaction '{self._last_executed_tx_id}' and clean empty created folders?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            rb = tx_store.rollback(self._last_executed_tx_id)
            self.verify_badge.set_status("verified" if rb["verified"] else "failed", f"Rolled back {rb['restored_count']}")
            self.preview_text.setPlainText(
                f"Rollback {rb['status'].upper()} ({rb['tx_id']})\n"
                f"Restored files: {rb['restored_count']} | Failed: {rb['failed_count']}\n"
                f"Empty created folders removed: {rb['removed_empty_dirs']}"
            )
            self.refresh()
            self.status_message.emit(f"Rolled back {rb['restored_count']} files.")
        except Exception as exc:
            QMessageBox.warning(self, "Rollback Failed", str(exc))
