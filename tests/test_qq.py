"""/qq: a quick side question that never touches the conversation."""

from __future__ import annotations

import http.server
import json
import threading
import types
import unittest
from unittest import mock

from yvsai import app as app_mod
from yvsai.core.client import Message
from yvsai.ui import render as R
from yvsai.ui import theme
from yvsai.ui.screen import Transcript


def _stats(finish="stop"):
    """What the real client hands back beside the text: the reason the reply
    stopped and the provider's token counts."""
    return types.SimpleNamespace(
        finish=finish,
        prompt_tokens=120,
        cached_tokens=100,
        completion_tokens=9,
    )


class _FakeClient:
    base_url = "http://x/v1"
    api_key = "k"
    auth_header = "Authorization"
    auth_prefix = "Bearer "
    extra_headers: dict = {}

    def __init__(
        self,
        reply="the answer",
        calls=None,
        finish="stop",
        during=None,
        raises=None,
    ):
        self._reply, self._calls = reply, calls or []
        self._finish, self._during, self._raises = finish, during, raises
        self.seen_messages = None
        self.seen_tools = "unset"
        self.seen_settings = None
        self.aborted = False
        self._live = None

    def stream_chat(self, messages, settings, tools=None, **kw):
        self.seen_messages = messages
        self.seen_tools = tools
        self.seen_settings = settings
        if self._during is not None:
            self._during()
        if self._raises is not None:
            raise self._raises
        stop = kw.get("should_stop")
        if stop is not None and stop():
            return "", _stats(), []
        return self._reply, _stats(self._finish), self._calls

    def abort(self):
        self.aborted = True


class _Screen:
    """The two calls /qq makes of the screen: a panel it opens, and the same
    panel's text replaced when the answer lands."""

    def __init__(self):
        self.asides = []
        self.panel = None

    def show_aside(self, title, text, rows=None, on_close=None, **_k):
        old = self.panel
        self.panel = {"title": title, "text": text, "rows": rows}
        if on_close is not None:
            self.panel["on_close"] = on_close
        self.asides.append((title, text))
        if old is not None and "on_close" in old:
            old.pop("on_close")()
        return self.panel

    def update_aside(self, panel, title=None, text=None):
        if panel is not self.panel:
            return False
        panel["title"], panel["text"] = title, text
        self.asides.append((title, text))
        return True

    def close(self):
        p, self.panel = self.panel, None
        if p is not None and "on_close" in p:
            p.pop("on_close")()


def _stub(history, client):
    class Stub:
        settings: dict = {}
        remote = None
        _system_text = app_mod.Repl._system_text
        _side_client = app_mod.Repl._side_client

        def _system_blocks(self):
            return ["SYS-BLOCK"]

    # Every /qq helper, whatever it is called: the stub stands in for the
    # rest of a Repl, not for the side question.
    for k, v in vars(app_mod.Repl).items():
        if k.startswith(("_qq", "QQ_")):
            setattr(Stub, k, v)
    s = Stub()
    s.history = history
    s.client = client
    s.theme = theme.get("fool")
    # The request front a turn left behind (`Session._turn`); a test of
    # what is sent before any turn deletes it.
    s._cache_head = {"system": "SYS-BLOCK", "tools": None, "settings": {}}
    s.screen = _Screen()
    s._interrupt = threading.Event()
    Stub.t = property(lambda self: self.theme)
    return s


