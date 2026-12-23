"""After a spawn the turn may end, and a finished agent may be used again."""

from __future__ import annotations

import inspect
import io
import json
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from yvsai.core import agents, provenance
from yvsai.tools import agent as agent_tools
from yvsai.tools.agent import spawn_note


def _keep_registry(case: unittest.TestCase) -> None:
    """Put the shared registry back whole after the test: a real `_send` parks
    the kit, and a load moves names between the three sets."""
    from yvsai.tools.registry import registry

    was = (
        dict(registry.tools),
        dict(registry.parked),
        set(registry.unparked),
        registry.tools_enabled,
    )

    def restore():
        registry.tools.clear()
        registry.tools.update(was[0])
        registry.parked.clear()
        registry.parked.update(was[1])
        registry.unparked.clear()
        registry.unparked.update(was[2])
        registry.tools_enabled = was[3]

    case.addCleanup(restore)


def _plain(note: str) -> str:
    return provenance.unharness(note)


class TheTerminalMayEndItsTurn(unittest.TestCase):
    def setUp(self):
        self.n = _plain(spawn_note("scout", "a1b2", "look", after="terminal"))

    def test_it_says_a_report_starts_a_turn(self):
        self.assertIn("starts a turn of its own", self.n)

    def test_ending_the_turn_comes_before_the_wait(self):
        self.assertIn("end your turn", self.n)
        self.assertLess(
            self.n.index("end your turn"), self.n.index("subagent_wait")
        )

    def test_the_wait_is_for_a_step_that_needs_the_report(self):
        self.assertIn("only when your next step needs", self.n)

    def test_work_that_does_not_need_it_is_offered(self):
        self.assertIn("does not need its report", self.n)

    def test_the_old_rules_stand(self):
        self.assertIn("do not poll", self.n)
        self.assertIn("do not do the work you just delegated", self.n)


class AProcessNothingWakesIsToldToWait(unittest.TestCase):
    def test_an_agent_is_told_its_answer_is_its_report(self):
        n = _plain(spawn_note("scout", "a1b2", "look", after="agent"))
        self.assertIn("your answer is your report", n)
        self.assertIn("subagent_wait", n)
        self.assertNotIn("end your turn", n)

    def test_a_run_is_told_it_ends_with_its_answer(self):
        n = _plain(spawn_note("scout", "a1b2", "look", after="run"))
        self.assertIn("ends with your answer", n)
        self.assertIn("subagent_wait", n)
        self.assertNotIn("end your turn", n)

    def test_every_kind_keeps_the_head_the_row_reads(self):
        for after in ("terminal", "agent", "run"):
            with self.subTest(after=after):
                n = _plain(spawn_note("scout", "a1b2", "look", after=after))
                self.assertTrue(
                    n.startswith("agent 'scout' (a1b2) started on:")
                )


class WhichProcessThisIs(unittest.TestCase):
    def setUp(self):
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )

    def test_nothing_installed_is_a_run(self):
        agent_tools.REPORT_STARTS_TURN = False
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            self.assertEqual(agent_tools.after_spawn(), "run")

    def test_the_terminal_says_so(self):
        agent_tools.REPORT_STARTS_TURN = True
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            self.assertEqual(agent_tools.after_spawn(), "terminal")

    def test_a_child_is_an_agent_whatever_the_flag(self):
        agent_tools.REPORT_STARTS_TURN = True
        with unittest.mock.patch.object(agents, "is_child", lambda: True):
            self.assertEqual(agent_tools.after_spawn(), "agent")

    def test_only_the_terminals_run_installs_it(self):
        from yvsai.app import Repl

        self.assertIn("REPORT_STARTS_TURN = True", inspect.getsource(Repl.run))


