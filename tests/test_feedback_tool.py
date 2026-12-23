"""`feedback_send`, the model's door to a report, and it always asks."""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.report import send  # noqa: E402

SECRET = "d" * 64


class _Endpoint(BaseHTTPRequestHandler):
    seen: list = []
    answers: list = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        type(self).seen.append(json.loads(self.rfile.read(n) or b"{}"))
        reply = type(self).answers.pop(0) if type(self).answers else {}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class _Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Endpoint)
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/ingest"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        import shutil
        import tempfile

        from yvsai.core import feedback
        from yvsai.tools import feedback_tool, permissions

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
        feedback._LAST.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        trace = Path(tmp.name) / "trace.jsonl"
        trace.write_text(
            json.dumps({"t": 1, "kind": "tool_run", "tool": "bash"}) + "\n"
        )
        t = mock.patch.object(paths, "session_trace_file", lambda: trace)
        t.start()
        self.addCleanup(t.stop)
        self.addCleanup(sys.modules.pop, "yvsai.core.doctor", None)
        sys.modules.pop("yvsai.core.doctor", None)
        q = mock.patch("yvsai.core.agents.is_child", return_value=False)
        q.start()
        self.addCleanup(q.stop)
        self.mod = feedback_tool
        self.tool = feedback_tool.FeedbackSend()
        self.addCleanup(feedback_tool.forget_prepared)
        self.addCleanup(setattr, feedback_tool.FeedbackSend, "app", None)
        feedback_tool.FeedbackSend.app = NS(
            _print_run=False, _cron_task="", settings={}
        )
        self.perm = permissions
        for f in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr,
                permissions.approvals,
                f,
                getattr(permissions.approvals, f),
            )

    def through_the_gate(self, args: dict, answer: str = "once"):
        """The turn loop's own gate, under yolo, with a recording card."""
        from yvsai.core.session import Session
        from yvsai.tools.registry import registry

        had = registry.tools.get("feedback_send")
        registry.tools["feedback_send"] = self.tool
        self.addCleanup(
            lambda: (
                registry.tools.pop("feedback_send", None)
                if had is None
                else registry.tools.__setitem__("feedback_send", had)
            )
        )
        self.perm.approvals.session_mode = "yolo"
        self.perm.approvals.session_yolo = True
        cards: list = []

        def prompt(what, why, **k):
            cards.append((what, why, k))
            return answer

        got = Session._call_permitted(
            NS(approval_prompt=prompt, _card_preview=lambda *a: {}),
            "feedback_send",
            self.tool.header(args),
            args=args,
        )
        return got, cards


class TheTier(unittest.TestCase):
    def test_it_is_attested_and_parked(self):
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import KIT_CORE

        self.assertTrue(permissions.attested("feedback_send"))
        self.assertIn("feedback_send", permissions.ATTESTED_TOOLS)
        self.assertIn("feedback_send", [t.name for t in BUILTIN_TOOLS])
        self.assertNotIn("feedback_send", KIT_CORE)

    def test_yolo_asks_at_all_three_routes_and_always_is_never_kept(self):
        from yvsai.tools import permissions

        a = permissions.Approvals()
        a.session_mode, a.session_yolo = "yolo", True
        self.assertFalse(a.check_tool("feedback_send", ""))
        v = a.check_tool_verdict("feedback_send", "")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)
        for choice in ("always", "always_tool", "session"):
            a.record_tool("feedback_send", "", choice)
        self.assertFalse(a.check_tool("feedback_send", ""))
        self.assertTrue(a.check_tool_verdict("feedback_send", "").needs_prompt)

    def test_its_result_is_the_programs_own_answer(self):
        from yvsai.core import provenance

        self.assertFalse(provenance.wraps("feedback_send"))

    def test_its_words_name_no_vendor(self):
        from yvsai.tools.feedback_tool import FeedbackSend

        words = (
            FeedbackSend.description + json.dumps(FeedbackSend.parameters)
        ).lower()
        for name in ("claude", "anthropic", "openai", "gpt", "gemini"):
            self.assertNotIn(name, words)

    def test_its_description_says_when_to_offer_it(self):
        from yvsai.tools.feedback_tool import FeedbackSend

        low = " ".join(FeedbackSend.description.lower().split())
        self.assertIn("offer", low)
        self.assertIn("bug", low)
        self.assertIn("always asks", low)


