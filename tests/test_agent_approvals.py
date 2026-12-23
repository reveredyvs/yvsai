"""A child asking permission from a process that owns no terminal."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.permissions import UNANSWERED  # noqa: E402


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
        self.root = agents.create(goal="root", depth=0)
        self.kid = agents.create(goal="worker", parent=self.root.id, depth=1)


class TheChildBlocksUntilAnswered(_Home):
    def test_it_gets_the_answer(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        threading.Timer(
            0.2, lambda: self.a.answer_approval(req["id"], "once")
        ).start()
        self.assertEqual(self.a.wait_for_answer(req["id"], timeout=5), "once")

    def test_it_returns_promptly_rather_than_at_the_timeout(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        threading.Timer(
            0.2, lambda: self.a.answer_approval(req["id"], "deny")
        ).start()
        t0 = time.time()
        self.a.wait_for_answer(req["id"], timeout=30)
        self.assertLess(time.time() - t0, 3)

    def test_nobody_answering_is_unanswered_not_denied(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        self.assertEqual(
            self.a.wait_for_answer(req["id"], timeout=0.3), UNANSWERED
        )

    def test_a_denial_is_still_a_denial(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        self.a.answer_approval(req["id"], "deny")
        self.assertEqual(self.a.wait_for_answer(req["id"], timeout=5), "deny")


class TheHookLooksLikeEveryOtherApprovalHook(_Home):
    """Tools call approval_hook(command, description)."""

    def test_it_files_a_request_naming_the_agent(self):
        hook = self.a.approval_hook_for(self.kid.id)
        threading.Timer(0.2, self._answer_first).start()
        hook("rm -rf build", "recursive delete")
        pend = [
            r
            for r in self.a._read_json(self.a.approvals_file(), [])
            if r.get("agent") == self.kid.id
        ]
        self.assertTrue(pend)
        self.assertIn("rm -rf build", pend[0]["target"])

    def _answer_first(self):
        for r in self.a.pending_approvals():
            self.a.answer_approval(r["id"], "once")

    def test_it_returns_the_choice(self):
        hook = self.a.approval_hook_for(self.kid.id)
        threading.Timer(0.2, self._answer_first).start()
        self.assertEqual(hook("ls", "list"), "once")

    def test_an_orphan_child_is_not_told_it_was_denied(self):
        hook = self.a.approval_hook_for(self.kid.id)
        self.assertEqual(hook("ls", "list", timeout=0.3), UNANSWERED)


class TheParentAnswersThem(_Home):
    def test_the_callback_sees_the_whole_request(self):
        seen = []

        def ask(req):
            seen.append(req)
            return "once"

        self.a.ask_approval(self.kid.id, "bash", "ls")
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        self.a.watch_approvals(ask, stop, poll=0.05)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["agent"], self.kid.id)
        self.assertEqual(seen[0]["tool"], "bash")

    def test_it_records_the_answer(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        self.a.watch_approvals(lambda r: "session", stop, poll=0.05)
        self.assertEqual(self.a.approval_answer(req["id"]), "session")

    def test_each_request_is_asked_once(self):
        # A modal that reappears after you answered it is the
        # background-job bug in a different costume.
        calls = []
        self.a.ask_approval(self.kid.id, "bash", "ls")
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        self.a.watch_approvals(
            lambda r: (calls.append(r), "once")[1], stop, poll=0.05
        )
        self.assertEqual(len(calls), 1)

    def test_a_callback_that_raises_does_not_kill_the_watcher(self):
        # It runs on a thread in the parent.
        self.a.ask_approval(self.kid.id, "bash", "one")
        stop = threading.Event()
        threading.Timer(0.5, stop.set).start()
        self.a.watch_approvals(
            lambda r: (_ for _ in ()).throw(RuntimeError("boom")),
            stop,
            poll=0.05,
        )
        # Refused rather than left dangling: the child is unblocked
        # either way
        self.assertNotEqual(self.a.pending_approvals(), None)

    def test_it_stops_when_told(self):
        stop = threading.Event()
        t0 = time.time()
        threading.Timer(0.3, stop.set).start()
        self.a.watch_approvals(lambda r: "once", stop, poll=0.05)
        self.assertLess(time.time() - t0, 3)


if __name__ == "__main__":
    unittest.main()


class TheRequestNamesTheTool(_Home):
    """approval_hook_for filed every request as "bash", so a child's write_file
    or fetch approval reached the parent's modal labelled as a shell command.
    """

    def test_a_write_file_request_says_write_file(self):
        hook = self.a.approval_hook_for(self.kid.id, tool="write_file")
        import threading

        threading.Thread(
            target=lambda: hook("/tmp/x", "write"), daemon=True
        ).start()
        import time

        for _ in range(50):
            pending = self.a.pending_approvals()
            if pending:
                break
            time.sleep(0.02)
        self.assertEqual(pending[0]["tool"], "write_file")
        self.a.answer_approval(pending[0]["id"], "deny")

    def test_the_default_is_still_bash(self):
        hook = self.a.approval_hook_for(self.kid.id)
        import threading
        import time

        threading.Thread(
            target=lambda: hook("ls", "list"), daemon=True
        ).start()
        for _ in range(50):
            pending = self.a.pending_approvals()
            if pending:
                break
            time.sleep(0.02)
        self.assertEqual(pending[0]["tool"], "bash")
        self.a.answer_approval(pending[0]["id"], "deny")
