from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.core import world


class _Tree(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-worldh-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-world-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "src").mkdir()
        self.write("src/a.py", "one")
        self.write("src/b.py", "two")

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def touch(self, rel, text):
        """Write with a stamp that is definitely different."""
        p = self.write(rel, text)
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return p


class HowLongItWas(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(world.humanize(45), "45s")

    def test_minutes(self):
        self.assertEqual(world.humanize(14 * 60), "14m")

    def test_hours_carry_their_minutes(self):
        self.assertEqual(world.humanize(3 * 3600 + 20 * 60), "3h 20m")

    def test_a_round_hour_says_so_plainly(self):
        self.assertEqual(world.humanize(7200), "2h")


class TheScan(_Tree):
    def test_it_sees_the_files(self):
        snap = world.snapshot(self.root)
        self.assertIn("src/a.py", snap)
        self.assertIn("src/b.py", snap)

    def test_it_skips_the_directories_nobody_means(self):
        for d in (".git", ".venv", "node_modules", "__pycache__"):
            self.write(f"{d}/junk", "x")
        snap = world.snapshot(self.root)
        self.assertNotIn("node_modules/junk", snap)
        self.assertNotIn(".git/junk", snap)
        self.assertNotIn("__pycache__/junk", snap)

    def test_a_tree_past_the_cap_is_no_snapshot_at_all(self):
        """A notice naming three files out of a subtree it happened to reach
        implies the rest did not move."""
        for i in range(12):
            self.write(f"many/f{i}", "x")
        self.assertIsNone(world.snapshot(self.root, cap=5))


class ItLivesOnDiskAndTidiesUp(_Tree):
    def test_a_snapshot_round_trips(self):
        snap = world.snapshot(self.root)
        world.save(self.root, "sess-1", snap)
        self.assertEqual(world.load(self.root, "sess-1"), snap)

    def test_it_is_stored_compressed(self):
        """The point is that nothing is held between wakes, and the file it is
        held in should not be the bigger number either."""
        snap = world.snapshot(self.root)
        world.save(self.root, "sess-1", snap)
        raw = world._file(self.root, "sess-1").read_bytes()
        self.assertNotIn(b"src/a.py", raw)

    def test_no_snapshot_yet_loads_as_nothing(self):
        self.assertIsNone(world.load(self.root, "never-saved"))

    def test_a_corrupt_file_loads_as_nothing(self):
        """A baseline that cannot be read means no comparison this wake, not a
        broken turn."""
        p = world._file(self.root, "sess-1")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"not zlib at all")
        self.assertIsNone(world.load(self.root, "sess-1"))

    def test_forgetting_removes_it(self):
        world.save(self.root, "sess-1", world.snapshot(self.root))
        world.forget(self.root, "sess-1")
        self.assertIsNone(world.load(self.root, "sess-1"))

    def test_two_sessions_do_not_share_a_baseline(self):
        world.save(self.root, "sess-1", {"src/a.py": 1})
        world.save(self.root, "sess-2", {"src/a.py": 2})
        self.assertEqual(world.load(self.root, "sess-1"), {"src/a.py": 1})

    def test_a_stale_file_from_a_crash_is_pruned(self):
        old = world._file(self.root, "dead-session")
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"x")
        long_ago = old.stat().st_mtime - world.PRUNE_AFTER - 60
        os.utime(old, (long_ago, long_ago))
        world.save(self.root, "sess-1", world.snapshot(self.root))
        self.assertFalse(old.exists())

    def test_a_live_one_is_not_pruned(self):
        other = world._file(self.root, "sess-2")
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b"x")
        world.save(self.root, "sess-1", world.snapshot(self.root))
        self.assertTrue(other.exists())


class WhatMoved(_Tree):
    def test_a_modified_file(self):
        before = world.snapshot(self.root)
        self.touch("src/a.py", "one changed")
        got = world.changed(before, world.snapshot(self.root))
        self.assertEqual(got.modified, ["src/a.py"])

    def test_a_new_file(self):
        before = world.snapshot(self.root)
        self.write("src/c.py", "three")
        got = world.changed(before, world.snapshot(self.root))
        self.assertEqual(got.added, ["src/c.py"])

    def test_a_deleted_file(self):
        before = world.snapshot(self.root)
        (self.root / "src/b.py").unlink()
        got = world.changed(before, world.snapshot(self.root))
        self.assertEqual(got.removed, ["src/b.py"])

    def test_nothing_moving_is_nothing(self):
        before = world.snapshot(self.root)
        self.assertFalse(world.changed(before, world.snapshot(self.root)))

    def test_a_missing_baseline_is_not_a_change(self):
        """No baseline means this is the first look, not that the world
        arrived."""
        self.assertFalse(world.changed(None, world.snapshot(self.root)))


