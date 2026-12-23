from __future__ import annotations

import unittest

from yvsai.ui import dialog as D
from yvsai.ui import dialog_look as L

from tests.dialog_rig import Rig, press


def text(frags) -> str:
    return "".join(t for _s, t in frags)


def detail(page: D.Page, inner: int = 60) -> list[str]:
    return [text(f) for f in L.detail_lines(page, inner)]


def row_line(row: D.Row, inner: int = 70) -> str:
    out = L.row_lines(
        [row], 0, 0, 5, inner, receipts={}, errors={}, label_cells=12
    )
    return text(out[0])


class CodeKeepsItsIndent(unittest.TestCase):
    def test_leading_spaces_stay(self):
        page = D.Page(D.DETAIL, "x", code=["[Service]", "    ExecStart=yv"])
        self.assertIn("    ExecStart=yv", detail(page))

    def test_a_tab_is_four_spaces(self):
        page = D.Page(D.DETAIL, "x", code=["\tx = 2"])
        self.assertIn("    x = 2", detail(page))

    def test_an_escape_is_still_neutralised(self):
        page = D.Page(D.DETAIL, "x", code=["  a\x1b]0;title\x07b"])
        out = "\n".join(detail(page))
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("  a", out)

    def test_trailing_space_is_dropped(self):
        page = D.Page(D.DETAIL, "x", code=["  a   "])
        self.assertIn("  a", detail(page))
        self.assertNotIn("  a   ", detail(page))


class AnOffRowHasNoMarker(unittest.TestCase):
    def test_a_page_row_that_is_off(self):
        row = D.Row(
            "x",
            "Forget",
            D.ACTION,
            page=lambda: D.Page(D.DETAIL, "x"),
            off="nothing to forget",
        )
        self.assertFalse(row_line(row).rstrip().endswith(L.CHEVRON))

    def test_a_field_row_that_is_off(self):
        row = D.Row("x", "Name", D.TEXT, get=lambda: "", off="fixed here")
        self.assertFalse(row_line(row).rstrip().endswith(L.ELLIPSIS))

    def test_a_row_that_is_on_keeps_its_chevron(self):
        row = D.Row("x", "Open", D.ACTION, page=lambda: D.Page(D.DETAIL, "x"))
        self.assertTrue(row_line(row).rstrip().endswith(L.CHEVRON))


class AnOffReasonIsASentence(unittest.TestCase):
    def test_it_starts_with_a_capital(self):
        row = D.Row("x", "Forget", D.ACTION, off="nothing to forget")
        said, _style = L.desc_cell(row, {}, {})
        self.assertIn("Nothing to forget", said)


class AFactThatIsAPath(unittest.TestCase):
    LOG = "~/.yvsai/projects/scope/sessions/0123456789abcdef/jobs/job-4.log"

    def test_it_keeps_its_file_name(self):
        page = D.Page(D.DETAIL, "x", facts=[("Log", self.LOG)])
        line = detail(page, 40)[0]
        self.assertTrue(line.rstrip().endswith("job-4.log"), line)
        self.assertIn("~/.yvsai", line)
        self.assertIn(L.ELLIPSIS, line)
        self.assertLessEqual(L.cells(line), 40)

    def test_words_are_still_cut_at_their_end(self):
        words = "a sentence that runs on well past the edge of the panel"
        page = D.Page(D.DETAIL, "x", facts=[("Why", words)])
        line = detail(page, 30)[0]
        self.assertTrue(line.rstrip().endswith(L.ELLIPSIS), line)


class _Opened(Rig):
    def open(self, spec):
        self.sent: list[str] = []
        self.sc.on_submit = self.sent.append
        self.sc.dialog.open(spec)


class AWriteInSaysWhatGoesThere(_Opened):
    def spec(self):
        row = D.Row(
            "folder",
            "Folder",
            D.TEXT,
            get=lambda: "",
            line=lambda v: f"/rag {v}",
            placeholder="A folder to index…",
            complete=lambda t: [("src", "a folder"), ("docs", "a folder")],
        )
        return D.Spec("Retrieval", [("", [row])])

    def test_the_field_takes_the_rows_placeholder(self):
        self.open(self.spec())
        press(self.sc, "enter")
        field = self.sc.dialog.page.field
        self.assertEqual(field.placeholder, "A folder to index…")
        self.assertIn("A folder to index…", "\n".join(self.grid()))

    def test_the_field_completes(self):
        self.open(self.spec())
        press(self.sc, "enter")
        self.assertIn("docs", "\n".join(self.grid()))


class EnterOnThePickInForce(_Opened):
    def spec(self, now="plan"):
        rows = [
            D.Row(
                m,
                m.title(),
                D.PICK,
                get=lambda m=m: now == m,
                line=lambda _v, m=m: "" if now == m else f"/mode {m}",
                closes=True,
            )
            for m in ("manual", "plan", "yolo")
        ]
        return D.Spec("Mode", [("", rows)], start="plan")

    def test_closes_and_sends_nothing(self):
        self.open(self.spec())
        # The dialog opens on the mode in force.
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.sc.dialog.is_open)

    def test_another_pick_still_sends(self):
        self.open(self.spec())
        press(self.sc, "up", "enter")
        self.assertEqual(self.sent, ["/mode manual"])


