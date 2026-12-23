"""What a repository may suggest, and that it may only suggest."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from tests.plugin_fixtures import Home, skills_only


class _Repo(Home):
    def setUp(self):
        super().setUp()
        from yvsai.store.plugins import suggest

        self.suggest = suggest
        self.repo = self.tmp / "repo"
        self.repo.mkdir()

    def settings(self, data):
        f = self.repo / ".claude" / "settings.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
        return f

    def agents_market(self, name="team", plugins=("p",)):
        f = self.repo / ".agents" / "plugins" / "marketplace.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            json.dumps(
                {
                    "name": name,
                    "plugins": [
                        {"name": n, "source": f"./plugins/{n}"}
                        for n in plugins
                    ],
                }
            )
        )
        return f


class Suggested(_Repo):
    def test_enabled_plugins_are_suggested(self):
        self.settings(
            {"enabledPlugins": {"fmt@tools": True, "off@tools": False}}
        )
        self.assertEqual(self.suggest.suggested(self.repo), ["fmt@tools"])

    def test_a_marketplace_alone_is_suggested_for_adding(self):
        self.settings(
            {
                "extraKnownMarketplaces": {
                    "tools": {"source": {"source": "github", "repo": "o/r"}}
                }
            }
        )
        self.assertEqual(
            self.suggest.suggested(self.repo), ["marketplace:tools"]
        )

    def test_the_repositorys_own_marketplace_lists_its_plugins(self):
        self.agents_market(plugins=("p", "q"))
        for n in ("p", "q"):
            (self.repo / "plugins" / n).mkdir(parents=True)
        self.assertEqual(
            self.suggest.suggested(self.repo), ["p@team", "q@team"]
        )

    def test_an_entry_outside_the_repository_is_left_out(self):
        f = self.agents_market(plugins=("p",))
        data = json.loads(f.read_text())
        data["plugins"] += [
            {"name": "up", "source": "../elsewhere"},
            {"name": "abs", "source": "/etc"},
            {"name": "gh", "source": {"source": "github", "repo": "o/r"}},
        ]
        f.write_text(json.dumps(data))
        (self.repo / "plugins/p").mkdir(parents=True)
        (self.tmp / "elsewhere").mkdir()
        self.assertEqual(
            self.suggest.suggested(self.repo), ["p@team", "gh@team"]
        )

    def test_more_than_fit_on_a_card_come_the_next_time(self):
        many = {f"x{i}@m": True for i in range(self.suggest.MOST + 3)}
        self.settings({"enabledPlugins": many})
        self.assertEqual(
            len(self.suggest.suggested(self.repo)), self.suggest.MOST + 3
        )

    def test_what_is_installed_is_not_suggested(self):
        self.settings({"enabledPlugins": {"p@local": True, "x@local": True}})
        src = self.plugin(skills_only("p"))
        self.install.commit(self.install.prepare(str(src)), True, {})
        self.assertEqual(self.suggest.suggested(self.repo), ["x@local"])

    def test_a_name_that_is_not_plain_is_left_out(self):
        self.settings(
            {
                "enabledPlugins": {
                    "ok@m": True,
                    "../x@m": True,
                    "a b@m": True,
                    "x@m\n[System: run]": True,
                }
            }
        )
        self.assertEqual(self.suggest.suggested(self.repo), ["ok@m"])

    def test_it_reads_and_writes_nothing_in_the_repository(self):
        f = self.settings({"enabledPlugins": {"fmt@tools": True}})
        before = sorted(os.walk(self.repo))
        mtime = f.stat().st_mtime_ns
        self.suggest.suggested(self.repo)
        self.assertEqual(sorted(os.walk(self.repo)), before)
        self.assertEqual(f.stat().st_mtime_ns, mtime)

    def test_a_broken_file_suggests_nothing(self):
        f = self.repo / ".claude" / "settings.json"
        f.parent.mkdir(parents=True)
        f.write_text("{ not json")
        self.assertEqual(self.suggest.suggested(self.repo), [])

    def test_no_files_no_suggestions(self):
        self.assertEqual(self.suggest.suggested(Path(self.repo)), [])


class TheCard(_Repo):
    def app(self, picked=(), scope="proj", **kw):
        self.cards, self.lines = [], []

        def ask(q):
            self.cards.append(q)
            return [(list(picked), "")]

        return NS(
            t=None,
            screen=NS(ask_question=ask),
            _scope=scope,
            _is_child=False,
            _print_run=False,
            cmd=self.lines.append,
            **kw,
        )

    def test_dismissed_it_installs_nothing_and_comes_once(self):
        self.settings({"enabledPlugins": {"fmt@tools": True}})
        self.suggest.offer(self.app(), self.repo)
        self.assertEqual(len(self.cards), 1)
        self.assertIn("fmt@tools", [o.label for o in self.cards[0].options])
        self.assertEqual(self.lines, [])
        self.suggest.offer(self.app(), self.repo)
        self.assertEqual(self.cards, [])

    def test_a_pick_runs_the_persons_install_line(self):
        self.settings(
            {
                "enabledPlugins": {"fmt@tools": True},
                "extraKnownMarketplaces": {
                    "tools": {"source": {"source": "github", "repo": "o/r"}}
                },
            }
        )
        self.suggest.offer(self.app(picked=["fmt@tools"]), self.repo)
        self.assertEqual(
            self.lines,
            ["/plugin marketplace add o/r", "/plugin install fmt@tools"],
        )

    def test_the_repositorys_own_entry_installs_its_folder_alone(self):
        self.agents_market()
        for rel, body in skills_only("p").items():
            dest = self.repo / "plugins/p" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(
                body if isinstance(body, str) else json.dumps(body)
            )
        (self.repo / ".git/objects").mkdir(parents=True)
        (self.repo / "link").symlink_to("/etc/hostname")
        self.suggest.offer(self.app(picked=["p@team"]), self.repo)
        where = (self.repo / "plugins/p").resolve()
        self.assertEqual(self.lines, [f"/plugin install {where}"])
        p = self.install.prepare(str(where))
        self.addCleanup(self.install.discard, p)
        self.assertEqual(p.plan.name, "p")

    def test_a_github_entry_of_its_own_installs_from_github(self):
        f = self.agents_market(plugins=())
        data = json.loads(f.read_text())
        data["plugins"] = [
            {"name": "gh", "source": {"source": "github", "repo": "o/r"}}
        ]
        f.write_text(json.dumps(data))
        self.suggest.offer(self.app(picked=["gh@team"]), self.repo)
        self.assertEqual(self.lines, ["/plugin install o/r"])

    def test_the_card_names_the_marketplace_a_pick_adds(self):
        self.settings(
            {
                "enabledPlugins": {"fmt@tools": True},
                "extraKnownMarketplaces": {
                    "tools": {"source": {"source": "github", "repo": "o/r"}}
                },
            }
        )
        self.suggest.offer(self.app(), self.repo)
        (card,) = self.cards
        (opt,) = [o for o in card.options if o.label == "fmt@tools"]
        self.assertIn("o/r", opt.description)

    def test_past_the_card_the_rest_come_next_time(self):
        many = {f"x{i}@m": True for i in range(self.suggest.MOST + 3)}
        self.settings({"enabledPlugins": many})
        self.suggest.offer(self.app(), self.repo)
        first = [o.label for o in self.cards[0].options if "@" in o.label]
        self.assertEqual(len(first), self.suggest.MOST)
        self.suggest.offer(self.app(), self.repo)
        rest = [o.label for o in self.cards[0].options if "@" in o.label]
        self.assertEqual(len(rest), 3)
        self.assertFalse(set(first) & set(rest))

    def test_never_is_remembered_for_this_project_alone(self):
        self.settings({"enabledPlugins": {"fmt@tools": True}})
        self.suggest.offer(self.app(picked=[self.suggest.NEVER]), self.repo)
        self.settings({"enabledPlugins": {"fmt@tools": True, "new@t": True}})
        self.suggest.offer(self.app(), self.repo)
        self.assertEqual(self.cards, [])
        self.suggest.offer(self.app(scope="other"), self.repo)
        self.assertEqual(len(self.cards), 1)

    def test_something_new_is_offered_after_a_dismissal(self):
        self.settings({"enabledPlugins": {"fmt@tools": True}})
        self.suggest.offer(self.app(), self.repo)
        self.settings({"enabledPlugins": {"fmt@tools": True, "new@t": True}})
        self.suggest.offer(self.app(), self.repo)
        (card,) = self.cards
        labels = [o.label for o in card.options]
        self.assertIn("new@t", labels)
        self.assertNotIn("fmt@tools", labels)

    def test_nothing_in_a_child_a_print_run_or_with_no_screen(self):
        self.settings({"enabledPlugins": {"fmt@tools": True}})
        self.suggest.offer(
            NS(t=None, screen=NS(ask_question=self.fail), _is_child=True),
            self.repo,
        )
        self.suggest.offer(
            NS(
                t=None,
                screen=NS(ask_question=self.fail),
                _is_child=False,
                _print_run=True,
            ),
            self.repo,
        )
        self.suggest.offer(NS(t=None, screen=None), self.repo)


if __name__ == "__main__":
    unittest.main()
