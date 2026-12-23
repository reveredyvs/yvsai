"""A flowchart with a cycle is drawn, every edge read off the grid."""

from __future__ import annotations

import io
import random
import re
import time
import unittest
from unittest import mock
from dataclasses import dataclass, field

from rich.cells import cell_len

from tests import SLACK
from yvsai.ui import caps, diagram, render, theme

T = theme.get(theme.DEFAULT)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

REV = """flowchart LR
    U[User message] --> A[Agent: alpha-antares]
    A -->|needs info| T[Tools: read, grep, bash]
    T -->|result| A
    A -->|hard choice| V[Advisor]
    V -->|advice| A
    A --> R[Reply to user]
"""

U_, D_, L_, R_ = 1, 2, 4, 8
BITS = {
    "│": U_ | D_,
    "─": L_ | R_,
    "┌": D_ | R_,
    "┐": D_ | L_,
    "└": U_ | R_,
    "┘": U_ | L_,
    "├": U_ | D_ | R_,
    "┤": U_ | D_ | L_,
    "┬": D_ | L_ | R_,
    "┴": U_ | L_ | R_,
    "┼": U_ | D_ | L_ | R_,
    "╭": D_ | R_,
    "╮": D_ | L_,
    "╰": U_ | R_,
    "╯": U_ | L_,
}
ARROWS = {"▶": (1, 0), "◀": (-1, 0), "▼": (0, 1), "▲": (0, -1)}
STEP = {U_: (0, -1), D_: (0, 1), L_: (-1, 0), R_: (1, 0)}


def facing(dx: int, dy: int) -> int:
    return {(1, 0): L_, (-1, 0): R_, (0, 1): U_, (0, -1): D_}[(dx, dy)]


def screen(md: str, cols: int) -> list[str]:
    """`md` streamed as an answer at a terminal `cols` wide, plain."""
    buf = io.StringIO()
    render.set_sink(buf)
    render.set_width_hook(lambda: cols)
    try:
        sw = render.StreamWriter(T, at_line_start=True)
        for ch in md:
            sw.feed(ch)
        sw.finish()
    finally:
        render.set_width_hook(None)
        render.set_sink(io.StringIO())
    return [_ANSI.sub("", ln) for ln in buf.getvalue().splitlines()]


def fence(src: str) -> str:
    return "```mermaid\n" + src.strip("\n") + "\n```\n"


@dataclass
class Box:
    x0: int
    y0: int
    x1: int
    y1: int
    label: str


@dataclass
class Line:
    """What one arrowhead's line joins."""

    into: str  # the box the arrowhead points into
    boxes: set = field(default_factory=set)
    labels: list = field(default_factory=list)  # written on the line
    cells: set = field(default_factory=set)
    last_run: set = field(default_factory=set)  # straight run at the head


def cells(row: str) -> str:
    """`row` with one character a cell: a wide one followed by a NUL for its
    second cell, a combining mark kept with the letter before it dropped, so a
    column is a column whatever is written left of it."""
    out = []
    for ch in row:
        n = cell_len(ch)
        if n == 0:
            continue
        out.append(ch)
        if n == 2:
            out.append("\0")
    return "".join(out)


