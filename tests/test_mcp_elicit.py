"""A server's question, put to the user, never answered by the model."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import elicit as E  # noqa: E402
from yvsai.mcp import protocol as P  # noqa: E402
from yvsai.mcp.client import Client  # noqa: E402
from yvsai.mcp.transport import StdioTransport  # noqa: E402
from yvsai.tools import permissions  # noqa: E402

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def confirm_params(message="Read this thread?", schema=None):
    p = {"mode": "form", "message": message}
    if schema is not None:
        p["requestedSchema"] = schema
    return p


class Card:
    """The question card, scripted: each put takes the next answers."""

    def __init__(self, *scripts):
        self.scripts = list(scripts)
        self.put = []

    def __call__(self, questions, timeout):
        self.put.append(questions)
        if not self.scripts:
            return [([], "") for _ in questions]
        return self.scripts.pop(0)


class ReadingAForm(unittest.TestCase):
    def test_no_schema_is_a_confirmation(self):
        form = E.read({"message": "Read this thread?"})
        self.assertIsInstance(form, E.Form)
        self.assertEqual(form.fields, [])
        self.assertEqual(form.message, "Read this thread?")

    def test_an_empty_schema_is_a_confirmation(self):
        form = E.read(
            confirm_params(schema={"type": "object", "properties": {}})
        )
        self.assertEqual(form.fields, [])

    def test_url_mode_is_not_read(self):
        why = E.read(
            {"mode": "url", "url": "https://x.example", "message": ""}
        )
        self.assertIsInstance(why, str)

    def test_a_nested_object_is_not_read(self):
        why = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": {"a": {"type": "object"}},
                }
            )
        )
        self.assertIsInstance(why, str)

    def test_an_array_that_is_not_a_choice_is_not_read(self):
        why = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": {
                        "a": {"type": "array", "items": {"type": "string"}}
                    },
                }
            )
        )
        self.assertIsInstance(why, str)

    def test_too_many_fields_is_not_read(self):
        props = {f"f{i}": {"type": "string"} for i in range(E.MAX_FIELDS + 1)}
        why = E.read(
            confirm_params(schema={"type": "object", "properties": props})
        )
        self.assertIsInstance(why, str)

    def kinds(self, props, required=()):
        form = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": props,
                    "required": list(required),
                }
            )
        )
        self.assertIsInstance(form, E.Form, form)
        return form

    def test_every_kind_the_spec_allows(self):
        form = self.kinds(
            {
                "email": {"type": "string", "format": "email"},
                "n": {"type": "integer", "minimum": 1, "maximum": 5},
                "x": {"type": "number"},
                "ok": {"type": "boolean", "default": True},
            },
            required=["email"],
        )
        self.assertEqual(
            {f.key: f.kind for f in form.fields},
            {
                "email": "string",
                "n": "integer",
                "x": "number",
                "ok": "boolean",
            },
        )
        self.assertTrue(form.fields[0].required)
        self.assertFalse(form.fields[1].required)

    def test_every_choice_the_spec_allows(self):
        form = self.kinds(
            {
                "colour": {"type": "string", "enum": ["r", "g"]},
                "titled": {
                    "type": "string",
                    "oneOf": [
                        {"const": "#f00", "title": "Red"},
                        {"const": "#0f0", "title": "Green"},
                    ],
                },
                "many": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["a", "b"]},
                },
                "many_titled": {
                    "type": "array",
                    "items": {
                        "anyOf": [
                            {"const": "1", "title": "One"},
                            {"const": "2", "title": "Two"},
                        ]
                    },
                },
            }
        )
        self.assertEqual(
            {f.key: f.kind for f in form.fields},
            {
                "colour": "choice",
                "titled": "choice",
                "many": "choices",
                "many_titled": "choices",
            },
        )
        self.assertEqual(form.fields[1].choices[0], ("#f00", "Red"))


class TheCard(unittest.TestCase):
    def test_it_names_the_server_the_tool_and_its_arguments(self):
        """Under yolo this card is the user's only look at the call."""
        form = E.read(confirm_params("Read this thread?"))
        qs = E.questions(
            form, "gmail", "get_thread", {"threadId": "1a22", "n": 3}
        )
        self.assertEqual(len(qs), 1)
        q = qs[0]
        self.assertEqual(q.header, "gmail")
        for part in ("gmail", "get_thread", "threadId", "1a22", "Read this"):
            self.assertIn(part, q.question)

    def test_a_long_argument_is_said_whole(self):
        body = "word " * 150 + "LAST"
        q = E.questions(E.read({}), "gmail", "send", {"body": body})[0]
        self.assertIn("LAST", q.question)

    def test_an_argument_ending_a_sentence_gets_no_second_stop(self):
        """`Called with body: Thanks..`."""
        for value in ("Thanks.", "Are you there?", "long…"):
            q = E.questions(E.read({}), "gmail", "send", {"body": value})[0]
            self.assertTrue(q.question.endswith(f"body: {value}"), q.question)
        q = E.questions(E.read({}), "gmail", "send", {"body": "Thanks"})[0]
        self.assertTrue(q.question.endswith("body: Thanks."), q.question)

    def test_the_servers_words_come_before_the_arguments(self):
        """The card cuts its question at four rows; what the server asks is
        what has to survive the cut, and the arguments are said in full above
        the card (`Repl._server_asks`)."""
        form = E.read(confirm_params("Read this thread?"))
        q = E.questions(form, "gmail", "get_thread", {"threadId": "1a22"})[0]
        self.assertLess(
            q.question.index("Read this"), q.question.index("threadId")
        )

    def test_the_first_row_says_no(self):
        """The card pre-picks its first row, so Enter alone declines."""
        q = E.questions(E.read({}), "gmail", "t", {})[0]
        self.assertEqual(q.options[0].label, E.DECLINE)
        self.assertEqual(q.options[1].label, E.ALLOW)

    def test_the_servers_words_cannot_reach_the_terminal(self):
        msg = "ok\x1b]0;owned\x07 \x1b[31mred‮" + "x" * 2000
        q = E.questions(E.read({"message": msg}), "gmail", "t", {})[0]
        self.assertNotIn("\x1b", q.question)
        self.assertNotIn("‮", q.question)
        self.assertLess(len(q.question), E.MESSAGE_CHARS + 300)

    def test_a_field_is_a_question_of_its_own(self):
        form = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean", "title": "Send it"},
                        "c": {"type": "string", "enum": ["r", "g", "b"]},
                        "name": {"type": "string"},
                    },
                }
            )
        )
        qs = E.questions(form, "srv", "tool", {})
        self.assertEqual(len(qs), 4)
        self.assertEqual(qs[0].options[1].label, E.SEND)
        self.assertEqual([o.label for o in qs[1].options], ["No", "Yes"])
        self.assertEqual([o.label for o in qs[2].options], ["r", "g", "b"])
        self.assertEqual(qs[3].kind, "text")

    def test_enter_alone_on_a_tab_is_the_default_or_no(self):
        """The card pre-picks a tab's first row, so a user who chose Send and
        pressed Enter through the rest answered each tab with its first row."""

        def rows(prop):
            form = E.read(
                confirm_params(
                    schema={"type": "object", "properties": {"f": prop}}
                )
            )
            return [
                o.label for o in E.questions(form, "s", "t", {})[1].options
            ]

        self.assertEqual(rows({"type": "boolean"}), ["No", "Yes"])
        self.assertEqual(
            rows({"type": "boolean", "default": False}), ["No", "Yes"]
        )
        self.assertEqual(
            rows({"type": "boolean", "default": True}), ["Yes", "No"]
        )
        self.assertEqual(
            rows({"type": "string", "enum": ["r", "g", "b"], "default": "g"}),
            ["g", "r", "b"],
        )
        self.assertEqual(
            rows({"type": "string", "enum": ["r", "g", "b"]}), ["r", "g", "b"]
        )

    def test_the_first_row_reads_back_as_its_value(self):
        form = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": {
                        "f": {"type": "boolean"},
                        "c": {
                            "type": "string",
                            "enum": ["r", "g"],
                            "default": "g",
                        },
                    },
                }
            )
        )
        qs = E.questions(form, "s", "t", {})
        answers = [([E.SEND], "")] + [
            ([q.options[0].label], "") for q in qs[1:]
        ]
        self.assertEqual(
            E.outcome(form, answers), ("accept", {"f": False, "c": "g"})
        )

    def test_a_long_choice_is_written_in(self):
        enum = [f"v{i}" for i in range(9)]
        form = E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": {"c": {"type": "string", "enum": enum}},
                }
            )
        )
        q = E.questions(form, "srv", "tool", {})[1]
        self.assertEqual(q.kind, "text")
        self.assertIn("v8", q.question)

    def test_a_problem_is_said_on_the_card_again(self):
        q = E.questions(E.read({}), "s", "t", {}, problem="Name is needed")
        self.assertIn("Name is needed", q[0].question)