class APromiseToReadTheReportIsNotReasked(unittest.TestCase):
    """ "I'll check its report when it arrives" matches the say-not-do detector,
    and re-asked to act now its one act would be the wait."""

    def setUp(self):
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )
        me = agents.Spec(id="root0", goal="", parent="")
        p = unittest.mock.patch.object(agents, "me", lambda: me)
        p.start()
        self.addCleanup(p.stop)

    def wake(self, *, terminal, child, working):
        agent_tools.REPORT_STARTS_TURN = terminal
        with (
            unittest.mock.patch.object(agents, "is_child", lambda: child),
            unittest.mock.patch.object(
                agents, "tree_working", lambda root: working
            ),
        ):
            return agent_tools.report_will_wake()

    def test_a_terminal_with_an_agent_working(self):
        self.assertTrue(self.wake(terminal=True, child=False, working=1))

    def test_nothing_working_is_an_ordinary_promise(self):
        self.assertFalse(self.wake(terminal=True, child=False, working=0))

    def test_a_child_or_a_run_still_has_to_wait(self):
        self.assertFalse(self.wake(terminal=True, child=True, working=1))
        self.assertFalse(self.wake(terminal=False, child=False, working=1))

    def test_the_detector_does_read_it_as_a_promise(self):
        # The control: without the guard this reply is re-asked.
        from yvsai.core.harness import promises_action

        self.assertTrue(
            promises_action("I'll check its report when the agent finishes.")
        )

    def test_the_guard_is_asked_after_the_promise(self):
        from yvsai.core import session

        src = inspect.getsource(session.Session)
        at = src.index('self.settings.get("saynotdo_nudge", True)')
        block = src[at : at + 300]
        self.assertLess(
            block.index("no_action_note("), block.index("_report_will_wake()")
        )


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _says(text: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3},
        },
    ]


PROMISE = "Started it. I'll check its report when the agent finishes."


class AThroughATurn(unittest.TestCase):
    """A real `Session._send` against a stub, the promise as the reply:
    re-asked where nothing will wake the session, left to end the turn where a
    working agent's report will."""

    def run_turn(self, *, terminal: bool, working: int) -> list[str]:
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import render

        seen: list[str] = []

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length")))
                msgs = (json.loads(raw or b"{}").get("messages")) or []
                last = json.dumps(msgs[-1]) if msgs else ""
                seen.append(
                    "reask" if 'kind=\\"no_action\\"' in last else "first"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(_sse(_says(PROMISE)))

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        prev = render._sink
        render.set_sink(io.StringIO())
        self.addCleanup(render.set_sink, prev)
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )
        agent_tools.REPORT_STARTS_TURN = terminal
        me = agents.Spec(id="root0", goal="", parent="")
        for name, value in (
            ("me", lambda: me),
            ("is_child", lambda: False),
            ("tree_working", lambda root: working),
        ):
            p = unittest.mock.patch.object(agents, name, value)
            p.start()
            self.addCleanup(p.stop)

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._send("audit the glyphs with a subagent")
        return seen

    def test_a_terminal_with_an_agent_working_ends_the_turn(self):
        self.assertEqual(self.run_turn(terminal=True, working=1), ["first"])

    def test_the_control_with_nothing_working_it_is_reasked(self):
        self.assertEqual(
            self.run_turn(terminal=True, working=0), ["first", "reask"]
        )

    def test_and_where_nothing_wakes_the_session(self):
        self.assertEqual(
            self.run_turn(terminal=False, working=1), ["first", "reask"]
        )


