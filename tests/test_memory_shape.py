"""A page is several paragraphs, not a line, and it says what it is."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store.pages import (  # noqa: E402
    KINDS,
    LEGACY_KINDS,
    coerce_kind_tier,
    parse_page,
)


class TheFourKinds(unittest.TestCase):
    def test_the_set(self):
        self.assertEqual(KINDS, ("user", "feedback", "project", "reference"))

    def test_the_old_kinds_map_without_being_flagged(self):
        for old, new in (
            ("who", "user"),
            ("rule", "feedback"),
            ("fact", "project"),
            ("snag", "project"),
            ("howto", "project"),
        ):
            with self.subTest(old=old):
                self.assertEqual(LEGACY_KINDS[old], new)
                kind, _t, coerced = coerce_kind_tier(old, "durable")
                self.assertEqual(kind, new)
                self.assertNotIn("kind", coerced)

    def test_an_unknown_kind_is_project_and_is_flagged(self):
        kind, _t, coerced = coerce_kind_tier("wombat", "durable")
        self.assertEqual(kind, "project")
        self.assertIn("kind", coerced)

    def test_a_page_on_disk_with_an_old_kind_reads_as_the_new_one(self):
        p = parse_page("---\nkind: who\ntier: durable\n---\nprefers terse")
        self.assertEqual(p.kind, "user")
        self.assertEqual(p.coerced, [])


class TheStoreRoutesUserGlobally(unittest.TestCase):
    def setUp(self):
        from yvsai.store.memory_pages import Memory

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = str(d)
        self.addCleanup(self._restore)
        self.mem = Memory(d / "global", d / "project", scope="proj")

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def test_user_goes_to_the_global_store(self):
        r = self.mem.write("user", "durable", "prefers terse imperatives")
        self.assertEqual(r.scope, "global")

    def test_the_description_lands_in_the_frontmatter(self):
        r = self.mem.write(
            "project",
            "durable",
            "The proxy serves fable through a UA bump.",
            name="proxy-gate",
            description="how the proxy serves version-gated models",
        )
        page = self.mem.open(r.slug)
        self.assertEqual(
            page.meta.get("description"),
            "how the proxy serves version-gated models",
        )


class TheToolAsksForSubstance(unittest.TestCase):
    def tool(self):
        from yvsai.tools.pages_tools import PageWrite

        return PageWrite

    def test_description_is_a_required_parameter(self):
        params = self.tool().parameters
        self.assertIn("description", params["properties"])
        self.assertIn("description", params["required"])

    def test_the_kinds_are_the_four(self):
        self.assertEqual(
            self.tool().parameters["properties"]["kind"]["enum"],
            list(KINDS),
        )

    def test_the_description_asks_for_why_and_how_to_apply(self):
        low = self.tool().description.lower()
        for want in ("why", "how to apply", "several paragraphs"):
            with self.subTest(want=want):
                self.assertIn(want, low)
        self.assertNotIn("the pattern, not the transcript", low)
        self.assertNotIn("skip: trivia", low)

    def test_a_write_without_a_description_is_refused(self):
        class _Mem:
            def supersedes(self, *a, **k):
                return None

            def write(self, *a, **k):
                raise AssertionError("must not write")

        t = self.tool()(_Mem())
        out = t.run(kind="project", tier="durable", body="x\n\ny", name="n")
        self.assertTrue(out.startswith("error"))
        self.assertIn("description", out)


class TheHarnessSaysSo(unittest.TestCase):
    def test_harness_asks_for_a_page_not_a_line(self):
        from yvsai.core.params import HARNESS

        low = HARNESS.lower()
        self.assertNotIn("the pattern, not the transcript", low)
        self.assertIn("how to apply", low)
        self.assertIn("why", low)


class TheDreamerBriefAgrees(unittest.TestCase):
    def test_the_brief_names_the_four_kinds_and_asks_for_substance(self):
        from yvsai.core.dream import consolidate, read

        low = (
            read.reader_system() + consolidate.consolidator_system()
        ).lower()
        for k in KINDS:
            self.assertIn(k, low)
        self.assertNotIn("howto", low)
        self.assertIn("why", low)


if __name__ == "__main__":
    unittest.main()
