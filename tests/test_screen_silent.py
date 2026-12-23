"""A program that has stopped answering is remembered, and what a look ran out
of time for is not called silence.
"""

from __future__ import annotations

import time
import unittest
from unittest import mock

from tests import test_screen_tree as stage
from yvsai.core.screen import tree

PROBE = 0.2
TIMEOUT = 1.0


class _Deafened(stage._Stranger):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(tree, "_DEAF_PROBE", PROBE)
        p.start()
        self.addCleanup(p.stop)
        self.silent = False
        self.delay = 0.0
        objects = stage.good_tree("slow", "Bad window", "Delete")
        objects["/w"]["extents"] = (0, 0, 300, 200)

        def wrong(path, member, msg):
            if self.silent:
                return "silent"
            if self.delay:
                time.sleep(self.delay)
            return None

        self.stage.app(objects, wrong)
        self.t = self.stage.connect(
            timeout=TIMEOUT,
            place=lambda: [("Bad window", 0, 0, 300, 200, None)],
        )

    def timed(self, fn):
        t0 = time.monotonic()
        try:
            got = fn()
        except Exception as e:  # noqa: BLE001
            got = e
        return got, time.monotonic() - t0


class AProgramThatStoppedAnswering(_Deafened):
    def test_the_first_request_waits_its_whole_timeout(self):
        """The control: nothing is given up on before it has been given the
        full time once."""
        self.silent = True
        snap, took = self.timed(self.t.look)
        self.assertEqual(snap.unanswered, 1)
        self.assertGreater(took, TIMEOUT * 0.9)

    def test_the_next_look_does_not_wait_it_out_again(self):
        self.silent = True
        self.t.look()
        snap, took = self.timed(self.t.look)
        self.assertEqual(snap.unanswered, 1, "a silent program went unsaid")
        self.assertLess(took, TIMEOUT * 0.6)

    def test_a_point_over_it_is_refused_at_once_and_never_nothing(self):
        """A marked program only ever yields a refusal: None would read as an
        empty spot, and a click there would go through unjudged."""
        self.silent = True
        self.t.look()
        got, took = self.timed(lambda: self.t.at(20, 20))
        self.assertIsInstance(got, tree.NoAnswer, got)
        self.assertLess(took, TIMEOUT * 0.6)

    def test_the_time_a_refusal_names_is_the_time_it_waited(self):
        """ "Did not answer in 5 s" was said after a wait of one."""
        self.silent = True
        self.t.look()
        self.assertEqual(self.t.waited, TIMEOUT)
        self.timed(lambda: self.t.at(20, 20))
        self.assertEqual(self.t.waited, PROBE)

    def test_one_of_its_elements_is_refused_at_once(self):
        node = next(iter(self.t.look().nodes.values()))
        self.silent = True
        self.t.look()
        got, took = self.timed(lambda: self.t.live(node))
        self.assertIsInstance(got, tree.NoAnswer, got)
        self.assertLess(took, TIMEOUT * 0.6)

    def test_it_is_listed_again_the_moment_it_answers(self):
        self.silent = True
        self.t.look()
        self.silent = False
        snap, _ = self.timed(self.t.look)
        self.assertEqual(snap.unanswered, 0)
        self.assertGoodListedAs(snap)
        # And it is trusted with the whole timeout again: slower than
        # the probe, it is still read.
        self.delay = PROBE * 1.5 / 4
        snap, _ = self.timed(self.t.look)
        self.assertEqual(snap.unanswered, 0)

    def assertGoodListedAs(self, snap):  # noqa: N802
        names = [(n.role, n.name) for n in snap.nodes.values()]
        self.assertIn(("push button", "Delete"), names, names)

    def test_a_program_never_marked_is_never_hurried(self):
        """The control: slower than the probe on every call, and never once
        silent, it is read in full every time."""
        self.delay = PROBE * 1.5
        with mock.patch.object(tree, "_LOOK_WALL", 60.0):
            for _ in (1, 2):
                snap = self.t.look()
                self.assertEqual(snap.unanswered, 0)
                self.assertGoodListedAs(snap)

    def test_the_tree_says_that_one_is_silent(self):
        self.assertFalse(self.t.deaf)
        self.silent = True
        self.t.look()
        self.assertTrue(self.t.deaf)
        self.silent = False
        self.t.look()
        self.assertFalse(self.t.deaf)


