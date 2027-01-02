"""Zero-LLM deterministic voice reflex layer (~10-50 ms, 0 tokens).

Implements SkyDive / Freefall instant voice grammar for unambiguous 1-step desktop
commands in English and Egyptian Arabic while strictly respecting PermissionChecker,
browser-only shortcut scoping, and NavigationMode (Guide mode never mutates).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.computer.handoff import HandoffController
from app.computer.perception import PerceptionEngine
from app.computer.prefetch import ScreenContextPrefetcher, is_browser_app
from app.computer.system_info import discover_applications
from app.security.permissions import PermissionChecker
from app.voice.bilingual import normalize_bilingual_transcript
from app.voice.semantic_vad import parse_navigation_mode_voice


class InstantDesktop(Protocol):
    def focus_window(self, app_name: str, *, launch_if_closed: bool = True) -> dict[str, Any]: ...
    def scroll(self, *, dx: int = 0, dy: int = -5) -> dict[str, Any]: ...
    def press_key(self, key: str, modifiers: list[str] | None = None) -> dict[str, Any]: ...
    def type_text(self, text: str, *, multiline_safe: bool = False) -> dict[str, Any]: ...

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

# Instant scroll: English + Egyptian Arabic ("scroll down 5", "انزل تحت", "اطلع فوق").
_SCROLL_RE = re.compile(
    r"^(?:scroll|move|go)\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:notches?|times?|lines?))?)?\s*[.!؟?]*$",
    re.IGNORECASE,
)
_AR_SCROLL_DOWN_RE = re.compile(
    r"^(?:انزل(?:\s+تحت)?|نزل(?:\s+تحت)?|سكرول\s+تحت)(?:\s+(\d{1,2}))?\s*[.!؟?]*$",
    re.IGNORECASE,
)
_AR_SCROLL_UP_RE = re.compile(
    r"^(?:اطلع(?:\s+فوق)?|طلع(?:\s+فوق)?|سكرول\s+فوق)(?:\s+(\d{1,2}))?\s*[.!؟?]*$",
    re.IGNORECASE,
)
_PAGE_SCROLL_RE = re.compile(
    r"^(?:scroll|move|go)\s+(up|down)\s+(?:(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)?(page|screen)s?\s*[.!؟?]*$",
    re.IGNORECASE,
)
_PAGE_KEY_RE = re.compile(r"^page\s+(up|down)\s*[.!؟?]*$", re.IGNORECASE)

# 15-second scroll repeat momentum ("again", "more", "a little more", "another page", "كمان", "شوية كمان").
_SCROLL_REPEAT_SAME_RE = re.compile(
    r"^(?:again|more|keep\s+scrolling|scroll\s+more|keep\s+going\s+(?:down|up)|كمان|تاني)\s*[.!؟?]*$",
    re.IGNORECASE,
)
_SCROLL_REPEAT_LITTLE_RE = re.compile(
    r"^(?:a\s+little\s+more|a\s+bit\s+more|slightly\s+more|شوية\s+كمان|شويه\s+كمان)\s*[.!؟?]*$",
    re.IGNORECASE,
)
_SCROLL_REPEAT_PAGE_RE = re.compile(
    r"^(?:another\s+(?:page|screen)|one\s+more\s+(?:page|screen)|صفح[ةه]\s+كمان)\s*[.!؟?]*$",
    re.IGNORECASE,
)

# Instant tab / zoom / browser-scoped navigation / global undo shortcuts.
_TAB_RE = re.compile(r"^(?:next|previous|prev)\s+tab\s*[.!؟?]*$", re.IGNORECASE)
_AR_NEXT_TAB_RE = re.compile(r"^(?:التاب\s+اللي\s+بعده|التاب\s+التالي)\s*[.!؟?]*$", re.IGNORECASE)
_AR_PREV_TAB_RE = re.compile(r"^(?:التاب\s+اللي\s+قبله|التاب\s+السابق)\s*[.!؟?]*$", re.IGNORECASE)
_ZOOM_RE = re.compile(r"^zoom\s+(in|out)\s*[.!؟?]*$", re.IGNORECASE)
_UNDO_RE = re.compile(r"^(?:undo(?:\s+that)?|تراجع)\s*[.!؟?]*$", re.IGNORECASE)

# Browser-scoped shortcuts (Freefall safety rule: NEVER fire Cmd+R in Xcode or Mail!)
_BROWSER_BACK_RE = re.compile(r"^(?:(?:go\s+)?back|ارجع(?:\s+ورا)?)\s*[.!؟?]*$", re.IGNORECASE)
_BROWSER_FORWARD_RE = re.compile(r"^(?:(?:go\s+)?forward|اطلع\s+قدام)\s*[.!؟?]*$", re.IGNORECASE)
_BROWSER_RELOAD_RE = re.compile(
    r"^(?:(?:reload|refresh)(?:\s+(?:the\s+|this\s+)?page)?|اعمل\s+ريفريش|حدث\s+الصفح[ةه])\s*[.!؟?]*$",
    re.IGNORECASE,
)
_BROWSER_NEW_TAB_RE = re.compile(
    r"^(?:(?:open\s+(?:a\s+)?)?new\s+tab|افتح\s+تاب\s+جديد|تاب\s+جديد)\s*[.!؟?]*$",
    re.IGNORECASE,
)
_FIND_ON_PAGE_RE = re.compile(
    r"^(?:find(?:\s+on\s+page)?|search\s+(?:this\s+)?page\s+for|دور\s+عل[ىي])\s+\"?([^\"]{1,160}?)\"?\s*[.!؟?]*$",
    re.IGNORECASE,
)

# Instant type: quoted verbatim `type "hello world"` OR simple unquoted single-clause `type hello world`.
_TYPE_QUOTED_RE = re.compile(r'^type\s+"([^"]{1,2000})"\s*$', re.IGNORECASE)
_TYPE_UNQUOTED_RE = re.compile(r"^(?:type|اكتب)\s+([^\n]{1,240})$", re.IGNORECASE)
_TYPE_MULTI_STEP_GUARD_RE = re.compile(
    r"\b(?:and\s+(?:press|hit|click|send|submit|open)|then\s+(?:press|hit|click|send|submit|open))\b",
    re.IGNORECASE,
)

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
        "and",
        "then",
        "tab",
        "new",
        "search",
        "click",
        "type",
        "send",
        "account",
        "message",
        "file",
        "folder",
        "http",
        "https",
        "www",
        "و",
        "بعدين",
        "ثم",
        "دوس",
        "ابحث",
        "اكتب",
    }
)

_WORD_TO_INT: dict[str, int] = {
    "a": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
}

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


@dataclass
class ScrollMomentumState:
    """Remembers the most recent instant scroll for 15 s so 'again' / 'a little more' repeats cleanly."""

    direction: str = ""
    dy: int = 0
    timestamp: float = 0.0
    ttl_seconds: float = 15.0

    def record(self, direction: str, dy: int, *, now: float | None = None) -> None:
        self.direction = direction
        self.dy = dy
        self.timestamp = time.monotonic() if now is None else now

    def is_active(self, *, now: float | None = None) -> bool:
        if not self.direction or self.dy == 0:
            return False
        cur = time.monotonic() if now is None else now
        return (cur - self.timestamp) <= self.ttl_seconds

    def reset(self) -> None:
        self.direction = ""
        self.dy = 0
        self.timestamp = 0.0


_DEFAULT_SCROLL_MOMENTUM = ScrollMomentumState()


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


def _resolve_active_app(
    active_app: str | None,
    prefetcher: ScreenContextPrefetcher | None,
    perception: PerceptionEngine | None,
) -> str:
    if active_app and active_app.strip():
        return active_app.strip()
    if prefetcher is not None:
        snap = prefetcher.peek_fresh()
        if snap is not None and snap.active_app:
            return snap.active_app
    if perception is not None:
        try:
            front = perception.get_active_window()
            behind = front.get("target_app_behind_rivo")
            if front.get("is_rivo_self") and isinstance(behind, dict) and behind.get("app"):
                return str(behind["app"])
            name = str((front.get("app") or {}).get("name", ""))
            if name and name not in {"Rivo", "Python"}:
                return name
        except Exception:
            pass
    return ""


def try_instant_command(
    text: str,
    *,
    desktop: InstantDesktop | None = None,
    perception: PerceptionEngine | None = None,
    permissions: PermissionChecker | None = None,
    handoff: HandoffController | None = None,
    prefetcher: ScreenContextPrefetcher | None = None,
    active_app: str | None = None,
    momentum: ScrollMomentumState | None = None,
    installed_apps: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Zero-LLM deterministic fast-path (~10-50 ms, 0 tokens) for unambiguous 1-step intents.

    Guarantees:
    - Never bypasses PermissionChecker (`app_launch` checked before opening apps).
    - Never mutates the Mac when NavigationMode is `guide` (except switching modes!).
    - Browser-only shortcuts (`back`, `forward`, `reload`, `new tab`) ONLY fire when the
      active target application is a recognized browser.
    """
    cleaned = normalize_voice_transcript(text)
    if not cleaned:
        return None

    current = now or datetime.now()
    scroll_state = momentum if momentum is not None else _DEFAULT_SCROLL_MOMENTUM

    # --- 1. Non-mutating instant queries (always safe in every navigation mode) ---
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

    # --- 2. Instant SkyDive / Freefall Navigation Mode switching ---
    target_nav_mode = parse_navigation_mode_voice(cleaned)
    if target_nav_mode is not None:
        if handoff is not None:
            handoff.set_navigation_mode(target_nav_mode, reason="switched by voice command")
        mode_descriptions = {
            "guide": "Guide mode on — I'll point and highlight on screen without clicking or typing.",
            "drive": "Drive mode on — I can control the mouse and keyboard. Move your mouse or press Esc anytime.",
            "background": "Background mode on — I'll act through Accessibility without moving your cursor.",
            "dry-run": "Dry-run mode on — I'll preview planned actions without posting input.",
        }
        return {
            "action": "instant_navigation_mode",
            "mode": target_nav_mode,
            "answer": mode_descriptions[target_nav_mode],
            "details": {"mode": target_nav_mode},
        }

    if perception is not None and _HANDOFF_READINESS_RE.match(cleaned):
        status = perception.check_permissions(prompt=False)
        ax = bool(status.get("accessibility"))
        sr = bool(status.get("screen_recording"))
        auto = bool(status.get("automation_system_events"))

        target_app = _resolve_active_app(active_app, prefetcher, perception)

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
                "While I control the screen, move your mouse, click **Take Over**, or double-press **Esc** anytime."
            )
        else:
            missing_lines = []
            if not ax:
                missing_lines.append(
                    "- **Accessibility:** Not enabled — enable **Rivo** in *System Settings → Privacy & Security → Accessibility*"
                )
            else:
                missing_lines.append("- **Accessibility:** Enabled")
            if not sr:
                missing_lines.append(
                    "- **Screen Recording:** Not enabled — enable **Rivo** in *System Settings → Privacy & Security → Screen & System Audio Recording*"
                )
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

    # --- Safety boundary: Guide & Dry-run modes NEVER post mutating desktop events ---
    if handoff is not None and (handoff.is_guide() or handoff.is_dry_run()):
        return None

    if desktop is None:
        return None

    # --- 3. Instant app focus / launch ---
    m = _SIMPLE_OPEN_RE.match(cleaned)
    if m:
        if permissions is not None and permissions.effective_policies().get("app_launch") != "allow":
            return None
        candidate = m.group(1).strip()
        words = set(candidate.lower().split())
        if words & _MULTI_STEP_GUARD_WORDS:
            return None
        resolved = _resolve_installed_app_name(candidate, installed_apps=installed_apps)
        if resolved:
            try:
                res = desktop.focus_window(resolved, launch_if_closed=True)
                scroll_state.reset()
                return {
                    "action": "instant_focus_app",
                    "answer": f"Opened and focused {resolved}.",
                    "details": res,
                }
            except Exception:
                return None

    # --- 4. Instant scroll + 15-second repeat momentum (EN + Egyptian Arabic) ---
    m = _SCROLL_RE.match(cleaned)
    if m:
        sign = 1 if m.group(1).lower() == "down" else -1
        notches = int(m.group(2)) if m.group(2) else 3
        if not 1 <= notches <= 30:
            return None
        dy = sign * notches * 40
        res = desktop.scroll(dx=0, dy=dy)
        direction = "down" if sign > 0 else "up"
        scroll_state.record(direction, dy)
        return {
            "action": "instant_scroll",
            "answer": f"Scrolled {direction} {notches} notch(es).",
            "details": {"direction": direction, "notches": notches, **res},
        }

    m_ar_down = _AR_SCROLL_DOWN_RE.match(cleaned)
    if m_ar_down:
        notches = int(m_ar_down.group(1)) if m_ar_down.group(1) else 3
        if 1 <= notches <= 30:
            dy = notches * 40
            res = desktop.scroll(dx=0, dy=dy)
            scroll_state.record("down", dy)
            return {
                "action": "instant_scroll",
                "answer": f"Scrolled down {notches} notch(es).",
                "details": {"direction": "down", "notches": notches, **res},
            }

    m_ar_up = _AR_SCROLL_UP_RE.match(cleaned)
    if m_ar_up:
        notches = int(m_ar_up.group(1)) if m_ar_up.group(1) else 3
        if 1 <= notches <= 30:
            dy = -notches * 40
            res = desktop.scroll(dx=0, dy=dy)
            scroll_state.record("up", dy)
            return {
                "action": "instant_scroll",
                "answer": f"Scrolled up {notches} notch(es).",
                "details": {"direction": "up", "notches": notches, **res},
            }

    m = _PAGE_SCROLL_RE.match(cleaned)
    if m:
        sign = 1 if m.group(1).lower() == "down" else -1
        word = (m.group(2) or "1").lower()
        pages = _WORD_TO_INT.get(word, int(word) if word.isdigit() else 1)
        if not 1 <= pages <= 10:
            return None
        dy = sign * 500 * pages
        res = desktop.scroll(dx=0, dy=dy)
        direction = "down" if sign > 0 else "up"
        scroll_state.record(direction, dy)
        return {
            "action": "instant_scroll_page",
            "answer": f"Scrolled {direction} {pages} page(s).",
            "details": {"direction": direction, "pages": pages, **res},
        }

    m = _PAGE_KEY_RE.match(cleaned)
    if m:
        sign = 1 if m.group(1).lower() == "down" else -1
        dy = sign * 500
        res = desktop.scroll(dx=0, dy=dy)
        direction = "down" if sign > 0 else "up"
        scroll_state.record(direction, dy)
        return {
            "action": "instant_scroll_page",
            "answer": f"Scrolled {direction} one page.",
            "details": {"direction": direction, "pages": 1, **res},
        }

    if scroll_state.is_active():
        if _SCROLL_REPEAT_LITTLE_RE.match(cleaned):
            half_dy = int(scroll_state.dy / 2) or (40 if scroll_state.dy > 0 else -40)
            res = desktop.scroll(dx=0, dy=half_dy)
            scroll_state.record(scroll_state.direction, half_dy)
            return {
                "action": "instant_scroll_repeat",
                "answer": f"Scrolled {scroll_state.direction} a little more.",
                "details": {"direction": scroll_state.direction, "dy": half_dy, **res},
            }
        if _SCROLL_REPEAT_PAGE_RE.match(cleaned):
            sign = 1 if scroll_state.direction == "down" else -1
            dy = sign * 500
            res = desktop.scroll(dx=0, dy=dy)
            scroll_state.record(scroll_state.direction, dy)
            return {
                "action": "instant_scroll_repeat",
                "answer": f"Scrolled {scroll_state.direction} another page.",
                "details": {"direction": scroll_state.direction, "dy": dy, **res},
            }
        if _SCROLL_REPEAT_SAME_RE.match(cleaned):
            res = desktop.scroll(dx=0, dy=scroll_state.dy)
            scroll_state.record(scroll_state.direction, scroll_state.dy)
            return {
                "action": "instant_scroll_repeat",
                "answer": f"Scrolled {scroll_state.direction} again.",
                "details": {"direction": scroll_state.direction, "dy": scroll_state.dy, **res},
            }

    # --- 5. Instant tab switch (FIXED: Ctrl+Tab / Ctrl+Shift+Tab on macOS, NOT Cmd+Tab!) ---
    if _TAB_RE.match(cleaned) or _AR_NEXT_TAB_RE.match(cleaned) or _AR_PREV_TAB_RE.match(cleaned):
        is_next = (
            cleaned.lower().startswith("next")
            or bool(_AR_NEXT_TAB_RE.match(cleaned))
        )
        direction = "next" if is_next else "previous"
        keys = ("control", "tab") if is_next else ("control", "shift", "tab")
        res = desktop.press_key(keys[-1], modifiers=list(keys[:-1]))
        scroll_state.reset()
        return {
            "action": "instant_switch_tab",
            "answer": f"Switched to the {direction} tab.",
            "details": {"direction": direction, "keys": list(keys), **res},
        }

    # --- 6. Instant zoom ---
    m = _ZOOM_RE.match(cleaned)
    if m:
        zoom_in = m.group(1).lower() == "in"
        keys = ("command", "=") if zoom_in else ("command", "-")
        res = desktop.press_key(keys[-1], modifiers=list(keys[:-1]))
        return {
            "action": "instant_zoom",
            "answer": f"Zoomed {'in' if zoom_in else 'out'}.",
            "details": {"zoom": "in" if zoom_in else "out", "keys": list(keys), **res},
        }

    # --- 7. Instant global Undo ---
    if _UNDO_RE.match(cleaned):
        res = desktop.press_key("z", modifiers=["command"])
        return {
            "action": "instant_undo",
            "answer": "Undid the last action.",
            "details": {"keys": ["command", "z"], **res},
        }

    # --- 8. Browser-scoped instant shortcuts (only when active app is a browser!) ---
    resolved_app = _resolve_active_app(active_app, prefetcher, perception)
    if is_browser_app(resolved_app):
        if _BROWSER_BACK_RE.match(cleaned):
            res = desktop.press_key("[", modifiers=["command"])
            scroll_state.reset()
            return {
                "action": "instant_browser_back",
                "answer": f"Went back in {resolved_app}.",
                "details": {"app": resolved_app, "keys": ["command", "["], **res},
            }
        if _BROWSER_FORWARD_RE.match(cleaned):
            res = desktop.press_key("]", modifiers=["command"])
            scroll_state.reset()
            return {
                "action": "instant_browser_forward",
                "answer": f"Went forward in {resolved_app}.",
                "details": {"app": resolved_app, "keys": ["command", "]"], **res},
            }
        if _BROWSER_RELOAD_RE.match(cleaned):
            res = desktop.press_key("r", modifiers=["command"])
            scroll_state.reset()
            return {
                "action": "instant_browser_reload",
                "answer": f"Reloaded the page in {resolved_app}.",
                "details": {"app": resolved_app, "keys": ["command", "r"], **res},
            }
        if _BROWSER_NEW_TAB_RE.match(cleaned):
            res = desktop.press_key("t", modifiers=["command"])
            scroll_state.reset()
            return {
                "action": "instant_browser_new_tab",
                "answer": f"Opened a new tab in {resolved_app}.",
                "details": {"app": resolved_app, "keys": ["command", "t"], **res},
            }
        m_find = _FIND_ON_PAGE_RE.match(cleaned)
        if m_find:
            query = m_find.group(1).strip()
            if query and not _TYPE_MULTI_STEP_GUARD_RE.search(query):
                desktop.press_key("f", modifiers=["command"])
                res = desktop.type_text(query)
                return {
                    "action": "instant_browser_find",
                    "answer": f"Searched for '{query}' in {resolved_app}.",
                    "details": {"app": resolved_app, "query": query, **res},
                }

    # --- 9. Instant type (quoted verbatim or single-clause unquoted) ---
    m = _TYPE_QUOTED_RE.match(cleaned)
    if m:
        typed = m.group(1)
        res = desktop.type_text(typed)
        return {
            "action": "instant_type",
            "answer": f"Typed {len(typed)} character(s).",
            "details": {"chars": len(typed), **res},
        }

    m_unq = _TYPE_UNQUOTED_RE.match(cleaned)
    if m_unq:
        candidate_text = m_unq.group(1).strip()
        if candidate_text and not _TYPE_MULTI_STEP_GUARD_RE.search(candidate_text):
            if candidate_text.startswith('"') and candidate_text.endswith('"') and len(candidate_text) >= 2:
                candidate_text = candidate_text[1:-1]
            if candidate_text:
                res = desktop.type_text(candidate_text)
                return {
                    "action": "instant_type",
                    "answer": f"Typed {len(candidate_text)} character(s).",
                    "details": {"chars": len(candidate_text), **res},
                }

    return None
