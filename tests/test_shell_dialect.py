"""The model's bash tool runs bash, and everything downstream assumes it."""

from __future__ import annotations

import unittest

from yvsai.tools.builtin import Command
from yvsai.tools.permissions import approvals


class ShellDialect(unittest.TestCase):
    def setUp(self):
        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)

    def test_brace_expansion_works(self):
        """A bash-ism through the real executor."""
        out = Command().run(command="echo {1..3}")
        self.assertIn("1 2 3", out)

    def test_double_bracket_test_works(self):
        """[[ is a bash keyword and the single most common thing a model writes
        that dash cannot parse."""
        out = Command().run(command="[[ -d / ]] && echo ok")
        self.assertIn("ok", out)
        self.assertNotIn("not found", out)

    def test_time_keyword_works(self):
        """The complaint that started this: `time` is a bash keyword, and under
        dash it resolves to /usr/bin/time, which needs a program."""
        out = Command().run(command="time sleep 0.01")
        self.assertIn("real", out)

    def test_typo_still_gets_its_remedy(self):
        """The silent casualty. enrich() reaches for shellkb, which keys on
        bash's wording, so a mistyped command lost its hint entirely."""
        out = Command().run(command="gti status")
        self.assertIn("command not found", out)
        # enrich() adds guidance beyond the bare error; without it this
        # is one line and the model is left guessing.
        self.assertGreater(len(out.strip().splitlines()), 1, out)

    def test_background_job_gets_the_same_shell(self):
        """A job is the same command with a longer life."""
        import time

        from yvsai.tools import jobs

        j = jobs.start("echo {1..3}")
        for _ in range(200):
            if jobs.status(j.id)["state"] == "finished":
                break
            time.sleep(0.01)
        self.addCleanup(jobs.kill, j.id)
        self.assertIn("1 2 3", jobs.output(j.id))


class ForegroundLogs(unittest.TestCase):
    """Every foreground command wrote a log file that nothing ever removed."""

    def setUp(self):
        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)

    def test_finished_command_leaves_no_log(self):
        from yvsai.tools import jobs

        before = set(jobs.logs_dir().glob("fg-*.log"))
        Command().run(command="echo hello")
        after = set(jobs.logs_dir().glob("fg-*.log"))
        self.assertEqual(after - before, set())


if __name__ == "__main__":
    unittest.main()
