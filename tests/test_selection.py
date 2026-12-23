"""A drag over the transcript selects, and the release copies it clean."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import (
    MouseButton,
    MouseEvent,
    MouseEventType,
)

from tests.test_code_blocks import _Answer
from yvsai.ui import find, render

PARA = (
    "The gold price moved twice today, once at the open and once after "
    "the central bank spoke, and the second move undid most of the first "
    "one by the close of trading in London."
)
URL = "https://example.com/docs/" + "segment/" * 12 + "end"


class _Selecting(_Answer):
    def setUp(self):
        super().setUp()
        from yvsai.ui import theme
        from yvsai.ui.screen import Screen

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sc = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), self.tr
        )
        self.copied: list[str] = []
        self.sc.clip_write = self.copied.append
        self.opened: list[str] = []
        self.sc.open_link = lambda t: self.opened.append(t) or True
        self.said: list[str] = []

        class _Toasts:
            def push(inner, mark, title, lines=(), *a, **kw):
                self.said.append(" · ".join([title, *lines]))

            def standing(inner):
                return None

        self.sc.toasts = _Toasts()

    def rows(self) -> list[str]:
        return self.tr._compose().split("\n")

    def where(self, needle: str) -> tuple[int, int]:
        for y, row in enumerate(self.rows()):
            x = find.plain(row).find(needle)
            if x >= 0:
                return y, x
        raise AssertionError(
            f"{needle!r} on no row:\n" + "\n".join(self.rows())
        )

    def mouse(self, kind, y, x, button=MouseButton.LEFT):
        return self.sc._on_mouse(
            MouseEvent(
                position=Point(x=x, y=y),
                event_type=kind,
                button=button,
                modifiers=frozenset(),
            )
        )

    def drag(self, a: tuple[int, int], b: tuple[int, int]) -> None:
        self.mouse(MouseEventType.MOUSE_DOWN, *a)
        mid = ((a[0] + b[0]) // 2, 1)
        self.mouse(MouseEventType.MOUSE_MOVE, *mid)
        self.mouse(MouseEventType.MOUSE_MOVE, *b)
        self.mouse(MouseEventType.MOUSE_UP, *b)

    def band(self) -> None:
        """A turn as the transcript holds it: a user line, a fold row on the
        rail, a tool row, and an answer long enough to wrap."""
        from yvsai.ui import fog

        self.tr.write("  what is gold doing\n")
        self.tr.add_block(
            "reasoning",
            ["    First the price."],
            fog.plain(fog.Row("✵", "Think", "First the price.", "0.9s ⋯"), 76),
        )
        self.tr.write(
            fog.plain(fog.Row("⧫", "Bash", "curl -s goldprice", "exit 0"), 76)
            + "\n"
        )
        self.say(PARA + "\n")


class TheCopy(_Selecting):
    def test_the_premise_the_answer_wraps(self):
        self.band()
        y, _ = self.where("The gold price")
        self.assertNotIn("London", find.plain(self.rows()[y]))

    def test_a_drag_over_the_band_copies_clean_text(self):
        self.band()
        top = self.where("what is gold")
        end_y, end_x = self.where("London.")
        self.drag((top[0], 0), (end_y, end_x + len("London.") - 1))
        self.assertEqual(len(self.copied), 1)
        got = self.copied[0]
        for mark in ("┆", "⧫", "✵", "⋯", "▎"):
            self.assertNotIn(mark, got)
        lines = got.split("\n")
        self.assertEqual(lines[0], "what is gold doing")
        self.assertTrue(lines[1].startswith("Think"), lines)
        self.assertIn("0.9s", lines[1])
        self.assertTrue(lines[2].startswith("Bash"), lines)
        self.assertIn("exit 0", lines[2])
        # The paragraph, one line again, exactly as the model wrote it.
        self.assertIn(PARA, lines)

    def test_the_toast_counts_lines_and_characters(self):
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + len("The gold") - 1))
        self.assertEqual(self.copied, ["The gold"])
        self.assertEqual(self.said, ["copied 1 line · 8 characters"])

    def test_a_click_is_never_a_selection(self):
        self.band()
        y, x = self.where("The gold price")
        self.mouse(MouseEventType.MOUSE_DOWN, y, x)
        self.mouse(MouseEventType.MOUSE_UP, y, x)
        self.assertEqual(self.copied, [])
        self.assertFalse(self.sc.selection.active)

    def test_an_address_broken_at_the_width_comes_back_whole(self):
        self.say(f"See {URL} today.\n")
        a = self.where("See")
        b = self.where("today.")
        self.drag(a, (b[0], b[1] + len("today.") - 1))
        self.assertEqual(self.copied, [f"See {URL} today."])

    def test_a_drag_that_ends_on_a_fold_head_does_not_fold_it(self):
        self.band()
        blk = next(iter(self.tr.blocks.values()))
        was = blk.collapsed
        y, _ = self.where("Think")
        self.drag((y - 1, 2), (y, 8))
        self.assertEqual(blk.collapsed, was)
        self.assertEqual(self.opened, [])

    def test_a_lost_release_ends_the_drag_at_the_next_motion(self):
        self.band()
        y, x = self.where("The gold price")
        self.mouse(MouseEventType.MOUSE_DOWN, y, x)
        self.mouse(MouseEventType.MOUSE_MOVE, y, x + 7)
        self.mouse(MouseEventType.MOUSE_MOVE, y + 1, 2, MouseButton.NONE)
        self.assertFalse(self.sc.selection.dragging)
        self.assertEqual(self.copied, ["The gold"])

    def test_above_the_baked_seam_too(self):
        self.say(PARA + "\n")
        self.say(f"See {URL} today.\n")
        for i in range(self.tr.TAIL + 50):
            self.tr.write(f"  filler row {i}\n")
        get_line, count = self.tr.rows()
        self.assertGreater(count, self.tr.TAIL + 50)
        a = self.where("The gold price")
        b = self.where("London.")
        self.drag(a, (b[0], b[1] + len("London.") - 1))
        self.assertEqual(self.copied, [PARA])
        y, x = self.where("https://example.com")
        self.assertEqual(self.sc._link_at(y, x + 3), URL)

    def test_a_drag_over_an_address_does_not_open_it(self):
        self.say("Read https://example.com/a here.\nAnd more prose.\n")
        a = self.where("And more")
        b = self.where("example.com")
        self.drag(a, b)
        self.assertEqual(self.opened, [])
        self.assertEqual(len(self.copied), 1)


class TheHighlight(_Selecting):
    def frags(self, y: int) -> list:
        from yvsai.ui.screen import _ScrollControl

        ctl = _ScrollControl(self.sc, text="")
        return ctl.create_content(80, 40).get_line(y)

    def styled(self, y: int) -> str:
        return "".join(
            f[1]
            for f in self.frags(y)
            if "reverse" in f[0] and "ZeroWidthEscape" not in f[0]
        )

    def test_the_selected_cells_are_reverse_video(self):
        self.band()
        y, x = self.where("The gold price")
        self.mouse(MouseEventType.MOUSE_DOWN, y, x)
        self.mouse(MouseEventType.MOUSE_MOVE, y, x + 7)
        self.assertEqual(self.styled(y), "The gold")

    def test_and_under_no_color_too(self):
        os.environ["NO_COLOR"] = "1"
        self.addCleanup(os.environ.pop, "NO_COLOR", None)
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + 7))
        self.assertEqual(self.styled(y), "The gold")

    def test_it_stays_after_the_release_and_a_click_clears_it(self):
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + 7))
        self.assertEqual(self.styled(y), "The gold")
        self.mouse(MouseEventType.MOUSE_DOWN, y, 0)
        self.mouse(MouseEventType.MOUSE_UP, y, 0)
        self.assertEqual(self.styled(y), "")

    def test_a_row_that_changed_under_it_is_not_painted(self):
        # The buffer moves under a selection and a highlight left on
        # its old columns would paint other text.
        self.say(PARA + "\n")
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + 7))
        with self.tr._lock:
            self.tr.lines.insert(0, "somebody else's row, now on top")
            self.tr._touch(0)
        self.assertEqual(self.styled(y), "")
        self.assertEqual(self.styled(y + 1), "")


class _Keys(_Selecting):
    def setUp(self):
        super().setUp()
        self.stopped: list[int] = []
        self.sc.on_interrupt = lambda: self.stopped.append(1)

    def press(self, key):
        from prompt_toolkit.keys import Keys

        kb = self.sc.app.key_bindings
        k = {
            "escape": Keys.Escape,
            "c-c": Keys.ControlC,
            "c-v": Keys.ControlV,
        }[key]
        matches = [b for b in kb.get_bindings_for_keys((k,)) if b.filter()]
        self.assertTrue(matches, f"nothing is bound to {key}")
        sc = self.sc

        class _Event:
            app = sc.app
            current_buffer = sc.input.buffer

        matches[-1].call(_Event())


CODE = "def f(x):\n    return x  +  1\n\n\n    y = 2"


class ACodeBlockCopiesAsCode(_Selecting):
    """A drag over a fenced block copies the code: not its `N │` gutter, not
    the frame's caps, its indent whole and its blank lines kept, a row cropped
    at the frame copied in full."""

    def answer(self, code: str = CODE, lang: str = "python") -> None:
        self.say(f"Run this:\n\n```{lang}\n{code}\n```\n\nand then done.\n")

    def test_the_whole_block_is_the_source_byte_for_byte(self):
        self.answer()
        top = self.where("python")
        y1 = max(
            y for y, r in enumerate(self.rows()) if "\u25e3" in find.plain(r)
        )
        self.drag((top[0], 0), (y1, 70))
        self.assertEqual(self.copied, [CODE])

    def test_prose_round_it_keeps_its_own_lines(self):
        self.answer()
        y0, x0 = self.where("Run this")
        y1, x1 = self.where("done.")
        self.drag((y0, x0), (y1, x1 + 4))
        self.assertEqual(
            self.copied, [f"Run this:\n\n{CODE}\n\nand then done."]
        )

    def test_a_drag_begun_inside_the_gutter_starts_at_the_code(self):
        self.answer()
        y, _ = self.where("def f(x)")
        y1, x1 = self.where("return x")
        self.drag((y, 0), (y1, x1 + len("return x") - 1))
        self.assertEqual(self.copied, ["def f(x):\n    return x"])

    def test_let_go_in_the_last_row_s_gutter_takes_none_of_it(self):
        self.answer()
        y, x = self.where("def f(x)")
        y1, _ = self.where("return x")
        self.drag((y, x), (y1, 1))
        self.assertEqual(self.copied, ["def f(x):"])

    def test_a_line_cropped_at_the_frame_copies_whole(self):
        long = "x = " + " + ".join(f"value_{i}" for i in range(20))
        self.answer(long)
        y, _ = self.where("x = value_0")
        self.assertNotIn("value_19", find.plain(self.rows()[y]))
        self.drag((y, 0), (y, 79))
        self.assertEqual(self.copied, [long])

    def test_a_table_copies_as_its_aligned_text(self):
        self.say(
            "| name | price |\n|---|---:|\n| gold | 3,652 |\n| silver | 41 |\n"
        )
        y0, _ = self.where("name")
        y1, x1 = self.where("silver")
        self.drag((y0, 0), (y1, 60))
        got = self.copied[0].split("\n")
        self.assertEqual(got[0].split(), ["name", "price"])
        # Aligned: the numbers end in one column.
        ends = [len(r.rstrip()) for r in got if "gold" in r or "silver" in r]
        self.assertEqual(len(set(ends)), 1, got)


class WhatACopyCarries(_Selecting):
    """A copy is the model's text, and it can hold characters a terminal does
    not show: a bidi override that reorders code where it is pasted, a
    zero-width space inside a word, a line separator."""

    def test_format_characters_and_separators_are_not_copied(self):
        self.tr.write("  let ok\u202e = 1;\u200b done\u2028x\n")
        y, x = self.where("let")
        self.drag((y, x), (y, 79))
        self.assertEqual(self.copied, ["let ok = 1; donex"])

    def test_a_copy_too_large_for_the_terminal_says_so(self):
        from yvsai.ui import clipboard

        self.sc.clip_write = lambda text: self.copied.append(text) or ["xclip"]
        big = "y" * (clipboard.OSC52_MAX // 4 * 3 + 10)
        self.sc._copy_text(big)
        self.assertTrue(
            any("too large for the terminal" in s for s in self.said),
            self.said,
        )
        self.said.clear()
        self.sc._copy_text("small")
        self.assertFalse(any("too large" in s for s in self.said), self.said)


class AnotherButtonAfterADrag(_Selecting):
    """A drag left `moved` set, so a right or middle press and release anywhere
    re-ran the copy over the old span against whatever rows were there by then
    (`/tmp/rvw/probe_moved.py`, the review's finding 3)."""

    def test_a_right_click_copies_nothing_nobody_selected(self):
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y + 1, 20))
        n = len(self.copied)
        self.tr.clear()
        # Rows enough that the old span still covers some of them.
        self.tr.write(
            "".join(f"  totally different row {i}\n" for i in range(12))
        )
        r = self.where("row 0")
        for b in (MouseButton.RIGHT, MouseButton.MIDDLE):
            self.mouse(MouseEventType.MOUSE_DOWN, *r, button=b)
            self.mouse(MouseEventType.MOUSE_UP, *r, button=b)
        self.assertEqual(self.copied[n:], [])


