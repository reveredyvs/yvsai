"""The Sources block: what an answer cited, grouped by host."""

import re
import unittest

from yvsai.ui import sources
from yvsai.ui.render import visible_len
from yvsai.ui.theme import SKINS

ANSWER = """\
Dedicated AX-series boxes start around EUR 39/mo, and the auction has
the same hardware cheaper if you can wait a week.

**Sources:**
- [Hetzner AX servers](https://www.hetzner.com/dedicated-rootserver/matrix-ax/)
- [Hetzner Server Auction](https://www.hetzner.com/sb/)
- [netcup vServer](https://www.netcup.com/en/server/vps)
"""


class TheParse(unittest.TestCase):
    def test_reads_the_trailing_sources_section(self):
        got = sources.parse(ANSWER)
        self.assertEqual(
            [s.title for s in got],
            [
                "Hetzner AX servers",
                "Hetzner Server Auction",
                "netcup vServer",
            ],
        )
        self.assertEqual(
            got[0].url,
            "https://www.hetzner.com/dedicated-rootserver/matrix-ax/",
        )

    def test_an_answer_about_sources_is_not_one(self):
        """The control."""
        text = (
            "The Sources line at the end of an answer is what lets a "
            "person check a claim. See [the note](https://example.com/x) "
            "for how it is worded.\n\nThat is all."
        )
        self.assertEqual(sources.parse(text), [])

    def test_links_in_the_body_are_not_sources(self):
        text = "Read [the docs](https://example.com/d) before you start."
        self.assertEqual(sources.parse(text), [])


class TheAddress(unittest.TestCase):
    def test_host_drops_the_scheme_and_the_www(self):
        self.assertEqual(
            sources.host("https://www.hetzner.com/sb/"), "hetzner.com"
        )

    def test_path_drops_the_trailing_slash(self):
        self.assertEqual(sources.path("https://www.hetzner.com/sb/"), "/sb")

    def test_a_root_page_keeps_one_slash(self):
        self.assertEqual(sources.path("https://example.com"), "/")


class TheGrouping(unittest.TestCase):
    def test_pages_group_under_their_host_in_the_order_seen(self):
        got = sources.groups(sources.parse(ANSWER))
        self.assertEqual([h for h, _ in got], ["hetzner.com", "netcup.com"])
        self.assertEqual([len(v) for _, v in got], [2, 1])

    def test_the_head_counts_pages_and_sites(self):
        self.assertEqual(
            sources.head(sources.parse(ANSWER)), "3 pages · 2 sites"
        )

    def test_one_page_is_not_pluralised(self):
        one = sources.parse("**Sources:**\n- [A](https://example.com/a)\n")
        self.assertEqual(sources.head(one), "1 page · 1 site")


class TheBody(unittest.TestCase):
    def rows(self, cols: int, text: str = ANSWER) -> list[str]:
        return sources.body(sources.parse(text), SKINS["fool"], cols)

    def plain(self, row: str) -> str:
        """The row as the eye has it."""
        return re.sub(r"\x1b\[[0-9;]*m", "", row)

    def test_a_host_heads_its_pages(self):
        rows = self.rows(110)
        self.assertIn("hetzner.com", rows[0])
        self.assertNotIn("hetzner.com", rows[1])

    def test_the_last_page_of_a_host_closes_the_branch(self):
        rows = self.rows(110)
        self.assertIn("├", rows[1])
        self.assertIn("└", rows[2])

    def test_the_path_column_lines_up(self):
        rows = self.rows(110)
        at = [self.plain(r).index("/") for r in rows[1:3]]
        self.assertEqual(at[0], at[1])

    def test_no_row_is_wider_than_the_terminal(self):
        for cols in (60, 80, 120):
            for row in self.rows(cols):
                self.assertLessEqual(
                    visible_len(row), cols, f"{cols}: {row!r}"
                )

    def test_a_long_path_elides_in_the_middle(self):
        rows = self.rows(60)
        self.assertIn("…", rows[1])
        self.assertTrue(self.plain(rows[1]).rstrip().endswith("matrix-ax"))

    def test_every_page_row_opens_its_own_url(self):
        srcs = sources.parse(ANSWER)
        self.assertEqual(
            sources.targets(srcs),
            {
                1: "https://www.hetzner.com/dedicated-rootserver/matrix-ax/",
                2: "https://www.hetzner.com/sb/",
                4: "https://www.netcup.com/en/server/vps",
            },
        )