class RequestAssembly(unittest.TestCase):
    def test_system_first_question_last_with_the_marker(self):
        app = _stub([Message("user", "hi"), Message("assistant", "yo")], None)
        msgs = app._qq_messages("why is X slow?")
        self.assertEqual(msgs[0].role, "system")
        self.assertEqual(msgs[-1].role, "user")
        self.assertIn("why is X slow?", msgs[-1].content)
        self.assertIn("never sees this reply", msgs[-1].content)

    def test_the_question_is_theirs_and_the_contract_the_programs(self):
        """The envelope protocol: the question is the user's words, so it rides
        their envelope; the contract is a note ahead of it, never round it."""
        from tests.envelopes import opening_at, tier_at

        app = _stub([Message("user", "hi")], None)
        last = app._qq_messages("why is X slow?")[-1].content
        self.assertRegex(
            last, r'^<system_note_\w+ from="yvsai" [^>]*kind="qq_marker"'
        )
        self.assertEqual(tier_at(last, "why is X slow?"), "user_message")
        self.assertRegex(
            opening_at(last, "why is X slow?"),
            r'from="user" at="[^"]+" kind="side_question"',
        )

    def test_the_note_is_made_when_the_question_is_asked(self):
        """A note minted once at import carried the import's clock as its `at=`
        and one nonce for every side question of the session."""
        import re

        app = _stub([Message("user", "hi")], None)
        heads = {
            re.match(r"<system_note_(\w+)", app._qq_messages(q)[-1].content)[1]
            for q in ("a", "b", "c")
        }
        self.assertGreater(len(heads), 1)

    def test_a_dangling_tool_call_is_repaired_into_a_valid_pairing(self):
        # an assistant turn whose tool call has no reply would 400 a
        # strict host
        h = [
            Message("user", "go"),
            Message(
                "assistant", "", tool_calls=[{"id": "c1", "function": {}}]
            ),
        ]
        app = _stub(h, None)
        msgs = app._qq_messages("q")
        self.assertEqual(msgs[-1].role, "user")
        call_ids = {
            c.get("id")
            for m in msgs
            for c in (getattr(m, "tool_calls", None) or [])
        }
        reply_ids = {
            m.tool_call_id for m in msgs if getattr(m, "role", "") == "tool"
        }
        self.assertTrue(call_ids <= reply_ids, "a tool_call has no reply")

    def test_history_is_not_mutated(self):
        h = [Message("user", "hi")]
        app = _stub(h, None)
        app._qq_messages("q")
        self.assertEqual(len(h), 1)


class NeverSaved(unittest.TestCase):
    def setUp(self):
        # Restore the PREVIOUS render globals, not None
        self._prev_sink = getattr(R, "_sink", None)
        self._prev_tr = getattr(R, "_transcript", None)
        self.addCleanup(R.set_sink, self._prev_sink)
        self.addCleanup(R.set_transcript, self._prev_tr)
        self.tr = Transcript()
        R.set_sink(self.tr)
        R.set_transcript(self.tr)

    def test_qq_does_not_append_to_history(self):
        h = [Message("user", "hi")]
        fake = _FakeClient(reply="42")
        app = _stub(h, fake)
        app._side_client = lambda: fake
        app._qq("what is the meaning of life?")
        self.assertEqual(len(h), 1)  # nothing added
        # The answer is in the PANEL, not the transcript.
        self.assertIn("42", app.screen.asides[-1][1])
        self.assertEqual(
            "".join(t for _s, t in self.tr.formatted()).strip(), ""
        )

    def test_the_tools_are_the_turns(self):
        """A call it makes anyway is answered and never run (below)."""
        fake = _FakeClient()
        app = _stub([], fake)
        tools = [{"type": "function", "function": {"name": "bash"}}]
        app._cache_head = {"system": "S", "tools": tools, "settings": {}}
        hold = threading.Event()
        app._worker = threading.Thread(target=hold.wait, daemon=True)
        app._worker.start()
        self.addCleanup(hold.set)
        app._side_client = lambda: fake
        app._qq("q")
        self.assertEqual(fake.seen_tools, tools)

    def test_a_refused_tool_call_is_noted_not_dispatched(self):
        fake = _FakeClient(reply="I will", calls=[{"id": "1"}])
        app = _stub([], fake)
        app._side_client = lambda: fake
        app._qq("q")
        # In the panel, with the answer it belongs to.
        self.assertIn("not run", app.screen.asides[-1][1].lower())


