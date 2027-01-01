import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.memory.models import (
    ALL_MEMORY_CATEGORIES,
    MemoryCategory,
    MemoryClassification,
    MemoryRecord,
    MemoryRelation,
    MemoryScope,
    MemorySensitivity,
    MemoryStatus,
)
from app.rag.embeddings import Embedder, LocalHashEmbedder

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(password|passwd|api[_-]?key|access[_-]?token|secret[_-]?key)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
)

# Maps category/project records to clean human-inspectable JSON files under data/personal_memory/
_CATEGORY_FILE_MAP: dict[str, str] = {
    "identity": "profile/identity.json",
    "communication_style": "profile/communication.json",
    "preferences": "profile/preferences.json",
    "goals": "profile/goals.json",
    "education": "knowledge/education.json",
    "career": "knowledge/career.json",
    "skills": "knowledge/skills.json",
    "business": "knowledge/business.json",
    "technical_environment": "knowledge/environment.json",
    "financial_context": "knowledge/financial_context.json",
    "historical_context": "knowledge/historical_context.json",
    "restricted_sensitive": "profile/restricted_sensitive.json",
}

def _safe_project_slug(project_name: str | None) -> str:
    if not project_name:
        return "general"
    slug = re.sub(r"[^a-z0-9_-]+", "_", project_name.strip().lower()).strip("_")
    return slug or "general"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def contains_sensitive_credential(text: str) -> bool:
    """Block passwords, API keys, and private keys from entering personal memory."""
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


