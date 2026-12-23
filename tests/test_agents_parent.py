"""The parent half: identity, the status bar, and reports coming home."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import status_fields
from yvsai.core import parent


class TheBarCountsThem(unittest.TestCase):
    def _text(self, **kw):
        base = dict(
            model="m",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
        )
        base.update(kw)
        return "".join(t for _s, t in status_fields(**base))

    def test_nothing_is_shown_when_none_are_running(self):
        self.assertNotIn("agent", self._text(agents_running=0))

    def test_one_is_singular(self):
        self.assertIn("1 agent", self._text(agents_running=1))

    def test_several_are_plural(self):
        self.assertIn("3 agents", self._text(agents_running=3))

    def test_it_sits_beside_the_other_running_things(self):
        got = self._text(agents_running=2, jobs=[("build", 30.0)])
        self.assertIn("2 agents", got)
        self.assertIn("job", got)

    def test_the_bar_still_works_without_the_field(self):
        # Every existing caller omits it; a required argument here
        # would take the status bar down on a path nobody tested.
        self.assertIn("32k", self._text())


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


class ReportsComeHomeBetweenTurns(_Home):
    def setUp(self):
        super().setUp()
        self.root = self.a.create(goal="main", depth=0)
        # Put back, not left set.
        self.addCleanup(self.a.set_self, self.a.me())
        self.a.set_self(self.root)
        self.kid = self.a.create(goal="research", parent=self.root.id, depth=1)

    def _repl(self):
        # Only what the two functions under test touch; constructing a
        # whole Repl here would boot memory, lessons and the command
        # table for nothing.
        from yvsai.app import Repl

        r = object.__new__(Repl)
        return r

    def test_a_report_is_collected(self):
        self.a.send(self.kid.id, self.root.id, "the parser is slow")
        got = parent.take_reports(self._repl())
        self.assertEqual(len(got), 1)
        self.assertIn("the parser is slow", got[0])

    def test_it_is_marked_as_coming_from_an_agent(self):
        self.a.send(self.kid.id, self.root.id, "done")
        got = parent.take_reports(self._repl())[0]
        self.assertIn("not from the user", got)
        self.assertIn(self.kid.id, got)

    def test_collecting_empties_the_box(self):
        self.a.send(self.kid.id, self.root.id, "one")
        r = self._repl()
        parent.take_reports(r)
        self.assertEqual(parent.take_reports(r), [])

    def test_no_identity_is_not_a_crash(self):
        self.a.set_self(None)
        self.assertEqual(parent.take_reports(self._repl()), [])

    def test_send_delivers_them_before_the_turn(self):
        import inspect

        from yvsai.app import Repl

        # Up to the first _send call, whatever its arguments are now.
        src = inspect.getsource(Repl.send)
        self.assertIn("take_reports", src[: src.index("self._send(text")])

    def test_the_envelope_carries_the_meta(self):
        self.a.send(
            self.kid.id,
            self.root.id,
            "done",
            meta={"status": "done", "calls": 7, "elapsed": "1m", "files": 1},
        )
        got = parent.take_reports(self._repl())[0]
        self.assertIn('status="done"', got)
        self.assertIn('calls="7"', got)

    def test_each_report_is_handed_to_the_row_seam(self):
        seen = []

        class R:
            def _report_row(self, row):
                seen.append(row)

        self.a.send(self.kid.id, self.root.id, "one", meta={"status": "done"})
        self.a.send(self.kid.id, self.root.id, "two")
        parent.take_reports(R())
        self.assertEqual([r["text"] for r in seen], ["one", "two"])
        self.assertEqual(seen[0]["meta"]["status"], "done")

    def test_a_repl_without_the_seam_still_drains(self):
        class R:
            pass

        self.a.send(self.kid.id, self.root.id, "one")
        self.assertEqual(len(parent.take_reports(R())), 1)

    def test_the_session_seam_is_silent_and_the_repl_draws(self):
        from unittest import mock

        from yvsai.app import Repl
        from yvsai.core.session import Session
        from yvsai.ui import render

        Session._report_row(object.__new__(Session), {"text": "x"})
        r = object.__new__(Repl)
        with mock.patch.object(render, "report_row") as rr:
            r._report_row(
                {
                    "from": self.kid.id,
                    "text": "found the parser",
                    "meta": {"status": "done", "calls": 12, "elapsed": "2m"},
                }
            )
        self.assertTrue(rr.called)
        args, kwargs = rr.call_args
        self.assertEqual(args[1], "done")
        self.assertIn("found the parser", args[2])
        self.assertEqual(kwargs["meta"]["calls"], 12)
        self.assertEqual(kwargs["meta"]["elapsed"], "2m")

    def test_a_failed_report_draws_as_not_ok(self):
        from unittest import mock

        from yvsai.app import Repl
        from yvsai.ui import render

        r = object.__new__(Repl)
        with mock.patch.object(render, "report_row") as rr:
            r._report_row(
                {
                    "from": self.kid.id,
                    "text": "boom",
                    "meta": {"status": "failed"},
                }
            )
        # The status travels as the runtime wrote it; `report_row`
        # draws a failure with ✗ (TheReportRow in
        # tests/test_rows_agents.py).
        self.assertEqual(rr.call_args.args[1], "failed")


class TheBarNeverRaises(_Home):
    def test_a_broken_agents_dir_returns_zero(self):
        from yvsai.app import Repl

        r = object.__new__(Repl)
        self.a.set_self(None)
        self.assertEqual(parent.agents_running(r), 0)

    def test_finished_children_are_not_counted(self):
        # _count_agents, not _agents_running: the latter caches for a
        # second so the status bar does not stat every agent on disk
        # twenty times per second
        from yvsai.app import Repl

        root = self.a.create(goal="main", depth=0)
        self.a.set_self(root)
        kid = self.a.create(goal="k", parent=root.id, depth=1)
        r = object.__new__(Repl)
        self.assertEqual(r._count_agents(), 1)
        self.a.write_status(kid.id, state="finished")
        self.assertEqual(r._count_agents(), 0)

    def test_the_bar_does_not_stat_the_disk_every_frame(self):
        # The transcript-blocks lesson, one afternoon later: per-frame
        # work over a set that grows is what makes a long session slow.
        from yvsai.app import Repl

        root = self.a.create(goal="main", depth=0)
        self.a.set_self(root)
        self.a.create(goal="k", parent=root.id, depth=1)
        r = object.__new__(Repl)
        calls = []
        r._count_agents = lambda: (calls.append(1), 1)[1]
        for _ in range(20):
            parent.agents_running(r)
        self.assertEqual(len(calls), 1, "counted once per frame")

    def test_roots_do_not_accumulate(self):
        self.a.create(goal="the main conversation", depth=0)
        self.a.set_self(None)
        from yvsai.app import Repl

        parent.start_team(object.__new__(Repl))
        roots = [s for s in self.a.roster() if s.depth == 0]
        self.assertEqual(len(roots), 1)
        self.assertIsNotNone(self.a.me())

    def test_but_one_with_children_is_kept(self):
        keep = self.a.create(goal="the main conversation", depth=0)
        self.a.create(goal="k", parent=keep.id, depth=1)
        self.a.set_self(None)
        from yvsai.app import Repl

        r = object.__new__(Repl)
        parent.start_team(r)
        self.assertIsNotNone(self.a.read_spec(keep.id))


if __name__ == "__main__":
    unittest.main()


class TheTreeSurvivesARestart(_Home):
    """A fresh root every boot orphaned the previous session's children."""

    def _repl(self):
        from yvsai.app import Repl

        return object.__new__(Repl)

    def test_a_dead_session_root_is_adopted(self):
        old = self.a.create(
            goal="the main conversation", depth=0, parent_pid=999999
        )
        self.a.create(goal="worker", parent=old.id, depth=1)
        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertEqual(self.a.me().id, old.id)

    def test_so_its_children_are_reachable_again(self):
        old = self.a.create(
            goal="the main conversation", depth=0, parent_pid=999999
        )
        kid = self.a.create(goal="worker", parent=old.id, depth=1)
        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertIn(
            kid.id, {c.id for c in self.a.children_of(self.a.me().id)}
        )

    def test_a_live_root_is_left_alone(self):
        import os

        mine = self.a.create(
            goal="the main conversation", depth=0, parent_pid=os.getpid()
        )
        self.a.create(goal="worker", parent=mine.id, depth=1)
        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertNotEqual(self.a.me().id, mine.id)

    def test_a_new_root_records_its_own_process(self):
        import os

        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertEqual(self.a.me().parent_pid, os.getpid())

    def test_a_childless_dead_root_is_still_swept(self):
        stale = self.a.create(
            goal="the main conversation", depth=0, parent_pid=999999
        )
        self.a.set_self(None)
        parent.start_team(self._repl())
        # Adopted rather than swept is fine too
        roots = [s for s in self.a.roster() if s.depth == 0]
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0].id, stale.id)


