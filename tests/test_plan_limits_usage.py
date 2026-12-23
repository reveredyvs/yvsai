"""`/usage`: every signed-in plan's windows, one block a plan."""

from __future__ import annotations

import io
import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press
from yvsai import commands
from yvsai.core import planlimits as PL
from yvsai.ui import render, theme

commands.load()

NOW = 1787279282.0


def W(span, used, resets=None):
    return PL.Window(span, used, resets)


def plans():
    return [
        PL.Plan(
            "claude",
            who="sam@example.com",
            windows=[
                W(PL.FIVE_HOURS, 18.0, NOW + 3600),
                W(PL.WEEK, 39.0, NOW + 4 * 86400),
            ],
            observed=NOW - 60,
        ),
        PL.Plan("antigravity", who="sam@example.com"),
        PL.Plan(
            "codex",
            who="sam@example.com",
            windows=[
                W(PL.FIVE_HOURS, 52.0, NOW + 12000),
                W(PL.WEEK, 71.0, NOW + 6 * 86400 - 3600),
            ],
            observed=NOW - 30,
        ),
    ]


class _UTC(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self._back)

    def _back(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()


class TheLines(_UTC):
    def test_a_block_a_plan_the_ones_that_report_first(self):
        self.assertEqual(
            PL.lines(plans(), NOW),
            [
                "ChatGPT plan · sam@example.com",
                "  5-hour   ████████░░░░░░░░  52%  resets 05:48",
                "  Weekly   ███████████░░░░░  71%  resets Thu 01:28",
                "Claude plan · sam@example.com",
                "  5-hour   ███░░░░░░░░░░░░░  18%  resets 03:28",
                "  Weekly   ██████░░░░░░░░░░  39%  resets Tue 02:28",
                "Google plan · sam@example.com   limits not reported by "
                "this plan",
            ],
        )

    def test_an_old_reading_says_when_it_was_taken(self):
        old = plans()[2]
        old.observed = NOW - 3600
        self.assertEqual(
            PL.lines([old], NOW)[0],
            "ChatGPT plan · sam@example.com · as of 01:28",
        )

    def test_a_plan_nobody_has_read_says_so(self):
        got = PL.lines([PL.Plan("codex", who="sam@example.com")], NOW)
        self.assertEqual(
            got, ["ChatGPT plan · sam@example.com", "  not known yet"]
        )
        failed = PL.Plan(
            "claude", who="a@b.c", failed="its usage page answered 401"
        )
        self.assertEqual(
            PL.lines([failed], NOW)[1],
            "  not known yet — its usage page answered 401",
        )

    def test_with_nothing_signed_in_it_says_why_and_where_to_go(self):
        for state, first in (
            ("none", "No subscription is set up here."),
            (
                "stopped",
                "The subscription is not running, so no plan's "
                "limits can be read.",
            ),
            ("nobody", "No plan is signed in to the subscription."),
        ):
            self.assertEqual(
                PL.nothing(state),
                [first, "/subscription to sign in to a plan."],
            )
        self.assertEqual(
            PL.nothing("silent"),
            [
                "The subscription did not answer, so no plan's limits can "
                "be read.",
                "/subscription to see what it is doing.",
            ],
        )

    def test_which_of_them_is_read_off_the_store(self):
        st = PL.Limits()
        mgr = object()
        # Never listed, nothing to ask: set up or not.
        self.assertEqual(PL.why_empty(st, None, installed=False), "none")
        self.assertEqual(PL.why_empty(st, None, installed=True), "stopped")
        st.error = "timed out"
        self.assertEqual(PL.why_empty(st, mgr, installed=True), "silent")
        # Asked, and it listed nobody.
        st.error, st.listed = "", True
        self.assertEqual(PL.why_empty(st, mgr, installed=True), "nobody")
        # A list from before still says so, the proxy since gone.
        self.assertEqual(PL.why_empty(st, None, installed=True), "nobody")


def _app(screen=None):
    return NS(
        settings={},
        t=theme.get("fool", "night"),
        screen=screen,
        remote=None,
    )


class _Store:
    def stored(self, ps, listed=True):
        st = PL.Limits()
        st._plans = {str(i): p for i, p in enumerate(ps)}
        st.listed = listed
        st.read_at = time.time()
        return mock.patch.object(PL, "STORE", st)


class TheDialog(_Store, _UTC, Rig):
    def open(self, ps=None):
        app = _app(self.sc)
        with (
            self.stored(plans() if ps is None else ps),
            mock.patch.object(PL, "managed", lambda: None),
            mock.patch("time.time", lambda: NOW),
        ):
            commands.get("usage").handler(app, "")
        self.assertTrue(self.sc.dialog.is_open)

    def check_at(self, cols):
        self.cols = cols
        self.open()
        rows = self.grid()
        screen = "\n".join(rows)
        self.assertIn("Usage", screen)
        self.assertIn("ChatGPT plan · sam@example.com", screen)
        self.assertIn(
            "  5-hour   ████████░░░░░░░░  52%  resets 05:48",
            self.row_with(rows, "52%"),
        )
        self.assertIn("71%  resets Thu 01:28", screen)
        self.assertIn("limits not reported by this plan", screen)
        # A page of words: nothing to search.
        self.assertNotIn("Search", screen)
        for r in rows:
            self.assertLessEqual(len(r.rstrip()), cols)

    def test_at_120_columns(self):
        self.check_at(120)

    def test_at_80_columns(self):
        self.check_at(80)

    def test_its_one_act_is_the_subscription_s_own_door(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription"])

    def test_the_act_is_said_once_and_promises_no_field(self):
        self.open()
        rows = self.grid()
        act = self.row_with(rows, "Subscription")
        self.assertNotIn("…", act)
        said = "\n".join(rows).count("where a plan is signed in or out")
        self.assertEqual(said, 1)

    def test_nothing_signed_in_still_opens_and_says_where_to_go(self):
        self.open([])
        screen = "\n".join(self.grid())
        self.assertIn("No plan is signed in to the subscription.", screen)


class NoScreen(_Store, _UTC):
    def test_the_same_lines_are_printed(self):
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: 100)
        try:
            with (
                self.stored(plans()),
                mock.patch.object(PL, "managed", lambda: None),
                mock.patch("time.time", lambda: NOW),
            ):
                commands.get("usage").handler(_app(), "")
        finally:
            render.set_sink(None)
        out = render.plain_text(buf.getvalue())
        self.assertIn("ChatGPT plan · sam@example.com", out)
        self.assertIn("5-hour   ████████░░░░░░░░  52%  resets 05:48", out)
        self.assertIn("limits not reported by this plan", out)


class TheCommand(unittest.TestCase):
    def test_a_live_view_with_a_dialog(self):
        c = commands.get("usage")
        self.assertTrue(c.view)
        self.assertTrue(c.live)
        self.assertTrue(c.dialog)

    def test_the_model_is_never_told(self):
        # Plan names and an account are the user's words: a /usage
        # printed on the phone is not recorded for the model.
        from yvsai.app import Repl

        self.assertIn("usage", Repl._UNTOLD_COMMANDS)


class TheSubscriptionDialogOpensIt(unittest.TestCase):
    """`/subscription` has a Usage row after Models: the plans' windows are
    that dialog's to show, one Enter away."""

    def spec(self):
        from yvsai.backend import providers as prov
        from yvsai.commands import model as M
        from yvsai.core import cliproxy as cp

        with (
            mock.patch.object(cp, "installed", lambda: None),
            mock.patch.object(cp, "_listeners", lambda _p: []),
            mock.patch.object(prov.providers, "items", {}),
        ):
            return M._sub_spec(NS(remote=None, settings={}))

    def test_a_usage_row_sends_usage(self):
        rows = [r for _n, rs in self.spec().tabs for r in rs]
        keys = [r.key for r in rows]
        self.assertIn("usage", keys)
        self.assertEqual(keys.index("usage"), keys.index("models") + 1)
        row = rows[keys.index("usage")]
        self.assertEqual(row.label, "Usage")
        self.assertEqual(row.line(None), "/usage")
        self.assertTrue(row.closes)


if __name__ == "__main__":
    unittest.main()
