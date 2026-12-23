"""An edit's diff, as the user reads it in the Update fold."""

from __future__ import annotations

import io
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rich.console import Console

from tests import SLACK
from yvsai.tools import builtin
from yvsai.ui import render, theme
from yvsai.ui import diffview

ANSI = re.compile(r"\x1b\[[0-9;]*m")

FILE = [f"line {n}" for n in range(1, 210)] + [
    "def claim(path: Path, row: bytes) -> bool:",  # 210
    "    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)",  # 211
    "    os.write(fd, row)",  # 212
    "    return True",  # 213
    "",
    "tail",
]

OLD = "    os.write(fd, row)"
NEW = (
    '    with os.fdopen(fd, "wb") as f:\n'
    "        f.write(row)\n"
    "        f.flush(); os.fsync(f.fileno())"
)


def plain(s: str) -> str:
    return ANSI.sub("", s)


class _InAFile(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "roster.py"
        self.path.write_text("\n".join(FILE) + "\n")
        builtin.state.seen.clear()
        self.addCleanup(builtin.state.seen.clear)

    def args(self, old=OLD, new=NEW) -> dict:
        return {"path": str(self.path), "old_string": old, "new_string": new}

    def applied(self, old=OLD, new=NEW) -> dict:
        tool = builtin.EditFile()
        result = tool.run(**self.args(old, new))
        self.assertFalse(result.startswith("error"), result)
        return tool.view(self.args(old, new), result)


class TheViewNumbersTheFile(_InAFile):
    def test_context_after_an_insertion_is_numbered_on_the_new_side(self):
        rows = self.applied()["lines"]
        self.assertIn((" ", 210, FILE[209]), rows)
        self.assertIn((" ", 211, FILE[210]), rows)
        self.assertIn(("-", 212, OLD), rows)
        self.assertIn(("+", 212, '    with os.fdopen(fd, "wb") as f:'), rows)
        self.assertIn(
            ("+", 214, "        f.flush(); os.fsync(f.fileno())"), rows
        )
        self.assertIn((" ", 215, "    return True"), rows)

    def test_a_change_inside_a_line_draws_the_whole_line(self):
        rows = self.applied(old="write(fd, row)", new="send(fd, row)")["lines"]
        self.assertIn(("-", 212, "    os.write(fd, row)"), rows)
        self.assertIn(("+", 212, "    os.send(fd, row)"), rows)

    def test_the_counts_are_the_edits_own_lines_not_its_context(self):
        v = self.applied()
        self.assertEqual((v["adds"], v["dels"]), (3, 1))

    def test_a_preview_before_the_edit_draws_the_same_rows(self):
        """The approval card asks before the edit runs, when the file still
        holds the old text: the new text is searched for first only once it is
        in the file."""
        before = builtin.EditFile().preview(self.args())
        self.assertEqual(before["lines"], self.applied()["lines"])

    def test_a_file_that_cannot_be_read_still_draws_the_edit(self):
        v = builtin.EditFile().view(
            {"path": "/nowhere/x.py", "old_string": "a", "new_string": "b"},
            "1 replacement",
        )
        self.assertEqual([r[0] for r in v["lines"]], ["-", "+"])


class TheRows(unittest.TestCase):
    """What diffview draws from a view."""

    def setUp(self):
        prev = render._console
        self.addCleanup(setattr, render, "_console", prev)
        render._console = Console(
            file=io.StringIO(),
            width=120,
            force_terminal=True,
            color_system="truecolor",
        )
        self.t = theme.get("fool", "night")

    def view(self) -> dict:
        return {
            "kind": "diff",
            "path": "src/yvsai/core/roster.py",
            "adds": 3,
            "dels": 1,
            "lines": [
                (" ", 211, FILE[210]),
                ("-", 212, OLD),
                ("+", 212, '    with os.fdopen(fd, "wb") as f:'),
                ("+", 213, "        f.write(row)"),
                (" ", 215, "    return True"),
            ],
        }

    def rows(self, cols=100, depth="truecolor"):
        return diffview.rows(self.view(), self.t, cols, depth=depth)

    def test_each_row_carries_the_files_number_and_its_mark(self):
        got = [plain(r).rstrip() for r in self.rows()]
        self.assertTrue(got[0].startswith("211   "), got[0])
        self.assertTrue(got[1].startswith("212 − "), got[1])
        self.assertTrue(got[2].startswith("212 + "), got[2])
        self.assertIn('with os.fdopen(fd, "wb") as f:', got[2])

    def test_the_code_takes_the_skins_syntax_colours_by_extension(self):
        def sgr(h):
            h = h.lstrip("#")
            return ";".join(str(int(h[i : i + 2], 16)) for i in (0, 2, 4))

        joined = "".join(self.rows())
        self.assertIn(sgr(self.t.syn_kw), joined)  # `with`, `return`
        self.assertIn(sgr(self.t.syn_str), joined)  # "wb"

    def test_a_changed_line_is_tinted_and_its_words_more(self):
        def bg(h):
            h = h.lstrip("#")
            return "48;2;" + ";".join(
                str(int(h[i : i + 2], 16)) for i in (0, 2, 4)
            )

        r = self.rows()
        self.assertNotIn(bg(self.t.add_bg), r[0])  # context: no tint
        self.assertIn(bg(self.t.del_bg), r[1])
        self.assertIn(bg(self.t.del_word), r[1])
        self.assertIn(bg(self.t.add_bg), r[2])
        self.assertIn(bg(self.t.add_word), r[2])

    def test_only_the_words_that_changed_take_the_word_tint(self):
        v = self.view()
        v["lines"] = [("-", 9, "x = alpha(1)"), ("+", 9, "x = alpha(2)")]
        r = diffview.rows(v, self.t, 100, depth="truecolor")
        h = self.t.add_word.lstrip("#")
        word = "48;2;" + ";".join(
            str(int(h[i : i + 2], 16)) for i in (0, 2, 4)
        )
        tinted = re.findall(
            "\x1b\\[[0-9;]*" + word + "[0-9;]*m([^\x1b]*)", r[1]
        )
        self.assertEqual("".join(tinted), "2")

    def test_every_row_fits_the_width_it_was_drawn_at(self):
        for cols in (40, 60, 80, 120):
            for r in self.rows(cols):
                with self.subTest(cols=cols):
                    self.assertLessEqual(render.visible_len(r), cols)

    def test_a_changed_row_is_tinted_to_the_band_edge(self):
        r = self.rows(90)
        self.assertEqual(render.visible_len(r[1]), 90)

    def test_below_256_colours_no_tint_is_painted_and_words_underline(self):
        for depth in ("16", "none"):
            joined = "".join(self.rows(depth=depth))
            with self.subTest(depth=depth):
                self.assertNotIn("48;2;", joined)
                codes = re.findall(r"\x1b\[([0-9;]*)m", joined)
                self.assertTrue(
                    any("4" in c.split(";") for c in codes), "no underline"
                )

    def test_a_tab_is_expanded_before_the_row_is_cropped(self):
        v = self.view()
        v["lines"] = [("+", 1, "\tx = 1")]
        r = diffview.rows(v, self.t, 60, depth="truecolor")
        self.assertNotIn("\t", r[0])

    def test_the_text_cannot_reach_the_terminal_as_an_escape(self):
        v = self.view()
        v["lines"] = [("+", 1, "x\x1b]52;c;aGk=\x07 \x01y\x02")]
        r = diffview.rows(v, self.t, 60, depth="truecolor")
        self.assertNotIn("\x1b]", r[0])
        self.assertNotIn("\x01", r[0])
        self.assertNotIn("\x07", r[0])

    def test_a_control_byte_is_drawn_and_nothing_past_it_dropped(self):
        """The fold drew `x` for this row: the OSC scrub took the rest of it, a
        body the file holds and nobody was shown."""
        v = self.view()
        v["lines"] = [("+", 1, "x\x1b]52;c;aGk=\x07 \x01y\x02 \x9dz")]
        got = plain(diffview.rows(v, self.t, 80, depth="truecolor")[0])
        self.assertIn("x^[]52;c;aGk=^G ^Ay^B <U+009D>z", got)

    def test_nothing_unprintable_is_drawn_as_itself(self):
        """Deny by default: whatever is not printable is named."""
        cases = {
            "Co": "\ue000",
            "Cn": "\u0378",
            "Cs": "\ud800",
            "Zs": "\u00a0",
            "Zs en quad": "\u2000",
            "Zs hair": "\u200a",
            "Zs narrow": "\u202f",
            "Zs math": "\u205f",
            "Zs ideographic": "\u3000",
        }
        v = self.view()
        for name, ch in cases.items():
            with self.subTest(name):
                v["lines"] = [("+", 1, f"a{ch}b")]
                got = plain(diffview.rows(v, self.t, 80)[0])
                self.assertIn(f"a<U+{ord(ch):04X}>b", got)
                self.assertNotIn(ch, got)
                text, marks = diffview._shown(f"a{ch}b")
                self.assertEqual(text, f"a<U+{ord(ch):04X}>b")
                self.assertEqual(marks, [(1, 1 + len(f"<U+{ord(ch):04X}>"))])

    def test_what_draws_as_itself_still_does(self):
        """The control: ordinary text and the ASCII space, wide CJK, an accent
        combined on its letter, and a tab expanded where nothing pairs it."""
        for line in (
            "x = compute(alpha, beta)  # ok",
            "名前を取る = 行",
            "cafe\u0301 de\u0301ja\u0300",
        ):
            with self.subTest(line=line):
                self.assertEqual(diffview._shown(line), (line, []))
        self.assertEqual(diffview._shown("\tx"), ("    x", []))
        v = self.view()
        v["lines"] = [("+", 1, "名前 cafe\u0301")]
        self.assertIn(
            "名前 cafe\u0301", plain(diffview.rows(v, self.t, 80)[0])
        )

    def test_a_tab_swapped_for_spaces_is_seen(self):
        v = self.view()
        v["lines"] = [("-", 3, "    make all"), ("+", 3, "\tmake all")]
        got = [plain(r) for r in diffview.rows(v, self.t, 60)]
        self.assertNotEqual(got[0][4:].rstrip(), got[1][4:].rstrip())
        self.assertIn("^Imake all", got[1])
        # The control: a tab with no pair to tell it from is expanded.
        v["lines"] = [("+", 3, "\tmake all")]
        self.assertNotIn("^I", plain(diffview.rows(v, self.t, 60)[0]))

    def test_a_row_wider_than_the_band_says_it_was_cut(self):
        v = self.view()
        v["lines"] = [("+", 1, "y = " + "a" * 200), (" ", 2, "short")]
        r = diffview.rows(v, self.t, 60, depth="truecolor")
        self.assertEqual(render.visible_len(r[0]), 60)
        self.assertEqual(plain(r[0]).rstrip()[-1], "…")
        self.assertNotIn("…", plain(r[1]))

    def test_a_very_long_line_is_drawn_quickly(self):
        """A one-line JSON file: the word diff is quadratic in the line's
        tokens, 15 s at 32 KB, on the worker and on every resize."""
        import time

        a = "{" + ",".join(f'"k{i}":{i}' for i in range(4000)) + "}"
        b = a.replace('"k2000":2000', '"k2000":"x"')
        v = self.view()
        v["lines"] = [("-", 1, a), ("+", 1, b)]
        t0 = time.thread_time()
        diffview.rows(v, self.t, 120, depth="truecolor")
        self.assertLess(time.thread_time() - t0, 0.2 * SLACK)


class _Band(unittest.TestCase):
    """A real Transcript as the sink, the way a turn draws into it."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.t = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        self.cols = 100
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        self.addCleanup(setattr, render, "_console", render._console)
        render.set_width_hook(lambda: self.cols)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None

    def resize(self, cols: int) -> None:
        """What the status line does on a width change."""
        self.cols = cols
        render.resized()
        self.tr.rebake(
            render.width(),
            lambda row, w: render.rebake_row(row, self.t, w),
            lambda src, w, kind: render.rebake_body(src, self.t, w, kind),
        )

    def call(self, display, header, view, result="ok", ok=True):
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


class TheFold(_Band):
    def view(self) -> dict:
        return {
            "kind": "diff",
            "path": "src/roster.py",
            "adds": 1,
            "dels": 1,
            "lines": [
                (" ", 211, "    fd = os.open(path)"),
                ("-", 212, "    os.write(fd, row)"),
                ("+", 212, "    os.send(fd, row)"),
            ],
        }

    def test_the_update_body_is_the_drawn_diff_and_arrives_short(self):
        blk = self.call("Update", "src/roster.py", self.view())
        self.assertFalse(blk.collapsed)
        self.assertTrue(any("212 −" in plain(r) for r in blk.short))
        body = [plain(ln) for ln in blk.lines]
        self.assertTrue(any("212 −     os.write(fd, row)" in b for b in body))
        self.assertTrue(any("212 +     os.send(fd, row)" in b for b in body))
        self.assertIn("+1 −1", plain(blk.summary))

    def test_the_body_is_drawn_again_at_a_new_width(self):
        blk = self.call("Update", "src/roster.py", self.view())
        # Open whole, as a body is read: a click folds the short body
        # and the next opens the fold, which a resize draws again.
        self.tr.toggle(blk)
        self.tr.toggle(blk)
        wide = max(render.visible_len(ln) for ln in blk.lines)
        self.resize(70)
        narrow = max(render.visible_len(ln) for ln in blk.lines)
        self.assertLess(narrow, wide)
        self.assertLessEqual(narrow, render.width())
        self.resize(100)
        self.assertEqual(max(render.visible_len(ln) for ln in blk.lines), wide)

    def test_a_batchs_detail_rows_follow_the_width_too(self):
        for name in ("a.py", "b.py", "c.py"):
            blk = self.call(
                "Read",
                name,
                {"kind": "text", "summary": "1-3 of 3", "items": ["x"]},
            )
        self.assertGreaterEqual(len(blk.lines), 3)
        self.resize(64)
        self.tr.toggle(blk)
        for ln in blk.lines:
            self.assertLessEqual(render.visible_len(ln), render.width())

    def test_a_present_keeps_its_targets_through_a_resize(self):
        path = "/tmp/" + "deep/" * 30 + "chart.png"
        blk = self.call(
            "Present",
            path,
            {"kind": "file", "path": path, "label": "PNG", "size": 10},
        )
        self.resize(60)
        self.tr.toggle(blk)
        self.assertEqual(sorted(blk.targets), list(range(len(blk.lines))))
        self.assertEqual(set(blk.targets.values()), {path})


if __name__ == "__main__":
    unittest.main()
