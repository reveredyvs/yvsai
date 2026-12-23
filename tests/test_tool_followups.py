"""Four things the last pass left, each small and each a known shape."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class AnApprovalSaysWhere(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.builtin import Command

        Command._running = None
        self.addCleanup(setattr, Command, "_running", None)
        self.seen = []
        self.c = Command()
        self.c.approval_hook = lambda cmd, desc="": (
            self.seen.append(cmd),
            "deny",
        )[1]

    def test_the_directory_is_in_what_you_approve(self):
        d = tempfile.mkdtemp()
        self.c.run(command="rm -rf build", cwd=d, timeout=10)
        self.assertTrue(self.seen, "nothing was asked")
        self.assertIn(d, self.seen[0])

    def test_without_a_cwd_nothing_is_added(self):
        self.c.run(command="rm -rf build", timeout=10)
        self.assertNotIn(" in ", self.seen[0])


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
        from yvsai.core import agents

        importlib.reload(agents)
        self.a = agents


class ADeadAgentStopsAsking(_Home):
    def setUp(self):
        super().setUp()
        self.root = self.a.create(goal="main", depth=0)
        # Put back, not left set.
        self.addCleanup(self.a.set_self, self.a.me())
        self.a.set_self(self.root)
        self.kid = self.a.create(goal="worker", parent=self.root.id, depth=1)

    def test_killing_it_answers_its_pending_questions(self):
        req = self.a.ask_approval(self.kid.id, "bash", "rm -rf /tmp/x")
        self.a.kill(self.kid.id)
        self.assertEqual(self.a.pending_approvals(), [])
        from yvsai.tools.permissions import UNANSWERED

        self.assertEqual(self.a.approval_answer(req["id"]), UNANSWERED)

    def test_another_agents_question_is_untouched(self):
        other = self.a.create(goal="two", parent=self.root.id, depth=1)
        mine = self.a.ask_approval(self.kid.id, "bash", "a")
        theirs = self.a.ask_approval(other.id, "bash", "b")
        self.a.kill(self.kid.id)
        left = {r["id"] for r in self.a.pending_approvals()}
        self.assertIn(theirs["id"], left)
        self.assertNotIn(mine["id"], left)

    def test_clearing_a_conversation_does_it_too(self):
        self.a.ask_approval(self.kid.id, "bash", "x")
        self.a.kill_children(self.root.id)
        self.assertEqual(self.a.pending_approvals(), [])


class AStatusCheckDoesNotReadTheWholeLog(_Home):
    def setUp(self):
        super().setUp()
        import importlib

        from yvsai.tools import jobs

        importlib.reload(jobs)
        self.jobs = jobs
        self.addCleanup(jobs.kill_all)

    def _big_job(self):
        j = self.jobs.start("true")
        for _ in range(60):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.1)
        j.log.write_text(
            "first line\n" + ("x" * 200 + "\n") * 5000 + "last line\n"
        )
        return j

    def test_the_first_line_is_still_right(self):
        j = self._big_job()
        self.assertEqual(self.jobs.first_line(j.id), "first line")

    def test_and_the_last(self):
        j = self._big_job()
        self.assertEqual(self.jobs.last_line(j.id), "last line")

    def test_it_does_not_load_the_file_to_do_it(self):
        j = self._big_job()
        size = j.log.stat().st_size
        self.assertGreater(size, 500_000)
        read = {"n": 0}
        real = Path.read_text

        def counting(self_, *a, **k):
            out = real(self_, *a, **k)
            read["n"] += len(out)
            return out

        Path.read_text = counting
        try:
            self.jobs.first_line(j.id)
            self.jobs.last_line(j.id)
        finally:
            Path.read_text = real
        self.assertLess(read["n"], size // 2, "it read the whole log")


class OneVoicePerResult(unittest.TestCase):
    def test_the_plan_stays_quiet_when_the_request_is_restated(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("said = progress_note(")
        j = src.index("todo_note(", i)
        self.assertIn("not said", src[i:j].lower())


if __name__ == "__main__":
    unittest.main()
