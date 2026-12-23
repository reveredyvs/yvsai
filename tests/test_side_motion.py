"""The side column's motion, on a held clock."""

from __future__ import annotations

import time
import unittest

from yvsai.core.session_files import FileChange
from yvsai.ui import sidebar, sidemotion, theme


def _snap(files=0, adds=0, pct_used=10_000, unasked=0, todo="a"):
    rows = [
        FileChange(f"/w/f{i}.py", "you", 0, 1, 0, "") for i in range(files)
    ]
    return sidebar.Snapshot(
        todos=[sidebar.Todo("pending", todo)],
        files=(rows, files, adds, 0) if files else None,
        window=sidebar.WindowFacts(used=pct_used, window=100_000),
        unasked=sidebar.Unasked(total=unasked) if unasked else None,
    )


class TheBursts(unittest.TestCase):
    def setUp(self):
        self.m = sidemotion.Motion()
        self.t0 = 1000.0
        self.m.observe(_snap(), self.t0, set())

    def test_the_first_look_moves_nothing(self):
        m = sidemotion.Motion()
        m.observe(_snap(files=3, adds=9), 5.0, set())
        self.assertIsNone(m.next_due(5.0))

    def test_a_new_file_row_glints_then_stops(self):
        self.m.observe(_snap(files=1, adds=1), self.t0 + 1, set())
        fx = self.m.frame(self.t0 + 1.2)
        self.assertIn(("files", "file:/w/f0.py"), fx.glint)
        fx = self.m.frame(self.t0 + 1 + sidemotion.GLINT_S + 0.01)
        self.assertEqual(fx.glint, {})

    def test_the_window_bar_slides(self):
        self.m.observe(_snap(pct_used=20_000), self.t0 + 1, set())
        a = self.m.frame(self.t0 + 1.0).bars["window"]
        b = self.m.frame(self.t0 + 1 + sidemotion.SLIDE_S / 2).bars["window"]
        c = self.m.frame(self.t0 + 1 + sidemotion.SLIDE_S + 0.01).bars[
            "window"
        ]
        self.assertAlmostEqual(a, 0.10, places=2)
        self.assertTrue(0.10 < b < 0.20, b)
        self.assertAlmostEqual(c, 0.20, places=2)

    def test_a_count_that_grew_says_by_how_much_for_three_seconds(self):
        self.m.observe(_snap(files=2, adds=8), self.t0 + 1, set())
        fx = self.m.frame(self.t0 + 2)
        self.assertEqual(fx.deltas.get("adds"), "+8")
        self.assertEqual(fx.deltas.get("files"), "+2")
        self.assertEqual(
            self.m.frame(self.t0 + 1 + sidemotion.DELTA_S + 0.1).deltas, {}
        )

    def test_a_folded_section_that_changed_has_a_dot_until_looked_at(self):
        self.m.observe(_snap(todo="b"), self.t0 + 1, {"todo"})
        self.assertIn("todo", self.m.frame(self.t0 + 9).unseen)
        self.m.seen("todo")
        self.assertNotIn("todo", self.m.frame(self.t0 + 9).unseen)

    def test_an_open_section_that_changed_has_no_dot(self):
        self.m.observe(_snap(todo="b"), self.t0 + 1, set())
        self.assertEqual(self.m.frame(self.t0 + 2).unseen, set())

    def test_it_ends(self):
        self.m.observe(
            _snap(files=1, adds=1, pct_used=30_000), self.t0 + 1, set()
        )
        self.assertEqual(self.m.next_due(self.t0 + 1), sidemotion.FRAME_S)
        late = self.t0 + 1 + sidemotion.GLINT_S + 0.1
        due = self.m.next_due(late)
        self.assertAlmostEqual(
            due, 1 + sidemotion.DELTA_S - (late - self.t0), 2
        )
        self.assertIsNone(
            self.m.next_due(self.t0 + 1 + sidemotion.DELTA_S + 1)
        )

    def test_a_new_step_rises(self):
        self.m.steps(["c1"], self.t0)
        self.m.steps(["c1", "c2"], self.t0 + 1)
        self.assertLess(self.m.frame(self.t0 + 1).rise["c2"], 1.0)
        self.assertNotIn(
            "c2", self.m.frame(self.t0 + 1 + sidemotion.RISE_S + 0.01).rise
        )
        self.assertNotIn("c1", self.m.frame(self.t0 + 1).rise)


class Off(unittest.TestCase):
    def test_off_draws_the_end_state_and_asks_for_nothing(self):
        m = sidemotion.Motion(on=lambda: False)
        m.observe(_snap(), 1.0, set())
        m.observe(
            _snap(files=1, adds=5, pct_used=50_000, todo="x"), 2.0, {"todo"}
        )
        fx = m.frame(2.01)
        self.assertEqual((fx.glint, fx.deltas, fx.rise), ({}, {}, {}))
        self.assertAlmostEqual(fx.bars["window"], 0.5)
        self.assertIn("todo", fx.unseen)
        self.assertIsNone(m.next_due(2.01))


