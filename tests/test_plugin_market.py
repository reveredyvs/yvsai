"""A marketplace: a file in a repository listing plugins and where each one
lives.
"""

from __future__ import annotations

import json
import unittest

from tests.test_plugin_fetch import (
    SHA_FORK,
    SHA_HEAD,
    SHA_OLD,
    SHA_V1,
    _Stubbed,
)
from yvsai.store.plugins import fetch as pf
from yvsai.store.plugins import market as pm

SHA_X = "1" * 40
SHA_Y = "2" * 40
H256 = "f" * 64

CLAUDE = {
    "$schema": "https://anthropic.com/claude-code/marketplace.schema.json",
    "name": "acme",
    "owner": {"name": "Acme"},
    "plugins": [
        {
            "name": "rel",
            "description": "A plugin beside the file.",
            "version": "1.2.0",
            "source": "./plugins/rel",
        },
        {
            "name": "gh",
            "description": "On GitHub.",
            "source": {"source": "github", "repo": "o/gh", "ref": "v1"},
        },
        {
            "name": "url-gh",
            "description": "A github.com git URL with a sha.",
            "source": {
                "source": "url",
                "url": "https://github.com/o/urlgh.git",
                "sha": SHA_X,
            },
        },
        {
            "name": "url-gh-path",
            "description": "A url source that carries a path.",
            "source": {
                "source": "url",
                "url": "https://github.com/o/mono.git",
                "path": "claude-plugin/x",
                "sha": SHA_Y,
            },
        },
        {
            "name": "url-other",
            "description": "Somebody's own git host.",
            "source": {
                "source": "url",
                "url": "https://git.example.org/o/p.git",
                "sha": SHA_X,
            },
        },
        {
            "name": "subdir",
            "description": "A folder of a monorepo.",
            "source": {
                "source": "git-subdir",
                "url": "https://github.com/o/mono.git",
                "path": "plugins/sub",
                "ref": "main",
                "sha": SHA_Y,
            },
        },
        {
            "name": "from-npm",
            "description": "A package.",
            "source": {"source": "npm", "package": "@acme/plugin"},
        },
        {
            "name": "npm-elsewhere",
            "description": "A package on another registry.",
            "source": {
                "source": "npm",
                "package": "@acme/plugin",
                "registry": "https://npm.example.com",
            },
        },
        {
            "name": "packed",
            "description": "An archive with its hash.",
            "source": {
                "source": "archive",
                "url": "https://example.org/p.tar.gz",
                "sha256": H256,
            },
        },
        {
            "name": "packed-loose",
            "description": "An archive with no hash.",
            "source": {
                "source": "archive",
                "url": "https://example.org/q.zip",
            },
        },
        {
            "name": "xcode-like",
            "description": "Found by running a program.",
            "source": {
                "source": "command",
                "command": "xcrun agent plugin path --plugin-format claude",
                "mode": "link",
            },
        },
        {
            "name": "climbs",
            "description": "Points outside the marketplace.",
            "source": "../elsewhere",
        },
        {
            "name": "plain-http",
            "description": "Not https.",
            "source": {"source": "url", "url": "http://example.org/p.git"},
        },
    ],
}

CODEX = {
    "name": "openai-curated",
    "interface": {"displayName": "Codex official"},
    "plugins": [
        {
            "name": "linear",
            "source": {"source": "local", "path": "./plugins/linear"},
            "policy": {
                "installation": "AVAILABLE",
                "authentication": "ON_INSTALL",
            },
            "category": "Productivity",
        },
        {
            "name": "codex-only",
            "source": {"source": "local", "path": "./plugins/codex-only"},
            "policy": {
                "installation": "AVAILABLE",
                "authentication": "ON_USE",
                "products": ["CODEX"],
            },
        },
        {
            "name": "chat-only",
            "source": {"source": "local", "path": "./plugins/chat-only"},
            "policy": {"installation": "AVAILABLE", "products": ["CHATGPT"]},
        },
        {
            "name": "withdrawn",
            "source": {"source": "local", "path": "./plugins/withdrawn"},
            "policy": {"installation": "NOT_AVAILABLE"},
        },
        {
            "name": "connector",
            "source": {"source": "local", "path": "./plugins/connector"},
            "apps": [{"id": "x"}],
        },
        {
            "name": "qodo",
            "source": {
                "source": "git-subdir",
                "url": "https://github.com/qodo-ai/qodo-skills.git",
                "path": "codex-packages/qodo",
            },
            "policy": {
                "installation": "AVAILABLE",
                "authentication": "ON_INSTALL",
            },
        },
    ],
}


