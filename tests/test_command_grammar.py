"""Tests for the Freefall-style command grammar executor."""

import unittest

from app.computer.command_grammar import (
    Command,
    CommandExecutor,
    LineParser,
    NORM1000,
    Rejected,
    execute_command_lines,
    grid_to_frame,
    parse_all,
)
from app.computer.controllers import DesktopController
from app.computer.navigation_mode import NavigationController


class _FakeNative:
    def __init__(self) -> None:
        self.calls = []

    def call(self, command, params=None, *, timeout=15.0):
        p = params or {}
        self.calls.append((command, p))
        if command == "status":
            return {"ok": True, "accessibility": True, "screen_recording": True}
        if command == "click":
            return {"ok": True}
        if command == "type":
            return {"ok": True, "chars": len(str(p.get("text", "")))}
        if command == "key":
            return {"ok": True, "key": p.get("key")}
        if command == "scroll":
            return {"ok": True}
        if command == "activate":
            return {"ok": True, "frontmost": {"name": p.get("app", "App")}}
        return {"ok": True}


class _FakeDesktop(DesktopController):
    def __init__(self):
        super().__init__(native=_FakeNative())
        self.calls = []

    def click_coordinates(self, x, y, *, button="left", clicks=1):
        self.calls.append(("click", x, y, button, clicks))
        return {"method": "coordinates", "x": x, "y": y, "ok": True}

    def type_text(self, text, *, multiline_safe=False):
        self.calls.append(("type", text))
        return {"chars_typed": len(text), "method": "cgevent_unicode", "ok": True}

    def press_key(self, key, modifiers=None):
        self.calls.append(("press", key, modifiers or []))
        return {"key": key, "modifiers": modifiers or [], "ok": True}

    def scroll(self, *, dx=0, dy=-5, x=None, y=None):
        self.calls.append(("scroll", dx, dy, x, y))
        return {"dx": dx, "dy": dy, "ok": True}

    def focus_window(self, app_name, *, launch_if_closed=True):
        self.calls.append(("focus", app_name))
        return {"app": app_name, "activated": True, "verified": True}


class ParsingTests(unittest.TestCase):
    def test_click_type_press(self) -> None:
        cmds = parse_all(
            "click 100 200\ntype \"hello\"\npress cmd+t\n", width=1440, height=900
        )
        verbs = [c.verb for c in cmds if isinstance(c, Command)]
        self.assertEqual(verbs, ["click", "type", "press"])
        self.assertEqual(cmds[0].args, {"x": 100, "y": 200, "button": "left", "count": 1})
        self.assertEqual(cmds[1].args["text"], "hello")
        self.assertEqual(cmds[2].args["keys"], ("command", "t"))

    def test_scroll_drag_open_wait(self) -> None:
        cmds = parse_all(
            "scroll 500 400 0 -100\ndrag 10 10 200 200\nopen \"Safari\"\nwait 500\n",
            width=1440,
            height=900,
        )
        verbs = [c.verb for c in cmds if isinstance(c, Command)]
        self.assertEqual(verbs, ["scroll", "drag", "open", "wait"])
        self.assertEqual(cmds[0].args["dy"], -100)
        self.assertEqual(cmds[2].args["text"], "Safari")
        self.assertEqual(cmds[3].args["ms"], 500)

    def test_element_reference(self) -> None:
        elements = {1: {"id": 1, "role": "AXButton", "title": "Send", "enabled": True}}
        cmds = parse_all("press #1\ntype #2 \"text\"\n", width=1440, height=900, elements=elements)
        # press #1 ok; type #2 -> no element #2 rejected
        self.assertIsInstance(cmds[0], Command)
        self.assertEqual(cmds[0].verb, "el_press")
        self.assertIsInstance(cmds[1], Rejected)
        self.assertIn("no element #2", cmds[1].reason)

    def test_prose_ignored(self) -> None:
        cmds = parse_all("Please move the mouse to the top left corner now.", width=1440, height=900)
        self.assertEqual(cmds, [])

    def test_norm1000_conversion(self) -> None:
        # 500,500 on a 1000 grid of a 1440x900 frame -> 720,450
        cmds = parse_all("click 500 500", width=1440, height=900, space=NORM1000)
        self.assertIsInstance(cmds[0], Command)
        self.assertEqual(cmds[0].args, {"x": 720, "y": 450, "button": "left", "count": 1})

    def test_grid_to_frame(self) -> None:
        cmd = Command("click", {"x": 500, "y": 500, "button": "left", "count": 1}, "click 500 500", 0)
        framed = grid_to_frame(cmd, 1440, 900)
        self.assertEqual(framed.args, {"x": 720, "y": 450, "button": "left", "count": 1})

    def test_streaming_line_parser(self) -> None:
        p = LineParser(width=1440, height=900)
        out = p.feed("click 1 2\ntype \"a")
        out += p.feed("b\"\n")
        out += p.flush()
        verbs = [c.verb for c in out if isinstance(c, Command)]
        self.assertEqual(verbs, ["click", "type"])


class ExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.desktop = _FakeDesktop()
        self.nav = NavigationController(initial_mode="drive")  # execution moves the cursor
        self.exec = CommandExecutor(desktop=self.desktop, navigation=self.nav)
        self.exec.set_frame_size(1440, 900)

    def test_execute_click(self) -> None:
        self.nav.set_mode("drive")  # clicking raw coordinates moves the cursor
        cmd = Command("click", {"x": 100, "y": 200, "button": "left", "count": 1}, "click 100 200", 0)
        res = self.exec.execute(cmd)
        self.assertTrue(res["ok"])
        self.assertEqual(res["verb"], "click")
        self.assertIn("clocks", res)
        self.assertIn("total_ms", res)

    def test_execute_type_and_press(self) -> None:
        self.assertTrue(self.exec.execute(Command("type", {"text": "hi"}, "type \"hi\"", 0))["ok"])
        self.assertTrue(self.exec.execute(Command("press", {"keys": ("command", "t")}, "press cmd+t", 0))["ok"])
        self.assertEqual(len(self.desktop.calls), 2)

    def test_dry_run_does_not_post(self) -> None:
        self.nav.set_mode("dry-run")
        res = self.exec.execute(Command("type", {"text": "hi"}, "type \"hi\"", 0))
        self.assertTrue(res["ok"])
        self.assertTrue(res.get("dry_run"))
        self.assertEqual(len(self.desktop.calls), 0)  # nothing posted

    def test_guide_refuses_acting(self) -> None:
        self.nav.set_mode("guide")
        res = self.exec.execute(Command("click", {"x": 10, "y": 10, "button": "left", "count": 1}, "click 10 10", 0))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_type"], "mode_refused")
        # say/done are allowed in guide
        res = self.exec.execute(Command("say", {"text": "hello"}, 'say "hello"', 0))
        self.assertTrue(res["ok"])

    def test_execute_many_continues_past_rejected(self) -> None:
        cmds = [
            Command("click", {"x": 1, "y": 1, "button": "left", "count": 1}, "click 1 1", 0),
            Rejected(raw="garble", reason="nonsense", index=1),
            Command("type", {"text": "x"}, "type \"x\"", 2),
        ]
        results = self.exec.execute_many(cmds)
        self.assertEqual(len(results), 3)  # Freefall: each line runs independently
        self.assertTrue(results[0]["ok"])
        self.assertFalse(results[1]["ok"])
        self.assertEqual(results[1]["error"], "nonsense")
        self.assertTrue(results[2]["ok"])

    def test_execute_open_app(self) -> None:
        res = self.exec.execute(Command("open", {"text": "Calculator"}, 'open "Calculator"', 0))
        self.assertTrue(res["ok"])
        self.assertEqual(res["verb"], "open")


if __name__ == "__main__":
    unittest.main()
