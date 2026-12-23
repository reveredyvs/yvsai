"""A mermaid flowchart in an answer is drawn in box-drawing characters."""

from __future__ import annotations

import io
import re
import time
import unittest

from tests import SLACK
from yvsai.ui import caps, diagram, render, theme

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
T = theme.get(theme.DEFAULT)


def draw(src: str, width: int = 100) -> list[str]:
    return diagram.layout(src, width).plain()


def text(src: str, width: int = 100) -> str:
    return "\n".join(draw(src, width))


class TopDown(unittest.TestCase):
    def test_a_chain_is_stacked_with_arrows_between(self):
        rows = draw("graph TD\n  A[claim a name] --> B[write the row]")
        joined = "\n".join(rows)
        self.assertIn("claim a name", joined)
        self.assertIn("write the row", joined)
        a = next(i for i, r in enumerate(rows) if "claim a name" in r)
        b = next(i for i, r in enumerate(rows) if "write the row" in r)
        self.assertGreater(b, a)
        self.assertTrue(any("▼" in r for r in rows[a:b]))
        self.assertTrue(any("┬" in r for r in rows[a:b]))

    def test_a_branch_puts_both_children_on_one_row(self):
        rows = draw("flowchart TD\n A --> B\n A --> C")
        row_b = next(i for i, r in enumerate(rows) if "│ B │" in r)
        self.assertIn("│ C │", rows[row_b])
        self.assertEqual(sum(r.count("▼") for r in rows), 2)

    def test_an_edge_label_is_beside_its_edge(self):
        joined = text("graph TD\n A -->|exists| B\n A -- free --> C")
        self.assertIn("exists", joined)
        self.assertIn("free", joined)

    def test_an_edge_that_skips_a_layer_goes_round(self):
        rows = draw("graph TD\n A --> B\n B --> C\n A --> C")
        joined = "\n".join(rows)
        for name in ("│ A │", "│ B │", "│ C │"):
            self.assertEqual(joined.count(name), 1)

    def test_shapes(self):
        joined = text("graph TD\n A(round) --> B{ok?}\n B --> C[plain]")
        self.assertIn("╭", joined)
        self.assertIn("< ok? >", joined)
        self.assertIn("┌", joined)

    def test_a_line_with_no_head_has_no_arrow(self):
        rows = draw("graph TD\n A --- B")
        self.assertFalse(any("▼" in r for r in rows))
        self.assertTrue(any("┴" in r for r in rows))

    def test_a_long_label_wraps_inside_its_box(self):
        rows = draw(
            "graph TD\n A[take the next letter's star from the list] --> B"
        )
        self.assertTrue(all(render.visible_len(r) <= 100 for r in rows))
        self.assertIn("take the next", "\n".join(rows))

    def test_quoted_labels_and_line_breaks(self):
        joined = text('graph TD\n A["one; two"] --> B["top<br/>bottom"]')
        self.assertIn("one; two", joined)
        self.assertIn("top", joined)
        self.assertIn("bottom", joined)


class LeftRight(unittest.TestCase):
    def test_a_chain_is_one_row_of_boxes(self):
        rows = draw("graph LR\n A[claim] --> B[O_EXCL create] --> C[write]")
        mid = next(r for r in rows if "claim" in r)
        self.assertIn("O_EXCL create", mid)
        self.assertIn("write", mid)
        self.assertEqual(mid.count("▶"), 2)

    def test_a_fan_out_stacks_the_children(self):
        rows = draw("graph LR\n A --> B\n A --> C")
        b = next(i for i, r in enumerate(rows) if "│ B │" in r)
        c = next(i for i, r in enumerate(rows) if "│ C │" in r)
        self.assertNotEqual(b, c)

    def test_labels(self):
        joined = text("graph LR\n A -->|exists| B\n A -->|free| C")
        self.assertIn("exists", joined)
        self.assertIn("free", joined)


