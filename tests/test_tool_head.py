"""A tool head is one row, however long its argument."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

LONG_URL = (
    "https://www.htx.com/news/"
    "polymarket-2025-in-depth-report-on-six-profit-models-startin-505NYdQo/"
)


class OnePrintIsOneRow(unittest.TestCase):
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
        # width() is the hook MINUS TWO. Asserting against
        # render.width() rather than the number passed in keeps the two
        # from drifting apart.
        render.set_width_hook(lambda: 84)
        self.cols = render.width()  # 82

    def rows_for(self, display: str, header: str) -> list[str]:
        start = self.tr.mark()
        self.render.tool_start(display, header, self.t)
        end = self.tr.mark()
        return [_ANSI.sub("", ln) for ln in self.tr.lines[start:end]]

    def test_a_long_argument_still_takes_one_row(self):
        rows = self.rows_for("Fetch", LONG_URL)
        self.assertEqual(len(rows), 1, f"wrapped into {len(rows)}: {rows!r}")

    def test_that_row_fits_the_terminal(self):
        from yvsai.ui.render import visible_len

        rows = self.rows_for("Fetch", LONG_URL)
        self.assertLessEqual(visible_len(rows[0]), self.cols)

    def test_the_row_still_names_the_tool(self):
        # The control. Cropping to nothing would pass the test above
        # and lose the only thing the row is for. Lowercase, because
        # the row is a grid COLUMN now.
        rows = self.rows_for("Fetch", LONG_URL)
        self.assertIn("Fetch", rows[0])

    def test_a_short_argument_is_unchanged(self):
        rows = self.rows_for("Bash", "make test")
        self.assertEqual(len(rows), 1)
        self.assertIn("make test", rows[0])

    def test_the_head_keeps_both_ends_of_a_url(self):
        # A head crop keeps the scheme and the host and throws away the
        # path
        rows = self.rows_for("Fetch", LONG_URL)
        self.assertIn("htx.com", rows[0])
        self.assertIn("505NYdQo", rows[0])
        self.assertIn("…", rows[0])

    def block_head(self, display: str, header: str) -> str:
        """The head row tool_block prints for itself."""
        start = self.tr.mark()
        self.render.tool_block(
            display, header, "ok", self.t, ok=True, header_printed=False
        )
        # What is on screen: the head is a block summary from its first
        # call
        rows = self.tr._compose().splitlines()
        for ln in rows[start:]:
            if (bare := _ANSI.sub("", ln)).strip():
                return bare
        return ""

    def test_a_block_that_prints_its_own_head_takes_one_row(self):
        # The Shell path never calls tool_start, so tool_block prints
        # the head itself
        from yvsai.ui.render import visible_len

        head = self.block_head("Shell", LONG_URL)
        self.assertLessEqual(visible_len(head), self.cols)
        self.assertIn("Shell", head)

    def test_the_head_print_is_still_made(self):
        # The control. Deleting the print would pass every width test
        # and silently drop the Shell path's only label.
        self.assertIn("make test", self.block_head("Shell", "make test"))


class ABatchOutlivesItsTranscript(unittest.TestCase):
    """A batch is a module global; the transcript it points into is not."""

    def test_a_second_call_with_no_transcript_does_not_raise(self):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        t = theme.get(theme.DEFAULT)
        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        render.set_sink(tr)
        render.set_transcript(tr)
        self.addCleanup(render.end_batch)

        # Open a batch against a real transcript.
        render.tool_start("Search", "one", t)
        render.tool_block("Search", "one", "ok", t, header_printed=True)
        # Then lose the transcript, as a child or a buffer swap does.
        render.set_transcript(None)
        render.tool_block("Search", "two", "ok", t, header_printed=True)

    def test_the_batch_is_dropped_rather_than_kept_stale(self):
        # The control. Swallowing the error and keeping _batch would
        # leave an index pointing into a buffer that is gone.
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        t = theme.get(theme.DEFAULT)
        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(render.set_transcript, render._transcript)
        render.set_sink(tr)
        render.set_transcript(tr)
        self.addCleanup(render.end_batch)

        render.tool_start("Search", "one", t)
        render.tool_block("Search", "one", "ok", t, header_printed=True)
        render.set_transcript(None)
        render.tool_block("Search", "two", "ok", t, header_printed=True)
        self.assertIsNone(render._batch)


if __name__ == "__main__":
    unittest.main()


class TheToolPathDrawsFogRows(unittest.TestCase):
    """A call is one row, and twenty-one calls are two."""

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

    def drawn(self, start: int) -> list[str]:
        """What is actually ON SCREEN, not what is in `lines`."""
        whole = self.tr._compose()
        return [
            _ANSI.sub("", x)
            for x in whole.splitlines()
            if _ANSI.sub("", x).strip()
        ]

    def test_a_call_draws_a_fog_row(self):
        from yvsai.ui import fog

        start = self.tr.mark()
        self.render.tool_start("Fetch", "https://x.dev/a", self.t)
        rows = self.drawn(start)
        self.assertTrue(rows[0].startswith(fog.GUTTER), repr(rows[0]))
        self.assertIn("Fetch", rows[0])

    def test_a_running_call_shows_the_running_mark(self):
        start = self.tr.mark()
        self.render.tool_start("Fetch", "https://x.dev/a", self.t)
        self.assertIn("◍", self.drawn(start)[0])

    def test_the_row_is_remembered_for_a_resize(self):
        start = self.tr.mark()
        self.render.tool_start("Fetch", "https://x.dev/a", self.t)
        self.assertIn(start, self.tr.sources, "cannot survive a resize")

    def test_twenty_one_calls_draw_two_rows(self):
        start = self.tr.mark()
        self.render.tool_start("Bash", "make test", self.t)
        for _ in range(20):
            self.render.tool_block(
                "Bash",
                "make test",
                "ok",
                self.t,
                ok=True,
                header_printed=True,
                view={"kind": "exit", "code": 0, "lines": 0, "tail": []},
            )
        self.render.tool_block(
            "Bash",
            "make test",
            "boom",
            self.t,
            ok=False,
            header_printed=True,
            view={"kind": "exit", "code": 2, "lines": 1, "tail": ["boom"]},
        )
        rows = self.drawn(start)
        self.assertLessEqual(len(rows), 4, f"{len(rows)} rows: {rows!r}")

    def test_the_failure_survives_the_collapse(self):
        start = self.tr.mark()
        self.render.tool_start("Bash", "make test", self.t)
        for _ in range(20):
            self.render.tool_block(
                "Bash",
                "make test",
                "ok",
                self.t,
                ok=True,
                header_printed=True,
                view={"kind": "exit", "code": 0, "lines": 0, "tail": []},
            )
        self.render.tool_block(
            "Bash",
            "make test",
            "boom",
            self.t,
            ok=False,
            header_printed=True,
            view={"kind": "exit", "code": 2, "lines": 1, "tail": ["boom"]},
        )
        body = "\n".join(self.drawn(start))
        self.assertIn("exit 2", body, "the row worth reading was dropped")

    def test_the_count_is_on_screen(self):
        start = self.tr.mark()
        self.render.tool_start("Read", "a.py", self.t)
        for _ in range(5):
            self.render.tool_block(
                "Read",
                "a.py",
                "ok",
                self.t,
                ok=True,
                header_printed=True,
                view={
                    "kind": "count",
                    "summary": "12 lines",
                    "short": "12 lines",
                    "items": [],
                },
            )
        self.assertIn("5", "\n".join(self.drawn(start)))
