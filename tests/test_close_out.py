"""A turn closes its todo and its goal before it ends."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_nudge_lifecycle import _answer, _named, _Turn  # noqa: E402


class _Goal:
    def __init__(self, text="ship the parser", proof="", checks=""):
        self.text, self.proof, self.checks = text, proof, checks


def _end(**kw):
    from yvsai.core.harness import TurnEnd

    base = dict(
        text="I rewrote the parser and the tests pass.",
        turn_calls=5,
        close_out=True,
    )
    base.update(kw)
    return TurnEnd(**base)


class TheNote(unittest.TestCase):
    def ask(self, **kw):
        from yvsai.core.harness import turn_end_nudge

        return turn_end_nudge(_end(**kw))

    def test_open_items_are_named_and_the_moves_given(self):
        got = self.ask(todo_open=("run the tests", "update the docs"))
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "close")
        low = got.note.lower()
        self.assertIn("run the tests", got.note)
        self.assertIn("update the docs", got.note)
        self.assertIn("todo", low)
        self.assertIn("done", low)
        self.assertIn("stays open", low)

    def test_the_goal_is_named_with_what_settles_it(self):
        got = self.ask(
            goal=_Goal(
                "write AGENTS.md", proof="it exists", checks="file: AGENTS.md"
            )
        )
        self.assertEqual(got.kind, "close")
        self.assertIn("write AGENTS.md", got.note)
        self.assertIn("evidence", got.note)
        self.assertIn("file: AGENTS.md", got.note)
        # The goal tool has no argument that clears one: an ask to
        # clear it is an ask for a call that is refused.
        self.assertNotIn("clear it", got.note.lower())
        self.assertIn("/goal", got.note)

    def test_it_is_a_note_of_this_program(self):
        got = self.ask(todo_open=("a",))
        self.assertIn("<system_note_", got.note)
        self.assertIn('kind="close"', got.note)

    def test_the_answer_stands(self):
        got = self.ask(todo_open=("a",))
        self.assertIn("answer above stands", got.note.lower())

    def test_nothing_open_asks_nothing(self):
        self.assertIsNone(self.ask())

    def test_not_a_terminal_asks_nothing(self):
        self.assertIsNone(self.ask(todo_open=("a",), close_out=False))

    def test_a_question_to_the_person_is_not_a_finish(self):
        self.assertIsNone(
            self.ask(
                todo_open=("a",), text="Which game should I improve next?"
            )
        )

    def test_a_cut_reply_is_not_a_finish(self):
        self.assertIsNone(self.ask(todo_open=("a",), finish="length"))

    def test_a_goal_with_the_user_is_not_asked_for_a_done(self):
        # Refused twice with nothing changed, the goal is with the user
        # and `done` is refused a third time: asking for it is asking
        # for the refusal.
        self.assertIsNone(self.ask(goal=_Goal(), goal_held=True))
        got = self.ask(goal=_Goal(), goal_held=True, todo_open=("a",))
        self.assertNotIn("ship the parser", got.note)

    def test_it_speaks_first_and_the_finished_note_does_not_follow(self):
        from yvsai.core.harness import turn_end_nudge

        claim = dict(goal=_Goal(), text="All done — it works.")
        first = turn_end_nudge(_end(**claim))
        self.assertEqual(first.kind, "close")
        after = turn_end_nudge(_end(spent=frozenset({"close"}), **claim))
        self.assertTrue(after is None or after.kind != "goal", after)

    def test_and_silences_nothing_after_it(self):
        from yvsai.core.harness import turn_end_nudge

        got = turn_end_nudge(
            _end(
                spent=frozenset({"close"}),
                todo_open=("a",),
                edited_code=True,
                wrote_any=True,
            )
        )
        self.assertIsNotNone(got)
        self.assertEqual(got.kind, "verify")


class HarnessSaysToClose(unittest.TestCase):
    """The note at the end is the program catching a miss; the rule is in the
    one place every request carries."""

    def test_the_planning_bullet_says_close_before_the_turn_ends(self):
        from tests.test_planning_guidance import _bullet
        from yvsai.core.params import HARNESS

        low = " ".join(_bullet(HARNESS, "Planning.").split()).lower()
        self.assertIn("before your answer ends a turn", low)
        self.assertIn("with its evidence", low)
        self.assertIn("stays open", low)

    def test_and_an_earlier_tasks_goal_is_not_worked_under(self):
        from tests.test_planning_guidance import _bullet
        from yvsai.core.params import HARNESS

        low = " ".join(_bullet(HARNESS, "Planning.").split()).lower()
        self.assertIn("earlier task", low)


class _Script(BaseHTTPRequestHandler):
    """One scripted reply per request: a call, or text."""

    script: list = []
    calls = 0
    bodies: list = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Script.bodies.append(body.decode("utf-8", "replace"))
        i = _Script.calls
        _Script.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        step = _Script.script[i] if i < len(_Script.script) else "Here it is."
        if isinstance(step, str):
            self.wfile.write(_answer(step))
        else:
            self.wfile.write(_named(step[0], step[1], i))

    def log_message(self, *a):
        """Silence."""


OPEN = {
    "items": [
        {"text": "edit the parser", "state": "done"},
        {"text": "run the tests", "state": "doing"},
    ]
}
CLOSED = {
    "items": [
        {"text": "edit the parser", "state": "done"},
        {"text": "run the tests", "state": "done"},
    ]
}


class ARealTurn(_Turn):
    def play(self, script, goal=False, child=False, loop=False, s=None):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.goal import GOAL_TOOLS, GoalTool
        from yvsai.tools.registry import registry
        from yvsai.tools.todo import TodoTool

        if s is None:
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
            self.addCleanup(
                setattr, permissions.approvals, "session_yolo", was
            )
            permissions.approvals.session_yolo = True
            srv = ThreadingHTTPServer(("127.0.0.1", 0), _Script)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            s = Session()
            s.client = ChatClient(
                f"http://127.0.0.1:{srv.server_address[1]}/v1"
            )
            s.srv.state.running = True
            s._session_id = 7
            GoalTool.scope_hook = staticmethod(lambda: s._goal_scope())
            GoalTool.session_hook = staticmethod(lambda: s)
            registry.add_tool(TodoTool(s.todo))
            if child:
                s._is_child = True
            if loop:
                s.loop.active = True
            if goal:
                self.goals.set_goal(s._goal_scope(), "ship the parser")
        _Script.script, _Script.calls, _Script.bodies = list(script), 0, []
        s._send("do the task")
        return s

    def closes(self):
        return [
            kw
            for k, kw in self.traced
            if k == "nudge" and (kw.get("kind_") or kw.get("kind")) == "close"
        ]

    def test_an_open_item_at_the_end_is_asked_about_once(self):
        s = self.play(
            [("todo", OPEN), ("compute", {"expression": "1+1"}), "Done it."]
        )
        self.assertEqual(len(self.closes()), 1, self.traced)
        # Held for the next message, not asked now and not in history.
        self.assertIn('kind="close"', s._nudge_held)
        self.assertIn("run the tests", s._nudge_held)
        self.assertFalse(
            [
                m
                for m in s.history
                if isinstance(m.content, str) and 'kind="close"' in m.content
            ]
        )

    def test_the_answer_is_not_set_aside_under_the_bookkeeping(self):
        from yvsai.ui import render

        folded = []
        real = render.set_aside
        self.addCleanup(setattr, render, "set_aside", real)
        render.set_aside = lambda *a, **kw: folded.append(a) or False
        self.play([("todo", OPEN), "Done it.", ("todo", CLOSED), "Closed."])
        self.assertEqual(len(self.closes()), 1)
        self.assertEqual(folded, [])

    def test_closed_at_the_next_message_it_is_not_asked_again(self):
        s = self.play([("todo", OPEN), "Done it."])
        self.assertEqual(len(self.closes()), 1, self.traced)
        # The next message carries the note, and the model closes
        # there.
        self.play([("todo", CLOSED), "Closed the list."], s=s)
        self.assertIn('kind=\\"close\\"', _Script.bodies[0])
        self.assertIn('kind=\\"held\\"', _Script.bodies[0])
        self.assertEqual(len(self.closes()), 1, self.traced)
        self.assertEqual(s.todo.open_items(), [])

    def test_an_open_goal_is_asked_about(self):
        self.play([("compute", {"expression": "1+1"}), "Done it."], goal=True)
        self.assertEqual(len(self.closes()), 1, self.traced)
        self.assertIn("ship the parser", _Script.bodies[-1])

    def test_a_turn_with_everything_closed_asks_nothing(self):
        self.play([("todo", CLOSED), "Done it."])
        self.assertEqual(self.closes(), [])

    def test_a_turn_that_made_no_call_asks_nothing(self):
        self.play(["Hello."], goal=True)
        self.assertEqual(self.closes(), [])

    def test_never_in_a_child(self):
        # A child has its own done pushback (`child.py`), and its todo
        # and its brief are its parent's to read in the report.
        self.play([("todo", OPEN), "Done it."], child=True)
        self.assertEqual(self.closes(), [])

    def test_never_in_a_loop_step(self):
        # A loop's goal is the loop's: the step ends with it open and
        # the next step carries it on, and a smart loop's checker gates
        # done.
        self.play([("todo", OPEN), "Done it."], loop=True)
        self.assertEqual(self.closes(), [])

    def test_left_open_with_a_reason_it_is_not_asked_again_next_turn(self):
        s = self.play([("todo", OPEN), "Done it.", "It stays open: no node."])
        self.assertEqual(len(self.closes()), 1)
        self.traced.clear()
        self.play([("compute", {"expression": "1+1"}), "Done again."], s=s)
        self.assertEqual(self.closes(), [], self.traced)

    def test_but_something_newly_open_is(self):
        s = self.play([("todo", OPEN), "Done it.", "It stays open: no node."])
        self.traced.clear()
        more = {"items": OPEN["items"] + [{"text": "add sound"}]}
        self.play([("todo", more), "Done again."], s=s)
        self.assertEqual(len(self.closes()), 1, self.traced)


class WhatATaskTaughtIsAskedForWhereItEnds(ARealTurn):
    """The learning ask at the two moments a task ends: the round after the
    goal tool closed the goal, and the close-out."""

    def learned(self):
        return [
            kw
            for k, kw in self.traced
            if k == "nudge" and "learn_close" in (kw.get("kinds") or [])
        ]

    def test_the_round_after_the_goal_closes_asks_once(self):
        self.play(
            [
                ("compute", {"expression": "1+1"}),
                ("goal", {"done": True, "evidence": "1+1 is 2"}),
                ("compute", {"expression": "2+2"}),
                "Done.",
            ],
            goal=True,
        )
        self.assertEqual(len(self.learned()), 1, self.traced)
        # On the request after the close, and on no other.
        asked = [b for b in _Script.bodies if 'kind=\\"learning\\"' in b]
        self.assertEqual(len(asked), 1)
        # The goal call is the last call this request carries.
        last = asked[0].rindex('"function": {"name": ')
        self.assertTrue(
            asked[0][last:].startswith('"function": {"name": "goal"'),
            asked[0][last : last + 60],
        )

    def test_not_after_a_page_was_written(self):
        self.play(
            [
                (
                    "memory_write",
                    {"name": "x", "kind": "project", "body": "b"},
                ),
                ("goal", {"done": True, "evidence": "1+1 is 2"}),
                "Done.",
            ],
            goal=True,
        )
        self.assertEqual(self.learned(), [])

    def test_the_close_out_of_a_working_turn_asks_for_it(self):
        self.s = self.play(
            [
                ("todo", OPEN),
                ("compute", {"expression": "1+1"}),
                ("compute", {"expression": "2+2"}),
                "Done it.",
            ]
        )
        self.assertEqual(len(self.closes()), 1)
        self.assertIn("memory_write", self.s._nudge_held)

    def test_but_not_of_a_turn_of_a_call_or_two(self):
        s = self.play([("todo", OPEN), "Done it."])
        self.assertEqual(len(self.closes()), 1)
        self.assertIn('kind="close"', s._nudge_held)
        self.assertNotIn("memory_write", s._nudge_held)


class AGoalLeftOpenIsNamedAtTheNextTask(ARealTurn):
    """Session 33 again: the /init turn's goal was open when "thx now improve
    the game more" arrived, and the turn worked on the game under it."""

    def start(self, by="model", child=False, voice=None, append=True):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.goal import GOAL_TOOLS, GoalTool
        from yvsai.tools.registry import registry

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
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Script)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._session_id = 7
        s._is_child = child
        self.goals.set_goal(s._goal_scope(), "write AGENTS.md", by=by)
        self.s = s
        return s

    def turn(self, text="thx now improve the game more", **kw):
        _Script.script, _Script.calls, _Script.bodies = ["Sure."], 0, []
        self.s._send(text, **kw)
        return _Script.bodies[0] if _Script.bodies else ""

    def named(self):
        return [
            kw
            for k, kw in self.traced
            if k == "nudge" and "goal_left" in (kw.get("kinds") or [])
        ]

    def test_a_goal_the_model_left_open_is_named_at_the_next_message(self):
        self.start()
        body = self.turn()
        self.assertIn('kind=\\"goal_left\\"', body)
        self.assertIn("write AGENTS.md", body)
        self.assertEqual(len(self.named()), 1)

    def test_with_both_moves_and_none_the_tool_refuses(self):
        self.start()
        body = self.turn()
        # The note alone: the plan block above it says "do not clear
        # it".
        at = body.index("goal_left")
        body = body[at : body.index("</system_note", at)]
        self.assertIn("mark it done", body)
        self.assertIn("set the goal for this work over it", body)
        self.assertIn("carry on", body)
        self.assertNotIn("clear it", body)

    def test_once_a_goal(self):
        self.start()
        self.turn()
        self.traced.clear()
        body = self.turn("go on")
        self.assertNotIn("goal_left", body)
        self.assertEqual(self.named(), [])

    def test_a_goal_the_user_set_is_theirs(self):
        # Set with /goal, it is the user's own aim, on the side column
        # in front of them; replacing it is not the model's suggestion
        # to make.
        self.start(by="user")
        self.assertNotIn("goal_left", self.turn())

    def test_never_in_a_child(self):
        self.start(child=True)
        self.assertNotIn("goal_left", self.turn())

    def test_not_on_a_wake(self):
        self.start()
        self.assertNotIn("goal_left", self.turn(append=False))


if __name__ == "__main__":
    unittest.main()