class Grid:
    def __init__(self, rows: list[str]):
        rows = [cells(r) for r in rows]
        w = max((len(r) for r in rows), default=0)
        self.rows = [r.ljust(w) for r in rows]
        self.w, self.h = w, len(rows)
        self.boxes: list[Box] = []
        self.border: dict[tuple[int, int], int] = {}
        self._find_boxes()

    def at(self, x: int, y: int) -> str:
        if 0 <= y < self.h and 0 <= x < self.w:
            return self.rows[y][x]
        return " "

    def _find_boxes(self) -> None:
        for y in range(self.h):
            for x in range(self.w):
                if self.at(x, y) not in "┌╭":
                    continue
                x1 = x + 1
                while self.at(x1, y) in "─┴┼":
                    x1 += 1
                if self.at(x1, y) not in "┐╮":
                    continue
                y1 = y + 1
                while self.at(x, y1) in "│┤├<" and self.at(x1, y1) in "│├┤>":
                    y1 += 1
                if self.at(x, y1) not in "└╰" or self.at(x1, y1) not in "┘╯":
                    continue
                if any(self.at(c, y1) not in "─┬┼" for c in range(x + 1, x1)):
                    continue
                words = []
                for r in range(y + 1, y1):
                    s = self.rows[r][x + 1 : x1].replace("\0", "").strip()
                    if s:
                        words.append(s)
                b = Box(x, y, x1, y1, " ".join(" ".join(words).split()))
                k = len(self.boxes)
                self.boxes.append(b)
                for c in range(x, x1 + 1):
                    self.border[(c, y)] = self.border[(c, y1)] = k
                for r in range(y, y1 + 1):
                    self.border[(x, r)] = self.border[(x1, r)] = k

    def label_of(self, k: int) -> str:
        return self.boxes[k].label

    def inside(self, x: int, y: int) -> bool:
        return any(b.x0 < x < b.x1 and b.y0 < y < b.y1 for b in self.boxes)

    def arrows(self):
        for y in range(self.h):
            for x in range(self.w):
                ch = self.at(x, y)
                if ch in ARROWS and not self.inside(x, y):
                    yield x, y, ARROWS[ch]

    def walk(self, x: int, y: int, d: tuple[int, int]) -> Line:
        """Everything the line ending in the arrowhead at (x, y) joins."""
        dx, dy = d
        k = self.border.get((x + dx, y + dy))
        line = Line(into="" if k is None else self.label_of(k))
        if k is not None:
            line.boxes.add(line.into)
        line.cells.add((x, y))
        # The line reaches an arrowhead from behind it, or from the
        # side: whichever neighbour holds a line that faces it.
        todo = []
        for mx, my in ((-dx, -dy), (dy, dx), (-dy, -dx)):
            bits = BITS.get(self.at(x + mx, y + my), 0)
            if bits & facing(mx, my):
                todo.append(((x, y), (mx, my)))
        # The run at the head: straight back from the arrowhead to the
        # first corner or junction.
        for _, (mx, my) in todo[:1]:
            cx, cy = x + mx, y + my
            while BITS.get(self.at(cx, cy)) in (U_ | D_, L_ | R_):
                line.last_run.add((cx, cy))
                cx, cy = cx + mx, cy + my
            line.last_run.add((cx, cy))
        seen = set()
        while todo:
            (px, py), (mx, my) = todo.pop()
            if ((px, py), (mx, my)) in seen:
                continue
            seen.add(((px, py), (mx, my)))
            nx, ny = px + mx, py + my
            if (nx, ny) in self.border:
                line.boxes.add(self.label_of(self.border[(nx, ny)]))
                continue
            ch = self.at(nx, ny)
            if ch in ARROWS:
                if ARROWS[ch] == (mx, my):
                    k = self.border.get((nx + mx, ny + my))
                    if k is not None:
                        line.boxes.add(self.label_of(k))
                line.cells.add((nx, ny))
                continue
            bits = BITS.get(ch)
            if bits is None:
                if my == 0 and ch == " ":
                    got = self._label_on_line(nx, ny, mx)
                    if got:
                        text, ex = got
                        line.labels.append(text)
                        todo.append(((ex - mx, ny), (mx, my)))
                continue
            line.cells.add((nx, ny))
            if not bits & facing(mx, my):
                straight = U_ | D_ if my == 0 else L_ | R_
                if bits == straight:
                    # A crossing: the other line goes on;
                    # so does this.
                    todo.append(((nx, ny), (mx, my)))
                continue
            for bit, step in STEP.items():
                if bits & bit and bit != facing(mx, my):
                    todo.append(((nx, ny), step))
        return line

    def _label_on_line(self, x: int, y: int, mx: int):
        """` words ` written on a horizontal line, and the cell after it where
        the line goes on, or None."""
        text, c = "", x
        for _ in range(40):
            ch = self.at(c, y)
            bits = BITS.get(ch)
            if bits is not None:
                if bits & facing(mx, 0) and text.strip():
                    if text[0] == " " and text[-1] == " ":
                        word = text.strip() if mx > 0 else text[::-1].strip()
                        return word, c
                return None
            if ch in ARROWS or (c, y) in self.border:
                return None
            text += ch
            c += mx
        return None

    def lines(self) -> list[Line]:
        return [self.walk(x, y, d) for x, y, d in self.arrows()]

    def find(self, text: str) -> list[tuple[int, int]]:
        out = []
        for y, row in enumerate(self.rows):
            i = row.find(text)
            while i >= 0:
                out.append((i, y))
                i = row.find(text, i + 1)
        return out