if __name__ == "__main__":
    unittest.main()


class TheFold(unittest.TestCase):
    """The printed section becomes the block, in place."""

    def setUp(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        render.set_transcript(self.tr)
        self.addCleanup(render.set_transcript, None)
        self.render = render

    def printed(self, *rows: str) -> None:
        for row in rows:
            self.tr.write(row + "\n")

    def test_the_section_becomes_one_block(self):
        self.printed(
            "Dedicated AX-series boxes start around EUR 39/mo.",
            "",
            "Sources:",
            "Hetzner AX servers https://www.hetzner.com/dedicated-"
            "rootserver/matrix-ax/",
            "Hetzner Server Auction https://www.hetzner.com/sb/",
            "netcup vServer https://www.netcup.com/en/server/vps",
        )
        self.assertTrue(self.render.fold_sources(ANSWER, SKINS["fool"]))
        blocks = list(self.tr.blocks.values())
        self.assertEqual([b.kind for b in blocks], ["sources"])
        self.assertIn("Sources", blocks[0].summary)
        self.assertIn("3 pages · 2 sites", blocks[0].summary)
        self.assertEqual(len(blocks[0].lines), 5)

    def test_the_raw_rows_come_off_the_screen(self):
        self.printed(
            "Dedicated AX-series boxes start around EUR 39/mo.",
            "",
            "Sources:",
            "Hetzner AX servers https://www.hetzner.com/dedicated-"
            "rootserver/matrix-ax/",
        )
        self.render.fold_sources(ANSWER, SKINS["fool"])
        rest = "\n".join(self.tr.lines)
        self.assertNotIn("https://", rest)
        self.assertIn("EUR 39/mo", rest)

    def test_each_page_row_carries_its_url(self):
        self.printed("Sources:", "a https://www.hetzner.com/sb/")
        self.render.fold_sources(ANSWER, SKINS["fool"])
        blk = next(iter(self.tr.blocks.values()))
        self.assertEqual(blk.targets[2], "https://www.hetzner.com/sb/")

    def test_an_answer_with_no_section_folds_nothing(self):
        """The control: a fold that fires on prose eats the answer."""
        self.printed("There are two good sources for this, both cheap.")
        self.assertFalse(
            self.render.fold_sources(
                "There are two good sources for this, both cheap.",
                SKINS["fool"],
            )
        )
        self.assertEqual(self.tr.blocks, {})

    def test_a_resize_redraws_the_body(self):
        """The block's rows are a grid, so they are registered to redraw."""
        self.printed("Sources:", "a https://www.hetzner.com/sb/")
        self.render.fold_sources(ANSWER, SKINS["fool"])
        blk = next(iter(self.tr.blocks.values()))
        wide = list(blk.lines)
        self.tr.rebake(
            60,
            lambda row, w: row,
            lambda src, w, kind: self.render.rebake_body(
                src, SKINS["fool"], w, kind
            ),
        )
        if blk.collapsed:  # a folded body is drawn when it is opened
            self.tr.toggle(blk)
        self.assertNotEqual(blk.lines, wide)
        for row in blk.lines:
            self.assertLessEqual(visible_len(row), 60)


class TheNote(unittest.TestCase):
    """The ask and the reader are one decision."""

    def test_the_notes_own_example_parses(self):
        from yvsai.core import harness

        got = sources.parse(harness.sources_note())
        self.assertTrue(got, "the note carries no example to read")
        self.assertTrue(
            all(s.url.startswith("http") and s.title for s in got), got
        )


BARE = """\
The agent's report was marked partial because no fetched page gave a
clock time for Friday's close. The agent is finished.

Sources:
- https://goldprice.com/gold-price-today/2026-11-27
- https://www.jmbullion.com/charts/gold-price/
"""
GOLD = "https://goldprice.com/gold-price-today/2026-11-27"
JMB = "https://www.jmbullion.com/charts/gold-price/"


class BareAddresses(unittest.TestCase):
    """A list of bare addresses is a section too."""

    def test_every_list_shape_reads(self):
        for item in (
            "- {}",
            "* {}",
            "• {}",
            "1. {}",
            "2) {}",
            "- <{}>",
            "<{}>",
            "{}",
        ):
            with self.subTest(item=item):
                text = "Prices below.\n\nSources:\n" + "\n".join(
                    item.format(u) for u in (GOLD, JMB)
                )
                got = sources.parse(text)
                self.assertEqual([s.url for s in got], [GOLD, JMB], item)
                self.assertEqual([s.title for s in got], ["", ""])

    def test_the_expected_answer(self):
        got = sources.parse(BARE)
        self.assertEqual([s.url for s in got], [GOLD, JMB])
        self.assertEqual(sources.head(got), "2 pages · 2 sites")

    def test_titled_and_bare_in_one_section(self):
        got = sources.parse(
            "Sources:\n- [Hetzner Server Auction](https://www.hetzner.com/sb/)"
            f"\n- {GOLD}\n"
        )
        self.assertEqual(
            [(s.title, s.url) for s in got],
            [
                ("Hetzner Server Auction", "https://www.hetzner.com/sb/"),
                ("", GOLD),
            ],
        )

    def test_a_sentence_with_an_address_ends_the_section(self):
        """The control: an item is the address and nothing else, so a sign-off
        that names a page is prose, and the section ends there (and folds not
        at all: `ProseAfterTheSectionIsKept`)."""
        text = f"Sources:\n- {GOLD}\nSee {JMB} for the chart if you want it.\n"
        self.assertEqual([s.url for s in sources.parse(text)], [GOLD])
        self.assertEqual(sources.parse(text, at_end=True), [])

    def test_an_item_that_says_more_than_the_address_is_not_one(self):
        got = sources.parse(f"Sources:\n- {GOLD} has the close\n")
        self.assertEqual(got, [])

    def test_the_word_in_prose_is_still_not_a_heading(self):
        text = f"There are two sources for this:\n- {GOLD}\n- {JMB}\n"
        self.assertEqual(sources.parse(text), [])

    def test_addresses_with_no_heading_are_not_a_section(self):
        self.assertEqual(sources.parse(f"- {GOLD}\n- {JMB}\n"), [])

    def test_only_http(self):
        self.assertEqual(
            sources.parse("Sources:\n- ftp://example.com/x\n"), []
        )


class BarePageRows(unittest.TestCase):
    """A page with no title is its path under its host: the host is said once
    on its own row, so the page row neither repeats it nor prints the path
    twice in two columns."""

    def plain(self, row: str) -> str:
        return re.sub(r"\x1b\[[0-9;]*m", "", row).rstrip()

    def rows(self, text: str, cols: int = 100) -> list[str]:
        return [
            self.plain(r)
            for r in sources.body(sources.parse(text), SKINS["fool"], cols)
        ]

    def test_host_then_path(self):
        rows = self.rows(BARE)
        self.assertEqual(rows[0].split()[-1], "goldprice.com")
        self.assertTrue(
            rows[1].endswith("└ /gold-price-today/2026-11-27"), rows
        )
        self.assertEqual(rows[2].split()[-1], "jmbullion.com")
        self.assertTrue(rows[3].endswith("└ /charts/gold-price"), rows)
        for row in rows[1::2]:
            self.assertNotIn(".com", row)

    def test_a_root_page(self):
        rows = self.rows("Sources:\n- https://www.kitco.com/\n")
        self.assertEqual(rows[0].split()[-1], "kitco.com")
        self.assertTrue(rows[1].endswith("└ /"), rows)

    def test_no_row_is_wider_than_the_terminal(self):
        long = "Sources:\n- https://example.com/" + "a/" * 80 + "end\n"
        for cols in (40, 60, 80):
            for row in sources.body(sources.parse(long), SKINS["fool"], cols):
                self.assertLessEqual(visible_len(row), cols)

    def test_each_page_row_opens_its_address(self):
        self.assertEqual(
            sources.targets(sources.parse(BARE)), {1: GOLD, 3: JMB}
        )


class BareAddressesFold(unittest.TestCase):
    def setUp(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        render.set_transcript(self.tr)
        self.addCleanup(render.set_transcript, None)
        self.render = render

    def test_the_section_becomes_one_block(self):
        for row in (
            "  clock time for Friday's close. The agent is finished.",
            "",
            "  Sources:",
            f"  • {GOLD}",
            f"  • {JMB}",
        ):
            self.tr.write(row + "\n")
        self.assertTrue(self.render.fold_sources(BARE, SKINS["fool"]))
        blk = next(iter(self.tr.blocks.values()))
        self.assertEqual(blk.kind, "sources")
        self.assertIn("2 pages · 2 sites", blk.summary)
        rest = "\n".join(self.tr.lines)
        self.assertNotIn("https://", rest)
        self.assertIn("The agent is finished.", rest)


class ProseAfterTheSectionIsKept(unittest.TestCase):
    """The fold takes everything from the heading to the end of the transcript,
    so a section with a sign-off under it folded the sign-off away."""

    def setUp(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        render.set_transcript(self.tr)
        self.addCleanup(render.set_transcript, None)
        self.render = render

    def test_titled_or_bare_the_sign_off_stays(self):
        for item in (f"[The chart]({JMB})", JMB):
            with self.subTest(item=item):
                self.tr.clear()
                text = (
                    f"Answer.\n\nSources:\n- {item}\n\n"
                    "Let me know if you need the weekly close too."
                )
                for row in (
                    "Answer.",
                    "",
                    "  Sources:",
                    f"  • {item}",
                    "",
                    "  Let me know if you need the weekly close too.",
                ):
                    self.tr.write(row + "\n")
                self.assertEqual(sources.parse(text, at_end=True), [])
                self.assertFalse(self.render.fold_sources(text, SKINS["fool"]))
                self.assertIn("weekly close", "\n".join(self.tr.lines))

    def test_blank_lines_after_the_section_are_still_its_end(self):
        got = sources.parse(f"Sources:\n- {GOLD}\n- {JMB}\n\n\n", at_end=True)
        self.assertEqual([s.url for s in got], [GOLD, JMB])


class ALinkInASentenceIsNotAnItem(unittest.TestCase):
    """An item opens like one: a list marker, or the link."""

    def test_a_linked_sentence_after_the_list_keeps_it_unfolded(self):
        text = (
            f"Sources:\n- {GOLD}\n\n"
            f"See [the chart]({JMB}) for the weekly close."
        )
        self.assertEqual(sources.parse(text, at_end=True), [])
        self.assertEqual([s.url for s in sources.parse(text)], [GOLD])

    def test_items_still_read(self):
        for line in (
            f"- Hetzner: [AX servers]({JMB})",
            f"[The chart]({JMB}) · [Today]({GOLD})",
            f"**[The chart]({JMB})**",
            f"1. [The chart]({JMB}) — the weekly close",
        ):
            with self.subTest(line=line):
                got = sources.parse(f"Sources:\n{line}\n", at_end=True)
                self.assertTrue(got, line)
