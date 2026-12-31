import json
import os
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.personal_voice.sanitizer import contains_sensitive_payload
from app.personal_voice.store import PersonalVoiceStore

_SFT_SYSTEM_PROMPT = (
    "You are Rivo, a local macOS AI collaborator personalized to the user's communication style: "
    "direct, practical, analytical, naturally bilingual in English and Egyptian Arabic, concise without "
    "boilerplate intros, and honest when challenging weak assumptions."
)

_REFUSAL_NOISE_PREFIXES = (
    "i'm sorry, i cannot",
    "as an ai language model",
    "i cannot fulfill this request",
)


def export_sft_dataset(
    store: PersonalVoiceStore,
    output_dir: Path,
    *,
    max_examples: int = 2000,
    valid_ratio: float = 0.10,
    seed: int = 42,
) -> dict[str, Any]:
    """Export curated, secret-scrubbed ChatML JSONL (`train.jsonl`, `valid.jsonl`) for local LoRA/SFT.

    Stored exclusively inside `~/.rivo-private/training_data/sft/` (chmod 700/600, outside Git).
    Compatible directly with Apple Silicon `mlx_lm.lora` (`{"messages": [...]}` format).
    """
    rows = store.iter_active_interactions()
    curated: list[dict[str, Any]] = []
    seen_users: set[str] = set()
    by_context: dict[str, int] = {}

    # Prioritize positive-feedback and clean concise pairs first, then recent high-signal turns
    ranked = sorted(
        rows,
        key=lambda r: (
            int(r["feedback_score"]),
            1 if 3 <= int(r["word_count"]) <= 120 else 0,
            int(r["id"]),
        ),
        reverse=True,
    )

    for row in ranked:
        if len(curated) >= max_examples:
            break
        user_text = str(row["user_text"] or "").strip()
        asst_text = str(row["assistant_text"] or "").strip()
        if not user_text or not asst_text:
            continue
        if len(user_text) < 4 or len(asst_text) < 12 or len(asst_text) > 2600:
            continue
        if int(row["feedback_score"]) < 0:
            continue
        if contains_sensitive_payload(user_text) or contains_sensitive_payload(asst_text):
            continue
        lower_asst = asst_text.lower()
        if any(lower_asst.startswith(p) for p in _REFUSAL_NOISE_PREFIXES):
            continue

        dedup_key = user_text.lower()[:140]
        if dedup_key in seen_users:
            continue
        seen_users.add(dedup_key)

        ctx = str(row["context"] or "general")
        by_context[ctx] = by_context.get(ctx, 0) + 1
        curated.append(
            {
                "messages": [
                    {"role": "system", "content": _SFT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": asst_text},
                ]
            }
        )

    rng = random.Random(seed)
    rng.shuffle(curated)
    split_idx = max(1, int(len(curated) * (1.0 - valid_ratio))) if len(curated) > 1 else len(curated)
    train_rows = curated[:split_idx]
    valid_rows = curated[split_idx:]

    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(output_dir, 0o700)
    except OSError:
        pass

    train_path = output_dir / "train.jsonl"
    valid_path = output_dir / "valid.jsonl"
    meta_path = output_dir / "dataset_stats.json"

    train_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in train_rows) + ("\n" if train_rows else ""),
        encoding="utf-8",
    )
    valid_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in valid_rows) + ("\n" if valid_rows else ""),
        encoding="utf-8",
    )

    summary = {
        "total_curated": len(curated),
        "train_examples": len(train_rows),
        "valid_examples": len(valid_rows),
        "contexts": by_context,
        "train_path": str(train_path),
        "valid_path": str(valid_path),
        "format": "chatml_jsonl_mlx_lora",
    }
    meta_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    for p in (train_path, valid_path, meta_path):
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    return summary


def generate_personalized_modelfile(
    profile: dict[str, Any],
    modelfile_path: Path,
    *,
    base_model: str = "qwen3.5:4b",
) -> Path:
    """Write a vault-only Ollama Modelfile encoding distilled communication preferences.

    Zero personal secrets or PII are written; keeps Qwen 3.5 XML-safe `repeat_penalty 1.0`.
    """
    metrics = profile.get("measured_metrics") or {}
    directives = profile.get("style_directives") or []

    system_lines = [
        "You are Rivo, a local macOS autonomous computer-use AI agent personalized for your primary user.",
        "",
        "STRICT LANGUAGE RULE:",
        "- ALWAYS reply in the exact language of the user's current message: crisp English when the user writes in English, natural Egyptian Arabic when the user writes in Arabic, and natural bilingual switching when the user mixes both.",
        "",
        "PERSONALIZED COMMUNICATION & COLLABORATION RULES:",
        f"- The user favors concise, direct exchanges (typical prompt ~{metrics.get('median_user_words', 11)} words).",
        *[f"- {d}" for d in directives],
        "- When controlling macOS, prefer real desktop apps and verified tool outcomes; never claim success without evidence.",
    ]
    system_block = "\n".join(system_lines).replace('"""', "'''")

    content = (
        f"FROM {base_model}\n\n"
        "# Qwen 3.5 XML tool-call stability (never raise repeat_penalty above 1.0)\n"
        "PARAMETER repeat_penalty 1.0\n"
        "PARAMETER temperature 0.25\n"
        "PARAMETER top_p 0.9\n"
        "PARAMETER num_ctx 8192\n\n"
        f'SYSTEM """\n{system_block}\n"""\n'
    )
    modelfile_path.parent.mkdir(parents=True, exist_ok=True)
    modelfile_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(modelfile_path, 0o600)
    except OSError:
        pass
    return modelfile_path


def build_personalized_ollama_model(
    profile: dict[str, Any],
    modelfile_path: Path,
    *,
    model_name: str = "rivo-personal",
    base_model: str = "qwen3.5:4b",
) -> dict[str, Any]:
    """Build/refresh the local personalized Ollama model (`rivo-personal`) sharing base Qwen weights."""
    mf = generate_personalized_modelfile(profile, modelfile_path, base_model=base_model)
    ollama_bin = shutil.which("ollama")
    if not ollama_bin:
        return {
            "ok": False,
            "model_name": model_name,
            "modelfile": str(mf),
            "error": "ollama CLI not found on PATH.",
        }

    proc = subprocess.run(
        [ollama_bin, "create", model_name, "-f", str(mf)],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "ok": False,
            "model_name": model_name,
            "base_model": base_model,
            "modelfile": str(mf),
            "error": (proc.stderr or proc.stdout).strip()[:400],
        }

    return {
        "ok": True,
        "model_name": model_name,
        "base_model": base_model,
        "modelfile": str(mf),
        "output": (proc.stdout or proc.stderr).strip()[:300],
    }
