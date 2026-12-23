"""The session and the scope, per thread, without breaking children."""

from __future__ import annotations

import os
import threading
import unittest

from yvsai import paths


# How long a thread may wait for its siblings at the barrier.
MEET = 30


class ThreadedCase(unittest.TestCase):
    def setUp(self):
        self.was_session = os.environ.get("YVSAI_SESSION")
        self.was_scope = os.environ.get("YVSAI_SCOPE")

    def tearDown(self):
        paths.set_thread_session("")
        paths.set_thread_scope("")
        for name, was in (
            ("YVSAI_SESSION", self.was_session),
            ("YVSAI_SCOPE", self.was_scope),
        ):
            if was is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = was


class TestThreadSession(ThreadedCase):
    def test_the_environment_still_answers(self):
        os.environ["YVSAI_SESSION"] = "env-one"
        self.assertEqual(paths.current_session(), "env-one")

    def test_a_thread_value_wins(self):
        os.environ["YVSAI_SESSION"] = "env-one"
        paths.set_thread_session("thread-two")
        self.assertEqual(paths.current_session(), "thread-two")

    def test_clearing_falls_back_to_the_environment(self):
        os.environ["YVSAI_SESSION"] = "env-one"
        paths.set_thread_session("thread-two")
        paths.set_thread_session("")
        self.assertEqual(paths.current_session(), "env-one")

    def test_two_threads_get_their_own_jobs_directory(self):
        # Unscoped, `paths.session_jobs_dir()` is ONE directory and
        # every tenant's jobs land in it
        seen = {}
        ready = threading.Barrier(3)

        def work(name, sid):
            paths.set_thread_session(sid)
            ready.wait(MEET)
            seen[name] = str(paths.session_jobs_dir())

        ts = [
            threading.Thread(target=work, args=("a", "sess-a")),
            threading.Thread(target=work, args=("b", "sess-b")),
        ]
        for t in ts:
            t.start()
        ready.wait(MEET)
        for t in ts:
            t.join(MEET)
        self.assertIn("sess-a", seen["a"])
        self.assertIn("sess-b", seen["b"])
        self.assertNotEqual(seen["a"], seen["b"])


class TestThreadScope(ThreadedCase):
    def test_unset_is_global(self):
        os.environ.pop("YVSAI_SCOPE", None)
        self.assertEqual(paths.current_scope(), "global")

    def test_a_thread_scope_wins(self):
        paths.set_thread_scope("proj-x")
        self.assertEqual(paths.current_scope(), "proj-x")

    def test_clearing_falls_back(self):
        os.environ["YVSAI_SCOPE"] = "env-scope"
        paths.set_thread_scope("proj-x")
        paths.set_thread_scope("")
        self.assertEqual(paths.current_scope(), "env-scope")


class TestChildEnv(ThreadedCase):
    def test_a_child_inherits_this_thread_not_this_process(self):
        paths.set_thread_session("sess-a")
        paths.set_thread_scope("proj-x")
        env = paths.child_env()
        self.assertEqual(env["YVSAI_SESSION"], "sess-a")
        self.assertEqual(env["YVSAI_SCOPE"], "proj-x")

    def test_with_no_thread_values_it_is_the_environment(self):
        os.environ["YVSAI_SESSION"] = "env-one"
        env = paths.child_env()
        self.assertEqual(env["YVSAI_SESSION"], "env-one")

    def test_a_caller_supplied_base_is_extended_not_replaced(self):
        paths.set_thread_session("sess-a")
        env = paths.child_env({"PATH": "/usr/bin", "X": "1"})
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["X"], "1")
        self.assertEqual(env["YVSAI_SESSION"], "sess-a")

    def test_the_base_is_not_mutated(self):
        base = {"PATH": "/usr/bin"}
        paths.set_thread_session("sess-a")
        paths.child_env(base)
        self.assertNotIn("YVSAI_SESSION", base)

    def test_an_absent_session_puts_no_key_in_at_all(self):
        os.environ.pop("YVSAI_SESSION", None)
        self.assertNotIn("YVSAI_SESSION", paths.child_env({}))


class TestSpawnCarriesIt(ThreadedCase):
    def test_a_spawned_process_sees_this_threads_session(self):
        # The half a thread-local alone would have missed, driven
        # through the real backend rather than by reading `child_env`'s
        # return.
        import tempfile
        import time

        from yvsai.core import backend

        paths.set_thread_session("sess-spawned")
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "out.log")
            proc = backend.active().spawn(
                ["sh", "-c", 'printf "%s" "$YVSAI_SESSION"'],
                d,
                None,
                log=log,
            )
            deadline = time.time() + 10
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.02)
            with open(log, "rb") as fh:
                self.assertEqual(fh.read().strip(), b"sess-spawned")


if __name__ == "__main__":
    unittest.main()
