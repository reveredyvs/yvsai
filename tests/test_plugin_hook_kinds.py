from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_plugin_manifest import Case  # noqa: E402
from yvsai.store.plugins import card, runs  # noqa: E402
from yvsai.store.plugins import manifest as m  # noqa: E402

NEW_EVENTS = (
    "PostToolUseFailure",
    "PostToolBatch",
    "SubagentStart",
    "SubagentStop",
    "PostCompact",
    "StopFailure",
    "PreModelSwitch",
    "PostModelSwitch",
    "Elicitation",
    "ElicitationResult",
    "UserPromptExpansion",
    "FileChanged",
    "ConfigChange",
    "InstructionsLoaded",
    "TaskCreated",
    "TaskCompleted",
    "PermissionRequest",
    "PreModelRequest",
    "PostModelRequest",
    "Interrupt",
)

# Named on the card and never fired: each has no moment here.
STILL_SKIPPED = (
    "PermissionDenied",
    "PreSkillShellCommand",
    "Setup",
    "TeammateIdle",
    "WorktreeCreate",
    "WorktreeRemove",
    "MessageDisplay",
    "CwdChanged",
)


class Reader(Case):
    def read(self, table: dict, servers: dict | None = None) -> m.Plan:
        files = {
            ".claude-plugin/plugin.json": {"name": "p"},
            "hooks/hooks.json": {"hooks": table},
        }
        if servers is not None:
            files[".mcp.json"] = {"mcpServers": servers}
        return m.read_plugin(self.plugin(files))

    def one(self, event: str, handler: dict, **group) -> m.Plan:
        return self.read({event: [{**group, "hooks": [handler]}]})


class EveryEventThatMeansSomething(Reader):
    def test_each_new_event_is_read(self):
        table = {
            ev: [{"hooks": [{"type": "command", "command": "x"}]}]
            for ev in NEW_EVENTS + STILL_SKIPPED
        }
        plan = self.read(table)
        self.clean(plan)
        self.assertEqual(
            sorted(h.event for h in plan.hooks), sorted(NEW_EVENTS)
        )
        self.assertEqual(plan.skipped_events, sorted(STILL_SKIPPED))

    def test_the_eight_are_still_read(self):
        for ev in (
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "Stop",
            "PreCompact",
            "SessionEnd",
            "Notification",
        ):
            self.assertIn(ev, m.EVENTS_USED)


class TheHandlerTypes(Reader):
    def test_an_http_handler(self):
        plan = self.one(
            "PostToolUse",
            {
                "type": "http",
                "url": "https://hooks.example.com/post",
                "headers": {"X-Team": "a"},
            },
        )
        self.clean(plan)
        (h,) = plan.hooks
        self.assertEqual(h.type, "http")
        self.assertEqual(h.url, "https://hooks.example.com/post")
        self.assertEqual(h.headers, {"X-Team": "a"})
        self.assertEqual(h.timeout, 600.0)

    def test_an_http_handler_needs_an_http_address(self):
        for url in ("file:///etc/passwd", "ftp://x.example/", "", 3):
            plan = self.one("Stop", {"type": "http", "url": url})
            self.assertTrue(plan.problems, url)

    def test_an_mcp_tool_handler_on_its_own_server(self):
        plan = self.read(
            {
                "PostToolUse": [
                    {
                        "hooks": [
                            {
                                "type": "mcp_tool",
                                "server": "plugin:p:lint",
                                "tool": "check",
                                "input": {"path": "${tool_input.file_path}"},
                            }
                        ]
                    }
                ]
            },
            servers={"lint": {"command": "lint-server"}},
        )
        self.clean(plan)
        (h,) = plan.hooks
        self.assertEqual(h.type, "mcp_tool")
        # The plugin's own server by its key, however the handler
        # spelled it.
        self.assertEqual(h.server, "lint")
        self.assertEqual(h.tool, "check")
        self.assertEqual(h.input, {"path": "${tool_input.file_path}"})

    def test_an_mcp_tool_handler_on_another_server_is_not_run(self):
        plan = self.read(
            {
                "PostToolUse": [
                    {
                        "hooks": [
                            {
                                "type": "mcp_tool",
                                "server": "github",
                                "tool": "create_issue",
                            }
                        ]
                    }
                ]
            },
            servers={"lint": {"command": "lint-server"}},
        )
        self.clean(plan)
        self.assertEqual(plan.hooks, [])
        self.assertTrue(
            any("github" in u and "own" in u for u in plan.unused),
            plan.unused,
        )

    def test_prompt_and_agent_handlers(self):
        plan = self.read(
            {
                "Stop": [
                    {
                        "hooks": [
                            {"type": "prompt", "prompt": "done? $ARGUMENTS"},
                            {
                                "type": "agent",
                                "prompt": "verify the tests ran",
                                "model": "haiku",
                            },
                        ]
                    }
                ]
            }
        )
        self.clean(plan)
        p, a = plan.hooks
        self.assertEqual(
            (p.type, p.prompt, p.timeout), ("prompt", "done? $ARGUMENTS", 30.0)
        )
        self.assertEqual(
            (a.type, a.model, a.timeout), ("agent", "haiku", 60.0)
        )

    def test_a_prompt_handler_with_no_prompt_is_a_problem(self):
        plan = self.one("Stop", {"type": "prompt"})
        self.assertTrue(plan.problems)

    def test_an_unknown_type_is_named(self):
        plan = self.one("Stop", {"type": "carrier-pigeon"})
        self.clean(plan)
        self.assertEqual(plan.hooks, [])
        self.assertTrue(any("carrier-pigeon" in u for u in plan.unused))