class AConversationDoesNotInheritAnotherOnesMail(_Home):
    """A brand new chat opened holding a subagent's reports."""

    def _repl(self):
        from yvsai.app import Repl

        return object.__new__(Repl)

    def test_adoption_does_not_inherit_the_inbox(self):
        old = self.a.create(
            goal="the main conversation", depth=0, parent_pid=999999
        )
        kid = self.a.create(goal="worker", parent=old.id, depth=1)
        self.a.send(kid.id, old.id, "here is what I found")
        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertEqual(self.a.take_inbox(self.a.me().id), [])

    def test_but_the_children_are_still_listable(self):
        old = self.a.create(
            goal="the main conversation", depth=0, parent_pid=999999
        )
        kid = self.a.create(goal="worker", parent=old.id, depth=1)
        self.a.send(kid.id, old.id, "stale")
        self.a.set_self(None)
        parent.start_team(self._repl())
        self.assertIn(
            kid.id, {c.id for c in self.a.children_of(self.a.me().id)}
        )

    def test_a_new_conversation_starts_with_no_mail(self):
        from yvsai.commands.session import reset_for_new

        root = self.a.create(goal="main", depth=0)
        self.a.set_self(root)
        kid = self.a.create(goal="worker", parent=root.id, depth=1)
        self.a.send(kid.id, root.id, "from the old conversation")
        app = self._repl()
        app.history = []
        app.transcript = type("T", (), {"clear": lambda self: None})()
        app.screen = None
        reset_for_new(app)
        self.assertEqual(self.a.take_inbox(root.id), [])

    def test_and_stops_the_agents_that_belonged_to_it(self):
        from yvsai.commands.session import reset_for_new

        root = self.a.create(goal="main", depth=0)
        self.a.set_self(root)
        kid = self.a.create(goal="worker", parent=root.id, depth=1)
        self.a.write_status(kid.id, state="working")
        app = self._repl()
        app.history = []
        app.transcript = type("T", (), {"clear": lambda self: None})()
        app.screen = None
        reset_for_new(app)
        self.assertEqual(self.a.read_status(kid.id).get("state"), "killed")


