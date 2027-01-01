# RIVO Memory Schema v2

## Domains

Use separate records in these domains: Identity & Background; Skills & Competencies; Education & Learning; Professional Profile; Projects; Business & Entrepreneurship; Communication Preferences; Personal Preferences; Goals & Decisions; Historical & Episodic Memory. Keep project records separate and preserve their named project identity. Classification describes claim kind; verification state describes evidence quality.

## Record contract

`MemoryRecord` contains:

| Field | Meaning |
|---|---|
| `memory_id` | Stable unique identifier |
| `memory_scope` | Personal, project, or interaction |
| `category` | Domain category |
| `classification` | FACT, PREFERENCE, GOAL, PROJECT, HISTORICAL, INFERENCE, UNKNOWN |
| `title`, `content` | Claim and its important context |
| `source`, `source_reference` | Source kind plus stable conversation/message/file reference |
| `evidence_quote` | Supporting user quote or source excerpt where appropriate |
| `verification_state` | USER_CONFIRMED, SOURCE_SUPPORTED, INFERRED, UNVERIFIED, CONFLICTED, OUTDATED |
| `confidence` | Numeric evidence confidence, not a substitute for verification |
| `created_at`, `last_confirmed_at` | Lifecycle timestamps |
| `status` | active, needs_confirmation, superseded, archived, excluded |
| `relations` | Typed links to other memory IDs |
| `metadata` | Extension data, including migration history |

SQLite stores the three v2 provenance fields as columns. Existing fields remain intact. JSON mirrors and vector exports include the full record. `memory_history` stores the pre-change JSON, reason, and timestamp.

## Write rules

- User statements and explicit corrections are highest priority. Record a stable source reference and, where useful, the quote.
- Direct historical conversation evidence is `SOURCE_SUPPORTED` only when the source identifies the speaker and message.
- Repetition can raise confidence but must not turn an assistant interpretation into a user-confirmed fact.
- Agent interpretations are `INFERRED`; missing evidence is `UNVERIFIED`. Both require `needs_confirmation` and are excluded from factual summaries.
- Conflicts remain separate and are marked `CONFLICTED`; preserve prior versions.
- `USER_CONFIRMED` requires explicit confirmation and a confirmation timestamp.
- `SOURCE_SUPPORTED` requires a stable source reference and a quote, and is applied through the audited store API rather than an LLM tool.

## Retrieval rules

Default prompt retrieval allows only active records in `USER_CONFIRMED` or `SOURCE_SUPPORTED`. Historical, inferred, unknown, conflicted, outdated, and unverified records are available through an audit path and never silently become profile facts. Restricted records stay opt-in. Retrieval context includes verification status and source reference.
