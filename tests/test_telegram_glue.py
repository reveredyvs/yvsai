from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.fake_daemon import FakeDaemon
from yvsai.core.client import Message
from yvsai.core.telegram import glue, proto


def _call(cid: str, name: str, args: dict | None = None) -> dict:
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args or {})},
    }


def _asks(*calls) -> Message:
    return Message("assistant", "", tool_calls=list(calls))


def _result(cid: str, text: str) -> Message:
    return Message("tool", text, tool_call_id=cid)


class FallbackRule(unittest.TestCase):
    def test_no_call_sends_the_text(self):
        msgs = [Message("user", "hi"), Message("assistant", "  Hello.  ")]
        self.assertEqual(glue.fallback_answer(msgs), "Hello.")

    def test_a_call_in_the_last_round_then_sent_is_nothing(self):
        msgs = [
            Message("user", "the result?"),
            _asks(_call("a", "read_file", {"path": "x"})),
            _result("a", "1\tx"),
            _asks(_call("b", "remote_message_user", {"text": "It is 4."})),
            _result("b", "Sent to your phone."),
            Message("assistant", "Sent."),
        ]
        self.assertIsNone(glue.fallback_answer(msgs))

    def test_a_heads_up_early_then_more_work_sends_the_text(self):
        msgs = [
            Message("user", "go"),
            _asks(_call("a", "remote_message_user", {"text": "On it."})),
            _result("a", "Sent to your phone."),
            _asks(_call("b", "read_file", {"path": "x"})),
            _result("b", "1\tx"),
            _asks(_call("c", "grep", {"pattern": "y"})),
            _result("c", "x:1:y"),
            Message("assistant", "Found it in x."),
        ]
        self.assertEqual(glue.fallback_answer(msgs), "Found it in x.")

    def test_an_empty_final_text_is_nothing(self):
        msgs = [Message("user", "go"), Message("assistant", "   ")]
        self.assertIsNone(glue.fallback_answer(msgs))

    def test_a_send_that_did_not_go_was_not_the_answer(self):
        # The rule says the call WAS the answer
        msgs = [
            Message("user", "the result?"),
            _asks(_call("b", "remote_message_user", {"text": "It is 4."})),
            _result("b", "error: not sent: the bridge is off"),
            Message("assistant", "It is 4."),
        ]
        self.assertEqual(glue.fallback_answer(msgs), "It is 4.")

    def test_dict_messages_read_the_same(self):
        msgs = [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [_call("b", "remote_message_user")],
            },
            {"role": "tool", "content": "Sent.", "tool_call_id": "b"},
            {"role": "assistant", "content": "Sent."},
        ]
        self.assertIsNone(glue.fallback_answer(msgs))


class _App:
    """The parts of a Repl the glue reaches, and nothing else."""

    def __init__(self):
        self.settings = {"telegram_away_after": 300}
        self.submitted: list[tuple[str, bool]] = []
        self.interrupted = threading.Event()
        self._session_id = None
        self._session_uuid = "u-1"
        self.history: list = []
        self._phone_meta: dict = {}
        self.pending_images: list = []
        self._tg = None
        self._last_activity = time.time()
        self.t = None
        self._cond = threading.Condition()

    def _schedule(self, fn):
        fn()

    def _submit(self, text, telegram=False):
        with self._cond:
            self.submitted.append((text, telegram))
            self._cond.notify_all()

    def _on_interrupt(self):
        self.interrupted.set()

    def wait_submitted(self, timeout=3.0):
        end = time.monotonic() + timeout
        with self._cond:
            while not self.submitted:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
            return self.submitted[0]


class _Home(unittest.TestCase):
    def setUp(self):
        from yvsai.store.db import db

        # The database is a process-wide singleton made at first use.
        db()
        d = tempfile.mkdtemp(prefix="tg-gl-")
        self.addCleanup(lambda: shutil.rmtree(d, True))
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": d})
        p.start()
        self.addCleanup(p.stop)
        proto.make_key()
        self.screen: list[str] = []
        s = mock.patch.object(
            glue,
            "_screen",
            lambda app, text, warn=False: self.screen.append(text),
        )
        s.start()
        self.addCleanup(s.stop)

    def daemon(self, **kw):
        fake = FakeDaemon(**kw).start()
        self.addCleanup(fake.stop)
        return fake

    def attached(self, app=None):
        app = app or _App()
        fake = self.daemon()
        self.addCleanup(glue.drop_tool)
        phone = glue.attach(app)
        self.assertIsNotNone(phone)
        self.addCleanup(lambda: glue.detach(app))
        self.assertIs(app._tg, phone)
        return app, fake


