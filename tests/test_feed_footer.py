"""One footer row closes a turn's band."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Stats  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


class _Band(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 90)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def call(self, ok=True):
        render.tool_start("Bash", "ls", self.t)
        render.tool_block(
            "Bash", "ls", "r", self.t, ok=ok, header_printed=True, view=None
        )

    def rows(self):
        plain = re.sub(r"\x1b\[[0-9;]*m", "", self.tr._compose())
        return [ln for ln in plain.splitlines() if ln.strip()]


class TheFooter(_Band):
    def test_it_counts_the_turn(self):
        render.user_line("do it", self.t, False)
        self.call()
        self.call(ok=False)
        render.turn_footer(
            self.t, Stats(elapsed_s=17.2, completion_tokens=1204)
        )
        last = self.rows()[-1]
        self.assertTrue(last.startswith("  ┆"), last)
        for bit in ("2 calls", "1 ✗", "17.2s", "1,204 tok"):
            self.assertIn(bit, last)

    def test_a_turn_without_tools_draws_nothing(self):
        render.user_line("hi", self.t, False)
        before = len(self.rows())
        render.turn_footer(self.t, Stats(elapsed_s=2.0, completion_tokens=40))
        self.assertEqual(len(self.rows()), before)

    def test_the_count_restarts_with_each_turn(self):
        render.user_line("one", self.t, False)
        self.call()
        self.call()
        render.turn_footer(self.t, Stats(elapsed_s=1.0, completion_tokens=1))
        render.user_line("two", self.t, False)
        self.call()
        render.turn_footer(self.t, Stats(elapsed_s=1.0, completion_tokens=1))
        self.assertIn("1 call ", self.rows()[-1] + " ")
        self.assertNotIn("3 calls", self.rows()[-1])


class AReportIsNotACall(_Band):
    """A scheduled run, a finished job and a child's report are drawn on the
    rail through `tool_block`, and the footer counted each as a call the turn
    made."""

    def report(self, ok=True):
        render.tool_block(
            "Task", "nightly · result", "x", self.t, ok=ok, report=True
        )

    def footer(self):
        render.turn_footer(self.t, Stats(elapsed_s=1.0, completion_tokens=9))
        return [r for r in self.rows() if "Turn" in r]

    def test_a_report_alone_closes_no_band(self):
        render.user_line("hi", self.t, False)
        self.report()
        self.assertEqual(self.footer(), [])

    def test_it_is_still_drawn(self):
        render.user_line("hi", self.t, False)
        self.report()
        self.assertTrue(any("nightly" in r for r in self.rows()))

    def test_beside_a_real_call_it_counts_one(self):
        render.user_line("hi", self.t, False)
        self.report()
        self.call()
        (row,) = self.footer()
        self.assertIn("1 call ", row + " ")
        self.assertNotIn("2 calls", row)

    def test_a_failed_run_is_not_a_failure_of_the_turn(self):
        render.user_line("hi", self.t, False)
        self.report(ok=False)
        self.call()
        (row,) = self.footer()
        self.assertNotIn("✗", row)

    def test_a_call_is_still_a_call(self):
        """Control: the model's own calls, drawn the same way, count."""
        render.user_line("hi", self.t, False)
        render.tool_block("Bash", "ls", "r", self.t, ok=False)
        (row,) = self.footer()
        self.assertIn("1 ✗", row)


class EveryReportSaysSo(_Band):
    """The four places a report reaches the rail, each drawn for real and then
    closed: none of them may leave a footer behind."""

    def closes_nothing(self, draw):
        render.user_line("hi", self.t, False)
        before = len(self.rows())
        draw()
        self.assertGreater(len(self.rows()), before, "nothing was drawn")
        render.turn_footer(self.t, Stats(elapsed_s=1.0, completion_tokens=9))
        self.assertFalse(any("Turn" in r for r in self.rows()))

    def app(self):
        return SimpleNamespace(
            t=self.t,
            _worker=object(),
            _remember_turn=lambda m: None,
            _schedule=lambda f: None,
        )

    def test_a_scheduled_run(self):
        from yvsai.core import background

        app = self.app()
        row = {"task": "nightly", "kind": "failed", "detail": "boom"}
        app.cron = SimpleNamespace(take_finished=lambda: [row])
        self.closes_nothing(lambda: background.check_cron(app))

    def test_a_finished_job(self):
        from unittest import mock

        from yvsai.core import background
        from yvsai.tools import jobs

        job = SimpleNamespace(id=4, command="make test")
        st = {"exit": 2, "elapsed": 3.0, "log": "/tmp/j.log"}
        with (
            mock.patch.object(jobs, "take_finished", lambda: [job]),
            mock.patch.object(jobs, "status", lambda i: st),
            mock.patch.object(jobs, "output", lambda i: "FAILED"),
        ):
            self.closes_nothing(lambda: background.check_jobs(self.app()))

    def test_a_childs_report(self):
        from yvsai.app import Repl

        row = {"from": "ab12cd34", "text": "done", "meta": {"calls": 3}}
        self.closes_nothing(lambda: Repl._report_row(self.app(), row))


class TheSettingIsGone(unittest.TestCase):
    def test_show_stats_is_no_longer_a_parameter(self):
        from yvsai.core.params import defaults

        self.assertNotIn("show_stats", defaults())


if __name__ == "__main__":
    unittest.main()
