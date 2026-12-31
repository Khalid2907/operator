#!/usr/bin/env python3
"""Local-only Personal Voice ingestion, SFT dataset export, and `rivo-personal` model builder.

Reads exclusively from the isolated private vault (`~/.rivo-private/`), NEVER writes personal
data inside the Git repository, and enforces chmod 700/600 permissions on all generated files.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.personal_voice.analyzer import build_personal_voice_profile
from app.personal_voice.importer import import_chatgpt_export
from app.personal_voice.store import PersonalVoiceStore
from app.personal_voice.trainer import (
    build_personalized_ollama_model,
    export_sft_dataset,
)
from app.security.vault import PrivateVault


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ingest private ChatGPT export into ~/.rivo-private, export SFT JSONL, and build rivo-personal."
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="Path to ChatGPT export folder (defaults to ~/.rivo-private/training_data/chatgpt_export).",
    )
    parser.add_argument(
        "--base-model",
        default="qwen3.5:4b",
        help="Base Ollama model for rivo-personal (default: qwen3.5:4b).",
    )
    parser.add_argument(
        "--model-name",
        default="rivo-personal",
        help="Target personalized Ollama model name (default: rivo-personal).",
    )
    parser.add_argument(
        "--max-sft",
        type=int,
        default=2000,
        help="Maximum curated ChatML SFT examples to export (default: 2000).",
    )
    parser.add_argument(
        "--skip-ollama",
        action="store_true",
        help="Skip running `ollama create` (only import, analyze, and export SFT JSONL).",
    )
    args = parser.parse_args()

    vault = PrivateVault()
    vault.ensure_initialized()
    export_dir = args.export_dir.expanduser().resolve() if args.export_dir else vault.chatgpt_export_dir

    store = PersonalVoiceStore(vault.personal_voice_db_path)
    try:
        import_stats: dict[str, object] = {}
        if export_dir.exists():
            import_stats = import_chatgpt_export(export_dir, store)
        else:
            import_stats = {"skipped": f"Export directory not found: {export_dir}"}

        profile = build_personal_voice_profile(store, vault.personal_voice_profile_path)
        sft_stats = export_sft_dataset(store, vault.sft_dir, max_examples=args.max_sft)

        ollama_res: dict[str, object] = {"skipped": True}
        if not args.skip_ollama:
            ollama_res = build_personalized_ollama_model(
                profile,
                vault.modelfile_path,
                model_name=args.model_name,
                base_model=args.base_model,
            )

        vault.harden_permissions()
        report = {
            "vault_root": str(vault.root),
            "import": import_stats,
            "corpus_summary": profile.get("corpus_summary"),
            "measured_metrics": profile.get("measured_metrics"),
            "sft_export": sft_stats,
            "ollama_model": ollama_res,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
