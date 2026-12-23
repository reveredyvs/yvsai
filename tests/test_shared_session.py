"""One conversation, two processes typing into it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", "/tmp/yvsai-test-home")


class _Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        from yvsai import paths
        from yvsai.store import db as dbmod

        importlib.reload(paths)
        dbmod._db = None
        self.addCleanup(lambda: importlib.reload(paths))
        self.addCleanup(lambda: setattr(dbmod, "_db", None))
        # agents._self is a module global that another test module sets
        # and does not put back.
        from yvsai.core import agents

        was = agents.me()
        agents.set_self(None)
        self.addCleanup(agents.set_self, was)


class _Fake:
    """Just enough of a Repl for the sync to work on."""

    def __init__(self, sid=None):
        self._session_id = sid
        self.history: list = []


class ThePointer(_Home):
    def test_it_round_trips(self):
        from yvsai.core import shared

        shared.set_current(42)
        self.assertEqual(shared.current(), 42)

    def test_nothing_written_reads_as_nothing(self):
        from yvsai.core import shared

        self.assertIsNone(shared.current())

    def test_clearing_it_clears_it(self):
        from yvsai.core import shared

        shared.set_current(42)
        shared.set_current(None)
        self.assertIsNone(shared.current())

    def test_junk_in_the_file_is_not_a_crash(self):
        from yvsai.core import shared

        shared.pointer_file().parent.mkdir(parents=True, exist_ok=True)
        shared.pointer_file().write_text("not a number")
        self.assertIsNone(shared.current())

    def test_it_is_readable_with_cat(self):
        """The argument that put the job index beside its logs: when the
        program will not start, the state should still be legible."""
        from yvsai.core import shared

        shared.set_current(7)
        self.assertEqual(shared.pointer_file().read_text().strip(), "7")


class ATerminalIsNotAChild(_Home):
    """The guard that keeps a subagent from stealing the pointer read the
    terminal as a subagent too."""

    def setUp(self):
        super().setUp()
        from yvsai.core import agents

        was = agents.me()
        self.addCleanup(agents.set_self, was)
        self.agents = agents

    def test_the_terminal_writes_the_pointer(self):
        from yvsai.core import shared

        self.agents.set_self(
            self.agents.create(goal="the main conversation", depth=0)
        )
        shared.set_current(11)
        self.assertEqual(shared.current(), 11)

    def test_a_child_still_does_not(self):
        """The control, and the reason the guard exists."""
        from yvsai.core import shared

        shared.set_current(11)
        self.agents.set_self(
            self.agents.create(goal="sweep", depth=1, name="code-sweep")
        )
        shared.set_current(99)
        self.assertEqual(shared.current(), 11)


class Syncing(_Home):
    def _session(self, *texts):
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        for t in texts:
            db().add_message(sid, db().next_seq(sid), "user", t)
        return sid

    def test_no_session_is_nothing_to_do(self):
        from yvsai.core import shared

        self.assertEqual(shared.sync(_Fake(None)), 0)

    def test_the_first_look_does_not_report_arrivals(self):
        """Everything already there is not news."""
        from yvsai.core import shared

        sid = self._session("a", "b")
        r = _Fake(sid)
        self.assertEqual(shared.sync(r), 0)

    def test_nothing_new_is_no_reload(self):
        from yvsai.core import shared

        sid = self._session("a")
        r = _Fake(sid)
        shared.sync(r)
        before = r.history
        self.assertEqual(shared.sync(r), 0)
        self.assertIs(r.history, before)

    def test_a_message_from_the_other_process_arrives(self):
        from yvsai.core import shared
        from yvsai.core.client import Message
        from yvsai.store.db import db

        sid = self._session("a")
        r = _Fake(sid)
        shared.sync(r)
        r.history = [Message("user", "a")]
        db().add_message(sid, db().next_seq(sid), "user", "from the phone")
        self.assertEqual(shared.sync(r), 1)
        self.assertEqual(r.history[-1].content, "from the phone")

    def test_the_whole_history_comes_back_not_just_the_tail(self):
        """Compaction rewrites rows rather than appending, so a diff of the
        tail would keep messages the other process just replaced."""
        from yvsai.core import shared
        from yvsai.store.db import db

        sid = self._session("a", "b", "c")
        r = _Fake(sid)
        shared.sync(r)
        r.history = []
        db().add_message(sid, db().next_seq(sid), "user", "d")
        shared.sync(r)
        self.assertEqual([m.content for m in r.history], ["a", "b", "c", "d"])

    def test_a_tool_message_keeps_its_pairing(self):
        """An assistant turn whose tool_call has no reply is a 400 on every
        request from then on."""
        from yvsai.core import shared
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        db().add_message(
            sid,
            db().next_seq(sid),
            "assistant",
            "",
            tool_calls=[
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{}"},
                }
            ],
        )
        db().add_message(
            sid, db().next_seq(sid), "tool", "ok", tool_call_id="c1"
        )
        r = _Fake(sid)
        shared.sync(r)
        r.history = []
        db().add_message(sid, db().next_seq(sid), "user", "next")
        shared.sync(r)
        self.assertEqual(r.history[0].tool_calls[0]["id"], "c1")
        self.assertEqual(r.history[1].tool_call_id, "c1")

    def test_a_missing_session_row_is_not_a_crash(self):
        from yvsai.core import shared

        self.assertEqual(shared.sync(_Fake(999999)), 0)


class Attaching(_Home):
    def test_it_opens_whatever_is_current(self):
        from yvsai.core import shared
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        db().add_message(
            sid, db().next_seq(sid), "user", "started at the desk"
        )
        shared.set_current(sid)

        r = _Fake(None)
        self.assertTrue(shared.attach(r))
        self.assertEqual(r._session_id, sid)
        self.assertEqual(r.history[-1].content, "started at the desk")

    def test_with_no_pointer_it_starts_fresh(self):
        """A daemon that refuses to run because nobody has opened a
        conversation yet is a daemon that cannot be the first one to."""
        from yvsai.core import shared

        r = _Fake(None)
        self.assertFalse(shared.attach(r))
        self.assertIsNone(r._session_id)


class AChildIsNotTheCurrentConversation(_Home):
    """A subagent has its own conversation and its own session row, and
    `_remember_turn` creates one the moment it says anything."""

    def _be(self, **kw):
        from yvsai.core import agents

        was = agents.me()
        self.addCleanup(agents.set_self, was)
        agents.set_self(agents.create(**kw))

    def test_a_child_does_not_repoint_it(self):
        from yvsai.core import shared

        shared.set_current(5)
        self._be(goal="sweep", depth=1, name="code-sweep")
        shared.set_current(99)
        self.assertEqual(shared.current(), 5)

    def test_and_a_child_cannot_clear_it_either(self):
        from yvsai.core import shared

        shared.set_current(5)
        self._be(goal="sweep", depth=1, name="code-sweep")
        shared.set_current(None)
        self.assertEqual(shared.current(), 5)

    def test_a_grandchild_cannot_either(self):
        """Seq 2."""
        from yvsai.core import shared

        shared.set_current(5)
        self._be(goal="deeper", depth=2, name="leaf")
        shared.set_current(99)
        self.assertEqual(shared.current(), 5)


class TheReplWritesThePointer(_Home):
    def test_setting_the_session_records_it(self):
        """In the setter, which is the reason the property exists: a fourth
        assignment site is the one that forgets."""
        from yvsai.app import Repl
        from yvsai.core import shared

        r = Repl.__new__(Repl)
        r._session_id = 5
        self.assertEqual(shared.current(), 5)


if __name__ == "__main__":
    unittest.main()
