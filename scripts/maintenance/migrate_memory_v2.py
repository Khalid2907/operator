"""Reversible migration of RIVO personal memory to schema v2.

Run only after copying the live database and personal_memory directory:
    python scripts/maintenance/migrate_memory_v2.py --apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.memory.store import PersonalMemoryStore
from app.security.vault import PrivateVault


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the reversible v2 migration")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--memory-dir", type=Path)
    args = parser.parse_args()
    vault = PrivateVault()
    db = args.db or vault.db_path
    mem_dir = args.memory_dir or vault.personal_memory_dir
    store = PersonalMemoryStore(db, memory_dir=mem_dir)
    try:
        rows = store.list_records(include_restricted=True, include_excluded=True, limit=10000)
        preview = {
            "records": len(rows),
            "source_reference_missing": sum(not r.source_reference for r in rows),
            "would_be_unverified": sum(not r.source_reference for r in rows),
            "history_rows_before": sum(len(store.get_history(r.memory_id)) for r in rows),
            "apply": args.apply,
        }
        print(json.dumps(preview, indent=2))
        if args.apply:
            result = store.migrate_legacy_records_v2()
            print(json.dumps({"migration_result": result}, indent=2))
        else:
            print("Preview only. Pass --apply to write the migration.")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
