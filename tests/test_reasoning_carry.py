"""The model's reasoning was shown, counted, and thrown away."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ItRidesOnTheAssistantTurn(unittest.TestCase):
    def msg(self, **kw):
        from yvsai.core.client import Message

        return Message("assistant", "the answer", **kw)

    def test_it_goes_out_as_reasoning_content(self):
        self.assertEqual(
            self.msg(reasoning="I weighed X").to_api()["reasoning_content"],
            "I weighed X",
        )

    def test_an_empty_one_is_not_sent(self):
        """Sending the key empty claims the model thought nothing, which is a
        different statement from not recording it."""
        self.assertNotIn("reasoning_content", self.msg().to_api())
        self.assertNotIn("reasoning_content", self.msg(reasoning="").to_api())

    def test_it_survives_beside_tool_calls(self):
        # The case the rule is actually about.
        d = self.msg(
            reasoning="I weighed X",
            tool_calls=[{"id": "1", "function": {"name": "x"}}],
        ).to_api()
        self.assertIn("reasoning_content", d)
        self.assertIn("tool_calls", d)

    def test_a_user_turn_never_carries_it(self):
        from yvsai.core.client import Message

        self.assertNotIn(
            "reasoning_content",
            Message("user", "hi", reasoning="not mine").to_api(),
        )


class TheStreamKeepsTheText(unittest.TestCase):
    def test_stats_joins_the_pieces(self):
        from yvsai.core.client import Stats

        s = Stats()
        s.reasoning_parts.extend(["I weighed ", "X against Y"])
        self.assertEqual(s.reasoning_text, "I weighed X against Y")

    def test_it_starts_empty(self):
        from yvsai.core.client import Stats

        self.assertEqual(Stats().reasoning_text, "")

    def test_the_parser_appends_it(self):
        # It counted len(rc)//4 and discarded rc.
        import inspect

        from yvsai.core import client

        src = inspect.getsource(client.ChatClient)
        self.assertIn("stats.reasoning_parts.append(rc)", src)


class ItSurvivesAResume(unittest.TestCase):
    """/resume rebuilds the history from the database, so a conversation
    reopened without it walks into the same 400 the live path was just fixed
    for."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def rows(self):
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("m", {}, "u1")
        d.add_message(sid, 0, "user", "go")
        d.add_message(
            sid,
            1,
            "assistant",
            "ok",
            tool_calls=[{"id": "1", "function": {"name": "x"}}],
            reasoning="I weighed X against Y",
        )
        return d, sid

    def test_the_column_round_trips(self):
        d, sid = self.rows()
        self.assertEqual(
            d.load_messages(sid)[1]["reasoning"], "I weighed X against Y"
        )

    def test_it_comes_back_as_a_message_field(self):
        from yvsai.core.shared import _messages

        _d, sid = self.rows()
        self.assertEqual(_messages(sid)[1].reasoning, "I weighed X against Y")

    def test_and_reaches_the_wire_again(self):
        from yvsai.core.shared import _messages

        _d, sid = self.rows()
        self.assertEqual(
            _messages(sid)[1].to_api()["reasoning_content"],
            "I weighed X against Y",
        )

    def test_a_row_from_before_the_column_is_none_not_empty(self):
        """An empty string would say the model thought nothing."""
        d, sid = self.rows()
        self.assertIsNone(d.load_messages(sid)[0]["reasoning"])


class TheRealDoorsCarryItToo(unittest.TestCase):
    """The class above drove `db.add_message(reasoning=…)` and the peer-sync
    `_messages` DIRECTLY."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def test_remember_turn_persists_the_reasoning(self):
        from yvsai.core.client import Message
        from yvsai.core.session import Session
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("m", {}, "u1")

        class Stub:
            _remember_turn = Session._remember_turn
            history: list = []
            _pct_cache = None
            _is_child = False
            _session_id = sid

        stub = Stub()
        stub._remember_turn(
            Message(
                "assistant",
                "ok",
                tool_calls=[{"id": "1", "function": {"name": "x"}}],
                reasoning="I weighed X",
            )
        )
        self.assertEqual(d.load_messages(sid)[-1]["reasoning"], "I weighed X")

    def test_resume_restores_the_reasoning(self):
        from yvsai.store import settings as S
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("m", {}, "u1")
        d.add_message(sid, 0, "user", "go")
        d.add_message(
            sid, 1, "assistant", "ok", reasoning="I weighed X against Y"
        )
        msgs, _meta, _title = S.load_conversation(sid)
        asst = [m for m in msgs if m.role == "assistant"][0]
        self.assertEqual(asst.reasoning, "I weighed X against Y")

    def test_a_resumed_turn_with_no_reasoning_is_none(self):
        # The control: the field survives as None, not "", for a turn
        # that never recorded one.
        from yvsai.store import settings as S
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("m", {}, "u1")
        d.add_message(sid, 0, "user", "go")
        msgs, _meta, _title = S.load_conversation(sid)
        self.assertIsNone(msgs[0].reasoning)


if __name__ == "__main__":
    unittest.main()
