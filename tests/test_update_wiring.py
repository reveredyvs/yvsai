"""Driven on the real Repl methods with the update itself stood in, so nothing
here reaches npm.
"""

import inspect
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from yvsai import app as app_mod
from yvsai.core import params, update

Repl = app_mod.Repl


def _fake(mode="auto"):
    fake = SimpleNamespace(
        settings={"updates": mode},
        screen=None,
        t=None,
        _update_rows=[],
    )
    fake._setting = lambda name, default: fake.settings.get(name, default)
    fake._tell_update = lambda out: Repl._tell_update(fake, out)
    return fake


class TheSetting(unittest.TestCase):
    def test_auto_by_default_and_three_values(self):
        p = params.ALL["updates"]
        self.assertEqual(p.default, "auto")
        self.assertEqual(tuple(p.choices), ("auto", "notify", "off"))


class TheTick(unittest.TestCase):
    def _tick(self, fake, outcome):
        asked = []

        def run(mode, have, **_kw):
            asked.append(mode)
            return outcome

        with mock.patch.object(update, "run", run):
            Repl._update_tick(fake)
        return asked

    def test_an_install_queues_its_row(self):
        fake = _fake()
        out = update.Outcome("installed", "9.9.9")
        self.assertEqual(self._tick(fake, out), ["auto"])
        self.assertEqual(len(fake._update_rows), 1)
        self.assertIn("restart to use it", fake._update_rows[0])

    def test_nothing_new_queues_nothing(self):
        fake = _fake()
        self._tick(fake, update.NONE)
        self.assertEqual(fake._update_rows, [])

    def test_the_setting_is_read_at_every_tick(self):
        fake = _fake()
        self.assertEqual(self._tick(fake, update.NONE), ["auto"])
        fake.settings["updates"] = "off"
        self.assertEqual(self._tick(fake, update.NONE), ["off"])
        fake.settings["updates"] = "notify"
        self.assertEqual(self._tick(fake, update.NONE), ["notify"])

    def test_each_answer_is_said_once(self):
        # Every ten minutes an install not yet restarted is "installed"
        # again, and a notice is "available" again.
        fake = _fake()
        out = update.Outcome("installed", "9.9.9")
        for _ in range(3):
            self._tick(fake, out)
        self.assertEqual(len(fake._update_rows), 1)
        self._tick(fake, update.Outcome("available", "9.9.10", "npm i -g x"))
        self.assertEqual(len(fake._update_rows), 2)


class TheLoop(unittest.TestCase):
    def _start(self, fake, own, wait=2):
        ticks = threading.Event()
        fake._update_tick = lambda: ticks.set()
        fake.owns_asked = 0

        def npms_own(*_a):
            fake.owns_asked += 1
            return own

        with mock.patch.object(update, "npms_own", npms_own):
            with mock.patch.object(update, "after_restart", lambda *_a: None):
                Repl._start_update_check(fake)
            got = ticks.wait(wait)
            fake._update_stop.set()
            for t in threading.enumerate():
                if t.name == "update-check":
                    t.join(5)
                    self.assertFalse(t.is_alive())
        return got

    def test_it_ticks_and_stops(self):
        self.assertTrue(self._start(_fake(), True))

    def test_not_npms_install_starts_no_loop(self):
        self.assertFalse(self._start(_fake(), False))

    def test_off_asks_npm_nothing(self):
        fake = _fake("off")
        self.assertFalse(self._start(fake, True, wait=0.5))
        self.assertEqual(fake.owns_asked, 0)

    def test_it_waits_ten_minutes(self):
        src = inspect.getsource(Repl._start_update_check)
        self.assertIn("wait(update.EVERY)", src)


class TheRows(unittest.TestCase):
    def test_the_row_is_drawn_at_the_next_typed_line_once(self):
        fake = _fake()
        fake._update_rows.append("0.3.6 → 9.9.9 installed · restart to use it")
        drawn = []
        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda verb, text, t, **kw: drawn.append((verb, text)),
        ):
            Repl._drain_update_rows(fake)
            Repl._drain_update_rows(fake)
        self.assertEqual(len(drawn), 1)
        self.assertEqual(drawn[0][0], "Update")


class TheSeams(unittest.TestCase):
    def test_a_terminal_starts_it_after_the_banner(self):
        src = inspect.getsource(Repl.run)
        self.assertLess(
            src.index("self._offer_setup(fresh)"),
            src.index("self._start_update_check()"),
        )

    def test_a_typed_line_draws_what_came_back(self):
        src = inspect.getsource(Repl.send)
        self.assertLess(
            src.index("background.check_unheard(self)"),
            src.index("self._drain_update_rows()"),
        )

    def test_a_session_without_a_terminal_never_checks(self):
        # Session is the headless base: a child, -p and a scheduled
        # run.
        from yvsai.core.session import Session

        self.assertFalse(hasattr(Session, "_start_update_check"))


if __name__ == "__main__":
    unittest.main()
