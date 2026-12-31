import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.personal_voice.language import classify_context, extract_style_features
from app.personal_voice.sanitizer import contains_sensitive_payload, scrub_for_training
from app.personal_voice.store import PersonalVoiceStore


def _ts_to_iso(ts: Any) -> str:
    try:
        if ts is not None:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except (ValueError, TypeError, OSError):
        pass
    return datetime.now(timezone.utc).isoformat()


def _extract_message_text(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if not isinstance(content, dict):
        return ""
    ctype = str(content.get("content_type", ""))
    if ctype not in {"text", "multimodal_text", ""}:
        return ""
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""
    text_parts: list[str] = []
    for part in parts:
        if isinstance(part, str) and part.strip():
            text_parts.append(part.strip())
    return "\n".join(text_parts).strip()


def _linearize_active_branch(conv: dict[str, Any]) -> list[dict[str, Any]]:
    """Walk from `current_node` backward to root so abandoned regenerations are skipped."""
    mapping = conv.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        return []

    node_id = conv.get("current_node")
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()

    if isinstance(node_id, str) and node_id in mapping:
        cur: str | None = node_id
        while cur and cur not in seen and cur in mapping:
            seen.add(cur)
            node = mapping[cur]
            if isinstance(node, dict):
                msg = node.get("message")
                if isinstance(msg, dict):
                    chain.append(msg)
                parent = node.get("parent")
                cur = parent if isinstance(parent, str) else None
            else:
                break
        chain.reverse()
        return chain

    # Fallback: sort nodes by message create_time if current_node is missing
    msgs: list[tuple[float, dict[str, Any]]] = []
    for node in mapping.values():
        if not isinstance(node, dict):
            continue
        msg = node.get("message")
        if isinstance(msg, dict):
            ct = float(msg.get("create_time") or 0.0)
            msgs.append((ct, msg))
    msgs.sort(key=lambda item: item[0])
    return [m for _, m in msgs]


def _load_feedback_map(export_dir: Path) -> dict[str, int]:
    """Map message_id -> +1 (thumbsUp) / -1 (thumbsDown) from message_feedback.json."""
    fb_path = export_dir / "message_feedback.json"
    if not fb_path.exists():
        return {}
    out: dict[str, int] = {}
    try:
        items = json.loads(fb_path.read_text(encoding="utf-8"))
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                mid = str(entry.get("id") or "")
                rating = str(entry.get("rating") or "").lower()
                if mid and rating == "thumbsup":
                    out[mid] = 1
                elif mid and rating == "thumbsdown":
                    out[mid] = -1
    except Exception:
        pass
    return out


def import_chatgpt_export(
    export_dir: Path,
    store: PersonalVoiceStore,
    *,
    max_user_chars: int = 2400,
    max_assistant_chars: int = 3500,
) -> dict[str, Any]:
    """Import a local ChatGPT export directory into PersonalVoiceStore safely & idempotently.

    Privacy guarantees:
    - Honors `is_do_not_remember == True` (skips conversation completely).
    - Never reads `user.json` account email/phone/billing records.
    - Skips any turn flagged with credentials, API tokens, JWTs, private keys, or card digits.
    - Scrubs emails, phone numbers, and token query params before saving to SQLite.
    """
    conv_files = sorted(export_dir.glob("conversations-*.json"))
    if not conv_files and (export_dir / "conversations.json").exists():
        conv_files = [export_dir / "conversations.json"]
    if not conv_files:
        raise FileNotFoundError(f"No conversations-*.json files found in {export_dir}")

    feedback_map = _load_feedback_map(export_dir)
    stats = {
        "files_scanned": len(conv_files),
        "conversations_scanned": 0,
        "conversations_imported": 0,
        "conversations_skipped_do_not_remember": 0,
        "interactions_inserted": 0,
        "interactions_duplicate": 0,
        "interactions_skipped_sensitive": 0,
        "interactions_skipped_empty_or_paste": 0,
    }

    for cfile in conv_files:
        raw_list = json.loads(cfile.read_text(encoding="utf-8"))
        if not isinstance(raw_list, list):
            continue
        for conv in raw_list:
            if not isinstance(conv, dict):
                continue
            stats["conversations_scanned"] += 1
            if conv.get("is_do_not_remember"):
                stats["conversations_skipped_do_not_remember"] += 1
                continue

            conv_id = str(conv.get("conversation_id") or conv.get("id") or "")
            if not conv_id:
                continue
            raw_title = str(conv.get("title") or "").strip()
            title = scrub_for_training(raw_title) if not contains_sensitive_payload(raw_title) else ""
            created_at = _ts_to_iso(conv.get("create_time"))

            messages = _linearize_active_branch(conv)
            pairs_in_conv = 0
            conv_contexts: list[str] = []

            idx = 0
            while idx < len(messages):
                msg = messages[idx]
                role = (msg.get("author") or {}).get("role")
                if role != "user":
                    idx += 1
                    continue

                raw_user = _extract_message_text(msg)
                # Look ahead for immediate assistant text reply
                raw_asst = ""
                asst_fb = 0
                j = idx + 1
                while j < len(messages):
                    next_role = (messages[j].get("author") or {}).get("role")
                    if next_role == "user":
                        break
                    if next_role == "assistant":
                        cand = _extract_message_text(messages[j])
                        if cand:
                            raw_asst = cand
                            asst_fb = feedback_map.get(str(messages[j].get("id") or ""), 0)
                            break
                    j += 1
                idx = j

                if not raw_user or len(raw_user) < 2 or len(raw_user) > max_user_chars:
                    stats["interactions_skipped_empty_or_paste"] += 1
                    continue

                if contains_sensitive_payload(raw_user) or contains_sensitive_payload(raw_asst):
                    stats["interactions_skipped_sensitive"] += 1
                    continue

                clean_user = scrub_for_training(raw_user)
                clean_asst = scrub_for_training(raw_asst[:max_assistant_chars]) if raw_asst else ""
                if not clean_user:
                    stats["interactions_skipped_empty_or_paste"] += 1
                    continue

                feats = extract_style_features(clean_user)
                ctx = classify_context(clean_user, title=title)
                conv_contexts.append(ctx)

                inserted = store.add_interaction(
                    conv_id=conv_id,
                    title=title,
                    source="chatgpt_export",
                    user_text=clean_user,
                    assistant_text=clean_asst,
                    language_mix=feats["language_mix"],
                    context=ctx,
                    message_type=feats["message_type"],
                    word_count=feats["word_count"],
                    is_lowercase=feats["is_lowercase"],
                    is_correction=feats["message_type"] == "correction",
                    feedback_score=asst_fb,
                    created_at=_ts_to_iso(msg.get("create_time") or conv.get("create_time")),
                    commit=False,
                )
                if inserted:
                    stats["interactions_inserted"] += 1
                else:
                    stats["interactions_duplicate"] += 1
                pairs_in_conv += 1

            if pairs_in_conv > 0:
                dominant_ctx = max(set(conv_contexts), key=conv_contexts.count) if conv_contexts else "general"
                store.upsert_conversation(
                    conv_id=conv_id,
                    title=title,
                    source="chatgpt_export",
                    context=dominant_ctx,
                    created_at=created_at,
                    message_count=pairs_in_conv,
                    commit=False,
                )
                stats["conversations_imported"] += 1

    store.commit()
    return stats
