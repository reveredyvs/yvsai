"""Agent types: the built-ins, and the user's own beside them."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _type_file(
    name, access="read", description="finds things", body=None, **extra
):
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
        f"access: {access}",
    ]
    lines += [f"{k}: {v}" for k, v in extra.items()]
    lines += ["---", "", body if body is not None else f"You are {name}."]
    return "\n".join(lines) + "\n"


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
        from yvsai.store import agent_types

        self.T = agent_types
        self.dir = paths.agent_types_dir()
        self.T.reload()
        self.addCleanup(self.T.reload)

    def write(self, stem, text):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"{stem}.md").write_text(text)
        self.T.reload()


class TheBuiltIns(_Home):
    def test_they_load_with_their_access(self):
        got = {n: t.access for n, t in self.T.types().items()}
        self.assertEqual(
            got,
            {
                "general": "write",
                "explorer": "read",
                "reviewer": "read",
                "researcher": "write",
                "security-reviewer": "read",
            },
        )
        for t in self.T.types().values():
            with self.subTest(type=t.name):
                self.assertEqual(t.source, "built-in")
                self.assertTrue(t.description.strip())
                self.assertNotIn("\n", t.description)
                self.assertTrue(t.body.strip())
        self.assertEqual(self.T.problems(), [])

    def test_no_model_or_vendor_is_named(self):
        vendors = (
            "claude",
            "anthropic",
            "openai",
            "gpt",
            "gemini",
            "google",
            "llama",
            "mistral",
            "qwen",
            "deepseek",
            "codex",
        )
        for t in self.T.types().values():
            text = (t.description + " " + t.body).lower()
            for v in vendors:
                with self.subTest(type=t.name, vendor=v):
                    self.assertNotIn(v, text)

    def test_the_security_reviewer_traces_and_confirms(self):
        body = self.T.get("security-reviewer").body.lower()
        for word in ("file:line", "enters", "confirmed", "severity"):
            with self.subTest(word=word):
                self.assertIn(word, body)

    def test_the_researcher_cites_and_writes_its_findings(self):
        body = self.T.get("researcher").body.lower()
        self.assertIn("url", body)
        self.assertIn("file", body)


class ThePersonsOwn(_Home):
    def test_a_file_replaces_a_built_in_by_name(self):
        self.write("explorer", _type_file("explorer", body="Mine."))
        t = self.T.get("explorer")
        self.assertEqual(t.body.strip(), "Mine.")
        self.assertEqual(t.source, str(self.dir / "explorer.md"))

    def test_a_file_adds_a_type(self):
        self.write(
            "auditor",
            _type_file(
                "auditor",
                model="local:small",
                effort="low",
                deny="[fetch, web_search]",
            ),
        )
        t = self.T.get("auditor")
        self.assertEqual(t.access, "read")
        self.assertEqual(t.model, "local:small")
        self.assertEqual(t.effort, "low")
        self.assertEqual(t.deny, ("fetch", "web_search"))
        from importlib import resources

        shipped = resources.files("yvsai") / "data" / "agents"
        n = sum(1 for e in shipped.iterdir() if e.name.endswith(".md"))
        self.assertEqual(len(self.T.types()), n + 1)

    def test_deny_may_be_written_as_a_plain_list(self):
        self.write("quiet", _type_file("quiet", deny="fetch, web_search"))
        self.assertEqual(self.T.get("quiet").deny, ("fetch", "web_search"))

    def test_a_bad_file_is_skipped_and_said(self):
        long_body = "x" * (self.T.BODY_MAX + 1)
        bad = {
            "nodesc": _type_file("nodesc", description=""),
            "admin": _type_file("admin", access="admin"),
            "other": _type_file("not-other"),
            "turbo": _type_file("turbo", effort="turbo"),
            "empty": _type_file("empty", body=""),
            "huge": _type_file("huge", body=long_body),
            "Caps": _type_file("Caps"),
        }
        for stem, text in bad.items():
            self.write(stem, text)
        names = set(self.T.types())
        problems = self.T.problems()
        for stem in bad:
            with self.subTest(stem=stem):
                self.assertNotIn(stem, names)
                said = [p for p in problems if f"{stem}.md" in p]
                self.assertEqual(len(said), 1, problems)
                self.assertIn("skipped", said[0])

    def test_a_broken_override_keeps_the_built_in(self):
        self.write("explorer", _type_file("explorer", access="admin"))
        t = self.T.get("explorer")
        self.assertEqual(t.source, "built-in")
        self.assertEqual(len(self.T.problems()), 1)

    def test_a_name_cannot_reach_outside_the_folders(self):
        (Path(self.tmp.name) / "x.md").write_text(_type_file("x"))
        for name in ("../x", "a/b", "/etc/passwd", "", ".hidden"):
            with self.subTest(name=name):
                self.assertIsNone(self.T.get(name))


class AClaudeCodeFileNeedsNoAccessLine(_Home):
    """An `access` that is written still decides, and a bad one is still
    refused."""

    def claude(self, stem, tools=None):
        lines = ["---", f"name: {stem}", "description: checks things"]
        if tools is not None:
            lines.append(f"tools: {tools}")
        return "\n".join(lines) + "\n---\n\nYou check things.\n"

    def test_no_access_and_no_tools_is_a_writer(self):
        self.write("checker", self.claude("checker"))
        self.assertEqual(self.T.get("checker").access, "write")
        self.assertEqual(self.T.problems(), [])

    def test_a_reading_tool_list_is_a_reader(self):
        self.write("looker", self.claude("looker", "Read, Grep, Glob"))
        self.assertEqual(self.T.get("looker").access, "read")

    def test_a_tool_list_with_a_writer_writes(self):
        self.write("fixer", self.claude("fixer", "Read, Edit, Bash"))
        self.assertEqual(self.T.get("fixer").access, "write")


class ABadFileIsSaidAtBoot(unittest.TestCase):
    def test_boot_says_each_problem_under_the_banner(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.boot)
        self.assertIn("_agent_types.problems()", src)
        at = src.index("_agent_types.problems()")
        self.assertIn("held=True", src[at : at + 300])


BRIEF = {
    "role": "a careful engineer on this repository",
    "goal": "find the callers of parse()",
    "done_when": "every caller is listed",
    "report": "file:line per caller",
}


class _Spawning(_Home):
    def setUp(self):
        super().setUp()
        import importlib

        from yvsai.core import agents

        importlib.reload(agents)
        from yvsai.tools import agent as agent_tools

        importlib.reload(agent_tools)
        self.a = agents
        self.t = agent_tools
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="root", depth=0)
        agents.set_self(self.root)
        self.launched = []
        agents.launch = lambda spec: (
            self.launched.append(spec.id)
            or agents.write_status(spec.id, state="idle")
        )

    def spawn(self, **kw):
        return self.t.AgentSpawn().run(**{**BRIEF, **kw})

    def spec(self):
        return self.a.read_spec(self.launched[-1])


class TheSpawnNamesAType(_Spawning):
    def test_no_type_is_a_general_agent(self):
        self.spawn()
        self.assertEqual(self.spec().agent_type, "general")
        self.assertEqual(self.spec().access, "write")

    def test_an_unknown_type_is_refused_naming_the_types(self):
        out = self.spawn(type="wizard")
        self.assertTrue(out.startswith("error:"), out)
        for name in ("general", "explorer", "reviewer", "researcher"):
            self.assertIn(name, out)
        self.assertEqual(self.launched, [])

    def test_a_read_type_makes_a_reader(self):
        self.spawn(type="explorer")
        self.assertEqual(self.spec().agent_type, "explorer")
        self.assertEqual(self.spec().access, "read")

    def test_a_read_type_is_never_widened(self):
        out = self.spawn(type="reviewer", access="write")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("reviewer", out)
        self.assertEqual(self.launched, [])

    def test_a_write_type_may_be_narrowed(self):
        self.spawn(type="general", access="read")
        self.assertEqual(self.spec().access, "read")

    def test_a_reader_starts_only_readers_whatever_the_type(self):
        reader = self.a.create(goal="look", depth=1, parent=self.root.id)
        reader.access = "read"
        self.a.set_self(reader)
        self.spawn(type="general")
        self.assertEqual(self.spec().access, "read")

    def test_a_type_may_name_its_model_and_the_call_wins(self):
        self.write("auditor", _type_file("auditor", model="local:small"))
        from yvsai.tools import agent as agent_tools

        seen = []
        real = agent_tools.spawn_target
        self.addCleanup(setattr, agent_tools, "spawn_target", real)
        agent_tools.spawn_target = lambda model, *a: (
            seen.append(model) or ("", model, "")
        )
        self.spawn(type="auditor")
        self.spawn(type="auditor", model="other:big")
        self.assertEqual(seen, ["local:small", "other:big"])

    def test_the_description_lists_every_type(self):
        self.write("auditor", _type_file("auditor", description="audits"))
        d = self.t.AgentSpawn().description
        for name, typ in self.T.types().items():
            with self.subTest(type=name):
                self.assertIn(name, d)
                self.assertIn(typ.description[:40], d)
        self.assertIn("type", self.t.AgentSpawn().parameters["properties"])


class APlanningParentStartsReaders(_Spawning):
    """Plan mode writes nothing, and its note tells the model a child inherits
    that: "they read and report"."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.permissions import approvals

        self.addCleanup(
            setattr, approvals, "session_mode", approvals.session_mode
        )
        approvals.session_mode = "plan"

    def test_its_default_is_a_reader_whatever_the_type(self):
        self.spawn()
        self.assertEqual(self.spec().access, "read")
        self.spawn(type="researcher")
        self.assertEqual(self.spec().access, "read")

    def test_it_cannot_ask_for_a_writer(self):
        out = self.spawn(access="write")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertIn("plan", out)
        self.assertEqual(self.launched, [])

    def test_out_of_plan_mode_the_default_writes(self):
        from yvsai.tools.permissions import approvals

        approvals.session_mode = "manual"
        self.spawn()
        self.assertEqual(self.spec().access, "write")


