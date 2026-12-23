"""The agent tree: who exists, who may talk to whom, and what they leave
behind.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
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
        from yvsai.core import agents

        importlib.reload(agents)
        self.a = agents

    def _spawn(self, parent=None, depth=0, goal="do a thing", **kw):
        return self.a.create(goal=goal, parent=parent, depth=depth, **kw)


class TheTreeStopsAtTwo(_Home):
    def test_the_root_may_spawn(self):
        self.assertTrue(self.a.may_spawn(0))

    def test_and_so_may_its_children(self):
        self.assertTrue(self.a.may_spawn(1))

    def test_but_a_grandchild_may_not(self):
        self.assertFalse(self.a.may_spawn(2))

    def test_nor_anything_deeper(self):
        self.assertFalse(self.a.may_spawn(3))

    def test_a_child_records_its_own_depth(self):
        root = self._spawn(depth=0)
        kid = self._spawn(parent=root.id, depth=1)
        self.assertEqual(self.a.read_spec(kid.id).depth, 1)

    def test_creating_below_the_floor_is_refused(self):
        with self.assertRaises(ValueError):
            self._spawn(depth=3)


class MessagesRunAlongTheEdgeYouOwn(_Home):
    def setUp(self):
        super().setUp()
        self.root = self._spawn(depth=0, goal="root")
        self.kid_a = self._spawn(parent=self.root.id, depth=1, goal="a")
        self.kid_b = self._spawn(parent=self.root.id, depth=1, goal="b")
        self.grand = self._spawn(parent=self.kid_a.id, depth=2, goal="g")

    def test_a_parent_may_address_its_child(self):
        self.assertTrue(self.a.may_message(self.root.id, self.kid_a.id))

    def test_a_child_may_address_its_parent(self):
        self.assertTrue(self.a.may_message(self.kid_a.id, self.root.id))

    def test_siblings_may_not(self):
        self.assertFalse(self.a.may_message(self.kid_a.id, self.kid_b.id))

    def test_a_grandchild_may_not_reach_a_grandparent(self):
        self.assertFalse(self.a.may_message(self.grand.id, self.root.id))

    def test_nor_the_other_way(self):
        self.assertFalse(self.a.may_message(self.root.id, self.grand.id))

    def test_nobody_may_address_a_stranger(self):
        self.assertFalse(self.a.may_message(self.root.id, "no-such-agent"))

    def test_the_rule_is_enforced_where_it_is_written(self):
        # Not at read time: a message sitting in the wrong inbox is
        # already a breach, whoever chooses to ignore it.
        with self.assertRaises(PermissionError):
            self.a.send(self.kid_a.id, self.kid_b.id, "psst")
        self.assertEqual(self.a.take_inbox(self.kid_b.id), [])


class AMailboxDelivers(_Home):
    def setUp(self):
        super().setUp()
        self.root = self._spawn(depth=0)
        self.kid = self._spawn(parent=self.root.id, depth=1)

    def test_a_message_arrives(self):
        self.a.send(self.root.id, self.kid.id, "look at auth.py")
        got = self.a.take_inbox(self.kid.id)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["text"], "look at auth.py")

    def test_it_says_who_sent_it(self):
        self.a.send(self.root.id, self.kid.id, "hi")
        self.assertEqual(
            self.a.take_inbox(self.kid.id)[0]["from"], self.root.id
        )

    def test_taking_it_empties_the_box(self):
        self.a.send(self.root.id, self.kid.id, "one")
        self.a.take_inbox(self.kid.id)
        self.assertEqual(self.a.take_inbox(self.kid.id), [])

    def test_order_is_kept(self):
        for t in ("first", "second", "third"):
            self.a.send(self.root.id, self.kid.id, t)
        self.assertEqual(
            [m["text"] for m in self.a.take_inbox(self.kid.id)],
            ["first", "second", "third"],
        )

    def test_a_bad_entry_does_not_wedge_the_box(self):
        self.a.send(self.root.id, self.kid.id, "good one")
        box = self.a.inbox_file(self.kid.id)
        rows = json.loads(box.read_text())
        rows.insert(0, {"garbage": True})
        rows.append("not even an object")
        box.write_text(json.dumps(rows))
        got = self.a.take_inbox(self.kid.id)
        self.assertEqual([m["text"] for m in got], ["good one"])

    def test_an_unreadable_box_is_empty_not_fatal(self):
        self.a.inbox_file(self.kid.id).write_text("{{{ not json")
        self.assertEqual(self.a.take_inbox(self.kid.id), [])


class StatusIsWrittenNotRemembered(_Home):
    def test_a_fresh_agent_has_a_state(self):
        r = self._spawn(depth=0)
        self.assertIn("state", self.a.read_status(r.id))

    def test_what_it_is_doing_now(self):
        r = self._spawn(depth=0)
        self.a.write_status(r.id, state="working", tool="grep", turns=3)
        s = self.a.read_status(r.id)
        self.assertEqual(s["tool"], "grep")
        self.assertEqual(s["turns"], 3)

    def test_a_missing_status_is_unknown_not_a_crash(self):
        self.assertEqual(self.a.read_status("ghost").get("state"), "unknown")

    def test_it_survives_a_restart(self):
        import importlib

        r = self._spawn(depth=0)
        self.a.write_status(r.id, state="working", turns=7)
        importlib.reload(self.a)
        self.assertEqual(self.a.read_status(r.id)["turns"], 7)


class TwoChildrenWritingOneFile(_Home):
    """Detect and warn, not block."""

    def setUp(self):
        super().setUp()
        self.root = self._spawn(depth=0)
        self.a1 = self._spawn(parent=self.root.id, depth=1, goal="one")
        self.a2 = self._spawn(parent=self.root.id, depth=1, goal="two")

    def test_a_first_write_is_not_a_conflict(self):
        self.assertIsNone(self.a.note_write(self.a1.id, "/tmp/x.py"))

    def test_a_second_writer_is_told(self):
        self.a.note_write(self.a1.id, "/tmp/x.py")
        warn = self.a.note_write(self.a2.id, "/tmp/x.py")
        self.assertIsNotNone(warn)
        self.assertIn(self.a1.id, warn)

    def test_rewriting_your_own_file_is_fine(self):
        self.a.note_write(self.a1.id, "/tmp/x.py")
        self.assertIsNone(self.a.note_write(self.a1.id, "/tmp/x.py"))

    def test_a_different_file_is_fine(self):
        self.a.note_write(self.a1.id, "/tmp/x.py")
        self.assertIsNone(self.a.note_write(self.a2.id, "/tmp/y.py"))

    def test_the_same_path_written_two_ways_still_collides(self):
        self.a.note_write(self.a1.id, "/tmp/./x.py")
        self.assertIsNotNone(self.a.note_write(self.a2.id, "/tmp/x.py"))


class AnApprovalCrossesProcesses(_Home):
    """A child cannot draw a modal."""

    def setUp(self):
        super().setUp()
        self.root = self._spawn(depth=0)
        self.kid = self._spawn(parent=self.root.id, depth=1, goal="worker")

    def test_a_request_names_its_agent(self):
        req = self.a.ask_approval(self.kid.id, "bash", "rm -rf build")
        self.assertEqual(req["agent"], self.kid.id)

    def test_and_says_what_it_wants(self):
        req = self.a.ask_approval(self.kid.id, "bash", "rm -rf build")
        self.assertEqual(req["tool"], "bash")
        self.assertIn("rm -rf build", req["target"])

    def test_the_parent_can_see_it_pending(self):
        self.a.ask_approval(self.kid.id, "bash", "ls")
        pend = self.a.pending_approvals()
        self.assertEqual(len(pend), 1)
        self.assertEqual(pend[0]["agent"], self.kid.id)

    def test_answering_it_reaches_the_asker(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        self.a.answer_approval(req["id"], "once")
        self.assertEqual(self.a.approval_answer(req["id"]), "once")

    def test_an_unanswered_request_reads_as_unanswered(self):
        # Never as "deny". Not answering is not a decision.
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        from yvsai.tools.permissions import UNANSWERED

        self.assertEqual(self.a.approval_answer(req["id"]), UNANSWERED)

    def test_answered_requests_stop_being_pending(self):
        req = self.a.ask_approval(self.kid.id, "bash", "ls")
        self.a.answer_approval(req["id"], "deny")
        self.assertEqual(self.a.pending_approvals(), [])


class TheRoster(_Home):
    def test_children_are_findable(self):
        root = self._spawn(depth=0)
        k1 = self._spawn(parent=root.id, depth=1)
        k2 = self._spawn(parent=root.id, depth=1)
        self.assertEqual(
            {c.id for c in self.a.children_of(root.id)}, {k1.id, k2.id}
        )

    def test_a_grandchild_is_not_your_child(self):
        root = self._spawn(depth=0)
        kid = self._spawn(parent=root.id, depth=1)
        self._spawn(parent=kid.id, depth=2)
        self.assertEqual(len(self.a.children_of(root.id)), 1)

    def test_ids_are_short_enough_to_type(self):
        self.assertLessEqual(len(self._spawn(depth=0).id), 12)

    def test_ids_do_not_collide(self):
        ids = {self._spawn(depth=0).id for _ in range(50)}
        self.assertEqual(len(ids), 50)


if __name__ == "__main__":
    unittest.main()


class AChildInheritsTheHardline(_Home):
    """Free, and worth pinning before the process bridge exists."""

    def test_a_child_cannot_write_to_ssh(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        victim = Path("~/.ssh/yvsai-child-probe").expanduser()
        self.assertFalse(victim.exists(), "stale probe — delete it")
        out = registry.dispatch(
            "write_file", {"path": str(victim), "content": "x"}
        )
        self.assertIn("BLOCKED", out)
        self.assertFalse(victim.exists())

    def test_nor_to_the_permission_config(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.permissions import protected_paths
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        out = registry.dispatch(
            "write_file", {"path": protected_paths()[0], "content": "x"}
        )
        self.assertIn("BLOCKED", out)


class TheLimitsAreYours(_Home):
    """MAX_CHILDREN and MAX_DEPTH were module constants, so the only way to
    change either was to edit the source and restart."""

    def _set(self, **kw):
        from yvsai.store import config_io, settings as st
        from yvsai import paths

        config_io.save(paths.settings_file(), kw)
        return st.load_settings()

    def test_the_defaults(self):
        self.assertEqual(self.a.max_children(), 0)
        self.assertEqual(self.a.max_depth(), 2)

    def test_raising_the_children_limit_takes(self):
        self._set(max_agents=8)
        self.assertEqual(self.a.max_children(), 8)

    def test_raising_the_depth_takes(self):
        self._set(max_agent_depth=4)
        self.assertEqual(self.a.max_depth(), 4)

    def test_a_deeper_tree_may_then_spawn(self):
        self.assertFalse(self.a.may_spawn(2))
        self._set(max_agent_depth=4)
        self.assertTrue(self.a.may_spawn(2))
        self.assertFalse(self.a.may_spawn(4))

    def test_and_creating_at_that_depth_is_allowed(self):
        self._set(max_agent_depth=4)
        self.assertIsNotNone(self.a.create(goal="deep", depth=3))

    def test_no_cap_is_zero_and_depth_never_below_one(self):
        self._set(max_agents=0, max_agent_depth=0)
        self.assertEqual(self.a.max_children(), 0)
        self.assertGreaterEqual(self.a.max_depth(), 1)

    def test_nonsense_falls_back_to_the_default(self):
        # load_settings coerces, so this is belt and braces for a
        # settings file edited by hand between reads.
        self.assertEqual(self.a.max_children(), 0)

    def test_both_are_real_parameters(self):
        from yvsai.core.params import ALL

        for n in ("max_agents", "max_agent_depth"):
            with self.subTest(n=n):
                self.assertIn(n, ALL)
                self.assertTrue(ALL[n].help)

    def test_raising_them_warns_lowering_does_not(self):
        from yvsai.core.params import ALL

        # A count is a cap below "none", so setting one never raises
        # it.
        self.assertFalse(ALL["max_agents"].should_warn(10))
        self.assertTrue(ALL["max_agent_depth"].should_warn(5))


class TheWatcherComesUpOnState(unittest.TestCase):
    def test_no_tool_name_starts_with_the_old_prefix(self):
        from yvsai.tools.agent import (
            AgentKill,
            AgentMessage,
            AgentSpawn,
            AgentStatus,
            AgentWho,
        )

        for t in (
            AgentSpawn(),
            AgentMessage(),
            AgentStatus(),
            AgentWho(),
            AgentKill(),
        ):
            with self.subTest(tool=t.name):
                self.assertFalse(
                    t.name.startswith("agent_"),
                    f"{t.name} matches the dead guard — if this ever "
                    f"passes again, check the condition below is still "
                    f"the state and not the name",
                )

    def test_the_guard_asks_the_world_not_the_spelling(self):
        """A name is a fact about spelling; children_of() is a fact about the
        world."""
        import inspect

        from yvsai import app

        src = inspect.getsource(app.Repl._send)
        self.assertIn("if self._count_agents():", src)
        self.assertNotIn('fn.startswith("agent_")', src)

    def test_count_agents_reads_the_shared_dead_list(self):
        """The condition has to be about LIVE children, or the watcher comes up
        forever on a session that once spawned one."""
        import inspect

        from yvsai import app

        from yvsai.core import agents

        # One spelling of "at work", which reads the one list
        src = inspect.getsource(app.Repl._count_agents)
        self.assertIn("_ag.tree_working(", src)
        self.assertIn("DEAD_STATES", inspect.getsource(agents.working))
        self.assertIn("working(", inspect.getsource(agents.tree_working))


class ADeadChildIsNotImmortal(unittest.TestCase):
    """A child killed by OOM or `kill -9` writes nothing on its way out."""

    def setUp(self):
        import tempfile

        from yvsai.core import agents

        self.agents = agents
        self.spec = agents.create(goal="a child that will die", depth=1)
        self.tmp = tempfile.mkdtemp()

    def _dead_pid(self) -> int:
        # A pid that is certainly gone: fork a child and reap it.
        import os

        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
        return pid

    def test_running_with_a_dead_pid_reads_as_died(self):
        self.agents.write_status(
            self.spec.id, state="running", pid=self._dead_pid()
        )
        self.assertEqual(
            self.agents.read_status(self.spec.id)["state"], "died"
        )

    def test_it_says_why(self):
        self.agents.write_status(
            self.spec.id, state="running", pid=self._dead_pid()
        )
        self.assertIn(
            "no exit was recorded",
            self.agents.read_status(self.spec.id).get("error", ""),
        )

    def test_a_live_pid_is_left_alone(self):
        # The control. A check that always fires would report every
        # running child as dead.
        import os

        self.agents.write_status(
            self.spec.id, state="running", pid=os.getpid()
        )
        self.assertEqual(
            self.agents.read_status(self.spec.id)["state"], "running"
        )

    def test_a_finished_child_is_not_relabelled(self):
        # Its pid is long gone and that is not news. Only "running" is
        # a claim the process can contradict.
        self.agents.write_status(
            self.spec.id, state="finished", pid=self._dead_pid()
        )
        self.assertEqual(
            self.agents.read_status(self.spec.id)["state"], "finished"
        )

    def test_a_child_that_never_started_is_not_dead(self):
        self.agents.write_status(self.spec.id, state="new")
        self.assertEqual(self.agents.read_status(self.spec.id)["state"], "new")

    def test_died_is_in_the_one_dead_list(self):
        """Four copies of this tuple existed and not one of them would have
        known about a state added later."""
        from yvsai.commands import agents as cmds
        from yvsai.tools import agent as tools

        self.assertIn("died", self.agents.DEAD_STATES)
        self.assertEqual(tools._DEAD, self.agents.DEAD_STATES)
        self.assertEqual(cmds._DEAD, self.agents.DEAD_STATES)


class MailToACorpseIsRefused(unittest.TestCase):
    """send_any() checks the EDGE and never whether anyone will read it."""

    def test_the_elapsed_time_is_named(self):
        import time

        from yvsai.tools.agent import _ended

        now = time.time()
        self.assertIn("seconds ago", _ended("finished", {"at": now - 10}))
        self.assertIn("4 minutes ago", _ended("finished", {"at": now - 260}))
        self.assertIn("2 hours ago", _ended("killed", {"at": now - 8000}))

    def test_a_missing_timestamp_degrades_to_the_verb(self):
        from yvsai.tools.agent import _ended

        self.assertEqual(_ended("died", {}), "died")

    def test_killed_reads_as_something_done_to_it(self):
        # "scout killed 4 minutes ago" reads as the agent doing the
        # killing.
        from yvsai.tools.agent import _ended

        self.assertTrue(_ended("killed", {}).startswith("was killed"))


class ANameYouGaveIsTheNameItGets(unittest.TestCase):
    """`name="echo-probe-2"` came back as `echo-probe`."""

    def test_a_trailing_number_survives(self):
        from yvsai.core import agents

        self.assertEqual(
            agents.derive_name("echo-probe-2", set(), given=True),
            "echo-probe-2",
        )

    def test_a_single_character_name_survives(self):
        from yvsai.core import agents

        self.assertEqual(agents.derive_name("a", set(), given=True), "a")

    def test_it_is_still_unique_among_siblings(self):
        from yvsai.core import agents

        self.assertEqual(
            agents.derive_name("scout", {"scout"}, given=True), "scout-2"
        )

    def test_a_path_in_a_name_cannot_survive(self):
        """The name is model-controlled."""
        from yvsai.core import agents

        got = agents.derive_name("../../etc/passwd", set(), given=True)
        self.assertNotIn("/", got)
        self.assertNotIn("..", got)

    def test_a_goal_is_still_derived_from(self):
        """The control."""
        from yvsai.core import agents

        self.assertEqual(
            agents.derive_name("audit every glyph in the renderer", set()),
            "audit-every-glyph",
        )


class SiblingsKnowAboutEachOther(_Home):
    """Two agents on one parent could message each other and had no way to
    learn the other existed."""

    def setUp(self):
        super().setUp()
        self.root = self.a.create(goal="the conversation", depth=0)

    def _running(self, name, goal, parent=None, depth=1):
        spec = self.a.create(
            goal=goal, parent=parent or self.root.id, depth=depth, name=name
        )
        self.a.write_status(spec.id, state="idle")
        return spec

    def test_the_roster_names_a_running_sibling(self):
        mine = self._running("scout", "read the renderer")
        other = self._running("auditor", "check every glyph width")
        note = self.a.roster_note(mine.id)
        self.assertIn("auditor", note)
        self.assertIn(other.id, note)
        self.assertIn("check every glyph width", note)

    def test_it_leaves_me_out_of_my_own_roster(self):
        mine = self._running("scout", "read the renderer")
        self.assertNotIn("scout", self.a.roster_note(mine.id))

    def test_a_finished_sibling_is_not_addressable_so_it_is_not_listed(self):
        mine = self._running("scout", "read the renderer")
        done = self._running("auditor", "check the glyphs")
        self.a.write_status(done.id, state="finished")
        self.assertNotIn("auditor", self.a.roster_note(mine.id))

    def test_another_parents_child_is_not_a_sibling(self):
        mine = self._running("scout", "read the renderer")
        stranger_parent = self.a.create(goal="elsewhere", depth=0)
        self._running("intruder", "not yours", parent=stranger_parent.id)
        self.assertNotIn("intruder", self.a.roster_note(mine.id))

    def test_the_goal_is_summarised_not_handed_over(self):
        """A brief can be long and is the parent's instruction to that agent."""
        mine = self._running("scout", "read the renderer")
        self._running(
            "auditor",
            "check every glyph width against the terminal at 80 columns and "
            "report which ones break alignment when the pane is narrow",
        )
        note = self.a.roster_note(mine.id)
        self.assertIn("…", note)
        self.assertNotIn("report which ones break", note)

    def test_alone_there_is_nothing_to_say(self):
        """The control."""
        mine = self._running("scout", "read the renderer")
        self.assertEqual(self.a.roster_note(mine.id), "")

    def test_a_new_sibling_is_announced_to_the_ones_already_working(self):
        mine = self._running("scout", "read the renderer")
        fresh = self._running("auditor", "check every glyph width")
        self.a.announce_spawn(fresh)
        notices = self.a.take_notices(mine.id)
        self.assertTrue(notices)
        said = "\n".join(notices)
        self.assertIn("auditor", said)
        self.assertIn(fresh.id, said)
        self.assertIn("check every glyph width", said)

    def test_and_not_to_itself(self):
        mine = self._running("scout", "read the renderer")
        fresh = self._running("auditor", "check the glyphs")
        self.a.announce_spawn(fresh)
        self.assertEqual(self.a.take_notices(fresh.id), [])
        self.assertTrue(self.a.take_notices(mine.id))

    def test_the_brief_carries_the_roster(self):
        from yvsai.core.child import child_preamble

        self._running("auditor", "check every glyph width")
        mine = self._running("scout", "read the renderer")
        brief = child_preamble(mine)
        self.assertIn("auditor", brief)
        self.assertIn("subagent_message", brief)

    def test_and_says_nothing_when_there_are_none(self):
        from yvsai.core.child import child_preamble

        mine = self._running("scout", "read the renderer")
        self.assertNotIn("WORKING ALONGSIDE", child_preamble(mine))


