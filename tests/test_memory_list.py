"""`memory_list` shows every saved page, read now."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path


class _Store(unittest.TestCase):
    def setUp(self):
        from yvsai.store.memory_pages import Memory

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-mlist-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def tool(self, name="memory_list"):
        from yvsai.tools.pages_tools import read_tools

        return next(t for t in read_tools(self.mem) if t.name == name)

    def save(self, kind, name, description, body="the body", **kw):
        self.mem.write(
            kind, "durable", body, name=name, description=description, **kw
        )


class ItListsEveryPage(_Store):
    def test_an_empty_memory_says_so_outright(self):
        out = self.tool().run()
        self.assertIn("no pages", out)
        self.assertNotIn("error", out)

    def test_both_stores_each_row_saying_what_it_is_about(self):
        self.save("user", "prefers-terse", "sam wants answers short")
        self.save("project", "build-needs-cuda", "the build needs CUDA 12.4")
        out = self.tool().run()
        self.assertIn("2 pages", out)
        self.assertRegex(out, r"about you[^\n]*\n- prefers-terse")
        self.assertRegex(out, r"this project[^\n]*\n- build-needs-cuda")
        self.assertIn("sam wants answers short", out)
        self.assertIn("the build needs CUDA 12.4", out)
        self.assertIn("[project]", out)

    def test_it_is_read_now_not_from_the_frozen_list(self):
        self.save("project", "first", "one")
        self.mem.snapshot()
        self.save("project", "saved-after-the-snapshot", "two")
        self.assertNotIn("saved-after-the-snapshot", self.mem.snapshot())
        self.assertIn("saved-after-the-snapshot", self.tool().run())

    def test_a_pin_is_marked(self):
        self.save(
            "feedback", "never-force-push", "no force pushes", pinned=True
        )
        self.assertRegex(self.tool().run(), r"never-force-push[^\n]*pinned")

    def test_a_page_without_a_description_shows_its_first_line(self):
        self.mem.write(
            "project",
            "durable",
            "deploy goes through the proxy\n\nmore",
            name="old-page",
        )
        self.assertIn("deploy goes through the proxy", self.tool().run())

    def test_kind_narrows_it(self):
        self.save("user", "a-user-page", "x")
        self.save("project", "a-project-page", "y")
        out = self.tool().run(kind="project")
        self.assertIn("a-project-page", out)
        self.assertNotIn("a-user-page", out)

    def test_a_large_store_is_cut_and_says_by_how_much(self):
        from yvsai.tools.pages_tools import PageList

        for i in range(PageList.MAX_ROWS + 7):
            self.save("project", f"page-{i:03d}", f"page number {i}")
        out = self.tool().run()
        self.assertIn(f"{PageList.MAX_ROWS + 7} pages", out)
        self.assertIn("7 more", out)
        self.assertIn("kind=", out)


class SearchPointsAtTheList(_Store):
    def test_a_query_of_only_common_words_says_so(self):
        self.save("project", "a", "deploy")
        out = self.tool("memory_search").run(query="the")
        self.assertNotIn("no matches", out)
        self.assertIn("too common", out)
        self.assertIn("memory_list", out)

    def test_no_matches_names_the_list(self):
        self.save("project", "a", "deploy")
        out = self.tool("memory_search").run(query="kubernetes")
        self.assertIn("no matches", out)
        self.assertIn("memory_list", out)


class ItIsAlwaysLoaded(unittest.TestCase):
    def test_it_is_in_the_core_kit(self):
        from yvsai.tools.registry import KIT_CORE, KIT_DEFER_COUNT

        self.assertIn("memory_list", KIT_CORE)
        self.assertLessEqual(len(KIT_CORE), KIT_DEFER_COUNT)

    def test_its_parameter_is_described(self):
        from yvsai.tools.pages_tools import PageList

        props = PageList.parameters["properties"]
        self.assertTrue(all(p.get("description") for p in props.values()))
        self.assertEqual(PageList.parameters.get("required", []), [])


if __name__ == "__main__":
    unittest.main()


class TheManualSaysSo(unittest.TestCase):
    def test_memory_list_is_named_beside_the_frozen_list(self):
        from yvsai.core.params import HARNESS

        i = HARNESS.index("## Memory")
        # Hand-wrapped prose: a phrase may cross a line.
        section = " ".join(HARNESS[i : HARNESS.index("\n## ", i + 1)].split())
        self.assertIn("memory_list", section)
        self.assertIn("as of this session's start", section)

    def test_session_search_says_how_it_reads(self):
        from yvsai.core.params import HARNESS

        line = next(
            ln for ln in HARNESS.split("\n- ") if "session_search" in ln
        )
        self.assertIn("session_id", line)
        self.assertIn("around", line)
        self.assertIn("not proof", line)