class AttachSaysWhoItIs(_Home):
    def test_a_terminal_claims_its_conversation(self):
        app, fake = self.attached()
        hello = fake.wait_for(lambda m: m["t"] == "hello")
        self.assertEqual(hello["role"], "terminal")
        self.assertEqual(hello["conv"]["uuid"], "u-1")
        self.assertEqual(hello["conv"]["folder"], os.getcwd())
        claim = fake.wait_for(lambda m: m["t"] == "claim")
        self.assertEqual(claim["conv"]["uuid"], "u-1")
        self.assertIsNone(proto.check(claim, proto.IN))

    def test_no_daemon_is_no_phone(self):
        app = _App()
        self.assertIsNone(glue.attach(app))
        self.assertIsNone(app._tg)

    def test_detach_releases(self):
        app, fake = self.attached()
        glue.detach(app)
        self.assertIsNone(app._tg)
        self.assertIsNotNone(fake.wait_for(lambda m: m["t"] == "release"))


class APhoneMessageBecomesATurn(_Home):
    def test_the_text_is_submitted_as_a_phone_turn(self):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 5,
                "text": "how is the build?",
                "sent_at": 1000.0,
                "late": False,
            }
        )
        got = app.wait_submitted()
        self.assertEqual(got, ("how is the build?", True))
        meta = app._phone_meta["how is the build?"]
        self.assertEqual(meta["sent_at"], 1000.0)
        self.assertFalse(meta["late"])

    def test_a_terminal_says_it_took_the_message_as_it_arrives(self):
        """A terminal has it on receipt."""
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 5,
                "text": "how is the build?",
                "sent_at": 1000.0,
                "update": 33,
            }
        )
        app.wait_submitted()
        took = fake.wait_for(lambda m: m.get("t") == "took")
        self.assertEqual(took, {"t": "took", "update": 33})

    def test_a_session_that_keeps_its_own_says_nothing_on_receipt(self):
        """A session with no terminal says `took` when the line runs, so the
        glue hands it the update and says nothing itself."""
        app, fake = self.attached()
        kept: list = []
        app._phone_keep = lambda body, update: kept.append((body, update))
        fake.push(
            {
                "t": "phone_message",
                "mid": 5,
                "text": "how is the build?",
                "sent_at": 1000.0,
                "update": 34,
            }
        )
        app.wait_submitted()
        self.assertEqual(kept, [("how is the build?", 34)])
        self.assertIsNone(fake.wait_for(lambda m: m.get("t") == "took", 0.3))

    def test_a_message_with_nothing_in_it_is_taken_and_not_run(self):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 5,
                "text": "",
                "sent_at": 1000.0,
                "update": 35,
            }
        )
        self.assertIsNotNone(
            fake.wait_for(
                lambda m: m.get("t") == "took" and m.get("update") == 35
            )
        )
        self.assertEqual(app.submitted, [])

    def test_media_is_named_in_the_line_and_seen_at_its_turn(self):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 6,
                "text": "what is this?",
                "sent_at": 1000.0,
                "media": [{"path": "/m/a.jpg", "type": "photo"}],
            }
        )
        text, telegram = app.wait_submitted()
        self.assertTrue(telegram)
        self.assertIn("what is this?", text)
        self.assertIn("[sent a photo — saved at /m/a.jpg]", text)
        # The picture rides the turn the line becomes, not whatever
        # turn is running when the message arrives.
        self.assertEqual(app.pending_images, [])
        meta = glue.take_meta(app, text)
        self.assertEqual(meta["sent_at"], 1000.0)
        self.assertEqual(app.pending_images, [Path("/m/a.jpg")])
        self.assertNotIn(text, app._phone_meta)

    def test_a_bare_path_is_read_as_a_file(self):
        self.assertIn(
            "[sent a file — saved at /m/report.pdf]",
            glue.body_of({"text": "", "media": ["/m/report.pdf"]}),
        )

    def test_a_file_the_daemon_could_not_fetch_is_said(self):
        """`media_lost`: the user sent a photo the daemon could not download."""
        got = glue.body_of({"text": "what is this?", "media_lost": "photo"})
        self.assertIn("what is this?", got)
        self.assertIn("[sent a photo, which could not be downloaded]", got)
        self.assertEqual(
            glue.body_of({"text": "", "media_lost": "document"}),
            "[sent a file, which could not be downloaded]",
        )

    def test_a_tasks_reply_carries_the_task_to_its_turn(self):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 7,
                "text": "why did it fail?",
                "sent_at": 1000.0,
                "thread": 42,
                "note": "the daemon's own words, not passed on",
                "cron": {"task": "nightly", "output": "exit 2"},
            }
        )
        text, telegram = app.wait_submitted()
        self.assertEqual(text, "why did it fail?")
        meta = glue.take_meta(app, text)
        self.assertEqual(meta["cron"], {"task": "nightly", "output": "exit 2"})

    def test_a_cron_field_of_another_shape_is_dropped(self):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 8,
                "text": "hm",
                "sent_at": 1000.0,
                "cron": "nightly",
            }
        )
        text, _ = app.wait_submitted()
        self.assertIsNone(glue.take_meta(app, text).get("cron"))


