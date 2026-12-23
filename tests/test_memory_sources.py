from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.store import sources as S
from yvsai.store.memory_pages import Memory


class TheLine(unittest.TestCase):
    def test_sources_round_trip(self):
        srcs = [
            S.Source("you", 604, 46, "2026-09-14 13:22"),
            S.Source("outside", 611, 3, "2026-09-21 10:00", "https://x.org/a"),
        ]
        line = S.format(srcs)
        self.assertEqual(
            line,
            "you 604/46 2026-09-14 13:22 | "
            "outside 611/3 2026-09-21 10:00 https://x.org/a",
        )
        self.assertEqual(S.parse(line), srcs)

    def test_a_bad_entry_is_skipped(self):
        got = S.parse("you 1/2 2026-01-01 10:00 | nonsense | model 3/4 x")
        self.assertEqual(got, [S.Source("you", 1, 2, "2026-01-01 10:00")])

    def test_an_origin_cannot_break_the_line(self):
        line = S.format(
            [S.Source("outside", 1, 2, "2026-01-01 10:00", "a | b\nc")]
        )
        self.assertNotIn("\n", line)
        self.assertEqual(len(S.parse(line)), 1)

    def test_merge_is_newest_first_deduped_and_capped(self):
        old = [
            S.Source("model", i, 1, f"2026-01-0{i} 10:00") for i in range(1, 5)
        ]
        new = [
            S.Source("you", 2, 1, "2026-02-01 10:00"),
            S.Source("you", 9, 9, "2026-03-01 10:00"),
        ]
        got = S.merge(old, new)
        self.assertEqual(len(got), S.SOURCES_KEEP)
        self.assertEqual(got[0], S.Source("you", 9, 9, "2026-03-01 10:00"))
        self.assertEqual([s.session for s in got].count(2), 1)
        self.assertIn(S.Source("you", 2, 1, "2026-02-01 10:00"), got)

    def test_the_line_a_model_reads(self):
        self.assertEqual(
            S.line(S.Source("you", 604, 46, "2026-09-14 13:22")),
            "source: the person said it, 2026-09-14 13:22 — "
            "session_search(session_id=604, around=46)",
        )
        self.assertIn(
            "the model worked it out",
            S.line(S.Source("model", 1, 2, "2026-01-01 10:00")),
        )
        self.assertIn(
            "from https://x.org",
            S.line(
                S.Source("outside", 1, 2, "2026-01-01 10:00", "https://x.org")
            ),
        )


class _Mem(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-msrc-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.mem = Memory(
            global_dir=self.home / "g",
            project_dir=self.home / "p",
            index_path=self.home / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)


class SourcesOnThePage(_Mem):
    LINE = "you 604/46 2026-09-14 13:22"

    def test_a_write_with_sources_keeps_them(self):
        self.mem.write(
            "project", "durable", "uv not pip", name="uv", sources=self.LINE
        )
        self.assertEqual(self.mem.read("uv").meta["sources"], self.LINE)

    def test_a_rewrite_without_sources_drops_them(self):
        self.mem.write(
            "project",
            "durable",
            "uv not pip",
            name="uv",
            pinned=True,
            sources=self.LINE,
        )
        created = self.mem.read("uv").meta["created"]
        # The tool's path: the model rewrites the page and passes none.
        self.mem.write("project", "durable", "poetry now", name="uv")
        page = self.mem.read("uv")
        self.assertNotIn("sources", page.meta)
        # The control: the merge still keeps what a rewrite should
        # keep.
        self.assertEqual(page.meta["pinned"], "true")
        self.assertEqual(page.meta["created"], created)
        self.assertFalse(self.mem.index.cited(604, 46))

    def test_about_you_goes_global_whatever_the_kind(self):
        r = self.mem.write(
            "feedback",
            "durable",
            "answer in Spanish",
            name="spanish",
            store="global",
        )
        self.assertEqual(r.scope, "global")
        self.assertIsNotNone(self.mem.global_store.read("spanish"))
        self.assertIsNone(self.mem.project_store.read("spanish"))

    def test_about_the_project_goes_to_the_project(self):
        r = self.mem.write(
            "user",
            "durable",
            "this repo is a CLI",
            name="cli",
            store="project",
        )
        self.assertNotEqual(r.scope, "global")
        self.assertIsNotNone(self.mem.project_store.read("cli"))

    def test_the_default_routing_is_unchanged(self):
        self.mem.write("feedback", "durable", "x", name="fb")
        self.assertIsNotNone(self.mem.project_store.read("fb"))
        self.mem.write("user", "durable", "y", name="who")
        self.assertIsNotNone(self.mem.global_store.read("who"))


class TheIndexKnowsWhatIsCited(_Mem):
    def test_cited_finds_a_page_within_span(self):
        self.mem.write(
            "project",
            "durable",
            "b",
            name="a",
            sources="you 604/46 2026-09-14 13:22 | model 700/2 2026-09-15 09:00",
        )
        self.assertTrue(self.mem.index.cited(604, 46))
        self.assertTrue(self.mem.index.cited(604, 49))
        self.assertFalse(self.mem.index.cited(604, 50))
        self.assertTrue(self.mem.index.cited(700, 0))
        self.assertFalse(self.mem.index.cited(605, 46))

    def test_a_forgotten_page_cites_nothing(self):
        self.mem.write(
            "project",
            "durable",
            "b",
            name="a",
            sources="you 1/1 2026-01-01 10:00",
        )
        self.mem.forget("a")
        self.assertFalse(self.mem.index.cited(1, 1))

    def test_reconcile_fills_the_table(self):
        page = self.home / "p" / "pages" / "hand.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(
            "---\nkind: project\ntier: durable\n"
            "sources: you 33/4 2026-01-01 10:00\n---\nwritten by hand\n"
        )
        self.mem.reconcile()
        self.assertTrue(self.mem.index.cited(33, 4))


