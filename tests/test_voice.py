import threading
import time
import unittest
from typing import Any

from app.voice.commands import is_stop_command, parse_voice_approval
from app.voice.stt import parse_ndjson_event
from app.voice.tts import VoiceSpeaker, split_sentences, strip_markdown_for_speech


class FakeProcess:
    def __init__(self, delay: float = 0.02) -> None:
        self._done = threading.Event()
        self._delay = delay
        self.terminated = False

    def poll(self) -> int | None:
        return 0 if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        self._done.wait(timeout=self._delay if timeout is None else timeout)
        self._done.set()
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self._done.set()

    def kill(self) -> None:
        self.terminated = True
        self._done.set()


class TestVoiceSubsystem(unittest.TestCase):
    def test_strip_markdown_handles_tables_and_code_blocks(self) -> None:
        md = (
            "### Wi-Fi Results\n"
            "Found **2 networks**:\n\n"
            "| SSID | Channel |\n"
            "| --- | --- |\n"
            "| Home | 10 |\n"
            "| Guest | 36 |\n\n"
            "```bash\nping 8.8.8.8\n```\n"
        )
        spoken = strip_markdown_for_speech(md)
        self.assertNotIn("|", spoken)
        self.assertNotIn("**", spoken)
        self.assertIn("table with 2 rows", spoken)
        self.assertIn("code snippet on screen", spoken)

    def test_split_sentences_merges_tiny_fragments(self) -> None:
        chunks = split_sentences(
            "OK. I found three files in your workspace directory. Everything is verified and ready."
        )
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].startswith("OK. I found"))

    def test_voice_speaker_queues_and_supports_barge_in_stop(self) -> None:
        cmds: list[list[str]] = []
        procs: list[FakeProcess] = []

        def spawner(cmd: list[str]) -> Any:
            cmds.append(cmd)
            p = FakeProcess(delay=0.3)
            procs.append(p)
            return p

        speaker = VoiceSpeaker(enabled=True, voice="Samantha", rate_wpm=200, spawner=spawner)
        chunks = speaker.speak(
            "First spoken sentence for testing playback. Second sentence that should be dropped on barge-in."
        )
        self.assertEqual(len(chunks), 2)

        # Wait briefly for first sentence to start, then barge-in stop
        time.sleep(0.05)
        speaker.stop()
        time.sleep(0.05)
        speaker.close()

        self.assertEqual(len(cmds), 1)
        self.assertTrue(procs[0].terminated)
        self.assertEqual(cmds[0][:4], ["say", "-r", "200", "-v"])

    def test_parse_ndjson_event(self) -> None:
        ev = parse_ndjson_event('{"type":"partial","text":"scan wifi"}')
        assert ev is not None
        self.assertEqual(ev.type, "partial")
        self.assertEqual(ev.text, "scan wifi")

        lvl = parse_ndjson_event('{"type":"level","rms":0.45}')
        assert lvl is not None
        self.assertAlmostEqual(lvl.rms, 0.45)

        self.assertIsNone(parse_ndjson_event("not json"))

    def test_voice_approval_and_stop_commands(self) -> None:
        self.assertEqual(parse_voice_approval("Yes, go ahead"), "approve")
        self.assertEqual(parse_voice_approval("موافق"), "approve")
        self.assertEqual(parse_voice_approval("No, cancel that"), "deny")
        self.assertEqual(parse_voice_approval("لا"), "deny")
        self.assertEqual(parse_voice_approval("maybe later"), "unknown")

        self.assertTrue(is_stop_command("stop"))
        self.assertTrue(is_stop_command("Be quiet!"))
        self.assertFalse(is_stop_command("list workspace files"))


if __name__ == "__main__":
    unittest.main()
