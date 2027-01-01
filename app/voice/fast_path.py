import re
from datetime import datetime
from typing import Any

from app.computer.controllers import DesktopController
from app.computer.perception import PerceptionEngine
from app.computer.system_info import discover_applications
from app.security.permissions import PermissionChecker
from app.voice.bilingual import normalize_bilingual_transcript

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

# Instant scroll: "scroll down", "scroll up 5", "scroll down a page", "page up/down".
_SCROLL_RE = re.compile(
    r"^(?:scroll|move|go)\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:notches?|times?|lines?))?)?$", re.IGNORECASE
)
_PAGE_SCROLL_RE = re.compile(
    r"^(?:scroll|move|go)\s+(up|down)\s+(?:(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)?(page|screen)s?$",
    re.IGNORECASE,
)
_PAGE_KEY_RE = re.compile(r"^page\s+(up|down)$", re.IGNORECASE)

# Instant tab / zoom shortcuts (browser-only chords where it matters).
_TAB_RE = re.compile(r"^(?:next|previous|prev)\s+tab$", re.IGNORECASE)
_ZOOM_RE = re.compile(r"^zoom\s+(in|out)$", re.IGNORECASE)

# Instant type: type "quoted text".
_TYPE_RE = re.compile(r'^type\s+"([^"]{1,2000})"\s*$', re.IGNORECASE)

