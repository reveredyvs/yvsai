"""An end-of-turn nudge is held for the next message, not asked then."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tests.test_nudge_lifecycle import _answer, _call, _Turn  # noqa: E402


class _Records(BaseHTTPRequestHandler):
    """A call, a claim of done, and then plain answers."""

    bodies: list[str] = []

    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Records.bodies.append(raw.decode("utf-8", "replace"))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        n = len(_Records.bodies)
        if n == 1:
            self.wfile.write(_call())
        elif n == 2:
            self.wfile.write(_answer("All done. The fog rule is fixed."))
        else:
            self.wfile.write(_answer("Looking at it now."))

    def log_message(self, *a):
        """Silence."""


class _Held(_Turn):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Records)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    def setUp(self):
        super().setUp()
        _Records.bodies = []

    def sent(self, n: int) -> str:
        """Everything request `n` (from 1) carried, as one text."""
        body = json.loads(_Records.bodies[n - 1])
        return "\n".join(
            m["content"] if isinstance(m["content"], str) else ""
            for m in body["messages"]
            if m.get("content")
        )


class TheTurnEndsWhereTheModelEndedIt(_Held):
    def test_no_request_follows_the_answer(self):
        self.run_turn()
        self.assertEqual(
            len(_Records.bodies), 2, "the call's round and the answer's"
        )

    def test_the_answer_is_the_last_thing_in_history(self):
        s = self.run_turn()
        self.assertEqual(s.history[-1].role, "assistant")
        self.assertIn("All done", s.history[-1].content)

    def test_and_no_note_was_put_into_history(self):
        s = self.run_turn()
        notes = [
            m
            for m in s.history
            if m.role == "user"
            and isinstance(m.content, str)
            and m.content.lstrip().startswith("<system_note_")
        ]
        self.assertEqual(notes, [])

    def test_the_answer_is_not_set_aside(self):
        self.run_turn()
        self.assertNotIn("set aside", self.out.getvalue())


class NothingIsDrawn(_Held):
    """Held, the note changes nothing a user reads so the feed says nothing and
    the trace keeps the record (`ItIsTraced`)."""

    def test_no_row_for_a_held_note(self):
        self.run_turn()
        text = self.out.getvalue()
        self.assertNotIn("\u21ba", text)
        self.assertNotIn("still open", text)
        self.assertNotIn("next message", text)
        self.assertNotIn("asked again", text)

    def test_nor_when_the_next_message_carries_it(self):
        s = self.run_turn()
        s._send("thanks, now the rail")
        text = self.out.getvalue()
        self.assertNotIn("\u21ba", text)
        self.assertNotIn("still open", text)


class ItIsTraced(_Held):
    def test_as_a_nudge_that_was_held(self):
        self.run_turn()
        rows = [kw for k, kw in self.traced if k == "nudge" and "kind" in kw]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["kind"], "close")
        self.assertIs(rows[0]["held"], True)
        self.assertIs(rows[0]["called"], False)


class TheNextMessageCarriesIt(_Held):
    def test_the_note_rides_the_next_request(self):
        s = self.run_turn()
        s._send("thanks, now the rail")
        self.assertEqual(len(_Records.bodies), 3)
        sent = self.sent(3)
        self.assertIn("fix the fog rule", sent)
        self.assertIn('kind="held"', sent)
        self.assertIn("thanks, now the rail", sent)

    def test_under_a_sentence_saying_when_it_was_earned(self):
        s = self.run_turn()
        s._send("thanks, now the rail")
        self.assertIn("as your last turn ended", self.sent(3))

    def test_it_was_not_in_the_turn_that_earned_it(self):
        self.run_turn()
        self.assertNotIn('kind="held"', self.sent(2))

    def test_once(self):
        s = self.run_turn()
        s._send("thanks, now the rail")
        s._send("and the footer")
        self.assertEqual(len(_Records.bodies), 4)
        self.assertNotIn('kind="held"', self.sent(4))

    def test_and_never_into_history(self):
        s = self.run_turn()
        s._send("thanks, now the rail")
        kept = "\n".join(
            m.content for m in s.history if isinstance(m.content, str)
        )
        self.assertNotIn('kind="held"', kept)

    def test_it_adds_no_rewind_point(self):
        from yvsai.core import rewind

        s = self.run_turn()
        s._send("thanks, now the rail")
        self.assertEqual(len(list(rewind.points(s.history))), 2)


class ANewConversationOwesNothing(_Held):
    def test_new_drops_what_was_held(self):
        import types

        from yvsai.commands.session import reset_for_new
        from yvsai.core.session import Session

        s = Session()
        s.transcript = types.SimpleNamespace(clear=lambda: None)
        s._nudge_held = "a note about a conversation that is gone"
        reset_for_new(s)
        self.assertEqual(s._nudge_held, "")


class TheNoteItself(unittest.TestCase):
    def test_it_is_this_programs_and_keeps_the_note_whole(self):
        from yvsai.core import harness, provenance

        inner = provenance.system_note("[System: x is open.]", kind="close")
        out = harness.held_note(inner)
        self.assertTrue(out.lstrip().startswith("<system_note_"))
        self.assertIn('kind="held"', out)
        self.assertTrue(out.endswith(inner))

    def test_nothing_held_is_nothing_said(self):
        from yvsai.core import harness

        self.assertEqual(harness.held_note(""), "")


if __name__ == "__main__":
    unittest.main()
