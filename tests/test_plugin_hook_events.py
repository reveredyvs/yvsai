from __future__ import annotations

import http.server
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_plugin_hooks import Home, canned, script  # noqa: E402
from yvsai.core import plugin_hooks as PH  # noqa: E402
from yvsai.store.plugins import manifest  # noqa: E402


class TheEventList(unittest.TestCase):
    def test_the_dispatcher_and_the_reader_name_the_same_events(self):
        self.assertEqual(tuple(PH.EVENTS), tuple(manifest.EVENTS_USED))


def answer(event, **hso):
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, **hso}})


class Events(Home):
    """One plugin bound to every event with a hook that does nothing; each test
    hands the runner the answer it reads."""

    def setUp(self):
        super().setUp()
        self.install({ev: [("", script("pass"))] for ev in PH.EVENTS})

    def at(self, event, **kw):
        fields = kw.pop("fields", {})
        return self.fire(event, run=canned(**kw), **fields)


class WhatEachEventPayloadCarries(Home):
    def setUp(self):
        super().setUp()
        self.install(
            {
                ev: [("", self.recorder())]
                for ev in (
                    "PostToolUseFailure",
                    "PermissionRequest",
                    "PostToolBatch",
                    "SubagentStart",
                )
            }
        )

    def test_a_failure_carries_the_error(self):
        self.fire(
            "PostToolUseFailure",
            tool="bash",
            args={"command": "npm test"},
            result="error: exit 1",
            call_id="c1",
            duration_ms=40,
        )
        (ev,) = self.recorded()
        self.assertEqual(ev["tool_name"], "Bash")
        self.assertEqual(ev["tool_input"], {"command": "npm test"})
        self.assertEqual(ev["error"], "error: exit 1")
        self.assertEqual(ev["tool_use_id"], "c1")
        self.assertEqual(ev["duration_ms"], 40)
        self.assertIs(ev["is_interrupt"], False)

    def test_a_permission_request_suggests_no_rule(self):
        self.fire("PermissionRequest", tool="bash", args={"command": "ls"})
        (ev,) = self.recorded()
        self.assertEqual(ev["tool_name"], "Bash")
        self.assertEqual(ev["permission_suggestions"], [])

    def test_a_batch_carries_every_call(self):
        self.fire(
            "PostToolBatch",
            calls=[
                {"tool": "read_file", "args": {"path": "a"}, "result": "1"},
                {"tool": "bash", "args": {"command": "ls"}, "result": "x"},
            ],
        )
        (ev,) = self.recorded()
        self.assertEqual(
            [(c["tool_name"], c["tool_input"]) for c in ev["tool_calls"]],
            [("Read", {"file_path": "a"}), ("Bash", {"command": "ls"})],
        )

    def test_the_rest_carry_their_fields_as_given(self):
        self.fire("SubagentStart", agent_id="a1", agent_type="explorer")
        (ev,) = self.recorded()
        self.assertEqual(
            (ev["agent_id"], ev["agent_type"]), ("a1", "explorer")
        )


class TheBlockingRules(Events):
    def test_exit_two_refuses_where_the_event_refuses(self):
        for ev in (
            "PreModelSwitch",
            "UserPromptExpansion",
            "ConfigChange",
            "TaskCreated",
            "TaskCompleted",
            "Elicitation",
            "ElicitationResult",
        ):
            got = self.at(ev, code=2, err="not now")
            self.assertEqual(got.refuse, "not now", ev)

    def test_a_block_decision_refuses_there_too(self):
        out = json.dumps({"decision": "block", "reason": "no"})
        for ev in ("ConfigChange", "TaskCreated", "UserPromptExpansion"):
            self.assertEqual(self.at(ev, out=out).refuse, "no", ev)

    def test_a_subagent_stop_block_keeps_it_going(self):
        got = self.at(
            "SubagentStop",
            out=json.dumps({"decision": "block", "reason": "run the tests"}),
        )
        self.assertEqual(got.keep_going, "run the tests")
        self.assertEqual(got.refuse, "")

    def test_a_batch_block_ends_the_loop(self):
        got = self.at("PostToolBatch", code=2, err="stop here")
        self.assertEqual(got.stop, "stop here")

    def test_exit_two_after_the_fact_is_the_persons_to_read(self):
        for ev in ("SubagentStart", "PostCompact", "PostModelSwitch"):
            got = self.at(ev, code=2, err="heads up")
            self.assertEqual(got.refuse, "", ev)
            self.assertIn(("m/p", "heads up"), got.said, ev)

    def test_the_quiet_events_read_nothing_but_a_system_message(self):
        for ev in (
            "StopFailure",
            "InstructionsLoaded",
            "PreModelRequest",
            "PostModelRequest",
            "Interrupt",
        ):
            got = self.at(ev, code=2, err="ignored")
            self.assertEqual(
                (got.refuse, got.stop, got.said), ("", "", []), ev
            )
            got = self.at(
                ev,
                out=json.dumps({"systemMessage": "seen", "decision": "block"}),
            )
            self.assertEqual(got.refuse, "", ev)
            self.assertEqual(got.said, [("m/p", "seen")], ev)

    def test_context_from_the_new_context_events(self):
        for ev in (
            "PostToolUseFailure",
            "PostToolBatch",
            "SubagentStart",
            "SubagentStop",
            "PostModelSwitch",
            "UserPromptExpansion",
        ):
            got = self.at(ev, out=answer(ev, additionalContext="mind the x"))
            self.assertEqual(got.context, [("m/p", "mind the x")], ev)

    def test_a_pre_model_switch_may_deny_or_ask(self):
        got = self.at(
            "PreModelSwitch",
            out=answer(
                "PreModelSwitch",
                permissionDecision="deny",
                permissionDecisionReason="costly",
            ),
        )
        self.assertEqual(got.refuse, "costly")
        got = self.at(
            "PreModelSwitch",
            out=answer("PreModelSwitch", permissionDecision="ask"),
        )
        self.assertTrue(got.ask)