class AReadyAgentIsOffered(unittest.TestCase):
    def row(self, then: str, name_id: str = "a1") -> dict:
        return {"from": name_id, "text": "done", "meta": {"then": then}}

    def test_a_waiting_report_names_both_moves(self):
        n = _plain(agents.ready_note([self.row("waiting")]))
        self.assertIn("subagent_message", n)
        self.assertIn("spawn a fresh", n)
        self.assertIn("what it read", n)

    def test_it_is_not_worded_as_cleanup(self):
        n = _plain(agents.ready_note([self.row("waiting")]))
        self.assertIn("costs nothing", n)

    def test_it_says_a_finish_is_not_a_kill(self):
        n = _plain(agents.ready_note([self.row("waiting")]))
        self.assertIn("not a kill", n)
        self.assertIn("subagent_finish", n)
        self.assertNotIn("cannot end itself", n)

    def test_the_note_loads_the_tool_it_names(self):
        from yvsai.tools.registry import registry

        name = "subagent_finish"
        was = (
            registry.tools.pop(name, None),
            registry.parked.pop(name, None),
            name in registry.unparked,
        )

        def restore():
            registry.tools.pop(name, None)
            registry.parked.pop(name, None)
            registry.unparked.discard(name)
            if was[0] is not None:
                registry.tools[name] = was[0]
            if was[1] is not None:
                registry.parked[name] = was[1]
            if was[2]:
                registry.unparked.add(name)

        self.addCleanup(restore)
        registry.parked[name] = agent_tools.AgentFinish()
        agents.ready_note([self.row("waiting")])
        self.assertIn("subagent_finish", registry.tools)
        self.assertNotIn("subagent_finish", registry.parked)

    def test_the_finish_tool_says_it_is_not_a_kill(self):
        d = agent_tools.AgentFinish.description
        self.assertIn("not a kill", d)
        self.assertIn("no wake", d)
        self.assertNotIn("cannot end itself", d)

    def test_an_agent_holding_a_screen_or_a_server_is_not_free(self):
        # Those wait in their process, so finishing one frees
        # something.
        spec = agents.Spec(id="a1", goal="", name="looker", screen=True)
        with unittest.mock.patch.object(agents, "read_spec", lambda i: spec):
            n = _plain(agents.ready_note([self.row("waiting")]))
        self.assertNotIn("costs nothing", n)
        self.assertIn("'looker'", n)
        self.assertIn("keeps its process", n)

    def test_said_once_for_several(self):
        n = agents.ready_note(
            [self.row("waiting", "a1"), self.row("waiting", "a2")]
        )
        self.assertEqual(_plain(n).count("subagent_message"), 1)

    def test_a_blocked_or_ended_report_offers_nothing(self):
        self.assertEqual(agents.ready_note([self.row("")]), "")
        self.assertEqual(agents.ready_note([]), "")

    def test_the_drain_and_the_wait_both_say_it(self):
        from yvsai.core import parent

        self.assertIn("ready_note", inspect.getsource(parent))
        self.assertIn("ready_note", inspect.getsource(agent_tools.AgentWait))


class AnAgentEndsItselfWhenItsParentAsks(unittest.TestCase):
    """`agent_finish` is it, and it is refused unless the agent's own parent
    spoke in the turn it is called in."""

    def setUp(self):
        self.parent = agents.create(goal="the main conversation", depth=0)
        self.kid = agents.create(goal="g", parent=self.parent.id, depth=1)
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(self.kid)
        agents.forget_parent(self.kid.id)
        self.addCleanup(agents.forget_parent, self.kid.id)
        p = unittest.mock.patch.object(agents, "is_child", lambda: True)
        p.start()
        self.addCleanup(p.stop)

    def finish(self) -> str:
        return str(agent_tools.AgentDone().run())

    def asked(self) -> bool:
        return bool(agents.read_status(self.kid.id).get("finish"))

    def test_unasked_it_is_refused(self):
        self.assertTrue(self.finish().startswith("error"))
        self.assertFalse(self.asked())

    def test_asked_by_its_parent_it_ends_after_its_reply(self):
        agents.heard(self.kid.id, [{"from": self.parent.id, "text": "x"}])
        out = _plain(self.finish())
        self.assertFalse(out.startswith("error"), out)
        self.assertIn("last report", out)
        self.assertTrue(self.asked())

    def test_somebody_elses_word_is_not_its_parents(self):
        agents.heard(self.kid.id, [{"from": "a-sibling", "text": "finish"}])
        self.assertTrue(self.finish().startswith("error"))
        self.assertFalse(self.asked())

    def test_the_ask_is_for_the_turn_it_came_in(self):
        agents.heard(self.kid.id, [{"from": self.parent.id, "text": "x"}])
        agents.forget_parent(self.kid.id)
        self.assertTrue(self.finish().startswith("error"))

    def test_outside_a_subagent_it_ends_nothing(self):
        # ask_finish reaches every agent below, so called from a
        # terminal it would finish the whole tree.
        agents.set_self(self.parent)
        agents.heard(self.parent.id, [{"from": "x", "text": "y"}])
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            self.assertTrue(self.finish().startswith("error"))
        self.assertFalse(self.asked())
        self.assertFalse(agents.read_status(self.parent.id).get("finish"))

    def test_a_reader_and_plan_mode_let_it_run(self):
        from yvsai.tools import permissions as P

        tool = agent_tools.AgentDone()
        self.assertFalse(P.acts(tool.name, tool))
        self.assertIsNone(P.plan_refusal(tool.name, tool))

    def test_only_a_subagent_is_offered_it(self):
        from yvsai.core import child

        for depth in (0, 1, 2):
            names = [t.name for t in agent_tools.agent_tools(depth)]
            self.assertNotIn("agent_finish", names)
        self.assertIn("AgentDone()", inspect.getsource(child._register))

    def test_hearing_the_parent_loads_it(self):
        from yvsai.tools.registry import registry

        name = "agent_finish"
        _keep_registry(self)
        registry.tools.pop(name, None)
        registry.parked[name] = agent_tools.AgentDone()
        agents.heard(self.kid.id, [{"from": "a-sibling", "text": "x"}])
        self.assertNotIn(name, registry.tools)
        agents.heard(self.kid.id, [{"from": self.parent.id, "text": "x"}])
        self.assertIn(name, registry.tools)


