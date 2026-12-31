import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.personal_voice.analyzer import build_personal_voice_profile
from app.personal_voice.language import classify_context, extract_style_features
from app.personal_voice.sanitizer import contains_sensitive_payload, scrub_for_training
from app.personal_voice.store import PersonalVoiceStore
from app.tools.registry import ToolRegistry, ToolSpec


class SearchPastConversationsArgs(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Keywords or topic to search across the user's private local conversation archive.",
    )
    context: str = Field(
        default="",
        max_length=40,
        description="Optional context filter: programming, technical, design, business, academic, professional, casual.",
    )
    limit: int = Field(default=5, ge=1, le=12)


class EmptyVoiceProfileArgs(BaseModel):
    pass


class PersonalVoiceEngine:
    """Retrieval-based Personal Voice & Communication Adaptation Engine.

    Keeps prompt overhead tightly bounded (<= 550 chars) for local 4B/9B models:
    - Infers active context (programming, business, design, casual, academic, professional)
      and language mix (English, Arabic, bilingual code-switching) in < 1 ms.
    - Injects concise, context-matched style guidance + authentic short phrasing cues
      retrieved from `~/.rivo-private/personal_voice.db`.
    - Learns continuously from live Rivo interactions (toggleable, secret-scrubbed).
    """

    def __init__(
        self,
        db_path: Path | str,
        profile_path: Path | None = None,
        *,
        learning_enabled: bool = True,
    ) -> None:
        self.store = PersonalVoiceStore(db_path)
        self.profile_path = profile_path
        self.learning_enabled = learning_enabled
        self.profile: dict[str, Any] = self._load_or_build_profile()

    def _load_or_build_profile(self) -> dict[str, Any]:
        if self.profile_path is not None and self.profile_path.exists():
            try:
                loaded = json.loads(self.profile_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded.get("schema_version") == 1:
                    return loaded
            except Exception:
                pass
        return build_personal_voice_profile(self.store, self.profile_path)

    def refresh_profile(self) -> dict[str, Any]:
        """Recompute measured style statistics from active examples in SQLite."""
        self.profile = build_personal_voice_profile(self.store, self.profile_path)
        return self.profile

    def format_style_context(self, user_goal: str, *, max_chars: int = 550) -> str:
        """Build a compact, context-aware communication adaptation block for messages[0]."""
        total = int((self.profile.get("corpus_summary") or {}).get("active_interactions") or 0)
        if total == 0:
            return ""

        feats = extract_style_features(user_goal)
        ctx = classify_context(user_goal)
        lang = feats["language_mix"]
        ctx_cfg = (self.profile.get("context_profiles") or {}).get(ctx) or {}
        guidance = str(ctx_cfg.get("guidance") or "Be direct, practical, and concise.")

        lang_hint = {
            "ar": "Reply naturally in Egyptian Arabic (keep technical terms in English when clearer).",
            "mixed": "Match the user's natural Egyptian Arabic + English code-switching.",
            "arabizi": "User used Arabizi — reply naturally in concise English or Egyptian Arabic.",
            "en": "Reply in crisp, direct English.",
        }.get(lang, "Match the user's language.")

        lines = [
            f"PERSONAL VOICE ADAPTATION (context={ctx}, lang={lang}):",
            f"- {lang_hint}",
            f"- {guidance}",
        ]

        # Retrieve up to 2 short authentic user phrasing cues for style calibration (skip in formal professional mode)
        if ctx != "professional":
            hits = self.store.search_interactions(
                user_goal,
                context=ctx,
                limit=2,
                prefer_concise_user=True,
            )
            cues: list[str] = []
            for h in hits:
                sample = " ".join(str(h.get("user_text", "")).split())
                if 8 <= len(sample) <= 110:
                    cues.append(f'"{sample}"')
            if cues:
                lines.append(f"- User style examples in this context: {' | '.join(cues[:2])}")

        block = "\n".join(lines)
        return block[:max_chars]

    def record_live_interaction(
        self,
        user_text: str,
        assistant_text: str,
        *,
        conv_id: str = "rivo_live_session",
    ) -> bool:
        """Continuously learn from live Rivo interactions (respects toggle & scrubs secrets)."""
        if not self.learning_enabled:
            return False
        raw_u = (user_text or "").strip()
        raw_a = (assistant_text or "").strip()
        if len(raw_u) < 3 or len(raw_u) > 2000:
            return False
        if contains_sensitive_payload(raw_u) or contains_sensitive_payload(raw_a):
            return False

        clean_u = scrub_for_training(raw_u)
        clean_a = scrub_for_training(raw_a[:2500])
        if not clean_u:
            return False

        feats = extract_style_features(clean_u)
        ctx = classify_context(clean_u)
        session_id = f"{conv_id}_{datetime.now(timezone.utc).strftime('%Y%m%d')}"
        return self.store.add_interaction(
            conv_id=session_id,
            title=f"Rivo Live ({ctx})",
            source="rivo_live",
            user_text=clean_u,
            assistant_text=clean_a,
            language_mix=feats["language_mix"],
            context=ctx,
            message_type=feats["message_type"],
            word_count=feats["word_count"],
            is_lowercase=feats["is_lowercase"],
            is_correction=feats["message_type"] == "correction",
        )

    def search_past_conversations(
        self,
        query: str,
        *,
        context: str = "",
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        hits = self.store.search_interactions(
            query,
            context=context.strip().lower() or None,
            limit=limit,
        )
        return [
            {
                "id": h["id"],
                "title": h["title"],
                "context": h["context"],
                "language": h["language_mix"],
                "created_at": str(h["created_at"])[:10],
                "user_message": str(h["user_text"])[:320],
                "assistant_summary": str(h["assistant_text"])[:320],
                "score": h["score"],
            }
            for h in hits
        ]

    def close(self) -> None:
        self.store.close()


def register_personal_voice_tools(registry: ToolRegistry, engine: PersonalVoiceEngine) -> None:
    """Register read-only tools for searching private past conversations and inspecting voice profile."""

    def search_past_conversations(query: str, context: str = "", limit: int = 5) -> list[dict[str, Any]]:
        return engine.search_past_conversations(query, context=context, limit=limit)

    def get_personal_voice_profile() -> dict[str, Any]:
        return {
            "learning_enabled": engine.learning_enabled,
            "corpus_summary": engine.profile.get("corpus_summary", {}),
            "measured_metrics": engine.profile.get("measured_metrics", {}),
            "contexts": {
                k: {
                    "sample_count": v.get("sample_count", 0),
                    "share_pct": v.get("share_pct", 0.0),
                    "dominant_language": v.get("dominant_language", "en"),
                }
                for k, v in (engine.profile.get("context_profiles") or {}).items()
            },
        }

    registry.register(
        ToolSpec(
            name="search_past_conversations",
            description="Search the user's private local conversation archive (imported history + live Rivo chats) for past discussions, ideas, or phrasing.",
            args_model=SearchPastConversationsArgs,
            handler=search_past_conversations,
            risk_level="safe",
            permission_category="screen_observation",
        )
    )
    registry.register(
        ToolSpec(
            name="get_personal_voice_profile",
            description="Return measured statistics from the user's local Personal Voice Engine (language mix, contexts, corpus size).",
            args_model=EmptyVoiceProfileArgs,
            handler=get_personal_voice_profile,
            risk_level="safe",
            permission_category="screen_observation",
        )
    )
