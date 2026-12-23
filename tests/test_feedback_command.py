"""`/feedback`, the user's door, and the daily ask for replies."""

from __future__ import annotations

import inspect
import io
import json
import os
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai import commands, paths  # noqa: E402
from yvsai.core import feedback  # noqa: E402
from yvsai.core.report import send  # noqa: E402
from yvsai.ui import theme  # noqa: E402

SECRET = "e" * 64


def _pick(answers: list, body: dict):
    """The queued answer for this request."""
    if not answers:
        return {}
    if body.get("kind") in ("reply", "thread"):
        want = str(body.get("ticket"))
        for i, a in enumerate(answers):
            got = a[1] if isinstance(a, tuple) else a
            if isinstance(got, dict) and str(got.get("ticket")) == want:
                return answers.pop(i)
        for i, a in enumerate(answers):
            got = a[1] if isinstance(a, tuple) else a
            if isinstance(got, dict) and "ticket" not in got:
                return answers.pop(i)
    return answers.pop(0)


class _Endpoint(BaseHTTPRequestHandler):
    seen: list = []
    answers: list = []
    # An older backend, the one deployed before threads: its edge function
    # knows no `thread` or `say` and answers 400 `{"error": "kind"}`.
    legacy = False

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append(body)
        status = 200
        if type(self).legacy and body.get("kind") in ("thread", "say"):
            status, reply = 400, {"error": "kind"}
        else:
            reply = _pick(type(self).answers, body)
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class _Screen:
    def __init__(self, answer="once", typed=""):
        self.answer, self.typed = answer, typed
        self.cards: list = []
        self.questions: list = []
        self.panels: list = []

    def ask_approval(self, what, why, **k):
        self.cards.append((what, why, k))
        return self.answer

    def ask_question(self, q, timeout=600.0):
        self.questions.append(q)
        return [([], self.typed)]

    def show_aside(self, title, text, **k):
        self.panels.append((title, text))
        self.panel_kw = k
        return {}


class _Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        commands.load()
        cls.srv = HTTPServer(("127.0.0.1", 0), _Endpoint)
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/ingest"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        import shutil
        import tempfile

        from yvsai.ui import render

        p = mock.patch.object(send, "ENDPOINT", self.url)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {}, clear=False)
        e.start()
        self.addCleanup(e.stop)
        os.environ.pop("YVSAI_NO_REPORTS", None)
        d = paths.telemetry_dir()
        shutil.rmtree(d, ignore_errors=True)
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        _Endpoint.seen.clear()
        _Endpoint.answers.clear()
        _Endpoint.legacy = False
        feedback._LAST.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        trace = Path(tmp.name) / "trace.jsonl"
        trace.write_text(
            json.dumps({"t": 1, "kind": "tool_run", "tool": "grep"}) + "\n"
        )
        t = mock.patch.object(paths, "session_trace_file", lambda: trace)
        t.start()
        self.addCleanup(t.stop)
        self.addCleanup(sys.modules.pop, "yvsai.core.doctor", None)
        sys.modules.pop("yvsai.core.doctor", None)
        q = mock.patch("yvsai.core.agents.is_child", return_value=False)
        q.start()
        self.addCleanup(q.stop)
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)

    def out(self) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def app(self, screen=None):
        return NS(t=theme.get("fool"), screen=screen, settings={})

    def go(self, app, line):
        from yvsai import app as A

        return A.Repl.cmd(app, line)