class AMoveRidesItsTurn(_Home):
    """`moved` is the daemon's word that the conversation was moved to another
    folder since its last message: the turn it starts says so
    (`telegram_note(moved_from=, moved_to=)`)."""

    def push(self, moved):
        app, fake = self.attached()
        fake.push(
            {
                "t": "phone_message",
                "mid": 9,
                "text": "run the tests",
                "sent_at": 1000.0,
                "moved": moved,
            }
        )
        text, _ = app.wait_submitted()
        return glue.take_meta(app, text)

    def test_a_move_is_kept(self):
        meta = self.push({"from": "/home/u/a", "to": "/home/u/b"})
        self.assertEqual(
            meta["moved"], {"from": "/home/u/a", "to": "/home/u/b"}
        )

    def test_a_move_that_is_not_a_dict_is_dropped(self):
        self.assertIsNone(self.push("/home/u/b").get("moved"))

    def test_a_move_without_both_folders_is_dropped(self):
        self.assertIsNone(self.push({"from": 1, "to": "/x"}).get("moved"))


class AVoiceNoteNobodyReadsIsSaidOnce(_Home):
    """No transcriber is wired, so a voice note reaches the model as its path
    alone."""

    def setUp(self):
        super().setUp()
        from yvsai.core import voice

        voice._told.clear()
        self.addCleanup(voice._told.clear)

    def test_the_first_unread_note_is_said_and_the_next_is_not(self):
        from yvsai.core import voice

        app, fake = self.attached()
        for n, path in enumerate(("/m/a.ogg", "/m/b.ogg")):
            line = glue.body_of(
                {"text": "", "media": [{"path": path, "type": "voice"}]}
            )
            app._phone_meta[line] = {
                "media": [(path, "voice")],
                "sent_at": 1000.0 + n,
            }
            meta = glue.take_meta(app, line)
            self.assertEqual(meta["extra"], "")
        said = fake.wait_for(
            lambda m: m["t"] == "say" and m.get("text") == voice.UNREAD
        )
        self.assertIsNotNone(said, "the unread voice note was not said")
        self.assertEqual(said["kind"], "notice")
        self.assertNotIn("Telegram", voice.UNREAD)
        time.sleep(0.2)
        self.assertEqual(
            [
                m
                for m in fake.received
                if m["t"] == "say" and m.get("text") == voice.UNREAD
            ],
            [said],
        )

    def test_a_note_a_transcriber_read_says_nothing(self):
        from yvsai.core import voice

        app, fake = self.attached()
        app.transcribe_hook = lambda path: "the words"
        got = glue.media_pending(app, "/m/a.ogg", "voice")
        self.assertEqual(got, f"{voice.LABEL} the words")
        time.sleep(0.2)
        self.assertFalse(
            [m for m in fake.received if m.get("text") == voice.UNREAD]
        )


