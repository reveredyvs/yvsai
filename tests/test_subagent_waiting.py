"""A subagent waits for more work, and a message wakes it."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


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
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a = agents
        self.t = agent_tools
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0, parent_pid=os.getpid())
        agents.set_self(self.root)

    def kid(self, name="scout", parent=None, depth=1, **status):
        spec = self.a.create(
            goal=name,
            name=name,
            parent=(parent or self.root).id,
            depth=depth,
            parent_pid=os.getpid(),
        )
        if status:
            self.a.write_status(spec.id, **status)
        return spec


class TheStateIsReadOffTheKernel(_Home):
    def test_a_process_state_with_a_dead_pid_reads_died(self):
        for state in ("starting", "working", "idle", "blocked", "waiting"):
            with self.subTest(state=state):
                s = self.kid(state, state=state, pid=_dead_pid())
                self.assertEqual(self.a.read_status(s.id)["state"], "died")

    def test_a_saved_agent_has_no_process_on_purpose(self):
        s = self.kid(state="waiting", saved=True, pid=_dead_pid())
        st = self.a.read_status(s.id)
        self.assertEqual(st["state"], "waiting")
        self.assertTrue(self.a.asleep(st))

    def test_a_zombie_is_not_alive(self):
        import time

        p = subprocess.Popen(["true"])
        self.addCleanup(p.wait)
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                stat = Path(f"/proc/{p.pid}/stat").read_text()
            except OSError:
                break
            if stat.rsplit(")", 1)[1].split()[0] == "Z":
                break
            time.sleep(0.01)
        self.assertFalse(self.a._pid_alive(p.pid))
        self.assertTrue(self.a._pid_alive(os.getpid()))

    def test_with_no_proc_a_live_process_is_alive(self):
        """The state letter is asked of /proc, and a machine with none is not
        one where every process is dead (the advisor's review)."""
        self.addCleanup(setattr, self.a, "_PROC", self.a._PROC)
        self.a._PROC = Path(self.tmp.name) / "no-proc"
        self.assertTrue(self.a._pid_alive(os.getpid()))
        self.assertFalse(self.a._pid_alive(_dead_pid()))

    def test_a_live_process_keeps_its_state(self):
        s = self.kid(state="working", pid=os.getpid())
        self.assertEqual(self.a.read_status(s.id)["state"], "working")


class AWaitingAgentCountsTowardNothing(_Home):
    def test_the_ceiling_and_the_bar_leave_it_out(self):
        self.kid("busy", state="working", pid=os.getpid())
        self.kid("asleep", state="waiting", saved=True)
        self.kid("holder", state="waiting", pid=os.getpid())
        names = {s.name for s in self.t._alive_children(self.root.id)}
        self.assertEqual(names, {"busy"})
        from yvsai.core.session import Session

        self.assertEqual(Session._count_agents(object()), 1)

    def test_wait_skips_a_waiting_agent_and_says_so_when_named(self):
        self.kid("asleep", state="waiting", saved=True)
        out = self.t.AgentWait().run(timeout=1)
        self.assertIn("nothing to wait for", out)
        out = self.t.AgentWait().run(names=["asleep"], timeout=30)
        self.assertIn("waiting", out)
        self.assertIn("asleep", out)

    def test_a_report_posted_as_it_settles_is_not_called_waiting(self):
        """The wait takes the inbox, then reads each status: a child that
        reports and settles between the two reads `waiting` with its report
        still in the box."""
        kid = self.kid("quick", state="working", pid=os.getpid())
        real = self.a.read_status

        def settles(agent_id):
            if agent_id == kid.id and not real(agent_id).get("saved"):
                self.a.send(kid.id, self.root.id, "the answer is 42")
                self.a.write_status(kid.id, state="waiting", saved=True)
            return real(agent_id)

        self.a.read_status = settles
        self.addCleanup(setattr, self.a, "read_status", real)
        out = self.t.AgentWait().run(names=["quick"], timeout=30)
        self.assertIn("the answer is 42", out)
        self.assertNotIn("does nothing more", out)

    def test_the_tree_counts_a_grandchild_working_under_a_saved_child(self):
        lead = self.kid("lead", state="waiting", saved=True)
        self.kid(
            "helper", parent=lead, depth=2, state="working", pid=os.getpid()
        )
        self.assertEqual(self.a.tree_working(self.root.id), 1)


class _Repl:
    """What the save reads off a child's Session, and nothing else."""

    def __init__(self, blocks=("brief", "rules")):
        from yvsai.core.todo import Todo

        self.history = []
        self._written = {}
        self.todo = Todo()
        self._peer_edits_seen = set()
        self._blocks = list(blocks)

    def _system_blocks(self):
        return list(self._blocks)


class TheStateIsSavedWhole(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.core import agent_state
        from yvsai.tools import builtin

        self.S = agent_state
        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)
        builtin.state.seen = {}
        self.fs = builtin.state

    def test_a_message_round_trips_with_every_field(self):
        from yvsai.core.client import Message

        m = Message(
            "assistant",
            [{"type": "text", "text": "a"}, {"type": "image_url"}],
            tool_calls=[{"id": "c1", "function": {"name": "grep"}}],
            name="lead",
            reasoning="because",
            at=1764250000.5,
        )
        r = Message("tool", "out", tool_call_id="c1", at=None)
        for msg in (m, r):
            got = self.S.message_from_json(self.S.message_to_json(msg))
            self.assertEqual(got, msg)
            self.assertEqual(got.at, msg.at)

    def test_save_then_restore_gives_back_what_it_was(self):
        from yvsai.core.client import Message
        from yvsai.tools.builtin import Stamp

        kid = self.kid()
        f = Path(self.tmp.name) / "read.txt"
        f.write_text("old")
        repl = _Repl()
        repl.history = [
            Message("user", "task", at=1.0),
            Message("assistant", "done", reasoning="r", at=2.0),
        ]
        repl._written = {"/w.py": (10, 20)}
        repl.todo.write(["a", {"text": "b", "state": "done"}])
        repl._peer_edits_seen = {"e1", "e2"}
        self.fs.seen = {str(f): Stamp(5, 3)}
        loop = {
            "turns": 4,
            "reported": True,
            "stage": "run",
            "pushbacks": 1,
            "pending_answer": "x",
            "seen_writes": ["/w.py"],
        }
        self.S.save(kid.id, repl, loop)

        # The file changed while it slept: the stamp must be the old
        # one, or a write over that change goes through unread.
        f.write_text("changed while it slept")
        self.fs.seen = {}
        fresh = _Repl(blocks=("a different", "prompt"))
        got = self.S.restore(fresh, self.S.load(kid.id))

        self.assertEqual(got, loop)
        self.assertEqual(fresh.history, repl.history)
        self.assertEqual([m.at for m in fresh.history], [1.0, 2.0])
        self.assertEqual(fresh._written, {"/w.py": (10, 20)})
        self.assertEqual(fresh.todo.items, repl.todo.items)
        self.assertEqual(fresh._peer_edits_seen, {"e1", "e2"})
        self.assertEqual(self.fs.seen, {str(f): Stamp(5, 3)})
        self.assertEqual(fresh._system_blocks(), ["brief", "rules"])
        self.assertIsNotNone(self.fs.check(f))

    def test_a_missing_or_broken_state_loads_as_none(self):
        kid = self.kid()
        self.assertIsNone(self.S.load(kid.id))
        for text in ("not json", "[]", '{"version": 99}'):
            with self.subTest(text=text):
                self.S.state_file(kid.id).write_text(text)
                self.assertIsNone(self.S.load(kid.id))

    def test_it_lives_in_the_agents_own_folder(self):
        kid = self.kid()
        self.assertEqual(
            self.S.state_file(kid.id).parent, self.a.agent_dir(kid.id)
        )


class AMessageWakesASavedAgent(_Home):
    """The sender wakes it, at the one place a message is written."""

    def setUp(self):
        super().setUp()
        self.launched = []
        real = self.a.launch
        self.addCleanup(setattr, self.a, "launch", real)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            (spec.id, relaunch)
        )

    def test_a_message_wakes_it_once(self):
        kid = self.kid(state="waiting", saved=True, pid=_dead_pid())
        self.a.send_any(self.root.id, kid.id, "one more thing")
        self.a.send_any(self.root.id, kid.id, "and another")
        self.assertEqual(self.launched, [(kid.id, True)])
        st = self.a.read_status(kid.id)
        self.assertFalse(st.get("saved"))
        self.assertEqual(st["state"], "starting")

    def test_a_report_to_a_saved_parent_wakes_it_and_the_root_never(self):
        lead = self.kid("lead", state="waiting", saved=True)
        helper = self.kid(
            "helper", parent=lead, depth=2, state="working", pid=os.getpid()
        )
        self.a.send(helper.id, lead.id, "found it")
        self.a.send(lead.id, self.root.id, "report")
        self.assertEqual(self.launched, [(lead.id, True)])

    def test_nothing_is_launched_for_an_agent_at_work(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.a.send_any(self.root.id, kid.id, "hello")
        self.assertEqual(self.launched, [])
        self.assertEqual(self.a.read_status(kid.id)["state"], "working")

    def test_the_root_is_never_launched_whatever_its_status_says(self):
        self.a.write_status(self.root.id, state="waiting", saved=True)
        kid = self.kid(state="working", pid=os.getpid())
        self.a.send(kid.id, self.root.id, "report")
        self.assertEqual(self.launched, [])

    def test_a_wake_that_finds_the_box_emptied_starts_nothing(self):
        """The agent took the message itself on its last look, before the
        sender's check got the lock: there is nothing to wake it for."""
        kid = self.kid(state="waiting", saved=True)
        self.a._wake(kid.id)
        self.assertEqual(self.launched, [])
        self.assertTrue(self.a.asleep(self.a.read_status(kid.id)))

    def test_a_holder_is_not_launched_and_counts_at_once(self):
        kid = self.kid(state="waiting", pid=os.getpid())
        self.a.send_any(self.root.id, kid.id, "look again")
        self.assertEqual(self.launched, [])
        self.assertTrue(self.a.working(self.a.read_status(kid.id)))

    def test_a_notice_does_not_wake_it(self):
        kid = self.kid(state="waiting", saved=True)
        self.a.queue_notice(kid.id, "a new agent is working alongside you")
        self.assertEqual(self.launched, [])

    def test_a_launch_that_fails_leaves_it_waiting_with_the_message(self):
        kid = self.kid(state="waiting", saved=True)

        def boom(spec, relaunch=False):
            raise OSError("no such program")

        self.a.launch = boom
        self.a.send_any(self.root.id, kid.id, "hello")
        st = self.a.read_status(kid.id)
        self.assertTrue(self.a.asleep(st), st)
        self.assertTrue(self.a.has_mail(kid.id))


class ARelaunchCarriesOn(_Home):
    def setUp(self):
        super().setUp()
        from yvsai import paths

        real = paths.self_argv
        self.addCleanup(setattr, paths, "self_argv", real)
        paths.self_argv = lambda: ["true"]

    def test_it_appends_the_log_and_keeps_the_count(self):
        kid = self.kid(state="waiting", saved=True, turns=7)
        self.a.log_file(kid.id).write_bytes(b"the first life\n")
        self.a.launch(kid, relaunch=True).wait()
        self.assertTrue(
            self.a.log_file(kid.id).read_bytes().startswith(b"the first")
        )
        self.assertEqual(self.a.read_status(kid.id)["turns"], 7)

    def test_a_relaunch_runs_where_its_first_life_did(self):
        """A parent woken by its child's report is launched from the child's
        process, whose folder is the child's (the advisor's review)."""
        from yvsai import paths

        paths.self_argv = lambda: ["sh", "-c", "pwd -P", "x"]
        a, b = Path(self.tmp.name) / "A", Path(self.tmp.name) / "B"
        a.mkdir()
        b.mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        kid = self.kid(state="new")
        os.chdir(a)
        self.a.launch(kid).wait()
        os.chdir(b)
        self.a.launch(kid, relaunch=True).wait()
        lines = self.a.log_file(kid.id).read_text().split()
        self.assertEqual(lines, [str(a.resolve())] * 2)

    def test_a_relaunch_is_marked_so_a_lost_state_is_told(self):
        kid = self.kid(state="waiting", saved=True)
        self.a.launch(kid, relaunch=True).wait()
        self.assertTrue(self.a.read_status(kid.id).get("woken"))

    def test_a_first_launch_starts_both_afresh(self):
        kid = self.kid(state="new", turns=7)
        self.a.log_file(kid.id).write_bytes(b"stale\n")
        self.a.launch(kid).wait()
        self.assertNotIn(b"stale", self.a.log_file(kid.id).read_bytes())
        self.assertEqual(self.a.read_status(kid.id)["turns"], 0)


class AParentThatSavedIsStillThere(_Home):
    """A child exits when the agent that started it has gone, since nobody
    would answer it."""

    def test_a_saved_parent_under_a_live_terminal_is_alive(self):
        lead = self.kid("lead", state="waiting", saved=True)
        helper = self.kid("helper", parent=lead, depth=2)
        helper.parent_pid = _dead_pid()
        self.assertTrue(self.a.parent_alive(helper))

    def test_a_woken_parent_is_asked_by_its_new_pid(self):
        lead = self.kid("lead", state="working", pid=os.getpid())
        helper = self.kid("helper", parent=lead, depth=2)
        helper.parent_pid = _dead_pid()
        self.assertTrue(self.a.parent_alive(helper))

    def test_a_parent_that_ended_is_not(self):
        for st in (
            {"state": "killed"},
            {"state": "working", "pid": _dead_pid()},
        ):
            with self.subTest(st=st):
                lead = self.kid("lead", **st)
                helper = self.kid("helper", parent=lead, depth=2)
                self.assertFalse(self.a.parent_alive(helper))

    def test_a_saved_parent_whose_terminal_is_gone_is_not(self):
        lead = self.kid("lead", state="waiting", saved=True)
        self.a.claim(lead.id, _dead_pid())
        helper = self.kid("helper", parent=lead, depth=2)
        self.assertFalse(self.a.parent_alive(helper))


class TheChildSettlesAfterAReport(_Home):
    """Where it lingered sixty seconds and exited, it saves and exits, or waits
    in its process if it holds a screen or an MCP server."""

    def setUp(self):
        super().setUp()
        from yvsai.core import agent_state, child
        from yvsai.tools import builtin

        self.c = child
        self.S = agent_state
        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)
        self.launched = []
        real = self.a.launch
        self.addCleanup(setattr, self.a, "launch", real)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            spec.id
        )
        self.loop = {
            "turns": 2,
            "reported": True,
            "stage": "review",
            "pushbacks": 0,
            "pending_answer": "",
            "seen_writes": [],
        }

    def settle(self, kid):
        return self.c._settle(kid.id, kid, _Repl(), self.loop)

    def test_a_message_already_there_is_the_next_prompt(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.a.send_any(self.root.id, kid.id, "and the tests?")
        prompt, saved = self.settle(kid)
        self.assertIn("and the tests?", prompt)
        self.assertIn("<agent_message_", prompt)
        self.assertFalse(saved)
        self.assertFalse(self.a.waiting(self.a.read_status(kid.id)))

    def test_with_nothing_it_saves_and_goes(self):
        kid = self.kid(state="working", pid=os.getpid())
        prompt, saved = self.settle(kid)
        self.assertIsNone(prompt)
        self.assertTrue(saved)
        self.assertTrue(self.a.asleep(self.a.read_status(kid.id)))
        self.assertEqual(self.S.load(kid.id)["loop"], self.loop)
        self.a.send_any(self.root.id, kid.id, "more")
        self.assertEqual(self.launched, [kid.id])

    def test_a_message_landing_as_it_settles_wakes_it(self):
        """Posted after the agent's look found nothing and before it wrote
        `waiting`: the sender's wake waits on the lock, then sees the agent
        asleep with a message, and starts it."""
        import threading

        kid = self.kid(state="working", pid=os.getpid())
        real = self.a.has_message
        sender = []

        def look(agent_id):
            found = real(agent_id)
            if not sender:
                th = threading.Thread(
                    target=self.a.send_any,
                    args=(self.root.id, kid.id, "just in time"),
                )
                sender.append(th)
                th.start()
                th.join(0.3)  # it is parked on the lock this look holds
            return found

        self.a.has_message = look
        self.addCleanup(setattr, self.a, "has_message", real)
        prompt, saved = self.settle(kid)
        sender[0].join(5)
        self.assertTrue(saved)
        self.assertEqual(self.launched, [kid.id])

    def test_a_holder_waits_in_its_process_and_saves_nothing(self):
        kid = self.kid(state="working", pid=os.getpid())
        kid.mcp = ["notes"]
        self.a.send_any(self.root.id, kid.id, "again")
        prompt, saved = self.settle(kid)
        self.assertIn("again", prompt)
        self.assertFalse(saved)
        self.assertIsNone(self.S.load(kid.id))
        self.assertTrue(self.c._holds_process(Spec_screen(self.a)))

    def test_a_holder_told_to_finish_stops_waiting(self):
        import threading

        kid = self.kid(state="working", pid=os.getpid())
        kid.screen = True
        got = []
        th = threading.Thread(
            target=lambda: got.append(self.settle(kid)), daemon=True
        )
        th.start()
        deadline = __import__("time").time() + 5
        while not self.a.waiting(self.a.read_status(kid.id)):
            self.assertLess(__import__("time").time(), deadline)
            __import__("time").sleep(0.02)
        self.a.ask_finish(kid.id)
        th.join(5)
        self.assertEqual(got, [(None, False)])

    def test_with_its_parent_gone_it_ends_and_saves_nothing(self):
        kid = self.kid(state="working", pid=os.getpid())
        kid.parent_pid = _dead_pid()
        prompt, saved = self.settle(kid)
        self.assertEqual((prompt, saved), (None, False))
        self.assertIsNone(self.S.load(kid.id))


def Spec_screen(agents):
    return agents.Spec(id="s", goal="g", depth=1, screen=True)


class AWokenChildCarriesOn(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.core import agent_state, child
        from yvsai.tools import builtin

        self.c = child
        self.S = agent_state
        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)
        self.addCleanup(setattr, self.a, "launch", self.a.launch)
        self.a.launch = lambda spec, relaunch=False: None

    def saved_kid(self):
        from yvsai.core.client import Message

        kid = self.kid(state="working", pid=os.getpid())
        repl = _Repl()
        repl.history = [Message("user", "task"), Message("assistant", "ok")]
        self.S.save(kid.id, repl, {"turns": 3, "reported": True})
        self.a.write_status(kid.id, state="starting", saved=False)
        return kid

    def test_its_first_prompt_is_the_message_never_the_goal(self):
        kid = self.saved_kid()
        self.a.send_any(self.root.id, kid.id, "now the docs")
        fresh = _Repl()
        prompt, loop, saved = self.c._resume(kid.id, kid, fresh)
        self.assertIn("now the docs", prompt)
        self.assertNotIn(kid.goal, prompt.replace("now the docs", ""))
        self.assertEqual(loop["turns"], 3)
        self.assertEqual(len(fresh.history), 2)
        self.assertFalse(saved)

    def test_an_empty_box_goes_back_to_waiting_with_no_turn(self):
        kid = self.saved_kid()
        prompt, loop, saved = self.c._resume(kid.id, kid, _Repl())
        self.assertIsNone(prompt)
        self.assertTrue(saved)
        self.assertTrue(self.a.asleep(self.a.read_status(kid.id)))

    def test_a_first_launch_has_nothing_to_resume(self):
        kid = self.kid(state="starting", pid=os.getpid())
        self.assertIsNone(self.c._resume(kid.id, kid, _Repl()))


class AFinishedAgentStaysFinished(_Home):
    """Told to finish, an agent is never woken again: a flag a later message
    could walk past is a finish that does not hold."""

    def setUp(self):
        super().setUp()
        from yvsai.core import agent_state, child
        from yvsai.tools import builtin

        self.c = child
        self.S = agent_state
        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)
        self.launched = []
        self.addCleanup(setattr, self.a, "launch", self.a.launch)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            spec.id
        )

    def test_a_saved_agent_told_to_finish_is_finished_and_not_woken(self):
        kid = self.kid(state="waiting", saved=True)
        self.a.ask_finish(kid.id)
        self.assertEqual(self.a.read_status(kid.id)["state"], "finished")
        try:
            self.a.send_any(self.root.id, kid.id, "one more")
        except PermissionError:
            pass  # refused as not running, which is the same answer
        self.assertEqual(self.launched, [])

    def test_one_told_while_working_ends_at_its_next_report(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.a.ask_finish(kid.id)
        self.a.send_any(self.root.id, kid.id, "and this")
        got = self.c._settle(kid.id, kid, _Repl(), {"turns": 1})
        self.assertEqual(got, (None, False))
        self.assertIsNone(self.S.load(kid.id))

    def test_a_finish_landing_during_the_save_still_ends_it(self):
        """After the first look and before the gate: without the look under the
        gate it would settle asleep with the flag set, a sleeper no message can
        wake and nothing marks finished."""
        kid = self.kid(state="working", pid=os.getpid())
        real = self.S.save

        def save_then_told(*a, **kw):
            real(*a, **kw)
            self.a.ask_finish(kid.id)

        self.S.save = save_then_told
        self.addCleanup(setattr, self.S, "save", real)
        got = self.c._settle(kid.id, kid, _Repl(), {"turns": 1})
        self.assertEqual(got, (None, False))
        self.assertFalse(self.a.asleep(self.a.read_status(kid.id)))

    def test_one_woken_and_then_told_does_not_carry_on(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.S.save(kid.id, _Repl(), {"turns": 1})
        self.a.send_any(self.root.id, kid.id, "go on")
        self.a.ask_finish(kid.id)
        prompt, loop, saved = self.c._resume(kid.id, kid, _Repl())
        self.assertEqual((prompt, saved), (None, False))

    def test_a_holder_told_to_finish_is_not_marked_at_work(self):
        kid = self.kid(state="waiting", pid=os.getpid())
        self.a.ask_finish(kid.id)
        self.a.send_any(self.root.id, kid.id, "hello")
        self.assertEqual(self.a.read_status(kid.id)["state"], "waiting")


class AKilledAgentStaysKilled(_Home):
    """`_linger` returned on `killed`, and the settle that replaced it read
    only `finish`: a child whose kill signal missed saved itself and wrote
    `waiting` over `killed` (the advisor's review)."""

    def setUp(self):
        super().setUp()
        from yvsai.core import agent_state, child
        from yvsai.tools import builtin

        self.c = child
        self.S = agent_state
        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)

    def test_a_killed_child_does_not_settle_waiting(self):
        kid = self.kid(state="killed", pid=os.getpid())
        got = self.c._settle(kid.id, kid, _Repl(), {"turns": 1})
        self.assertEqual(got, (None, False))
        self.assertEqual(self.a.read_status(kid.id)["state"], "killed")
        self.assertIsNone(self.S.load(kid.id))

    def test_a_killed_child_does_not_carry_on_from_a_wake(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.S.save(kid.id, _Repl(), {"turns": 1})
        self.a.send_any(self.root.id, kid.id, "go on")
        self.a.write_status(kid.id, state="killed")
        prompt, loop, saved = self.c._resume(kid.id, kid, _Repl())
        self.assertEqual((prompt, saved), (None, False))


class AWakeWithNoStateIsAFailure(_Home):
    """A relaunch whose state cannot be read would run the goal again from the
    brief, a writer doing its task twice with nothing said (the advisor's
    review)."""

    def setUp(self):
        super().setUp()
        from yvsai.core import child

        self.c = child

    def test_a_woken_child_with_nothing_to_restore_fails_and_says_so(self):
        kid = self.kid(state="starting", pid=os.getpid(), woken=True)
        self.assertTrue(self.c._lost_on_wake(kid.id, kid))
        st = self.a.read_status(kid.id)
        self.assertEqual(st["state"], "failed")
        told = " ".join(r["text"] for r in self.a.take_inbox(self.root.id))
        self.assertIn("saved state", told)

    def test_a_woken_child_with_its_state_is_not_one(self):
        from yvsai.core import agent_state
        from yvsai.tools import builtin

        self.addCleanup(setattr, builtin.state, "seen", builtin.state.seen)
        kid = self.kid(state="starting", pid=os.getpid(), woken=True)
        agent_state.save(kid.id, _Repl(), {"turns": 1})
        self.assertFalse(self.c._lost_on_wake(kid.id, kid))
        self.assertEqual(self.a.read_status(kid.id)["state"], "starting")

    def test_a_first_launch_is_not_one(self):
        kid = self.kid(state="starting", pid=os.getpid())
        self.assertFalse(self.c._lost_on_wake(kid.id, kid))
        self.assertEqual(self.a.read_status(kid.id)["state"], "starting")


class PlanModeWakesNoWriter(_Home):
    """Plan mode writes nothing, and a planning terminal starts only readers."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.permissions import approvals

        self.addCleanup(
            setattr, approvals, "session_mode", approvals.session_mode
        )
        approvals.session_mode = "plan"
        self.launched = []
        self.addCleanup(setattr, self.a, "launch", self.a.launch)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            spec.id
        )

    def send(self, kid):
        return self.t.AgentMessage().run(to=kid.id, text="one more thing")

    def test_a_waiting_writer_is_not_woken(self):
        kid = self.kid(state="waiting", saved=True)
        out = self.send(kid)
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("plan", out)
        self.assertEqual(self.launched, [])
        self.assertFalse(self.a.has_message(kid.id))

    def test_a_waiting_reader_is(self):
        kid = self.kid(state="waiting", saved=True)
        spec = self.a.read_spec(kid.id)
        spec.access = "read"
        self.a._write_json(self.a.spec_file(kid.id), spec.to_dict())
        self.assertFalse(self.send(kid).startswith("BLOCKED"))
        self.assertEqual(self.launched, [kid.id])

    def test_a_writer_at_work_is_refused_too(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.assertIn("plan", self.send(kid))
        self.assertFalse(self.a.has_message(kid.id))

    def test_a_question_to_the_main_conversation_is_never_refused(self):
        kid = self.kid(state="working", pid=os.getpid())
        self.a.set_self(kid)
        out = self.t.AgentMessage().run(to="parent", text="done?")
        self.assertFalse(out.startswith("BLOCKED"), out)
        self.assertTrue(self.a.has_message(self.root.id))

    def test_a_writer_parent_is_refused_like_any_writer(self):
        """A message wakes it to work as it wakes any writer (the commit's
        security review); its child's report goes up through the runtime, not
        this tool."""
        kid = self.kid(state="waiting", saved=True)
        grand = self.kid("deep", parent=kid, depth=2, state="working")
        self.a.set_self(grand)
        out = self.t.AgentMessage().run(to="parent", text="done?")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertEqual(self.launched, [])

    def test_a_writer_that_has_ended_is_told_it_has_ended(self):
        kid = self.kid(state="finished")
        out = self.send(kid)
        self.assertNotIn("plan mode", out)
        self.assertIn("finished", out)

    def test_out_of_plan_mode_a_writer_is(self):
        from yvsai.tools.permissions import approvals

        approvals.session_mode = "manual"
        kid = self.kid(state="waiting", saved=True)
        self.assertFalse(self.send(kid).startswith("BLOCKED"))
        self.assertEqual(self.launched, [kid.id])


class TheParentFinishesIt(_Home):
    """One at work ends after the turn in hand and its report: a finish never
    cuts a turn short."""

    def setUp(self):
        super().setUp()
        self.launched = []
        self.addCleanup(setattr, self.a, "launch", self.a.launch)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            spec.id
        )

    def finish(self, who):
        return self.t.AgentFinish().run(agent_id=who)

    def test_a_saved_agent_is_finished_there_and_then(self):
        kid = self.kid(state="waiting", saved=True)
        out = self.finish(kid.id)
        st = self.a.read_status(kid.id)
        self.assertEqual(st["state"], "finished")
        self.assertIn("finished", out)
        with self.assertRaises(PermissionError):
            self.a.send_any(self.root.id, kid.id, "one more")
        self.assertEqual(self.launched, [])

    def test_one_at_work_ends_after_its_turn(self):
        kid = self.kid(state="working", pid=os.getpid())
        out = self.finish(kid.name)
        st = self.a.read_status(kid.id)
        self.assertTrue(st.get("finish"))
        self.assertEqual(st["state"], "working")
        self.assertIn("current turn", out)
        self.assertIn("report", out)

    def test_one_waiting_in_its_process_stops_waiting(self):
        kid = self.kid(state="waiting", pid=os.getpid())
        out = self.finish(kid.id)
        self.assertTrue(self.a.read_status(kid.id).get("finish"))
        self.assertIn("stops waiting", out)

    def test_only_ones_own_and_only_one_still_there(self):
        other = self.a.create(goal="x", depth=1, parent="someone-else")
        self.assertTrue(self.finish(other.id).startswith("error:"))
        for state in ("finished", "killed", "failed"):
            with self.subTest(state=state):
                kid = self.kid(state, state=state)
                out = self.finish(kid.id)
                self.assertIn(f"already {state}", out)
                self.assertFalse(self.a.read_status(kid.id).get("finish"))

    def test_it_is_offered_wherever_kill_is(self):
        for depth in (0, 1, 2, 9):
            names = {t.name for t in self.t.agent_tools(depth)}
            with self.subTest(depth=depth):
                self.assertIn("subagent_finish", names)
        d = self.t.AgentFinish().description
        self.assertIn("subagent_kill", d)
        self.assertIn("waiting", d)


class TheEndReachesTheWholeTree(_Home):
    """Finish and kill cascade to an agent's descendants, saved ones included,
    and everything ends with the conversation."""

    def setUp(self):
        super().setUp()
        self.launched = []
        self.addCleanup(setattr, self.a, "launch", self.a.launch)
        self.a.launch = lambda spec, relaunch=False: self.launched.append(
            spec.id
        )

    def tree(self):
        kid = self.kid(state="waiting", saved=True)
        deep = self.kid(
            "deep", parent=kid, depth=2, state="waiting", saved=True
        )
        busy = self.kid("busy", parent=kid, depth=2, state="working", pid=1)
        return kid, deep, busy

    def state(self, spec):
        return self.a.read_status(spec.id)["state"]

    def test_a_kill_ends_every_descendant(self):
        kid, deep, busy = self.tree()
        self.t.AgentKill().run(agent_id=kid.id)
        for s in (kid, deep, busy):
            with self.subTest(agent=s.name):
                self.assertEqual(self.state(s), "killed")

    def test_a_finish_reaches_every_descendant(self):
        kid, deep, busy = self.tree()
        self.t.AgentFinish().run(agent_id=kid.id)
        self.assertEqual(self.state(kid), "finished")
        self.assertEqual(self.state(deep), "finished")
        self.assertTrue(self.a.read_status(busy.id).get("finish"))

    def test_the_conversation_ending_ends_them_all(self):
        kid, deep, busy = self.tree()
        self.assertEqual(self.a.kill_children(self.root.id), 3)
        for s in (kid, deep, busy):
            with self.subTest(agent=s.name):
                self.assertEqual(self.state(s), "killed")

    def test_a_kill_waits_out_a_wake_in_flight(self):
        """`_wake` writes `starting` under the gate and launches; a kill that
        does not take it can be overwritten, and the agent relaunched reads as
        started (the advisor's review)."""
        import threading
        import time

        kid = self.kid(state="waiting", saved=True)
        inside = threading.Event()

        def wake():
            with self.a._locked(self.a.wake_gate(kid.id)):
                inside.set()
                time.sleep(0.3)
                self.a.write_status(kid.id, state="starting", saved=False)

        th = threading.Thread(target=wake)
        th.start()
        inside.wait(5)
        self.a.kill(kid.id)
        th.join(5)
        self.assertEqual(self.state(kid), "killed")


class ARootLeftBehindIsSwept(_Home):
    """A terminal killed outright cannot end its agents, so the next one to
    adopt its root does."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry

        r = registry
        tools, parked = dict(r.tools), dict(r.parked)

        def put_back():
            r.tools.clear()
            r.tools.update(tools)
            r.parked.clear()
            r.parked.update(parked)

        self.addCleanup(put_back)
        self.a.forget(self.root.id)

    def test_adopting_a_dead_terminals_root_ends_its_agents(self):
        from yvsai.core import parent
        from yvsai.core.session import Session

        old = self.a.create(goal="old", depth=0, parent_pid=_dead_pid())
        saved = self.kid("saved", parent=old, state="waiting", saved=True)
        busy = self.kid("busy", parent=old, state="working", pid=1)
        self.a.set_self(None)
        parent.start_team(Session())
        self.assertEqual(self.a.me().id, old.id)
        for s in (saved, busy):
            with self.subTest(agent=s.name):
                self.assertEqual(self.a.read_status(s.id)["state"], "killed")


class TheParentIsToldItWaits(_Home):
    """The design's "the main agent is told": the report's tag says the agent
    waits, and HARNESS names the three moves once."""

    def test_the_tag_says_it_waits(self):
        kid = self.kid()
        self.a.send(
            kid.id,
            self.root.id,
            "done",
            meta={"status": "done", "then": "waiting"},
        )
        row = self.a.take_inbox(self.root.id)[0]
        self.assertIn('then="waiting"', self.a.envelope(row))

    def test_a_tag_says_nothing_it_was_not_told(self):
        kid = self.kid()
        self.a.send(kid.id, self.root.id, "done", meta={"status": "done"})
        row = self.a.take_inbox(self.root.id)[0]
        self.assertNotIn("then=", self.a.envelope(row))

    def test_harness_names_the_three_moves(self):
        from yvsai.core.params import HARNESS

        self.assertIn('then="waiting"', HARNESS)
        for move in ("subagent_message", "subagent_finish", "subagent_kill"):
            self.assertIn(move, HARNESS)

    def test_the_child_says_waiting_unless_it_ends(self):
        from yvsai.core import child

        kid = self.kid()
        self.assertEqual(child._then(kid.id, "done"), "waiting")
        self.assertEqual(child._then(kid.id, "blocked"), "")
        self.a.write_status(kid.id, finish=True)
        self.assertEqual(child._then(kid.id, "done"), "")

    def test_agent_linger_is_gone_and_said(self):
        from yvsai.core import params
        from yvsai.store import settings

        self.assertNotIn("agent_linger", params.ALL)
        self.assertIn("agent_linger", settings.REMOVED)


class TheListsSayWaiting(_Home):
    def test_who_lists_a_saved_agent_as_waiting(self):
        kid = self.kid(state="waiting", saved=True)
        out = self.t.AgentWho().run()
        self.assertIn(f"{kid.id} · seq 1 · waiting", out)

    def test_the_agents_panel_marks_every_state_a_child_writes(self):
        from yvsai.commands import agents as cmd

        for state in ("working", "waiting", "killed"):
            kid = self.kid(state, state=state)
            with self.subTest(state=state):
                row = next(
                    ln for ln in cmd._agents_tabs(None)[0][1] if kid.id in ln
                )
                self.assertIn(cmd._AGENT_MARKS[state], row)
                self.assertIn(state, row)


class TheLoadLine(_Home):
    """No cap: the model judges from a line that says what
    the machine has and how much of it the tree is using."""

    def test_it_says_the_machine_the_model_and_the_tree(self):
        self.kid("busy", state="working", pid=os.getpid())
        self.kid("asleep", state="waiting", saved=True)
        line = self.a.load_line(self.root.id, hosted=False)
        for word in ("cores", "load", "RAM", "1 agent working"):
            self.assertIn(word, line)
        self.assertIn("take turns", line)
        self.assertIn("hosted", self.a.load_line(self.root.id, hosted=True))

    def test_who_carries_it(self):
        self.assertIn("cores", self.t.AgentWho().run())

    def test_a_child_that_may_spawn_is_told_how(self):
        from yvsai.core import child

        writer = self.kid("w")
        brief = child.child_preamble(writer)
        self.assertIn("depth 1 of 2", brief)
        self.assertIn("subagent_spawn", brief)
        reader = self.a.create(
            goal="r", name="r", parent=self.root.id, depth=1, access="read"
        )
        self.assertIn("read too", child.child_preamble(reader))
        leaf = self.kid("leaf", parent=writer, depth=2)
        self.assertNotIn("subagent_spawn", child.child_preamble(leaf))


if __name__ == "__main__":
    unittest.main()