# Unambiguous handoff / permission readiness checks ONLY (no concrete app/click target yet).
_HANDOFF_READINESS_RE = re.compile(
    r"^(?:(?:ok(?:ay)?|hey\s+rivo|please|bro|يلا)[,\s]+)*"
    r"(?:"
    r"(?:can\s+you\s+)?(?:use|run|start|enable|test)\s+(?:a\s+|the\s+)?(?:screen\s+)?handoff"
    r"|(?:can\s+you\s+)?check(?:\s+(?:it|permissions?|screen\s+permissions?|handoff|access))?(?:\s+now)?"
    r"|are\s+(?:the\s+)?permissions?\s+(?:enabled|ready|working)"
    r"|are\s+you\s+ready\s+for\s+(?:screen\s+control|handoff)"
    r"|شوف\s+الصلاحيات(?:\s+دلوقتي)?|جرب\s+دلوقتي"
    r")\s*[?؟!.]*$",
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
    """Fix common English & Egyptian Arabic STT phonetic mishearings while preserving code-switching."""
    out = normalize_bilingual_transcript(text)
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
    perception: PerceptionEngine | None = None,
    permissions: PermissionChecker | None = None,
    installed_apps: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Zero-LLM deterministic fast-path (~50-200ms, 0 tokens) for unambiguous 1-step intents.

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

    if perception is not None and _HANDOFF_READINESS_RE.match(cleaned):
        status = perception.check_permissions(prompt=False)
        ax = bool(status.get("accessibility"))
        sr = bool(status.get("screen_recording"))
        auto = bool(status.get("automation_system_events"))

        target_app = ""
        try:
            front = perception.get_active_window()
            behind = front.get("target_app_behind_rivo")
            if front.get("is_rivo_self") and isinstance(behind, dict) and behind.get("app"):
                target_app = str(behind["app"])
            else:
                name = str((front.get("app") or {}).get("name", ""))
                if name and name not in {"Rivo", "Python"}:
                    target_app = name
        except Exception:
            pass

        if ax and sr:
            behind_line = f"\n- **App behind Rivo:** {target_app}" if target_app else ""
            answer = (
                "Screen control & handoff are **ready**!\n\n"
                f"- **Accessibility:** Enabled\n"
                f"- **Screen Recording:** Enabled\n"
                f"- **Automation:** {'Enabled' if auto else 'Limited'}"
                f"{behind_line}\n\n"
                "Tell me what task to run on your Mac (for example: *\"Open Calculator and click 7\"*, "
                "*\"Open Safari and open a new tab\"*, or *\"Focus Discord and click Settings\"*). "
                "While I control the screen, move your mouse, click **Take Over**, or press **Esc** anytime."
            )
        else:
            missing_lines = []
            if not ax:
                missing_lines.append("- **Accessibility:** Not enabled — enable **Rivo** in *System Settings → Privacy & Security → Accessibility*")
            else:
                missing_lines.append("- **Accessibility:** Enabled")
            if not sr:
                missing_lines.append("- **Screen Recording:** Not enabled — enable **Rivo** in *System Settings → Privacy & Security → Screen & System Audio Recording*")
            else:
                missing_lines.append("- **Screen Recording:** Enabled")
            answer = (
                "Screen control needs macOS permission before I can click or read your screen:\n\n"
                + "\n".join(missing_lines)
                + "\n\nClick **Grant AX+Screen** in the top bar, toggle **Rivo** ON, then ask **\"check now\"**."
            )

        return {
            "action": "instant_handoff_check",
            "answer": answer,
            "details": {
                "accessibility": ax,
                "screen_recording": sr,
                "automation_system_events": auto,
                "target_app_behind_rivo": target_app,
            },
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

    # --- Instant scroll (Freefall instant command grammar) -----------------
    m = _SCROLL_RE.match(cleaned)
    if m and desktop is not None:
        sign = 1 if m.group(1).lower() == "down" else -1
        notches = int(m.group(2)) if m.group(2) else 3
        if not 1 <= notches <= 30:
            return None
        # Scroll at the current pointer (DesktopController.scroll with no x/y).
        res = desktop.scroll(dx=0, dy=sign * notches * 40)
        return {
            "action": "instant_scroll",
            "answer": f"Scrolled {'down' if sign > 0 else 'up'} {notches} notch(es).",
            "details": {"direction": "down" if sign > 0 else "up", "notches": notches, **res},
        }

    m = _PAGE_SCROLL_RE.match(cleaned)
    if m and desktop is not None:
        sign = 1 if m.group(1).lower() == "down" else -1
        word = m.group(2) or m.group(3) or "1"
        pages = {"a": 1, "one": 1}.get(word, int(word) if word.isdigit() else 1)
        if not 1 <= pages <= 10:
            return None
        dy = sign * 500 * pages
        res = desktop.scroll(dx=0, dy=dy)
        return {
            "action": "instant_scroll_page",
            "answer": f"Scrolled {'down' if sign > 0 else 'up'} {pages} page(s).",
            "details": {"direction": "down" if sign > 0 else "up", "pages": pages, **res},
        }

    m = _PAGE_KEY_RE.match(cleaned)
    if m and desktop is not None:
        sign = 1 if m.group(1).lower() == "down" else -1
        res = desktop.scroll(dx=0, dy=sign * 500)
        return {
            "action": "instant_scroll_page",
            "answer": f"Scrolled {'down' if sign > 0 else 'up'} one page.",
            "details": {"direction": "down" if sign > 0 else "up", "pages": 1, **res},
        }

    # --- Instant tab switch --------------------------------------------------
    m = _TAB_RE.match(cleaned)
    if m and desktop is not None:
        direction = cleaned.split()[0].lower()
        keys = ("command", "tab") if direction == "next" else ("command", "shift", "tab")
        res = desktop.press_key(keys[-1], modifiers=list(keys[:-1]))
        return {
            "action": "instant_switch_tab",
            "answer": f"Switched to the {'next' if direction == 'next' else 'previous'} tab.",
            "details": {"direction": direction, "keys": list(keys), **res},
        }

    # --- Instant zoom --------------------------------------------------------
    m = _ZOOM_RE.match(cleaned)
    if m and desktop is not None:
        zoom_in = m.group(1).lower() == "in"
        keys = ("command", "=") if zoom_in else ("command", "-")
        res = desktop.press_key(keys[-1], modifiers=list(keys[:-1]))
        return {
            "action": "instant_zoom",
            "answer": f"Zoomed {'in' if zoom_in else 'out'}.",
            "details": {"zoom": "in" if zoom_in else "out", "keys": list(keys), **res},
        }

    # --- Instant type --------------------------------------------------------
    m = _TYPE_RE.match(cleaned)
    if m and desktop is not None:
        text = m.group(1)
        res = desktop.type_text(text)
        return {
            "action": "instant_type",
            "answer": f"Typed {len(text)} character(s).",
            "details": {"chars": len(text), **res},
        }

    return None