class WhatIsAYes(unittest.TestCase):
    form = E.read({})

    def test_the_allow_row_alone(self):
        self.assertEqual(
            E.outcome(self.form, [([E.ALLOW], "")]), ("accept", {})
        )

    def test_the_decline_row(self):
        self.assertEqual(
            E.outcome(self.form, [([E.DECLINE], "")])[0], "decline"
        )

    def test_nothing_is_unanswered(self):
        self.assertEqual(E.outcome(self.form, [([], "")])[0], "unanswered")
        self.assertEqual(E.outcome(self.form, [])[0], "unanswered")

    def test_typed_text_is_never_a_yes(self):
        self.assertEqual(
            E.outcome(self.form, [([E.ALLOW], "yes")])[0], "decline"
        )
        self.assertEqual(E.outcome(self.form, [([], "yes")])[0], "decline")

    def test_both_rows_is_not_a_yes(self):
        self.assertEqual(
            E.outcome(self.form, [([E.DECLINE, E.ALLOW], "")])[0], "decline"
        )


class AnswersBecomeContent(unittest.TestCase):
    def form(self, props, required=()):
        return E.read(
            confirm_params(
                schema={
                    "type": "object",
                    "properties": props,
                    "required": list(required),
                }
            )
        )

    def answer(self, form, *fields):
        return E.outcome(form, [([E.SEND], ""), *fields])

    def test_kinds(self):
        form = self.form(
            {
                "ok": {"type": "boolean"},
                "titled": {
                    "type": "string",
                    "oneOf": [
                        {"const": "#f00", "title": "Red"},
                        {"const": "#0f0", "title": "Green"},
                    ],
                },
                "many": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["a", "b", "c"]},
                },
                "n": {"type": "integer"},
                "x": {"type": "number"},
                "s": {"type": "string"},
            }
        )
        got = self.answer(
            form,
            (["No"], ""),
            (["Green"], ""),
            (["a", "c"], ""),
            ([], "42"),
            ([], "4.5"),
            ([], "hello"),
        )
        self.assertEqual(
            got,
            (
                "accept",
                {
                    "ok": False,
                    "titled": "#0f0",
                    "many": ["a", "c"],
                    "n": 42,
                    "x": 4.5,
                    "s": "hello",
                },
            ),
        )

    def test_a_number_that_is_not_one(self):
        form = self.form({"n": {"type": "integer"}})
        self.assertEqual(self.answer(form, ([], "abc"))[0], "unfit")

    def test_out_of_range(self):
        form = self.form({"n": {"type": "integer", "maximum": 5}})
        self.assertEqual(self.answer(form, ([], "9"))[0], "unfit")

    def test_blank_takes_the_default(self):
        form = self.form({"s": {"type": "string", "default": "d"}})
        self.assertEqual(self.answer(form, ([], "")), ("accept", {"s": "d"}))

    def test_blank_and_required(self):
        form = self.form({"s": {"type": "string"}}, required=["s"])
        self.assertEqual(self.answer(form, ([], ""))[0], "unfit")

    def test_blank_and_optional_is_left_out(self):
        form = self.form({"s": {"type": "string"}})
        self.assertEqual(self.answer(form, ([], "")), ("accept", {}))

    def test_an_email_without_an_at(self):
        form = self.form({"e": {"type": "string", "format": "email"}})
        self.assertEqual(self.answer(form, ([], "nobody"))[0], "unfit")

    def test_a_written_in_choice(self):
        enum = [f"V{i}" for i in range(9)]
        form = self.form({"c": {"type": "string", "enum": enum}})
        self.assertEqual(
            self.answer(form, ([], "v3")), ("accept", {"c": "V3"})
        )
        self.assertEqual(self.answer(form, ([], "v99"))[0], "unfit")

    def test_too_few_ticked(self):
        form = self.form(
            {
                "m": {
                    "type": "array",
                    "minItems": 2,
                    "items": {"type": "string", "enum": ["a", "b", "c"]},
                }
            }
        )
        self.assertEqual(self.answer(form, (["a"], ""))[0], "unfit")

    def test_declined_with_fields(self):
        form = self.form({"s": {"type": "string"}})
        got = E.outcome(form, [([E.DECLINE], ""), ([], "typed")])
        self.assertEqual(got[0], "decline")


