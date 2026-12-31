#!/usr/bin/env python3
"""Automated Git privacy & secret leak guard for Rivo (pre-commit & pre-push).

Blocks any commit or push containing:
1. Forbidden private/training/database/audio paths or extensions.
2. Hardcoded API keys, tokens, passwords, or private key blocks.
3. Personal identifiers listed in the LOCAL-ONLY blocklist at
   `~/.rivo-private/privacy_blocklist.txt` (never committed to Git).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

BLOCKED_PATH_PREFIXES = (
    "data/",
    "private/",
    "personal_memory/",
    "personal_data/",
    "training_data/",
    "chatgpt_export/",
    ".rivo-private/",
)

BLOCKED_DIR_SUFFIXES = ("-data",)

BLOCKED_EXTENSIONS = {
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".jsonl",
    ".dat",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".keychain",
    ".wav",
    ".m4a",
    ".mp3",
    ".flac",
    ".ogg",
}

BLOCKED_FILENAMES = {
    ".env",
    ".env.local",
    ".env.production",
    "privacy_blocklist.txt",
    "memory_manifest.json",
    "interaction_history.db",
    "export_manifest.json",
    "conversation_summaries.json",
    "message_feedback.json",
    "user_settings.json",
    "personal_voice_profile.json",
}

BLOCKED_FILENAME_PREFIXES = (
    "conversations-",
    "modelfile.",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI/Stripe-style secret key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----")),
    (
        "Hardcoded credential assignment",
        re.compile(r"(?i)\b(password|passwd|api[_-]?key|access[_-]?token|secret[_-]?key)\s*[:=]\s*['\"]?[A-Za-z0-9_\-\.]{12,}"),
    ),
)

# Files allowed to contain synthetic secret pattern strings solely for testing blockers
SELF_EXEMPT_FOR_SECRET_EXAMPLES = {
    "scripts/privacy_guard.py",
    "app/memory/store.py",
    "tests/test_personal_memory.py",
    "tests/test_computer_use.py",
    "tests/test_privacy_vault.py",
}


def load_local_blocklist(blocklist_path: Path | None = None) -> list[str]:
    vault_dir = Path(os.getenv("RIVO_PRIVATE_DIR", str(Path.home() / ".rivo-private"))).expanduser()
    path = blocklist_path or (vault_dir / "privacy_blocklist.txt")
    if not path.exists():
        return []
    terms: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if len(line) >= 3:
            terms.append(line.lower())
    return terms


def check_path_violation(rel_path: str) -> str | None:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    lower = norm.lower()
    p = Path(norm)
    for prefix in BLOCKED_PATH_PREFIXES:
        if lower.startswith(prefix) or f"/{prefix}" in lower:
            return f"Blocked private/training directory path: '{norm}'"
    for part in p.parts[:-1]:
        if any(part.lower().endswith(sfx) for sfx in BLOCKED_DIR_SUFFIXES):
            return f"Blocked private export directory path: '{norm}'"
    fname = p.name.lower()
    if (
        fname in BLOCKED_FILENAMES
        or any(fname.startswith(pfx) for pfx in BLOCKED_FILENAME_PREFIXES)
        or (fname.startswith(".env") and fname != ".env.example")
    ):
        return f"Blocked private filename: '{norm}'"
    if p.suffix.lower() in BLOCKED_EXTENSIONS:
        return f"Blocked sensitive/database/audio extension ({p.suffix}): '{norm}'"
    return None


def scan_text(rel_path: str, text: str, blocklist_terms: list[str]) -> list[str]:
    violations: list[str] = []
    if rel_path not in SELF_EXEMPT_FOR_SECRET_EXAMPLES:
        for label, pat in SECRET_PATTERNS:
            if pat.search(text):
                violations.append(f"{rel_path}: detected potential {label}")
    lower_text = text.lower()
    for term in blocklist_terms:
        if term in lower_text:
            violations.append(
                f"{rel_path}: matched local private blocklist entry (redacted; length={len(term)})"
            )
    return violations


def _staged_files() -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _staged_content(rel_path: str) -> str | None:
    proc = subprocess.run(
        ["git", "show", f":{rel_path}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    if b"\x00" in proc.stdout[:4096]:
        return None  # binary file
    return proc.stdout.decode("utf-8", errors="ignore")


def _tracked_files() -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def run_guard(*, mode: str = "staged", blocklist_path: Path | None = None) -> list[str]:
    blocklist = load_local_blocklist(blocklist_path)
    files = _tracked_files() if mode == "all" else _staged_files()
    violations: list[str] = []
    for rel in files:
        path_err = check_path_violation(rel)
        if path_err:
            violations.append(path_err)
            continue
        if mode == "all":
            fp = Path(rel)
            if not fp.exists() or not fp.is_file():
                continue
            raw = fp.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            text = raw.decode("utf-8", errors="ignore")
        else:
            text = _staged_content(rel)
            if text is None:
                continue
        violations.extend(scan_text(rel, text, blocklist))
    return violations


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    mode = "all" if "--all" in args else "staged"
    violations = run_guard(mode=mode)
    if violations:
        print("\n[RIVO PRIVACY GUARD] BLOCKED! Refusing to commit/push sensitive or personal data:")
        for v in violations:
            print(f"  - {v}")
        print(
            "\nMove personal/training files into your isolated vault (~/.rivo-private/) "
            "outside the Git repository and unstage them before retrying.\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
