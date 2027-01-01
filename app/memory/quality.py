"""Deterministic memory quality checks used by migration and evaluation tests."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from app.memory.models import MemoryRecord


def evaluate_memory_quality(records: list[MemoryRecord]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    normalized: dict[tuple[str, str], list[MemoryRecord]] = defaultdict(list)
    claims: dict[tuple[str, str], list[MemoryRecord]] = defaultdict(list)

    for record in records:
        if record.memory_id in seen_ids:
            issues.append({"type": "duplicate_id", "memory_id": record.memory_id})
        seen_ids.add(record.memory_id)
        normalized[(record.category, re.sub(r"\W+", " ", record.content.casefold()).strip())].append(record)

        if record.verification_state in {"USER_CONFIRMED", "SOURCE_SUPPORTED"} and not record.source_reference:
            issues.append({"type": "missing_provenance", "memory_id": record.memory_id})
        if record.verification_state == "USER_CONFIRMED" and not record.last_confirmed_at:
            issues.append({"type": "missing_confirmation_timestamp", "memory_id": record.memory_id})
        if record.verification_state in {"INFERRED", "UNVERIFIED", "CONFLICTED", "OUTDATED"} and record.status == "active":
            issues.append({"type": "uncertain_marked_active", "memory_id": record.memory_id})
        if record.classification == "FACT" and record.verification_state not in {"USER_CONFIRMED", "SOURCE_SUPPORTED"}:
            issues.append({"type": "unsupported_fact", "memory_id": record.memory_id})
        if record.status == "active" and record.expiration_or_review_date:
            issues.append({"type": "review_due_or_scheduled", "memory_id": record.memory_id})

        # Detect likely opposite polarity within the same category and shared topic tokens.
        words = set(re.findall(r"[a-z0-9_]+", (record.title + " " + record.content).casefold()))
        for token in words:
            if len(token) >= 4:
                claims[(record.category, token)].append(record)

    for group in normalized.values():
        if len(group) > 1:
            for record in group[1:]:
                issues.append({"type": "duplicate_content", "memory_id": record.memory_id, "duplicate_of": group[0].memory_id})

    emitted: set[tuple[str, str, str]] = set()
    for (category, token), group in claims.items():
        if len(group) < 2:
            continue
        for i, left in enumerate(group):
            for right in group[i + 1:]:
                if left.memory_id == right.memory_id:
                    continue
                left_text, right_text = left.content.casefold(), right.content.casefold()
                negations = ("not ", "never ", "no ", "isn't", "doesn't", "don't")
                if any(n in left_text for n in negations) != any(n in right_text for n in negations):
                    key = (category, min(left.memory_id, right.memory_id), max(left.memory_id, right.memory_id))
                    if key not in emitted:
                        emitted.add(key)
                        issues.append({"type": "possible_contradiction", "memory_ids": list(key[1:]), "shared_term": token})
    return issues
