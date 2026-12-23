"""Drawing a tool result from what the tool said, not from its text."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402

from yvsai.ui import render, theme  # noqa: E402


def paint(cols: int, view, ok: bool = True, elapsed: str = "0.3s") -> str:
    buf = io.StringIO()
    prev_console, prev_hook = render.console(), render._width_hook
    render._console = Console(file=buf, width=cols, force_terminal=False)
    render.set_width_hook(lambda: cols + 2)
    try:
        render.tool_summary(
            theme.get("fool"), view=view, ok=ok, elapsed=elapsed
        )
    finally:
        render._console = prev_console
        render.set_width_hook(prev_hook)
    return buf.getvalue()


DIFF = {
    "kind": "diff",
    "path": "src/yvsai/app.py",
    "adds": 2,
    "dels": 1,
    "lines": [
        (" ", "if temp_c is not None:"),
        ("-", "old"),
        ("+", "new"),
        ("+", "more"),
    ],
}
MATCHES = {
    "kind": "matches",
    "total": 3,
    "files": [
        ("ui/theme.py", 84, "def temp_style"),
        ("app.py", 418, "tcls = t.temp_style"),
    ],
}
EXIT = {
    "kind": "exit",
    "code": 1,
    "lines": 41,
    "tail": ["E   AssertionError", "FAILED tests/test_keymap.py"],
}
COUNT = {
    "kind": "count",
    "summary": "13 files · 4 dirs",
    "short": "13 files",
    "items": ["builtin.py", "fetch.py", "jobs.py"],
}


class TheSummaryAnswersTheQuestion(unittest.TestCase):
    def test_a_diff_says_what_changed(self):
        # The diffstat, which is what a diff raises.
        out = paint(100, DIFF)
        self.assertIn("+2", out)
        self.assertIn("−1", out)

    def test_matches_say_how_many_and_where(self):
        out = paint(100, MATCHES)
        self.assertIn("3", out)
        self.assertIn("2 files", out)

    def test_a_command_says_its_exit_code(self):
        # Not the first line of stdout, which for a failure is the
        # least useful part of it.
        self.assertIn("exit 1", paint(100, EXIT))

    def test_a_failure_shows_the_tail_not_the_head(self):
        out = paint(100, EXIT)
        self.assertIn("FAILED tests/test_keymap.py", out)

    def test_a_count_says_its_total(self):
        self.assertIn("13 files", paint(100, COUNT))


class ItFitsEveryWidth(unittest.TestCase):
    def test_no_line_runs_past_the_edge(self):
        for view in (DIFF, MATCHES, EXIT, COUNT):
            for cols in (60, 80, 100, 140):
                for line in paint(cols, view).splitlines():
                    with self.subTest(kind=view["kind"], cols=cols):
                        self.assertLessEqual(len(line), cols)

    def test_the_diffstat_survives_a_narrow_window(self):
        # It is the entire point of that row; everything else may go
        # first.
        out = paint(60, DIFF)
        self.assertIn("+2", out)
        self.assertIn("−1", out)


class TheFallback(unittest.TestCase):
    """The migration property: unknown or absent means today's rendering."""

    def test_no_view_draws_nothing_new(self):
        self.assertEqual(paint(100, None), "")

    def test_an_unknown_kind_draws_nothing_new(self):
        self.assertEqual(paint(100, {"kind": "invented", "x": 1}), "")

    def test_a_malformed_view_does_not_raise(self):
        for bad in ({}, {"kind": "diff"}, {"kind": "exit"}, {"kind": "count"}):
            with self.subTest(view=bad):
                paint(100, bad)


if __name__ == "__main__":
    unittest.main()