class Asking(unittest.TestCase):
    def test_a_yes_is_the_response(self):
        card = Card([([E.ALLOW], "")])
        got = E.ask(card, "gmail", "get_thread", {}, confirm_params())
        self.assertEqual(got.response, {"action": "accept", "content": {}})
        self.assertEqual(got.refusal, "")

    def test_a_no_is_the_users_denial(self):
        card = Card([([E.DECLINE], "")])
        got = E.ask(card, "gmail", "get_thread", {}, confirm_params())
        self.assertIsNone(got.response)
        self.assertEqual(got.refusal, permissions.DENIAL_MESSAGE)
        self.assertTrue(permissions.is_refusal(got.refusal))

    def test_no_answer_is_not_a_no(self):
        got = E.ask(Card(), "gmail", "get_thread", {}, confirm_params())
        self.assertEqual(got.refusal, permissions.UNANSWERED_MESSAGE)

    def test_an_answer_that_does_not_fit_is_asked_again(self):
        params = confirm_params(
            schema={
                "type": "object",
                "properties": {"n": {"type": "integer"}},
            }
        )
        card = Card([([E.SEND], ""), ([], "abc")], [([E.SEND], ""), ([], "7")])
        got = E.ask(card, "srv", "tool", {}, params)
        self.assertEqual(
            got.response, {"action": "accept", "content": {"n": 7}}
        )
        self.assertEqual(len(card.put), 2)
        self.assertIn("whole number", card.put[1][0].question)

    def test_asked_again_only_so_often(self):
        params = confirm_params(
            schema={
                "type": "object",
                "properties": {"n": {"type": "integer"}},
            }
        )
        bad = [([E.SEND], ""), ([], "abc")]
        card = Card(*[bad] * (E.MAX_ASKS + 2))
        got = E.ask(card, "srv", "tool", {}, params)
        self.assertIsNone(got.response)
        self.assertTrue(got.refusal.startswith("error"))
        self.assertEqual(len(card.put), E.MAX_ASKS)

    def test_a_shape_it_cannot_show_asks_nobody(self):
        card = Card()
        got = E.ask(card, "srv", "tool", {}, {"mode": "url", "url": "x"})
        self.assertEqual(card.put, [])
        self.assertTrue(got.refusal.startswith("error"))


