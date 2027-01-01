"""Tests for the Freefall-style navigation mode controller."""

import unittest
from typing import get_args

from app.computer.navigation_mode import NavigationController, NavigationMode


class NavigationModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.changes = []
        self.nav = NavigationController(initial_mode="background")
        self.nav.subscribe(lambda c: self.changes.append(c))

    def test_default_mode_is_background(self) -> None:
        self.assertEqual(self.nav.mode, "background")
        self.assertTrue(self.nav.may_mutate())
        self.assertFalse(self.nav.is_guide())
        self.assertFalse(self.nav.is_dry_run())
        self.assertFalse(self.nav.may_move_cursor())

    def test_drive_allows_cursor_move(self) -> None:
        self.nav.set_mode("drive", "user opted into drive")
        self.assertTrue(self.nav.may_move_cursor())
        self.assertTrue(self.nav.may_mutate())
        self.assertEqual(len(self.changes), 1)
        self.assertEqual(self.changes[0].prev_mode, "background")
        self.assertEqual(self.changes[0].new_mode, "drive")

    def test_guide_refuses_acting(self) -> None:
        self.nav.set_mode("guide")
        self.assertTrue(self.nav.is_guide())
        self.assertFalse(self.nav.may_mutate())
        self.assertFalse(self.nav.may_move_cursor())
        allowed, reason = self.nav.acting_allowed()
        self.assertFalse(allowed)
        self.assertIn("never clicks or types", reason)

    def test_dry_run_plans_but_posts_nothing(self) -> None:
        self.nav.set_mode("dry-run")
        self.assertTrue(self.nav.is_dry_run())
        self.assertTrue(self.nav.may_mutate())  # dry-run is a mutating mode that plans
        allowed, reason = self.nav.acting_allowed()
        self.assertTrue(allowed)
        self.assertIn("Dry-run", reason)

    def test_set_same_mode_is_noop(self) -> None:
        self.nav.set_mode("background")
        self.assertEqual(len(self.changes), 0)  # same mode -> no change event

    def test_generation_bumps_on_change(self) -> None:
        gen_before = self.nav.generation
        self.nav.set_mode("drive")
        self.assertEqual(self.nav.generation, gen_before + 1)

    def test_history_tracks_changes(self) -> None:
        self.nav.set_mode("drive", "opt in")
        self.nav.set_mode("guide", "explain only")
        hist = self.nav.history()
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[0].new_mode, "drive")
        self.assertEqual(hist[1].new_mode, "guide")

    def test_mode_values(self) -> None:
        self.assertEqual(
            set(get_args(NavigationMode)), {"dry-run", "background", "drive", "guide"}
        )


if __name__ == "__main__":
    unittest.main()