def _market_pin(**kw) -> pf.Pinned:
    base = dict(kind="github", url="acme/market", ref="", sha=SHA_HEAD)
    base.update(kw)
    return pf.Pinned(**base)


class _Tree(_Stubbed):
    """A marketplace folder, with the GitHub stub standing behind every entry
    that is settled: no test here reaches the network."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "market"
        self.root.mkdir()
        self.gh.refs[("o/urlgh", "HEAD")] = SHA_X
        self.gh.refs[("o/mono", "HEAD")] = SHA_Y
        self.gh.heads[("o/mono", "main")] = SHA_Y

    def write(self, rel: str, data) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data if isinstance(data, str) else json.dumps(data))


class TheKnownMarketplaces(unittest.TestCase):
    def test_both_are_known_by_the_names_their_files_give(self):
        """Pinned off the live read in this module's docstring: each name is
        the `name` its own file carries."""
        self.assertEqual(
            pm.KNOWN,
            {
                "claude-plugins-official": "anthropics/claude-plugins-official",
                "openai-curated": "openai/plugins",
            },
        )


class AClaudeShapedMarketplace(_Tree):
    def setUp(self):
        super().setUp()
        self.write(".claude-plugin/marketplace.json", CLAUDE)
        self.m = pm.read_market(self.root, "acme", _market_pin())

    def test_every_entry_is_read_by_its_name(self):
        self.assertEqual(self.m.name, "acme")
        self.assertEqual(
            sorted(self.m.entries),
            sorted(p["name"] for p in CLAUDE["plugins"]),
        )
        e = self.m.entries["rel"]
        self.assertEqual(
            (e.description, e.version), ("A plugin beside the file.", "1.2.0")
        )

    def test_what_can_run_here_and_what_cannot(self):
        runnable = {n for n, e in self.m.entries.items() if e.runnable}
        self.assertEqual(
            runnable,
            {
                "rel",
                "gh",
                "url-gh",
                "url-gh-path",
                "url-other",
                "subdir",
                "from-npm",
                "packed",
            },
        )

    def test_each_refusal_says_why(self):
        why = {n: e.why for n, e in self.m.entries.items() if not e.runnable}
        self.assertIn("npm.example.com", why["npm-elsewhere"])
        self.assertIn("public npm registry", why["npm-elsewhere"])
        self.assertEqual(
            self.m.entries["npm-elsewhere"].why_kind, "npm-registry"
        )
        self.assertEqual(
            why["xcode-like"], "runs a command to find its folder"
        )
        self.assertIn("sha256", why["packed-loose"])
        self.assertIn("marketplace", why["climbs"])
        self.assertIn("https", why["plain-http"])
        for name, e in self.m.entries.items():
            self.assertEqual(bool(e.why), not e.runnable, name)

    def test_a_bare_string_source_is_kept_as_a_local_one(self):
        self.assertEqual(
            self.m.entries["rel"].source,
            {"source": "local", "path": "./plugins/rel"},
        )
        self.assertEqual(
            self.m.entries["gh"].source,
            {"source": "github", "repo": "o/gh", "ref": "v1"},
        )


class TheSharedShape(_Tree):
    def setUp(self):
        super().setUp()
        self.write(".agents/plugins/marketplace.json", CODEX)
        self.m = pm.read_market(self.root, "openai-curated", _market_pin())

    def test_authentication_alone_is_not_a_hosted_app(self):
        """Every entry of the live openai-curated file carries one, superpowers
        among them (see the module docstring)."""
        self.assertTrue(self.m.entries["linear"].runnable)
        self.assertTrue(self.m.entries["codex-only"].runnable)

    def test_an_entry_for_a_hosted_app_is_not_runnable(self):
        for name in ("chat-only", "connector"):
            e = self.m.entries[name]
            self.assertFalse(e.runnable, name)
            self.assertEqual(e.why, "needs a hosted app")

    def test_an_entry_its_marketplace_withdrew_is_not_runnable(self):
        e = self.m.entries["withdrawn"]
        self.assertFalse(e.runnable)
        self.assertIn("not available", e.why)

    def test_the_shared_file_is_read_ahead_of_claudes(self):
        self.write(".claude-plugin/marketplace.json", CLAUDE)
        m = pm.read_market(self.root, "x", _market_pin())
        self.assertIn("linear", m.entries)
        self.assertNotIn("rel", m.entries)


class WhatIsNotAMarketplace(_Tree):
    def test_no_file_names_both_places(self):
        with self.assertRaises(ValueError) as e:
            pm.read_market(self.root, "x", _market_pin())
        self.assertIn(".claude-plugin/marketplace.json", str(e.exception))
        self.assertIn(".agents/plugins/marketplace.json", str(e.exception))

    def test_a_file_that_is_not_a_listing_is_refused(self):
        for bad in ("{not json", "[]", '{"name": "x", "plugins": {}}'):
            with self.subTest(bad):
                self.write(".claude-plugin/marketplace.json", bad)
                with self.assertRaises(ValueError):
                    pm.read_market(self.root, "x", _market_pin())

    def test_a_name_that_is_not_a_plugin_name_is_listed_and_refused(self):
        """Named, never dropped, and never a path component."""
        self.write(
            ".claude-plugin/marketplace.json",
            {
                "name": "x",
                "plugins": [
                    {"name": "Bad Name", "source": "./a"},
                    {"name": "a:b", "source": "./b"},
                    {"name": "evil\nline", "source": "./c"},
                    {"name": "../up", "source": "./d"},
                ],
            },
        )
        m = pm.read_market(self.root, "x", _market_pin())
        self.assertEqual(len(m.entries), 4)
        for key, e in m.entries.items():
            self.assertFalse(e.runnable, key)
            self.assertIn("name", e.why)
            self.assertNotIn("\n", key)
            with self.assertRaises(ValueError):
                pm.entry_pinned(m, e)

    def test_an_entry_naming_a_full_ref_is_listed_and_refused(self):
        """Seen when the marketplace is read, before anything is asked."""
        self.write(
            ".claude-plugin/marketplace.json",
            {
                "name": "x",
                "plugins": [
                    {
                        "name": "pr",
                        "source": {
                            "source": "github",
                            "repo": "o/r",
                            "ref": "refs/pull/1/head",
                        },
                    }
                ],
            },
        )
        e = pm.read_market(self.root, "x", _market_pin()).entries["pr"]
        self.assertFalse(e.runnable)
        self.assertIn("by its own name", e.why)
        self.assertEqual(self.gh.seen, [])


class TheEntryPin(_Tree):
    def setUp(self):
        super().setUp()
        self.write(".claude-plugin/marketplace.json", CLAUDE)
        self.m = pm.read_market(self.root, "acme", _market_pin())

    def pinned(self, name: str) -> pf.Pinned:
        return pm.entry_pinned(self.m, self.m.entries[name])

    def test_a_relative_source_rides_the_marketplaces_pin(self):
        p = self.pinned("rel")
        self.assertEqual(self.gh.seen, [])
        self.assertEqual(
            (p.kind, p.url, p.sha, p.subdir),
            ("github", "acme/market", SHA_HEAD, "plugins/rel"),
        )
        self.assertFalse(p.explicit)
        self.assertTrue(p.label)

    def test_a_relative_source_inside_a_marketplace_subdir(self):
        m = pm.read_market(self.root, "acme", _market_pin(subdir="mk"))
        p = pm.entry_pinned(m, m.entries["rel"])
        self.assertEqual(p.subdir, "mk/plugins/rel")

    def test_a_relative_source_that_climbs_out_is_refused(self):
        for src in ("../elsewhere", "./a/../../b", "/etc"):
            with self.subTest(src):
                e = pm.Entry(
                    "x", "", "", {"source": "local", "path": src}, True
                )
                with self.assertRaises(ValueError) as err:
                    pm.entry_pinned(self.m, e)
                self.assertIn("marketplace", str(err.exception))

    def test_a_github_url_with_a_sha_is_a_github_pin(self):
        p = self.pinned("url-gh")
        self.assertEqual(
            (p.kind, p.url, p.sha, p.subdir), ("github", "o/urlgh", SHA_X, "")
        )
        # A sha the marketplace supplies moves when the marketplace
        # does; only a sha the user typed is explicit.
        self.assertFalse(p.explicit)

    def test_a_url_with_a_path_is_that_folder(self):
        p = self.pinned("url-gh-path")
        self.assertEqual(
            (p.kind, p.url, p.subdir), ("github", "o/mono", "claude-plugin/x")
        )

    def test_a_git_subdir_on_github(self):
        p = self.pinned("subdir")
        self.assertEqual(
            (p.kind, p.url, p.ref, p.sha, p.subdir),
            ("github", "o/mono", "main", SHA_Y, "plugins/sub"),
        )

    def test_another_git_host_is_a_git_pin(self):
        p = self.pinned("url-other")
        self.assertEqual(
            (p.kind, p.url, p.sha),
            ("git", "https://git.example.org/o/p.git", SHA_X),
        )

    def test_an_archive_carries_its_sha256(self):
        p = self.pinned("packed")
        self.assertEqual(
            (p.kind, p.url, p.sha),
            ("archive", "https://example.org/p.tar.gz", H256),
        )

    def test_an_entry_that_cannot_run_is_refused_in_its_words(self):
        for name in ("npm-elsewhere", "xcode-like", "packed-loose"):
            with self.subTest(name):
                with self.assertRaises(ValueError) as e:
                    self.pinned(name)
                self.assertEqual(str(e.exception), self.m.entries[name].why)

    def test_a_folder_marketplace_pins_the_entrys_own_folder(self):
        """A folder market's sha is over the whole folder; the entry's is over
        the plugin's files, which is what the fetch hashes."""
        self.write("plugins/rel/plugin.json", {"name": "rel"})
        market = pf.resolve(str(self.root))
        m = pm.read_market(self.root, "local", market)
        p = pm.entry_pinned(m, m.entries["rel"])
        self.assertEqual(
            (p.kind, p.url, p.subdir), ("folder", market.url, "plugins/rel")
        )
        self.assertNotEqual(p.sha, market.sha)
        self.assertEqual(p.sha, pf.head_sha(p))

    def test_plugin_root_is_put_in_front_of_a_relative_source(self):
        self.write(
            ".claude-plugin/marketplace.json",
            {
                "name": "x",
                "metadata": {"pluginRoot": "./plugins"},
                "plugins": [{"name": "fmt", "source": "formatter"}],
            },
        )
        m = pm.read_market(self.root, "x", _market_pin())
        self.assertEqual(
            pm.entry_pinned(m, m.entries["fmt"]).subdir, "plugins/formatter"
        )


