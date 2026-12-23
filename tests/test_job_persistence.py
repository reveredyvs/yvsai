"""A job you can still find afterwards, and one Esc must not touch."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _JobsHome(unittest.TestCase):
    """Each test gets its own YVSAI_HOME, so logs never mingle."""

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


class AnAdoptedJobIsFiledUnderItsJobNumber(_JobsHome):
    def test_the_log_is_renamed_when_it_is_adopted(self):
        from yvsai.tools.builtin import Command, run_or_detach

        Command.reset_detach()
        self.addCleanup(setattr, Command, "_running", None)
        import threading

        box = {}
        th = threading.Thread(
            target=lambda: box.update(r=run_or_detach("sleep 5", timeout=20)),
            daemon=True,
        )
        th.start()
        time.sleep(0.4)
        Command.request_background()
        th.join(timeout=10)
        _out, _code, job = box["r"]
        self.assertIsNotNone(job)
        self.assertIn(f"job-{job.id}-", job.log.name)
        self.assertTrue(job.log.exists(), "the renamed log is not there")

    def test_the_output_survives_the_rename(self):
        # A real child that has already exited. A stub with
        # pid=os.getpid() made kill_all() SIGTERM the test runner's own
        # process group.
        import subprocess

        from yvsai.tools import jobs as J

        log = J.logs_dir() / "fg-1-2.log"
        log.write_bytes(b"before\n")
        proc = subprocess.Popen(["true"])
        proc.wait()
        j = J.adopt(proc, "cmd", log, time.time())
        self.assertIn("before", j.log.read_text())
        self.assertIn(f"job-{j.id}-", j.log.name)


class TheListSurvivesARestart(_JobsHome):
    def test_a_finished_job_is_still_there_next_session(self):
        import importlib

        j = self.jobs.start("echo persisted")
        for _ in range(50):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.1)
        jid, log = j.id, j.log
        importlib.reload(self.jobs)  # a new process, same YVSAI_HOME
        self.assertIn(jid, {x.id for x in self.jobs.all_jobs()})
        self.assertEqual(self.jobs.get(jid).log, log)

    def test_its_output_is_readable_again(self):
        import importlib

        j = self.jobs.start("echo persisted")
        for _ in range(50):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.1)
        importlib.reload(self.jobs)
        self.assertIn("persisted", self.jobs.output(j.id, since_last=False))

    def test_the_command_is_remembered_not_just_the_log(self):
        import importlib

        j = self.jobs.start("echo remembered-command")
        time.sleep(0.3)
        importlib.reload(self.jobs)
        self.assertEqual(
            self.jobs.get(j.id).command, "echo remembered-command"
        )

    def test_a_job_from_a_previous_session_is_never_announced(self):
        import importlib

        self.jobs.start("echo done")
        time.sleep(0.3)
        importlib.reload(self.jobs)
        self.assertEqual(self.jobs.take_finished(), [])

    def test_it_is_not_reported_as_still_running(self):
        # Status is asked of the process, and a restored job has none.
        import importlib

        self.jobs.start("sleep 5")
        time.sleep(0.3)
        importlib.reload(self.jobs)
        self.assertNotEqual(self.jobs.status(1)["state"], "running")

    def test_ids_do_not_collide_with_a_previous_session(self):
        # _next_id restarted at 1, so a new job overwrote an old one's
        # row.
        import importlib

        self.jobs.start("echo one")
        time.sleep(0.3)
        importlib.reload(self.jobs)
        j2 = self.jobs.start("echo two")
        self.assertNotEqual(j2.id, 1)


class TheIndexDoesNotCopyTheArchiveForward(_JobsHome):
    """Every session's index held every session's jobs."""

    def _restored_row(self, jid, session):
        return {
            "id": jid,
            "command": f"echo {jid}",
            "log": str(self.jobs.logs_dir() / f"job-{jid}.log"),
            "started": 1.0,
            "finished": 2.0,
            "exit": 0,
            "killed": False,
            "session": session,
        }

    def _seed(self, rows):
        import json

        self.jobs.index_file().parent.mkdir(parents=True, exist_ok=True)
        self.jobs.index_file().write_text(json.dumps(rows))

    def test_another_sessions_jobs_are_not_written_out_again(self):
        import importlib
        import json

        self._seed([self._restored_row(1, 244), self._restored_row(2, 250)])
        importlib.reload(self.jobs)
        self.assertEqual(len(self.jobs.all_jobs()), 2)  # history is loaded

        self.jobs.set_session(900)
        self.jobs.start("true")
        rows = json.loads(self.jobs.index_file().read_text())
        self.assertEqual([r["session"] for r in rows], [900])

    def test_but_this_sessions_own_restored_jobs_are_kept(self):
        import importlib
        import json

        self._seed([self._restored_row(1, 900)])
        importlib.reload(self.jobs)
        self.jobs.set_session(900)
        self.jobs.start("true")
        rows = json.loads(self.jobs.index_file().read_text())
        self.assertEqual(sorted(r["id"] for r in rows), [1, 2])


class EscapeDoesNotReachTheBackground(_JobsHome):
    def test_a_detached_job_is_not_registered_as_the_running_child(self):
        # abort_running() kills exactly what is in Command._running.
        from yvsai.tools.builtin import Command

        self.jobs.start("sleep 5")
        self.assertIsNone(Command._running)

    def test_an_adopted_job_is_released_by_the_foreground(self):
        import threading

        from yvsai.tools.builtin import Command, run_or_detach

        Command.reset_detach()
        self.addCleanup(setattr, Command, "_running", None)
        th = threading.Thread(
            target=lambda: run_or_detach("sleep 5", timeout=20), daemon=True
        )
        th.start()
        time.sleep(0.4)
        Command.request_background()
        th.join(timeout=10)
        self.assertIsNone(
            Command._running, "Esc would still kill the detached job"
        )

    def test_interrupting_leaves_it_running(self):
        from yvsai.tools.builtin import Command

        j = self.jobs.start("sleep 5")
        Command.abort_running()
        time.sleep(0.2)
        self.assertIsNone(self.jobs.get(j.id).finished)


if __name__ == "__main__":
    unittest.main()


class TheGuidanceSaysSo(unittest.TestCase):
    """Esc kills the foreground child and nothing else."""

    def test_the_model_is_told_jobs_survive(self):
        from yvsai.tools.permissions import STOP_MESSAGE

        self.assertIn("background", STOP_MESSAGE.lower())
        self.assertIn("not affected", STOP_MESSAGE.lower())

    def test_the_help_line_says_it_too(self):
        src = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "commands"
            / "system.py"
        ).read_text()
        self.assertIn("Ctrl+B", src)
        self.assertIn("Background jobs keep running", src)