class TheConversationSaysItsModelAndMode(_Home):
    """The daemon's topic header shows the model and the approval mode
    (`conv.model`, `conv.mode`)."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import permissions as perm

        was = perm.approvals.session_mode
        self.addCleanup(setattr, perm.approvals, "session_mode", was)
        perm.approvals.session_mode = "manual"

    def app(self):
        from types import SimpleNamespace

        app = _App()
        app.remote = None
        app.model = SimpleNamespace(name="qwen3-8b-UD-Q4_K_XL.gguf")
        return app

    def test_conv_carries_them(self):
        got = glue.conv_of(self.app())
        self.assertEqual(got["model"], "qwen3-8b")
        self.assertEqual(got["mode"], "manual")

    def test_a_bare_app_still_describes_its_conversation(self):
        got = glue.conv_of(_App())
        self.assertEqual(got["uuid"], "u-1")
        self.assertIn("mode", got)

    def test_a_change_is_sent_at_the_next_turn(self):
        from yvsai.tools import permissions as perm

        app, fake = self.attached(self.app())
        glue.turn_start(app, from_phone=False, typed="a")
        perm.approvals.session_mode = "plan"
        glue.turn_start(app, from_phone=False, typed="b")
        conv = fake.wait_for(
            lambda m: m["t"] == "conv" and m["conv"].get("mode") == "plan"
        )
        self.assertIsNotNone(conv)
        self.assertIsNone(proto.check(conv, proto.IN))


class StopInterrupts(_Home):
    def test_stop_is_esc(self):
        app, fake = self.attached()
        fake.push({"t": "stop"})
        self.assertTrue(app.interrupted.wait(3.0))


class TheDaemonSpeaksOnce(_Home):
    def test_a_refused_lease_is_said_once(self):
        app, fake = self.attached()
        for _ in range(2):
            fake.push({"t": "lease", "uuid": "u-1", "ok": False})
        deadline = time.monotonic() + 2.0
        while not self.screen and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.1)
        said = [s for s in self.screen if "another terminal" in s]
        self.assertEqual(len(said), 1)

    def test_a_page_is_answered_with_a_snapshot(self):
        app, fake = self.attached()
        fake.push({"t": "want_page", "name": "status"})
        page = fake.wait_for(lambda m: m["t"] == "page")
        self.assertIsNotNone(page)
        self.assertEqual(page["name"], "status")
        self.assertIn("model", page["snap"])
        self.assertIsNone(proto.check(page, proto.IN))


class TurnEndCarriesBoth(_Home):
    def test_final_and_fallback_from_the_turns_own_slice(self):
        from yvsai.core.session import Session

        s = Session()
        s._session_uuid = "u-2"
        s._last_activity = time.time()
        s.history.append(Message("user", "an earlier turn"))
        s.history.append(Message("assistant", "an earlier answer"))
        fake = self.daemon()
        self.addCleanup(glue.drop_tool)
        self.assertIsNotNone(glue.attach(s))
        self.addCleanup(lambda: glue.detach(s))
        began = glue.turn_start(s, from_phone=True, typed=None)
        self.assertEqual(began, 2)
        s.history.append(Message("user", "and now?"))
        s.history.append(
            _asks(_call("a", "remote_message_user", {"text": "Soon."}))
        )
        s.history.append(_result("a", "Sent to your phone."))
        s.history.append(_asks(_call("b", "read_file", {"path": "x"})))
        s.history.append(_result("b", "1\tx"))
        s.history.append(Message("assistant", "Done: x holds one line."))
        glue.turn_end(s, began, from_phone=True)
        start = fake.wait_for(
            lambda m: m["t"] == "turn" and m["phase"] == "start"
        )
        end = fake.wait_for(lambda m: m["t"] == "turn" and m["phase"] == "end")
        self.assertTrue(start["from_phone"])
        self.assertEqual(end["turn"], start["turn"])
        self.assertTrue(end["from_phone"])
        self.assertEqual(end["final"], "Done: x holds one line.")
        self.assertEqual(end["fallback"], "Done: x holds one line.")
        self.assertGreaterEqual(end["elapsed"], 0)
        self.assertIsNone(proto.check(end, proto.IN))

    def test_a_terminal_turn_carries_what_was_typed(self):
        app, fake = self.attached()
        glue.turn_start(app, from_phone=False, typed="fix the tests")
        start = fake.wait_for(lambda m: m["t"] == "turn")
        self.assertFalse(start["from_phone"])
        self.assertEqual(start["typed"], "fix the tests")


class ACommandFromThePhoneIsAnswered(_Home):
    def test_its_output_goes_back(self):
        app, fake = self.attached()
        glue.command_said(app, "/status", "model  m\nmode  yolo")
        said = fake.wait_for(lambda m: m["t"] == "say")
        self.assertEqual(said["text"], "model  m\nmode  yolo")
        self.assertEqual(said["kind"], "notice")
        self.assertIsNone(proto.check(said, proto.IN))

    def test_nothing_printed_is_said(self):
        app, fake = self.attached()
        glue.command_said(app, "/compact", "  ")
        said = fake.wait_for(lambda m: m["t"] == "say")
        self.assertIn("/compact", said["text"])
        self.assertIn("nothing printed", said["text"])

    def test_a_long_output_is_cut(self):
        app, fake = self.attached()
        glue.command_said(app, "/help", "x" * 20_000)
        said = fake.wait_for(lambda m: m["t"] == "say")
        self.assertLessEqual(len(said["text"]), glue.COMMAND_CHARS)
        self.assertIn("cut", said["text"])


class AwayReadsTheKeyboard(unittest.TestCase):
    def test_away_after_the_setting(self):
        app = _App()
        app.settings["telegram_away_after"] = 300
        app._last_activity = time.time() - 10
        self.assertFalse(glue.away(app))
        app._last_activity = time.time() - 301
        self.assertTrue(glue.away(app))


# -- a real turn ---------------------------------------------------------


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _reads(path: str, doing: str) -> list[dict]:
    args = {"path": path, "doing": doing}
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
                                    "name": "read_file",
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


def _says(text: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]


DOING = "Reading the notes file to see what the build left behind for us"


def _stub(path: str):
    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msgs = json.loads(raw or b"{}").get("messages") or []
            done = sum(1 for m in msgs if m.get("role") == "assistant")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = _reads(path, DOING) if not done else _says("one line")
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class ProgressCarriesDoing(_Home):
    def test_a_read_sends_its_doing_and_its_landing(self):
        from yvsai.app import Repl
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.builtin import ReadFile
        from yvsai.tools.registry import registry

        notes = Path(tempfile.mkdtemp(prefix="tg-notes-")) / "notes.txt"
        self.addCleanup(lambda: shutil.rmtree(notes.parent, True))
        notes.write_text("the build left this\n")

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(ReadFile())

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub(str(notes)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        class _S(Session):
            # The terminal's hook, on a Session with no screen:
            # what `_turn` calls, and what a Repl does with it.
            _phone_event = Repl._phone_event

        s = _S()
        s._session_uuid = "u-3"
        s._last_activity = time.time()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        fake = self.daemon()
        self.addCleanup(glue.drop_tool)
        self.assertIsNotNone(glue.attach(s))
        self.addCleanup(lambda: glue.detach(s))
        began = glue.turn_start(s, from_phone=True, typed=None)
        s._send("what did the build leave?")
        glue.turn_end(s, began, from_phone=True)

        call = fake.wait_for(
            lambda m: m["t"] == "progress" and m["ev"] == "call"
        )
        self.assertIsNotNone(call, fake.verbs())
        self.assertEqual(call["doing"], DOING)
        self.assertEqual(call["kind"], "read")
        self.assertEqual(call["tool"], "read_file")
        land = fake.wait_for(
            lambda m: m["t"] == "progress" and m["ev"] == "land"
        )
        self.assertIsNotNone(land)
        self.assertTrue(land["ok"])
        self.assertIsNone(proto.check(call, proto.IN))
        end = fake.wait_for(lambda m: m["t"] == "turn" and m["phase"] == "end")
        self.assertEqual(end["fallback"], "one line")
        self.assertEqual(call["turn"], end["turn"])


if __name__ == "__main__":
    unittest.main()
