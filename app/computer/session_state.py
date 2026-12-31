from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class ComputerSessionState:
    """Ephemeral session working memory for computer-use & filesystem tasks.

    Tracks live references so natural follow-ups work reliably:
    - "open the first result" -> `last_search_results[0]`
    - "move those files" -> `last_directory` / `last_listed_items`
    - "go ahead and run it" / "undo that" -> `last_plan_id` / `last_executed_tx_id`
    - "continue where you stopped" -> checkpoint snapshot
    """

    active_app: str = ""
    active_window_title: str = ""
    last_screenshot_path: str = ""
    last_screenshot_sha256: str = ""
    last_browser_url: str = ""
    last_browser_title: str = ""
    last_directory: str = ""
    last_listed_items: list[str] = field(default_factory=list)
    last_search_results: list[dict[str, str]] = field(default_factory=list)
    last_plan_id: str = ""
    last_executed_tx_id: str = ""
    opened_apps: list[str] = field(default_factory=list)
    touched_files: list[str] = field(default_factory=list)
    recent_actions: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=25))
    recent_errors: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=15))

    def record_tool_outcome(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        outcome: dict[str, Any],
    ) -> None:
        ts = datetime.now(timezone.utc).isoformat()
        ok = bool(outcome.get("ok"))
        result = outcome.get("result")

        self.recent_actions.append(
            {
                "at": ts,
                "tool": tool_name,
                "ok": ok,
                "verified": outcome.get("verified"),
            }
        )

        if not ok:
            self.recent_errors.append(
                {
                    "at": ts,
                    "tool": tool_name,
                    "error": str(outcome.get("error", ""))[:240],
                }
            )
            return

        if isinstance(result, dict):
            if "saved_path" in result and "sha256" in result:
                self.last_screenshot_path = str(result["saved_path"])
                self.last_screenshot_sha256 = str(result["sha256"])
            if "app" in result and isinstance(result["app"], dict):
                name = str(result["app"].get("name", ""))
                if name:
                    self.active_app = name
            if "frontmost_after" in result and result["frontmost_after"]:
                self.active_app = str(result["frontmost_after"])
            if "window_title" in result:
                self.active_window_title = str(result["window_title"])
            if "url" in result and str(result["url"]).startswith("http"):
                self.last_browser_url = str(result["url"])
                if "title" in result:
                    self.last_browser_title = str(result["title"])
            if "links" in result and isinstance(result["links"], list):
                self.last_search_results = [
                    {"text": str(lk.get("text", ""))[:80], "href": str(lk.get("href", ""))}
                    for lk in result["links"][:10]
                    if isinstance(lk, dict) and lk.get("href")
                ]
            if "directory" in result and result["directory"]:
                self.last_directory = str(result["directory"])
            if "files" in result and isinstance(result["files"], list):
                self.last_listed_items = [
                    str(f.get("name") or f.get("path") or "")
                    for f in result["files"][:25]
                    if isinstance(f, dict) and (f.get("name") or f.get("path"))
                ]
            if "plan_id" in result and result["plan_id"]:
                if result.get("dry_run"):
                    self.last_plan_id = str(result["plan_id"])
                else:
                    self.last_executed_tx_id = str(result["plan_id"])
        elif isinstance(result, list):
            if tool_name == "list_directory":
                self.last_directory = str(arguments.get("path", "."))
                self.last_listed_items = [
                    str(item.get("path", ""))
                    for item in result[:25]
                    if isinstance(item, dict) and item.get("path")
                ]
            elif tool_name == "search_files":
                self.last_listed_items = [str(x) for x in result[:25]]

        if tool_name in {"open_application", "focus_window"}:
            app_arg = str(arguments.get("app_name", "")).strip()
            if app_arg and app_arg not in self.opened_apps:
                self.opened_apps.append(app_arg)
        if tool_name in {"read_file", "create_file", "move_file", "rename_file", "copy_file", "delete_file"}:
            for k in ("path", "source", "destination", "new_name"):
                val = str(arguments.get(k, "")).strip()
                if val and val not in self.touched_files:
                    self.touched_files.append(val)

    def format_prompt_context(self) -> str:
        """Render a concise live session state block for the orchestrator prompt."""
        parts: list[str] = []
        if self.active_app:
            win = f" ({self.active_window_title})" if self.active_window_title else ""
            parts.append(f"- Last observed active app: {self.active_app}{win}")
        if self.last_browser_url:
            parts.append(f"- Active browser page: {self.last_browser_title} [{self.last_browser_url}]")
        if self.last_search_results:
            top = "; ".join(
                f"{i + 1}. {r['text']} ({r['href']})"
                for i, r in enumerate(self.last_search_results[:5])
            )
            parts.append(f"- Last web results: {top}")
        if self.last_directory:
            parts.append(f"- Last inspected directory: {self.last_directory}")
        if self.last_listed_items:
            parts.append(f"- Recent listed files: {', '.join(self.last_listed_items[:10])}")
        if self.last_plan_id:
            parts.append(f"- Pending dry-run organization plan_id: {self.last_plan_id}")
        if self.last_executed_tx_id:
            parts.append(f"- Last executed organization tx_id (rollbackable): {self.last_executed_tx_id}")
        if self.last_screenshot_path:
            parts.append(f"- Last screenshot: {self.last_screenshot_path}")
        if self.opened_apps:
            parts.append(f"- Apps opened this session: {', '.join(self.opened_apps[-8:])}")
        if self.touched_files:
            parts.append(f"- Files touched this session: {', '.join(self.touched_files[-8:])}")
        if self.recent_errors:
            last_err = self.recent_errors[-1]
            parts.append(f"- Most recent error: {last_err['tool']} -> {last_err['error']}")
        if not parts:
            return ""
        return "Live Session Working Memory (temporary — not permanently stored):\n" + "\n".join(parts)

    def summary(self) -> dict[str, Any]:
        return {
            "active_app": self.active_app,
            "active_window_title": self.active_window_title,
            "last_screenshot_path": self.last_screenshot_path,
            "last_browser_url": self.last_browser_url,
            "last_directory": self.last_directory,
            "last_plan_id": self.last_plan_id,
            "last_executed_tx_id": self.last_executed_tx_id,
            "opened_apps": list(self.opened_apps),
            "touched_files": list(self.touched_files),
            "actions_count": len(self.recent_actions),
            "errors_count": len(self.recent_errors),
        }

    def restore_snapshot(self, snap: dict[str, Any]) -> None:
        self.active_app = str(snap.get("active_app", self.active_app))
        self.active_window_title = str(snap.get("active_window_title", self.active_window_title))
        self.last_directory = str(snap.get("last_directory", self.last_directory))
        self.last_plan_id = str(snap.get("last_plan_id", self.last_plan_id))
        self.last_executed_tx_id = str(snap.get("last_executed_tx_id", self.last_executed_tx_id))
        self.last_browser_url = str(snap.get("last_browser_url", self.last_browser_url))