class ToolBlockPrefersTheView(unittest.TestCase):
    """The wiring."""

    def block(self, cols: int, view, result="raw first line\nraw second"):
        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=cols, force_terminal=False)
        render.set_width_hook(lambda: cols + 2)
        try:
            render.tool_block(
                "Update",
                "src/yvsai/app.py",
                result,
                theme.get("fool"),
                elapsed="0.3s",
                header_printed=True,
                view=view,
            )
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        return buf.getvalue()

    def test_with_a_view_it_draws_the_view(self):
        out = self.block(100, DIFF)
        self.assertIn("+2", out)
        self.assertIn("−1", out)

    def test_with_a_view_it_does_not_also_draw_the_raw_text(self):
        # Both would be the same result stated twice, in two formats.
        out = self.block(100, DIFF)
        self.assertNotIn("raw first line", out)

    def test_without_a_view_nothing_changes(self):
        out = self.block(100, None)
        self.assertIn("raw first line", out)

    def test_an_unknown_kind_falls_back_to_the_raw_text(self):
        out = self.block(100, {"kind": "invented"})
        self.assertIn("raw first line", out)


class ATruncatedBodySaysSo(unittest.TestCase):
    """Every kind sliced at its cap with nothing marking it."""

    def body(self, view, cols: int = 100) -> str:
        return paint(cols, view)

    def test_a_long_match_list_says_how_many_it_dropped(self):
        view = {
            "kind": "matches",
            "total": 10,
            "files": [(f"pkg/mod{i}.py", i, "hit") for i in range(10)],
        }
        out = self.body(view)
        self.assertIn("more", out)
        self.assertIn("4", out, "the marker does not say how many")

    def test_a_long_tail_says_what_came_before_it(self):
        # bash's view() already keeps only the last six; `lines` is the
        # true count, so the marker is arithmetic rather than a second
        # slice.
        view = {
            "kind": "exit",
            "code": 1,
            "lines": 42,
            "tail": [f"line {i}" for i in range(36, 42)],
        }
        out = self.body(view)
        self.assertIn("36", out)
        self.assertIn("earlier", out)

    def test_a_long_diff_says_what_it_cut(self):
        view = {
            "kind": "diff",
            "path": "a.py",
            "adds": 20,
            "dels": 0,
            "lines": [("+", f"line {i}") for i in range(20)],
        }
        self.assertIn("more", self.body(view))

    def test_a_long_listing_says_what_it_cut(self):
        view = {
            "kind": "count",
            "summary": "127 files",
            "short": "127 files",
            "items": [f"mod{i}.py" for i in range(10)],
        }
        self.assertIn("more", self.body(view))

    def test_a_body_that_fits_says_nothing(self):
        # The control, and the one that matters most: a marker on a
        # complete body is a lie in the other direction.
        whole_exit = dict(EXIT, lines=len(EXIT["tail"]))
        for view in (DIFF, MATCHES, whole_exit, COUNT):
            with self.subTest(kind=view["kind"]):
                self.assertNotIn("\u2026 ", self.body(view))

    def test_a_tail_that_is_the_whole_output_says_nothing(self):
        view = {
            "kind": "exit",
            "code": 0,
            "lines": 3,
            "tail": ["a", "b", "c"],
        }
        self.assertNotIn("\u2026 ", self.body(view))

    def test_the_marker_never_runs_past_the_edge(self):
        view = {
            "kind": "matches",
            "total": 400,
            "files": [
                (f"a/very/long/path/to/module_number_{i}.py", i, "x" * 80)
                for i in range(400)
            ],
        }
        for cols in (40, 60, 80, 120):
            with self.subTest(cols=cols):
                for line in self.body(view, cols).splitlines():
                    self.assertLessEqual(len(line), cols)


