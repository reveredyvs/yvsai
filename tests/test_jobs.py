"""Commands that outlive the turn that started them."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class JobCase(unittest.TestCase):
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

        from yvsai.tools import jobs as mod

        importlib.reload(mod)
        self.jobs = mod
        self.addCleanup(mod.kill_all)

    def _wait(self, jid, secs=10):
        end = time.time() + secs
        while time.time() < end:
            if self.jobs.get(jid).finished is not None:
                return True
            time.sleep(0.05)
        return False


class StartingOne(JobCase):
    def test_it_returns_immediately_with_an_id(self):
        t0 = time.time()
        j = self.jobs.start("sleep 5")
        self.assertLess(time.time() - t0, 2, "start blocked")
        self.assertGreaterEqual(j.id, 1)

    def test_ids_count_up(self):
        a = self.jobs.start("true")
        b = self.jobs.start("true")
        self.assertEqual(b.id, a.id + 1)

    def test_output_goes_to_a_log_file_named_for_the_job(self):
        j = self.jobs.start("echo hello")
        self.assertTrue(self._wait(j.id))
        self.assertIn(f"job-{j.id}", j.log.name)
        self.assertIn("hello", j.log.read_text())

    def test_stderr_lands_in_the_same_log(self):
        j = self.jobs.start("ls /definitely-not-here")
        self.assertTrue(self._wait(j.id))
        self.assertTrue(j.log.read_text().strip())

    def test_the_exit_code_is_recorded(self):
        j = self.jobs.start("exit 3")
        self.assertTrue(self._wait(j.id))
        self.assertEqual(self.jobs.get(j.id).exit, 3)


class AnnouncingExactlyOnce(JobCase):
    def test_a_finished_job_is_announced(self):
        j = self.jobs.start("true")
        self.assertTrue(self._wait(j.id))
        self.assertEqual([x.id for x in self.jobs.take_finished()], [j.id])

    def test_and_never_again(self):
        j = self.jobs.start("true")
        self.assertTrue(self._wait(j.id))
        self.jobs.take_finished()
        self.assertEqual(self.jobs.take_finished(), [])
        self.assertEqual(self.jobs.take_finished(), [])

    def test_a_running_job_is_not_announced(self):
        self.jobs.start("sleep 5")
        self.assertEqual(self.jobs.take_finished(), [])

    def test_a_killed_job_is_not_announced_afterwards(self):
        j = self.jobs.start("sleep 30")
        time.sleep(0.4)
        self.jobs.kill(j.id)
        self.jobs.take_finished()
        self.assertEqual(self.jobs.take_finished(), [])

    def test_several_finishing_together_are_each_announced_once(self):
        ids = [self.jobs.start("true").id for _ in range(3)]
        for i in ids:
            self._wait(i)
        first = {x.id for x in self.jobs.take_finished()}
        self.assertEqual(first, set(ids))
        self.assertEqual(self.jobs.take_finished(), [])


class StatusIsRead(JobCase):
    def test_a_running_job_says_running(self):
        j = self.jobs.start("sleep 5")
        self.assertEqual(self.jobs.status(j.id)["state"], "running")

    def test_a_finished_job_says_finished(self):
        j = self.jobs.start("true")
        self.assertTrue(self._wait(j.id))
        self.assertEqual(self.jobs.status(j.id)["state"], "finished")

    def test_a_killed_job_says_killed(self):
        j = self.jobs.start("sleep 30")
        time.sleep(0.4)
        self.jobs.kill(j.id)
        self.assertEqual(self.jobs.status(j.id)["state"], "killed")

    def test_status_carries_the_elapsed_time(self):
        j = self.jobs.start("sleep 5")
        time.sleep(1.1)
        self.assertGreaterEqual(self.jobs.status(j.id)["elapsed"], 1)

    def test_an_unknown_id_is_an_error_not_a_guess(self):
        with self.assertRaises(KeyError):
            self.jobs.status(999)


class ReadingOutput(JobCase):
    def test_output_can_be_read_while_it_runs(self):
        j = self.jobs.start("echo one; sleep 5")
        time.sleep(0.6)
        self.assertIn("one", self.jobs.output(j.id))

    def test_only_new_output_comes_back_the_second_time(self):
        """Re-reading the whole log every check is how a long build fills the
        window on its own."""
        j = self.jobs.start("echo one; sleep 1; echo two")
        time.sleep(0.5)
        self.assertIn("one", self.jobs.output(j.id))
        self.assertTrue(self._wait(j.id))
        second = self.jobs.output(j.id)
        self.assertIn("two", second)
        self.assertNotIn("one", second)

    def test_output_is_bounded(self):
        j = self.jobs.start("for i in $(seq 1 20000); do echo line $i; done")
        self.assertTrue(self._wait(j.id))
        self.assertLess(len(self.jobs.output(j.id)), 60_000)


class Killing(JobCase):
    def test_it_stops_promptly(self):
        j = self.jobs.start("sleep 30")
        time.sleep(0.4)
        t0 = time.time()
        self.jobs.kill(j.id)
        self.assertLess(time.time() - t0, 5)
        self.assertIsNotNone(self.jobs.get(j.id).finished)

    def test_killing_a_finished_job_is_not_an_error(self):
        j = self.jobs.start("true")
        self.assertTrue(self._wait(j.id))
        self.jobs.kill(j.id)

    def test_the_whole_process_group_goes(self):
        """A shell pipeline is several processes; killing the first orphans the
        rest."""
        j = self.jobs.start("sleep 30 | cat")
        time.sleep(0.4)
        self.jobs.kill(j.id)
        self.assertEqual(self.jobs.status(j.id)["state"], "killed")


if __name__ == "__main__":
    unittest.main()


class TheListingIsThisConversation(JobCase):
    """/jobs opened on somebody else's work."""

    def _job(self, session):
        j = self.jobs.start("true")
        j.session = session
        return j

    def test_a_job_from_another_session_does_not_belong(self):
        self.jobs.set_session(7)
        self.addCleanup(self.jobs.set_session, None)
        mine, theirs = self._job(7), self._job(9)
        self.assertTrue(self.jobs.belongs_here(mine))
        self.assertFalse(self.jobs.belongs_here(theirs))

    def test_an_orphan_does_not_leak_to_an_unrelated_session(self):
        self.jobs.set_session(5)
        self.addCleanup(self.jobs.set_session, None)
        orphan = self._job(None)
        self.assertFalse(
            self.jobs.belongs_here(orphan),
            "a session-less job leaked into an unrelated conversation",
        )

    def test_a_pre_row_orphan_is_claimed_when_the_conversation_forms(self):
        self.jobs.set_session(None)
        self.addCleanup(self.jobs.set_session, None)
        orphan = self._job(None)
        self.assertIsNone(orphan.session)
        self.jobs.set_session(5)
        self.assertEqual(orphan.session, 5, "a pre-row orphan was not claimed")
        self.assertTrue(self.jobs.belongs_here(orphan))

    def test_all_jobs_still_returns_everything(self):
        # The control, and the reason /jobs all exists: filtering
        # belongs to the caller, not to the store, or the history is
        # unreachable.
        self.jobs.set_session(7)
        self.addCleanup(self.jobs.set_session, None)
        self._job(7), self._job(9)
        self.assertEqual(len(self.jobs.all_jobs()), 2)

    def test_the_command_filters_and_offers_the_history(self):
        import inspect

        from yvsai.commands import tools as T

        src = inspect.getsource(T.cmd_jobs)
        self.assertIn("belongs_here", src)
        self.assertIn('"all"', src)