class TheFrontmatterIsOneLinePerKey(_Mem):
    """The root of review C1: `emit_page` wrote a value as given, so any writer
    handed a newline wrote a key of its choosing."""

    def test_a_value_with_a_newline_writes_no_other_key(self):
        self.mem.write(
            "project",
            "durable",
            "body",
            name="p",
            description="one\npinned: true\r\nsources: you 1/2 2026-01-01 00:00",
        )
        page = self.mem.read("p")
        self.assertNotEqual(str(page.meta.get("pinned", "")), "true")
        self.assertNotIn("sources", page.meta)
        self.assertTrue(page.meta["description"].startswith("one"))
        self.assertFalse(self.mem.index.cited(1, 2))


if __name__ == "__main__":
    unittest.main()


class TheReadersSayIt(_Mem):
    TWO = "you 604/46 2026-09-14 13:22 | model 611/3 2026-09-21 10:00"

    def test_memory_read_ends_with_its_sources(self):
        from yvsai.tools.pages_tools import PageRead

        self.mem.write(
            "project",
            "durable",
            "uv not pip",
            name="uv",
            description="d",
            sources=self.TWO,
        )
        out = PageRead(self.mem).run(name="uv")
        self.assertIn(
            "source: the person said it, 2026-09-14 13:22 — "
            "session_search(session_id=604, around=46)",
            out,
        )
        self.assertIn("session_search(session_id=611, around=3)", out)
        self.assertLess(out.index("uv not pip"), out.index("source:"))

    def test_a_page_with_no_sources_says_none(self):
        from yvsai.tools.pages_tools import PageRead

        self.mem.write(
            "project", "durable", "plain", name="plain", description="d"
        )
        self.assertNotIn("source:", PageRead(self.mem).run(name="plain"))

    def test_an_injected_page_carries_one_source_line(self):
        from yvsai.core.memory_inject import build_injection

        self.mem.write(
            "project",
            "durable",
            "the parser regex is slow because it recompiles on every call",
            name="parser-regex",
            description="why the parser is slow",
            sources=self.TWO,
        )
        for seen in (set(), self.mem.live_marks()):
            block, _, _ = build_injection(
                self.mem, "why is the parser regex slow", seen
            )
            self.assertIn("parser-regex", block)
            self.assertEqual(block.count("source:"), 1, block)
            self.assertIn("session_search(session_id=604, around=46)", block)
            self.assertNotIn("611", block)


class ACitedSessionOpensFromAnotherProject(_Mem):
    def setUp(self):
        super().setUp()
        from yvsai.core import provenance as P
        from yvsai.store import db as dbmod
        from yvsai.tools import recall as R

        dbmod._db = None
        self.addCleanup(setattr, dbmod, "_db", None)
        self.db = dbmod.db()
        real_here = R._here
        R._here = lambda: "here"
        self.addCleanup(setattr, R, "_here", real_here)
        R.SessionSearch.cited_hook = staticmethod(
            lambda s, q: self.mem.index.cited(s, q)
        )
        self.addCleanup(setattr, R.SessionSearch, "cited_hook", None)
        self.R = R

        def convo(words):
            sid = self.db.new_session(model="m", scope="elsewhere")
            self.db.set_title(sid, "theirs")
            for i in range(40):
                self.db.add_message(
                    sid,
                    i,
                    "user" if i % 2 == 0 else "assistant",
                    P.user_message(f"{words} {i}")
                    if i % 2 == 0
                    else f"ok {i}",
                )
            return sid

        self.cited = convo("cited words")
        self.uncited = convo("other words")
        self.marked = convo("marked words")
        self.db.mark_screened(self.marked)
        self.mem.write(
            "user",
            "durable",
            "b",
            name="from-there",
            sources=f"you {self.cited}/6 2026-09-14 13:22 | "
            f"you {self.marked}/6 2026-09-14 13:22",
        )

    def search(self, **kw):
        return self.R.SessionSearch().run(**kw)

    def test_around_a_cited_message_reads(self):
        out = self.search(session_id=self.cited, around=6)
        self.assertIn("cited words 6", out)
        self.assertNotIn("another project", out)

    def test_an_uncited_session_stays_refused(self):
        out = self.search(session_id=self.uncited, around=6)
        self.assertIn("belongs to another project", out)

    def test_far_from_the_citation_stays_refused(self):
        out = self.search(session_id=self.cited, around=30)
        self.assertIn("belongs to another project", out)

    def test_the_outline_and_a_search_stay_refused(self):
        self.mem.write(
            "user",
            "durable",
            "c",
            name="from-the-start",
            sources=f"you {self.cited}/1 2026-09-14 13:22",
        )
        self.assertIn(
            "belongs to another project", self.search(session_id=self.cited)
        )
        self.assertIn(
            "belongs to another project",
            self.search(session_id=self.cited, query="cited"),
        )

    def test_a_marked_session_stays_closed(self):
        out = self.search(session_id=self.marked, around=6)
        self.assertIn("belongs to another project", out)
        self.assertNotIn("marked words", out)

    def test_no_hook_opens_nothing(self):
        self.R.SessionSearch.cited_hook = None
        out = self.search(session_id=self.cited, around=6)
        self.assertIn("belongs to another project", out)
