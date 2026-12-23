"""A plugin's workflows are read, listed and counted as what it runs."""

from __future__ import annotations

import unittest

from tests.plugin_fixtures import Home, build

SCRIPT = """export const meta = {
  name: 'release-audit',
  description: 'Audit every route for missing auth checks',
  phases: [{ title: 'Scan', detail: "list the routes" }],
}

phase('Scan')
const r = await agent('List the routes.')
return r
"""


class TheMeta(unittest.TestCase):
    def meta(self, text):
        from yvsai.store.plugins import workflows

        return workflows.read_meta(text)

    def test_a_pure_literal_is_read(self):
        got = self.meta(SCRIPT)
        self.assertEqual(got["name"], "release-audit")
        self.assertEqual(
            got["description"], "Audit every route for missing auth checks"
        )
        self.assertEqual(got["phases"][0]["detail"], "list the routes")

    def test_comments_trailing_commas_numbers_and_quotes(self):
        text = (
            "#!/usr/bin/env node\n// a workflow\n/* more */\n"
            'export const meta = {"name": "a-b", n: -1.5, ok: true,'
            " none: null, list: [1, 2,], s: `plain`, // tail\n};\n"
            "return 1\n"
        )
        got = self.meta(text)
        self.assertEqual(got["name"], "a-b")
        self.assertEqual(got["n"], -1.5)
        self.assertEqual(got["list"], [1, 2])
        self.assertIs(got["ok"], True)
        self.assertIsNone(got["none"])
        self.assertEqual(got["s"], "plain")

    def test_anything_but_a_literal_is_no_meta(self):
        for body in (
            "{ name: NAME }",
            "{ name: 'a', ...more }",
            "{ name: `a${x}` }",
            "{ name: f() }",
            "{ name: 'a' ",
        ):
            with self.subTest(body=body):
                self.assertIsNone(
                    self.meta(f"export const meta = {body}\nreturn 1\n")
                )

    def test_meta_must_come_first(self):
        self.assertIsNone(
            self.meta("const x = 1\nexport const meta = {name: 'a'}\n")
        )
        self.assertIsNone(self.meta("return 1\n"))

    def test_a_huge_file_is_not_parsed_past_its_cap(self):
        from yvsai.store.plugins import workflows

        text = "export const meta = {name: '" + "a" * 70_000 + "'}\n"
        self.assertIsNone(workflows.read_meta(text))


class TheManifest(Home):
    def plan(self, files):
        from yvsai.store.plugins import manifest

        return manifest.read_plugin(build(self.tmp / "plug", files))

    def test_workflows_are_read_by_their_meta_name(self):
        plan = self.plan(
            {
                ".claude-plugin/plugin.json": {"name": "acme"},
                "workflows/audit.js": SCRIPT,
                "workflows/plain.js": "return 1\n",
                "workflows/notes.md": "not a workflow\n",
            }
        )
        self.assertEqual(plan.problems, [])
        names = [n for n, _ in plan.workflows]
        self.assertEqual(names, ["acme:plain", "acme:release-audit"])
        self.assertTrue(
            dict(plan.workflows)["acme:release-audit"].name == "audit.js"
        )
        self.assertFalse(
            any("workflows" in u for u in plan.unused), plan.unused
        )

    def test_the_manifest_key_replaces_the_folder(self):
        plan = self.plan(
            {
                ".claude-plugin/plugin.json": {
                    "name": "acme",
                    "workflows": ["./flows/one.js"],
                },
                "workflows/two.js": "return 2\n",
                "flows/one.js": "return 1\n",
            }
        )
        self.assertEqual(plan.problems, [])
        self.assertEqual([n for n, _ in plan.workflows], ["acme:one"])
        self.assertNotIn("workflows", plan.dropped_keys)

    def test_a_path_key_and_a_folder(self):
        plan = self.plan(
            {
                ".claude-plugin/plugin.json": {
                    "name": "acme",
                    "workflows": "./flows",
                },
                "flows/one.js": "return 1\n",
            }
        )
        self.assertEqual([n for n, _ in plan.workflows], ["acme:one"])

    def test_a_meta_name_that_is_not_plain_falls_back_to_the_file(self):
        plan = self.plan(
            {
                ".claude-plugin/plugin.json": {"name": "acme"},
                "workflows/x.js": "export const meta = {name: 'a b/../c'}\n",
            }
        )
        self.assertEqual([n for n, _ in plan.workflows], ["acme:x"])

    def test_a_folder_of_workflows_alone_is_a_plugin(self):
        from yvsai.store.plugins import manifest

        root = build(self.tmp / "bare", {"workflows/x.js": "return 1\n"})
        plan = manifest.read_plugin(root)
        self.assertEqual(plan.problems, [])
        self.assertEqual([n for n, _ in plan.workflows], ["bare:x"])


class TheCardAndTheDigest(Home):
    files = {
        ".claude-plugin/plugin.json": {"name": "acme", "version": "1.0.0"},
        "workflows/audit.js": SCRIPT,
    }

    def test_the_card_lists_each_workflow_among_what_runs(self):
        from yvsai.store.plugins import card

        p = self.install.prepare(str(self.plugin(self.files)))
        self.addCleanup(self.install.discard, p)
        text = card.card(p, True, card.cost(p.plan))
        self.assertIn("runs:", text)
        self.assertIn("workflow acme:release-audit", text)
        self.assertIn("under node", text)
        self.assertNotIn("runs nothing on this machine", text)

    def test_a_changed_script_changes_the_digest(self):
        from yvsai.store.plugins import manifest, runs

        root = self.plugin(self.files)
        before, _ = runs.runs_of(manifest.read_plugin(root))
        (root / "workflows/audit.js").write_text(SCRIPT + "\nlog('x')\n")
        after, lines = runs.runs_of(manifest.read_plugin(root))
        self.assertNotEqual(before, after)
        self.assertTrue(any("workflows/audit.js" in ln for ln in lines), lines)

    def test_a_plugin_with_no_workflows_digests_as_before(self):
        # No line is added for a plugin without workflows, so no
        # installed plugin's card comes up again for this change.
        from yvsai.store.plugins import manifest, runs

        files = {
            ".claude-plugin/plugin.json": {"name": "p", "version": "1"},
            "skills/a/SKILL.md": "---\nname: a\ndescription: d\n---\nx\n",
        }
        _, lines = runs.runs_of(manifest.read_plugin(self.plugin(files)))
        self.assertFalse(any("workflow" in ln for ln in lines), lines)


if __name__ == "__main__":
    unittest.main()
