"""What counts as proof that a named check passed."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_verification import _Home  # noqa: E402


class AnExitCodeProvesOnlyWhatItBelongsTo(_Home):
    """79% of the 492 test runs in the ledgers are piped, mostly into `tail`,
    and a pipeline's exit code is its last program's: a red suite under `| tail
    -1` was recorded as 0."""

    def proven(self, command, check):
        self.v.record(command, 0)
        return self.v.proven_pass(check) is not None

    def test_the_bare_command_proves_itself(self):
        self.assertTrue(self.proven("make test", "make test"))

    def test_after_and_and_it_is_proved(self):
        self.assertTrue(self.proven("cd /repo && make test", "make test"))

    def test_piped_into_tail_it_is_not(self):
        self.assertFalse(self.proven("make test 2>&1 | tail -5", "make test"))

    def test_followed_by_a_semicolon_it_is_not(self):
        self.assertFalse(self.proven("make test; echo done", "make test"))

    def test_or_true_proves_nothing(self):
        self.assertFalse(self.proven("make test || true", "make test"))

    def test_pipefail_makes_a_pipe_honest(self):
        self.assertTrue(
            self.proven("set -o pipefail; make test | tail -5", "make test")
        )

    def test_a_failed_run_proves_nothing(self):
        self.v.record("make test", 2)
        self.assertIsNone(self.v.proven_pass("make test"))


class OnlyWhatRanIsARun(_Home):
    def test_a_line_inside_a_heredoc_did_not_run(self):
        self.v.record("python3 - <<'EOF'\nmake test\nEOF", 0)
        self.assertIsNone(self.v.proven_pass("make test"))

    def test_even_where_set_e_would_have_proved_it(self):
        """The case only the heredoc rule decides: under `set -e` a `;` carries
        a failure through, so a body line read as a command would count as
        proved."""
        self.v.record("set -e\ncat > notes.txt <<'EOF'\nmake test\nEOF", 0)
        self.assertIsNone(self.v.proven_pass("make test"))

    def test_set_e_does_make_a_sequence_honest(self):
        self.v.record("set -e\nruff check .\nmake test", 0)
        self.assertIsNotNone(self.v.proven_pass("ruff check ."))

    def test_a_command_after_the_heredoc_did(self):
        self.v.record("cat <<EOF > x\nhello\nEOF\nmake test", 0)
        self.assertIsNotNone(self.v.proven_pass("make test"))

    def test_a_quoted_separator_is_not_a_separator(self):
        self.v.record('echo "make test; ok" && true', 0)
        self.assertIsNone(self.v.proven_pass("make test"))

    def test_a_sentence_mentioning_it_is_not_it(self):
        self.v.record('echo "remember to make test later"', 0)
        self.assertIsNone(self.v.proven_pass("make test"))

    def test_a_different_subcommand_is_not_it(self):
        self.v.record("git commit status", 0)
        self.assertIsNone(self.v.proven_pass("git status"))


class AWrapperDoesNotHideARun(_Home):
    """Refused in the real data for spelling, not for failing: a venv's own
    interpreter, `python3`, `timeout 300`, `PYTHONPATH=src`."""

    def cases(self):
        return [
            (
                ".venv/bin/python -m pytest tests/ -q",
                "python -m pytest tests/ -q",
            ),
            ("python3 -m pytest -q", "pytest -q"),
            (
                "PYTHONPATH=src python3 -m unittest tests.x",
                "python -m unittest tests.x",
            ),
            ("timeout 300 make test", "make test"),
            ("env CI=1 npm run test", "npm test"),
            ("uv run pytest", "pytest"),
            ("bash ./scripts/gate.sh", "./scripts/gate.sh"),
        ]

    def test_each_spelling_proves_the_named_check(self):
        for ran, named in self.cases():
            with self.subTest(ran=ran):
                self.v.record(ran, 0)
                self.assertIsNotNone(self.v.proven_pass(named))


class EveryStepOfANamedCheckCounts(_Home):
    """The gate read only the first stage of a named check, so `cd /repo &&
    pytest` was satisfied by any `cd /repo`."""

    def test_the_setup_step_alone_proves_nothing(self):
        self.v.record("cd /repo", 0)
        self.assertIsNone(self.v.proven_pass("cd /repo && pytest -q"))

    def test_the_real_step_does(self):
        self.v.record("cd /repo && source .venv/bin/activate && pytest -q", 0)
        self.assertIsNotNone(self.v.proven_pass("cd /repo && pytest -q"))

    def test_two_real_steps_both_have_to_have_passed(self):
        self.v.record("ruff check .", 0)
        self.assertIsNone(self.v.proven_pass("ruff check . && pytest"))
        self.v.record("pytest", 0)
        self.assertIsNotNone(self.v.proven_pass("ruff check . && pytest"))


class ANarrowedRunVouchesForNothingWider(_Home):
    """The harness can run the exact command, so the record vouches only for
    the exact command."""

    def test_a_narrower_run_does_not_prove_the_wider_check(self):
        self.v.record("make test T=tests.test_goal", 0)
        self.assertIsNone(self.v.proven_pass("make test"))

    def test_nor_does_one_with_a_path_added(self):
        self.v.record("pytest tests/test_one.py -q", 0)
        self.assertIsNone(self.v.proven_pass("pytest -q"))

    def test_a_redirect_changes_nothing(self):
        self.v.record("make test 2>&1 > /tmp/out.log", 0)
        self.assertIsNotNone(self.v.proven_pass("make test"))


class FreshMeansAfterTheLastChange(_Home):
    def test_a_pass_before_the_moment_asked_does_not_count(self):
        self.v.record("make test", 0, at=100.0)
        self.assertIsNone(self.v.proven_pass("make test", since=200.0))
        self.assertIsNotNone(self.v.proven_pass("make test", since=50.0))

    def test_a_run_started_before_the_change_is_not_fresh(self):
        self.v.record("make test", 0, at=300.0, started=100.0)
        self.assertIsNone(self.v.proven_pass("make test", since=200.0))


class TheChecklistKnowsItsCommands(_Home):
    def test_kinds_other_than_run_are_not_commands(self):
        checks = (
            "run: make test\nfile: AGENTS.md\nreview: reads well\n"
            "you: try /model 2"
        )
        self.assertEqual(self.v.command_checks(checks), ["make test"])

    def test_free_text_from_before_the_kinds_still_reads(self):
        self.assertEqual(
            self.v.command_checks("make test, Manual verification of it"),
            ["make test"],
        )


class ABackgroundJobIsRecordedWhenItFinishes(_Home):
    """builtin.py said a detached command is "recorded when it finishes, by
    jobs.py". jobs.py never did, so a suite past the 60 s timeout never
    counted."""

    def test_a_finished_job_lands_in_the_ledger(self):
        from yvsai.tools import jobs

        class P:
            def poll(self):
                return 0

        j = jobs.Job(
            id=999,
            command="make test",
            log=Path(self.tmp.name) / "l",
            started=0.0,
        )
        j.proc = P()
        jobs._reap(j)
        got = [(r.command, r.exit_code) for r in self.v.runs_since(0.0)]
        self.assertIn(("make test", 0), got)
        # Freshness is from when it STARTED.
        self.assertIsNone(self.v.proven_pass("make test", since=1.0))


if __name__ == "__main__":
    unittest.main()
