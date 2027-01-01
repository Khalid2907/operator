"""ISO 639-1 spoken language normalization for local speech-to-text.

Ported from Freefall (`src/freefall/audio/languages.py`, MIT License, Copyright 2026 Freefall contributors).
"""

from __future__ import annotations

import re

LANGUAGES: dict[str, str] = {
    "en": "English",
    "ar": "Arabic",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "hi": "Hindi",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "it": "Italian",
    "nl": "Dutch",
    "pl": "Polish",
    "tr": "Turkish",
    "uk": "Ukrainian",
}
_CODE = re.compile(r"^[a-z]{2,3}$")


def normalize_language(code: str | None) -> str:
    """'ar-EG', 'en_US', 'bilingual', 'auto' -> 'ar', 'en', '', ''."""
    raw = (code or "").strip().lower().replace("_", "-")
    if raw in {"", "auto", "detect", "bilingual"}:
        return ""
    base = raw.split("-", 1)[0]
    if not _CODE.match(base):
        raise ValueError(f"unknown language {code!r}: use ISO 639-1 code (e.g. en, ar-EG) or auto/bilingual")
    return base


def language_name(code: str | None) -> str:
    base = normalize_language(code)
    return LANGUAGES.get(base, base or "Auto")