class SendingIt(_Case):
    def test_the_whole_report_is_the_card_and_yes_sends_it(self):
        scr = _Screen("once")
        _Endpoint.answers.append({"ticket": 21, "secret": SECRET})
        self.go(self.app(scr), "/feedback the band shears at 60 columns")
        self.assertEqual(len(scr.cards), 1)
        card = scr.cards[0][0]
        sent = _Endpoint.seen[-1]
        self.assertEqual(sent["body"], "the band shears at 60 columns")
        self.assertEqual(sent["source"], "person")
        self.assertIn(sent["body"], card)
        for v in sent["attachments"].values():
            self.assertIn(v, card)
        self.assertIn("trace", sent["attachments"])
        self.assertIn("sent as ticket #21", self.out())
        self.assertNotIn(SECRET, self.out())

    def test_the_card_has_an_answer_that_sends_it_without_the_trace(self):
        scr = _Screen("session")
        _Endpoint.answers.append({"ticket": 22, "secret": SECRET})
        self.go(self.app(scr), "/feedback no trace please")
        labels = scr.cards[0][2].get("labels") or {}
        self.assertIn("trace", labels.get("session", ""))
        self.assertNotIn("trace", _Endpoint.seen[-1]["attachments"])
        self.assertIn("#22", self.out())

    def test_a_no_and_no_answer_send_nothing(self):
        from yvsai.tools.permissions import UNANSWERED

        for answer in ("deny", UNANSWERED):
            with self.subTest(answer=answer):
                _Endpoint.seen.clear()
                self.go(self.app(_Screen(answer)), "/feedback x")
                self.assertEqual(_Endpoint.seen, [])
                self.assertIn("not sent", self.out())

    def test_a_build_with_no_endpoint_puts_no_card(self):
        # A yes to a card whose send can only fail is a yes to nothing.
        scr = _Screen()
        with mock.patch.object(send, "ENDPOINT", ""):
            self.go(self.app(scr), "/feedback x")
        self.assertEqual(scr.cards, [])
        self.assertIn("sends no feedback", self.out())

    def test_no_screen_sends_nothing(self):
        self.go(self.app(None), "/feedback x")
        self.assertEqual(_Endpoint.seen, [])
        self.assertIn("not sent", self.out())

    def test_a_duplicate_says_already_sent(self):
        _Endpoint.answers.append(
            {"ticket": 21, "secret": SECRET, "duplicate": True}
        )
        self.go(self.app(_Screen()), "/feedback the same thing")
        self.assertIn("already sent as ticket #21", self.out())

    def test_the_same_words_again_from_here_are_said_on_the_card(self):
        _Endpoint.answers += [
            {"ticket": 4, "secret": SECRET},
            {"ticket": 4, "secret": "f" * 64, "duplicate": True},
        ]
        scr = _Screen()
        self.go(self.app(scr), "/feedback twice")
        self.go(self.app(scr), "/feedback twice")
        self.assertIn("#4", scr.cards[1][1])

    def test_a_refusal_is_said_and_nothing_kept(self):
        _Endpoint.answers.append({"error": "rate"})
        self.go(self.app(_Screen()), "/feedback x")
        self.assertIn("not sent", self.out())
        self.assertIn("50", self.out())
        self.assertFalse((paths.telemetry_dir() / "tickets.json").exists())

    def test_a_sentence_that_opens_with_status_is_feedback(self):
        _Endpoint.answers.append({"ticket": 30, "secret": SECRET})
        self.go(self.app(_Screen()), "/feedback status bar flickers")
        self.assertEqual(_Endpoint.seen[-1]["body"], "status bar flickers")


class Bare(_Case):
    def test_bare_asks_for_the_words_on_the_question_card(self):
        scr = _Screen(typed="the palette loses its place")
        _Endpoint.answers.append({"ticket": 3, "secret": SECRET})
        self.go(self.app(scr), "/feedback")
        self.assertEqual(len(scr.questions), 1)
        self.assertEqual(scr.questions[0].kind, "text")
        self.assertEqual(
            _Endpoint.seen[-1]["body"], "the palette loses its place"
        )

    def test_nothing_written_sends_nothing(self):
        self.go(self.app(_Screen(typed="  ")), "/feedback")
        self.assertEqual(_Endpoint.seen, [])


