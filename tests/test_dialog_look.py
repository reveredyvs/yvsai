from __future__ import annotations

import unittest

from yvsai.ui import dialog as D
from yvsai.ui import dialog_look as L
from yvsai.ui import keymap
from yvsai.ui.render import visible_len

from tests.dialog_rig import Rig, press


def text(frags) -> str:
    return "".join(t for _s, t in frags)


def toggle(key="hooks", on=True, **kw) -> D.Row:
    return D.Row(key, key.title(), D.TOGGLE, get=lambda: on, **kw)


def choice(key="mode", v="yolo", default="yolo", **kw) -> D.Row:
    return D.Row(
        key,
        key.title(),
        D.CHOICE,
        get=lambda: v,
        default=default,
        values=("manual", "plan", "yolo"),
        **kw,
    )


def lines(rows, sel=0, n=10, inner=70, **kw) -> list[str]:
    kw.setdefault("receipts", {})
    kw.setdefault("errors", {})
    kw.setdefault("label_cells", 12)
    return [text(f) for f in L.row_lines(rows, sel, 0, n, inner, **kw)]


class AFieldRowHasOneEllipsis(unittest.TestCase):
    """A field's `…` stands at the row's right edge, and a description cut
    beside it ended in an ellipsis of its own: "space-separated."""

    LONG = (
        "Directories or files a fenced command may not READ, "
        "space-separated. Under workspace they are masked."
    )

    def field(self, help_text):
        return D.Row(
            "sandbox_hide",
            "Sandbox hide",
            D.TEXT,
            help=help_text,
            get=lambda: "~/.ssh",
            line=lambda v: f"/set sandbox_hide {v}",
        )

    def test_a_cut_description_leaves_the_marker_the_one_ellipsis(self):
        row = lines([self.field(self.LONG)], inner=60)[0].rstrip()
        self.assertEqual(row.count("…"), 1, row)
        self.assertTrue(row.endswith("…"), row)
        self.assertNotIn("… …", row)

    def test_it_stops_on_a_word(self):
        row = lines([self.field(self.LONG)], inner=60)[0].rstrip()
        body = row[:-1].rstrip()
        self.assertTrue(
            self.LONG.startswith(body.split("~/.ssh", 1)[1].strip()), row
        )
        last = body.split()[-1]
        self.assertIn(last, self.LONG.split(), row)

    def test_a_description_that_fits_is_whole(self):
        row = lines([self.field("Masked paths.")], inner=60)[0].rstrip()
        self.assertIn("Masked paths.", row)
        self.assertTrue(row.endswith("…"), row)

    def test_a_page_row_keeps_its_cut_and_its_chevron(self):
        page = D.Row(
            "p",
            "Pick",
            D.PICK,
            help=self.LONG,
            line=lambda v: "/p",
            page=lambda: D.Page(D.DETAIL, "P"),
        )
        row = lines([page], inner=60)[0].rstrip()
        self.assertTrue(row.endswith("›"), row)


