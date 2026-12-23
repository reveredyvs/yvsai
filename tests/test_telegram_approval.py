"""Approvals on the phone, over the daemon's socket."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS
from unittest import mock

from tests.fake_daemon import FakeDaemon
from yvsai.app import Repl
from yvsai.core.telegram import glue, proto
from yvsai.tools import permissions
from yvsai.tools.permissions import UNANSWERED


class FakeScreen:
    """The real modal's order, so the race meets what it meets there."""

    def __init__(self, returns=None, lose_taps=False, timeout=5.0):
        self._appr = None
        self._appr_event = threading.Event()
        self._appr_lock = threading.Lock()
        self._appr_choice = "deny"
        self.returns = returns
        self.lose_taps = lose_taps
        self.timeout = timeout
        self.taps: list[str] = []
        self.asked: list[dict] = []
        self.up = threading.Event()

    def ask_approval(
        self, command, description, timeout=300.0, asker=None, **worded
    ):
        self.asked.append({"asker": asker, **worded})
        with self._appr_lock:
            self._appr = {
                "command": command,
                "description": description,
                "asker": asker,
                "labels": dict(worded.get("labels") or {}),
            }
            self._appr_choice = "deny"
            self._appr_event.clear()
            self.up.set()
            if self.returns is not None:
                self._land(self.returns)
            if not self._appr_event.wait(self.timeout):
                self._appr = None
                return UNANSWERED
            return self._appr_choice

    def _resolve_approval(self, choice):
        if self.lose_taps:
            self.taps.append(choice)
            return
        self._land(choice)

    def _land(self, choice):
        self._appr_choice = choice
        self._appr = None
        self._appr_event.set()

    def esc(self, app):
        self._land(UNANSWERED)
        app._on_interrupt()


class _App:
    """The parts of a Repl an approval reaches, and nothing else; the prompt
    itself is the Repl's own."""

    approval_prompt = Repl.approval_prompt

    def __init__(self, screen=None):
        self.screen = screen
        self.settings = {"telegram_away_after": 300}
        self._interrupt = threading.Event()
        self._session_id = None
        self._session_uuid = "u-1"
        self.history: list = []
        self._tg = None
        self._last_activity = time.time()
        self.t = None

    def _hook(self, *a, **k):
        return None

    def _touched(self):
        pass

    def _schedule(self, fn):
        fn()

    def _on_interrupt(self):
        self._interrupt.set()

    def _submit(self, *a, **k):
        pass


def _answers(choice):
    """The daemon taps `choice` on every approval card it is sent."""
    return lambda m: (
        [{"t": "answer", "id": m["id"], "choice": choice, "at": 1.0}]
        if m.get("kind") == "approval" and m.get("buttons")
        else []
    )


class _Case(unittest.TestCase):
    def setUp(self):
        from yvsai.store.db import db

        db()
        d = tempfile.mkdtemp(prefix="tg-ap-")
        self.addCleanup(lambda: shutil.rmtree(d, True))
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": d})
        p.start()
        self.addCleanup(p.stop)
        proto.make_key()
        from yvsai.core.telegram import client as client_mod

        # A fake that stops is looked for again; it must never start a
        # real daemon in its place.
        r = mock.patch.object(
            client_mod.launch, "ensure_running", lambda timeout=5.0: False
        )
        r.start()
        self.addCleanup(r.stop)
        s = mock.patch.object(glue, "_screen", lambda *a, **k: None)
        s.start()
        self.addCleanup(s.stop)
        self.notified: list[str] = []
        from yvsai.core import plugin_hooks

        n = mock.patch.object(
            plugin_hooks,
            "notify",
            lambda app, message="", **k: self.notified.append(message),
        )
        n.start()
        self.addCleanup(n.stop)
        self.addCleanup(permissions.mark_answered, "")

    def attached(self, screen=None, **kw):
        fake = FakeDaemon(**kw).start()
        self.addCleanup(fake.stop)
        app = _App(screen)
        self.addCleanup(glue.drop_tool)
        self.assertIsNotNone(glue.attach(app))
        self.addCleanup(lambda: glue.detach(app))
        return app, fake

    def cards(self, fake):
        return [m for m in list(fake.received) if m.get("t") == "card"]

    def closed(self, fake, timeout=3.0):
        return fake.wait_for(lambda m: m["t"] == "card_close", timeout)