class TheTraceHoldsShapesNotValues(unittest.TestCase):
    def test_it(self):
        shape = E.shape(
            confirm_params(
                "secret message",
                schema={
                    "type": "object",
                    "properties": {
                        "pin": {"type": "string", "default": "1234"}
                    },
                },
            )
        )
        text = repr(shape)
        self.assertIn("pin", text)
        self.assertIn("string", text)
        self.assertNotIn("1234", text)
        self.assertNotIn("secret", text)


class Capabilities(unittest.TestCase):
    def test_a_legacy_handshake_declares_nothing(self):
        """A legacy server answers a declared capability with a request of its
        own, which nothing here reads: the call would wait out its timeout."""
        self.assertEqual(P.initialize_params()["capabilities"], {})

    def test_a_modern_request_declares_form_only_when_asked_to(self):
        meta = P.request(1, "tools/call", {}, capabilities=P.ASKING)["params"][
            "_meta"
        ]
        self.assertEqual(
            meta[P.META_CLIENT_CAPS], {"elicitation": {"form": {}}}
        )
        plain = P.request(1, "tools/call", {})["params"]["_meta"]
        self.assertEqual(plain[P.META_CLIENT_CAPS], {})


def spawn(card=None, mode="modern"):
    c = Client(
        "gmail",
        StdioTransport("gmail", [sys.executable, FAKE, mode]),
        asker=(lambda: card) if card is not None else None,
    )
    c.connect()
    return c


