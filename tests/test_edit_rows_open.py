"""Write and Update show what they changed, open and short."""

from __future__ import annotations

import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import SLACK
from yvsai.ui import render, steps, theme  # noqa: E402
from yvsai.ui.screen import Transcript  # noqa: E402


def _plain(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


def big_diff() -> dict:
    """`+8 −7` with two rows of context either side, as EditFile draws one: a
    swap of seven lines for eight."""
    rows = [(" ", 118, "function tick() {"), (" ", 119, "  // speed")]
    rows += [("-", 120 + i, f"  speed_{i} = 120") for i in range(7)]
    rows += [
        ("+", 120 + i, f"  speed_{i} = clamp(level * 15, 60, 160)")
        for i in range(8)
    ]
    rows += [(" ", 128, "  draw()"), (" ", 129, "}")]
    return {
        "kind": "diff",
        "path": "/home/u/snake/game.js",
        "adds": 8,
        "dels": 7,
        "lines": rows,
        "hunks_cut": 0,
        "rows_cut": 0,
    }


def small_diff() -> dict:
    return {
        "kind": "diff",
        "path": "src/roster.py",
        "adds": 1,
        "dels": 1,
        "lines": [
            (" ", 211, "    fd = os.open(path)"),
            ("-", 212, "    os.write(fd, row)"),
            ("+", 212, "    os.send(fd, row)"),
            (" ", 213, "    return fd"),
        ],
    }


class _Band(unittest.TestCase):
    COLS = 80

    def setUp(self):
        self.tr = Transcript()
        self.prev = render._width_hook, render._transcript, render._sink
        render.set_width_hook(lambda: self.COLS)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        steps.reset()
        self.addCleanup(self.restore)
        self.t = theme.get("fool")

    def restore(self):
        hook, tr, sink = self.prev
        steps.reset()
        steps.set_mode_reader(lambda: "calls")
        render.set_width_hook(hook)
        render.set_transcript(tr)
        render.set_sink(sink)
        render.end_batch()

    def call(self, display, header, view, ok=True, result="ok"):
        render.tool_start(display, header, self.t)
        render.tool_block(
            display,
            header,
            result,
            self.t,
            ok=ok,
            header_printed=True,
            view=view,
        )
        return self.tr.blocks[max(self.tr.blocks)]

    def shown(self, blk) -> list[str]:
        return [_plain(r) for r in blk.render().split("\n")]

    def resize(self, cols, lo=0, hi=None, bodies=True):
        self.COLS = cols
        render.set_width_hook(lambda: cols)
        render.resized()
        with render.drawing_at(cols):
            return self.tr.rebake(
                render.width(),
                lambda row, w: render.rebake_row(row, self.t, w),
                (
                    (
                        lambda src, w, kind: render.rebake_body(
                            src, self.t, w, kind
                        )
                    )
                    if bodies
                    else None
                ),
                lo=lo,
                hi=hi,
            )


class AnUpdateOpensShort(_Band):
    def test_it_arrives_open_on_its_first_changed_rows(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.assertFalse(blk.collapsed, "the edit was hidden")
        rows = self.shown(blk)
        self.assertIn("Update", rows[0])
        self.assertIn("+8 −7", rows[0])
        self.assertNotIn("⋯", rows[0])
        body = rows[1:]
        # BRIEF_ROWS of the diff, from the first changed line: no
        # context above it, the file's own numbers, the marks.
        self.assertEqual(len(body), render.BRIEF_ROWS + 1, rows)
        self.assertIn("120 −   speed_0 = 120", body[0])
        self.assertNotIn("function tick", "\n".join(body))
        self.assertEqual(body[-1].strip(" ┆"), "… 9 more changed lines")

    def test_a_small_edit_shows_whole_and_says_nothing_more(self):
        blk = self.call("Update", "src/roster.py", small_diff())
        body = self.shown(blk)[1:]
        self.assertIn("212 −     os.write(fd, row)", body[0])
        self.assertIn("212 +     os.send(fd, row)", body[1])
        self.assertFalse([r for r in body if "more" in r], body)

    def test_every_row_is_the_window_or_narrower(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        for r in blk.render().split("\n"):
            self.assertLessEqual(render.visible_len(r), self.COLS, repr(r))

    def test_a_click_folds_it_and_opening_shows_the_whole_diff(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.tr.toggle(blk)
        self.assertTrue(blk.collapsed)
        self.assertEqual(len(self.shown(blk)), 1)
        self.tr.toggle(blk)
        self.assertFalse(blk.collapsed)
        body = "\n".join(self.shown(blk)[1:])
        # The whole fold, as before: context above the change included.
        self.assertIn("function tick", body)
        self.assertNotIn("more changed lines", body)

    def test_ctrl_o_folds_it(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.assertTrue(
            self.tr.toggle_folds(("call", "output", "result", "step"))
        )
        self.assertTrue(blk.collapsed)
        # And the next press opens the newest whole.
        self.tr.toggle_folds(("call", "output", "result", "step"))
        self.assertFalse(blk.collapsed)
        self.assertIn("function tick", "\n".join(self.shown(blk)))

    def test_the_next_call_does_not_fold_it(self):
        first = self.call("Update", "a.js", big_diff())
        render.end_batch()
        self.call(
            "Bash",
            "ls",
            {"kind": "exit", "code": 0, "tail": ["a"], "lines": 1},
        )
        second = self.call("Update", "b.js", small_diff())
        self.assertFalse(first.collapsed)
        self.assertFalse(second.collapsed)

    def test_every_other_body_stays_folded(self):
        blk = self.call(
            "Bash",
            "ls",
            {"kind": "exit", "code": 0, "tail": ["a"], "lines": 1},
        )
        self.assertTrue(blk.collapsed)
        blk = self.call(
            "Read", "a.py", {"kind": "text", "summary": "1-3", "items": ["x"]}
        )
        self.assertTrue(blk.collapsed)

    def test_a_failed_edit_keeps_todays_rows(self):
        blk = self.call(
            "Update",
            "a.js",
            None,
            ok=False,
            result="error: old_string not found in a.js",
        )
        self.assertTrue(blk.collapsed)
        self.assertIsNone(getattr(blk, "brief", None))
        self.assertIn("not found", _plain("\n".join(blk.lines)))

    def test_an_edit_told_in_words_stays_folded(self):
        blk = self.call(
            "Update",
            "a.js",
            {"kind": "text", "summary": "2 edits", "items": []},
        )
        self.assertTrue(blk.collapsed)


class AWriteOpensShort(_Band):
    def write(self, content, append=False, path="/tmp/snake/notes.md"):
        from yvsai.tools.builtin import WriteFile

        args = {"path": path, "content": content}
        if append:
            args["append"] = True
        view = WriteFile().view(args, f"wrote {path}")
        return self.call("Write", path, view)

    def test_it_shows_its_first_lines_numbered(self):
        text = "\n".join(f"line {i}" for i in range(1, 21))
        blk = self.write(text)
        self.assertFalse(blk.collapsed)
        rows = self.shown(blk)
        self.assertIn("20 lines new", rows[0])
        body = rows[1:]
        self.assertEqual(len(body), render.BRIEF_ROWS + 1, rows)
        self.assertIn(" 1 + line 1", body[0])
        self.assertIn(
            f" {render.BRIEF_ROWS} + line {render.BRIEF_ROWS}", body[-2]
        )
        self.assertEqual(
            body[-1].strip(" ┆"), f"… {20 - render.BRIEF_ROWS} more lines"
        )

    def test_a_short_file_is_shown_whole(self):
        blk = self.write("one\ntwo")
        body = self.shown(blk)[1:]
        self.assertEqual(len(body), 2, body)
        self.assertFalse([r for r in body if "more" in r])

    def test_an_append_is_numbered_where_it_landed(self):
        import tempfile

        d = tempfile.mkdtemp()
        p = Path(d, "log.txt")
        p.write_text("a\nb\nc\nd\nnew 1\nnew 2\n")
        blk = self.write("new 1\nnew 2", append=True, path=str(p))
        body = self.shown(blk)[1:]
        self.assertIn("5 + new 1", body[0])
        self.assertIn("6 + new 2", body[1])

    def test_folded_and_opened_it_is_the_same_rows(self):
        text = "\n".join(f"line {i}" for i in range(1, 21))
        blk = self.write(text)
        brief = self.shown(blk)[1:]
        self.tr.toggle(blk)
        self.tr.toggle(blk)
        self.assertEqual(self.shown(blk)[1:], brief)


class AnOversizedHunkKeepsItsChange(unittest.TestCase):
    """The fold of that edit was `function tick() {`, `// speed` and `… 17 more
    lines`: neither half of the change, which is the failure `_trim`'s own
    docstring says it exists to prevent."""

    def view(self):
        from yvsai.tools.builtin import EditFile

        a = [f"  speed_{i} = 120" for i in range(7)]
        b = [f"  speed_{i} = clamp(level)" for i in range(8)]
        return EditFile._rows(
            "game.js",
            a,
            b,
            3,
            ["function tick() {", "  // speed"],
            ["  draw()", "}"],
        )

    def test_both_halves_of_the_change_are_kept(self):
        v = self.view()
        marks = [r[0] for r in v["lines"]]
        self.assertIn("-", marks)
        self.assertIn("+", marks)
        self.assertLessEqual(len(v["lines"]), 14)
        self.assertEqual(len(v["lines"]) + v["rows_cut"], 19, v)

    def test_the_context_above_it_stays_where_there_is_room(self):
        v = self.view()
        self.assertEqual(v["lines"][0], (" ", 1, "function tick() {"))

    def test_a_short_body_shows_a_removal_beside_its_addition(self):
        """The glance of a swap is red and green, as the card drew it: `120 −
        speed = 120`, `120 + speed = clamp(…)`."""
        t = theme.get("fool")
        from yvsai.ui.render import CallBody

        src = CallBody()
        src.calls.append((self.view(), True, "", None))
        rows = [_plain(r) for r in render.brief_rows(src, t, 80)]
        marks = [r.split()[2] if len(r.split()) > 2 else "" for r in rows]
        self.assertIn("−", marks)
        self.assertIn("+", marks)
        self.assertEqual(len(rows), render.BRIEF_ROWS + 1, rows)
        self.assertEqual(rows[-1].strip(" ┆"), "… 9 more changed lines")


class InTheStepsFeed(_Band):
    def test_an_edit_keeps_its_own_open_row(self):
        steps.set_mode_reader(lambda: "steps")
        render.user_line("go", self.t)
        steps.note_call(
            "read_file", {"path": "a.js"}, "Fixing the speed", True
        )
        self.call(
            "Read", "a.js", {"kind": "text", "summary": "1-3", "items": []}
        )
        steps.note_call(
            "edit_file", {"path": "a.js"}, "Fixing the speed", True
        )
        blk = self.call("Update", "a.js", big_diff())
        self.assertEqual(blk.kind, "call")
        self.assertIsNone(blk.parent)
        self.assertFalse(blk.collapsed)
        step = [b for b in self.tr.blocks.values() if b.kind == "step"]
        self.assertEqual(len(step), 1)
        self.assertNotIn(blk, step[0].source.children())
        screen = _plain(self.tr._compose())
        self.assertIn("120 −   speed_0 = 120", screen)


class WhenTheWindowMoves(_Band):
    def test_the_short_rows_are_drawn_again(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.resize(60)
        for r in blk.render().split("\n"):
            self.assertLessEqual(render.visible_len(r), 60, repr(r))
        fresh = render.brief_rows(blk.source, self.t, 60)
        self.assertEqual(blk.short, fresh)
        self.resize(80)
        self.assertEqual(blk.short, render.brief_rows(blk.source, self.t, 80))

    def test_a_slice_with_no_bodies_still_draws_them(self):
        """A resize draws the rows round the view with bodies and the rest in
        slices without (`Screen._draw_slice`): a short body is a remembered
        row's kind of thing, so a slice draws it too."""
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.resize(60, bodies=False)
        self.assertEqual(blk.short, render.brief_rows(blk.source, self.t, 60))

    def test_only_the_range_asked_for_is_drawn(self):
        blks = []
        for k in range(40):
            render.end_batch()
            blks.append(self.call("Update", f"f{k}.js", big_diff()))
        before = [b.short for b in blks]
        self.resize(60, lo=blks[-1].anchor, hi=None)
        self.assertEqual(blks[0].short, before[0])
        self.assertNotEqual(blks[-1].short, before[-1])

    def test_opened_whole_after_a_resize_it_is_at_the_new_width(self):
        blk = self.call("Update", "~/snake/game.js", big_diff())
        self.resize(60)
        self.tr.toggle(blk)
        self.tr.toggle(blk)
        fresh = render._call_body(blk.source, self.t, 60)[0]
        self.assertEqual(blk.lines, fresh)

    def test_many_open_edits_cost_little_at_a_resize(self):
        for k in range(300):
            render.end_batch()
            self.call("Update", f"f{k}.js", small_diff())
        t0 = time.thread_time()
        # The rows round the view, as `Screen._reflow` asks first.
        self.resize(60, lo=max(0, len(self.tr.lines) - 60))
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)


if __name__ == "__main__":
    unittest.main()
