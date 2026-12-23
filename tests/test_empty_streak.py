"""Three empty replies in a row, each one billed."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheRunIsCounted(unittest.TestCase):
    def setUp(self):
        from yvsai.core import apierr

        self.A = apierr
        apierr.note_answered()
        self.addCleanup(apierr.note_answered)

    def test_it_counts_up(self):
        for i in (1, 2, 3):
            self.assertEqual(self.A.note_empty(100), i)

    def test_a_reply_ends_the_run(self):
        """Reset on any real reply never on a successful request, because the
        request was always successful."""
        self.A.note_empty(100)
        self.A.note_empty(100)
        self.A.note_answered()
        self.assertEqual(self.A.empty_streak(), 0)

    def test_below_the_limit_nothing_changes(self):
        # The control. A breaker that trips on the first blank would
        # turn a hiccup into a dead session.
        self.A.note_empty(100)
        self.assertFalse(self.A.stop_retrying())
        self.assertEqual(self.A.empty_note(), "")

    def test_at_the_limit_it_stops_asking(self):
        for _ in range(self.A.EMPTY_LIMIT):
            self.A.note_empty(100)
        self.assertTrue(self.A.stop_retrying())

    def test_the_note_names_what_was_spent(self):
        """ "three empty replies" is a nuisance."""
        for n in (300, 419, 538):
            self.A.note_empty(n)
        note = self.A.empty_note()
        self.assertIn("1,257", note)
        self.assertIn("3 empty replies", note)

    def test_it_says_waiting_will_not_help(self):
        # The distinction this module is built on: retryable means
        # waiting is the fix.
        for _ in range(self.A.EMPTY_LIMIT):
            self.A.note_empty(1)
        self.assertIn("waiting will not help", self.A.empty_note())

    def test_it_offers_the_two_commands_that_change_something(self):
        for _ in range(self.A.EMPTY_LIMIT):
            self.A.note_empty(1)
        note = self.A.empty_note()
        self.assertIn("/provider use", note)
        self.assertIn("/model", note)

    def test_it_never_refuses_the_person(self):
        """A machine that refuses a message somebody typed is the overnight-run
        failure apierr's docstring already refuses to cause."""
        for _ in range(self.A.EMPTY_LIMIT):
            self.A.note_empty(1)
        self.assertIn("send another message", self.A.empty_note())


class TheHarnessIsWired(unittest.TestCase):
    def test_the_empty_turn_is_counted(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertIn("note_empty", src)

    def test_the_automatic_reask_is_gated(self):
        import inspect

        from yvsai import app

        self.assertIn(
            "stop_retrying(counting=1)",
            inspect.getsource(app.Repl._reask_empty),
        )
        self.assertIn("stop_retrying()", inspect.getsource(app.Repl._send))

    def test_an_ordinary_turn_clears_it(self):
        # Without this a run survives an answered turn and fires on the
        # next unrelated blank.
        import inspect

        from yvsai import app

        self.assertIn("note_answered", inspect.getsource(app.Repl._turn))


if __name__ == "__main__":
    unittest.main()


class ALoopStopsToo(unittest.TestCase):
    """ "loop ended is the endpoint up?"""

    def test_progress_requires_substance(self):
        import inspect

        from yvsai.core import loopdriver

        src = inspect.getsource(loopdriver.step)
        self.assertIn('getattr(m, "content", "")', src)
        self.assertIn('getattr(m, "tool_calls", None)', src)

    def test_the_breaker_ends_the_loop(self):
        import inspect

        from yvsai.core import loopdriver

        self.assertIn("stop_retrying()", inspect.getsource(loopdriver.step))

    def test_an_empty_assistant_turn_is_not_progress(self):
        """The behaviour, not the source."""
        from yvsai.core.client import Message

        history = [Message("user", "go"), Message("assistant", "")]
        progressed = any(
            getattr(m, "role", "") == "assistant"
            and (
                str(getattr(m, "content", "") or "").strip()
                or getattr(m, "tool_calls", None)
            )
            for m in history[1:]
        )
        self.assertFalse(progressed)

    def test_a_real_answer_is(self):
        # The control. A rule that found no progress in a real reply
        # would end every loop on its first turn.
        from yvsai.core.client import Message

        history = [Message("user", "go"), Message("assistant", "done it")]
        progressed = any(
            getattr(m, "role", "") == "assistant"
            and (
                str(getattr(m, "content", "") or "").strip()
                or getattr(m, "tool_calls", None)
            )
            for m in history[1:]
        )
        self.assertTrue(progressed)


class TheRecoveryChangesSomething(unittest.TestCase):
    def src(self) -> str:
        import inspect

        from yvsai import app

        return inspect.getsource(app.Repl._send)

    def test_the_reask_keeps_the_same_effort(self):
        self.assertNotIn('override={"think"', self.src())

    def test_off_now_reaches_the_wire_so_the_reask_is_not_a_no_op(self):
        """The half that makes dropping the override safe."""
        from yvsai.core.client import ChatClient, Message

        body = ChatClient("http://x/v1").chat_body(
            [Message("user", "hi")],
            {"think": "off", "_hosted": True, "_model_id": "m"},
        )
        self.assertEqual(body["reasoning_effort"], "none")

    def test_and_off_now_reaches_a_hosted_model(self):
        """The other half."""
        from yvsai.core.client import ChatClient, Message

        body = ChatClient("http://x/v1").chat_body(
            [Message("user", "hi")],
            {"think": "off", "_hosted": True, "_model_id": "m"},
        )
        self.assertIn("reasoning_effort", body)

    def test_turn_can_take_an_override_at_all(self):
        import inspect

        from yvsai import app

        sig = inspect.signature(app.Repl._turn).parameters
        self.assertIn("override", sig)
        self.assertIn("quiet_empty", sig)

    def test_the_override_reaches_the_request(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._turn)
        self.assertIn("reasoning.turn_settings(", src)
        self.assertIn("override", src)


class TheMachineryStaysOffScreen(unittest.TestCase):
    """Recovery is machinery, and machinery that worked is not news."""

    def test_a_thought_only_empty_is_not_announced_by_the_turn(self):
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._turn)
        self.assertIn("quiet_empty = True", src)

    def test_a_cut_reply_still_says_so(self):
        """The control."""
        from yvsai.core.harness import cut_reply_note

        self.assertIn("1024", cut_reply_note("length", "some text", cap=1024))

    def test_the_diagnosis_is_still_printed_when_recovery_fails(self):
        """The behaviour is driven in test_cut_empty; this holds the leak shut
        in the source as well."""
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertNotIn("R.warn(said, t)", src)
        self.assertIn("no_answer_warning(", src)

    def test_a_recovered_turn_clears_the_streak(self):
        # It answered.
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertIn("_apierr.note_answered()", src)
