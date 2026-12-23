"""What a presented file looks like, and how you open it."""

from __future__ import annotations

import os
import re
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import (
    MouseButton,
    MouseEvent,
    MouseEventType,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def png(w: int, h: int, pad: int = 0) -> bytes:
    """A real PNG header with a real IHDR, so `imaging.dimensions` reads it the
    way it reads one off the disk."""

    def chunk(tag: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + tag
            + body
            + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
    if pad:
        out += chunk(b"IDAT", b"\0" * pad)
    return out + chunk(b"IEND", b"")


class _Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def make(self, name: str, data: bytes) -> str:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)


class TheViewDescribesTheFile(_Files):
    """`view()` returned `kind: "text"`, which is why the row said nothing:
    `_summary_for` has no idea what a file is, so it printed back the first 160
    characters of the tool's own sentence."""

    def view(self, path: str):
        from yvsai.tools.present import PresentFile

        tool = PresentFile()
        return tool.view({"path": path}, tool.run(path=path))

    def test_it_is_its_own_kind(self):
        v = self.view(self.make("chart.png", png(1200, 800)))
        self.assertEqual(v["kind"], "file")

    def test_it_carries_the_resolved_path(self):
        p = self.make("chart.png", png(4, 4))
        self.assertEqual(self.view(p)["path"], p)

    def test_it_carries_the_size_in_bytes(self):
        p = self.make("chart.png", png(4, 4))
        self.assertEqual(self.view(p)["size"], os.path.getsize(p))

    def test_it_reads_the_dimensions_of_an_image(self):
        v = self.view(self.make("chart.png", png(1200, 800)))
        self.assertEqual(v["dims"], (1200, 800))

    def test_a_file_that_is_not_an_image_has_none(self):
        v = self.view(self.make("notes.pdf", b"%PDF-1.4\n" + b"x" * 400))
        self.assertIsNone(v["dims"])
        self.assertEqual(v["label"], "PDF")

    def test_a_file_with_no_suffix_still_says_something(self):
        v = self.view(self.make("README", b"hello"))
        self.assertTrue(v["label"].strip(), v)

    def test_a_failure_is_not_described_as_a_file(self):
        # The control. `run` answers `error: no such file: …` for a
        # path that is not there.
        from yvsai.tools.present import PresentFile

        tool = PresentFile()
        gone = str(self.dir / "nope.png")
        v = tool.view({"path": gone}, tool.run(path=gone))
        self.assertTrue(v is None or v.get("kind") != "file", v)


class TheRowSaysWhatArrived(_Files):
    """`_summary_for` is the result column."""

    def summary(self, path: str, cols: int = 120) -> str:
        from yvsai.tools.present import PresentFile
        from yvsai.ui import render

        tool = PresentFile()
        v = tool.view({"path": path}, tool.run(path=path))
        return render._summary_for(v, cols)

    def test_it_names_the_kind_the_dimensions_and_the_size(self):
        got = self.summary(self.make("chart.png", png(1200, 800, pad=48000)))
        self.assertIn("PNG", got)
        self.assertIn("1200×800", got)
        self.assertIn("KB", got.upper())

    def test_it_does_not_say_presented(self):
        got = self.summary(self.make("chart.png", png(8, 8)))
        self.assertNotIn("presented", got.lower())

    def test_it_fits_the_result_column(self):
        from yvsai.ui import fog

        for cols in (60, 80, 100, 120, 160):
            with self.subTest(cols=cols):
                got = self.summary(
                    self.make(f"c{cols}.png", png(1200, 800)), cols
                )
                _arg_w, res_w = fog.fields(cols)
                self.assertLessEqual(fog.visible_len(got), res_w, got)

    def test_the_dimensions_survive_a_narrow_terminal(self):
        # Size is the part that goes when there is no room: "how big is
        # the picture" is what a user asks of an image, and the bytes
        # are one `ls` away.
        got = self.summary(self.make("chart.png", png(1200, 800)), 60)
        self.assertIn("1200×800", got)

    def test_a_small_file_is_bytes_not_zero_kilobytes(self):
        got = self.summary(self.make("tiny.txt", b"hi"))
        self.assertNotIn("0 KB", got)
        self.assertIn("B", got)


class TheBodyCarriesTheWholePath(_Files):
    """The header column elides; the body must not."""

    def body(self, path: str, cols: int = 80) -> list[str]:
        from yvsai.tools.present import PresentFile
        from yvsai.ui import render, theme

        tool = PresentFile()
        v = tool.view({"path": path}, tool.run(path=path))
        rows = render._body_rows(theme.get(theme.DEFAULT), v, True, "", cols)
        return [_ANSI.sub("", r) for r in rows]

    def long_path(self) -> str:
        return self.make(
            "generated/reports/quarterly/chart-2026-q3-final.png",
            png(1200, 800),
        )

    def test_the_header_really_does_elide_it(self):
        from yvsai.ui import fog

        p = self.long_path()
        row = fog.Row("⧫", "Present", p, "PNG")
        self.assertIn("…", fog.plain(row, 80))

    def test_and_the_body_gives_it_back_in_full(self):
        p = self.long_path()
        self.assertTrue(
            any(p in row for row in self.body(p)),
            f"the full path is nowhere in {self.body(p)}",
        )

    def test_the_body_does_not_restate_the_header(self):
        p = self.make("chart.png", png(1200, 800))
        text = " ".join(self.body(p))
        self.assertNotIn("presented", text.lower())

    def test_it_says_the_row_can_be_clicked(self):
        p = self.make("chart.png", png(1200, 800))
        self.assertIn("click", " ".join(self.body(p)).lower())


class TheBlockKnowsItsFile(_Files):
    """Where the click's target comes from, and why it is not the text."""

    def setUp(self):
        super().setUp()
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.render = render
        self.theme = theme.get(theme.DEFAULT)
        self.tr = Transcript()
        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])
        render.set_width_hook(lambda: 100)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        render.end_batch()
        self.addCleanup(render.end_batch)
        render._prev_group = None

    def present(self, path: str):
        """One present_file call, driven the way a turn drives it."""
        from yvsai.tools.present import PresentFile

        tool = PresentFile()
        result = tool.run(path=path)
        view = tool.view({"path": path}, result)
        self.render.tool_start("Present", path, self.theme)
        self.render.tool_block(
            "Present",
            path,
            result,
            self.theme,
            ok=True,
            header_printed=True,
            view=view,
        )
        return next(iter(self.tr.blocks.values()))

    def test_the_block_records_the_path(self):
        p = self.make("chart.png", png(8, 8))
        blk = self.present(p)
        self.assertIn(p, set(blk.targets.values()), blk.targets)

    def test_every_body_row_of_that_call_points_at_it(self):
        p = self.make("chart.png", png(8, 8))
        blk = self.present(p)
        self.assertEqual(
            sorted(blk.targets), list(range(len(blk.lines))), blk.targets
        )

    def test_an_ordinary_tool_records_nothing(self):
        # The control. A grep's body is text somebody else wrote; only
        # a row whose target this program chose gets one.
        self.render.tool_start("Bash", "ls", self.theme)
        self.render.tool_block(
            "Bash",
            "ls",
            "a\nb\n",
            self.theme,
            ok=True,
            header_printed=True,
            view={"kind": "exit", "code": 0, "lines": 2, "tail": ["a", "b"]},
        )
        blk = next(iter(self.tr.blocks.values()))
        self.assertFalse(blk.targets)

    def test_two_presents_in_one_batch_keep_their_own_paths(self):
        # A batch is one verb over several arguments. Mapping the whole
        # block to one path would open the wrong file for every call
        # but the last.
        a = self.make("one.png", png(4, 4))
        b = self.make("two.png", png(4, 4))
        self.present(a)
        blk = self.present(b)
        self.assertEqual({a, b}, set(blk.targets.values()), blk.targets)

    def test_the_row_showing_a_path_is_mapped_to_that_path(self):
        # The claim, stated so a single target for the whole block
        # fails it: the row that SHOWS one.png opens one.png, not
        # whichever call happened to be last.
        a = self.make("one.png", png(4, 4))
        b = self.make("two.png", png(4, 4))
        self.present(a)
        blk = self.present(b)
        seen = 0
        for i, raw in enumerate(blk.lines):
            plain = _ANSI.sub("", raw)
            for path in (a, b):
                if path in plain:
                    seen += 1
                    self.assertEqual(blk.targets.get(i), path, plain)
        self.assertGreaterEqual(seen, 2, "no row carried a full path")


