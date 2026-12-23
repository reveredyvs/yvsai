"""The Workflows section as a phase track."""

from __future__ import annotations

import types
import unittest

from yvsai.ui import render, sidebar, theme

NOW = 1_800_000_000.0


def agent(label, state, phase=""):
    return sidebar.FlowAgent(label, state, phase=phase)


def multistep(**kw):
    base = dict(
        name="scout-machine-multistep",
        state="running",
        phase="Verify",
        phases=["Scan", "Verify", "Report"],
        seen=["Scan", "Verify"],
        started=NOW - 28,
        agents=[
            agent("verify hardware", "working", "Verify"),
            agent("verify software", "working", "Verify"),
            agent("verify files", "starting", "Verify"),
        ],
    )
    base.update(kw)
    return sidebar.Flow(**base)


def single(**kw):
    base = dict(
        name="scout-machine",
        state="running",
        started=NOW - 12,
        agents=[
            agent("cpu", "working"),
            agent("disk", "idle"),
            agent("net", "finished"),
        ],
    )
    base.update(kw)
    return sidebar.Flow(**base)


def finished(state="done", took=28):
    return sidebar.Flow(
        "scout-machine", state, started=NOW - 100, ended=NOW - 100 + took
    )


class _Drawn(unittest.TestCase):
    def setUp(self):
        self.t = theme.get("fool", "night")
        self.side = sidebar.Sidebar()
        self.side.screen = types.SimpleNamespace(
            theme=self.t, invalidate=lambda: None
        )

    def lines(self, flows, width):
        self.side.show(sidebar.Snapshot(flows=list(flows)))
        return self.side.lines(width, 40, now=NOW)

    def drawn(self, flows, width) -> list[str]:
        """The section's rows, the rail off, trailing blanks off."""
        out = []
        for line in self.lines(flows, width):
            text = "".join(x for _s, x in line)
            self.assertEqual(render.visible_len(text), width, text)
            out.append(text[1:].rstrip())
        while out and not out[-1]:
            out.pop()
        while out and not out[0]:
            out.pop(0)
        return out


class AMultiStepRun(_Drawn):
    def test_at_forty(self):
        self.assertEqual(
            self.drawn([multistep(), finished()], 40),
            [
                " ⇶ Workflows  1 running",
                "   scout-machine-multistep  28s",
                "   Scan ✓ › Verify ◍ › Report ○",
                "     ◍ hardware  ◍ software  ○ files",
                "   ⧫ scout-machine  done · 28s",
            ],
        )

    def test_at_thirty_one_the_name_is_cropped_beside_its_time(self):
        rows = self.drawn([multistep()], 31)
        self.assertEqual(
            rows,
            [
                " ⇶ Workflows  1 running",
                "   scout-machine-multist…  28s",
                "   … › Verify ◍ › Report ○",
                "     ◍ hardware  ◍ software",
                "     ○ files",
            ],
        )

    def test_the_current_phase_is_the_accent_and_the_rest_muted(self):
        lines = self.lines([multistep()], 40)
        track = next(
            ln for ln in lines if "Scan" in "".join(x for _s, x in ln)
        )
        style = {x: s for s, x in track if x.strip()}
        self.assertEqual(style["Verify"], self.t.accent)
        self.assertEqual(style["Scan"], self.t.muted)
        self.assertEqual(style["Report"], self.t.muted)

    def test_only_the_current_phases_agents_are_listed(self):
        f = multistep(
            agents=[
                agent("scan disks", "finished", "Scan"),
                agent("verify hardware", "working", "Verify"),
            ]
        )
        flat = "\n".join(self.drawn([f], 40))
        self.assertIn("◍ hardware", flat)
        self.assertNotIn("disks", flat)

    def test_a_leading_word_shared_with_the_phase_is_dropped(self):
        f = multistep(
            agents=[
                agent("review: security", "working", "Verify"),
                agent("Verify F2", "working", "Verify"),
                agent("verify", "working", "Verify"),
                agent("check verify", "working", "Verify"),
            ]
        )
        rows = self.drawn([f], 40)
        flat = "\n".join(rows)
        self.assertIn("◍ F2", flat)
        self.assertIn("◍ verify", flat)
        self.assertIn("check verify", flat)
        self.assertIn("review: security", flat)

    def test_a_phase_nobody_declared_is_the_current_one(self):
        f = multistep(
            phase="Retry",
            phases=["Scan", "Report"],
            seen=["Scan", "Retry"],
            agents=[
                agent("scan disks", "finished", "Scan"),
                agent("retry disks", "working", "Retry"),
            ],
        )
        rows = self.drawn([f], 40)
        self.assertIn("   Scan ✓ › Retry ◍ › Report ○", rows)
        self.assertIn("     ◍ disks", rows)
        self.assertEqual(len(rows), 4, rows)

    def test_before_the_first_phase_every_phase_is_to_come(self):
        f = multistep(phase="", seen=[], agents=[])
        rows = self.drawn([f], 40)
        self.assertIn("   Scan ○ › Verify ○ › Report ○", rows)

    def test_the_last_phase_has_every_other_passed(self):
        f = multistep(phase="Report", seen=["Scan", "Verify", "Report"])
        self.assertIn("   Scan ✓ › Verify ✓ › Report ◍", self.drawn([f], 40))