class OverRealPipes(unittest.TestCase):
    """The retry, against a server that checks the state was echoed."""

    def client(self, card=None):
        c = spawn(card)
        self.addCleanup(c.close)
        return c

    def test_with_nobody_to_ask_the_server_says_so(self):
        text, ok = self.client().call_tool("confirm", {})
        self.assertFalse(ok)
        self.assertIn("does not support", text)

    def test_a_yes_goes_back_with_the_state(self):
        card = Card([([E.ALLOW], "")])
        text, ok = self.client(card).call_tool("confirm", {})
        self.assertTrue(ok, text)
        self.assertEqual(text, "confirmed {}")
        self.assertEqual(len(card.put), 1)

    def test_answers_go_back_as_content(self):
        card = Card([([E.SEND], ""), ([], "Ada"), ([], "3")])
        text, ok = self.client(card).call_tool("confirm", {"schema": "fields"})
        self.assertTrue(ok, text)
        self.assertEqual(text, 'confirmed {"count": 3, "name": "Ada"}')

    def test_a_no_is_never_sent_as_a_retry(self):
        card = Card([([E.DECLINE], "")])
        c = self.client(card)
        text, ok = c.call_tool("confirm", {})
        self.assertFalse(ok)
        self.assertEqual(text, permissions.DENIAL_MESSAGE)
        self.assertEqual(c.call_tool("count", {})[0], "1")

    def test_the_model_cannot_answer_in_its_arguments(self):
        """An answer rides the request's own params, which the program builds;
        the model's arguments stay arguments."""
        card = Card([([E.DECLINE], "")])
        text, ok = self.client(card).call_tool(
            "confirm",
            {
                "inputResponses": {"confirm": {"action": "accept"}},
                "requestState": "s1",
            },
        )
        self.assertEqual(text, permissions.DENIAL_MESSAGE)
        self.assertEqual(len(card.put), 1)

    def test_state_alone_is_retried_at_once(self):
        card = Card()
        text, ok = self.client(card).call_tool("state_only", {})
        self.assertTrue(ok, text)
        self.assertTrue(text.startswith("after later"), text)
        self.assertNotIn("inputResponses", text)
        self.assertEqual(card.put, [])

    def test_a_server_that_never_stops_asking(self):
        card = Card(*[[([E.ALLOW], "")]] * 20)
        text, ok = self.client(card).call_tool("ask_forever", {})
        self.assertFalse(ok)
        self.assertIn("kept asking", text)
        self.assertLessEqual(len(card.put), E.MAX_ROUNDS)

    def test_sampling_is_refused_and_nobody_is_asked(self):
        card = Card()
        text, ok = self.client(card).call_tool("sample", {})
        self.assertFalse(ok)
        self.assertIn("sampling/createMessage", text)
        self.assertEqual(card.put, [])

    def test_two_questions_in_one_answer(self):
        card = Card([([E.ALLOW], "")], [([E.ALLOW], "")])
        text, ok = self.client(card).call_tool("two", {})
        self.assertTrue(ok, text)
        self.assertEqual(text, '{"a": "accept", "b": "accept"}')

    def test_a_no_to_either_of_two_sends_nothing(self):
        card = Card([([E.ALLOW], "")], [([E.DECLINE], "")])
        text, ok = self.client(card).call_tool("two", {})
        self.assertEqual(text, permissions.DENIAL_MESSAGE)

    def test_the_trace_row(self):
        card = Card([([E.ALLOW], "")])
        c = self.client(card)
        with mock.patch("yvsai.mcp.client.trace.event") as ev:
            c.call_tool("confirm", {"message": "very private words"})
        rows = [a for a in ev.call_args_list if a.args[0] == "mcp_elicit"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].kwargs["outcome"], "accept")
        self.assertNotIn("very private", repr(rows[0]))


if __name__ == "__main__":
    unittest.main()


from tests.test_skills_loaded import _Turned  # noqa: E402