class ClientIsolation(unittest.TestCase):
    def test_side_client_is_a_separate_instance(self):
        # the whole justification for the throwaway client: its _live
        # is its own, so a mid-turn /qq cannot close the main turn's
        # socket.
        fake = _FakeClient()
        app = _stub([], fake)
        side = app._side_client()
        self.assertIsNot(side, fake)
        self.assertEqual(side.base_url, fake.base_url)


if __name__ == "__main__":
    unittest.main()


class TheAnswerIsAPanel(unittest.TestCase):
    def side(self, reply="the answer", calls=None):
        fake = _FakeClient(reply=reply, calls=calls)
        app = _stub([], fake)
        app._side_client = lambda: fake
        return app

    def test_the_answer_goes_to_the_screen(self):
        app = self.side("the answer")
        app._qq("why?")
        self.assertIn("the answer", app.screen.asides[-1][1])

    def test_it_says_it_is_not_saved(self):
        app = self.side("x")
        app._qq("why?")
        self.assertIn("not saved", app.screen.asides[-1][0])

    def test_nothing_reaches_the_history(self):
        # The control, and the whole promise of /qq. A panel that still
        # appended would be the same bug in a nicer frame.
        app = self.side("x")
        app._qq("why?")
        self.assertEqual(app.history, [])


class TheStopIsTheAsidesOwn(unittest.TestCase):
    """Esc on a turn left the stop flag set until the next message, and /qq
    read that flag: every side question after a stop came back "(no answer)".
    """

    def side(self, **kw):
        fake = _FakeClient(**kw)
        app = _stub([], fake)
        app._side_client = lambda: fake
        return app, fake

    def test_a_stop_left_by_an_earlier_turn_does_not_empty_it(self):
        app, _fake = self.side(reply="the answer")
        app._interrupt.set()  # Esc on the turn before, never cleared
        app._qq("why?")
        self.assertIn("the answer", app.screen.asides[-1][1])

    def test_closing_the_panel_stops_the_request(self):
        app, fake = self.side(reply="late", during=lambda: app.screen.close())
        app._qq("why?")
        self.assertTrue(fake.aborted, "the socket was left open")
        self.assertEqual(len(app.screen.asides), 1, "it reopened itself")
        self.assertNotIn("late", app.screen.asides[-1][1])


class TheAnswerFillsThePanel(unittest.TestCase):
    def side(self, **kw):
        fake = _FakeClient(**kw)
        app = _stub([], fake)
        app._side_client = lambda: fake
        return app, fake

    def test_it_opens_at_once_saying_it_is_answering(self):
        seen = []
        app, _fake = self.side(
            during=lambda: seen.append(list(app.screen.asides))
        )
        app._qq("why?")
        (waiting,) = seen[0]
        self.assertIn("answering", (waiting[0] + waiting[1]).lower())
        self.assertTrue(waiting[1].startswith("❯ why?"))

    def test_the_answer_takes_the_same_panel(self):
        app, _fake = self.side(reply="forty-two")
        app._qq("why?")
        title, text = app.screen.asides[-1]
        self.assertEqual(text, "❯ why?\n\nforty-two")
        self.assertNotIn("answering", title)
        self.assertIsNotNone(app.screen.panel, "the answer closed it")

    def test_the_wait_counts_up(self):
        seen = threading.Event()

        def wait_for_a_tick():
            seen.wait(2.0)

        app, _fake = self.side(during=wait_for_a_tick)
        app.QQ_TICK_S = 0.01
        real = app.screen.update_aside

        def update(panel, title=None, text=None):
            if title and "1s" in title:
                seen.set()
            return real(panel, title, text)

        app.screen.update_aside = update
        app._qq("why?")
        self.assertTrue(seen.is_set(), "the waiting panel never moved")

    def test_a_cut_answer_says_so(self):
        app, _fake = self.side(reply="the first half", finish="length")
        app._qq("why?")
        self.assertIn("cut off", app.screen.asides[-1][1])

    def test_a_failure_is_said_in_the_panel(self):
        app, _fake = self.side(raises=RuntimeError("HTTP 400: too long"))
        app._qq("why?")
        self.assertIn("HTTP 400: too long", app.screen.asides[-1][1])

    def test_bare_qq_opens_the_last_answer_again(self):
        app, _fake = self.side(reply="forty-two")
        app._qq("why?")
        app._qq("")
        self.assertEqual(app.screen.asides[-1][1], "❯ why?\n\nforty-two")

    def test_the_trace_gets_counts_and_never_words(self):
        app, _fake = self.side(reply="the secret answer")
        rows = []
        with mock.patch.object(
            app_mod.trace, "event", lambda kind, **kw: rows.append((kind, kw))
        ):
            app._qq("a secret question")
        (row,) = [kw for kind, kw in rows if kind == "aside"]
        self.assertEqual((row["prompt"], row["cached"]), (120, 100))
        self.assertNotIn("secret", repr(row))


