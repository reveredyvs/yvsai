"""Stage 2 writes pages in sections, and edits one section at a time."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import shape
from yvsai.store.memory_pages import Memory

TODAY = "2026-11-27"


def cand(i, **kw):
    c = {
        "id": f"c{i}",
        "session": 600 + i,
        "seq": 10 + i,
        "at": f"2026-11-{10 + i:02d} 09:00",
        "about": "project",
        "kind": "project",
        "type": "lesson",
        "name": f"cand-{i}",
        "description": "d",
        "body": f"body {i}",
        "source": "model",
        "said": "",
        "from": "",
        "status": "assumed",
        "confidence": 0.6,
    }
    c.update(kw)
    return c


LESSON = {
    "What happened": "A cache keyed only on the system restored stale "
    "packages after an upgrade.",
    "Cause": "The key left the lockfile out, so it never changed.",
    "Cost": "Two days of red builds.",
    "Next time": "Key the cache on the lockfile's hash.",
}


class _Mem(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-dsec-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        self.mem = Memory(
            global_dir=self.home / "g",
            project_dir=self.home / "p",
            index_path=self.home / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def apply(self, decisions, cands, shown=None, partial=None):
        if shown is None:
            shown = {r.slug for r in self.mem.index.all()}
        return C.apply(
            self.mem,
            decisions,
            cands,
            shown=shown,
            partial=partial or {},
            today=TODAY,
        )

    def decide(self, text):
        decisions, ok = C.parse_decisions(text)
        self.assertTrue(ok, text)
        return decisions

    def lesson_page(self, name="ci-cache", history=("2026-11-01 first seen",)):
        body = shape.render("lesson", LESSON, list(history), lead="CI caches")
        self.mem.write("project", "durable", body, name=name, shape="lesson")
        return name


class AWriteIsSectioned(_Mem):
    def test_the_sections_come_out_in_the_types_order(self):
        out = self.apply(
            [
                {
                    "op": "write",
                    "name": "ci-cache",
                    "type": "lesson",
                    "useful_when": "setting up a CI cache",
                    "sections": {
                        "Next time": LESSON["Next time"],
                        "Cause": LESSON["Cause"],
                    },
                    "history": ["2026-11-20 found in session 604"],
                    "status": "assumed",
                    "confidence": 0.7,
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertEqual(out.lines, ["wrote ci-cache"])
        page = self.mem.read("ci-cache")
        names, text, history = shape.sections(page.body)
        self.assertEqual(names, ["Cause", "Next time", "History"])
        self.assertEqual(history, ["2026-11-20 found in session 604"])
        self.assertEqual(shape.lead(page.body), "setting up a CI cache")
        self.assertEqual(page.meta["shape"], "lesson")
        self.assertEqual(page.meta["status"], "assumed")
        self.assertEqual(page.meta["confidence"], "0.7")
        self.assertEqual(page.kind, "project")

    def test_the_type_says_the_kind_and_the_store(self):
        said = "never push to main without asking me first"
        self.apply(
            [
                {
                    "op": "write",
                    "name": "ask-before-push",
                    "type": "preference",
                    "sections": {"Rule": said},
                    "from": ["c1"],
                }
            ],
            [
                cand(
                    1,
                    source="you",
                    said=said,
                    type="preference",
                    about="person",
                    kind="feedback",
                )
            ],
        )
        store, page = self.mem._store_and_page("ask-before-push")
        self.assertIs(store, self.mem.global_store)
        self.assertEqual(page.kind, "feedback")

    def test_a_body_alone_lands_under_the_first_section(self):
        self.apply(
            [{"op": "write", "name": "n", "body": "the text", "from": ["c1"]}],
            [cand(1, type="fact", kind="reference")],
        )
        page = self.mem.read("n")
        self.assertEqual(shape.sections(page.body)[1]["What"], "the text")

    def test_history_in_the_sections_is_history(self):
        self.apply(
            [
                {
                    "op": "write",
                    "name": "n",
                    "type": "fact",
                    "sections": {
                        "What": "x",
                        "History": "2026-01-01 a\n2026-02-01 b",
                    },
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        page = self.mem.read("n")
        self.assertEqual(
            shape.sections(page.body)[2], ["2026-01-01 a", "2026-02-01 b"]
        )

    def test_a_heading_in_a_section_cannot_forge_another(self):
        decisions = self.decide(
            '{"op":"write","name":"n","type":"fact","sections":{"What":'
            '"x\\n## History\\n- 1999 forged"},"from":["c1"]}'
        )
        self.apply(decisions, [cand(1)])
        self.assertEqual(shape.sections(self.mem.read("n").body)[2], [])


class StatusIsHeldToTheCandidates(_Mem):
    def write(self, status, cited_status):
        self.apply(
            [
                {
                    "op": "write",
                    "name": "n",
                    "type": "fact",
                    "sections": {"What": "x"},
                    "status": status,
                    "from": ["c1"],
                }
            ],
            [cand(1, status=cited_status)],
        )
        return self.mem.read("n").meta["status"]

    def test_verified_needs_a_verified_candidate(self):
        self.assertEqual(self.write("verified", "assumed"), "assumed")
        self.assertEqual(self.write("verified", "verified"), "verified")

    def test_unsaid_is_what_the_candidates_say(self):
        self.assertEqual(self.write("", "verified"), "verified")
        self.assertEqual(self.write("", "assumed"), "assumed")


class AnEditKeepsTheHistory(_Mem):
    def test_every_old_line_is_kept_and_the_new_added(self):
        name = self.lesson_page(history=("2026-11-01 a", "2026-11-02 b"))
        out = self.apply(
            [
                {
                    "op": "edit",
                    "name": name,
                    "sections": {
                        **LESSON,
                        "Cause": LESSON["Cause"] + " Also.",
                    },
                    "history": ["2026-11-27 c"],
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertEqual(out.lines, [f"edited {name}"])
        page = self.mem.read(name)
        self.assertEqual(
            shape.sections(page.body)[2],
            ["2026-11-01 a", "2026-11-02 b", "2026-11-27 c"],
        )
        self.assertEqual(shape.lead(page.body), "CI caches")

    def test_a_legacy_page_shown_whole_is_rewritten_into_sections(self):
        self.mem.write(
            "project", "durable", "one old paragraph " * 4, name="old"
        )
        self.apply(
            [
                {
                    "op": "edit",
                    "name": "old",
                    "sections": {"What": "one old paragraph " * 4},
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertFalse(shape.legacy(self.mem.read("old").body))

    def test_an_edit_needs_the_page_shown_whole(self):
        name = self.lesson_page()
        out = self.apply(
            [{"op": "edit", "name": name, "sections": LESSON, "from": ["c1"]}],
            [cand(1)],
            shown=set(),
            partial={name: {"Cause"}},
        )
        self.assertEqual(out.lines, [])
        self.assertIn("not shown in full", out.refused[0])


class ASection(_Mem):
    def section(self, name, heading, text, cited=None, **kw):
        return self.apply(
            [
                {
                    "op": "section",
                    "name": name,
                    "section": heading,
                    "text": text,
                    "from": ["c1"],
                }
            ],
            cited or [cand(1)],
            **kw,
        )

    def test_one_section_is_replaced_and_the_rest_kept(self):
        name = self.lesson_page()
        new = LESSON["Cause"] + " The restore step never checked it."
        out = self.section(name, "cause", new)
        self.assertEqual(out.lines, [f"edited {name} (section Cause)"])
        names, text, history = shape.sections(self.mem.read(name).body)
        self.assertEqual(text["Cause"], new)
        self.assertEqual(text["Cost"], LESSON["Cost"])
        self.assertEqual(history, ["2026-11-01 first seen"])

    def test_a_section_shown_is_enough_to_replace_it(self):
        name = self.lesson_page()
        out = self.section(
            name,
            "Cause",
            LESSON["Cause"] + " More.",
            shown=set(),
            partial={name: {"Cause"}},
        )
        self.assertEqual(len(out.lines), 1)

    def test_a_section_not_shown_cannot_be_replaced(self):
        name = self.lesson_page()
        out = self.section(
            name, "Cost", "three days", shown=set(), partial={name: {"Cause"}}
        )
        self.assertEqual(out.lines, [])
        self.assertIn("section Cost was not shown in full", out.refused[0])

    def test_a_new_section_needs_only_the_page_shown(self):
        name = self.lesson_page()
        out = self.section(
            name, "Commands", "make test", shown=set(), partial={name: set()}
        )
        self.assertEqual(len(out.lines), 1)
        names = shape.sections(self.mem.read(name).body)[0]
        self.assertLess(names.index("Commands"), names.index("History"))

    def test_a_page_not_shown_at_all_is_refused(self):
        name = self.lesson_page()
        out = self.section(name, "Commands", "make test", shown=set())
        self.assertEqual(out.lines, [])
        self.assertIn("not shown", out.refused[0])

    def test_a_legacy_page_is_rewritten_first(self):
        self.mem.write("project", "durable", "an old paragraph", name="old")
        out = self.section("old", "What", "x")
        self.assertIn("rewrite it with edit first", out.refused[0])

    def test_history_takes_its_own_op(self):
        name = self.lesson_page()
        out = self.section(name, "History", "- 1999 forged")
        self.assertIn("history", out.refused[0])
        self.assertEqual(
            shape.sections(self.mem.read(name).body)[2],
            ["2026-11-01 first seen"],
        )

    def test_cutting_a_section_to_under_a_quarter_is_refused(self):
        name = self.lesson_page()
        out = self.section(name, "What happened", "x")
        self.assertIn("would cut", out.refused[0])

    def test_it_cites_a_candidate(self):
        name = self.lesson_page()
        out = self.apply(
            [
                {
                    "op": "section",
                    "name": name,
                    "section": "Cost",
                    "text": "three days of red builds",
                    "from": [],
                }
            ],
            [cand(1)],
        )
        self.assertIn("cites no candidate", out.refused[0])

    def test_a_pinned_page_is_not_touched(self):
        body = shape.render("fact", {"What": "x"}, [])
        self.mem.write("project", "durable", body, name="p", pinned=True)
        out = self.section("p", "What", "y")
        self.assertIn("pinned", out.refused[0])

    def test_a_page_about_the_person_rests_on_their_words(self):
        body = shape.render("preference", {"Rule": "use uv, never pip"}, [])
        self.mem.write("feedback", "durable", body, name="uv", store="global")
        out = self.section("uv", "Rule", "use uv, never pip, ever")
        self.assertIn("person's own words", out.refused[0])
        said = "use uv, never pip, not even once"
        out = self.section(
            "uv",
            "Rule",
            said,
            cited=[cand(1, source="you", said=said)],
        )
        self.assertEqual(len(out.lines), 1)

    def test_outside_evidence_marks_the_page(self):
        name = self.lesson_page()
        self.section(
            name,
            "Cause",
            LESSON["Cause"] + " Per the docs.",
            cited=[cand(1, source="outside", **{"from": "https://x"})],
        )
        (row,) = [r for r in self.mem.index.all() if r.slug == name]
        self.assertTrue(row.tainted)


class AHistoryLine(_Mem):
    def history(self, name, line, **kw):
        return self.apply(
            [{"op": "history", "name": name, "line": line, "from": ["c1"]}],
            [cand(1)],
            **kw,
        )

    def test_a_line_is_appended(self):
        name = self.lesson_page()
        out = self.history(name, "2026-11-20 seen again")
        self.assertEqual(out.lines, [f"edited {name} (history)"])
        self.assertEqual(
            shape.sections(self.mem.read(name).body)[2],
            ["2026-11-01 first seen", "2026-11-20 seen again"],
        )

    def test_a_line_with_no_date_gets_today(self):
        name = self.lesson_page()
        self.history(name, "seen again")
        self.assertEqual(
            shape.sections(self.mem.read(name).body)[2][-1],
            f"{TODAY} seen again",
        )

    def test_the_page_shown_by_sections_is_enough(self):
        name = self.lesson_page()
        out = self.history(name, "x", shown=set(), partial={name: set()})
        self.assertEqual(len(out.lines), 1)

    def test_a_legacy_page_is_refused(self):
        self.mem.write("project", "durable", "old paragraph", name="old")
        out = self.history("old", "x")
        self.assertIn("rewrite it with edit first", out.refused[0])


class ThePageCeiling(_Mem):
    """Recall injects a page's headline only, so a long page costs nothing
    until it is read; past the ceiling it is two pages that link to each other.
    """

    def test_a_write_past_it_is_refused(self):
        out = self.apply(
            [
                {
                    "op": "write",
                    "name": "n",
                    "type": "fact",
                    "sections": {"What": "word " * 40_000},
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertEqual(out.lines, [])
        self.assertIn("split it", out.refused[0])

    def test_a_section_that_takes_it_past_is_refused(self):
        name = self.lesson_page()
        out = self.apply(
            [
                {
                    "op": "section",
                    "name": name,
                    "section": "Commands",
                    "text": "word " * 40_000,
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertIn("split it", out.refused[0])


class TheReplyIsRead(unittest.TestCase):
    def test_section_and_history_decisions_parse(self):
        decisions, ok = C.parse_decisions(
            '{"op":"section","name":"N","section":"Cause","text":"t",'
            '"from":["c1"]}\n'
            '{"op":"history","name":"n","line":"2026-11-27 x","from":[2]}\n'
            '{"op":"section","name":"n","section":"","text":"t","from":["c1"]}'
        )
        self.assertTrue(ok)
        self.assertEqual(
            [(d["op"], d["name"]) for d in decisions],
            [("section", "n"), ("history", "n")],
        )
        self.assertEqual(decisions[1]["from"], ["c2"])

    def test_a_write_with_sections_and_no_body_parses(self):
        (d,), ok = C.parse_decisions(
            '{"op":"write","name":"n","type":"lesson","sections":'
            '{"Cause":"c","Cost":7},"history":"2026-01-01 a","status":'
            '"verified","confidence":"0.75","from":["c1"]}'
        )
        self.assertEqual(d["sections"], {"Cause": "c"})
        self.assertEqual(d["history"], ["2026-01-01 a"])
        self.assertEqual((d["status"], d["confidence"]), ("verified", 0.8))

    def test_a_write_with_neither_is_dropped(self):
        self.assertEqual(
            C.parse_decisions('{"op":"write","name":"n","from":["c1"]}'),
            ([], False),
        )


class ALongPageIsShownBySection(_Mem):
    def test_what_fits_is_shown_and_the_headings_always(self):
        body = shape.render(
            "lesson",
            {
                "What happened": "a " * 3000,
                "Cause": "the short cause",
                "Cost": "c " * 3000,
            },
            ["2026-11-01 x"],
        )
        self.mem.write("project", "durable", body, name="big", shape="lesson")
        page = self.mem.read("big")
        pages, _ = C.fit([cand(1)], [("big", page)], [], 5_000)
        ((slug, _page, part),) = pages
        self.assertEqual(slug, "big")
        self.assertIn("Cause", part)
        self.assertNotIn("What happened", part)
        text = C.consolidator_user([cand(1)], pages, [], TODAY)
        self.assertIn("What happened, Cause, Cost, History", text)
        self.assertIn("the short cause", text)
        self.assertNotIn("a a a a a", text)

    def test_a_page_that_fits_is_shown_whole(self):
        name = self.lesson_page()
        pages, _ = C.fit([cand(1)], [(name, self.mem.read(name))], [], 50_000)
        self.assertIsNone(pages[0][2])

    def test_a_long_page_with_no_sections_is_not_offered(self):
        self.mem.write("project", "durable", "a " * 5000, name="old")
        pages, _ = C.fit([cand(1)], [("old", self.mem.read("old"))], [], 5_000)
        self.assertEqual(pages, [])


class TheSortersBrief(unittest.TestCase):
    def test_it_names_the_ops_and_every_types_sections(self):
        s = C.consolidator_system()
        for op in ('"section"', '"history"', '"edit"', '"write"'):
            self.assertIn(op, s)
        for t, heads in shape.SECTIONS.items():
            self.assertIn(f'"{t}"', s)
            for h in heads:
                self.assertIn(h, s, (t, h))
        self.assertIn("10,000 tokens", s)
        self.assertNotIn("small", s.lower())

    def test_its_example_lines_parse(self):
        lines = [
            ln
            for ln in C.consolidator_system().splitlines()
            if ln.startswith('{"op"')
        ]
        decisions, ok = C.parse_decisions("\n".join(lines))
        self.assertTrue(ok)
        self.assertEqual(
            {d["op"] for d in decisions},
            {
                "write",
                "edit",
                "section",
                "history",
                "rename",
                "forget",
                "none",
            },
        )


if __name__ == "__main__":
    unittest.main()


class TheModelIsToldTheShape(_Mem):
    """What the main model is told rides with the tools: `memory_read` says
    what the pass judged of a page, and `memory_write` asks for the same
    sections the pass writes (asked, never enforced)."""

    def test_memory_read_says_the_status_and_confidence(self):
        from yvsai.tools.pages_tools import PageRead

        self.mem.write(
            "project",
            "durable",
            shape.render("fact", {"What": "x"}, []),
            name="n",
            description="d",
            status="verified",
            confidence="0.9",
        )
        out = PageRead(self.mem).run(name="n")
        self.assertIn("verified, confidence 0.9", out)
        self.assertLess(out.index("## What"), out.index("confidence 0.9"))

    def test_a_page_with_neither_says_nothing_of_them(self):
        from yvsai.tools.pages_tools import PageRead

        self.mem.write(
            "project", "durable", "plain", name="p", description="d"
        )
        out = PageRead(self.mem).run(name="p")
        self.assertNotIn("confidence", out)
        self.assertNotIn("assumed", out)

    def test_memory_write_names_the_sections(self):
        from yvsai.tools.pages_tools import PageWrite

        d = PageWrite.description
        for heading in (
            "What happened",
            "Next time",
            "Decision",
            "Rule",
            "Why we know",
            "## History",
        ):
            self.assertIn(heading, d)


class APassWrittenPageHasAHeadline(_Mem):
    """The first line is what recall, `memory_search` and `supersedes()` say a
    page is about (`pages.headline`)."""

    def write(self, **kw):
        d = {
            "op": "write",
            "name": "ci-cache-key",
            "type": "lesson",
            "sections": LESSON,
            "from": ["c1"],
        }
        d.update(kw)
        self.apply([d], [cand(1, description="")])
        return self.mem.read("ci-cache-key")

    def test_it_is_the_description_with_or_without_a_lead(self):
        from yvsai.store.pages import headline

        for lead in ("", "setting up a CI cache"):
            page = self.write(
                description="Key a CI cache on the lockfile", useful_when=lead
            )
            self.assertEqual(
                headline(page.body), "Key a CI cache on the lockfile"
            )

    def test_with_no_description_it_is_the_name_in_words(self):
        from yvsai.store.pages import headline

        page = self.write()
        self.assertEqual(headline(page.body), "ci cache key")

    def test_a_section_op_keeps_a_hand_written_headline(self):
        from yvsai.store.pages import headline

        self.mem.write(
            "project",
            "durable",
            "Headline.\n\n## Why\nbecause it was measured",
            name="hand",
        )
        out = self.apply(
            [
                {
                    "op": "history",
                    "name": "hand",
                    "line": "2026-11-27 seen again",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
        )
        self.assertEqual(len(out.lines), 1)
        self.assertEqual(headline(self.mem.read("hand").body), "Headline.")


class CodeSurvivesThePass(_Mem):
    BLOCK = "Run:\n```bash\n# build first\nmake\n```"

    def test_a_fenced_comment_through_a_write_and_a_history_line(self):
        self.apply(
            [
                {
                    "op": "write",
                    "name": "build",
                    "type": "fact",
                    "sections": {"What": self.BLOCK},
                    "from": ["c1"],
                },
                {
                    "op": "history",
                    "name": "build",
                    "line": "2026-11-27 checked",
                    "from": ["c1"],
                },
            ],
            [cand(1)],
            shown={"build"},
        )
        self.assertIn("# build first\nmake", self.mem.read("build").body)


class TheEpisodesAreCountedInTheCall(_Mem):
    """`run.py` sends each file's episode beside its candidates, so `fit` has
    to count them (review I1's shape again: the pages were sized against a call
    that then grew)."""

    def test_the_call_with_its_episodes_is_held_to_its_budget(self):
        for i in range(6):
            self.mem.write(
                "project", "durable", f"page {i} " * 400, name=f"p{i}"
            )
        related = [(f"p{i}", self.mem.read(f"p{i}")) for i in range(6)]
        episodes = ["an episode " * 600]
        budget = 20_000
        kept, idx = C.fit([cand(1)], related, [], budget, episodes)
        text = C.consolidator_user([cand(1)], kept, idx, TODAY, episodes)
        self.assertLessEqual(len(text), budget)
        self.assertLess(
            len(kept), len(C.fit([cand(1)], related, [], budget)[0])
        )