class HardlineNeverSent(_Case):
    """All three guards are asked, since each reads its own shape."""

    def test_none_of_them_reaches_the_phone(self):
        ssh = os.path.expanduser("~/.ssh/authorized_keys")
        for command in (
            "rm -rf /",
            "chmod -R 777 /",
            ssh,
            f"Write({ssh})",
            "Write(~/.ssh/x)",
        ):
            with self.subTest(command=command):
                self.assertIsNone(glue.phone_card_kind(command, "bash"))
        app, fake = self.attached(FakeScreen(returns="deny"))
        self.assertEqual(app.approval_prompt("rm -rf /", "danger"), "deny")
        self.assertEqual(
            app.approval_prompt(f"Write({ssh})", "a key", tool="write_file"),
            "deny",
        )
        fake.wait_for(lambda m: False, 0.3)
        self.assertEqual(self.cards(fake), [])

    def test_an_ordinary_command_is_sent(self):
        self.assertEqual(
            glue.phone_card_kind("ls -la", "bash"),
            ("approval", ["once", "session", "deny"]),
        )


class TerminalOnlyIsALine(_Case):
    def test_feedback_sends_a_line_and_never_the_report(self):
        self.assertEqual(
            glue.phone_card_kind("the whole report", "feedback_send"),
            ("line", []),
        )
        app, fake = self.attached(FakeScreen(returns="deny"))
        got = app.approval_prompt(
            "the whole report, every word",
            "send it",
            tool="feedback_send",
        )
        self.assertEqual(got, "deny")
        card = fake.wait_for(lambda m: m["t"] == "card")
        self.assertIsNotNone(card)
        self.assertEqual(card["kind"], "approval")
        self.assertEqual(card["buttons"], [])
        self.assertEqual(
            card["line"], permissions.TERMINAL_ONLY["feedback_send"]
        )
        self.assertNotIn("command", card)
        self.assertNotIn("the whole report", json.dumps(card))
        self.assertIsNone(proto.check(card, proto.IN))
        self.assertEqual(
            self.notified,
            [
                "yvsai needs your permission: "
                + permissions.TERMINAL_ONLY["feedback_send"]
            ],
        )


class TerminalOnlyWithNoTerminal(_Case):
    """A session with no terminal answered a terminal-only card UNANSWERED and
    told the phone nothing: the user never learned an act was waiting on a
    terminal nobody had open."""

    def test_the_line_is_sent_and_nothing_is_done(self):
        app, fake = self.attached(None)
        t0 = time.monotonic()
        got = app.approval_prompt(
            "the whole report, every word", "send it", tool="feedback_send"
        )
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertEqual(got, UNANSWERED)
        card = fake.wait_for(lambda m: m["t"] == "card")
        self.assertIsNotNone(card)
        self.assertEqual(card["buttons"], [])
        self.assertTrue(
            card["line"].startswith(permissions.TERMINAL_ONLY["feedback_send"])
        )
        self.assertIn("no terminal", card["line"])
        self.assertNotIn("command", card)
        self.assertNotIn("the whole report", json.dumps(card))
        self.assertIsNone(proto.check(card, proto.IN))


class AttestedHasNoSession(_Case):
    def test_once_and_deny_only(self):
        self.assertEqual(
            glue.phone_card_kind("install the plugin", "plugin_install"),
            ("approval", ["once", "deny"]),
        )
        app, fake = self.attached(FakeScreen(returns="deny"))
        app.approval_prompt(
            "install the plugin", "it runs", tool="plugin_install"
        )
        card = fake.wait_for(lambda m: m["t"] == "card")
        self.assertEqual(card["buttons"], ["once", "deny"])
        self.assertEqual(card["command"], "install the plugin")

    def test_a_session_tap_on_an_attested_card_is_not_taken(self):
        # The daemon's buttons are the card's; a choice the card never
        # offered is not an answer, whoever sent it.
        app, fake = self.attached(FakeScreen(timeout=0.6))
        fake.answers["card"] = _answers("session")
        got = app.approval_prompt(
            "install the plugin", "it runs", tool="plugin_install"
        )
        self.assertEqual(got, UNANSWERED)


