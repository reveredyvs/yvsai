"""What happens when a background job finishes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheNotice(unittest.TestCase):
    def _notice(self, **kw):
        from yvsai.core.harness import job_notice

        base = dict(
            job_id=2,
            command="make build",
            exit=0,
            elapsed=251.0,
            log="/tmp/job-2.log",
            output="ok\n",
        )
        base.update(kw)
        return job_notice(**base)

    def test_it_is_bracketed_like_every_other_program_aside(self):
        self.assertTrue(self._notice().startswith("<system_note_"))

    def test_it_names_the_job_and_the_command(self):
        n = self._notice()
        self.assertIn("job 2", n)
        self.assertIn("make build", n)

    def test_it_says_how_long_it_took(self):
        self.assertIn("4m11s", self._notice())

    def test_it_says_how_it_ended(self):
        self.assertIn("exit 0", self._notice())
        self.assertIn("exit 2", self._notice(exit=2))

    def test_the_output_comes_with_it(self):
        self.assertIn("ok", self._notice())

    def test_it_names_the_log_so_the_rest_is_reachable(self):
        self.assertIn("/tmp/job-2.log", self._notice())

    def test_provenance_is_explicit(self):
        n = self._notice().lower()
        self.assertIn("background", n)


class ItIsSaidOnce(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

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

        from yvsai.tools import jobs as mod

        importlib.reload(mod)
        self.jobs = mod
        self.addCleanup(mod.kill_all)

    def test_the_wake_source_hands_each_job_over_exactly_once(self):
        import time

        j = self.jobs.start("true")
        for _ in range(100):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.05)
        self.assertEqual(len(self.jobs.take_finished()), 1)
        for _ in range(5):
            self.assertEqual(self.jobs.take_finished(), [])

    def test_the_app_uses_that_source_rather_than_scanning(self):
        """Scanning for finished jobs is how the reminder loop starts."""
        import inspect

        from yvsai.core import background

        self.assertIn(
            "take_finished", inspect.getsource(background.check_jobs)
        )


if __name__ == "__main__":
    unittest.main()
