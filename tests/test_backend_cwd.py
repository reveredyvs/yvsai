"""One process, N sessions, a thread per turn."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest

from yvsai.core import backend


# How long a thread may wait for its siblings at the barrier.
MEET = 30


class TestThreadCwd(unittest.TestCase):
    def tearDown(self):
        backend.set_cwd(None)
        backend.set_thread_cwd(None)

    def test_with_nothing_set_it_is_this_process(self):
        self.assertIsNone(backend.cwd())
        self.assertEqual(
            backend.resolve("a.md"), os.path.join(os.getcwd(), "a.md")
        )

    def test_the_process_value_still_works(self):
        backend.set_cwd("/tmp/one")
        self.assertEqual(backend.resolve("a.md"), "/tmp/one/a.md")

    def test_a_thread_value_wins_over_the_process_one(self):
        backend.set_cwd("/tmp/one")
        backend.set_thread_cwd("/tmp/two")
        self.assertEqual(backend.resolve("a.md"), "/tmp/two/a.md")

    def test_two_threads_resolve_against_their_own(self):
        seen = {}
        ready = threading.Barrier(3)

        def work(name, where):
            backend.set_thread_cwd(where)
            ready.wait(MEET)
            seen[name] = backend.resolve("notes.md")

        ts = [
            threading.Thread(target=work, args=("a", "/tmp/pa")),
            threading.Thread(target=work, args=("b", "/tmp/pb")),
        ]
        for t in ts:
            t.start()
        ready.wait(MEET)
        for t in ts:
            t.join(MEET)
        self.assertEqual(seen["a"], "/tmp/pa/notes.md")
        self.assertEqual(seen["b"], "/tmp/pb/notes.md")

    def test_an_absolute_path_is_untouched_either_way(self):
        backend.set_thread_cwd("/tmp/two")
        self.assertEqual(backend.resolve("/etc/hosts"), "/etc/hosts")

    def test_clearing_the_thread_value_falls_back(self):
        backend.set_cwd("/tmp/one")
        backend.set_thread_cwd("/tmp/two")
        backend.set_thread_cwd(None)
        self.assertEqual(backend.resolve("a.md"), "/tmp/one/a.md")

    def test_a_thread_that_never_set_one_does_not_see_anothers(self):
        # `threading.local` gives an unset attribute per thread, and
        # the `getattr` default is what makes reading one safe.
        seen = {}

        def work():
            seen["cwd"] = backend.cwd()

        backend.set_thread_cwd("/tmp/mine")
        t = threading.Thread(target=work)
        t.start()
        t.join(MEET)
        self.assertIsNone(seen["cwd"])


class TestBashDefaultsToIt(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.builtin import Command
        from yvsai.tools.permissions import approvals

        approvals.session_yolo = True
        self.addCleanup(setattr, approvals, "session_yolo", False)
        self.addCleanup(backend.set_thread_cwd, None)
        self.tool = Command()

    def test_bash_runs_where_the_session_works(self):
        # Without this the tool inherits the SERVE process's directory,
        # which is the harness source tree.
        with tempfile.TemporaryDirectory() as d:
            backend.set_thread_cwd(d)
            out = self.tool.run(command="pwd", timeout=10)
            self.assertEqual(
                os.path.realpath(out.strip()), os.path.realpath(d)
            )

    def test_an_explicit_cwd_still_wins(self):
        with tempfile.TemporaryDirectory() as a:
            with tempfile.TemporaryDirectory() as b:
                backend.set_thread_cwd(a)
                out = self.tool.run(command="pwd", timeout=10, cwd=b)
                self.assertEqual(
                    os.path.realpath(out.strip()), os.path.realpath(b)
                )

    def test_with_nothing_bound_it_is_this_process(self):
        # The control: the terminal's behaviour, unmoved.
        out = self.tool.run(command="pwd", timeout=10)
        self.assertEqual(
            os.path.realpath(out.strip()), os.path.realpath(os.getcwd())
        )


if __name__ == "__main__":
    unittest.main()