class TheTranscriptAnswersWhereAClickLands(_Files):
    """`target_at_line` is the hit-test, and it walks the way `block_at_line`
    walks."""

    def setUp(self):
        super().setUp()
        from yvsai.ui.screen import Transcript

        self.tr = Transcript()

    def block(self, targets: dict[int, str]):
        return self.tr.add_block(
            "call",
            ["  body one", "  body two"],
            "  head",
            targets=targets,
        )

    def test_a_body_row_answers_with_its_target(self):
        blk = self.block({0: "/tmp/a.png", 1: "/tmp/a.png"})
        blk.collapsed = False
        rows = self.tr._compose().split("\n")
        head = rows.index("  head")
        self.assertEqual(self.tr.target_at_line(head + 1), "/tmp/a.png")

    def test_the_header_does_not(self):
        # Clicking the header toggles the fold, and it must keep doing
        # exactly that: two meanings on one row is a row you cannot
        # use.
        blk = self.block({0: "/tmp/a.png"})
        blk.collapsed = False
        rows = self.tr._compose().split("\n")
        head = rows.index("  head")
        self.assertIsNone(self.tr.target_at_line(head))

    def test_a_folded_block_offers_nothing(self):
        # There is no body on screen to click.
        self.block({0: "/tmp/a.png"})
        for i in range(self.tr.line_count()):
            with self.subTest(line=i):
                self.assertIsNone(self.tr.target_at_line(i))

    def test_a_plain_line_offers_nothing(self):
        self.tr.write("just some text\n")
        self.assertIsNone(self.tr.target_at_line(0))

    def test_out_of_range_is_not_an_error(self):
        self.assertIsNone(self.tr.target_at_line(-1))
        self.assertIsNone(self.tr.target_at_line(9999))


