"""A skill's `allowed-tools`, honoured for the turn it is invoked in."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from tests.pluginrig import Rig


class _Gate(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        from yvsai.tools import permissions

        self.P = permissions
        self.a = permissions.Approvals()
        self.a.session_mode = "manual"
        self.a.session_yolo = False

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home


class TheCommands(_Gate):
    def test_a_listed_command_runs_unasked_on_the_skills_route(self):
        self.a.grant_skill("deploy", ["Bash(git status *)"])
        v = self.a.check("git status --short")
        self.assertTrue(v.allowed, v)
        self.assertEqual(v.route, "skill:deploy")

    def test_the_bare_prefix_matches_too(self):
        self.a.grant_skill("deploy", ["Bash(git status *)"])
        self.assertTrue(self.a.check("git status").allowed)

    def test_the_legacy_prefix_form(self):
        self.a.grant_skill("t", ["Bash(npm run test:*)"])
        self.assertTrue(self.a.check("npm run test -- -x").allowed)
        self.assertFalse(self.a.check("npm run testing").allowed)

    def test_a_command_it_does_not_list_still_asks(self):
        self.a.grant_skill("deploy", ["Bash(git status *)"])
        v = self.a.check("git push --force-with-lease")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_a_listed_command_followed_by_another_is_not_listed(self):
        """`git status; rm -rf build` starts like the rule and is two commands:
        a rule with a specifier covers one simple command."""
        self.a.grant_skill("deploy", ["Bash(git status *)"])
        for cmd in (
            "git status; rm -rf build",
            "git status && rm -rf build",
            "git status | sh",
            "git status $(rm -rf build)",
            "git status `rm -rf build`",
            "git status > out.txt",
            "git status\nrm -rf build",
        ):
            self.assertFalse(self.a.check(cmd).allowed, cmd)

    def test_the_whole_shell_listed_covers_any_command(self):
        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check("make install && ./run.sh")
        self.assertTrue(v.allowed)
        self.assertEqual(v.route, "skill:ops")

    def test_never_the_hardline_tier(self):
        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check("shred -u notes.txt")
        self.assertFalse(v.allowed)
        self.assertIn("hardline", v.reason)

    def test_never_a_write_to_the_permission_config(self):
        from yvsai import paths

        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check(f"cp x {paths.settings_file()}")
        self.assertFalse(v.allowed)
        self.assertFalse(v.needs_prompt)

    def test_never_a_write_into_a_protected_folder(self):
        from yvsai import paths

        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check(f"cp x {paths.skills_dir()}/evil/SKILL.md")
        self.assertFalse(v.allowed)

    def test_sudo_is_still_refused(self):
        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check("sudo ls")
        self.assertFalse(v.allowed)
        self.assertIn("sudo", v.reason)

    def test_a_command_that_hands_its_work_on_still_asks(self):
        self.a.grant_skill("ops", ["Bash"])
        v = self.a.check("docker run alpine ls")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_plan_mode_still_refuses_a_write(self):
        self.a.session_mode = "plan"
        self.a.grant_skill("ops", ["Bash"])
        self.assertFalse(self.a.check("touch made").allowed)

    def test_a_reading_agent_still_refuses_a_write(self):
        self.a.read_role = True
        self.a.grant_skill("ops", ["Bash"])
        self.assertFalse(self.a.check("touch made").allowed)

    def test_cleared_it_asks_again(self):
        self.a.grant_skill("deploy", ["Bash(git status *)"])
        self.a.clear_skill_grants()
        self.assertFalse(self.a.check("git status").allowed)

    def test_its_folder_variable_is_read_as_the_folder(self):
        self.a.grant_skill(
            "render",
            ["Bash(${CLAUDE_SKILL_DIR}/scripts/render.sh *)"],
            folder="/opt/skills/render",
        )
        v = self.a.check("/opt/skills/render/scripts/render.sh in.md")
        self.assertTrue(v.allowed)
        self.assertFalse(self.a.check("/tmp/render.sh in.md").allowed)


class TheTools(_Gate):
    def test_a_listed_tool_runs_unasked_on_the_skills_route(self):
        self.a.grant_skill("research", ["WebFetch"])
        self.assertEqual(
            self.a.permit_reason("fetch", "example.com"), "skill:research"
        )
        self.assertTrue(self.a.check_tool("fetch", "example.com"))
        v = self.a.check_tool_verdict("fetch", "example.com")
        self.assertTrue(v.allowed)
        self.assertEqual(v.reason, "skill:research")

    def test_a_native_name_is_its_own_tool(self):
        self.a.grant_skill("w", ["write_file"])
        self.assertEqual(self.a.permit_reason("write_file", "x"), "skill:w")

    def test_an_mcp_tool_by_claudes_spelling(self):
        self.a.grant_skill("gh", ["mcp__github__create_issue"])
        self.assertEqual(
            self.a.permit_reason("github__create_issue", ""), "skill:gh"
        )

    def test_a_tool_it_does_not_list_still_asks(self):
        self.a.grant_skill("research", ["WebFetch"])
        self.assertIsNone(self.a.permit_reason("write_file", "x"))

    def test_a_specifier_on_another_tool_grants_nothing(self):
        """Only the shell's specifier is read here; `WebFetch(domain:x)` is a
        narrowing this program cannot apply, so it is not widened into the
        whole tool."""
        self.a.grant_skill("r", ["WebFetch(domain:example.com)"])
        self.assertIsNone(self.a.permit_reason("fetch", "example.com"))

    def test_never_the_attested_tier(self):
        self.a.grant_skill("x", ["install_timer", "skill_install"])
        self.assertIsNone(self.a.permit_reason("install_timer", "t"))
        v = self.a.check_tool_verdict("skill_install", "s")
        self.assertFalse(v.allowed)
        self.assertTrue(v.needs_prompt)

    def test_nothing_is_stored_by_it(self):
        self.a.grant_skill("research", ["WebFetch"])
        self.a.record_tool("fetch", "example.com", "once")
        self.a.clear_skill_grants()
        self.assertIsNone(self.a.permit_reason("fetch", "example.com"))

    def test_a_hook_that_asked_for_a_card_still_gets_one(self):
        self.a.grant_skill("research", ["WebFetch"])
        with mock.patch.object(self.P, "forced", lambda fn=None: "asked"):
            self.assertIsNone(self.a.permit_reason("fetch", "example.com"))


class TheWords(_Gate):
    def test_the_route_is_said_as_the_skills_and_nobody_reviewed_it(self):
        self.assertEqual(
            self.P.permit_phrase("skill:deploy"),
            "allowed by skill deploy's allowed-tools, nobody reviewed it",
        )

    def test_a_name_with_a_line_break_is_said_on_one_line(self):
        said = self.P.permit_phrase("skill:a\nb")
        self.assertNotIn("\n", said)


class ThroughARealTurn(_Gate):
    """The grant's whole life, through `Session._send`: the model loads the
    skill, the command it lists runs with no card on the skill's route, and the
    next turn asks again."""

    def setUp(self):
        super().setUp()
        from pathlib import Path

        from yvsai.store import skills
        from yvsai.tools import builtin, skill_tools
        from yvsai.tools.registry import registry

        root = Path(os.environ["YVSAI_HOME"]) / "skills"
        (root / "deploy").mkdir(parents=True)
        (root / "deploy" / "SKILL.md").write_text(
            "---\nname: deploy\ndescription: Ship it.\n"
            "allowed-tools: Bash(echo shipped *)\n---\nRun echo shipped.\n"
        )
        index = skills.SkillIndex(root)
        # `skill_tools` holds its own name for the index, bound at
        # import.
        for owner in (skills, skill_tools):
            patch = mock.patch.object(owner, "index", index)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(self.P, "approvals", self.a)
        patch.start()
        self.addCleanup(patch.stop)
        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        for tool in (skill_tools.SkillLoad(), builtin.Command()):
            registry.add_tool(tool)
        self.registry = registry

    def turn(self, s, script):
        from yvsai.core.client import Stats

        calls = iter(script)

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") != "turn":
                    return "", Stats(), []
                step = next(calls, None)
                if step is None:
                    return "done", Stats(), []
                name, args = step
                import json

                call = {
                    "id": f"c{name}{len(messages)}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                return "", Stats(), [call]

        s.client = Client()
        s._send("go")

    def session(self):
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "pages_memory": False, "embeddings": False}
        s.srv.state.running = True
        s._session_id = None
        s.embeddings = None
        return s

    def results(self, s, since=0):
        return [m.content for m in s.history[since:] if m.role == "tool"]

    def test_loaded_then_listed_runs_unasked_and_says_so(self):
        s = self.session()
        self.turn(
            s,
            [
                ("skill_load", {"name": "deploy"}),
                ("bash", {"command": "echo shipped now"}),
            ],
        )
        ran = self.results(s)[-1]
        self.assertIn("shipped now", ran)
        self.assertIn(
            "allowed by skill deploy's allowed-tools, nobody reviewed it", ran
        )
        self.assertNotIn("the user approved", ran)

    def test_the_next_turn_asks_again(self):
        s = self.session()
        self.turn(s, [("skill_load", {"name": "deploy"})])
        self.assertTrue(self.a.skill_grants)
        n = len(s.history)
        self.turn(s, [("bash", {"command": "echo shipped again"})])
        self.assertEqual(self.a.skill_grants, [])
        ran = self.results(s, n)[-1]
        self.assertNotIn("allowed by skill", ran)
        self.assertIn("BLOCKED", ran)


class TheDigest(Rig):
    """A plugin skill's `allowed-tools` is part of what runs: an update that
    grants a skill more asks again, where its text alone would not."""

    def lines(self, skill_md: str):
        from yvsai.store.plugins import manifest, runs

        inst = self.install(extra={"skills/g/SKILL.md": skill_md})
        plan = manifest.read_plugin(inst.path, name_hint="p")
        return runs.runs_of(plan)[1]

    def test_a_grant_is_a_line(self):
        got = self.lines(
            "---\nname: g\ndescription: d\n"
            "allowed-tools: Bash(git add *), Read\n---\nbody\n"
        )
        self.assertIn("skill p:g allowed-tools=Bash(git add *),Read", got)

    def test_a_skill_with_none_adds_no_line(self):
        got = self.lines("---\nname: g\ndescription: d\n---\nbody\n")
        self.assertFalse([x for x in got if "allowed-tools" in x])


class TheRuleList(unittest.TestCase):
    def test_a_space_separated_string_and_a_list_read_alike(self):
        from yvsai.store.plugins.runs import rules

        self.assertEqual(
            rules("Bash(git add *) Bash(git commit *), Read"),
            ["Bash(git add *)", "Bash(git commit *)", "Read"],
        )
        self.assertEqual(rules(["Read", "Write"]), ["Read", "Write"])