class Status(_Case):
    def setUp(self):
        super().setUp()
        _Endpoint.legacy = True

    def _one(self, reply):
        _Endpoint.answers.append({"ticket": 9, "secret": SECRET})
        self.go(self.app(_Screen()), "/feedback something broke")
        _Endpoint.seen.clear()
        _Endpoint.answers.append(
            {"ticket": 9, "reply": reply, "replied_at": "2026-11-29T10:00"}
        )

    def test_the_panel_lists_tickets_and_marks_a_new_reply(self):
        self._one("fixed in the next version")
        scr = _Screen()
        self.go(self.app(scr), "/feedback status")
        self.assertEqual(_Endpoint.seen[-1]["kind"], "reply")
        title, text = scr.panels[-1]
        self.assertIn("#9", text)
        self.assertIn("something broke", text)
        self.assertIn("fixed in the next version", text)
        self.assertIn("new", text)
        self.assertEqual(feedback.unseen(), [])
        # Seen now, so the next look does not mark it.
        _Endpoint.answers.append(
            {
                "ticket": 9,
                "reply": "fixed in the next version",
                "replied_at": "2026-11-29T10:00",
            }
        )
        self.go(self.app(scr), "/feedback status")
        self.assertNotIn("new", scr.panels[-1][1].split("#9")[0])

    def test_a_replys_escapes_never_reach_the_screen(self):
        self._one("ok\x1b]52;c;ZXZpbA==\x07 done \x1b[31mred\x9b2J")
        scr = _Screen()
        self.go(self.app(scr), "/feedback status")
        text = scr.panels[-1][1]
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x9b", text)
        self.assertIn("done", text)

    def test_a_long_reply_keeps_its_indent_and_the_panel_does_not_rewrap(
        self,
    ):
        self._one("word " * 60)
        scr = _Screen()
        self.go(self.app(scr), "/feedback status")
        self.assertIs(scr.panel_kw.get("wrap"), False)
        body = [ln for ln in scr.panels[-1][1].splitlines() if "word" in ln]
        self.assertGreater(len(body), 1)
        for ln in body:
            self.assertTrue(ln.startswith(" " * 11), ln)
            self.assertLessEqual(len(ln), 76)

    def test_a_wide_reply_wraps_by_cells(self):
        from yvsai.ui.render import visible_len

        self._one("漢字" * 40 + " 修正しました " + "あ" * 50)
        scr = _Screen()
        self.go(self.app(scr), "/feedback status")
        body = [
            ln
            for ln in scr.panels[-1][1].splitlines()
            if "漢" in ln or "あ" in ln or "修正" in ln
        ]
        self.assertGreater(len(body), 2)
        for ln in body:
            self.assertTrue(ln.startswith(" " * 11), ln)
            self.assertLessEqual(visible_len(ln), 76, ln)
        joined = "".join(ln.strip() for ln in body)
        self.assertEqual(joined.count("漢"), 40)
        self.assertEqual(joined.count("あ"), 50)

    def test_a_ticket_that_did_not_answer_is_named(self):
        self._one("unused")
        scr = _Screen()
        with mock.patch.object(send, "post", lambda *a, **k: None):
            self.go(self.app(scr), "/feedback status")
        text = scr.panels[-1][1]
        self.assertIn("#9", text)
        self.assertIn("did not answer", text)
        self.assertNotIn("no reply yet", text)

    def test_esc_reaches_the_wait(self):
        from yvsai.core import fetching

        self._one("unused")
        self.addCleanup(fetching.resume)

        def post(*a, **k):
            time.sleep(3)

        threading.Timer(0.2, fetching.abort_live).start()
        scr = _Screen()
        t0 = time.monotonic()
        with mock.patch.object(send, "post", post):
            self.go(self.app(scr), "/feedback status")
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertIn("stopped", scr.panels[-1][1])

    def test_no_screen_prints_no_reply_text(self):
        self._one("a private answer")
        self.go(self.app(None), "/feedback status")
        self.assertNotIn("private answer", self.out())
        self.assertIn("#9", self.out())

    def test_no_tickets_says_how_to_send_one(self):
        scr = _Screen()
        self.go(self.app(scr), "/feedback status")
        self.assertIn("/feedback", scr.panels[-1][1])


