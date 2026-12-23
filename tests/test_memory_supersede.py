"""A new note that says something about a page already here."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.memory_pages import Memory


class _Store(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-sup-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)


class ItFindsTheOneItWouldReplace(_Store):
    def test_the_same_fact_with_a_different_value(self):
        self.mem.write("fact", "durable", "the build needs CUDA 12.1")
        hit = self.mem.supersedes("the build needs CUDA 12.4")
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "the-build-needs-cuda-12-1")

    def test_an_unrelated_note_finds_nothing(self):
        self.mem.write("fact", "durable", "the build needs CUDA 12.1")
        self.assertIsNone(self.mem.supersedes("sam prefers terse commits"))

    def test_a_note_about_a_neighbouring_subject_finds_nothing(self):
        """The near miss that decides the threshold."""
        self.mem.write("fact", "durable", "the build needs CUDA 12.1")
        self.assertIsNone(self.mem.supersedes("the build runs on one core"))

    def test_it_compares_the_headline_not_the_whole_body(self):
        """Two long notes on different subjects share body words."""
        common = "\n\nThe build is run by make and the venv lives in .venv."
        self.mem.write("fact", "durable", "the build needs CUDA 12.1" + common)
        self.assertIsNone(
            self.mem.supersedes("sam prefers terse commits" + common)
        )

    def test_a_tombstoned_page_is_not_offered(self):
        self.mem.write("fact", "durable", "the build needs CUDA 12.1")
        self.mem.forget("the-build-needs-cuda-12-1")
        self.assertIsNone(self.mem.supersedes("the build needs CUDA 12.4"))

    def test_writing_under_the_same_name_is_not_a_finding(self):
        """Reusing a slug IS the supersede."""
        self.mem.write(
            "fact", "durable", "the build needs CUDA 12.1", name="c"
        )
        self.assertIsNone(
            self.mem.supersedes("the build needs CUDA 12.4", "c")
        )

    def test_an_empty_body_asks_nothing(self):
        self.assertIsNone(self.mem.supersedes(""))


class TheToolStillDecidesNothing(_Store):
    """What survived the move, and what did not."""

    def _write(self, body, **kw):
        from yvsai.tools.pages_tools import PageWrite

        kw.setdefault("name", "")
        return PageWrite(self.mem).run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body=body,
            **kw,
        )

    def test_an_ordinary_write_says_nothing_extra(self):
        """A guard that fires on every write is one the model answers with
        distinct=true every time, and then it is not a guard."""
        out = self._write("sam prefers terse commits", name="commit-style")
        self.assertNotIn("error", out)
        self.assertIn("saved as", out)

    def test_nothing_is_merged_or_deleted_without_being_asked(self):
        """Refusing is not deciding."""
        self._write("the build needs CUDA 12.1", name="cuda-version")
        self._write("the build needs CUDA 12.4", name="cuda-12-4")
        self.assertIn("12.1", self.mem.read("cuda-version").body)


class TheDuplicateNeverGetsWritten(_Store):
    def _w(self, body, **kw):
        from yvsai.tools.pages_tools import PageWrite

        return PageWrite(self.mem).run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body=body,
            **kw,
        )

    def test_a_near_duplicate_is_refused(self):
        self._w("the build needs CUDA 12.1", name="cuda-version")
        out = self._w("the build needs CUDA 12.4", name="cuda-12-4")
        self.assertTrue(out.startswith("error"))
        self.assertIn("cuda-version", out)

    def test_and_it_is_not_on_disk(self):
        self._w("the build needs CUDA 12.1", name="cuda-version")
        self._w("the build needs CUDA 12.4", name="cuda-12-4")
        self.assertEqual(sorted(self.mem.live_slugs()), ["cuda-version"])

    def test_the_refusal_gives_the_exact_remedy(self):
        self._w("the build needs CUDA 12.1", name="cuda-version")
        out = self._w("the build needs CUDA 12.4", name="cuda-12-4")
        self.assertIn('name="cuda-version"', out)
        self.assertIn("distinct=true", out)

    def test_writing_under_the_candidates_name_supersedes(self):
        self._w("the build needs CUDA 12.1", name="cuda-version")
        out = self._w("the build needs CUDA 12.4", name="cuda-version")
        self.assertNotIn("error", out)
        self.assertIn("12.4", self.mem.read("cuda-version").body)
        self.assertEqual(sorted(self.mem.live_slugs()), ["cuda-version"])

    def test_insisting_is_allowed(self):
        """Two notes really can be close and both true."""
        self._w("the build needs CUDA 12.1", name="cuda-version")
        out = self._w(
            "the build needs CUDA 12.4", name="cuda-12-4", distinct=True
        )
        self.assertNotIn("error", out)
        self.assertEqual(len(self.mem.live_slugs()), 2)

    def test_an_unrelated_note_is_never_in_the_way(self):
        """The control."""
        self._w("the build needs CUDA 12.1", name="cuda-version")
        out = self._w("sam prefers terse commits", name="commit-style")
        self.assertNotIn("error", out)


class ThePageBeingWrittenHasToBeNamed(_Store):
    """`name` was optional, and that is what made adding the default."""

    def test_the_schema_requires_it(self):
        from yvsai.tools.pages_tools import PageWrite

        self.assertIn("name", PageWrite.parameters["required"])

    def test_omitting_it_asks_for_it(self):
        from yvsai.tools.pages_tools import PageWrite

        out = PageWrite(self.mem).run(
            description="what this page is about",
            kind="fact",
            tier="durable",
            body="something",
        )
        self.assertTrue(out.startswith("error"))
        self.assertEqual(self.mem.live_slugs(), set())

    def test_the_description_leads_with_updating(self):
        """A model reads the first sentence of a parameter and skims the rest."""
        from yvsai.tools.pages_tools import PageWrite

        said = PageWrite.parameters["properties"]["name"]["description"]
        self.assertNotIn("optional", said.lower())
        self.assertLess(said.lower().index("update"), 40)


class AnUpdateKeepsWhatItDidNotResend(_Store):
    """A save over an existing slug rebuilt the frontmatter from the new page
    alone, so an update lost the pin, the author and the creation date."""

    def test_the_pin_survives_a_rewrite_by_name(self):
        self.mem.write(
            "fact", "durable", "cuda 12.1", name="cuda", pinned=True
        )
        self.mem.write("fact", "durable", "cuda 12.4", name="cuda")
        page = self.mem.read("cuda")
        self.assertEqual(page.meta.get("pinned"), "true")
        row = next(r for r in self.mem.index.all() if r.slug == "cuda")
        self.assertTrue(row.pinned)

    def test_the_author_and_creation_date_survive_too(self):
        self.mem.write(
            "fact", "durable", "cuda 12.1", name="cuda", author="alpha-polaris"
        )
        before = self.mem.read("cuda").meta
        self.mem.write("fact", "durable", "cuda 12.4", name="cuda")
        after = self.mem.read("cuda").meta
        self.assertEqual(after.get("author"), "alpha-polaris")
        self.assertEqual(after.get("created"), before.get("created"))
        self.assertEqual(after.get("version"), "2")

    def test_an_explicit_unpin_still_works(self):
        self.mem.write("fact", "durable", "keep", name="k", pinned=True)
        self.mem.pin("k", on=False)
        self.assertEqual(self.mem.read("k").meta.get("pinned"), "false")
