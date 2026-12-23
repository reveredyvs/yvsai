"""What was actually proved, recorded where a policy can ask about it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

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
        importlib.reload(paths)
        prev_sid = os.environ.get("YVSAI_SESSION")
        os.environ["YVSAI_SESSION"] = "test-session"
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_SESSION", prev_sid)
                if prev_sid
                else os.environ.pop("YVSAI_SESSION", None)
            )
        )
        from yvsai.store import verification

        importlib.reload(verification)
        self.v = verification


class ItRecordsWhatRan(_Home):
    def test_a_command_and_its_exit_code_come_back(self):
        self.v.record("make test", 0, at=100.0)
        runs = self.v.runs_since(0.0)
        self.assertEqual(len(runs), 1)
        self.assertEqual(
            (runs[0].command, runs[0].exit_code), ("make test", 0)
        )

    def test_only_what_ran_after_the_moment_asked_about(self):
        self.v.record("make test", 0, at=100.0)
        self.v.record("make lint", 0, at=300.0)
        self.assertEqual(
            [r.command for r in self.v.runs_since(200.0)], ["make lint"]
        )

    def test_it_survives_a_restart(self):
        """A goal set before lunch is settled by a check run after it, and the
        process in between may have been restarted."""
        import importlib

        self.v.record("make test", 0, at=100.0)
        importlib.reload(self.v)
        self.assertEqual(len(self.v.runs_since(0.0)), 1)

    def test_the_ledger_is_bounded(self):
        """An unbounded record of every command in a long session is the
        transcript bug one file over."""
        for i in range(self.v.KEEP + 50):
            self.v.record(f"cmd {i}", 0, at=float(i))
        self.assertLessEqual(len(self.v.runs_since(0.0)), self.v.KEEP)


class WithNoSessionAtAll(_Home):
    """`!cmd` at a fresh prompt runs before the session row exists."""

    def setUp(self):
        super().setUp()
        os.environ.pop("YVSAI_SESSION", None)

    def test_recording_is_a_no_op_rather_than_a_crash(self):
        self.v.record("make test", 0, at=100.0)  # must not raise
        self.assertEqual(self.v.runs_since(0.0), [])

    def test_and_nothing_counts_as_proved(self):
        self.assertIsNone(self.v.proven_pass("make test"))


class WhetherANamedCheckWasActuallyRun(_Home):
    def proved(self, named, since=0.0):
        return self.v.proven_pass(named, since) is not None

    def test_the_exact_command_counts(self):
        self.v.record("make test", 0, at=100.0)
        self.assertTrue(self.proved("make test"))

    def test_and_so_does_it_inside_a_real_invocation(self):
        """Nobody types the bare command."""
        self.v.record("cd /repo && make test 2>&1", 0, at=100.0)
        self.assertTrue(self.proved("make test"))

    def test_a_check_that_failed_does_not_count(self):
        self.v.record("make test", 1, at=100.0)
        self.assertFalse(self.proved("make test"))

    def test_a_check_run_before_the_goal_does_not_count(self):
        """Yesterday's green says nothing about today's edit."""
        self.v.record("make test", 0, at=100.0)
        self.assertFalse(self.proved("make test", since=200.0))

    def test_a_sentence_mentioning_it_does_not_count(self):
        """The words are inside one quoted token there, not beside each other
        as arguments."""
        self.v.record('echo "remember to make test later"', 0, at=100.0)
        self.assertFalse(self.proved("make test"))

    def test_a_different_command_does_not_count(self):
        self.v.record("make lint", 0, at=100.0)
        self.assertFalse(self.proved("make test"))

    def test_each_named_command_is_its_own_check(self):
        """Each `run:` line is asked on its own now, and the goal gate asks all
        of them (`core/goalcheck.py`)."""
        self.assertEqual(
            self.v.command_checks("run: make test\nrun: pytest -q"),
            ["make test", "pytest -q"],
        )

    def test_nothing_named_proves_nothing(self):
        """An empty check is not a passed one."""
        self.assertIsNone(self.v.proven_pass(""))
        self.assertEqual(self.v.real_steps(""), [])


class AProseCheckIsNeverAMechanicalGate(_Home):
    """A `checks` field written as a sentence names no command."""

    def commands(self, named):
        return self.v.command_checks(named)

    def test_a_capitalised_sentence_is_prose(self):
        self.assertEqual(self.commands("Read back goal and todo"), [])

    def test_a_description_of_manual_work_is_prose(self):
        self.assertEqual(
            self.commands("Manual verification of each tool's output"), []
        )

    def test_a_long_bare_phrase_with_no_arguments_is_prose(self):
        self.assertEqual(
            self.commands("transcripts of each PoC attempt and service probe"),
            [],
        )

    def test_command_checks_drops_prose_and_keeps_commands(self):
        got = self.v.command_checks(
            "Run the whole suite, make test, then eyeball the rendered UI"
        )
        self.assertEqual(got, ["make test"])

    def test_a_multi_stage_command_of_bare_subcommands_is_runnable(self):
        """`npm run check; npm run build` is a command line, not prose, even
        though every token is a bare word."""
        self.assertEqual(
            self.v.command_checks("npm run check; npm run build; npm run dev"),
            ["npm run check", "npm run build", "npm run dev"],
        )

    def test_a_real_command_beside_prose_is_still_gated(self):
        """One runnable check among prose is a check that must have run."""
        checks = "Set up the environment, pytest -q, then confirm the output"
        self.assertEqual(self.commands(checks), ["pytest -q"])
        self.assertIsNone(self.v.proven_pass("pytest -q"))
        self.v.record("pytest -q", 0, at=100.0)
        self.assertIsNotNone(self.v.proven_pass("pytest -q"))


class ANearMissCommandIsNotTheCommand(_Home):
    """The model runs the named command with an argument inserted."""

    def proved(self, named, since=0.0):
        return self.v.proven_pass(named, since) is not None

    def test_an_inserted_path_argument_is_a_different_run(self):
        self.v.record(".venv/bin/python -m pytest tests/ -q", 0, at=100.0)
        self.assertFalse(self.proved(".venv/bin/python -m pytest -q"))
        self.assertTrue(self.proved("python -m pytest tests/ -q"))

    def test_a_bare_word_in_the_gap_is_a_different_command(self):
        self.v.record("git commit status", 0, at=100.0)
        self.assertFalse(self.proved("git status"))

    def test_a_different_subcommand_never_matches(self):
        self.v.record("make lint", 0, at=100.0)
        self.assertFalse(self.proved("make test"))


class TheShellPathRecordsIntoIt(_Home):
    """A ledger nobody writes to answers every question with "no"."""

    def bash(self, command):
        from yvsai.tools import builtin, permissions

        # The gate refuses with no interactive session to ask, which is
        # correct and is not what this test is about.
        was = permissions.approvals.session_yolo
        permissions.approvals.session_yolo = True
        self.addCleanup(setattr, permissions.approvals, "session_yolo", was)
        builtin.Command().run(command=command, timeout=10)

    def test_a_command_that_passed_is_recorded_as_passing(self):
        self.bash("true")
        runs = self.v.runs_since(0.0)
        self.assertEqual(
            [(r.command, r.exit_code) for r in runs], [("true", 0)]
        )

    def test_it_records_when_the_command_started(self):
        self.bash("sleep 0.3")
        run = self.v.runs_since(0.0)[0]
        self.assertGreaterEqual(run.started, 0.0)
        self.assertGreater(run.at - run.started, 0.25)

    def test_and_one_that_failed_keeps_its_code(self):
        self.bash("false")
        self.assertEqual(self.v.runs_since(0.0)[0].exit_code, 1)

    def test_which_is_what_makes_a_named_check_answerable(self):
        """The whole point, end to end: name a check, run it, and the question
        `proven_pass()` asks is now a fact rather than a claim."""
        self.assertIsNone(self.v.proven_pass("ls -d /"))
        self.bash("ls -d /")
        self.assertIsNotNone(self.v.proven_pass("ls -d /"))


if __name__ == "__main__":
    unittest.main()
