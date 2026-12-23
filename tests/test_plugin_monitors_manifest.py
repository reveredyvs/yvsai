"""A plugin's output styles and monitors, read off its folder."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_plugin_manifest import Case  # noqa: E402
from yvsai.store.plugins import manifest as m  # noqa: E402
from yvsai.store.plugins import runs  # noqa: E402

STYLE = """---
name: Terse
description: Short answers.
keep-coding-instructions: true
---

Answer in one sentence.
"""

WATCH = {
    "name": "watch",
    "command": '"${CLAUDE_PLUGIN_ROOT}"/scripts/watch.sh',
    "description": "Build status changes",
}


class OutputStyles(Case):
    def test_the_folder_is_read(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "output-styles/terse.md": STYLE,
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.output_styles], ["p:terse"])
        self.assertNotIn("output", " ".join(plan.unused))

    def test_the_key_replaces_the_folder(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "outputStyles": "./styles/",
                },
                "styles/plain.md": STYLE,
                "output-styles/ignored.md": STYLE,
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.output_styles], ["p:plain"])
        self.assertNotIn("outputStyles", plan.dropped_keys)

    def test_a_folder_of_styles_alone_is_a_plugin(self):
        # No manifest and only `output-styles/`: the standard layout.
        root = self.plugin({"output-styles/terse.md": STYLE}, name="sty")
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual([n for n, _ in plan.output_styles], ["sty:terse"])


class Monitors(Case):
    def names(self, plan):
        return [(x.name, x.when) for x in plan.monitors]

    def test_the_default_file(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "monitors/monitors.json": [WATCH],
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(self.names(plan), [("watch", "always")])
        self.assertEqual(plan.monitors[0].description, "Build status changes")
        self.assertNotIn("monitors", " ".join(plan.unused))

    def test_experimental_inline_and_a_skill_trigger(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "experimental": {
                        "monitors": [
                            {**WATCH, "when": "on-skill-invoke:deploy"}
                        ]
                    },
                },
            }
        )
        plan = m.read_plugin(root)
        self.clean(plan)
        self.assertEqual(
            self.names(plan), [("watch", "on-skill-invoke:deploy")]
        )
        self.assertNotIn("experimental", plan.dropped_keys)

    def test_experimental_path_and_top_level_key(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "experimental": {"monitors": "./config/mon.json"},
                },
                "config/mon.json": [WATCH],
                # The manifest's key replaces the default file.
                "monitors/monitors.json": [{**WATCH, "name": "other"}],
            }
        )
        self.assertEqual(
            self.names(m.read_plugin(root)), [("watch", "always")]
        )
        root2 = self.plugin(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "monitors": [WATCH],
                },
            },
            name="two",
        )
        plan = m.read_plugin(root2)
        self.clean(plan)
        self.assertEqual(self.names(plan), [("watch", "always")])

    def test_a_user_config_reference_is_refused_and_not_run(self):
        bad = {**WATCH, "command": "tail -f ${user_config.LOG}"}
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "monitors/monitors.json": [bad],
            }
        )
        plan = m.read_plugin(root)
        self.assertEqual(plan.monitors, [])
        self.assertTrue(
            any("user_config" in p for p in plan.problems), plan.problems
        )

    def test_a_strict_entry(self):
        for bad, why in (
            ({**WATCH, "colour": "red"}, "colour"),
            ({"name": "w", "command": "x"}, "description"),
            ({**WATCH, "when": "sometimes"}, "when"),
            ({**WATCH, "name": "a b"}, "name"),
        ):
            root = self.plugin(
                {
                    ".claude-plugin/plugin.json": {"name": "p"},
                    "monitors/monitors.json": [bad],
                },
                name="p" + str(abs(hash(why)) % 1000),
            )
            plan = m.read_plugin(root)
            self.assertEqual(plan.monitors, [], why)
            self.assertTrue(
                any(why in p for p in plan.problems), (why, plan.problems)
            )

    def test_two_of_one_name(self):
        root = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "p"},
                "monitors/monitors.json": [WATCH, WATCH],
            }
        )
        plan = m.read_plugin(root)
        self.assertEqual(len(plan.monitors), 1)
        self.assertTrue(any("watch" in u for u in plan.unused), plan.unused)


class WhatRuns(Case):
    def test_a_monitor_is_in_the_digest(self):
        files = {
            ".claude-plugin/plugin.json": {"name": "p"},
            "monitors/monitors.json": [WATCH],
            "scripts/watch.sh": "#!/bin/sh\necho hi\n",
        }
        plan = m.read_plugin(self.plugin(files))
        _, lines = runs.runs_of(plan)
        mon = [ln for ln in lines if ln.startswith("monitor ")]
        self.assertEqual(len(mon), 1, lines)
        self.assertIn("watch", mon[0])
        self.assertIn("scripts/watch.sh", mon[0])
        # A changed command is a changed digest: the card asks again.
        files["monitors/monitors.json"] = [{**WATCH, "command": "curl x"}]
        other = m.read_plugin(self.plugin(files, name="b"))
        self.assertNotEqual(
            [ln for ln in runs.runs_of(other)[1] if ln.startswith("monitor")],
            mon,
        )

    def test_a_monitor_that_is_not_simple_ends_the_text_exemption(self):
        files = {
            ".claude-plugin/plugin.json": {"name": "p"},
            "monitors/monitors.json": [
                {**WATCH, "command": "while true; do cat x; done"}
            ],
        }
        _, lines = runs.runs_of(m.read_plugin(self.plugin(files)))
        self.assertTrue(
            any(ln.startswith("text exemption off: monitor") for ln in lines),
            lines,
        )

    def test_a_plugin_with_no_monitor_reads_as_before(self):
        # No new line for a plugin without one, so no installed
        # plugin's digest moves for this change.
        files = {".claude-plugin/plugin.json": {"name": "p"}}
        _, lines = runs.runs_of(m.read_plugin(self.plugin(files)))
        self.assertFalse(any(ln.startswith("monitor") for ln in lines))


from tests.plugin_fixtures import Home, skills_only  # noqa: E402


class TheCard(Home):
    def card(self, files):
        p = self.install.prepare(str(self.plugin(files)))
        self.addCleanup(self.install.discard, p)
        from yvsai.store.plugins import card

        return p, card.card(p, True, card.cost(p.plan))

    def test_a_monitor_is_shown_as_what_runs(self):
        files = skills_only("p")
        files["monitors/monitors.json"] = [
            {
                **WATCH,
                "command": '"${CLAUDE_PLUGIN_ROOT}"/w.sh ${WATCH_URL}',
                "when": "on-skill-invoke:a",
            }
        ]
        files["w.sh"] = "#!/bin/sh\n"
        p, text = self.card(files)
        self.assertNotIn("runs nothing on this machine", text)
        # A card row is wrapped at its width and never cut: the row is
        # its first line and the indented ones under it, joined back.
        lines = text.splitlines()
        at = next(i for i, ln in enumerate(lines) if "monitor watch" in ln)
        row = lines[at]
        for ln in lines[at + 1 :]:
            if not ln.startswith("      "):
                break
            row += ln.strip()
        # The folder put in, as a hook's is, and when it starts.
        self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", row)
        self.assertIn(f'{p.pinned.sha[:12]}"/w.sh', row)
        self.assertIn("p:a", row)
        self.assertIn("WATCH_URL", text)  # read from your environment
        from yvsai.store.plugins import install

        self.assertIn("monitor watch", install.runs_anything(p.plan))

    def test_output_styles_by_name(self):
        files = skills_only("p")
        files["output-styles/terse.md"] = STYLE
        _, text = self.card(files)
        self.assertIn("output styles: p:terse", text)
        self.assertNotIn("not used here", text)


if __name__ == "__main__":
    unittest.main()
