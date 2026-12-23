"""Preparing an install, committing it, and the marketplaces it reads."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from tests.plugin_fixtures import Home, skills_only, with_hook


class TheFolderDoor(Home):
    def test_prepare_reads_a_folder_into_a_plan_and_a_staged_copy(self):
        src = self.plugin(skills_only("p"))
        p = self.install.prepare(str(src))
        self.addCleanup(self.install.discard, p)
        self.assertEqual(p.market, "local")
        self.assertEqual(p.plan.name, "p")
        self.assertEqual(p.pinned.kind, "folder")
        self.assertTrue(p.staged.is_dir())
        self.assertIn(p.staged, [*self.staging_left()])
        self.assertEqual([n for n, _ in p.plan.skills], ["p:a"])
        self.assertEqual(len(p.runs[0]), 64)

    def test_commit_installs_what_was_staged_and_clears_the_staging(self):
        src = self.plugin(skills_only("p"))
        p = self.install.prepare(str(src))
        inst = self.install.commit(p, fenced=True, config={})
        self.assertEqual(inst.id, "local/p")
        self.assertIn("local/p", self.store.load())
        self.assertTrue((inst.path / "skills/a/SKILL.md").is_file())
        self.assertEqual(self.staging_left(), [])

    def test_a_copied_link_installs_and_holds_to_its_own_digest(self):
        files = skills_only("p")
        files["AGENTS.md"] = "agents"
        src = self.plugin(files)
        (src / "CLAUDE.md").symlink_to("AGENTS.md")
        p = self.install.prepare(str(src))
        self.assertEqual(p.links, [("CLAUDE.md", "AGENTS.md")])
        inst = self.install.commit(p, fenced=True, config={})
        got = inst.path / "CLAUDE.md"
        self.assertFalse(got.is_symlink())
        self.assertEqual(got.read_text(), "agents")
        self.store._plans.clear()
        self.store._verdicts.clear()
        self.assertEqual(
            [i.id for i, _ in self.store.active("g")], ["local/p"]
        )

    def test_discard_leaves_nothing(self):
        src = self.plugin(skills_only("p"))
        p = self.install.prepare(str(src))
        self.install.discard(p)
        self.assertEqual(self.staging_left(), [])
        self.assertEqual(self.store.load(), {})

    def test_a_folder_with_problems_is_refused_and_leaves_no_staging(self):
        src = self.plugin(
            {
                ".claude-plugin/plugin.json": {"name": "Bad Name"},
                "skills/a/SKILL.md": "---\nname: a\n---\nx\n",
            }
        )
        with self.assertRaises(ValueError) as e:
            self.install.prepare(str(src))
        self.assertIn("not installable", str(e.exception))
        self.assertEqual(self.staging_left(), [])

    def test_nothing_there_is_a_sentence(self):
        with self.assertRaises(ValueError):
            self.install.prepare(str(self.tmp / "nowhere"))

    def test_config_values_go_where_their_kind_says(self):
        src = self.plugin(with_hook("p"))
        p = self.install.prepare(str(src))
        inst = self.install.commit(
            p, fenced=True, config={"API_KEY": "s3cret", "REGION": "eu"}
        )
        self.assertEqual(self.keys.into["plugin.local.p.API_KEY"], "s3cret")
        self.assertEqual(
            self.install.config_of(inst), {"API_KEY": "s3cret", "REGION": "eu"}
        )
        from yvsai import paths

        for f in paths.plugins_dir().rglob("*.json"):
            self.assertNotIn("s3cret", f.read_text(), f)
        self.assertEqual(sorted(inst.config_keys), ["API_KEY", "REGION"])

    def test_a_reinstall_keeps_where_it_was_switched_off(self):
        src = self.plugin(skills_only("p"))
        first = self.install.commit(self.install.prepare(str(src)), True, {})
        items = self.store.load()
        items["local/p"].off_in = ["proj"]
        self.store.save(items)
        (src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Changed.\n---\nNew.\n"
        )
        again = self.install.commit(self.install.prepare(str(src)), True, {})
        self.assertEqual(again.off_in, ["proj"])
        self.assertEqual(again.installed_at, first.installed_at)
        self.assertEqual(self.store.load()["local/p"].off_in, ["proj"])


class AnIdIsItsSource(Home):
    """A direct install's id is `<kind's market>/<plugin's own name>`, so a
    different source with the same name lands on the same id."""

    def first(self):
        src = self.plugin(with_hook("p"))
        inst = self.install.commit(
            self.install.prepare(str(src)),
            True,
            {"API_KEY": "s3cret", "REGION": "eu"},
        )
        items = self.store.load()
        items[inst.id].off_in = ["proj"]
        self.store.save(items)
        return src, inst

    def test_another_source_of_the_same_name_inherits_nothing(self):
        self.first()
        other = self.plugin(with_hook("p"))
        inst = self.install.commit(self.install.prepare(str(other)), True, {})
        self.assertEqual(inst.id, "local/p")
        self.assertEqual(inst.off_in, [])
        self.assertEqual(self.store.load()["local/p"].off_in, [])
        self.assertEqual(self.install.config_of(inst), {})
        self.assertNotIn("plugin.local.p.API_KEY", self.keys.into)
        from yvsai import paths

        kept = paths.plugins_dir() / "config.json"
        self.assertNotIn("local/p", kept.read_text())

    def test_the_same_source_again_keeps_its_settings(self):
        src, _ = self.first()
        (src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Changed.\n---\nNew.\n"
        )
        inst = self.install.commit(self.install.prepare(str(src)), True, {})
        self.assertEqual(inst.off_in, ["proj"])
        self.assertEqual(
            self.install.config_of(inst),
            {"API_KEY": "s3cret", "REGION": "eu"},
        )

    def test_the_card_says_it_replaces_another_source(self):
        src, _ = self.first()
        other = self.plugin(with_hook("p"))
        p = self.install.prepare(str(other))
        self.addCleanup(self.install.discard, p)
        from yvsai.store.plugins import card

        text = card.card(p, True, 0)
        self.assertIn(f"replaces local/p from {src}", text)
        self.assertIn(str(other), text)
        self.assertIn("saved settings are dropped", text)

    def test_the_same_source_is_not_called_a_replacement(self):
        src, _ = self.first()
        p = self.install.prepare(str(src))
        self.addCleanup(self.install.discard, p)
        from yvsai.store.plugins import card

        self.assertNotIn("replaces", card.card(p, True, 0))


class TheModelDoor(Home):
    def test_a_folder_an_archive_and_a_bare_git_url_are_refused(self):
        folder = self.plugin(skills_only("p"))
        zipped = self.tmp / "p.zip"
        zipped.write_bytes(b"PK\x05\x06" + b"\0" * 18)
        for spec in (
            str(folder),
            str(zipped),
            "https://git.example/p.git#main",
        ):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as e:
                    self.install.prepare(spec, who="model")
                self.assertIn("/plugin install", str(e.exception))
        self.assertEqual(self.staging_left(), [])

    def test_a_github_source_is_the_models_to_ask_for(self):
        self.github(skills_only("p"))
        p = self.install.prepare("owner/repo", who="model")
        self.addCleanup(self.install.discard, p)
        self.assertEqual(p.market, "github")
        self.assertEqual(p.plan.name, "p")

    def test_with_no_fence_anything_that_runs_is_refused(self):
        self.fence = False
        self.github(with_hook("p"))
        with self.assertRaises(ValueError) as e:
            self.install.prepare("owner/repo", who="model")
        said = str(e.exception)
        self.assertIn("/plugin install", said)
        self.assertIn("hook", said)
        self.assertEqual(self.staging_left(), [])

    def test_with_no_fence_a_skills_only_plugin_still_installs(self):
        self.fence = False
        self.github(skills_only("p"))
        p = self.install.prepare("owner/repo", who="model")
        self.addCleanup(self.install.discard, p)
        self.assertEqual(p.plan.name, "p")

    def test_the_person_may_install_what_runs_with_no_fence(self):
        self.fence = False
        self.github(with_hook("p"))
        p = self.install.prepare("owner/repo")
        self.addCleanup(self.install.discard, p)
        self.assertTrue(self.install.runs_anything(p.plan))

    def test_a_fence_that_cannot_be_asked_is_no_fence(self):
        # The seam's own fallback: a fence module that fails when asked
        # is "cannot", so the model's door fails closed.
        from yvsai.store.plugins import fence

        def broken():
            raise OSError("no namespace")

        with mock.patch.object(fence, "can_fence", broken):
            self.assertFalse(self.real_can_fence())


class WhatRuns(Home):
    def test_each_kind_that_runs_is_named(self):
        from yvsai.store.plugins import manifest

        src = self.plugin(with_hook("p"))
        plan = manifest.read_plugin(src)
        said = " ".join(self.install.runs_anything(plan))
        for word in ("hook", "server srv", "bin/p-tool", "script"):
            self.assertIn(word, said)
        # A remote server is not a program on this machine.
        self.assertNotIn("server web", said)

    def test_skills_alone_run_nothing(self):
        from yvsai.store.plugins import manifest

        plan = manifest.read_plugin(self.plugin(skills_only("p")))
        self.assertEqual(self.install.runs_anything(plan), [])


def market_folder(home: Home, name: str = "mk", entries=None) -> Path:
    plugins = entries or [
        {"name": "p", "source": "./plugins/p", "description": "A plugin."},
        {
            "name": "n",
            "source": {
                "source": "npm",
                "package": "x",
                "registry": "https://npm.example.com",
            },
        },
    ]
    files = {
        ".claude-plugin/marketplace.json": {
            "name": name,
            "owner": {"name": "someone"},
            "plugins": plugins,
        },
    }
    for rel, body in skills_only("p").items():
        files[f"plugins/p/{rel}"] = body
    return home.plugin(files, folder=f"market-{name}")


class TheMarketplaces(Home):
    def test_an_added_marketplace_is_kept_and_its_entry_installs(self):
        folder = market_folder(self)
        m = self.install.add_market(str(folder))
        self.assertEqual(m.name, "mk")
        self.assertIn("mk", self.install.markets())
        p = self.install.prepare("p@mk")
        inst = self.install.commit(p, True, {})
        self.assertEqual(inst.id, "mk/p")
        self.assertEqual(inst.market, "mk")

    def test_the_listing_is_read_from_the_kept_copy(self):
        folder = market_folder(self)
        self.install.add_market(str(folder))
        from yvsai import paths

        kept = paths.plugins_dir() / "markets" / "mk"
        self.assertTrue((kept / ".claude-plugin/marketplace.json").is_file())
        m = self.install.load_market("mk")
        self.assertEqual(sorted(m.entries), ["n", "p"])

    def test_an_unknown_market_is_a_sentence(self):
        with self.assertRaises(ValueError) as e:
            self.install.prepare("p@nowhere")
        self.assertIn("nowhere", str(e.exception))

    def test_an_entry_that_cannot_run_here_says_why(self):
        self.install.add_market(str(market_folder(self)))
        with self.assertRaises(ValueError) as e:
            self.install.prepare("n@mk")
        self.assertIn("npm", str(e.exception))

    def test_an_entry_the_market_does_not_list(self):
        self.install.add_market(str(market_folder(self)))
        with self.assertRaises(ValueError) as e:
            self.install.prepare("zz@mk")
        self.assertIn("zz", str(e.exception))

    def test_a_market_may_not_take_a_known_or_reserved_name(self):
        from yvsai.store.plugins import market

        for name in (*market.KNOWN, "local", "github", "git"):
            with self.subTest(name=name):
                folder = market_folder(self, name=name)
                with self.assertRaises(ValueError):
                    self.install.add_market(str(folder))
                self.assertNotIn(name, self.install.added_markets())

    def test_a_market_name_that_is_not_a_plain_name_is_refused(self):
        folder = market_folder(self, name="../x")
        with self.assertRaises(ValueError):
            self.install.add_market(str(folder))
        self.assertEqual(self.install.added_markets(), {})

    def test_the_known_ones_are_listed_without_a_fetch(self):
        from yvsai.store.plugins import market

        listed = self.install.markets()
        for name in market.KNOWN:
            self.assertIn(name, listed)

    def test_removing_a_market_forgets_it(self):
        self.install.add_market(str(market_folder(self)))
        self.assertTrue(self.install.remove_market("mk"))
        self.assertNotIn("mk", self.install.added_markets())
        self.assertFalse(self.install.remove_market("mk"))

    def test_a_name_another_source_holds_is_not_taken(self):
        self.install.add_market(str(market_folder(self)))
        from yvsai import paths

        kept = paths.plugins_dir() / "markets/mk/.claude-plugin"
        before = (kept / "marketplace.json").read_text()
        first = self.install.added_markets()["mk"]["source"]
        other = market_folder(self, entries=[{"name": "q", "source": "./q"}])
        other = other.rename(self.tmp / "src" / "elsewhere")
        with self.assertRaises(ValueError) as e:
            self.install.add_market(str(other))
        self.assertIn("mk", str(e.exception))
        self.assertEqual(self.install.added_markets()["mk"]["source"], first)
        self.assertEqual((kept / "marketplace.json").read_text(), before)

    def test_the_same_source_added_again_is_read_again(self):
        folder = market_folder(self)
        self.install.add_market(str(folder))
        m = self.install.add_market(str(folder))
        self.assertEqual(m.name, "mk")

    def test_a_refresh_that_renames_the_market_keeps_the_old_record(self):
        folder = market_folder(self)
        self.install.add_market(str(folder))
        f = folder / ".claude-plugin/marketplace.json"
        data = json.loads(f.read_text())
        data["name"] = "other"
        f.write_text(json.dumps(data))
        rec = dict(self.install.added_markets()["mk"])
        with self.assertRaises(ValueError) as e:
            self.install.load_market("mk", refresh=True)
        self.assertIn("other", str(e.exception))
        self.assertEqual(self.install.added_markets()["mk"], rec)
        self.assertNotIn("other", self.install.added_markets())
        from yvsai import paths

        self.assertFalse((paths.plugins_dir() / "markets/other").exists())

    def test_the_kept_file_holds_no_secret_and_is_json(self):
        self.install.add_market(str(market_folder(self)))
        from yvsai import paths

        data = json.loads((paths.plugins_dir() / "known.json").read_text())
        self.assertIn("mk", data["markets"])


if __name__ == "__main__":
    unittest.main()