class TheDailyAsk(_Case):
    def setUp(self):
        super().setUp()
        _Endpoint.legacy = True

    def _fake(self):
        return NS(t=theme.get("fool"), screen=None, _feedback_rows=[])

    def _run(self, fake):
        from yvsai.commands import feedback as cmd

        cmd.start_check(fake)
        for t in threading.enumerate():
            if t.name == "feedback-replies":
                t.join(10)

    def test_a_new_reply_is_a_row_at_the_next_typed_line_once(self):
        _Endpoint.answers.append({"ticket": 5, "secret": SECRET})
        feedback.submit(feedback.compose("x", source="person"))
        _Endpoint.answers.append(
            {"ticket": 5, "reply": "thanks", "replied_at": "x"}
        )
        fake = self._fake()
        self._run(fake)
        self.assertEqual(fake._feedback_rows, [5])
        drawn = []
        from yvsai import app as app_mod
        from yvsai.commands import feedback as cmd

        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda verb, text, t, **kw: drawn.append((verb, text)),
        ):
            cmd.drain_rows(fake)
            cmd.drain_rows(fake)
        self.assertEqual(
            drawn,
            [("Feedback", "ticket #5: a new answer · /feedback status")],
        )
        self.assertNotIn("thanks", drawn[0][1])
        again = self._fake()
        cmd.start_check(again)
        self.assertEqual(again._feedback_rows, [])

    def test_a_reply_fetched_and_never_drawn_is_said_at_the_next_start(self):
        _Endpoint.answers.append({"ticket": 6, "secret": SECRET})
        feedback.submit(feedback.compose("x", source="person"))
        _Endpoint.answers.append(
            {"ticket": 6, "reply": "thanks", "replied_at": "x"}
        )
        self._run(self._fake())
        self.assertFalse(feedback.due())
        fake = self._fake()
        from yvsai.commands import feedback as cmd

        cmd.start_check(fake)
        self.assertEqual(fake._feedback_rows, [6])

    def test_no_open_ticket_starts_no_thread(self):
        fake = self._fake()
        with mock.patch.object(threading, "Thread") as th:
            from yvsai.commands import feedback as cmd

            cmd.start_check(fake)
        th.assert_not_called()

    def test_a_child_or_a_build_with_no_endpoint_asks_nothing(self):
        _Endpoint.answers.append({"ticket": 5, "secret": SECRET})
        feedback.submit(feedback.compose("x", source="person"))
        from yvsai.commands import feedback as cmd

        with (
            mock.patch.object(send, "ENDPOINT", ""),
            mock.patch.object(threading, "Thread") as th,
        ):
            cmd.start_check(self._fake())
        th.assert_not_called()

    def test_a_terminal_starts_it_after_the_update_check(self):
        from yvsai import app as app_mod

        src = inspect.getsource(app_mod.Repl.run)
        self.assertLess(
            src.index("self._start_update_check()"),
            src.index("_feedback.start_check(self)"),
        )

    def test_a_typed_line_draws_what_came_back(self):
        from yvsai import app as app_mod

        src = inspect.getsource(app_mod.Repl.send)
        self.assertLess(
            src.index("self._drain_update_rows()"),
            src.index("_feedback.drain_rows(self)"),
        )


def _thread(ticket, *msgs, status="open", fixed_in=None):
    """A thread answer as the server gives it: `msgs` are (id, from, body)."""
    return {
        "ticket": ticket,
        "status": status,
        "fixed_in": fixed_in,
        "messages": [
            {"id": i, "from": who, "body": body, "at": f"2026-11-29T1{i}:00"}
            for i, who, body in msgs
        ],
    }


class _Kept(_Case):
    def setUp(self):
        super().setUp()
        _Endpoint.answers.append({"ticket": 9, "secret": SECRET})
        self.go(self.app(_Screen()), "/feedback something broke")
        _Endpoint.seen.clear()
        self.buf.truncate(0)
        self.buf.seek(0)


