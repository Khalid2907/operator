# RIVO Memory Quality Tests

## Automated checks

`app.memory.quality.evaluate_memory_quality` checks for unsupported FACT records, missing provenance on verified claims, missing confirmation timestamps, uncertain records incorrectly marked active, duplicate content, likely polarity conflicts, and scheduled review dates left active.

The fixture `tests/fixtures/memory_quality_cases.json` contains deliberately incorrect and conflicting hair claims plus a source-supported project claim. Tests assert that the incorrect claims are flagged and that unverified records do not enter prompt retrieval.

## Runtime coverage

- Legacy migration marks records unverified, preserves previous versions, and is idempotent.
- Confirming a record records USER_CONFIRMED and a timestamp.
- Unverified records are excluded from retrieval and task prompt injection.
- Quick notes without provenance are excluded from automatic prompt injection.
- Audit tool output includes each record and its history.
- Purpose-specific profile output uses verified active records only.
- Existing memory/RAG and full repository tests remain green.

## Executed validation

`./.venv/bin/python -m unittest discover -s tests -p 'test_*.py'` — **87 tests passed**.

## Known test limits

Contradiction detection is a heuristic, not an entailment system. Human/source review remains required before resolving conflicts or confirming imported claims. The fixture checks a deliberately obvious negation pair; broader contradiction coverage should be expanded alongside sourced examples.
