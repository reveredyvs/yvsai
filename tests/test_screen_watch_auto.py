"""The view-only window opens by itself."""

from __future__ import annotations

import contextlib
import inspect
import os
import subprocess
import unittest
from unittest import mock

from tests import replhooks
from tests import screenrig
from tests import test_screen_watch as watching
from yvsai.core.screen import private, viewer, watch


def setUpModule():  # noqa: N802
    """The session hooks as they are at import, whatever sorted before this
    module (`tests/replhooks.py`): `watch.auto` is one of them."""
    replhooks.pristine()


def default(test: unittest.TestCase, answer) -> None:
    """Stand where the terminal stands for one test."""
    test.addCleanup(setattr, watch, "auto", watch.auto)
    watch.auto = answer


class TheSwitchHasThreeStates(unittest.TestCase):
    def setUp(self):
        self.addCleanup(watch.forget)
        watch.forget()

    def test_not_said_with_nobody_installed_is_off(self):
        self.assertIsNone(watch.auto)
        self.assertFalse(watch.wanted())

    def test_not_said_is_the_terminals_answer_read_each_time(self):
        box = {"on": True}
        default(self, lambda: box["on"])
        self.assertTrue(watch.wanted())
        box["on"] = False
        self.assertFalse(watch.wanted())

    def test_typed_off_beats_the_default(self):
        default(self, lambda: True)
        watch.off()
        self.assertFalse(watch.wanted())

    def test_typed_on_beats_a_default_of_off(self):
        default(self, lambda: False)
        with mock.patch.object(watch, "persons_display", return_value=":7"):
            watch.on()
        self.assertTrue(watch.wanted())

    def test_forgetting_is_not_said_again(self):
        default(self, lambda: True)
        watch.off()
        watch.forget()
        self.assertTrue(watch.wanted())

    def test_a_default_that_raises_is_off(self):
        def boom():
            raise RuntimeError("settings gone")

        default(self, boom)
        self.assertFalse(watch.wanted())