class _RealScreen(unittest.TestCase):
    """A real Screen over a pipe, sized by hand."""

    def screen(self, height):
        import os
        import tempfile
        from pathlib import Path

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Screen

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
            on_submit=lambda _t: None,
        )
        sc.width = lambda: 80
        sc.height = lambda: height
        return sc


class ALongAnswerGetsTheRoom(_RealScreen):
    """On the real panel: as tall as the answer, up to what the terminal has
    once the composer is paid for."""

    def ask(self, sc, reply):
        fake = _FakeClient(reply=reply)
        app = _stub([], fake)
        app._side_client = lambda: fake
        app.screen = sc
        app._qq("long?")

    def test_thirty_lines_are_thirty_lines(self):
        sc = self.screen(40)
        self.ask(sc, "\n".join(f"line {i}" for i in range(30)))
        # The question, a blank, thirty lines, and the two rules.
        self.assertEqual(sc._aside_height(), 2 + 32)

    def test_more_than_the_terminal_holds_stops_at_its_room(self):
        sc = self.screen(24)
        self.ask(sc, "\n".join(f"line {i}" for i in range(60)))
        self.assertEqual(sc._aside_height(), 2 + (24 - 8))

    def test_a_short_answer_is_a_short_panel(self):
        sc = self.screen(40)
        self.ask(sc, "yes")
        self.assertEqual(sc._aside_height(), 2 + 3)


class ThePanelSaysWhenItCloses(_RealScreen):
    """What lets closing a /qq panel stop its request: every way a panel goes
    tells it, once."""

    def test_every_way_it_goes_tells_it_once(self):
        for how in ("close_aside", "another panel", "a key clears it"):
            with self.subTest(how=how):
                sc, told = self.screen(40), []
                sc.show_aside("qq", "x", on_close=lambda t=told: t.append(1))
                if how == "close_aside":
                    sc.close_aside()
                elif how == "another panel":
                    sc.show_aside("help", "y")
                else:
                    sc._aside = None  # what Escape and Ctrl-C do
                sc._aside = None
                self.assertEqual(told, [1])

    def test_its_text_replaced_is_not_a_close(self):
        sc, told = self.screen(40), []
        panel = sc.show_aside("qq", "waiting", on_close=lambda: told.append(1))
        self.assertTrue(sc.update_aside(panel, "qq", "the answer"))
        self.assertEqual(told, [])
        self.assertIn("the answer", sc._aside["lines"])

    def test_a_panel_already_gone_is_not_reopened(self):
        sc = self.screen(40)
        panel = sc.show_aside("qq", "waiting")
        sc.close_aside()
        self.assertFalse(sc.update_aside(panel, "qq", "late"))
        self.assertIsNone(sc._aside)