class AnOpenResultSaysItOnce(unittest.TestCase):
    """The summary was on screen twice, one row apart."""

    def block(self, kind: str, summary: str, lines: list[str]):
        from yvsai.ui.screen import Block

        return Block(kind=kind, lines=lines, summary=summary)

    def test_an_open_result_does_not_restate_its_own_first_line(self):
        b = self.block(
            "result", "  ✓ exit 0 · 50 lines ⋯", ["  ⤷ ✓ exit 0 · 50 lines"]
        )
        b.collapsed = False
        drawn = b.render()
        self.assertEqual(drawn.count("exit 0 · 50 lines"), 1)

    def test_a_folded_result_still_has_its_summary(self):
        # The control. The header is the entire block when it is
        # folded; dropping it there would leave a result with nothing
        # on screen.
        b = self.block(
            "result", "  ✓ exit 0 · 50 lines ⋯", ["  ⤷ ✓ exit 0 · 50 lines"]
        )
        self.assertIn("exit 0", b.render())

    def test_an_open_reasoning_block_keeps_its_label(self):
        # Its header is the only place the duration and token count are
        # written; the content says nothing of the kind.
        b = self.block(
            "reasoning", "  ✵ thought 12.4s · ~980 tok", ["the ramp is mixed"]
        )
        b.collapsed = False
        drawn = b.render()
        self.assertIn("thought 12.4s", drawn)
        self.assertIn("the ramp is mixed", drawn)

    def test_an_open_output_block_keeps_its_label(self):
        b = self.block("output", "  7 more lines", ["line one", "line two"])
        b.collapsed = False
        self.assertIn("7 more lines", b.render())


class SomeResultsKeepTheirBody(unittest.TestCase):
    """^O has to have something to open."""

    def setUp(self):
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 82)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.addCleanup(self.restore)

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def draw(self, view, result: str):
        t = theme.get("fool")
        render.tool_start("X", "arg", t)
        render.tool_block(
            "X",
            "arg",
            result,
            t,
            ok=True,
            elapsed="0.1s",
            header_printed=True,
            view=view,
        )

    def kinds(self):
        return [b.kind for b in self.tr.blocks.values()]

    def test_a_body_worth_keeping_becomes_something_ctrl_o_opens(self):
        page = "\n".join(f"paragraph {i}" for i in range(60))
        self.draw(
            {
                "kind": "text",
                "summary": "200 · 12 kB",
                "short": "200",
                "items": [],
                "keep_body": True,
            },
            page,
        )
        self.assertIn("output", self.kinds())

    def test_it_starts_folded(self):
        # The summary is the answer. The body is there for the moment
        # you want it, not in front of you by default.
        self.draw(
            {
                "kind": "text",
                "summary": "200",
                "short": "200",
                "items": [],
                "keep_body": True,
            },
            "a\nb\nc",
        )
        b = next(b for b in self.tr.blocks.values() if b.kind == "output")
        self.assertTrue(b.collapsed)
        self.assertIn("a", "\n".join(b.lines))

    def test_a_tool_that_did_not_ask_keeps_nothing(self):
        self.draw(
            {
                "kind": "count",
                "summary": "1-400 of 1744",
                "short": "1-400 of 1744",
                "items": [],
            },
            "\n".join(f"line {i}" for i in range(400)),
        )
        self.assertNotIn("output", self.kinds())

    def test_an_empty_body_keeps_nothing(self):
        self.draw(
            {
                "kind": "text",
                "summary": "204",
                "short": "204",
                "items": [],
                "keep_body": True,
            },
            "",
        )
        self.assertNotIn("output", self.kinds())


class NoRowRestatesItsHead(unittest.TestCase):
    """The head names the argument."""

    def row(self, view, subject: str = "") -> str:
        return paint(100, view).splitlines()[0]

    def test_a_diff_row_does_not_repeat_the_path(self):
        view = dict(DIFF, path="src/yvsai/ui/render.py")
        self.assertNotIn("src/yvsai/ui/render.py", self.row(view))
        self.assertIn("+2", self.row(view))

    def test_a_batch_row_still_gets_its_subject(self):
        # The control. Inside a batch the head says "Read 3 calls" and
        # the row is the only place the path can be, so removing the
        # fallback must not remove that.
        import io

        buf = io.StringIO()
        prev_console, prev_hook = render.console(), render._width_hook
        render._console = Console(file=buf, width=100, force_terminal=False)
        render.set_width_hook(lambda: 102)
        try:
            render.tool_summary(
                theme.get("fool"),
                view=DIFF,
                ok=True,
                elapsed="0.1s",
                subject="src/yvsai/ui/theme.py",
            )
        finally:
            render._console = prev_console
            render.set_width_hook(prev_hook)
        self.assertIn("src/yvsai/ui/theme.py", buf.getvalue())
