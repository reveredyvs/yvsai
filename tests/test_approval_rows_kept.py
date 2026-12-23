from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402

VIEW = {
    "kind": "diff",
    "path": "src/yvsai/core/roster.py",
    "adds": 1,
    "dels": 1,
    "lines": [
        ("-", 212, "    os.write(fd, row)"),
        ("+", 212, "    os.write(fd, other)"),
    ],
}


def _text(fragments) -> str:
    return "".join(t for _c, t in fragments)


class _Screen(unittest.TestCase):
    cls = Screen

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = self.cls(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 80
        self.screen.height = lambda: 24


class AFrameBetweenTheTwoHalves(_Screen):
    def test_rows_kept_before_the_diff_landed_are_not_drawn_after(self):
        card = {
            "command": "Update(src/yvsai/core/roster.py)",
            "description": "",
            "asker": None,
            "labels": {},
        }
        self.screen._appr = card
        self.screen._appr_off = 0
        early = _text(self.screen._approval_fragments())  # the frame
        self.assertNotIn("+1 −1", early)
        card["preview"] = VIEW
        late = _text(self.screen._approval_fragments())
        self.assertIn("+1 −1", late)
        self.assertIn("os.write(fd, other)", late)

    def test_a_command_changed_under_kept_rows_is_drawn_as_it_is(self):
        card = {"command": "ls", "description": "", "labels": {}}
        self.screen._appr = card
        self.screen._appr_rows(76)
        card["command"] = "rm -rf build"
        self.assertEqual(self.screen._appr_rows(76), ["rm -rf build"])

    def test_unchanged_rows_are_still_kept(self):
        # The control: the cache this guards still does its job.
        self.screen._appr = {"command": "x\n" * 40, "preview": VIEW}
        first = self.screen._appr_rows(76)
        self.assertIs(self.screen._appr_rows(76), first)


class _Watching(Screen):
    @property
    def _appr(self):
        return self.__dict__.get("_appr_now")

    @_appr.setter
    def _appr(self, value):
        self.__dict__.setdefault("_put", []).append(
            None if value is None else dict(value)
        )
        self.__dict__["_appr_now"] = value


class TheCardGoesUpWhole(_Screen):
    cls = _Watching

    def test_the_preview_is_on_the_card_when_it_is_put(self):
        self.screen.ask_approval(
            "Update(src/yvsai/core/roster.py)",
            "edit a file",
            timeout=0.01,
            preview=VIEW,
        )
        put = [c for c in self.screen.__dict__.get("_put", []) if c]
        self.assertTrue(put, "no card went up")
        self.assertIs(put[0].get("preview"), VIEW)


if __name__ == "__main__":
    unittest.main()
