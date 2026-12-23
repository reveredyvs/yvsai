"""A job belongs to the conversation that started it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _JobsHome(unittest.TestCase):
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
        from yvsai.tools import jobs

        importlib.reload(jobs)
        self.jobs = jobs
        self.addCleanup(jobs.kill_all)


class AJobRemembersItsConversation(_JobsHome):
    def test_it_is_stamped_on_start(self):
        self.jobs.set_session(7)
        j = self.jobs.start("true")
        self.assertEqual(j.session, 7)

    def test_a_later_conversation_stamps_differently(self):
        self.jobs.set_session(7)
        a = self.jobs.start("true")
        self.jobs.set_session(8)
        b = self.jobs.start("true")
        self.assertEqual((a.session, b.session), (7, 8))

    def test_it_survives_a_restart(self):
        import importlib

        self.jobs.set_session(3)
        jid = self.jobs.start("true").id
        importlib.reload(self.jobs)
        self.assertEqual(self.jobs.get(jid).session, 3)

    def test_status_says_which_one(self):
        self.jobs.set_session(4)
        jid = self.jobs.start("true").id
        self.assertEqual(self.jobs.status(jid)["session"], 4)


class OnlyThisConversationIsToldAboutIt(_JobsHome):
    def _finished(self, session):
        import time

        self.jobs.set_session(session)
        j = self.jobs.start("true")
        for _ in range(100):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.05)
        return j

    def test_its_own_conversation_hears_about_it(self):
        j = self._finished(1)
        self.assertIn(j.id, [x.id for x in self.jobs.take_finished()])

    def test_the_next_conversation_does_not(self):
        """Kill usually gets there first."""
        self._finished(1)
        self.jobs.set_session(2)
        self.assertEqual(self.jobs.take_finished(), [])

    def test_a_job_with_no_conversation_still_announces(self):
        """Started before the session row existed."""
        self.jobs.set_session(None)
        j = self._finished(None)
        self.jobs.set_session(5)
        self.assertIn(j.id, [x.id for x in self.jobs.take_finished()])


class NewKillsThem(_JobsHome):
    def test_this_conversation_s_jobs_are_killed(self):
        self.jobs.set_session(1)
        j = self.jobs.start("sleep 30")
        self.jobs.kill_session(1)
        self.assertTrue(self.jobs.get(j.id).killed)

    def test_another_conversation_s_are_left_alone(self):
        self.jobs.set_session(1)
        mine = self.jobs.start("sleep 30")
        self.jobs.set_session(2)
        theirs = self.jobs.start("sleep 30")
        self.jobs.kill_session(2)
        self.assertTrue(self.jobs.get(theirs.id).killed)
        self.assertFalse(self.jobs.get(mine.id).killed)

    def test_a_killed_job_never_announces(self):
        self.jobs.set_session(1)
        self.jobs.start("sleep 30")
        self.jobs.kill_session(1)
        self.assertEqual(self.jobs.take_finished(), [])

    def test_new_reaches_it(self):
        """The wiring, not the function: reset_for_new kills the agent tree and
        has to kill these in the same breath."""
        import inspect

        from yvsai.commands.session import reset_for_new

        self.assertIn("kill_session", inspect.getsource(reset_for_new))


class TheIdIsStillGlobal(_JobsHome):
    def test_a_new_conversation_does_not_restart_numbering(self):
        self.jobs.set_session(1)
        a = self.jobs.start("true")
        self.jobs.set_session(2)
        b = self.jobs.start("true")
        self.assertEqual(b.id, a.id + 1)


if __name__ == "__main__":
    unittest.main()


class TheModelIsShownItsOwnJobsOnly(_JobsHome):
    """`job_status()` with no id listed every job on disk."""

    def _tool(self):
        from yvsai.tools import job_tools

        return job_tools.JobStatus()

    def _job_in(self, session, command="true"):
        self.jobs.set_session(session)
        return self.jobs.start(command)

    def test_the_list_leaves_out_another_conversations_work(self):
        self._job_in(1, "echo secret-from-another-chat")
        mine = self._job_in(2, "echo mine")
        out = self._tool().run()
        self.assertIn(f"job {mine.id}", out)
        self.assertNotIn("secret-from-another-chat", out)

    def test_a_conversation_with_none_of_its_own_is_told_so(self):
        self._job_in(1)
        self.jobs.set_session(2)
        self.assertEqual(self._tool().run(), "no background jobs")

    def test_but_a_job_asked_for_by_number_still_answers(self):
        """The control."""
        other = self._job_in(1)
        self.jobs.set_session(2)
        self.assertIn(f"job {other.id}", self._tool().run(id=other.id))