class EveryRowMeasures(unittest.TestCase):
    def test_rows_are_one_width_and_fit(self):
        for src in (
            "graph TD\n A --> B\n A --> C\n B --> D\n C --> D",
            "graph LR\n A --> B --> C\n A --> C",
            "graph TD\n 名前[名前を取る] --> 行[行を書く]",
        ):
            with self.subTest(src=src):
                d = diagram.layout(src, 80)
                rows = d.plain()
                self.assertEqual(
                    len({render.visible_len(r) for r in rows}), 1, rows
                )
                for r in d.rows(T):
                    self.assertLessEqual(render.visible_len(r), 80)
                    codes = _ANSI.findall(r)
                    if codes:
                        self.assertEqual(codes[-1], render.RESET, repr(r))

    def test_a_combining_mark_takes_no_cell(self):
        """`put` gave every character a cell, so a label holding combining
        marks pushed its box's right edge out by one cell per mark (the render
        review of the merged stages)."""
        from rich.cells import cell_len

        rows = draw("graph TD\n A[cafe\u0301 de\u0301ja\u0300] --> B[x]", 80)
        self.assertEqual(len({cell_len(r) for r in rows}), 1, rows)
        self.assertIn("cafe\u0301", "\n".join(rows))

    def test_a_label_carries_no_control_characters(self):
        rows = diagram.layout(
            "graph TD\n A[bad\x1b[31mred\x07] --> B", 80
        ).plain()
        joined = "\n".join(rows)
        self.assertNotIn("\x1b", joined)
        self.assertNotIn("\x07", joined)

    def test_the_ascii_fallback_is_ascii(self):
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        d = diagram.layout("graph TD\n A(a) --> B{b}\n A --- C", 80)
        for r in d.rows(T):
            plain = _ANSI.sub("", r)
            self.assertTrue(all(ord(c) < 128 for c in plain), plain)


class WhatIsNotDrawn(unittest.TestCase):
    def reason(self, src: str, width: int = 100) -> str:
        with self.assertRaises(diagram.NotDrawn) as cm:
            diagram.layout(src, width)
        return str(cm.exception)

    def test_more_cycles_than_are_searched_for(self):
        src = "graph TD\n" + "\n".join(
            f" N{i} --> N{i + 1}\n N{i + 1} -->|back {i}| N0"
            for i in range(diagram.MAX_BACK + 1)
        )
        self.assertIn("too many cycles", self.reason(src, 400))

    def test_a_subgraph(self):
        src = "graph TD\n subgraph one\n A --> B\n end"
        self.assertIn("subgraph", self.reason(src))

    def test_and(self):
        self.assertIn("&", self.reason("graph TD\n A & B --> C"))

    def test_another_kind_of_diagram(self):
        self.reason("sequenceDiagram\n A->>B: hi")
        why = self.reason("\x1b[31mpie\n A")
        self.assertNotIn("\x1b", why)

    def test_labelled_edges_that_meet(self):
        for src in (
            "graph TD\n A -->|yes| C\n B -->|no| C",
            "graph LR\n A -->|yes| C\n B --> C",
        ):
            with self.subTest(src=src):
                self.assertIn("meet", self.reason(src))

    def test_a_decision_with_two_labelled_ways_is_still_drawn(self):
        joined = text("graph TD\n A{ok?} -->|yes| B\n A -->|no| C")
        self.assertIn("yes", joined)
        self.assertIn("no", joined)

    def test_a_long_header_is_not_read(self):
        t0 = time.perf_counter()
        self.reason("graph" + " " * 20000 + "x\n A --> B")
        self.reason("flowchart TD" + " " * 20000 + ";x\n A --> B")
        self.assertLess(time.perf_counter() - t0, 0.2 * SLACK)

    def test_a_line_too_long_is_not_read(self):
        src = "graph TD\n A --" + " " * 5000 + "x"
        t0 = time.perf_counter()
        self.assertIn("long", self.reason(src))
        self.assertLess(time.perf_counter() - t0, 0.5 * SLACK)

    def test_another_direction(self):
        self.assertIn("RL", self.reason("graph RL\n A --> B"))

    def test_too_wide_for_the_window(self):
        src = "graph LR\n" + "\n".join(
            f" N{i}[a fairly long label {i}] --> N{i + 1}[another long one {i}]"
            for i in range(6)
        )
        self.assertIn("wide", self.reason(src, 60))

    def test_too_many_nodes(self):
        src = "graph TD\n" + "\n".join(
            f" A{i} --> A{i + 1}" for i in range(90)
        )
        self.assertIn("many", self.reason(src))

    def test_nothing_in_it(self):
        self.reason("graph TD\n")

    def test_a_large_dag_finishes_quickly(self):
        import random

        rnd = random.Random(3)
        lines = ["graph TD"]
        for i in range(1, 40):
            for _ in range(2):
                lines.append(f" N{rnd.randrange(i)} --> N{i}")
        t0 = time.perf_counter()
        try:
            diagram.layout("\n".join(lines), 400)
        except diagram.NotDrawn:
            pass
        self.assertLess(time.perf_counter() - t0, 1.0)