class PhoneFirst(_Case):
    def test_a_phone_tap_resolves_the_terminals_card(self):
        screen = FakeScreen()
        app, fake = self.attached(screen)
        fake.answers["card"] = _answers("session")
        t0 = time.monotonic()
        got = app.approval_prompt("ls -la", "list it", tool="bash")
        self.assertEqual(got, "session")
        self.assertLess(time.monotonic() - t0, 3)
        card = fake.wait_for(lambda m: m["t"] == "card")
        self.assertEqual(card["command"], "ls -la")
        self.assertEqual(card["description"], "list it")
        self.assertEqual(card["buttons"], ["once", "session", "deny"])
        self.assertIn("away", card)
        self.assertIn("idle", card)
        close = self.closed(fake)
        self.assertEqual(close["id"], card["id"])
        self.assertEqual(close["choice"], "session")
        self.assertEqual(close["by"], "phone")
        self.assertIsNone(proto.check(close, proto.IN))
        self.assertEqual(permissions.answered_by(), "phone")

    def test_a_session_from_the_phone_is_stored_as_the_terminals(self):
        from yvsai.core.session import Session
        from yvsai.tools.registry import Tool, registry

        class Poke(Tool):
            name = "poke_thing"
            dangerous = True
            description = "pokes"
            parameters = {"type": "object", "properties": {}}

            def run(self, **kw):
                return "poked"

        had = registry.tools.get("poke_thing")
        registry.tools["poke_thing"] = Poke()
        self.addCleanup(
            lambda: (
                registry.tools.pop("poke_thing", None)
                if had is None
                else registry.tools.__setitem__("poke_thing", had)
            )
        )
        was = permissions.approvals.session_mode
        self.addCleanup(setattr, permissions.approvals, "session_mode", was)
        permissions.approvals.session_mode = "manual"
        key = permissions.approvals.tool_key("poke_thing", "the-thing")
        self.addCleanup(permissions.approvals._tool_session.discard, key)

        app, fake = self.attached(FakeScreen())
        fake.answers["card"] = _answers("session")
        ok, refusal, route = Session._call_permitted(
            NS(
                approval_prompt=app.approval_prompt,
                _card_preview=lambda *a: {},
            ),
            "poke_thing",
            "the-thing",
            args={},
        )
        self.assertTrue(ok, refusal)
        self.assertEqual(route, permissions.BY_USER)
        self.assertEqual(
            permissions.approvals.permit_reason("poke_thing", "the-thing"),
            permissions.BY_SESSION,
        )


class TerminalFirst(_Case):
    def test_the_terminals_answer_closes_the_phones_card(self):
        app, fake = self.attached(FakeScreen(returns="deny"))
        self.assertEqual(
            app.approval_prompt("ls", "list", tool="bash"), "deny"
        )
        close = self.closed(fake)
        self.assertEqual(close["choice"], "deny")
        self.assertEqual(close["by"], "terminal")
        self.assertEqual(permissions.answered_by(), "")

    def test_a_late_tap_never_answers_the_next_card(self):
        # The first card is answered at the terminal; the phone's tap
        # for it arrives after, while a second card is up.
        screen = FakeScreen(returns="once")
        app, fake = self.attached(screen)
        app.approval_prompt("ls one", "list", tool="bash")
        first = fake.wait_for(lambda m: m["t"] == "card")
        self.closed(fake)
        screen.returns = None
        screen.timeout = 0.8

        def late():
            screen.up.clear()
            screen.up.wait(3)
            fake.push(
                {"t": "answer", "id": first["id"], "choice": "once", "at": 1}
            )

        threading.Thread(target=late, daemon=True).start()
        self.assertEqual(
            app.approval_prompt("ls two", "list", tool="bash"), UNANSWERED
        )

    def test_a_tap_never_answers_another_askers_card(self):
        # A child's card holds the modal; this conversation's own card
        # is waiting behind it. The phone's tap is for this
        # conversation's.
        screen = FakeScreen(timeout=0.8)
        app, fake = self.attached(screen)
        got = {}

        def kid():
            got["kid"] = screen.ask_approval(
                "rm build", "a child", asker="agent kid"
            )

        child = threading.Thread(target=kid, daemon=True)
        child.start()
        screen.up.wait(3)
        fake.answers["card"] = _answers("once")

        def ours():
            got["c"] = app.approval_prompt("ls", "list", tool="bash")

        t = threading.Thread(target=ours, daemon=True)
        t.start()
        child.join(5)
        t.join(5)
        self.assertEqual(screen.asked[0]["asker"], "agent kid")
        self.assertEqual(got.get("kid"), UNANSWERED)
        self.assertEqual(got.get("c"), "once")
        # And it landed on this conversation's own card, not by the
        # recovery after it timed out.
        self.assertEqual(self.closed(fake)["by"], "phone")
        self.assertLess(len(screen.asked), 3)