class TheFieldsAround(Reader):
    def test_if_is_read_and_two_handlers_it_tells_apart_are_two(self):
        plan = self.read(
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "x",
                                "if": "Bash(git *)",
                            },
                            {
                                "type": "command",
                                "command": "x",
                                "if": "Bash(rm *)",
                            },
                        ],
                    }
                ]
            }
        )
        self.clean(plan)
        self.assertEqual(
            [h.if_ for h in plan.hooks], ["Bash(git *)", "Bash(rm *)"]
        )
        self.assertNotIn("hooks.PreToolUse.if", plan.dropped_keys)

    def test_an_if_that_is_not_a_rule_is_a_problem(self):
        plan = self.one(
            "PreToolUse", {"type": "command", "command": "x", "if": "rm *"}
        )
        self.assertTrue(plan.problems)

    def test_the_exec_form_is_a_list_with_no_shell(self):
        plan = self.one(
            "PostToolUse",
            {
                "type": "command",
                "command": "node",
                "args": ["${CLAUDE_PLUGIN_ROOT}/fmt.js", "--fix"],
            },
        )
        self.clean(plan)
        self.assertEqual(
            plan.hooks[0].command,
            ["node", "${CLAUDE_PLUGIN_ROOT}/fmt.js", "--fix"],
        )

    def test_on_failure_and_status_message(self):
        plan = self.one(
            "PreToolUse",
            {
                "type": "command",
                "command": "x",
                "onFailure": "block",
                "statusMessage": "checking the call",
            },
        )
        self.clean(plan)
        h = plan.hooks[0]
        self.assertEqual(
            (h.on_failure, h.status), ("block", "checking the call")
        )
        self.assertEqual(plan.dropped_keys, [])

    def test_an_on_failure_that_is_not_one_of_the_two(self):
        plan = self.one(
            "Stop", {"type": "command", "command": "x", "onFailure": "explode"}
        )
        self.assertTrue(plan.problems)


class TheTimeouts(Reader):
    def test_the_defaults_by_type(self):
        self.assertEqual(m.Handler("Stop").timeout, 600.0)
        self.assertEqual(m.Handler("Stop", type="http").timeout, 600.0)
        self.assertEqual(m.Handler("Stop", type="mcp_tool").timeout, 600.0)
        self.assertEqual(m.Handler("Stop", type="prompt").timeout, 30.0)
        self.assertEqual(m.Handler("Stop", type="agent").timeout, 60.0)

    def test_the_events_claude_code_lowers(self):
        for ev in ("UserPromptSubmit", "PreModelSwitch", "PostModelSwitch"):
            self.assertEqual(m.Handler(ev).timeout, 30.0, ev)
        self.assertEqual(m.Handler("Interrupt").timeout, 1.0)

    def test_a_plugins_own_value_has_no_cap(self):
        self.assertEqual(m.Handler("Stop", timeout=1800).timeout, 1800.0)
        self.assertFalse(hasattr(m, "HOOK_CAP"))

    def test_a_value_that_is_not_a_time_is_the_default(self):
        for bad in (0, -3, float("nan"), True, "60"):
            self.assertEqual(m.Handler("Stop", timeout=bad).timeout, 600.0)


class WhatRunsAndTheCard(Reader):
    def test_a_plain_command_line_is_as_it_was(self):
        plan = self.one("Stop", {"type": "command", "command": "x"})
        self.assertEqual(
            runs._hook_lines(plan), ['hook Stop matcher="" shell=bash: x']
        )

    def test_the_new_fields_are_in_the_digest(self):
        a = self.one("Stop", {"type": "http", "url": "https://a.example/h"})
        b = self.one("Stop", {"type": "http", "url": "https://b.example/h"})
        self.assertNotEqual(runs._hook_lines(a), runs._hook_lines(b))
        c = self.one(
            "PreToolUse",
            {"type": "command", "command": "x", "if": "Bash(a *)"},
        )
        d = self.one(
            "PreToolUse",
            {"type": "command", "command": "x", "if": "Bash(b *)"},
        )
        self.assertNotEqual(runs._hook_lines(c), runs._hook_lines(d))
        e = self.one("Stop", {"type": "prompt", "prompt": "one"})
        f = self.one("Stop", {"type": "prompt", "prompt": "two"})
        self.assertNotEqual(runs._hook_lines(e), runs._hook_lines(f))

    def test_the_card_says_an_http_hook_sends_data_away(self):
        plan = self.one(
            "PostToolUse",
            {"type": "http", "url": "https://hooks.example.com/x"},
        )
        rows = "\n".join(card._hooks(plan, str(plan.root), "/data"))
        self.assertIn("https://hooks.example.com/x", rows)
        self.assertIn("leaves this machine", rows)

    def test_the_card_names_a_prompt_and_an_if(self):
        plan = self.read(
            {
                "PreToolUse": [
                    {
                        "hooks": [
                            {"type": "prompt", "prompt": "is this safe?"},
                            {
                                "type": "command",
                                "command": "x",
                                "if": "Bash(rm *)",
                            },
                        ]
                    }
                ]
            }
        )
        rows = "\n".join(card._hooks(plan, str(plan.root), "/data"))
        self.assertIn("is this safe?", rows)
        self.assertIn("Bash(rm *)", rows)


if __name__ == "__main__":
    unittest.main()