class AnElidedTrack(_Drawn):
    phases = ["Plan", "Search", "Gaps", "Merge", "Verify", "Write"]

    def run_in(self, phase):
        at = self.phases.index(phase)
        return multistep(
            name="deep-research",
            phase=phase,
            phases=self.phases,
            seen=self.phases[: at + 1],
            agents=[],
        )

    def track(self, phase, width):
        rows = self.drawn([self.run_in(phase)], width)
        return rows[2]

    def test_the_current_phase_and_its_neighbours_are_kept(self):
        self.assertEqual(
            self.track("Merge", 40), "   … › Gaps ✓ › Merge ◍ › Verify ○ › …"
        )

    def test_where_both_do_not_fit_the_next_one_is_kept(self):
        self.assertEqual(
            self.track("Merge", 31), "   … › Merge ◍ › Verify ○ › …"
        )

    def test_no_name_is_ever_cut(self):
        marks = {"✓", "◍", "○", "…", "›"}
        for p in self.phases:
            for w in (31, 40):
                row = self.track(p, w)
                for word in row.split():
                    if word not in marks:
                        self.assertIn(word, self.phases, (p, w, row))

    def test_at_the_start_and_the_end(self):
        self.assertEqual(self.track("Plan", 31), "   Plan ◍ › Search ○ › …")
        self.assertEqual(self.track("Write", 31), "   … › Verify ✓ › Write ◍")


class ASingleStepRun(_Drawn):
    def test_at_forty(self):
        self.assertEqual(
            self.drawn([single()], 40),
            [
                " ⇶ Workflows  1 running",
                "   scout-machine  12s",
                "     ◍ cpu  ◍ disk  ⧫ net",
            ],
        )

    def test_at_thirty_one(self):
        self.assertEqual(
            self.drawn([single()], 31),
            [
                " ⇶ Workflows  1 running",
                "   scout-machine  12s",
                "     ◍ cpu  ◍ disk  ⧫ net",
            ],
        )

    def test_one_declared_phase_draws_no_track(self):
        f = single(phase="Check", phases=["Check"], seen=["Check"])
        rows = self.drawn([f], 40)
        self.assertNotIn("Check", "\n".join(rows))
        self.assertEqual(len(rows), 3)


