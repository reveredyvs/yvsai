"""What the model is told about a goal and a todo, and when."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.params import HARNESS  # noqa: E402

from tests.test_nudge_lifecycle import _Plays, _Turn  # noqa: E402

_EXITS = (
    "ignore this",
    "too small",
    "if this is a real task",
    "not worth it",
    "only if you need it",
    "once you know",
    "a couple of steps",
)


def _bullet(text: str, head: str) -> str:
    """One `- head.` bullet of HARNESS, up to the next bullet."""
    start = text.index(f"- {head}")
    rest = text[start + 2 :]
    end = rest.find("\n- ")
    return rest if end < 0 else rest[:end]


class HarnessSaysWhen(unittest.TestCase):
    def setUp(self):
        self.plan = " ".join(_bullet(HARNESS, "Planning.").split())
        self.low = self.plan.lower()

    def test_the_trigger_is_a_count(self):
        self.assertIn("three or more tool calls", self.low)
        self.assertIn("before its first change", self.low)

    def test_and_it_is_the_count_the_note_backs(self):
        self.assertIn("changes something", self.low)
        self.assertIn("past eight calls", self.low)

    def test_and_a_small_reading_is_not_a_way_out(self):
        self.assertIn("however small", self.low)

    def test_both_tools_and_the_goal_frame_are_named(self):
        for word in ("goal", "todo", "route", "proof", "checks"):
            with self.subTest(word=word):
                self.assertIn(word, self.low)

    def test_work_that_grew_without_them_gets_them_now(self):
        self.assertIn("grew", self.low)
        self.assertIn("now", self.low)

    def test_a_subagent_keeps_a_todo_and_sets_no_goal(self):
        self.assertIn("subagent's brief is its goal", self.low)

    def test_no_exit_survives_anywhere_in_the_prefix(self):
        low = " ".join(HARNESS.lower().split())
        for exit_ in _EXITS:
            with self.subTest(exit=exit_):
                self.assertNotIn(exit_, low)


class TheToolsSayWhen(unittest.TestCase):
    def test_the_goal_tool_says_to_set_one_at_the_start(self):
        from yvsai.tools.goal import GoalTool

        low = " ".join(GoalTool.description.lower().split())
        self.assertNotIn("it is not what the goal says", low)
        self.assertIn("at the start", low)
        self.assertIn("three or more tool calls", low)
        self.assertIn("past eight calls", low)

    def test_the_todo_tool_says_to_write_one_at_the_start(self):
        from yvsai.tools.todo import TodoTool

        low = " ".join(TodoTool.description.lower().split())
        for exit_ in ("not worth it", "going to lose track"):
            with self.subTest(exit=exit_):
                self.assertNotIn(exit_, low)
        self.assertIn("three or more tool calls", low)
        self.assertIn("before the first change", low)
        self.assertIn("past eight calls", low)
        self.assertNotIn("a call or two", low)


class ThePlanNote(unittest.TestCase):
    """The one-shot note for a turn deep in work with no goal or todo."""

    def note(self, *a, **kw):
        from yvsai.core.harness import set_goal_note

        return set_goal_note(*a, **kw)

    def test_it_asks_for_the_act_now_and_offers_no_exit(self):
        low = self.note(8).lower()
        self.assertIn("now", low)
        for exit_ in _EXITS:
            with self.subTest(exit=exit_):
                self.assertNotIn(exit_, low)

    def test_it_names_both_tools_when_both_are_missing(self):
        said = self.note(8)
        self.assertIn("goal", said)
        self.assertIn("todo", said)
        self.assertIn("route, proof and checks", said)

    def test_only_what_is_missing_is_asked_for(self):
        only_goal = self.note(8, todo=True)
        self.assertIn("goal", only_goal)
        self.assertNotIn("todo", only_goal)
        only_todo = self.note(8, goal=True)
        self.assertIn("todo", only_todo)
        self.assertNotIn("route, proof and checks", only_todo)
        self.assertEqual(self.note(8, goal=True, todo=True), "")

    def test_a_turn_that_changed_something_is_asked_at_three(self):
        from yvsai.core.harness import PLAN_AT

        self.assertEqual(PLAN_AT, 3)
        for r in range(1, PLAN_AT):
            with self.subTest(r=r):
                self.assertEqual(self.note(r, changed=True), "")
        self.assertNotEqual(self.note(PLAN_AT, changed=True), "")

    def test_a_turn_that_only_reads_waits_for_the_cadence(self):
        # A question answered from a few reads is not work a goal is
        # for; it is asked at the old round only if it is still going.
        for r in range(1, 8):
            with self.subTest(r=r):
                self.assertEqual(self.note(r), "")
        self.assertNotEqual(self.note(8), "")

    def test_zero_is_off(self):
        self.assertEqual(self.note(40, 0), "")
        self.assertEqual(self.note(40, 0, changed=True), "")


class TheMomentNotesAskForTheAct(unittest.TestCase):
    """4 of 94 advisor notes and 0 of 76 subagent notes were followed, on every
    model, under "Use it only if you need it; otherwise carry on"."""

    def test_the_advisor_after_failures_is_asked_now(self):
        from yvsai.core.harness import advisor_note

        low = advisor_note(3, False).lower()
        self.assertNotIn("only if you need it", low)
        self.assertIn("call advisor now", low)

    def test_the_advisor_before_a_wide_turn_ends_is_asked_now(self):
        from yvsai.core.harness import advisor_end_note

        low = advisor_end_note(4, False).lower()
        self.assertNotIn("only if you need it", low)
        self.assertIn("call advisor now", low)

    def test_the_subagent_takes_the_reading_still_to_do(self):
        from yvsai.core.harness import subagent_note

        low = subagent_note(15, False, True).lower()
        self.assertNotIn("only if you need it", low)
        self.assertIn("subagent_spawn", low)
        self.assertIn("now", low)
        # The one fact that decides it, and the program cannot see it:
        # whether any reading is left. Named, not left to "if you
        # need".
        self.assertIn("reading is left", low)


class AGoalClosedThisTurnIsNotNoGoal(unittest.TestCase):
    """770 and 822: "the note claiming no goal is set is out of date and I'll
    disregard it", read straight after the model verified and closed its own
    goal."""

    base = dict(
        text="All done — the tests pass.",
        wrote_any=True,
        turn_calls=6,
        turn_bash=("make test",),
    )

    def test_the_sign_off_note_is_silent_after_a_close(self):
        from yvsai.core.harness import TurnEnd, turn_end_nudge

        asked = turn_end_nudge(TurnEnd(turn_tools=("bash",), **self.base))
        self.assertIsNotNone(asked)
        self.assertEqual(asked.kind, "nogoal")
        closed = turn_end_nudge(
            TurnEnd(turn_tools=("bash", "goal"), closed=True, **self.base)
        )
        self.assertTrue(closed is None or closed.kind != "nogoal", closed)

    def test_a_goal_call_that_closed_nothing_is_not_a_close(self):
        from yvsai.core.harness import TurnEnd, turn_end_nudge

        asked = turn_end_nudge(
            TurnEnd(turn_tools=("bash", "goal"), **self.base)
        )
        self.assertIsNotNone(asked)
        self.assertEqual(asked.kind, "nogoal")


class ThePlanNoteRidesARealTurn(_Turn):
    """Through `_send` itself: what the note is asked with is what the turn
    did, and it is said once."""

    def play(
        self, script, goal: bool = False, todo: bool = False, who: str = ""
    ):
        from yvsai.core import session as session_mod
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        from yvsai.tools.goal import GOAL_TOOLS, GoalTool

        before = dict(registry.tools)
        for tl in (*BUILTIN_TOOLS, *GOAL_TOOLS):
            registry.add_tool(tl)
        hooks = (GoalTool.scope_hook, GoalTool.session_hook)
        self.addCleanup(
            lambda: (
                setattr(GoalTool, "scope_hook", hooks[0]),
                setattr(GoalTool, "session_hook", hooks[1]),
            )
        )
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        was = permissions.approvals.session_yolo
        self.addCleanup(setattr, permissions.approvals, "session_yolo", was)
        permissions.approvals.session_yolo = True
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Plays)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        _Plays.script, _Plays.calls = list(script), 0
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._session_id = 7
        self.addCleanup(self.goals.clear, s._goal_scope())
        GoalTool.scope_hook = staticmethod(lambda: s._goal_scope())
        GoalTool.session_hook = staticmethod(lambda: s)
        # The Repl registers the todo tool over its own list (app.py);
        # a Session alone has the list and not the tool.
        from yvsai.tools.todo import TodoTool

        registry.add_tool(TodoTool(s.todo))
        # The two headless kinds by the flags their own entry points
        # set
        if who == "print":
            s._print_run = True
        elif who == "cron":
            s._cron_task = "nightly"
        self.said = []
        real = session_mod.set_goal_note

        def said(*a, **kw):
            out = real(*a, **kw)
            if out:
                self.said.append(out)
            return out

        session_mod.set_goal_note = said
        self.addCleanup(setattr, session_mod, "set_goal_note", real)
        if goal:
            self.goals.set_goal(s._goal_scope(), "do the task")
        if todo:
            s.todo.write([{"text": "do the task", "state": "doing"}])
        s._send("do the task")
        return s

    def kinds(self):
        out = []
        for k, kw in self.traced:
            if k == "nudge":
                out += list(kw.get("kinds") or [kw.get("kind")])
        return out

    def changes(self, n=4):
        f = os.path.join(self.tmp.name, "a.txt")
        return [("write_file", {"path": f, "content": "x"})] + [
            ("compute", {"expression": f"1+{i}"}) for i in range(n - 1)
        ]

    def test_a_turn_that_changed_a_file_is_asked_once_by_round_three(self):
        self.play(self.changes(5))
        self.assertEqual(self.kinds().count("setgoal"), 1, self.kinds())

    def test_with_a_goal_and_no_todo_it_asks_for_the_todo(self):
        self.play(self.changes(5), goal=True)
        self.assertNotIn("setgoal", self.kinds())
        self.assertEqual(self.kinds().count("settodo"), 1, self.kinds())

    def test_with_both_set_it_says_nothing(self):
        self.play(self.changes(5), goal=True, todo=True)
        for k in ("setgoal", "settodo"):
            self.assertNotIn(k, self.kinds())

    def test_a_goal_call_that_set_nothing_still_gets_asked(self):
        for first in (("goal", {}), ("goal", {"done": True, "evidence": "x"})):
            with self.subTest(first=first[1]):
                self.traced.clear()
                self.play([first, *self.changes(5)])
                self.assertEqual(
                    self.kinds().count("setgoal"), 1, self.kinds()
                )

    def test_a_goal_closed_in_the_turn_is_not_asked_for_again(self):
        # Closed by the tool itself, in the turn: the store's done_at
        # is the close, and only the todo is left to ask for.
        s = self.play(
            [
                ("goal", {"done": True, "evidence": "make test passed"}),
                *self.changes(5),
            ],
            goal=True,
        )
        self.assertIsNotNone(
            self.goals.last_done(s._goal_scope()), "the done did not close"
        )
        self.assertNotIn("setgoal", self.kinds())
        self.assertEqual(self.kinds().count("settodo"), 1, self.kinds())

    def test_a_todo_call_that_wrote_nothing_still_gets_asked(self):
        # A bare todo() reads and one with items that are not a list is
        # refused; neither keeps a plan, so the ask still comes.
        for first in (("todo", {}), ("todo", {"items": "a, b"})):
            with self.subTest(first=first[1]):
                self.traced.clear()
                self.play([first, *self.changes(5)], goal=True)
                self.assertEqual(
                    self.kinds().count("settodo"), 1, self.kinds()
                )

    def test_a_todo_written_this_turn_is_kept_even_once_done(self):
        self.play(
            [
                ("todo", {"items": [{"text": "a", "state": "done"}]}),
                *self.changes(5),
            ],
            goal=True,
        )
        self.assertNotIn("settodo", self.kinds())

    def test_a_print_run_is_asked_only_for_its_todo(self):
        # Nobody answers a goal's `you:` and `review:` checks in `yvsai
        # -p` so a goal set there waits on a user who is not coming.
        # Its plan is the todo.
        self.play(self.changes(5), who="print")
        self.assertNotIn("setgoal", self.kinds())
        self.assertEqual(self.kinds().count("settodo"), 1, self.kinds())
        self.assertEqual(len(self.said), 1, self.said)
        self.assertNotIn("route, proof and checks", self.said[0])

    def test_a_scheduled_run_is_asked_only_for_its_todo(self):
        # The same for a scheduled run: nobody is at the terminal,
        # which its own reminder says on every other round.
        self.play(self.changes(5), who="cron")
        self.assertNotIn("setgoal", self.kinds())
        self.assertEqual(self.kinds().count("settodo"), 1, self.kinds())
        self.assertEqual(len(self.said), 1, self.said)
        self.assertNotIn("route, proof and checks", self.said[0])

    def test_a_terminal_is_still_asked_for_both(self):
        # The control: the exemption is the headless kinds', not
        # everyone's.
        self.play(self.changes(5))
        self.assertEqual(self.kinds().count("setgoal"), 1, self.kinds())
        self.assertEqual(len(self.said), 1, self.said)
        self.assertIn("route, proof and checks", self.said[0])
        self.assertIn("with todo", self.said[0])

    def test_a_short_turn_is_never_asked(self):
        self.play(self.changes(2))
        for k in ("setgoal", "settodo"):
            self.assertNotIn(k, self.kinds())


if __name__ == "__main__":
    unittest.main()