class TheRows(unittest.TestCase):
    def test_the_pointer_marks_the_highlighted_row(self):
        got = lines([toggle("a"), toggle("b")], sel=1)
        self.assertTrue(got[0].startswith("  A"), got)
        self.assertTrue(got[1].startswith("❯ B"), got)

    def test_the_highlighted_label_takes_the_accent(self):
        frags = L.row_lines(
            [toggle("a"), toggle("b")],
            1,
            0,
            10,
            70,
            receipts={},
            errors={},
            label_cells=12,
        )
        styles = [s for s, t in frags[1] if "B" in t]
        self.assertIn("class:picker.label.on", styles)
        self.assertNotIn("class:appr.sel", [s for f in frags for s, _ in f])

    def test_switch_values_are_shapes(self):
        self.assertEqual(L.value_cell(toggle(on=True), False), "● on")
        self.assertEqual(L.value_cell(toggle(on=False), False), "○ off")

    def test_arrows_only_on_the_highlighted_choice(self):
        self.assertEqual(L.value_cell(choice(), True), "‹ yolo ›")
        self.assertEqual(L.value_cell(choice(), False), "  yolo")

    def test_default_said_only_when_different(self):
        at = lines([choice(v="yolo", default="yolo")])[0]
        self.assertNotIn("default", at)
        off = lines([choice(v="plan", default="yolo")])[0]
        self.assertIn("default: yolo", off)

    def test_in_force_is_a_check(self):
        on = D.Row(
            "a", "Alpha", D.PICK, get=lambda: True, line=lambda _v: "/x"
        )
        off = D.Row(
            "b", "Beta", D.PICK, get=lambda: False, line=lambda _v: "/y"
        )
        got = lines([on, off])
        self.assertIn("✓", got[0])
        self.assertNotIn("✓", got[1])

    def test_a_row_with_a_page_ends_in_a_chevron(self):
        row = D.Row("s", "Server", D.ACTION, page=lambda: None)
        self.assertTrue(lines([row])[0].rstrip().endswith("›"))

    def test_a_text_row_ends_in_an_ellipsis(self):
        row = D.Row("p", "Path", D.TEXT, get=lambda: "/opt")
        self.assertTrue(lines([row])[0].rstrip().endswith("…"))

    def test_groups_draw_a_heading_once(self):
        rows = [
            D.Row("a", "Opus", D.PICK, group="Opus"),
            D.Row("b", "Opus 4", D.PICK, group="Opus"),
            D.Row("c", "Sonnet", D.PICK, group="Sonnet"),
        ]
        got = lines(rows)
        self.assertEqual(got[0].strip(), "Opus")
        self.assertEqual([g.strip() for g in got].count("Opus"), 1)
        self.assertIn("Sonnet", got[3])
        self.assertTrue(got[4].lstrip("❯ ").startswith("Sonnet"))

    def test_meta_is_a_second_line_and_a_blank_follows(self):
        rows = [
            D.Row("a", "first", D.PICK, meta="2 h ago · 14 messages"),
            D.Row("b", "second", D.PICK, meta="yesterday"),
        ]
        got = lines(rows)
        self.assertIn("first", got[0])
        self.assertIn("2 h ago · 14 messages", got[1])
        self.assertEqual(got[2].strip(), "")
        self.assertIn("second", got[3])

    def test_more_markers(self):
        rows = [toggle(f"r{i}") for i in range(40)]
        got = lines(rows, sel=0, n=10)
        self.assertIn("↓ 31 more", got[-1])
        self.assertLessEqual(len(got), 10)
        frags = L.row_lines(
            rows, 39, 30, 10, 70, receipts={}, errors={}, label_cells=12
        )
        got = [text(f) for f in frags]
        self.assertIn("more", got[0])
        self.assertIn("↑", got[0])
        self.assertIn("R39", "".join(got))

    def test_every_line_fits_its_width(self):
        rows = [
            D.Row(
                "k",
                "設定の名前がとても長い行です" * 3,
                D.PICK,
                help="説明" * 40,
                meta="メタ" * 40,
            ),
            choice(),
        ]
        for inner in (20, 40, 76):
            for f in L.row_lines(
                rows, 0, 0, 10, inner, receipts={}, errors={}, label_cells=30
            ):
                self.assertLessEqual(visible_len(text(f)), inner)

    def test_outside_text_is_one_line(self):
        row = D.Row("7", "t\x1b[31m; rm -rf ~\nnext", D.PICK)
        got = lines([row])[0]
        self.assertNotIn("\x1b", got)
        self.assertNotIn("\n", got)


def keys(kind=D.LIST, row=None, **kw):
    kw.setdefault("depth", 1)
    kw.setdefault("searching", False)
    kw.setdefault("tabs", 1)
    return L.keys_for(kind, row, **kw)


NAV, CLOSE = ("↑/↓", "to navigate"), ("Esc", "to close")


