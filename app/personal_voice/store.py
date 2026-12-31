import hashlib
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.rag.embeddings import LocalHashEmbedder, cosine_similarity


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _content_hash(conv_id: str, user_text: str) -> str:
    h = hashlib.sha256(f"{conv_id}\0{user_text.strip()}".encode("utf-8")).hexdigest()
    return h[:24]


_FTS_TOKEN_RE = re.compile(r"[\w\u0600-\u06ff]{2,}", re.UNICODE)


class PersonalVoiceStore:
    """Isolated local SQLite WAL + FTS5 store for user communication examples & conversation history.

    Stored inside `~/.rivo-private/personal_voice.db` (chmod 600, completely outside Git).
    Supports fast full-text + cosine retrieval, exclusion/deletion controls, and feedback tracking.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._embedder = LocalHashEmbedder(dims=192)
        self._init_schema()
        if str(self.db_path) != ":memory:":
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass

    def _init_schema(self) -> None:
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                conv_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'chatgpt_export',
                context TEXT NOT NULL DEFAULT 'general',
                created_at TEXT NOT NULL,
                message_count INTEGER NOT NULL DEFAULT 0,
                excluded INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content_hash TEXT NOT NULL UNIQUE,
                conv_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'chatgpt_export',
                user_text TEXT NOT NULL,
                assistant_text TEXT NOT NULL DEFAULT '',
                language_mix TEXT NOT NULL DEFAULT 'en',
                context TEXT NOT NULL DEFAULT 'general',
                message_type TEXT NOT NULL DEFAULT 'conversational',
                word_count INTEGER NOT NULL DEFAULT 0,
                is_lowercase INTEGER NOT NULL DEFAULT 0,
                is_correction INTEGER NOT NULL DEFAULT 0,
                feedback_score INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                excluded INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS interactions_fts USING fts5(
                user_text,
                assistant_text,
                title,
                content='interactions',
                content_rowid='id',
                tokenize='unicode61'
            )
            """
        )
        self._conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS interactions_ai AFTER INSERT ON interactions BEGIN
                INSERT INTO interactions_fts(rowid, user_text, assistant_text, title)
                VALUES (new.id, new.user_text, new.assistant_text, new.title);
            END
            """
        )
        self._conn.execute(
            """
            CREATE TRIGGER IF NOT EXISTS interactions_ad AFTER DELETE ON interactions BEGIN
                INSERT INTO interactions_fts(interactions_fts, rowid, user_text, assistant_text, title)
                VALUES ('delete', old.id, old.user_text, old.assistant_text, old.title);
            END
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                interaction_id INTEGER,
                feedback_type TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_inter_ctx ON interactions(context, excluded)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_inter_lang ON interactions(language_mix, excluded)"
        )
        self._conn.commit()

    def upsert_conversation(
        self,
        *,
        conv_id: str,
        title: str,
        source: str,
        context: str,
        created_at: str,
        message_count: int,
        commit: bool = True,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO conversations (conv_id, title, source, context, created_at, message_count)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(conv_id) DO UPDATE SET
                title = excluded.title,
                context = excluded.context,
                message_count = excluded.message_count
            """,
            (conv_id, title[:200], source, context, created_at, message_count),
        )
        if commit:
            self._conn.commit()

    def add_interaction(
        self,
        *,
        conv_id: str,
        title: str = "",
        source: str = "rivo_live",
        user_text: str,
        assistant_text: str = "",
        language_mix: str = "en",
        context: str = "general",
        message_type: str = "conversational",
        word_count: int = 0,
        is_lowercase: bool = False,
        is_correction: bool = False,
        feedback_score: int = 0,
        created_at: str | None = None,
        commit: bool = True,
    ) -> bool:
        chash = _content_hash(conv_id, user_text)
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO interactions (
                content_hash, conv_id, title, source, user_text, assistant_text,
                language_mix, context, message_type, word_count, is_lowercase,
                is_correction, feedback_score, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chash,
                conv_id,
                title[:200],
                source,
                user_text,
                assistant_text,
                language_mix,
                context,
                message_type,
                word_count,
                1 if is_lowercase else 0,
                1 if is_correction else 0,
                feedback_score,
                created_at or _utc_now_iso(),
            ),
        )
        if commit:
            self._conn.commit()
        return cur.rowcount > 0

    def commit(self) -> None:
        self._conn.commit()

    def set_excluded(self, interaction_id: int, excluded: bool) -> None:
        self._conn.execute(
            "UPDATE interactions SET excluded = ? WHERE id = ?",
            (1 if excluded else 0, interaction_id),
        )
        self._conn.commit()

    def delete_interaction(self, interaction_id: int) -> None:
        self._conn.execute("DELETE FROM interactions WHERE id = ?", (interaction_id,))
        self._conn.commit()

    def record_feedback(
        self,
        *,
        interaction_id: int | None,
        feedback_type: str,
        note: str = "",
        delta: int = 0,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO feedback_log (interaction_id, feedback_type, note, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (interaction_id, feedback_type, note[:500], _utc_now_iso()),
        )
        if interaction_id is not None and delta != 0:
            self._conn.execute(
                "UPDATE interactions SET feedback_score = feedback_score + ? WHERE id = ?",
                (delta, interaction_id),
            )
        self._conn.commit()

    def list_interactions(
        self,
        *,
        limit: int = 100,
        context: str | None = None,
        include_excluded: bool = False,
    ) -> list[dict[str, Any]]:
        where: list[str] = []
        params: list[Any] = []
        if not include_excluded:
            where.append("excluded = 0")
        if context and context != "all":
            where.append("context = ?")
            params.append(context)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self._conn.execute(
            f"""
            SELECT id, conv_id, title, source, user_text, assistant_text,
                   language_mix, context, message_type, word_count, is_lowercase,
                   is_correction, feedback_score, created_at, excluded
            FROM interactions
            {clause}
            ORDER BY id DESC
            LIMIT ?
            """,
            (*params, max(1, min(limit, 500))),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_interactions(
        self,
        query: str,
        *,
        context: str | None = None,
        limit: int = 5,
        prefer_concise_user: bool = False,
    ) -> list[dict[str, Any]]:
        """Hybrid FTS5 + bilingual cosine-similarity retrieval across personal interactions."""
        tokens = _FTS_TOKEN_RE.findall(query.lower())
        candidates: list[dict[str, Any]] = []

        if tokens:
            # Build safe FTS5 OR expression quoting each token so punctuation never causes syntax errors
            fts_expr = " OR ".join(f'"{t}"' for t in tokens[:8])
            ctx_sql = "AND i.context = ?" if (context and context != "all") else ""
            params: list[Any] = [fts_expr]
            if context and context != "all":
                params.append(context)
            params.append(60)
            try:
                rows = self._conn.execute(
                    f"""
                    SELECT i.id, i.conv_id, i.title, i.source, i.user_text, i.assistant_text,
                           i.language_mix, i.context, i.message_type, i.word_count,
                           i.is_lowercase, i.is_correction, i.feedback_score, i.created_at
                    FROM interactions_fts f
                    JOIN interactions i ON i.id = f.rowid
                    WHERE interactions_fts MATCH ? AND i.excluded = 0 {ctx_sql}
                    ORDER BY bm25(interactions_fts)
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
                candidates = [dict(r) for r in rows]
            except sqlite3.OperationalError:
                candidates = []

        if not candidates:
            # Fallback to recent examples in the same context (important for pure style grounding)
            candidates = self.list_interactions(limit=40, context=context)

        if not candidates:
            return []

        q_vec = self._embedder.embed([query])[0]
        doc_texts = [f"{row['title']} {row['user_text']}" for row in candidates]
        doc_vecs = self._embedder.embed(doc_texts)
        scored: list[tuple[float, dict[str, Any]]] = []
        for row, d_vec in zip(candidates, doc_vecs):
            sim = cosine_similarity(q_vec, d_vec)
            bonus = 0.0
            if context and row["context"] == context:
                bonus += 0.12
            if row["feedback_score"] > 0:
                bonus += 0.10
            elif row["feedback_score"] < 0:
                bonus -= 0.20
            if prefer_concise_user and 3 <= int(row["word_count"]) <= 35:
                bonus += 0.08
            scored.append((round(sim + bonus, 4), row))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        out: list[dict[str, Any]] = []
        for score, row in scored[: max(1, min(limit, 20))]:
            out.append({**row, "score": score})
        return out

    def compute_stats(self) -> dict[str, Any]:
        conv_count = int(
            self._conn.execute("SELECT COUNT(*) FROM conversations WHERE excluded = 0").fetchone()[0]
        )
        total_inter = int(
            self._conn.execute("SELECT COUNT(*) FROM interactions WHERE excluded = 0").fetchone()[0]
        )
        excluded_inter = int(
            self._conn.execute("SELECT COUNT(*) FROM interactions WHERE excluded = 1").fetchone()[0]
        )
        lang_rows = self._conn.execute(
            "SELECT language_mix, COUNT(*) AS cnt FROM interactions WHERE excluded = 0 GROUP BY language_mix"
        ).fetchall()
        ctx_rows = self._conn.execute(
            "SELECT context, COUNT(*) AS cnt FROM interactions WHERE excluded = 0 GROUP BY context"
        ).fetchall()
        type_rows = self._conn.execute(
            "SELECT message_type, COUNT(*) AS cnt FROM interactions WHERE excluded = 0 GROUP BY message_type"
        ).fetchall()
        src_rows = self._conn.execute(
            "SELECT source, COUNT(*) AS cnt FROM interactions WHERE excluded = 0 GROUP BY source"
        ).fetchall()
        feedback_count = int(self._conn.execute("SELECT COUNT(*) FROM feedback_log").fetchone()[0])

        return {
            "conversations": conv_count,
            "interactions": total_inter,
            "excluded_interactions": excluded_inter,
            "feedback_events": feedback_count,
            "languages": {r["language_mix"]: int(r["cnt"]) for r in lang_rows},
            "contexts": {r["context"]: int(r["cnt"]) for r in ctx_rows},
            "message_types": {r["message_type"]: int(r["cnt"]) for r in type_rows},
            "sources": {r["source"]: int(r["cnt"]) for r in src_rows},
        }

    def iter_active_interactions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, conv_id, title, source, user_text, assistant_text,
                   language_mix, context, message_type, word_count, is_lowercase,
                   is_correction, feedback_score, created_at
            FROM interactions
            WHERE excluded = 0
            ORDER BY id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()