class ALookThatRanOutOfTime(_Deafened):
    def look(self):
        self.delay = 0.12
        with mock.patch.object(tree, "_LOOK_WALL", 0.3):
            return self.t.look()

    def test_what_it_did_not_reach_is_counted_apart(self):
        snap = self.look()
        self.assertEqual(snap.unanswered, 1)
        self.assertEqual(snap.late, 1)

    def test_and_is_not_called_an_application_that_did_not_answer(self):
        out = tree.render(self.look(), [], [])
        self.assertNotIn("did not answer", out)
        self.assertIn("ran out of time", out)

    def test_it_is_not_remembered_as_silent(self):
        self.look()
        self.assertFalse(self.t.deaf)

    def test_a_silent_one_is_still_said_to_be_silent(self):
        """The control for the wording."""
        self.silent = True
        out = tree.render(self.t.look(), [], [])
        self.assertIn("1 application did not answer", out)
        self.assertNotIn("ran out of time", out)


class ALookThatRanOutOfTimeOnSlowAnswers(_Deafened):
    """The same window with the same text on 520 lines read in 0.06 s."""

    def look(self):
        self.delay = 0.12
        with mock.patch.object(tree, "_LOOK_WALL", 0.3):
            return self.t.look()

    def test_a_look_counts_what_it_read_and_how_long_it_took(self):
        snap = self.look()
        self.assertGreater(snap.read, 0)
        self.assertLess(snap.read, 10)
        self.assertGreater(snap.took, 0.25)
        self.assertLess(snap.took, 2.0)
        self.assertTrue(snap.slow)

    def test_it_says_the_program_is_slow_and_names_the_way_out(self):
        snap = self.look()
        out = tree.render(snap, [], [])
        self.assertIn("ran out of time", out)
        self.assertIn(f"read {snap.read} element", out)
        self.assertIn("answering slowly", out)
        self.assertIn("screen_open with end", out)
        self.assertNotIn("to read less", out)
        self.assertNotIn("did not answer", out)

    def test_one_that_ran_out_on_size_is_not_called_slow(self):
        """The control: thousands read when the time ran out is a window too
        large for the time, and asking for less is right."""
        snap = tree.Snapshot(
            nodes={},
            windows=["w"],
            left_out=0,
            unanswered=1,
            late=1,
            read=4000,
            took=8.0,
        )
        self.assertFalse(snap.slow)
        out = tree.render(snap, [], [])
        self.assertIn("to read less", out)
        self.assertNotIn("slowly", out)

    def test_a_look_that_did_not_run_out_is_never_slow(self):
        """Read slowly and read whole is a look that worked."""
        self.delay = 0.02
        with mock.patch.object(tree, "_LOOK_WALL", 60.0):
            snap = self.t.look()
        self.assertEqual(snap.late, 0)
        self.assertFalse(snap.slow)
        self.assertNotIn("slowly", tree.render(snap, [], []))

    def test_a_snapshot_with_no_time_on_it_is_never_slow(self):
        snap = tree.Snapshot(
            nodes={}, windows=["w"], left_out=0, unanswered=1, late=1
        )
        self.assertFalse(snap.slow)


class ItsWindowIsNotCalledStructureless(unittest.TestCase):
    def snap(self, **kw):
        return tree.Snapshot(nodes={}, windows=[], left_out=0, **kw)

    def test_a_window_the_look_could_not_read_is_said_to_be_that(self):
        out = tree.render(self.snap(unanswered=1), ["Editor"], [])
        self.assertIn('could not read: "Editor"', out)
        self.assertIn("Look again", out)
        self.assertNotIn("no structure", out)
        self.assertNotIn("Ask for a picture", out)

    def test_a_window_the_look_never_got_to_is_said_to_be_that(self):
        """Its program was not asked, so nothing is refused in it, and the
        sentence does not say so."""
        out = tree.render(self.snap(unanswered=1, late=1), ["Editor"], [])
        self.assertIn('did not get to: "Editor"', out)
        self.assertIn("window=", out)
        self.assertNotIn("are refused", out)
        self.assertNotIn("no structure", out)

    def test_with_every_program_read_it_is_a_window_with_no_structure(self):
        """The control: a bare X window on a screen where nothing was missed is
        what it always was."""
        out = tree.render(self.snap(), ["xcalc"], [])
        self.assertIn('exposes no structure: "xcalc"', out)


def setUpModule():  # noqa: N802
    stage.setUpModule()


if __name__ == "__main__":
    unittest.main()
