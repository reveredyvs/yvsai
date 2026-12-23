"""The last conversation's pictures and logs leave the next one's reach."""

from __future__ import annotations

import io
import os
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_screen_reads import _Reads
from tests import replhooks
from yvsai import paths
from yvsai.core import sandbox, trace
from yvsai.core.screen import consent, private
from yvsai.store.db import db
from yvsai.ui import render, theme

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class _App:
    """What `/new` and `/resume` touch on the app, as the consent tests build
    it."""

    t = theme.get(theme.DEFAULT)
    screen = None
    model = None
    remote = None
    _pct_cache = None
    _ctx_warned = False
    _ctx_cache = None
    _last_prompt_tokens = 0
    _measured_at = 0
    _titles_written = 0

    def __init__(self):
        self.transcript = SimpleNamespace(clear=lambda: None)
        self.history = []
        self.settings = {}
        self._session_id = None
        self._screened = False

    def effective_ctx(self):
        return 0

    def _replay(self, msgs, turns=0):
        pass


def _a_row(text: str) -> int:
    d = db()
    sid = d.new_session("", {})
    d.add_message(sid, 0, "user", text, None, None, None)
    d.add_message(sid, 1, "assistant", "hi", None, None, None)
    d.set_title(sid, text)
    return sid


class _Aside(_Reads):
    def setUp(self):
        super().setUp()
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        self.addCleanup(setattr, consent, "carded", consent.carded)
        self.addCleanup(setattr, consent, "shared", consent.shared)
        was = private._current
        self.addCleanup(setattr, private, "_current", was)
        private._current = None
        # The read door is asked as a tool in the working directory
        # asks.
        self.w = str(self.work)

    def said(self) -> str:
        return " ".join(_ANSI.sub("", self.out.getvalue()).split())

    def tight(self) -> str:
        """What was said with every space gone, so a path the console wrapped
        at its width still reads as one."""
        return "".join(_ANSI.sub("", self.out.getvalue()).split())

    def earlier(self):
        return paths.screen_earlier_dir()

    def assert_out_of_reach(self, path) -> None:
        p = str(path)
        for r in sandbox.read_roots():
            self.assertFalse(
                p == r or p.startswith(r.rstrip("/") + "/"), (p, r)
            )
        self.assertFalse(sandbox.readable(p, self.w), p)
        prof = private.profile(self.w)
        laid = [
            *private.roots(self.w),
            *prof.reads,
            *(src for src, _ in prof.binds),
            *(src for src, _ in prof.ro_binds),
        ]
        for r in laid:
            self.assertFalse(
                p == r or p.startswith(str(r).rstrip("/") + "/"), (p, r)
            )

    def assert_left_where_they_were(self) -> None:
        for name in ("shots", "logs"):
            probe = self.sd / name / "probe"
            self.assertEqual(probe.read_text(), f"IN-{name.upper()}")
            self.assertTrue(sandbox.readable(str(probe), self.w))
        self.assertFalse(self.earlier().exists())


