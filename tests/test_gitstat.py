"""The side column's Git row: uncommitted files and ahead/behind."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import gitstat  # noqa: E402


class TheParse(unittest.TestCase):
    def test_dirty_ahead_behind(self):
        out = "## main...origin/main [ahead 2, behind 1]\n M a.py\n?? b.py\n"
        self.assertEqual(gitstat.parse(out), (2, 2, 1))

    def test_clean_no_upstream(self):
        self.assertEqual(gitstat.parse("## main\n"), (0, 0, 0))


class TheRun(unittest.TestCase):
    def test_outside_a_repository_is_none(self):
        d = tempfile.mkdtemp()
        self.assertIsNone(gitstat.status(d))

    def test_a_real_repository(self):
        d = tempfile.mkdtemp()
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=d)
        subprocess.run(["git", "init", "-q", d], check=True, env=env)
        Path(d, "x").write_text("1")
        self.assertEqual(gitstat.status(d), (1, 0, 0))

    def test_a_hung_git_is_given_up(self):
        d = tempfile.mkdtemp()
        fake = Path(d, "git")
        fake.write_text("#!/bin/sh\nsleep 5\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        with mock.patch.object(gitstat, "GIT", str(fake)):
            t = time.monotonic()
            self.assertIsNone(gitstat.status(d, timeout=0.3))
            self.assertLess(time.monotonic() - t, 2.0)


if __name__ == "__main__":
    unittest.main()