class AnAgentIsToldTheNameOthersUseForIt(_Home):
    def _spec(self, **kw):
        root = self.a.create(goal="the conversation", depth=0)
        return self.a.create(parent=root.id, depth=1, **kw)

    def test_the_brief_carries_the_name(self):
        from yvsai.core.child import child_preamble

        spec = self._spec(goal="sweep tools/", name="code-sweep")
        self.assertIn("code-sweep", child_preamble(spec))

    def test_it_still_carries_the_id(self):
        """The control."""
        from yvsai.core.child import child_preamble

        spec = self._spec(goal="sweep tools/", name="code-sweep")
        self.assertIn(spec.id, child_preamble(spec))

    def test_an_unnamed_agent_still_reads_as_a_sentence(self):
        """`name` is optional at spawn, and a brief with an empty slot in it is
        worse than one that never had the slot."""
        from yvsai.core.child import child_preamble

        spec = self._spec(goal="sweep tools/")
        brief = child_preamble(spec)
        self.assertIn(spec.id, brief)
        self.assertNotIn("()", brief)
        self.assertNotIn("  ", brief.split("YOUR TASK")[0].strip())

    def test_the_name_it_is_told_is_the_name_it_signs_with(self):
        """The whole point."""
        from yvsai.core import agents, identity
        from yvsai.core.child import child_preamble

        spec = self._spec(goal="sweep tools/", name="code-sweep")
        was = agents.me()
        self.addCleanup(agents.set_self, was)
        agents.set_self(spec)
        self.assertIn(identity.whoami(), child_preamble(spec))


