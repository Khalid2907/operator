import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.tools.registry import ToolRegistry, ToolSpec


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryManager:
    """SQLite-backed persistent key/value memory for user preferences and facts."""

    def __init__(self, db_path: Path | str = "data/operator.db") -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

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
        return [dict(row) for row in rows]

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
        return cursor.rowcount > 0

    def format_context(self, limit: int = 10) -> str:
        items = self.list_all(limit=limit)
        if not items:
            return ""
        lines = ["Known user preferences and memories:"]
        for item in items:
            lines.append(f"- [{item['category']}] {item['key']}: {item['value']}")
        return "\n".join(lines)

    def close(self) -> None:
        self._conn.close()


class SaveMemoryArgs(BaseModel):
    key: str = Field(..., min_length=1, max_length=100, description="Short identifier for the fact or preference")
    value: str = Field(..., min_length=1, max_length=1000, description="Value to remember")
    category: str = Field(default="general", max_length=50, description="Category such as 'preference', 'profile', or 'project'")


class RecallMemoryArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="Keyword to search stored memories")


class ListMemoriesArgs(BaseModel):
    pass


def register_memory_tools(registry: ToolRegistry, memory: MemoryManager) -> None:
    """Register persistent memory tools in the ToolRegistry."""

    def save_memory(key: str, value: str, category: str = "general") -> dict[str, str]:
        return memory.save(key=key, value=value, category=category)

    def recall_memory(query: str) -> list[dict[str, Any]]:
        return memory.recall(query=query)

    def list_memories() -> list[dict[str, Any]]:
        return memory.list_all()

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
            name="recall_memory",
            description="Search stored user preferences and facts by keyword.",
            args_model=RecallMemoryArgs,
            handler=recall_memory,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="list_memories",
            description="List all stored user preferences and facts.",
            args_model=ListMemoriesArgs,
            handler=list_memories,
            risk_level="safe",
        )
    )
