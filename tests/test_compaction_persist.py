"""What a resumed conversation starts from."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ResumeStartsWhereYouLeftOff(unittest.TestCase):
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

        from yvsai.store import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod.db()
        self.sid = self.db.new_session("m", {})
        for i in range(6):
            self.db.add_message(
                self.sid, i, "user" if i % 2 == 0 else "assistant", f"turn {i}"
            )

    def _live(self):
        return [m["content"] for m in self.db.load_messages(self.sid)]

    def test_everything_is_there_to_begin_with(self):
        self.assertEqual(len(self._live()), 6)

    def test_after_a_rewrite_only_the_new_history_comes_back(self):
        from yvsai.core.client import Message

        self.db.rewrite_history(
            self.sid, [Message("user", "summary"), Message("user", "turn 5")]
        )
        self.assertEqual(self._live(), ["summary", "turn 5"])

    def test_the_replaced_turns_are_kept_for_the_replay_harness(self):
        """The same rows are what measures a run."""
        from yvsai.core.client import Message

        self.db.rewrite_history(self.sid, [Message("user", "summary")])
        everything = self.db.load_messages(self.sid, include_superseded=True)
        self.assertIn("turn 0", [m["content"] for m in everything])
        self.assertEqual(len(everything), 7)

    def test_a_second_compaction_supersedes_the_first(self):
        from yvsai.core.client import Message

        self.db.rewrite_history(self.sid, [Message("user", "summary one")])
        self.db.rewrite_history(self.sid, [Message("user", "summary two")])
        self.assertEqual(self._live(), ["summary two"])

    def test_tool_calls_survive_the_round_trip(self):
        """A rewritten history that loses a tool_call_id is one the API rejects
        on the next turn."""
        from yvsai.core.client import Message

        self.db.rewrite_history(
            self.sid,
            [
                Message(
                    "assistant",
                    "",
                    tool_calls=[
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "bash", "arguments": "{}"},
                        }
                    ],
                ),
                Message("tool", "out", tool_call_id="c1", name="bash"),
            ],
        )
        rows = self.db.load_messages(self.sid)
        self.assertEqual(rows[0]["tool_calls"][0]["id"], "c1")
        self.assertEqual(rows[1]["tool_call_id"], "c1")

    def test_new_turns_after_a_rewrite_land_after_it(self):
        from yvsai.core.client import Message

        self.db.rewrite_history(self.sid, [Message("user", "summary")])
        self.db.add_message(
            self.sid, self.db.next_seq(self.sid), "user", "new"
        )
        self.assertEqual(self._live(), ["summary", "new"])


class CompactionTellsTheDatabase(unittest.TestCase):
    def test_do_compact_rewrites_the_stored_history(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def do_compact")
        body = src[i : src.index("\n    def ", i + 10)]
        self.assertIn("rewrite_history", body)


if __name__ == "__main__":
    unittest.main()


class ALoadedSkillSurvivesBoth(unittest.TestCase):
    """A skill is spared by compaction."""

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

        from yvsai.store import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod.db()

    BODY = "# deploy\n\n" + "Push the staging branch first. " * 12

    def _history(self):
        from yvsai.core.client import Message

        h = [Message("system", "s"), Message("user", "start")]
        for i in range(12):
            h.append(Message("assistant", f"step {i}. " * 40))
            if i == 4:
                h.append(
                    Message(
                        "assistant",
                        "",
                        tool_calls=[
                            {
                                "id": "s1",
                                "type": "function",
                                "function": {
                                    "name": "skill_load",
                                    "arguments": '{"name": "deploy"}',
                                },
                            }
                        ],
                    )
                )
                h.append(
                    Message(
                        "tool", self.BODY, tool_call_id="s1", name="skill_load"
                    )
                )
            h.append(Message("user", f"go on {i}. " * 40))
        return h

    def test_compaction_keeps_it(self):
        from yvsai.core import compaction

        new, stats = compaction.compact(
            self._history(), summarize=lambda t: "a summary", ctx_limit=4000
        )
        self.assertTrue(stats["ok"])
        self.assertIn(self.BODY, [m.content for m in new])

    def test_and_it_is_still_there_after_a_resume(self):
        from yvsai.core import compaction

        sid = self.db.new_session("m", {})
        new, _ = compaction.compact(
            self._history(), summarize=lambda t: "a summary", ctx_limit=4000
        )
        self.db.rewrite_history(sid, new)
        rows = self.db.load_messages(sid)
        self.assertIn(self.BODY, [r["content"] for r in rows])

    def test_the_skill_call_keeps_its_pairing_through_the_round_trip(self):
        """A tool result whose assistant call is gone is rejected by the API."""
        from yvsai.core import compaction

        sid = self.db.new_session("m", {})
        new, _ = compaction.compact(
            self._history(), summarize=lambda t: "a summary", ctx_limit=4000
        )
        self.db.rewrite_history(sid, new)
        rows = self.db.load_messages(sid)
        ids = {r["tool_call_id"] for r in rows if r["role"] == "tool"}
        called = {tc["id"] for r in rows for tc in (r["tool_calls"] or [])}
        self.assertEqual(ids, called)
