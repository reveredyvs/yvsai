"""The question card, driven through the real key bindings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.ask import normalise  # noqa: E402
from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class _Modal(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.interrupted = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.interrupted.append(1),
        )
        self.screen.busy = True

    def _open(self, multi=False, n=2):
        q = normalise(
            {
                "question": "Where should it go?",
                "header": "Storage",
                "multi": multi,
                "options": [
                    {"label": f"opt{i}", "description": f"why {i}"}
                    for i in range(n)
                ],
            }
        )
        # A list, because that is what the modal holds now
        self.screen._open_ask([q])
        return q

    def card(self) -> str:
        return "".join(t for _s, t in self.screen._ask_fragments())

    def _press(self, key):
        from prompt_toolkit.keys import Keys

        keymap = {
            "up": Keys.Up,
            "down": Keys.Down,
            "enter": Keys.ControlM,
            "escape": Keys.Escape,
            "space": " ",
        }
        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((keymap[key],)) if b.filter()
        ]
        self.assertTrue(matches, f"nothing bound to {key}")
        # prompt_toolkit's own rule, not an approximation of it: eager
        # bindings take priority over the rest, and among those the
        # last registered wins.
        eager = [b for b in matches if b.eager()]
        if eager:
            matches = eager

        class _Event:
            app = self.screen.app
            current_buffer = self.screen._ask_buf

        matches[-1].call(_Event())


class MovingAndChoosing(_Modal):
    def test_down_moves_the_cursor(self):
        self._open()
        self._press("down")
        self.assertEqual(self.screen._ask_index, 1)

    def test_it_wraps_round(self):
        self._open(n=2)  # two options plus Other = three rows
        for _ in range(3):
            self._press("down")
        self.assertEqual(self.screen._ask_index, 0)

    def test_on_a_single_choice_moving_is_choosing(self):
        # A confirm keystroke on a one-answer question is a step that
        # exists only to be forgotten.
        self._open()
        self._press("down")
        self.assertEqual(self.screen._ask_picked, {1})

    def test_on_multi_moving_does_not_tick(self):
        self._open(multi=True)
        self._press("down")
        self.assertEqual(self.screen._ask_picked, set())

    def test_space_ticks_on_multi(self):
        self._open(multi=True)
        self._press("space")
        self.assertEqual(self.screen._ask_picked, {0})

    def test_space_ticks_off_again(self):
        self._open(multi=True)
        self._press("space")
        self._press("space")
        self.assertEqual(self.screen._ask_picked, set())

    def test_space_is_a_space_on_a_single_choice(self):
        # Eating it there would silently drop word breaks from the
        # note.
        self._open()
        self.screen._ask_buf.text = "a"
        self.screen._ask_buf.cursor_position = 1
        self._press("space")
        self.assertEqual(self.screen._ask_buf.text, "a ")


class Answering(_Modal):
    def test_enter_returns_the_choice(self):
        self._open()
        self._press("enter")
        chosen, note = self.screen._ask_answer[0]
        self.assertEqual(chosen, ["opt0"])
        self.assertIsNone(self.screen._ask)

    def test_a_note_rides_along(self):
        self._open()
        self.screen._ask_buf.text = "but only for the parser"
        self._press("enter")
        chosen, note = self.screen._ask_answer[0]
        self.assertEqual(chosen, ["opt0"])
        self.assertIn("parser", note)

    def test_other_returns_the_text_not_the_word(self):
        q = self._open()
        self.screen._ask_index = len(q.rows()) - 1
        self.screen._ask_picked = {self.screen._ask_index}
        self.screen._ask_buf.text = "neither — use a socket"
        self._press("enter")
        chosen, note = self.screen._ask_answer[0]
        self.assertEqual(chosen, [])
        self.assertIn("socket", note)

    def test_several_on_multi(self):
        self._open(multi=True, n=3)
        self._press("space")
        self._press("down")
        self._press("space")
        self._press("enter")
        chosen, _ = self.screen._ask_answer[0]
        self.assertEqual(chosen, ["opt0", "opt1"])

    def test_escape_skips_without_answering(self):
        self._open()
        self._press("escape")
        self.assertEqual(self.screen._ask_answer, [([], "")])
        self.assertIsNone(self.screen._ask)

    def test_escape_stops_the_turn_behind_the_card(self):
        self._open()
        self._press("escape")
        self.assertEqual(self.interrupted, [1])


class TheCardRenders(_Modal):
    def _text(self):
        return "".join(t for _s, t in self.screen._ask_fragments())

    def test_it_shows_the_question(self):
        self._open()
        self.assertIn("Where should it go?", self._text())

    def test_and_the_header(self):
        self._open()
        self.assertIn("Storage", self._text())

    def test_and_every_option_with_its_description(self):
        self._open()
        text = self._text()
        self.assertIn("opt0", text)
        # A description reads as a sentence since the kit's look.
        self.assertIn("Why 0", text)

    def test_other_is_always_offered(self):
        self._open()
        self.assertIn("Other", self._text())

    def test_the_height_is_exact_not_a_range(self):
        # A range collapses to its minimum whenever the layout has no
        # spare rows, which is when the answers fall off the bottom.
        self._open()
        self.assertIsInstance(self.screen._ask_height(), int)
        self.assertGreater(self.screen._ask_height(), 5)

    def test_no_question_means_no_card(self):
        self.screen._ask = None
        self.assertEqual(self.screen._ask_fragments(), [])
        self.assertEqual(self.screen._ask_height(), 0)


if __name__ == "__main__":
    unittest.main()


class SeveralQuestionsInOneCard(_Modal):
    """Tabs, and a review before it sends."""

    def _open_many(self, n=3, multi=False):
        from yvsai.core.ask import normalise_all

        qs = normalise_all(
            {
                "questions": [
                    {
                        "question": f"Question number {i}?",
                        "header": f"H{i}",
                        "multi": multi,
                        "options": [{"label": f"q{i}a"}, {"label": f"q{i}b"}],
                    }
                    for i in range(n)
                ]
            }
        )
        self.screen._open_ask(qs)
        return qs

    def _tab(self, delta=1):
        self.screen._ask_tab(delta)

    def test_it_starts_on_the_first_question(self):
        self._open_many()
        self.assertEqual(self.screen._ask_at, 0)
        self.assertIn("Question number 0?", self.card())

    def test_tab_moves_to_the_next(self):
        self._open_many()
        self._tab(1)
        self.assertEqual(self.screen._ask_at, 1)
        self.assertIn("Question number 1?", self.card())

    def test_the_strip_names_every_question(self):
        self._open_many()
        card = self.card()
        for h in ("H0", "H1", "H2"):
            self.assertIn(h, card)

    def test_an_answer_survives_leaving_and_coming_back(self):
        self._open_many()
        self.screen._ask_move(1)
        picked = set(self.screen._ask_picked)
        self._tab(1)
        self._tab(-1)
        self.assertEqual(self.screen._ask_picked, picked)
        self.assertEqual(self.screen._ask_index, 1)

    def test_a_note_stays_with_its_own_question(self):
        self._open_many()
        self.screen._ask_buf.text = "only for the parser"
        self._tab(1)
        self.assertEqual(self.screen._ask_buf.text, "")
        self._tab(-1)
        self.assertEqual(self.screen._ask_buf.text, "only for the parser")

    def test_past_the_last_question_is_the_review(self):
        self._open_many(n=2)
        self._tab(1)
        self._tab(1)
        self.assertTrue(self.screen._ask_reviewing())

    def test_the_review_shows_every_answer(self):
        self._open_many(n=2)
        self.screen._ask_move(1)
        self._tab(1)
        self._tab(1)
        card = self.card()
        self.assertIn("H0", card)
        self.assertIn("q0b", card)

    def test_the_review_says_which_are_still_blank(self):
        # Silence about an unanswered question reads as agreement, and
        # the review is the last place to notice before it sends.
        self._open_many(n=2, multi=True)
        card = None
        self._tab(1)
        self._tab(1)
        card = self.card()
        self.assertIn("H1", card)
        self.assertRegex(card.lower(), r"not answered|no answer|—")

    def test_enter_walks_the_tabs_and_sends_from_the_review(self):
        self._open_many(n=2)
        self.screen._ask_move(1)  # pick q0b
        self.screen._ask_confirm()  # -> question 2, not sent
        self.assertIsNotNone(self.screen._ask, "it sent from tab one")
        self.screen._ask_confirm()  # -> review
        self.assertTrue(self.screen._ask_reviewing())
        self.screen._ask_confirm()  # -> sent
        answers = self.screen._ask_answer
        self.assertEqual(len(answers), 2)
        self.assertEqual(answers[0][0], ["q0b"])

    def test_a_single_question_grows_no_tabs(self):
        # The ordinary case has to stay the ordinary case: one question
        # is one card, with nothing to move between.
        self._open()
        self.assertFalse(self.screen._ask_reviewing())
        self._tab(1)
        self.assertEqual(self.screen._ask_at, 0)

    def test_the_height_matches_what_it_draws(self):
        for n in (1, 2, 4):
            for at in range(1 if n == 1 else n + 1):
                self._open_many(n=n)
                self.screen._ask_at = at
                with self.subTest(n=n, at=at):
                    drawn = self.card().count("\n")
                    self.assertEqual(
                        drawn + self.screen._ask_tail_rows(),
                        self.screen._ask_height(),
                    )

    def test_nothing_runs_past_the_edge(self):
        from rich.cells import cell_len

        self._open_many(n=4)
        for cols in (40, 60, 80, 120):
            self.screen.width = lambda c=cols: c
            for at in range(5):
                self.screen._ask_at = at
                self.screen._load_tab()
                with self.subTest(cols=cols, at=at):
                    for line in self.card().splitlines():
                        self.assertLessEqual(cell_len(line), cols)

    def test_a_tab_you_never_opened_answers_nothing(self):
        self._open_many(n=3)
        chosen, _note = self.screen._ask_answers()[2]
        self.assertEqual(chosen, [], "an unopened tab answered itself")

    def test_the_one_in_front_of_you_still_has_a_default(self):
        # The control. On the tab you are actually on, the highlighted
        # option is the answer.
        self._open_many(n=3)
        chosen, _note = self.screen._ask_answers()[0]
        self.assertEqual(chosen, ["q0a"])

    def test_opening_a_tab_is_enough_to_answer_it(self):
        # You looked at it and moved on: the default stands, the same
        # as it does for the first one.
        self._open_many(n=3)
        self._tab(1)
        self._tab(1)
        chosen, _note = self.screen._ask_answers()[1]
        self.assertEqual(chosen, ["q1a"])

    def test_a_single_question_is_unaffected(self):
        self._open()
        chosen, _note = self.screen._ask_answers()[0]
        self.assertEqual(chosen, ["opt0"])


class TheOverflowQuestionStillWorks(_Modal):
    """The one caller that is not the ask_user tool."""

    def test_it_asks_and_gets_a_pair_back(self):
        from yvsai.core.ask import Option, Question

        q = Question(
            question="This turn will not fit. What should happen?",
            header="Context",
            options=[Option("compact"), Option("stop")],
        )
        self.screen._open_ask([q])
        self.screen._ask_confirm()
        answers = self.screen._ask_answer
        self.assertEqual(len(answers), 1)
        chosen, note = answers[0]
        self.assertEqual(chosen, ["compact"])
        self.assertEqual(note, "")


class ABoxToWriteIn(_Modal):
    """A text question has no rows to move through."""

    def _open_text(self, before=0):
        from yvsai.core.ask import normalise_all

        spec = [
            {
                "question": f"pick {i}?",
                "header": f"P{i}",
                "options": [{"label": f"a{i}"}, {"label": f"b{i}"}],
            }
            for i in range(before)
        ]
        spec.append(
            {
                "question": "What should the fold marker say?",
                "header": "Wording",
                "kind": "text",
            }
        )
        qs = normalise_all({"questions": spec})
        self.screen._open_ask(qs)
        self.screen._ask_at = before
        self.screen._load_tab()
        return qs

    def test_it_draws_no_options(self):
        self._open_text()
        card = self.card()
        self.assertIn("What should the fold marker say?", card)
        self.assertNotIn("Other", card)
        self.assertNotIn("❯", card.split("\n", 1)[1])

    def test_what_you_type_is_the_answer(self):
        self._open_text()
        self.screen._ask_buf.text = "call it the grey fog"
        chosen, note = self.screen._ask_answers()[0]
        self.assertEqual(chosen, [])
        self.assertEqual(note, "call it the grey fog")

    def test_moving_does_nothing_and_does_not_raise(self):
        # There is no list to move through, and a keystroke that
        # quietly errors on a render path costs the whole modal.
        self._open_text()
        self.screen._ask_move(1)
        self.screen._ask_toggle()
        self.assertEqual(self.screen._ask_index, 0)

    def test_space_is_a_space(self):
        # It has to be: this is the field the answer is typed into.
        self._open_text()
        self._press("space")
        self.assertEqual(self.screen._ask_buf.text, " ")

    def test_the_write_in_row_is_the_prompt(self):
        self._open_text()
        row = "".join(t for _s, t in self.screen._ask_writein_fragments())
        self.assertTrue(row.startswith("│ ❯ "), row)

    def test_an_unopened_text_tab_answers_nothing(self):
        # An empty box is not an answer, and a tab never opened is not
        # even an empty box.
        self._open_text(before=2)
        self.screen._ask_at = 0
        self.screen._load_tab()
        chosen, note = self.screen._ask_answers()[2]
        self.assertEqual((chosen, note), ([], ""))

    def test_the_height_matches_what_it_draws(self):
        for before in (0, 2):
            self._open_text(before=before)
            with self.subTest(before=before):
                # Body plus the write-in row, the key line and
                # the floor, each its own window inside the
                # height.
                self.assertEqual(
                    self.card().count("\n") + self.screen._ask_tail_rows(),
                    self.screen._ask_height(),
                )

    def test_kinds_mix_in_one_card(self):
        qs = self._open_text(before=2)
        self.assertEqual([q.kind for q in qs], ["one", "one", "text"])
        self.screen._ask_at = 0
        self.screen._load_tab()
        self.assertIn("❯ a0", self.card())

    def test_the_review_shows_typed_text_as_the_answer(self):
        """A text question answered by typing read as unanswered."""
        self._open_text(before=1)
        # _open_text leaves us on the text tab already.
        self.screen._ask_buf.text = "keep the words, drop the gradient"
        self.screen._ask_tab(1)
        self.assertTrue(self.screen._ask_reviewing())
        card = self.card()
        self.assertIn("keep the words", card)
        self.assertNotIn("not answered", card.split("Wording")[-1][:60])


class TheCardAfterTheRenderingPass(_Modal):
    def _three(self):
        from yvsai.core.ask import normalise

        qs = [
            normalise(
                {
                    "question": f"q{i}?",
                    "header": h,
                    "options": [{"label": "a"}, {"label": "b"}],
                }
            )
            for i, h in enumerate(("Storage", "Surfaces", "Name"))
        ]
        self.screen._open_ask(qs)
        return qs

    def _arrow(self, name):
        from prompt_toolkit.keys import Keys

        key = {"left": Keys.Left, "right": Keys.Right}[name]
        kb = self.screen.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(matches, f"nothing bound to {name} on the card")
        eager = [b for b in matches if b.eager()]
        if eager:
            matches = eager

        class _Event:
            app = self.screen.app
            current_buffer = self.screen._ask_buf

        matches[-1].call(_Event())

    def test_right_and_left_switch_questions(self):
        self._three()
        self._arrow("right")
        self.assertEqual(self.screen._ask_at, 1)
        self._arrow("left")
        self.assertEqual(self.screen._ask_at, 0)

    def test_there_is_no_hint_row_of_its_own(self):
        self.assertFalse(hasattr(self.screen, "_ask_hint"))

    def test_the_write_in_row_is_inside_the_frame(self):
        from yvsai.core.ask import normalise

        q = normalise({"question": "What name?", "kind": "text"})
        self.screen._open_ask([q])
        self.screen._ask_buf.text = "ui-rendering"
        body = self.card()
        self.assertNotIn("└", body)  # the floor is its own row now
        writein = "".join(t for _s, t in self.screen._ask_writein_fragments())
        self.assertTrue(writein.startswith("│ ❯ "), writein)
        self.assertTrue(writein.rstrip().endswith("│"), writein)
        floor = "".join(t for _s, t in self.screen._ask_floor_fragments())
        self.assertTrue(floor.startswith("└"), floor)

    def test_recommended_is_not_said_twice(self):
        from yvsai.core.ask import normalise

        q = normalise(
            {
                "question": "Which?",
                "options": [
                    {"label": "SQLite (recommended)", "suggested": True},
                    {"label": "JSONL"},
                ],
            }
        )
        self.screen._open_ask([q])
        self.assertNotIn("suggested", self.card())

    def test_a_marked_option_is_still_marked(self):
        from yvsai.core.ask import normalise

        q = normalise(
            {
                "question": "Which?",
                "options": [
                    {"label": "SQLite", "suggested": True},
                    {"label": "JSONL"},
                ],
            }
        )
        self.screen._open_ask([q])
        self.assertIn("suggested", self.card())

    def _rule(self):
        return "".join(t for _s, t in self.screen._opening_rule(100))

    def test_the_opening_rule_names_the_question(self):
        self._three()
        self.screen._spin_word = "Ask…"
        self.screen._ask_at = 1
        rule = self._rule()
        self.assertIn("question 2 of 3 · Surfaces", rule)
        self.assertNotIn("Ask", rule)
        self.assertNotIn("↓", rule)

    def test_one_question_names_its_topic(self):
        from yvsai.core.ask import normalise

        q = normalise(
            {
                "question": "Where?",
                "header": "Storage",
                "options": [{"label": "a"}, {"label": "b"}],
            }
        )
        self.screen._open_ask([q])
        self.assertIn("question · Storage", self._rule())

    def test_the_approval_rule_names_the_tool(self):
        from yvsai.ui import render

        self.addCleanup(setattr, render, "_live", render._live)
        render._live = {"verb": "Bash"}
        self.screen._appr = {"command": "ls", "description": "", "asker": None}
        self.assertIn("approve · Bash", self._rule())
