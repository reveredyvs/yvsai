from __future__ import annotations

import inspect
import json
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_plugin_hooks import script
from tests.test_plugin_hooks_turn import DONE, Turn, calls
from yvsai.core import plugin_hooks as PH

CONTEXT = script(
    "print(json.dumps({'hookSpecificOutput': "
    "{'additionalContext': 'NOTE-FROM-HOOK'}}))"
)
BLOCK = script("sys.stderr.write('not this'); sys.exit(2)")


class Fires(Turn):
    def wait_for(self, n: int = 1, within: float = 5.0) -> list:
        """The recorder's rows once `n` have arrived: the observing events are
        fired on a thread of their own."""
        end = time.monotonic() + within
        while time.monotonic() < end:
            got = self.recorded()
            if len(got) >= n:
                return got
            time.sleep(0.05)
        return self.recorded()


class AFailedCall(Fires):
    def test_is_post_tool_use_failures_and_not_post_tool_uses(self):
        self.install(
            {
                "PostToolUseFailure": [("Bash", self.recorder())],
                "PostToolUse": [("Bash", script("open('/dev/null')"))],
            }
        )
        self.replies = [calls(("bash", {"command": "exit 3"})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        (ev,) = self.recorded()
        self.assertEqual(ev["hook_event_name"], "PostToolUseFailure")
        self.assertEqual(ev["tool_input"], {"command": "exit 3"})
        self.assertIn("exit", ev["error"].lower())

    def test_a_call_that_worked_is_post_tool_uses(self):
        self.install({"PostToolUseFailure": [("Bash", self.recorder())]})
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        self.assertEqual(self.recorded(), [])


class TheRoundsEnd(Fires):
    def test_post_tool_batch_sees_every_call_and_its_context_rides(self):
        self.install(
            {
                "PostToolBatch": [
                    (
                        "",
                        self.recorder(
                            "print(json.dumps({'hookSpecificOutput': {'additionalContext': 'NOTE-FROM-HOOK'}}))"
                        ),
                    )
                ]
            }
        )
        self.replies = [
            calls(
                ("bash", {"command": "echo a"}),
                ("bash", {"command": "echo b"}),
            ),
            DONE,
        ]
        self.session("yolo", [self.bash()])._send("go")
        (ev,) = self.recorded()
        self.assertEqual(
            [c["tool_input"]["command"] for c in ev["tool_calls"]],
            ["echo a", "echo b"],
        )
        self.assertIn("NOTE-FROM-HOOK", self.wire(1))

    def test_a_block_ends_the_turn(self):
        self.install({"PostToolBatch": [("", BLOCK)]})
        self.replies = [calls(("bash", {"command": "true"})), DONE]
        self.session("yolo", [self.bash()])._send("go")
        self.assertEqual(len(self.requests), 1)


class TheModelRequests(Fires):
    def test_each_attempt_is_told_before_and_after(self):
        self.install(
            {
                "PreModelRequest": [("", self.recorder())],
                "PostModelRequest": [("", self.recorder())],
            }
        )
        self.session("yolo")._send("go")
        got = self.wait_for(2)
        kinds = sorted(e["hook_event_name"] for e in got)
        self.assertEqual(kinds, ["PostModelRequest", "PreModelRequest"])
        post = next(
            e for e in got if e["hook_event_name"] == "PostModelRequest"
        )
        self.assertEqual(post["status"], "completed")
        self.assertTrue(post["turn_id"].startswith("turn-"))
        self.assertIn("output_tokens", post["token_usage"])


class AProvidersError(Fires):
    def test_stop_failure_is_told_the_kind(self):
        self.install({"StopFailure": [("", self.recorder())]})
        s = self.session("yolo")
        err = RuntimeError("401 bad key")
        err.verdict = SimpleNamespace(kind="auth", status=401)
        s._provider_failed(err)
        (ev,) = self.wait_for(1)
        self.assertEqual(ev["error"], "authentication_failed")
        self.assertIn("401", ev["error_details"])

    def test_esc_is_no_failure(self):
        self.install({"StopFailure": [("", self.recorder())]})
        s = self.session("yolo")
        s._interrupt.set()
        s._provider_failed(RuntimeError("x"))
        time.sleep(0.3)
        self.assertEqual(self.recorded(), [])


class AFold(Fires):
    def test_post_compact_carries_the_summary(self):
        from yvsai.core.client import Message

        self.install({"PostCompact": [("", self.recorder())]})
        s = self.session("yolo")
        s._plugin_post_compact(
            True, [Message("user", '<tool_result kind="summary">gist</x>')]
        )
        (ev,) = self.wait_for(1)
        self.assertEqual(ev["trigger"], "manual")
        self.assertIn("gist", ev["compact_summary"])

    def test_the_fold_calls_it(self):
        from yvsai.core.session import Session

        src = inspect.getsource(Session.do_compact)
        self.assertIn("self._plugin_post_compact(manual, new)", src)


class Esc(Fires):
    def test_interrupt_is_told_the_turn(self):
        self.install({"Interrupt": [("", self.recorder())]})
        s = self.session("yolo")
        PH.interrupted(s, "turn-1")
        (ev,) = self.wait_for(1)
        self.assertEqual(ev["turn_id"], "turn-1")

    def test_the_stop_key_calls_it_while_a_turn_runs(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._on_interrupt)
        self.assertIn("plugin_hooks.interrupted(", src)
        self.assertIn("if self._activity is not None:", src)


class TheTodoList(Fires):
    def todo(self):
        from yvsai.core.todo import Todo
        from yvsai.tools.todo import TodoTool

        return TodoTool(Todo())

    def test_an_added_item_and_a_ticked_one_are_told(self):
        self.install(
            {
                "TaskCreated": [("", self.recorder())],
                "TaskCompleted": [("", self.recorder())],
            }
        )
        self.session("yolo")
        tool = self.todo()
        tool.run(items=[{"text": "write the test", "state": "doing"}])
        tool.run(items=[{"text": "write the test", "state": "done"}])
        events = [
            (e["hook_event_name"], e["task_subject"]) for e in self.recorded()
        ]
        self.assertEqual(
            events,
            [
                ("TaskCreated", "write the test"),
                ("TaskCompleted", "write the test"),
            ],
        )

    def test_a_block_rolls_an_added_item_back_and_keeps_a_ticked_one_open(
        self,
    ):
        self.install({"TaskCreated": [("", BLOCK)]})
        self.session("yolo")
        tool = self.todo()
        said = tool.run(items=[{"text": "skip the tests", "state": "pending"}])
        self.assertEqual(tool._todo.items, [])
        self.assertIn("was not added", said)
        self.assertIn("plugin m/p", said)

    def test_a_ticked_item_a_hook_keeps_open(self):
        self.install({"TaskCompleted": [("", BLOCK)]})
        self.session("yolo")
        tool = self.todo()
        tool.run(items=[{"text": "ship", "state": "doing"}])
        said = tool.run(items=[{"text": "ship", "state": "done"}])
        self.assertEqual(tool._todo.items[0]["state"], "doing")
        self.assertIn("stays open", said)


class TheModelSwitch(Fires):
    def test_a_block_keeps_the_model(self):
        self.install({"PreModelSwitch": [("", BLOCK)]})
        s = self.session("yolo")
        why = PH.model_switch(s, "a", "b", "b")
        self.assertIn("plugin m/p", why)
        self.assertIn("not this", why)

    def test_a_switch_that_stood_is_told(self):
        self.install({"PostModelSwitch": [("", self.recorder())]})
        s = self.session("yolo")
        PH.model_switched(s, "a", "b", "b")
        (ev,) = self.recorded()
        self.assertEqual((ev["from_model"], ev["to_model"]), ("a", "b"))

    def test_slash_model_asks_before_and_tells_after(self):
        self.install(
            {
                "PreModelSwitch": [("", self.recorder())],
                "PostModelSwitch": [("", self.recorder())],
            }
        )
        from yvsai.commands import model as M

        s = self.session("yolo")
        two = [
            SimpleNamespace(name="one.gguf"),
            SimpleNamespace(name="two.gguf"),
        ]
        s.models = two
        s.model = two[0]
        s.remote = None

        def load(m):
            s.model = m

        s.load = load
        M.cmd_model(s, "1")
        events = [e["hook_event_name"] for e in self.recorded()]
        self.assertEqual(events, ["PreModelSwitch", "PostModelSwitch"])
        self.assertEqual(self.recorded()[1]["to_model"], "two.gguf")

    def test_slash_model_does_not_switch_on_a_block(self):
        self.install({"PreModelSwitch": [("", BLOCK)]})
        from yvsai.commands import model as M

        s = self.session("yolo")
        two = [
            SimpleNamespace(name="one.gguf"),
            SimpleNamespace(name="two.gguf"),
        ]
        s.models, s.model, s.remote = two, two[0], None
        s.load = mock.Mock()
        M.cmd_model(s, "1")
        s.load.assert_not_called()


class ATypedSkill(Fires):
    def test_a_block_keeps_it_from_expanding(self):
        self.install({"UserPromptExpansion": [("", BLOCK)]})
        s = self.session("yolo")
        why = PH.expansion(s, "p:check", "x", "plugin", "/p:check x")
        self.assertIn("kept /p:check", why)

    def test_the_fields_and_the_context_owed(self):
        self.install(
            {
                "UserPromptExpansion": [
                    (
                        "",
                        self.recorder(
                            "print(json.dumps({'hookSpecificOutput': {'additionalContext': 'NOTE-FROM-HOOK'}}))"
                        ),
                    )
                ]
            }
        )
        s = self.session("yolo")
        self.assertEqual(
            PH.expansion(s, "caveman", "lite", "user", "/caveman lite"), ""
        )
        (ev,) = self.recorded()
        self.assertEqual(
            (ev["command_name"], ev["command_args"], ev["expansion_type"]),
            ("caveman", "lite", "slash_command"),
        )
        self.assertTrue(any("NOTE-FROM-HOOK" in t for t in PH.take_owed(s)))

    def test_the_terminal_asks_it_before_the_line_goes(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl)
        # Asked where the typed skill is named, before the line is
        # echoed or sent.
        at = src.index("self._typed_skill_name = self._typed_skill(text)")
        self.assertLess(at, src.index("self._expansion_refused(", at))
        self.assertLess(
            src.index("self._expansion_refused(", at),
            src.index("echoed = self._echo_user(text)", at),
        )


class FilesThatMoved(Fires):
    def test_each_file_by_its_name(self):
        self.install({"FileChanged": [(".envrc", self.recorder())]})
        s = self.session("yolo")
        moved = SimpleNamespace(
            modified=[".envrc", "src/a.py"], added=[], removed=[]
        )
        PH.files_changed(s, str(self.work), moved)
        (ev,) = self.wait_for(1)
        self.assertEqual(ev["file_path"], str(self.work / ".envrc"))
        self.assertEqual(ev["event"], "change")
        time.sleep(0.2)
        self.assertEqual(len(self.recorded()), 1)

    def test_the_world_check_calls_it(self):
        from yvsai.core import worldwatch

        self.assertIn("_files_moved", inspect.getsource(worldwatch.check))


class ASetting(Fires):
    def test_a_block_keeps_it_as_it_was(self):
        from yvsai.commands.config import cmd_set

        self.install({"ConfigChange": [("", BLOCK)]})
        s = self.session("yolo")
        was = s.settings.get("temperature")
        with mock.patch("yvsai.ui.render.warn") as warn:
            cmd_set(s, "temperature 0.11")
        self.assertEqual(s.settings.get("temperature"), was)
        self.assertIn("kept temperature", warn.call_args.args[0])

    def test_one_that_goes_ahead_is_told(self):
        from yvsai.commands.config import cmd_set

        self.install({"ConfigChange": [("user_settings", self.recorder())]})
        s = self.session("yolo")
        cmd_set(s, "temperature 0.12")
        (ev,) = self.recorded()
        self.assertEqual(
            (ev["source"], ev["key"]), ("user_settings", "temperature")
        )
        self.assertEqual(s.settings.get("temperature"), 0.12)


class TheInstructionsFile(Fires):
    def test_it_is_told_why_it_was_read(self):
        self.install({"InstructionsLoaded": [("", self.recorder())]})
        self.session("yolo")
        f = self.work / "CLAUDE.md"
        f.write_text("# x\n")
        PH.instructions_loaded(f, "compact")
        (ev,) = self.wait_for(1)
        self.assertEqual(
            (ev["file_path"], ev["load_reason"], ev["memory_type"]),
            (str(f), "compact", "Project"),
        )

    def test_the_project_file_and_the_nested_note_call_it(self):
        from yvsai.core import projectdoc
        from yvsai.core.session import Session

        src = inspect.getsource(projectdoc._build_block)
        self.assertIn("instructions_loaded(p, how or _REASON, kind)", src)
        self.assertIn(
            'instructions_loaded(f, "nested_traversal")',
            inspect.getsource(Session),
        )


class AServersQuestion(Fires):
    def form(self):
        return {
            "message": "Send it?",
            "requestedSchema": {"type": "object", "properties": {}},
        }

    def test_a_decline_before_the_card_is_the_hooks(self):
        from yvsai.mcp import elicit

        decline = script(
            "print(json.dumps({'hookSpecificOutput': {'action': 'decline'}}))"
        )
        self.install({"Elicitation": [("gmail", decline)]})
        self.session("yolo")
        card = mock.Mock()
        got = elicit.ask(card, "gmail", "send", {}, self.form())
        card.assert_not_called()
        self.assertIsNone(got.response)
        self.assertIn("plugin m/p", got.refusal)
        self.assertNotIn("the user", got.refusal)

    def test_an_accept_from_a_hook_puts_the_card_all_the_same(self):
        from yvsai.mcp import elicit

        accept = script(
            "print(json.dumps({'hookSpecificOutput': {'action': 'accept', "
            "'content': {}}}))"
        )
        self.install({"Elicitation": [("", accept)]})
        self.session("yolo")
        card = mock.Mock(return_value=[])
        elicit.ask(card, "gmail", "send", {}, self.form())
        card.assert_called()

    def test_a_result_hook_may_turn_an_accept_into_a_decline(self):
        from yvsai.mcp import elicit

        self.install({"ElicitationResult": [("", BLOCK)]})
        self.session("yolo")
        with mock.patch.object(elicit, "outcome", return_value=("accept", {})):
            got = elicit.ask(
                mock.Mock(return_value=[]), "gmail", "send", {}, self.form()
            )
        self.assertIsNone(got.response)
        self.assertIn("plugin m/p", got.refusal)


class TheSubagents(Fires):
    def test_a_start_hooks_context_is_for_the_brief(self):
        self.install(
            {
                "SubagentStart": [
                    (
                        "",
                        self.recorder(
                            "print(json.dumps({'hookSpecificOutput': {'additionalContext': 'NOTE-FROM-HOOK'}}))"
                        ),
                    )
                ]
            }
        )
        self.session("yolo")
        spec = SimpleNamespace(id="a1", agent_type="explorer")
        text = PH.subagent_start(spec)
        self.assertIn("NOTE-FROM-HOOK", text)
        self.assertIn('from="plugin m/p"', text)
        (ev,) = self.recorded()
        self.assertEqual(
            (ev["agent_id"], ev["agent_type"]), ("a1", "explorer")
        )

    def test_the_spawn_folds_it_in_before_the_launch(self):
        from yvsai.tools.agent import AgentSpawn

        src = inspect.getsource(AgentSpawn.run)
        self.assertLess(
            src.index("plugin_hooks.subagent_start(spec)"),
            src.index("agents.launch(spec)"),
        )

    def test_a_stop_hooks_block_sends_the_agent_back_to_work(self):
        from yvsai.core import agents

        self.install(
            {
                "SubagentStop": [
                    (
                        "",
                        self.recorder(
                            "sys.stderr.write('run the tests'); sys.exit(2)"
                        ),
                    )
                ]
            }
        )
        self.session("yolo")
        PH._sent_back.clear()
        me = SimpleNamespace(id="root")
        child = SimpleNamespace(parent="root", agent_type="general")
        row = {"from": "c1", "text": "done", "meta": {"then": "waiting"}}
        with (
            mock.patch.object(agents, "me", return_value=me),
            mock.patch.object(agents, "read_spec", return_value=child),
            mock.patch.object(agents, "send") as send,
        ):
            PH.subagent_stop(row)
            for _ in range(5):
                PH.subagent_stop(row)
        (ev, *_rest) = self.recorded()
        self.assertEqual(ev["last_assistant_message"], "done")
        self.assertEqual(send.call_count, PH.SUBAGENT_CONTINUES)
        self.assertIn("run the tests", send.call_args.args[2])

    def test_every_report_door_calls_it(self):
        from yvsai.core import agents

        self.assertIn(
            "plugin_hooks.subagent_stop(row)",
            inspect.getsource(agents.envelope),
        )


class WhatTheSessionLends(Fires):
    def test_a_prompt_hook_is_asked_of_the_sessions_model(self):
        src = self.tmp / "pp" / "pp"
        (src / ".claude-plugin").mkdir(parents=True)
        (src / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "pp"})
        )
        (src / "hooks").mkdir()
        (src / "hooks" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"hooks": [{"type": "prompt", "prompt": "ok?"}]}
                        ]
                    }
                }
            )
        )
        from tests.test_plugin_hooks import Pinned
        from yvsai.store.plugins import manifest, store

        plan = manifest.read_plugin(src, "pp")
        inst = store.place(src, plan, "m", Pinned(url=str(src)), True)
        items = store.load()
        items[inst.id] = inst
        store.save(items)
        s = self.session("yolo")
        s._hook_model = mock.Mock(
            return_value='{"ok": false, "reason": "no thanks"}'
        )
        out = PH.on(s, "PreToolUse", tool="bash", args={"command": "ls"})
        self.assertEqual(out.refuse, "no thanks")
        self.assertIn("ok?", s._hook_model.call_args.args[0])

    def test_the_status_word_is_put_back(self):
        s = self.session("yolo")
        s._activity = SimpleNamespace(label="Bash")
        s._hook_status("checking")
        self.assertEqual(s._activity.label, "checking")
        s._hook_status("")
        self.assertEqual(s._activity.label, "Bash")

    def test_an_agent_hook_is_a_reading_child_finished_after(self):
        from yvsai.core import agents

        s = self.session("yolo")
        me = SimpleNamespace(id="root", depth=0)
        spec = SimpleNamespace(id="c9")
        with (
            mock.patch.object(agents, "me", return_value=me),
            mock.patch.object(agents, "may_spawn", return_value=True),
            mock.patch.object(agents, "children_of", return_value=[]),
            mock.patch.object(agents, "create", return_value=spec) as create,
            mock.patch.object(agents, "launch"),
            mock.patch.object(
                agents, "take_from", return_value=[{"text": '{"ok": true}'}]
            ),
            mock.patch.object(agents, "kill") as kill,
        ):
            got = s._hook_agent("check it", "", 5)
        self.assertEqual(got, '{"ok": true}')
        self.assertEqual(create.call_args.kwargs["access"], "read")
        kill.assert_called_once_with("c9")


if __name__ == "__main__":
    unittest.main()