class TheChildIsItsType(_Spawning):
    def brief(self, **kw):
        from yvsai.core import child

        spec = self.a.Spec(
            id="c1", parent=self.root.id, depth=1, goal="g", **kw
        )
        return child.child_preamble(spec)

    def test_its_instructions_come_before_the_task_and_outside_it(self):
        body = self.T.get("reviewer").body
        got = self.brief(agent_type="reviewer", access="read")
        at = got.index(body[:60])
        self.assertLess(at, got.index("YOUR TASK"))
        self.assertLess(at, got.index("<agent_message_"))

    def test_a_spec_from_before_types_has_none(self):
        got = self.brief()
        for t in self.T.types().values():
            self.assertNotIn(t.body[:60], got)
        self.assertNotIn("STANDING INSTRUCTIONS", got)

    def test_its_effort_and_withheld_tools_are_applied(self):
        from yvsai.core import child
        from yvsai.tools.registry import registry

        self.write(
            "auditor",
            _type_file("auditor", effort="low", deny="[present_file]"),
        )
        saved = dict(registry.tools)
        self.addCleanup(
            lambda: (registry.tools.clear(), registry.tools.update(saved))
        )
        self.addCleanup(setattr, registry, "denied", set(registry.denied))

        class Repl:
            settings = {"think": "high"}

        repl = Repl()
        spec = self.a.Spec(id="c2", goal="g", depth=1, agent_type="auditor")
        child._apply_type(repl, spec)
        self.assertEqual(repl.settings["think"], "low")
        from yvsai.tools.present import PresentFile

        registry.add_tool(PresentFile())
        self.assertNotIn("present_file", registry.tools)
        said = registry.dispatch("present_file", {"path": "/tmp/x"})
        self.assertIn("withheld", said)


if __name__ == "__main__":
    unittest.main()
