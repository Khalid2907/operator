"""Semantic end-of-turn (VAD), backchannel filler guard, and Guide/Drive intent classifier.

Inspired by OpenAI Realtime API `semantic_vad` and OpenAI Skydive's real-time voice
interaction model, implemented as a deterministic ~0.05 ms local classifier supporting
English, Egyptian Arabic, and mixed Arabic-English code-switching:

- `backchannel`: brief conversational acknowledgments ("uh-huh", "yeah", "تمام", "اها")
  that must NOT abort or redirect active agent execution (unless awaiting approval).
- `incomplete`: utterances ending in hanging conjunctions, prepositions, open verbs,
  or mid-clause pauses ("open Safari and...", "send an email to...", "افتح سفاري و...")
  -> extends the silence window so long spoken instructions are never truncated.
- `complete_fast`: short definitive voice commands ("scroll down", "next tab", "stop",
  "pause", "open Safari", "guide mode", "انزل", "وقف") -> snaps immediately (~0.55 s).
- `complete`: well-formed multi-word request -> standard silence window (~1.4 s).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.computer.navigation_mode import NavigationMode
from app.voice.bilingual import normalize_bilingual_transcript, strip_diacritics_and_normalize
from app.voice.commands import classify_interruption

CompletenessState = Literal["complete_fast", "complete", "incomplete", "backchannel"]


@dataclass(frozen=True)
class UtteranceCompleteness:
    state: CompletenessState
    recommended_silence_s: float
    confidence: float
    reason: str


# Brief conversational backchannels spoken while watching the agent work.
# NOTE: During a pending approval dialog, callers MUST evaluate explicit approval first
# so "yes" / "ok" / "تمام" still approves when confirmation is requested.
_BACKCHANNEL_PHRASES: frozenset[str] = frozenset(
    {
        "uh huh",
        "uh-huh",
        "uhhuh",
        "mm hmm",
        "mm-hmm",
        "mhm",
        "mhmm",
        "hmm",
        "hm",
        "yeah",
        "yep",
        "yup",
        "right",
        "alright",
        "all right",
        "okay",
        "ok",
        "cool",
        "nice",
        "great",
        "got it",
        "i see",
        "makes sense",
        "sure",
        "sounds good",
        "اها",
        "آها",
        "اه",
        "تمام",
        "ماشي",
        "اوكي",
        "طيب",
        "حلو",
        "جميل",
        "فهمت",
        "كويس",
    }
)

# Trailing English tokens that strongly signal the speaker is mid-sentence and pausing to think.
_INCOMPLETE_TRAILING_EN: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "but",
        "so",
        "then",
        "because",
        "since",
        "while",
        "if",
        "when",
        "where",
        "that",
        "which",
        "who",
        "to",
        "for",
        "from",
        "with",
        "about",
        "into",
        "onto",
        "in",
        "on",
        "at",
        "by",
        "of",
        "as",
        "like",
        "than",
        "the",
        "a",
        "an",
        "my",
        "your",
        "this",
        "these",
        "those",
        "please",
        "just",
        "also",
        "actually",
        "maybe",
        "open",
        "launch",
        "focus",
        "search",
        "find",
        "send",
        "email",
        "draft",
        "write",
        "type",
        "move",
        "copy",
        "rename",
        "delete",
        "create",
        "organize",
        "explain",
        "tell",
        "show",
        "check",
    }
)

# Trailing Arabic tokens (normalized without diacritics) signaling an unfinished clause.
_INCOMPLETE_TRAILING_AR: frozenset[str] = frozenset(
    {
        "و",
        "او",
        "بس",
        "بعدين",
        "ثم",
        "علشان",
        "عشان",
        "لان",
        "لو",
        "لما",
        "في",
        "على",
        "علي",
        "من",
        "عن",
        "الي",
        "الى",
        "ل",
        "مع",
        "بتاع",
        "بتاعت",
        "اللي",
        "ده",
        "دي",
        "افتح",
        "ابحث",
        "دور",
        "ابعت",
        "ارسل",
        "اكتب",
        "شوف",
        "وريني",
        "اعمل",
        "رتب",
        "انقل",
    }
)

# Short, self-contained fast voice commands that can snap immediately (~0.55s silence).
_FAST_COMPLETE_RE = re.compile(
    r"^(?:(?:hey\s+rivo|rivo|يا\s+ريفو|ريفو)[,\s،]+)?"
    r"(?:"
    r"(?:scroll|move|go)\s+(?:up|down)(?:\s+(?:\d{1,2}|a\s+page|one\s+page|two\s+pages))?"
    r"|page\s+(?:up|down)"
    r"|(?:next|previous|prev)\s+tab"
    r"|new\s+tab|reload(?:\s+page)?|refresh(?:\s+page)?"
    r"|(?:go\s+)?(?:back|forward)"
    r"|zoom\s+(?:in|out)"
    r"|undo(?:\s+that)?"
    r"|(?:left\s+|right\s+|double\s+)?click"
    r"|(?:again|more|a\s+little\s+more|another\s+page)"
    r"|(?:open|launch|focus|switch\s+to)\s+[A-Za-z0-9 ._+-]{2,32}"
    r"|(?:guide|drive|background|dry[\s-]?run)\s+mode"
    r"|switch\s+to\s+(?:guide|drive|background|dry[\s-]?run)(?:\s+mode)?"
    r"|(?:what(?:'s|\s+is)?\s+the\s+time|what\s+time\s+is\s+it|what(?:'s|\s+is)?\s+today'?s?\s+date)"
    r"|(?:continue|resume|keep\s+going)"
    r"|(?:انزل(?:\s+تحت)?|اطلع(?:\s+فوق)?|ارجع|تراجع|تاب\s+جديد|اعمل\s+ريفريش|حدث\s+الصفح[ةه]|كمان|شوية\s+كمان|كمل|اضغط|دوس)"
    r"|(?:افتح\s+[A-Za-z0-9\u0621-\u064a ._+-]{2,30})"
    r"|(?:وضع\s+(?:الارشاد|الإرشاد|التحكم|الخلفي[ةه]|التجرب[ةه]))"
    r")\s*[.!?؟]*$",
    re.IGNORECASE,
)

# Skydive Guide-mode phrasing ("show me where...", "where is...", "point to...", "فين...")
_GUIDE_INTENT_RE = re.compile(
    r"(?:^|\b)(?:"
    r"show\s+me\s+(?:where|how|which)"
    r"|where\s+(?:is|are|do\s+i\s+find|can\s+i\s+find|to\s+click)"
    r"|point\s+(?:to|at|out)"
    r"|highlight\s+(?:the|where)"
    r"|which\s+(?:button|menu|tab|icon|setting)"
    r"|how\s+do\s+i\s+(?:find|get\s+to|enable|turn\s+on|open|change)"
    r"|guide\s+me\s+(?:to|through)"
    r"|don'?t\s+click[,\s]+(?:just\s+)?show\s+me"
    r"|وريني\s+فين|فين\s+(?:زرار|زر|قائم[ةه]|اعدادات|إعدادات|مكان|التاب)"
    r"|شاور\s+عل[ىي]|علم\s+عل[ىي]|ازاي\s+(?:اوصل|أوصل|افتح|أفتح|اعمل|أعمل)"
    r")",
    re.IGNORECASE,
)

# Explicit voice commands to switch SkyDive/Freefall navigation mode.
_NAV_MODE_PATTERNS: tuple[tuple[re.Pattern[str], NavigationMode], ...] = (
    (
        re.compile(
            r"^(?:(?:hey\s+rivo|rivo|يا\s+ريفو|ريفو)[,\s،]+)?"
            r"(?:(?:switch\s+to|enable|use|enter|turn\s+on|activate|go\s+to)\s+)?"
            r"(?:guide\s+mode|coaching\s+mode|show[\s-]me\s+mode|guide(?:\s+only)?|"
            r"(?:فعل\s+|شغل\s+|حول\s+ل[ـ ]?)?وضع\s+(?:الارشاد|الإرشاد|التوجيه))\s*[.!?؟]*$",
            re.IGNORECASE,
        ),
        "guide",
    ),
    (
        re.compile(
            r"^(?:(?:hey\s+rivo|rivo|يا\s+ريفو|ريفو)[,\s،]+)?"
            r"(?:(?:switch\s+to|enable|use|enter|turn\s+on|activate|go\s+to)\s+)?"
            r"(?:drive\s+mode|full\s+drive(?:\s+mode)?|take\s+the\s+wheel|drive\s+for\s+me|"
            r"(?:فعل\s+|شغل\s+|حول\s+ل[ـ ]?)?وضع\s+(?:التحكم|القياد[ةه]))\s*[.!?؟]*$",
            re.IGNORECASE,
        ),
        "drive",
    ),
    (
        re.compile(
            r"^(?:(?:hey\s+rivo|rivo|يا\s+ريفو|ريفو)[,\s،]+)?"
            r"(?:(?:switch\s+to|enable|use|enter|turn\s+on|activate|go\s+to)\s+)?"
            r"(?:background\s+mode|"
            r"(?:فعل\s+|شغل\s+|حول\s+ل[ـ ]?)?وضع\s+الخلفي[ةه])\s*[.!?؟]*$",
            re.IGNORECASE,
        ),
        "background",
    ),
    (
        re.compile(
            r"^(?:(?:hey\s+rivo|rivo|يا\s+ريفو|ريفو)[,\s،]+)?"
            r"(?:(?:switch\s+to|enable|use|enter|turn\s+on|activate|go\s+to)\s+)?"
            r"(?:dry[\s-]?run(?:\s+mode)?|preview\s+mode|"
            r"(?:فعل\s+|شغل\s+|حول\s+ل[ـ ]?)?وضع\s+التجرب[ةه])\s*[.!?؟]*$",
            re.IGNORECASE,
        ),
        "dry-run",
    ),
)


def _fold_words(text: str) -> str:
    folded = strip_diacritics_and_normalize(normalize_bilingual_transcript(text))
    cleaned = re.sub(r"[^A-Za-z0-9\u0621-\u064a\u0660-\u0669\s'\-]", " ", folded)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def is_backchannel_filler(text: str) -> bool:
    """True for brief non-directive vocalizations ('uh-huh', 'yeah', 'تمام') that should not abort active work."""
    norm = _fold_words(text)
    if not norm:
        return True
    if norm in _BACKCHANNEL_PHRASES:
        return True
    # Repeated two-word backchannels like "yeah yeah", "ok ok", "تمام تمام"
    parts = norm.split()
    return len(parts) == 2 and parts[0] == parts[1] and parts[0] in _BACKCHANNEL_PHRASES


def is_guide_intent(text: str) -> bool:
    """True when the user is asking Rivo to locate/show/coach on screen rather than click for them."""
    clean = normalize_bilingual_transcript(text)
    if not clean:
        return False
    return bool(_GUIDE_INTENT_RE.search(clean))


def parse_navigation_mode_voice(text: str) -> NavigationMode | None:
    """Parse an explicit spoken Skydive/Freefall navigation mode switch."""
    clean = normalize_bilingual_transcript(text)
    if not clean:
        return None
    for pattern, mode in _NAV_MODE_PATTERNS:
        if pattern.match(clean):
            return mode
    return None


def classify_utterance_completeness(text: str) -> UtteranceCompleteness:
    """Estimate semantic end-of-turn readiness and optimal silence timeout (OpenAI Realtime semantic_vad style)."""
    raw = normalize_bilingual_transcript(text)
    if not raw:
        return UtteranceCompleteness("incomplete", 2.0, 0.5, "empty")

    # 1. Pure cancellation / pause commands snap immediately!
    intr = classify_interruption(raw)
    if intr.kind in {"cancel", "pause"}:
        return UtteranceCompleteness("complete_fast", 0.45, 0.96, f"interruption:{intr.kind}")

    # 2. Pure backchannel fillers
    if is_backchannel_filler(raw):
        return UtteranceCompleteness("backchannel", 0.8, 0.92, "backchannel_filler")

    # 3. Trailing ellipsis or comma strongly signals the user paused mid-thought
    stripped = raw.rstrip()
    if stripped.endswith(("...", "…", ",", "،", ":", ";", "-")):
        return UtteranceCompleteness("incomplete", 2.8, 0.88, "trailing_pause_punctuation")

    # 4. Check trailing hanging token (conjunction, preposition, open verb)
    norm = _fold_words(raw)
    words = norm.split()
    if not words:
        return UtteranceCompleteness("incomplete", 2.0, 0.5, "no_words")

    last_word = words[-1]
    if last_word in _INCOMPLETE_TRAILING_EN or last_word in _INCOMPLETE_TRAILING_AR:
        return UtteranceCompleteness("incomplete", 2.8, 0.86, f"hanging_token:{last_word}")

    # Bare wake word ("Hey Rivo", "Rivo", "يا ريفو") with no command yet -> wait generously!
    if norm in {"rivo", "hey rivo", "ok rivo", "okay rivo", "يا ريفو", "ريفو"}:
        return UtteranceCompleteness("incomplete", 3.5, 0.95, "bare_wake_phrase")

    # 5. Definitive short commands / mode switches / scroll / tab / open app -> snap fast!
    if _FAST_COMPLETE_RE.match(raw):
        return UtteranceCompleteness("complete_fast", 0.55, 0.94, "definitive_short_command")

    # 6. Single bare noun/pronoun with no verb ("Safari", "Downloads", "email") is often a pause before the verb
    if len(words) == 1 and last_word not in {"stop", "pause", "wait", "continue", "resume", "undo", "click", "reload", "refresh", "back", "forward", "again", "more"}:
        return UtteranceCompleteness("incomplete", 2.4, 0.72, "single_word_waiting_for_clause")

    return UtteranceCompleteness("complete", 1.4, 0.82, "standard_complete_utterance")
