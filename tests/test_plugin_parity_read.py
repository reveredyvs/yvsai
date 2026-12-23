"""What a plugin's manifest says about how it installs, read into its plan."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from tests.plugin_fixtures import SKILL, build


def bundle(files: dict) -> bytes:
    """An `.mcpb` archive of `files` (name -> text or JSON-able)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, body in files.items():
            if isinstance(body, (dict, list)):
                body = json.dumps(body)
            z.writestr(name, body)
    return out.getvalue()


BUNDLE_MANIFEST = {
    "manifest_version": "0.2",
    "name": "notes",
    "version": "1.0.0",
    "server": {
        "type": "node",
        "entry_point": "server/index.js",
        "mcp_config": {
            "command": "node",
            "args": ["${__dirname}/server/index.js"],
            "env": {"NOTES_KEY": "${user_config.notes_key}"},
        },
    },
    "user_config": {
        "notes_key": {
            "type": "string",
            "title": "Notes key",
            "sensitive": True,
        }
    },
}


class _Reads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.n = 0

    def read(self, manifest: dict, extra: dict | None = None, rel=None):
        from yvsai.store.plugins import manifest as m

        self.n += 1
        files = {
            rel or ".claude-plugin/plugin.json": {"name": "p", **manifest},
            "skills/a/SKILL.md": SKILL.format(name="a"),
            **(extra or {}),
        }
        return m.read_plugin(build(self.tmp / f"p{self.n}", files))


class TheDependencies(_Reads):
    def test_three_shapes_are_read(self):
        plan = self.read(
            {
                "dependencies": [
                    "vault",
                    "lint@other",
                    {"name": "fmt", "marketplace": "mk", "version": "1.2.0"},
                ]
            }
        )
        self.assertEqual(plan.problems, [])
        self.assertEqual(
            plan.dependencies,
            [("vault", "", ""), ("lint", "other", ""), ("fmt", "mk", "1.2.0")],
        )
        self.assertNotIn("dependencies", plan.dropped_keys)

    def test_a_name_that_is_not_a_plugin_name_is_a_problem(self):
        for bad in ("Bad Name", "a/b", "x@", {"marketplace": "mk"}, 7):
            with self.subTest(bad=bad):
                plan = self.read({"dependencies": [bad]})
                self.assertTrue(plan.problems)
                self.assertEqual(plan.dependencies, [])

    def test_itself_is_a_problem(self):
        plan = self.read({"dependencies": ["p"]})
        self.assertTrue(any("itself" in x for x in plan.problems))


class TheSmallFields(_Reads):
    def test_default_enabled_false_is_read_and_true_is_the_default(self):
        self.assertTrue(self.read({}).default_enabled)
        self.assertFalse(self.read({"defaultEnabled": False}).default_enabled)
        plan = self.read({"defaultEnabled": "no"})
        self.assertTrue(plan.problems, "a string is not a boolean")

    def test_network_hosts_are_listed_and_scrubbed(self):
        plan = self.read(
            {"network": {"hosts": ["api.example.com", "*.cdn.io", "a\x1bb"]}}
        )
        self.assertEqual(plan.problems, [])
        self.assertEqual(
            plan.network_hosts, ["api.example.com", "*.cdn.io", "a?b"]
        )

    def test_network_of_the_wrong_shape_is_a_problem(self):
        self.assertTrue(self.read({"network": ["x"]}).problems)
        self.assertTrue(self.read({"network": {"hosts": "x"}}).problems)


class TheCodexInterface(_Reads):
    def full(self):
        return {
            "interface": {
                "displayName": "My Plugin",
                "category": "Productivity",
                "brandColor": "#10A37F",
                "logo": "./assets/logo.png",
                "defaultPrompt": [
                    "Use My Plugin to summarize notes.",
                    "Use My Plugin to triage.",
                ],
            },
            "onboardingSkill": "./skills/a/SKILL.md",
        }

    def test_the_codex_layout_reads_its_interface(self):
        files = {"assets/logo.png": b"\x89PNG"}
        plan = self.read(self.full(), files, rel=".codex-plugin/plugin.json")
        self.assertEqual(plan.problems, [])
        self.assertEqual(plan.display_name, "My Plugin")
        self.assertEqual(plan.category, "Productivity")
        self.assertEqual(plan.brand_color, "#10A37F")
        self.assertEqual(plan.logo, "assets/logo.png")
        self.assertEqual(plan.onboarding_skill, "p:a")
        self.assertEqual(
            plan.default_prompts,
            ["Use My Plugin to summarize notes.", "Use My Plugin to triage."],
        )

    def test_the_shared_layout_reads_it_under_extensions(self):
        face = self.full()
        man = {
            "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin"
            ".schema.json",
            "extensions": {
                "com.openai": {
                    "interface": face["interface"],
                    "onboardingSkill": face["onboardingSkill"],
                }
            },
        }
        plan = self.read(man, {"assets/logo.png": b"x"}, rel="plugin.json")
        self.assertEqual(plan.problems, [])
        self.assertEqual(plan.display_name, "My Plugin")
        self.assertEqual(plan.onboarding_skill, "p:a")

    def test_a_top_level_display_name_is_claude_codes(self):
        self.assertEqual(
            self.read({"displayName": "Deploy Tools"}).display_name,
            "Deploy Tools",
        )

    def test_a_brand_colour_that_is_not_hex_is_left_out_and_said(self):
        plan = self.read({"interface": {"brandColor": "red; x"}})
        self.assertEqual(plan.brand_color, "")
        self.assertTrue(any("brandColor" in u for u in plan.unused))

    def test_a_logo_outside_the_folder_is_a_problem(self):
        plan = self.read({"interface": {"logo": "../logo.png"}})
        self.assertTrue(plan.problems)

    def test_an_onboarding_skill_the_plugin_lacks_is_a_problem(self):
        plan = self.read({"onboardingSkill": "./skills/zz/SKILL.md"})
        self.assertEqual(plan.onboarding_skill, "")
        self.assertTrue(plan.unused or plan.problems)

    def test_one_prompt_as_a_string_is_a_list_of_one(self):
        plan = self.read({"interface": {"defaultPrompt": "Hello\nthere"}})
        self.assertEqual(plan.default_prompts, ["Hello there"])


