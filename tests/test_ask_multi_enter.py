"""Enter answers the question in front of you and moves on."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.ask import Option, Question  # noqa: E402


class _Card(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        import tempfile

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_submit=lambda _t: None,
        )

    def _arm(self, n: int):
        qs = [
            Question(
                question=f"question {i}",
                options=[Option(f"a{i}"), Option(f"b{i}")],
            )
            for i in range(n)
        ]
        self.screen._ask = qs
        self.screen._ask_saved = [
            {"index": 0, "picked": set(), "note": ""} for _ in qs
        ]
        self.screen._ask_at = 0
        self.screen._ask_index = 0
        self.screen._ask_picked = set()
        self.screen._ask_event.clear()
        return qs


class OneQuestionSendsOnEnter(_Card):
    def test_it_resolves(self):
        self._arm(1)
        self.screen._ask_confirm()
        self.assertIsNone(self.screen._ask, "it did not send")
        self.assertTrue(self.screen._ask_event.is_set())


class SeveralQuestionsAdvance(_Card):
    def test_enter_moves_to_the_next_question(self):
        self._arm(3)
        self.screen._ask_confirm()
        self.assertEqual(self.screen._ask_at, 1)
        self.assertIsNotNone(self.screen._ask, "it sent instead of advancing")

    def test_and_again(self):
        self._arm(3)
        self.screen._ask_confirm()
        self.screen._ask_confirm()
        self.assertEqual(self.screen._ask_at, 2)
        self.assertIsNotNone(self.screen._ask)

    def test_the_last_one_lands_on_the_review(self):
        qs = self._arm(3)
        for _ in range(3):
            self.screen._ask_confirm()
        self.assertTrue(self.screen._ask_reviewing())
        self.assertIsNotNone(self.screen._ask, "the review must be shown")
        self.assertEqual(self.screen._ask_at, len(qs))

    def test_enter_on_the_review_sends_everything(self):
        self._arm(3)
        for _ in range(4):
            self.screen._ask_confirm()
        self.assertIsNone(self.screen._ask)
        self.assertTrue(self.screen._ask_event.is_set())

    def test_every_answer_survives_the_walk(self):
        """The point of advancing: nothing is discarded on the way."""
        self._arm(3)
        for _ in range(3):
            self.screen._ask_picked = {1}  # pick "b" on each
            self.screen._ask_confirm()
        answers = self.screen._ask_answers()
        self.assertEqual(len(answers), 3)
        for i, (chosen, _note) in enumerate(answers):
            self.assertEqual(
                chosen, [f"b{i}"], f"question {i} lost its answer"
            )


class TheStatusLineSaysWhatEnterDoes(_Card):
    """The keymap declares the key once as `next · send`, which is what `?`
    lists."""

    def _enter_word(self) -> str:
        self.screen.width = lambda: 200  # wide enough for every key
        text = "".join(t for _s, t in self.screen._status_line())
        self.assertIn("  Enter ", text)
        after = text.split("  Enter ", 1)[1]
        return after.split("  ", 1)[0].strip()

    def test_one_question_says_send(self):
        self._arm(1)
        self.assertEqual(self._enter_word(), "to send")

    def test_several_say_next(self):
        self._arm(3)
        self.assertEqual(self._enter_word(), "for the next question")

    def test_the_review_says_send_all(self):
        self._arm(3)
        self.screen._ask_at = 3
        self.assertEqual(self._enter_word(), "to send all")


if __name__ == "__main__":
    unittest.main()