class OpeningOneDoesNotConsumeItsOutput(JobCase):
    """The detail panel must not eat the model's cursor."""

    def _screen(self):
        import tempfile
        from pathlib import Path

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        sc.width = lambda: 88

        class App:
            screen = sc
            t = theme.get(theme.DEFAULT)

        return sc, App()

    def _finished_job(self):
        j = self.jobs.start("printf 'one\\ntwo\\n'")
        self.assertTrue(self._wait(j.id))
        return j

    def test_the_panel_shows_the_job(self):
        from yvsai.commands.tools import cmd_jobs

        sc, app = self._screen()
        j = self._finished_job()
        cmd_jobs(app, str(j.id))
        body = "\n".join(sc._aside["lines"])
        for want in ("status", "runtime", "command", "log", "output", "two"):
            self.assertIn(want, body, want)

    def test_it_leaves_the_cursor_alone(self):
        from yvsai.commands.tools import cmd_jobs

        sc, app = self._screen()
        j = self._finished_job()
        before = j.read_to
        cmd_jobs(app, str(j.id))
        self.assertEqual(j.read_to, before, "the panel consumed the output")

    def test_the_model_can_still_read_it_afterwards(self):
        # The property the test above exists for, from the other side.
        from yvsai.commands.tools import cmd_jobs

        sc, app = self._screen()
        j = self._finished_job()
        cmd_jobs(app, str(j.id))
        self.assertIn("two", self.jobs.output(j.id))