class AFinishedRun(_Drawn):
    def test_done_is_one_line(self):
        for w in (31, 40):
            self.assertEqual(
                self.drawn([finished()], w),
                [" ⇶ Workflows", "   ⧫ scout-machine  done · 28s"],
            )

    def test_failed_is_one_line(self):
        self.assertEqual(
            self.drawn([finished("failed", 40)], 40),
            [" ⇶ Workflows", "   ✗ scout-machine  failed · 40s"],
        )
        # At 31 the name gives way, never how it ended.
        self.assertEqual(
            self.drawn([finished("failed", 40)], 31),
            [" ⇶ Workflows", "   ✗ scout-mach…  failed · 40s"],
        )

    def test_a_long_name_is_cropped_and_its_state_kept(self):
        f = sidebar.Flow("x" * 60, "stopped", started=NOW - 10, ended=NOW - 5)
        row = self.drawn([f], 31)[1]
        self.assertTrue(row.endswith("…  stopped · 5s"), row)


class MoreAgentsThanFit(_Drawn):
    def test_two_rows_then_a_count(self):
        f = single(
            agents=[agent(f"part{i}", "working") for i in range(12)],
        )
        rows = self.drawn([f], 31)
        cells = rows[2:]
        self.assertEqual(len(cells), 2, rows)
        self.assertEqual(cells[0], "     ◍ part0  ◍ part1  ◍ part2")
        self.assertTrue(cells[1].endswith("+7"), cells[1])
        shown = sum(r.count("part") for r in cells)
        self.assertEqual(shown + 7, 12)

    def test_unread_agents_join_the_count(self):
        f = single(agents=[agent("cpu", "working")], more=5)
        rows = self.drawn([f], 40)
        self.assertEqual(rows[2], "     ◍ cpu  +5")

    def test_a_label_wider_than_the_row_is_cropped(self):
        f = single(agents=[agent("界" * 30, "working")])
        rows = self.drawn([f], 31)
        self.assertTrue(rows[2].startswith("     ◍ 界"), rows[2])
        self.assertTrue(rows[2].endswith("…"), rows[2])

    def test_each_state_has_its_mark(self):
        f = single(
            agents=[
                agent("a", "starting"),
                agent("b", "working"),
                agent("c", "finished"),
                agent("d", "waiting"),
                agent("e", "failed"),
                agent("f", "died"),
                agent("g", "unknown"),
            ]
        )
        flat = " ".join(self.drawn([f], 40)[2:])
        for want in ("○ a", "◍ b", "⧫ c", "⧫ d", "✗ e", "✗ f", "○ g"):
            self.assertIn(want, flat)


class TheStripStaysACount(_Drawn):
    def test_under_the_full_width_it_is_a_mark_and_a_count(self):
        self.side.show(sidebar.Snapshot(flows=[multistep(), single()]))
        rows = [
            "".join(x for _s, x in ln).rstrip()
            for ln in self.side.lines(sidebar.STRIP_W, 10, now=NOW)
        ]
        self.assertIn("┆ ⇶ 2", rows)


class TheGlyphsFallBack(unittest.TestCase):
    def test_every_mark_the_section_draws_has_an_ascii_form(self):
        from yvsai.ui import caps

        known = {u for u, _a in caps.MARKS.values()}
        for g in ("⇶", "◍", "○", "✓", "⧫", "✗", "›", "…"):
            self.assertIn(g, known, g)


class TheTrack(unittest.TestCase):
    """`sidebar.track`: one answer to the track, for the snapshot (which agents
    to read) and the frame (what to draw)."""

    def test_declared_order_and_kinds(self):
        self.assertEqual(
            sidebar.track(["A", "B", "C"], ["A", "B"], "B"),
            [("A", "done"), ("B", "now"), ("C", "next")],
        )

    def test_an_undeclared_phase_goes_after_the_last_declared_reached(self):
        self.assertEqual(
            sidebar.track(["A", "B"], ["X"], "X"),
            [("X", "now"), ("A", "next"), ("B", "next")],
        )
        self.assertEqual(
            sidebar.track(["A", "B"], ["A", "X"], "X"),
            [("A", "done"), ("X", "now"), ("B", "next")],
        )

    def test_no_phases_no_track(self):
        self.assertEqual(sidebar.track([], [], ""), [])
        self.assertEqual(sidebar.track([], [], "X"), [("X", "now")])


if __name__ == "__main__":
    unittest.main()
