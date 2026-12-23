"""A page can be renamed, and every link to it follows."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths
from yvsai.store.memory_pages import Memory
from yvsai.store.pages import PageStore


class _Mem(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-mren-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.mem = self.open("proj")

    def open(self, scope):
        mem = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir(scope),
            index_path=paths.memory_index_file(scope),
            scope=scope,
        )
        self.addCleanup(mem.close)
        return mem


class Rename(_Mem):
    def test_rename_moves_and_fixes_links(self):
        self.mem.write(
            "project",
            "durable",
            "the build",
            name="old-name",
            description="d",
            sources="you 1/2 2026-01-01 10:00",
        )
        self.mem.write(
            "project", "durable", "see [[old-name]] first", name="other"
        )
        created = self.mem.read("old-name").meta["created"]
        new, fixed = self.mem.rename("old-name", "build-needs-cuda")
        self.assertEqual((new, fixed), ("build-needs-cuda", 1))
        self.assertIsNone(self.mem.project_store.read("old-name"))
        page = self.mem.read("build-needs-cuda")
        self.assertEqual(page.body.strip(), "the build")
        self.assertEqual(page.meta["description"], "d")
        self.assertEqual(page.meta["sources"], "you 1/2 2026-01-01 10:00")
        self.assertEqual(page.meta["created"], created)
        self.assertIn("[[build-needs-cuda]]", self.mem.read("other").body)
        self.assertNotIn("[[old-name]]", self.mem.read("other").body)
        self.assertIsNone(self.mem.index.get("old-name"))
        self.assertIsNotNone(self.mem.index.get("build-needs-cuda"))
        self.assertTrue(self.mem.index.cited(1, 2))

    def test_rename_of_a_cut_slug_to_its_full_name_keeps_the_page(self):
        cut = "typer-single-command-flattening-when-one"
        self.assertEqual(len(cut), 40)
        store = self.mem.project_store
        from yvsai.store.pages import new_page

        store.write(new_page("project", "durable", "the whole page"), name=cut)
        self.mem.reconcile()
        full = cut + "-command-is-registered"
        new, _ = self.mem.rename(cut, full)
        self.assertEqual(new, full)
        self.assertIsNone(store.read(cut))
        self.assertEqual(store.read(full).body.strip(), "the whole page")

    def test_rename_refuses_exists_missing_and_pinned(self):
        self.mem.write("project", "durable", "a", name="a")
        self.mem.write("project", "durable", "b", name="b")
        self.mem.write("project", "durable", "p", name="p", pinned=True)
        for old, new, why in (
            ("a", "b", "exists"),
            ("nope", "c", "missing"),
            ("p", "q", "pinned"),
        ):
            with self.assertRaises(ValueError) as e:
                self.mem.rename(old, new)
            self.assertEqual(str(e.exception), why)
        self.assertIsNotNone(self.mem.read("a"))
        self.assertIsNotNone(self.mem.read("p"))

    def test_a_name_held_by_the_other_store_exists(self):
        self.mem.write("user", "durable", "who", name="who")
        self.mem.write("project", "durable", "x", name="x")
        with self.assertRaises(ValueError):
            self.mem.rename("x", "who")

    def test_a_global_rename_fixes_other_projects_links(self):
        self.mem.write("user", "durable", "sam, in CET", name="who-is-sam")
        other = self.open("other")
        other.write("project", "durable", "ask [[who-is-sam]]", name="ask")
        self.mem.write("project", "durable", "and [[who-is-sam]]", name="mine")
        _, fixed = self.mem.rename("who-is-sam", "sam")
        self.assertEqual(fixed, 2)
        theirs = PageStore(paths.project_memory_dir("other")).read("ask")
        self.assertIn("[[sam]]", theirs.body)
        self.assertIsNotNone(self.mem.global_store.read("sam"))

    def test_a_link_rewrite_is_a_new_version_and_keeps_its_sources(self):
        self.mem.write("project", "durable", "a", name="a")
        self.mem.write(
            "project",
            "durable",
            "[[a]]",
            name="b",
            sources="you 5/6 2026-01-01 10:00",
        )
        before = int(self.mem.read("b").meta["version"])
        self.mem.rename("a", "aa")
        page = self.mem.read("b")
        self.assertEqual(int(page.meta["version"]), before + 1)
        self.assertEqual(page.meta["sources"], "you 5/6 2026-01-01 10:00")


if __name__ == "__main__":
    unittest.main()


class ARenameKeepsTheHistory(_Mem):
    """A rename wrote the page under its new name and then deleted the old one
    with `PageStore.delete`, which takes every `.versions/old.vN.md` with it.
    """

    def _three_versions(self):
        for body in ("first text", "second text", "third text"):
            self.mem.write("project", "durable", body, name="old-name")
        self.assertEqual(self.mem.read("old-name").meta["version"], "3")

    def test_the_versions_move_with_the_page(self):
        self._three_versions()
        self.mem.rename("old-name", "new-name")
        bodies = [
            p.body.strip() for p in self.mem.project_store.versions("new-name")
        ]
        self.assertEqual(bodies, ["second text", "first text"])
        self.assertEqual(self.mem.project_store.versions("old-name"), [])

    def test_the_version_number_is_kept(self):
        self._three_versions()
        self.mem.rename("old-name", "new-name")
        self.assertEqual(self.mem.read("new-name").meta["version"], "3")
        # And the next write archives under the next number, never over
        # one the rename moved.
        self.mem.write("project", "durable", "fourth text", name="new-name")
        vs = self.mem.project_store.versions("new-name")
        self.assertEqual(
            [p.body.strip() for p in vs],
            ["third text", "second text", "first text"],
        )

    def test_a_page_with_no_history_still_renames(self):
        self.mem.write("project", "durable", "only text", name="old-name")
        self.mem.rename("old-name", "new-name")
        self.assertEqual(self.mem.read("new-name").body.strip(), "only text")
        self.assertEqual(self.mem.project_store.versions("new-name"), [])
