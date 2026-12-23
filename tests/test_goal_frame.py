"""A goal with no test is one whose completion is decided later."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

FRAME = {
    "route": "commit, fix the test, push",
    "proof": "tests pass and origin matches HEAD",
    "checks": "pytest -q && git status --porcelain",
}


class _Fresh(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        self._scope = os.environ.get("YVSAI_SCOPE")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        os.environ["YVSAI_SCOPE"] = "x/y"
        from yvsai.store import goals
        from yvsai.tools.goal import GoalTool

        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        self.addCleanup(self._restore)
        GoalTool.scope_hook = staticmethod(lambda: "s1")
        self.goals = goals
        self.tool = GoalTool()

    def _restore(self):
        for k, v in (
            ("YVSAI_HOME", self._home),
            ("YVSAI_SCOPE", self._scope),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class TheModelMustBringTheFrame(_Fresh):
    def test_an_aim_alone_is_refused(self):
        out = self.tool.run(goal="Clean up webshop")
        self.assertTrue(out.startswith("error:"), out)

    def test_nothing_is_stored_when_it_is_refused(self):
        # A refusal that half-applied would leave an aim with no frame,
        # which is the state being refused.
        self.tool.run(goal="Clean up webshop")
        self.assertIsNone(self.goals.current("s1"))

    def test_each_missing_field_is_named(self):
        out = self.tool.run(goal="Clean up webshop")
        for word in ("route", "proof", "checks"):
            with self.subTest(field=word):
                self.assertIn(word, out)

    def test_a_partial_frame_names_only_what_is_missing(self):
        out = self.tool.run(goal="x", route="r", proof="p")
        self.assertIn("checks", out)
        self.assertNotIn("route (", out)

    def test_the_full_frame_is_accepted(self):
        out = self.tool.run(goal="Clean up webshop", **FRAME)
        self.assertFalse(out.startswith("error:"), out)
        self.assertEqual(self.goals.current("s1").proof, FRAME["proof"])

    def test_it_says_why_rather_than_only_what(self):
        """ "Missing: proof" is a form to fill in."""
        self.assertIn(
            "you do not yet know what is being asked",
            self.tool.run(goal="x"),
        )


class TheOtherShapesStillWork(_Fresh):
    """Three of this tool's four shapes would have become illegal if the
    requirement had gone in the schema."""

    def test_reading_takes_no_arguments(self):
        self.tool.run(goal="x", **FRAME)
        self.assertIn("the goal is", self.tool.run())

    def test_marking_done_needs_no_frame(self):
        self.tool.run(goal="x", **FRAME)
        out = self.tool.run(done=True, evidence="the tests ran")
        self.assertIn("done", out)

    def test_filling_one_field_afterwards_works(self):
        self.tool.run(goal="x", **FRAME)
        out = self.tool.run(risks="the writer may drop frames")
        self.assertFalse(out.startswith("error:"), out)
        self.assertEqual(
            self.goals.current("s1").risks, "the writer may drop frames"
        )

    def test_a_goal_the_user_typed_is_never_refused(self):
        """The requirement is on the MODEL."""
        g = self.goals.set_goal("s1", "a goal I typed")
        self.assertEqual(g.text, "a goal I typed")


class RisksAndRulesStayOptional(_Fresh):
    """A required field with nothing real to put in it gets filler, and the
    block's own guidance says a plan written to look busy is worse than none.
    """

    def test_they_are_not_required(self):
        out = self.tool.run(goal="x", **FRAME)
        self.assertFalse(out.startswith("error:"))

    def test_they_are_offered_rather_than_demanded(self):
        out = self.tool.run(goal="x", **FRAME)
        self.assertIn("worth a thought", out)
        self.assertIn("risks", out)

    def test_nothing_is_offered_once_they_are_set(self):
        # The control. An offer that repeats after it is answered is a
        # nag, and a nag is what people stop reading.
        out = self.tool.run(goal="x", risks="r", rules=["a rule"], **FRAME)
        self.assertNotIn("worth a thought", out)


if __name__ == "__main__":
    unittest.main()