class Answering(_Kept):
    def test_reply_puts_the_persons_words_on_their_ticket(self):
        scr = _Screen()
        _Endpoint.answers.append({"id": 40, "at": "2026-11-29T17:00:00Z"})
        self.go(self.app(scr), "/feedback reply 9 it is still broken")
        # The user typing their own words on their own ticket: no card.
        self.assertEqual(scr.cards, [])
        sent = _Endpoint.seen[-1]
        self.assertEqual(
            (sent["kind"], sent["ticket"], sent["secret"], sent["body"]),
            ("say", "9", SECRET, "it is still broken"),
        )
        self.assertIn("answered on ticket #9", self.out())
        self.assertNotIn(SECRET, self.out())
        mine = feedback.tickets()[0]["messages"][-1]
        self.assertEqual((mine["from"], mine["id"]), ("you", 40))

    def test_a_ticket_number_may_carry_its_hash(self):
        _Endpoint.answers.append({"id": 41, "at": "t"})
        self.go(self.app(_Screen()), "/feedback reply #9 still")
        self.assertEqual(_Endpoint.seen[-1]["kind"], "say")

    def test_a_ticket_this_install_does_not_hold_is_refused_politely(self):
        self.go(self.app(_Screen()), "/feedback reply 44 hello")
        self.assertEqual(_Endpoint.seen, [])
        self.assertIn("#44", self.out())
        self.assertIn("/feedback status", self.out())

    def test_no_words_says_how_and_sends_nothing(self):
        for line in (
            "/feedback reply 9",
            "/feedback reply 9   ",
            "/feedback reply",
        ):
            with self.subTest(line=line):
                self.go(self.app(_Screen()), line)
                self.assertEqual(_Endpoint.seen, [])
                self.assertIn("/feedback reply <ticket>", self.out())

    def test_reply_followed_by_words_is_a_report(self):
        scr = _Screen()
        _Endpoint.answers.append({"ticket": 50, "secret": "f" * 64})
        self.go(self.app(scr), "/feedback reply button does nothing")
        self.assertEqual(len(scr.cards), 1)
        self.assertEqual(
            _Endpoint.seen[-1]["body"], "reply button does nothing"
        )

    def test_an_older_server_is_said_in_our_words(self):
        _Endpoint.legacy = True
        self.go(self.app(_Screen()), "/feedback reply 9 hi")
        self.assertIn("not sent", self.out())
        self.assertIn("does not take answers", self.out())

    def test_a_build_with_no_endpoint_sends_nothing(self):
        with mock.patch.object(send, "ENDPOINT", ""):
            self.go(self.app(_Screen()), "/feedback reply 9 hi")
        self.assertEqual(_Endpoint.seen, [])
        self.assertIn("sends no feedback", self.out())


class TheThreadInThePanel(_Kept):
    def _status(self, answer, scr=None):
        _Endpoint.answers.append(answer)
        scr = scr or _Screen()
        self.go(self.app(scr), "/feedback status")
        return scr.panels[-1][1]

    def test_the_thread_oldest_first_by_side_and_how_to_answer(self):
        text = self._status(
            _thread(
                9,
                (1, "us", "can you say more?"),
                (2, "you", "it happens at 60 columns"),
                (3, "us", "thanks, looking"),
                status="need-info",
            )
        )
        self.assertEqual(_Endpoint.seen[-1]["kind"], "thread")
        a = text.index("can you say more?")
        b = text.index("it happens at 60 columns")
        c = text.index("thanks, looking")
        self.assertLess(a, b)
        self.assertLess(b, c)
        labels = [
            ln.strip().split(" ")[0]
            for ln in text.splitlines()
            if ln.startswith(" " * 9) and not ln.startswith(" " * 11)
        ]
        self.assertIn("yvsai", labels)
        self.assertIn("you", labels)
        self.assertIn("needs more from you", text)
        self.assertIn("/feedback reply 9", text)

    def test_fixed_names_update_only_when_it_is_newer(self):
        text = self._status(_thread(9, status="fixed", fixed_in="99.0.0"))
        self.assertIn("fixed in 99.0.0 · /update", text)
        text = self._status(_thread(9, status="fixed", fixed_in="0.0.1"))
        self.assertIn("fixed in 0.0.1", text)
        self.assertNotIn("/update", text)

    def test_wont_fix_is_said(self):
        text = self._status(_thread(9, status="wont-fix"))
        self.assertIn("will not be fixed", text)

    def test_a_messages_escapes_never_reach_the_screen(self):
        evil = "ok\x1b]52;c;ZXZpbA==\x07 done \x1b[31mred\x9b2J"
        text = self._status(_thread(9, (1, "us", evil)))
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x9b", text)
        self.assertIn("done", text)

    def test_the_panel_tells_so_no_row_follows(self):
        self._status(_thread(9, (1, "us", "an answer")))
        self.assertEqual(feedback.untold(), [])

    def test_no_screen_prints_no_message_and_names_the_status(self):
        _Endpoint.answers.append(
            _thread(
                9,
                (1, "us", "a private answer"),
                status="fixed",
                fixed_in="99.0.0",
            )
        )
        self.go(self.app(None), "/feedback status")
        self.assertNotIn("private answer", self.out())
        self.assertIn("#9", self.out())
        self.assertIn("fixed in 99.0.0", self.out())


