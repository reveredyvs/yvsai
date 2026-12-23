"""`/plugin` and `plugin_install` for what a manifest says of its install."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_plugin_command import _Cmd
from tests.test_plugin_parity_install import plugin_files


class _Market(_Cmd):
    def market(self, plugins: dict[str, dict], entry=None) -> None:
        entry = entry or {}
        files = {
            ".claude-plugin/marketplace.json": {
                "name": "mk",
                "owner": {"name": "someone"},
                "plugins": [
                    {
                        "name": n,
                        "source": f"./plugins/{n}",
                        **entry.get(n, {}),
                    }
                    for n in plugins
                ],
            }
        }
        for n, keys in plugins.items():
            for rel, body in plugin_files(n, **keys).items():
                files[f"plugins/{n}/{rel}"] = body
        folder = self.plugin(files, folder="market-mk")
        self.install.add_market(str(folder))


class Dependencies(_Market):
    def test_one_card_one_yes_installs_both(self):
        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        out = self.typed(self.app(), "/plugin install app@mk")
        ((card, _),) = self.cards
        self.assertIn("needs 1 more plugin", card)
        self.assertEqual(sorted(self.store.load()), ["mk/app", "mk/vault"])
        self.assertIn("1 plugin with it", out)

    def test_a_no_installs_neither(self):
        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        self.typed(self.app("deny"), "/plugin install app@mk")
        self.assertEqual(self.store.load(), {})
        self.assertEqual(self.staging_left(), [])

    def test_a_dependencys_settings_are_asked_too(self):
        self.market(
            {
                "app": {"dependencies": ["vault"]},
                "vault": {
                    "userConfig": {
                        "WHERE": {"type": "string", "title": "Where"}
                    }
                },
            }
        )
        app = self.app(answers=[([], "eu")])
        self.typed(app, "/plugin install app@mk")
        inst = self.store.load()["mk/vault"]
        self.assertEqual(self.install.config_of(inst), {"WHERE": "eu"})

    def test_the_model_door_installs_both_too(self):
        from yvsai.tools.plugin_tools import PluginInstall

        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        tool = PluginInstall()
        card = tool.card({"source": "app@mk"})
        self.assertIn("needs 1 more plugin", card)
        out = tool.run(source="app@mk")
        self.assertNotIn("error", out)
        self.assertEqual(sorted(self.store.load()), ["mk/app", "mk/vault"])
        self.assertIn("vault", out)


class SwitchedOff(_Market):
    def test_it_is_said_after_the_install(self):
        self.market({"p": {"defaultEnabled": False}})
        out = self.typed(self.app(), "/plugin install p@mk")
        self.assertIn("installed switched off", out)
        self.assertFalse(self.store.load()["mk/p"].enabled)

    def test_the_marketplace_entry_overrides_the_manifest(self):
        self.market({"p": {}}, entry={"p": {"defaultEnabled": False}})
        self.typed(self.app(), "/plugin install p@mk")
        self.assertFalse(self.store.load()["mk/p"].enabled)


class Onboarding(_Market):
    def files(self, **face):
        return {
            "interface": {"defaultPrompt": ["Summarise my notes."], **face},
            "onboardingSkill": "./skills/p-s/SKILL.md",
        }

    def test_the_skill_rides_the_next_turn_once(self):
        self.market({"p": self.files()})
        app = self.app(answers=[([], "")])
        self.typed(app, "/plugin install p@mk")
        self.assertEqual(app._onboard_skills, ["p:p-s"])

    def test_a_default_prompt_is_offered_and_sent_when_picked(self):
        self.market({"p": self.files()})
        sent = []
        app = self.app(answers=[(["Summarise my notes."], "")])
        app._submit = sent.append
        self.typed(app, "/plugin install p@mk")
        q = self.questions[-1]
        self.assertIn("Summarise my notes.", [o.label for o in q.options])
        self.assertEqual(sent, ["Summarise my notes."])

    def test_not_now_sends_nothing(self):
        self.market({"p": self.files()})
        sent = []
        app = self.app(answers=[(["not now"], "")])
        app._submit = sent.append
        self.typed(app, "/plugin install p@mk")
        self.assertEqual(sent, [])


class TheSessionLoadsIt(unittest.TestCase):
    def test_an_onboarding_skill_is_remembered_ahead_of_the_line(self):
        from yvsai.core.session import Session

        notes = []
        fake = NS(
            _onboard_skills=["p:p-s"],
            _remember_turn=notes.append,
            history=[],
        )
        with mock.patch(
            "yvsai.store.skills.index.view", lambda name: f"BODY of {name}"
        ):
            Session._onboard_context(fake)
            Session._onboard_context(fake)
        self.assertEqual(len(notes), 1, "taken once")
        self.assertIn("BODY of p:p-s", str(notes[0].content))
        self.assertEqual(fake._onboard_skills, [])


class Browse(_Market):
    def opened(self):
        app = self.app()
        specs = []
        app.screen.dialog = NS(open=specs.append)
        with mock.patch.object(
            self.install, "markets", lambda: {"mk": "a folder"}
        ):
            self.typed(app, "/plugin browse")
        (spec,) = specs
        ((_n, rows),) = spec.tabs
        return {r.key.split(":", 1)[1]: r for r in rows}

    def test_a_row_says_what_its_plugin_holds_in_words(self):
        self.market(
            {"p": {}, "q": {}},
            entry={
                "p": {
                    "hooks": {"Stop": []},
                    "mcpServers": {"s": {}},
                    "skills": ["./skills/x"],
                    "agents": ["./agents/a.md"],
                    "lspServers": {},
                    "workflows": "./w",
                },
            },
        )
        rows = self.opened()
        self.assertEqual(
            rows["p"].tail.split(" · ")[0],
            "hooks MCP skills agents LSP workflows",
        )
        # The entry does not say: nothing is fetched to find out.
        self.assertNotIn("hooks", rows["q"].tail)

    def test_display_name_and_category_come_from_the_entry(self):
        self.market(
            {"p": {}},
            entry={"p": {"displayName": "Pretty P", "category": "Dev"}},
        )
        rows = self.opened()
        self.assertIn("Pretty P", rows["p"].label)
        self.assertIn("Dev", rows["p"].help)


class ThePanel(_Market):
    def test_installed_plugins_are_grouped_by_category(self):
        src = self.plugin(
            {
                **plugin_files("p"),
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "version": "1.0.0",
                    "interface": {"category": "Dev", "displayName": "Pretty"},
                },
            }
        )
        self.typed(self.app(), f"/plugin install {src}")
        app = self.app()
        self.typed(app, "/plugin")
        ((_t, text, _kw),) = self.panels
        rows = text.splitlines()
        i = next(i for i, r in enumerate(rows) if r.strip() == "Dev")
        self.assertIn("Pretty", rows[i + 1])

    def test_a_failed_npm_install_is_on_its_row(self):
        from yvsai.store.plugins import node

        src = self.plugin(plugin_files("p"))
        self.typed(self.app(), f"/plugin install {src}")
        with mock.patch.object(
            node, "mark", lambda inst: "npm install failed"
        ):
            app = self.app()
            self.typed(app, "/plugin")
        ((_t, text, _kw),) = self.panels
        self.assertIn("npm install failed", text)


if __name__ == "__main__":
    unittest.main()
