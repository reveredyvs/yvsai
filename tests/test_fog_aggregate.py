"""Consecutive calls of one tool collapse to one row."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TwentyOneCallsBecomeTwoRows(unittest.TestCase):
    def batch(self, oks, summaries=None):
        from yvsai.ui import fog

        b = fog.Batch(verb="bash", arg="make test")
        for i, ok in enumerate(oks):
            s = summaries[i] if summaries else ("exit 0" if ok else "exit 2")
            b.add(ok=ok, summary=s)
        return b

    def test_the_real_case(self):
        # 20 successes, 1 failure
        rows = self.batch([True] * 20 + [False]).rows()
        self.assertLessEqual(len(rows), 3, [r.result for r in rows])

    def test_the_failure_is_one_of_them(self):
        rows = self.batch([True] * 20 + [False]).rows()
        self.assertTrue(
            any("exit 2" in r.result for r in rows),
            "the one row worth reading was dropped",
        )

    def test_identical_successes_get_no_row_of_their_own(self):
        rows = self.batch([True] * 8).rows()
        self.assertEqual(len(rows), 1, [r.result for r in rows])

    def test_the_count_is_carried(self):
        rows = self.batch([True] * 8).rows()
        self.assertIn("8", rows[0].result)

    def test_a_single_call_is_not_dressed_up_as_a_batch(self):
        # The control.
        rows = self.batch([True]).rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].result, "exit 0")

    def test_distinct_failures_are_not_merged(self):
        # Four 404s under one host are one failure repeated; a 404 and
        # a 500 are two facts.
        b = self.batch(
            [False, False], summaries=["404 Not Found", "500 Server Error"]
        )
        text = " ".join(r.result for r in b.rows())
        self.assertIn("404", text)
        self.assertIn("500", text)

    def test_the_same_failure_repeated_is_counted_not_repeated(self):
        b = self.batch([False] * 4, summaries=["404 Not Found"] * 4)
        rows = [r for r in b.rows() if "404" in r.result]
        self.assertEqual(len(rows), 1, "one fact, said four times")
        self.assertIn("4", " ".join(r.result for r in b.rows()))

    def test_the_head_keeps_the_first_arguments_subject(self):
        # The head row is written before anyone knows a second call is
        # coming, so it carries the first call's argument.
        rows = self.batch([True] * 3).rows()
        self.assertEqual(rows[0].arg, "make test")

    def test_the_aggregate_is_not_recomputed_on_read(self):
        # The property that keeps a repaint cheap. rows() must be a
        # read.
        from yvsai.ui import fog

        b = fog.Batch(verb="bash", arg="x")
        for _ in range(50):
            b.add(ok=True, summary="exit 0")

        calls = []
        real = fog.Batch._recount

        def spy(self):
            calls.append(1)
            return real(self)

        fog.Batch._recount = spy
        self.addCleanup(setattr, fog.Batch, "_recount", real)
        b.rows()
        b.rows()
        self.assertEqual(calls, [], "rows() recomputed the aggregate")


class TheBandDoesNotFoldItself(unittest.TestCase):
    """Folding is a thing you do, not a thing that happens to you."""

    def setUp(self):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        self.render = render
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        self.addCleanup(render.set_width_hook, render._width_hook)
        self.addCleanup(render.end_batch)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: 84)

    def work(self, n=4):
        for i in range(n):
            self.render.tool_start("Read", f"file{i}.py", self.t)
            self.render.tool_block(
                "Read",
                f"file{i}.py",
                "ok",
                self.t,
                ok=True,
                header_printed=True,
                view={
                    "kind": "count",
                    "summary": "40 lines",
                    "short": "40 lines",
                    "items": [],
                },
            )

    def bare(self, s):
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", s)

    def test_the_rows_are_still_on_screen_after_the_answer(self):
        # _compose(), because a batch's head is a block SUMMARY from
        # the second call on
        self.work()
        self.render.assistant_open(self.t)
        body = self.bare(self.tr._compose())
        self.assertIn("Read", body, "the tools disappeared after use")

    def test_prose_between_rounds_folds_nothing(self):
        self.work(2)
        self.render.assistant_open(self.t)
        self.render.w("Now the largest files.\n")
        self.work(2)
        self.render.assistant_open(self.t)
        self.assertEqual(
            [b for b in self.tr.blocks.values() if b.kind == "fog"],
            [],
            "the band folded itself between rounds",
        )

    def test_nothing_writes_the_detail_onto_the_screen(self):
        self.work()
        self.render.assistant_open(self.t)
        body = self.bare(self.tr._compose())
        self.assertNotIn("every call", body)


class ManyDifferentCommandsStillCollapse(unittest.TestCase):
    """Twenty-four bash calls, all different, all exit 0."""

    def batch(self, args, oks=None):
        from yvsai.ui import fog

        b = fog.Batch(verb="bash", arg=args[0])
        for i, a in enumerate(args):
            b.arg = a
            ok = True if oks is None else oks[i]
            b.add(ok=ok, summary="exit 0" if ok else "exit 2")
        return b

    def commands(self, n):
        return [
            f"cd /home/sam/Desktop/webshop && sed -n {i},{i + 40}p app.py"
            for i in range(n)
        ]

    def test_twenty_four_different_commands_draw_one_row(self):
        rows = self.batch(self.commands(24)).rows()
        self.assertEqual(len(rows), 1, [r.result for r in rows])

    def test_the_row_carries_the_count(self):
        rows = self.batch(self.commands(24)).rows()
        self.assertIn("24", rows[0].result)

    def test_the_row_says_what_was_worked_on(self):
        # A stem, not one arbitrary call standing in for twenty-four.
        rows = self.batch(self.commands(24)).rows()
        self.assertIn("webshop", rows[0].arg)

    def test_every_command_survives_in_the_detail(self):
        # The control, and the reason collapsing is allowed at all. If
        # these are gone the row is a lie by omission.
        b = self.batch(self.commands(24))
        detail = [r.arg for r in b.detail()]
        self.assertEqual(len(detail), 24)
        self.assertIn(self.commands(24)[7], detail)

    def test_a_failure_still_earns_its_own_row(self):
        oks = [True] * 23 + [False]
        rows = self.batch(self.commands(24), oks).rows()
        self.assertGreater(len(rows), 1)
        self.assertIn("exit 2", " ".join(r.result for r in rows))

    def test_one_call_is_still_just_that_call(self):
        # The control.
        rows = self.batch(self.commands(1)).rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].result, "exit 0")
        self.assertIn("sed -n 0,40p", rows[0].arg)


if __name__ == "__main__":
    unittest.main()


class EverySourceDrawsTheSameRow(unittest.TestCase):
    """A finished job arrived in the interface the rest of it stopped using."""

    def setUp(self):
        import re
        import tempfile

        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        self.bare = lambda s: re.sub(r"\x1b\[[0-9;]*m", "", s)
        self.tr = Transcript()
        prev_sink, prev_tr = render._sink, render._transcript
        prev_hook = render._width_hook
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.set_width_hook(lambda: 88)
        self.addCleanup(render.set_width_hook, prev_hook)
        self.addCleanup(render.set_transcript, prev_tr)
        self.addCleanup(render.set_sink, prev_sink)
        tempfile.mkdtemp()

    def rows(self):
        # What is ON screen. A call's row is a block summary from its
        # first call now, so `lines` alone holds the placeholder and
        # none of the rows.
        return [
            self.bare(x) for x in self.tr._compose().splitlines() if x.strip()
        ]

    def test_a_job_draws_a_fog_row(self):
        from yvsai.ui import render, theme

        render.tool_block(
            "Job",
            "4 · make test",
            "exit 0",
            theme.get(theme.DEFAULT),
            ok=True,
            max_lines=6,
        )
        self.assertTrue(self.rows())
        self.assertIn("┆", self.rows()[0])

    def test_the_shell_path_too(self):
        from yvsai.ui import render, theme

        render.tool_block(
            "Shell",
            "git push",
            "done",
            theme.get(theme.DEFAULT),
            ok=True,
            max_lines=3,
        )
        self.assertIn("┆", self.rows()[0])

    def test_a_failure_still_reads_as_one(self):
        from yvsai.ui import render, theme

        render.tool_block(
            "Job",
            "5 · ruff",
            "exit 1",
            theme.get(theme.DEFAULT),
            ok=False,
            max_lines=3,
        )
        self.assertIn("✗", self.rows()[0])

    def test_it_matches_what_a_model_call_draws(self):
        # The property, rather than "it has a gutter": the two paths
        # must be indistinguishable, because one conversation contains
        # both.
        from yvsai.ui import render, theme

        t = theme.get(theme.DEFAULT)
        render.tool_start("Bash", "make test", t)
        render.tool_block(
            "Bash",
            "make test",
            "ok",
            t,
            ok=True,
            header_printed=True,
            view={"exit": 0},
        )
        render.tool_block("Job", "4 · make test", "exit 0", t, ok=True)
        got = self.rows()
        self.assertEqual(len(got), 2, got)
        shape = lambda r: (r.index("┆"), r.rstrip().endswith("done"))
        self.assertEqual(shape(got[0]), shape(got[1]))
