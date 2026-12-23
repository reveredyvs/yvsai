"""Every call keeps a bounded body behind its row, and one vocabulary."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import SLACK
from yvsai.ui import render, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


def _plain(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


class _Band(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: 82)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def call(self, display, header, view, ok=True, result="result"):
        render.tool_start(display, header, self.t)
        render.tool_block(
            display,
            header,
            result,
            self.t,
            ok=ok,
            elapsed="0.1s",
            header_printed=True,
            view=view,
        )

    def screen(self) -> str:
        return _plain(self.tr._compose())

    def newest(self):
        return list(self.tr.blocks.values())[-1]

    @staticmethod
    def bash(tail, lines=None):
        return {
            "kind": "exit",
            "code": 0,
            "summary": f"exit 0 · {lines or len(tail)} lines",
            "short": "exit 0",
            "tail": tail,
            "lines": lines or len(tail),
        }


class ACallIsABlock(_Band):
    def test_a_lone_bash_call_folds_its_tail(self):
        self.call("Bash", "seq 1 400", self.bash(["398", "399", "400"], 400))
        blk = self.newest()
        self.assertEqual(blk.kind, "call")
        self.assertTrue(blk.collapsed)
        self.assertIn(
            "exit 0", _plain(blk.summary)
        )  # short form under 96 cols
        body = _plain("\n".join(blk.lines))
        self.assertIn("400", body)
        self.assertIn("397 earlier lines", body)
        # On screen, collapsed: one row, the head.
        self.assertEqual(self.screen().count("seq 1 400"), 1)

    def test_opening_it_shows_head_and_body(self):
        self.call("Bash", "seq 1 3", self.bash(["1", "2", "3"]))
        blk = self.newest()
        self.tr.toggle(blk)
        shown = _plain(blk.render())
        self.assertIn("seq 1 3", shown.splitlines()[0])
        self.assertIn("2", shown)

    def test_a_batch_block_holds_every_call_and_its_body(self):
        self.call(
            "Read",
            "a.py",
            {
                "kind": "count",
                "summary": "2 lines",
                "short": "2 lines",
                "items": ["alpha", "beta"],
            },
        )
        self.call(
            "Read",
            "b.py",
            {
                "kind": "count",
                "summary": "1 line",
                "short": "1 line",
                "items": ["gamma"],
            },
        )
        blk = self.newest()
        self.assertEqual(blk.kind, "call")
        body = _plain("\n".join(blk.lines))
        for word in ("a.py", "alpha", "beta", "b.py", "gamma"):
            self.assertIn(word, body)
        self.assertLess(body.index("alpha"), body.index("b.py"))

    def test_a_read_opens_to_the_lines_it_read(self):
        """ReadFile.view carried `items: []`, so the call block had no body."""
        from yvsai.tools.builtin import ReadFile

        result = "a.toml  (122 lines, showing 1-3)\n1\t[build-system]\n2\trequires = []\n3\tx = 1"
        view = ReadFile().view({"path": "a.toml"}, result)
        self.call("Read", "a.toml", view, result=result)
        self.tr.toggle(self.newest())
        self.assertIn("[build-system]", self.screen())
        self.assertIn("requires", self.screen())

    def test_a_failure_keeps_its_error_text(self):
        self.call(
            "Bash",
            "cat /nope",
            None,
            ok=False,
            result="error: exit 1\ncat: /nope: No such file",
        )
        blk = self.newest()
        self.assertIn("No such file", _plain("\n".join(blk.lines)))


class WriteIsOneRow(_Band):
    def diff(self):
        return {
            "kind": "diff",
            "adds": 1,
            "dels": 0,
            "lines": [("+", 1, "hello")],
        }

    def test_write_is_one_rail_row_with_the_diff_behind_it(self):
        self.call("Write", "/tmp/x.md", self.diff())
        rows = [ln for ln in self.screen().splitlines() if ln.strip()]
        heads = [r for r in rows if "Write" in r]
        self.assertEqual(len(heads), 1, rows)
        self.assertIn("+1 −0", heads[0])
        self.assertIn("⧫", heads[0])
        self.assertNotIn("⤷", self.screen())
        blk = self.newest()
        self.assertFalse(blk.collapsed, "the edit was hidden")
        self.assertIn("hello", self.screen())
        # And a click folds it, the whole fold still there behind it.
        self.tr.toggle(blk)
        self.assertTrue(blk.collapsed)
        self.assertIn("hello", _plain("\n".join(blk.lines)))

    def test_two_writes_do_not_merge(self):
        self.call("Write", "/tmp/x.md", self.diff())
        self.call("Write", "/tmp/y.md", self.diff())
        self.assertEqual(self.screen().count("Write"), 2)


class CtrlOReachesTheNewestCall(_Band):
    def test_the_fold_key_accepts_the_call_kind(self):
        # A `call` block is what a tool row becomes, so ^O has to know
        # that kind or the key does nothing on the commonest block
        # there is.
        self.call("Bash", "ls", self.bash(["a"]))
        blk = self.tr.blocks[max(self.tr.blocks)]
        blk.collapsed = True
        self.assertTrue(self.tr.toggle_folds(("call", "output")))
        self.assertFalse(blk.collapsed)


class ABlockKeepsWhatItDraws(_Band):
    """`CallBody` kept each call's view for the session, and a read's `items`
    is the whole result."""

    def view(self, n, width=40):
        items = [f"{i:>6}\t" + "x" * width for i in range(1, n + 1)]
        return {
            "kind": "count",
            "summary": f"{n} lines",
            "short": f"{n} lines",
            "items": items,
        }

    def test_a_read_keeps_the_rows_its_body_draws(self):
        self.call("Read", "big.py", self.view(5000, width=4000))
        blk = self.newest()
        (view, *_rest) = blk.source.calls[0]
        kept = sum(len(str(x)) for x in view["items"])
        self.assertLess(kept, 20_000)
        self.assertIn("4994 more", _plain("\n".join(blk.lines)))

    def test_what_is_kept_draws_as_the_whole_did(self):
        """The control, at widths narrower and far wider than drawn."""
        for n, width in ((3, 40), (20, 40), (5000, 4000)):
            whole = self.view(n, width)
            render.end_batch()
            self.call("Read", "big.py", whole)
            (kept, *_rest) = self.newest().source.calls[0]
            for cols in (40, 82, 400):
                with self.subTest(n=n, cols=cols):
                    self.assertEqual(
                        render._body_rows(self.t, kept, True, "", cols),
                        render._body_rows(self.t, whole, True, "", cols),
                    )


class AResizeDrawsWhatIsOpen(_Band):
    """A folded body is drawn again when it is opened."""

    VIEW = {
        "kind": "diff",
        "path": "a.py",
        "adds": 4,
        "dels": 4,
        "summary": "+4 -4",
        "short": "+4 -4",
        "lines": [
            ("-", i, f"value_{i} = compute(alpha, beta)") for i in (1, 2)
        ]
        + [("+", i, f"value_{i} = compute(alpha, gamma)") for i in (1, 2)],
        "hunks_cut": 0,
        "rows_cut": 0,
    }

    def resize(self, cols):
        render.set_width_hook(lambda: cols)
        render.resized()
        return self.tr.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, self.t, w),
            lambda src, w, kind: render.rebake_body(src, self.t, w, kind),
        )

    def calls(self, n):
        for k in range(n):
            render.end_batch()
            self.call("Update", f"f{k}.py", self.VIEW)
        blks = [b for b in self.tr.blocks.values() if b.kind == "call"]
        for b in blks:
            if b.brief is not None:
                self.tr.toggle(b)
        return blks

    def test_folded_bodies_cost_nothing_at_a_resize(self):
        import time

        self.calls(300)
        t0 = time.thread_time()
        self.resize(60)
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)

    def test_a_body_opened_after_a_resize_is_at_the_new_width(self):
        blk = self.calls(1)[0]
        self.resize(50)
        self.tr.toggle(blk)
        fresh = render._call_body(blk.source, self.t, render.width())[0]
        self.assertEqual(blk.lines, fresh)
        for r in blk.lines:
            self.assertLessEqual(render.visible_len(r), render.width())

    def test_the_fold_key_opens_one_at_the_new_width(self):
        blk = self.calls(2)[-1]
        self.resize(50)
        self.tr.toggle_folds("call")
        self.assertFalse(blk.collapsed)
        fresh = render._call_body(blk.source, self.t, render.width())[0]
        self.assertEqual(blk.lines, fresh)

    def test_an_open_body_is_drawn_at_the_resize(self):
        """The control: what is on screen is redrawn then."""
        blk = self.calls(1)[0]
        self.tr.toggle(blk)
        self.resize(50)
        fresh = render._call_body(blk.source, self.t, render.width())[0]
        self.assertEqual(blk.lines, fresh)


if __name__ == "__main__":
    unittest.main()