class TheKeyLine(unittest.TestCase):
    """A key the row does nothing with is not said."""

    def test_a_switch_at_the_root(self):
        self.assertEqual(
            keys(row=toggle()), [NAV, ("Space", "to switch"), CLOSE]
        )

    def test_a_switch_with_a_page(self):
        row = toggle(page=lambda: None)
        self.assertEqual(
            keys(row=row),
            [NAV, ("Space", "to switch"), ("Enter", "to open"), CLOSE],
        )

    def test_choice(self):
        got = keys(row=choice())
        self.assertIn(("←/→", "to change"), got)
        self.assertIn(("Enter", "for every value"), got)

    def test_a_long_choice_is_opened_not_stepped(self):
        row = D.Row(
            "m",
            "Model",
            D.CHOICE,
            get=lambda: "v0",
            values=tuple(f"v{i}" for i in range(D.LONG + 5)),
        )
        got = keys(row=row)
        self.assertNotIn(("←/→", "to change"), got)
        self.assertIn(("Enter", "for every value"), got)

    def test_page_row(self):
        row = D.Row("s", "Server", D.ACTION, page=lambda: None)
        self.assertIn(("Enter", "to open"), keys(row=row))

    def test_pick_with_page(self):
        row = D.Row("x", "x", D.PICK, line=lambda _v: "/x", page=lambda: None)
        got = keys(row=row)
        self.assertIn(("Enter", "to choose"), got)
        self.assertIn(("→", "for its page"), got)

    def test_a_text_row_edits(self):
        row = D.Row("p", "Path", D.TEXT, get=lambda: "")
        self.assertIn(("Enter", "to edit"), keys(row=row))

    def test_depth_says_back(self):
        self.assertEqual(
            keys(row=toggle(), depth=2)[-1], ("Esc", "to go back")
        )
        self.assertEqual(
            keys(row=toggle(), depth=2, searching=True)[-1],
            ("Esc", "to clear"),
        )

    def test_tabs_named(self):
        self.assertIn(("Tab", "for the next tab"), keys(row=toggle(), tabs=3))
        self.assertNotIn(("Tab", "for the next tab"), keys(row=toggle()))

    def test_values_and_acts(self):
        self.assertEqual(
            keys(D.VALUES, depth=2),
            [NAV, ("Enter", "to choose"), ("Esc", "to go back")],
        )
        self.assertIn(("Enter", "to run"), keys(D.ACTS, depth=2))

    def test_field(self):
        self.assertEqual(
            keys(D.FIELD, depth=2),
            [("Enter", "to send"), ("Esc", "to cancel")],
        )
        self.assertEqual(
            keys(D.FIELD, depth=2, complete=True)[0], ("Tab", "to complete")
        )

    def test_three_widths(self):
        pairs = keys(row=choice())
        full = L.key_line(pairs, 120)
        self.assertEqual(
            full,
            "↑/↓ to navigate · ←/→ to change · Enter for every value"
            " · Esc to close",
        )
        mid = L.key_line(pairs, 60)
        self.assertEqual(mid, "↑↓ move · ←→ change · ⏎ values · esc close")
        short = L.key_line(pairs, 30)
        self.assertEqual(short, "↑↓ · ←→ · ⏎ · esc")
        for line, n in ((full, 120), (mid, 60), (short, 30)):
            self.assertLessEqual(visible_len(line), n)
        self.assertLessEqual(visible_len(L.key_line(pairs, 8)), 8)


class TheKeyLineOnScreen(Rig):
    COLS, ROWS = 100, 30

    def spec(self, n=3):
        rows = [toggle("hooks"), choice("mode")]
        rows += [
            D.Row(f"r{i}", f"row {i}", D.PICK, line=lambda _v: "/x")
            for i in range(n)
        ]
        return D.Spec("Settings", [("Main", rows)])

    def test_the_key_line_is_the_last_row_inside_the_frame(self):
        self.sc.dialog.open(self.spec())
        rows = self.grid()
        floor = next(
            i for i, r in enumerate(rows) if r.lstrip().startswith("└")
        )
        self.assertIn("Space to switch", rows[floor - 1])
        self.assertIn("Esc to close", rows[floor - 1])

    def test_it_follows_the_row(self):
        self.sc.dialog.open(self.spec())
        press(self.sc, "down")
        self.row_with(self.grid(), "←/→ to change")

    def test_status_line_agrees(self):
        self.sc.dialog.open(self.spec())
        press(self.sc, "down")
        self.assertIs(self.sc.context(), keymap.Ctx.DIALOG)
        said = [
            (b.key, b.what)
            for b in self.sc._footer_words(keymap.footer(self.sc.context()))
        ]
        self.assertEqual(said, self.sc.dialog.keys())

    def test_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        self.sc.dialog.open(self.spec(40))
        rows = self.grid()
        self.assertFalse([r for r in rows if "too small" in r.lower()])
        self.row_with(rows, "⌕")

    def test_only_rows_in_view_are_read(self):
        calls = [0]

        def get():
            calls[0] += 1
            return True

        rows = [
            D.Row(f"r{i}", f"row {i}", D.TOGGLE, get=get) for i in range(500)
        ]
        self.sc.dialog.open(D.Spec("Many", [("Main", rows)]))
        drawn = sum(1 for r in self.grid() if "row " in r)
        self.assertGreater(drawn, 0)
        self.assertLessEqual(calls[0], drawn)