class ASelectionOutlivesNothing(_Keys):
    """Once the rows stop meaning that it is gone, and never takes Escape or ^C
    from what is in front of you."""

    def select(self):
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + 7))
        self.copied.clear()
        self.said.clear()

    def test_a_new_conversation_takes_it_and_escape_stops_the_turn(self):
        from yvsai.ui import keymap

        self.select()
        self.tr.clear()  # what /new, /resume and /rewind do
        self.tr.write("  a new conversation\n")
        self.sc.busy = True
        self.assertEqual(self.sc.context(), keymap.Ctx.BUSY)
        self.press("escape")
        self.assertEqual(self.stopped, [1])

    def test_ctrl_c_under_a_card_then_refuses_the_card(self):
        self.select()
        self.tr.clear()
        self.tr.write("  a new conversation\n")
        answered = []
        self.sc._appr = {"command": "rm -rf build"}
        self.addCleanup(setattr, self.sc, "_appr", None)
        self.sc._resolve_approval = answered.append
        self.press("c-c")
        self.assertEqual(self.copied, [])
        self.assertEqual(answered, ["deny"])

    def test_a_trim_at_the_cap_takes_it(self):
        self.select()
        self.tr.max_lines = 40
        self.tr.write("".join(f"  row {i}\n" for i in range(60)))
        self.assertFalse(self.sc._selection_live())
        self.assertFalse(self.sc.selection.active)

    def test_rows_that_moved_take_it(self):
        self.select()
        # The fold above it opened: every row below moved down one.
        blk = next(b for b in self.tr.blocks.values() if b.kind == "reasoning")
        self.tr.toggle(blk)
        self.assertFalse(self.sc._selection_live())

    def test_a_resize_takes_it(self):
        self.sc.width = lambda: 80
        self.sc.body_width = lambda: 80
        self.sc._status_line()
        self.select()
        self.assertTrue(self.sc._selection_live())
        self.sc.width = lambda: 100
        self.sc.body_width = lambda: 100
        self.sc._status_line()
        self.assertFalse(self.sc.selection.active)

    def test_a_line_sent_takes_it(self):
        self.select()
        sent = []
        self.sc.on_submit = sent.append
        self.sc.input.buffer.text = "next question"
        self.sc._submit_text(self.sc.input.buffer)
        self.assertEqual(sent, ["next question"])
        self.assertFalse(self.sc.selection.active)

    def test_a_panel_over_it_takes_escape_first(self):
        from yvsai.ui import keymap

        self.select()
        self.sc._aside = {"title": "panel", "lines": ["a"], "scroll": 0}
        self.assertEqual(self.sc.context(), keymap.Ctx.ASIDE)
        self.press("escape")
        self.assertIsNone(self.sc._aside)
        self.assertTrue(self.sc.selection.active)
        self.assertEqual(self.sc.context(), keymap.Ctx.SELECTION)

    def test_behind_the_board_ctrl_c_copies_nothing(self):
        class _Board:
            takes_keys = True

            def escape(self):
                pass

        self.select()
        self.sc.slots["over"].append(_Board())
        self.addCleanup(self.sc.slots["over"].clear)
        self.press("c-c")
        self.assertEqual(self.copied, [])

    def test_a_blank_row_that_still_matches_shows_nothing(self):
        from yvsai.ui.selection import Selection

        s = Selection()
        s.anchor, s.head = (5, 0), (6, 3)
        s._seen = {5: "", 6: "abc"}
        rows = {5: [("", "")], 6: [("", "xyz")]}
        self.assertFalse(s.showing(lambda i: rows.get(i, []), 10))
        rows[6] = [("", "abc")]
        self.assertTrue(s.showing(lambda i: rows.get(i, []), 10))


