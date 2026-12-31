import plistlib
import tempfile
import unittest
from pathlib import Path

from app.voice.background import (
    VoicePreferencesStore,
    is_launch_at_login_enabled,
    set_launch_at_login,
)
from app.voice.wake import extract_wake_command, is_trivial_noise


class TestBackgroundAndWakeWord(unittest.TestCase):
    def test_extract_wake_command_english_arabic_and_one_shot(self) -> None:
        # Bare wake calls
        m1 = extract_wake_command("Hey Rivo")
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertEqual(m1.matched_phrase, "hey rivo")
        self.assertEqual(m1.command, "")

        m_bare = extract_wake_command("Rivo")
        self.assertIsNotNone(m_bare)
        assert m_bare is not None
        self.assertEqual(m_bare.matched_phrase, "rivo")
        self.assertEqual(m_bare.command, "")

        # One-shot wake + command with STT fixup on trailing app name
        m2 = extract_wake_command("Hey Rivo, open this cord")
        self.assertIsNotNone(m2)
        assert m2 is not None
        self.assertEqual(m2.matched_phrase, "hey rivo")
        self.assertEqual(m2.command, "open Discord")

        # Common Apple STT mishearing with wake prefix ("hey river" -> wakes Rivo!)
        m_misheard = extract_wake_command("Hey river check now")
        self.assertIsNotNone(m_misheard)
        assert m_misheard is not None
        self.assertEqual(m_misheard.command, "check now")

        # Egyptian Arabic wake + command
        m_ar = extract_wake_command("يا ريفو افتح سفاري")
        self.assertIsNotNone(m_ar)
        assert m_ar is not None
        self.assertEqual(m_ar.matched_phrase, "يا ريفو")
        self.assertEqual(m_ar.command, "افتح سفاري")

    def test_extract_wake_command_anti_false_positives_and_prefix_mode(self) -> None:
        # Never falsely wakes on normal sentences mentioning "river" or mid-sentence text
        self.assertIsNone(extract_wake_command("The river is wide today"))
        self.assertIsNone(extract_wake_command("Open Safari and search weather"))
        self.assertIsNone(extract_wake_command("vivo phone review"))

        # Strict prefix mode ignores bare "Rivo" while accepting "Hey Rivo"
        self.assertIsNone(extract_wake_command("Rivo open notes", require_prefix=True))
        strict_ok = extract_wake_command("OK Rivo, open notes", require_prefix=True)
        self.assertIsNotNone(strict_ok)
        assert strict_ok is not None
        self.assertEqual(strict_ok.command, "open notes")

    def test_open_mic_trivial_noise_filter(self) -> None:
        for junk in ("", " ", "a", "uh", "um", "hmm", "آه"):
            self.assertTrue(is_trivial_noise(junk))
        for valid in ("ok", "no", "yes", "stop", "pause", "open Safari", "لا", "كمل"):
            self.assertFalse(is_trivial_noise(valid))

    def test_voice_preferences_store_persists_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = VoicePreferencesStore(Path(tmp) / "voice_settings.json")
            defaults = store.load()
            self.assertTrue(defaults["run_in_background"])
            self.assertTrue(defaults["wake_word_enabled"])

            store.save({"wake_word_enabled": False, "require_wake_prefix": True, "rate_wpm": 210})
            loaded = store.load()
            self.assertFalse(loaded["wake_word_enabled"])
            self.assertTrue(loaded["require_wake_prefix"])
            self.assertEqual(loaded["rate_wpm"], 210)
            self.assertTrue(loaded["run_in_background"])

    def test_launch_at_login_plist_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_exe = root / "Rivo"
            fake_exe.write_text("#!/bin/sh\n", encoding="utf-8")
            plist = root / "com.khalid.rivo.plist"

            self.assertFalse(is_launch_at_login_enabled(plist))
            res = set_launch_at_login(True, app_executable=fake_exe, plist_path=plist)
            self.assertTrue(res["enabled"])
            self.assertTrue(is_launch_at_login_enabled(plist))

            with plist.open("rb") as fh:
                data = plistlib.load(fh)
            self.assertEqual(data["Label"], "com.khalid.rivo")
            self.assertEqual(data["ProgramArguments"], [str(fake_exe), "--background"])
            self.assertTrue(data["RunAtLoad"])

            res_off = set_launch_at_login(False, plist_path=plist)
            self.assertFalse(res_off["enabled"])
            self.assertFalse(is_launch_at_login_enabled(plist))


if __name__ == "__main__":
    unittest.main()