class TheRows(_Kept):
    def _fake(self):
        return NS(t=theme.get("fool"), screen=None, _feedback_rows=[])

    def _drawn(self, answer):
        from yvsai import app as app_mod
        from yvsai.commands import feedback as cmd

        _Endpoint.answers.append(answer)
        fake = self._fake()
        cmd.start_check(fake)
        for t in threading.enumerate():
            if t.name == "feedback-replies":
                t.join(10)
        drawn = []
        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda verb, text, t, **kw: drawn.append(text),
        ):
            cmd.drain_rows(fake)
        return drawn

    def test_a_new_answer_never_quotes_the_server(self):
        drawn = self._drawn(_thread(9, (1, "us", "the secret plan")))
        self.assertEqual(drawn, ["ticket #9: a new answer · /feedback status"])

    def test_fixed_names_its_version_and_update_when_newer(self):
        drawn = self._drawn(_thread(9, status="fixed", fixed_in="99.0.0"))
        self.assertEqual(drawn, ["ticket #9 is fixed in 99.0.0 · /update"])

    def test_fixed_in_a_version_this_copy_has(self):
        drawn = self._drawn(_thread(9, status="fixed", fixed_in="0.0.1"))
        self.assertEqual(len(drawn), 1)
        self.assertIn("ticket #9 is fixed in 0.0.1", drawn[0])
        self.assertNotIn("/update", drawn[0])

    def test_a_queued_row_another_terminal_told_is_not_drawn(self):
        from yvsai import app as app_mod
        from yvsai.commands import feedback as cmd

        _Endpoint.answers.append(_thread(9, (1, "us", "x")))
        fake = self._fake()
        cmd.start_check(fake)
        for t in threading.enumerate():
            if t.name == "feedback-replies":
                t.join(10)
        self.assertEqual(fake._feedback_rows, [9])
        feedback.tell(9)
        drawn = []
        with mock.patch.object(
            app_mod.render,
            "notice_row",
            lambda verb, text, t, **kw: drawn.append(text),
        ):
            cmd.drain_rows(fake)
        self.assertEqual(drawn, [])
        self.assertEqual(fake._feedback_rows, [])


class TheTable(_Case):
    def test_status_and_reply_are_verbs_and_free_text_is_the_report(self):
        cmd = commands.get("feedback")
        self.assertIn("status", cmd.verbs)
        self.assertIn("reply", cmd.verbs)
        self.assertTrue(cmd.free)


class TheModelIsNotTold(unittest.TestCase):
    """`/feedback` is the user's conversation with us, never the model's."""

    def test_no_form_of_the_line_is_recorded(self):
        from yvsai.app import Repl

        told = []
        stub = NS(
            screen=None,
            _UNTOLD_COMMANDS=Repl._UNTOLD_COMMANDS,
            _QUIET_COMMANDS=Repl._QUIET_COMMANDS,
            _remember_turn=told.append,
            transcript=NS(lines=[]),
        )
        Repl._record_command(stub, "/feedback reply 8 still broken", 0)
        Repl._record_command(stub, "/feedback status", 0)
        Repl._record_command(stub, "/feedback the panel is cut", 0)
        self.assertEqual(told, [])
        Repl._record_command(stub, "/help", 0)  # the control
        self.assertEqual(len(told), 1)


if __name__ == "__main__":
    unittest.main()
