"""The overflow card's "new" says where the last conversation's pictures went."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from tests.test_screen_aside import _App, _Aside
from tests import replhooks
from yvsai.core.screen import private


def _repl():
    from yvsai.app import Repl

    r = object.__new__(Repl)
    r.__dict__.update(_App().__dict__)
    r.__dict__["theme"] = _App.t  # `t` is a property over it
    for name in (
        "screen",
        "model",
        "remote",
        "_ctx_warned",
        "_last_prompt_tokens",
        "_measured_at",
        "_titles_written",
    ):
        r.__dict__[name] = getattr(_App, name)
    r.paint_banner = lambda: None
    r._titled = lambda _t: None
    return r


class TheOverflowCardsNew(_Aside):
    def test_the_move_is_said_once(self):
        self.make_screen()
        r = _repl()
        self.assertIs(r._apply_move("new"), False)
        where = str(self.earlier() / "1")
        self.assertTrue((self.earlier() / "1" / "shots" / "probe").exists())
        self.assertEqual(self.tight().count(where), 1, self.said())
        self.assertNotIn("stopped the private screen", self.said())

    def test_with_a_running_screen_the_stop_comes_first(self):
        self.make_screen()
        private._current = SimpleNamespace(alive=True, stop=lambda: None)
        _repl()._apply_move("new")
        said = self.tight()
        where = str(self.earlier() / "1")
        self.assertEqual(said.count("stoppedtheprivatescreen"), 1, said)
        self.assertEqual(said.count(where), 1, said)
        self.assertLess(
            said.index("stoppedtheprivatescreen"), said.index(where)
        )

    def test_control_nothing_to_move_and_no_screen_says_nothing(self):
        _repl()._apply_move("new")
        self.assertFalse(self.earlier().exists())
        self.assertEqual(self.said(), "")


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
