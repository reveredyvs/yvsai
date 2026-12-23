"""Detail pages and the text field: the two page kinds words are drawn in."""

from __future__ import annotations

import unittest

from yvsai.ui import dialog as D
from yvsai.ui.render import visible_len

from tests.dialog_rig import Rig, press


class TheDetailPage(Rig):
    def page(self) -> D.Page:
        return D.Page(
            D.DETAIL,
            "context7",
            subtitle="MCP server",
            facts=[("Status", "on"), ("Command", "npx x")],
            section=("Parameters", [("path", "string", True)]),
            code=["echo hi"],
            tabs=[
                (
                    "",
                    [
                        D.Row(
                            "tools",
                            "View tools",
                            D.ACTION,
                            line=lambda _v: "/t",
                        ),
                        D.Row(
                            "off", "Switch off", D.ACTION, line=lambda _v: "/o"
                        ),
                        D.back_row(),
                    ],
                )
            ],
        )

    def open(self):
        rows = [D.Row("s", "context7", D.ACTION, page=self.page)]
        self.sc.dialog.open(D.Spec("MCP", [("servers", rows)]))
        press(self.sc, "enter")

    def test_detail_draws_facts_section_code_then_actions(self):
        self.open()
        rows = [r.strip("│ ").rstrip(" │") for r in self.grid()]
        at = {
            k: next(i for i, r in enumerate(rows) if k in r)
            for k in (
                "Status",
                "Command",
                "Parameters",
                "● path",
                "echo hi",
                "❯ View tools",
                "Back",
            )
        }
        order = [
            at[k]
            for k in (
                "Status",
                "Command",
                "Parameters",
                "● path",
                "echo hi",
                "❯ View tools",
                "Back",
            )
        ]
        self.assertEqual(order, sorted(order))
        # The keys line up: the values start in one column.
        self.assertEqual(
            rows[at["Status"]].index("on"), rows[at["Command"]].index("npx")
        )
        self.assertIn("string (required)", rows[at["● path"]])
        self.assertTrue(set(rows[at["echo hi"] - 1].strip()) <= {"╌"})
        self.assertTrue(set(rows[at["echo hi"] + 1].strip()) <= {"╌"})
        self.assertEqual(rows[at["❯ View tools"] - 1].strip(), "")

    def test_the_keys_are_bold(self):
        self.open()
        frags = self.sc.dialog._body()
        styles = [s for s, t in frags if "Status" in t]
        self.assertTrue(any("picker.fact" in s for s in styles), styles)

    def test_an_action_runs_and_back_goes_back(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/t"])
        self.sc.dialog._land_on("back")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)

    def test_no_search_box_until_something_is_typed(self):
        self.open()
        self.assertFalse([r for r in self.grid() if "⌕" in r])
        press(self.sc, "sw")
        self.row_with(self.grid(), "⌕ sw")


class TheField(Rig):
    def field(self, **kw) -> D.Field:
        kw.setdefault("line", lambda s: f"/qq {s}")
        kw.setdefault("placeholder", "What do you want to know?")
        return D.Field("Question", **kw)

    def open(self, rows=(), **kw):
        self.sc.dialog.open(
            D.field_spec(
                "Ask", "A quick side question.", self.field(**kw), rows
            )
        )

    def test_field_spec_is_a_field_page(self):
        spec = D.field_spec("Ask", "A quick side question.", self.field())
        self.assertIsInstance(spec, D.Spec)
        self.open()
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)

    def test_field_placeholder_then_text(self):
        self.open()
        rows = self.grid()
        self.row_with(rows, "A quick side question.")
        self.row_with(rows, "Question")
        self.row_with(rows, "What do you want to know?")
        press(self.sc, "why")
        rows = self.grid()
        self.assertFalse([r for r in rows if "What do you want to know?" in r])
        self.row_with(rows, "why")

    def test_field_enter_sends_the_line(self):
        self.open()
        press(self.sc, "why", "enter")
        self.assertEqual(self.sent, ["/qq why"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_field_empty_enter_sends_nothing(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_an_empty_field_that_takes_empty(self):
        self.open(empty=True)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/qq "])

    def test_field_check_error_stays(self):
        def check(s):
            raise ValueError("no such folder")

        self.open(check=check)
        press(self.sc, "nowhere", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.row_with(self.grid(), "✗ no such folder")

    def test_completions_and_tab(self):
        seen = []

        def complete(s):
            seen.append(s)
            return [("src/", "folder"), ("setup.py", "file")]

        self.open(complete=complete)
        press(self.sc, "s")
        rows = self.grid()
        self.assertIn("folder", self.row_with(rows, "src/"))
        self.row_with(rows, "setup.py")
        press(self.sc, "down")
        self.row_with(self.grid(), "❯ setup.py")
        press(self.sc, "tab")
        self.assertEqual(self.sc.dialog.entry.text, "setup.py")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/qq setup.py"])

    def test_one_pointer_at_a_time(self):
        self.open(complete=lambda s: [("src/", "folder")] if s else [])
        lead = [s for s, t in self.sc.dialog._lead() if "❯" in t]
        self.assertTrue(any("picker.ptr" in s for s in lead), lead)
        press(self.sc, "s")
        lead = [s for s, t in self.sc.dialog._lead() if "❯" in t]
        self.assertFalse(any("picker.ptr" in s for s in lead), lead)
        press(self.sc, "up")
        lead = [s for s, t in self.sc.dialog._lead() if "❯" in t]
        self.assertTrue(any("picker.ptr" in s for s in lead), lead)

    def test_completions_are_asked_once_per_text(self):
        seen = []

        def complete(s):
            seen.append(s)
            return [("src/", "folder")]

        self.open(complete=complete)
        press(self.sc, "s")
        self.grid()
        self.grid()
        self.assertEqual(seen.count("s"), 1)

    def test_rows_under_a_field(self):
        row = D.Row(
            "last",
            "Show the last answer",
            D.ACTION,
            line=lambda _v: "/qq",
            closes=True,
        )
        self.open(rows=[row])
        self.row_with(self.grid(), "Show the last answer")
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/qq"])

    def test_esc_clears_then_closes(self):
        self.open()
        press(self.sc, "why", "escape")
        self.assertEqual(self.sc.dialog.entry.text, "")
        self.assertTrue(self.sc.dialog.is_open)
        press(self.sc, "escape")
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_key_line_says_the_field(self):
        self.open(complete=lambda s: [])
        self.row_with(
            self.grid(), "Tab to complete · Enter to send · Esc to cancel"
        )

    def test_every_row_fits_at_sixty(self):
        self.cols, self.rows = 60, 20
        self.open(complete=lambda s: [("x" * 90, "y" * 90)])
        press(self.sc, "a")
        for r in self.grid():
            self.assertLessEqual(visible_len(r), 60)


if __name__ == "__main__":
    unittest.main()