class TheKeys(_Keys):
    """^C copies a selection and clears it, and stops nothing; Escape clears it
    as a view's rung, and the footer says both."""

    def select(self):
        self.band()
        y, x = self.where("The gold price")
        self.drag((y, x), (y, x + 7))
        self.copied.clear()
        self.said.clear()

    def test_ctrl_c_copies_and_clears_and_stops_nothing(self):
        from yvsai.ui import keymap

        self.sc.busy = True
        self.select()
        self.assertEqual(self.sc.context(), keymap.Ctx.SELECTION)
        self.press("c-c")
        self.assertEqual(self.copied, ["The gold"])
        self.assertEqual(self.said, ["copied 1 line · 8 characters"])
        self.assertFalse(self.sc.selection.active)
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.sc.context(), keymap.Ctx.BUSY)

    def test_without_one_ctrl_c_is_the_ladder_it_was(self):
        self.sc.busy = True
        self.band()
        self.press("c-c")
        self.assertEqual(self.copied, [])
        self.assertEqual(self.stopped, [1])

    def test_escape_clears_it_and_the_turn_runs_on(self):
        self.sc.busy = True
        self.select()
        self.press("escape")
        self.assertFalse(self.sc.selection.active)
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.copied, [])
        self.press("escape")
        self.assertEqual(self.stopped, [1])

    def test_a_card_is_still_what_escape_answers(self):
        from yvsai.ui import keymap

        self.select()
        self.sc._appr = {"command": "rm -rf build"}
        self.addCleanup(setattr, self.sc, "_appr", None)
        self.assertEqual(self.sc.context(), keymap.Ctx.APPROVAL)

    def test_ctrl_c_under_a_card_copies_and_refuses_nothing(self):
        # Ctrl-C refuses an approval card.
        self.select()
        answered = []
        self.sc._appr = {"command": "rm -rf build"}
        self.addCleanup(setattr, self.sc, "_appr", None)
        self.sc._resolve_approval = answered.append
        self.press("c-c")
        self.assertEqual(self.copied, ["The gold"])
        self.assertEqual(answered, [])
        self.press("c-c")
        self.assertEqual(answered, ["deny"])

    def test_a_copy_reaches_ctrl_v_with_no_desktop_tool(self):
        from unittest import mock

        from yvsai.core import imaging
        from yvsai.ui import clipboard

        self.select()
        self.press("c-c")
        self.enterContext(
            mock.patch.object(imaging, "clipboard_image", lambda: None)
        )
        self.enterContext(
            mock.patch.object(clipboard, "read", lambda **kw: None)
        )
        self.press("c-v")
        self.assertEqual(self.sc.input.buffer.text, "The gold")

    def test_a_panel_over_it_keeps_the_corner_clear(self):
        self.select()
        self.assertTrue(self.sc.corner_free())
        self.sc._help = True
        self.addCleanup(setattr, self.sc, "_help", False)
        self.assertFalse(self.sc.corner_free())

    def test_the_footer_says_both_and_the_corner_still_draws(self):
        from yvsai.ui import keymap

        self.select()
        keys = {(k.key, k.what) for k in keymap.footer(keymap.Ctx.SELECTION)}
        self.assertIn(("esc", "clear the selection"), keys)
        self.assertIn(("^C", "copy the selection"), keys)
        # The copy's own toast is drawn with the selection still up.
        self.assertTrue(self.sc.corner_free())