def near(cells, x0: int, y0: int, n: int) -> bool:
    """A label at (x0, y0), n cells long, beside one of `cells`."""
    return any(
        x0 - 2 <= cx <= x0 + n + 1 and y0 - 1 <= cy <= y0 + 1
        for cx, cy in cells
    )


class Reader(unittest.TestCase):
    """The reader is what every other test here leans on, so it is held to
    drawings whose reading is known."""

    def test_it_reads_a_drawn_chain(self):
        g = Grid(
            diagram.layout("graph LR\n A[one] -->|go| B[two]", 80).plain()
        )
        self.assertEqual(sorted(b.label for b in g.boxes), ["one", "two"])
        (line,) = g.lines()
        self.assertEqual(line.into, "two")
        self.assertEqual(line.boxes, {"one", "two"})

    def test_it_reads_a_label_written_on_its_line(self):
        g = Grid(
            [
                "┌───┐            ┌───┐",
                "│ a ├─── word ──▶│ b │",
                "└───┘            └───┘",
            ]
        )
        (line,) = g.lines()
        self.assertEqual(line.boxes, {"a", "b"})
        self.assertEqual(line.labels, ["word"])

    def test_it_reads_over_a_crossing_and_not_into_it(self):
        g = Grid(
            [
                "        ┌───┐",
                "        │ c │",
                "        └─┬─┘",
                "┌───┐     │     ┌───┐",
                "│ a ├─────│────▶│ b │",
                "└───┘     │     └───┘",
                "          ▼",
                "        ┌───┐",
                "        │ d │",
                "        └───┘",
            ]
        )
        by_into = {ln.into: ln for ln in g.lines()}
        self.assertEqual(by_into["b"].boxes, {"a", "b"})
        self.assertEqual(by_into["d"].boxes, {"c", "d"})


class Checks:
    """What every drawing of a cyclic graph is held to."""

    def assert_drawn(self, rows: list[str]) -> Grid:
        text = "\n".join(rows)
        self.assertIn("diagram", rows[0], text)
        self.assertNotIn("not drawn", text)
        return Grid(rows)

    def assert_no_line_in_a_box(self, g: Grid) -> None:
        for b in g.boxes:
            for y in range(b.y0 + 1, b.y1):
                for x in range(b.x0 + 1, b.x1):
                    ch = g.at(x, y)
                    self.assertFalse(
                        ch in BITS or ch in ARROWS,
                        f"{ch!r} inside {b.label!r}\n" + "\n".join(g.rows),
                    )

    def assert_edge(self, g, lines, src, dst, label="", private=False):
        into = [ln for ln in lines if ln.into == dst and src in ln.boxes]
        self.assertTrue(
            into, f"no arrow from {src!r} into {dst!r}\n" + "\n".join(g.rows)
        )
        if private:
            self.assertEqual(
                [ln.boxes for ln in into][:1],
                [{src, dst}],
                "\n".join(g.rows),
            )
        if not label:
            return
        (where,) = g.find(label) or [None]
        self.assertIsNotNone(where, label)
        x, y = where
        line = into[0]
        on = label in line.labels
        beside = near(
            line.last_run if not private else line.cells, x, y, len(label)
        )
        self.assertTrue(
            on or beside,
            f"{label!r} is not on or beside {src}→{dst}\n" + "\n".join(g.rows),
        )


