"""The auto-titler names a conversation, on a reasoning model too."""

from __future__ import annotations

import sys
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.app import Repl  # noqa: E402
from yvsai.backend import providers as prov  # noqa: E402
from yvsai.core.client import Message, Stats  # noqa: E402
from yvsai.store.db import db  # noqa: E402
from yvsai.ui import theme  # noqa: E402


class _Recorder:
    def __init__(self, answer: str = "A Fine Conversation"):
        self.answer = answer
        self.seen: dict | None = None

    def stream_chat(self, messages, settings, tools=None, kind="turn", **kw):
        self.seen = dict(settings)
        self.sent = [m.content for m in messages]
        return (self.answer, Stats(), [])


class _Case(unittest.TestCase):
    def app(self, client, *, think="high"):
        d = db()
        sid = d.new_session("", {})
        # Six exchanges: title_due's first threshold (TITLE_AT[0]).
        hist = []
        for i in range(6):
            role = "user" if i % 2 == 0 else "assistant"
            hist.append(Message(role=role, content=f"line {i}"))
        return NS(
            t=theme.get("fool"),
            history=hist,
            settings={"think": think, "max_tokens": 64000},
            remote=prov.Provider(
                name="p", base_url="https://x/v1", model="fable"
            ),
            client=client,
            _session_id=sid,
            _session_uuid="",
            _titles_written=0,
            screen=None,
            _titled=self.titled.append,
        ), sid

    titled: list = []

    def _drain(self):
        # maybe_title works on a daemon thread named "title".
        import threading

        for th in threading.enumerate():
            if th.name == "title":
                th.join(timeout=5)


class TheTitleThreadDoesNotThinkItselfEmpty(_Case):
    def test_the_reply_is_not_capped_below_a_thinking_pass(self):
        # The whole bug: 32 tokens is less than a reasoning model
        # spends before its first output token, so the answer never
        # begins.
        rec = _Recorder()
        app, _sid = self.app(rec)
        Repl.maybe_title(app)
        self._drain()
        self.assertIsNotNone(rec.seen, "the title call never went out")
        self.assertGreater(
            rec.seen.get("max_tokens", 0),
            32,
            "a 32-token cap leaves a reasoning model no room to answer",
        )

    def test_thinking_is_lowered_for_the_title_call(self):
        # Inheriting think:high sends reasoning_effort=high with a tiny
        # cap
        from yvsai.core import reasoning

        rec = _Recorder()
        app, _sid = self.app(rec, think="high")
        Repl.maybe_title(app)
        self._drain()
        self.assertEqual(rec.seen.get("think"), reasoning.SIDE_THINK)
        self.assertGreaterEqual(
            rec.seen.get("max_tokens", 0), 700 + reasoning.SIDE_HEADROOM
        )

    def test_the_written_title_lands(self):
        rec = _Recorder("A Fine Conversation")
        app, sid = self.app(rec)
        Repl.maybe_title(app)
        self._drain()
        self.assertEqual(db().get_title(sid), "A Fine Conversation")
        # And the window follows the name (test_terminal_title).
        self.assertIn("A Fine Conversation", self.titled)


class TheTitlerIsHandedTheRowsInTheirContainers(_Case):
    """The envelope protocol: the ask was one bare user turn with the opening
    joined under it, each row cut at 400 through whatever tag stood there and
    the replies in no container."""

    def _sent(self):
        rec = _Recorder()
        app, _sid = self.app(rec)
        app.history[1] = Message("assistant", "REPLY-ONE", at=1764170474.0)
        Repl.maybe_title(app)
        self._drain()
        return rec.sent[-1]

    def test_the_ask_is_a_note(self):
        self.assertRegex(
            self._sent(),
            r'^<system_note_\w+ from="yvsai" [^>]*kind="title_ask"',
        )

    def test_a_reply_rides_the_agents_container(self):
        from tests.envelopes import tier_at

        self.assertEqual(tier_at(self._sent(), "REPLY-ONE"), "agent_message")

    def test_the_persons_line_rides_theirs(self):
        from tests.envelopes import tier_at

        self.assertEqual(tier_at(self._sent(), "line 0"), "user_message")


class RenameAsksForANameNow(_Case):
    """`/rename`: the model names the conversation now, from where it has got
    to."""

    def test_it_titles_when_no_title_is_due(self):
        rec = _Recorder("Where It Got To")
        app, sid = self.app(rec)
        app._titles_written = 1  # the next is not due for a while
        Repl.maybe_title(app, force=True)
        self._drain()
        self.assertEqual(db().get_title(sid), "Where It Got To")

    def test_it_lifts_a_name_the_person_gave(self):
        from yvsai.store import settings as store

        rec = _Recorder("Where It Got To")
        app, sid = self.app(rec)
        store.name_conversation(sid, "my name")
        app._titles_written = store.PINNED
        Repl.maybe_title(app, force=True)
        self._drain()
        self.assertEqual(db().get_title(sid), "Where It Got To")
        self.assertFalse(db().is_named(sid))
        self.assertNotEqual(app._titles_written, store.PINNED)

    def test_it_reads_the_latest_messages_not_the_opening(self):
        rec = _Recorder("Where It Got To")
        app, _sid = self.app(rec)
        app.history = [
            Message(
                role="user" if i % 2 == 0 else "assistant", content=f"line {i}"
            )
            for i in range(40)
        ]
        Repl.maybe_title(app, force=True)
        self._drain()
        self.assertIn("line 39", rec.sent[0])

    def test_the_command_asks_for_it(self):
        from yvsai.commands import session as C

        asked, rows = [], []
        app = NS(
            t=None,
            _session_id=1,
            maybe_title=lambda **kw: asked.append(kw) or "Where It Got To",
        )
        with mock.patch.object(
            C.render, "result_row", lambda *a, **k: rows.append(a[:2])
        ):
            C.cmd_rename(app, "")
        self.assertEqual(asked, [{"force": True}])
        self.assertEqual(rows, [("Rename", "Where It Got To")])

    def test_the_command_says_when_no_name_came(self):
        from yvsai.commands import session as C

        said = []
        app = NS(t=None, _session_id=1, maybe_title=lambda **kw: None)
        with (
            mock.patch.object(
                C.render, "error", lambda msg, *a, **k: said.append(msg)
            ),
            mock.patch.object(C.render, "result_row") as row,
        ):
            C.cmd_rename(app, "")
        row.assert_not_called()
        self.assertIn("no name", said[0])

    def test_force_returns_the_name(self):
        rec = _Recorder("Where It Got To")
        app, _sid = self.app(rec)
        self.assertEqual(Repl.maybe_title(app, force=True), "Where It Got To")


if __name__ == "__main__":
    unittest.main()
