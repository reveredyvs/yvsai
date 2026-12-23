"""The side column: what is true right now, beside the transcript."""

from __future__ import annotations

import asyncio
import io
import re
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import render, sidebar, theme
from yvsai.ui.screen import Screen, Transcript

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Grid(unittest.TestCase):
    """A real Screen at a chosen size, its layout drawn into a grid."""

    cols, rows = 140, 30

    def setUp(self):
        self.size = [self.cols, self.rows]
        out = io.StringIO()
        vt = Vt100_Output(
            out,
            lambda: Size(rows=self.size[1], columns=self.size[0]),
            term="xterm",
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
        )
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        # Installed the way the Repl installs it.
        render.set_width_hook(self.sc.body_width)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)

    def resize(self, cols: int) -> None:
        self.size[0] = cols
        self.sc._status_line()

    def grid(self) -> list[str]:
        cols, rows = self.size
        ps, mh = PScreen(), MouseHandlers()

        async def draw():
            with set_app(self.sc.app):
                self.sc.app.layout.container.write_to_screen(
                    ps, mh, WritePosition(0, 0, cols, rows), "", False, None
                )
                ps.draw_all_floats()

        asyncio.run(draw())
        return [
            "".join(ps.data_buffer[y][x].char for x in range(cols)).rstrip()
            for y in range(rows)
        ]

    def column(self, rows: list[str], width: int) -> list[str]:
        """The right-hand `width` cells of each row."""
        cols = self.size[0]
        return [r.ljust(cols)[cols - width :].rstrip() for r in rows]


class TheTranscriptIsDrawnAtItsOwnWidth(_Grid):
    """With the column up, a row printed now is the transcript's width, not the
    terminal's: a rail row one cell too wide is WRAPPED, and the result column
    drops onto a line of its own under the column."""

    def test_body_width_is_the_terminal_less_the_column(self):
        self.assertEqual(self.sc.body_width(), 140)  # nothing installed
        side = sidebar.Sidebar()
        side.attach(self.sc)
        w = side.width(140)
        self.assertGreater(w, 0)
        self.assertEqual(self.sc.body_width(), 140 - w)
        self.assertEqual(render.width(), 140 - w - 2)

    def test_hiding_the_column_redraws_the_band_at_the_new_width(self):
        from yvsai.ui import fog

        side = sidebar.Sidebar()
        side.attach(self.sc)
        self.sc._status_line()  # the first frame
        row = fog.Row("⧫", "Read", "/home/sam/yvsai/pyproject.toml", "1-12")
        idx = self.tr.mark()
        self.tr.write(
            render.fog_line(row, self.sc.theme, render.width()) + "\n"
        )
        self.tr.remember(idx, row)
        before = len(_ANSI.sub("", self.tr.lines[idx]))
        self.assertEqual(before, 140 - side.width(140) - 2)
        side.toggle(140)  # wide: full -> hidden
        self.sc._status_line()  # one frame, as a resize is noticed
        after = len(_ANSI.sub("", self.tr.lines[idx]))
        self.assertEqual(after, 138)

    def test_the_column_is_drawn_right_of_the_transcript(self):
        side = sidebar.Sidebar()
        side.attach(self.sc)
        self.tr.write("the transcript\n")
        rows = self.grid()
        self.assertTrue(rows[0].startswith("the transcript"), rows[0])
        w = side.width(140)
        edge = [r.ljust(140)[140 - w] for r in rows[:10]]
        self.assertEqual(set(edge), {"┆"}, edge)


