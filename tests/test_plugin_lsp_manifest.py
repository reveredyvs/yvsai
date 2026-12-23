"""A plugin's language servers, read off its folder."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_plugin_manifest import build  # noqa: E402
from yvsai.store.plugins import manifest as m  # noqa: E402
from yvsai.store.plugins import runs  # noqa: E402

GO = {
    "command": "gopls",
    "args": ["serve"],
    "extensionToLanguage": {".go": "go"},
}
PY = {
    "command": "pyright-langserver",
    "args": ["--stdio"],
    "extensionToLanguage": {".py": "python", ".pyi": "python"},
}


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def plugin(self, files: dict) -> Path:
        files.setdefault(".claude-plugin/plugin.json", {"name": "p"})
        return build(self.tmp / "plug", files)

    def clean(self, plan) -> None:
        self.assertEqual(plan.problems, [], plan.problems)


class WhereTheyAreRead(Case):
    def test_the_root_file(self):
        plan = m.read_plugin(self.plugin({".lsp.json": {"go": GO}}))
        self.clean(plan)
        self.assertEqual(plan.lsp, {"go": GO})
        # Read, so no longer named as not used.
        self.assertFalse(any(".lsp.json" in u for u in plan.unused))

    def test_the_root_file_wrapped(self):
        plan = m.read_plugin(
            self.plugin({".lsp.json": {"lspServers": {"go": GO}}})
        )
        self.clean(plan)
        self.assertEqual(plan.lsp, {"go": GO})

    def test_inline_in_the_manifest(self):
        plan = m.read_plugin(
            self.plugin(
                {
                    ".claude-plugin/plugin.json": {
                        "name": "p",
                        "lspServers": {"go": GO},
                    }
                }
            )
        )
        self.clean(plan)
        self.assertEqual(plan.lsp, {"go": GO})
        self.assertNotIn("lspServers", plan.dropped_keys)
        self.assertFalse(any("lspServers" in u for u in plan.unused))

    def test_a_path_in_the_manifest(self):
        plan = m.read_plugin(
            self.plugin(
                {
                    ".claude-plugin/plugin.json": {
                        "name": "p",
                        "lspServers": "./config/lsp.json",
                    },
                    "config/lsp.json": {"py": PY},
                }
            )
        )
        self.clean(plan)
        self.assertEqual(plan.lsp, {"py": PY})

    def test_a_list_merges_and_a_later_name_replaces(self):
        later_go = dict(GO, args=["serve", "-rpc.trace"])
        plan = m.read_plugin(
            self.plugin(
                {
                    ".lsp.json": {"go": GO},
                    ".claude-plugin/plugin.json": {
                        "name": "p",
                        "lspServers": [
                            "./more.json",
                            {"go": later_go},
                        ],
                    },
                    "more.json": {"py": PY},
                }
            )
        )
        self.clean(plan)
        self.assertEqual(plan.lsp, {"go": later_go, "py": PY})
        # Declared in that order: the root file first.
        self.assertEqual(list(plan.lsp), ["go", "py"])

    def test_a_folder_with_only_a_language_server_is_a_plugin(self):
        root = build(self.tmp / "bare", {".lsp.json": {"go": GO}})
        plan = m.read_plugin(root, "bare")
        self.clean(plan)
        self.assertEqual(plan.lsp, {"go": GO})


class EachConfigIsStrict(Case):
    def problem(self, spec, *words):
        plan = m.read_plugin(self.plugin({".lsp.json": {"go": spec}}))
        self.assertTrue(plan.problems, "expected a problem")
        text = " ".join(plan.problems)
        for w in words:
            self.assertIn(w, text)
        self.assertEqual(plan.lsp, {})

    def test_an_unknown_key(self):
        self.problem(dict(GO, frobnicate=1), "frobnicate")

    def test_no_command(self):
        spec = dict(GO)
        del spec["command"]
        self.problem(spec, "command")

    def test_a_command_with_a_space_not_absolute(self):
        self.problem(dict(GO, command="gopls serve"), "command")

    def test_an_absolute_command_may_hold_a_space(self):
        plan = m.read_plugin(
            self.plugin(
                {".lsp.json": {"go": dict(GO, command="/opt/My Go/gopls")}}
            )
        )
        self.clean(plan)

    def test_no_extensions(self):
        self.problem(dict(GO, extensionToLanguage={}), "extensionToLanguage")

    def test_an_extension_without_its_dot(self):
        self.problem(
            dict(GO, extensionToLanguage={"go": "go"}), "extensionToLanguage"
        )

    def test_args_not_text(self):
        self.problem(dict(GO, args=["serve", 3]), "args")

    def test_a_bad_transport(self):
        self.problem(dict(GO, transport="pipe"), "transport")

    def test_a_timeout_that_is_not_a_positive_integer(self):
        for key in ("startupTimeout", "shutdownTimeout", "requestTimeout"):
            with self.subTest(key=key):
                self.problem(dict(GO, **{key: 0}), key)
                self.problem(dict(GO, **{key: 1.5}), key)
                self.problem(dict(GO, **{key: True}), key)

    def test_switches_are_booleans(self):
        for key in ("restartOnCrash", "diagnostics"):
            with self.subTest(key=key):
                self.problem(dict(GO, **{key: "yes"}), key)

    def test_max_restarts_is_zero_or_more(self):
        self.problem(dict(GO, maxRestarts=-1), "maxRestarts")

    def test_env_is_names_to_text(self):
        self.problem(dict(GO, env={"A": 1}), "env")

    def test_every_field_given(self):
        spec = dict(
            GO,
            transport="socket",
            env={"GOFLAGS": "-mod=mod"},
            initializationOptions={"x": 1},
            settings={"gopls": {"staticcheck": True}},
            workspaceFolder="${CLAUDE_PROJECT_DIR}",
            startupTimeout=5000,
            shutdownTimeout=1000,
            requestTimeout=2000,
            restartOnCrash=False,
            maxRestarts=0,
            diagnostics=False,
        )
        plan = m.read_plugin(self.plugin({".lsp.json": {"go": spec}}))
        self.clean(plan)
        self.assertEqual(plan.lsp["go"], spec)

    def test_a_name_that_is_not_plain(self):
        plan = m.read_plugin(self.plugin({".lsp.json": {"g o": GO}}))
        self.assertTrue(plan.problems)


class WhatRuns(Case):
    def test_the_command_is_in_the_digest(self):
        a = m.read_plugin(self.plugin({".lsp.json": {"go": GO}}))
        _, lines = runs.runs_of(a)
        self.assertTrue(
            any(ln.startswith("lsp go: command gopls serve") for ln in lines),
            lines,
        )

    def test_a_changed_command_changes_the_digest(self):
        a = m.read_plugin(self.plugin({".lsp.json": {"go": GO}}))
        before, _ = runs.runs_of(a)
        (self.tmp / "plug" / ".lsp.json").write_text(
            '{"go": {"command": "gopls", "args": ["serve", "-x"], '
            '"extensionToLanguage": {".go": "go"}}}'
        )
        b = m.read_plugin(self.tmp / "plug")
        after, _ = runs.runs_of(b)
        self.assertNotEqual(before, after)

    def test_a_plugin_without_one_reads_as_before(self):
        # No line is added for a plugin that declares none, so every
        # installed plugin's digest stands.
        plan = m.read_plugin(self.plugin({"skills/a/SKILL.md": "x\n"}))
        _, lines = runs.runs_of(plan)
        self.assertFalse(any(ln.startswith("lsp ") for ln in lines))

    def test_it_runs_something(self):
        from yvsai.store.plugins import install

        plan = m.read_plugin(self.plugin({".lsp.json": {"go": GO}}))
        self.assertIn("language server go", install.runs_anything(plan))


if __name__ == "__main__":
    unittest.main()
