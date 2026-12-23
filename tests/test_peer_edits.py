"""Two terminals in one directory learn of each other's file edits."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import sandbox_home  # noqa: E402
from yvsai.core import roster  # noqa: E402


class _InAHome(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-edits-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.a = str(home / "projA")
        os.makedirs(self.a)
        self.addCleanup(roster.resign)
        self.file = str(Path(self.a) / "src" / "a.py")

    def _me(self):
        return roster.register(cwd=self.a, uuid="u-me")


class TheLog(_InAHome):
    def test_an_edit_is_seen_by_a_peer_and_not_by_its_author(self):
        me = self._me()
        self.assertTrue(roster.note_edit(self.a, self.file, "edited"))
        rows = roster.peer_edits(self.a, owner="bravo-vega")
        self.assertEqual([r["path"] for r in rows], [self.file])
        self.assertEqual(rows[0]["who"], me.name)
        self.assertEqual(rows[0]["verb"], "edited")
        self.assertEqual(roster.peer_edits(self.a, owner=me.name), [])

    def test_a_childs_edit_belongs_to_its_terminal(self):
        roster.register(
            cwd=self.a, uuid="u-kid", kind="agent", parent="alpha-polaris"
        )
        roster.note_edit(self.a, self.file, "wrote")
        # The terminal that owns the child does not read its own tree's
        # work as a peer's.
        self.assertEqual(roster.peer_edits(self.a, owner="alpha-polaris"), [])
        rows = roster.peer_edits(self.a, owner="bravo-vega")
        self.assertEqual(rows[0]["owner"], "alpha-polaris")

    def test_only_what_is_after_since_and_not_yet_seen(self):
        self._me()
        roster.note_edit(self.a, self.file, "edited")
        first = roster.peer_edits(self.a, owner="x")[0]
        self.assertEqual(
            roster.peer_edits(self.a, owner="x", since=time.time() + 1), []
        )
        self.assertEqual(
            roster.peer_edits(self.a, owner="x", seen={first["id"]}), []
        )

    def test_a_path_outside_the_directory_is_not_recorded(self):
        self._me()
        self.assertFalse(
            roster.note_edit(self.a, "/tmp/elsewhere.py", "edited")
        )
        self.assertEqual(roster.peer_edits(self.a, owner="x"), [])

    def test_nothing_is_recorded_by_a_process_with_no_name(self):
        self.assertFalse(roster.note_edit(self.a, self.file, "edited"))

    def test_the_file_is_bounded(self):
        self._me()
        for i in range(roster.EDITS_CAP + 10):
            roster.note_edit(self.a, f"{self.a}/f{i}.py", "edited")
        rows = roster.peer_edits(self.a, owner="x")
        self.assertLessEqual(len(rows), roster.EDITS_CAP)
        # The newest survive.
        self.assertTrue(
            rows[-1]["path"].endswith(f"f{roster.EDITS_CAP + 9}.py")
        )

    def test_the_trim_writes_its_own_temp_file(self):
        """Two processes overrunning the cap at once each wrote `edits.tmp` and
        renamed it."""
        self._me()
        seen: list[str] = []
        real = roster.os.replace

        def spy(src, dst):
            seen.append(str(src))
            return real(src, dst)

        roster.os.replace = spy
        self.addCleanup(setattr, roster.os, "replace", real)
        for i in range(roster.EDITS_CAP + 2):
            roster.note_edit(self.a, f"{self.a}/g{i}.py", "edited")
        self.assertTrue(seen, "the cap was never overrun")
        for src in seen:
            self.assertIn(str(os.getpid()), Path(src).name)
            self.assertFalse(Path(src).exists(), "temp file left behind")


class TheNote(unittest.TestCase):
    def _row(self, **kw):
        base = dict(
            id="1",
            who="bravo-vega",
            owner="bravo-vega",
            path="/w/src/a.py",
            verb="edited",
            at=time.time(),
        )
        base.update(kw)
        return base

    def test_it_names_who_what_and_when(self):
        row = self._row()
        note = roster.edits_note([row])
        self.assertIn("bravo-vega", note)
        self.assertIn("/w/src/a.py", note)
        self.assertIn(
            time.strftime("%H:%M:%S", time.localtime(row["at"])), note
        )
        self.assertIn("edited", note)

    def test_it_says_what_it_cannot_see_and_asks_for_a_re_read(self):
        note = roster.edits_note([self._row()])
        self.assertIn("file tools", note)
        self.assertIn("shell", note.lower())
        self.assertIn("re-read", note.lower())

    def test_nothing_for_nothing(self):
        self.assertEqual(roster.edits_note([]), "")

    def test_a_childs_edit_names_its_terminal(self):
        note = roster.edits_note(
            [self._row(who="code-sweep", owner="bravo-vega")]
        )
        self.assertIn("code-sweep", note)
        self.assertIn("bravo-vega", note)


class TheSessionTakes(_InAHome):
    def test_taken_once_and_the_stamp_is_dropped(self):
        from yvsai.core.session import Session
        from yvsai.tools.builtin import state

        self._me()
        p = Path(self.file)
        p.parent.mkdir(parents=True)
        p.write_text("x")
        state.record(p)
        self.addCleanup(state.forget, p)
        roster.note_edit(self.a, self.file, "edited")
        roster.resign()  # the reader is another process with no row here
        reader = NS(_peer_edits_seen=set(), _started_at=0.0)
        note = Session._take_peer_edits(reader, self.a)
        self.assertIn(self.file, note)
        self.assertNotIn(str(p), state.seen)
        self.assertEqual(Session._take_peer_edits(reader, self.a), "")


class TheTreeIsHeard(_InAHome):
    """An agent's own tree reaches it mid-turn (the subagent design, piece 5):
    a file it read that another agent of the tree wrote, and the project
    instructions whoever of the tree wrote them."""

    def _kid(self, name):
        roster.resign()
        return roster.register(
            cwd=self.a,
            uuid=f"u-{name}",
            name=name,
            kind="agent",
            parent="alpha-polaris",
        )

    def test_a_file_it_read_is_heard_and_one_it_did_not_is_not(self):
        self._kid("writer")
        roster.note_edit(self.a, self.file, "edited")
        reader = self._kid("reader")
        got = roster.tree_edits(
            self.a, "alpha-polaris", reader.name, read=[self.file]
        )
        self.assertEqual([r["path"] for r in got], [self.file])
        self.assertEqual(
            roster.tree_edits(self.a, "alpha-polaris", reader.name, read=[]),
            [],
        )
        self.assertEqual(
            roster.tree_edits(
                self.a, "alpha-polaris", "writer", read=[self.file]
            ),
            [],
        )
        self.assertEqual(
            roster.tree_edits(
                self.a, "bravo-vega", reader.name, read=[self.file]
            ),
            [],
            "another terminal's tree is peer_edits' business",
        )

    def test_the_project_file_is_heard_unread(self):
        self._kid("writer")
        for name in ("AGENTS.md", "CLAUDE.md"):
            roster.note_edit(self.a, str(Path(self.a) / name), "edited")
        reader = self._kid("reader")
        got = roster.tree_edits(self.a, "alpha-polaris", reader.name)
        self.assertEqual(len(got), 2)
        note = roster.tree_edits_note(got)
        self.assertIn("project_doc", note)
        self.assertIn("your own", note)

    def test_the_note_is_not_the_peers(self):
        self._kid("writer")
        roster.note_edit(self.a, self.file, "edited")
        got = roster.tree_edits(
            self.a, "alpha-polaris", "reader", read=[self.file]
        )
        note = roster.tree_edits_note(got)
        self.assertIn(self.file, note)
        self.assertNotIn("project_doc", note)
        self.assertEqual(roster.tree_edits_note([]), "")

    def test_the_session_takes_them_once_and_drops_the_stamp(self):
        from yvsai.core.session import Session
        from yvsai.tools.builtin import state

        p = Path(self.file)
        p.parent.mkdir(parents=True)
        p.write_text("x")
        self._kid("writer")
        roster.note_edit(self.a, self.file, "edited")
        self._kid("reader")
        state.record(p)
        self.addCleanup(state.forget, p)
        reader = NS(_peer_edits_seen=set(), _started_at=0.0)
        note = Session._take_peer_edits(reader, self.a, whole_tree=True)
        self.assertIn(self.file, note)
        self.assertNotIn(str(p), state.seen)
        self.assertEqual(
            Session._take_peer_edits(reader, self.a, whole_tree=True), ""
        )


class NotSaidTwice(_InAHome):
    """The read→edit notices already tell a child at the top of each turn and
    the terminal at every round."""

    def test_outside_a_childs_round_only_the_project_file(self):
        from yvsai.core.session import Session
        from yvsai.tools.builtin import state

        p = Path(self.file)
        p.parent.mkdir(parents=True)
        p.write_text("x")
        TheTreeIsHeard._kid(self, "writer")
        roster.note_edit(self.a, self.file, "edited")
        doc = str(Path(self.a) / "AGENTS.md")
        roster.note_edit(self.a, doc, "edited")
        TheTreeIsHeard._kid(self, "reader")
        state.record(p)
        self.addCleanup(state.forget, p)
        reader = NS(_peer_edits_seen=set(), _started_at=0.0)
        note = Session._take_peer_edits(reader, self.a)
        self.assertIn("AGENTS.md", note)
        self.assertNotIn(self.file, note)
        again = Session._take_peer_edits(reader, self.a, whole_tree=True)
        self.assertEqual(again, "", "marked seen, never said twice")

    def test_a_childs_round_boundary_says_the_tree(self):
        from yvsai.core.session import Session
        from yvsai.tools.builtin import state

        p = Path(self.file)
        p.parent.mkdir(parents=True)
        p.write_text("x")
        TheTreeIsHeard._kid(self, "writer")
        roster.note_edit(self.a, self.file, "edited")
        TheTreeIsHeard._kid(self, "reader")
        state.record(p)
        self.addCleanup(state.forget, p)
        reader = NS(_peer_edits_seen=set(), _started_at=0.0)
        note = Session._take_peer_edits(reader, self.a, whole_tree=True)
        self.assertIn(self.file, note)


class TheScreenPeeks(_InAHome):
    def test_drawn_once_and_never_consumed(self):
        import io

        from yvsai.core import background
        from yvsai.ui import render, theme

        buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(buf)
        self._me()
        roster.note_edit(self.a, self.file, "edited")
        roster.resign()
        app = NS(t=theme.get("fool"), _started_at=0.0)
        background.check_peer_edits(app, self.a)
        self.assertIn("a.py", buf.getvalue())
        n = len(buf.getvalue())
        background.check_peer_edits(app, self.a)
        self.assertEqual(len(buf.getvalue()), n)
        # Still owed to the model.
        self.assertEqual(len(roster.peer_edits(self.a, owner="")), 1)


if __name__ == "__main__":
    unittest.main()