class RevsGraph(Checks, unittest.TestCase):
    NODES = {
        "User message",
        "Agent: alpha-antares",
        "Tools: read, grep, bash",
        "Advisor",
        "Reply to user",
    }

    def check(self, cols: int) -> None:
        rows = screen(fence(REV), cols)
        for r in rows:
            self.assertLessEqual(render.visible_len(r), cols - 2, r)
        g = self.assert_drawn(rows)
        labels = sorted(b.label for b in g.boxes)
        self.assertEqual(labels, sorted(self.NODES), "\n".join(rows))
        self.assert_no_line_in_a_box(g)
        lines = g.lines()
        user, agent = "User message", "Agent: alpha-antares"
        tools, adv, reply = (
            "Tools: read, grep, bash",
            "Advisor",
            "Reply to user",
        )
        self.assert_edge(g, lines, user, agent)
        self.assert_edge(g, lines, agent, tools, "needs info")
        self.assert_edge(g, lines, tools, agent, "result", private=True)
        self.assert_edge(g, lines, agent, adv, "hard choice")
        self.assert_edge(g, lines, adv, agent, "advice", private=True)
        self.assert_edge(g, lines, agent, reply)
        heads = {}
        for ln in lines:
            heads[ln.into] = heads.get(ln.into, 0) + 1
        self.assertEqual(
            heads,
            {agent: 3, tools: 1, adv: 1, reply: 1},
            "\n".join(rows),
        )
        for word in ("needs info", "result", "hard choice", "advice"):
            self.assertEqual(len(g.find(word)), 1, word)

    def test_at_eighty_columns(self):
        self.check(80)

    def test_at_a_hundred_and_twenty_columns(self):
        self.check(120)

    def test_at_every_width_it_fits(self):
        """The terminal's rail takes cells the hook here does not."""
        narrow = screen(fence(REV), 70)
        self.assertTrue(any("│  User   │" in r for r in narrow), narrow)
        for cols in range(70, 131):
            with self.subTest(cols=cols):
                self.check(cols)
        self.assertIn("not drawn: too wide", "\n".join(screen(fence(REV), 69)))

    def test_at_a_hundred_and_twenty_the_words_are_not_squeezed(self):
        rows = screen(fence(REV), 120)
        self.assertTrue(any("Agent: alpha-antares" in r for r in rows))


class ALoopOnOneNode(Checks, unittest.TestCase):
    def test_top_down(self):
        src = "graph TD\n A[retry] -->|again| A\n A --> B[done]"
        for cols in (60, 100):
            with self.subTest(cols=cols):
                g = self.assert_drawn(screen(fence(src), cols))
                self.assert_no_line_in_a_box(g)
                lines = g.lines()
                self.assert_edge(g, lines, "retry", "retry", "again")
                (loop,) = [ln for ln in lines if ln.into == "retry"]
                self.assertEqual(loop.boxes, {"retry"})
                self.assert_edge(g, lines, "retry", "done")

    def test_left_to_right(self):
        src = "graph LR\n A[poll] -->|not yet| A\n A --> B[ready]"
        g = self.assert_drawn(screen(fence(src), 80))
        self.assert_no_line_in_a_box(g)
        lines = g.lines()
        (loop,) = [ln for ln in lines if ln.into == "poll"]
        self.assertEqual(loop.boxes, {"poll"})
        self.assert_edge(g, lines, "poll", "poll", "not yet")
        self.assert_edge(g, lines, "poll", "ready")


