"""The advisor sends what the turn sent, plus its ask."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests import test_qq as Q
from yvsai import app as app_mod
from yvsai.core.client import Message

THINK_KEYS = {
    "reasoning_budget_tokens",
    "reasoning_effort",
    "chat_template_kwargs",
    "thinking",
    "reasoning",
}


def _call(name, cid, args=None):
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args or {})},
    }


class _Rig(unittest.TestCase):
    # By attribute and never as a module-level name: a TestCase bound at
    # module level is one the loader runs here a second time.
    TOOLS = Q.TheRequestIsTheTurns.TOOLS
    setUp = Q.TheRequestIsTheTurns.setUp
    _serve = Q.TheRequestIsTheTurns._serve
    turn = Q.TheRequestIsTheTurns.turn
    running = Q.TheRequestIsTheTurns.running
    front = staticmethod(Q.TheRequestIsTheTurns.front)

    def consult(self, mode="critic", focus="the plan", **settings):
        """One real round, the model's call to the advisor appended to the live
        list the way `_send` appends it, then the consult."""
        self.r.settings = dict(
            self.r.settings,
            advisor_enabled=True,
            advisor_effort=settings.pop("advisor_effort", "high"),
            **settings,
        )
        self.running()
        self.turn(tail=True)
        self.r._cache_head["messages"].append(
            Message(
                "assistant",
                "",
                tool_calls=[_call("advisor", "a1", {"mode": mode})],
            )
        )
        out = self.r._advisor(mode, focus)
        return out, self.bodies[0], self.bodies[1]


class TheRequestIsTheTurns(_Rig):
    def test_it_leads_with_the_turns_request_whole(self):
        _out, turn, adv = self.consult()
        n = len(turn["messages"])
        self.assertEqual(adv["messages"][:n], turn["messages"])
        call, filler, ask = adv["messages"][n:]
        self.assertEqual(call["role"], "assistant")
        self.assertEqual(call["tool_calls"][0]["id"], "a1")
        self.assertEqual(filler["role"], "tool")
        self.assertEqual(filler["tool_call_id"], "a1")
        self.assertEqual(ask["role"], "user")
        self.assertIn('kind="advisor_ask"', ask["content"])
        self.assertIn("assume it is flawed", ask["content"].lower())

    def test_the_system_message_is_the_workers(self):
        _out, turn, adv = self.consult()
        self.assertEqual(adv["messages"][0], turn["messages"][0])
        self.assertEqual(adv["messages"][0]["content"], "SYS-TURN")

    def test_everything_but_the_messages_is_the_turns(self):
        """Bar "use no tool" on a local server, as for /qq: the tools, the
        settings and the thinking are the cache's key."""
        _out, turn, adv = self.consult()
        self.assertEqual(
            self.front(adv), dict(self.front(turn), tool_choice="none")
        )

    def test_the_effort_setting_wins(self):
        """When `advisor_effort` and `think` differ, the setting is kept, and
        only the thinking fields part from the turn's."""
        _out, turn, adv = self.consult(advisor_effort="low")
        a, t = self.front(adv), self.front(turn)
        differ = {k for k in set(a) | set(t) if a.get(k) != t.get(k)} - {
            "tool_choice"
        }
        self.assertTrue(differ, "the effort reached nothing")
        self.assertLessEqual(differ, THINK_KEYS)

    def test_the_answer_is_still_the_advisors(self):
        out, _turn, _adv = self.consult()
        self.assertRegex(
            out, r'^<agent_message_\w+ from="advisor" at="[^"]+" kind="advice"'
        )
        self.assertIn("ok", out)


class BeforeAnyTurn(_Rig):
    def test_it_builds_what_the_next_turn_would(self):
        """The advisor is a tool called inside a turn, so this should not
        happen; when it does, nothing crashes and the request is the one the
        next turn would send, as `/qq`'s between-turns head."""
        self.r._cache_head = None
        self.r.settings = dict(self.r.settings, advisor_enabled=True)
        with mock.patch.object(
            app_mod.registry, "tool_schemas", lambda: self.TOOLS
        ):
            out = self.r._advisor("advise", "")
        (adv,) = self.bodies
        self.assertIn("ok", out)
        self.assertEqual(adv["messages"][0]["content"], "SYS-TURN")
        self.assertEqual(adv["messages"][1]["content"], "fix the test")
        self.assertIn('kind="advisor_ask"', adv["messages"][-1]["content"])
        self.assertEqual(len(adv["messages"]), 3)
        self.assertEqual(adv["tools"], self.TOOLS)
        self.assertEqual(adv["tool_choice"], "none")


if __name__ == "__main__":
    unittest.main()


