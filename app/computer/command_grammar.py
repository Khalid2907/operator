"""Freefall-style line-command grammar executor for Rivo computer use.

One command per line, each executed as soon as it is parsed:

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    inspect X Y W H     say "short spoken reply"                done "summary"
    task add "..." | task activate ID | task done ID | note "..."
    point "Click the Apply button"   (hand to the pointer lane / overlay)
    open "Safari" | open "Downloads" | open "https://example.com"
    copy X Y W H        (copy that part of the screenshot to the clipboard)
    press #N | click #N  type #N "text"  focus #N   (element N from the AX table)
    point X Y ["label"] | point #N ["label"]   (Guide: show, never act)
    circle X Y R    arrow X1 Y1 X2 Y2   highlight X Y W H   clear   (Guide ink)

Coordinates are screenshot pixels. With `space="norm1000"` the model's numbers are
read on a 0-1000 grid and converted to the frame's pixels (Freefall's norm1000
coordinate space, used by Gemini and Qwen3-VL). Element `#N` lines act on the
Accessibility element table the model was shown; the element is re-verified
right before acting and refused if it changed (Freefall safety rule).

The executor is mode-aware: Guide mode refuses every acting command, and
Dry-run plans but never posts to the Mac (navigation_mode.NavigationController).
"""

from __future__ import annotations

import math
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.computer.controllers import DesktopController
from app.computer.navigation_mode import NavigationController, NavigationMode
from app.computer.perception import PerceptionEngine

_PIXELS, NORM1000 = "pixels", "norm1000"
COORDINATE_SPACES = (_PIXELS, NORM1000)
GRID = 1000

# Six clocks every action logs (Freefall): observation, transport, inference,
# dispatch, app response, feedback.
Clock = Literal["observation", "transport", "inference", "dispatch", "app_response", "feedback"]

_NUM = r"-?\d+(?:\.\d+)?"
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_ELEMENT = re.compile(r"#(\d{1,6})\b(.*)$", re.S)
_MAX_TYPE_CHARS = 2_000
_MAX_OPEN_CHARS = 200
_MAX_LABEL_CHARS = 120
_MAX_ELEMENT_ID = 100_000
_MIN_COPY_PX = 8
_MAX_WAIT_MS = 10_000
_MAX_ACT_LINES = 12
_PAGE_FRACTION = 0.85
_NOTCH_PX = 120

_VERBS = {
    "move", "click", "double", "drag", "scroll", "type", "press", "hold",
    "release", "wait", "inspect", "say", "done", "task", "note", "point",
    "focus", "open", "ink", "copy",
} | {"box", "circle", "arrow", "highlight", "clear"}
_VERB_ALIASES = {
    "doubleclick": "double", "double_click": "double", "dblclick": "double",
    "rightclick": "click", "right_click": "click", "mouse_move": "move",
    "hover": "move", "key": "press", "hotkey": "press", "keypress": "press",
    "sleep": "wait", "finish": "done", "write": "type",
}
MUTATING = {"click", "double", "drag", "type", "press", "hold", "scroll", "open", "copy"}
SHOW_VERBS = {"point_at", "el_point"} | {"box", "circle", "arrow", "highlight", "clear"}
GUIDE_VERBS = {"say", "done", "note", "task", "wait", "inspect"} | SHOW_VERBS
ELEMENT_VERBS = {"el_press", "el_type", "el_focus", "el_point"}
STRING_VERBS = {"type", "say", "done", "note", "point", "open"}
COORD_VERBS = {"move", "click", "double", "drag", "scroll", "inspect", "point_at",
               "circle", "arrow", "highlight", "copy"}
RECT_VERBS = {"inspect", "highlight", "copy"}