class TheBranch(_Tree):
    def test_a_checked_out_branch(self):
        self.write(".git/HEAD", "ref: refs/heads/fix-proxy\n")
        self.assertEqual(world.head(self.root), "fix-proxy")

    def test_a_detached_head_is_the_short_sha(self):
        self.write(".git/HEAD", "9f2c1a04deadbeefcafe1234567890abcdef0123\n")
        self.assertEqual(world.head(self.root), "9f2c1a04")

    def test_no_repo_is_no_branch(self):
        self.assertEqual(world.head(self.root), "")

    def test_a_worktree_points_at_a_file_not_a_directory(self):
        """`.git` is a FILE in a linked worktree, so reading `.git/HEAD`
        raises."""
        (self.root / ".git").write_text("gitdir: /elsewhere/.git/wt/x")
        self.assertEqual(world.head(self.root), "")


class TheNote(_Tree):
    def _note(self, **kw):
        before = world.snapshot(self.root)
        self.touch("src/a.py", "changed")
        after = world.snapshot(self.root)
        return world.note(world.changed(before, after), **kw)

    def test_it_says_the_world_moved_and_for_how_long(self):
        got = self._note(idle=14 * 60, branch="", was="")
        self.assertIn("the world moved", got.lower())
        self.assertIn("14m", got)

    def test_it_names_the_files(self):
        self.assertIn("src/a.py", self._note(idle=60, branch="", was=""))

    def test_it_says_they_are_not_yours(self):
        """The point of the gap."""
        got = self._note(idle=60, branch="", was="").lower()
        self.assertIn("not you", got)

    def test_a_branch_that_moved_is_named_at_both_ends(self):
        got = self._note(idle=60, branch="fix-proxy", was="main")
        self.assertIn("main", got)
        self.assertIn("fix-proxy", got)

    def test_a_branch_that_did_not_move_is_not_mentioned(self):
        got = self._note(idle=60, branch="main", was="main")
        self.assertNotIn("main", got)

    def test_nothing_moved_says_nothing(self):
        snap = world.snapshot(self.root)
        self.assertEqual(
            world.note(world.changed(snap, snap), idle=60, branch="", was=""),
            "",
        )

    def test_it_is_harness_marked(self):
        got = self._note(idle=60, branch="", was="")
        self.assertTrue(got.startswith("<system_note_"))

    def test_every_path_is_named(self):
        """No 'and 14 more'."""
        before = world.snapshot(self.root)
        for i in range(20):
            self.write(f"src/n{i}.py", "x")
        got = world.note(
            world.changed(before, world.snapshot(self.root)),
            idle=60,
            branch="",
            was="",
        )
        for i in range(20):
            self.assertIn(f"src/n{i}.py", got)
        self.assertNotIn("more", got)

    def test_each_line_says_what_happened_to_that_file(self):
        """An edit, a new file and a deletion are three decisions and one
        shared word for all three makes the model treat them the same way."""
        before = world.snapshot(self.root)
        self.touch("src/a.py", "changed")
        self.write("src/c.py", "new")
        (self.root / "src/b.py").unlink()
        got = world.note(
            world.changed(before, world.snapshot(self.root)),
            idle=60,
            branch="",
            was="",
        )
        self.assertIn("- edited: src/a.py", got)
        self.assertIn("- added: src/c.py", got)
        self.assertIn("- deleted: src/b.py", got)

    def test_a_pull_touching_thousands_says_the_number_instead(self):
        """The ceiling is not a cap on useful output."""
        before = world.snapshot(self.root)
        for i in range(world.LIST_CEILING + 5):
            self.write(f"src/m{i}.py", "x")
        got = world.note(
            world.changed(before, world.snapshot(self.root)),
            idle=60,
            branch="",
            was="",
        )
        self.assertIn("too many to list", got)
        self.assertIn("git status", got)
        self.assertLessEqual(len(got.splitlines()), 4)

    def test_a_path_with_markup_in_it_is_escaped(self):
        before = world.snapshot(self.root)
        self.write("src/we[i]rd.py", "x")
        got = world.note(
            world.changed(before, world.snapshot(self.root)),
            idle=60,
            branch="",
            was="",
        )
        self.assertIn("\\[i]", got)


if __name__ == "__main__":
    unittest.main()
