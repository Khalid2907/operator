"""Deterministic, verifiable, rollback-capable directory inspection & organization engine.

Design principles:
- Zero per-file LLM calls: classification, duplicate detection, conflict naming,
  execution, and post-move SHA-256 verification all run in fast deterministic Python.
- Safe by default: never deletes files, never overwrites silently, skips hidden files,
  symlinks, partial downloads (.crdownload/.part/.download), and files modified in the
  last few seconds (likely still downloading).
- Respects existing folder structure: adapts to existing category folders (e.g. 'PDFs'
  or 'Documents/PDF') and leaves user/project subdirectories untouched.
"""

from __future__ import annotations

import re
import shutil
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.fs.classifier import (
    ALL_CATEGORY_TOPS,
    OTHER_CATEGORY,
    categorize,
    file_extension,
    is_partial_download,
)
from app.fs.scope import FileScope
from app.fs.transactions import (
    OrganizationTransaction,
    PlannedMove,
    TransactionStore,
    fast_fingerprint,
)

# Normalise trailing " (1)", " copy", etc. to detect likely naming-family duplicates
_COPY_SUFFIX_RE = re.compile(r"(?:\s*\(\d+\)|\s+copy(?:\s+\d+)?|\s*-\s*copy)$", re.IGNORECASE)

# Recognised existing top-level category aliases so we adapt to a user's existing layout
_EXISTING_FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "Documents/PDF": ("Documents/PDF", "Documents/PDFs", "PDFs", "PDF"),
    "Documents/Word": ("Documents/Word", "Word"),
    "Documents/Spreadsheets": ("Documents/Spreadsheets", "Spreadsheets", "Excel"),
    "Documents/Presentations": ("Documents/Presentations", "Presentations", "Slides"),
    "Documents/Text": ("Documents/Text", "Text", "Notes"),
    "Images": ("Images", "Pictures", "Photos"),
    "Videos": ("Videos", "Movies"),
    "Audio": ("Audio", "Music", "Recordings"),
    "Archives": ("Archives", "Zip", "Compressed"),
    "Installers": ("Installers", "Apps", "DMGs"),
    "Code": ("Code", "Scripts", "Source"),
    "Fonts": ("Fonts",),
    "Other": ("Other", "Misc"),
}