class AFinishedAgentWakesTheConversation(_Home):
    """subagent_spawn promises "you will be told when it finishes"."""

    def setUp(self):
        super().setUp()
        self.root = self.a.create(goal="main", depth=0)
        self.a.set_self(self.root)
        self.kid = self.a.create(goal="worker", parent=self.root.id, depth=1)

    def test_mail_can_be_noticed_without_being_eaten(self):
        # The watcher must peek: take_inbox empties the box
        self.a.send(self.kid.id, self.root.id, "done")
        self.assertTrue(self.a.has_mail(self.root.id))
        self.assertTrue(self.a.has_mail(self.root.id))
        self.assertEqual(len(self.a.take_inbox(self.root.id)), 1)

    def test_an_empty_box_is_quiet(self):
        self.assertFalse(self.a.has_mail(self.root.id))

    def test_a_missing_agent_is_not_a_crash(self):
        self.assertFalse(self.a.has_mail("nobody"))

    def test_the_watcher_wakes_the_turn_loop(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def watch_agents(")
        body = src[i : src.index("\n    def ", i + 10)]
        self.assertIn("has_mail", body)
        self.assertIn("_submit", body)

    def test_it_does_not_wake_over_a_turn_already_running(self):
        # The turn drains the inbox itself at the top of send(). Waking
        # on top of it would be a second turn for a report the first
        # will read.
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def watch_agents(")
        body = src[i : src.index("\n    def ", i + 10)]
        j = body.index("has_mail")
        self.assertIn("_worker", body[j - 200 : j + 300])

    def test_it_does_not_exit_with_mail_waiting(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def watch_agents(")
        body = src[i : src.index("\n    def ", i + 10)]
        k = body.index("_count_agents() == 0")
        self.assertIn("has_mail", body[k : k + 200])


class MailArrivesBetweenRoundsNotBetweenTurns(unittest.TestCase):
    """A message to a working agent sat until its whole turn finished."""

    def test_the_round_loop_drains_the_inbox(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        loop = src[src.index("while calls") :]
        self.assertIn("parent.take_reports(self)", loop)

    def test_and_what_arrives_is_kept_not_ephemeral(self):
        """The round's nudge is built for one request and dropped."""
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        loop = src[src.index("while calls") :]
        drain = loop[loop.index("parent.take_reports(self)") :][:400]
        self.assertIn("_remember_turn", drain)
        self.assertIn("msgs.append", drain)
