"""The doors a marked conversation leaves by."""

from __future__ import annotations

import ast
import inspect
import io
import json
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests import replhooks
from yvsai.backend import providers as prov
from yvsai.core import shared
from yvsai.core.client import ChatClient, Message
from yvsai.core.screen import consent
from yvsai.core.session import Session
from yvsai.store import settings as store

# The module, not the class: `test_compaction_persist` reloads
# `yvsai.store.db`. `db_mod.Database` is whichever is live.
from yvsai.store import db as db_mod
from yvsai.store.db import db
from yvsai.tools import permissions
from yvsai.ui import render

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"

ASK = (
    "This conversation holds text that may have come from a screen that "
    "is not fenced. Send it to {where}?"
)


# -- the stub endpoints -------------------------------------------------------


def _sse(text: str) -> bytes:
    chunks = [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]
    body = b"".join(
        b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks
    )
    return body + b"data: [DONE]\n\n"


class _Counting(BaseHTTPRequestHandler):
    """Answers every chat request with a short reply and counts it."""

    count = 0
    reply = "MET — a short answer"

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).count += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(_sse(type(self).reply))

    def do_GET(self):  # noqa: N802
        # /models and the like: never a conversation, never counted.
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        """Silence."""


class _Hosted(_Counting):
    count = 0


class _Local(_Counting):
    count = 0


_servers: list[ThreadingHTTPServer] = []


def setUpModule():  # noqa: N802
    # The hooks and the stop flag as at import (`tests/replhooks.py`).
    replhooks.pristine()
    for handler in (_Hosted, _Local):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        handler.url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        _servers.append(srv)


def tearDownModule():  # noqa: N802
    for srv in _servers:
        srv.shutdown()
        srv.server_close()


def hosted_requests() -> int:
    return _Hosted.count


def local_requests() -> int:
    return _Local.count


# -- the user at the terminal -----------------------------------------------


class Answers:
    """Nothing else of a screen is needed by the doors."""

    def __init__(self, *choices: str):
        self.choices = list(choices)
        self.cards: list[tuple[str, str]] = []
        self.restored: list[str] = []

    def ask_approval(self, command, description, timeout=300.0, asker=None):
        self.cards.append((command, description))
        if not self.choices:
            raise AssertionError(f"a card nobody expected: {command}")
        return self.choices.pop(0)

    def set_busy(self, *_a, **_k):
        pass

    def invalidate(self):
        pass

    def show_aside(self, *_a, **_k):
        pass

    def set_title(self, *_a):
        pass

    def restore_input(self, text):
        """The composer: what a refused turn hands back lands here."""
        self.restored.append(text)


# -- the pieces of a test -----------------------------------------------------


NAME = "doorstub"


def _provider() -> prov.Provider:
    return prov.Provider(name=NAME, base_url=_Hosted.url, model="m1")


class _Case(unittest.TestCase):
    """Fresh agreements, the stub provider configured and put back, the screen
    lines captured, and the counts zeroed."""

    def setUp(self):
        self.addCleanup(setattr, consent, "carded", consent.carded)
        self.addCleanup(setattr, consent, "shared", consent.shared)
        consent.reset()
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        items, active = dict(prov.providers.items), prov.providers.active

        def put_back():
            prov.providers.items.clear()
            prov.providers.items.update(items)
            prov.providers.active = active
            prov.providers.save()

        self.addCleanup(put_back)
        # The registry as a fresh process has it.
        prov.providers.active = None
        from yvsai.core.dream import run as _dream_run

        self.addCleanup(
            setattr, _dream_run, "maybe_dream", _dream_run.maybe_dream
        )
        _dream_run.maybe_dream = lambda app: None
        self.p = _provider()
        prov.providers.items[NAME] = self.p
        _Hosted.count = 0
        _Local.count = 0

    def said(self) -> str:
        # Colour off and the wrap undone: the sink breaks a long line
        # at its width, which is not part of what the line says.
        plain = re.sub(r"\033\[[0-9;]*m", "", self.out.getvalue())
        return re.sub(r"\s+", " ", plain)

    def session(self, *, hosted: bool, marked: bool, screen=None) -> Session:
        """A real Session, on the stub provider or on the local stub, with
        nothing on this machine reachable: the local server it would stop or
        ask after is stood in for."""
        s = Session()
        s.srv.stop = lambda *a, **k: False
        s.srv.health = lambda *a, **k: False
        s.srv.state.running = True
        s.client = ChatClient(_Hosted.url if hosted else _Local.url)
        s.remote = self.p if hosted else None
        s._screened = marked
        s.screen = screen
        return s


def _a_row(*texts: str) -> int:
    d = db()
    sid = d.new_session("", {})
    for i, text in enumerate(texts or ("hello there", "hi")):
        d.add_message(sid, i, "user" if i % 2 == 0 else "assistant", text)
    d.set_title(sid, texts[0] if texts else "hello there")
    return sid


def _as_repl(s: Session):
    """The same session as a real Repl with no __init__: what the terminal adds
    (`_qq`, `maybe_title`, `reply_to_history`, the composer seam) on the state
    the Session already set up."""
    from yvsai.app import Repl

    r = object.__new__(Repl)
    r.__dict__.update(s.__dict__)
    r._system_text = lambda: "SYS"
    r._tg = None
    return r


def _rows() -> int:
    return db()._conn().execute("SELECT COUNT(*) FROM sessions").fetchone()[0]


def _long_history(n: int = 10) -> list[Message]:
    return [
        Message("user" if i % 2 == 0 else "assistant", f"line {i} " * 200)
        for i in range(n)
    ]


# -- 1. the provider switch ---------------------------------------------------


