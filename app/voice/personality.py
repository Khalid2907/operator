"""Configurable Voice Personality & Milestone-Only Narration Policy.

Separates voice presentation (tone, verbosity, pacing, language, progress
narration style) from the underlying reasoning engine. Persists settings in the
owner-only private vault (0600) and guarantees Rivo never narrates individual
low-level mouse clicks or keystrokes.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from app.voice.tts import split_sentences, strip_markdown_for_speech

VoiceTone = Literal["calm", "professional", "friendly", "concise", "direct"]
VoiceVerbosity = Literal["minimal", "balanced", "detailed"]
ProgressStyle = Literal["milestones", "summary_only", "silent"]
VoiceLangMode = Literal["bilingual", "en", "ar"]

# Low-level UI/computer actions that must NEVER be narrated one by one.
_SILENT_LOW_LEVEL_TOOLS: frozenset[str] = frozenset(
    {
        "click_on_screen",
        "click_element",
        "click_coordinates",
        "type_text",
        "press_key",
        "press_shortcut",
        "scroll",
        "capture_screen",
        "inspect_accessibility_tree",
        "ground_ui_target",
        "ocr_screenshot",
        "browser_scroll",
        "browser_click",
        "browser_fill",
        "browser_wait_for",
        "browser_semantic_snapshot",
        "execute_command_line",
        "get_active_window",
        "list_windows",
    }
)


@dataclass
class VoicePersonality:
    tone: VoiceTone = "calm"
    verbosity: VoiceVerbosity = "balanced"
    progress_style: ProgressStyle = "milestones"
    speaking_rate_wpm: int = 195
    language_mode: VoiceLangMode = "bilingual"
    english_voice: str = "Samantha"
    arabic_voice: str = "Majed"
    speak_replies: bool = False
    max_spoken_chars: int = 420

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VoicePersonality:
        tone = data.get("tone", "calm")
        if tone not in {"calm", "professional", "friendly", "concise", "direct"}:
            tone = "calm"
        verbosity = data.get("verbosity", "balanced")
        if verbosity not in {"minimal", "balanced", "detailed"}:
            verbosity = "balanced"
        progress_style = data.get("progress_style", "milestones")
        if progress_style not in {"milestones", "summary_only", "silent"}:
            progress_style = "milestones"
        lang = data.get("language_mode", "bilingual")
        if lang not in {"bilingual", "en", "ar"}:
            lang = "bilingual"
        rate = max(120, min(280, int(data.get("speaking_rate_wpm", 195) or 195)))
        max_chars = max(120, min(1200, int(data.get("max_spoken_chars", 420) or 420)))
        return cls(
            tone=tone,
            verbosity=verbosity,
            progress_style=progress_style,
            speaking_rate_wpm=rate,
            language_mode=lang,
            english_voice=str(data.get("english_voice") or "Samantha"),
            arabic_voice=str(data.get("arabic_voice") or "Majed"),
            speak_replies=bool(data.get("speak_replies", False)),
            max_spoken_chars=max_chars,
        )

    def format_spoken_response(self, text: str) -> str:
        """Shape an agent answer into natural, concise spoken text for TTS."""
        cleaned = strip_markdown_for_speech(text or "")
        if not cleaned:
            return ""
        sentences = split_sentences(cleaned)
        if self.verbosity == "minimal":
            chosen = sentences[0] if sentences else cleaned
            limit = min(180, self.max_spoken_chars)
        elif self.verbosity == "balanced":
            chosen = " ".join(sentences[:3]) if sentences else cleaned
            limit = self.max_spoken_chars
        else:
            chosen = cleaned
            limit = min(900, max(self.max_spoken_chars, 650))

        if len(chosen) > limit:
            chosen = chosen[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "."
        return chosen

    def format_milestone(self, event: dict[str, Any]) -> str | None:
        """Return a short spoken progress line ONLY for high-level milestones.

        Returns None for low-level tool/click events or when narration is silent.
        """
        etype = str(event.get("type") or "")

        # Approval requests are always worth surfacing unless completely silent
        if etype == "approval_required":
            if self.progress_style == "silent":
                return None
            preview = event.get("preview") or {}
            tool = str(event.get("tool") or "")
            if tool in {"gmail_send_draft", "gmail_send_email"} or preview.get("action") == "send email":
                to = str(preview.get("to") or "the recipient")
                subj = str(preview.get("subject") or "")
                subj_part = f" about {subj}" if subj else ""
                return f"Draft ready for {to}{subj_part}. Say send to approve, or tell me what to change."
            action_label = str(preview.get("action") or tool.replace("_", " ") or "this action")
            return f"Approval needed before {action_label}. Say approve to continue or cancel to stop."

        if self.progress_style == "silent":
            return None

        # Never narrate individual mouse clicks, keystrokes, or screen captures.
        if etype in {"tool_call", "tool_result"}:
            tool = str(event.get("tool") or "")
            if tool in _SILENT_LOW_LEVEL_TOOLS:
                return None
            return None

        if self.progress_style == "summary_only":
            if etype == "answer":
                return self.format_spoken_response(str(event.get("content") or ""))
            return None

        # Milestones mode:
        if etype == "plan_progress":
            total = int(event.get("total") or 0)
            completed = int(event.get("completed") or 0)
            if total >= 2 and completed == 0:
                return f"I have a {total}-step plan ready and I'm starting now."
            if total >= 3 and completed > 0 and completed < total and completed == total // 2:
                return f"Halfway through: {completed} of {total} steps completed."
            return None

        if etype == "recovery":
            attempt = int(event.get("attempt") or 1)
            if attempt == 1:
                return "Hit a snag, trying another approach."
            return None

        if etype == "answer":
            status = str(event.get("status") or "completed")
            base = self.format_spoken_response(str(event.get("content") or ""))
            if status in {"partial", "blocked"} and base and status not in base.lower():
                prefix = "Stopped because approval or access is needed. " if status == "blocked" else "Partially completed. "
                return prefix + base
            return base or None

        return None


class VoicePersonalityStore:
    """Atomic 0600 JSON persistence for VoicePersonality in the private vault."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path).expanduser().resolve()

    @classmethod
    def for_vault(cls, vault_root: Path | str) -> VoicePersonalityStore:
        return cls(Path(vault_root).expanduser().resolve() / "voice_personality.json")

    def load(self) -> VoicePersonality:
        if not self.path.exists():
            return VoicePersonality()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return VoicePersonality.from_dict(raw)
        except Exception:
            pass
        return VoicePersonality()

    def save(self, personality: VoicePersonality) -> VoicePersonality:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        payload = json.dumps(personality.to_dict(), indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".voice_pref_", suffix=".tmp", dir=str(self.path.parent))
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return personality