class NewMovesThem(_Aside):
    def test_after_new_the_picture_and_the_log_are_out_of_reach(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        before = self.sd / "shots" / "probe"
        self.assertTrue(sandbox.readable(str(before), self.w))
        cmd_new(_App())
        self.assertFalse((self.sd / "shots" / "probe").exists())
        self.assertFalse((self.sd / "logs" / "probe").exists())
        moved = self.earlier() / "1"
        self.assertEqual((moved / "shots" / "probe").read_text(), "IN-SHOTS")
        self.assertEqual((moved / "logs" / "probe").read_text(), "IN-LOGS")
        for name in ("shots", "logs"):
            self.assert_out_of_reach(moved / name / "probe")
        self.assertEqual(self.tight().count(str(moved)), 1, self.said())
        for name in ("home", "tmp", "etc"):
            self.assertTrue((self.sd / name / "probe").exists(), name)

    def test_a_second_move_takes_the_next_number(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        cmd_new(_App())
        (self.sd / "shots").mkdir(mode=0o700)
        (self.sd / "shots" / "again").write_text("SECOND")
        cmd_new(_App())
        self.assertEqual(
            (self.earlier() / "2" / "shots" / "again").read_text(), "SECOND"
        )
        self.assertTrue((self.earlier() / "1" / "shots" / "probe").exists())
        # An empty `logs/` is not moved: the second move holds shots
        # only.
        self.assertFalse((self.earlier() / "2" / "logs").exists())

    def test_the_next_start_makes_fresh_ones(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        cmd_new(_App())
        private.prepare()
        for name in ("shots", "logs"):
            self.assertTrue((self.sd / name).is_dir())
            self.assertEqual(list((self.sd / name).iterdir()), [])

    def test_the_overflow_cards_new_moves_them_too(self):
        """The overflow card resets through `reset_for_new`, not the command,
        so the move lives there."""
        from yvsai.commands.session import reset_for_new

        self.make_screen()
        app = _App()
        reset_for_new(app)
        self.assertTrue((self.earlier() / "1" / "shots" / "probe").exists())
        self.assertIn(str(self.earlier() / "1"), app._screen_aside)
        self.assertEqual(self.said(), "")


class ResumeMovesThem(_Aside):
    def test_after_resume_the_picture_and_the_log_are_out_of_reach(self):
        from yvsai.commands.session import cmd_resume

        self.make_screen()
        sid = _a_row("a conversation to go back to")
        cmd_resume(_App(), f"#{sid}")
        moved = self.earlier() / "1"
        self.assertEqual((moved / "shots" / "probe").read_text(), "IN-SHOTS")
        self.assertFalse((self.sd / "logs" / "probe").exists())
        for name in ("shots", "logs"):
            self.assert_out_of_reach(moved / name / "probe")
        self.assertEqual(self.tight().count(str(moved)), 1, self.said())

    def test_a_resume_refused_for_its_size_moves_nothing(self):
        from yvsai.commands.session import cmd_resume

        self.make_screen()
        sid = _a_row("a conversation too big to hold " * 50)
        app = _App()
        app.effective_ctx = lambda: 10
        cmd_resume(app, f"#{sid}")
        self.assert_left_where_they_were()


class TheControls(_Aside):
    def test_screen_private_off_leaves_them(self):
        from yvsai.commands.screen import _private_off

        self.make_screen()
        _private_off(_App())
        self.assert_left_where_they_were()

    def test_quit_leaves_them(self):
        """Quitting calls `stop_current()` and nothing else of this: the next
        process has a new session directory, and a user who quits and opens the
        picture finds it where the tool said."""
        self.make_screen()
        private._current = SimpleNamespace(alive=True, stop=lambda: None)
        self.assertTrue(private.stop_current())
        self.assert_left_where_they_were()

    def test_the_quit_path_does_not_set_aside(self):
        """The source pin for the control above: the exit path stops the screen
        and moves nothing."""
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        tail = src[src.index("finally:") :]
        self.assertIn("private.stop_current()", tail)
        self.assertNotIn("set_aside", tail)

    def test_empty_directories_move_nothing_and_say_nothing(self):
        from yvsai.commands.session import cmd_new

        for name in ("shots", "logs"):
            (self.sd / name).mkdir(parents=True, mode=0o700)
        cmd_new(_App())
        self.assertTrue((self.sd / "shots").is_dir())
        self.assertFalse(self.earlier().exists())
        self.assertNotIn("pictures", self.said())

    def test_no_screen_directory_at_all_says_nothing(self):
        from yvsai.commands.session import cmd_new

        cmd_new(_App())
        self.assertFalse(self.earlier().exists())
        self.assertNotIn("pictures", self.said())


class TheSentence(_Aside):
    def test_with_a_running_screen_both_lines_are_said(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        private._current = SimpleNamespace(alive=True, stop=lambda: None)
        cmd_new(_App())
        said = self.tight()
        self.assertIn("stoppedtheprivatescreen", said)
        self.assertIn(str(self.earlier() / "1"), said)
        self.assertLess(
            said.index("stoppedtheprivatescreen"),
            said.index(str(self.earlier() / "1")),
        )

    def test_with_no_screen_running_the_move_is_still_said(self):
        """A screen stopped earlier with `/screen private off` left its
        pictures behind: the move is about the directories."""
        from yvsai.commands.session import cmd_new

        self.make_screen()
        cmd_new(_App())
        self.assertNotIn("stopped the private screen", self.said())
        self.assertIn(str(self.earlier() / "1"), self.tight())

    def test_a_move_that_fails_says_so_and_deletes_nothing(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        # Something that is not a directory where the moves go.
        self.earlier().write_text("in the way")
        rows = []
        with mock.patch.object(
            trace, "event", lambda kind, **f: rows.append((kind, f))
        ):
            cmd_new(_App())
        self.assert_files_stayed()
        said = self.said()
        self.assertIn("could not", said)
        self.assertIn("where the next conversation can read them", said)
        self.assertTrue(
            any(k == "screen_aside" and f.get("error") for k, f in rows), rows
        )

    def assert_files_stayed(self):
        for name in ("shots", "logs"):
            probe = self.sd / name / "probe"
            self.assertEqual(probe.read_text(), f"IN-{name.upper()}")


class NeverThroughALink(_Aside):
    def test_a_linked_shots_is_not_followed_and_its_target_untouched(self):
        from yvsai.commands.session import cmd_new

        self.make_screen()
        target = self.outside / "elsewhere"
        target.mkdir()
        (target / "theirs").write_text("KEEP")
        for p in (self.sd / "shots").iterdir():
            p.unlink()
        (self.sd / "shots").rmdir()
        os.symlink(target, self.sd / "shots")
        cmd_new(_App())
        self.assertEqual((target / "theirs").read_text(), "KEEP")
        self.assertEqual(sorted(os.listdir(target)), ["theirs"])
        self.assertTrue(target.is_dir() and not target.is_symlink())
        # The real `logs/` beside it still moved.
        self.assertTrue((self.earlier() / "1" / "logs" / "probe").exists())

    def test_a_linked_screen_directory_moves_nothing(self):
        from yvsai.commands.session import cmd_new

        target = self.outside / "screen"
        for name in ("shots", "logs"):
            (target / name).mkdir(parents=True)
            (target / name / "theirs").write_text("KEEP")
        self.sd.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, self.sd)
        self.addCleanup(os.unlink, self.sd)
        cmd_new(_App())
        for name in ("shots", "logs"):
            self.assertEqual((target / name / "theirs").read_text(), "KEEP")
        self.assertFalse((target / "earlier").exists())
        self.assertNotIn("pictures", self.said())


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