class TheComposer(_Keys):
    """A drag in the composer is prompt_toolkit's own selection, and ^C copies
    it to the desktop rather than clearing the line under it."""

    def test_ctrl_c_copies_what_is_selected_and_keeps_the_line(self):
        from prompt_toolkit.document import Document

        buf = self.sc.input.buffer
        buf.document = Document("keep this line", 0)
        buf.start_selection()
        buf.cursor_position = len("keep")
        want = buf.document.cut_selection()[1].text
        self.press("c-c")
        self.assertEqual(self.copied, [want])
        self.assertEqual(buf.text, "keep this line")
        self.assertIsNone(buf.selection_state)
        self.assertEqual(self.stopped, [])


class CtrlV(_Keys):
    """^V reads the desktop's clipboard."""

    def setUp(self):
        super().setUp()
        from unittest import mock

        from yvsai.core import imaging
        from yvsai.ui import clipboard

        self.image = None
        self.text = None
        self.enterContext(
            mock.patch.object(imaging, "clipboard_image", lambda: self.image)
        )
        self.enterContext(
            mock.patch.object(clipboard, "read", lambda **kw: self.text)
        )
        self.buf = self.sc.input.buffer

    def test_the_desktop_s_text_goes_in_at_the_cursor(self):
        from prompt_toolkit.document import Document

        self.buf.document = Document("before  after", len("before "))
        self.text = "line one\r\nline two\x1b[31m"
        self.press("c-v")
        self.assertEqual(self.buf.text, "before line one\nline two[31m after")

    def test_an_image_is_still_attached(self):
        self.image = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
        self.text = "never asked for"
        got = []
        self.sc.on_image = lambda data: got.append(data) or 1
        # Typed with no event: a buffer's insert asks its completer,
        # and there is no loop running here to ask it on.
        buf = self.buf
        orig = type(buf).insert_text
        buf.insert_text = lambda t, **kw: orig(buf, t, fire_event=False)
        self.press("c-v")
        self.assertEqual(got, [self.image])
        self.assertNotIn("never asked", self.buf.text)

    def test_a_reader_that_hangs_holds_the_keys_for_a_moment_only(self):
        import threading

        from yvsai.ui import screen as screen_mod

        gate = threading.Event()
        self.addCleanup(gate.set)
        from unittest import mock

        from yvsai.ui import clipboard

        def hang(**kw):
            gate.wait(30)
            return "late"

        self.enterContext(mock.patch.object(clipboard, "read", hang))
        notes = []
        self.enterContext(
            mock.patch(
                "yvsai.ui.render.warn", lambda msg, *a, **k: notes.append(msg)
            )
        )
        t0 = time.monotonic()
        self.press("c-v")
        self.assertLess(time.monotonic() - t0, screen_mod.PASTE_WAIT + 1.0)
        self.assertEqual(self.buf.text, "")
        self.assertTrue(any("did not answer" in n for n in notes), notes)
        gate.set()
        time.sleep(0.1)
        self.assertEqual(self.buf.text, "")

    def test_a_clipboard_too_large_pastes_nothing_and_says_so(self):
        from unittest import mock

        from yvsai.ui import clipboard

        def big(**kw):
            raise clipboard.TooLarge(5 << 20)

        self.enterContext(mock.patch.object(clipboard, "read", big))
        notes = []
        self.enterContext(
            mock.patch(
                "yvsai.ui.render.warn", lambda msg, *a, **k: notes.append(msg)
            )
        )
        self.press("c-v")
        self.assertEqual(self.buf.text, "")
        self.assertTrue(any("too large" in n for n in notes), notes)

    def test_with_nothing_on_it_the_app_s_own_still_pastes(self):
        from prompt_toolkit.clipboard import ClipboardData

        self.sc.app.clipboard.set_data(ClipboardData("yanked"))
        self.press("c-v")
        self.assertEqual(self.buf.text, "yanked")