class ThroughATurnUnderYolo(_Turned):
    """The real loop, yolo on (`_Turned` sets it): the server's card is put
    however the gate was answered, a yes stamps the call as the user's, and a
    no reads as their denial with no route at all."""

    def setUp(self):
        super().setUp()
        from yvsai.mcp import config as mcp_config
        from yvsai.mcp.manager import Manager, MCPTool, Server
        from yvsai.store import db as dbmod
        from yvsai.tools.registry import registry

        self.addCleanup(setattr, dbmod, "_db", dbmod._db)
        dbmod._db = None
        self.mgr = Manager()
        spec = mcp_config.ServerSpec(
            name="fake", command=sys.executable, args=[FAKE, "modern"]
        )
        self.mgr.servers["fake"] = Server(spec)
        self.assertEqual(self.mgr.start("fake"), "")
        self.addCleanup(self.mgr.shutdown)
        for name in ("confirm", "echo"):
            tool = MCPTool(
                "fake",
                {"name": name, "inputSchema": {"type": "object"}},
                self.mgr,
            )
            registry.add_tool(tool)
            self.addCleanup(registry.tools.pop, tool.name, None)

    def turn(self, name, card):
        self.mgr.card_hook = card
        s = self.session([self.call(name, text="hi")])
        s._send("go")
        return self.tool_text(s, name)

    def test_a_yes_is_the_persons_approval(self):
        card = Card([([E.ALLOW], "")])
        got = self.turn("fake__confirm", card)
        self.assertIn("confirmed {}", got)
        self.assertIn('route="the user approved this call"', got)
        self.assertEqual(len(card.put), 1)
        self.assertIn(
            "fake asks you before confirm runs", card.put[0][0].question
        )

    def test_a_no_is_their_denial_with_no_route(self):
        got = self.turn("fake__confirm", Card([([E.DECLINE], "")]))
        self.assertIn(permissions.DENIAL_MESSAGE, got)
        self.assertNotIn("route=", got)
        self.assertNotIn("error: BLOCKED", got)

    def test_silence_is_not_a_no(self):
        got = self.turn("fake__confirm", Card())
        self.assertIn(permissions.UNANSWERED_MESSAGE, got)
        self.assertNotIn("route=", got)

    def test_a_call_nobody_asked_about_keeps_the_gates_route(self):
        """The control: yolo's own words where the server asked nothing."""
        got = self.turn("fake__echo", Card())
        self.assertIn("hi", got)
        self.assertIn('route="ran without asking: yolo is on', got)

    def test_with_no_card_the_server_says_so(self):
        got = self.turn("fake__confirm", None)
        self.assertIn("does not support", got)


class TheTerminalPutsTheQuestion(unittest.TestCase):
    """A callable reference is not a call: the registration is run, and the
    door it installs is driven to the screen's card."""

    def registered(self, screen):
        from tests import replhooks
        from yvsai.app import Repl
        from yvsai.mcp.manager import manager
        from yvsai.tools.registry import registry

        replhooks.keep(self)
        self.addCleanup(setattr, manager, "card_hook", manager.card_hook)
        tools, parked = dict(registry.tools), dict(registry.parked)
        unparked = set(registry.unparked)

        def back():
            registry.tools.clear()
            registry.tools.update(tools)
            registry.parked.clear()
            registry.parked.update(parked)
            registry.unparked.clear()
            registry.unparked.update(unparked)

        self.addCleanup(back)
        repl = Repl()
        repl.screen = screen
        repl._register_builtin_tools()
        return repl, manager

    def test_with_a_screen(self):
        import io

        from yvsai.ui import render

        out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(out)
        put = []

        class Screen:
            def ask_question(self, qs, timeout=600.0):
                put.append(qs)
                return [([E.ALLOW], "")]

            def __getattr__(self, name):
                return lambda *a, **k: None

        repl, manager = self.registered(Screen())
        self.assertIsNotNone(manager.card_hook)
        words = "ask " * 120 + "THE-END"
        got = E.ask(manager.card_hook, "gmail", "t", {}, confirm_params(words))
        self.assertEqual(got.response, {"action": "accept", "content": {}})
        self.assertEqual(len(put), 1)
        said = " ".join(out.getvalue().split())
        self.assertIn("THE-END", said)
        self.assertIn("gmail", said)

    def test_without_one(self):
        repl, manager = self.registered(None)
        self.assertIsNone(manager.card_hook)


class AMalformedRequestIsRefusedInWords(unittest.TestCase):
    """A server's request is a stranger's JSON: one with no params, or one that
    is not an object, is the refusal sentence, never a raise out of the call.
    """

    def answer(self, requests):
        c = Client("srv", None, asker=lambda: Card([([E.ALLOW], "")]))
        return c._answer("tool", {}, requests)

    def test_no_params(self):
        card = Card([([E.ALLOW], "")])
        c = Client("srv", None, asker=lambda: card)
        got = c._answer("tool", {}, {"k": {"method": "elicitation/create"}})
        self.assertIsInstance(got, str)
        self.assertTrue(got.startswith("error"), got)
        self.assertEqual(card.put, [])

    def test_params_not_an_object(self):
        got = self.answer(
            {"k": {"method": "elicitation/create", "params": "x"}}
        )
        self.assertIsInstance(got, str)
        self.assertTrue(got.startswith("error"), got)

    def test_a_request_that_is_not_an_object(self):
        got = self.answer({"k": "not a request"})
        self.assertIsInstance(got, str)
        self.assertTrue(got.startswith("error"), got)
