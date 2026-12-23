"""Resuming puts the conversation back on screen, not a summary of it."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.app import Repl  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.store.db import Database  # noqa: E402
from yvsai.ui import render  # noqa: E402
from yvsai.ui import theme as _theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


class _Bare:
    """Enough of a Repl for _replay: it reads self.t and nothing else."""

    def __init__(self):
        self.t = _theme.get(_theme.DEFAULT)


def drawn(msgs: list[Message], **kw) -> str:
    tr = Transcript()
    render.set_sink(tr)
    render.set_transcript(tr)
    render.set_width_hook(lambda: 90)
    try:
        Repl._replay(_Bare(), msgs, **kw)
    finally:
        render.set_sink(None)
        render.set_transcript(None)
        render.set_width_hook(None)
    return tr._compose()


def conversation(n: int) -> list[Message]:
    out = []
    for i in range(n):
        out.append(Message(role="user", content=f"question number {i}"))
        out.append(Message(role="assistant", content=f"answer number {i}"))
    return out


class EverythingIsDrawn(unittest.TestCase):
    def test_the_first_turn_survives_the_replay(self):
        out = drawn(conversation(40))
        self.assertIn("question number 0", out, "the top was cut off")
        self.assertIn("question number 39", out)

    def test_no_note_about_what_is_missing_when_nothing_is(self):
        out = drawn(conversation(40))
        self.assertNotIn("earlier message", out)

    def test_a_tail_can_still_be_asked_for(self):
        out = drawn(conversation(40), turns=2)
        self.assertNotIn("question number 0", out)
        self.assertIn("question number 39", out)
        self.assertIn("earlier message", out)


class AnAnswerTheWriterCannotDrawStillReplays(unittest.TestCase):
    """An address the wire cannot spell and a fence numbered past what `int()`
    reads each raised out of the stream writer, and `_replay` calls it
    unguarded."""

    def test_each_replays_and_the_rest_with_it(self):
        for body in (
            "See https://例え.jp:99999/x then more.",
            f"```a.py:{'9' * 4301}\nx = 1\n```\nthen more.",
            "He said " + "”".encode().decode("latin-1") + "hi\n\nthen more.",
        ):
            with self.subTest(body=body[:24]):
                out = drawn(
                    [
                        Message(role="user", content="first question"),
                        Message(role="assistant", content=body),
                        Message(role="user", content="question after"),
                    ]
                )
                self.assertIn("then more", out)
                self.assertIn("question after", out)


class TheCompactionSeam(unittest.TestCase):
    def test_it_says_which_side_has_what(self):
        msgs = [
            Message(role="user", content="the first thing I asked"),
            Message(
                role="user",
                content="[EARLIER CONVERSATION — REFERENCE ONLY]\nthey talked",
            ),
            Message(role="user", content="the newest thing I asked"),
        ]
        out = drawn(msgs)
        self.assertIn("compacted here", out)
        self.assertIn("the first thing I asked", out)
        self.assertIn("the newest thing I asked", out)
        # The summary body is the model's copy, not yours.
        self.assertNotIn("they talked", out)


class TheRecordOnDisk(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.addCleanup(self.tmp.cleanup)

    def _session(self) -> int:
        sid = self.db.new_session("m", {})
        for i, (role, body) in enumerate(
            [
                ("user", "one"),
                ("assistant", "two"),
                ("user", "three"),
                ("assistant", "four"),
                ("user", "five"),
            ]
        ):
            self.db.add_message(sid, i, role, body)
        return sid

    def test_compacted_turns_are_still_in_the_record(self):
        sid = self._session()
        self.db.rewrite_history(
            sid,
            [
                Message(role="user", content="one"),
                Message(role="user", content="[EARLIER…] a summary"),
                Message(role="user", content="five"),
            ],
        )
        live = [m["content"] for m in self.db.load_messages(sid)]
        self.assertNotIn("three", live, "the model should not still have it")

        record = [m["content"] for m in self.db.full_record(sid)]
        self.assertIn("three", record, "the screen lost a turn to compaction")

    def test_the_re_inserted_copies_are_not_shown_twice(self):
        sid = self._session()
        self.db.rewrite_history(
            sid,
            [
                Message(role="user", content="one"),
                Message(role="user", content="[EARLIER…] a summary"),
                Message(role="user", content="five"),
            ],
        )
        record = [m["content"] for m in self.db.full_record(sid)]
        self.assertEqual(record.count("one"), 1)
        self.assertEqual(record.count("five"), 1)
        self.assertEqual(
            record,
            ["one", "two", "three", "four", "five", "[EARLIER…] a summary"],
            "the record is not the order it happened in",
        )

    def test_an_uncompacted_session_is_unchanged(self):
        # The control: dedup must not touch a conversation that never
        # compacted, or it silently edits every session to fix one.
        sid = self._session()
        self.assertEqual(
            [m["content"] for m in self.db.full_record(sid)],
            [m["content"] for m in self.db.load_messages(sid)],
        )


class AStoredFailureIsDrawnAsOne(unittest.TestCase):
    """A tool row is stored in its container since the envelope protocol, so it
    opens on `<tool_result_…>` or `<untrusted_data_…>`."""

    def drawn_result(self, stored: str) -> str:
        call = {
            "id": "c1",
            "type": "function",
            "function": {"name": "bash", "arguments": '{"command": "ls"}'},
        }
        return drawn(
            [
                Message(role="user", content="go"),
                Message(role="assistant", content="", tool_calls=[call]),
                Message(
                    role="tool", content=stored, tool_call_id="c1", name="bash"
                ),
            ]
        )

    def stored(self, body: str, extra: str = "") -> str:
        import time

        from yvsai.core import provenance

        return provenance.call_message(
            "bash", body, extra, since=provenance.mark(), started=time.time()
        )

    def test_a_contained_refusal_is_drawn_failed(self):
        from yvsai.tools import permissions

        out = self.drawn_result(self.stored("", permissions.DENIAL_MESSAGE))
        self.assertIn("✗", out)
        self.assertNotIn("<tool_result_", out)

    def test_a_wrapped_error_is_drawn_failed(self):
        out = self.drawn_result(self.stored("error: exit 2"))
        self.assertIn("✗", out)
        self.assertNotIn("<untrusted_data_", out)

    def test_a_row_from_before_the_envelopes_still_is(self):
        out = self.drawn_result(
            "BLOCKED: the user denied this.\n[08:24:03 → 08:24:04, 1.3s]"
        )
        self.assertIn("✗", out)

    def test_a_success_is_not(self):
        # The control: a result that worked is drawn as one.
        out = self.drawn_result(self.stored("a.txt\nb.txt"))
        self.assertNotIn("✗", out)
        self.assertIn("⧫", out)
        self.assertNotIn("failed", out)


if __name__ == "__main__":
    unittest.main()
