import json
import os
import plistlib
from pathlib import Path
from typing import Any, ClassVar

LAUNCH_AGENT_LABEL = "com.khalid.rivo"
DEFAULT_APP_EXECUTABLE = Path("/Applications/Rivo.app/Contents/MacOS/Rivo")


def launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def is_launch_at_login_enabled(plist_path: Path | None = None) -> bool:
    return (plist_path or launch_agent_path()).exists()


def set_launch_at_login(
    enabled: bool,
    *,
    app_executable: Path | None = None,
    plist_path: Path | None = None,
) -> dict[str, Any]:
    """Create or remove a standard macOS user LaunchAgent to start Rivo in background on login."""
    target = plist_path or launch_agent_path()
    if not enabled:
        if target.exists():
            target.unlink()
        return {"enabled": False, "path": str(target)}

    exe = app_executable or DEFAULT_APP_EXECUTABLE
    if not exe.exists():
        raise FileNotFoundError(
            f"Rivo.app executable not found at {exe}. Run ./scripts/install_macos_app.sh first."
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [str(exe), "--background"],
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }
    with target.open("wb") as fh:
        plistlib.dump(payload, fh)
    return {"enabled": True, "path": str(target), "executable": str(exe)}


class VoicePreferencesStore:
    """Persist Rivo voice, VAD, speaker verification & UI settings locally (`~/.rivo-private/voice_settings.json`)."""

    DEFAULTS: ClassVar[dict[str, Any]] = {
        "run_in_background": True,
        "always_on_voice": False,
        "background_wake_only": True,
        "wake_word_enabled": True,
        "require_wake_prefix": False,
        # New Voice Overhaul v2.2 settings (sensible, non-truncating defaults)
        "voice_interaction_mode": "wake_session",  # wake_session | always_on_addressed | push_to_talk
        "language_mode": "bilingual",              # bilingual | en-US | ar-EG
        "wake_sensitivity": "balanced",            # strict | balanced | sensitive
        "wake_word": "Rivo",
        "mic_uid": "",
        "vad_min_db": -42.0,
        "silence_endpoint_s": 2.0,
        "max_command_seconds": 180,
        "chunk_seconds": 25,
        "session_ttl_s": 20,
        "barge_in_enabled": True,
        "speaker_verification_enabled": False,
        "speaker_verification_threshold": 0.72,
        # Core TTS / STT / UI settings
        "tts_enabled": True,
        "speak_replies": False,   # speak assistant replies aloud (off by default, like Freefall)
        "hands_free": True,
        "locale": "en-US",
        "voice": "Samantha",
        "arabic_voice": "Majed",
        "rate_wpm": 195,
        "appearance": "dark",
        "reduced_motion": False,
        "notifications_enabled": True,
        "model_routing": "pinned",
        "max_steps": 14,
        "autonomy_mode": "balanced",
    }

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        prefs = dict(self.DEFAULTS)
        if not self.path.exists():
            return prefs
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in self.DEFAULTS:
                    if key in raw:
                        prefs[key] = raw[key]
        except Exception:
            pass
        return prefs

    def save(self, updates: dict[str, Any]) -> dict[str, Any]:
        current = self.load()
        for key in self.DEFAULTS:
            if key in updates:
                current[key] = updates[key]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(current, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return current
