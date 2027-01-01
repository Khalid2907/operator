import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.memory.models import (
    MemoryCategory,
    MemoryClassification,
    MemoryRecord,
    RetrievalHit,
)
from app.memory.retriever import MemoryRetriever
from app.memory.store import PersonalMemoryStore, contains_sensitive_credential
from app.rag.embeddings import Embedder
from app.tools.registry import ToolRegistry, ToolSpec


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryManager:
    """Unified facade combining lightweight KV notes and the structured PersonalMemoryStore.

    Supports task-scoped contextual retrieval (never dumping the full user biography
    into every system prompt) while remaining backwards-compatible with simple KV memory calls.
    """

    def __init__(
        self,
        db_path: Path | str = "data/rivo.db",
        *,
        memory_dir: Path | str | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

        resolved_dir = (
            memory_dir
            if memory_dir is not None
            else (None if str(self.db_path) == ":memory:" else "data/personal_memory")
        )
        self.personal = PersonalMemoryStore(
            db_path=self.db_path,
            memory_dir=resolved_dir,
            embedder=embedder,
        )
        self.retriever = MemoryRetriever(self.personal)

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def save(self, key: str, value: str, category: str = "general") -> dict[str, str]:
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("Memory key cannot be empty.")
        if contains_sensitive_credential(f"{clean_key}: {value}"):
            raise PermissionError(
                "Refused to store memory: detected password, API key, or private credential."
            )
        now = _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO memories (key, value, category, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                category = excluded.category,
                updated_at = excluded.updated_at
            """,
            (clean_key, value.strip(), category.strip() or "general", now),
        )
        self._conn.commit()
        return {"key": clean_key, "value": value.strip(), "category": category.strip() or "general"}

    def recall(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        pattern = f"%{query.strip()}%"
        rows = self._conn.execute(
            """
            SELECT key, value, category, updated_at
            FROM memories
            WHERE key LIKE ? OR value LIKE ? OR category LIKE ?
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (pattern, pattern, pattern, limit),
        ).fetchall()
        results = [{**dict(row), "verification_state": "UNVERIFIED"} for row in rows]

        # Also include relevant structured personal/project memories
        if len(results) < limit:
            hits = self.retriever.retrieve(query, top_k=limit - len(results))
            for hit in hits:
                rec = hit.record
                results.append(
                    {
                        "key": rec.memory_id,
                        "title": rec.title,
                        "value": rec.content,
                        "category": rec.category,
                        "classification": rec.classification,
                        "status": rec.status,
                        "score": hit.score,
                        "matched_via": hit.matched_via,
                        "verification_state": rec.verification_state,
                        "source_reference": rec.source_reference,
                        "evidence_quote": rec.evidence_quote,
                    }
                )
        return results

    def retrieve_relevant(
        self,
        query: str,
        *,
        top_k: int = 6,
        log_retrieval: bool = False,
    ) -> list[RetrievalHit]:
        return self.retriever.retrieve(query, top_k=top_k, log_retrieval=log_retrieval)

    def list_all(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT key, value, category, updated_at
            FROM memories
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete(self, key: str) -> bool:
        cursor = self._conn.execute("DELETE FROM memories WHERE key = ?", (key.strip(),))
        self._conn.commit()
        kv_deleted = cursor.rowcount > 0
        pm_deleted = self.personal.delete(key.strip())
        return kv_deleted or pm_deleted

    def format_context(self, limit: int = 10, *, query: str | None = None) -> str:
        """Build targeted context from verified records only."""
        sections: list[str] = []

        if query:
            structured_ctx = self.retriever.format_prompt_context(
                query,
                top_k=min(limit, 6),
                log_retrieval=True,
            )
            if structured_ctx:
                sections.append(structured_ctx)

        return "\n\n".join(sections)

    def profile_summary(self, profile_type: str, *, query: str | None = None) -> dict[str, Any]:
        """Return purpose-specific verified records without synthesizing traits."""
        category_sets = {
            "full": {"identity", "education", "career", "skills", "communication_style", "preferences", "business", "technical_environment", "goals"},
            "technical": {"skills", "technical_environment", "projects"},
            "professional": {"career", "business", "skills", "goals"},
            "project": {"projects", "business", "technical_environment"},
            "communication": {"communication_style"},
        }
        if profile_type not in category_sets:
            raise ValueError(f"Unknown profile type: {profile_type}")
        records = self.personal.list_records(limit=1000)
        selected = [r for r in records if r.category in category_sets[profile_type] and r.verification_state in {"USER_CONFIRMED", "SOURCE_SUPPORTED"} and r.status == "active"]
        if query:
            terms = set(query.casefold().split())
            selected = [r for r in selected if terms.intersection((r.title + " " + r.content + " " + " ".join(r.tags)).casefold().split())]
        return {
            "profile_type": profile_type,
            "records": [r.model_dump() for r in selected],
            "message": "No verified relevant records are available." if not selected else None,
        }

    def close(self) -> None:
        self.personal.close()
        self._conn.close()


class SaveMemoryArgs(BaseModel):
    key: str = Field(..., min_length=1, max_length=100, description="Short identifier for the fact or preference")
    value: str = Field(..., min_length=1, max_length=1000, description="Value to remember")
    category: str = Field(default="general", max_length=50, description="Category such as 'preference', 'profile', or 'project'")


class RecallMemoryArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="Topic or keyword to retrieve relevant personal, project, or saved memories")


class SaveStructuredMemoryArgs(BaseModel):
    memory_id: str = Field(..., min_length=1, max_length=120, description="Stable slug ID, e.g. 'pref_study_schedule'")
    category: MemoryCategory = Field(..., description="Structured memory category")
    classification: MemoryClassification = Field(..., description="FACT, PREFERENCE, GOAL, PROJECT, HISTORICAL, INFERENCE, or UNKNOWN")
    title: str = Field(..., min_length=1, max_length=200, description="Concise title")
    content: str = Field(..., min_length=1, max_length=2000, description="Memory details")
    tags: list[str] = Field(default_factory=list, description="Searchable keywords")


class ListMemoriesArgs(BaseModel):
    pass


class AuditMemoriesArgs(BaseModel):
    category: MemoryCategory | None = None


class ProfileSummaryArgs(BaseModel):
    profile_type: str = Field(..., description="full, technical, professional, project, or communication")
    query: str | None = None


def register_memory_tools(registry: ToolRegistry, memory: MemoryManager) -> None:
    """Register persistent and structured contextual memory tools in the ToolRegistry."""

    def save_memory(key: str, value: str, category: str = "general") -> dict[str, str]:
        return memory.save(key=key, value=value, category=category)

    def recall_memory(query: str) -> list[dict[str, Any]]:
        return memory.recall(query=query)

    def list_memories() -> list[dict[str, Any]]:
        return memory.list_all()

    def audit_personal_memories(category: MemoryCategory | None = None) -> list[dict[str, Any]]:
        """Return records with verification and provenance, including records excluded from prompts."""
        records = memory.personal.list_records(category=category, include_restricted=True, include_excluded=True)
        return [{"record": record.model_dump(), "history": memory.personal.get_history(record.memory_id)} for record in records]

    def get_factual_profile(profile_type: str, query: str | None = None) -> dict[str, Any]:
        return memory.profile_summary(profile_type, query=query)

    def save_structured_memory(
        memory_id: str,
        category: MemoryCategory,
        classification: MemoryClassification,
        title: str,
        content: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        scope = "project" if category in {"projects", "business", "technical_environment"} else "personal"
        rec = MemoryRecord(
            memory_id=memory_id,
            memory_scope=scope,
            category=category,
            classification=classification,
            title=title,
            content=content,
            source="agent_tool",
            created_at=_utc_now_iso(),
            confidence=0.75 if classification == "INFERENCE" else 0.9,
            status="needs_confirmation",
            verification_state="INFERRED" if classification == "INFERENCE" else "UNVERIFIED",
            tags=tags or [],
        )
        return memory.personal.upsert(rec, change_reason="saved_via_tool")

    registry.register(
        ToolSpec(
            name="save_memory",
            description="Store a persistent user preference, fact, or note in local memory.",
            args_model=SaveMemoryArgs,
            handler=save_memory,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="get_factual_profile",
            description="Build a purpose-specific factual profile from verified memory records only. Supports full, technical, professional, project, or communication.",
            args_model=ProfileSummaryArgs,
            handler=get_factual_profile,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="recall_memory",
            description="Retrieve relevant personal, project, preference, or saved memories for a topic.",
            args_model=RecallMemoryArgs,
            handler=recall_memory,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="list_memories",
            description="List saved quick memory notes.",
            args_model=ListMemoriesArgs,
            handler=list_memories,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="audit_personal_memories",
            description="Inspect all structured personal memory records, including unverified records, with source, evidence, and verification state. Use when asked what is known, verified, uncertain, or where a memory came from.",
            args_model=AuditMemoriesArgs,
            handler=audit_personal_memories,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="save_structured_memory",
            description="Store or version-update a classified structured personal/project memory record.",
            args_model=SaveStructuredMemoryArgs,
            handler=save_structured_memory,
            risk_level="safe",
        )
    )
