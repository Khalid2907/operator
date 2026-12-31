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
                created_at TEXT NOT NULL,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
            """
        )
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
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO tool_events (
                task_id, step_number, tool_name, arguments_json,
                risk_level, decision, ok, result_json, duration_ms, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    def close(self) -> None:
        self._conn.close()
