from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class ComputerSessionState:
    """Ephemeral session working memory for computer-use tasks.

    Explicitly separates temporary observations (current app, last screenshot hash,
    recent actions, transient UI errors) from persistent PersonalMemoryStore so raw
    screenshots and noisy AX trees are never saved permanently.
    """

    active_app: str = ""
    active_window_title: str = ""
    last_screenshot_path: str = ""
    last_screenshot_sha256: str = ""
    last_browser_url: str = ""
    last_browser_title: str = ""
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

        if tool_name in {"open_application", "focus_window"}:
            app_arg = str(arguments.get("app_name", "")).strip()
            if app_arg and app_arg not in self.opened_apps:
                self.opened_apps.append(app_arg)
        if tool_name in {"read_file", "create_file", "move_file", "copy_file", "delete_file"}:
            for k in ("path", "source", "destination"):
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
            parts.append(f"- Active Playwright browser page: {self.last_browser_title} [{self.last_browser_url}]")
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
        return "Live Computer-Use Session State (temporary — not permanently stored):\n" + "\n".join(parts)

    def summary(self) -> dict[str, Any]:
        return {
            "active_app": self.active_app,
            "active_window_title": self.active_window_title,
            "last_screenshot_path": self.last_screenshot_path,
            "last_browser_url": self.last_browser_url,
            "opened_apps": list(self.opened_apps),
            "touched_files": list(self.touched_files),
            "actions_count": len(self.recent_actions),
            "errors_count": len(self.recent_errors),
        }