class EscVetoesATap(_Case):
    def test_a_stop_is_not_turned_into_a_yes(self):
        screen = FakeScreen(lose_taps=True)
        app, fake = self.attached(screen)
        fake.answers["card"] = _answers("once")

        def press():
            end = time.monotonic() + 3
            while not screen.taps and time.monotonic() < end:
                time.sleep(0.01)
            screen.esc(app)

        threading.Thread(target=press, daemon=True).start()
        got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(screen.taps, ["once"])
        self.assertEqual(got, UNANSWERED)
        close = self.closed(fake)
        self.assertIsNone(close["choice"])
        self.assertEqual(close["by"], "none")

    def test_a_tap_whose_wakeup_was_lost_still_counts(self):
        # The control: the same tap, the card expiring under it with no
        # stop pressed, is the user's answer.
        screen = FakeScreen(lose_taps=True, timeout=0.6)
        app, fake = self.attached(screen)
        fake.answers["card"] = _answers("once")
        got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(got, "once")
        self.assertEqual(self.closed(fake)["by"], "phone")

    def test_a_stop_from_the_phone_stops_the_card(self):
        screen = FakeScreen()
        app, fake = self.attached(screen)

        def stop():
            screen.up.wait(3)
            fake.push({"t": "stop"})

        threading.Thread(target=stop, daemon=True).start()
        t0 = time.monotonic()
        got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(got, UNANSWERED)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertTrue(app._interrupt.is_set())


class SilenceIsUnanswered(_Case):
    def test_a_none_answer_is_unanswered_never_deny(self):
        screen = FakeScreen(timeout=0.8)
        app, fake = self.attached(screen)
        fake.answers["card"] = lambda m: [
            {"t": "answer", "id": m["id"], "choice": None, "at": 1}
        ]
        got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(got, UNANSWERED)
        self.assertNotEqual(got, "deny")
        self.assertFalse(permissions.approved(got))

    def test_not_reachable_leaves_the_terminal_alone(self):
        screen = FakeScreen()
        app, fake = self.attached(screen)
        fake.answers["card"] = lambda m: [
            {"t": "said", "id": m["id"], "ok": False, "why": "not reachable"}
        ]

        def key():
            screen.up.wait(3)
            time.sleep(0.2)
            screen._land("once")

        threading.Thread(target=key, daemon=True).start()
        self.assertEqual(
            app.approval_prompt("ls", "list", tool="bash"), "once"
        )
        self.assertEqual(self.closed(fake)["by"], "terminal")

    def test_a_daemon_that_dies_leaves_the_terminals_card(self):
        # Review Focus 1, with a terminal: the phone going is no
        # answer, and the user at the keyboard still decides.
        screen = FakeScreen()
        app, fake = self.attached(screen)
        seen = {}

        def die_then_key():
            fake.wait_for(lambda m: m["t"] == "card")
            fake.stop()
            time.sleep(0.4)
            seen["up"] = screen._appr is not None
            screen._land("once")

        threading.Thread(target=die_then_key, daemon=True).start()
        self.assertEqual(
            app.approval_prompt("ls", "list", tool="bash"), "once"
        )
        self.assertTrue(seen.get("up"))
        self.assertEqual(permissions.answered_by(), "")

    def test_a_daemon_that_dies_mid_card_is_unanswered_at_once(self):
        # Review Focus 1, headless: no terminal, the phone is all there
        # is, and it goes. Not a refusal, and not a 300 s wait.
        app, fake = self.attached(None)
        threading.Thread(
            target=lambda: (
                fake.wait_for(lambda m: m["t"] == "card"),
                fake.stop(),
            ),
            daemon=True,
        ).start()
        t0 = time.monotonic()
        got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(got, UNANSWERED)
        self.assertLess(time.monotonic() - t0, 5)


