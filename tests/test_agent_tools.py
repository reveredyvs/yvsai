"""The four tools an agent uses to run a team."""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Every spawn carries the four parts the brief requires.
BRIEF = {
    "role": "a careful engineer on this repository",
    "done_when": "the goal is met",
    "report": "the outcome in a line",
}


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
        # Never actually start a process in these tests, but do mark
        # the agent as launched (state="idle")
        self.launched = []
        agents.launch = lambda spec: (
            self.launched.append(spec.id)
            or agents.write_status(spec.id, state="idle")
        )
        self.root = agents.create(goal="root", depth=0)
        # Put back, not left set.
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(self.root)

    def _tool(self, name):
        for t in self.t.agent_tools(self.a.me().depth):
            if t.name == name:
                return t
        return None


class TheSpawnToolIsWithheldAtTheFloor(_Home):
    def test_the_root_has_it(self):
        self.assertIsNotNone(self._tool("subagent_spawn"))

    def test_a_child_has_it(self):
        kid = self.a.create(goal="k", parent=self.root.id, depth=1)
        self.a.set_self(kid)
        self.assertIsNotNone(self._tool("subagent_spawn"))

    def test_a_grandchild_does_not(self):
        g = self.a.create(goal="g", parent=self.root.id, depth=2)
        self.a.set_self(g)
        self.assertIsNone(self._tool("subagent_spawn"))

    def test_but_it_still_has_the_others(self):
        g = self.a.create(goal="g", parent=self.root.id, depth=2)
        self.a.set_self(g)
        for n in ("subagent_message", "subagent_status"):
            self.assertIsNotNone(self._tool(n), n)

    def test_dispatching_it_anyway_is_refused(self):
        g = self.a.create(goal="g", parent=self.root.id, depth=2)
        self.a.set_self(g)
        out = self.t.AgentSpawn().run(**BRIEF, goal="sneak one in")
        self.assertIn("BLOCKED", out)
        self.assertEqual(self.launched, [])


