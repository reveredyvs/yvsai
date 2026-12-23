"""The pages store: markdown source of truth for the memory redesign."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.store.pages import (
    Page,
    PageStore,
    emit_page,
    headline,
    parse_page,
    slugify,
)


class FrontmatterParsing(unittest.TestCase):
    def test_reads_kind_tier_and_body(self):
        text = (
            "---\nkind: project\ntier: durable\n---\nThe base_url is the root."
        )
        p = parse_page(text)
        self.assertEqual(p.kind, "project")
        self.assertEqual(p.tier, "durable")
        self.assertEqual(p.body, "The base_url is the root.")


class Coercion(unittest.TestCase):
    """The model sets kind and tier explicitly, so an out-of-set value is
    coerced to a safe default and flagged, never stored as written."""

    def test_unknown_kind_coerces_to_project(self):
        p = parse_page("---\nkind: wombat\ntier: durable\n---\nB")
        self.assertEqual(p.kind, "project")

    def test_unknown_tier_coerces_to_durable(self):
        p = parse_page("---\nkind: project\ntier: forever\n---\nB")
        self.assertEqual(p.tier, "durable")

    def test_there_are_two_tiers(self):
        """Durable and session."""
        from yvsai.store.pages import TIERS

        self.assertEqual(TIERS, ("durable", "session"))
        for old in ("episodic", "procedural"):
            p = parse_page(f"---\nkind: fact\ntier: {old}\n---\nB")
            self.assertEqual(p.tier, "durable")
            self.assertIn("tier", p.coerced)

    def test_coercion_is_flagged_for_announcement(self):
        clean = parse_page("---\nkind: rule\ntier: durable\n---\nB")
        self.assertEqual(clean.coerced, [])
        dirty = parse_page("---\nkind: wombat\ntier: forever\n---\nB")
        self.assertEqual(sorted(dirty.coerced), ["kind", "tier"])


if __name__ == "__main__":
    unittest.main()


class RoundTrip(unittest.TestCase):
    def test_emit_preserves_all_frontmatter(self):
        text = (
            "---\nkind: rule\ntier: durable\npinned: true\n"
            "created: 2026-08-24T10:00:00Z\nversion: 3\n---\n"
            "commit only as exampleorg"
        )
        out = emit_page(parse_page(text))
        p = parse_page(out)
        self.assertEqual(p.kind, "feedback")
        self.assertEqual(p.meta.get("pinned"), "true")
        self.assertEqual(p.meta.get("created"), "2026-08-24T10:00:00Z")
        self.assertEqual(p.meta.get("version"), "3")
        self.assertEqual(p.body, "commit only as exampleorg")

    def test_multiline_body_survives(self):
        text = "---\nkind: howto\ntier: durable\n---\nline one\n\nline three"
        p = parse_page(emit_page(parse_page(text)))
        self.assertEqual(p.body, "line one\n\nline three")


class SlugAndHeadline(unittest.TestCase):
    def test_slug_is_lowercase_hyphenated(self):
        self.assertEqual(slugify("Base URL Root"), "base-url-root")

    def test_slug_capped_at_80_on_a_word_boundary(self):
        """Forty cut a model's own name mid-word and a name a reader cannot
        read is one the model cannot reuse."""
        s = slugify("wordy " * 30)
        self.assertLessEqual(len(s), 80)
        self.assertRegex(s, r"^[a-z0-9][a-z0-9-]{0,79}$")
        self.assertTrue(s.endswith("wordy"), s)

    def test_a_name_over_forty_survives_whole(self):
        name = "typer-single-command-flattening-breaks-the-help-page"
        self.assertEqual(slugify(name), name)

    def test_slug_with_no_word_chars_falls_back(self):
        self.assertEqual(slugify("!!! ??? ..."), "note")

    def test_headline_is_first_nonempty_line(self):
        self.assertEqual(headline("\n\n  hi there \nmore"), "hi there")


class Storing(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-pages-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = PageStore(self.root)

    def test_write_then_read(self):
        slug = self.store.write(
            Page(kind="project", tier="durable", body="base_url is the root")
        )
        p = self.store.read(slug)
        self.assertEqual(p.body, "base_url is the root")
        self.assertEqual(p.kind, "project")

    def test_write_creates_md_under_pages(self):
        slug = self.store.write(Page(body="hello world note"))
        self.assertTrue((self.root / "pages" / f"{slug}.md").exists())

    def test_slug_derived_from_headline(self):
        slug = self.store.write(Page(body="Base URL Root\nmore detail"))
        self.assertEqual(slug, "base-url-root")

    def test_list_returns_current_slugs(self):
        self.store.write(Page(body="one two"))
        self.store.write(Page(body="three four"))
        self.assertEqual(set(self.store.list()), {"one-two", "three-four"})


class Versioning(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-ver-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = PageStore(self.root)

    def test_first_write_is_version_1(self):
        self.store.write(Page(body="only"), name="x")
        self.assertEqual(self.store.read("x").meta["version"], "1")

    def test_supersede_archives_old_and_bumps_version(self):
        self.store.write(Page(body="fact A"), name="thing")
        self.store.write(Page(body="fact B"), name="thing")
        self.assertEqual(self.store.read("thing").body, "fact B")
        self.assertEqual(self.store.read("thing").meta["version"], "2")
        v1 = self.root / "pages" / ".versions" / "thing.v1.md"
        self.assertTrue(v1.exists())
        self.assertIn("fact A", v1.read_text())

    def test_versions_returns_history_newest_first(self):
        for body in ("A", "B", "C"):
            self.store.write(Page(body=body), name="h")
        hist = self.store.versions("h")
        self.assertEqual([p.body for p in hist], ["B", "A"])


class NameIsContainmentSafe(unittest.TestCase):
    """A model-supplied name must not write outside pages/ and must stay
    list()-visible so it survives a rebuild."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="yvsai-safe-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.store = PageStore(self.root)

    def test_traversal_name_stays_under_pages(self):
        slug = self.store.write(Page(body="x"), name="../escaped")
        self.assertFalse((self.root / "escaped.md").exists())
        self.assertTrue((self.root / "pages" / f"{slug}.md").exists())

    def test_absolute_name_does_not_escape(self):
        slug = self.store.write(Page(body="y"), name="/tmp/yvsai-escape-xyz")
        self.assertFalse(Path("/tmp/yvsai-escape-xyz.md").exists())
        self.assertTrue((self.root / "pages" / f"{slug}.md").exists())

    def test_non_slug_name_is_normalised_and_listed(self):
        slug = self.store.write(Page(body="z"), name="My_Note")
        self.assertIn(slug, self.store.list())


class AmendCanRemoveAKey(unittest.TestCase):
    """`amend(slug, author=None)` deletes the key rather than writing the word
    "None" into the frontmatter."""

    def test_none_deletes(self):
        import shutil
        import tempfile
        from pathlib import Path

        d = Path(tempfile.mkdtemp(prefix="yvsai-amend-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        store = PageStore(d)
        store.write(
            Page("fact", "durable", "B", {"author": "you", "pinned": "true"}),
            name="a",
        )
        store.amend("a", author=None)
        self.assertNotIn("author", store.read("a").meta)
        self.assertEqual(store.read("a").meta.get("pinned"), "true")