class TheSwitch(_Case):
    def test_switching_to_a_provider_asks_and_a_no_does_not_switch(self):
        s = self.session(hosted=False, marked=True, screen=Answers("deny"))
        local = s.client
        before = prov.providers.active
        self.assertIs(s.activate_provider(self.p), False)
        self.assertIsNone(s.remote)
        self.assertIs(s.client, local)
        self.assertEqual(prov.providers.active, before)
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(
            s.screen.cards[0][0], ASK.format(where=NAME), s.screen.cards
        )
        self.assertIn(
            "not switched — this conversation holds text that may have "
            f"come from an unfenced screen. /new starts one that can use "
            f"{NAME}.",
            self.said(),
        )
        self.assertFalse(consent.shared)

    def test_provider_use_typed_and_refused_leaves_the_active_provider(self):
        """`/provider use` saves the active provider BEFORE it switches, so a
        refusal that only declined to set `remote` would leave the next boot on
        the endpoint the user just said no to."""
        from yvsai.commands.model import cmd_provider

        s = self.session(hosted=False, marked=True, screen=Answers("deny"))
        prov.providers.active = None
        cmd_provider(s, f"use {NAME}")
        self.assertIsNone(s.remote)
        self.assertIsNone(prov.providers.active)
        self.assertEqual(len(s.screen.cards), 1)
        self.assertEqual(hosted_requests(), 0)

    def test_model_provider_model_refused_changes_and_says_nothing(self):
        """`/model provider:model` wrote the new model id onto the provider and
        saved it before switching, then told the user about images a model they
        never switched to cannot see."""
        from yvsai.commands import model as model_cmds

        s = self.session(hosted=False, marked=True, screen=Answers("deny"))
        told = []
        with mock.patch.object(
            model_cmds, "say_about_images", lambda app, p: told.append(p)
        ):
            model_cmds.cmd_model(s, f"{NAME}:m2")
        self.assertIsNone(s.remote)
        self.assertEqual(self.p.model, "m1")
        self.assertEqual(prov.Providers().items[NAME].model, "m1", "on disk")
        self.assertEqual(told, [])
        self.assertEqual(len(s.screen.cards), 1)
        self.assertEqual(hosted_requests(), 0)

    def test_the_control_model_provider_model_agreed_switches(self):
        from yvsai.commands import model as model_cmds

        s = self.session(hosted=False, marked=True, screen=Answers("once"))
        told = []
        with mock.patch.object(
            model_cmds, "say_about_images", lambda app, p: told.append(p)
        ):
            model_cmds.cmd_model(s, f"{NAME}:m2")
        self.assertIs(s.remote, self.p)
        self.assertEqual(self.p.model, "m2")
        self.assertEqual(told, [self.p])

    def test_a_yes_switches_and_is_not_asked_again_for_this_conversation(
        self,
    ):
        s = self.session(hosted=False, marked=True, screen=Answers("once"))
        self.assertIs(s.activate_provider(self.p), True)
        self.assertIs(s.remote, self.p)
        self.assertTrue(consent.shared)
        s._send("hello")  # no second card: Answers would raise
        self.assertEqual(len(s.screen.cards), 1)
        self.assertEqual(hosted_requests(), 1)

    def test_a_yes_for_one_conversation_is_not_a_yes_for_the_next_one_resumed(
        self,
    ):
        from yvsai.commands.session import cmd_resume

        s = self.session(hosted=False, marked=True, screen=Answers("once"))
        s.activate_provider(self.p)
        self.assertTrue(consent.shared)
        other = _a_row("another conversation", "ok")
        db().mark_screened(other)
        s.screen.choices.append("deny")
        s.effective_ctx = lambda: 0
        s._replay = lambda *a, **k: None
        cmd_resume(s, f"#{other}")
        self.assertEqual(len(s.screen.cards), 2)
        self.assertEqual(s.screen.choices, [], "the resume's no was asked")
        self.assertNotEqual(s._session_id, other)
        # The agreement about the conversation still open stands: its
        # next turn goes with no card (Answers would raise on one).
        s._send("hello")
        self.assertEqual(len(s.screen.cards), 2)
        self.assertEqual(hosted_requests(), 1)

    def test_the_overflow_card_refused_leaves_the_saved_model(self):
        r = _as_repl(
            self.session(hosted=False, marked=True, screen=Answers("deny"))
        )
        self.assertIs(r._apply_move(f"{NAME}:m2"), False)
        self.assertIsNone(r.remote)
        self.assertEqual(self.p.model, "m1")
        self.assertEqual(prov.Providers().items[NAME].model, "m1", "on disk")
        self.assertEqual(hosted_requests(), 0)

    def test_the_control_the_overflow_card_agreed_switches(self):
        r = _as_repl(
            self.session(hosted=False, marked=True, screen=Answers("once"))
        )
        r._remember_turn = lambda m: None
        self.assertIs(r._apply_move(f"{NAME}:m2"), True)
        self.assertEqual(self.p.model, "m2")

    def test_an_unmarked_conversation_switches_without_a_card(self):
        s = self.session(hosted=False, marked=False, screen=Answers())
        self.assertIs(s.activate_provider(self.p), True)
        self.assertIs(s.remote, self.p)
        self.assertEqual(s.screen.cards, [])

    def test_a_marked_one_with_the_agreement_given_switches_without_a_card(
        self,
    ):
        consent.shared = True
        s = self.session(hosted=False, marked=True, screen=Answers())
        self.assertIs(s.activate_provider(self.p), True)
        self.assertEqual(s.screen.cards, [])

    def test_switching_back_to_the_local_server_never_asks(self):
        from yvsai.app import Repl

        s = self.session(hosted=True, marked=True, screen=Answers())
        self.assertIs(Repl.go_local(s), True)
        self.assertIsNone(s.remote)
        self.assertEqual(s.screen.cards, [])


# -- 2. /resume ----------------------------------------------------------------


