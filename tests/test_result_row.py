"""What a command did is one row, its detail one click away."""

from __future__ import annotations

import os
import re
import unittest

from yvsai.ui import render, theme
from yvsai.ui.screen import Transcript

_SGR = re.compile(r"\x1b\[[0-9;]*m")
NAMES = [f"caveman:skill-number-{i:02d}" for i in range(22)]


class _Feed(unittest.TestCase):
    cols = 90

    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.cols)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def rows(self) -> list[str]:
        plain = _SGR.sub("", self.tr._compose())
        return [ln.rstrip() for ln in plain.splitlines() if ln.strip()]


class OneRow(_Feed):
    def test_a_list_is_one_row_with_the_names_folded(self):
        render.result_row(
            "Plugin",
            "caveman off everywhere · 22 skills, 1 command, 3 agent types",
            self.t,
            tail="next message",
            lines=NAMES,
        )
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("┆", rows[0])
        self.assertIn("Plugin", rows[0])
        self.assertTrue(rows[0].endswith("⋯"), rows[0])
        self.assertNotIn("skill-number-05", rows[0])

    def test_a_click_opens_the_names(self):
        render.result_row(
            "Plugin", "caveman on everywhere", self.t, lines=NAMES
        )
        (blk,) = list(self.tr.blocks.values())
        self.tr.toggle(blk)
        text = "\n".join(self.rows())
        for name in NAMES:
            self.assertIn(name, text)

    def test_no_detail_is_no_fold(self):
        render.result_row("Reload", "nothing new", self.t)
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertFalse(rows[0].endswith("⋯"), rows[0])
        self.assertEqual(self.tr.blocks, {})

    def test_it_stays_one_row_at_sixty_columns(self):
        self.cols = 60
        render.result_row(
            "Plugin",
            "caveman off everywhere · 22 skills, 1 command, 3 agent types",
            self.t,
            tail="next message",
            lines=NAMES,
        )
        rows = self.rows()
        self.assertEqual(len(rows), 1, rows)
        self.assertLessEqual(len(rows[0]), 60)

    def test_a_failure_is_marked(self):
        render.result_row(
            "Server",
            "docs did not start",
            self.t,
            mark="✗",
            tail="exit 1",
            lines=["Traceback (most recent call last):", "  boom"],
        )
        self.assertIn("✗", self.rows()[0])


class NoTranscript(unittest.TestCase):
    """A child, `-p` or the phone's capture has no buffer to fold into: the
    row's `⋯` would promise lines nobody can open, so the lines are said under
    it instead."""

    def test_the_lines_are_said_and_no_fold_is_promised(self):
        import io

        prev = render._width_hook, render._transcript, render._sink
        out = io.StringIO()
        render.set_width_hook(lambda: 90)
        render.set_transcript(None)
        render.set_sink(out)
        try:
            render.result_row(
                "Plugin",
                "caveman off everywhere",
                theme.get("fool"),
                tail="next message",
                lines=["caveman:cavecrew", "caveman:caveman"],
            )
        finally:
            hook, tr, sink = prev
            render.set_width_hook(hook)
            render.set_transcript(tr)
            render.set_sink(sink)
        text = _SGR.sub("", out.getvalue())
        self.assertIn("caveman off everywhere", text)
        self.assertIn("caveman:cavecrew", text)
        self.assertNotIn("⋯", text)


class ACapture(_Feed):
    def test_a_row_drawn_into_a_capture_folds_nothing(self):
        from yvsai import commands as C

        out = C.capture(
            render.result_row,
            "Goal",
            "set",
            self.t,
            lines=["the whole goal, past sixty characters of it"],
        )
        self.assertEqual(self.tr.blocks, {})
        text = "\n".join(out)
        self.assertIn("the whole goal", text)
        self.assertNotIn("⋯", text)


class AWriteBetween(_Feed):
    def test_text_written_while_it_is_drawn_is_kept(self):
        real = render.kept_body

        def body(*a, **kw):
            # The worker's next chunk lands while the fold is
            # composed.
            self.tr.write("streamed words\n")
            return real(*a, **kw)

        render.kept_body = body
        try:
            render.result_row("Peer", "bravo wrote 2", self.t, lines=["a"])
        finally:
            render.kept_body = real
        self.assertIn("streamed words", "\n".join(self.rows()))


class WhatIsTold(_Feed):
    def test_a_warning_row_tells_its_fold(self):
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row(
            "Plugin",
            "x loads nothing here",
            self.t,
            mark="⚠",
            lines=["y was installed first; /plugin remove y"],
        )
        said = _command_text(self.tr, mark, self.tr.mark())
        self.assertIn("/plugin remove y", said)

    def test_the_phone_is_sent_every_fold(self):
        # Nobody on the phone can open a fold, so the phone's copy is
        # whole; the model's still leaves a success's names out.
        from yvsai.app import _command_text

        mark = self.tr.mark()
        render.result_row("Skills", "installed 2", self.t, lines=NAMES[:2])
        end = self.tr.mark()
        self.assertNotIn(NAMES[0], _command_text(self.tr, mark, end))
        whole = _command_text(self.tr, mark, end, whole=True)
        self.assertIn(NAMES[0], whole)


class APath(_Feed):
    cols = 72

    def test_the_file_name_survives_the_cut(self):
        p = os.path.join(
            os.path.expanduser("~"),
            ".yvsai/projects/home-sam-Desktop-test1/sessions/"
            "8afbda2a20f4464da5bcac2cc8133700/jobs/job-1-1199806.log",
        )
        render.result_row("Open", p, self.t, path=True, tail="opened")
        (row,) = self.rows()
        self.assertIn("job-1-1199806.log", row)
        self.assertIn("~/", row)
        self.assertIn("…", row)
        self.assertNotIn(os.path.expanduser("~") + "/", row)
        self.assertLessEqual(len(row), self.cols)

    def test_a_short_path_is_whole(self):
        render.result_row(
            "Open", "/tmp/notes.txt", self.t, path=True, tail="opened"
        )
        (row,) = self.rows()
        self.assertIn("/tmp/notes.txt", row)


if __name__ == "__main__":
    unittest.main()
