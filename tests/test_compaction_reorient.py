"""After a compaction the model is told what it lost, and its read stamps go
with the turns that held them.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheNote(unittest.TestCase):
    def note(self, **kw):
        from yvsai.core.harness import reorient_note

        args = dict(
            folded=40,
            cwd="/work/repo",
            branch="fix-proxy",
            status=["M src/a.py", "?? notes.md"],
            dropped=["/work/repo/src/a.py", "/work/repo/src/b.py"],
            session_id=12,
            advisor=False,
        )
        args.update(kw)
        return reorient_note(**args)

    def test_it_is_a_compacted_note(self):
        n = self.note()
        self.assertIn('kind="compacted"', n)
        self.assertIn("40", n)

    def test_it_names_where_the_process_is(self):
        n = self.note()
        self.assertIn("/work/repo", n)
        self.assertIn("fix-proxy", n)
        self.assertIn("M src/a.py", n)
        self.assertIn("?? notes.md", n)

    def test_no_repo_is_said_without_a_branch_line(self):
        n = self.note(branch="", status=[])
        self.assertNotIn("branch", n.lower())
        self.assertIn("/work/repo", n)

    def test_the_dropped_files_are_named_and_capped(self):
        from yvsai.core.harness import STALE_READS_CAP

        many = [f"/work/repo/f{i}.py" for i in range(STALE_READS_CAP + 3)]
        n = self.note(dropped=many)
        for p in many[:STALE_READS_CAP]:
            self.assertIn(p, n)
        self.assertNotIn(many[-1], n)
        self.assertIn("3 more", n)

    def test_no_dropped_files_no_file_line(self):
        n = self.note(dropped=[])
        self.assertNotIn("read again", n)

    def test_the_summary_is_called_a_claim(self):
        n = self.note().lower()
        self.assertIn("claim", n)
        self.assertIn("disk", n)

    def test_it_points_at_the_record_by_session(self):
        n = self.note(session_id=12)
        self.assertIn("session_search", n)
        self.assertIn("session_id=12", n)

    def test_a_child_has_no_session_and_is_pointed_at_nothing_false(self):
        n = self.note(session_id=None)
        self.assertNotIn("session_id=", n)

    def test_the_advisor_line_only_while_the_tool_is_held(self):
        self.assertIn("advisor", self.note(advisor=True).lower())
        self.assertNotIn("advisor", self.note(advisor=False).lower())


class _Compacts(unittest.TestCase):
    """A real Session, a stub client, a history long enough to fold."""

    SUMMARY = (
        "## Outstanding\nNone.\n\n## Goal\nship it\n\n"
        "## Constraints & preferences\n- none\n\n## Done\n1. read a.py\n\n"
        "## State\ncwd /work\n\n## Blocked\nnone\n"
    )

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        self.home = tempfile.mkdtemp()
        os.environ["YVSAI_HOME"] = self.home
        self.addCleanup(self._restore)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folded = Path(self.tmp.name) / "folded.py"
        self.kept = Path(self.tmp.name) / "kept.py"
        self.folded.write_text("one\n")
        self.kept.write_text("two\n")
        from yvsai.tools.builtin import state

        self.state = state
        self._seen = dict(state.seen)
        state.seen.clear()
        self.addCleanup(self._restore_state)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def _restore_state(self):
        self.state.seen.clear()
        self.state.seen.update(self._seen)

    @staticmethod
    def _read(cid: str, path: Path):
        from yvsai.core.client import Message

        return [
            Message(
                "assistant",
                "",
                tool_calls=[
                    {
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": str(path)}),
                        },
                    }
                ],
            ),
            Message("tool", "1\tcontents", tool_call_id=cid, name="read_file"),
        ]

    def session(self, **settings):
        from yvsai.core.client import Message, Stats
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "ctx": 32768, **settings}
        s.srv.state.running = True
        s._session_id = None
        self.prompts = []

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                self.prompts.append(messages[0].content)
                return self.SUMMARY, Stats(), []

        s.client = Client()
        h = [Message("user", "start"), Message("assistant", "ok")]
        h += self._read("r1", self.folded)
        h += [Message("user", f"turn {i} " + "x" * 900) for i in range(60)]
        h += self._read("r2", self.kept)
        h += [Message("user", "recent"), Message("assistant", "reply")]
        s.history = h
        self.state.record(self.folded)
        self.state.record(self.kept)
        return s

    def compact(self, **settings):
        s = self.session(**settings)
        s.do_compact()
        self.assertTrue(self.prompts, "the summariser was never asked")
        return s

    @staticmethod
    def notes(s):
        return [
            m.content
            for m in s.history
            if isinstance(m.content, str) and 'kind="compacted"' in m.content
        ]


class TheStampsGoWithTheTurns(_Compacts):
    def test_a_folded_read_loses_its_stamp(self):
        self.compact()
        self.assertNotIn(str(self.folded), self.state.seen)

    def test_a_read_still_in_the_tail_keeps_it(self):
        self.compact()
        self.assertIn(str(self.kept), self.state.seen)

    def test_the_guard_then_asks_for_a_read(self):
        self.compact()
        self.assertIsNotNone(self.state.check(self.folded))
        self.assertIsNone(self.state.check(self.kept))


class TheNoteFollowsTheSummary(_Compacts):
    def test_exactly_one_and_after_the_summary(self):
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        s = self.compact()
        notes = self.notes(s)
        self.assertEqual(len(notes), 1)
        idx = [
            i
            for i, m in enumerate(s.history)
            if isinstance(m.content, str)
            and m.content.startswith(SUMMARY_PREAMBLE[:40])
        ]
        self.assertEqual(len(idx), 1)
        at = next(i for i, m in enumerate(s.history) if m.content == notes[0])
        self.assertGreater(at, idx[0])

    def test_it_names_the_folded_file_and_not_the_kept_one(self):
        s = self.compact()
        n = self.notes(s)[0]
        self.assertIn(str(self.folded), n)
        self.assertNotIn(str(self.kept), n)

    def test_it_is_not_inside_the_summary(self):
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        s = self.compact()
        body = next(
            m.content
            for m in s.history
            if isinstance(m.content, str)
            and m.content.startswith(SUMMARY_PREAMBLE[:40])
        )
        self.assertNotIn('kind="compacted"', body)

    def test_the_advisor_line_follows_the_switch(self):
        on = self.notes(self.compact(advisor_enabled=True))[0]
        off = self.notes(self.compact(advisor_enabled=False))[0]
        self.assertIn("advisor", on.lower())
        self.assertNotIn("advisor", off.lower())

    def test_a_skipped_compaction_says_nothing(self):
        s = self.session()
        s.history = s.history[:4]
        s.do_compact()
        self.assertEqual(self.notes(s), [])
        self.assertIn(str(self.folded), self.state.seen)


class TheStateSectionAsksForWhatAContinuationNeeds(unittest.TestCase):
    def test_line_ranges(self):
        from yvsai.core.compaction import SUMMARY_PROMPT

        state = SUMMARY_PROMPT.split("## State")[1].split("## Blocked")[0]
        self.assertIn("line", state.lower())

    def test_verified_against_assumed(self):
        from yvsai.core.compaction import SUMMARY_PROMPT

        state = SUMMARY_PROMPT.split("## State")[1].split("## Blocked")[0]
        self.assertIn("verified", state.lower())
        self.assertIn("assumed", state.lower())

    def test_the_sections_are_unchanged(self):
        """`missing_sections` and the merge read the headers; the ask grows
        under them and never at them."""
        from yvsai.core.compaction import SUMMARY_PROMPT

        for h in (
            "## Outstanding",
            "## Goal",
            "## Constraints & preferences",
            "## Done",
            "## State",
            "## Blocked",
        ):
            self.assertIn(h, SUMMARY_PROMPT)


if __name__ == "__main__":
    unittest.main()
