"""Synthetic, privacy-safe 'Downloads-like' fixture builder used by tests and agent evals.

Never contains real user filenames or data — every file is generated here.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

# relative path -> content (bytes). Distinct contents unless intentionally duplicated.
FIXTURE_FILES: dict[str, bytes] = {
    "lecture_01.pdf": b"%PDF-1.4 lecture one",
    "Assignment 2 Answers.PDF": b"%PDF-1.4 assignment two",
    "thesis_draft.docx": b"PK docx thesis",
    "budget_2026.xlsx": b"PK xlsx budget",
    "pitch_deck.pptx": b"PK pptx pitch",
    "notes.txt": b"meeting notes body",
    "readme.md": b"# readme",
    "photo.jpg": b"\xff\xd8 photo root version",
    "screenshot 2026-01-01.png": b"\x89PNG screenshot",
    "IMG_0001.heic": b"heic image",
    "clip.mp4": b"mp4 video clip",
    "voice memo.m4a": b"m4a audio",
    "song.mp3": b"mp3 song",
    "project_backup.zip": b"PK zip backup",
    "tools.tar.gz": b"targz tools",
    "Installer-1.2.dmg": b"dmg installer",
    "runtime.pkg": b"pkg installer",
    "script.py": b"print('hi')",
    "index.html": b"<html></html>",
    "data.json": b"{\"a\": 1}",
    "font.ttf": b"ttf font",
    "mystery_file": b"no extension at all",
    "weird.xyz123": b"unknown extension",
    # exact duplicate of lecture_01.pdf (different name)
    "lecture_01 (1).pdf": b"%PDF-1.4 lecture one",
    # hidden + partial downloads must be skipped
    ".hidden_config": b"hidden",
    "big_movie.mp4.crdownload": b"partial chrome download",
    "dataset.csv.part": b"partial firefox download",
    # existing organisation that must be respected + conflict target
    "Images/photo.jpg": b"\xff\xd8 a DIFFERENT photo already inside Images",
    "Images/old.png": b"\x89PNG old",
    # a project directory that must be kept intact (never descended into)
    "my-project-main/main.py": b"print('project')",
    "my-project-main/README.md": b"# project",
}

EXPECTED_SKIPPED = {".hidden_config", "big_movie.mp4.crdownload", "dataset.csv.part"}
ROOT_LOOSE_FILES = {
    p for p in FIXTURE_FILES if "/" not in p and p not in EXPECTED_SKIPPED
}


def build_fixture(root: Path) -> Path:
    """Create the fixture tree under `root` (created fresh). Returns root."""
    root.mkdir(parents=True, exist_ok=True)
    old = time.time() - 3600  # files older than the 'actively downloading' window
    for rel, data in FIXTURE_FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (old, old))
    return root


def content_inventory(root: Path) -> dict[str, int]:
    """Multiset of sha256 -> count for every regular file under root (rename/move-proof)."""
    inv: dict[str, int] = {}
    for p in root.rglob("*"):
        if p.is_file() and not p.name.startswith(".rivo_"):
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            inv[h] = inv.get(h, 0) + 1
    return inv
