from __future__ import annotations

import os
import sys
import tempfile
import time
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
        from yvsai.store import db as db_mod

        importlib.reload(db_mod)
        self.db = db_mod


class AJobSaysWhetherItStarted(_Home):
    def setUp(self):
        super().setUp()
        import importlib

        from yvsai.tools import jobs

        importlib.reload(jobs)
        self.jobs = jobs
        self.addCleanup(jobs.kill_all)

    def _finished(self, cmd):
        j = self.jobs.start(cmd)
        for _ in range(60):
            if self.jobs.get(j.id).finished is not None:
                break
            time.sleep(0.1)
        return j

    def test_the_first_line_is_readable_without_consuming_it(self):
        j = self._finished("echo alpha; echo beta")
        self.assertEqual(self.jobs.first_line(j.id), "alpha")
        # Not consumed: a later output() still returns everything.
        self.assertIn("alpha", self.jobs.output(j.id, since_last=False))

    def test_the_last_line_too(self):
        j = self._finished("echo alpha; echo beta")
        self.assertEqual(self.jobs.last_line(j.id), "beta")

    def test_blank_lines_are_skipped(self):
        j = self._finished("echo ''; echo real")
        self.assertEqual(self.jobs.first_line(j.id), "real")

    def test_a_job_with_no_output_says_nothing(self):
        j = self._finished("true")
        self.assertEqual(self.jobs.first_line(j.id), "")

    def test_status_shows_it_without_being_asked(self):
        from yvsai.tools.job_tools import JobStatus

        j = self._finished("echo started-ok")
        out = JobStatus().run(id=j.id)
        self.assertIn("started-ok", out)

    def test_and_still_says_how_long(self):
        from yvsai.tools.job_tools import JobStatus

        j = self._finished("echo hi")
        self.assertIn("finished", JobStatus().run(id=j.id))


class TheModelCanRecallItsOwnWork(_Home):
    def setUp(self):
        super().setUp()
        d = self.db.db()
        sid = d.new_session("m", {})
        d.set_title(sid, "the parser refactor")
        d.add_message(
            sid, 0, "user", "why is the parser slow", None, None, None
        )
        d.add_message(
            sid,
            1,
            "assistant",
            "because it recompiles the regex",
            None,
            None,
            None,
        )
        other = d.new_session("m", {})
        d.set_title(other, "unrelated skin work")
        d.add_message(other, 0, "user", "make it amber", None, None, None)
        self.sid = sid

    def _tool(self):
        from yvsai.tools.recall import SessionSearch

        return SessionSearch()

    def test_it_finds_a_past_conversation(self):
        out = self._tool().run(query="parser")
        self.assertIn("the parser refactor", out)

    def test_it_says_which_session(self):
        out = self._tool().run(query="parser")
        self.assertIn(str(self.sid), out)

    def test_an_unrelated_one_is_not_returned(self):
        out = self._tool().run(query="parser")
        self.assertNotIn("skin work", out)

    def test_nothing_found_says_so(self):
        self.assertIn("no", self._tool().run(query="zzzznope").lower())

    def test_inside_a_session_it_returns_matching_exchanges(self):
        out = self._tool().run(query="regex", session_id=self.sid)
        self.assertIn("recompiles the regex", out)

    def test_it_does_not_return_the_whole_conversation(self):
        """A search inside returns the hits, framed by how the session began
        and ended."""
        d = self.db.db()
        d.add_message(
            self.sid, 2, "user", "an unrelated middle exchange", None, None
        )
        d.add_message(self.sid, 3, "assistant", "settled, shipped", None, None)
        out = self._tool().run(query="regex", session_id=self.sid)
        self.assertIn("recompiles the regex", out)
        self.assertNotIn("an unrelated middle exchange", out)
        self.assertNotIn("make it amber", out)

    def test_a_session_that_does_not_exist_is_an_error(self):
        self.assertIn(
            "error", self._tool().run(query="x", session_id=99999).lower()
        )

    def test_the_description_says_it_searches_rather_than_reads(self):
        d = self._tool().description.lower()
        self.assertIn("search", d)
        self.assertTrue("whole" in d or "entire" in d or "not read" in d)


if __name__ == "__main__":
    unittest.main()


class RecallFindsWhatIsInTheMessages(_Home):
    """The tool promises to find an error string or a file path."""

    def setUp(self):
        super().setUp()
        d = self.db.db()
        sid = d.new_session("m", {})
        d.set_title(sid, "tuesday")
        d.add_message(
            sid,
            0,
            "assistant",
            "the traceback said ZeroDivisionError in totals.py",
            None,
            None,
            None,
        )
        self.sid = sid

    def test_a_string_only_in_a_message_is_found(self):
        from yvsai.tools.recall import SessionSearch

        out = SessionSearch().run(query="ZeroDivisionError")
        self.assertIn(str(self.sid), out)

    def test_a_path_only_in_a_message_is_found(self):
        from yvsai.tools.recall import SessionSearch

        self.assertIn("tuesday", SessionSearch().run(query="totals.py"))


class RecallIsScopedToTheProject(_Home):
    """The model's recall must not reach into another project's history."""

    def setUp(self):
        super().setUp()
        from yvsai import paths

        self._prev = os.environ.get("YVSAI_SCOPE")
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_SCOPE", self._prev)
                if self._prev is not None
                else os.environ.pop("YVSAI_SCOPE", None)
            )
        )
        d = self.db.db()
        paths.set_current_scope("proj-a")
        self.a = d.new_session("m", {})
        d.set_title(self.a, "the alpha work")
        d.add_message(
            self.a, 0, "user", "the widget crashed", None, None, None
        )
        paths.set_current_scope("proj-b")
        self.b = d.new_session("m", {})
        d.set_title(self.b, "the beta work")
        d.add_message(
            self.b, 0, "user", "the widget crashed", None, None, None
        )

    def _tool(self):
        from yvsai.tools.recall import SessionSearch

        return SessionSearch()

    def test_across_lists_only_this_projects_sessions(self):
        from yvsai import paths

        paths.set_current_scope("proj-a")
        out = self._tool().run(query="widget")
        self.assertIn(f"#{self.a}", out)
        self.assertNotIn(f"#{self.b}", out)
        self.assertNotIn("beta work", out)

    def test_db_search_can_filter_by_scope(self):
        from yvsai import paths

        a = paths._safe_scope("proj-a")
        ids = [r["id"] for r in self.db.db().search("widget", 10, scope=a)]
        self.assertEqual(ids, [self.a])

    def test_within_refuses_another_projects_session(self):
        from yvsai import paths

        paths.set_current_scope("proj-a")
        out = self._tool().run(query="widget", session_id=self.b)
        self.assertNotIn("the widget crashed", out)
        self.assertIn("error", out.lower())
