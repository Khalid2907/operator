"""Tests for the Freefall-style Live voice session."""

import unittest

from app.computer.handoff import HandoffController
from app.voice.live_mode import LiveVoiceSession, LiveState


class HandoffRecorder(HandoffController):
    def __init__(self):
        super().__init__()
        self.events = []

    def set_state_callback(self, cb):
        super().set_state_callback(lambda s, r: self.events.append((s, r)))


class LiveSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handoff = HandoffRecorder()
        self.ran = []
        self.session = LiveVoiceSession(
            handoff=self.handoff, run_goal=lambda g: self.ran.append(g) or "done"
        )

    def test_start_stop(self) -> None:
        self.session.start()
        self.assertEqual(self.session.state, "listening")
        self.assertTrue(self.session.active)
        self.session.stop()
        self.assertEqual(self.session.state, "stopped")
        self.assertFalse(self.session.active)

    def test_ignores_unaddressed_utterances(self) -> None:
        self.session.start()
        turn = self.session.feed_transcript("nice weather today", addressed=False)
        self.assertEqual(turn.kind, "ignored")
        self.assertEqual(self.ran, [])

    def test_executes_addressed_command(self) -> None:
        self.session.start()
        turn = self.session.feed_transcript("open Calculator", addressed=True)
        self.assertEqual(turn.kind, "command")
        self.assertTrue(turn.handled)
        self.assertIn("open Calculator", self.ran)

    def test_stop_cancels_session(self) -> None:
        self.session.start()
        turn = self.session.feed_transcript("stop", addressed=True)
        self.assertEqual(turn.kind, "stop")
        self.assertEqual(self.session.state, "stopped")
        self.assertFalse(self.session.active)

    def test_pause_hands_control_to_user(self) -> None:
        self.session.start()
        self.handoff.begin_agent_control("live goal")
        turn = self.session.feed_transcript("take over", addressed=True)
        self.assertEqual(turn.kind, "pause")
        self.assertEqual(self.session.state, "paused")
        self.assertTrue(self.handoff.is_paused())

    def test_resume_after_pause(self) -> None:
        self.session.start()
        self.handoff.begin_agent_control("live goal")
        self.session.feed_transcript("take over", addressed=True)
        self.session.resume("continue where you stopped")
        self.assertEqual(self.session.state, "acting")

    def test_correction_injects_redirect(self) -> None:
        self.session.start()
        self.handoff.begin_agent_control("live goal")
        turn = self.session.feed_transcript("stop, open Safari instead", addressed=True)
        self.assertEqual(turn.kind, "correction")
        redirects = self.handoff.pop_redirects()
        self.assertIn("open Safari instead", redirects)

    def test_double_stop_is_noop(self) -> None:
        self.session.start()
        self.session.stop()
        self.session.stop()  # should not raise
        self.assertEqual(self.session.state, "stopped")

    def test_turns_recorded(self) -> None:
        self.session.start()
        self.session.feed_transcript("hello", addressed=True)
        self.session.feed_transcript("noise", addressed=False)
        turns = self.session.turns()
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0].addressed, True)
        self.assertEqual(turns[1].addressed, False)


if __name__ == "__main__":
    unittest.main()
