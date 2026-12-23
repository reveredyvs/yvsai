"""Two terminals in one checkout are offered a way not to collide."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import sandbox_home  # noqa: E402
from yvsai.core import roster  # noqa: E402


def _row(name, started, kind="terminal", parent="", goal=""):
    return roster.Row(
        name=name,
        pid=0,
        started=started,
        kind=kind,
        parent=parent,
        goal=goal,
    )


class TheNote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="yvsai-clash-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def note(self, peer, mine, repo=True):
        if repo:
            git = Path(self.tmp) / ".git"
            git.mkdir(exist_ok=True)
            (git / "HEAD").write_text("ref: refs/heads/fix-proxy\n")
        return roster.collision_note(peer, mine, self.tmp)

    def test_it_names_the_peer_and_the_offer(self):
        n = self.note(_row("bravo-vega", 100.0), _row("alpha-polaris", 200.0))
        self.assertIn('kind="collision"', n)
        self.assertIn("bravo-vega", n)
        self.assertIn("worktree", n)
        self.assertIn("peer_message", n)

    def test_a_repo_names_its_branch(self):
        n = self.note(_row("bravo-vega", 100.0), _row("alpha-polaris", 200.0))
        self.assertIn("fix-proxy", n)

    def test_no_repo_asks_for_a_split_of_files_instead(self):
        n = self.note(
            _row("bravo-vega", 100.0), _row("alpha-polaris", 200.0), repo=False
        )
        self.assertNotIn("worktree", n)
        self.assertIn("who touches", n)

    def test_the_later_started_session_proposes(self):
        later = self.note(
            _row("bravo-vega", 100.0), _row("alpha-polaris", 200.0)
        )
        self.assertIn("you started later", later.lower())
        self.assertIn("propose", later.lower())

    def test_the_earlier_one_answers(self):
        earlier = self.note(
            _row("bravo-vega", 200.0), _row("alpha-polaris", 100.0)
        )
        self.assertIn("bravo-vega started later", earlier.lower())
        self.assertNotIn("you started later", earlier.lower())

    def test_it_never_acts(self):
        n = self.note(_row("bravo-vega", 100.0), _row("alpha-polaris", 200.0))
        self.assertIn("nothing here is done for you", n.lower())

    def test_the_peers_goal_is_quoted_and_escaped(self):
        n = self.note(
            _row("bravo-vega", 100.0, goal="fix [red] theme"),
            _row("alpha-polaris", 200.0),
        )
        self.assertIn("theme", n)
        # The block's own rule: another model's text enters something
        # that reads markup, so the bracket is escaped.
        self.assertIn("\\[red]", n)
        self.assertNotIn(" [red]", n)


class _InAHome(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-clash-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.a = str(home / "projA")
        os.makedirs(self.a)
        self.addCleanup(roster.resign)

    def session(self):
        from yvsai.core.session import Session

        s = Session.__new__(Session)
        s._collision_told = set()
        s._is_child = False
        return s


class WhoIsTold(_InAHome):
    def test_a_peer_terminal_is_announced_once(self):
        from yvsai.core.session import Session

        me = roster.register(cwd=self.a, uuid="u-me")
        peer = roster.claim(
            self.a, uuid="u-peer", pid=os.getpid() + 1, name="bravo-vega"
        )
        s = self.session()
        rows = [me, peer]
        first = Session._peer_collision(s, rows, me.name, self.a)
        self.assertIn("bravo-vega", first)
        self.assertEqual(Session._peer_collision(s, rows, me.name, self.a), "")

    def test_my_own_agents_are_not_peers(self):
        from yvsai.core.session import Session

        me = roster.register(cwd=self.a, uuid="u-me")
        child = _row("code-sweep", time.time(), kind="agent", parent=me.name)
        s = self.session()
        self.assertEqual(
            Session._peer_collision(s, [me, child], me.name, self.a), ""
        )

    def test_a_peers_agent_is_not_named_its_terminal_is(self):
        from yvsai.core.session import Session

        me = roster.register(cwd=self.a, uuid="u-me")
        peer = _row("bravo-vega", 100.0)
        child = _row("sweep", 101.0, kind="agent", parent="bravo-vega")
        s = self.session()
        n = Session._peer_collision(s, [me, peer, child], me.name, self.a)
        self.assertIn("bravo-vega", n)
        self.assertNotIn("sweep", n)

    def test_a_child_is_told_nothing(self):
        from yvsai.core.session import Session

        me = roster.register(cwd=self.a, uuid="u-me")
        peer = _row("bravo-vega", 100.0)
        s = self.session()
        s._is_child = True
        self.assertEqual(
            Session._peer_collision(s, [me, peer], me.name, self.a), ""
        )

    def test_alone_is_quiet(self):
        from yvsai.core.session import Session

        me = roster.register(cwd=self.a, uuid="u-me")
        s = self.session()
        self.assertEqual(Session._peer_collision(s, [me], me.name, self.a), "")


if __name__ == "__main__":
    unittest.main()