class ASearchPutsTheNameFirst(_Opened):
    def test_a_label_match_comes_before_a_key_match(self):
        rows = [
            D.Row("permission_mode", "Mode", D.PICK, words="sandbox fence"),
            D.Row("sandbox", "Sandbox", D.PICK),
        ]
        self.open(D.Spec("Settings", [("", rows)]))
        press(self.sc, "sand")
        self.assertEqual(
            [r.key for r in self.sc.dialog.rows()],
            ["sandbox", "permission_mode"],
        )

    def test_order_is_kept_among_equals(self):
        rows = [
            D.Row("b", "Sandbox write", D.PICK),
            D.Row("a", "Sandbox read", D.PICK),
        ]
        self.open(D.Spec("Settings", [("", rows)]))
        press(self.sc, "sand")
        self.assertEqual([r.key for r in self.sc.dialog.rows()], ["b", "a"])


if __name__ == "__main__":
    unittest.main()


class APagesTextIsDrawn(unittest.TestCase):
    """`Page.text` was a field nothing drew: a worker's paragraph of
    explanation went nowhere."""

    def test_every_paragraph_is_drawn_whole(self):
        words = " ".join(f"word{i}" for i in range(60))
        page = D.Page(D.DETAIL, "x", text=f"{words}\n\nA second paragraph.")
        out = detail(page, 40)
        joined = " ".join(out)
        self.assertIn("word59", joined)
        self.assertIn("A second paragraph.", out)
        self.assertNotIn(L.ELLIPSIS, joined)
        self.assertTrue(all(L.cells(ln) <= 40 for ln in out))

    def test_an_escape_in_it_is_neutralised(self):
        page = D.Page(D.DETAIL, "x", text="a\x1b]0;t\x07b")
        self.assertNotIn("\x1b", "\n".join(detail(page)))


class ALongPageScrolls(_Opened):
    """A page's words were cut at the room above its actions, with nothing
    saying so: a unit file or a log's tail lost its end (four workers)."""

    COLS, ROWS = 100, 30

    def spec(self):
        code = [f"line {i:02d}" for i in range(80)]
        row = D.Row(
            "open",
            "Open",
            D.ACTION,
            page=lambda: D.Page(
                D.DETAIL, "Unit", code=code, tabs=[("", [D.back_row()])]
            ),
        )
        return D.Spec("Things", [("", [row])])

    def opened(self):
        self.open(self.spec())
        press(self.sc, "enter")
        return "\n".join(self.grid())

    def test_a_cut_page_says_how_much_is_below(self):
        screen = self.opened()
        self.assertIn("line 00", screen)
        self.assertNotIn("line 79", screen)
        self.assertIn("more lines", screen)
        self.assertIn("PgDn", screen)

    def test_pagedown_reads_on_and_pageup_comes_back(self):
        self.opened()
        for _ in range(20):
            press(self.sc, "pagedown")
        screen = "\n".join(self.grid())
        self.assertIn("line 79", screen)
        self.assertNotIn("line 00", screen)
        for _ in range(20):
            press(self.sc, "pageup")
        self.assertIn("line 00", "\n".join(self.grid()))

    def test_the_actions_stay(self):
        self.opened()
        press(self.sc, "pagedown")
        self.assertIn("Back", "\n".join(self.grid()))
        self.assertTrue(self.sc.dialog.is_open)

    def test_a_page_that_fits_says_nothing(self):
        row = D.Row(
            "open",
            "Open",
            D.ACTION,
            page=lambda: D.Page(D.DETAIL, "Unit", code=["one", "two"]),
        )
        self.open(D.Spec("Things", [("", [row])]))
        press(self.sc, "enter")
        self.assertNotIn("more lines", "\n".join(self.grid()))


class AFirstPageMayBeWords(_Opened):
    """A dialog opened only as a list: a command whose page is a few facts over
    Trust / Stop trusting / Back had to open a list and push its page on top,
    so Esc at the page went back to a list of one."""

    def spec(self):
        rows = [
            D.Row(
                "on",
                "Trust this folder",
                D.ACTION,
                line=lambda _v: "/trust on",
            ),
            D.back_row(),
        ]
        return D.Spec(
            "Folder trust",
            [("", rows)],
            facts=[("Folder", "~/work/app")],
            text="Trusting loads the project's own instructions.",
        )

    def test_its_words_stand_over_its_rows(self):
        self.open(self.spec())
        screen = "\n".join(self.grid())
        self.assertEqual(self.sc.dialog.page.kind, D.DETAIL)
        self.assertIn("~/work/app", screen)
        self.assertIn("Trusting loads the project's own instructions.", screen)
        self.assertIn("Trust this folder", screen)

    def test_its_rows_act(self):
        self.open(self.spec())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/trust on"])

    def test_a_spec_with_no_words_is_a_list(self):
        self.open(D.Spec("Things", [("", [D.back_row()])]))
        self.assertEqual(self.sc.dialog.page.kind, D.LIST)