class OnTheColumn(unittest.TestCase):
    """Drawn and scheduled by the column: frames only while it moves."""

    def setUp(self):
        class Sc:
            theme = theme.get("fool", "night")
            slots = {"over": []}

            def width(self):
                return 140

            def invalidate(self):
                pass

        self.later = []
        self.side = sidebar.Sidebar()
        self.side.screen = Sc()
        self.side._later_fn = lambda d, fn: self.later.append((d, fn))
        self.side.motion = sidemotion.Motion(on=lambda: True)
        self.side.show(_snap())

    def text(self):
        rows = self.side.lines(40, 40, time.time())
        return "\n".join("".join(t for _s, t in r) for r in rows)

    def test_a_delta_is_drawn_beside_its_head_and_a_frame_is_asked_for(self):
        self.side.show(_snap(files=2, adds=8))
        # The head says "2 · +8 −0" of itself; the tag is the files'.
        head = self.text().split("Files")[1].splitlines()[0]
        self.assertIn("+2", head)
        self.assertTrue(self.later)

    def test_off_there_is_no_tag(self):
        self.side.motion = sidemotion.Motion(on=lambda: False)
        self.side.show(_snap())
        self.side.show(_snap(files=2, adds=8))
        self.assertNotIn("+2", self.text().split("Files")[1].splitlines()[0])
        self.assertEqual(self.later, [])

    def test_the_dot_on_a_folded_head(self):
        self.side.folded.add("todo")
        self.side.show(_snap(todo="changed"))
        head = next(ln for ln in self.text().splitlines() if "Todo" in ln)
        self.assertIn("•", head)

    def test_the_cursor_landing_on_a_section_clears_its_dot(self):
        self.side.folded.add("todo")
        self.side.show(_snap(todo="changed"))
        self.side.focused = True
        self.side.cursor = ("todo", "")
        self.text()
        self.assertNotIn("todo", self.side.motion.frame(time.time()).unseen)

    def bar(self, now):
        rows = self.side.lines(40, 40, now)
        text = ["".join(t for _s, t in r) for r in rows]
        i = next(k for k, ln in enumerate(text) if "Window" in ln)
        return text[i + 1]

    def test_the_window_bar_eases_in_eighths(self):
        self.side.show(_snap(pct_used=20_000))
        t = time.time()
        first, last = self.bar(t), self.bar(t + 1)
        self.assertLess(first.count("█"), last.count("█"))
        # 20% of the bar's cells, a part-cell in eighths where it
        # falls.
        n = 40 - 1 - 5
        self.assertEqual(last.count("█"), int(n * 0.2))
        mid = self.bar(t + sidemotion.SLIDE_S / 3)
        self.assertTrue(any(c in mid for c in "▏▎▍▌▋▊▉") or mid != first)

    def test_a_working_head_shimmers(self):
        snap = _snap()
        snap.agents = [sidebar.Agent("scout", "working", id="a1")]
        self.side.show(snap)
        plain = self.side.lines(40, 40, time.time())
        self.side.screen.roles = type(
            "R", (), {"real": theme.get("fool", "night")}
        )()
        lit = self.side.lines(40, 40, time.time())

        def head(rows):
            return next(
                r for r in rows if "Agents" in "".join(t for _s, t in r)
            )

        self.assertIn("1 working", "".join(t for _s, t in head(lit)))
        self.assertNotEqual(head(plain), head(lit))

    def test_nothing_moving_asks_for_nothing(self):
        self.later.clear()
        self.side.show(_snap())
        self.assertEqual(self.later, [])


class ARisingStep(unittest.TestCase):
    """A call that arrives in the watch view fades in from muted."""

    def test_the_watch_tells_motion_its_calls(self):
        from yvsai.core.agentboard import Call
        from yvsai.ui import sidewatch

        class Side:
            motion = sidemotion.Motion(on=lambda: True)
            snap = sidebar.Snapshot()

            def _theme(self):
                return theme.get("fool", "night")

            def _invalidate(self):
                pass

            def _pad(self, t, r, width, mine=False):
                return r

        side = Side()
        w = sidewatch.Watch(side, "agent:a1")
        mk = lambda i: Call("read_file", "x.py", ok=True, id=i)  # noqa: E731
        w.calls = [mk("c1")]
        side.motion.steps(["c1"], 100.0)
        w.lines(60, 30, 100.0)
        w.calls = [mk("c1"), mk("c2")]
        side.motion.steps(["c1", "c2"], 101.0)
        t = theme.get("fool", "night")
        rows = w.lines(60, 30, 101.0)
        c2 = [r for r in rows if any("x.py" in x for _s, x in r)][-1]
        self.assertTrue(all(s == t.muted for s, x in c2 if x.strip()), c2)
        rows = w.lines(60, 30, 101.0 + sidemotion.RISE_S + 0.01)
        c2 = [r for r in rows if any("x.py" in x for _s, x in r)][-1]
        self.assertFalse(all(s == t.muted for s, x in c2 if x.strip()))


if __name__ == "__main__":
    unittest.main()