class AScreenStartsAndTheWindowOpens(watching._Watching):
    def start(self, stack):
        stack.enter_context(screenrig.force("no_namespace"))
        s = stack.enter_context(self.started())
        stack.enter_context(mock.patch.object(private, "_current", s))
        return s

    def test_with_the_default_on_it_opens_unasked(self):
        default(self, lambda: True)
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            self.start(stack)
            self.assertTrue(watch.showing())
            self.assertTrue(self.window(d))

    def test_with_the_default_off_nothing_opens(self):
        default(self, lambda: False)
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            self.start(stack)
            self.assertIsNone(watch._proc)

    def test_with_nobody_installed_nothing_opens(self):
        """A subagent's screen, and any process that is not a terminal: it has
        the display's name and no answer of its own."""
        self.assertIsNone(watch.auto)
        with contextlib.ExitStack() as stack:
            srv, d = self.standin(stack)
            self.start(stack)
            self.assertIsNone(watch._proc)

    def test_with_no_display_nothing_is_started(self):
        default(self, lambda: True)
        self.assertNotIn("DISPLAY", os.environ)
        with contextlib.ExitStack() as stack:
            self.start(stack)
            self.assertIsNone(watch._proc)

    def test_closing_the_window_is_off_until_the_person_says_on(self):
        default(self, lambda: True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(screenrig.force("no_namespace"))
            srv, d = self.standin(stack)
            with self.started():
                win, p = self.window(d), watch._proc
                watching.HowItEnds.close_button(self, d, win)
                self.assertEqual(p.wait(5), watch.CLOSED_BY_PERSON)
                self.assertFalse(watch.wanted())
            # The next screen of this session opens none.
            with self.started():
                self.assertIsNone(watch._proc)
            # Until they say so.
            self.assertIn("watching is on", watch.on())
            with self.started():
                self.assertTrue(self.window(d))


class AWindowThatDidNotOpenSaysWhy(watching._Watching):
    def test_the_reason_is_kept_and_the_view_says_it(self):
        from tests import test_screen_command as helpers

        helpers.keep_agreements(self)
        default(self, lambda: True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(screenrig.force("no_namespace"))
            stack.enter_context(
                mock.patch.dict(os.environ, {"DISPLAY": ":4999"})
            )
            with self.started():
                p = watch._proc
                self.assertIsNotNone(p)
                self.assertEqual(p.wait(watch.OPEN_WALL), viewer.CANNOT)
                self.assertFalse(watch.showing())
                self.assertIn(
                    "could not open the display :4999", watch.failed()
                )
                rows = helpers.panel("no_namespace")
            (row,) = [ln for ln in rows if "view-only" in ln]
            self.assertIn("could not open", row)
            self.assertIn(":4999", row)

    def test_a_window_that_opens_clears_it(self):
        default(self, lambda: True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(screenrig.force("no_namespace"))
            with (
                mock.patch.dict(os.environ, {"DISPLAY": ":4999"}),
                self.started(),
            ):
                watch._proc.wait(watch.OPEN_WALL)
                self.assertTrue(watch.failed())
            srv, d = self.standin(stack)
            with self.started():
                self.assertTrue(self.window(d))
                self.assertEqual(watch.failed(), "")

    def test_one_the_person_closed_is_not_a_failure(self):
        default(self, lambda: True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(screenrig.force("no_namespace"))
            srv, d = self.standin(stack)
            with self.started():
                win, p = self.window(d), watch._proc
                watching.HowItEnds.close_button(self, d, win)
                p.wait(5)
                self.assertFalse(watch.showing())
                self.assertEqual(watch.failed(), "")


class TheViewSaysOnlyWhatCanHappen(unittest.TestCase):
    def setUp(self):
        from tests import test_screen_command as helpers

        self.h = helpers
        helpers.keep_agreements(self)
        self.addCleanup(watch.forget)
        watch.forget()

    def test_with_no_display_the_default_promises_no_window(self):
        default(self, lambda: True)
        self.assertIsNone(watch.persons_display())
        self.assertFalse(
            [ln for ln in self.h.panel("no_namespace") if "view-only" in ln]
        )

    def test_with_a_display_it_says_one_opens(self):
        default(self, lambda: True)
        with mock.patch.object(watch, "persons_display", return_value=":7"):
            rows = self.h.panel("no_namespace")
        self.assertIn(
            "watch is on — a view-only window opens on :7 when one starts",
            rows,
        )

    def test_the_row_about_a_failure_fits_a_panel_row(self):
        default(self, lambda: True)
        long = "could not open the display :4999 " + "x" * 200
        with (
            mock.patch.object(watch, "persons_display", return_value=":7"),
            mock.patch.object(watch, "failed", return_value=long),
        ):
            (row,) = [
                ln for ln in self.h.panel("no_namespace") if "view-only" in ln
            ]
        self.assertLessEqual(len(row), 70, row)


class OnlyTheTerminalInstallsTheDefault(unittest.TestCase):
    def test_the_setting_ships_on_and_says_what_it_does(self):
        from yvsai.core import params

        p = params.ALL["screen_watch"]
        self.assertIs(p.default, True)
        self.assertIs(p.type, bool)
        self.assertIn("view-only", p.help)
        self.assertIn("/screen watch", p.help)

    def test_the_terminals_answer_is_the_setting_read_live(self):
        from yvsai.app import Repl

        r = Repl.__new__(Repl)
        r.settings = {"screen_watch": True}
        self.assertIs(Repl._watch_default(r), True)
        r.settings["screen_watch"] = False
        self.assertIs(Repl._watch_default(r), False)
        r.settings = {}
        self.assertIs(Repl._watch_default(r), True)

    def test_the_terminals_registration_is_what_installs_it(self):
        from tools import screen_tasks

        self.assertIn((watch, "auto"), screen_tasks._repl_hooks())
        from yvsai.app import Repl

        src = inspect.getsource(Repl._register_builtin_tools)
        self.assertIn("_watch.auto = self._watch_default", src)

    def test_a_child_installs_none(self):
        from yvsai.core import child, session

        for mod in (child, session):
            self.assertNotIn("watch.auto", inspect.getsource(mod))

    def test_nothing_else_in_the_tree_sets_it(self):
        out = subprocess.run(
            ["grep", "-rlE", r"watch\.auto\s*=", "src/yvsai"],
            capture_output=True,
            text=True,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        ).stdout.split()
        self.assertEqual(out, ["src/yvsai/app.py"])


if __name__ == "__main__":
    unittest.main()