class ATitleKeepsItsRoom(unittest.TestCase):
    """The top rule gave its subtitle the room first and cut the title from the
    left: the trust card's question read "…folder?" beside a long path (the
    trust worker, on the real screen)."""

    TITLE = "Do you trust the files in this folder?"
    PATH = "~/work/clients/acme/services/billing/api/handlers/v2"

    def rule(self, cols):
        return text(L.top_rule(self.TITLE, self.PATH, [], cols))

    def test_the_title_is_whole_and_the_subtitle_is_cut(self):
        line = self.rule(60)
        self.assertIn(self.TITLE, line)
        self.assertNotIn(self.PATH, line)
        self.assertEqual(L.cells(line), 60)

    def test_with_room_both_are_whole(self):
        line = self.rule(120)
        self.assertIn(self.TITLE, line)
        self.assertIn(self.PATH, line)

    def test_a_subtitle_with_no_room_is_left_out(self):
        line = self.rule(len(self.TITLE) + 10)
        self.assertIn(self.TITLE, line)
        self.assertNotIn("~", line)


class AShortRootHasNoSearchBox(_Opened):
    """A root list of two or three rows drew "⌕ Search…" over them: a box for
    nothing on the trust card and on /mode (the trust worker)."""

    def some(self, n):
        return [D.Row(f"r{i}", f"Row {i}", D.PICK) for i in range(n)]

    def test_three_rows_draw_none(self):
        self.open(D.Spec("Mode", [("", self.some(3))]))
        self.assertNotIn("⌕", "\n".join(self.grid()))

    def test_typing_still_searches(self):
        self.open(D.Spec("Mode", [("", self.some(3))]))
        press(self.sc, "2")
        self.assertEqual([r.key for r in self.sc.dialog.rows()], ["r2"])
        self.assertIn("⌕", "\n".join(self.grid()))

    def test_a_longer_root_keeps_it(self):
        self.open(D.Spec("Things", [("", self.some(4))]))
        self.assertIn("⌕", "\n".join(self.grid()))

    def test_a_root_with_tabs_keeps_it(self):
        self.open(D.Spec("Things", [("A", self.some(2)), ("B", self.some(1))]))
        self.assertIn("⌕", "\n".join(self.grid()))


class AHighlightThatMovesIsTold(_Opened):
    """`Spec.on_move(row)`: what /skin's preview needs from the kit."""

    def spec(self, told, tabs=False):
        rows = [D.Row(f"r{i}", f"Row {i}", D.PICK) for i in range(5)]
        inner = [D.Row("p0", "Page 0", D.PICK), D.Row("p1", "Page 1", D.PICK)]
        rows[1].page = lambda: D.Page(D.LIST, "Row 1", tabs=[("", inner)])
        more = [D.Row("t0", "Other 0", D.PICK), D.Row("t1", "Other 1", D.PICK)]
        return D.Spec(
            "Things",
            [("A", rows), ("B", more)] if tabs else [("", rows)],
            on_move=lambda r: told.append(r.key),
        )

    def test_opening_tells_nothing(self):
        told: list = []
        self.open(self.spec(told))
        self.grid()
        self.assertEqual(told, [])

    def test_an_arrow_tells_the_row_it_lands_on(self):
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "down", "down")
        self.assertEqual(told, ["r1", "r2"])

    def test_an_arrow_that_goes_nowhere_tells_nothing(self):
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "up")
        self.assertEqual(told, [])

    def test_a_search_tells_the_row_it_highlights(self):
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "3")
        self.assertEqual(told, ["r3"])

    def test_a_page_tells_its_row_and_esc_the_one_it_comes_back_to(self):
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "down", "enter")
        self.assertEqual(told, ["r1", "p0"])
        press(self.sc, "down", "escape")
        self.assertEqual(told, ["r1", "p0", "p1", "r1"])

    def test_clearing_a_search_tells_only_where_it_lands(self):
        # The emptied search throws the highlight to the first row for
        # a moment before it is put back on the row it reached
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "3", "escape")
        self.assertEqual(told, ["r3"])
        self.assertEqual(self.sc.dialog.current().key, "r3")

    def test_opening_filtered_tells_nothing(self):
        told: list = []
        spec = self.spec(told)
        spec.filter = "4"
        self.open(spec)
        self.assertEqual(self.sc.dialog.current().key, "r4")
        self.assertEqual(told, [])

    def test_a_tab_tells_the_row_it_lands_on(self):
        told: list = []
        self.open(self.spec(told, tabs=True))
        press(self.sc, "tab")
        self.assertEqual(told, ["t0"])

    def test_a_closed_dialog_tells_nothing(self):
        told: list = []
        self.open(self.spec(told))
        press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(told, [])