def _snap(**kw) -> sidebar.Snapshot:
    now = time.time()
    base = dict(
        goal=sidebar.Goal("ship the side column", checks=3, passed=2),
        todos=[
            sidebar.Todo("done", "read the mockup"),
            sidebar.Todo("doing", "draw the column"),
            sidebar.Todo("pending", "toasts"),
        ],
        me="alpha-polaris",
        agents=[
            sidebar.Agent("code-sweep", "working", now - 125, 1),
            sidebar.Agent("leaf", "working", now - 30, 2),
            sidebar.Agent("docs-check", "waiting", now - 600, 1),
            sidebar.Agent("twig", "finished", now - 900, 2),
        ],
        fog=(48, 31_000, 64_000),
        jobs=[sidebar.Job("make test", now - 42)],
        servers=[
            sidebar.Server("context7", True),
            sidebar.Server("playwright", True),
            sidebar.Server("notes", False, "sign in"),
        ],
    )
    base.update(kw)
    return sidebar.Snapshot(**base)


class WhatTheColumnShows(_Grid):
    """Read off the grid, from a snapshot: the frame reads nothing else."""

    rows = 44  # room for every section; the short case has its own test

    def setUp(self):
        super().setUp()
        self.side = sidebar.Sidebar()
        self.side.attach(self.sc)
        self.w = self.side.width(self.cols)

    def shown(self, snap=None) -> list[str]:
        self.side.show(snap or _snap())
        return self.column(self.grid(), self.w)

    def test_every_section_in_the_mockups_order(self):
        col = "\n".join(self.shown())
        heads = ["Goal", "Todo", "Agents", "Window", "Kit", "Jobs"]
        at = [col.index(h) for h in heads]
        self.assertEqual(at, sorted(at), col)

    def test_a_watched_job_is_a_monitor_and_not_a_job(self):
        """Its own section, with what it waits for on a row of its own."""
        now = time.time()
        col = self.shown(
            _snap(
                jobs=[
                    sidebar.Job(
                        "npm run dev", now - 42, watching='until "ready"'
                    ),
                    sidebar.Job("make test", now - 9),
                ]
            )
        )
        text = "\n".join(col)
        self.assertIn("Monitors", text)
        self.assertLess(text.index("Monitors"), text.index("Jobs"))
        head = next(i for i, r in enumerate(col) if "Monitors" in r)
        self.assertIn("◉ npm run dev", col[head + 1])
        self.assertIn('until "ready"', col[head + 2])
        jobs = text[text.index("Jobs") :]
        self.assertIn("make test", jobs)
        self.assertNotIn("npm run dev", jobs)

    def test_a_monitor_is_shown_by_its_title_not_its_command(self):
        now = time.time()
        text = "\n".join(
            self.shown(
                _snap(
                    jobs=[
                        sidebar.Job(
                            "tail -n +1 -F ~/bench-6.log | grep RESULT",
                            now - 139,
                            watching='each "RESULT"',
                            title="Benchmark results",
                        )
                    ]
                )
            )
        )
        self.assertIn("◉ Benchmark results", text)
        self.assertNotIn("tail -n", text)
        self.assertIn('each "RESULT"', text)

    def test_and_a_job_by_the_step_that_started_it(self):
        now = time.time()
        text = "\n".join(
            self.shown(
                _snap(
                    jobs=[
                        sidebar.Job(
                            "cd ~/src && make -j8",
                            now - 9,
                            title="Build llama.cpp with CUDA",
                        )
                    ]
                )
            )
        )
        self.assertIn("Build llama.cpp with CUDA", text)
        self.assertNotIn("make -j8", text)

    def test_with_nothing_watched_there_is_no_such_section(self):
        self.assertNotIn("Monitors", "\n".join(self.shown()))

    def test_only_watched_jobs_leaves_no_jobs_section(self):
        now = time.time()
        text = "\n".join(
            self.shown(
                _snap(jobs=[sidebar.Job("npm run dev", now - 4, watching="x")])
            )
        )
        self.assertNotIn("Jobs", text)

    def test_the_snapshot_takes_the_watch_with_the_job(self):
        from yvsai.tools import jobs as J

        j = J.start("sleep 30")
        self.addCleanup(J.kill, j.id)
        J.set_watch(j.id, every=30)
        self.addCleanup(J.drop_watch, j.id)
        mine = [x for x in sidebar._jobs() if x.command == "sleep 30"]
        self.assertEqual(mine and mine[0].watching, "every 30s", mine)

    def test_the_goal_says_its_checks(self):
        col = "\n".join(self.shown())
        self.assertIn("ship the side column", col)
        self.assertIn("⬩⬩⬦ 2 of 3 checks", col)

    def test_unchecked_diamonds_are_not_lit(self):
        snap = _snap(goal=sidebar.Goal("g", checks=3, passed=None))
        col = "\n".join(self.shown(snap))
        self.assertIn("⬦⬦⬦ 3 checks", col)
        self.assertNotIn("⬩", col)

    def test_the_todo_counts_where_it_is(self):
        col = "\n".join(self.shown())
        self.assertIn("Todo  2 of 3", col)
        self.assertIn("▸ draw the column", col)

    def test_the_agent_tree_is_drawn_as_a_tree(self):
        rows = self.shown()
        names = ("alpha-polaris", "code-sweep", "leaf", "docs-check", "twig")
        tree = [r for r in rows if any(n in r for n in names)]
        self.assertEqual(len(tree), 5, tree)
        self.assertIn("alpha-polaris", tree[0])
        self.assertIn("you", tree[0])
        self.assertIn("├ code-sweep", tree[1])
        self.assertIn("2m05s", tree[1])
        # code-sweep has a sibling after it, so its line runs past
        # leaf.
        self.assertIn("│ └ leaf", tree[2])
        self.assertIn("└ docs-check", tree[3])
        self.assertIn("◌ waiting", tree[3])
        # docs-check is the last, so nothing hangs beside twig.
        self.assertIn("    └ twig", tree[4])
        self.assertNotIn("│", tree[4][1:])

    def test_collect_draws_a_grandchild_under_its_own_parent(self):
        from unittest import mock

        from yvsai.core import agents, roster

        def spec(i, parent):
            return agents.Spec(
                id=i, name=i, parent=parent, goal="g", created=time.time()
            )

        root = spec("root", None)
        family = [spec("a", "root"), spec("b", "root"), spec("a1", "a")]
        with (
            mock.patch.object(agents, "me", return_value=root),
            mock.patch.object(agents, "descendants", return_value=family),
            mock.patch.object(
                agents, "read_status", return_value={"state": "working"}
            ),
            mock.patch.object(roster, "mine", return_value=None),
        ):
            _me, kids = sidebar._agents()
        self.assertEqual(
            [(k.name, k.depth) for k in kids],
            [("a", 1), ("a1", 2), ("b", 1)],
        )

    def collect(self, states: dict, family: list):
        from unittest import mock

        from yvsai.core import agents, roster

        def spec(i, parent):
            return agents.Spec(
                id=i, name=i, parent=parent, goal="g", created=time.time()
            )

        root = spec("root", None)
        with (
            mock.patch.object(agents, "me", return_value=root),
            mock.patch.object(
                agents,
                "descendants",
                return_value=[spec(i, p) for i, p in family],
            ),
            mock.patch.object(
                agents,
                "read_status",
                side_effect=lambda i: {"state": states[i]},
            ),
            mock.patch.object(roster, "mine", return_value=None),
        ):
            return sidebar._agents()[1]

    def test_an_agent_that_has_ended_leaves_the_column(self):
        states = {
            "a": "killed",
            "b": "finished",
            "c": "died",
            "d": "failed",
            "e": "waiting",
            "f": "working",
        }
        kids = self.collect(states, [(i, "root") for i in states])
        self.assertEqual([k.name for k in kids], ["e", "f"])

    def test_an_ended_parent_stays_while_one_below_it_lives(self):
        # The tree hangs every agent under its own parent, so an ended
        # one stays as long as somebody under it is still there.
        states = {"a": "finished", "a1": "working", "b": "killed"}
        kids = self.collect(
            states, [("a", "root"), ("b", "root"), ("a1", "a")]
        )
        self.assertEqual(
            [(k.name, k.depth) for k in kids], [("a", 1), ("a1", 2)]
        )

    def test_a_tree_that_has_all_ended_draws_no_section(self):
        kids = self.collect({"a": "killed"}, [("a", "root")])
        self.assertEqual(kids, [])
        col = "\n".join(self.shown(_snap(agents=kids)))
        self.assertNotIn("Agents", col)

    def test_the_fog_says_how_full_and_draws_it(self):
        col = "\n".join(self.shown())
        self.assertIn("Window  31k of 64k", col)
        self.assertIn("█", col)

    def test_a_server_that_wants_signing_in_says_how(self):
        col = "\n".join(self.shown())
        self.assertIn("notes  sign in: /mcp login", col)
        self.assertIn("✓ context7", col)

    def test_an_empty_section_takes_no_rows(self):
        full = self.shown()
        none = self.shown(_snap(todos=[], jobs=[]))
        self.assertNotIn("Todo", "\n".join(none))
        self.assertNotIn("Jobs", "\n".join(none))
        used = lambda rows: sum(1 for r in rows if r.strip("┆ "))  # noqa: E731
        self.assertEqual(used(full) - used(none), 4 + 1 + 1)

    def test_nothing_known_is_an_empty_rail_and_never_an_error(self):
        rows = self.shown(sidebar.Snapshot())
        # The column stands beside the transcript and stops where the
        # composer begins, which is the whole terminal's width.
        mine = [r for r in rows if r.startswith("┆")]
        self.assertGreater(len(mine), self.rows // 2)
        self.assertTrue(all(r.strip() == "┆" for r in mine), mine)
        self.assertEqual(self.side.width(self.cols), self.w, "still there")

    def test_every_row_crops_in_cells(self):
        long = "漢字" * 40 + "\n\x1b[31m" + "x" * 80
        snap = _snap(
            goal=sidebar.Goal(long, checks=0),
            todos=[sidebar.Todo("doing", long)],
            jobs=[sidebar.Job(long, time.time())],
        )
        self.side.show(snap)
        width = self.w
        for line in self.side.lines(width, self.rows):
            cells = sum(render.visible_len(text) for _s, text in line)
            self.assertEqual(cells, width)
            for _s, text in line:
                self.assertNotIn("\x1b", text)
                self.assertNotIn("\n", text)

    def test_too_tall_a_list_says_what_it_held_back(self):
        todos = [sidebar.Todo("pending", f"step {n}") for n in range(40)]
        self.side.show(_snap(todos=todos))
        lines = self.side.lines(self.w, 20)
        self.assertEqual(len(lines), 20)
        text = "\n".join("".join(t for _s, t in ln) for ln in lines)
        self.assertRegex(text, r"\+\d+ more")
        self.assertIn("Kit", text, "the others keep their rows")


class ItHasAnAsciiForm(unittest.TestCase):
    """Every glyph the column and the toasts draw is in the fallback table, or
    `ascii on` would put a glyph the terminal cannot draw in the one place that
    is new."""

    def test_every_glyph_drawn_has_a_one_cell_ascii_form(self):
        from yvsai.ui import caps, toasts

        side = sidebar.Sidebar()
        t = theme.get("fool")

        class Sc:
            theme = t

            def width(self):
                return 140

            def body_width(self):
                return 100

        side.screen = Sc()
        drawn = ""
        side.show(_snap())
        for w in (40, sidebar.STRIP_W):
            for line in side.lines(w, 60):
                drawn += "".join(text for _s, text in line)
        tt = toasts.Toasts(later=lambda *a: None)
        tt.screen = Sc()
        for toast in (
            toasts.Toast("✓", "job finished", ["x"]),
            toasts.Toast("⌾", "bravo", ["x"], stays=True, peer="bravo"),
            toasts.Toast("✎", "page", ["x"]),
            toasts.Toast("◷", "run", ["x"]),
        ):
            for row in tt.rows(toast):
                drawn += "".join(text for _r, text in row)
        for word in ("make test", "draw the column", "ship the side column"):
            drawn = drawn.replace(word, "")
        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        left = {c for c in caps.asciify(drawn) if ord(c) >= 128}
        self.assertEqual(left, set(), sorted(left))


class TheStrip(_Grid):
    cols = 96

    def test_below_110_it_is_a_strip_of_marks_and_counts(self):
        side = sidebar.Sidebar()
        side.attach(self.sc)
        self.assertEqual(side.state(96), "strip")
        self.assertEqual(side.width(96), sidebar.STRIP_W)
        side.show(_snap())
        col = self.column(self.grid(), sidebar.STRIP_W)
        flat = "\n".join(col)
        self.assertIn("☰ 2", flat)  # two open todos
        self.assertIn("⧗ 1", flat)
        self.assertIn("⇄ !", flat)  # a server wants something
        for r in col:
            self.assertLessEqual(render.visible_len(r), sidebar.STRIP_W)


class TheKey(unittest.TestCase):
    r"""`c-\` moves through what fits; the width decides with no choice."""

    def test_the_width_decides_until_somebody_chooses(self):
        side = sidebar.Sidebar()
        self.assertEqual(side.state(140), "full")
        self.assertEqual(side.state(100), "strip")
        self.assertEqual(side.state(sidebar.STRIP_FLOOR - 1), "hidden")

    def test_wide_it_hides_the_column_and_shows_it_again(self):
        side = sidebar.Sidebar()
        self.assertEqual(side.toggle(140), "hidden")
        self.assertEqual(side.toggle(140), "full")

    def test_narrow_it_hides_the_strip_and_never_offers_the_column(self):
        # The full column below 110 would narrow the transcript under
        # the banner's baked width and wrap the box: seen at 96 under a
        # pty.
        side = sidebar.Sidebar()
        seen = [side.toggle(100) for _ in range(4)]
        self.assertEqual(seen, ["hidden", "strip", "hidden", "strip"])

    def test_below_the_floor_it_can_still_be_asked_for(self):
        side = sidebar.Sidebar()
        self.assertEqual(side.state(70), "hidden")
        self.assertEqual(side.toggle(70), "strip")
        self.assertEqual(side.toggle(70), "hidden")

    def test_shown_follows_the_window(self):
        side = sidebar.Sidebar()
        side.choice = "shown"
        self.assertEqual(side.state(140), "full")
        self.assertEqual(side.state(100), "strip")
        self.assertEqual(side.state(44), "hidden")  # 38 cells left: no
        side.choice = "hidden"
        self.assertEqual(side.state(200), "hidden")

    def test_the_column_waits_for_a_banner_it_would_cut_under(self):
        # Booted at 100 (the strip; the box baked 92 wide) and widened
        # to 115: the full column would leave 85, and the box would
        # wrap.
        side = sidebar.Sidebar()
        side.hold_for(92)
        self.assertEqual(side.state(115), "strip")
        self.assertEqual(side.state(134), "full")  # 134 - 40 - 2 = 92
        self.assertEqual(side.state(133), "strip")
        side.hold_for(0)  # the one-row banner follows any width
        self.assertEqual(side.state(115), "full")

    def test_the_full_column_leaves_the_banner_its_box(self):
        # Painted, not counted.
        import io

        from rich.console import Console

        from yvsai.ui import render, theme

        prev_console, prev_hook = render.console(), render._width_hook
        self.addCleanup(setattr, render, "_console", prev_console)
        self.addCleanup(render.set_width_hook, prev_hook)
        for cols in range(sidebar.FULL_AT, 200):
            with self.subTest(cols=cols):
                body = cols - sidebar.full_width(cols)
                buf = io.StringIO()
                render._console = Console(
                    file=buf, width=body - 2, force_terminal=False
                )
                render.set_width_hook(lambda b=body: b)
                render.banner(theme.get("fool"), subtitle="x", rows=[])
                out = buf.getvalue()
                for ln in render._WORDMARK:
                    self.assertIn(ln.rstrip(), out)

    def test_it_is_bound_and_declared(self):
        from yvsai.ui import keymap

        self.assertIn("^\\", [b.key for b in keymap.BINDINGS])


class TheSnapshotIsCollectedNotRead(unittest.TestCase):
    def test_collect_survives_a_program_with_nothing_in_it(self):
        class App:
            todo = None

            def _goal_scope(self):
                raise RuntimeError("no scope")

            def ctx_pct(self):
                return 12

            def ctx_used(self):
                return 1200

            def effective_ctx(self):
                return 32_000

        snap = sidebar.collect(App())
        self.assertIsNone(snap.goal)
        self.assertEqual(snap.fog, (12, 1200, 32_000))

    def test_the_diamonds_are_lit_by_this_goals_review_only(self):
        from unittest import mock

        from yvsai.store import goals

        class G:
            text = "ship it"
            checks = "run: make lint\nrun: make test\nfile: README.md"

        class App:
            def _goal_scope(self):
                return "s"

        review = {
            "state": "claimed",
            "text": "ship it",
            "lines": ["✓ run: make lint — ok", "✗ run: make test — exit 1"],
        }
        with (
            mock.patch.object(goals, "current", return_value=G()),
            mock.patch.object(goals, "review", return_value=review),
        ):
            g = sidebar._goal(App())
            self.assertEqual((g.checks, g.passed, g.state), (3, 1, "claimed"))
            review["text"] = "an older aim"
            g = sidebar._goal(App())
            self.assertEqual((g.passed, g.state), (None, ""))

    def test_a_frame_never_collects(self):
        from unittest import mock

        side = sidebar.Sidebar()
        side.show(_snap())
        with mock.patch.object(sidebar, "collect") as c:
            side.lines(30, 30)
            c.assert_not_called()

    def test_the_tick_refreshes_at_most_once_a_second(self):
        from unittest import mock

        side = sidebar.Sidebar()
        with mock.patch.object(sidebar, "collect", return_value=_snap()) as c:
            for _ in range(7):
                side.refresh(object(), throttle=True)
            self.assertEqual(c.call_count, 1)
            side.refresh(object())  # an event is never throttled
            self.assertEqual(c.call_count, 2)


class AtTheRealSeam(unittest.TestCase):
    r"""The real binary under a pty, a turn of two calls, then `c-\`: every row
    of the band ends where the transcript ends, before the key and after it."""

    @staticmethod
    def edge(row: str) -> int:
        return len(row.rstrip())

    def test_the_band_follows_the_column_away_and_back(self):
        import sys

        sys.path.insert(0, str(Path(__file__).parent))
        from pty_screen import HAVE_PYTE, Driver

        if not HAVE_PYTE:
            self.skipTest("pyte is not installed")
        cols = 140
        with Driver(cols=cols, rows=40) as d:
            frames = d.run(
                [
                    ("task", b"do the task\r", 8.0),
                    ("hidden", b"\x1c", 1.5),
                    ("shown", b"\x1c", 1.5),
                ]
            )
        w = sidebar.full_width(cols)

        def band(rows):
            heads = ("✵ Think", "⧫ Bash", "⧫ Read")
            return [r for r in rows if any(h in r for h in heads)]

        task = band(frames["task"])
        # A Think row for each of the feed's two thoughts, each above
        # its own call: four rows, both remembered.
        self.assertEqual(len(task), 4, frames["task"])
        for r in task:
            # The column's rail sits right of the row; the row
            # itself ends two cells short of the transcript's edge.
            self.assertEqual(r[cols - w], "┆", r)
            self.assertEqual(self.edge(r[: cols - w]), cols - w - 2, r)
        for r in band(frames["hidden"]):
            self.assertEqual(self.edge(r), cols - 2, r)
        for r in band(frames["shown"]):
            self.assertEqual(self.edge(r[: cols - w]), cols - w - 2, r)


if __name__ == "__main__":
    unittest.main()
