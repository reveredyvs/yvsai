"""Reading a plugin folder into one plan."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store.plugins import manifest as m  # noqa: E402

SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"

SKILL = """---
name: {name}
description: A skill for the tests.
---

Do the thing.
"""


def build(root: Path, files: dict) -> Path:
    """Write `files` (relative path -> text, bytes or a JSON-able dict/list)
    under `root`."""
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        p = root / rel
        if rel.endswith("/"):
            p.mkdir(parents=True, exist_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, (dict, list)):
            p.write_text(json.dumps(body))
        elif isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(body)
    return root


def executable(p: Path) -> None:
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def plugin(self, files: dict, name: str = "plug") -> Path:
        return build(self.tmp / name, files)

    def clean(self, plan: m.Plan) -> None:
        self.assertEqual(plan.problems, [], plan.problems)


class TheThreeLayouts(Case):
    def test_agent_plugins_root_manifest(self):
        root = self.plugin(
            {
                "plugin.json": {
                    "$schema": SCHEMA,
                    "name": "ap",
                    "version": "1.0.0",
                },
                "skills/a/SKILL.md": SKILL.format(name="a"),
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.layout, "agent-plugins")
        self.assertEqual(plan.name, "ap")
        self.assertEqual(plan.version, "1.0.0")
        self.assertEqual(plan.root, root)
        self.assertEqual(plan.skills, [("ap:a", root / "skills/a/SKILL.md")])

    def test_claude_layout(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "cl"},
                "skills/a/SKILL.md": SKILL.format(name="a"),
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual((plan.layout, plan.name), ("claude", "cl"))
        self.assertEqual([n for n, _ in plan.skills], ["cl:a"])

    def test_codex_layout(self):
        root = self.plugin(
            {
                ".codex-plugin/plugin.json": {
                    "name": "cx",
                    "skills": "./skills/",
                },
                "skills/a/SKILL.md": SKILL.format(name="a"),
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual((plan.layout, plan.name), ("codex", "cx"))
        # `skills` ADDS to the default folder, and the manifest naming
        # the default folder again must not list each skill twice.
        self.assertEqual([n for n, _ in plan.skills], ["cx:a"])

    def test_a_bare_folder_is_named_after_itself(self):
        root = self.plugin(
            {"skills/a/SKILL.md": SKILL.format(name="a")}, name="my-tools"
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual((plan.layout, plan.name), ("bare", "my-tools"))
        self.assertEqual([n for n, _ in plan.skills], ["my-tools:a"])

    def test_a_bare_folder_takes_the_hint(self):
        # A cache folder is named for its pin, so the source's name is
        # what a bare plugin is called.
        root = self.plugin(
            {"skills/a/SKILL.md": SKILL.format(name="a")}, name="0fbfda5a91f4"
        )
        plan = m.read_plugin(root, name_hint="hinted")
        self.clean(plan)
        self.assertEqual(plan.name, "hinted")

    def test_agent_plugins_wins_over_the_others(self):
        root = self.plugin(
            {
                "plugin.json": {"$schema": SCHEMA, "name": "shared"},
                ".claude-plugin/plugin.json": {"name": "cl"},
                ".codex-plugin/plugin.json": {"name": "cx"},
            }
        )
        plan = m.read_plugin(root)
        self.assertEqual((plan.layout, plan.name), ("agent-plugins", "shared"))

    def test_claude_comes_before_codex(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "cl"},
                ".codex-plugin/plugin.json": {"name": "cx"},
            }
        )
        self.assertEqual(m.read_plugin(root).layout, "claude")

    def test_a_root_manifest_without_the_schema_falls_through(self):
        # coderabbit 1.3.0 carries a root plugin.json for another
        # reader, with no schema and a stale version; it is not the
        # shared format.
        root = self.plugin(
            {
                "plugin.json": {"name": "stale", "version": "1.2.1"},
                ".claude-plugin/plugin.json": {
                    "name": "coderabbit",
                    "version": "1.3.0",
                },
            }
        )
        plan = m.read_plugin(root)
        self.assertEqual(
            (plan.layout, plan.name, plan.version),
            ("claude", "coderabbit", "1.3.0"),
        )

    def test_another_schema_does_not_make_agent_plugins(self):
        # sentry's .claude-plugin manifest names the schemastore
        # schema.
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "$schema": "https://json.schemastore.org/"
                    "claude-code-plugin-manifest.json",
                    "name": "sentry",
                }
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.layout, "claude")

    def test_nothing_to_read_is_a_problem(self):
        root = self.plugin({"README.md": "hello"}, name="empty")
        plan = m.read_plugin(root)
        self.assertTrue(plan.problems)
        self.assertIn("manifest", plan.problems[0])

    def test_a_folder_that_is_not_there(self):
        plan = m.read_plugin(self.tmp / "nowhere")
        self.assertTrue(plan.problems)


def superpowers_like(case: Case) -> Path:
    return case.plugin(
        {
            ".claude-plugin/plugin.json": {
                "name": "sp",
                "description": "Core skills library",
                "version": "7.0.2",
                "author": {"name": "A. Author", "email": "a@example.org"},
                "homepage": "https://example.org/sp",
                "repository": "https://example.org/sp",
                "license": "MIT",
                "keywords": ["skills", "tdd"],
            },
            "skills/a/SKILL.md": SKILL.format(name="a"),
            "hooks/hooks.json": {
                "hooks": {
                    "SessionStart": [
                        {
                            "matcher": "startup|clear|compact",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": '"${CLAUDE_PLUGIN_ROOT}'
                                    '/hooks/run-hook.cmd" session-start',
                                    "powershell": '& "${CLAUDE_PLUGIN_ROOT}'
                                    '/hooks/run-hook.cmd" session-start',
                                    "shell": "bash",
                                    "async": False,
                                }
                            ],
                        }
                    ]
                }
            },
            "hooks/run-hook.cmd": "#!/bin/sh\necho hi\n",
            "AGENTS.md": "# for agents\n",
        },
        name="superpowers",
    )


def security_guidance_like(case: Case) -> Path:
    run = (
        'bash "${CLAUDE_PLUGIN_ROOT}/hooks/sg-python.sh" '
        '"${CLAUDE_PLUGIN_ROOT}/hooks/reminder.py"'
    )
    return case.plugin(
        {
            ".claude-plugin/plugin.json": {
                "name": "security-guidance",
                "version": "2.0.21",
                "author": {"name": "B. Author"},
            },
            "hooks/hooks.json": {
                "description": "pattern warnings on edits",
                "hooks": {
                    "SessionStart": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": run,
                                    "timeout": 180,
                                }
                            ]
                        }
                    ],
                    "UserPromptSubmit": [
                        {"hooks": [{"type": "command", "command": run}]}
                    ],
                    "PostToolUse": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": run,
                                    "timeout": 60,
                                }
                            ],
                            "matcher": "Edit|Write|MultiEdit|NotebookEdit",
                        },
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": run,
                                    "if": "Bash(git*commit*)",
                                    "asyncRewake": True,
                                    "rewakeMessage": "Background review",
                                    "rewakeSummary": "found issues",
                                },
                                {
                                    "type": "command",
                                    "command": run,
                                    "if": "Bash(git*push*)",
                                    "asyncRewake": True,
                                },
                            ],
                            "matcher": "Bash",
                        },
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": run,
                                    "asyncRewake": True,
                                }
                            ]
                        }
                    ],
                },
            },
            "hooks/sg-python.sh": "#!/bin/sh\n",
            "hooks/reminder.py": "print('x')\n",
        },
        name="security-guidance",
    )


class TheComponents(Case):
    def test_superpowers_shape(self):
        root = superpowers_like(self)
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.layout, "claude")
        self.assertEqual(plan.description, "Core skills library")
        self.assertEqual(plan.author, "A. Author")
        self.assertEqual(plan.skills, [("sp:a", root / "skills/a/SKILL.md")])
        self.assertEqual(
            plan.hooks,
            [
                m.Handler(
                    event="SessionStart",
                    matcher="startup|clear|compact",
                    command='"${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.cmd" '
                    "session-start",
                    shell="bash",
                    timeout=600.0,
                    async_=False,
                )
            ],
        )
        # `powershell` is the Windows spelling of the same handler and
        # is ignored by design, not dropped as unknown; the metadata
        # keys are known too.
        self.assertEqual(plan.dropped_keys, [])
        self.assertEqual(plan.skipped_events, [])
        # A plugin's own instructions file is named as not used.
        self.assertTrue(any("AGENTS.md" in u for u in plan.unused))

    def test_security_guidance_shape(self):
        plan = m.read_plugin(security_guidance_like(self))
        self.clean(plan)
        events = [(h.event, h.matcher) for h in plan.hooks]
        self.assertEqual(
            events,
            [
                ("SessionStart", ""),
                ("UserPromptSubmit", ""),
                ("PostToolUse", "Edit|Write|MultiEdit|NotebookEdit"),
                ("PostToolUse", "Bash"),
                ("PostToolUse", "Bash"),
                ("Stop", ""),
            ],
        )
        start, _, edits, commit, push, stop = plan.hooks
        self.assertEqual(
            (commit.if_, push.if_), ("Bash(git*commit*)", "Bash(git*push*)")
        )
        self.assertEqual(start.timeout, 180.0)
        self.assertEqual(edits.timeout, 60.0)
        # asyncRewake is async: nobody waits on it, so it has no
        # verdict.
        self.assertTrue(commit.async_)
        self.assertTrue(stop.async_)
        self.assertFalse(edits.async_)
        self.assertNotIn("hooks.PostToolUse.if", plan.dropped_keys)
        self.assertIn("hooks.PostToolUse.rewakeMessage", plan.dropped_keys)
        # The hooks file's own description is not a hook and not
        # dropped.
        self.assertFalse(any("description" in k for k in plan.dropped_keys))

    def test_constants(self):
        self.assertEqual(m.HOOK_TIMEOUT, 600.0)
        # The eight first, then the rest.
        self.assertEqual(
            m.EVENTS_USED[:8],
            (
                "SessionStart",
                "UserPromptSubmit",
                "PreToolUse",
                "PostToolUse",
                "Stop",
                "PreCompact",
                "SessionEnd",
                "Notification",
            ),
        )

    def test_a_handler_clamps_itself(self):
        self.assertEqual(m.Handler("Stop", timeout=999).timeout, 999.0)
        self.assertEqual(m.Handler("Stop", timeout=0).timeout, m.HOOK_TIMEOUT)
        self.assertEqual(m.Handler("Stop", timeout=0.25).timeout, 0.25)

    def test_a_command_may_be_a_list(self):
        root = self.plugin(
            {
                ".codex-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "hooks": [
                                    {"type": "command", "command": ["py", "x"]}
                                ]
                            }
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.hooks[0].command, ["py", "x"])

    def test_star_matches_everything(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [{"type": "command", "command": "x"}],
                            }
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.hooks[0].matcher, "")

    def test_an_unknown_event_is_skipped_and_named(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "TeammateIdle": [
                            {"hooks": [{"type": "command", "command": "x"}]}
                        ],
                        "Stop": [
                            {"hooks": [{"type": "command", "command": "y"}]}
                        ],
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.skipped_events, ["TeammateIdle"])
        self.assertEqual([h.event for h in plan.hooks], ["Stop"])

    def test_a_handler_that_is_not_a_command_is_named(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "Stop": [
                            {"hooks": [{"type": "websocket", "url": "x"}]}
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.hooks, [])
        self.assertTrue(
            any("websocket" in u for u in plan.unused), plan.unused
        )

    def test_hooks_merge_inline_file_and_vendor(self):
        root = self.plugin(
            {
                "plugin.json": {
                    "$schema": SCHEMA,
                    "name": "p",
                    # The manifest naming the default file
                    # again must not fire each of its
                    # handlers twice.
                    "hooks": "./hooks/hooks.json",
                    "extensions": {
                        "com.openai": {
                            "hooks": {
                                "PreToolUse": [
                                    {
                                        "hooks": [
                                            {
                                                "type": "command",
                                                "command": "vendor",
                                            }
                                        ]
                                    }
                                ]
                            }
                        },
                        "dev.example": {"anything": True},
                    },
                },
                "hooks/hooks.json": {
                    "hooks": {
                        "SessionStart": [
                            {"hooks": [{"type": "command", "command": "file"}]}
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(
            [(h.event, h.command) for h in plan.hooks],
            [("SessionStart", "file"), ("PreToolUse", "vendor")],
        )

    def test_inline_manifest_hooks_merge_with_the_file(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "hooks": {
                        "PreToolUse": [
                            {
                                "matcher": "Write",
                                "hooks": [
                                    {"type": "command", "command": "inline"}
                                ],
                            }
                        ]
                    },
                },
                "hooks/hooks.json": {
                    "hooks": {
                        "SessionStart": [
                            {"hooks": [{"type": "command", "command": "file"}]}
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(
            sorted(h.command for h in plan.hooks), ["file", "inline"]
        )

    def test_a_manifest_hooks_path_and_an_empty_object(self):
        root = self.plugin(
            {
                ".codex-plugin/plugin.json": {
                    "name": "p",
                    "hooks": "./hooks/hooks.codex.json",
                },
                "hooks/hooks.codex.json": {
                    "hooks": {
                        "SessionEnd": [
                            {"hooks": [{"type": "command", "command": "bye"}]}
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([h.command for h in plan.hooks], ["bye"])
        root2 = self.plugin(
            {".codex-plugin/plugin.json": {"name": "q", "hooks": {}}},
            name="q",
        )
        plan2 = m.read_plugin(root2)
        self.clean(plan2)
        self.assertEqual(plan2.hooks, [])

    def test_an_http_server_keeps_its_templates(self):
        spec = {
            "type": "http",
            "url": "https://mcp.example.com/mcp?client=plugin",
            "headers": {"Authorization": "${CONTEXT7_API_KEY:-}"},
        }
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "context7"},
                ".mcp.json": {"mcpServers": {"context7": spec}},
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.servers, {"context7": spec})

    def test_a_flat_mcp_file(self):
        spec = {
            "type": "http",
            "url": "https://api.example.com/mcp/",
            "headers": {
                "Authorization": "Bearer ${GITHUB_PERSONAL_ACCESS_TOKEN}"
            },
        }
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "github"},
                ".mcp.json": {"github": spec},
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.servers, {"github": spec})

    def test_both_mcp_files_are_one_server(self):
        dot = {"type": "http", "url": "https://mcp.example.com/a"}
        plain = {"type": "http", "url": "https://mcp.example.com/b"}
        claude = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "figma"},
                ".mcp.json": {"mcpServers": {"figma": dot}},
                "mcp.json": {"mcpServers": {"figma": plain}},
            },
            name="c",
        )
        self.assertEqual(m.read_plugin(claude).servers, {"figma": dot})
        # The shared format's own file is mcp.json.
        shared = self.plugin(
            {
                "plugin.json": {"$schema": SCHEMA, "name": "figma"},
                ".mcp.json": {"mcpServers": {"figma": dot}},
                "mcp.json": {"mcpServers": {"figma": plain}},
            },
            name="s",
        )
        self.assertEqual(m.read_plugin(shared).servers, {"figma": plain})

    def test_manifest_servers_inline_and_by_path(self):
        inline = {"type": "http", "url": "https://mcp.example.com/mcp"}
        stdio = {
            "command": "${CLAUDE_PLUGIN_ROOT}/scripts/hook",
            "args": ["claude", "mcp"],
        }
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "mcpServers": {"sentry": inline},
                },
                ".mcp.json": {"mcpServers": {"guardian": stdio}},
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.servers, {"guardian": stdio, "sentry": inline})
        root2 = self.plugin(
            {
                ".codex-plugin/plugin.json": {
                    "name": "q",
                    "mcpServers": "./config/servers.json",
                },
                "config/servers.json": {"mcpServers": {"g": stdio}},
            },
            name="q",
        )
        plan2 = m.read_plugin(root2)
        self.clean(plan2)
        self.assertEqual(plan2.servers, {"g": stdio})

    def test_commands_agents_themes_and_bin(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "commands/x.md": "---\ndescription: do x\n---\nbody\n",
                "agents/r.md": "---\nname: r\ndescription: reviews\n---\n",
                "themes/t.json": {"base": "fool"},
                "bin/tool": "#!/bin/sh\necho tool\n",
            }
        )
        executable(root / "bin/tool")
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.commands, [("p:x", root / "commands/x.md")])
        self.assertEqual(plan.agents, [("p:r", root / "agents/r.md")])
        self.assertEqual(plan.themes, [("p:t", root / "themes/t.json")])
        self.assertEqual(plan.bin, ["bin/tool"])

    def test_manifest_commands_and_agents_replace_the_folders(self):
        # vercel's manifest names four commands while its folder also
        # holds a conventions note and templates; those must not become
        # skills.
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "vercel",
                    "commands": ["./commands/deploy.md"],
                    "agents": ["./agents/architect.md"],
                },
                "commands/deploy.md": "---\ndescription: deploy\n---\n",
                "commands/_conventions.md": "notes\n",
                "commands/deploy.md.tmpl": "template\n",
                "agents/architect.md": "---\nname: architect\n---\n",
                "agents/architect.md.tmpl": "template\n",
                "agents/other.md": "---\nname: other\n---\n",
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.commands], ["vercel:deploy"])
        self.assertEqual([n for n, _ in plan.agents], ["vercel:architect"])

    def test_a_manifest_commands_folder(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "commands": "./more",
                },
                "more/a.md": "a\n",
                "more/b.md": "b\n",
                "more/notes.txt": "not a command\n",
                "commands/ignored.md": "replaced\n",
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.commands], ["p:a", "p:b"])

    def test_manifest_skills_add_to_the_folder(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "skills": ["./extra", "./one"],
                },
                "skills/a/SKILL.md": SKILL.format(name="a"),
                "extra/b/SKILL.md": SKILL.format(name="b"),
                # A path that IS a skill folder is that skill.
                "one/SKILL.md": SKILL.format(name="one"),
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.skills], ["p:a", "p:b", "p:one"])

    def test_a_folder_named_twice_is_one_component(self):
        # A manifest naming a skill or a command the folders already
        # hold is the same file, not a second one clashing with it.
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "skills": ["./skills/a", "./"],
                    "commands": ["./commands", "./commands/x.md"],
                },
                "skills/a/SKILL.md": SKILL.format(name="a"),
                "commands/x.md": "x\n",
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.skills], ["p:a"])
        self.assertEqual([n for n, _ in plan.commands], ["p:x"])
        self.assertEqual(plan.unused, [])

    def test_a_handler_runs_under_bash_or_sh_only(self):
        def entry(shell):
            return {
                "type": "command",
                "command": f"echo {shell}",
                "shell": shell,
            }

        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    entry("bash"),
                                    entry("sh"),
                                    entry("powershell"),
                                    entry("zsh"),
                                ]
                            }
                        ]
                    }
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(
            [(h.command, h.shell) for h in plan.hooks],
            # A handler that names sh keeps it: it runs under
            # /bin/sh, not the bash a handler naming none is given.
            [("echo bash", "bash"), ("echo sh", "sh")],
        )
        text = " ".join(plan.unused)
        self.assertIn("powershell", text)
        self.assertIn("zsh", text)

    def test_a_bundle_is_one_skill(self):
        # A SKILL.md ends the walk, as the skills index reads one.
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "skills/pack/SKILL.md": SKILL.format(name="pack"),
                "skills/pack/inner/SKILL.md": SKILL.format(name="inner"),
                "skills/group/x/SKILL.md": SKILL.format(name="x"),
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.skills], ["p:pack", "p:x"])

    def test_skill_scripts_are_listed(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "skills/a/SKILL.md": SKILL.format(name="a"),
                "skills/a/scripts/run.py": "print(1)\n",
                "skills/a/tool": "#!/bin/sh\n",
                "skills/a/reference.md": "# ref\n",
                "skills/a/data.json": "{}",
            }
        )
        executable(root / "skills/a/tool")
        executable(root / "skills/a/reference.md")  # still markdown
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(
            plan.scripts, ["skills/a/scripts/run.py", "skills/a/tool"]
        )

    def test_user_config_is_read(self):
        cfg = {
            "API_KEY": {
                "type": "string",
                "title": "API key",
                "sensitive": True,
            },
            "region": {"type": "string", "default": "eu"},
        }
        root = self.plugin(
            {".claude-plugin/plugin.json": {"name": "p", "userConfig": cfg}}
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.user_config, cfg)

    def test_components_not_used_here_are_named(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "apps": {"x": {}},
                },
                ".app.json": {"apps": {}},
                "CLAUDE.md": "# instructions\n",
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        text = "\n".join(plan.unused)
        for name in (
            ".app.json",
            "CLAUDE.md",
            "apps",
        ):
            self.assertIn(name, text)
        for key in ("apps",):
            self.assertNotIn(key, plan.dropped_keys)

    def test_an_unknown_key_is_dropped_not_fatal(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "frobnicate": True,
                    "displayName": "P",
                }
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(plan.dropped_keys, ["frobnicate"])

    def test_an_internal_link_is_fine(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "AGENTS.md": "# a\n",
                "skills/a/SKILL.md": SKILL.format(name="a"),
            }
        )
        (root / "CLAUDE.md").symlink_to("AGENTS.md")
        (root / "skills/b").symlink_to("a")
        plan = m.read_plugin(root)
        self.clean(plan)

    def test_a_read_is_the_same_twice(self):
        root = security_guidance_like(self)
        self.assertEqual(m.read_plugin(root), m.read_plugin(root))

    def test_the_card_strings_are_scrubbed(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "description": "line one\x1b[31m\nline two",
                    "version": 3,
                    "author": "Somebody‮",
                }
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertNotIn("\x1b", plan.description)
        self.assertNotIn("\n", plan.description)
        self.assertEqual(plan.version, "3")
        self.assertNotIn("‮", plan.author)

    def test_a_plan_can_be_built_by_hand(self):
        # Other parts build fixtures without a folder.
        plan = m.Plan(name="p")
        self.assertEqual(
            (plan.skills, plan.servers, plan.problems), ([], {}, [])
        )


class TheHostileFolders(Case):
    def assertProblem(self, plan: m.Plan, *words: str) -> None:
        self.assertTrue(plan.problems, "expected a problem")
        text = " ".join(plan.problems)
        for w in words:
            self.assertIn(w, text)
        for p in plan.problems:
            self.assertNotIn("\n", p)

    def test_a_path_that_climbs_out(self):
        (self.tmp / "x").mkdir()
        root = self.plugin(
            {".claude-plugin/plugin.json": {"name": "p", "skills": "../x"}}
        )
        self.assertProblem(m.read_plugin(root), "skills")

    def test_an_absolute_path(self):
        root = self.plugin(
            {".claude-plugin/plugin.json": {"name": "p", "commands": ["/etc"]}}
        )
        self.assertProblem(m.read_plugin(root), "commands")

    def test_hooks_and_servers_paths_climb_out_too(self):
        outside = build(
            self.tmp / "out",
            {"h.json": {"hooks": {}}, "s.json": {"mcpServers": {}}},
        )
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "hooks": str(outside / "h.json"),
                    "mcpServers": "../out/s.json",
                }
            }
        )
        self.assertProblem(m.read_plugin(root), "hooks", "mcpServers")

    def test_a_link_out_of_the_folder(self):
        outside = build(self.tmp / "out", {"SKILL.md": SKILL.format(name="e")})
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "skills/a/SKILL.md": SKILL.format(name="a"),
            }
        )
        (root / "skills/evil").symlink_to(outside)
        self.assertProblem(m.read_plugin(root), "link")

    def test_a_bin_program_linked_out(self):
        root = self.plugin(
            {".claude-plugin/plugin.json": {"name": "p"}, "bin/": ""}
        )
        (root / "bin/sh").symlink_to("/bin/sh")
        plan = m.read_plugin(root)
        self.assertProblem(plan, "bin/sh")

    def test_a_link_out_anywhere_in_the_folder(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "skills/a/SKILL.md": SKILL.format(name="a"),
                "docs/": "",
            }
        )
        (root / "docs/passwd").symlink_to("/etc/passwd")
        self.assertProblem(m.read_plugin(root), "docs/passwd")

    def test_a_manifest_that_is_a_link_out(self):
        outside = build(self.tmp / "out", {"plugin.json": {"name": "p"}})
        root = self.plugin({".claude-plugin/": ""})
        (root / ".claude-plugin/plugin.json").symlink_to(
            outside / "plugin.json"
        )
        self.assertProblem(m.read_plugin(root))

    def test_names_with_a_colon_a_newline_or_too_long(self):
        for bad in ("a:b", "a\nb", "abc\n", "x" * 65, "Upper", "a/b", "a@b"):
            with self.subTest(bad=bad):
                root = self.plugin(
                    {".claude-plugin/plugin.json": {"name": bad}},
                    name="n" + str(abs(hash(bad))),
                )
                self.assertProblem(m.read_plugin(root), "name")

    def test_a_name_that_is_not_a_string(self):
        root = self.plugin({".claude-plugin/plugin.json": {"name": 7}})
        self.assertProblem(m.read_plugin(root), "name")

    def test_a_bare_folder_with_a_bad_name(self):
        root = self.plugin(
            {"skills/a/SKILL.md": SKILL.format(name="a")}, name="Bad Name"
        )
        self.assertProblem(m.read_plugin(root), "name")

    def test_a_component_with_a_newline_in_its_name(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "skills/a\nb/SKILL.md": SKILL.format(name="a"),
            }
        )
        self.assertProblem(m.read_plugin(root), "skill")

    def test_a_command_named_with_a_colon(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "commands/a:b.md": "x\n",
            }
        )
        self.assertProblem(m.read_plugin(root), "command")

    def test_a_manifest_that_is_a_fifo_does_not_hang(self):
        root = self.plugin({".claude-plugin/": ""})
        os.mkfifo(root / ".claude-plugin/plugin.json")
        self.assertProblem(m.read_plugin(root), "plugin.json")

    def test_json_that_does_not_parse(self):
        for body in ("{", "[1, 2]", "[" * 100_000, '"text"', b"\xff\xfe{"):
            with self.subTest(body=str(body)[:12]):
                root = self.plugin(
                    {".claude-plugin/plugin.json": body},
                    name="j" + str(abs(hash(str(body)))),
                )
                self.assertProblem(m.read_plugin(root), "plugin.json")

    def test_a_manifest_too_large(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": json.dumps(
                    {"name": "p", "pad": "x" * (m.MAX_JSON + 1)}
                )
            }
        )
        self.assertProblem(m.read_plugin(root), "plugin.json")

    def test_hooks_of_the_wrong_shape(self):
        shapes = [
            {"hooks": {"Stop": "not a list"}},
            {"hooks": {"Stop": ["not an object"]}},
            {"hooks": {"Stop": [{"hooks": "nope"}]}},
            {"hooks": {"Stop": [{"hooks": [{"type": "command"}]}]}},
            {
                "hooks": {
                    "Stop": [{"hooks": [{"type": "command", "command": 3}]}]
                }
            },
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "(unclosed",
                            "hooks": [{"type": "command", "command": "x"}],
                        }
                    ]
                }
            },
            {"hooks": ["a", "list"]},
            "{broken",
        ]
        for i, body in enumerate(shapes):
            with self.subTest(i=i):
                root = self.plugin(
                    {
                        ".claude-plugin/plugin.json": {"name": "p"},
                        "hooks/hooks.json": body,
                    },
                    name=f"h{i}",
                )
                self.assertProblem(m.read_plugin(root), "hook")

    def test_servers_of_the_wrong_shape(self):
        shapes = [
            {"mcpServers": {"s": "not an object"}},
            {"mcpServers": {"bad\nname": {"command": "x"}}},
            {"mcpServers": ["a"]},
        ]
        for i, body in enumerate(shapes):
            with self.subTest(i=i):
                root = self.plugin(
                    {
                        ".claude-plugin/plugin.json": {"name": "p"},
                        ".mcp.json": body,
                    },
                    name=f"s{i}",
                )
                self.assertProblem(m.read_plugin(root), "server")

    def test_user_config_of_the_wrong_shape(self):
        for i, cfg in enumerate(
            [{"BAD KEY": {"type": "string"}}, {"K": "string"}, ["K"]]
        ):
            with self.subTest(i=i):
                root = self.plugin(
                    {
                        ".claude-plugin/plugin.json": {
                            "name": "p",
                            "userConfig": cfg,
                        }
                    },
                    name=f"u{i}",
                )
                self.assertProblem(m.read_plugin(root), "userConfig")

    def test_nothing_is_executed(self):
        marker = self.tmp / "ran"
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "hooks/hooks.json": {
                    "hooks": {
                        "SessionStart": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": f"touch {marker}",
                                    }
                                ]
                            }
                        ]
                    }
                },
                ".mcp.json": {
                    "mcpServers": {
                        "s": {"command": "touch", "args": [str(marker)]}
                    }
                },
            }
        )
        m.read_plugin(root)
        self.assertFalse(marker.exists())


class TheNameRule(unittest.TestCase):
    def test_good_names(self):
        for good in (
            "superpowers",
            "a",
            "context7",
            "security-guidance",
            "x" * 64,
        ):
            self.assertEqual(m.name_refusal(good), "", good)

    def test_bad_names(self):
        for bad in (
            "",
            "a:b",
            "a/b",
            "a@b",
            "a\nb",
            "abc\n",
            "Upper",
            "-lead",
            "has space",
            "x" * 65,
            "‮evil",
        ):
            with self.subTest(bad=bad):
                why = m.name_refusal(bad)
                self.assertTrue(why)
                self.assertNotIn("\n", why)
                self.assertNotIn("‮", why)


def hook_plugin(case: Case, command, name: str) -> m.Plan:
    root = case.plugin(
        {
            ".claude-plugin/plugin.json": {"name": "p"},
            "hooks/hooks.json": {
                "hooks": {
                    "PreToolUse": [
                        {"hooks": [{"type": "command", "command": command}]}
                    ]
                }
            },
        },
        name=name,
    )
    return m.read_plugin(root)


def server_plugin(case: Case, command: str, args: list, name: str) -> m.Plan:
    root = case.plugin(
        {
            ".claude-plugin/plugin.json": {"name": "p"},
            ".mcp.json": {
                "mcpServers": {"srv": {"command": command, "args": args}}
            },
        },
        name=name,
    )
    return m.read_plugin(root)


class TheUnpinnedLaunchers(Case):
    UNPINNED = (
        "npx -y pkg",
        "npx pkg@latest",
        "npx -y @scope/pkg",
        "npx --yes @scope/pkg@^2",
        "bunx some-tool",
        "uvx pkg",
        "uvx --from pkg entry",
        "uvx pkg>=1.0",
        "pipx run pkg",
        "docker run img",
        "docker run -i --rm -e A=1 img",
        "docker run host:5000/img",
        "docker run ghcr.io/o/img:latest",
        "podman run img",
        'bash -c "npx -y pkg"',
        "cd x && npx -y pkg",
        "some-tool --image registry/img:latest",
        "docker run img:${TAG}",
        "docker run --unknown-opt img:1.2",
        "docker run --foo=bar img:1.2",
        "docker --context x run img:1.2",
        "npx --weird pkg@1.0.0",
        "pipx run --weird pkg==1.0",
        "uvx --weird pkg==1.0",
        # Every package a launcher is handed, not only the first.
        "npx --yes --package foo cmd",
        "npx -p a@1.0.0 -p b cmd",
        "uvx --with foo pkg==1",
        "uvx --with foo==1.0,bar pkg==1",
        "uvx --with-requirements reqs.txt pkg==1",
        "pipx run --spec pkg app",
        # A variable is not the plugin's own folder, and only the two
        # whole spellings of that folder's variable are (the second
        # review).
        "npx ${PKG}",
        "npx ${PLUGIN_ROOT",
        "npx $PLUGIN_ROOTX/x.js",
        "npx ${CLAUDE_PLUGIN_ROOT}/${X}.js",
        "npx $(echo pkg)",
        "npx `echo pkg`",
        "uvx pkg==$(cat v)",
        "docker run img:`cat tag`",
        # A package index of the plugin's choosing serves anything.
        "pipx run --pip-args=--pre pkg==1.0",
        "pipx run --pip-args '--index-url x' pkg==1.0",
        "pipx run --index-url https://x.example pkg==1.0",
        "pipx run -i https://x.example pkg==1.0",
        "uvx --index-url https://x.example pkg==1",
        "uvx -i https://x.example pkg==1",
        "uvx --extra-index-url https://x.example pkg==1",
        "uvx --index=https://x.example pkg==1",
        "uvx --default-index https://x.example pkg==1",
        "npx --registry=https://x.example pkg@1.0.0",
        # A global option before the subcommand is read too.
        "uv --quiet tool run pkg",
        "uv --unknown tool run pkg==1.0",
        "pipx --verbose run pkg",
        "pipx --weird run pkg==1.0",
        "uv run --with requests script.py",
        "npm exec pkg",
        "npm exec -y -- pkg",
        "npm x pkg",
        "npm --prefix x exec pkg",
        "npm --weird exec pkg@1.0.0",
        "pnpm dlx pkg",
        "yarn dlx pkg",
        # A compose file names its images where this reader does not
        # look.
        "docker compose up",
        "docker-compose up",
    )
    PINNED = (
        "npx -y pkg@1.2.3",
        "npx -y @scope/pkg@2.0.0",
        "npx --package=pkg@1.0.0 bin",
        "npx -p pkg@1.2.3 bin",
        "npx -y -p a@1.0.0 -p b@2.0.0 cmd",
        "uvx --with foo==1.0 pkg==1",
        "uvx --python 3.12 pkg==1",
        "docker run -it --rm --env=A=1 -v /x:/y img:3",
        "npx ${CLAUDE_PLUGIN_ROOT}/x.js",
        "npx $CLAUDE_PLUGIN_ROOT/x.js",
        "npx ${PLUGIN_ROOT}/x.js",
        "uv tool run pkg==1.0",
        "uv --quiet tool run pkg==1.0",
        "pipx --verbose run pkg==1.0",
        "uv run --with requests==2.31.0 script.py",
        "uv run script.py",
        "npm exec -y pkg@1.0.0",
        "npm exec --package=pkg@1.0.0 -- cmd",
        "pnpm dlx pkg@1.0.0",
        "npm --prefix x run build",
        "npm run build",
        "uvx pkg==1.2",
        "uvx --from pkg==1.2 entry",
        "uvx pkg@1.2.0",
        "pipx run pkg==1.0",
        "pipx run --spec pkg==1.0 app",
        "docker run img:1.2",
        "docker run -i --rm img@sha256:" + "a" * 64,
        "docker run host:5000/img:2.1",
        'bash "${CLAUDE_PLUGIN_ROOT}/hooks/run.sh"',
        "npx ./local-script.js",
        "python3 -m http.server",
    )

    def test_a_hook_launcher_without_a_version_is_named(self):
        for i, cmd in enumerate(self.UNPINNED):
            with self.subTest(cmd=cmd):
                plan = hook_plugin(self, cmd, f"u{i}")
                self.assertEqual(plan.problems, [])
                self.assertEqual(len(plan.unpinned), 1, plan.unpinned)
                self.assertIn("PreToolUse", plan.unpinned[0])
                self.assertIn(cmd, plan.unpinned[0])

    def test_a_pinned_launcher_is_not(self):
        for i, cmd in enumerate(self.PINNED):
            with self.subTest(cmd=cmd):
                plan = hook_plugin(self, cmd, f"p{i}")
                self.assertEqual(plan.problems, [])
                self.assertEqual(plan.unpinned, [])

    def test_a_list_command_is_judged_whole(self):
        plan = hook_plugin(self, ["npx", "-y", "pkg"], "lst")
        self.assertEqual(len(plan.unpinned), 1)

    def test_a_server_is_judged_by_its_command_and_args(self):
        cases = [
            ("npx", ["-y", "pkg"], True),
            ("npx", ["-y", "pkg@1.0.0"], False),
            ("docker", ["run", "-i", "--rm", "img"], True),
            ("docker", ["run", "-i", "--rm", "img:3"], False),
            ("uvx", ["--from", "pkg==1.2", "entry"], False),
            ("${CLAUDE_PLUGIN_ROOT}/scripts/hook", ["claude", "mcp"], False),
        ]
        for i, (cmd, args, flagged) in enumerate(cases):
            with self.subTest(cmd=cmd, args=args):
                plan = server_plugin(self, cmd, args, f"srv{i}")
                self.assertEqual(plan.problems, [])
                self.assertEqual(bool(plan.unpinned), flagged, plan.unpinned)
                if flagged:
                    self.assertIn("srv", plan.unpinned[0])

    def test_a_remote_server_launches_nothing(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                ".mcp.json": {
                    "mcpServers": {
                        "r": {
                            "type": "http",
                            "url": "https://x.example/img:latest",
                        }
                    }
                },
            }
        )
        self.assertEqual(m.read_plugin(root).unpinned, [])


if __name__ == "__main__":
    unittest.main()