class TheFrame(Rig):
    COLS, ROWS = 100, 30

    def spec(self, **kw) -> D.Spec:
        a = [toggle("hooks"), choice("mode")]
        b = [
            D.Row(
                f"m{i}",
                f"model {i}",
                D.PICK,
                line=lambda _v, i=i: f"/model {i}",
            )
            for i in range(3)
        ]
        b.append(
            D.Row(
                "7",
                "title\x1b]0;x\x07; rm -rf ~",
                D.PICK,
                line=lambda _v: "/resume 7",
                closes=True,
            )
        )
        kw.setdefault("subtitle", "5 settings")
        kw.setdefault("placeholder", "Search settings…")
        return D.Spec("Settings", [("Main", a), ("Picks", b)], **kw)

    def open(self, **kw):
        self.sc.dialog.open(self.spec(**kw))

    def test_title_and_subtitle_in_the_top_rule(self):
        self.open()
        top = self.row_with(self.grid(), "Settings")
        self.assertIn("5 settings", top)
        self.assertTrue(top.lstrip().startswith("┌"))

    def test_tabs_on_a_row_of_their_own(self):
        self.open()
        rows = self.grid()
        tabs = self.row_with(rows, "Picks")
        self.assertIn("Main", tabs)
        self.assertNotIn("Settings", tabs)

    def test_the_search_placeholder(self):
        self.open()
        self.row_with(self.grid(), "⌕ Search settings…")

    def test_the_count_once_something_is_typed(self):
        self.open()
        press(self.sc, "model")
        row = self.row_with(self.grid(), "⌕ model")
        self.assertIn("3 of 6", row)

    def test_nothing_matches_in_words(self):
        self.open()
        press(self.sc, "zzz")
        self.row_with(self.grid(), 'No settings match "zzz"')

    def test_crumbs_a_level_down(self):
        self.open()
        press(self.sc, "down", "enter")
        top = self.row_with(self.grid(), "┌")
        self.assertIn("Settings › Mode", top)

    def test_outside_text_never_reaches_the_line(self):
        self.open()
        press(self.sc, "tab", "down", "down", "down")
        rows = self.grid()
        self.assertFalse([r for r in rows if "\x1b" in r or "\x07" in r])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/resume 7"])


class TheFrameAt80(TheFrame):
    COLS, ROWS = 80, 24

    def test_every_row_fits(self):
        self.open()
        for r in self.grid():
            self.assertLessEqual(visible_len(r), self.COLS)


class TheFrameAt120(TheFrameAt80):
    COLS, ROWS = 120, 30