class _Scripted(_Rig):
    """The rig with a server that answers from a script, one entry a POST:
    ("text", s), ("call", name) or ("status", code, message)."""

    def setUp(self):
        self.script = []
        super().setUp()

    def _serve(self):
        import http.server
        import threading

        test = self

        def sse(*objs):
            return (
                b"".join(
                    b"data: " + json.dumps(o).encode() + b"\n\n" for o in objs
                )
                + b"data: [DONE]\n\n"
            )

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                test.bodies.append(json.loads(self.rfile.read(n)))
                step = test.script.pop(0) if test.script else ("text", "ok")
                if step[0] == "status":
                    body = json.dumps(
                        {"error": {"message": step[2], "type": "x"}}
                    ).encode()
                    self.send_response(step[1])
                    self.send_header("Content-Type", "application/json")
                elif step[0] == "call":
                    delta = {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c9",
                                "type": "function",
                                "function": {
                                    "name": step[1],
                                    "arguments": "{}",
                                },
                            }
                        ]
                    }
                    body = sse(
                        {"choices": [{"index": 0, "delta": delta}]},
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": "tool_calls",
                                }
                            ]
                        },
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    body = sse(
                        {
                            "choices": [
                                {"index": 0, "delta": {"content": step[1]}}
                            ]
                        },
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": "stop",
                                }
                            ]
                        },
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(
            target=srv.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        ).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv.server_port

    def long_history(self, rounds=30, chars=3000):
        self.r.history = [Message("user", "fix the test")]
        for i in range(rounds):
            self.r.history.append(
                Message("assistant", f"step {i} " + "a" * chars)
            )
            self.r.history.append(Message("user", f"go on {i} " + "u" * chars))


def _provider(name, model, extra=None, window=0):
    """A real provider: a hosted worker's turn reads more of one than a
    stand-in would carry."""
    from yvsai.backend.providers import Provider

    return Provider(
        name=name,
        base_url="http://127.0.0.1:9/v1",
        model=model,
        context=window,
        extra_body=dict(extra or {}),
    )


class TheConsultsOwnCalls(_Scripted):
    def test_a_nested_advisor_call_is_refused_by_name(self):
        """The tool list is the turn's, so it holds `advisor` itself."""
        self.script = [("text", "ok"), ("call", "advisor"), ("text", "done")]
        with mock.patch.object(app_mod.registry, "dispatch") as disp:
            out, _turn, _adv = self.consult_all()
        disp.assert_not_called()
        reply = self.bodies[-1]["messages"][-1]
        self.assertEqual(reply["role"], "tool")
        self.assertIn("cannot consult itself", reply["content"])
        self.assertIn("plain text", reply["content"])
        self.assertIn("done", out)

    def test_a_worker_tool_is_refused(self):
        self.script = [("text", "ok"), ("call", "bash"), ("text", "done")]
        with mock.patch.object(app_mod.registry, "dispatch") as disp:
            self.consult_all()
        disp.assert_not_called()
        reply = self.bodies[-1]["messages"][-1]
        self.assertIn("only the sequential-thinking tool", reply["content"])

    def consult_all(self):
        out, turn, _adv = None, None, None
        self.r.settings = dict(self.r.settings, advisor_enabled=True)
        self.running()
        self.turn(tail=True)
        self.r._cache_head["messages"].append(
            Message("assistant", "", tool_calls=[_call("advisor", "a1")])
        )
        out = self.r._advisor("critic", "")
        return out, self.bodies[0], self.bodies[1]


class AnotherProvider(_Scripted):
    def test_it_gets_its_own_settings_and_none_of_the_workers(self):
        from yvsai.core.client import ChatClient

        self.r.remote = _provider("work", "m", {"provider": {"zdr": True}})
        other = _provider("other", "base", {"x": 1})
        url = self.r.client.base_url
        self.r._reviewer_client = lambda want: (
            ChatClient(url),
            other,
            "other-m",
        )
        _out, turn, adv = self.consult()
        self.assertIn("provider", turn)
        self.assertEqual(adv["model"], "other-m")
        self.assertEqual(adv.get("x"), 1)
        self.assertNotIn("provider", adv)

    def test_a_smaller_window_is_cut_before_sending(self):
        from yvsai.core.client import ChatClient

        self.long_history()
        other = _provider("other", "base", window=20_000)
        url = self.r.client.base_url
        self.r._reviewer_client = lambda want: (
            ChatClient(url),
            other,
            "small-m",
        )
        _out, turn, adv = self.consult()
        self.assertLess(len(adv["messages"]), len(turn["messages"]))
        self.assertEqual(adv["messages"][0]["content"], "SYS-TURN")
        self.assertIn('kind="advisor_cut"', adv["messages"][1]["content"])
        self.assertIn('kind="advisor_ask"', adv["messages"][-1]["content"])

    def test_the_workers_own_model_is_not_cut(self):
        """The turn fit, so the same model reads it whole."""
        self.long_history()
        _out, turn, adv = self.consult()
        self.assertEqual(len(adv["messages"]), len(turn["messages"]) + 3)


