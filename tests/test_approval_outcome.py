from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools import permissions as P  # noqa: E402


class OnlyAnExplicitYesRuns(unittest.TestCase):
    def test_every_approval_is_a_yes(self):
        for c in ("once", "session", "always", "session_tool", "always_tool"):
            with self.subTest(c=c):
                self.assertTrue(P.approved(c))

    def test_a_denial_is_not(self):
        self.assertFalse(P.approved("deny"))

    def test_an_unanswered_prompt_is_not(self):
        self.assertFalse(P.approved(P.UNANSWERED))

    def test_and_neither_is_anything_else(self):
        for c in ("", "yes", "y", "approve", "None", None, 0):
            with self.subTest(c=c):
                self.assertFalse(P.approved(c))


class TheMessageSaysWhichHappened(unittest.TestCase):
    def test_a_real_denial_says_the_user_decided(self):
        said = P.refusal_message("deny")
        self.assertIn("denied", said.lower())

    def test_an_unanswered_prompt_does_not(self):
        said = P.refusal_message(P.UNANSWERED)
        self.assertNotIn("denied", said.lower())

    def test_it_says_nobody_answered(self):
        said = P.refusal_message(P.UNANSWERED)
        self.assertTrue(
            "not answered" in said.lower() or "nobody" in said.lower(), said
        )

    def test_both_are_blocked(self):
        for c in ("deny", P.UNANSWERED):
            with self.subTest(c=c):
                self.assertTrue(P.refusal_message(c).startswith("BLOCKED"))

    def test_an_unknown_choice_is_treated_as_unanswered(self):
        self.assertEqual(
            P.refusal_message("nonsense"), P.refusal_message(P.UNANSWERED)
        )


class NothingUnansweredIsRemembered(unittest.TestCase):
    def setUp(self):
        self.a = P.Approvals()

    def test_it_is_not_recorded_as_a_tool_approval(self):
        self.a.record_tool("write_file", "x", P.UNANSWERED)
        self.assertFalse(self.a.check_tool("write_file", "x"))

    def test_it_is_not_recorded_as_a_command_approval(self):
        before = set(self.a.permanent)
        self.a.record("rm -rf x", P.UNANSWERED)
        self.assertEqual(set(self.a.permanent), before)


class TheShellPathFailsClosed(unittest.TestCase):
    """The one that would have been a fail-open."""

    def _run_with(self, choice):
        from yvsai.tools.builtin import Command

        c = Command()
        c.approval_hook = lambda *a, **k: choice
        return c.run(command="echo ran-anyway", timeout=10)

    def test_an_unanswered_prompt_does_not_run_it(self):
        out = self._run_with(P.UNANSWERED)
        self.assertNotIn("ran-anyway", out)
        self.assertIn("BLOCKED", out)

    def test_a_denial_does_not_run_it(self):
        out = self._run_with("deny")
        self.assertNotIn("ran-anyway", out)

    def test_garbage_does_not_run_it(self):
        out = self._run_with("sure why not")
        self.assertNotIn("ran-anyway", out)

    def test_an_approval_does(self):
        self.assertIn("ran-anyway", self._run_with("once"))


class ATimeoutIsUnanswered(unittest.TestCase):
    def test_the_modal_says_so(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        with tempfile.TemporaryDirectory() as d:
            with create_pipe_input() as pipe:
                with create_app_session(input=pipe, output=DummyOutput()):
                    sc = Screen(
                        theme.get(theme.DEFAULT),
                        str(Path(d) / "history"),
                        Transcript(),
                    )
                    got = sc.ask_approval("Write(x)", "d", timeout=0.05)
        self.assertEqual(got, P.UNANSWERED)


if __name__ == "__main__":
    unittest.main()
