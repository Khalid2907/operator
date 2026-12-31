import re
from typing import Any, Literal

LanguageMix = Literal["en", "ar", "mixed", "arabizi"]
ContextProfile = Literal[
    "programming",
    "technical",
    "design",
    "business",
    "academic",
    "professional",
    "casual",
    "general",
]
MessageType = Literal["command", "question", "correction", "followup", "conversational"]

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06ff]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
_ARABIZI_TOKEN_RE = re.compile(
    r"\b(?:3a[a-z]+|3ashan|3amel|3ayez|7aga|7elw|5alas|2ol|2ool|ya3ni|y3ni|msh|mesh|ezay|ezzay|keda|kda|bgd|bardo|shokran|tamam|yalla|habibi|wallahi|enta|ana|fe|leh)\b",
    re.IGNORECASE,
)

_CONTEXT_KEYWORDS: dict[ContextProfile, frozenset[str]] = {
    "programming": frozenset(
        {
            "python", "javascript", "typescript", "react", "nextjs", "html", "css",
            "sql", "mysql", "postgres", "fastapi", "git", "github", "docker", "api",
            "bug", "error", "traceback", "function", "class", "component", "commit",
            "push", "repo", "code", "coding", "debug", "refactor", "test", "script",
            "terminal", "swift", "cpp", "algorithm", "backend", "frontend", "css",
            "كود", "برمجة", "بايثون", "جافاسكريبت", "ايرور",
        }
    ),
    "technical": frozenset(
        {
            "ai", "llm", "ollama", "qwen", "agent", "rag", "embedding", "vector",
            "model", "fine-tune", "lora", "prompt", "macos", "linux", "network",
            "wifi", "server", "cloud", "architecture", "system", "security", "cyber",
            "automation", "n8n", "database", "hardware", "gpu", "cpu", "ram",
            "ذكاء", "موديل", "سيرفر", "شبكة",
        }
    ),
    "design": frozenset(
        {
            "design", "logo", "brand", "branding", "identity", "figma", "photoshop",
            "illustrator", "indesign", "typography", "color", "palette", "poster",
            "ui", "ux", "layout", "portfolio", "behance", "visual", "creative",
            "video", "premiere", "after", "social", "mockup", "font",
            "تصميم", "لوجو", "براند", "هوية", "ألوان", "الوان", "جرافيك",
        }
    ),
    "business": frozenset(
        {
            "agency", "client", "clients", "proposal", "pricing", "price", "budget",
            "marketing", "sales", "startup", "founder", "business", "brand", "pitch",
            "contract", "invoice", "lead", "leads", "outreach", "strategy", "offer",
            "package", "revenue", "profit", "market", "competitor", "shopify",
            "عميل", "عملاء", "تسويق", "شغل", "بيزنس", "عرض", "سعر", "باقة",
        }
    ),
    "academic": frozenset(
        {
            "university", "college", "exam", "midterm", "final", "course", "lecture",
            "assignment", "homework", "gpa", "ielts", "study", "studying", "calculus",
            "physics", "math", "research", "paper", "thesis", "phd", "scholarship",
            "lab", "quiz", "grade", "professor", "presentation",
            "جامعة", "امتحان", "مذاكرة", "محاضرة", "كورس", "بحث", "درجات",
        }
    ),
    "professional": frozenset(
        {
            "email", "mail", "linkedin", "resume", "cv", "interview", "cover",
            "formal", "dear", "regards", "sincerely", "meeting", "schedule",
            "application", "recruiter", "internship", "opportunity",
            "ايميل", "رسمي", "مقابلة", "سيرة",
        }
    ),
    "casual": frozenset(
        {
            "bro", "lol", "haha", "wanna", "gonna", "vibe", "chill", "gym", "workout",
            "music", "movie", "outfit", "hoodie", "style", "sleep", "tired", "fun",
            "يلا", "يا", "بص", "يعني", "تمام", "ماشي", "عادي", "جامد", "ازيك", "ايه",
        }
    ),
    "general": frozenset(),
}