TOO_LONG = "prompt is too long: 1157509 tokens > 1000000 maximum"


class ARefusalNamingItsLimit(_Scripted):
    def test_is_sent_again_once_cut_by_its_own_numbers(self):
        self.long_history()
        self.script = [
            ("text", "ok"),
            ("status", 400, TOO_LONG),
            ("text", "fine"),
        ]
        out, _turn, _adv = self.consult()
        self.assertEqual(len(self.bodies), 3)
        first, again = self.bodies[1], self.bodies[2]
        ratio = 1000000 / 1157509 * 0.9
        self.assertLessEqual(
            len(json.dumps(again["messages"])),
            len(json.dumps(first["messages"])) * ratio * 1.05,
        )
        self.assertIn('kind="advisor_cut"', again["messages"][1]["content"])
        self.assertIn("fine", out)

    def test_a_second_refusal_is_said_and_not_retried(self):
        self.long_history()
        self.script = [
            ("text", "ok"),
            ("status", 400, TOO_LONG),
            ("status", 400, TOO_LONG),
        ]
        out, _turn, _adv = self.consult()
        self.assertEqual(len(self.bodies), 3)
        self.assertTrue(
            out.startswith("error: the advisor could not be reached"), out
        )

    def test_a_refusal_with_no_limit_is_not_retried(self):
        self.script = [("text", "ok"), ("status", 400, "bad field: zz")]
        out, _turn, _adv = self.consult()
        self.assertEqual(len(self.bodies), 2)
        self.assertIn("could not be reached", out)


class TheTraceRow(_Rig):
    def test_counts_and_never_words(self):
        rows = []
        with mock.patch.object(
            app_mod.trace, "event", lambda kind, **kw: rows.append((kind, kw))
        ):
            self.consult()
        (row,) = [kw for k, kw in rows if k == "advisor"]
        for key in ("prompt", "cached", "completion", "messages", "cut"):
            self.assertIsInstance(row[key], int, key)
        self.assertNotIn("fix the test", json.dumps(row))


class TheCut(unittest.TestCase):
    def msgs(self):
        out = [Message("system", "S" * 400)]
        for i in range(10):
            out.append(Message("user", f"q{i} " + "u" * 2000))
            out.append(
                Message(
                    "assistant", "", tool_calls=[_call("read_file", f"r{i}")]
                )
            )
            out.append(Message("tool", "x" * 2000, tool_call_id=f"r{i}"))
            out.append(Message("assistant", f"a{i} " + "a" * 400))
        out.append(Message("user", "the ask"))
        return out

    def test_it_keeps_whole_rounds(self):
        from yvsai.core import advisor

        cut, n = advisor.advisor_cut(self.msgs(), 4000)
        self.assertGreater(n, 0)
        self.assertEqual(cut[0].role, "system")
        self.assertIn('kind="advisor_cut"', cut[1].content)
        self.assertIn(str(n), cut[1].content)
        self.assertEqual(cut[-1].content, "the ask")
        calls = {tc["id"] for m in cut for tc in (m.tool_calls or [])}
        for m in cut:
            if m.role == "tool":
                self.assertIn(m.tool_call_id, calls)

    def test_nothing_is_cut_that_fits(self):
        from yvsai.core import advisor

        msgs = self.msgs()
        cut, n = advisor.advisor_cut(msgs, 10**7)
        self.assertEqual(n, 0)
        self.assertEqual(cut, msgs)

    def test_the_newest_round_stays_whatever_the_room(self):
        from yvsai.core import advisor

        msgs = self.msgs()
        cut, _n = advisor.advisor_cut(msgs, 10)
        self.assertEqual(cut[-2].content, msgs[-2].content)


class WhatWasSent(unittest.TestCase):
    def test_each_providers_sentence(self):
        from yvsai.core import fitting

        for text, sent in (
            (TOO_LONG, 1157509),
            (
                "request (189599 tokens) exceeds the available context "
                "size (32768 tokens), try increasing it",
                189599,
            ),
            (
                "This model's maximum context length is 128000 tokens. "
                "However, you requested 130500 tokens (130000 in the "
                "messages, 500 in the completion).",
                130500,
            ),
            ("rate limit: 40000 tokens per minute", None),
        ):
            with self.subTest(text=text[:30]):
                self.assertEqual(fitting.overflow_sent(text), sent)
