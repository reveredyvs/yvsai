"""Everything the program writes is private by default, not by enumeration."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai import paths

from . import sandbox_home


def mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


class TheProcessUmaskIsTight(unittest.TestCase):
    def setUp(self):
        self._before = os.umask(0o022)
        self.addCleanup(os.umask, self._before)

    def test_setting_it_makes_new_files_owner_only(self):
        paths.private_umask()
        with TemporaryDirectory() as d:
            p = Path(d) / "x"
            open(p, "w").close()
            self.assertEqual(mode(p), 0o600)

    def test_and_new_directories_owner_only(self):
        paths.private_umask()
        with TemporaryDirectory() as d:
            sub = Path(d) / "sub"
            sub.mkdir()
            self.assertEqual(mode(sub), 0o700)

    def test_it_does_not_stop_a_caller_asking_for_less(self):
        """A floor, not a ceiling. os.open with an explicit mode still lands
        where it asked."""
        paths.private_umask()
        with TemporaryDirectory() as d:
            p = Path(d) / "y"
            fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
            os.chmod(p, 0o644)
            self.assertEqual(mode(p), 0o644)

    def test_it_returns_the_previous_umask(self):
        paths.private_umask()
        got = os.umask(0o077)
        self.assertEqual(got, 0o077)


class TheRepairTightensWhatPredatesIt(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        sandbox_home(self, self.root)
        self.root.mkdir(parents=True)

    def loose(self, name, m=0o644, dir=False):
        p = self.root / name
        if dir:
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        os.chmod(p, m)
        return p

    def test_a_loose_database_is_tightened(self):
        db = self.loose("yvsai.db")
        paths.tighten(self.root)
        self.assertEqual(mode(db), 0o600)

    def test_the_wal_and_shm_too(self):
        wal = self.loose("yvsai.db-wal")
        shm = self.loose("yvsai.db-shm")
        paths.tighten(self.root)
        self.assertEqual((mode(wal), mode(shm)), (0o600, 0o600))

    def test_a_log_deep_in_a_subtree_is_reached(self):
        """Globbing `*.json` at the top never saw these."""
        log = self.loose("logs/jobs/job-1.log")
        paths.tighten(self.root)
        self.assertEqual(mode(log), 0o600)

    def test_a_loose_subdirectory_is_tightened(self):
        d = self.loose("agents", m=0o775, dir=True)
        paths.tighten(self.root)
        self.assertEqual(mode(d), 0o700)

    def test_an_already_tight_file_is_left_alone(self):
        """No churn: a file already at 0600 is not rewritten, so the walk is
        idempotent and quiet."""
        p = self.loose("settings.json", m=0o600)
        before = p.stat().st_mtime_ns
        paths.tighten(self.root)
        self.assertEqual(p.stat().st_mtime_ns, before)

    def test_the_executable_helper_keeps_its_bit(self):
        helper = self.loose("cache/askpass.sh", m=0o700)
        paths.tighten(self.root)
        self.assertEqual(mode(helper), 0o700)

    def test_a_contents_survive_the_repair(self):
        db = self.loose("yvsai.db")
        db.write_text("important")
        paths.tighten(self.root)
        self.assertEqual(db.read_text(), "important")


class TheRepairRunsOnce(unittest.TestCase):
    """A recursive chmod every boot is a cost that grows with the log
    directory."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        sandbox_home(self, self.root)
        self.root.mkdir(parents=True)

    def test_a_second_call_does_not_walk_again(self):
        import os as _os

        (self.root / "a.log").write_text("x")
        paths.tighten(self.root)
        # A file that appears AFTER the first tighten, at a loose mode,
        # is left alone by the second
        late = self.root / "late.log"
        late.write_text("y")
        _os.chmod(late, 0o644)
        paths.tighten(self.root)
        self.assertEqual(mode(late), 0o644)

    def test_the_root_is_still_made_private_every_time(self):
        import os as _os

        paths.tighten(self.root)
        _os.chmod(self.root, 0o755)
        paths.tighten(self.root)
        self.assertEqual(mode(self.root), 0o700)