class TheRunningNoteStopsThePolling(unittest.TestCase):
    """A model watched calling job_status on every turn until the build ended."""

    LEADS = (
        "job 4 is running in the background",
        "still running after 60s — moved to job 4",
        "the user moved this to job 4 to carry on in the background — it "
        "was not too slow and nothing failed",
    )

    def notes(self) -> list[str]:
        from yvsai.tools.jobs import running_note

        return [running_note(lead, 4, "/tmp/j.log") for lead in self.LEADS]

    def test_every_opening_grants_the_turns_end(self):
        for n in self.notes():
            with self.subTest(n=n[:40]):
                self.assertIn("end your turn", n)

    def test_every_opening_says_not_to_poll(self):
        for n in self.notes():
            with self.subTest(n=n[:40]):
                self.assertIn("do not poll", n)

    def test_every_opening_is_tagged_as_the_harness(self):
        for n in self.notes():
            with self.subTest(n=n[:40]):
                self.assertTrue(n.startswith("<system_note_"), n[:60])

    def test_the_promise_is_one_string_not_three(self):
        """DENIAL_MESSAGE and STOP_MESSAGE are kept together for this reason."""
        # Unharnessed first: each note mints its own nonce
        from yvsai.core import provenance

        tails = {
            provenance.unharness(n).split(". ", 1)[1] for n in self.notes()
        }
        self.assertEqual(len(tails), 1, f"the tail has drifted: {tails}")

    def test_ctrl_b_is_not_reported_as_too_slow(self):
        bg, timeout, ctrl_b = self.notes()
        self.assertIn("the user moved this", ctrl_b)
        self.assertIn("nothing failed", ctrl_b)
        self.assertNotIn("still running after", ctrl_b)
        self.assertIn("still running after", timeout)

    def test_job_status_is_aimed_at_deciding_not_at_waiting(self):
        for n in self.notes():
            with self.subTest(n=n[:40]):
                self.assertIn("decide something now", n)

    def test_the_log_path_is_always_named(self):
        # Provenance: every notice carries the job id and where its
        # output is, per the finding job_notice cites.
        for n in self.notes():
            with self.subTest(n=n[:40]):
                self.assertIn("/tmp/j.log", n)
                self.assertIn("4", n)


class ATimeoutYouDidNotGetIsWorthSaying(unittest.TestCase):
    """`timeout=121` was clamped to 120 and reported as though honoured."""

    def test_a_number_over_the_cap_still_comes_back_capped(self):
        from yvsai.tools.builtin import MAX_TIMEOUT, clamp_timeout

        self.assertEqual(clamp_timeout(MAX_TIMEOUT + 1), MAX_TIMEOUT)

    def test_and_the_result_says_it_was_capped(self):
        from yvsai.tools import builtin

        out = builtin.timeout_note(121)
        self.assertIn("120", out)
        self.assertIn("121", out)

    def test_a_number_within_the_cap_says_nothing(self):
        """The control: a note on every call is noise."""
        from yvsai.tools import builtin

        self.assertEqual(builtin.timeout_note(30), "")

    def test_nor_does_omitting_it(self):
        from yvsai.tools import builtin

        self.assertEqual(builtin.timeout_note(None), "")