class TheMarker(_Selecting):
    def test_a_row_the_writer_broke_ends_with_it(self):
        self.say(PARA + "\n")
        broke = [ln for ln in self.tr.lines if ln.endswith(render.SOFT)]
        self.assertTrue(broke, self.tr.lines)
        # And the paragraph's last row does not: that line break is the
        # model's own.
        last = [ln for ln in self.tr.lines if "London" in ln][0]
        self.assertFalse(last.endswith(render.SOFT))

    def test_a_tail_held_for_its_markup_is_marked_too(self):
        self.say(PARA + " Then it closed **up three points** on the day.\n")
        broke = [ln for ln in self.tr.lines if ln.endswith(render.SOFT)]
        self.assertGreaterEqual(len(broke), 3, self.tr.lines)
        y, x = self.where("The gold price")
        # The last word is looked for alone: where the row breaks
        # inside "on the day." is the writer's to choose, and the copy
        # must not care.
        end = self.where("day.")
        self.drag((y, x), (end[0], end[1] + len("day.") - 1))
        self.assertEqual(
            self.copied,
            [PARA + " Then it closed up three points on the day."],
        )

    def test_no_marker_off_the_screen(self):
        render.set_transcript(None)
        self.say(PARA + "\n")
        self.assertNotIn(render.SOFT, "".join(self.tr.lines))

    def test_the_marker_measures_nothing(self):
        self.assertEqual(render.visible_len("ab" + render.SOFT), 2)
        self.assertEqual(find.plain("ab" + render.SOFT), "ab")


if __name__ == "__main__":
    unittest.main()
