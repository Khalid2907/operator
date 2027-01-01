"""Tests for the expanded voice fast-path instant commands (Freefall grammar)."""

import unittest

from app.voice.fast_path import try_instant_command


class _FakePerms:
    def effective_policies(self):
        return {"app_launch": "allow"}


class _FakePermsDeny:
    def effective_policies(self):
        return {"app_launch": "require_approval"}


class _FakeDesktop:
    def __init__(self):
        self.calls = []

    def scroll(self, dx=0, dy=-5, x=None, y=None):
        self.calls.append(("scroll", dx, dy))
        return {"ok": True, "dy": dy}

    def press_key(self, key, modifiers=None):
        self.calls.append(("press", key, modifiers or []))
        return {"ok": True, "key": key}

    def type_text(self, text, multiline_safe=False):
        self.calls.append(("type", text))
        return {"ok": True, "chars": len(text)}

    def focus_window(self, app_name, launch_if_closed=True):
        self.calls.append(("focus", app_name))
        return {"ok": True, "app": app_name}


class InstantCommandTests(unittest.TestCase):
    def run_phrase(self, phrase, desktop, perms=None):
        return try_instant_command(phrase, desktop=desktop, permissions=perms)

    def test_scroll_notches(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("scroll down 4", d)
        self.assertIsNotNone(r)
        self.assertEqual(r["action"], "instant_scroll")
        self.assertEqual(d.calls, [("scroll", 0, 160)])

    def test_scroll_up(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("scroll up", d)
        self.assertIsNotNone(r)
        self.assertEqual(d.calls, [("scroll", 0, -120)])

    def test_scroll_page(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("scroll down 2 pages", d)
        self.assertIsNotNone(r)
        self.assertEqual(r["action"], "instant_scroll_page")
        self.assertEqual(d.calls, [("scroll", 0, 1000)])

    def test_page_key(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("page up", d)
        self.assertIsNotNone(r)
        self.assertEqual(d.calls, [("scroll", 0, -500)])

    def test_switch_tab(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("next tab", d)
        self.assertIsNotNone(r)
        self.assertEqual(d.calls, [("press", "tab", ["command"])])

        d2 = _FakeDesktop()
        r2 = self.run_phrase("previous tab", d2)
        self.assertEqual(d2.calls, [("press", "tab", ["command", "shift"])])

    def test_zoom(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("zoom in", d)
        self.assertEqual(d.calls, [("press", "=", ["command"])])

        d2 = _FakeDesktop()
        r2 = self.run_phrase("zoom out", d2)
        self.assertEqual(d2.calls, [("press", "-", ["command"])])

    def test_type_quoted(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase('type "see you at 5"', d)
        self.assertIsNotNone(r)
        self.assertEqual(r["action"], "instant_type")
        self.assertEqual(d.calls, [("type", "see you at 5")])

    def test_open_app(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("open Calculator", d, perms=_FakePerms())
        self.assertIsNotNone(r)
        self.assertEqual(r["action"], "instant_focus_app")
        self.assertEqual(d.calls, [("focus", "Calculator")])

    def test_open_app_blocked_without_permission(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("open Calculator", d, perms=_FakePermsDeny())
        self.assertIsNone(r)

    def test_multi_step_guard_blocks(self) -> None:
        d = _FakeDesktop()
        # "open Calculator and click save" is multi-step -> not instant
        r = self.run_phrase("open Calculator and click save", d, perms=_FakePerms())
        self.assertIsNone(r)

    def test_unknown_phrase_falls_through(self) -> None:
        d = _FakeDesktop()
        r = self.run_phrase("organize my downloads folder", d)
        self.assertIsNone(r)


if __name__ == "__main__":
    unittest.main()
