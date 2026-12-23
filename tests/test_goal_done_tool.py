"""`goal(done=true)` end to end: the tool asks the work, through real tools."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_verification import _Home  # noqa: E402


class _ToolHome(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.core import backend
        from yvsai.store import goals
        from yvsai.tools import goal as goal_mod
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        goals._cache.clear()
        self.addCleanup(goals._cache.clear)
        self.g = goals
        self.scope = "session/9"
        hook = goal_mod.GoalTool.__dict__.get("scope_hook")
        goal_mod.GoalTool.scope_hook = staticmethod(lambda: self.scope)
        self.addCleanup(setattr, goal_mod.GoalTool, "scope_hook", hook)
        self.tool = goal_mod.GoalTool()
        had = registry.tools.get("bash")
        registry.add_tool(next(t for t in BUILTIN_TOOLS if t.name == "bash"))

        def put_back():
            if had is not None:
                registry.tools["bash"] = had
            else:
                registry.tools.pop("bash", None)

        self.addCleanup(put_back)
        was = permissions.approvals.session_yolo
        permissions.approvals.session_yolo = True
        self.addCleanup(setattr, permissions.approvals, "session_yolo", was)
        self.ws = tempfile.TemporaryDirectory()
        self.addCleanup(self.ws.cleanup)
        # A tree with something in it: an empty one is a tree whose
        # last change cannot be known, which counts as changed
        # (`last_change`).
        import os
        import time

        seed = Path(self.ws.name) / "README.md"
        seed.write_text("a project\n")
        old = time.time() - 600
        os.utime(seed, (old, old))
        backend.set_thread_cwd(self.ws.name)
        self.addCleanup(backend.set_thread_cwd, None)

    def set(self, checks, aim="ship the parser"):
        return self.tool.run(
            goal=aim, route="write it", proof="it works", checks=checks
        )

    def done(self, evidence="it works"):
        return self.tool.run(done=True, evidence=evidence)

    def ran(self, cmd):
        return [r for r in self.v.runs_since(0.0) if r.command == cmd]


class TheChecklistIsHeldAtTheDoor(_ToolHome):
    def test_a_sentence_where_a_command_goes_is_refused(self):
        out = self.set("run: Manually verify each tool's output")
        self.assertTrue(out.startswith("error"), out)
        self.assertIsNone(self.g.current(self.scope))

    def test_a_field_mixing_kinds_and_none_is_refused_naming_them(self):
        out = self.set("run: make test\nmake lint")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("run:", out)
        self.assertIn("you:", out)

    def test_one_with_no_kinds_at_all_is_read_and_said_back(self):
        """`make test` plainly is a command; refusing it for want of a prefix
        costs a round trip."""
        out = self.set("make test, then eyeball the rendered page")
        self.assertFalse(out.startswith("error"), out)
        self.assertIn("read as: run: make test; review: then eyeball", out)
        self.assertEqual(
            self.g.current(self.scope).checks,
            "run: make test\nreview: then eyeball the rendered page",
        )

    def test_a_pipe_into_a_pager_is_dropped_and_said(self):
        out = self.set("run: make test 2>&1 | tail -20")
        self.assertFalse(out.startswith("error"), out)
        self.assertIn("judged as `make test 2>&1`", out)
        self.assertEqual(
            self.g.current(self.scope).checks, "run: make test 2>&1"
        )

    def test_and_a_pipe_into_a_filter_is_still_refused(self):
        out = self.set("make test | grep ok")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("grep", out)

    def test_a_checklist_of_judgements_is_a_checklist(self):
        """A goal no longer has to name a command; that requirement is what
        pushed prose into `checks`."""
        out = self.set("review: the summary reads well\nyou: open it")
        self.assertFalse(out.startswith("error"), out)

    def test_changing_them_later_says_what_they_were(self):
        self.set("run: ls -d /")
        out = self.tool.run(checks="run: ls -d /tmp")
        self.assertIn("'run: ls -d /'", out)
        self.assertIn("user", out)

    def test_a_check_that_cannot_fail_is_refused(self):
        """The cheapest way past a gate is to rewrite what it asks."""
        self.set("run: ls -d /")
        out = self.tool.run(checks="run: true")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("ls -d /", self.g.current(self.scope).checks)


class DoneRunsWhatTheRecordCannotVouchFor(_ToolHome):
    def test_a_passing_check_is_run_and_the_goal_verified(self):
        self.set("run: ls -d /")
        out = self.done()
        self.assertIn("verified", out)
        self.assertIsNone(self.g.current(self.scope))
        self.assertIsNone(self.g.review(self.scope))
        self.assertEqual(len(self.ran("ls -d /")), 1)

    def test_it_says_how_the_check_came_to_run(self):
        """A goal closed on a command nobody saw must not read as one somebody
        approved."""
        self.set("run: ls -d /")
        self.assertIn("yolo is on", self.done())

    def test_a_failing_check_refuses_with_what_was_seen(self):
        self.set("run: ls /no-such-dir-here")
        out = self.done()
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("exited 2", out)
        self.assertIn("No such file", out)
        self.assertIsNotNone(self.g.current(self.scope))

    def test_a_person_line_closes_it_as_a_claim(self):
        self.set("run: ls -d /\nyou: open it in the browser")
        out = self.done()
        self.assertIn("claimed", out)
        self.assertIn("/goal accept", out)
        self.assertEqual(self.g.review(self.scope)["state"], "claimed")
        self.assertEqual(self.g.last_done(self.scope).text, "ship the parser")

    def test_an_aim_with_no_checks_is_claimed_not_waved_through(self):
        self.g.set_goal(self.scope, "tidy the notes", by="user")
        out = self.done()
        self.assertIn("claimed", out)
        self.assertEqual(self.g.review(self.scope)["state"], "claimed")

    def test_the_evidence_is_held_to_what_happened(self):
        self.set("run: ls -d /")
        out = self.done("wrote src/never_made.py, per https://example.org/x")
        self.assertIn("src/never_made.py is named and does not exist", out)
        self.assertIn("example.org/x is cited and was not opened", out)
        self.assertIn("verified", out)


class WhatIsOnDiskIsHeldToo(_ToolHome):
    """The door holds what is set through it; a goal already in the file (an
    older build, `/goal keep`, `undo`) did not come through it."""

    def stored(self, checks):
        self.g.set_goal(self.scope, "ship the parser", by="model")
        self.g.set_plan(self.scope, checks=checks, by="model")

    def test_a_stored_pipe_into_a_pager_is_run_without_it(self):
        self.stored("run: ls /no-such-dir-here 2>&1 | tail -1")
        out = self.done()
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("exited 2", out)

    def test_a_stored_check_that_cannot_fail_is_not_run_at_all(self):
        self.stored("run: ls /no-such-dir-here | grep -c x")
        out = self.done()
        self.assertTrue(out.startswith("error"), out)
        self.assertEqual(self.ran("ls /no-such-dir-here | grep -c x"), [])


class TwiceWithNothingChangedGoesToThePerson(_ToolHome):
    def test_the_second_refusal_hands_it_over(self):
        self.set("run: ls /no-such-dir-here")
        self.done()
        out = self.done()
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("with the user", out)
        self.assertEqual(self.g.review(self.scope)["state"], "stuck")

    def test_and_a_third_call_runs_nothing(self):
        self.set("run: ls /no-such-dir-here")
        self.done()
        self.done()
        before = len(self.ran("ls /no-such-dir-here"))
        out = self.done()
        self.assertIn("with the user", out)
        self.assertEqual(len(self.ran("ls /no-such-dir-here")), before)

    def test_when_the_tree_cannot_be_read_it_counts_as_changed(self):
        """Over the walk's cap, a remote workspace, an empty directory: nothing
        is known, and unknown must not read as "nothing changed" and hand every
        second refusal to the user."""
        from yvsai.core import goalcheck

        was = goalcheck.last_change
        goalcheck.last_change = lambda root: None
        self.addCleanup(setattr, goalcheck, "last_change", was)
        self.set("run: ls /no-such-dir-here")
        self.done()
        self.done()
        self.assertIsNone(self.g.review(self.scope))

    def test_a_check_the_user_stopped_or_refused_does_not_count(self):
        """Esc on the harness's own check, or a no on its card, is the user's
        act."""
        from yvsai.core import goalcheck

        was = goalcheck.run_via_shell
        goalcheck.run_via_shell = lambda cmd: goalcheck.Ran(
            None, "the user denied it", counts=False
        )
        self.addCleanup(setattr, goalcheck, "run_via_shell", was)
        self.set("run: ls -d /")
        self.done()
        self.done()
        self.done()
        self.assertIsNone(self.g.review(self.scope))
        self.assertEqual(self.g.refusals(self.scope)[0], 0)

    def test_work_between_refusals_keeps_it_with_the_model(self):
        import os
        import time

        self.set("run: ls /no-such-dir-here")
        self.done()
        p = Path(self.ws.name) / "fix.py"
        p.write_text("x = 1\n")
        later = time.time() + 5
        os.utime(p, (later, later))
        self.done()
        self.assertIsNone(self.g.review(self.scope))


class TheRowSaysWhatCameOfIt(_ToolHome):
    def test_a_change_of_checks_is_on_the_row_when_it_happens(self):
        self.set("run: ls -d /")
        args = {"checks": "run: ls -d /tmp"}
        out = self.tool.run(**args)
        self.assertIn("checks changed", self.tool.view(args, out)["summary"])

    def test_the_view_summary_names_the_outcome(self):
        self.set("run: ls -d /\nyou: open it")
        out = self.done()
        view = self.tool.view({"done": True}, out)
        self.assertIn("claimed", view["summary"])
        self.assertIn("needs you", view["summary"])


if __name__ == "__main__":
    unittest.main()
