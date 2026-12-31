import json
import os
import re
import threading
from typing import Any
from urllib.parse import quote

_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?:_KEY|_TOKEN|_SECRET|_PASSWORD|_PASS|_CREDENTIAL|_AUTH|PRIVATE_KEY|COOKIE|APIKEY)$",
    re.IGNORECASE,
)

# Linear-time regex patterns for common secret formats (no catastrophic backtracking).
_PATTERN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PEM_PRIVATE_KEY",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[\s\S]{0,8000}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----"
        ),
    ),
    (
        "BEARER_TOKEN",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}=*", re.IGNORECASE),
    ),
    (
        "API_TOKEN_PREFIX",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{14,}|AKIA[0-9A-Z]{16})\b"
        ),
    ),
    (
        "KEY_VALUE_SECRET",
        re.compile(
            r"""(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|secret[_-]?key)\b(\s*[:=]\s*["']?)([^\s"',;}{]{8,})(["']?)"""
        ),
    ),
)


class SecretRedactor:
    """Value-based + pattern-based runtime secret redactor for logs, UI, and SQLite.

    Tracks known secret values loaded from environment or registered at runtime (including
    URL-encoded and JSON-escaped variants) so secrets never leak into TaskStore or UI logs.
    """

    def __init__(self, *, load_env: bool = False) -> None:
        self._lock = threading.Lock()
        self._literal_values: set[str] = set()
        self._sorted_values: list[str] = []
        if load_env:
            self.register_from_env()

    def register_secret(self, value: str) -> None:
        """Register a secret value and its URL/JSON-encoded forms for deterministic redaction."""
        raw = (value or "").strip()
        if len(raw) < 8:
            return
        variants = {raw}
        url_enc = quote(raw, safe="")
        if url_enc != raw and len(url_enc) >= 8:
            variants.add(url_enc)
        json_enc = json.dumps(raw)[1:-1]
        if json_enc != raw and len(json_enc) >= 8:
            variants.add(json_enc)

        with self._lock:
            changed = False
            for v in variants:
                if v not in self._literal_values:
                    self._literal_values.add(v)
                    changed = True
            if changed:
                # Longest first prevents partial prefix replacement leaks
                self._sorted_values = sorted(self._literal_values, key=len, reverse=True)

    def register_from_env(self) -> int:
        """Automatically register values of sensitive-looking environment variables."""
        count = 0
        for k, v in os.environ.items():
            if _SENSITIVE_ENV_KEY_RE.search(k) and len(v.strip()) >= 8:
                self.register_secret(v)
                count += 1
        return count

    def redact_text(self, text: str) -> str:
        """Mask registered secret values and common token/key formats inside text."""
        if not text:
            return text
        out = text
        with self._lock:
            literals = list(self._sorted_values)
        for secret_val in literals:
            if secret_val in out:
                out = out.replace(secret_val, "[REDACTED]")

        for label, pattern in _PATTERN_RULES:
            if label == "KEY_VALUE_SECRET":
                out = pattern.sub(r"\1\2[REDACTED]\4", out)
            elif label == "BEARER_TOKEN":
                out = pattern.sub("Bearer [REDACTED]", out)
            else:
                out = pattern.sub(f"[REDACTED:{label}]", out)
        return out

    def redact_value(self, obj: Any, *, _depth: int = 0) -> Any:
        """Recursively redact secrets inside nested JSON-like Python structures."""
        if _depth > 10:
            return obj
        if isinstance(obj, str):
            return self.redact_text(obj)
        if isinstance(obj, list):
            return [self.redact_value(item, _depth=_depth + 1) for item in obj]
        if isinstance(obj, tuple):
            return [self.redact_value(item, _depth=_depth + 1) for item in obj]
        if isinstance(obj, dict):
            return {
                k: self.redact_value(v, _depth=_depth + 1)
                for k, v in obj.items()
            }
        return obj


_DEFAULT_REDACTOR: SecretRedactor | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_redactor() -> SecretRedactor:
    global _DEFAULT_REDACTOR
    with _DEFAULT_LOCK:
        if _DEFAULT_REDACTOR is None:
            _DEFAULT_REDACTOR = SecretRedactor(load_env=True)
        return _DEFAULT_REDACTOR
