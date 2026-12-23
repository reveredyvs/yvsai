"""A job belongs to the conversation that started it, in a threaded server."""

from __future__ import annotations

import threading
import unittest

from yvsai.tools import jobs as jobs_mod


# How long a thread may wait for its siblings at the barrier.
MEET = 30


class JobsCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(jobs_mod.set_thread_session, None)
        self.was = jobs_mod.current_session()
        self.addCleanup(jobs_mod.set_session, None)


class TestPerThread(JobsCase):
    def test_the_process_value_still_answers(self):
        jobs_mod.set_session(7)
        self.assertEqual(jobs_mod.current_session(), 7)

    def test_a_thread_value_wins(self):
        jobs_mod.set_session(7)
        jobs_mod.set_thread_session("sess-a")
        self.assertEqual(jobs_mod.current_session(), "sess-a")

    def test_clearing_falls_back_to_the_process(self):
        jobs_mod.set_session(7)
        jobs_mod.set_thread_session("sess-a")
        jobs_mod.set_thread_session(None)
        self.assertEqual(jobs_mod.current_session(), 7)

    def test_two_threads_own_different_conversations(self):
        seen = {}
        ready = threading.Barrier(3)

        def work(name, sid):
            jobs_mod.set_thread_session(sid)
            ready.wait(MEET)
            seen[name] = jobs_mod.current_session()

        ts = [
            threading.Thread(target=work, args=("a", "sess-a")),
            threading.Thread(target=work, args=("b", "sess-b")),
        ]
        for t in ts:
            t.start()
        ready.wait(MEET)
        for t in ts:
            t.join(MEET)
        self.assertEqual(seen["a"], "sess-a")
        self.assertEqual(seen["b"], "sess-b")

    def test_a_string_id_is_a_session_like_any_other(self):
        # A CLI session is a database row id and a hosted one is
        # `secrets.token_urlsafe(12)`. Both are only ever compared for
        # equality and written to JSON.
        jobs_mod.set_thread_session("sess-a")
        j = jobs_mod.Job(
            id=1, command="x", log="l", started=0.0, session="sess-a"
        )
        self.assertTrue(jobs_mod.belongs_here(j))
        jobs_mod.set_thread_session("sess-b")
        self.assertFalse(jobs_mod.belongs_here(j))

    def test_a_job_started_in_one_session_is_not_anothers(self):
        jobs_mod.set_thread_session("sess-a")
        mine = jobs_mod.start("true")
        self.addCleanup(jobs_mod.kill, mine.id)
        self.assertEqual(mine.session, "sess-a")
        jobs_mod.set_thread_session("sess-b")
        self.assertFalse(jobs_mod.belongs_here(mine))


if __name__ == "__main__":
    unittest.main()