class NoWidgetDefaults(Rig):
    """prompt_toolkit ships a style for its own widgets, `dialog` among them
    (`bg:#4444ff`), and the application merges it under ours."""

    COLS, ROWS = 120, 34

    def _styles(self):
        def rows():
            return [
                D.Row(
                    "t",
                    "Switch",
                    D.TOGGLE,
                    help="flips",
                    get=lambda: True,
                    line=lambda v: "/t",
                ),
                D.Row(
                    "c",
                    "Choice",
                    D.CHOICE,
                    help="steps",
                    get=lambda: "a",
                    values=("a", "b"),
                    default="b",
                    line=lambda v: f"/c {v}",
                ),
                D.Row(
                    "x",
                    "Text",
                    D.TEXT,
                    help="types",
                    get=lambda: "v",
                    line=lambda v: f"/x {v}",
                ),
                D.Row(
                    "p",
                    "Pick",
                    D.PICK,
                    help="picks",
                    meta="2 h ago",
                    group="Group",
                    tail="tail",
                    line=lambda v: "/p",
                    page=lambda: D.Page(
                        D.DETAIL,
                        "Page",
                        facts=[("k", "v")],
                        text="words",
                        tabs=[("", [D.back_row()])],
                    ),
                ),
            ]

        seen = set()
        self.sc.dialog.open(
            D.Spec("Things", [("one", rows()), ("two", rows())])
        )
        seen |= {s for s, _t in self.sc.dialog._body()}
        press(self.sc, "x")
        seen |= {s for s, _t in self.sc.dialog._body()}
        return {s for s in seen if s}

    def test_no_fragment_takes_a_widget_default(self):
        from prompt_toolkit.styles import default_ui_style, merge_styles

        ours = self.sc.app.style
        both = merge_styles([default_ui_style(), ours])
        for s in sorted(self._styles()):
            for base in ("", "class:appr "):
                with self.subTest(style=base + s):
                    a = both.get_attrs_for_style_str(base + s)
                    b = ours.get_attrs_for_style_str(base + s)
                    self.assertEqual(
                        (a.bgcolor, a.color), (b.bgcolor, b.color)
                    )


class ThePanelsFrame(Rig):
    """A panel wears the dialog's frame: its name in the title, the keys in
    words on its floor."""

    def panel(self, n=40, **kw):
        from types import SimpleNamespace as NS

        from yvsai import commands

        if kw:
            self.sc.show_aside(
                "Jobs", "\n".join(f"line {i}" for i in range(n)), **kw
            )
            return
        app = NS(screen=self.sc, t=None)
        commands.show_panel(app, "Help", [f"line {i}" for i in range(n)])

    def rows(self):
        return [r for r in self.grid() if r.strip()]

    def test_the_title_is_the_dialogs(self):
        self.panel()
        frags = self.sc._aside_fragments()
        self.assertIn(("class:picker.title", "Help"), frags)
        top = self.row_with(self.grid(), "Help")
        self.assertIn("┌╴Help╶", top)
        self.assertIn("of 40", top)

    def test_the_last_row_says_the_keys(self):
        self.panel()
        rows = self.grid()
        floor = self.row_with(rows, "Esc to close")
        self.assertIn("↑/↓ to scroll · Esc to close", floor)
        self.assertTrue(floor.strip().startswith("└"), floor)
        self.assertTrue(floor.rstrip().endswith("┘"), floor)

    def test_a_pick_says_enter_to_choose(self):
        self.panel(n=5, pick=lambda i: None)
        floor = self.row_with(self.grid(), "Esc to close")
        self.assertIn("Enter to choose", floor)
        self.assertNotIn("to scroll", floor)

    def test_views_say_how_to_switch(self):
        self.panel(n=5, tabs=[("one", ["a"]), ("two", ["b"])])
        rows = self.grid()
        self.assertIn("[one]", self.row_with(rows, "Jobs"))
        # The floor, in whichever of its three lengths fits.
        floor = self.row_with(rows, "└╴")
        self.assertIn("←", floor)
        self.assertIn("close", floor)

    def test_the_box_is_closed_on_the_right(self):
        self.panel()
        rows = self.grid()
        top = self.row_with(rows, "┌╴Help")
        right = len(top.rstrip()) - 1
        body = [r for r in rows if "line 1" in r][0]
        self.assertEqual(body[right], "│")

    def test_the_height_is_the_rows_and_two_rules(self):
        self.panel(n=5)
        self.assertEqual(self.sc._aside_height(), 5 + 2)

    def test_it_never_takes_the_keyboard(self):
        self.panel()
        self.grid()
        layout = self.sc.app.layout
        self.assertIs(layout.current_control, self.sc.input.control)


class ThePanelsFrameAt60(ThePanelsFrame):
    COLS, ROWS = 60, 20

    def test_every_row_fits(self):
        self.panel(pick=lambda i: None)
        for r in self.grid():
            self.assertLessEqual(visible_len(r), 60)


if __name__ == "__main__":
    unittest.main()