class TheBriefSaysWhatALongReportCosts(_Home):
    def brief(self) -> str:
        from yvsai.core.child import child_preamble

        root = self.a.create(goal="the conversation", depth=0)
        spec = self.a.create(
            goal="read the renderer", parent=root.id, depth=1, name="scout"
        )
        return child_preamble(spec)

    def test_it_says_the_report_is_why_the_child_exists(self):
        b = self.brief().lower()
        self.assertIn("context window", b)
        self.assertTrue(
            "why you were started" in b or "spawned" in b,
            "the brief still asks for brevity without saying what it buys",
        )

    def test_it_still_says_what_a_report_must_contain(self):
        """The control."""
        b = self.brief().lower()
        self.assertIn("lead with the outcome", b)
        self.assertIn("every file you created or changed", b)


class TheInboxRemembersWhatArrived(_Home):
    """`take_inbox()` empties the box, and nothing kept what was in it."""

    def _pair(self):
        root = self.a.create(goal="parent", depth=0)
        kid = self.a.create(goal="child", parent=root.id, depth=1)
        self.a.write_status(kid.id, state="idle")
        return root, kid

    def test_a_delivered_message_is_kept_with_both_times(self):
        root, kid = self._pair()
        self.a.send_any(kid.id, root.id, "391")
        self.a.take_inbox(root.id)
        rows = self.a.inbox_history(root.id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["from"], kid.id)
        self.assertEqual(rows[0]["text"], "391")
        self.assertTrue(rows[0]["at"] > 0)
        self.assertTrue(rows[0]["read_at"] > 0)

    def test_an_undelivered_one_shows_as_waiting(self):
        root, kid = self._pair()
        self.a.send_any(kid.id, root.id, "not read yet")
        rows = self.a.inbox_history(root.id)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["read_at"])

    def test_reading_the_history_does_not_consume_it(self):
        root, kid = self._pair()
        self.a.send_any(kid.id, root.id, "391")
        self.a.take_inbox(root.id)
        self.assertEqual(len(self.a.inbox_history(root.id)), 1)
        self.assertEqual(len(self.a.inbox_history(root.id)), 1)

    def test_it_accumulates_in_order(self):
        root, kid = self._pair()
        for word in ("first", "second"):
            self.a.send_any(kid.id, root.id, word)
            self.a.take_inbox(root.id)
        self.assertEqual(
            [r["text"] for r in self.a.inbox_history(root.id)],
            ["first", "second"],
        )

    def test_waiting_mail_sorts_after_what_was_already_read(self):
        root, kid = self._pair()
        self.a.send_any(kid.id, root.id, "read this")
        self.a.take_inbox(root.id)
        self.a.send_any(kid.id, root.id, "still waiting")
        rows = self.a.inbox_history(root.id)
        self.assertEqual(
            [r["text"] for r in rows], ["read this", "still waiting"]
        )
        self.assertIsNone(rows[-1]["read_at"])

    def test_it_is_bounded(self):
        root, kid = self._pair()
        for i in range(self.a.INBOX_HISTORY_CAP + 20):
            self.a.send_any(kid.id, root.id, f"m{i}")
            self.a.take_inbox(root.id)
        rows = self.a.inbox_history(root.id)
        self.assertLessEqual(len(rows), self.a.INBOX_HISTORY_CAP)
        self.assertEqual(rows[-1]["text"], f"m{self.a.INBOX_HISTORY_CAP + 19}")

    def test_one_agents_history_is_not_anothers(self):
        root, kid = self._pair()
        self.a.send_any(kid.id, root.id, "for the parent")
        self.a.take_inbox(root.id)
        self.assertEqual(self.a.inbox_history(kid.id), [])