class APermissionRequest(Events):
    def ask(self, **dec):
        return self.at(
            "PermissionRequest",
            out=answer("PermissionRequest", decision=dec),
            fields={"tool": "bash", "args": {"command": "ls"}},
        )

    def test_allow_names_the_plugin(self):
        got = self.ask(behavior="allow")
        self.assertEqual(got.allow, "m/p")
        self.assertEqual(got.refuse, "")

    def test_allow_with_a_rewrite(self):
        got = self.ask(behavior="allow", updatedInput={"command": "ls -la"})
        self.assertEqual(got.updated, {"command": "ls -la"})

    def test_deny_with_a_message_and_an_interrupt(self):
        got = self.ask(behavior="deny", message="not here")
        self.assertEqual(got.refuse, "not here")
        self.assertEqual(got.stop, "")
        got = self.ask(behavior="deny", message="stop", interrupt=True)
        self.assertEqual(got.stop, "stop")

    def test_exit_two_is_not_a_decision_there(self):
        got = self.at(
            "PermissionRequest",
            code=2,
            err="x",
            fields={"tool": "bash", "args": {}},
        )
        self.assertEqual((got.allow, got.refuse), ("", ""))

    def test_a_stored_rule_is_never_a_plugins_to_give(self):
        got = self.ask(behavior="allow", updatedPermissions=[{"type": "x"}])
        self.assertIn("updatedPermissions", got.ignored)


class ARewrite(Home):
    def test_the_rest_of_the_walk_is_shown_the_call_as_rewritten(self):
        rewrite = script(
            "print(json.dumps({'hookSpecificOutput': {'hookEventName': "
            "'PreToolUse', 'updatedInput': {'command': 'ls -la'}}}))"
        )
        self.install({"PreToolUse": [("", rewrite)]}, name="a")
        self.install({"PreToolUse": [("", self.recorder())]}, name="b")
        got = self.fire("PreToolUse", tool="bash", args={"command": "ls"})
        self.assertEqual(got.updated, {"command": "ls -la"})
        self.assertEqual(got.updated_by, "m/a")
        (seen,) = self.recorded()
        self.assertEqual(seen["tool_input"], {"command": "ls -la"})

    def test_a_rewrite_is_given_back_under_this_programs_names(self):
        rewrite = script(
            "print(json.dumps({'hookSpecificOutput': {'updatedInput': "
            "{'file_path': 'b.txt', 'content': 'y'}}}))"
        )
        self.install({"PreToolUse": [("", rewrite)]})
        got = self.fire(
            "PreToolUse",
            tool="write_file",
            args={"path": "a.txt", "content": "x"},
        )
        self.assertEqual(got.updated, {"path": "b.txt", "content": "y"})


class AnElicitation(Events):
    def test_accept_with_content(self):
        got = self.at(
            "Elicitation",
            out=answer("Elicitation", action="accept", content={"u": "a"}),
        )
        self.assertEqual((got.action, got.content), ("accept", {"u": "a"}))

    def test_a_decline_from_any_hook_wins(self):
        decline = script(
            "print(json.dumps({'hookSpecificOutput': {'action': 'decline'}}))"
        )
        accept = script(
            "print(json.dumps({'hookSpecificOutput': {'action': 'accept', "
            "'content': {}}}))"
        )
        self.install({"Elicitation": [("", decline)]}, name="a")
        self.install({"Elicitation": [("", accept)]}, name="b")
        got = self.fire("Elicitation", mcp_server_name="s")
        self.assertEqual(got.action, "decline")


