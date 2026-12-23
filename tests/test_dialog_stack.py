"""The dialog as a stack of pages: Enter goes a level down, Esc comes back."""

from __future__ import annotations

import unittest

from yvsai.ui import dialog as D

from tests.dialog_rig import Rig, press, wait_for


class _Stack(Rig):
    def setUp(self):
        super().setUp()
        self.state = {"alpha": True, "beta": "one", "path": "a"}

    def tools_page(self) -> D.Page:
        return D.Page(
            D.LIST,
            "Tools",
            tabs=[
                (
                    "",
                    [
                        D.Row("t1", "search", D.ACTION, help="find things"),
                        D.Row("t2", "fetch", D.ACTION, help="read a page"),
                    ],
                )
            ],
        )

    def server_page(self) -> D.Page:
        return D.Page(
            D.DETAIL,
            "server one",
            subtitle="MCP server",
            facts=[("Status", "on")],
            tabs=[
                (
                    "",
                    [
                        D.Row(
                            "tools",
                            "View tools",
                            D.ACTION,
                            page=self.tools_page,
                        ),
                        D.Row(
                            "restart",
                            "Restart",
                            D.ACTION,
                            line=lambda _v: "/mcp start one",
                        ),
                        D.Row(
                            "sandbox",
                            "Sandbox",
                            D.CHOICE,
                            get=lambda: "off",
                            values=("off", "workspace"),
                            line=lambda v: f"/set sandbox {v}",
                            confirm=lambda o, n: f"{o} → {n}",
                        ),
                        D.Row(
                            "rm",
                            "Remove",
                            D.ACTION,
                            line=lambda _v: "/mcp rm one",
                            closes=True,
                        ),
                        D.back_row(),
                    ],
                )
            ],
        )

    def spec(self, **kw) -> D.Spec:
        st = self.state
        rows = [
            D.Row(
                "alpha",
                "Alpha",
                D.TOGGLE,
                get=lambda: st["alpha"],
                line=lambda v: f"/set alpha {'on' if v else 'off'}",
            ),
            D.Row(
                "beta",
                "Beta",
                D.CHOICE,
                get=lambda: st["beta"],
                values=("one", "two", "three"),
                line=lambda v: f"/set beta {v}",
            ),
            D.Row("srv", "server one", D.ACTION, page=self.server_page),
            D.Row(
                "x",
                "model x",
                D.PICK,
                get=lambda: False,
                line=lambda _v: "/model x",
                closes=True,
                page=self.tools_page,
            ),
            D.Row(
                "path",
                "Path",
                D.TEXT,
                get=lambda: st["path"],
                line=lambda v: f"/set path {v}",
                check=str,
            ),
            D.Row(
                "acts",
                "Acts",
                D.PICK,
                acts=[("start", lambda: "/mcp start one")],
            ),
            D.Row("boom", "Broken", D.ACTION, page=lambda: 1 / 0),
        ]
        return D.Spec("MCP", [("servers", rows)], **kw)

    def open(self, **kw):
        self.sc.dialog.open(self.spec(**kw))

    @property
    def dlg(self):
        return self.sc.dialog

    def land(self, key: str) -> None:
        self.dlg._land_on(key)


