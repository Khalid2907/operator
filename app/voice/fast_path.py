import re
from datetime import datetime
from typing import Any

from app.computer.controllers import DesktopController
from app.computer.system_info import discover_applications
from app.security.permissions import PermissionChecker

# Common Apple on-device STT mishearings of Rivo and popular macOS app names.
_TRANSCRIPT_FIXUPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:revo|reevo|rivoo|rivo's|ribo)\b", re.IGNORECASE), "Rivo"),
    (re.compile(r"\b(?:this\s+cord|dis\s+cord|disc\s+ord)\b", re.IGNORECASE), "Discord"),
    (re.compile(r"\b(?:what'?s\s+app|whats\s+app)\b", re.IGNORECASE), "WhatsApp"),
    (re.compile(r"\b(?:spot\s+if\s+i|spot\s+a\s+fly)\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\b(?:vs\s+code|v\.?s\.?\s*code)\b", re.IGNORECASE), "Visual Studio Code"),
    (re.compile(r"\b(?:you\s+tube)\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\b(?:chat\s+gpt|chat\s+g\.?p\.?t\.?)\b", re.IGNORECASE), "ChatGPT"),
    (re.compile(r"\b(?:hand\s+off)\b", re.IGNORECASE), "handoff"),
)

_TIME_QUERY_RE = re.compile(
    r"^(?:(?:hey\s+rivo[,\s]+)?(?:what(?:'s|\s+is)?\s+the\s+time(?:\s+now|\s+right\s+now)?|what\s+time\s+is\s+it|current\s+time)"
    r"|(?:الساع[ةه]\s+كام|الوقت\s+كام)(?:\s+دلوقتي)?)\s*[?؟!.]*$",
    re.IGNORECASE,
)

_DATE_QUERY_RE = re.compile(
    r"^(?:(?:hey\s+rivo[,\s]+)?(?:what(?:'s|\s+is)?\s+today'?s?\s+date|what\s+date\s+is\s+it|what\s+day\s+is\s+(?:it|today))"
    r"|(?:النهارد[ةه]\s+كام|التاريخ\s+كام))\s*[?؟!.]*$",
    re.IGNORECASE,
)

# Simple single-app open command ONLY — rejects multi-step clauses ("and", "then", "tab", "search", "click").
_SIMPLE_OPEN_RE = re.compile(
    r"^(?:(?:hey\s+rivo[,\s]+)?(?:please\s+)?(?:open|launch|switch\s+to|focus|افتح)\s+)([A-Za-z0-9 ._+-]{2,40})\s*[.!؟?]*$",
    re.IGNORECASE,
)

_MULTI_STEP_GUARD_WORDS = frozenset(
    {
        "and", "then", "tab", "new", "search", "click", "type", "send",
        "account", "message", "file", "folder", "http", "https", "www",
        "و", "بعدين", "ثم", "دوس", "ابحث", "اكتب",
    }
)

# Friendly spoken aliases -> macOS app bundle display name
_APP_ALIASES: dict[str, str] = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "safari": "Safari",
    "discord": "Discord",
    "calculator": "Calculator",
    "calc": "Calculator",
    "notes": "Notes",
    "finder": "Finder",
    "terminal": "Terminal",
    "spotify": "Spotify",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "slack": "Slack",
    "notion": "Notion",
    "figma": "Figma",
    "messages": "Messages",
    "mail": "Mail",
    "settings": "System Settings",
    "system settings": "System Settings",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "visual studio code": "Visual Studio Code",
    "cursor": "Cursor",
}


def normalize_voice_transcript(text: str) -> str:
    """Fix common Apple STT phonetic mishearings of Rivo & app names before routing."""
    out = (text or "").strip()
    if not out:
        return ""
    for pattern, repl in _TRANSCRIPT_FIXUPS:
        out = pattern.sub(repl, out)
    return re.sub(r"\s+", " ", out).strip()


def _resolve_installed_app_name(
    requested: str,
    installed_apps: list[str] | None = None,
) -> str | None:
    clean = requested.strip().lower()
    if not clean:
        return None
    alias = _APP_ALIASES.get(clean)
    names = installed_apps
    if names is None:
        try:
            names = [a["name"] for a in discover_applications()]
        except Exception:
            names = []
    lower_map = {n.lower(): n for n in names}
    if alias and alias.lower() in lower_map:
        return lower_map[alias.lower()]
    if clean in lower_map:
        return lower_map[clean]
    return alias if (alias and not names) else None


def try_instant_command(
    text: str,
    *,
    desktop: DesktopController | None = None,
    permissions: PermissionChecker | None = None,
    installed_apps: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Zero-LLM deterministic fast-path (~50ms, 0 tokens) for unambiguous 1-step intents.

    Never bypasses PermissionChecker: app-launch fast-path only triggers when the active
    autonomy policy allows `app_launch` without prompting.
    """
    cleaned = normalize_voice_transcript(text)
    if not cleaned:
        return None

    current = now or datetime.now()

    if _TIME_QUERY_RE.match(cleaned):
        time_str = current.strftime("%I:%M %p").lstrip("0")
        return {
            "action": "instant_time",
            "answer": f"It's {time_str}.",
            "details": {"time": time_str},
        }

    if _DATE_QUERY_RE.match(cleaned):
        date_str = current.strftime("%A, %B %d, %Y")
        return {
            "action": "instant_date",
            "answer": f"Today is {date_str}.",
            "details": {"date": date_str},
        }

    m = _SIMPLE_OPEN_RE.match(cleaned)
    if m and desktop is not None:
        if permissions is not None:
            if permissions.effective_policies().get("app_launch") != "allow":
                return None
        candidate = m.group(1).strip()
        words = set(candidate.lower().split())
        if words & _MULTI_STEP_GUARD_WORDS:
            return None
        resolved = _resolve_installed_app_name(candidate, installed_apps=installed_apps)
        if resolved:
            try:
                res = desktop.focus_window(resolved, launch_if_closed=True)
                return {
                    "action": "instant_focus_app",
                    "answer": f"Opened and focused {resolved}.",
                    "details": res,
                }
            except Exception:
                # Fall back cleanly to full Orchestrator if launch/focus failed
                return None

    return None