class APatternCannotHoldTheScreen(unittest.TestCase):
    """The length checks bound the input, not the pattern."""

    def test_runs_of_spaces_between_nodes_finish_quickly(self):
        lines = ["graph TD"] + [
            f"N{k} --{' ' * 380}N{k + 1}" for k in range(49)
        ]
        src = "\n".join(lines)
        self.assertLessEqual(len(src), diagram.MAX_SOURCE)
        t0 = time.thread_time()
        try:
            diagram.layout(src, 400)
        except diagram.NotDrawn:
            pass
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_a_long_run_before_the_label_finishes_quickly(self):
        t0 = time.thread_time()
        for gap in (" " * 390, " " * 190 + "x" + " " * 190):
            try:
                diagram.layout(f"graph TD\nA --{gap}B", 400)
            except diagram.NotDrawn:
                pass
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_a_text_label_is_still_read(self):
        """The control: the label between `--` and the arrow."""
        out = "\n".join(draw("graph TD\n A --  go on   --> B", 80))
        self.assertIn("go on", out)


class InTheStream(unittest.TestCase):
    def render(self, md: str, cols: int = 80) -> list[str]:
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: cols + 2)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        sw = render.StreamWriter(T, at_line_start=True)
        for ch in md:
            sw.feed(ch)
        sw.finish()
        return [_ANSI.sub("", ln) for ln in buf.getvalue().splitlines()]

    def test_a_mermaid_block_is_drawn_under_its_cap(self):
        out = self.render("```mermaid\ngraph TD\n A[one] --> B[two]\n```\n")
        joined = "\n".join(out)
        self.assertIn("diagram", out[0])
        self.assertIn("│ one │", joined)
        self.assertIn("▼", joined)
        self.assertNotIn("-->", joined)

    def test_what_cannot_be_drawn_is_the_code_with_the_reason(self):
        out = self.render(
            "```mermaid\ngraph TD\n subgraph one\n A --> B\n end\n```\n"
        )
        self.assertIn("not drawn", out[0])
        self.assertIn("subgraph", out[0])
        self.assertIn("A --> B", "\n".join(out))

    def test_a_fence_never_closed_is_its_code(self):
        out = self.render("```mermaid\ngraph TD\n A[one] --> B[two]\n")
        joined = "\n".join(out)
        self.assertIn("A[one] --> B[two]", joined)
        self.assertNotIn("│ one │", joined)

    def test_the_cap_is_as_wide_as_the_drawing(self):
        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: 102)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        render.code_block("graph TD\n A --> B\n", "mermaid", T)
        rows = [r for r in buf.getvalue().splitlines() if r.strip()]
        widths = [render.visible_len(r) for r in rows]
        self.assertLess(max(widths), 60)
        self.assertEqual(widths[0], widths[-1])


class InASidePanel(unittest.TestCase):
    """A /qq answer is drawn into a panel's rows, not the transcript's sink,
    which a turn may be streaming into at the same moment."""

    def test_the_drawings_are_in_the_rows_and_nothing_is_written(self):
        sink = io.StringIO()
        render.set_sink(sink)
        self.addCleanup(render.set_sink, io.StringIO())
        md = (
            "so:\n\n$$\n\\frac{a+b}{2}\n$$\n\n"
            "```mermaid\ngraph TD\n A[one] --> B[two]\n```\n\n"
            "```chart\nread: 3\nwrite: 9\n```\n"
            "```mermaid\ngraph TD\n subgraph one\n B --> A\n end\n```\n"
        )
        rows = render.markdown_rows(md, T, 60)
        plain = "\n".join(_ANSI.sub("", r) for r in rows)
        self.assertEqual(sink.getvalue(), "")
        self.assertIn("math", plain)
        self.assertIn("─────", plain)
        self.assertIn("│ one │", plain)
        self.assertIn("█", plain)
        # The subgraph is not drawn: its code is, as before.
        self.assertIn("B --> A", plain)
        for r in rows:
            self.assertLessEqual(render.visible_len(r), 60)

    def test_ascii_leaves_display_math_as_written(self):
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        rows = render.markdown_rows("$$\n\\frac{a}{b}\n$$\n", T, 60)
        plain = "\n".join(_ANSI.sub("", r) for r in rows)
        self.assertIn("\\frac{a}{b}", plain)


if __name__ == "__main__":
    unittest.main()
