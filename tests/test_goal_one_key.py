"""Your goal and the model's goal are one goal."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _answer(text: str) -> bytes:
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": text}}]},
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        },
    ]
    return (
        b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        + b"data: [DONE]\n\n"
    )


class _Records(BaseHTTPRequestHandler):
    """Answers every request in one breath and keeps its system block."""

    systems: list[str] = []
    users: list[str] = []

    def do_POST(self):  # noqa: N802
        body = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
        )
        _Records.users.extend(
            m["content"] if isinstance(m.get("content"), str) else ""
            for m in body.get("messages", [])
            if m.get("role") == "user"
        )
        sys_msgs = [
            m.get("content")
            for m in body.get("messages", [])
            if m.get("role") == "system"
        ]
        _Records.systems.append(
            "\n".join(
                s if isinstance(s, str) else json.dumps(s) for s in sys_msgs
            )
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(_answer("ok"))

    def log_message(self, *a):
        """Silence."""


class _OneKey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Records)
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
        for var, value in (
            ("YVSAI_HOME", self.tmp.name),
            ("YVSAI_SCOPE", "/home/someone/snake"),
        ):
            prev = os.environ.get(var)
            os.environ[var] = value
            self.addCleanup(
                lambda v=var, p=prev: (
                    os.environ.__setitem__(v, p)
                    if p is not None
                    else os.environ.pop(v, None)
                )
            )
        importlib.reload(paths)
        from yvsai.store import goals

        importlib.reload(goals)
        self.goals = goals
        from yvsai.store import db as dbmod

        self.addCleanup(setattr, dbmod, "_db", dbmod._db)
        dbmod._db = None
        # No nightly pass: it is a model call through the same stub.
        from yvsai.core.dream import run as _dream_run

        self.addCleanup(
            setattr, _dream_run, "maybe_dream", _dream_run.maybe_dream
        )
        _dream_run.maybe_dream = lambda app: None
        _Records.systems = []
        _Records.users = []
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)

    def session(self, row=None):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.goal import GoalTool

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{self.port}/v1")
        s.srv.state.running = True
        s._session_uuid = "u-one-key"
        s._session_id = row
        was = GoalTool.__dict__.get("scope_hook")
        self.addCleanup(setattr, GoalTool, "scope_hook", was)
        GoalTool.scope_hook = staticmethod(lambda: s._goal_scope())
        return s

    def goal(self, s, arg: str):
        from yvsai.commands.goal import cmd_goal

        cmd_goal(s, arg)

    def tool(self, **kw):
        from yvsai.tools.goal import GoalTool

        return GoalTool().run(**kw)


class TheHarnessKeepsToItsOwnHome(_OneKey):
    def test_its_sessions_are_written_in_its_own_database(self):
        """`db()` is opened once per process, in the first home that asks, so
        this harness wrote its sessions into the suite's shared database."""
        from yvsai.store.db import db

        self.assertTrue(
            str(db().path).startswith(self.tmp.name), str(db().path)
        )


class AGoalYouSetReachesTheModel(_OneKey):
    def test_the_screenshot_the_first_message_carries_the_aim(self):
        """`/goal create snake game 3` at boot, then "hi"."""
        s = self.session()
        self.goal(s, "create snake game 3")
        s._send("hi")
        self.assertTrue(_Records.systems)
        self.assertIn("AIM: create snake game 3", _Records.systems[-1])

    def test_the_models_tool_reads_it(self):
        s = self.session(row=7)
        self.goal(s, "create snake game 3")
        self.assertIn("create snake game 3", self.tool())

    def test_it_is_under_the_conversations_key_and_no_other(self):
        s = self.session(row=7)
        self.goal(s, "create snake game 3")
        self.assertEqual(
            self.goals.current(s._goal_scope()).text, "create snake game 3"
        )
        self.assertIsNone(self.goals.current(s._scope))


class AGoalTheModelSetIsYoursToEnd(_OneKey):
    def model_sets_one(self, s):
        out = self.tool(
            goal="ship snake v3",
            route="write it, test it",
            proof="the tests pass",
            checks="python -m pytest",
        )
        self.assertIn("ship snake v3", out)

    def test_show_shows_it(self):
        s = self.session(row=7)
        self.model_sets_one(s)
        self.goal(s, "show")
        self.assertIn("ship snake v3", self.out.getvalue())

    def test_clear_ends_it(self):
        s = self.session(row=7)
        self.model_sets_one(s)
        self.goal(s, "clear")
        self.assertIsNone(self.goals.current(s._goal_scope()))
        self.assertIn("goal cleared", self.out.getvalue())

    def test_a_plan_verb_edits_it(self):
        s = self.session(row=7)
        self.model_sets_one(s)
        self.goal(s, "proof the snake moves")
        self.assertEqual(
            self.goals.current(s._goal_scope()).proof, "the snake moves"
        )

    def test_undo_puts_yours_back_over_the_models(self):
        s = self.session(row=7)
        self.goal(s, "create snake game 3")
        self.model_sets_one(s)
        self.goal(s, "undo")
        self.assertEqual(
            self.goals.current(s._goal_scope()).text, "create snake game 3"
        )