class SpawningAChild(_Home):
    def test_it_starts_one(self):
        out = self.t.AgentSpawn().run(**BRIEF, goal="research the parser")
        self.assertEqual(len(self.launched), 1)
        self.assertIn(self.launched[0], out)

    def test_the_child_knows_its_parent_and_depth(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x")
        kid = self.a.read_spec(self.launched[0])
        self.assertEqual(kid.parent, self.root.id)
        self.assertEqual(kid.depth, 1)

    def test_the_goal_is_carried(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="read the parser", context="it is slow"
        )
        kid = self.a.read_spec(self.launched[0])
        self.assertEqual(kid.goal, "read the parser")
        self.assertEqual(kid.context, "it is slow")

    def test_a_goal_is_required(self):
        self.assertIn(
            "error", self.t.AgentSpawn().run(**BRIEF, goal="").lower()
        )
        self.assertEqual(self.launched, [])

    def _cap(self, n):
        self.addCleanup(setattr, self.a, "max_children", self.a.max_children)
        self.a.max_children = lambda: n

    def test_there_is_no_ceiling_unless_one_is_set(self):
        for i in range(5):
            out = self.t.AgentSpawn().run(**BRIEF, goal=f"task {i}")
        self.assertEqual(len(self.launched), 5)
        self.assertNotIn("ceiling", out)

    def test_a_set_ceiling_holds(self):
        self._cap(3)
        for i in range(3):
            self.t.AgentSpawn().run(**BRIEF, goal=f"task {i}")
        out = self.t.AgentSpawn().run(**BRIEF, goal="one too many")
        self.assertIn("3", out)
        self.assertEqual(len(self.launched), 3)

    def test_the_spawn_says_how_loaded_the_machine_is(self):
        out = self.t.AgentSpawn().run(**BRIEF, goal="task")
        self.assertIn("cores", out)
        self.assertIn("working", out)

    def test_a_finished_child_frees_a_slot(self):
        self._cap(3)
        for i in range(3):
            self.t.AgentSpawn().run(**BRIEF, goal=f"task {i}")
        self.a.write_status(self.launched[0], state="finished")
        self.t.AgentSpawn().run(**BRIEF, goal="now there is room")
        self.assertEqual(len(self.launched), 4)

    def test_the_prompt_mode_is_chosen_per_spawn(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x", prompt="full")
        self.assertEqual(
            self.a.read_spec(self.launched[0]).prompt_mode, "full"
        )

    def test_it_defaults_to_the_cheap_prompt(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x")
        self.assertEqual(
            self.a.read_spec(self.launched[0]).prompt_mode, "minimal"
        )


class MessagingStaysOnTheEdge(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="a")
        self.t.AgentSpawn().run(**BRIEF, goal="b")
        self.kid_a, self.kid_b = self.launched

    def test_a_parent_reaches_its_child(self):
        out = self.t.AgentMessage().run(to=self.kid_a, text="stop that")
        self.assertNotIn("error", out.lower())
        self.assertEqual(self.a.take_inbox(self.kid_a)[0]["text"], "stop that")

    def test_a_stranger_is_refused(self):
        out = self.t.AgentMessage().run(to="nobody", text="hi")
        self.assertIn("error", out.lower())

    def test_a_sibling_is_reached_only_with_did(self):
        self.a.set_self(self.a.read_spec(self.kid_a))
        refused = self.t.AgentMessage().run(to=self.kid_b, text="psst")
        self.assertTrue(refused.startswith("error"), refused)
        self.assertIn("did", refused)
        self.assertEqual(self.a.take_inbox(self.kid_b), [])
        ok = self.t.AgentMessage().run(
            to=self.kid_b, text="psst", did="renamed a thing"
        )
        self.assertIn("delivered", ok)
        self.assertEqual(self.a.take_inbox(self.kid_b)[0]["text"], "psst")

    def test_a_child_reaches_its_parent(self):
        self.a.set_self(self.a.read_spec(self.kid_a))
        self.t.AgentMessage().run(to=self.root.id, text="found it")
        self.assertEqual(
            self.a.take_inbox(self.root.id)[0]["text"], "found it"
        )


class AskingHowAChildIsDoing(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="research")
        self.kid = self.launched[0]

    def test_it_reports_state(self):
        self.a.write_status(self.kid, state="working", tool="grep", turns=4)
        out = self.t.AgentStatus().run(agent_id=self.kid)
        self.assertIn("working", out)
        self.assertIn("grep", out)

    def test_no_id_lists_every_child(self):
        self.t.AgentSpawn().run(**BRIEF, goal="second")
        out = self.t.AgentStatus().run()
        for k in self.launched:
            self.assertIn(k, out)

    def test_a_stranger_is_refused(self):
        self.assertIn("error", self.t.AgentStatus().run(agent_id="x").lower())

    def test_turns_is_capped(self):
        # "1 turn or the last 10"
        self.a.write_status(self.kid, state="working")
        out = self.t.AgentStatus().run(agent_id=self.kid, turns=500)
        self.assertNotIn("error", out.lower())

    def test_files_written_are_reported(self):
        self.a.write_status(self.kid, state="working", files=["/tmp/a.py"])
        self.assertIn("/tmp/a.py", self.t.AgentStatus().run(agent_id=self.kid))

    def test_a_finished_child_is_not_listed_as_running(self):
        # The bug: children_of reads every agent ever laid out, so a
        # stopped child from a past turn showed up as status. "running"
        # means running.
        self.a.write_status(self.kid, state="finished")
        out = self.t.AgentStatus().run()
        self.assertNotIn(self.kid, out)

    def test_all_finished_reports_none_running_not_the_dead_ones(self):
        self.a.write_status(self.kid, state="finished")
        out = self.t.AgentStatus().run().lower()
        self.assertIn("no subagents running", out)
        self.assertIn("finished", out)  # acknowledged, not silently gone

    def test_a_finished_child_is_still_reachable_by_name(self):
        # Live-by-default, finished-on-request: the named form still
        # answers.
        self.a.write_status(self.kid, state="finished")
        out = self.t.AgentStatus().run(agent_id=self.kid)
        self.assertIn("finished", out.lower())


class KillingOne(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="doomed")
        self.kid = self.launched[0]

    def test_it_is_marked_killed(self):
        self.t.AgentKill().run(agent_id=self.kid)
        self.assertEqual(self.a.read_status(self.kid)["state"], "killed")

    def test_only_your_own_children(self):
        stranger = self.a.create(goal="not mine", depth=0)
        out = self.t.AgentKill().run(agent_id=stranger.id)
        self.assertIn("error", out.lower())

    def test_a_report_already_sent_is_not_promised_away(self):
        """`no report will arrive` was false, and a user acted on it."""
        me = self.a.me()
        self.a.send(self.kid, me.id, "391")
        out = self.t.AgentKill().run(agent_id=self.kid)
        self.assertNotIn("no report will arrive", out)
        self.assertIn("already sent", out)

    def test_and_with_an_empty_inbox_it_still_says_nothing_is_coming(self):
        """The control."""
        out = self.t.AgentKill().run(agent_id=self.kid)
        self.assertIn("no report will arrive", out)

    def test_a_killed_child_frees_its_slot(self):
        for i in range(2):
            self.t.AgentSpawn().run(**BRIEF, goal=f"more {i}")
        self.t.AgentKill().run(agent_id=self.kid)
        self.t.AgentSpawn().run(**BRIEF, goal="room again")
        self.assertEqual(len(self.launched), 4)


class SpawningTellsTheOnesAlreadyWorking(_Home):
    """The roster in a brief is frozen at spawn."""

    def test_a_running_sibling_gets_a_notice(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="read the renderer", name="scout"
        )
        first = self.launched[0]
        self.t.AgentSpawn().run(
            **BRIEF, goal="check every glyph", name="auditor"
        )
        said = "\n".join(self.a.take_notices(first))
        self.assertIn("auditor", said)
        self.assertIn("check every glyph", said)

    def test_and_the_newcomer_is_not_told_about_itself(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="read the renderer", name="scout"
        )
        self.t.AgentSpawn().run(
            **BRIEF, goal="check every glyph", name="auditor"
        )
        self.assertEqual(self.a.take_notices(self.launched[1]), [])


class ReadingYourOwnMail(_Home):
    """`subagent_inbox`: what arrived, when, and whether you have read it."""

    def _inbox(self):
        return self._tool("subagent_inbox")

    def test_it_is_offered(self):
        self.assertIsNotNone(self._inbox())

    def test_an_empty_one_says_so_plainly(self):
        self.assertIn("no messages", self._inbox().run().lower())

    def test_a_waiting_message_is_shown_as_waiting(self):
        self.t.AgentSpawn().run(**BRIEF, goal="scout the tree", name="scout")
        kid = self.launched[0]
        self.a.send_any(kid, self.a.me().id, "found it")
        out = self._inbox().run()
        self.assertIn("found it", out)
        self.assertIn("waiting", out.lower())

    def test_and_a_read_one_carries_when_it_was_read(self):
        self.t.AgentSpawn().run(**BRIEF, goal="scout the tree", name="scout")
        kid = self.launched[0]
        self.a.send_any(kid, self.a.me().id, "found it")
        self.a.take_inbox(self.a.me().id)
        out = self._inbox().run()
        self.assertIn("found it", out)
        self.assertNotIn("waiting", out.lower())

    def test_the_sender_is_named_by_its_alias(self):
        """An id is unambiguous and unreadable."""
        self.t.AgentSpawn().run(**BRIEF, goal="scout the tree", name="scout")
        kid = self.launched[0]
        self.a.send_any(kid, self.a.me().id, "found it")
        self.assertIn("scout", self._inbox().run())


class TheSchemasAreHonest(_Home):
    def test_every_tool_says_what_it_is_for(self):
        for t in self.t.agent_tools(0):
            self.assertTrue(len(t.description) > 40, t.name)

    def test_every_parameter_is_described(self):
        for t in self.t.agent_tools(0):
            props = (t.parameters or {}).get("properties", {})
            for name, spec in props.items():
                self.assertTrue(spec.get("description"), f"{t.name}.{name}")

    def test_spawn_says_the_child_starts_fresh(self):
        # The single most expensive misunderstanding available: a model
        # that thinks the child can see this conversation writes a
        # one-word goal.
        d = self._tool("subagent_spawn").description.lower()
        self.assertTrue("history" in d or "fresh" in d or "knows nothing" in d)

    def test_spawn_says_to_judge_the_load(self):
        d = self._tool("subagent_spawn").description
        self.assertIn("no fixed limit", d)
        self.assertIn("load", d)

    def test_message_says_who_it_can_reach(self):
        d = self._tool("subagent_message").description.lower()
        self.assertIn("parent", d)
        self.assertTrue("child" in d or "subagent" in d, d[:80])
        self.assertIn("sibling", d)
        self.assertIn("did", d)

    def test_message_says_who_it_cannot_reach(self):
        # The refusals are the surprising half: a model that assumes it
        # can reach anyone writes a plan that silently never arrives.
        d = self._tool("subagent_message").description.lower()
        self.assertIn("confirmation", d)
        self.assertIn("generation", d)


if __name__ == "__main__":
    unittest.main()


class StatusMustShowTheWorkNotTheTurnCount(_Home):
    """ "1 turn" was correct and useless."""

    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="review the code")
        self.kid = self.launched[0]

    def _trace(self, rows):
        import json

        f = self.a.trace_file(self.kid)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def test_it_lists_the_tool_calls(self):
        self._trace(
            [
                {
                    "t": 1.0,
                    "kind": "tool_run",
                    "tool": "grep",
                    "args": {"pattern": "def parse"},
                },
                {
                    "t": 1.5,
                    "kind": "tool_result",
                    "tool": "grep",
                    "elapsed": "0.5s",
                    "ok": True,
                },
            ]
        )
        got = self.a.activity(self.kid, 10)
        self.assertEqual(len(got), 1)
        self.assertIn("grep", got[0])

    def test_and_the_arguments_it_used(self):
        self._trace(
            [
                {
                    "t": 1.0,
                    "kind": "tool_run",
                    "tool": "read_file",
                    "args": {"path": "/src/parse.py"},
                },
            ]
        )
        self.assertIn("/src/parse.py", self.a.activity(self.kid, 10)[0])

    def test_newest_last_and_capped(self):
        self._trace(
            [
                {
                    "t": float(i),
                    "kind": "tool_run",
                    "tool": f"t{i}",
                    "args": {},
                }
                for i in range(30)
            ]
        )
        got = self.a.activity(self.kid, 5)
        self.assertEqual(len(got), 5)
        self.assertIn("t29", got[-1])

    def test_a_failure_is_marked(self):
        self._trace(
            [
                {
                    "t": 1.0,
                    "kind": "tool_run",
                    "tool": "bash",
                    "args": {"command": "make"},
                },
                {
                    "t": 2.0,
                    "kind": "tool_result",
                    "tool": "bash",
                    "elapsed": "1.0s",
                    "ok": False,
                },
            ]
        )
        self.assertIn("✗", self.a.activity(self.kid, 10)[0])

    def test_no_trace_is_empty_not_a_crash(self):
        self.assertEqual(self.a.activity("nobody", 5), [])

    def test_status_reports_the_tool_call_count(self):
        self._trace(
            [
                {"t": float(i), "kind": "tool_run", "tool": "grep", "args": {}}
                for i in range(7)
            ]
        )
        out = self.t.AgentStatus().run(agent_id=self.kid)
        self.assertIn("7", out)

    def test_the_steps_show_up_in_status(self):
        self._trace(
            [
                {
                    "t": 1.0,
                    "kind": "tool_run",
                    "tool": "glob",
                    "args": {"pattern": "*.py"},
                },
            ]
        )
        out = self.t.AgentStatus().run(agent_id=self.kid, steps=5)
        self.assertIn("glob", out)
        self.assertIn("*.py", out)

    def test_asking_for_none_still_gives_the_summary(self):
        out = self.t.AgentStatus().run(agent_id=self.kid, steps=0)
        self.assertIn(self.kid, out)

    def test_the_schema_says_what_it_returns(self):
        d = self._tool("subagent_status").description.lower()
        self.assertIn("tool call", d)


class AChildMustBeAbleToNameItsParent(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="worker")
        self.kid = self.launched[0]
        self.a.set_self(self.a.read_spec(self.kid))

    def test_parent_is_a_name_it_can_use(self):
        out = self.t.AgentMessage().run(to="parent", text="done")
        self.assertNotIn("error", out.lower())
        got = self.a.take_inbox(self.root.id)
        self.assertEqual(got[0]["text"], "done")

    def test_the_real_id_still_works(self):
        self.t.AgentMessage().run(to=self.root.id, text="also fine")
        self.assertEqual(
            self.a.take_inbox(self.root.id)[0]["text"], "also fine"
        )

    def test_the_root_has_no_parent_to_address(self):
        self.a.set_self(self.root)
        out = self.t.AgentMessage().run(to="parent", text="hello?")
        self.assertIn("error", out.lower())
        self.assertIn("no parent", out.lower())

    def test_a_refusal_names_who_it_can_reach(self):
        out = self.t.AgentMessage().run(to="not-an-agent", text="hi")
        self.assertIn("error", out.lower())
        self.assertIn(self.root.id, out)

    def test_and_names_the_children_when_there_are_some(self):
        self.a.set_self(self.root)
        out = self.t.AgentMessage().run(to="nobody", text="hi")
        self.assertIn(self.kid, out)

    def test_the_schema_offers_the_alias(self):
        d = self._tool("subagent_message").parameters["properties"]["to"][
            "description"
        ]
        self.assertIn("parent", d.lower())


class TheBriefTellsAChildWhoItIs(_Home):
    def test_it_states_both_ids(self):
        from yvsai.core.child import child_preamble

        spec = self.a.create(goal="g", parent=self.root.id, depth=1)
        text = child_preamble(spec)
        self.assertIn(spec.id, text)
        self.assertIn(self.root.id, text)

    def test_and_says_the_parent_is_addressable(self):
        from yvsai.core.child import child_preamble

        spec = self.a.create(goal="g", parent=self.root.id, depth=1)
        self.assertIn("subagent_message", child_preamble(spec))

    def test_it_tells_the_child_to_plan_before_acting(self):
        # A subagent has no one steering it between turns, so the
        # method a user would nudge it toward has to be in the brief.
        from yvsai.core.child import child_preamble

        spec = self.a.create(goal="g", parent=self.root.id, depth=1)
        text = child_preamble(spec).lower()
        self.assertIn("plan", text)
        self.assertIn("todo", text)

    def test_it_tells_the_child_to_review_before_reporting(self):
        # The child-specific discipline: check your own result against
        # the goal before calling it done.
        from yvsai.core.child import child_preamble

        spec = self.a.create(goal="g", parent=self.root.id, depth=1)
        self.assertIn("self-review", child_preamble(spec).lower())


class NoFileNobodyAskedFor(_Home):
    """The runtime wrote findings.md for every agent, always."""

    def test_no_artifact_by_default(self):
        self.t.AgentSpawn().run(**BRIEF, goal="research")
        self.assertEqual(self.a.read_spec(self.launched[0]).artifact, "")

    def test_the_spawner_can_ask_for_one(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="research", artifact="notes/out.md"
        )
        self.assertEqual(
            self.a.read_spec(self.launched[0]).artifact, "notes/out.md"
        )

    def test_the_schema_offers_it(self):
        props = self._tool("subagent_spawn").parameters["properties"]
        self.assertIn("artifact", props)
        self.assertTrue(props["artifact"]["description"])


class TheSpawnDescriptionDemandsADetailedTask(_Home):
    """A vague goal costs an entire agent run."""

    def test_it_asks_what_done_looks_like(self):
        params = self._tool("subagent_spawn").parameters
        self.assertIn("done_when", params["required"])
        d = params["properties"]["done_when"]["description"].lower()
        self.assertIn("finished", d)

    def test_it_says_not_to_do_the_work_yourself(self):
        # The parent delegates a codebase read, then reads it anyway.
        d = self._tool("subagent_spawn").description.lower()
        self.assertTrue("yourself" in d or "do not also" in d)

    def test_it_forbids_inventing_the_result(self):
        d = self._tool("subagent_spawn").description.lower()
        self.assertTrue("invent" in d or "make up" in d or "fabricat" in d)

    def test_it_says_to_pass_the_findings_on(self):
        d = self._tool("subagent_spawn").description.lower()
        self.assertTrue("relay" in d or "pass" in d or "report" in d)


class StatusShowsFilesNotAPath(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="edit some code")
        self.kid = self.launched[0]

    def test_it_lists_what_was_touched(self):
        self.a.write_status(
            self.kid, state="working", files=["/tmp/a.py", "/tmp/b.py"]
        )
        out = self.t.AgentStatus().run(agent_id=self.kid)
        self.assertIn("/tmp/a.py", out)
        self.assertIn("/tmp/b.py", out)

    def test_it_does_not_advertise_a_file_that_was_not_asked_for(self):
        out = self.t.AgentStatus().run(agent_id=self.kid)
        self.assertNotIn("findings.md", out)

    def test_but_names_the_artifact_when_one_was_requested(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x", artifact="/tmp/report.md")
        out = self.t.AgentStatus().run(agent_id=self.launched[-1])
        self.assertIn("/tmp/report.md", out)


class EachToolCallKeepsItsOwnResult(_Home):
    """activity() paired results by tool NAME, keeping only the last."""

    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="review")
        self.kid = self.launched[0]

    def _trace(self, rows):
        import json

        f = self.a.trace_file(self.kid)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def test_a_failure_does_not_smear_onto_its_neighbours(self):
        self._trace(
            [
                {
                    "t": 1,
                    "kind": "tool_run",
                    "tool": "grep",
                    "args": {"pattern": "one"},
                },
                {
                    "t": 2,
                    "kind": "tool_result",
                    "tool": "grep",
                    "ok": True,
                    "elapsed": "0.1s",
                },
                {
                    "t": 3,
                    "kind": "tool_run",
                    "tool": "grep",
                    "args": {"pattern": "two"},
                },
                {
                    "t": 4,
                    "kind": "tool_result",
                    "tool": "grep",
                    "ok": False,
                    "elapsed": "9.9s",
                },
                {
                    "t": 5,
                    "kind": "tool_run",
                    "tool": "grep",
                    "args": {"pattern": "three"},
                },
                {
                    "t": 6,
                    "kind": "tool_result",
                    "tool": "grep",
                    "ok": True,
                    "elapsed": "0.3s",
                },
            ]
        )
        got = self.a.activity(self.kid, 10)
        self.assertEqual(len(got), 3)
        self.assertNotIn("✗", got[0])
        self.assertIn("✗", got[1])
        self.assertNotIn("✗", got[2])

    def test_each_keeps_its_own_elapsed(self):
        self._trace(
            [
                {"t": 1, "kind": "tool_run", "tool": "bash", "args": {}},
                {
                    "t": 2,
                    "kind": "tool_result",
                    "tool": "bash",
                    "ok": True,
                    "elapsed": "0.1s",
                },
                {"t": 3, "kind": "tool_run", "tool": "bash", "args": {}},
                {
                    "t": 4,
                    "kind": "tool_result",
                    "tool": "bash",
                    "ok": True,
                    "elapsed": "7.7s",
                },
            ]
        )
        got = self.a.activity(self.kid, 10)
        self.assertIn("0.1s", got[0])
        self.assertIn("7.7s", got[1])

    def test_a_call_still_running_has_no_result_yet(self):
        self._trace(
            [
                {"t": 1, "kind": "tool_run", "tool": "bash", "args": {}},
                {
                    "t": 2,
                    "kind": "tool_result",
                    "tool": "bash",
                    "ok": True,
                    "elapsed": "0.1s",
                },
                {"t": 3, "kind": "tool_run", "tool": "bash", "args": {}},
            ]
        )
        got = self.a.activity(self.kid, 10)
        self.assertEqual(len(got), 2)
        self.assertNotIn("✗", got[1])


class AgentsHaveNames(_Home):
    """Hex ids are unusable in conversation."""

    def test_a_spawn_can_be_named(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="review the parser", name="reviewer"
        )
        self.assertEqual(self.a.read_spec(self.launched[0]).name, "reviewer")

    def test_one_is_derived_when_none_is_given(self):
        self.t.AgentSpawn().run(**BRIEF, goal="review the parser for slowness")
        name = self.a.read_spec(self.launched[0]).name
        self.assertTrue(name)
        self.assertIn("review", name)

    def test_a_derived_name_is_short_and_plain(self):
        self.t.AgentSpawn().run(
            **BRIEF,
            goal="Do a deep code review of the ENTIRE webshop codebase!!",
        )
        name = self.a.read_spec(self.launched[0]).name
        self.assertLessEqual(len(name), 24)
        self.assertEqual(name, name.lower())
        self.assertNotIn(" ", name)

    def test_siblings_never_share_a_name(self):
        for _ in range(3):
            self.t.AgentSpawn().run(**BRIEF, goal="review the parser")
        names = [self.a.read_spec(k).name for k in self.launched]
        self.assertEqual(len(set(names)), 3, names)

    def test_a_requested_name_that_is_taken_is_still_made_unique(self):
        self.t.AgentSpawn().run(**BRIEF, goal="a", name="worker")
        self.t.AgentSpawn().run(**BRIEF, goal="b", name="worker")
        a, b = (self.a.read_spec(k).name for k in self.launched)
        self.assertNotEqual(a, b)
        self.assertTrue(b.startswith("worker"))

    def test_the_result_reports_the_name(self):
        out = self.t.AgentSpawn().run(**BRIEF, goal="x", name="scout")
        self.assertIn("scout", out)


class NamesWorkWhereverAnIdDoes(_Home):
    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="review", name="reviewer")
        self.kid = self.launched[0]

    def test_status_by_name(self):
        out = self.t.AgentStatus().run(agent_id="reviewer")
        self.assertIn(self.kid, out)

    def test_kill_by_name(self):
        self.t.AgentKill().run(agent_id="reviewer")
        self.assertEqual(self.a.read_status(self.kid)["state"], "killed")

    def test_message_by_name(self):
        self.t.AgentMessage().run(to="reviewer", text="hurry up")
        self.assertEqual(self.a.take_inbox(self.kid)[0]["text"], "hurry up")

    def test_the_id_still_works(self):
        self.assertIn(self.kid, self.t.AgentStatus().run(agent_id=self.kid))

    def test_an_unknown_name_names_the_ones_that_exist(self):
        out = self.t.AgentMessage().run(to="nobody", text="hi")
        self.assertIn("reviewer", out)

    def test_the_schema_mentions_names(self):
        d = self._tool("subagent_spawn").parameters["properties"]
        self.assertIn("name", d)
        self.assertTrue(d["name"]["description"])


class AChildRunsWhatItsParentWasRunning(_Home):
    """ "inherit" was accidental rather than stated."""

    def setUp(self):
        super().setUp()
        # A parent that is on a specific endpoint and model.
        self.a.set_self(self.root)
        from yvsai.backend import providers as prov

        self.prov = prov
        prov.providers.items.clear()
        p = prov.providers.add(
            "deepseek", base_url="https://x/v1", model="v4-flash"
        )
        # A second endpoint, because "spawn on another provider" is
        # only a scenario if that provider exists.
        prov.providers.add(
            "openrouter", base_url="https://y/v1", model="gpt-oss"
        )
        prov.providers.active = "deepseek"
        self.p = p

    def test_it_records_what_the_parent_was_running(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x")
        spec = self.a.read_spec(self.launched[0])
        self.assertEqual(spec.provider, "deepseek")
        self.assertEqual(spec.model, "v4-flash")

    def test_switching_afterwards_does_not_reach_it(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x")
        self.prov.providers.add(
            "openrouter", base_url="https://y/v1", model="gpt-oss"
        )
        self.prov.providers.active = "openrouter"
        spec = self.a.read_spec(self.launched[0])
        self.assertEqual(spec.provider, "deepseek")
        self.assertEqual(spec.model, "v4-flash")

    def test_a_provider_and_model_can_be_asked_for(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="x", model="openrouter:gpt-oss-120b"
        )
        spec = self.a.read_spec(self.launched[0])
        self.assertEqual(spec.provider, "openrouter")
        self.assertEqual(spec.model, "gpt-oss-120b")

    def test_a_provider_that_does_not_exist_spawns_nothing(self):
        out = self.t.AgentSpawn().run(
            **BRIEF, goal="x", model="nope:some-model"
        )
        self.assertEqual(self.launched, [], "it spawned on a bad endpoint")
        self.assertIn("nope", out)
        self.assertIn("deepseek", out)  # names what there is instead

    def test_a_bare_model_keeps_the_parents_provider(self):
        self.t.AgentSpawn().run(**BRIEF, goal="x", model="deepseek-reasoner")
        spec = self.a.read_spec(self.launched[0])
        self.assertEqual(spec.provider, "deepseek")
        self.assertEqual(spec.model, "deepseek-reasoner")

    def test_the_schema_shows_the_form(self):
        d = self._tool("subagent_spawn").parameters["properties"]["model"][
            "description"
        ]
        self.assertIn(":", d)


class TheSpawnNoteDoesNotAskForPolling(unittest.TestCase):
    """The same defect the job notes had, and one the jobs did not."""

    def note(self) -> str:
        from yvsai.tools.agent import spawn_note

        # A terminal's wording: only there does a report start a turn
        # of its own, so only there may the note offer the turn's end.
        return spawn_note(
            "reviewer", "a3f1", "review the diff", after="terminal"
        )

    def test_it_grants_the_turns_end(self):
        self.assertIn("end your turn", self.note())

    def test_it_says_not_to_poll(self):
        self.assertIn("do not poll", self.note())

    def test_it_is_tagged_as_the_harness(self):
        self.assertTrue(self.note().startswith("<system_note_"))

    def test_it_forbids_doing_the_delegated_work(self):
        """The trap jobs do not have."""
        self.assertIn("do not do the work you just delegated", self.note())

    def test_the_promise_comes_before_the_invitation(self):
        n = self.note()
        self.assertLess(
            n.index("delivered to you"), n.index("subagent_status")
        )

    def test_the_ceiling_does_not_tell_it_to_wait(self):
        from yvsai.core import agents
        from yvsai.tools import agent as A

        me = types.SimpleNamespace(id="root", depth=0)
        self.addCleanup(setattr, agents, "me", agents.me)
        self.addCleanup(setattr, A, "_alive_children", A._alive_children)
        self.addCleanup(setattr, agents, "max_children", agents.max_children)
        agents.me = lambda: me
        agents.max_children = lambda: 3
        A._alive_children = lambda _id: [
            types.SimpleNamespace(id=f"a{i}", name=f"a{i}") for i in range(3)
        ]

        out = A.AgentSpawn().run(**BRIEF, goal="something")
        self.assertIn("ceiling", out)
        self.assertNotIn("Wait for one", out)
        self.assertIn("End your turn", out)
        self.assertIn("subagent_kill", out)

    def test_the_depth_block_still_uses_the_contract(self):
        # The control.
        import inspect

        from yvsai.tools.agent import AgentSpawn

        self.assertIn(
            'f"BLOCKED: an agent at depth', inspect.getsource(AgentSpawn.run)
        )


class TheArtifactPathIsGatedAtSpawn(_Home):
    def test_a_dotfile_artifact_never_launches(self):
        out = self.t.AgentSpawn().run(
            **BRIEF, goal="research", artifact="~/.bashrc"
        )
        self.assertIn("BLOCKED", out)
        self.assertEqual(self.launched, [])

    def test_an_ordinary_artifact_still_does(self):
        self.t.AgentSpawn().run(
            **BRIEF, goal="research", artifact="notes/out.md"
        )
        self.assertEqual(len(self.launched), 1)


class NothingPromisesTheRemovedFindingsFile(_Home):
    """findings.md was removed and three surfaces went on promising it:
    subagent_kill's description (prompt text, in every request), its result,
    its view, and the /agents detail."""

    def setUp(self):
        super().setUp()
        self.t.AgentSpawn().run(**BRIEF, goal="doomed")
        self.kid = self.launched[0]

    def test_the_description_does_not(self):
        self.assertNotIn("findings", self.t.AgentKill.description.lower())

    def test_the_result_does_not(self):
        out = self.t.AgentKill().run(agent_id=self.kid)
        self.assertNotIn("findings", out.lower())

    def test_the_view_names_the_file_that_exists(self):
        out = self.t.AgentKill().run(agent_id=self.kid)
        view = self.t.AgentKill().view({"agent_id": self.kid}, out)
        items = " ".join(view["items"])
        self.assertNotIn("findings", items)
        self.assertIn(str(self.a.result_file(self.kid)), items)

    def test_there_is_no_getter_for_it(self):
        self.assertFalse(hasattr(self.a, "findings_file"))


class AKillDoesNotSignalARecycledPid(_Home):
    """kill() signalled the pid on the status file whatever the derived state
    said."""

    def test_a_stranger_at_that_pid_is_left_alone(self):
        import subprocess
        import time

        self.t.AgentSpawn().run(**BRIEF, goal="doomed")
        kid = self.launched[0]
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(other.kill)
        self.a.write_status(kid, state="running", pid=other.pid)
        self.assertFalse(self.a.kill(kid))
        time.sleep(0.2)
        self.assertIsNone(other.poll(), "kill() signalled a stranger's pid")
        self.assertEqual(self.a.read_status(kid)["state"], "killed")
