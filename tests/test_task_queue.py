"""Tests for the Freefall-style multi-task queue."""

import asyncio
import unittest

from app.computer.task_queue import (
    ASKED,
    FAILED,
    OK,
    SKIPPED,
    STOPPED,
    ListResult,
    TaskList,
    outcome,
    report,
    run_list,
    split,
)


class SplitTests(unittest.TestCase):
    def test_split_numbered_list(self) -> None:
        tl = split("1. open Calculator\n2. open Safari at example.com\n")
        self.assertIsNotNone(tl)
        self.assertEqual(tl.items, ["open Calculator", "open Safari at example.com"])

    def test_split_bulleted_list_with_keep_going(self) -> None:
        tl = split("- first task\n- second task\nkeep going if one fails\n")
        self.assertIsNotNone(tl)
        self.assertTrue(tl.keep_going)
        self.assertEqual(len(tl.items), 2)

    def test_single_task_not_a_list(self) -> None:
        self.assertIsNone(split("open Calculator"))
        self.assertIsNone(split("1. open Calculator"))  # only one item

    def test_steps_heading_not_a_list(self) -> None:
        # "Steps:" means one task with steps, not a list.
        self.assertIsNone(split("Steps:\n1. open Calculator\n2. click Save\n"))

    def test_tasks_heading_is_a_list(self) -> None:
        tl = split("Tasks:\n1. open Calculator\n2. open Safari\n")
        self.assertIsNotNone(tl)
        self.assertEqual(len(tl.items), 2)

    def test_too_many_items(self) -> None:
        items = "\n".join(f"{i}. task {i}" for i in range(1, 22))
        self.assertIsNone(split(items))


class OutcomeTests(unittest.TestCase):
    def test_outcome_mapping(self) -> None:
        self.assertEqual(outcome("done"), OK)
        self.assertEqual(outcome("skipped"), SKIPPED)
        self.assertEqual(outcome("asked"), ASKED)
        self.assertEqual(outcome("stopped"), STOPPED)
        self.assertEqual(outcome("error"), FAILED)
        self.assertEqual(outcome("refused"), FAILED)


class ReportTests(unittest.TestCase):
    def test_report_all_done(self) -> None:
        r = ListResult(ran=[("a", OK), ("b", OK)], not_run=[], why="")
        self.assertEqual(report(r, 2), "task list: 2 of 2 done")

    def test_report_stopped(self) -> None:
        r = ListResult(ran=[("a", OK)], not_run=["b", "c"], why="stopped")
        self.assertIn("stopped, not started: b; c", report(r, 3))

    def test_report_failed_no_keep_going(self) -> None:
        r = ListResult(ran=[("a", OK), ("b", FAILED)], not_run=["c"], why="task 2 did not finish")
        self.assertIn("task 2 did not finish, so these did not start: c", report(r, 3))

    def test_report_keep_going(self) -> None:
        r = ListResult(ran=[("a", OK), ("b", FAILED)], not_run=[], why="")
        self.assertEqual(report(r, 2), "task list: 1 of 2 done; not finished: b")


class RunListTests(unittest.IsolatedAsyncioTestCase):
    async def test_runs_all_in_order(self) -> None:
        order = []

        async def run_one(i, text):
            order.append(text)
            return "done"

        res = await run_list(TaskList(["a", "b"]), run_one, stopped=lambda: False)
        self.assertEqual(order, ["a", "b"])
        self.assertEqual(res.ran, [("a", OK), ("b", OK)])
        self.assertTrue(res.ok)

    async def test_stops_on_failed_unless_keep_going(self) -> None:
        order = []

        async def run_one(i, text):
            order.append(text)
            return "failed" if text == "b" else "done"

        res = await run_list(TaskList(["a", "b", "c"]), run_one, stopped=lambda: False)
        self.assertEqual(order, ["a", "b"])
        self.assertEqual(res.not_run, ["c"])
        self.assertFalse(res.ok)

    async def test_keep_going_past_failure(self) -> None:
        order = []

        async def run_one(i, text):
            order.append(text)
            return "failed" if text == "b" else "done"

        res = await run_list(
            TaskList(["a", "b", "c"], keep_going=True), run_one, stopped=lambda: False
        )
        self.assertEqual(order, ["a", "b", "c"])
        self.assertEqual(res.not_run, [])
        self.assertFalse(res.ok)  # b failed

    async def test_stopped_halts(self) -> None:
        async def run_one(i, text):
            return "done"

        res = await run_list(TaskList(["a", "b"]), run_one, stopped=lambda: True)
        self.assertEqual(res.not_run, ["a", "b"])
        self.assertEqual(res.why, "stopped")


if __name__ == "__main__":
    unittest.main()
