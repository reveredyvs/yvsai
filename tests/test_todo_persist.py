"""The plan comes back with the turns that made it."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ItSurvivesTheProcess(unittest.TestCase):
    def setUp(self):
        from yvsai import paths

        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self._sess = paths.current_session()
        paths.set_current_session("test-session-uuid")
        self.addCleanup(self._restore)

    def _restore(self):
        from yvsai import paths

        paths.set_current_session(self._sess)
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def new(self):
        from yvsai.core.todo import Todo

        return Todo()

    def test_a_written_list_comes_back(self):
        t = self.new()
        t.write([{"text": "fix the walker", "state": "done"}, "ship it"])
        self.assertEqual(self.new().load(), 2)

    def test_the_states_come_back_too(self):
        t = self.new()
        t.write([{"text": "fix the walker", "state": "done"}, "ship it"])
        back = self.new()
        back.load()
        self.assertEqual(back.open_count(), 1)
        self.assertEqual(back.open_items(), ["ship it"])

    def test_it_lands_beside_the_session(self):
        from yvsai import paths

        t = self.new()
        t.write(["something"])
        self.assertTrue((paths.session_dir() / "todo.json").exists())

    def test_clearing_clears_the_file_too(self):
        # /new empties the list. A file that outlived the clear would
        # put the old plan back on the next resume.
        t = self.new()
        t.write(["something"])
        t.clear()
        self.assertEqual(self.new().load(), 0)

    def test_a_restored_list_has_not_been_written_by_this_conversation(self):
        """`written` counts real writes and drives the staleness nudge."""
        t = self.new()
        t.write(["something"])
        back = self.new()
        back.load()
        self.assertEqual(back.written, 0)

    def test_a_hand_edited_file_is_coerced_like_anything_else(self):
        # load() goes through write(), so a bad state or a bare string
        # is normalised on the way in rather than trusted.
        import json

        from yvsai import paths

        (paths.session_dir()).mkdir(parents=True, exist_ok=True)
        (paths.session_dir() / "todo.json").write_text(
            json.dumps({"items": [{"text": "x", "state": "nonsense"}, "y"]})
        )
        back = self.new()
        self.assertEqual(back.load(), 2)
        self.assertEqual(back.items[0]["state"], "pending")

    def test_a_missing_file_is_not_an_error(self):
        self.assertEqual(self.new().load(), 0)

    def test_a_corrupt_file_is_not_an_error(self):
        from yvsai import paths

        paths.session_dir().mkdir(parents=True, exist_ok=True)
        (paths.session_dir() / "todo.json").write_text("{not json")
        self.assertEqual(self.new().load(), 0)


class WithoutASessionItStaysInMemory(unittest.TestCase):
    """A child has no session directory and neither does a Todo built in a
    test."""

    def setUp(self):
        from yvsai import paths

        self._sess = paths.current_session()
        paths.set_current_session("")
        self.addCleanup(paths.set_current_session, self._sess)

    def test_writing_does_not_raise(self):
        from yvsai.core.todo import Todo

        t = Todo()
        t.write(["something"])
        self.assertEqual(len(t.items), 1)

    def test_loading_returns_nothing(self):
        from yvsai.core.todo import Todo

        self.assertEqual(Todo().load(), 0)


class TheListFollowsTheRow(unittest.TestCase):
    """The file was keyed on the RUNNING PROCESS's session directory."""

    def setUp(self):
        from yvsai import paths

        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self._sess = paths.current_session()
        paths.set_current_session("this-process")
        self.addCleanup(self._restore)

    def _restore(self):
        from yvsai import paths

        paths.set_current_session(self._sess)
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def todo(self, uuid, sid):
        from yvsai.core.todo import Todo

        return Todo(home=lambda: (uuid, sid))

    def test_two_conversations_in_one_process_keep_two_lists(self):
        a = self.todo("this-process", 7)
        a.write(["first conversation"])
        b = self.todo("this-process", 8)
        self.assertEqual(b.load(), 0)
        b.write(["second conversation"])
        again = self.todo("this-process", 7)
        again.load()
        self.assertEqual(again.open_items(), ["first conversation"])

    def test_a_resume_from_another_process_finds_the_rows_list(self):
        old = self.todo("old-process", 7)
        old.write(["carry on here"])
        # A new process, a different current session, the same row id.
        resumed = self.todo("old-process", 7)
        self.assertEqual(resumed.load(), 1)
        self.assertEqual(resumed.open_items(), ["carry on here"])

    def test_without_a_row_nothing_is_written(self):
        from yvsai import paths

        t = self.todo("this-process", None)
        t.write(["in memory"])
        t.clear()
        self.assertFalse(list(paths.session_dir("this-process").glob("todo*")))
        self.assertEqual(self.todo("this-process", None).load(), 0)

    def test_a_list_from_before_this_layout_is_still_read(self):
        import json

        from yvsai import paths

        d = paths.session_dir("old-process")
        (d / "todo.json").write_text(json.dumps({"items": ["legacy"]}))
        t = self.todo("old-process", 7)
        self.assertEqual(t.load(), 1)

    def test_the_session_hands_its_todo_a_home(self):
        import inspect

        from yvsai.core.session import Session

        self.assertIn("Todo(home=self._todo_home)", inspect.getsource(Session))


class ResumeBringsItBack(unittest.TestCase):
    def test_the_resume_path_loads_the_list(self):
        import inspect

        from yvsai.commands import session as session_cmds

        src = inspect.getsource(session_cmds.cmd_resume)
        self.assertIn("todo.load()", src)

    def test_it_says_how_many_came_back(self):
        # Silently restoring a plan is its own confusion: the model
        # acts on tasks the user never saw arrive.
        import inspect

        from yvsai.commands import session as session_cmds

        src = inspect.getsource(session_cmds.cmd_resume)
        self.assertIn("restored", src)


if __name__ == "__main__":
    unittest.main()
