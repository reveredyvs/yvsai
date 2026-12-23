"""The model asking you something, with options rather than prose."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.ask import (  # noqa: E402
    MAX_OPTIONS,
    OTHER,
    Question,
    format_answer,
    normalise,
)


class AQuestionHasToBeAnswerable(unittest.TestCase):
    def test_a_plain_question_with_options(self):
        q = normalise(
            {"question": "Which?", "options": [{"label": "a"}, {"label": "b"}]}
        )
        self.assertIsInstance(q, Question)
        self.assertEqual([o.label for o in q.options], ["a", "b"])

    def test_the_header_is_kept(self):
        q = normalise(
            {
                "question": "Which?",
                "header": "Storage",
                "options": [{"label": "a"}, {"label": "b"}],
            }
        )
        self.assertEqual(q.header, "Storage")

    def test_descriptions_survive(self):
        q = normalise(
            {
                "question": "Which?",
                "options": [
                    {"label": "a", "description": "the fast one"},
                    {"label": "b"},
                ],
            }
        )
        self.assertEqual(q.options[0].description, "the fast one")

    def test_a_bare_string_option_works(self):
        # A model will send ["yes", "no"] sooner or later.
        q = normalise({"question": "Which?", "options": ["yes", "no"]})
        self.assertEqual([o.label for o in q.options], ["yes", "no"])

    def test_one_option_is_not_a_question(self):
        self.assertIsInstance(
            normalise({"question": "Which?", "options": [{"label": "a"}]}), str
        )

    def test_no_options_is_not_a_question(self):
        self.assertIsInstance(normalise({"question": "Which?"}), str)

    def test_no_question_is_refused(self):
        self.assertIsInstance(
            normalise({"options": [{"label": "a"}, {"label": "b"}]}), str
        )

    def test_too_many_options_is_refused_not_truncated(self):
        # Silently dropping the fifth would ask a different question
        # than the one the model composed.
        out = normalise(
            {
                "question": "Which?",
                "options": [{"label": str(i)} for i in range(MAX_OPTIONS + 1)],
            }
        )
        self.assertIsInstance(out, str)
        self.assertIn(str(MAX_OPTIONS), out)

    def test_duplicate_labels_are_refused(self):
        out = normalise(
            {"question": "Which?", "options": [{"label": "a"}, {"label": "a"}]}
        )
        self.assertIsInstance(out, str)


class FreeTextIsAlwaysThere(unittest.TestCase):
    def test_other_is_appended(self):
        q = normalise({"question": "Which?", "options": ["a", "b"]})
        self.assertEqual(q.rows()[-1].label, OTHER)

    def test_even_when_the_model_did_not_offer_it(self):
        # The model that wrote the options has already decided the
        # shape of the answer. This is the escape from its framing.
        q = normalise({"question": "Which?", "options": ["a", "b", "c", "d"]})
        self.assertIn(OTHER, [o.label for o in q.rows()])

    def test_it_is_not_counted_against_the_limit(self):
        q = normalise(
            {
                "question": "Which?",
                "options": [{"label": str(i)} for i in range(MAX_OPTIONS)],
            }
        )
        self.assertIsInstance(q, Question)
        self.assertEqual(len(q.rows()), MAX_OPTIONS + 1)


class TheAnswerCarriesEverything(unittest.TestCase):
    def setUp(self):
        self.q = normalise(
            {
                "question": "Where should it go?",
                "header": "Storage",
                "options": [{"label": "on disk"}, {"label": "in memory"}],
            }
        )

    def test_a_single_choice(self):
        out = format_answer(self.q, ["on disk"], "")
        self.assertIn("on disk", out)

    def test_several_when_multi(self):
        out = format_answer(self.q, ["on disk", "in memory"], "")
        self.assertIn("on disk", out)
        self.assertIn("in memory", out)

    def test_notes_ride_along(self):
        # "That one, but only for the parser" is the answer people
        # give.
        out = format_answer(self.q, ["on disk"], "but only for the parser")
        self.assertIn("only for the parser", out)

    def test_free_text_alone_is_a_valid_answer(self):
        out = format_answer(self.q, [], "neither — use a socket")
        self.assertIn("use a socket", out)

    def test_it_restates_what_was_asked(self):
        # The reply is read many turns later, when the question has
        # scrolled away and "on disk" alone means nothing.
        self.assertIn(
            "Where should it go?", format_answer(self.q, ["on disk"], "")
        )

    def test_answering_nothing_says_so(self):
        out = format_answer(self.q, [], "")
        self.assertTrue(out.strip())
        self.assertIn("no answer", out.lower())


class NobodyIsThereForAChild(unittest.TestCase):
    def test_the_tool_is_withheld_below_the_root(self):
        from yvsai.tools.ask import ask_tools

        self.assertTrue(ask_tools(0))
        self.assertEqual(ask_tools(1), [])
        self.assertEqual(ask_tools(2), [])

    def test_its_description_says_the_user_answers(self):
        from yvsai.tools.ask import ask_tools

        d = ask_tools(0)[0].description.lower()
        self.assertIn("user", d)

    def test_every_parameter_is_described(self):
        from yvsai.tools.ask import ask_tools

        props = ask_tools(0)[0].parameters["properties"]
        for name, spec in props.items():
            with self.subTest(name=name):
                self.assertTrue(spec.get("description"), name)


if __name__ == "__main__":
    unittest.main()


class SeveralQuestionsAtOnce(unittest.TestCase):
    """One call, up to four decisions."""

    def many(self, n=3, **kw):
        from yvsai.core.ask import normalise_all

        return normalise_all(
            {
                "questions": [
                    {
                        "question": f"question {i}?",
                        "header": f"H{i}",
                        "options": [{"label": "a"}, {"label": "b"}],
                    }
                    for i in range(n)
                ],
                **kw,
            }
        )

    def test_several_questions_come_back_in_order(self):
        qs = self.many(3)
        self.assertEqual(len(qs), 3)
        self.assertEqual([q.header for q in qs], ["H0", "H1", "H2"])

    def test_one_question_still_works_the_old_way(self):
        # The shape every existing caller sends.
        from yvsai.core.ask import normalise_all

        qs = normalise_all(
            {
                "question": "where should it live?",
                "options": [{"label": "on disk"}, {"label": "in memory"}],
            }
        )
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0].question, "where should it live?")

    def test_too_many_is_refused_not_truncated(self):
        out = self.many(9)
        self.assertIsInstance(out, str)
        self.assertIn("error", out)

    def test_a_bad_question_among_good_ones_names_which(self):
        # "error: options must be an array" about four questions is a
        # message the model cannot act on.
        from yvsai.core.ask import normalise_all

        out = normalise_all(
            {
                "questions": [
                    {
                        "question": "fine?",
                        "options": [{"label": "a"}, {"label": "b"}],
                    },
                    {"question": "broken?", "options": [{"label": "only"}]},
                ]
            }
        )
        self.assertIsInstance(out, str)
        self.assertIn("2", out)

    def test_no_questions_at_all_is_refused(self):
        from yvsai.core.ask import normalise_all

        self.assertIsInstance(normalise_all({"questions": []}), str)


class TheReplyCoversEveryQuestion(unittest.TestCase):
    """Four answers in one reply, each pinned to what it answers."""

    def qs(self):
        from yvsai.core.ask import normalise_all

        return normalise_all(
            {
                "questions": [
                    {
                        "question": "where should it live?",
                        "header": "Storage",
                        "options": [{"label": "on disk"}, {"label": "in ram"}],
                    },
                    {
                        "question": "who may read it?",
                        "header": "Access",
                        "options": [{"label": "anyone"}, {"label": "owner"}],
                    },
                ]
            }
        )

    def fmt(self, answers):
        from yvsai.core.ask import format_answers

        return format_answers(self.qs(), answers)

    def test_each_answer_names_its_question(self):
        out = self.fmt([(["on disk"], ""), (["owner"], "")])
        self.assertIn("where should it live?", out)
        self.assertIn("on disk", out)
        self.assertIn("who may read it?", out)
        self.assertIn("owner", out)

    def test_an_unanswered_one_says_so_rather_than_vanishing(self):
        # Silence on a question the model asked reads as agreement, and
        # it is the failure UNANSWERED exists to prevent one layer
        # over.
        out = self.fmt([(["on disk"], ""), ([], "")])
        self.assertIn("on disk", out)
        self.assertIn("who may read it?", out)
        self.assertIn("no answer", out.lower())

    def test_notes_stay_with_their_own_question(self):
        out = self.fmt([(["on disk"], "but index in ram"), (["owner"], "")])
        where = out.index("but index in ram")
        self.assertLess(where, out.index("who may read it?"))

    def test_answering_nothing_at_all_says_that_once(self):
        out = self.fmt([([], ""), ([], "")])
        self.assertGreaterEqual(out.lower().count("no answer"), 1)


class TheRowSaysWhatWasAskedAndHowMuchWasAnswered(unittest.TestCase):
    """The header is the headers joined; the result counts."""

    ARGS = {
        "questions": [
            {
                "question": "where should it live?",
                "header": "Storage",
                "options": [{"label": "on disk"}, {"label": "in ram"}],
            },
            {
                "question": "who may read it?",
                "header": "Access",
                "options": [{"label": "anyone"}, {"label": "owner"}],
            },
        ]
    }

    def _tool(self):
        from yvsai.tools.ask import AskUser

        return AskUser()

    def _reply(self, answers):
        from yvsai.core.ask import format_answers, normalise_all

        return format_answers(normalise_all(self.ARGS), answers)

    def test_the_header_joins_the_topics(self):
        self.assertEqual(self._tool().header(self.ARGS), "Storage · Access")

    def test_the_row_lists_the_topics(self):
        # A list, so a comma: `·` on the band separates fields of
        # different kinds, and these are one kind.
        self.assertEqual(self._tool().row(self.ARGS), "Storage, Access")

    def test_a_topic_less_question_uses_its_words(self):
        args = {
            "questions": [
                {
                    "question": "where should it live?",
                    "options": [{"label": "a"}, {"label": "b"}],
                }
            ]
        }
        self.assertIn("where should it live", self._tool().header(args))

    def test_all_answered(self):
        v = self._tool().view(
            self.ARGS, self._reply([(["on disk"], ""), (["owner"], "")])
        )
        self.assertEqual(v["summary"], "2 answered")
        self.assertEqual(v["items"], ["Storage: on disk", "Access: owner"])

    def test_some_answered(self):
        v = self._tool().view(
            self.ARGS, self._reply([(["on disk"], ""), ([], "")])
        )
        self.assertEqual(v["summary"], "1 of 2 answered")
        self.assertEqual(v["items"][1], "Access: no answer")

    def test_none_answered(self):
        v = self._tool().view(self.ARGS, self._reply([([], ""), ([], "")]))
        self.assertEqual(v["summary"], "skipped")

    def test_a_note_rides_with_its_question(self):
        v = self._tool().view(
            self.ARGS,
            self._reply([(["on disk"], "but index in ram"), (["owner"], "")]),
        )
        self.assertEqual(v["items"][0], "Storage: on disk (but index in ram)")

    def test_one_question_keeps_its_row(self):
        from yvsai.core.ask import format_answers, normalise_all

        args = {
            "question": "where should it live?",
            "options": [{"label": "on disk"}, {"label": "in ram"}],
        }
        reply = format_answers(normalise_all(args), [(["on disk"], "")])
        v = self._tool().view(args, reply)
        self.assertEqual(v["summary"], "on disk")


class ThreeShapesOfQuestion(unittest.TestCase):
    """Pick one, tick several, or just write."""

    def one(self, **kw):
        from yvsai.core.ask import normalise

        base = {
            "question": "where should it live?",
            "options": [{"label": "on disk"}, {"label": "in ram"}],
        }
        base.update(kw)
        return normalise(base)

    def test_the_default_is_one_answer(self):
        q = self.one()
        self.assertEqual(q.kind, "one")
        self.assertFalse(q.multi)

    def test_many_ticks_several(self):
        q = self.one(kind="many")
        self.assertEqual(q.kind, "many")
        self.assertTrue(q.multi)

    def test_multi_true_still_means_many(self):
        # What every existing caller sends.
        q = self.one(multi=True)
        self.assertEqual(q.kind, "many")
        self.assertTrue(q.multi)

    def test_text_needs_no_options(self):
        from yvsai.core.ask import normalise

        q = normalise({"question": "what should it say?", "kind": "text"})
        self.assertEqual(q.kind, "text")
        self.assertEqual(q.options, [])

    def test_text_with_options_is_refused(self):
        out = self.one(kind="text")
        self.assertIsInstance(out, str)
        self.assertIn("error", out)

    def test_an_unknown_kind_is_refused_and_names_the_real_ones(self):
        out = self.one(kind="radio")
        self.assertIsInstance(out, str)
        for word in ("one", "many", "text"):
            self.assertIn(word, out)

    def test_a_text_question_offers_no_other(self):
        # Other is the escape from a list's framing. With no list there
        # is nothing to escape, and a row saying "none of these" above
        # an empty box is furniture.
        from yvsai.core.ask import normalise

        q = normalise({"question": "what should it say?", "kind": "text"})
        self.assertEqual(q.rows(), [])

    def test_kinds_mix_in_one_call(self):
        from yvsai.core.ask import normalise_all

        qs = normalise_all(
            {
                "questions": [
                    {
                        "question": "which?",
                        "options": [{"label": "a"}, {"label": "b"}],
                    },
                    {
                        "question": "which of these?",
                        "kind": "many",
                        "options": [{"label": "c"}, {"label": "d"}],
                    },
                    {"question": "anything else?", "kind": "text"},
                ]
            }
        )
        self.assertEqual([q.kind for q in qs], ["one", "many", "text"])


class ATypedAnswerReadsAsTyped(unittest.TestCase):
    """The model has to tell a written answer from a chosen label."""

    def q(self):
        from yvsai.core.ask import normalise

        return normalise({"question": "what should it say?", "kind": "text"})

    def test_it_says_they_said_it(self):
        from yvsai.core.ask import format_answer

        out = format_answer(self.q(), [], "call it the grey fog")
        self.assertIn("call it the grey fog", out)
        self.assertIn('kind="answer"', out)
        self.assertNotIn('kind="choice"', out)

    def test_an_empty_box_is_still_no_answer(self):
        from yvsai.core.ask import format_answer

        out = format_answer(self.q(), [], "")
        self.assertIn("no answer", out.lower())


class TheCallReachesTheModal(unittest.TestCase):
    """Two ways `ask_user` failed before it ever asked anything."""

    def test_a_questions_only_call_is_not_refused_by_the_schema(self):
        """`required` still demanded the single-question fields."""
        from yvsai.tools.ask import AskUser

        self.assertEqual(AskUser.parameters.get("required", []), [])

    def test_the_shape_the_schema_documents_actually_validates(self):
        # The control for the above: dropping `required` must not mean
        # anything goes.
        from yvsai.core.ask import normalise_all

        self.assertIsInstance(normalise_all({}), str)
        self.assertIsInstance(normalise_all({"questions": [{}]}), str)

    def test_the_hook_is_called_with_two_arguments(self):
        """A plain function on a class attribute is a descriptor."""
        from yvsai.tools.ask import AskUser

        seen = {}

        def hook(questions, timeout):
            seen["n"] = len(questions)
            return [(["a"], "")]

        tool = AskUser()
        tool.ask_hook = staticmethod(hook)
        AskUser.ask_hook = staticmethod(hook)
        self.addCleanup(setattr, AskUser, "ask_hook", None)
        out = tool.run(
            question="which?",
            options=[{"label": "a"}, {"label": "b"}],
        )
        self.assertEqual(seen.get("n"), 1)
        self.assertIn("a", out)

    def test_a_plain_lambda_on_the_class_still_works(self):
        # Whatever the wiring does, the tool has to survive being
        # handed a bare function
        from yvsai.tools.ask import AskUser

        AskUser.ask_hook = lambda questions, timeout: [(["b"], "")]
        self.addCleanup(setattr, AskUser, "ask_hook", None)
        out = AskUser().run(
            question="which?",
            options=[{"label": "a"}, {"label": "b"}],
        )
        self.assertNotIn("could not ask", out)
        self.assertIn("b", out)


class OneOptionCanBeSuggested(unittest.TestCase):
    """The model's recommendation, as a field rather than a habit."""

    def q(self, **kw):
        from yvsai.core.ask import normalise

        base = {
            "question": "where should it live?",
            "options": [
                {"label": "on disk", "suggested": True},
                {"label": "in ram"},
            ],
        }
        base.update(kw)
        return normalise(base)

    def test_it_survives_normalisation(self):
        q = self.q()
        self.assertTrue(q.options[0].suggested)
        self.assertFalse(q.options[1].suggested)

    def test_nothing_is_suggested_by_default(self):
        from yvsai.core.ask import normalise

        q = normalise(
            {
                "question": "which?",
                "options": [{"label": "a"}, {"label": "b"}],
            }
        )
        self.assertFalse(any(o.suggested for o in q.options))

    def test_two_suggestions_are_refused(self):
        out = self.q(
            options=[
                {"label": "a", "suggested": True},
                {"label": "b", "suggested": True},
            ]
        )
        self.assertIsInstance(out, str)
        self.assertIn("error", out)

    def test_other_is_never_the_suggestion(self):
        # It is the escape from the model's framing. The model
        # recommending its own escape hatch is a contradiction.
        q = self.q()
        self.assertFalse(q.rows()[-1].suggested)


