"""The world-moved notice, attached to a session that takes turns."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.core import roster, world


class _Base(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-ww-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-wwr-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "a.py").write_text("one")
        self.addCleanup(roster.resign)


class ABaselineOutlivesItsProcess(_Base):
    def test_a_dead_sessions_baseline_is_adopted(self):
        world.save(self.root, "yesterday", world.snapshot(self.root))
        self.assertEqual(
            world.adopt(self.root, "today"),
            world.load(self.root, "yesterday"),
        )

    def test_adopting_does_not_steal_a_live_ones(self):
        """A peer is still using it."""
        row = roster.register(cwd=str(self.root), uuid="peer-uuid")
        self.addCleanup(roster.release, row.name, str(self.root))
        world.save(self.root, "peer-uuid", world.snapshot(self.root))
        self.assertIsNone(world.adopt(self.root, "today"))

    def test_your_own_baseline_is_not_adopted_twice(self):
        world.save(self.root, "me", world.snapshot(self.root))
        self.assertIsNone(world.adopt(self.root, "me"))

    def test_nothing_to_adopt_is_none(self):
        self.assertIsNone(world.adopt(self.root, "today"))

    def test_the_newest_wins(self):
        world.save(self.root, "older", {"a.py": 1})
        older = world._file(self.root, "older")
        os.utime(older, (1000, 1000))
        world.save(self.root, "newer", {"a.py": 2})
        self.assertEqual(world.adopt(self.root, "today"), {"a.py": 2})


class WhenTheSessionLooks(_Base):
    def test_a_short_gap_is_not_a_gap(self):
        """Your own edits, from the turn before."""
        from yvsai.core import worldwatch

        self.assertFalse(worldwatch.idle_enough(5.0))

    def test_a_long_one_is(self):
        from yvsai.core import worldwatch

        self.assertTrue(worldwatch.idle_enough(worldwatch.IDLE_AFTER + 1))

    def test_a_session_that_has_never_finished_a_turn_does_not_look(self):
        """Boot is not an idle gap."""
        from yvsai.core import worldwatch

        self.assertFalse(worldwatch.idle_enough(0.0))


class WhatItDoesToWhatYouThinkYouKnow(_Base):
    """The question left open, answered and stated."""

    def _state(self):
        from yvsai.tools.builtin import state as file_state

        return file_state

    def test_a_changed_file_loses_its_stamp(self):
        from yvsai.core import worldwatch

        fs = self._state()
        p = self.root / "a.py"
        fs.record(p)
        self.addCleanup(fs.forget, p)
        worldwatch.invalidate(
            fs, world.Change(modified=[str(p)]), branch_moved=False
        )
        self.assertNotIn(str(p), fs.seen)

    def test_an_untouched_file_keeps_its_stamp(self):
        from yvsai.core import worldwatch

        fs = self._state()
        p = self.root / "a.py"
        fs.record(p)
        self.addCleanup(fs.forget, p)
        worldwatch.invalidate(fs, world.Change(), branch_moved=False)
        self.assertIn(str(p), fs.seen)

    def test_a_branch_switch_drops_everything(self):
        from yvsai.core import worldwatch

        fs = self._state()
        p = self.root / "a.py"
        fs.record(p)
        self.addCleanup(fs.forget, p)
        worldwatch.invalidate(fs, world.Change(), branch_moved=True)
        self.assertEqual(fs.seen, {})


class YourOwnEditsAreNotTheWorldMoving(_Base):
    """The baseline is taken when the turn ENDS, and it has to be."""

    def _app(self):
        class App:
            _turn_ended_at = 0.0

        return App()

    def _edit(self, name, text):
        p = self.root / name
        p.write_text(text)
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    def test_an_edit_made_during_a_turn_is_not_reported_after_it(self):
        from yvsai.core import worldwatch

        app = self._app()
        worldwatch.check(app, str(self.root), "s1", 0.0)
        worldwatch.settle(app, str(self.root), "s1")  # turn one ends
        self._edit("a.py", "the model edited this")
        worldwatch.settle(app, str(self.root), "s1")  # turn two ends
        self.assertEqual(
            worldwatch.check(app, str(self.root), "s1", 300.0), ""
        )

    def test_an_edit_made_while_idle_still_is(self):
        """The control."""
        from yvsai.core import worldwatch

        app = self._app()
        worldwatch.settle(app, str(self.root), "s1")
        self._edit("a.py", "somebody else edited this")
        got = worldwatch.check(app, str(self.root), "s1", 300.0)
        self.assertIn("a.py", got)

    def test_a_reported_change_is_consumed(self):
        from yvsai.core import worldwatch

        app = self._app()
        worldwatch.settle(app, str(self.root), "s1")
        self._edit("a.py", "changed")
        first = worldwatch.check(app, str(self.root), "s1", 300.0)
        second = worldwatch.check(app, str(self.root), "s1", 300.0)
        self.assertIn("a.py", first)
        self.assertEqual(second, "")

    def test_something_new_after_a_report_is_still_reported(self):
        """The control."""
        from yvsai.core import worldwatch

        app = self._app()
        worldwatch.settle(app, str(self.root), "s1")
        self._edit("a.py", "changed")
        worldwatch.check(app, str(self.root), "s1", 300.0)
        self._edit("b.py", "also changed")
        got = worldwatch.check(app, str(self.root), "s1", 300.0)
        self.assertIn("b.py", got)
        self.assertNotIn("a.py", got)


class ATurnTheProgramStartsEndsLikeATypedOne(_Base):
    """A turn this program starts by itself runs through `reply_to_history`,
    which called `_send` and nothing else."""

    def _app(self, edit=None):
        root = self.root

        class App:
            _turn_ended_at = 0.0
            _session_uuid = "s1"
            settings: dict = {}

            def _send(self, text, append=True):
                if edit:
                    edit()
                return True

        here = os.getcwd()
        os.chdir(root)
        self.addCleanup(os.chdir, here)
        return App()

    def _edit(self, name, text):
        p = self.root / name
        p.write_text(text)
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

    def test_its_edits_are_not_reported_at_the_next_message(self):
        from yvsai.app import Repl
        from yvsai.core import worldwatch

        app = self._app(lambda: self._edit("a.py", "the model's fix"))
        worldwatch.settle(app, str(self.root), "s1")  # a typed turn ends
        Repl.reply_to_history(app)  # a review's turn edits a.py
        self.assertEqual(
            worldwatch.check(app, str(self.root), "s1", 300.0), ""
        )

    def test_an_edit_after_it_still_is(self):
        """The control: settling must not be the cheaper silence."""
        from yvsai.app import Repl
        from yvsai.core import worldwatch

        app = self._app()
        worldwatch.settle(app, str(self.root), "s1")
        Repl.reply_to_history(app)
        self._edit("a.py", "somebody else")
        got = worldwatch.check(app, str(self.root), "s1", 300.0)
        self.assertIn("a.py", got)

    def test_it_marks_when_the_session_stopped(self):
        from yvsai.app import Repl

        app = self._app()
        Repl.reply_to_history(app)
        self.assertGreater(app._turn_ended_at, 0.0)


class ItIsAttachedToTheTurn(unittest.TestCase):
    def test_the_notice_rides_in_the_tail(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        i = src.index("worldwatch.check(")
        self.assertIn("tail.append", src[i - 500 : i + 500])

    def test_the_baseline_is_taken_when_the_turn_ends(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.send)
        i = src.index("finally:")
        self.assertIn("self._turn_settled()", src[i:])
        settled = inspect.getsource(Repl._turn_settled)
        self.assertIn("_turn_ended_at", settled)
        self.assertIn("worldwatch.settle(", settled)

    def test_the_baseline_is_kept_when_the_session_ends(self):
        import inspect

        from yvsai.app import Repl

        self.assertNotIn("world.forget(", inspect.getsource(Repl.run))

    def test_a_cleanly_ended_session_is_adoptable(self):
        # The end-to-end shape of the sentence above, with the store
        # itself
        import tempfile
        from pathlib import Path

        from yvsai.core import world

        root = tempfile.mkdtemp()
        (Path(root) / "a.py").write_text("x")
        world.save(root, "yesterday", world.snapshot(root))
        # Nothing forgets it. The roster has no live row for it either.
        self.assertIsNotNone(world.adopt(root, "today"))


class TheIdleWindowIsYours(unittest.TestCase):
    """Three minutes, and adjustable."""

    def test_the_default_is_three_minutes(self):
        from yvsai.core import worldwatch

        self.assertEqual(worldwatch.IDLE_AFTER, 180.0)

    def test_it_is_a_setting(self):
        from yvsai.core.params import ALL

        self.assertIn("idle_after", ALL)

    def test_a_setting_overrides_the_default(self):
        from yvsai.core import worldwatch

        self.assertTrue(worldwatch.idle_enough(40, {"idle_after": 30}))
        self.assertFalse(worldwatch.idle_enough(40, {"idle_after": 600}))

    def test_no_settings_falls_back_to_the_default(self):
        from yvsai.core import worldwatch

        self.assertFalse(worldwatch.idle_enough(100, None))
        self.assertTrue(worldwatch.idle_enough(200, None))

    def test_zero_is_still_never_a_gap(self):
        """Boot."""
        from yvsai.core import worldwatch

        self.assertFalse(worldwatch.idle_enough(0.0, {"idle_after": 0}))


if __name__ == "__main__":
    unittest.main()
