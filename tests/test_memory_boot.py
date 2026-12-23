"""Opening the pages memory for the running app."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from yvsai import paths
from yvsai.core.memory_boot import open_memory


class OpenMemory(unittest.TestCase):
    def setUp(self):
        from tests import sandbox_home

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-boot-"))
        sandbox_home(self, self.home)

    def test_uses_scoped_paths_under_home(self):
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        self.assertEqual(mem.scope, "myrepo")
        self.assertEqual(
            mem.global_store.pages_dir(), paths.global_memory_dir() / "pages"
        )
        self.assertEqual(
            mem.project_store.pages_dir(),
            paths.project_memory_dir("myrepo") / "pages",
        )

    def test_write_and_search_round_trips_through_home(self):
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        mem.write("fact", "durable", "the base_url is the root")
        self.assertTrue(mem.search("base_url"))


if __name__ == "__main__":
    unittest.main()


class AuthorYouIsCleared(unittest.TestCase):
    """`author: you` names nobody, and 211 of 214 pages on the machine that
    wrote this carried it."""

    def setUp(self):
        from tests import sandbox_home

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-authors-"))
        sandbox_home(self, self.home)
        from yvsai.store.pages import Page, PageStore

        for root in (
            paths.global_memory_dir(),
            paths.project_memory_dir("myrepo"),
        ):
            PageStore(root).write(
                Page("fact", "durable", "old note", {"author": "you"}),
                name="old",
            )
            PageStore(root).write(
                Page("fact", "durable", "signed", {"author": "alpha-polaris"}),
                name="signed",
            )

    def test_the_word_is_removed_from_both_stores(self):
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        for store in (mem.global_store, mem.project_store):
            self.assertNotIn("author", store.read("old").meta)
            self.assertEqual(store.read("old").meta.get("version"), "1")
            self.assertEqual(
                store.read("signed").meta.get("author"), "alpha-polaris"
            )

    def test_it_reports_the_count_once(self):
        from yvsai.core import memory_boot

        self.assertEqual(
            memory_boot.clear_pronoun_authors(open_memory(scope="myrepo")), 0
        )
        from yvsai.store.pages import Page, PageStore

        PageStore(paths.global_memory_dir()).write(
            Page("fact", "durable", "another", {"author": "you"}), name="more"
        )
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        self.assertNotIn("author", mem.global_store.read("more").meta)


class TheOldGlobalProjectIsFoldedIn(unittest.TestCase):
    """No session has scope `global` since scopes went per-directory so nothing
    could read them again."""

    def setUp(self):
        from tests import sandbox_home

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-fold-"))
        sandbox_home(self, self.home)
        self.old = paths.project_memory_dir("global") / "pages"
        self.old.mkdir(parents=True)

    def page(self, name: str, kind: str, version: int = 1) -> None:
        (self.old / f"{name}.md").write_text(
            f"---\nkind: {kind}\ntier: durable\nscope: global\n"
            f"version: {version}\n---\n{name} body\n"
        )

    def test_a_page_about_the_person_lands_in_the_global_store(self):
        self.page("sam-likes-terse", "who")
        self.page("run-make-check", "rule")
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        self.assertIsNotNone(mem.global_store.read("sam-likes-terse"))
        self.assertIsNotNone(mem.global_store.read("run-make-check"))
        self.assertFalse(self.old.exists())
        self.assertTrue(mem.search("terse"))

    def test_a_project_page_stays_out_of_the_global_store(self):
        self.page("fakebot-is-malware", "fact")
        self.page("some-dashboard", "reference")
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        self.assertIsNone(mem.global_store.read("fakebot-is-malware"))
        self.assertIsNone(mem.global_store.read("some-dashboard"))
        self.assertTrue((self.old / "fakebot-is-malware.md").exists())
        self.assertTrue((self.old / "some-dashboard.md").exists())

    def test_the_pages_left_behind_are_said_once(self):
        from yvsai.core.memory_boot import fold_global_project

        self.page("fakebot-is-malware", "fact")
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        said = []
        fold_global_project(mem, t=object(), say=said.append)
        self.assertEqual(len(said), 1)
        self.assertIn("fakebot-is-malware", said[0])
        self.assertIn(str(self.old), said[0])

    def test_a_name_already_in_the_global_store_is_left_where_it_is(self):
        self.page("sam-likes-terse", "who")
        g = paths.global_memory_dir() / "pages"
        g.mkdir(parents=True)
        (g / "sam-likes-terse.md").write_text(
            "---\nkind: user\ntier: durable\nversion: 3\n---\nthe real one\n"
        )
        mem = open_memory(scope="myrepo")
        self.addCleanup(mem.close)
        self.assertIn(
            "the real one", mem.global_store.read("sam-likes-terse").body
        )
        self.assertTrue((self.old / "sam-likes-terse.md").exists())
