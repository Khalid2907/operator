import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskStore:
    """SQLite persistence for task runs, token telemetry, and security audit events."""

    def __init__(self, db_path: Path | str = "data/rivo.db") -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                goal TEXT NOT NULL,
                model TEXT NOT NULL,
                plan_json TEXT,
                status TEXT NOT NULL,
                final_answer TEXT,
                total_steps INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                eval_tokens INTEGER NOT NULL DEFAULT 0,
                tools_routed INTEGER NOT NULL DEFAULT 0,
                tools_total INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        # Backwards-compatible additive migration for existing SQLite databases
        existing_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tasks)").fetchall()
        }
        for col in ("prompt_tokens", "eval_tokens", "tools_routed", "tools_total"):
            if col not in existing_cols:
                self._conn.execute(
                    f"ALTER TABLE tasks ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
                )

        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tool_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                step_number INTEGER NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                risk_level TEXT,
                decision TEXT,
                ok INTEGER NOT NULL,
                result_json TEXT NOT NULL,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                receipt_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
            """
        )
        tool_event_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(tool_events)").fetchall()
        }
        if "receipt_json" not in tool_event_cols:
            self._conn.execute("ALTER TABLE tool_events ADD COLUMN receipt_json TEXT")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS task_checkpoints (
                task_id INTEGER PRIMARY KEY,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT,
                completed_steps_json TEXT NOT NULL DEFAULT '[]',
                session_json TEXT NOT NULL DEFAULT '{}',
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversation_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tools_json TEXT NOT NULL DEFAULT '[]',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            )
            """
        )
        self._conn.commit()

    def start_task(
        self,
        goal: str,
        model: str,
        plan_json: str | None = None,
    ) -> int:
        cursor = self._conn.execute(
            """
            INSERT INTO tasks (goal, model, plan_json, status, created_at)
            VALUES (?, ?, ?, 'running', ?)
            """,
            (goal, model, plan_json, _utc_now_iso()),
        )
        self._conn.commit()
        if cursor.lastrowid is None:
            raise RuntimeError("Failed to retrieve inserted task ID.")
        return cursor.lastrowid

    def log_tool_event(
        self,
        *,
        task_id: int,
        step_number: int,
        tool_name: str,
        arguments: dict[str, Any],
        risk_level: str | None,
        decision: str | None,
        ok: bool,
        result: Any,
        duration_ms: int,
        receipt: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO tool_events (
                task_id, step_number, tool_name, arguments_json,
                risk_level, decision, ok, result_json, duration_ms, receipt_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                step_number,
                tool_name,
                json.dumps(arguments, ensure_ascii=False),
                risk_level,
                decision,
                1 if ok else 0,
                json.dumps(result, ensure_ascii=False, default=str),
                duration_ms,
                json.dumps(receipt, ensure_ascii=False, default=str) if receipt is not None else None,
                _utc_now_iso(),
            ),
        )
        self._conn.commit()

    def finish_task(
        self,
        *,
        task_id: int,
        status: str,
        final_answer: str,
        total_steps: int,
        duration_ms: int,
        prompt_tokens: int = 0,
        eval_tokens: int = 0,
        tools_routed: int = 0,
        tools_total: int = 0,
    ) -> None:
        self._conn.execute(
            """
            UPDATE tasks
            SET status = ?, final_answer = ?, total_steps = ?, duration_ms = ?,
                prompt_tokens = ?, eval_tokens = ?, tools_routed = ?, tools_total = ?
            WHERE id = ?
            """,
            (
                status,
                final_answer,
                total_steps,
                duration_ms,
                prompt_tokens,
                eval_tokens,
                tools_routed,
                tools_total,
                task_id,
            ),
        )
        self._conn.commit()

    def get_recent_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, goal, model, status, total_steps, duration_ms,
                   prompt_tokens, eval_tokens, tools_routed, tools_total, created_at
            FROM tasks
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_task_events(self, task_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, task_id, step_number, tool_name, arguments_json,
                   risk_level, decision, ok, result_json, duration_ms, created_at
            FROM tool_events
            WHERE task_id = ?
            ORDER BY id ASC
            """,
            (task_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def save_checkpoint(
        self,
        *,
        task_id: int,
        goal: str,
        status: str,
        plan_json: str | None = None,
        completed_steps: list[str] | None = None,
        session_snapshot: dict[str, Any] | None = None,
        last_error: str = "",
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO task_checkpoints (
                task_id, goal, status, plan_json, completed_steps_json,
                session_json, last_error, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                status = excluded.status,
                plan_json = excluded.plan_json,
                completed_steps_json = excluded.completed_steps_json,
                session_json = excluded.session_json,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                task_id,
                goal,
                status,
                plan_json,
                json.dumps(completed_steps or [], ensure_ascii=False),
                json.dumps(session_snapshot or {}, ensure_ascii=False, default=str),
                last_error[:600],
                _utc_now_iso(),
            ),
        )
        self._conn.commit()

    def get_latest_resumable_checkpoint(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT task_id, goal, status, plan_json, completed_steps_json,
                   session_json, last_error, updated_at
            FROM task_checkpoints
            WHERE status IN ('cancelled', 'interrupted', 'max_steps', 'failed')
            ORDER BY updated_at DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["completed_steps"] = json.loads(d.pop("completed_steps_json") or "[]")
        d["session_snapshot"] = json.loads(d.pop("session_json") or "{}")
        return d

    def clear_checkpoint(self, task_id: int) -> None:
        self._conn.execute("DELETE FROM task_checkpoints WHERE task_id = ?", (task_id,))
        self._conn.commit()

    def mark_stale_running_interrupted(self) -> int:
        cur = self._conn.execute(
            "UPDATE tasks SET status = 'interrupted' WHERE status = 'running'"
        )
        self._conn.execute(
            "UPDATE task_checkpoints SET status = 'interrupted' WHERE status = 'running'"
        )
        self._conn.commit()
        return cur.rowcount

    # --- Persistent Conversations (for Desktop Sidebar History) ---

    def create_conversation(self, title: str = "New Conversation") -> int:
        now = _utc_now_iso()
        cur = self._conn.execute(
            "INSERT INTO conversations (title, created_at, updated_at) VALUES (?, ?, ?)",
            (title.strip()[:120] or "New Conversation", now, now),
        )
        self._conn.commit()
        if cur.lastrowid is None:
            raise RuntimeError("Failed to create conversation.")
        return cur.lastrowid

    def list_conversations(self, *, query: str = "", limit: int = 50) -> list[dict[str, Any]]:
        q = query.strip()
        if q:
            like = f"%{q}%"
            rows = self._conn.execute(
                """
                SELECT DISTINCT c.id, c.title, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) AS message_count
                FROM conversations c
                LEFT JOIN conversation_messages m ON m.conversation_id = c.id
                WHERE c.title LIKE ? OR m.content LIKE ?
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (like, like, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.id) AS message_count
                FROM conversations c
                ORDER BY c.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def rename_conversation(self, conversation_id: int, new_title: str) -> None:
        clean = new_title.strip()[:120]
        if not clean:
            return
        self._conn.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (clean, _utc_now_iso(), conversation_id),
        )
        self._conn.commit()

    def delete_conversation(self, conversation_id: int) -> None:
        self._conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        self._conn.commit()

    def append_conversation_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        attachments: list[str] | None = None,
    ) -> int:
        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO conversation_messages (
                conversation_id, role, content, tools_json, attachments_json, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                conversation_id,
                role,
                content,
                json.dumps(tools or [], ensure_ascii=False, default=str),
                json.dumps(attachments or [], ensure_ascii=False),
                now,
            ),
        )
        self._conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        self._conn.commit()
        return int(cur.lastrowid or 0)

    def get_conversation_messages(self, conversation_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT id, conversation_id, role, content, tools_json, attachments_json, created_at
            FROM conversation_messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["tools"] = json.loads(d.pop("tools_json") or "[]")
            d["attachments"] = json.loads(d.pop("attachments_json") or "[]")
            out.append(d)
        return out

    def close(self) -> None:
        self._conn.close()