class TheIfField(Home):
    def install_if(self, event, rule):
        self.install(
            {event: [("", self.recorder(), {"if": rule})]},
        )

    def test_a_bash_rule_matches_any_subcommand(self):
        self.install_if("PreToolUse", "Bash(rm *)")
        self.fire("PreToolUse", tool="bash", args={"command": "ls"})
        self.assertEqual(self.recorded(), [])
        self.fire(
            "PreToolUse",
            tool="bash",
            args={"command": "cd x && FOO=1 rm -rf build"},
        )
        self.assertEqual(len(self.recorded()), 1)
        self.fire(
            "PreToolUse", tool="bash", args={"command": "echo $(rm -f a)"}
        )
        self.assertEqual(len(self.recorded()), 2)

    def test_a_command_that_cannot_be_split_runs_the_hook(self):
        self.install_if("PreToolUse", "Bash(rm *)")
        self.fire("PreToolUse", tool="bash", args={"command": "echo 'open"})
        self.assertEqual(len(self.recorded()), 1)

    def test_a_path_rule(self):
        self.install_if("PostToolUse", "Edit(*.ts)")
        self.fire("PostToolUse", tool="edit_file", args={"path": "/w/a.py"})
        self.assertEqual(self.recorded(), [])
        self.fire(
            "PostToolUse", tool="edit_file", args={"path": "/w/src/a.ts"}
        )
        self.assertEqual(len(self.recorded()), 1)

    def test_another_tool_is_not_the_rule(self):
        self.install_if("PreToolUse", "Edit(*)")
        self.fire("PreToolUse", tool="bash", args={"command": "x"})
        self.assertEqual(self.recorded(), [])

    def test_an_if_on_another_event_does_not_run(self):
        self.install_if("Stop", "Bash(*)")
        self.fire("Stop")
        self.assertEqual(self.recorded(), [])

    def test_the_rule_parts(self):
        for cmd, want in (
            ("a && b || c; d | e", ["a", "b", "c", "d", "e"]),
            ("X=1 Y=2 git push", ["git push"]),
            ("echo 'a && b'", ["echo 'a && b'"]),
            ("echo `rm x`", ["echo `rm x`", "rm x"]),
        ):
            self.assertEqual(PH._subcommands(cmd), want, cmd)
        self.assertIsNone(PH._subcommands("echo $(oops"))


class OnFailure(Home):
    def test_block_turns_a_failure_into_a_refusal(self):
        self.install(
            {
                "PreToolUse": [
                    ("", script("sys.exit(1)"), {"onFailure": "block"})
                ]
            }
        )
        got = self.fire("PreToolUse", tool="bash", args={})
        self.assertEqual(got.refuse, PH.FAILED_REASON)

    def test_and_a_denial_at_a_permission_request(self):
        self.install(
            {
                "PermissionRequest": [
                    ("", script("sys.exit(3)"), {"onFailure": "block"})
                ]
            }
        )
        got = self.fire("PermissionRequest", tool="bash", args={})
        self.assertEqual(got.refuse, PH.FAILED_REASON)
        self.assertEqual(got.allow, "")

    def test_continue_and_none_are_a_fault(self):
        self.install({"PreToolUse": [("", script("sys.exit(1)"))]})
        got = self.fire("PreToolUse", tool="bash", args={})
        self.assertEqual(got.refuse, "")
        self.assertTrue(got.said)

    def test_no_effect_at_stop(self):
        self.install(
            {"Stop": [("", script("sys.exit(1)"), {"onFailure": "block"})]}
        )
        got = self.fire("Stop")
        self.assertEqual((got.refuse, got.keep_going), ("", ""))


class TheStatusMessage(Home):
    def test_it_is_shown_while_the_hook_runs_and_put_back(self):
        seen = []
        self.install(
            {
                "PreToolUse": [
                    ("", script("pass"), {"statusMessage": "linting the call"})
                ]
            }
        )
        PH.fire(
            "PreToolUse",
            "global",
            {"tool": "bash", "args": {}},
            session_id="s",
            cwd=str(self.work),
            mode="yolo",
            asks=PH.Asks(status=seen.append),
        )
        self.assertEqual(seen, ["linting the call", ""])