class AFinishingAgentTakesNoMessage(unittest.TestCase):
    def test_it_is_refused_in_words(self):
        root = agents.create(goal="the main conversation", depth=0)
        kid = agents.create(goal="g", parent=root.id, depth=1)
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(root)
        agents.write_status(kid.id, state="working", finish=True)
        out = str(agent_tools.AgentMessage().run(to=kid.id, text="one more"))
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("finishing", out)
        self.assertFalse(agents.has_message(kid.id))

    def test_the_brief_says_not_to_finish_unasked(self):
        from yvsai.core.child import child_preamble

        spec = agents.create(goal="g", parent="p0", depth=1)
        brief = " ".join(child_preamble(spec).split())
        self.assertIn(
            "agent_finish only when the agent that started you", brief
        )


class AMessageSaysWhereItsReplyGoes(unittest.TestCase):
    """The same session: six messages came back "delivered", and the model ran
    `sleep 8`, a status and `sleep 15` until Esc."""

    def note(self, terminal: bool) -> str:
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )
        agent_tools.REPORT_STARTS_TURN = terminal
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            return _plain(agent_tools.delivered_note("a1", own_child=True))

    def test_in_a_terminal_it_says_end_the_turn(self):
        n = self.note(True)
        self.assertIn("delivered to a1", n)
        self.assertIn("end your turn", n)
        self.assertIn("starts a turn of its own", n)

    def test_elsewhere_it_names_the_wait(self):
        n = self.note(False)
        self.assertIn("subagent_wait", n)
        self.assertNotIn("end your turn", n)

    def test_to_its_parent_a_child_is_told_the_reply_comes_to_it(self):
        # subagent_wait waits on one's own children, and a floor agent
        # does not hold it: a message up the tree names neither.
        with unittest.mock.patch.object(agents, "is_child", lambda: True):
            n = _plain(agent_tools.delivered_note("p0", own_child=False))
        self.assertIn("comes to you as a message", n)
        self.assertNotIn("subagent_wait", n)
        self.assertNotIn("end your turn", n)

    def test_a_woken_child_keeps_the_terminals_watcher_up(self):
        # "Its reply starts a turn of its own" holds only while the
        # watcher runs, and it runs while `tree_working` counts
        root = agents.create(goal="the main conversation", depth=0)
        kid = agents.create(goal="g", parent=root.id, depth=1)
        agents.write_status(kid.id, state="waiting", saved=True)
        self.assertEqual(agents.tree_working(root.id), 0)
        with unittest.mock.patch.object(agents, "launch", lambda *a, **k: 0):
            agents.send_any(root.id, kid.id, "one more thing")
        self.assertEqual(agents.tree_working(root.id), 1)

    def test_a_finish_at_work_says_the_same(self):
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )
        agent_tools.REPORT_STARTS_TURN = True
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            n = _plain(agent_tools.reply_comes("that report"))
        self.assertIn("that report starts a turn of its own", n)

    def test_the_message_tool_says_a_message_can_end_one(self):
        d = agent_tools.AgentMessage.description
        self.assertIn("subagent_finish", d)
        self.assertIn("not a kill", d)


