"""Bash, when the command outlives the turn."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class BashCase(unittest.TestCase):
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

        from yvsai.tools import jobs as jobs_mod

        importlib.reload(jobs_mod)
        self.jobs = jobs_mod
        self.addCleanup(jobs_mod.kill_all)

        from yvsai.tools.builtin import Command
        from yvsai.tools.permissions import approvals

        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)
        self.tool = Command()


class AskingForBackground(BashCase):
    def test_it_returns_at_once(self):
        t0 = time.time()
        out = self.tool.run(command="sleep 20", background=True)
        self.assertLess(time.time() - t0, 3, "background call blocked")
        self.assertIn("job", out.lower())

    def test_the_result_names_the_job_and_the_log(self):
        out = self.tool.run(command="sleep 20", background=True)
        self.assertRegex(out, r"job \d+")
        self.assertIn("job-", out)

    def test_the_job_is_registered(self):
        self.tool.run(command="sleep 20", background=True)
        self.assertEqual(len(self.jobs.running()), 1)


class TheTimeoutIsCapped(BashCase):
    def test_a_sensible_timeout_is_honoured(self):
        from yvsai.tools.builtin import clamp_timeout

        self.assertEqual(clamp_timeout(30), 30)

    def test_the_default_is_a_minute(self):
        from yvsai.tools.builtin import DEFAULT_TIMEOUT

        self.assertEqual(DEFAULT_TIMEOUT, 60)

    def test_nothing_may_block_the_turn_for_more_than_two_minutes(self):
        from yvsai.tools.builtin import MAX_TIMEOUT, clamp_timeout

        self.assertEqual(MAX_TIMEOUT, 120)
        self.assertEqual(clamp_timeout(3600), 120)

    def test_a_nonsense_timeout_falls_back_to_the_default(self):
        from yvsai.tools.builtin import DEFAULT_TIMEOUT, clamp_timeout

        for bad in (0, -5, None, "soon"):
            with self.subTest(value=bad):
                self.assertEqual(clamp_timeout(bad), DEFAULT_TIMEOUT)


class OutlivingTheTimeout(BashCase):
    def test_it_is_detached_rather_than_killed(self):
        out = self.tool.run(command="sleep 8; echo done", timeout=1)
        self.assertIn("job", out.lower())
        self.assertEqual(len(self.jobs.running()), 1)

    def test_the_output_so_far_is_kept(self):
        out = self.tool.run(command="echo early; sleep 8", timeout=1)
        self.assertIn("early", out)

    def test_and_it_really_does_carry_on(self):
        # Three seconds against a one-second timeout, not one against
        # one.
        self.tool.run(command="sleep 3; echo finished-later", timeout=1)
        j = (
            self.jobs.running()[0]
            if self.jobs.running()
            else self.jobs.all_jobs()[0]
        )
        for _ in range(60):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.1)
        self.assertIn("finished-later", j.log.read_text())

    def test_a_quick_command_is_unaffected(self):
        out = self.tool.run(command="echo hello", timeout=30)
        self.assertIn("hello", out)
        self.assertEqual(self.jobs.all_jobs(), [])


if __name__ == "__main__":
    unittest.main()


class TheModelIsToldHowToUseIt(BashCase):
    """A capability nothing mentions is one that gets worked around."""

    def _desc(self):
        return self.tool.schema()["function"]["description"]

    def test_the_description_offers_background(self):
        self.assertIn("background=true", self._desc())

    def test_it_says_what_for(self):
        low = self._desc().lower()
        self.assertTrue("build" in low or "test suite" in low)

    def test_it_says_a_slow_command_is_not_killed(self):
        self.assertIn("not killed", self._desc())

    def test_background_is_a_parameter(self):
        props = self.tool.schema()["function"]["parameters"]["properties"]
        self.assertIn("background", props)

    def test_the_timeout_parameter_states_its_ceiling(self):
        props = self.tool.schema()["function"]["parameters"]["properties"]
        self.assertIn("120", props["timeout"]["description"])