class KeepLandsWhereTheModelLooks(_OneKey):
    def test_a_goal_from_another_conversation_is_kept_into_this_one(self):
        other = self.goals.session_scope(3)
        self.goals.set_goal(other, "finish the snake", by="user")
        s = self.session(row=7)
        s._goal_offer = self.goals.carry_over(s._goal_scope())
        self.goal(s, "keep")
        self.assertEqual(
            self.goals.current(s._goal_scope()).text, "finish the snake"
        )
        self.assertIsNone(self.goals.current(other))

    def test_a_folder_keyed_goal_from_before_the_fix_is_kept_not_lost(self):
        """The rows `/goal` wrote under the folder's path are still on disk,
        offered at boot as any open goal here is."""
        s = self.session(row=7)
        self.goals.set_goal(s._scope, "create snake game 3", by="user")
        s._goal_offer = self.goals.carry_over(s._goal_scope())
        self.assertIsNotNone(s._goal_offer)
        self.goal(s, "keep")
        self.assertEqual(
            self.goals.current(s._goal_scope()).text, "create snake game 3"
        )


class SettingAGoalStartsWork(_OneKey):
    """`/goal <text>` wrote the goal and printed "goal set", and the model saw
    it only when the user next typed."""

    def woken(self, s):
        """A terminal: a screen, and a composer whose submits are kept."""
        got = []
        s._submit = lambda text, **kw: got.append((text, kw))
        s.screen = object()
        return got

    def drive(self, s, arg):
        """`/goal <arg>` in a terminal, then every turn it submitted, sent the
        way the terminal's worker sends it."""
        got = self.woken(s)
        self.goal(s, arg)
        s.screen = None
        for text, _kw in got:
            if text == "\x00jobs":
                s._send("", append=False)
            else:
                s._send(text)
        return got

    def test_a_new_aim_starts_one_turn(self):
        s = self.session(row=7)
        got = self.woken(s)
        self.goal(s, "create snake game 3")
        self.assertEqual(len(got), 1)

    def test_the_set_verb_does_too(self):
        s = self.session(row=7)
        got = self.woken(s)
        self.goal(s, "set create snake game 3")
        self.assertEqual(len(got), 1)

    def test_a_headless_session_is_not_woken(self):
        """No screen, no composer: the goal is read at its next send."""
        s = self.session(row=7)
        got = []
        s._submit = lambda text, **kw: got.append((text, kw))
        self.goal(s, "create snake game 3")
        self.assertEqual(got, [])

    def test_a_goal_shaped_like_a_command_is_never_run_as_one(self):
        """The composer's door reads a leading `/` as a command and a `!` as a
        shell; the aim never reaches it as a line to run."""
        s = self.session(row=7)
        got = self.woken(s)
        for aim in ("!rm -rf build", "/yolo on"):
            with self.subTest(aim=aim):
                got.clear()
                self.goal(s, aim)
                self.assertEqual(len(got), 1)
                self.assertFalse(got[0][0].startswith(("/", "!")))

    def test_editing_reading_or_ending_it_starts_nothing(self):
        s = self.session(row=7)
        self.goals.set_goal(s._goal_scope(), "create snake game 3")
        got = self.woken(s)
        for arg in (
            "proof the snake moves",
            "route write it then test it",
            "rule stdlib only",
            "checks python -m pytest",
            "risks curses on windows",
            "show",
            "",
            "undo",
            "clear",
            "keep",
            "drop",
        ):
            with self.subTest(arg=arg):
                self.goal(s, arg)
        self.assertEqual(got, [])

    def test_a_running_loop_is_not_woken_twice(self):
        """The loop's driver reads the goal on its next step; a second turn
        beside it would run two at once."""
        s = self.session(row=7)
        got = self.woken(s)
        s.loop.active = True
        self.addCleanup(setattr, s.loop, "active", False)
        self.goal(s, "create snake game 3")
        self.assertEqual(got, [])
        self.assertIn("loop", self.out.getvalue())

    def test_a_paused_loop_is_said_to_be_paused(self):
        """A paused loop is still active, and "picks it up on its next step" is
        untrue of a loop that is taking none."""
        s = self.session(row=7)
        got = self.woken(s)
        s.loop.active = True
        s.loop.paused = True
        self.addCleanup(setattr, s.loop, "active", False)
        self.addCleanup(setattr, s.loop, "paused", False)
        self.goal(s, "create snake game 3")
        self.assertEqual(got, [])
        self.assertIn("paused", self.out.getvalue())

    def test_the_turn_it_starts_carries_the_aim_and_the_words(self):
        """The real door: what it submits, sent, reaches the model with the
        plan block above it and the aim in the user's words."""
        s = self.session()
        self.drive(s, "create snake game 3")
        self.assertIn("AIM: create snake game 3", _Records.systems[-1])
        self.assertTrue(
            any("create snake game 3" in u for u in _Records.users)
        )

    def test_an_aim_worded_like_a_rule_is_not_saved_as_one(self):
        """The turn went through the composer's door as typed words, so the
        correction and preference capture read it: `/goal never commit without
        tests` became a durable feedback page."""
        s = self.session(row=7)
        caught = []
        s.propose_rule_from_text = lambda text, after="": caught.append(text)
        self.drive(s, "never commit without tests")
        self.assertEqual(caught, [])
        self.assertTrue(
            any("never commit without tests" in u for u in _Records.users)
        )


class ThePlanBlockAsksForTheRestOfTheFrame(_OneKey):
    """A goal the user set is an aim with nothing around it."""

    def test_an_aim_with_no_proof_asks_for_it(self):
        self.goals.set_goal("session/1", "create snake game 3", by="user")
        said = self.goals.block("session/1")
        self.assertIn("route, proof and checks", said)
        self.assertIn("without `goal`", said)

    def test_an_aim_with_its_frame_does_not(self):
        self.goals.set_goal("session/1", "create snake game 3", by="user")
        self.goals.set_plan(
            "session/1", route="r", proof="p", checks="python -m pytest"
        )
        self.assertNotIn(
            "route, proof and checks", self.goals.block("session/1")
        )


if __name__ == "__main__":
    unittest.main()