class Unready(_Case):
    def _refused(self, args: dict) -> str:
        with mock.patch(
            "yvsai.core.feedback.compose", side_effect=AssertionError
        ):
            return self.tool.unready(args)

    def test_a_child_is_refused_before_anything_is_composed(self):
        with mock.patch("yvsai.core.agents.is_child", return_value=True):
            why = self._refused({"text": "x"})
        self.assertIn("nobody there", why)
        self.assertTrue(why.startswith("error:"))

    def test_a_print_run_is_refused(self):
        self.mod.FeedbackSend.app = NS(_print_run=True, _cron_task="")
        why = self._refused({"text": "x"})
        self.assertIn("nobody", why)
        self.assertIn("/feedback", why)

    def test_a_scheduled_run_is_refused(self):
        self.mod.FeedbackSend.app = NS(_print_run=False, _cron_task="nightly")
        self.assertIn("nobody", self._refused({"text": "x"}))

    def test_a_phone_session_is_refused(self):
        """The card is answered at the terminal alone, and a session the phone
        daemon started has no terminal."""
        self.mod.FeedbackSend.app = NS(
            _print_run=False, _cron_task="", _phone_session=True
        )
        self.assertIn("nobody", self._refused({"text": "x"}))

    def test_no_words_are_refused(self):
        self.assertIn("text", self._refused({"text": "  "}))

    def test_a_build_with_no_endpoint_is_refused(self):
        with mock.patch.object(send, "ENDPOINT", ""):
            why = self._refused({"text": "x"})
        self.assertIn("sends no feedback", why)

    def test_a_report_that_cannot_be_put_together_is_refused_in_words(self):
        with mock.patch(
            "yvsai.core.feedback.compose", side_effect=RuntimeError("x")
        ):
            why = self.tool.unready({"text": "x"})
        self.assertEqual(
            why, "error: the report could not be put together: RuntimeError."
        )


class ThePreparedReport(_Case):
    def test_the_wait_is_counted_from_the_card_not_the_compose(self):
        clock = [1000.0]
        with mock.patch.object(self.mod.time, "monotonic", lambda: clock[0]):
            self.assertEqual(self.tool.unready({"text": "late"}), "")
            clock[0] += self.mod._PREP_TTL - 10
            self.tool.card({"text": "late"})
            clock[0] += self.mod._PREP_TTL - 10
            _Endpoint.answers.append({"ticket": 40, "secret": SECRET})
            got = self.tool.run(text="late")
        self.assertIn("#40", got)

    def test_a_report_never_shown_is_not_sent(self):
        self.assertEqual(self.tool.unready({"text": "unseen"}), "")
        got = self.tool.run(text="unseen")
        self.assertIn("nothing was shown", got)
        self.assertEqual(_Endpoint.seen, [])

    def test_each_new_call_composes_afresh(self):
        from yvsai.core import feedback

        real = feedback.compose
        calls = []

        def counting(*a, **k):
            calls.append(a)
            return real(*a, **k)

        with mock.patch("yvsai.core.feedback.compose", counting):
            self.tool.unready({"text": "twice"})
            self.tool.card({"text": "twice"})
            self.tool.unready({"text": "twice"})
        self.assertEqual(len(calls), 2)

    def test_a_new_conversation_forgets_what_was_prepared(self):
        import inspect

        from yvsai.commands import session as cmds
        from yvsai.core import shared
        from yvsai.core.session import Session

        for fn in (
            cmds.reset_for_new,
            cmds.cmd_resume,
            shared.attach,
            Session.do_compact,
        ):
            with self.subTest(fn=fn.__qualname__):
                self.assertIn("forget_prepared()", inspect.getsource(fn))

    def test_a_report_past_its_size_is_refused_in_our_words(self):
        from yvsai.core import feedback

        why = self.tool.unready({"text": "x" * (feedback.BODY_MAX + 5)})
        self.assertTrue(why.startswith("error:"))
        self.assertIn(f"{feedback.BODY_MAX:,}", why)


class TheCardIsWhatGoes(_Case):
    def test_yolo_puts_the_card_and_it_is_the_report(self):
        from yvsai.core import feedback

        args = {"text": "the fold never opens", "include_trace": True}
        (ok, _why, route), cards = self.through_the_gate(args)
        self.assertTrue(ok)
        self.assertEqual(route, self.perm.BY_USER)
        self.assertEqual(len(cards), 1, "yolo did not skip the card")
        shown = cards[0][0]
        want = feedback.compose(
            "the fold never opens", source="model", app=self.tool.app
        )
        self.assertIn(want.body, shown)
        self.assertIn("this session's trace", shown)
        # And what goes is what the card showed.
        _Endpoint.answers.append({"ticket": 41, "secret": SECRET})
        said = self.tool.run(**args)
        sent = _Endpoint.seen[-1]
        self.assertEqual(sent["source"], "model")
        self.assertIn(sent["body"], shown)
        for v in sent["attachments"].values():
            self.assertIn(v, shown)
        self.assertIn("#41", said)
        self.assertNotIn(SECRET, said)

    def test_without_the_trace_the_card_and_the_send_have_none(self):
        args = {"text": "x", "include_trace": False}
        (_ok, _w, _r), cards = self.through_the_gate(args)
        self.assertNotIn("this session's trace", cards[0][0])
        _Endpoint.answers.append({"ticket": 2, "secret": SECRET})
        self.tool.run(**args)
        self.assertNotIn("trace", _Endpoint.seen[-1]["attachments"])

    def test_a_no_sends_nothing(self):
        args = {"text": "x"}
        (ok, why, _r), _cards = self.through_the_gate(args, answer="deny")
        self.assertFalse(ok)
        self.assertEqual(_Endpoint.seen, [])

    def test_the_card_is_composed_once(self):
        args = {"text": "x"}
        first = self.tool.card(args)
        with mock.patch(
            "yvsai.core.feedback.compose", side_effect=AssertionError
        ):
            self.assertEqual(self.tool.card(args), first)

    def test_a_call_nothing_was_shown_for_sends_nothing(self):
        got = self.tool.run(text="never carded")
        self.assertTrue(got.startswith("error:"), got)
        self.assertEqual(_Endpoint.seen, [])

    def test_a_duplicate_says_it_was_already_sent(self):
        _Endpoint.answers.append(
            {"ticket": 8, "secret": SECRET, "duplicate": True}
        )
        self.tool.card({"text": "again"})
        got = self.tool.run(text="again")
        self.assertIn("already sent as ticket #8", got)
        self.assertNotIn(SECRET, got)

    def test_a_refusal_is_said_in_our_words(self):
        _Endpoint.answers.append({"error": "rate", "note": "<i>x</i>"})
        self.tool.card({"text": "x"})
        got = self.tool.run(text="x")
        self.assertTrue(got.startswith("error:"), got)
        self.assertIn("50", got)
        self.assertNotIn("<i>", got)


