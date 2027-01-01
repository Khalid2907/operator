# RIVO Memory Error Analysis

## Scope and evidence

Audit covered the live SQLite store at `~/.rivo-private/rivo.db`, its JSON mirrors under `~/.rivo-private/personal_memory/`, the ChatGPT export directory, memory models/store/retriever, tool registration, prompt injection, and memory tests. The live store had 41 structured records, 0 history rows, and 3 RIVO conversations (16 messages). The imported records used the opaque source label `user_profile_import_2026-12-29`; it did not include source conversation/message identifiers or quotations.

## Root causes

1. **No provenance gate:** `MemoryRecord.source` was a free-form label. `FACT` plus `active` could be written with no source reference or evidence.
2. **Agent writes looked authoritative:** `save_structured_memory` labeled writes `agent_tool`, assigned 0.9 confidence, and used active status. The tool accepted `FACT` without a confirming user statement.
3. **Classification was not verification:** `FACT`, `PREFERENCE`, and `HISTORICAL` described claim type, but there was no independent verification state. The inference promotion guard covered only one classification transition.
4. **Retrieval injected uncertain claims:** retrieval ranked all non-archived records. Prompt formatting showed a confirmation badge but still provided the claim text to the model.
5. **Quick notes bypassed provenance:** unstructured key/value notes were automatically added to task context with no verification label.
6. **Weak history and source coverage:** the live database had no memory history rows. The large imported profile was not linked to original messages, so source auditing could not substantiate its details.

## Actual errors and correction decisions

| Observed issue | Evidence | Correction |
|---|---|---|
| Personal facts and preferences were active despite missing source messages | 41/41 records had no `source_reference` or evidence quote; imported `source` was the same opaque label | Marked all 41 `UNVERIFIED`, changed active status to `needs_confirmation`, capped confidence at 0.49, preserved text and previous version |
| Two relationship records were written through the agent tool | `source=agent_tool`, no confirmation timestamp or source reference | Kept as unverified review items; did not assert their relationships as facts |
| Appearance/style descriptions can originate in assistant-generated visual suggestions | Export includes assistant-authored hair/style descriptions and image-based recommendations; these are not user evidence | Do not promote appearance, personality, fashion, or lifestyle claims from assistant messages. Verify the speaker and source before storing |
| “Curly red hair,” “brown eyes,” “urban mindset,” and “favorite phrase” may be repeated as profile facts | No source pointer exists in the stored profile record set; assistant-generated text in the export is not proof of user statements | Exclude from factual summaries unless a direct user message is located and cited |
| A single profile mixed projects, budgets, personal traits, and current status | Category counts and record content show multiple domains combined in profile records | New output modes and domain-specific profile selection are implemented; project record detail remains in individual project memories |

This audit does not claim that all 41 statements are false. It establishes that the live store could not prove them. The migration preserves them for review without allowing them into factual prompt context.

## Issue classification

- **Confirmed implementation defects:** missing provenance enforcement, agent-tool overconfidence, no verification state, unverified retrieval, quick-note injection, weak auditing surface.
- **Observed data quality defect:** 41 records lack auditable source references; two records use `agent_tool` as their only source.
- **Not established:** whether every imported summary was hallucinated, whether each claim was originally misinterpreted, or whether every historical detail is outdated. The available record metadata cannot settle those questions.

## Remediation

Schema v2 adds verification state, source reference, and evidence quote. Legacy records are quarantined as unverified. Retrieval now admits only `USER_CONFIRMED` or `SOURCE_SUPPORTED` records. Agent writes default to unverified/needs confirmation. `audit_personal_memories` exposes records and change history; `get_factual_profile` emits purpose-specific verified records. See [RIVO_MEMORY_IMPLEMENTATION_REPORT.md](RIVO_MEMORY_IMPLEMENTATION_REPORT.md).