class EnterGoesDownEscComesBack(_Stack):
    def test_enter_pushes_and_esc_pops_to_the_same_row(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.dlg.page.title, "server one")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.dlg.current().key, "srv")
        self.assertTrue(self.dlg.is_open)

    def test_three_levels_back_one_at_a_time(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter", "enter")
        self.assertEqual(self.dlg.depth(), 3)
        self.assertEqual(self.dlg.page.title, "Tools")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.dlg.current().key, "tools")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        press(self.sc, "escape")
        self.assertFalse(self.dlg.is_open)

    def test_back_row_pops(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter")
        self.land("back")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.sent, [])

    def test_right_opens_a_choice_rows_page(self):
        self.open()
        self.land("x")
        press(self.sc, "right")
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.dlg.page.title, "Tools")
        self.assertEqual(self.sent, [])
        press(self.sc, "escape", "enter")
        self.assertEqual(self.sent, ["/model x"])
        self.assertFalse(self.dlg.is_open)

    def test_a_page_that_raises_says_so(self):
        self.open()
        self.land("boom")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.dlg.receipts["boom"], "could not open this")

    def test_an_act_below_sends_its_line_and_stays(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter")
        self.land("restart")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp start one"])
        self.assertEqual(self.dlg.depth(), 2)

    def test_a_removing_act_closes_from_any_depth(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter")
        self.land("rm")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp rm one"])
        self.assertFalse(self.dlg.is_open)


class EscapeIsALadder(_Stack):
    def test_search_clears_before_the_page_pops(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter", "enter", "fe")
        self.assertEqual(self.dlg.filter.text, "fe")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.filter.text, "")
        self.assertEqual(self.dlg.depth(), 3)

    def test_search_clear_keeps_the_highlight(self):
        self.open()
        press(self.sc, "one")
        self.assertEqual(self.dlg.current().key, "srv")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.filter.text, "")
        self.assertEqual(self.dlg.current().key, "srv")
        self.assertTrue(self.dlg.is_open)

    def test_the_parents_search_comes_back_with_it(self):
        self.open()
        press(self.sc, "one")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.filter.text, "")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.filter.text, "one")
        self.assertEqual(self.dlg.current().key, "srv")

    def test_a_field_clears_what_was_typed_then_goes_back(self):
        self.open()
        self.land("path")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.dlg.entry.text, "a")
        press(self.sc, "bc")
        self.assertEqual(self.dlg.entry.text, "abc")
        press(self.sc, "escape")
        self.assertEqual(self.dlg.entry.text, "a")
        self.assertEqual(self.dlg.depth(), 2)
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertEqual(self.dlg.current().key, "path")

    def test_esc_on_its_own_confirm_keeps_the_stack(self):
        self.open()
        self.land("srv")
        press(self.sc, "enter")
        self.land("sandbox")
        press(self.sc, "right")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        press(self.sc, "escape")
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.sent, [])


class ValuesActsAndFieldsArePages(_Stack):
    def test_a_choices_values_are_a_page(self):
        self.open()
        self.land("beta")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.depth(), 2)
        self.assertEqual(self.dlg.page.kind, D.VALUES)
        self.assertTrue(self.dlg.sub)
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/set beta two"])
        self.assertEqual(self.dlg.depth(), 1)

    def test_acts_are_a_page(self):
        self.open()
        self.land("acts")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.ACTS)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp start one"])

    def test_a_write_in_is_a_field_page(self):
        self.open()
        self.land("path")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        self.assertTrue(self.dlg.writing())
        self.assertEqual(self.dlg.writing_row.key, "path")
        press(self.sc, "/opt", "enter")
        self.assertEqual(self.sent, ["/set path a/opt"])
        self.assertEqual(self.dlg.depth(), 1)


class TheSearchRowBelowTheRoot(Rig):
    """A choice of three read "⌕ Search values…" over its three values on the
    real screen."""

    COLS, ROWS = 100, 34

    def open(self, n_values):
        vals = tuple(f"v{i}" for i in range(n_values))
        row = D.Row(
            "c",
            "Choice",
            D.CHOICE,
            help="h",
            get=lambda: "v0",
            values=vals,
            line=lambda v: f"/c {v}",
        )
        self.sc.dialog.open(
            D.Spec("Things", [("", [row])], placeholder="Search things…")
        )

    def text(self):
        return "\n".join(self.grid())

    def test_a_short_root_has_none_until_something_is_typed(self):
        # Three rows on one tab: a box over them searches nothing (the
        # trust card and /mode on the real screen).
        self.open(3)
        self.assertNotIn("⌕", self.text())
        press(self.sc, "t")
        self.assertIn("⌕ t", self.text())

    def test_a_longer_root_has_it(self):
        rows = [
            D.Row(
                f"c{i}",
                f"Choice {i}",
                D.CHOICE,
                help="h",
                get=lambda: "v0",
                values=("v0", "v1"),
                line=lambda v: f"/c {v}",
            )
            for i in range(4)
        ]
        self.sc.dialog.open(
            D.Spec("Things", [("", rows)], placeholder="Search things…")
        )
        self.assertIn("Search things…", self.text())

    def test_a_short_page_has_none_until_something_is_typed(self):
        self.open(3)
        press(self.sc, "enter")
        self.assertNotIn("Search values…", self.text())
        self.assertNotIn("⌕", self.text())
        press(self.sc, "v")
        self.assertIn("⌕ v", self.text())

    def test_a_long_page_has_it(self):
        self.open(D.LONG + 1)
        press(self.sc, "enter")
        self.assertIn("Search values…", self.text())


if __name__ == "__main__":
    unittest.main()
