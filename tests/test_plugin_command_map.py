from __future__ import annotations

from tests.pluginrig import Rig

MAP = {
    "status": {
        "source": "./commands/status.md",
        "argumentHint": "[env]",
        "allowedTools": ["Bash(git status *)"],
    },
    "about": {
        "content": "Explain what this plugin provides for $ARGUMENTS.",
        "description": "Describe this plugin",
        "model": "haiku",
    },
}


def manifest(commands):
    return {"name": "p", "version": "1.0.0", "commands": commands}


class TheReader(Rig):
    def plan(self, commands, extra=None):
        from yvsai.store.plugins import manifest as M

        spec = {
            ".claude-plugin/plugin.json": manifest(commands),
            "commands/status.md": (
                "---\ndescription: Show the status\n---\nShow it.\n"
            ),
        }
        spec.update(extra or {})
        from tests.pluginrig import build

        root = build(self.tmp / "src-map" / "p", {**_files(), **spec})
        return M.read_plugin(root, name_hint="p")

    def test_both_forms_are_commands(self):
        plan = self.plan(MAP)
        self.assertEqual(plan.problems, [])
        names = dict(plan.commands)
        self.assertIn("p:status", names)
        self.assertIn("p:about", names)
        self.assertEqual(names["p:status"].name, "status.md")
        self.assertEqual(
            plan.command_meta["p:about"]["content"][:7], "Explain"
        )
        self.assertEqual(
            plan.command_meta["p:status"]["argumentHint"], "[env]"
        )

    def test_an_entry_naming_both_or_neither_is_a_problem(self):
        both = {"x": {"source": "./commands/status.md", "content": "y"}}
        self.assertTrue(self.plan(both).problems)
        neither = {"x": {"description": "nothing"}}
        self.assertTrue(self.plan(neither).problems)

    def test_a_source_that_leaves_the_folder_is_a_problem(self):
        bad = {"x": {"source": "../outside.md"}}
        self.assertTrue(self.plan(bad).problems)

    def test_a_name_that_is_not_plain_is_a_problem(self):
        self.assertTrue(self.plan({"a/b": {"content": "x"}}).problems)

    def test_an_allowed_tools_that_is_not_a_list_of_text_is_a_problem(self):
        bad = {"x": {"content": "y", "allowedTools": "Bash"}}
        self.assertTrue(self.plan(bad).problems)


def _files():
    from tests.pluginrig import files

    out = files()
    out.pop("commands/x.md", None)
    return out


class TheIndex(Rig):
    def index(self):
        from yvsai.store import skills

        return skills.SkillIndex(
            self.home / "skills", extra=skills.plugin_entries
        ).refresh(force=True)

    def setUp(self):
        super().setUp()
        self.inst = self.install(
            extra={
                ".claude-plugin/plugin.json": manifest(MAP),
                "commands/status.md": (
                    "---\ndescription: Show the status\n---\nShow it.\n"
                ),
            },
            drop=("commands/x.md",),
        )

    def test_an_inline_command_loads_with_the_command_line_above_it(self):
        from yvsai.store.plugins import loaders

        ix = self.index()
        view = ix.view("p:about")
        self.assertIn(loaders.COMMAND_LINE, view)
        self.assertIn("Explain what this plugin provides", view)
        self.assertIn("Describe this plugin", view)

    def test_a_source_command_reads_its_file(self):
        self.assertIn("Show it.", self.index().view("p:status"))

    def test_the_maps_fields_are_the_skills(self):
        ix = self.index()
        status = ix.find("p:status")
        self.assertEqual(status.argument_hint, "[env]")
        self.assertEqual(status.allowed_tools, ["Bash(git status *)"])
        self.assertEqual(ix.find("p:about").meta.get("model"), "haiku")

    def test_an_inline_command_past_the_limit_is_cut(self):
        from yvsai.store.plugins import loaders

        self.install(
            extra={
                ".claude-plugin/plugin.json": dict(
                    manifest({"big": {"content": "w " * 9000}}), name="q"
                ),
            },
            drop=("commands/x.md",),
            name="q",
        )
        self.assertIn(
            f"{loaders.COMMAND_BYTES:,} are shown", self.index().view("q:big")
        )

    def test_its_allowed_tools_are_part_of_what_runs(self):
        from yvsai.store.plugins import manifest as M
        from yvsai.store.plugins import runs

        plan = M.read_plugin(self.inst.path, name_hint="p")
        _, lines = runs.runs_of(plan)
        self.assertIn(
            "command p:status allowed-tools=Bash(git status *)", lines
        )