_CORRECTION_RE = re.compile(
    r"(?:^|\b)(?:"
    r"no[,\s]+(?:i\s+mean|not\s+that|don'?t|make\s+it|keep\s+it|change)|"
    r"i\s+meant|that'?s\s+(?:wrong|not\s+what|too\s+long|too\s+formal)|"
    r"shorter|be\s+concise|get\s+to\s+the\s+point|stop\s+repeating|doesn'?t\s+sound\s+like\s+me|"
    r"لا\s+اقصد|لا\s+مش\s+كده|مش\s+ده|اختصر|بلاش|عدّل|عدل"
    r")",
    re.IGNORECASE,
)

_COMMAND_START_RE = re.compile(
    r"^(?:fix|build|create|make|write|add|change|update|move|run|open|check|analyze|"
    r"explain|summarize|compare|generate|translate|rewrite|improve|debug|refactor|give\s+me|"
    r"اعمل|اكتب|افتح|غير|عدل|اشرح|لخص|قارن|صلح|وريني|شوف)\b",
    re.IGNORECASE,
)

_FOLLOWUP_START_RE = re.compile(
    r"^(?:also|and|now|ok(?:ay)?|then|wait|what\s+about|additionally|next|again|more|"
    r"وكمان|كمان|طب|طيب|بعدين|تاني|اوكي|تمام)\b",
    re.IGNORECASE,
)

_WORD_RE = re.compile(r"[\w\u0600-\u06ff']+", re.UNICODE)


def detect_language_mix(text: str) -> LanguageMix:
    """Classify text into English, Arabic, Arabic-English code-switching, or Arabizi."""
    ar_chars = len(_ARABIC_CHAR_RE.findall(text))
    lat_chars = len(_LATIN_CHAR_RE.findall(text))
    total = ar_chars + lat_chars
    if total == 0:
        return "en"
    ar_ratio = ar_chars / total
    if ar_ratio >= 0.72:
        return "ar"
    if ar_ratio >= 0.15:
        return "mixed"
    if len(_ARABIZI_TOKEN_RE.findall(text)) >= 2:
        return "arabizi"
    return "en"


def classify_context(text: str, title: str = "") -> ContextProfile:
    """Classify an interaction into its best-fitting communication context profile."""
    combined = f"{title} {text}".lower()
    tokens = set(_WORD_RE.findall(combined))
    best_ctx: ContextProfile = "general"
    best_score = 0
    for ctx, kws in _CONTEXT_KEYWORDS.items():
        if not kws:
            continue
        score = len(tokens & kws)
        if score > best_score:
            best_score = score
            best_ctx = ctx
    if best_score == 0:
        lang = detect_language_mix(text)
        if lang in {"ar", "arabizi"} or len(text.split()) <= 10:
            return "casual"
        return "general"
    return best_ctx


def classify_message_type(text: str) -> MessageType:
    """Distinguish commands, questions, corrections, iterative follow-ups, and chat."""
    stripped = text.strip()
    if _CORRECTION_RE.search(stripped):
        return "correction"
    if stripped.endswith("?") or stripped.endswith("؟") or re.match(
        r"^(?:what|why|how|when|where|who|which|can\s+you|could\s+you|do\s+you|is\s+it|ازاي|ايه|ليه|امتى|فين|هل)\b",
        stripped,
        re.IGNORECASE,
    ):
        return "question"
    if _FOLLOWUP_START_RE.match(stripped) and len(stripped.split()) <= 24:
        return "followup"
    if _COMMAND_START_RE.match(stripped):
        return "command"
    return "conversational"


def extract_style_features(text: str) -> dict[str, Any]:
    """Compute deterministic linguistic style features for a user message."""
    stripped = text.strip()
    words = _WORD_RE.findall(stripped)
    lat = _LATIN_CHAR_RE.findall(stripped)
    is_lowercase = bool(lat) and sum(1 for c in lat if c.islower()) / len(lat) >= 0.92
    ends_with_punct = bool(stripped) and stripped[-1] in ".!?؟"
    return {
        "word_count": len(words),
        "char_count": len(stripped),
        "is_lowercase": is_lowercase,
        "ends_with_punct": ends_with_punct,
        "language_mix": detect_language_mix(stripped),
        "message_type": classify_message_type(stripped),
    }