class AForksCommitInAnEntry(_Stubbed):
    """An entry is a stranger's file: `repo` and `sha` together could name a
    fork's commit under the parent's name."""

    def entry(self, source: dict) -> pf.Pinned:
        m = pm.Market("acme", _market_pin(), {})
        return pm.entry_pinned(m, pm.Entry("x", "", "", source, True))

    def test_a_sha_behind_its_ref_is_taken(self):
        p = self.entry(
            {"source": "github", "repo": "o/r", "ref": "v1", "sha": SHA_OLD}
        )
        self.assertEqual(p.sha, SHA_OLD)

    def test_a_forks_sha_under_the_parents_name_is_refused(self):
        for source in (
            {"source": "github", "repo": "o/r", "ref": "v1", "sha": SHA_FORK},
            {"source": "github", "repo": "o/r", "sha": SHA_FORK},
            {
                "source": "url",
                "url": "https://github.com/o/r.git",
                "sha": SHA_FORK,
            },
            {
                "source": "git-subdir",
                "url": "https://github.com/o/r.git",
                "path": "p",
                "ref": "main",
                "sha": SHA_FORK,
            },
            # The fork's sha by its own start: a ref that is no
            # branch or tag of o/r anchors nothing.
            {
                "source": "github",
                "repo": "o/r",
                "ref": SHA_FORK[:7],
                "sha": SHA_FORK,
            },
        ):
            with self.subTest(source):
                with self.assertRaises(ValueError) as e:
                    self.entry(source)
                self.assertIn("not on o/r's own history", str(e.exception))

    def test_a_pull_requests_ref_is_refused(self):
        self.gh.refs[("o/r", "pull/1/head")] = SHA_FORK
        self.gh.refs[("o/r", "refs/pull/1/head")] = SHA_FORK
        for ref, said in (
            ("refs/pull/1/head", "by its own name"),
            ("pull/1/head", "no branch or tag"),
        ):
            with self.subTest(ref):
                with self.assertRaises(ValueError) as e:
                    self.entry({"source": "github", "repo": "o/r", "ref": ref})
                self.assertIn(said, str(e.exception))


class AnEntryWithNoSha(_Stubbed):
    """A GitHub entry naming a ref and no sha is settled the way a typed source
    is, through the repository's own branches and tags, so what is fetched is
    still a pin."""

    def test_its_ref_is_resolved(self):
        m = pm.Market("acme", _market_pin(), {})
        e = pm.Entry(
            "gh",
            "",
            "",
            {"source": "github", "repo": "o/r", "ref": "v1"},
            True,
        )
        p = pm.entry_pinned(m, e)
        self.assertEqual(
            (p.kind, p.url, p.ref, p.sha), ("github", "o/r", "v1", SHA_V1)
        )
        self.assertEqual(
            self.gh.paths(),
            ["/repos/o/r/git/ref/heads/v1", "/repos/o/r/git/ref/tags/v1"],
        )

    def test_head_is_its_default_branch(self):
        m = pm.Market("acme", _market_pin(), {})
        source = {"source": "github", "repo": "o/r", "ref": "HEAD"}
        p = pm.entry_pinned(m, pm.Entry("gh", "", "", source, True))
        self.assertEqual(p.sha, SHA_HEAD)


if __name__ == "__main__":
    unittest.main()
