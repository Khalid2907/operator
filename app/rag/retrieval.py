import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.rag.embeddings import Embedder, LocalHashEmbedder, cosine_similarity
from app.tools.registry import ToolRegistry, ToolSpec

INDEXABLE_EXTENSIONS = {".txt", ".md", ".py", ".json", ".csv", ".log", ".yaml", ".yml"}
MAX_INDEX_FILE_BYTES = 200_000


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def chunk_text(text: str, chunk_size: int = 600, overlap: int = 100) -> list[str]:
    """Split text into overlapping character chunks preserving readability."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive.")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be >= 0 and < chunk_size.")

    chunks: list[str] = []
    start = 0
    length = len(cleaned)
    while start < length:
        end = min(start + chunk_size, length)
        chunk = cleaned[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= length:
            break
        start = end - overlap
    return chunks


class KnowledgeBase:
    """SQLite-backed local RAG store with chunking, embeddings, and cosine search."""

    def __init__(
        self,
        db_path: Path | str = "data/operator.db",
        *,
        embedder: Embedder | None = None,
        chunk_size: int = 600,
        overlap: int = 100,
    ) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder: Embedder = embedder or LocalHashEmbedder()
        self.chunk_size = chunk_size
        self.overlap = overlap
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_path TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rag_source ON rag_chunks(source_path)"
        )
        self._conn.commit()

    def index_text(self, source_path: str, text: str) -> int:
        """Chunk, embed, and store a document (replaces previous chunks for source_path)."""
        chunks = chunk_text(text, chunk_size=self.chunk_size, overlap=self.overlap)
        self._conn.execute("DELETE FROM rag_chunks WHERE source_path = ?", (source_path,))
        if not chunks:
            self._conn.commit()
            return 0

        vectors = self.embedder.embed(chunks)
        now = _utc_now_iso()
        rows = [
            (source_path, idx, chunk, json.dumps(vec), now)
            for idx, (chunk, vec) in enumerate(zip(chunks, vectors))
        ]
        self._conn.executemany(
            """
            INSERT INTO rag_chunks (source_path, chunk_index, content, embedding_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
        return len(rows)

    def index_directory(self, root_dir: Path) -> dict[str, int]:
        """Index all supported UTF-8 text files inside root_dir."""
        root = root_dir.resolve()
        files_indexed = 0
        chunks_indexed = 0

        if not root.exists():
            return {"files_indexed": 0, "chunks_indexed": 0}

        for item in sorted(root.rglob("*")):
            if not item.is_file():
                continue
            resolved = item.resolve()
            if not resolved.is_relative_to(root):
                continue
            if item.suffix.lower() not in INDEXABLE_EXTENSIONS:
                continue
            if item.stat().st_size > MAX_INDEX_FILE_BYTES:
                continue

            text = item.read_text(encoding="utf-8", errors="replace")
            rel = str(item.relative_to(root))
            count = self.index_text(rel, text)
            if count > 0:
                files_indexed += 1
                chunks_indexed += count

        return {"files_indexed": files_indexed, "chunks_indexed": chunks_indexed}

    def search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """Retrieve top_k chunks ranked by cosine similarity."""
        clean_query = query.strip()
        if not clean_query:
            return []

        query_vec = self.embedder.embed([clean_query])[0]
        rows = self._conn.execute(
            "SELECT source_path, chunk_index, content, embedding_json FROM rag_chunks"
        ).fetchall()

        scored: list[dict[str, Any]] = []
        for row in rows:
            vec = json.loads(row["embedding_json"])
            score = cosine_similarity(query_vec, vec)
            if score > 0.0:
                scored.append(
                    {
                        "source_path": row["source_path"],
                        "chunk_index": row["chunk_index"],
                        "score": round(score, 4),
                        "content": row["content"],
                    }
                )

        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_k]

    def stats(self) -> dict[str, int]:
        row = self._conn.execute(
            "SELECT COUNT(*) AS chunks, COUNT(DISTINCT source_path) AS documents FROM rag_chunks"
        ).fetchone()
        return {"documents": int(row["documents"]), "chunks": int(row["chunks"])}

    def close(self) -> None:
        self._conn.close()


class IndexWorkspaceArgs(BaseModel):
    pass


class SearchKnowledgeArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="Question or topic to search in indexed local documents")
    top_k: int = Field(default=4, ge=1, le=10, description="Maximum number of matching chunks to return")


def register_rag_tools(
    registry: ToolRegistry,
    kb: KnowledgeBase,
    allowed_root: Path,
) -> None:
    """Register local RAG indexing and semantic search tools."""

    def index_workspace_documents() -> dict[str, int]:
        return kb.index_directory(allowed_root)

    def search_knowledge_base(query: str, top_k: int = 4) -> dict[str, Any]:
        hits = kb.search(query=query, top_k=top_k)
        return {
            "query": query,
            "matches": hits,
            "stats": kb.stats(),
        }

    registry.register(
        ToolSpec(
            name="index_workspace_documents",
            description="Index text and markdown documents inside the workspace for semantic search.",
            args_model=IndexWorkspaceArgs,
            handler=index_workspace_documents,
            risk_level="safe",
        )
    )
    registry.register(
        ToolSpec(
            name="search_knowledge_base",
            description="Search indexed local workspace documents using semantic retrieval (RAG).",
            args_model=SearchKnowledgeArgs,
            handler=search_knowledge_base,
            risk_level="safe",
        )
    )
