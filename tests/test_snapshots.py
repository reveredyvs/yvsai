"""Putting the files back, not just the conversation."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai.core import snapshots

from . import sandbox_home


class _Store(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        sandbox_home(self, root / "state")
        self.work = root / "work"
        self.work.mkdir()
        snapshots.at(1, 1)
        self.addCleanup(snapshots.at, None, 0)

    def file(self, name="a.txt", body="original\n"):
        p = self.work / name
        p.write_text(body)
        return p


class RecordingBeforeAWrite(_Store):
    def test_the_contents_are_kept(self):
        p = self.file()
        snapshots.before_write(p)
        p.write_text("changed\n")
        snapshots.restore(1, 1)
        self.assertEqual(p.read_text(), "original\n")

    def test_a_file_that_did_not_exist_is_deleted_on_restore(self):
        p = self.work / "new.txt"
        snapshots.before_write(p)
        p.write_text("brand new\n")
        snapshots.restore(1, 1)
        self.assertFalse(p.exists())

    def test_the_earliest_state_at_the_point_is_the_one_kept(self):
        """Eight edits between message 4 and message 9 are eight rows."""
        p = self.file(body="v1\n")
        for i in range(2, 6):
            snapshots.before_write(p)
            p.write_text(f"v{i}\n")
        snapshots.restore(1, 1)
        self.assertEqual(p.read_text(), "v1\n")

    def test_a_later_point_restores_the_later_state(self):
        p = self.file(body="v1\n")
        snapshots.before_write(p)
        p.write_text("v2\n")
        snapshots.at(1, 2)
        snapshots.before_write(p)
        p.write_text("v3\n")
        snapshots.restore(1, 2)
        self.assertEqual(p.read_text(), "v2\n")

    def test_points_before_the_rewind_are_left_alone(self):
        """Rewinding to message 2 must not undo what happened at message 1."""
        early = self.file("early.txt", "from message one\n")
        snapshots.before_write(early)
        early.write_text("edited at one\n")
        snapshots.at(1, 2)
        late = self.file("late.txt", "from message two\n")
        snapshots.before_write(late)
        late.write_text("edited at two\n")
        snapshots.restore(1, 2)
        self.assertEqual(early.read_text(), "edited at one\n")
        self.assertEqual(late.read_text(), "from message two\n")

    def test_recording_the_same_file_twice_at_one_point_is_cheap(self):
        p = self.file()
        for _ in range(20):
            snapshots.before_write(p)
            p.write_text("again\n")
        self.assertEqual(snapshots.blob_count(1), 1)

    def test_two_files_are_both_kept(self):
        a, b = self.file("a.txt", "A\n"), self.file("b.txt", "B\n")
        snapshots.before_write(a)
        snapshots.before_write(b)
        a.write_text("a2\n")
        b.write_text("b2\n")
        snapshots.restore(1, 1)
        self.assertEqual((a.read_text(), b.read_text()), ("A\n", "B\n"))

    def test_identical_contents_share_one_blob(self):
        """Content addressed, so a file reverted and re-edited does not cost
        twice."""
        a, b = self.file("a.txt", "same\n"), self.file("b.txt", "same\n")
        snapshots.before_write(a)
        snapshots.before_write(b)
        self.assertEqual(snapshots.blob_count(1), 1)


class WhatItRefusesToTouch(_Store):
    def test_a_file_too_large_is_not_stored(self):
        p = self.file(body="x" * (snapshots.MAX_BLOB + 1))
        snapshots.before_write(p)
        self.assertEqual(snapshots.blob_count(1), 0)

    def test_but_it_is_recorded_as_skipped_rather_than_forgotten(self):
        """Silently missing from a restore is worse than named as missing."""
        p = self.file(body="x" * (snapshots.MAX_BLOB + 1))
        snapshots.before_write(p)
        p.write_text("small now\n")
        r = snapshots.restore(1, 1)
        self.assertEqual(r.skipped, 1)
        self.assertEqual(p.read_text(), "small now\n")

    def test_a_symlink_is_skipped_on_restore(self):
        """Writing through one writes to its target, which may be outside
        anything you thought you were working on."""
        real = self.file("real.txt", "real\n")
        link = self.work / "link.txt"
        link.symlink_to(real)
        snapshots.before_write(link)
        link.write_text("through the link\n")
        r = snapshots.restore(1, 1)
        self.assertEqual(r.skipped, 1)
        self.assertEqual(real.read_text(), "through the link\n")

    def test_a_directory_is_not_a_file(self):
        snapshots.before_write(self.work)
        self.assertEqual(snapshots.blob_count(1), 0)

    def test_an_unreadable_path_does_not_raise(self):
        """This runs before every tool call."""
        snapshots.before_write(self.work / "no" / "such" / "place")
        self.assertEqual(snapshots.blob_count(1), 0)


class WhatTheRewindNeedsToKnow(_Store):
    def test_it_can_say_whether_a_point_has_anything_to_restore(self):
        """The menu offers "restore code" only when there is code to restore,
        so it has to be answerable without doing it."""
        self.assertFalse(snapshots.has_changes(1, 1))
        p = self.file()
        snapshots.before_write(p)
        self.assertTrue(snapshots.has_changes(1, 1))

    def test_a_later_point_with_nothing_after_it_has_nothing(self):
        p = self.file()
        snapshots.before_write(p)
        self.assertFalse(snapshots.has_changes(1, 5))

    def test_restore_reports_what_it_did(self):
        a = self.file("a.txt", "A\n")
        b = self.work / "made.txt"
        snapshots.before_write(a)
        snapshots.before_write(b)
        a.write_text("a2\n")
        b.write_text("new\n")
        r = snapshots.restore(1, 1)
        self.assertEqual((r.restored, r.deleted), (1, 1))

    def test_restoring_a_point_with_nothing_is_harmless(self):
        r = snapshots.restore(1, 9)
        self.assertEqual((r.restored, r.deleted, r.skipped), (0, 0, 0))


class SessionsDoNotBleed(_Store):
    def test_another_sessions_snapshots_are_not_restored(self):
        p = self.file()
        snapshots.before_write(p)
        p.write_text("changed\n")
        snapshots.restore(2, 1)
        self.assertEqual(p.read_text(), "changed\n")

    def test_forgetting_one_session_leaves_the_other(self):
        p = self.file()
        snapshots.before_write(p)
        snapshots.at(2, 1)
        q = self.file("b.txt", "B\n")
        snapshots.before_write(q)
        snapshots.forget(1)
        self.assertEqual(snapshots.blob_count(1), 0)
        self.assertEqual(snapshots.blob_count(2), 1)


class NothingIsWrittenWhereYouAreWorking(_Store):
    """Every path goes through paths.py, and a snapshot store in the working
    directory is exactly the per-session artefact that rule exists to forbid.
    """

    def test_the_store_is_under_the_state_directory(self):
        p = self.file()
        snapshots.before_write(p)
        from yvsai import paths

        self.assertTrue(
            str(snapshots.session_dir(1)).startswith(str(paths.home()))
        )

    def test_nothing_lands_beside_the_file_it_snapshotted(self):
        p = self.file()
        snapshots.before_write(p)
        self.assertEqual(
            sorted(x.name for x in self.work.iterdir()), ["a.txt"]
        )


class Pruning(_Store):
    def test_old_points_are_dropped(self):
        """A session-level undo, not version history."""
        for n in range(1, snapshots.KEEP_POINTS + 6):
            snapshots.at(1, n)
            p = self.file(f"f{n}.txt", f"body {n}\n")
            snapshots.before_write(p)
        snapshots.prune(1)
        self.assertLessEqual(snapshots.blob_count(1), snapshots.KEEP_POINTS)

    def test_the_recent_ones_still_restore(self):
        for n in range(1, snapshots.KEEP_POINTS + 6):
            snapshots.at(1, n)
            p = self.file(f"f{n}.txt", f"body {n}\n")
            snapshots.before_write(p)
            p.write_text("changed\n")
        snapshots.prune(1)
        last = snapshots.KEEP_POINTS + 5
        snapshots.restore(1, last)
        self.assertEqual(
            (self.work / f"f{last}.txt").read_text(), f"body {last}\n"
        )


class AfterARestoreTheDiscardedBranchIsGone(_Store):
    def test_the_rows_it_used_are_dropped(self):
        p = self.file(body="v1\n")
        snapshots.before_write(p)
        p.write_text("v2\n")
        snapshots.restore(1, 1)
        self.assertFalse(snapshots.has_changes(1, 1))

    def test_so_the_next_turn_at_that_point_records_afresh(self):
        p = self.file(body="v1\n")
        snapshots.before_write(p)
        p.write_text("v2\n")
        snapshots.restore(1, 1)  # back to v1, branch discarded
        p.write_text("a different direction\n")
        snapshots.before_write(p)  # must record, not skip
        p.write_text("v2 again\n")
        snapshots.restore(1, 1)
        self.assertEqual(p.read_text(), "a different direction\n")

    def test_earlier_points_survive_it(self):
        early = self.file("early.txt", "one\n")
        snapshots.before_write(early)
        snapshots.at(1, 2)
        late = self.file("late.txt", "two\n")
        snapshots.before_write(late)
        snapshots.restore(1, 2)
        self.assertTrue(snapshots.has_changes(1, 1))


class ThroughTheDispatchSeam(_Store):
    """The wiring, and the reason it is where it is."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import builtin
        from yvsai.tools.registry import registry

        self.registry = registry
        before = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(before))
        )
        for tl in builtin.BUILTIN_TOOLS:
            registry.add_tool(tl)
        builtin.state.seen.clear()
        self.addCleanup(builtin.state.seen.clear)

    def test_the_tools_are_actually_installed(self):
        """The control for this whole class."""
        self.assertIn("write_file", self.registry.tools)

    def test_a_write_through_the_registry_is_snapshotted(self):
        p = self.file(body="before\n")
        from yvsai.tools import builtin

        builtin.state.record(p)  # the read-before-write guard, satisfied
        self.registry.dispatch(
            "write_file", {"path": str(p), "content": "after\n"}
        )
        self.assertEqual(p.read_text(), "after\n")
        snapshots.restore(1, 1)
        self.assertEqual(p.read_text(), "before\n")

    def test_a_file_created_through_the_registry_is_removed(self):
        p = self.work / "made.txt"
        self.registry.dispatch(
            "write_file", {"path": str(p), "content": "new\n"}
        )
        self.assertTrue(p.exists())
        snapshots.restore(1, 1)
        self.assertFalse(p.exists())

    def test_an_edit_through_the_registry_is_snapshotted(self):
        p = self.file(body="alpha\nbeta\n")
        self.registry.dispatch(
            "edit_file",
            {"path": str(p), "old_string": "beta", "new_string": "BETA"},
        )
        snapshots.restore(1, 1)
        self.assertEqual(p.read_text(), "alpha\nbeta\n")

    def test_reading_a_file_snapshots_nothing(self):
        """Every read naming a path would fill the store with copies of files
        nothing is about to change."""
        p = self.file()
        self.registry.dispatch("read_file", {"path": str(p)})
        self.assertEqual(snapshots.blob_count(1), 0)

    def test_a_grep_snapshots_nothing(self):
        self.registry.dispatch(
            "grep", {"pattern": "x", "path": str(self.work)}
        )
        self.assertEqual(snapshots.blob_count(1), 0)

    def test_outside_a_session_nothing_is_recorded(self):
        """A child agent or a test has no session row, and a snapshot store
        keyed on None would collect everything under one heap."""
        snapshots.at(None, 0)
        p = self.file()
        self.registry.dispatch(
            "write_file", {"path": str(p), "content": "x\n"}
        )
        self.assertEqual(snapshots.blob_count(1), 0)