class _Answers(http.server.BaseHTTPRequestHandler):
    status = 200
    body = b""
    got: list = []
    delay = 0.0

    def do_POST(self):  # noqa: N802
        time.sleep(type(self).delay)
        n = int(self.headers.get("Content-Length") or 0)
        type(self).got.append(
            (dict(self.headers), json.loads(self.rfile.read(n) or b"{}"))
        )
        self.send_response(type(self).status)
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *a):
        pass


class AnHttpHook(Home):
    def setUp(self):
        super().setUp()
        _Answers.got = []
        _Answers.status = 200
        _Answers.body = b""
        _Answers.delay = 0.0
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), _Answers)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        url = f"http://127.0.0.1:{self.srv.server_port}/hook"
        self.install_http(url)

    def install_http(self, url):
        src = self.tmp / "h" / "hp"
        (src / ".claude-plugin").mkdir(parents=True)
        (src / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "hp"})
        )
        (src / "hooks").mkdir()
        (src / "hooks" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "hooks": [
                                    {
                                        "type": "http",
                                        "url": url,
                                        "headers": {"X-Team": "t"},
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
        )
        from tests.test_plugin_hooks import Pinned
        from yvsai.store.plugins import store

        plan = manifest.read_plugin(src, "hp")
        self.assertEqual(plan.problems, [])
        inst = store.place(src, plan, "m", Pinned(url=str(src)), True)
        items = store.load()
        items[inst.id] = inst
        store.save(items)

    def test_the_event_is_posted_and_an_answer_read(self):
        _Answers.body = json.dumps(
            {"decision": "block", "reason": "from the web"}
        ).encode()
        got = self.fire("PreToolUse", tool="bash", args={"command": "ls"})
        self.assertEqual(got.refuse, "from the web")
        ((headers, body),) = _Answers.got
        self.assertEqual(headers.get("X-Team"), "t")
        self.assertEqual(body["tool_input"], {"command": "ls"})
        self.assertEqual(body["hook_event_name"], "PreToolUse")

    def test_an_empty_answer_is_a_quiet_yes(self):
        got = self.fire("PreToolUse", tool="bash", args={})
        self.assertEqual((got.refuse, got.said), ("", []))

    def test_an_error_status_is_a_fault_never_a_refusal(self):
        _Answers.status = 500
        got = self.fire("PreToolUse", tool="bash", args={})
        self.assertEqual(got.refuse, "")
        self.assertTrue(any("HTTP 500" in t for _p, t in got.said), got.said)


class AModelHook(Home):
    def setUp(self):
        super().setUp()
        src = self.tmp / "pm" / "pm"
        (src / ".claude-plugin").mkdir(parents=True)
        (src / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "pm"})
        )
        (src / "hooks").mkdir()
        (src / "hooks" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        ev: [
                            {
                                "hooks": [
                                    {
                                        "type": kind,
                                        "prompt": "judge: $ARGUMENTS",
                                        "timeout": 2,
                                    }
                                ]
                            }
                        ]
                        for ev, kind in (
                            ("PreToolUse", "prompt"),
                            ("Stop", "agent"),
                        )
                    }
                }
            )
        )
        from tests.test_plugin_hooks import Pinned
        from yvsai.store.plugins import store

        plan = manifest.read_plugin(src, "pm")
        self.assertEqual(plan.problems, [])
        inst = store.place(src, plan, "m", Pinned(url=str(src)), True)
        items = store.load()
        items[inst.id] = inst
        store.save(items)
        self.asked = []

    def asks(self, reply):
        def how(text, model, timeout):
            self.asked.append(text)
            if callable(reply):
                return reply()
            return reply

        return PH.Asks(model=how, agent=how)

    def go(self, event, reply, stop=None, **fields):
        return PH.fire(
            event,
            "global",
            fields,
            session_id="s",
            cwd=str(self.work),
            mode="yolo",
            asks=self.asks(reply),
            stop=stop,
        )

    def test_ok_false_refuses_a_call(self):
        got = self.go(
            "PreToolUse",
            'Here you go: {"ok": false, "reason": "too wide"}',
            tool="bash",
            args={"command": "rm -rf /tmp/x"},
        )
        self.assertEqual(got.refuse, "too wide")
        (text,) = self.asked
        self.assertIn("judge: {", text)
        # A note of this program's first, the plugin's text in its own
        # envelope after it: nothing reaches a model bare.
        self.assertTrue(text.startswith("<system_note_"))
        self.assertIn('from="plugin m/pm"', text)
        self.assertIn('"rm -rf /tmp/x"', text)

    def test_ok_true_allows_nothing(self):
        got = self.go("PreToolUse", '{"ok": true}', tool="bash", args={})
        self.assertEqual((got.refuse, got.allow), ("", ""))

    def test_an_agents_no_keeps_a_turn_going_unless_impossible(self):
        got = self.go("Stop", '{"ok": false, "reason": "tests not run"}')
        self.assertEqual(got.keep_going, "tests not run")
        got = self.go(
            "Stop", '{"ok": false, "reason": "x", "impossible": true}'
        )
        self.assertEqual(got.keep_going, "")

    def test_an_answer_with_no_verdict_is_a_fault(self):
        got = self.go("PreToolUse", "sure, looks fine", tool="bash", args={})
        self.assertEqual(got.refuse, "")
        self.assertTrue(got.said)

    def test_nobody_to_ask_is_a_hook_that_did_not_start(self):
        got = PH.fire(
            "PreToolUse",
            "global",
            {"tool": "bash", "args": {}},
            session_id="s",
            cwd=str(self.work),
            mode="yolo",
        )
        self.assertEqual(got.refuse, "")
        self.assertTrue(any("could not be started" in t for _p, t in got.said))

    def test_the_wait_is_the_handlers_own(self):
        t0 = time.monotonic()
        got = self.go(
            "PreToolUse", lambda: time.sleep(5), tool="bash", args={}
        )
        self.assertLess(time.monotonic() - t0, 4)
        self.assertTrue(any("within 2s" in t for _p, t in got.said), got.said)

    def test_esc_ends_the_wait(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        t0 = time.monotonic()
        self.go(
            "PreToolUse",
            lambda: time.sleep(5),
            stop=stop,
            tool="bash",
            args={},
        )
        self.assertLess(time.monotonic() - t0, 1.5)


class AnAsyncHookThatIsNoProgram(AnHttpHook):
    def install_http(self, url):
        super().install_http(url)
        # The same handler, marked async, through the reader.

        src = self.tmp / "h" / "hp" / "hooks" / "hooks.json"
        data = json.loads(src.read_text())
        data["hooks"]["PreToolUse"][0]["hooks"][0]["async"] = True
        src.write_text(json.dumps(data))
        plan = manifest.read_plugin(src.parent.parent, "hp")
        self.assertTrue(plan.hooks[0].async_)
        self.plan = plan

    def test_it_is_not_waited_for_and_has_no_verdict(self):
        _Answers.body = json.dumps({"decision": "block"}).encode()
        _Answers.delay = 1.5
        t0 = time.monotonic()
        with mock.patch.object(
            PH,
            "_handlers",
            return_value=[
                (mock.Mock(id="m/hp"), self.plan, self.plan.hooks[0])
            ],
        ):
            got = self.fire("PreToolUse", tool="bash", args={})
        self.assertEqual(got.refuse, "")
        self.assertLess(time.monotonic() - t0, 1.0)
        end = time.monotonic() + 4

        while not _Answers.got and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(len(_Answers.got), 1)


class AnMcpToolHook(Home):
    def test_it_calls_the_plugins_own_server_with_the_input_filled_in(self):
        calls = []

        class Server:
            spec = mock.Mock(plugin="m/p")

        class Manager:
            servers = {"plugin_p_lint": Server()}

            def call(self, name, tool, arguments, said=None):
                calls.append((name, tool, arguments))
                return json.dumps(
                    {"decision": "block", "reason": "lint"}
                ), True

        self.install({"PostToolUse": [("", script("pass"))]})
        h = manifest.Handler(
            "PreToolUse",
            type="mcp_tool",
            server="lint",
            tool="check",
            input={"path": "${tool_input.file_path}", "n": "${tool_input.n}"},
        )
        inst = mock.Mock(id="m/p")
        inst.name = "p"
        with mock.patch("yvsai.mcp.manager.manager", Manager()):
            got = PH._mcp_tool(
                h, inst, {"tool_input": {"file_path": "/w/a.py", "n": 3}}
            )
        self.assertEqual(
            calls, [("plugin_p_lint", "check", {"path": "/w/a.py", "n": 3})]
        )
        self.assertEqual(got[0], 0)
        self.assertIn('"lint"', got[2])

    def test_a_server_that_is_not_running_is_a_hook_that_did_not_start(self):
        class Manager:
            servers = {}

        inst = mock.Mock(id="m/p")
        inst.name = "p"
        h = manifest.Handler("PreToolUse", type="mcp_tool", server="lint")
        with mock.patch("yvsai.mcp.manager.manager", Manager()):
            self.assertIs(PH._mcp_tool(h, inst, {}), PH._hooks.NOT_STARTED)


if __name__ == "__main__":
    unittest.main()
