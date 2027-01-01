# RIVO Memory Migration Plan

## Completed migration

1. **Backup:** before writing, copied the complete personal-memory directory and used SQLite’s online backup API for the live database. Backup: `~/.rivo-private/backups/pre-memory-v2-20270101T003322Z/`, with `backup_manifest.json`.
2. **Inventory:** 41 structured records, category JSON mirrors, vector index, interaction history database, corrections log, task/conversation tables, and legacy key/value table were identified. The ChatGPT export remains an original source corpus; it was not changed.
3. **Schema mapping:** old `source` remains; new source reference, evidence quote, and verification state were added. All other record data remains intact.
4. **Reversible migration:** each changed record’s prior JSON was inserted into `memory_history`; original title/content/classification/relations remain. All 41 records were marked `UNVERIFIED`, active entries changed to `needs_confirmation`, and confidence capped at 0.49. No record was deleted.
5. **Export:** JSON category mirrors and vector index were regenerated. The manifest now reports schema v2, record count, eligible count, and review count.
6. **Validation:** 41 records, 41 history entries, 41 unverified records, and 0 records eligible for factual retrieval were confirmed from a read-only database connection after migration.

## Recovery

To restore the pre-migration state, stop RIVO and restore both `rivo.db` and `personal_memory/` from the backup directory. Do not restore only one: JSON files and SQLite must remain consistent. The migration script is idempotent and rerunning it will not add duplicate history entries.

## Source reconciliation follow-up

The imported source labels do not identify original messages. Review the source export, identify user-authored messages, then add `source_reference`, `evidence_quote`, and a valid verification state through an audited correction. Do not bulk-confirm claims based only on assistant responses or generated profile text. Keep unsupported records in the review queue.