class ABareClickOpensIt(_Files):
    """The mouse handler, and the line it must not cross."""

    def setUp(self):
        super().setUp()
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.tr = Transcript()
        self.opened: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(self.dir / "h"), self.tr
        )
        self.screen.open_link = lambda target: (
            self.opened.append(target) or True
        )

    def press(self, y: int, x: int = 4):
        self.screen._on_mouse(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=MouseEventType.MOUSE_DOWN,
                button=MouseButton.LEFT,
                modifiers=frozenset(),
            )
        )

    def release(self, y: int, x: int = 4, mods=()):
        return self.screen._on_mouse(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=MouseEventType.MOUSE_UP,
                button=MouseButton.LEFT,
                modifiers=frozenset(mods),
            )
        )

    def click(self, y: int, x: int = 4, mods=()):
        # A press and a release. A release with no press of the
        # transcript's is nobody's click (`Screen._mouse_report`).
        self.press(y, x)
        return self.release(y, x, mods)

    def a_present(self, path: str):
        blk = self.tr.add_block(
            "call",
            [f"  {path}", "  click to open"],
            "  ⧫ Present",
            targets={0: path, 1: path},
        )
        blk.collapsed = False
        rows = self.tr._compose().split("\n")
        return rows.index("  ⧫ Present")

    def test_a_click_on_the_body_opens_the_file(self):
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.click(head + 1)
        self.assertEqual(self.opened, [p])

    def test_no_modifier_is_needed(self):
        # The whole point of the feature: "an easy click".
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.click(head + 2, mods=())
        self.assertEqual(self.opened, [p])

    def test_the_header_still_toggles_the_fold(self):
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        blk = next(iter(self.tr.blocks.values()))
        self.click(head)
        self.assertTrue(blk.collapsed)
        self.assertEqual(self.opened, [])

    def test_a_bare_click_on_a_path_in_text_opens_it_now(self):
        p = self.make("elsewhere.png", png(4, 4))
        self.tr.write(f"the model said to look at {p}\n")
        self.click(0, x=30)
        self.assertEqual(self.opened, [p])

    def test_a_drag_that_ends_on_the_row_does_not_open(self):
        # Releasing the mouse after selecting text must not launch
        # anything. The press is what says "this row".
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.press(head + 4)
        self.release(head + 1)
        self.assertEqual(self.opened, [])

    def test_but_a_press_and_release_on_the_row_does(self):
        # The control for the one above: the guard must not swallow an
        # ordinary click, which is a MOUSE_DOWN and a MOUSE_UP on the
        # same row.
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.press(head + 1)
        self.release(head + 1)
        self.assertEqual(self.opened, [p])

    def test_a_release_with_no_press_opens_nothing(self):
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.release(head + 1)
        self.assertEqual(self.opened, [])

    def test_a_stale_press_is_not_held_against_the_next_click(self):
        # The press is CONSUMED by the release that follows it.
        p = self.make("chart.png", png(4, 4))
        head = self.a_present(p)
        self.press(head + 4)
        self.release(head + 1)  # the drag, refused
        self.click(head + 1)  # an ordinary click after it
        self.assertEqual(self.opened, [p])