class TwoLoopsOnOneNode(Checks, unittest.TestCase):
    def test_both_words_on_one_loop_and_every_row_one_width(self):
        src = (
            "graph LR\n N0[名前] -->|結果| N0\n N0 -->|yes| N0\n N0 --> N1[x]"
        )
        d = diagram.layout(src, 80)
        self.assertEqual(len({cell_len(r) for r in d.plain()}), 1, d.plain())
        g = Grid(d.plain())
        (loop,) = [ln for ln in g.lines() if ln.into == "名前"]
        self.assertEqual(loop.boxes, {"名前"})
        self.assertIn("結果 / yes", "\n".join(d.plain()))


class AThreeCycleTopDown(Checks, unittest.TestCase):
    def test_every_edge_and_the_way_back(self):
        src = (
            "graph TD\n A[plan] --> B[act]\n B --> C[check]\n"
            " C -->|not done| A\n C --> D[report]"
        )
        for cols in (60, 100):
            with self.subTest(cols=cols):
                g = self.assert_drawn(screen(fence(src), cols))
                self.assertEqual(
                    sorted(b.label for b in g.boxes),
                    ["act", "check", "plan", "report"],
                )
                self.assert_no_line_in_a_box(g)
                lines = g.lines()
                self.assert_edge(g, lines, "plan", "act")
                self.assert_edge(g, lines, "act", "check")
                self.assert_edge(g, lines, "check", "report")
                self.assert_edge(
                    g, lines, "check", "plan", "not done", private=True
                )
                heads = sorted(ln.into for ln in lines)
                self.assertEqual(heads, ["act", "check", "plan", "report"])


class ATwoNodeLoop(Checks, unittest.TestCase):
    def test_unlabelled_it_is_one_lane_with_two_heads(self):
        """`A --> B` and `B --> A`, nothing else on either: the module's own
        `<-->` drawing, one line and an arrowhead at each end."""
        g = self.assert_drawn(
            screen(fence("graph LR\n A[ping] --> B[pong]\n B --> A"), 80)
        )
        lines = g.lines()
        self.assertEqual(sorted(ln.into for ln in lines), ["ping", "pong"])
        a, b = lines
        self.assertEqual(a.cells | a.last_run, b.cells | b.last_run)

    def test_a_shared_lane_points_into_a_box_narrower_than_its_layer(self):
        """`<-->`'s tail arrowhead sits at its layer's edge, so on a box
        narrower than its layer it pointed at a line; the lanes this program
        shares put it against the box."""
        for d in ("LR", "TD"):
            with self.subTest(direction=d):
                src = (
                    f"graph {d}\n W[a much longer name] --> X[x]\n"
                    " P[p] --> Q[q]\n Q --> P"
                )
                g = self.assert_drawn(screen(fence(src), 80))
                lines = g.lines()
                self.assertTrue(all(ln.into for ln in lines), g.rows)
                self.assertEqual(
                    sorted(ln.into for ln in lines), ["p", "q", "x"]
                )

    def test_labelled_each_way_is_its_own_line(self):
        g = self.assert_drawn(
            screen(
                fence(
                    "graph LR\n A[ask] -->|query| B[answer]\n B -->|reply| A"
                ),
                80,
            )
        )
        self.assert_no_line_in_a_box(g)
        lines = g.lines()
        self.assert_edge(g, lines, "ask", "answer", "query")
        self.assert_edge(g, lines, "answer", "ask", "reply", private=True)


class TheAsciiFallback(unittest.TestCase):
    def test_a_cycle_is_ascii_too(self):
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        d = diagram.layout(REV, 120)
        for r in d.rows(T):
            plain = _ANSI.sub("", r)
            self.assertTrue(all(ord(c) < 128 for c in plain), plain)


class ACyclicGraphIsAsBefore(unittest.TestCase):
    """The control: nothing a graph without a cycle draws has moved."""

    def test_the_drawings_are_byte_for_byte_the_same(self):
        for src, want in GOLDEN.items():
            with self.subTest(src=src):
                self.assertEqual(diagram.layout(src, 100).plain(), want)