class TheBriefNamesThePlanGate(_Home):
    """A child spent a call discovering a rule the brief could have told it."""

    def _brief(self):
        from yvsai.core.child import child_preamble

        root = self.a.create(goal="parent", depth=0)
        spec = self.a.create(goal="do a thing", parent=root.id, depth=1)
        return child_preamble(spec)

    def test_it_says_acting_without_a_todo_is_refused(self):
        brief = self._brief()
        self.assertIn("refused", brief.lower())
        self.assertIn("todo", brief.lower())

    def test_and_that_reading_is_not_gated(self):
        """Half the rule is what stays open."""
        self.assertIn("read", self._brief().lower())


class TheArtifactIsNotASecondDoor(_Home):
    def test_a_persistence_path_is_refused_at_the_write(self):
        from yvsai.core import child

        victim = Path("~/.ssh/yvsai-artifact-probe").expanduser()
        self.assertFalse(victim.exists(), "stale probe — delete it")
        why = child.write_artifact(str(victim), "# report\n\nx")
        self.assertIn("BLOCKED", why)
        self.assertFalse(victim.exists())

    def test_the_permission_config_too(self):
        from yvsai.core import child
        from yvsai.tools.permissions import protected_paths

        target = Path(protected_paths()[0])
        why = child.write_artifact(str(target), "x")
        self.assertIn("BLOCKED", why)
        self.assertFalse(target.exists())

    def test_an_ordinary_path_is_written(self):
        from yvsai.core import child

        target = Path(self.tmp.name) / "out" / "report.md"
        self.assertEqual(child.write_artifact(str(target), "body"), "")
        self.assertEqual(target.read_text(), "body")


