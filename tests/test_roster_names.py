"""A roster name is used once per directory, and its star is random."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from yvsai.core import roster

DEAD = 999_000_001


class _Dir(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-names-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.cwd = str(home / "proj")
        os.makedirs(self.cwd)
        self.addCleanup(roster.resign)

    def _cycle(self, n):
        """N sessions, one after another: claim, then exit cleanly."""
        names = []
        for i in range(n):
            row = roster.claim(cwd=self.cwd, uuid=f"u{i}", pid=os.getpid())
            names.append(row.name)
            roster.release(row.name, cwd=self.cwd)
        return names


class ANameIsNeverHandedOutTwice(_Dir):
    def test_one_session_after_another_never_repeats(self):
        names = self._cycle(30)
        self.assertEqual(len(set(names)), 30, names)

    def test_the_letter_still_says_arrival_order(self):
        names = self._cycle(5)
        self.assertTrue(all(n.startswith("alpha-") for n in names), names)
        one = roster.claim(cwd=self.cwd, uuid="a", pid=os.getpid())
        two = roster.claim(cwd=self.cwd, uuid="b", pid=os.getpid())
        self.assertTrue(one.name.startswith("alpha-"), one.name)
        self.assertTrue(two.name.startswith("bravo-"), two.name)

    def test_each_star_is_a_curated_one(self):
        for n in self._cycle(10):
            self.assertIn(n.split("-")[1], roster.STARS)

    def test_the_log_is_not_a_row(self):
        self._cycle(3)
        row = roster.claim(cwd=self.cwd, uuid="x", pid=os.getpid())
        self.assertEqual([r.name for r in roster.live(self.cwd)], [row.name])


class PastTheStarsANumberGoesOn(_Dir):
    def test_a_letter_that_has_used_every_star_still_never_repeats(self):
        with mock.patch.object(roster, "STARS", ("vega", "rigel")):
            names = self._cycle(6)
        self.assertEqual(len(set(names)), 6, names)
        self.assertTrue(all(n.startswith("alpha-") for n in names), names)
        self.assertIn("alpha-vega-2", names)

    def test_a_full_directory_falls_back_without_repeating(self):
        with mock.patch.object(roster, "SLOTS", ("alpha",)):
            roster.claim(cwd=self.cwd, uuid="held", pid=os.getpid())
            names = self._cycle(3)
        self.assertEqual(names, ["session-1", "session-2", "session-3"])


class ADirectoryFromBeforeIsSeeded(_Dir):
    def test_a_name_in_the_edits_log_is_not_handed_out(self):
        rec = {
            "id": "e",
            "who": "alpha-polaris",
            "owner": "alpha-polaris",
            "path": os.path.join(self.cwd, "a.py"),
            "verb": "wrote",
            "at": 1.0,
        }
        with open(roster.edits_file(self.cwd), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
        with mock.patch.object(roster, "STARS", ("polaris", "vega")):
            row = roster.claim(cwd=self.cwd, uuid="u", pid=os.getpid())
        self.assertEqual(row.name, "alpha-vega")


class ADeadSessionsRowIsSwept(_Dir):
    """Names no longer come back, so nothing would ever take it over: the files
    would pile up, `live()` would read each one every turn, and a recycled pid
    would turn one into a phantom peer holding a letter."""

    def test_the_dead_name_is_not_reused_and_its_row_and_mail_go(self):
        dead = roster.claim(cwd=self.cwd, uuid="d", pid=DEAD)
        box = roster.inbox_file(dead.name, self.cwd)
        box.write_text(json.dumps({"from": "x", "text": "t"}) + "\n")
        row = roster.claim(cwd=self.cwd, uuid="n", pid=os.getpid())
        self.assertNotEqual(row.name, dead.name)
        self.assertTrue(row.name.startswith("alpha-"), row.name)
        self.assertFalse((box.parent.parent / f"{dead.name}.json").exists())
        self.assertFalse(box.exists())

    def test_a_live_peers_row_is_left_alone(self):
        peer = roster.claim(cwd=self.cwd, uuid="p", pid=os.getppid())
        roster.claim(cwd=self.cwd, uuid="n", pid=os.getpid())
        self.assertIn(peer.name, [r.name for r in roster.live(self.cwd)])

    def test_a_dead_agents_row_is_left_to_its_own_rule(self):
        """An agent arrives with a name its spawner chose and takes its own
        dead row over, as before; the sweep is for terminals."""
        roster.claim(
            cwd=self.cwd, uuid="a", pid=DEAD, name="code-sweep", kind="agent"
        )
        roster.claim(cwd=self.cwd, uuid="n", pid=os.getpid())
        self.assertTrue((roster._dir(self.cwd) / "code-sweep.json").exists())


if __name__ == "__main__":
    unittest.main()