GOLDEN: dict[str, list[str]] = {
    "graph TD\n A{ok?} -->|yes| B\n A -->|no| C": [
        "   ┌─────┐    ",
        "   < ok? >    ",
        "   └──┬──┘    ",
        "      │       ",
        "  ┌───┴───┐   ",
        "  │ yes   │ no",
        "  ▼       ▼   ",
        "┌───┐   ┌───┐ ",
        "│ B │   │ C │ ",
        "└───┘   └───┘ ",
    ],
    "graph TD\n A --> B\n B --> C\n A --> C": [
        "  ┌───┐ ",
        "  │ A │ ",
        "  └─┬─┘ ",
        "    │   ",
        "  ┌─┴──┐",
        "  ▼    │",
        "┌───┐  │",
        "│ B │  │",
        "└─┬─┘  │",
        "  │    │",
        "  └─┐  │",
        "    ├──┘",
        "    ▼   ",
        "  ┌───┐ ",
        "  │ C │ ",
        "  └───┘ ",
    ],
    "graph LR\n A -->|exists| B\n A -->|free| C": [
        "        exists  ┌───┐",
        "      ┌────────▶│ B │",
        "┌───┐ │         └───┘",
        "│ A ├─┤              ",
        "└───┘ │ free    ┌───┐",
        "      └────────▶│ C │",
        "                └───┘",
    ],
    "graph TD\n A <--> B\n B --> C": [
        "┌───┐",
        "│ A │",
        "└─┬─┘",
        "  ▲  ",
        "  │  ",
        "  ▼  ",
        "┌───┐",
        "│ B │",
        "└─┬─┘",
        "  │  ",
        "  ▼  ",
        "┌───┐",
        "│ C │",
        "└───┘",
    ],
    "graph LR\n A(round) --> B{ok?} --- C[plain]\n A -.-> C": [
        "              ┌─────┐               ",
        "╭───────╮ ┌──▶< ok? >─┐    ┌───────┐",
        "│ round ├─┤   └─────┘ └┬──▶┤ plain │",
        "╰───────╯ │            │   └───────┘",
        "          └────────────┘            ",
    ],
}


class ADenseCycleCannotHoldTheScreen(unittest.TestCase):
    """Return paths are searched for on the render thread."""

    def test_sixteen_ways_back_through_fifty_nine_nodes(self):
        rnd = random.Random(1)
        parent = {0: None}
        lines = ["graph LR"]
        for i in range(1, 59):
            parent[i] = rnd.randrange(i)
            lines.append(f" N{parent[i]} --> N{i}")
        for _ in range(diagram.MAX_BACK):
            a = rnd.randrange(1, 59)
            b = parent[a]
            for _ in range(rnd.randrange(3)):
                if parent[b] is not None:
                    b = parent[b]
            lines.append(f" N{a} --> N{b}")
        t0 = time.thread_time()
        with self.assertRaises(diagram.NotDrawn) as cm:
            diagram.layout("\n".join(lines), 400)
        self.assertLess(time.thread_time() - t0, 0.4 * SLACK)
        self.assertIn("too tangled", str(cm.exception))

    def test_a_narrower_try_spends_no_second_budget(self):
        """The ladder lays a graph out up to three times."""
        steps, real = [], diagram._search
        finish = diagram._finish
        tries = []

        def search(grid, starts, goals, dst, budget, avoid=()):
            before = budget[0]
            out = real(grid, starts, goals, dst, budget, avoid)
            steps.append(before - budget[0])
            return out

        def too_wide(g, canvas, max_width):
            tries.append(1)
            if len(tries) < len(diagram.LABEL_WIDTHS):
                raise diagram._TooWide("too wide")
            return finish(g, canvas, max_width)

        with (
            mock.patch.object(diagram, "_search", search),
            mock.patch.object(diagram, "SEARCH_BUDGET", 1500),
            mock.patch.object(diagram, "_finish", too_wide),
            self.assertRaises(diagram.NotDrawn),
        ):
            diagram.layout(REV, 200)
        self.assertGreaterEqual(len(tries), 1)
        self.assertLessEqual(sum(steps), 1500)


if __name__ == "__main__":
    unittest.main()
