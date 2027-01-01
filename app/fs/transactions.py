"""Durable transaction log and rollback support for bulk filesystem operations."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def fast_fingerprint(path: Path, *, full_hash_max_bytes: int = 32 * 1024 * 1024) -> str:
    """SHA-256 for files <= 32 MB; fast size + head/tail 64 KB fingerprint for huge installers/videos."""
    size = path.stat().st_size
    h = hashlib.sha256()
    if size <= full_hash_max_bytes:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return f"sha256:{h.hexdigest()}"
    h.update(f"size:{size}:".encode())
    with path.open("rb") as fh:
        h.update(fh.read(65536))
        fh.seek(max(0, size - 65536))
        h.update(fh.read(65536))
    return f"fast:{h.hexdigest()}"


@dataclass
class PlannedMove:
    op_id: int
    source: str
    destination: str
    category: str
    size_bytes: int
    conflict_resolved: bool = False
    is_ambiguous: bool = False
    reason: str = ""
    fingerprint_before: str = ""
    fingerprint_after: str = ""
    status: str = "planned"  # planned | verified | failed | skipped | rolled_back
    error: str = ""


@dataclass
class OrganizationTransaction:
    tx_id: str
    root_dir: str
    created_at: str
    updated_at: str
    status: str = "planned"  # planned | executing | completed | partial | rolled_back | failed
    operations: list[PlannedMove] = field(default_factory=list)
    created_dirs: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tx_id": self.tx_id,
            "root_dir": self.root_dir,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
            "operations": [asdict(op) for op in self.operations],
            "created_dirs": list(self.created_dirs),
            "skipped": list(self.skipped),
            "duplicates": list(self.duplicates),
            "ambiguous": list(self.ambiguous),
            "summary": dict(self.summary),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OrganizationTransaction:
        ops = [PlannedMove(**op) for op in data.get("operations", [])]
        return cls(
            tx_id=str(data["tx_id"]),
            root_dir=str(data["root_dir"]),
            created_at=str(data["created_at"]),
            updated_at=str(data.get("updated_at", data["created_at"])),
            status=str(data.get("status", "planned")),
            operations=ops,
            created_dirs=[str(d) for d in data.get("created_dirs", [])],
            skipped=list(data.get("skipped", [])),
            duplicates=list(data.get("duplicates", [])),
            ambiguous=[str(a) for a in data.get("ambiguous", [])],
            summary=dict(data.get("summary", {})),
        )


class TransactionStore:
    """Stores organization plans and move transaction logs outside the target folder."""

    def __init__(self, store_dir: Path) -> None:
        self.store_dir = store_dir.resolve()
        self.store_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def new_id(prefix: str = "org") -> str:
        stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
        return f"{prefix}_{stamp}_{uuid.uuid4().hex[:6]}"

    def _path(self, tx_id: str) -> Path:
        safe = "".join(ch for ch in tx_id if ch.isalnum() or ch in {"_", "-"})
        if not safe or safe != tx_id:
            raise ValueError(f"Invalid transaction ID: '{tx_id}'.")
        return self.store_dir / f"{safe}.json"

    def save(self, tx: OrganizationTransaction) -> Path:
        tx.updated_at = _utc_now()
        target = self._path(tx.tx_id)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(tx.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
        return target

    def load(self, tx_id: str) -> OrganizationTransaction:
        target = self._path(tx_id)
        if not target.exists():
            raise FileNotFoundError(f"Organization plan/transaction '{tx_id}' not found.")
        return OrganizationTransaction.from_dict(json.loads(target.read_text(encoding="utf-8")))

    def latest(self, *, status: str | None = None) -> OrganizationTransaction | None:
        files = sorted(self.store_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files:
            try:
                tx = OrganizationTransaction.from_dict(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if status is None or tx.status == status:
                return tx
        return None

    def list_recent(self, limit: int = 10) -> list[dict[str, Any]]:
        files = sorted(self.store_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        out: list[dict[str, Any]] = []
        for p in files[:limit]:
            try:
                tx = OrganizationTransaction.from_dict(json.loads(p.read_text(encoding="utf-8")))
                out.append(
                    {
                        "tx_id": tx.tx_id,
                        "root_dir": tx.root_dir,
                        "status": tx.status,
                        "operations_count": len(tx.operations),
                        "created_at": tx.created_at,
                        "updated_at": tx.updated_at,
                    }
                )
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return out

    def rollback(self, tx_id: str) -> dict[str, Any]:
        """Reverse verified moves from a transaction and clean up empty created folders."""
        tx = self.load(tx_id)
        if tx.status not in {"completed", "partial", "failed"}:
            raise ValueError(
                f"Transaction '{tx_id}' has status '{tx.status}' and cannot be rolled back."
            )

        restored = 0
        failed: list[dict[str, str]] = []
        for op in reversed(tx.operations):
            if op.status != "verified":
                continue
            src = Path(op.source)
            dst = Path(op.destination)
            if not dst.exists():
                failed.append({"op_id": str(op.op_id), "error": f"Moved file missing: {dst.name}"})
                continue
            if src.exists():
                failed.append({"op_id": str(op.op_id), "error": f"Original path now occupied: {src.name}"})
                continue
            try:
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
                if not src.exists() or dst.exists():
                    raise RuntimeError("Post-rollback verification failed.")
                if op.fingerprint_before:
                    fp = fast_fingerprint(src)
                    if fp != op.fingerprint_before:
                        raise RuntimeError("Fingerprint mismatch after rollback.")
                op.status = "rolled_back"
                restored += 1
            except Exception as exc:
                failed.append({"op_id": str(op.op_id), "error": str(exc)})

        removed_dirs: list[str] = []
        # Remove newly created directories deepest-first only if now empty
        for d_str in sorted(tx.created_dirs, key=len, reverse=True):
            d = Path(d_str)
            try:
                if d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
                    removed_dirs.append(d_str)
            except OSError:
                continue

        tx.status = "rolled_back" if not failed else "partial"
        self.save(tx)
        return {
            "tx_id": tx.tx_id,
            "root_dir": tx.root_dir,
            "restored_count": restored,
            "failed_count": len(failed),
            "failures": failed,
            "removed_empty_dirs": len(removed_dirs),
            "status": tx.status,
            "verified": len(failed) == 0,
        }
