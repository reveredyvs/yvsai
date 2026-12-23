"""What happens to a turn the harness talked it out of."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _answer(text: str) -> bytes:
    return _sse(
        [
            {"choices": [{"delta": {"content": text}, "index": 0}]},
            {
                "choices": [
                    {"delta": {}, "finish_reason": "stop", "index": 0}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1},
            },
        ]
    )


def _call(expr: str = "2+2") -> bytes:
    """One tool call."""
    return _sse(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c_1",
                                    "function": {
                                        "name": "compute",
                                        "arguments": (
                                            '{"expression": "' + expr + '"}'
                                        ),
                                    },
                                }
                            ]
                        },
                        "index": 0,
                    }
                ]
            },
            {
                "choices": [
                    {"delta": {}, "finish_reason": "tool_calls", "index": 0}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1},
            },
        ]
    )


class _ClaimsDone(BaseHTTPRequestHandler):
    """Works, signs off, and backs down when the harness pushes."""

    calls = 0

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _ClaimsDone.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _ClaimsDone.calls == 1:
            self.wfile.write(_call())
        elif _ClaimsDone.calls == 2:
            self.wfile.write(_answer("All done. The fog rule is fixed."))
        else:
            self.wfile.write(_answer("Not done — I ran no test. Carrying on."))

    def log_message(self, *a):
        """Silence."""


class _Turn(unittest.TestCase):
    """One real turn against a stub, with a goal open and a claim of done."""

    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _ClaimsDone)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        import importlib

        from yvsai import paths
        from yvsai.ui import render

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

        from yvsai.store import goals

        importlib.reload(goals)
        self.goals = goals

        # No nightly pass during these turns.
        from yvsai.core.dream import run as _dream_run

        self.addCleanup(
            setattr, _dream_run, "maybe_dream", _dream_run.maybe_dream
        )
        _dream_run.maybe_dream = lambda app: None

        _ClaimsDone.calls = 0
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)

        self.traced: list[tuple] = []
        from yvsai.core import trace

        was = trace.event
        self.addCleanup(setattr, trace, "event", was)
        # `_kind` with the underscore: the real signature is
        # `event(_kind, **fields)` precisely so a field CALLED kind
        # does not collide with it.
        trace.event = lambda _kind, **kw: self.traced.append((_kind, kw))

    def run_turn(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        # `Session()` registers nothing. Without this the stub's call
        # comes back "no tool named 'compute'". Restored after, because
        # the registry is process-wide.
        before = dict(registry.tools)
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        # The row first, then the goal. `session_scope` keys on the
        # database id and `_remember_turn` creates it lazily inside the
        # turn.
        s._session_id = 7
        self.goals.set_goal(s._goal_scope(), "fix the fog rule")
        s._send("fix the fog rule")
        return s


class TheAnswerIsLeftStanding(_Turn):
    """There is no correction now, so there is nothing for a note in history to
    explain."""

    def test_no_note_is_put_into_history(self):
        s = self.run_turn()
        notes = [
            m
            for m in s.history
            if m.role == "user"
            and isinstance(m.content, str)
            and m.content.lstrip().startswith("<system_note_")
        ]
        self.assertEqual(notes, [])

    def test_and_so_no_two_assistant_turns_run_together(self):
        """The shape `repair_history()` does not cover and no provider is
        promised to accept."""
        s = self.run_turn()
        roles = [m.role for m in s.history]
        self.assertNotIn(
            ("assistant", "assistant"),
            list(zip(roles, roles[1:], strict=False)),
            f"consecutive assistants in {roles}",
        )

    def test_history_ends_on_the_claim(self):
        s = self.run_turn()
        self.assertEqual(s.history[-1].role, "assistant")
        self.assertIn("All done", s.history[-1].content)

    def test_the_note_is_held_for_the_next_message(self):
        s = self.run_turn()
        self.assertTrue(s._nudge_held.lstrip().startswith("<system_note_"))


class ItIsNotSomewhereToGoBackTo(_Turn):
    """A note in history is a user-role message, and /rewind numbers those."""

    def test_a_nudge_adds_no_rewind_point(self):
        from yvsai.core import rewind

        s = self.run_turn()
        typed = [p for p in rewind.points(s.history)]
        self.assertEqual(len(typed), 1, [p.text[:40] for p in typed])


class _Grinds(BaseHTTPRequestHandler):
    """Calls a tool on every request until told otherwise, then answers."""

    calls = 0
    grind = 6

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Grinds.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if _Grinds.calls <= _Grinds.grind:
            # A DIFFERENT expression each round.
            self.wfile.write(_call(f"2+{_Grinds.calls}"))
        else:
            self.wfile.write(_answer("Here is what I found."))

    def log_message(self, *a):
        """Silence."""


class TheMidRoundNudgesAreTracedToo(_Turn):
    """The half of the instrumentation that decides the removals."""

    def grind_a_turn(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Grinds)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        _Grinds.calls = 0
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._session_id = 7
        s.todo.write([{"text": "read the parser", "state": "doing"}])
        s._send("read the parser")
        return s

    def test_a_mid_round_nudge_writes_an_event(self):
        self.grind_a_turn()
        self.assertIn("nudge", [k for k, _ in self.traced])

    def test_it_names_which_notes_rode_that_round(self):
        """Plural, because several can land on one tool result."""
        self.grind_a_turn()
        ev = next(
            kw for k, kw in self.traced if k == "nudge" and kw.get("kinds")
        )
        self.assertIn("todo", ev["kinds"])


def _named(name: str, args: dict, n: int) -> bytes:
    import json as _json

    return _sse(
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": f"c_{n}",
                                    "function": {
                                        "name": name,
                                        "arguments": _json.dumps(args),
                                    },
                                }
                            ]
                        },
                        "index": 0,
                    }
                ]
            },
            {
                "choices": [
                    {"delta": {}, "finish_reason": "tool_calls", "index": 0}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1},
            },
        ]
    )


class _Plays(BaseHTTPRequestHandler):
    """Plays one scripted call per request, then answers every request."""

    script: list = []
    calls = 0

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        i = _Plays.calls
        _Plays.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if i < len(_Plays.script):
            name, args = _Plays.script[i]
            self.wfile.write(_named(name, args, i))
        else:
            # Not a claim of being done, which the goal chain
            # answers first and which silences the rest of the turn
            # by design.
            self.wfile.write(_answer("Here is what I found."))

    def log_message(self, *a):
        """Silence."""


class TheMomentsRideARealTurn(_Turn):
    def play(self, script):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools import permissions
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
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
        s._send("do the task")
        return s

    def kinds(self):
        out = []
        for k, kw in self.traced:
            if k == "nudge":
                out += list(kw.get("kinds") or [kw.get("kind")])
        return out

    def test_an_edit_before_any_read_is_said_once(self):
        f = os.path.join(self.tmp.name, "a.txt")
        self.play(
            [
                ("write_file", {"path": f, "content": "x"}),
                ("compute", {"expression": "1+1"}),
                ("compute", {"expression": "1+2"}),
            ]
        )
        self.assertEqual(self.kinds().count("orient"), 1, self.traced)

    def test_reading_a_lot_names_a_subagent_and_a_little_does_not(self):
        from yvsai.core.harness import SPAWN_READS
        from yvsai.tools.agent import AgentSpawn
        from yvsai.tools.registry import registry

        registry.add_tool(AgentSpawn())
        few = [
            ("glob", {"pattern": f"*{i}", "path": self.tmp.name})
            for i in range(3)
        ]
        self.play(few)
        self.assertNotIn("subagent", self.kinds())
        many = [
            ("glob", {"pattern": f"*{i}", "path": self.tmp.name})
            for i in range(SPAWN_READS + 1)
        ]
        self.traced.clear()
        self.play(many)
        self.assertEqual(self.kinds().count("subagent"), 1, self.kinds())

    def test_a_turn_that_changed_files_asks_for_the_advisor_at_its_end(self):
        from yvsai.core.harness import ADVISOR_FILES

        script = [
            (
                "write_file",
                {
                    "path": os.path.join(self.tmp.name, f"f{i}.txt"),
                    "content": "x",
                },
            )
            for i in range(ADVISOR_FILES)
        ]
        self.play(script)
        said = " ".join(str(kw) for k, kw in self.traced)
        self.assertIn("advisor", said)


class NothingOnScreenChanged(_Turn):
    """This class held a `↺` row to the screen, for a harness that changed the
    answer a user was reading."""

    def test_no_marker_is_drawn(self):
        self.run_turn()
        self.assertNotIn("\u21ba", self.out.getvalue())

    def test_and_the_answer_is_still_there(self):
        self.run_turn()
        self.assertIn("All done", self.out.getvalue())


class ItIsTraced(_Turn):
    """The measurement that has to exist before any of these can be cut."""

    def test_a_nudge_writes_an_event(self):
        self.run_turn()
        kinds = [k for k, _ in self.traced]
        self.assertIn("nudge", kinds)

    def test_the_event_says_which_one_fired(self):
        self.run_turn()
        ev = next(kw for k, kw in self.traced if k == "nudge")
        self.assertTrue(ev.get("kind"), f"no kind in {ev}")

    def test_and_whether_the_answer_actually_changed(self):
        """The whole question."""
        self.run_turn()
        ev = next(kw for k, kw in self.traced if k == "nudge")
        self.assertIn("changed", ev)


class TheSecondTimeSaysSomethingElse(_Turn):
    """`same_result` graduates."""

    def two_turns(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        before = dict(registry.tools)
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.addCleanup(
            lambda: registry.tools.clear() or registry.tools.update(before)
        )
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._session_id = 7
        self.goals.set_goal(s._goal_scope(), "fix the fog rule")
        s._send("fix the fog rule")
        first = s._nudge_held
        _ClaimsDone.calls = 0  # the stub replays its responses
        s._send("and again")
        return [n for n in (first, s._nudge_held) if n]

    def test_the_second_note_is_not_the_first_one_again(self):
        notes = self.two_turns()
        self.assertEqual(len(notes), 2, notes)
        self.assertNotEqual(notes[0], notes[1])

    def test_and_it_names_how_many_turns_have_ended_this_way(self):
        self.assertIn("2", self.two_turns()[1])


class ACountIsConsecutiveOrItIsNothing(unittest.TestCase):
    def session(self):
        from yvsai.core.session import Session

        return Session()

    def test_a_kind_that_fired_again_keeps_its_count(self):
        s = self.session()
        s._nudge_run = {"verify": 2}
        s._nudge_fired = {"verify"}
        s._age_nudges()
        self.assertEqual(s._nudge_run.get("verify"), 2)

    def test_a_kind_that_stayed_quiet_starts_again(self):
        s = self.session()
        s._nudge_run = {"verify": 2}
        s._nudge_fired = set()
        s._age_nudges()
        self.assertNotIn("verify", s._nudge_run)

    def test_and_the_turn_is_cleared_for_the_next_one(self):
        s = self.session()
        s._nudge_fired = {"verify"}
        s._age_nudges()
        self.assertEqual(s._nudge_fired, set())


class TheEscalationStillSaysWhatToDo(unittest.TestCase):
    """The first note carries the goal; the replacement must not drop it."""

    def test_the_goal_escalation_names_the_goal(self):
        from yvsai.core.session import Session

        s = Session()
        self.assertIn(
            "fix the fog rule",
            s._renudge_reason("goal", "fix the fog rule"),
        )

    def test_a_self_describing_one_needs_no_referent(self):
        from yvsai.core.session import Session

        s = Session()
        self.assertEqual(
            s._renudge_reason("verify", ""),
            Session.RENUDGE_REASON["verify"],
        )


class ANewConversationStartsTheCountAgain(unittest.TestCase):
    """`/new` clears the Session in PLACE so anything left behind belongs to a
    conversation that no longer exists."""

    def test_the_run_does_not_survive_new(self):
        """Against `reset_for_new`, which is the function whose docstring makes
        the claim rather than against the flags by hand."""
        import types

        from yvsai.commands.session import reset_for_new
        from yvsai.core.session import Session

        s = Session()
        s.transcript = types.SimpleNamespace(clear=lambda: None)
        s._nudge_run = {"verify": 2}
        s._nudge_fired = {"verify"}
        reset_for_new(s)
        self.assertEqual(s._nudge_run, {})
        self.assertEqual(s._nudge_fired, set())


class FiveCopiesOfOneBlock(unittest.TestCase):
    """The re-ask is written out five times, twenty lines each."""

    def src(self) -> str:
        import inspect

        from yvsai.core.session import Session

        return "\n".join(
            ln
            for ln in inspect.getsource(Session._send).splitlines()
            if not ln.strip().startswith("#")
        )

    def test_the_note_is_held_by_one_helper(self):
        self.assertIn("_hold_nudge(", self.src())

    def test_and_the_turn_loop_no_longer_repeats_it(self):
        """`"answering"` is the label every copy passes to `_turn`."""
        self.assertLessEqual(
            self.src().count('"answering"'),
            1,
            "the re-ask is still written out more than once",
        )


class TheGoalBranchIsNotADeadTernary(unittest.TestCase):
    """`note = finished_note(...) if claims_finished(text) else
    open_goal_note(...)`, followed by a guard that re-tests
    `claims_finished(text)`."""

    def test_the_unreachable_arm_is_gone(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertNotIn("else goals.open_goal_note", src)


if __name__ == "__main__":
    unittest.main()