def _iso_mtime(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _non_colliding_path(target: Path, reserved: set[Path]) -> tuple[Path, bool]:
    """Return a path that does not exist on disk and is not in `reserved`."""
    resolved = target.resolve()
    if not target.exists() and resolved not in reserved:
        return target, False
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    counter = 1
    while True:
        cand = parent / f"{stem} (conflict {counter}){suffix}"
        if not cand.exists() and cand.resolve() not in reserved:
            return cand, True
        counter += 1


class DirectoryOrganizer:
    """Inspects folders, finds duplicates, builds dry-run plans, executes & verifies moves."""

    def __init__(self, scope: FileScope, tx_store: TransactionStore) -> None:
        self.scope = scope
        self.tx_store = tx_store

    def inspect_directory(
        self,
        user_path: str = ".",
        *,
        max_entries: int = 200,
        recent_grace_seconds: float = 10.0,
    ) -> dict[str, Any]:
        target = self.scope.resolve(user_path, must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{user_path}'.")

        now = time.time()
        files: list[dict[str, Any]] = []
        subdirs: list[dict[str, Any]] = []
        by_category: dict[str, int] = defaultdict(int)
        hidden_count = 0
        partial_count = 0
        total_bytes = 0

        for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            is_hidden = item.name.startswith(".")
            if is_hidden:
                hidden_count += 1
            if item.is_symlink():
                files.append(
                    {
                        "name": item.name,
                        "type": "symlink",
                        "hidden": is_hidden,
                        "skip_reason": "symlink",
                    }
                )
                continue
            if item.is_dir():
                if not is_hidden:
                    try:
                        child_count = sum(1 for _ in item.iterdir())
                    except OSError:
                        child_count = 0
                    subdirs.append(
                        {
                            "name": item.name,
                            "child_count": child_count,
                            "looks_like_category_folder": item.name in ALL_CATEGORY_TOPS,
                        }
                    )
                continue

            if not item.is_file():
                continue
            try:
                st = item.stat()
            except OSError:
                continue

            ext = file_extension(item)
            partial = is_partial_download(item)
            if partial:
                partial_count += 1
            cat = "PartialDownload" if partial else categorize(item)
            if not is_hidden and not partial:
                by_category[cat] += 1
            total_bytes += st.st_size
            files.append(
                {
                    "name": item.name,
                    "extension": ext,
                    "category": cat,
                    "size_bytes": st.st_size,
                    "modified_at": _iso_mtime(st.st_mtime),
                    "hidden": is_hidden,
                    "partial_download": partial,
                    "recently_modified": (now - st.st_mtime) < recent_grace_seconds,
                }
            )

        return {
            "directory": self.scope.display(target),
            "absolute_path": str(target),
            "total_files": len(files),
            "total_subdirectories": len(subdirs),
            "total_size_bytes": total_bytes,
            "hidden_items": hidden_count,
            "partial_downloads": partial_count,
            "category_counts": dict(sorted(by_category.items())),
            "subdirectories": subdirs[:50],
            "files": files[:max_entries],
            "truncated": len(files) > max_entries,
        }

    def find_duplicates(
        self,
        user_path: str = ".",
        *,
        recursive: bool = False,
        include_hidden: bool = False,
    ) -> dict[str, Any]:
        """Find exact byte-identical duplicates (size -> SHA-256) and similar-name families."""
        target = self.scope.resolve(user_path, must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{user_path}'.")

        iterator = target.rglob("*") if recursive else target.iterdir()
        by_size: dict[int, list[Path]] = defaultdict(list)
        by_stem: dict[tuple[str, str], list[Path]] = defaultdict(list)
        scanned = 0

        for item in sorted(iterator, key=lambda p: str(p).lower()):
            if item.is_symlink() or not item.is_file():
                continue
            if not include_hidden and any(part.startswith(".") for part in item.relative_to(target).parts):
                continue
            if self.scope.is_sensitive(item):
                continue
            try:
                size = item.stat().st_size
            except OSError:
                continue
            scanned += 1
            by_size[size].append(item)
            norm_stem = _COPY_SUFFIX_RE.sub("", item.stem).strip().lower()
            by_stem[(norm_stem, item.suffix.lower())].append(item)

        exact_groups: list[dict[str, Any]] = []
        for size, paths in by_size.items():
            if len(paths) < 2:
                continue
            by_hash: dict[str, list[Path]] = defaultdict(list)
            for p in paths:
                try:
                    by_hash[fast_fingerprint(p)].append(p)
                except OSError:
                    continue
            for fp, dup_paths in by_hash.items():
                if len(dup_paths) >= 2:
                    exact_groups.append(
                        {
                            "size_bytes": size,
                            "fingerprint": fp[:24],
                            "count": len(dup_paths),
                            "files": [str(p.relative_to(target)) for p in dup_paths],
                        }
                    )

        similar_name_groups: list[dict[str, Any]] = []
        exact_sets = {frozenset(g["files"]) for g in exact_groups}
        for (_, ext), paths in by_stem.items():
            if len(paths) < 2:
                continue
            rels = [str(p.relative_to(target)) for p in paths]
            if frozenset(rels) in exact_sets:
                continue
            similar_name_groups.append({"extension": ext.lstrip("."), "files": rels})

        return {
            "directory": self.scope.display(target),
            "files_scanned": scanned,
            "exact_duplicate_groups": exact_groups,
            "exact_duplicate_group_count": len(exact_groups),
            "similar_name_groups": similar_name_groups[:30],
            "note": "Read-only scan — no files were modified or deleted.",
        }

    def _resolve_category_dir(self, root: Path, category: str) -> Path:
        """Adapt destination folder to existing user folder conventions if present."""
        for candidate_rel in _EXISTING_FOLDER_ALIASES.get(category, (category,)):
            cand = root / candidate_rel
            if cand.is_dir():
                return cand
        return root / category

    def plan_organization(
        self,
        user_path: str = "Downloads",
        *,
        recent_grace_seconds: float = 10.0,
        preserve_existing_dirs: bool = True,
    ) -> dict[str, Any]:
        """Build and persist a dry-run organization plan without moving any files."""
        target = self.scope.resolve(user_path, must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{user_path}'.")

        now = time.time()
        tx_id = self.tx_store.new_id("org")
        operations: list[PlannedMove] = []
        skipped: list[dict[str, str]] = []
        ambiguous: list[str] = []
        reserved: set[Path] = set()
        by_category: dict[str, int] = defaultdict(int)
        conflicts: list[dict[str, str]] = []
        op_id = 0

        # Detect exact duplicates up front (non-destructive, reported in dry-run)
        dup_report = self.find_duplicates(user_path, recursive=False)
        existing_subdirs: list[str] = []

        for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if item.name.startswith("."):
                skipped.append({"name": item.name, "reason": "hidden_file"})
                continue
            if item.is_symlink():
                skipped.append({"name": item.name, "reason": "symlink"})
                continue
            if item.is_dir():
                existing_subdirs.append(item.name)
                if preserve_existing_dirs:
                    skipped.append({"name": f"{item.name}/", "reason": "existing_directory_preserved"})
                continue
            if not item.is_file():
                continue
            if self.scope.is_sensitive(item):
                skipped.append({"name": item.name, "reason": "sensitive_file_protected"})
                continue
            if is_partial_download(item):
                skipped.append({"name": item.name, "reason": "partial_download_in_progress"})
                continue

            try:
                st = item.stat()
            except OSError as exc:
                skipped.append({"name": item.name, "reason": f"stat_error:{exc}"})
                continue

            if (now - st.st_mtime) < recent_grace_seconds:
                skipped.append({"name": item.name, "reason": "recently_modified_possibly_downloading"})
                continue

            category = categorize(item)
            dest_dir = self._resolve_category_dir(target, category)
            desired_dst = dest_dir / item.name
            final_dst, had_conflict = _non_colliding_path(desired_dst, reserved)
            reserved.add(final_dst.resolve())

            is_ambig = (category == OTHER_CATEGORY) or (not file_extension(item))
            if is_ambig:
                ambiguous.append(item.name)
            if had_conflict:
                conflicts.append(
                    {
                        "source": item.name,
                        "original_target": str(desired_dst.relative_to(target)),
                        "resolved_target": str(final_dst.relative_to(target)),
                    }
                )

            op_id += 1
            dest_cat_rel = str(dest_dir.relative_to(target))
            by_category[dest_cat_rel] += 1
            operations.append(
                PlannedMove(
                    op_id=op_id,
                    source=str(item),
                    destination=str(final_dst),
                    category=dest_cat_rel,
                    size_bytes=st.st_size,
                    conflict_resolved=had_conflict,
                    is_ambiguous=is_ambig,
                    reason=(
                        "renamed to avoid overwriting existing file"
                        if had_conflict
                        else ("unrecognized/missing extension -> Other" if is_ambig else f"extension -> {dest_cat_rel}")
                    ),
                )
            )

        summary = {
            "directory": self.scope.display(target),
            "planned_moves": len(operations),
            "categories": dict(sorted(by_category.items())),
            "conflicts_resolved": len(conflicts),
            "exact_duplicate_groups": dup_report["exact_duplicate_group_count"],
            "ambiguous_count": len(ambiguous),
            "skipped_count": len(skipped),
            "preserved_subdirectories": existing_subdirs[:30],
        }

        tx = OrganizationTransaction(
            tx_id=tx_id,
            root_dir=str(target),
            created_at=datetime.now(timezone.utc).isoformat(),
            updated_at=datetime.now(timezone.utc).isoformat(),
            status="planned",
            operations=operations,
            skipped=skipped,
            duplicates=dup_report["exact_duplicate_groups"],
            ambiguous=ambiguous,
            summary=summary,
        )
        self.tx_store.save(tx)

        preview = [
            {
                "from": Path(op.source).name,
                "to": str(Path(op.destination).relative_to(target)),
                "conflict_renamed": op.conflict_resolved,
            }
            for op in operations[:40]
        ]

        return {
            "dry_run": True,
            "plan_id": tx_id,
            "directory": self.scope.display(target),
            "absolute_path": str(target),
            "planned_moves_count": len(operations),
            "categories": dict(sorted(by_category.items())),
            "conflicts_to_rename_safely": conflicts,
            "exact_duplicates_preserved": dup_report["exact_duplicate_groups"],
            "ambiguous_files": ambiguous,
            "skipped_items": skipped[:30],
            "operations_preview": preview,
            "operations_preview_truncated": len(operations) > 40,
            "next_step": (
                f"Dry-run plan '{tx_id}' is ready for {len(operations)} moves. "
                f"Now call execute_directory_organization(plan_id='{tx_id}') to request user authorization and execute with SHA-256 verification (skip only if the user explicitly asked for dry-run only)."
                if operations
                else "Directory is already organized — no loose files need moving."
            ),
        }

    def execute_plan(
        self,
        plan_id: str,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Execute a persisted dry-run plan with per-file verification and rollback support."""
        tx = self.tx_store.load(plan_id)
        if tx.status not in {"planned", "partial"}:
            raise ValueError(
                f"Plan '{plan_id}' has status '{tx.status}' and cannot be executed again."
            )

        root = self.scope.resolve(tx.root_dir, must_exist=True)
        tx.status = "executing"
        self.tx_store.save(tx)

        created_dirs_set: set[str] = set(tx.created_dirs)
        moved = 0
        verified = 0
        failed: list[dict[str, Any]] = []
        skipped_runtime = 0
        by_category: dict[str, int] = defaultdict(int)
        cancelled = False

        for op in tx.operations:
            if op.status == "verified":
                verified += 1
                continue
            if cancel_check is not None and cancel_check():
                cancelled = True
                break

            src = Path(op.source)
            dst = Path(op.destination)

            # Re-validate scope on every path before touching disk
            self.scope.resolve(str(src))
            self.scope.resolve(str(dst))

            if not src.exists():
                op.status = "skipped"
                op.error = "Source no longer exists"
                skipped_runtime += 1
                continue

            # Guard against race-condition overwrite if a file appeared at dst after planning
            if dst.exists():
                dst, _ = _non_colliding_path(dst, set())
                op.destination = str(dst)
                op.conflict_resolved = True

            try:
                # Track any directories we create so rollback can clean them if empty
                missing_parents: list[Path] = []
                cur = dst.parent
                while cur != root and not cur.exists():
                    missing_parents.append(cur)
                    cur = cur.parent
                dst.parent.mkdir(parents=True, exist_ok=True)
                for mp in missing_parents:
                    created_dirs_set.add(str(mp))

                expected_size = src.stat().st_size
                fp_before = fast_fingerprint(src)
                op.fingerprint_before = fp_before

                shutil.move(str(src), str(dst))
                moved += 1

                # Deterministic post-move verification (NEVER assume shutil.move succeeded blindly)
                if not dst.exists() or src.exists():
                    raise RuntimeError("Destination missing or source still present after move.")
                if dst.stat().st_size != expected_size:
                    raise RuntimeError(
                        f"Size mismatch after move: expected {expected_size}, got {dst.stat().st_size}."
                    )
                fp_after = fast_fingerprint(dst)
                if fp_after != fp_before:
                    raise RuntimeError("Content fingerprint mismatch after move.")

                op.fingerprint_after = fp_after
                op.status = "verified"
                verified += 1
                by_category[op.category] += 1
            except Exception as exc:
                op.status = "failed"
                op.error = str(exc)
                failed.append(
                    {
                        "op_id": op.op_id,
                        "source": src.name,
                        "destination": str(dst.relative_to(root)) if dst.is_relative_to(root) else str(dst),
                        "error": str(exc),
                    }
                )

        tx.created_dirs = sorted(created_dirs_set)
        if cancelled:
            tx.status = "partial"
        elif failed and verified > 0:
            tx.status = "partial"
        elif failed and verified == 0:
            tx.status = "failed"
        else:
            tx.status = "completed"

        self.tx_store.save(tx)

        return {
            "plan_id": tx.tx_id,
            "directory": self.scope.display(root),
            "status": tx.status,
            "cancelled": cancelled,
            "total_planned": len(tx.operations),
            "moved_count": moved,
            "verified_count": verified,
            "failed_count": len(failed),
            "skipped_count": skipped_runtime + len(tx.skipped),
            "categories_organized": dict(sorted(by_category.items())),
            "created_directories": [
                str(Path(d).relative_to(root))
                for d in tx.created_dirs
                if Path(d).is_relative_to(root)
            ],
            "duplicates_preserved": tx.duplicates,
            "ambiguous_files": tx.ambiguous,
            "failures": failed[:20],
            "rollback_available": verified > 0,
            "rollback_command": f"rollback_organization(plan_id='{tx.tx_id}')",
            "verified": (len(failed) == 0 and not cancelled and verified == len(tx.operations) - skipped_runtime),
        }
