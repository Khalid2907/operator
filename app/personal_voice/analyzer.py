import json
import os
import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.personal_voice.store import PersonalVoiceStore

_WORD_RE = re.compile(r"[A-Za-z'\u0600-\u06ff]{2,}", re.UNICODE)

_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "you", "your", "from", "have",
        "are", "was", "were", "can", "could", "would", "should", "will", "not", "but",
        "all", "just", "about", "what", "when", "where", "how", "why", "who", "which",
        "into", "out", "then", "than", "also", "like", "more", "some", "make", "need",
        "want", "give", "get", "use", "using", "here", "there", "they", "them", "their",
        "his", "her", "its", "our", "one", "two", "now", "only", "very", "too", "yes",
        "please", "help", "write", "explain", "create", "build", "add", "change", "new",
        "في", "من", "على", "الى", "إلى", "عن", "مع", "هذا", "هذه", "ان", "أن", "إن",
        "لا", "ما", "هو", "هي", "كان", "كل", "او", "أو", "بعد", "قبل", "بين", "عشان",
        "بس", "اللي", "دي", "ده", "انا", "أنا", "انت", "أنت", "احنا", "فيها", "عليه",
    }
)

_CONTEXT_BASE_GUIDANCE: dict[str, str] = {
    "programming": (
        "English technical register; direct, incremental engineering steps; explain architectural "
        "trade-offs clearly without filler or giant unexplained code dumps."
    ),
    "technical": (
        "English technical register; concise, analytical, systems-level explanations with concrete "
        "examples; challenge weak assumptions honestly."
    ),
    "design": (
        "Sharp creative & brand-strategy lens; structured visual/UX critique; practical typography, "
        "layout, and positioning guidance."
    ),
    "business": (
        "Strategic, candid business collaborator; strategy before execution; honest critique over "
        "flattery; crisp actionable structure."
    ),
    "academic": (
        "Clear, structured conceptual teaching with worked examples; build genuine understanding "
        "without unnecessary fluff."
    ),
    "professional": (
        "Polished, natural, concise professional tone; zero slang, zero copied typos, clear "
        "intent and audience fit."
    ),
    "casual": (
        "Warm, direct collaborator; mirror Egyptian Arabic or natural Arabic-English switching "
        "matching the user's message without forcing slang or fake enthusiasm."
    ),
    "general": (
        "Concise, direct collaborator; match the user's language (English, Egyptian Arabic, or "
        "natural bilingual mix); skip boilerplate introductions."
    ),
}


def _pct(count: int, total: int) -> float:
    return round((count / total) * 100.0, 1) if total > 0 else 0.0


def build_personal_voice_profile(
    store: PersonalVoiceStore,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Analyze real imported & live user messages to build a measured, versioned voice profile.

    Every metric is computed directly from active non-excluded records in `PersonalVoiceStore`.
    """
    rows = store.iter_active_interactions()
    stats = store.compute_stats()
    total = len(rows)

    word_counts: list[int] = []
    short_msgs = 0
    lowercase_latin = 0
    latin_msgs = 0
    correction_count = 0
    followup_count = 0
    lang_counts: Counter[str] = Counter()
    ctx_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    ctx_words: dict[str, Counter[str]] = {}
    ctx_langs: dict[str, Counter[str]] = {}

    for row in rows:
        utext = str(row["user_text"] or "")
        wc = int(row["word_count"] or len(utext.split()))
        word_counts.append(wc)
        if wc <= 15:
            short_msgs += 1
        lang = str(row["language_mix"] or "en")
        ctx = str(row["context"] or "general")
        mtype = str(row["message_type"] or "conversational")

        lang_counts[lang] += 1
        ctx_counts[ctx] += 1
        type_counts[mtype] += 1
        if lang in {"en", "mixed", "arabizi"}:
            latin_msgs += 1
            if row["is_lowercase"]:
                lowercase_latin += 1
        if row["is_correction"]:
            correction_count += 1
        if mtype == "followup":
            followup_count += 1

        ctx_langs.setdefault(ctx, Counter())[lang] += 1
        tokens = [w.lower() for w in _WORD_RE.findall(utext) if len(w) >= 3]
        filtered = [t for t in tokens if t not in _STOPWORDS and not t.isdigit()]
        ctx_words.setdefault(ctx, Counter()).update(filtered)

    median_words = round(float(statistics.median(word_counts)), 1) if word_counts else 0.0
    avg_words = round(sum(word_counts) / total, 1) if total > 0 else 0.0

    context_profiles: dict[str, dict[str, Any]] = {}
    for ctx, guidance in _CONTEXT_BASE_GUIDANCE.items():
        cnt = ctx_counts.get(ctx, 0)
        dom_lang = ctx_langs[ctx].most_common(1)[0][0] if ctx in ctx_langs and ctx_langs[ctx] else "en"
        top_terms = [w for w, _ in ctx_words.get(ctx, Counter()).most_common(8)]
        context_profiles[ctx] = {
            "sample_count": cnt,
            "share_pct": _pct(cnt, total),
            "dominant_language": dom_lang,
            "top_domain_terms": top_terms,
            "guidance": guidance,
        }

    # Build a crisp universal communication summary derived purely from measured stats
    en_pct = _pct(lang_counts.get("en", 0), total)
    ar_pct = _pct(lang_counts.get("ar", 0), total)
    mixed_pct = _pct(lang_counts.get("mixed", 0) + lang_counts.get("arabizi", 0), total)
    short_pct = _pct(short_msgs, total)
    lower_pct = _pct(lowercase_latin, latin_msgs)

    profile: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus_summary": {
            "conversations": stats["conversations"],
            "active_interactions": total,
            "excluded_interactions": stats["excluded_interactions"],
            "feedback_events": stats["feedback_events"],
            "sources": stats["sources"],
        },
        "measured_metrics": {
            "language_distribution_pct": {
                "english": en_pct,
                "arabic": ar_pct,
                "mixed_or_arabizi": mixed_pct,
            },
            "median_user_words": median_words,
            "avg_user_words": avg_words,
            "short_direct_messages_pct": short_pct,
            "casual_lowercase_pct": lower_pct,
            "followups_pct": _pct(followup_count, total),
            "corrections_pct": _pct(correction_count, total),
            "message_types": dict(type_counts),
        },
        "style_directives": [
            "Mirror the user's active language naturally (English for tech/code/business, Egyptian Arabic or bilingual code-switching when the user writes in Arabic/mixed) without forced translation.",
            "Be concise, direct, and practical — skip formal customer-service intros and get straight to actionable steps.",
            "Act as a sharp technical collaborator: explain trade-offs clearly, challenge weak assumptions honestly, and never blindly agree.",
            "Match formality to context: casual and spontaneous in chat, clean and polished in professional emails/client writing (never copy typos or inject forced slang).",
        ],
        "context_profiles": context_profiles,
    }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(output_path, 0o600)
        except OSError:
            pass

    return profile