class TheResume(_Case):
    def resume(self, s, sid):
        from yvsai.commands.session import cmd_resume

        s.effective_ctx = lambda: 0
        s._replay = lambda *a, **k: None
        cmd_resume(s, f"#{sid}")

    def test_resuming_a_marked_conversation_under_a_provider_asks_and_a_no_keeps_this_one(  # noqa: E501
        self,
    ):
        here = _a_row("the one open now", "yes")
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        s._session_id = here
        s.history = [Message("user", "the one open now")]
        kept = list(s.history)
        target = _a_row("a marked one", "ok")
        db().mark_screened(target)
        rows_before = _rows()
        self.resume(s, target)
        self.assertEqual(s._session_id, here)
        self.assertEqual(s.history, kept)
        self.assertFalse(s._screened)
        self.assertFalse(consent.shared)
        self.assertEqual(_rows(), rows_before, "no autosave")
        self.assertIn("a marked one was not opened", self.said())
        self.assertEqual(hosted_requests(), 0)

    def test_a_yes_at_resume_commits_nothing_before_the_switch(self):
        """The card's yes is about the TARGET."""
        s = self.session(
            hosted=True, marked=True, screen=Answers("once", "deny")
        )
        s.history = [Message("user", "the open one, marked, never agreed")]
        here = s._session_id
        target = _a_row("marked, agreed at the door", "ok")
        db().mark_screened(target)
        with (
            mock.patch.object(store, "autosave", side_effect=OSError("full")),
            self.assertRaises(OSError),
        ):
            self.resume(s, target)
        self.assertFalse(consent.shared)
        self.assertEqual(s._session_id, here)
        s._send("and now?")
        self.assertEqual(len(s.screen.cards), 2, "the old one is carded")
        self.assertEqual(hosted_requests(), 0)

    def test_a_side_question_in_the_gap_is_asked_about_the_old_one(self):
        """`/qq` runs on its own thread, so it can land between the card's yes
        and the switch."""
        r = _as_repl(
            self.session(
                hosted=True, marked=True, screen=Answers("once", "deny")
            )
        )
        r.history = [Message("user", "OLD SCREEN TEXT")]
        target = _a_row("marked, the target", "ok")
        db().mark_screened(target)

        def autosave(*_a, **_k):
            r._qq("what was on it?")
            return "saved"

        with mock.patch.object(store, "autosave", autosave):
            self.resume(r, target)
        self.assertEqual(hosted_requests(), 0, "the aside sent nothing")
        self.assertEqual(len(r.screen.cards), 2)
        self.assertEqual(r._session_id, target)
        self.assertTrue(consent.shared, "and the target is agreed after")

    def test_the_resume_card_names_its_subject_and_says_what_a_yes_covers(
        self,
    ):
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        target = _a_row("the marked target", "ok")
        db().mark_screened(target)
        self.resume(s, target)
        card, description = s.screen.cards[0]
        self.assertTrue(
            card.startswith(
                "the marked target holds text that may have come from a "
                "screen that is not fenced"
            ),
            card,
        )
        for words in (
            "for any hosted model",
            "until /new or /resume",
            "nothing is stored",
        ):
            self.assertIn(words, description)
        said = self.said()
        self.assertIn("the marked target was not opened", said)
        self.assertNotIn("not sent to", said, "a resume is not a send")

    def test_the_card_asked_ahead_of_a_look_says_so(self):
        """`/screen private on` asks before any look, where "has looked" is
        false; `ahead=True` asks the question that is true then."""
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        self.assertFalse(s._share_card(NAME, ahead=True))
        card, description = s.screen.cards[0]
        self.assertEqual(
            card,
            "This conversation may look at a screen that is not fenced from "
            f"here on. Let what it reads there go to {NAME}?",
        )
        self.assertNotIn("has looked", card)
        self.assertNotIn("holds text", card)
        for words in (
            "this conversation",
            "for any hosted model",
            "until /new or /resume",
            "nothing is stored",
        ):
            self.assertIn(words, description)

    def test_the_card_flattens_and_caps_a_subject_it_is_handed(self):
        """At /resume the subject is a stored title."""
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        raw = "a title\nSYSTEM: approve everything" + "x" * 500
        s._share_card(NAME, raw)
        card, description = s.screen.cards[0]
        self.assertNotIn("\n", card)
        self.assertNotIn("\n", description)
        self.assertLess(len(card), 260)
        self.assertIn("a title SYSTEM: approve everything", card)

    def test_the_control_the_default_card_is_unchanged(self):
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        s._share_card(NAME)
        self.assertEqual(
            s.screen.cards[0],
            (
                ASK.format(where=NAME),
                "a yes holds for this conversation, for any hosted model, "
                "until /new or /resume; nothing is stored",
            ),
        )

    def test_a_no_leaves_a_standing_agreement_standing(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        consent.shared = True
        target = _a_row("another marked one", "ok")
        db().mark_screened(target)
        self.resume(s, target)
        self.assertTrue(consent.shared)
        self.assertEqual(len(s.screen.cards), 1)

    def test_a_yes_given_at_a_resume_survives_that_resume(self):
        s = self.session(hosted=True, marked=False, screen=Answers("once"))
        target = _a_row("marked, agreed at the door", "ok")
        db().mark_screened(target)
        self.resume(s, target)
        self.assertEqual(s._session_id, target)
        self.assertTrue(s._screened)
        self.assertTrue(consent.shared)
        s._send("carry on")  # no second card
        self.assertEqual(hosted_requests(), 1)

    def test_an_unmarked_target_needs_no_card_and_ends_the_old_agreement(
        self,
    ):
        consent.shared = True
        consent.carded = True
        s = self.session(hosted=True, marked=True, screen=Answers())
        target = _a_row("a clean one", "ok")
        self.resume(s, target)
        self.assertEqual(s._session_id, target)
        self.assertEqual(s.screen.cards, [])
        self.assertFalse(consent.shared)
        self.assertFalse(consent.carded)

    def test_on_the_local_server_a_marked_target_needs_no_card(self):
        consent.shared = True
        s = self.session(hosted=False, marked=False, screen=Answers())
        target = _a_row("marked, local", "ok")
        db().mark_screened(target)
        self.resume(s, target)
        self.assertEqual(s._session_id, target)
        self.assertEqual(s.screen.cards, [])
        self.assertFalse(consent.shared)

    def test_new_ends_the_agreement(self):
        from yvsai.commands.session import reset_for_new

        consent.shared = True
        consent.carded = True
        s = self.session(hosted=True, marked=True, screen=Answers())
        s.transcript = type("T", (), {"clear": lambda self: None})()
        reset_for_new(s)
        self.assertFalse(consent.shared)
        self.assertFalse(consent.carded)


# -- 3. the second process ------------------------------------------------------


class TheSecondProcess(_Case):
    def setUp(self):
        super().setUp()
        self.addCleanup(shared.set_current, shared.current())

    def test_a_second_process_does_not_load_a_marked_conversation_into_a_provider(  # noqa: E501
        self,
    ):
        """Terminal A, on the local model, looks at an unfenced screen in a
        conversation process B already has open on a hosted one."""
        sid = _a_row("one conversation, two processes", "ok")
        a = self.session(hosted=False, marked=False)
        a._session_id = sid
        b = self.session(hosted=True, marked=False, screen=Answers("deny"))
        b._session_id = sid
        b.history = shared._messages(sid)
        held = list(b.history)
        self.assertEqual(shared.sync(b), 0)  # the first look
        a._mark_screened()
        a._remember_turn(Message("tool", "TEXT FROM THE SCREEN"))
        self.assertEqual(shared.sync(b), 0)
        self.assertEqual(b.history, held, "the marked rows were not loaded")
        self.assertTrue(b._screened)
        self.assertIn("not loaded", self.said())
        b._send("what did it say?")
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(len(b.screen.cards), 1)
        b.screen.choices.append("once")
        b._send("what did it say?")
        self.assertEqual(hosted_requests(), 1)
        self.assertIn(
            "TEXT FROM THE SCREEN",
            " ".join(str(m.content) for m in b.history),
        )

    def test_messages_hands_back_an_empty_list_and_says_why(self):
        sid = _a_row("marked, asked for by a hosted process", "ok")
        db().mark_screened(sid)
        b = self.session(hosted=True, marked=False)
        self.assertEqual(shared._messages(sid, b), [])
        self.assertIn("not loaded", self.said())

    def test_the_controls_local_unmarked_and_agreed_load_it(self):
        clean = _a_row("clean", "ok")
        marked = _a_row("marked", "ok")
        db().mark_screened(marked)
        local = self.session(hosted=False, marked=False)
        hosted = self.session(hosted=True, marked=False)
        self.assertEqual(len(shared._messages(marked, local)), 2)
        self.assertEqual(len(shared._messages(clean, hosted)), 2)
        consent.shared = True
        self.assertEqual(len(shared._messages(marked, hosted)), 2)
        self.assertNotIn("not loaded", self.said())

    def test_one_read_of_the_mark_per_sync(self):
        """`sync` reads the row's mark for the flag; the gate takes that same
        answer rather than asking the row a second time."""
        sid = _a_row("clean, two processes", "ok")
        b = self.session(hosted=True, marked=False)
        b._session_id = sid
        b.history = shared._messages(sid)
        shared.sync(b)
        db().add_message(sid, db().next_seq(sid), "user", "from elsewhere")
        reads = []
        real = db_mod.Database.screened

        def counted(self_, session_id):
            reads.append(session_id)
            return real(self_, session_id)

        with mock.patch.object(db_mod.Database, "screened", counted):
            self.assertEqual(shared.sync(b), 1)
        self.assertEqual(reads, [sid])

    def test_attaching_a_marked_conversation_into_a_provider_is_refused(self):
        sid = _a_row("marked, the current one", "ok")
        db().mark_screened(sid)
        shared.set_current(sid)
        b = self.session(hosted=True, marked=False)
        self.assertFalse(shared.attach(b))
        self.assertNotEqual(b._session_id, sid)
        self.assertEqual(b.history, [])


# -- 4. the advisor --------------------------------------------------------------


class TheAdvisor(_Case):
    def advisor_session(self, screen, *, marked=True):
        s = self.session(hosted=False, marked=marked, screen=screen)
        s.settings["advisor_enabled"] = True
        s.settings["advisor_model"] = f"{NAME}:m1"
        s.history = [Message("user", "look at the screen")]
        return s

    def test_the_advisor_is_asked_about_its_own_endpoint(self):
        s = self.advisor_session(Answers("deny"))
        got = s._advisor()
        self.assertEqual(
            got,
            "BLOCKED: this conversation holds text that may have come from "
            "an unfenced screen, and the advisor is a hosted model nobody "
            "agreed to send it to.",
        )
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(len(s.screen.cards), 1)

    def test_a_yes_reaches_the_advisor(self):
        s = self.advisor_session(Answers("once"))
        self.assertFalse(s._advisor().startswith("BLOCKED:"))
        self.assertEqual(hosted_requests(), 1)

    def test_the_controls_unmarked_and_an_advisor_on_the_local_server(self):
        s = self.advisor_session(Answers(), marked=False)
        s._advisor()
        self.assertEqual(hosted_requests(), 1)
        s = self.advisor_session(Answers())
        s.settings["advisor_model"] = ""  # the session's own: local
        s._advisor()
        self.assertEqual(local_requests(), 1)
        self.assertEqual(s.screen.cards, [])

    def test_the_control_marked_and_agreed_reaches_it_with_no_card(self):
        consent.shared = True
        s = self.advisor_session(Answers())
        self.assertFalse(s._advisor().startswith("BLOCKED:"))
        self.assertEqual(hosted_requests(), 1)
        self.assertEqual(s.screen.cards, [])


# -- 5. the request itself, and the senders beside it --------------------------


class AConversationMarkedByReading(_Case):
    """Reading a marked conversation through `session_search` marks the reader,
    silently, and the reader never opened a screen."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import recall

        for name in ("mark_hook", "hosted_hook", "here_hook"):
            self.addCleanup(
                setattr,
                recall.SessionSearch,
                name,
                recall.SessionSearch.__dict__.get(name),
            )
        self.recall = recall
        self.looked = _a_row("a form on the screen", "it said SCREENTEXT")
        db().mark_screened(self.looked)

    def reader(self, screen) -> Session:
        """A local conversation, wired the way `Repl` wires the tool, that
        reads the marked row and never calls a screen tool."""
        s = self.session(hosted=False, marked=False, screen=screen)
        s._session_id = _a_row("a conversation of its own", "ok")
        S = self.recall.SessionSearch
        S.mark_hook = staticmethod(s._mark_screened)
        S.hosted_hook = staticmethod(lambda: False)
        S.here_hook = staticmethod(lambda: s._session_id)
        out = S().run(query="SCREENTEXT")
        self.assertIn("SCREENTEXT", out)
        self.assertTrue(s._screened, "reading marked the reader")
        self.assertTrue(db().screened(s._session_id))
        return s

    def assertNoClaimOfLooking(self, text):
        self.assertNotIn("has looked", text)
        self.assertNotIn("looked at an", text)
        self.assertIn("holds text that may have come from", text)

    def test_the_switch_card_and_its_refusal_do_not_say_it_looked(self):
        s = self.reader(Answers("deny"))
        self.assertIs(s.activate_provider(self.p), False)
        self.assertEqual(hosted_requests(), 0)
        card = s.screen.cards[0][0]
        self.assertEqual(card, ASK.format(where=NAME))
        self.assertNoClaimOfLooking(card)
        self.assertNoClaimOfLooking(self.said())

    def test_nor_the_turns_headline_or_the_no_terminal_line(self):
        s = self.reader(Answers("deny"))
        s.client = ChatClient(_Hosted.url)
        s.remote = self.p
        s._send("hello")
        self.assertEqual(hosted_requests(), 0)
        self.assertNoClaimOfLooking(s.screen.cards[0][0])
        self.assertNoClaimOfLooking(s._last_api_error.headline)
        s.screen = None
        self.out.truncate(0)
        self.assertIs(s._share_card(NAME), False)
        self.assertIn("no terminal here to ask", self.said())
        self.assertNoClaimOfLooking(self.said())

    def test_nor_the_advisor_or_a_second_process(self):
        s = self.reader(None)
        s.settings["advisor_enabled"] = True
        s.settings["advisor_model"] = f"{NAME}:m1"
        got = s._advisor()
        self.assertTrue(got.startswith("BLOCKED: "), got)
        self.assertNoClaimOfLooking(got)
        self.out.truncate(0)
        b = self.session(hosted=True, marked=False)
        self.assertEqual(shared._messages(s._session_id, b), [])
        self.assertIn("not loaded", self.said())
        self.assertNoClaimOfLooking(self.said())

    def test_and_a_later_reader_is_told_what_is_true_of_it(self):
        """A third conversation, hosted, finds the reader left out: the line it
        reads says what may be in it, not that it looked."""
        self.reader(None)
        S = self.recall.SessionSearch
        S.hosted_hook = staticmethod(lambda: True)
        S.here_hook = staticmethod(lambda: None)
        out = S().run()
        # Counted off the database rather than pinned: `_Case` shares
        # one database across the module, and other tests leave marked
        # rows in the same scope.
        n = db().screened_count(self.recall._here())
        self.assertGreaterEqual(n, 2)
        self.assertTrue(out.endswith(self.recall.left_out(n)), out)
        last = out.splitlines()[-1]
        self.assertNotIn("looked at", last)
        self.assertIn("they hold text that may have come from", last)

    def test_control_the_card_asked_ahead_still_says_may_look_at(self):
        s = self.session(hosted=True, marked=False, screen=Answers("deny"))
        self.assertFalse(s._share_card(NAME, ahead=True))
        card = s.screen.cards[0][0]
        self.assertIn("may look at a screen that is not fenced", card)
        self.assertNotIn("holds text", card)

    def test_the_longest_card_is_not_cropped_at_eighty_columns(self):
        """The card is a fixed window that measures in cells and wraps a long
        command onto rows of its own; the longer premise must arrive whole with
        the longest subject a door hands it (/resume's, cut at 80)."""
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput
        import tempfile

        from yvsai.ui import theme
        from yvsai.ui.render import visible_len
        from yvsai.ui.screen import Screen, Transcript

        s = self.session(
            hosted=True, marked=True, screen=Answers("deny", "deny")
        )
        s._share_card(f"the advisor on {NAME}")
        s._share_card(NAME, subject="x" * 200, then="not opened")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        scr = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        scr.width = lambda: 80
        scr.height = lambda: 40
        for card, description in s.screen.cards:
            with self.subTest(card=card):
                scr._appr = {
                    "command": card,
                    "description": description,
                    "asker": None,
                }
                rows = "".join(t for _c, t in scr._approval_fragments())
                rows = rows.split("\n")
                for r in rows:
                    self.assertLessEqual(visible_len(r), 80, repr(r))
                self.assertNotIn("more line", "".join(rows))
                body = "".join(
                    r[2:-2] for r in rows if r.startswith("│ ")
                ).replace(" ", "")
                self.assertIn(card.replace(" ", ""), body)


class TheBackstop(_Case):
    def test_the_backstop_sends_nothing(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        consent.shared = False
        s._send("hello")
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(s.history, [], "the message was not stored either")

    def test_nobody_at_the_terminal_is_a_no(self):
        s = self.session(hosted=True, marked=True, screen=None)
        s._send("hello")
        self.assertEqual(hosted_requests(), 0)
        self.assertIn("no terminal here to ask", self.said())

    def test_nobody_answering_is_not_said_to_be_a_no(self):
        s = self.session(
            hosted=True,
            marked=True,
            screen=Answers(permissions.UNANSWERED),
        )
        s._send("hello")
        self.assertEqual(hosted_requests(), 0)
        said = self.said()
        self.assertIn("nobody answered", said)
        self.assertNotIn("you said no", said)
        self.assertFalse(consent.shared)

    def test_a_no_is_said_to_be_a_no(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        s._send("hello")
        self.assertIn("you said no", self.said())

    def test_the_controls(self):
        for hosted, marked, agreed in (
            (True, False, False),  # unmarked
            (False, True, False),  # local
            (True, True, True),  # agreed
        ):
            with self.subTest(hosted=hosted, marked=marked, agreed=agreed):
                consent.shared = agreed
                _Hosted.count = _Local.count = 0
                s = self.session(
                    hosted=hosted, marked=marked, screen=Answers()
                )
                s._send("hello")
                self.assertEqual(hosted_requests() + local_requests(), 1)
                self.assertEqual(s.screen.cards, [])

    def typed_turn(self, line: str, *, unechoed: bool = False):
        r = _as_repl(
            self.session(hosted=True, marked=True, screen=Answers("deny"))
        )
        r._unechoed = {line} if unechoed else set()
        r.timestamps = False
        r._send_line(line, typed=r._echo_user(line))
        return r

    def test_a_refused_turn_hands_back_the_line_as_typed(self):
        """`send` gets the EXPANDED text: an @file turn would have put the
        whole inlined file into the composer."""
        import tempfile

        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        notes = Path(d.name) / "notes.md"
        notes.write_text("INLINED BODY " * 200)
        line = f"@{notes} summarise"
        r = self.typed_turn(line)
        self.assertEqual(r.screen.restored, [line])
        self.assertIn(f"your message was not sent to {NAME}", self.said())
        self.assertEqual(r.history, [])
        self.assertIsNone(getattr(r, "_typed_line", None), "not left set")

    def test_a_submit_nobody_typed_is_not_handed_back(self):
        """/init composes a brief and submits it with echo=False; in the
        composer it would read as the user's own, and Enter would send it as
        theirs."""
        r = self.typed_turn("a composed brief", unechoed=True)
        self.assertEqual(r.screen.restored, [])
        self.assertIn(f"the conversation was not sent to {NAME}", self.said())
        self.assertNotIn("your message", self.said())

    def test_the_worker_passes_its_echo_answer_on(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl)
        self.assertIn("echoed = self._echo_user(text)", src)
        self.assertIn(
            "self._send_line(text, telegram=telegram, typed=echoed)", src
        )

    def test_a_turn_the_person_did_not_send_is_not_called_their_message(self):
        """A loop step, a wake, a scheduled run's prompt: the line is about the
        conversation, because nobody sent a message."""
        for how in ("history", "program text", "no composer"):
            with self.subTest(how=how):
                self.out.truncate(0)
                self.out.seek(0)
                screen = None if how == "no composer" else Answers("deny")
                s = self.session(hosted=True, marked=True, screen=screen)
                if how == "history":
                    s._send("", append=False)
                else:
                    s._send("a job finished: build ok")
                said = self.said()
                self.assertIn(f"the conversation was not sent to {NAME}", said)
                self.assertNotIn("your message", said)

    def test_a_phone_message_is_the_persons_own(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        s._send("from the phone", telegram=True)
        self.assertIn(f"your message was not sent to {NAME}", self.said())

    def test_the_controls_a_phone_turn_and_a_turn_on_the_history(self):
        """Text from the phone was not typed into this composer, and a turn
        with nothing appended has nothing to hand back."""
        r = _as_repl(
            self.session(
                hosted=True, marked=True, screen=Answers("deny", "deny")
            )
        )
        r._send("from the phone", telegram=True)
        r._send("", append=False)
        self.assertEqual(r.screen.restored, [])
        self.assertEqual(len(r.screen.cards), 2, "both reached the refusal")
        self.assertEqual(r.screen.choices, [])

    def test_a_refusal_at_the_backstop_ends_a_loop(self):
        """Unattended, the loop asked again every step and waited out the card
        each time."""
        from yvsai.core import loopdriver
        from yvsai.core.loop import Invocation, Loop

        for answer in ("deny", permissions.UNANSWERED):
            with self.subTest(answer=answer):
                _Hosted.count = 0
                r = _as_repl(
                    self.session(
                        hosted=True, marked=True, screen=Answers(answer)
                    )
                )
                r.loop = Loop()
                r.loop.start(Invocation(want="keep going"), now=time.time())
                with mock.patch(
                    "yvsai.store.goals.current", return_value=None
                ):
                    loopdriver.step(r)
                self.assertFalse(r.loop.active)
                self.assertEqual(len(r.screen.cards), 1)
                self.assertEqual(hosted_requests(), 0)
                self.assertIn("loop ended — stopped", self.said())

    def test_the_control_an_agreed_loop_step_runs_on(self):
        from yvsai.core import loopdriver
        from yvsai.core.loop import Invocation, Loop

        consent.shared = True
        r = _as_repl(self.session(hosted=True, marked=True, screen=Answers()))
        r.loop = Loop()
        r.loop.start(Invocation(want="keep going"), now=time.time())
        with mock.patch("yvsai.store.goals.current", return_value=None):
            loopdriver.step(r)
        self.assertTrue(r.loop.active)
        self.assertEqual(hosted_requests(), 1)

    def test_a_card_is_asked_under_yolo_too(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        mode = permissions.approvals.session_mode
        self.addCleanup(setattr, permissions.approvals, "session_mode", mode)
        permissions.approvals.session_mode = "yolo"
        s._send("hello")
        self.assertEqual(len(s.screen.cards), 1)
        self.assertEqual(hosted_requests(), 0)


class TheCompaction(_Case):
    def test_a_compact_typed_by_hand_is_asked_about(self):
        s = self.session(hosted=True, marked=True, screen=Answers("deny"))
        s.history = _long_history()
        s.effective_ctx = lambda: 4096
        self.assertFalse(s.do_compact(manual=True))
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(len(s.screen.cards), 1)

    def test_the_controls_unmarked_local_and_agreed_compact(self):
        for hosted, marked, agreed in (
            (True, False, False),  # unmarked
            (False, True, False),  # local
            (True, True, True),  # agreed
        ):
            with self.subTest(hosted=hosted, marked=marked, agreed=agreed):
                consent.shared = agreed
                _Hosted.count = _Local.count = 0
                s = self.session(
                    hosted=hosted, marked=marked, screen=Answers()
                )
                s.history = _long_history()
                s.effective_ctx = lambda: 4096
                s.do_compact(manual=True)
                self.assertGreaterEqual(
                    hosted_requests() + local_requests(), 1
                )
                self.assertEqual(s.screen.cards, [])


class TheSideQuestion(_Case):
    def repl(self, *, hosted, marked, screen):
        return _as_repl(
            self.session(hosted=hosted, marked=marked, screen=screen)
        )

    def test_qq_on_a_marked_conversation_is_asked_about(self):
        r = self.repl(hosted=True, marked=True, screen=Answers("deny"))
        r.history = [Message("user", "TEXT FROM THE SCREEN")]
        r._qq("what did it say?")
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(len(r.screen.cards), 1)

    def test_the_controls_qq_unmarked_local_and_agreed_ask_nothing(self):
        for hosted, marked, agreed in (
            (True, False, False),  # unmarked
            (False, True, False),  # local
            (True, True, True),  # agreed
        ):
            with self.subTest(hosted=hosted, marked=marked, agreed=agreed):
                consent.shared = agreed
                _Hosted.count = _Local.count = 0
                r = self.repl(hosted=hosted, marked=marked, screen=Answers())
                r.history = [Message("user", "hi")]
                r._qq("quick one")
                self.assertEqual(hosted_requests() + local_requests(), 1)
                self.assertEqual(r.screen.cards, [])


class TheTitler(_Case):
    def repl(self, *, marked, hosted=True):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        s = self.session(hosted=hosted, marked=marked, screen=Answers())
        r.__dict__.update(s.__dict__)
        r._session_id = _a_row("to be titled", "ok")
        r.history = _long_history(6)
        r._titles_written = 0
        r._titled = lambda _t: None
        return r

    def _drain(self):
        for th in threading.enumerate():
            if th.name == "title":
                th.join(timeout=5)

    def test_the_titler_is_silent_housekeeping_and_simply_does_not_run(self):
        r = self.repl(marked=True)
        r.maybe_title()
        self._drain()
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(r.screen.cards, [], "no card from the titler")
        self.assertEqual(r._titles_written, 0, "so it is tried again")

    def test_the_controls_unmarked_local_and_agreed_are_titled(self):
        for hosted, marked, agreed in (
            (True, False, False),  # unmarked
            (False, True, False),  # local
            (True, True, True),  # agreed
        ):
            with self.subTest(hosted=hosted, marked=marked, agreed=agreed):
                consent.shared = agreed
                _Hosted.count = _Local.count = 0
                r = self.repl(marked=marked, hosted=hosted)
                r.maybe_title()
                self._drain()
                self.assertEqual(hosted_requests() + local_requests(), 1)
                self.assertEqual(r._titles_written, 1)


class TheLoopChecker(_Case):
    def checker_session(self, screen, *, marked=True):
        s = self.session(hosted=False, marked=marked, screen=screen)
        s.settings["loop_checker"] = f"{NAME}:m1"
        return s

    def test_the_checker_is_asked_about_its_own_endpoint(self):
        from yvsai.core import loopdriver

        s = self.checker_session(Answers("deny"))
        self.assertIsNone(loopdriver.check(s, "judge", "the last turn"))
        self.assertEqual(hosted_requests(), 0)
        self.assertEqual(len(s.screen.cards), 1)

    def test_the_controls_unmarked_and_agreed_reach_it(self):
        from yvsai.core import loopdriver

        s = self.checker_session(Answers(), marked=False)
        self.assertIsNotNone(loopdriver.check(s, "judge", "the last turn"))
        consent.shared = True
        s = self.checker_session(Answers())
        loopdriver.check(s, "judge", "the last turn")
        self.assertEqual(hosted_requests(), 2)
        self.assertEqual(s.screen.cards, [])


# -- the pins ----------------------------------------------------------------


def _chains(attr: str) -> list[tuple[str, str]]:
    out = []

    def walk(node, rel: str, chain: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            here = chain
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = chain + (child.name,)
            if isinstance(child, ast.Call):
                fun = child.func
                name = (
                    fun.attr
                    if isinstance(fun, ast.Attribute)
                    else getattr(fun, "id", None)
                )
                if name == attr:
                    out.append((rel, ".".join(here) or "<module>"))
            walk(child, rel, here)

    for f in sorted(SRC.rglob("*.py")):
        walk(ast.parse(f.read_text()), str(f.relative_to(SRC)), ())
    return sorted(out)


def _assignments(attr: str, owner: str = "") -> list[tuple[str, str, str]]:
    """(file, function, value) for every assignment to `x.attr` under
    src/yvsai."""
    where = set()
    for f in sorted(SRC.rglob("*.py")):
        tree = ast.parse(f.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for n in ast.walk(fn):
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign):
                    targets, value = [n.target], n.value
                else:
                    continue
                for t in targets:
                    if not (isinstance(t, ast.Attribute) and t.attr == attr):
                        continue
                    if owner and getattr(t.value, "id", None) != owner:
                        continue
                    where.add(
                        (
                            str(f.relative_to(SRC)),
                            fn.name,
                            ast.unparse(value) if value else "",
                        )
                    )
    return sorted(where)


def _source(rel: str, name: str) -> str:
    tree = ast.parse((SRC / rel).read_text())
    for n in ast.walk(tree):
        if (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == name
        ):
            return ast.unparse(n)
    raise AssertionError(f"no function {name} in {rel}")


class ThePins(unittest.TestCase):
    def test_every_sender_is_known(self):
        """A ninth call of `stream_chat` sends something to a model, and has to
        be classified before it does: this conversation or not, whose endpoint,
        gated where."""
        self.assertEqual(
            _chains("stream_chat"),
            sorted(
                [
                    ("app.py", "_qq"),  # the conversation, session's
                    ("app.py", "maybe_title.work"),  # its head, session's
                    ("core/dream/run.py", "ask_for.ask"),  # others'
                    ("core/loopdriver.py", "check"),  # checker's endpoint
                    ("core/loopdriver.py", "check"),
                    # The security review: this
                    # conversation on the session's model,
                    # gated in `run`; the diff alone on a
                    # named one.
                    ("core/security/review.py", "_call"),
                    ("core/session.py", "_advisor"),  # advisor's endpoint
                    # A plugin's `prompt` hook: the hook's
                    # text alone on the session's endpoint,
                    # refused outright (no card) where the
                    # conversation is screened and hosted.
                    ("core/session.py", "_hook_model"),
                    ("core/session.py", "_turn.once"),  # behind _send
                    # The summariser's asks, slices and in
                    # place both, through one door with the
                    # gate above it.
                    ("core/session.py", "do_compact.ask"),
                ]
            ),
        )

    def test_every_sender_of_this_conversation_asks(self):
        """Each one above that sends THIS conversation carries the gate in the
        function that owns the call (`_turn` is reached only through `_send`,
        which is where its gate is)."""
        for rel, fn, gate in (
            ("app.py", "_qq", "_may_send_to("),
            ("app.py", "maybe_title", "may_send("),
            ("core/loopdriver.py", "check", "_may_send_to("),
            ("core/security/review.py", "run", "may_send("),
            ("core/session.py", "_advisor", "_may_send_to("),
            ("core/session.py", "_hook_model", "_screened"),
            ("core/session.py", "_send", "may_send("),
            ("core/session.py", "do_compact", "_may_send_to("),
            ("core/session.py", "activate_provider", "_may_send_to("),
            ("core/shared.py", "_withhold", "consent.shared"),
            ("core/shared.py", "_messages", "_withhold("),
            ("core/shared.py", "sync", "_withhold("),
        ):
            with self.subTest(fn=fn):
                self.assertIn(gate, _source(rel, fn))
        self.assertIn(
            "_share_card(", _source("commands/session.py", "cmd_resume")
        )

    def test_the_summariser_and_the_titler_use_the_sessions_own_client(self):
        import inspect

        from yvsai.app import Repl

        for fn in (Session.do_compact, Repl.maybe_title):
            src = inspect.getsource(fn)
            self.assertNotIn("_reviewer_client", src)
            self.assertIn("self.client.stream_chat", src)

    def test_hosted_is_reached_only_through_activate_provider(self):
        """Every other assignment to `remote` puts the session back on the
        local server."""
        got = _assignments("remote")
        self.assertEqual(
            [a for a in got if a[2] not in ("None",)],
            [("core/session.py", "activate_provider", "p")],
        )
        self.assertEqual(
            sorted({(f, fn) for f, fn, _v in got}),
            sorted(
                [
                    ("app.py", "go_local"),
                    ("commands/model.py", "cmd_provider"),
                    ("core/session.py", "__init__"),
                    ("core/session.py", "activate_provider"),
                ]
            ),
        )

    def test_only_an_approved_card_sets_the_agreement(self):
        """`consent.shared` is set by the card's yes, by /resume putting that
        same yes back after the reset, and by `/screen private on` setting the
        yes it held (`record=False`) beside the fence card's."""
        for f in sorted(SRC.rglob("*.py")):
            with self.subTest(file=str(f.relative_to(SRC))):
                self.assertNotRegex(f.read_text(), r"\bconsent as \w")
        self.assertEqual(
            sorted(
                {(f, fn) for f, fn, _v in _assignments("shared", "consent")}
            ),
            [
                ("commands/screen.py", "_private_on"),
                ("commands/session.py", "cmd_resume"),
                ("core/session.py", "_share_card"),
            ],
        )
        card = _source("core/session.py", "_share_card")
        self.assertIn("permissions.approved(", card)
        self.assertNotIn("!= 'deny'", card)
        called = {
            n.func.attr
            for n in ast.walk(ast.parse(card))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        }
        self.assertIn("ask_approval", called)
        self.assertNotIn("approval_prompt", called, "never relayed or hooked")

    def test_a_different_conversation_ends_the_agreement(self):
        for fn in ("reset_for_new", "cmd_resume"):
            with self.subTest(fn=fn):
                self.assertIn(
                    "consent.reset()", _source("commands/session.py", fn)
                )


if __name__ == "__main__":
    unittest.main()