def _calls(name: str) -> list[dict]:
    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "type": "function",
                                "function": {"name": name, "arguments": "{}"},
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
            "usage": {"prompt_tokens": 9, "completion_tokens": 3},
        },
    ]


class AWaitingReportLoadsTheFinish(unittest.TestCase):
    """The parent's half, through a real `Session._send`: a report that says
    then="waiting" is drained at the round boundary, and the request after it
    carries the note and `subagent_finish` in its tools."""

    def test_the_next_request_holds_the_tool(self):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import registry
        from yvsai.ui import render

        bodies: list[dict] = []

        class _H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length")))
                bodies.append(json.loads(raw or b"{}"))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                first = len(bodies) == 1
                self.wfile.write(
                    _sse(_calls("no_such_tool") if first else _says("ok"))
                )

            def log_message(self, *a):
                """Silence."""

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        prev = render._sink
        render.set_sink(io.StringIO())
        self.addCleanup(render.set_sink, prev)

        name = "subagent_finish"
        _keep_registry(self)
        registry.tools.pop(name, None)
        registry.unparked.discard(name)
        registry.parked[name] = agent_tools.AgentFinish()
        registry.tools_enabled = True

        root = agents.create(goal="the main conversation", depth=0)
        kid = agents.create(goal="count", parent=root.id, depth=1)
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(root)
        agents.send(kid.id, root.id, "counted three", meta={"then": "waiting"})
        p = unittest.mock.patch.object(Session, "_count_agents", lambda s: 1)
        p.start()
        self.addCleanup(p.stop)

        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._send("count the parsers with a subagent")
        # A phrase only the note has: "not a kill" is in two tools'
        # descriptions as well, and matched the first request.
        after = [
            b
            for b in bodies
            if "what it read still loaded" in json.dumps(b.get("messages"))
        ]
        self.assertTrue(after, [json.dumps(b)[-400:] for b in bodies])
        tools = [t["function"]["name"] for t in after[0].get("tools") or []]
        self.assertIn(name, tools)


class TheDescriptions(unittest.TestCase):
    def test_the_spawn_tool_no_longer_says_wait_for_the_report(self):
        d = agent_tools.AgentSpawn.description
        self.assertNotIn("wait for the report", d)
        self.assertIn("do not do its work yourself", d)

    def test_a_wait_that_ends_early_offers_the_turns_end(self):
        self.addCleanup(
            setattr,
            agent_tools,
            "REPORT_STARTS_TURN",
            agent_tools.REPORT_STARTS_TURN,
        )
        agent_tools.REPORT_STARTS_TURN = True
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            n = _plain(agent_tools.still_running("the timeout passed", ["x"]))
        self.assertIn("end your turn", n)
        agent_tools.REPORT_STARTS_TURN = False
        with unittest.mock.patch.object(agents, "is_child", lambda: False):
            n = _plain(agent_tools.still_running("the timeout passed", ["x"]))
        self.assertNotIn("end your turn", n)
        self.assertIn("do not poll", n)

    def test_the_wait_tool_says_when(self):
        d = agent_tools.AgentWait.description
        self.assertIn("next step needs", d)

    def test_harness_says_the_spawn_result_decides(self):
        from yvsai.core.params import HARNESS

        self.assertIn("the spawn result says whether", HARNESS)
        self.assertIn("what it read", HARNESS)


if __name__ == "__main__":
    unittest.main()