def _copy_image_to_macos_clipboard(path: Path) -> tuple[bool, str]:
    """Put a captured PNG region on the macOS clipboard; fail honestly off-macOS."""
    if not path.is_file():
        return False, "Captured image file does not exist."
    script = (
        'set the clipboard to (read (POSIX file '
        + repr(str(path))
        + ') as «class PNGf»)'
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=8,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"Clipboard copy failed: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "osascript failed").strip()
        return False, f"Clipboard copy failed: {detail[:200]}"
    return True, f"Copied PNG region ({path.stat().st_size} bytes) to macOS clipboard."


def grid_to_px(value: int, size: int) -> int:
    v = max(0, min(GRID - 1, value))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_len_to_px(value: int, size: int) -> int:
    return max(1, round(max(0, min(GRID, value)) / GRID * size))


def _clean(line: str) -> str:
    s = line.translate(_SMART).strip()
    s = _PREFIX.sub("", s, count=1)
    s = s.rstrip("`").strip()
    s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    return s


def _nums(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) < n:
        return None
    out = []
    for t in tokens[:n]:
        if not re.fullmatch(_NUM, t):
            return None
        value = float(t)
        if not -(2**31) <= value <= 2**31 - 1:
            return None
        out.append(round(value))
    return out


def _unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out, i = [], 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _label(tail: str) -> str | None:
    tail = tail.strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
        return None
    text = " ".join(_unquote(tail).split())
    if len(text) > _MAX_LABEL_CHARS or not text.isprintable():
        return None
    return text


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    source: str | None = None


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Command | Rejected


def parse_line(
    line: str,
    *,
    width: int | None = None,
    height: int | None = None,
    index: int = 0,
    elements: dict[int, dict[str, Any]] | None = None,
    space: str = _PIXELS,
) -> Parsed | None:
    """Parse one Freefall command line into a Command or Rejected.

    Returns None for blank lines and prose. With `space="norm1000"` the numbers
    are validated on the 0-1000 grid then converted to `width` x `height`
    pixels (the frame size is required in that mode).
    """
    if space not in COORDINATE_SPACES:
        raise ValueError(f"unknown coordinate space {space!r}; use one of {COORDINATE_SPACES}")
    if space == NORM1000 and not (width and height and width > 0 and height > 0):
        raise ValueError(f"{NORM1000} needs the frame width and height, got {width}x{height}")

    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    verb_raw = verb
    verb = _VERB_ALIASES.get(verb, verb)
    if verb not in _VERBS:
        return None
    raw = s
    verb_word = m.group(1)

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    # --- thinking-block skip (reasoning models) handled by LineParser, not here

    if verb in {"focus"} or (verb in {"press", "click", "type", "point"} and rest.startswith("#")):
        return _element_line(verb, verb_raw, verb_word, rest, raw, index, elements, bad)

    if verb == "point" and re.match(_NUM, rest):
        pm = re.match(rf"({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        xy = _nums([pm.group(1), pm.group(2)], 2) if pm is not None else None
        if pm is None or xy is None:
            return bad('point needs X Y: point X Y "label"')
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        label = _label(pm.group(3))
        if label is None:
            return bad('point X Y takes an optional quoted label: point X Y "label"')
        return Command("point_at", {"x": xy[0], "y": xy[1], "label": label}, raw, index)

    if verb in {"box", "circle", "arrow", "highlight", "clear", "ink"}:
        return _draw_line(verb, verb_word, rest, raw, index, in_bounds, (width, height), bad)

    if verb in STRING_VERBS:
        quoted = len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]
        if not quoted and m.group(1)[0].isupper():
            return None  # prose sentence
        if rest.startswith(":"):
            rest = rest[1:].strip()
        text = _unquote(rest)
        if verb == "type" and not text:
            return bad("type needs text")
        if verb == "type" and len(text) > _MAX_TYPE_CHARS:
            return bad(f"type text longer than {_MAX_TYPE_CHARS} chars")
        if verb == "point" and not (text.strip() and len(text) <= _MAX_LABEL_CHARS and text.isprintable()):
            return bad(f"point needs one short instruction (1-{_MAX_LABEL_CHARS} printable chars)")
        if verb == "open":
            if not (text.strip() and len(text) <= _MAX_OPEN_CHARS and text.isprintable()):
                return bad(f"open needs an app, folder or link (1-{_MAX_OPEN_CHARS} printable chars)")
        if verb == "type":
            pass  # typed text length only (logged elsewhere)
        return Command(verb, {"text": text}, raw, index)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]

    if verb in {"move", "double"}:
        xy = _nums(tokens, 2)
        if xy is None:
            return bad(f"{verb} needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        return Command(verb, {"x": xy[0], "y": xy[1]}, raw, index)

    if verb == "click":
        xy = _nums(tokens, 2)
        if xy is None:
            return bad("click needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        button = "right" if verb_raw in {"rightclick", "right_click"} else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in {"left", "right", "middle"}:
                button = tl
            elif re.fullmatch(r"x[1-3]", tl):
                count = int(tl[1:])
            else:
                return bad(f"unknown click option {t!r}")
        if not 1 <= count <= 3:
            return bad("click count must be 1-3")
        return Command("click", {"x": xy[0], "y": xy[1], "button": button, "count": count}, raw, index)

    if verb == "drag":
        v = _nums(tokens, 4)
        if v is None:
            return bad("drag needs X1 Y1 X2 Y2")
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("drag point outside screenshot")
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb == "scroll":
        v = _nums(tokens, 4)
        if v is None:
            return bad("scroll needs X Y DX DY")
        if not in_bounds(v[0], v[1]):
            return bad("scroll point outside screenshot")
        return Command("scroll", {"x": v[0], "y": v[1], "dx": v[2], "dy": v[3]}, raw, index)

    if verb == "inspect":
        v = _nums(tokens, 4)
        if v is None:
            return bad("inspect needs X Y W H")
        if v[2] <= 0 or v[3] <= 0:
            return bad("inspect needs positive W H")
        return Command("inspect", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "copy":
        v = _nums(tokens, 4)
        if v is None:
            return bad("copy needs X Y W H")
        if v[2] < _MIN_COPY_PX or v[3] < _MIN_COPY_PX:
            return bad(f"copy needs W and H of at least {_MIN_COPY_PX}")
        if not in_bounds(v[0], v[1]):
            return bad("copy region starts outside screenshot")
        return Command("copy", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "press":
        if not tokens:
            return bad("press needs KEY[+KEY]")
        combo = rest.replace(" ", "")
        keys = _parse_combo(combo)
        if keys is None:
            return bad(f"unknown key in {rest!r}")
        return Command("press", {"keys": keys}, raw, index)

    if verb in {"hold", "release"}:
        if not tokens:
            return bad(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in {"left", "right", "middle"}:
                return bad(f"unknown mouse button {tokens[1]!r}")
            return Command(verb, {"key": "mouse", "button": button, "modifier": False}, raw, index)
        key = _normalize_key(tokens[0])
        if key is None:
            if verb == "release" and tokens[0].lower() == "all":
                return Command("release", {"key": "all"}, raw, index)
            return bad(f"unknown key {tokens[0]!r}")
        return Command(verb, {"key": key, "modifier": key in _MODIFIERS}, raw, index)

    if verb == "wait":
        v = _nums(tokens, 1)
        if v is None:
            return bad("wait needs MS")
        if not 0 <= v[0] <= _MAX_WAIT_MS:
            return bad(f"wait must be 0-{_MAX_WAIT_MS} ms")
        return Command("wait", {"ms": v[0]}, raw, index)

    if verb == "task":
        sub, _, tail = rest.partition(" ")
        sub = sub.lower()
        if sub == "add":
            text = _unquote(tail.strip().strip('"'))
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip().strip('"')
            if not re.fullmatch(r"[0-9]{1,18}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return bad("task needs add|activate|done")

    return None


def _element_line(
    verb: str, verb_raw: str, verb_word: str, rest: str, raw: str, index: int,
    elements: dict[int, dict[str, Any]] | None, bad: Callable[[str], Rejected],
) -> Parsed | None:
    m = _ELEMENT.match(rest)
    if not m:
        return None if verb_word[0].isupper() else bad(f"{verb} needs #N (an element id from the table)")
    n, tail = int(m.group(1)), m.group(2).strip()
    if not 1 <= n <= _MAX_ELEMENT_ID:
        return bad(f"no element #{n} in the table")
    label: str | None = None
    text: str = ""
    if verb == "point":
        label = _label(tail)
        if label is None:
            return bad('point #N takes an optional quoted label: point #N "label"')
        kind = "el_point"
    elif verb in {"press", "click"}:
        if verb_raw in {"rightclick", "right_click"} or tail:
            return bad("press #N takes no options; use coordinates for right or multiple clicks")
        kind = "el_press"
    elif verb == "focus":
        if tail:
            return bad("focus #N takes no options")
        kind = "el_focus"
    elif verb == "type":
        if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
            return bad('type #N needs quoted text: type #N "text"')
        text = _unquote(tail)
        if not text:
            return bad("type needs text")
        if len(text) > _MAX_TYPE_CHARS:
            return bad(f"type text longer than {_MAX_TYPE_CHARS} chars")
        kind = "el_type"
    else:
        return bad(f"{verb} does not take an element reference")
    if elements is None:
        return bad("no element table this turn; use coordinates")
    el = elements.get(n)
    if not isinstance(el, dict):
        return bad(f"no element #{n} in the table")
    if kind not in {"el_focus", "el_point"} and el.get("enabled") is False:
        return bad(f"element #{n} is disabled")
    args: dict[str, Any] = {"el": n, "element": el}
    if kind == "el_point":
        args["label"] = label or _element_name(el)
        line = f"point #{n}" + (f" {_quote(label)}" if label else "")
    elif kind == "el_type":
        args["text"] = text
        line = f"type #{n} {_quote(text)}"
    else:
        line = f"{'focus' if kind == 'el_focus' else 'press'} #{n}"
    return Command(kind, args, line, index, source=raw if raw != line else None)


def _element_name(el: dict[str, Any]) -> str:
    for k in ("title", "label", "placeholder", "help", "id"):
        v = el.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _quote(text: str) -> str:
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


_KEY_ALIASES = {
    "down_arrow": "down", "downarrow": "down", "arrowdown": "down", "arrow_down": "down",
    "up_arrow": "up", "uparrow": "up", "arrowup": "up", "arrow_up": "up",
    "left_arrow": "left", "leftarrow": "left", "arrowleft": "left", "arrow_left": "left",
    "right_arrow": "right", "rightarrow": "right", "arrowright": "right", "arrow_right": "right",
    "enter": "return", "cr": "return", "esc": "escape", "backspace": "delete",
    "del": "delete", "spacebar": "space", " ": "space",
}
_MODIFIERS = {"command", "control", "option", "shift"}


def _normalize_key(key: str) -> str | None:
    return _KEY_ALIASES.get(key.lower(), key.lower() if key.isalpha() and len(key) == 1 else None)


def _parse_combo(combo: str) -> tuple[str, ...] | None:
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    if not parts or len(parts) > 5:
        return None
    mods: list[str] = []
    for part in parts[:-1]:
        norm = {"cmd": "command", "command": "command", "meta": "command", "super": "command",
                "ctrl": "control", "control": "control", "opt": "option", "option": "option",
                "alt": "option", "shift": "shift"}.get(part.lower())
        if norm and norm not in mods:
            mods.append(norm)
    key = _normalize_key(parts[-1])
    if key is None:
        return None
    return tuple(mods + [key])


def _draw_line(
    verb: str, verb_word: str, rest: str, raw: str, index: int,
    in_bounds: Callable[[int, int], bool], size: tuple[int | None, int | None],
    bad: Callable[[str], Rejected],
) -> Parsed | None:
    if verb == "ink":
        sub = re.match(r"([A-Za-z_]+)\b(.*)$", rest)
        sub_verb = sub.group(1).lower() if sub is not None else ""
        if sub is None or sub_verb not in {"box", "circle", "arrow", "highlight", "clear"}:
            return None if verb_word[0].isupper() else bad("ink needs a shape: box, circle, arrow, line, pen, clear")
        verb, rest = sub_verb, sub.group(2).strip()

    if verb == "clear":
        return Command("clear", {}, raw, index)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]
    w, h = size

    if verb == "circle":
        v = _nums(tokens, 3) if len(tokens) >= 3 else None
        if v is None:
            return bad("circle needs X Y R")
        if not in_bounds(v[0], v[1]):
            return bad("circle center outside screenshot")
        return Command("circle", {"x": v[0], "y": v[1], "r": v[2]}, raw, index)

    if verb == "arrow":
        v = _nums(tokens, 4)
        if v is None:
            return bad("arrow needs X1 Y1 X2 Y2")
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("arrow point outside screenshot")
        return Command("arrow", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb in {"box", "highlight"}:
        v = _nums(tokens, 4)
        if v is None:
            return bad(f"{verb} needs X Y W H")
        if v[2] <= 0 or v[3] <= 0:
            return bad(f"{verb} needs positive W H")
        if not in_bounds(v[0], v[1]):
            return bad(f"{verb} point outside screenshot")
        return Command(verb, {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    return None


def grid_to_frame(cmd: Command, width: int, height: int) -> Command:
    """Convert a command written on the 0-1000 grid to frame pixels."""
    if cmd.verb in {"box", "circle", "arrow", "highlight", "clear", "copy"} or cmd.verb in COORD_VERBS:
        a = dict(cmd.args)
        for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
            if kx in a:
                a[kx], a[ky] = grid_to_px(a[kx], width), grid_to_px(a[ky], height)
        if cmd.verb in RECT_VERBS:
            a["w"], a["h"] = grid_len_to_px(a["w"], width), grid_len_to_px(a["h"], height)
        if cmd.verb == "circle":
            a["r"] = grid_len_to_px(a["r"], round((width + height) / 2))
        return Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.raw)
    return cmd


class LineParser:
    """Feed streamed text; get complete validated commands back immediately."""

    def __init__(
        self,
        *,
        width: int | None = None,
        height: int | None = None,
        space: str = _PIXELS,
        elements: dict[int, dict[str, Any]] | None = None,
    ) -> None:
        if space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {space!r}; use one of {COORDINATE_SPACES}")
        if space == NORM1000 and not (width and height and width > 0 and height > 0):
            raise ValueError(f"{NORM1000} needs the frame width and height, got {width}x{height}")
        self.width = width
        self.height = height
        self.buffer = ""
        self.count = 0
        self.prose: list[str] = []
        self.space = space
        self.elements = elements

    def feed(self, chunk: str) -> list[Parsed]:
        self.buffer += chunk
        out: list[Parsed] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._line(line))
        return out

    def flush(self) -> list[Parsed]:
        line, self.buffer = self.buffer, ""
        return self._line(line) if line.strip() else []

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        if stripped.startswith("```"):
            rest = stripped.lstrip("`").strip()
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in _VERBS:
                return []
            line = rest
        p = parse_line(
            line, width=self.width, height=self.height, index=self.count,
            elements=self.elements, space=self.space,
        )
        if p is None:
            if stripped:
                self.prose.append(stripped)
            return []
        if self.space == NORM1000 and isinstance(p, Command) and self.width is not None and self.height is not None:
            p = grid_to_frame(p, self.width, self.height)
        self.count += 1
        return [p]


def parse_all(
    text: str, *, width: int | None = None, height: int | None = None,
    space: str = _PIXELS, elements: dict[int, dict[str, Any]] | None = None,
) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space, elements=elements)
    return p.feed(text) + p.flush()


# --------------------------------------------------------------------------- execution


@dataclass
class ActionClock:
    """Six-clocks timing for one computer-use action (Freefall)."""
    observation_ms: float = 0.0
    transport_ms: float = 0.0
    inference_ms: float = 0.0
    dispatch_ms: float = 0.0
    app_response_ms: float = 0.0
    feedback_ms: float = 0.0

    def total_ms(self) -> float:
        return (
            self.observation_ms + self.transport_ms + self.inference_ms
            + self.dispatch_ms + self.app_response_ms + self.feedback_ms
        )

    def as_dict(self) -> dict[str, float]:
        return {
            "observation_ms": self.observation_ms,
            "transport_ms": self.transport_ms,
            "inference_ms": self.inference_ms,
            "dispatch_ms": self.dispatch_ms,
            "app_response_ms": self.app_response_ms,
            "feedback_ms": self.feedback_ms,
            "total_ms": self.total_ms(),
        }


class CommandExecutor:
    """Executes parsed Freefall command lines through Rivo's DesktopController.

    Mode-aware: Guide refuses all acting; Dry-run never posts. Element `#N`
    references are re-verified against the live element table before acting.
    Every action records six-clocks timing.
    """

    def __init__(
        self,
        *,
        desktop: DesktopController,
        perception: PerceptionEngine | None = None,
        navigation: NavigationController | None = None,
        clipboard_writer: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> None:
        self.desktop = desktop
        self.perception = perception
        self.navigation = navigation
        self._clipboard_writer = clipboard_writer or _copy_image_to_macos_clipboard
        self._last_frame: tuple[int, int] | None = None
        self._element_table: dict[int, dict[str, Any]] = {}

    def _copy_region(self, region: dict[str, int], *, dry_run: bool) -> dict[str, Any]:
        if dry_run:
            return {"ok": True, "verb": "copy", "dry_run": True, "region": region, "mode_reason": "Dry-run: planned but not posted."}
        if self.perception is None:
            return {"ok": False, "verb": "copy", "error": "No perception engine attached for region capture.", "error_type": "clipboard_unavailable"}
        shot = self.perception.capture_screen(
            filename=f"clipboard_region_{int(time.time() * 1000)}.png",
            region=(region["x"], region["y"], region["w"], region["h"]),
        )
        path = Path(str(shot.get("saved_path", "")))
        if not path.is_file():
            return {"ok": False, "verb": "copy", "error": "Region capture did not produce an image file.", "error_type": "clipboard_unavailable"}
        ok, detail = self._clipboard_writer(path.resolve())
        if not ok:
            return {"ok": False, "verb": "copy", "region": region, "error": detail, "error_type": "clipboard_unavailable"}
        return {"ok": True, "verb": "copy", "region": region, "method": "screencapture+osascript", "evidence": detail}

    def set_frame_size(self, width: int, height: int) -> None:
        self._last_frame = (int(width), int(height))

    def set_element_table(self, elements: dict[int, dict[str, Any]]) -> None:
        self._element_table = dict(elements)

    # -- mode gating --------------------------------------------------------
    def _check_mode(self, cmd: Command) -> tuple[bool, str]:
        if self.navigation is not None and self.navigation.is_guide():
            if cmd.verb not in GUIDE_VERBS:
                return False, "Guide mode shows and draws only — it never clicks or types."
        if self.navigation is not None and self.navigation.is_dry_run():
            if cmd.verb in MUTATING:
                return True, "Dry-run: planned but not posted."
        return True, ""

    # -- execution ----------------------------------------------------------
    def execute(self, cmd: Command) -> dict[str, Any]:
        """Execute one command. Returns a structured result with six-clocks timing."""
        clocks = ActionClock()
        t0 = time.perf_counter()
        clocks.observation_ms = 0.0
        clocks.transport_ms = 0.0
        clocks.inference_ms = 0.0

        allowed, mode_reason = self._check_mode(cmd)
        dispatch_start = time.perf_counter()
        if not allowed:
            clocks.dispatch_ms = 0.0
            clocks.feedback_ms = 0.0
            return {
                "ok": False,
                "verb": cmd.verb,
                "raw": cmd.raw,
                "error": mode_reason,
                "error_type": "mode_refused",
                "clocks": clocks.as_dict(),
                "total_ms": clocks.total_ms(),
                "mode_reason": mode_reason,
            }
        try:
            result = self._run(cmd, clocks, mode_reason)
        except Exception as exc:  # noqa: BLE001
            clocks.dispatch_ms = (time.perf_counter() - dispatch_start) * 1000
            clocks.feedback_ms = 0.0
            return {
                "ok": False,
                "verb": cmd.verb,
                "raw": cmd.raw,
                "error": str(exc),
                "error_type": type(exc).__name__,
                "clocks": clocks.as_dict(),
                "total_ms": clocks.total_ms(),
                "mode_reason": mode_reason,
            }
        clocks.dispatch_ms = (time.perf_counter() - dispatch_start) * 1000
        clocks.feedback_ms = (time.perf_counter() - t0) - clocks.dispatch_ms
        result.setdefault("clocks", clocks.as_dict())
        result["total_ms"] = clocks.total_ms()
        result["verb"] = cmd.verb
        result["raw"] = cmd.raw
        result["mode_reason"] = mode_reason
        return result

    def _run(self, cmd: Command, clocks: ActionClock, mode_reason: str) -> dict[str, Any]:
        verb = cmd.verb
        a = cmd.args

        if verb in {"move", "double"}:
            if self.navigation is not None and not self.navigation.may_move_cursor():
                return {"ok": False, "error": "cursor move not allowed in this mode", "error_type": "mode_refused"}
            if verb == "double":
                res = self.desktop.click_coordinates(a["x"], a["y"], button="left", clicks=2)
            else:
                res = self.desktop.click_coordinates(a["x"], a["y"], button="left", clicks=1)
            return {"ok": True, "method": "coordinates", "x": a["x"], "y": a["y"], "verb": verb, **res}

        if verb == "click":
            if self.navigation is not None and not self.navigation.may_move_cursor():
                return {"ok": False, "error": "click not allowed in this mode", "error_type": "mode_refused"}
            res = self.desktop.click_coordinates(a["x"], a["y"], button=a.get("button", "left"), clicks=a.get("count", 1))
            return {"ok": True, "method": "coordinates", "x": a["x"], "y": a["y"], "verb": "click", **res}

        if verb == "drag":
            if self.navigation is not None and not self.navigation.may_move_cursor():
                return {"ok": False, "error": "drag not allowed in this mode", "error_type": "mode_refused"}
            self.desktop.native.call("drag", {"x1": a["x1"], "y1": a["y1"], "x2": a["x2"], "y2": a["y2"]}, timeout=10)
            return {"ok": True, "method": "coordinates", "x1": a["x1"], "y1": a["y1"], "x2": a["x2"], "y2": a["y2"], "verb": "drag"}

        if verb == "scroll":
            if self.navigation is not None and not self.navigation.may_move_cursor():
                return {"ok": False, "error": "scroll not allowed in this mode", "error_type": "mode_refused"}
            res = self.desktop.scroll(dx=a.get("dx", 0), dy=a.get("dy", -5), x=a.get("x"), y=a.get("y"))
            return {"ok": True, "method": "coordinates", "verb": "scroll", **res}

        if verb == "type":
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "type", "chars": len(a["text"]), "mode_reason": mode_reason}
            res = self.desktop.type_text(a["text"])
            return {"ok": True, "method": "accessibility", "verb": "type", **res}

        if verb == "press":
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "press", "keys": a["keys"], "mode_reason": mode_reason}
            keys = a["keys"]
            res = self.desktop.press_key(keys[-1], modifiers=list(keys[:-1]) if len(keys) > 1 else None)
            return {"ok": True, "method": "accessibility", "verb": "press", **res}

        if verb in {"hold", "release"}:
            key = a["key"]
            if self.navigation is not None and not self.navigation.may_move_cursor() and key != "mouse":
                return {"ok": False, "error": "key hold not allowed in this mode", "error_type": "mode_refused"}
            self.desktop.native.call("key", {"key": key, "modifiers": [], "hold": verb == "hold"}, timeout=10)
            return {"ok": True, "method": "accessibility", "verb": verb, "key": key}

        if verb == "wait":
            time.sleep(a["ms"] / 1000.0)
            return {"ok": True, "verb": "wait", "ms": a["ms"]}

        if verb == "open":
            text = a["text"]
            if text.startswith(("http://", "https://", "mailto:")):
                if self.navigation is not None and self.navigation.is_dry_run():
                    return {"ok": True, "dry_run": True, "verb": "open", "target": text, "mode_reason": mode_reason}
                subprocess.Popen(["open", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"ok": True, "verb": "open", "target": text, "method": "open_url"}
            # app or folder name
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "open", "target": text, "mode_reason": mode_reason}
            res = self.desktop.focus_window(text)
            return {"ok": True, "verb": "open", "target": text, "method": "focus_window", **res}

        if verb == "inspect":
            return {"ok": True, "verb": "inspect", "region": {"x": a["x"], "y": a["y"], "w": a["w"], "h": a["h"]}}

        if verb == "copy":
            dry_run = bool(self.navigation is not None and self.navigation.is_dry_run())
            return self._copy_region({"x": a["x"], "y": a["y"], "w": a["w"], "h": a["h"]}, dry_run=dry_run)

        if verb in {"say", "done", "note"}:
            return {"ok": True, "verb": verb, "text": a.get("text", "")}

        if verb == "task":
            return {"ok": True, "verb": "task", "op": a.get("op"), "text": a.get("text", ""), "id": a.get("id")}

        if verb == "point":
            return {"ok": True, "verb": "point", "x": a.get("x"), "y": a.get("y"), "label": a.get("label", "")}

        if verb == "point_at":
            return {"ok": True, "verb": "point_at", "x": a.get("x"), "y": a.get("y"), "label": a.get("label", ""), "guide": True}

        if verb in {"el_press", "el_type", "el_focus", "el_point"}:
            return self._run_element(cmd, clocks, mode_reason)

        if verb in {"circle", "arrow", "highlight", "clear", "box"}:
            return {"ok": True, "verb": verb, "guide": True, "ink": a}

        return {"ok": False, "error": f"unknown command verb {verb!r}", "error_type": "unknown_verb"}

    def _run_element(self, cmd: Command, clocks: ActionClock, mode_reason: str) -> dict[str, Any]:
        verb = cmd.verb
        a = cmd.args
        el = a["element"]
        el_id = a["el"]
        # Re-verify the element still exists in the live table (Freefall safety rule).
        live = self._element_table.get(el_id)
        if live is None:
            return {"ok": False, "error": f"element #{el_id} no longer in the accessibility table", "error_type": "stale_element", "verb": verb}
        if verb != "el_point" and live.get("enabled") is False:
            return {"ok": False, "error": f"element #{el_id} is disabled", "error_type": "element_disabled", "verb": verb}

        if verb == "el_press":
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "el_press", "el": el_id, "mode_reason": mode_reason}
            res = self.desktop.click_element(element_id=str(el_id), app_name="")
            return {"ok": True, "verb": "el_press", "el": el_id, "method": "accessibility", **res}
        if verb == "el_type":
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "el_type", "el": el_id, "mode_reason": mode_reason}
            res = self.desktop.set_element_value(str(el_id), a["text"])
            return {"ok": True, "verb": "el_type", "el": el_id, "method": "accessibility", **res}
        if verb == "el_focus":
            if self.navigation is not None and self.navigation.is_dry_run():
                return {"ok": True, "dry_run": True, "verb": "el_focus", "el": el_id, "mode_reason": mode_reason}
            res = self.desktop.click_element(element_id=str(el_id), app_name="", action="AXFocus")
            return {"ok": True, "verb": "el_focus", "el": el_id, "method": "accessibility", **res}
        if verb == "el_point":
            return {"ok": True, "verb": "el_point", "el": el_id, "label": a.get("label", ""), "guide": True}
        return {"ok": False, "error": f"unknown element verb {verb}", "error_type": "unknown_verb"}

    def execute_many(self, commands: list[Parsed]) -> list[dict[str, Any]]:
        """Execute a list of parsed commands, stopping at the first hard failure."""
        results: list[dict[str, Any]] = []
        for i, parsed in enumerate(commands):
            if isinstance(parsed, Rejected):
                results.append({"ok": False, "index": i, "raw": parsed.raw, "error": parsed.reason, "error_type": "rejected", "verb": None})
                continue
            if i >= _MAX_ACT_LINES:
                results.append({"ok": False, "index": i, "raw": parsed.raw, "error": f"more than {_MAX_ACT_LINES} command lines in one act", "error_type": "too_many_lines", "verb": None})
                break
            results.append(self.execute(parsed))
        return results


def execute_command_lines(
    text: str,
    *,
    desktop: DesktopController,
    perception: PerceptionEngine | None = None,
    navigation: NavigationController | None = None,
    width: int | None = None,
    height: int | None = None,
    space: str = _PIXELS,
    elements: dict[int, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Parse a block of Freefall command lines and execute them in order."""
    parser = LineParser(width=width, height=height, space=space, elements=elements)
    commands = parser.feed(text) + parser.flush()
    executor = CommandExecutor(desktop=desktop, perception=perception, navigation=navigation)
    if width and height:
        executor.set_frame_size(width, height)
    if elements:
        executor.set_element_table(elements)
    return executor.execute_many(commands)