class HeadlessWaitsOnThePhone(_Case):
    def test_no_terminal_asks_the_phone_alone(self):
        app, fake = self.attached(None)
        fake.answers["card"] = _answers("once")
        self.assertEqual(
            app.approval_prompt("ls", "list", tool="bash"), "once"
        )
        close = self.closed(fake)
        self.assertEqual(close["by"], "phone")
        self.assertEqual(permissions.answered_by(), "phone")

    def test_with_no_phone_nobody_is_asked(self):
        app = _App(None)
        with mock.patch.object(
            permissions.approvals, "note_deferred"
        ) as deferred:
            got = app.approval_prompt("ls", "list", tool="bash")
        self.assertEqual(got, UNANSWERED)
        deferred.assert_called_once()

    def test_a_terminal_only_card_headless_is_its_line_and_stays_owed(self):
        app, fake = self.attached(None)
        with mock.patch.object(
            permissions.approvals, "note_deferred"
        ) as deferred:
            got = app.approval_prompt(
                "body-of-the-report", "send", tool="feedback_send"
            )
        self.assertEqual(got, UNANSWERED)
        deferred.assert_called_once()
        fake.wait_for(lambda m: False, 0.3)
        (card,) = self.cards(fake)
        self.assertEqual(card["buttons"], [])
        self.assertNotIn("body-of-the-report", json.dumps(card))


# -- the route ---------------------------------------------------------


def _sse(chunks):
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _calls(name, args):
    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                        ]
                    },
                    "index": 0,
                }
            ]
        },
        {
            "choices": [
                {"delta": {}, "finish_reason": "tool_calls", "index": 0}
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        },
    ]


def _says(text):
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]


def _stub():
    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msgs = json.loads(raw or b"{}").get("messages") or []
            done = sum(1 for m in msgs if m.get("role") == "assistant")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            doing = "Poking the thing to see whether it answers the phone"
            chunks = (
                _calls("poke_thing", {"doing": doing})
                if not done
                else _says("poked it")
            )
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class TheRouteSaysPhone(_Case):
    def test_the_phrase(self):
        self.assertEqual(
            permissions.permit_phrase(permissions.BY_PHONE),
            "the user approved this call from their phone",
        )

    def test_a_yes_from_the_phone_is_said_on_the_call(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import Tool, registry

        class Poke(Tool):
            name = "poke_thing"
            dangerous = True
            description = "pokes the thing"
            parameters = {"type": "object", "properties": {}}

            def run(self, **kw):
                return "poked"

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(Poke())

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)
        was = permissions.approvals.session_mode
        self.addCleanup(setattr, permissions.approvals, "session_mode", was)
        permissions.approvals.session_mode = "manual"
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        class _S(Session):
            approval_prompt = Repl.approval_prompt

        s = _S()
        s._session_uuid = "u-4"
        s._last_activity = time.time()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        fake = FakeDaemon().start()
        self.addCleanup(fake.stop)
        fake.answers["card"] = _answers("once")
        self.addCleanup(glue.drop_tool)
        self.assertIsNotNone(glue.attach(s))
        self.addCleanup(lambda: glue.detach(s))
        s._send("poke it")
        tool = [
            m
            for m in s.history
            if getattr(m, "role", "") == "tool"
            and getattr(m, "name", "") == "poke_thing"
        ]
        self.assertEqual(len(tool), 1, [m.role for m in s.history])
        self.assertIn(
            'route="the user approved this call from their phone"',
            tool[0].content,
        )


if __name__ == "__main__":
    unittest.main()