class TheRow(_Case):
    def test_the_row_is_the_first_words(self):
        row = str(self.tool.row({"text": "the band shears\nmore detail"}))
        self.assertIn("the band shears", row)
        self.assertNotIn("more detail", row)

    def test_the_view_is_the_ticket(self):
        v = self.tool.view({}, "sent as ticket #12")
        self.assertEqual(v["summary"], "sent as ticket #12")


class TheReportStaysOnTheTerminal(unittest.TestCase):
    """A plugin's Notification hook and the phone were handed the card's
    command, which for `feedback_send` is the whole report, before anybody
    answered."""

    REPORT = "the band shears\n\n── sent with it ──\n" + "trace row\n" * 900

    def setUp(self):
        from yvsai import app as A
        from yvsai.core import plugin_hooks
        from yvsai.core.telegram import glue as tgglue

        self.told, self.raced, self.cards, self.alone = [], [], [], []
        screen = NS(
            ask_approval=lambda c, d, **k: self.cards.append(c) or "once"
        )
        self.app = NS(
            _hook=lambda *a, **k: None,
            screen=screen,
            _touched=lambda: None,
        )

        def raced(app, c, d, a=None, **k):
            self.raced.append(k.get("kind"))
            return app.screen.ask_approval(c, d, asker=a)

        for target, name, fn in (
            (plugin_hooks, "notify", lambda s, **k: self.told.append(k)),
            (tgglue, "phone", lambda app: object()),
            (tgglue, "approval_raced", raced),
            (
                tgglue,
                "approval_alone",
                lambda app, c, d, a=None, **k: (
                    self.alone.append(k.get("kind")) or "once"
                ),
            ),
        ):
            p = mock.patch.object(target, name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.ask = lambda tool: A.Repl.approval_prompt(
            self.app, self.REPORT, "send it", tool=tool
        )

    def test_a_report_reaches_neither_the_hooks_nor_the_phone(self):
        self.assertEqual(self.ask("feedback_send"), "once")
        self.assertEqual(self.cards, [self.REPORT])  # the terminal's card
        self.assertEqual(self.raced, [("line", [])])  # a line, no buttons
        line = "a feedback report waits for your answer on the terminal"
        self.assertEqual(len(self.told), 1)
        self.assertIn(line, self.told[0]["message"])
        self.assertNotIn("band shears", self.told[0]["message"])

    def test_with_no_terminal_the_phone_cannot_approve_it(self):
        self.app.screen = None
        from yvsai.tools import permissions

        with mock.patch.object(
            permissions.approvals, "note_deferred", lambda *a: None
        ):
            self.assertEqual(self.ask("feedback_send"), permissions.UNANSWERED)
        self.assertEqual(self.alone, [("line", [])])

    def test_any_other_tool_is_asked_on_the_phone_as_it_was(self):
        self.ask("bash")
        self.assertEqual(
            self.raced, [("approval", ["once", "session", "deny"])]
        )


class TheCardsWrapIsKept(unittest.TestCase):
    """A report's card is the whole report, and the approval card wrapped its
    command on every frame: 59,160 characters took 32 ms, asked twice a frame.
    """

    def test_the_rows_are_wrapped_once_per_card_and_width(self):
        from yvsai.ui import screen as S

        calls = []
        real = S._soft_chunks

        def counting(text, cells):
            calls.append(cells)
            return real(text, cells)

        card = NS(_appr={"command": "a line\n" * 50})
        with mock.patch.object(S, "_soft_chunks", counting):
            first = S.Screen._appr_rows(card, 80)
            n = len(calls)
            self.assertEqual(S.Screen._appr_rows(card, 80), first)
            self.assertEqual(len(calls), n, "wrapped again at one width")
            S.Screen._appr_rows(card, 60)
            self.assertGreater(len(calls), n, "a new width wraps again")
            card._appr = {"command": "another card"}
            self.assertEqual(S.Screen._appr_rows(card, 60), ["another card"])


if __name__ == "__main__":
    unittest.main()
