import re

from app.security.redactor import SecretRedactor, get_default_redactor

# High-confidence patterns indicating credentials, financial secrets, or auth tokens
# that must NEVER enter training corpora or personal voice examples.
_SENSITIVE_CONTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),  # JWT
    re.compile(
        r"(?i)\b(?:my\s+)?(?:password|passwd|pin\s+code|cvv|cvc|otp|verification\s+code|secret\s+key|api\s*key)\s*(?:is|=|:)\s*\S{4,}"
    ),
    re.compile(r"\b(?:\d[ -]*?){13,19}\b"),  # potential card / national ID digit sequence
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\w)")
_EGYPT_PHONE_RE = re.compile(r"(?<!\d)(?:\+?20|0020)?0?1[0125]\d{8}(?!\d)")
_URL_TOKEN_RE = re.compile(r"([?&](?:token|key|api_key|apikey|auth|sig|signature|secret)=)[^&\s]+", re.IGNORECASE)


def contains_sensitive_payload(text: str) -> bool:
    """Return True if a message appears to contain credentials, private keys, tokens, or card numbers."""
    if not text:
        return False
    return any(pat.search(text) for pat in _SENSITIVE_CONTENT_PATTERNS)


def scrub_for_training(text: str, *, redactor: SecretRedactor | None = None) -> str:
    """Redact tokens, emails, phone numbers, and URL secrets before storing training examples."""
    if not text:
        return ""
    red = redactor or get_default_redactor()
    out = red.redact_text(text)
    out = _URL_TOKEN_RE.sub(r"\1[REDACTED]", out)
    out = _EMAIL_RE.sub("[EMAIL]", out)
    out = _EGYPT_PHONE_RE.sub("[PHONE]", out)
    out = _PHONE_RE.sub("[PHONE]", out)
    out = re.sub(r"\r\n?", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()