class PersonalMemoryStore:
    """Persistent, versioned, local-first structured memory store (SQLite WAL + JSON mirror).

    Enforces:
    - Separation of personal, project, and interaction memory scopes.
    - Non-destructive updates (history preserved in memory_history).
    - No silent promotion of INFERENCE -> FACT.
    - Credential/secret rejection and topic opt-outs.
    - Isolated restricted_sensitive category.
    """

    def __init__(
        self,
        db_path: Path | str = "data/rivo.db",
        *,
        memory_dir: Path | str | None = "data/personal_memory",
        embedder: Embedder | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.memory_dir = Path(memory_dir) if memory_dir is not None else None
        self.embedder: Embedder = embedder or LocalHashEmbedder()
        self._lock = threading.RLock()

        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        if self.memory_dir is not None:
            self._init_memory_dirs()

    def _init_schema(self) -> None:
        with self._lock:
            if str(self.db_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
                self._conn.execute("PRAGMA busy_timeout = 5000;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS personal_memories (
                    memory_id TEXT PRIMARY KEY,
                    memory_scope TEXT NOT NULL,
                    category TEXT NOT NULL,
                    classification TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_confirmed_at TEXT,
                    confidence REAL NOT NULL,
                    status TEXT NOT NULL,
                    sensitivity TEXT NOT NULL,
                    expiration_or_review_date TEXT,
                    tags_json TEXT NOT NULL,
                    project_name TEXT,
                    relations_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    embedding_json TEXT NOT NULL
                )
                """
            )
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(personal_memories)")}
            for name, declaration in (
                ("source_reference", "TEXT"),
                ("evidence_quote", "TEXT"),
                ("verification_state", "TEXT NOT NULL DEFAULT 'UNVERIFIED'"),
            ):
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE personal_memories ADD COLUMN {name} {declaration}")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id TEXT NOT NULL,
                    previous_json TEXT NOT NULL,
                    change_reason TEXT NOT NULL,
                    changed_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_optouts (
                    topic TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pm_category ON personal_memories(category)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pm_scope ON personal_memories(memory_scope)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pm_status ON personal_memories(status)"
            )
            self._conn.commit()

    def _init_memory_dirs(self) -> None:
        assert self.memory_dir is not None
        for sub in (
            "profile",
            "knowledge",
            "projects",
            "interactions",
            "retrieval/vector_index",
            "feedback",
        ):
            (self.memory_dir / sub).mkdir(parents=True, exist_ok=True)
        # Ensure lightweight interaction DB & corrections log files exist
        inter_db = self.memory_dir / "interactions" / "interaction_history.db"
        if not inter_db.exists():
            iconn = sqlite3.connect(str(inter_db))
            iconn.execute(
                """
                CREATE TABLE IF NOT EXISTS interaction_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_text TEXT NOT NULL,
                    context_tags TEXT NOT NULL,
                    retrieved_ids_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            iconn.commit()
            iconn.close()
        corrections_file = self.memory_dir / "feedback" / "corrections.json"
        if not corrections_file.exists():
            corrections_file.write_text("[]\n", encoding="utf-8")

    def add_optout_topic(self, topic: str) -> str:
        clean = topic.strip().lower()
        if not clean:
            raise ValueError("Opt-out topic cannot be empty.")
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO memory_optouts (topic, created_at) VALUES (?, ?)",
                (clean, utc_now_iso()),
            )
            self._conn.commit()
        return clean

    def list_optout_topics(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT topic FROM memory_optouts ORDER BY topic ASC"
            ).fetchall()
        return [str(r["topic"]) for r in rows]

    def _check_policy_before_store(self, record: MemoryRecord) -> None:
        combined = f"{record.title}\n{record.content}"
        if contains_sensitive_credential(combined):
            raise PermissionError(
                "Refused to store memory: detected password, API key, or private credential."
            )
        lowered = combined.lower()
        for topic in self.list_optout_topics():
            if topic in lowered or topic in [t.lower() for t in record.tags]:
                raise PermissionError(
                    f"Refused to store memory: user opted out of storing topic '{topic}'."
                )

    def _embed_record(self, record: MemoryRecord) -> list[float]:
        tag_str = " ".join(record.tags)
        proj_str = record.project_name or ""
        blob = f"{record.category} {record.memory_scope} {proj_str} {record.title} {record.content} {tag_str}"
        return self.embedder.embed([blob])[0]

    def upsert(
        self,
        record: MemoryRecord,
        *,
        change_reason: str = "update",
        allow_inference_promotion: bool = False,
        sync_files: bool = True,
    ) -> dict[str, Any]:
        """Insert or update a MemoryRecord while preserving prior versions in memory_history."""
        self._check_policy_before_store(record)

        with self._lock:
            existing = self.get(record.memory_id)
            action = "created"
            if existing is not None:
                # Never silently convert an INFERENCE into a confirmed FACT unless explicitly confirmed
                if (
                    (
                        existing.classification == "INFERENCE"
                        and record.classification == "FACT"
                        or existing.verification_state in {"INFERRED", "UNVERIFIED"}
                        and record.verification_state in {"USER_CONFIRMED", "SOURCE_SUPPORTED"}
                    )
                    and not allow_inference_promotion
                ):
                    raise ValueError(
                        f"Cannot silently promote INFERENCE '{record.memory_id}' to FACT "
                        "without explicit user confirmation (allow_inference_promotion=True)."
                    )
                if existing.model_dump() == record.model_dump():
                    return {"action": "unchanged", "memory_id": record.memory_id}
                self._conn.execute(
                    """
                    INSERT INTO memory_history (memory_id, previous_json, change_reason, changed_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        record.memory_id,
                        existing.model_dump_json(),
                        change_reason,
                        utc_now_iso(),
                    ),
                )
                action = "updated"

            vec = self._embed_record(record)
            self._conn.execute(
                """
                INSERT INTO personal_memories (
                    memory_id, memory_scope, category, classification, title, content,
                    source, created_at, last_confirmed_at, confidence, status, sensitivity,
                    expiration_or_review_date, tags_json, project_name, relations_json,
                    metadata_json, embedding_json, source_reference, evidence_quote, verification_state
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_id) DO UPDATE SET
                    memory_scope = excluded.memory_scope,
                    category = excluded.category,
                    classification = excluded.classification,
                    title = excluded.title,
                    content = excluded.content,
                    source = excluded.source,
                    last_confirmed_at = excluded.last_confirmed_at,
                    confidence = excluded.confidence,
                    status = excluded.status,
                    sensitivity = excluded.sensitivity,
                    expiration_or_review_date = excluded.expiration_or_review_date,
                    tags_json = excluded.tags_json,
                    project_name = excluded.project_name,
                    relations_json = excluded.relations_json,
                    metadata_json = excluded.metadata_json,
                    embedding_json = excluded.embedding_json,
                    source_reference = excluded.source_reference,
                    evidence_quote = excluded.evidence_quote,
                    verification_state = excluded.verification_state
                """,
                (
                    record.memory_id,
                    record.memory_scope,
                    record.category,
                    record.classification,
                    record.title,
                    record.content,
                    record.source,
                    record.created_at,
                    record.last_confirmed_at,
                    record.confidence,
                    record.status,
                    record.sensitivity,
                    record.expiration_or_review_date,
                    json.dumps(record.tags, ensure_ascii=False),
                    record.project_name,
                    json.dumps([r.model_dump() for r in record.relations], ensure_ascii=False),
                    json.dumps(record.metadata, ensure_ascii=False),
                    json.dumps(vec),
                    record.source_reference,
                    record.evidence_quote,
                    record.verification_state,
                ),
            )
            self._conn.commit()

        if sync_files and self.memory_dir is not None:
            self.export_structured_directory()
        return {"action": action, "memory_id": record.memory_id}

    def bulk_import(
        self,
        records: list[MemoryRecord],
        *,
        change_reason: str = "initial_seed_import",
    ) -> dict[str, int]:
        counts = {"created": 0, "updated": 0, "unchanged": 0}
        for rec in records:
            res = self.upsert(rec, change_reason=change_reason, sync_files=False)
            counts[res["action"]] += 1
        if self.memory_dir is not None:
            self.export_structured_directory()
        return counts

    def confirm_memory(
        self,
        memory_id: str,
        *,
        new_content: str | None = None,
        promote_to_fact: bool = False,
    ) -> MemoryRecord:
        """Explicitly confirm a memory (optionally updating content and promoting INFERENCE -> FACT)."""
        existing = self.get(memory_id)
        if existing is None:
            raise KeyError(f"Memory '{memory_id}' not found.")
        updated = existing.model_copy(
            update={
                "content": new_content.strip() if new_content is not None else existing.content,
                "classification": "FACT" if promote_to_fact else existing.classification,
                "status": "active",
                "confidence": max(existing.confidence, 0.95),
                "last_confirmed_at": utc_now_iso(),
                "verification_state": "USER_CONFIRMED",
                "source_reference": f"user_confirmation:{utc_now_iso()}",
                "evidence_quote": new_content.strip() if new_content else existing.evidence_quote,
            }
        )
        self.upsert(
            updated,
            change_reason="explicit_user_confirmation",
            allow_inference_promotion=promote_to_fact,
        )
        self._append_correction_log(
            {
                "memory_id": memory_id,
                "type": "confirmed",
                "previous_content": existing.content,
                "new_content": updated.content,
                "timestamp": utc_now_iso(),
            }
        )
        return updated

    def support_memory(self, memory_id: str, *, source_reference: str, evidence_quote: str) -> MemoryRecord:
        """Mark a legacy claim source-supported after a human/source audit.

        This is intentionally a store API, not an agent tool: the caller must
        supply a stable source reference and a quote from that source.
        """
        ref, quote = source_reference.strip(), evidence_quote.strip()
        if not ref or not quote:
            raise ValueError("Source-supported memories require both a source reference and evidence quote.")
        existing = self.get(memory_id)
        if existing is None:
            raise KeyError(f"Memory '{memory_id}' not found.")
        updated = existing.model_copy(update={
            "source_reference": ref,
            "evidence_quote": quote,
            "verification_state": "SOURCE_SUPPORTED",
            "status": "active",
            "confidence": max(existing.confidence, 0.75),
        })
        self.upsert(updated, change_reason="source_audit_supported", allow_inference_promotion=True)
        self._append_correction_log({
            "memory_id": memory_id,
            "type": "source_supported",
            "source_reference": ref,
            "evidence_quote": quote,
            "timestamp": utc_now_iso(),
        })
        return updated

    def supersede_memory(
        self,
        old_memory_id: str,
        new_record: MemoryRecord,
        *,
        reason: str = "user_update",
    ) -> dict[str, Any]:
        """Preserve historical record as superseded and link it to the newer confirmed record."""
        old = self.get(old_memory_id)
        if old is None:
            raise KeyError(f"Memory '{old_memory_id}' not found.")
        archived_old = old.model_copy(
            update={
                "status": "superseded",
                "relations": [
                    *old.relations,
                    MemoryRelation(
                        relation_type="superseded_by",
                        target_id=new_record.memory_id,
                        note=reason,
                    ),
                ],
            }
        )
        linked_new = new_record.model_copy(
            update={
                "relations": [
                    *new_record.relations,
                    MemoryRelation(
                        relation_type="supersedes",
                        target_id=old_memory_id,
                        note=reason,
                    ),
                ]
            }
        )
        self.upsert(archived_old, change_reason=f"superseded:{reason}", sync_files=False)
        res = self.upsert(linked_new, change_reason=f"supersedes:{old_memory_id}")
        self._append_correction_log(
            {
                "memory_id": old_memory_id,
                "replaced_by": new_record.memory_id,
                "type": "superseded",
                "reason": reason,
                "timestamp": utc_now_iso(),
            }
        )
        return res

    def _append_correction_log(self, entry: dict[str, Any]) -> None:
        if self.memory_dir is None:
            return
        path = self.memory_dir / "feedback" / "corrections.json"
        try:
            existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except Exception:
            existing = []
        existing.append(entry)
        path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def log_interaction_retrieval(
        self,
        user_text: str,
        context_tags: list[str],
        retrieved_ids: list[str],
    ) -> None:
        if self.memory_dir is None or contains_sensitive_credential(user_text):
            return
        inter_db = self.memory_dir / "interactions" / "interaction_history.db"
        with self._lock:
            iconn = sqlite3.connect(str(inter_db))
            iconn.execute(
                """
                INSERT INTO interaction_events (user_text, context_tags, retrieved_ids_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    user_text[:1000],
                    ",".join(context_tags),
                    json.dumps(retrieved_ids),
                    utc_now_iso(),
                ),
            )
            iconn.commit()
            iconn.close()

    def _row_to_record(self, row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            memory_id=row["memory_id"],
            memory_scope=row["memory_scope"],
            category=row["category"],
            classification=row["classification"],
            title=row["title"],
            content=row["content"],
            source=row["source"],
            source_reference=row["source_reference"],
            evidence_quote=row["evidence_quote"],
            verification_state=row["verification_state"],
            created_at=row["created_at"],
            last_confirmed_at=row["last_confirmed_at"],
            confidence=float(row["confidence"]),
            status=row["status"],
            sensitivity=row["sensitivity"],
            expiration_or_review_date=row["expiration_or_review_date"],
            tags=json.loads(row["tags_json"]),
            project_name=row["project_name"],
            relations=[MemoryRelation.model_validate(r) for r in json.loads(row["relations_json"])],
            metadata=json.loads(row["metadata_json"]),
        )

    def get(self, memory_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM personal_memories WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_records(
        self,
        *,
        category: MemoryCategory | None = None,
        scope: MemoryScope | None = None,
        classification: MemoryClassification | None = None,
        status: MemoryStatus | None = None,
        include_restricted: bool = False,
        include_excluded: bool = False,
        limit: int = 200,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if category is not None:
            clauses.append("category = ?")
            params.append(category)
        elif not include_restricted:
            clauses.append("category != 'restricted_sensitive'")
        if scope is not None:
            clauses.append("memory_scope = ?")
            params.append(scope)
        if classification is not None:
            clauses.append("classification = ?")
            params.append(classification)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        elif not include_excluded:
            clauses.append("status NOT IN ('excluded', 'archived', 'superseded')")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM personal_memories {where} ORDER BY category ASC, memory_id ASC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def list_with_embeddings(
        self,
        *,
        include_restricted: bool = False,
        include_unverified: bool = False,
    ) -> list[tuple[MemoryRecord, list[float]]]:
        clause = (
            "WHERE status NOT IN ('excluded', 'archived', 'superseded')"
            + ("" if include_restricted else " AND category != 'restricted_sensitive'")
            + ("" if include_unverified else " AND verification_state IN ('USER_CONFIRMED', 'SOURCE_SUPPORTED')")
        )
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM personal_memories {clause}"
            ).fetchall()
        return [(self._row_to_record(r), json.loads(r["embedding_json"])) for r in rows]

    def get_history(self, memory_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, memory_id, previous_json, change_reason, changed_at
                FROM memory_history
                WHERE memory_id = ?
                ORDER BY id DESC
                """,
                (memory_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete(self, memory_id: str, *, sync_files: bool = True) -> bool:
        with self._lock:
            existing = self.get(memory_id)
            if existing is None:
                return False
            self._conn.execute(
                """
                INSERT INTO memory_history (memory_id, previous_json, change_reason, changed_at)
                VALUES (?, ?, 'deleted_by_user', ?)
                """,
                (memory_id, existing.model_dump_json(), utc_now_iso()),
            )
            cursor = self._conn.execute(
                "DELETE FROM personal_memories WHERE memory_id = ?",
                (memory_id,),
            )
            self._conn.commit()
            deleted = cursor.rowcount > 0
        if deleted and sync_files and self.memory_dir is not None:
            self.export_structured_directory()
        return deleted

    def category_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT category, COUNT(*) AS cnt
                FROM personal_memories
                WHERE status NOT IN ('excluded', 'archived', 'superseded')
                GROUP BY category
                ORDER BY category ASC
                """
            ).fetchall()
        counts = {cat: 0 for cat in ALL_MEMORY_CATEGORIES}
        for row in rows:
            counts[str(row["category"])] = int(row["cnt"])
        return counts

    def migrate_legacy_records_v2(self) -> dict[str, int]:
        """Conservatively label legacy records whose source cannot be audited.

        The caller must create a backup first. Existing text and classification are
        preserved in memory_history; no record is deleted.
        """
        records = self.list_records(include_restricted=True, include_excluded=True, limit=10000)
        counts = {"updated": 0, "already_v2": 0}
        for rec in records:
            if rec.verification_state != "UNVERIFIED" or rec.source_reference or rec.metadata.get("migration_v2"):
                counts["already_v2"] += 1
                continue
            updated = rec.model_copy(update={
                "status": "needs_confirmation" if rec.status == "active" else rec.status,
                "confidence": min(rec.confidence, 0.49),
                "source_reference": None,
                "evidence_quote": None,
                "metadata": {**rec.metadata, "migration_v2": {
                    "reason": "Legacy source label does not identify an auditable source message.",
                    "previous_status": rec.status,
                    "previous_confidence": rec.confidence,
                    "migrated_at": utc_now_iso(),
                }},
            })
            self.upsert(updated, change_reason="schema_v2_unverified_legacy_source", sync_files=False)
            counts["updated"] += 1
        if self.memory_dir is not None:
            self.export_structured_directory()
        return counts

    def export_structured_directory(self) -> Path:
        """Materialize clean, categorized JSON files + vector index + manifest under memory_dir."""
        if self.memory_dir is None:
            raise RuntimeError("memory_dir is not configured.")
        self._init_memory_dirs()

        all_rows = self.list_with_embeddings(include_restricted=True, include_unverified=True)
        grouped: dict[str, list[dict[str, Any]]] = {
            "profile/identity.json": [],
            "profile/communication.json": [],
            "profile/preferences.json": [],
            "profile/goals.json": [],
            "knowledge/education.json": [],
            "knowledge/career.json": [],
            "knowledge/skills.json": [],
            "knowledge/business.json": [],
            "knowledge/environment.json": [],
            "knowledge/financial_context.json": [],
            "knowledge/historical_context.json": [],
        }
        vectors: dict[str, list[float]] = {}

        for rec, vec in all_rows:
            vectors[rec.memory_id] = [round(v, 5) for v in vec]
            if rec.category == "projects":
                rel_path = f"projects/{_safe_project_slug(rec.project_name)}.json"
            else:
                rel_path = _CATEGORY_FILE_MAP.get(rec.category, "profile/identity.json")
            grouped.setdefault(rel_path, []).append(rec.model_dump())

        for rel_path, items in grouped.items():
            target = self.memory_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(items, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

        vec_path = self.memory_dir / "retrieval" / "vector_index" / "embeddings.json"
        vec_path.write_text(
            json.dumps(
                {
                    "embedder": type(self.embedder).__name__,
                    "updated_at": utc_now_iso(),
                    "record_count": len(vectors),
                    "vectors": vectors,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        manifest = {
            "schema_version": "2.0",
            "updated_at": utc_now_iso(),
            "storage_mode": "local_only",
            "sqlite_db": str(self.db_path),
            "total_records": len(all_rows),
            "eligible_profile_records": sum(r.verification_state in {"USER_CONFIRMED", "SOURCE_SUPPORTED"} and r.status == "active" for r, _ in all_rows),
            "needs_review_records": sum(r.status == "needs_confirmation" or r.verification_state in {"INFERRED", "UNVERIFIED", "CONFLICTED", "OUTDATED"} for r, _ in all_rows),
            "category_counts": self.category_counts(),
            "files": sorted(grouped.keys()),
            "restricted_sensitive_enabled": False,
        }
        manifest_path = self.memory_dir / "memory_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return manifest_path

    def export_json_bundle(self, include_restricted: bool = False) -> str:
        records = self.list_records(include_restricted=include_restricted, limit=1000)
        return json.dumps(
            {
                "exported_at": utc_now_iso(),
                "count": len(records),
                "records": [r.model_dump() for r in records],
            },
            indent=2,
            ensure_ascii=False,
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()