class AnElidedPathIsNotAPath(_Files):
    """The other half of the scraping bug, and it is NOT fixed by
    `Block.targets`."""

    def setUp(self):
        super().setUp()
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.tr = Transcript()
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(self.dir / "h"), self.tr
        )

    def a_row(self, path: str, cols: int = 80) -> str:
        from yvsai.ui import fog

        self.tr.write(fog.plain(fog.Row("⧫", "Read", path, "1-12"), cols))
        self.tr.write("\n")
        return _ANSI.sub("", self.tr._compose().split("\n")[0])

    def test_the_row_really_elides_a_long_path(self):
        # The premise. Without it the refusal below is about nothing.
        p = self.make(
            "generated/reports/quarterly/chart-2026-q3-final.png",
            png(4, 4),
        )
        self.assertIn("…", self.a_row(p))

    def test_and_the_hit_test_refuses_the_elided_token(self):
        p = self.make(
            "generated/reports/quarterly/chart-2026-q3-final.png",
            png(4, 4),
        )
        self.a_row(p)
        self.assertIsNone(self.screen._link_at(0, 20))

    def test_a_path_that_fits_still_resolves(self):
        # The control, and it is the one that matters: skipping every
        # token with an ellipsis in it must not turn the whole feature
        # off.
        p = self.make("chart.png", png(4, 4))
        self.a_row(p)
        got = self.screen._link_at(0, 20)
        self.assertEqual(got, p)


class TheKeysSayItExists(unittest.TestCase):
    """`^P panel` sat on the status line bound to nothing for months."""

    def rows(self):
        from yvsai.ui import keymap

        return [(k.key, k.what) for k in keymap.BINDINGS]

    def test_the_click_is_declared(self):
        text = " ".join(f"{a} {b}" for a, b in self.rows()).lower()
        self.assertIn("click", text)

    def test_it_says_a_present_row_opens_the_file(self):
        text = " ".join(f"{a} {b}" for a, b in self.rows()).lower()
        self.assertIn("open", text)


class TheMeasurerSeesAHyperlinkAsItsText(unittest.TestCase):
    """An OSC 8 hyperlink is the cells of its text and none of its URL."""

    LINK = "\x1b]8;;file:///tmp/chart.png\x1b\\chart.png\x1b]8;;\x1b\\"

    def test_the_link_text_is_nine_cells(self):
        self.assertEqual(len("chart.png"), 9)

    def test_the_measurer_sees_only_the_text(self):
        from yvsai.ui.render import visible_len

        self.assertEqual(visible_len(self.LINK), 9)


if __name__ == "__main__":
    unittest.main()