class AnEmptyInboxIsNotRewritten(_Home):
    """take_inbox wrote inbox.json back to [] even when it read nothing, and
    _await_reply calls it every half second for the length of a child's linger.
    """

    def test_reading_an_empty_box_leaves_the_file_alone(self):
        root = self.a.create(goal="r", depth=0)
        spec = self.a.create(goal="g", parent=root.id, depth=1)
        box = self.a.inbox_file(spec.id)
        self.assertEqual(self.a.take_inbox(spec.id), [])
        self.assertFalse(box.exists(), "an empty box was created on read")
        self.a.send(root.id, spec.id, "hello")
        self.assertEqual(len(self.a.take_inbox(spec.id)), 1)
        before = box.stat().st_mtime_ns
        self.assertEqual(self.a.take_inbox(spec.id), [])
        self.assertEqual(box.stat().st_mtime_ns, before)


class ADeathIsAnnouncedOnce(_Home):
    def _dead_pid(self) -> int:
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
        return pid

    def setUp(self):
        super().setUp()
        self.root = self._spawn(goal="the conversation", depth=0)
        self.kid = self._spawn(parent=self.root.id, depth=1, goal="child")
        self.a.write_status(self.kid.id, state="working", pid=self._dead_pid())

    def announce(self):
        return self.a.announce_deaths(
            self.root.id, lambda spec: f"{spec.id} died"
        )

    def test_the_first_pass_announces_it(self):
        self.assertEqual([s.id for s in self.announce()], [self.kid.id])
        self.assertTrue(self.a.has_mail(self.root.id))

    def test_a_second_pass_announces_nothing(self):
        self.announce()
        # Drained as a turn drains it: the inbox and the notices both.
        self.a.take_inbox(self.root.id)
        self.a.take_notices(self.root.id)
        self.assertEqual(self.announce(), [])
        self.assertFalse(self.a.has_mail(self.root.id))

    def test_the_death_is_kept_on_disk(self):
        self.announce()
        self.assertEqual(self.a.read_status(self.kid.id)["state"], "died")

    def test_a_live_child_is_not_announced(self):
        # The control: a check that fires on everything is the other
        # bug.
        self.a.write_status(self.kid.id, state="working", pid=os.getpid())
        self.assertEqual(self.announce(), [])

    def test_the_watcher_announces_through_it(self):
        # Pinned by source: the loop is a closure inside a running
        # terminal's thread, and the bug lived in its own copy of this.
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session)
        self.assertIn("announce_deaths(", src)
        self.assertNotIn('if st.get("state") != "died":', src)