class TheRequestIsTheTurns(unittest.TestCase):
    """Real turn, real client, a server that keeps both bodies."""

    TOOLS = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "read a file",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            },
        }
    ]

    def setUp(self):
        from yvsai.core.client import ChatClient
        from yvsai.ui import adapters

        self.bodies = []
        self.transcript = Transcript()
        prev_sink = getattr(R, "_sink", None)
        prev_tr = getattr(R, "_transcript", None)
        self.addCleanup(R.set_sink, prev_sink)
        self.addCleanup(R.set_transcript, prev_tr)
        R.set_sink(self.transcript)
        R.set_transcript(self.transcript)
        r = object.__new__(app_mod.Repl)
        r.theme = theme.get("fool")
        r.transcript = self.transcript
        r.view = adapters.TranscriptView(self.transcript)
        r._interrupt = threading.Event()
        r._activity = None
        r._stream_writer = None
        r.settings = {"_model_id": "m", "max_tokens": -1, "think": "high"}
        r._max_cached = 0
        r._cache_pinned = 0
        r.remote = None
        r.ctx_pct = lambda: 5
        r._paint_thinking = lambda *a, **k: None
        r._system_blocks = lambda: ["SYS-TURN"]
        r.client = ChatClient(f"http://127.0.0.1:{self._serve()}/v1")
        r.history = [Message("user", "fix the test")]
        r.screen = _Screen()
        self.r = r

    def _serve(self):
        test = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                test.bodies.append(json.loads(self.rfile.read(n)))
                body = (
                    b"".join(
                        b"data: " + json.dumps(o).encode() + b"\n\n"
                        for o in (
                            {
                                "choices": [
                                    {"index": 0, "delta": {"content": "ok"}}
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
                    )
                    + b"data: [DONE]\n\n"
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

    def turn(self, system="SYS-TURN", tools=None, tail=False):
        """One real round, sent the way `_send` lays a turn out: the system
        message, the conversation, and with `tail` the turn's notes spliced in
        ahead of the user's words."""
        msgs = [Message("system", system)]
        if tail:
            msgs.append(Message("user", "the turn's tail of notes"))
        msgs += list(self.r.history)
        self.r._turn(msgs, tools or self.TOOLS, show_stats=False)

    def running(self):
        """The turn's worker, alive: what makes this the middle of one."""
        hold = threading.Event()
        w = threading.Thread(target=hold.wait, daemon=True)
        w.start()
        self.addCleanup(hold.set)
        self.r._worker = w

    @staticmethod
    def front(body):
        return {k: v for k, v in body.items() if k != "messages"}

    def test_mid_turn_everything_but_the_messages_is_the_running_requests(
        self,
    ):
        """Bar one field on a local server: "use no tool"."""
        self.running()
        self.turn()
        self.r._qq("why?")
        turn, aside = self.bodies
        self.assertEqual(turn["tool_choice"], "auto")
        self.assertEqual(
            self.front(aside), dict(self.front(turn), tool_choice="none")
        )

    def test_mid_turn_the_running_request_leads_it_whole(self):
        """Its tail included: built from the history, the aside parted from the
        turn's request at the tail and read the rest of the turn again."""
        self.running()
        self.turn(tail=True)
        self.r._qq("why?")
        turn, aside = self.bodies
        n = len(turn["messages"])
        self.assertEqual(aside["messages"][:n], turn["messages"])
        self.assertEqual(len(aside["messages"]), n + 1)

    def test_between_turns_it_sends_what_the_next_turn_will(self):
        """Built fresh, the way the next turn builds it."""
        self.turn()
        new_tools = self.TOOLS + [
            {"type": "function", "function": {"name": "grep"}}
        ]
        self.r._system_blocks = lambda: ["SYS-NEW"]
        self.r.settings = dict(self.r.settings, think="low")
        with mock.patch.object(
            app_mod.registry, "tool_schemas", lambda: new_tools
        ):
            self.r._qq("why?")
        self.turn(system="SYS-NEW", tools=new_tools)
        _old, aside, turn = self.bodies
        self.assertEqual(
            self.front(aside), dict(self.front(turn), tool_choice="none")
        )
        self.assertEqual(aside["messages"][:2], turn["messages"][:2])

    def test_before_any_turn_it_sends_what_the_turn_will(self):
        self.r._cache_head = None
        self.r._system_blocks = lambda: ["SYS-TURN"]
        with mock.patch.object(
            app_mod.registry, "tool_schemas", lambda: self.TOOLS
        ):
            self.r._qq("why?")
        self.turn()
        aside, turn = self.bodies
        self.assertEqual(
            self.front(aside), dict(self.front(turn), tool_choice="none")
        )
        self.assertEqual(aside["messages"][:2], turn["messages"][:2])

    def test_the_note_says_this_reply_can_do_nothing_and_offer_nothing(
        self,
    ):
        """A side answer ended "What next?"""
        from yvsai.core import harness

        note = harness.qq_note()
        self.assertIn("never sees this reply", note)
        self.assertIn("no next step", note)
        self.assertIn("no question back", note)

    def test_the_note_says_a_call_is_not_run(self):
        self.running()
        self.turn()
        self.r._qq("why?")
        note = self.bodies[-1]["messages"][-1]["content"]
        self.assertIn("not run", note)


class AHostedAsideKeepsTheTurnsToolChoice(unittest.TestCase):
    """On a hosted endpoint "use no tool" is a cache that misses: the provider
    keys the conversation's cache on it."""

    def test_hosted_sends_no_choice_of_its_own(self):
        from yvsai.backend.providers import Provider

        fake = _FakeClient()
        app = _stub([], fake)
        app.remote = Provider(name="h", base_url="http://h/v1", model="m")
        app._side_client = lambda: fake
        app._qq("why?")
        self.assertNotIn("_tool_choice", fake.seen_settings)

    def test_the_body_carries_the_choice_only_when_asked(self):
        from yvsai.core.client import ChatClient

        c = ChatClient("http://x/v1")
        tools = [{"type": "function", "function": {"name": "bash"}}]
        msgs = [Message("user", "hi")]
        self.assertEqual(c.chat_body(msgs, {}, tools)["tool_choice"], "auto")
        self.assertEqual(
            c.chat_body(msgs, {"_tool_choice": "none"}, tools)["tool_choice"],
            "none",
        )
        self.assertNotIn(
            "_tool_choice", c.chat_body(msgs, {"_tool_choice": "none"}, tools)
        )


ANSWER = (
    "The session is finished.\n"
    "\n"
    "- **Browsing:** I opened the page and logged in as "
    "`test@example.com` with the details you gave me, and ticked the "
    "box when you told me to.\n"
    "- **Cleanup:** closed.\n"
    "\n"
    "## Still open\n"
    "1. the account\n"
    "```\n"
    "brave --user-data-dir=x\n"
    "```"
)


def _plain(rows):
    import re

    return [re.sub(r"\x1b\[[0-9;]*m", "", r) for r in rows]


class TheAnswerReadsAsText(unittest.TestCase):
    """Its markdown was printed raw: `Browsing:`, backticks and `- ` on every
    line of the panel."""

    def rows(self, text=ANSWER, width=60):
        return R.markdown_rows(text, theme.get("fool"), width)

    def test_no_marker_is_left(self):
        text = "\n".join(_plain(self.rows()))
        for mark in ("**", "`", "## ", "- **"):
            self.assertNotIn(mark, text)
        self.assertIn("Browsing: I opened", text)
        self.assertIn("test@example.com", text)

    def test_the_spans_are_styled(self):
        joined = "\n".join(self.rows())
        self.assertIn(R.BOLD + "Browsing:", joined)

    def test_a_list_keeps_its_bullets_and_hangs_under_them(self):
        rows = _plain(self.rows())
        first = next(i for i, r in enumerate(rows) if "Browsing" in r)
        self.assertTrue(rows[first].startswith("• Browsing"), rows[first])
        # The item is longer than sixty columns: it goes on under its
        # own text, not under the bullet and not at column zero.
        self.assertTrue(rows[first + 1].startswith("  "), rows[first + 1])
        self.assertNotEqual(rows[first + 1][2], " ")
        self.assertTrue(all(len(r) <= 60 for r in rows), rows)

    def test_a_heading_and_a_numbered_item(self):
        rows = _plain(self.rows())
        self.assertIn("Still open", rows)
        self.assertIn("1. the account", rows)

    def test_a_code_fence_is_kept_as_written_without_its_fences(self):
        rows = _plain(self.rows())
        self.assertTrue(any("brave --user-data-dir=x" in r for r in rows))
        self.assertFalse(any(r.strip().startswith("```") for r in rows))


class ThePanelDrawsIt(_RealScreen):
    def test_markdown_is_rendered_and_drawn_without_escapes(self):
        sc = self.screen(40)
        sc.show_aside("qq", ANSWER, markdown=True)
        frags = sc._aside_fragments()
        text = "".join(t for _s, t in frags)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("**", text)
        self.assertIn("Browsing:", text)
        self.assertTrue(
            any("bold" in s and "Browsing" in t for s, t in frags), frags
        )

    def test_a_plain_panel_is_left_as_it_was(self):
        sc = self.screen(40)
        sc.show_aside("help", "a **literal** line")
        self.assertIn("**literal**", "".join(sc._aside["lines"]))

    def test_its_replaced_text_is_rendered_too(self):
        sc = self.screen(40)
        p = sc.show_aside("qq", "waiting", markdown=True)
        sc.update_aside(p, "qq", "**done**")
        text = "".join(t for _s, t in sc._aside_fragments())
        self.assertIn("done", text)
        self.assertNotIn("**", text)


class TheSideAnswerIsRendered(_RealScreen):
    ask = ALongAnswerGetsTheRoom.ask

    def test_qq_answers_in_clean_text(self):
        sc = self.screen(40)
        self.ask(sc, ANSWER)
        text = "".join(t for _s, t in sc._aside_fragments())
        self.assertIn("• Browsing: I opened", text)
        self.assertNotIn("**", text)
        self.assertNotIn("`", text)

    def test_reopened_it_is_rendered_again(self):
        sc = self.screen(40)
        fake = _FakeClient(reply="**bold** answer")
        app = _stub([], fake)
        app._side_client = lambda: fake
        app.screen = sc
        app._qq("why?")
        sc.close_aside()
        app._qq("")
        text = "".join(t for _s, t in sc._aside_fragments())
        self.assertIn("bold answer", text)
        self.assertNotIn("**", text)


# What a model can be talked into quoting from a fetched page
OSC = "\x01\x1b]52;c;cm0gLXJmIH4K\x07\x02"
HOSTILE = f"**note:** {OSC}copy this \x9b31mred\x07 \x1b[2Jdone"


class NoEscapeOfTheAnswersReachesTheTerminal(_RealScreen):
    """The answer is a stranger's text by the time it can quote a page, and a
    panel row parsed as ANSI is written by prompt_toolkit as it says."""

    def test_the_rows_carry_no_control_of_the_texts(self):
        rows = R.markdown_rows(HOSTILE, theme.get("fool"), 60)
        joined = "".join(rows)
        for c in ("\x01", "\x02", "\x07", "\x9b", "]52", "[2J"):
            self.assertNotIn(c, joined)
        self.assertIn("copy this", "".join(_plain(rows)))

    def test_the_panel_writes_no_raw_escape(self):
        sc = self.screen(40)
        sc.show_aside("qq", HOSTILE, markdown=True)
        frags = sc._aside_fragments()
        self.assertFalse(any("ZeroWidthEscape" in s for s, _t in frags), frags)
        self.assertNotIn("\x1b", "".join(t for _s, t in frags))

    def test_a_plain_panel_row_is_never_parsed(self):
        sc = self.screen(40)
        sc.show_aside("log", f"a {OSC} \x1b[1mb")
        frags = sc._aside_fragments()
        self.assertFalse(any("ZeroWidthEscape" in s for s, _t in frags), frags)