class TheBundles(_Reads):
    def test_a_bundle_inside_the_folder_is_a_server(self):
        plan = self.read(
            {"mcpServers": "./notes.mcpb"},
            {
                "notes.mcpb": bundle(
                    {
                        "manifest.json": BUNDLE_MANIFEST,
                        "server/index.js": "// server\n",
                    }
                )
            },
        )
        self.assertEqual(plan.problems, [])
        self.assertIn("notes", plan.servers)
        spec = plan.servers["notes"]
        self.assertEqual(spec["command"], "node")
        b = plan.bundles["notes"]
        self.assertEqual(b["path"], "notes.mcpb")
        self.assertEqual(len(b["sha256"]), 64)
        self.assertEqual(
            spec["args"],
            [f"${{CLAUDE_PLUGIN_DATA}}/mcpb/{b['dir']}/server/index.js"],
        )
        self.assertEqual(
            spec["env"], {"NOTES_KEY": "${user_config.notes_key}"}
        )
        # Its own settings are asked as the plugin's are.
        self.assertTrue(plan.user_config["notes_key"]["sensitive"])

    def test_a_dxt_and_a_list_mixed_with_a_json_file(self):
        plan = self.read(
            {"mcpServers": ["./more.json", "./b.dxt"]},
            {
                "more.json": {"mcpServers": {"m": {"command": "mm"}}},
                "b.dxt": bundle({"manifest.json": BUNDLE_MANIFEST}),
            },
        )
        self.assertEqual(plan.problems, [])
        self.assertEqual(sorted(plan.servers), ["m", "notes"])

    def test_a_bundle_url_is_refused_with_its_reason(self):
        plan = self.read({"mcpServers": "https://example.com/s.mcpb"})
        self.assertTrue(
            any("address" in p and "bundle" in p for p in plan.problems),
            plan.problems,
        )

    def test_a_bundle_that_is_not_an_archive_is_a_problem(self):
        plan = self.read({"mcpServers": "./x.mcpb"}, {"x.mcpb": "not a zip"})
        self.assertTrue(plan.problems)

    def test_a_bundle_with_no_server_config_is_a_problem(self):
        plan = self.read(
            {"mcpServers": "./x.mcpb"},
            {"x.mcpb": bundle({"manifest.json": {"name": "x"}})},
        )
        self.assertTrue(plan.problems)

    def test_a_bundle_setting_clashing_with_the_plugins_is_a_problem(self):
        plan = self.read(
            {
                "mcpServers": "./notes.mcpb",
                "userConfig": {"notes_key": {"type": "string"}},
            },
            {"notes.mcpb": bundle({"manifest.json": BUNDLE_MANIFEST})},
        )
        self.assertTrue(any("notes_key" in p for p in plan.problems))


class TheChannels(_Reads):
    def chan(self, **entry):
        return self.read(
            {
                "mcpServers": {
                    "tg": {
                        "command": "node",
                        "env": {"TOKEN": "${user_config.bot_token}"},
                    }
                },
                "channels": [{"server": "tg", **entry}],
            }
        )

    def test_a_channel_binds_one_of_its_servers(self):
        plan = self.chan(
            displayName="Telegram",
            userConfig={
                "bot_token": {
                    "type": "string",
                    "title": "Bot token",
                    "description": "Telegram bot token",
                    "sensitive": True,
                }
            },
        )
        self.assertEqual(plan.problems, [])
        self.assertEqual(plan.channels, [{"server": "tg", "name": "Telegram"}])
        self.assertTrue(plan.user_config["bot_token"]["sensitive"])
        self.assertFalse(any("channels" in u for u in plan.unused))

    def test_a_channel_on_a_server_it_does_not_have_is_a_problem(self):
        plan = self.read({"channels": [{"server": "nope"}]})
        self.assertTrue(any("nope" in p for p in plan.problems))

    def test_an_unknown_key_in_a_channel_is_a_problem(self):
        # Strict objects, as the reference has them.
        self.assertTrue(self.chan(frob=1).problems)

    def test_the_name_defaults_to_the_server(self):
        self.assertEqual(
            self.chan().channels, [{"server": "tg", "name": "tg"}]
        )


if __name__ == "__main__":
    unittest.main()