class WhenTheHarnessShouldMentionAsking(unittest.TestCase):
    """One moment: the user saying they want to be asked."""

    def invited(self, text):
        from yvsai.core.ask import wants_questions

        return wants_questions(text)

    def test_being_asked_to_ask(self):
        for said in (
            "ask me questions about it",
            "ask me some questions first",
            "ask questions before you build",
            "can you ask me a few questions",
            "question me on the design",
        ):
            with self.subTest(said=said):
                self.assertTrue(self.invited(said))

    def test_ordinary_work_is_not_an_invitation(self):
        # The control. Firing this on every message would be a note on
        # every turn, which is not a note.
        for said in (
            "fix the fog rule",
            "why does the cursor flicker?",
            "what did you change in theme.py",
            "answer this question for me",
        ):
            with self.subTest(said=said):
                self.assertFalse(self.invited(said))

    def test_being_told_not_to_ask_is_not_an_invitation(self):
        for said in ("don't ask me questions", "no questions, just build it"):
            with self.subTest(said=said):
                self.assertFalse(self.invited(said))


class TheNoteDefusesItself(unittest.TestCase):
    def note(self, invited=True):
        from yvsai.core.ask import ask_note

        return ask_note()

    def test_it_names_the_tool(self):
        self.assertIn("ask_user", self.note())

    def test_an_invitation_says_look_first(self):
        # The behaviour actually wanted: read the code, run the thing,
        # and ask about what you found
        text = self.note(True).lower()
        for word in ("look", "found"):
            self.assertIn(word, text)

    def test_an_invitation_asks_for_the_adjacent_things_too(self):
        text = self.note(True).lower()
        self.assertIn("sweep turned up", text)
        self.assertIn("did not name", text)

    def test_it_is_marked_as_harness_text(self):
        # Anything the harness injects is text the model may quote, so
        # it has to be visibly not the user speaking.
        self.assertTrue(self.note().strip().startswith("<system_note_"))

    def test_it_stays_small(self):
        # Tail tokens, but tail tokens on a turn that may already be
        # long.
        self.assertLess((len(self.note()) + 3) // 4, 150)
