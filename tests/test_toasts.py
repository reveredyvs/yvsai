"""Toasts: notices that rise in the corner and sink back."""

from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prompt_toolkit.application.current import create_app_session, set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.layout.mouse_handlers import MouseHandlers
from prompt_toolkit.layout.screen import Screen as PScreen
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import keymap, sidebar, theme, toasts
from yvsai.ui.screen import Screen, Transcript


class Clock:
    def __init__(self):
        self.now = 0.0
        self.asked: list[tuple[float, object, tuple]] = []

    def __call__(self, delay, fn, *args):
        self.asked.append((self.now + delay, fn, args))

    def run(self, upto: float | None = None) -> int:
        """Move the clock to `upto` (to the end of everything, with no `upto`),
        running what falls due in order."""
        n = 0
        while True:
            due = [a for a in self.asked if upto is None or a[0] <= upto]
            if not due:
                if upto is not None:
                    self.now = max(self.now, upto)
                return n
            a = min(due, key=lambda a: a[0])
            self.asked.remove(a)
            self.now = a[0]
            a[1](*a[2])
            n += 1


class _Corner(unittest.TestCase):
    cols, rows = 120, 30
    colour = {"COLORTERM": "truecolor", "TERM": "xterm-256color"}

    def setUp(self):
        env = mock.patch.dict(os.environ, self.colour)
        env.start()
        self.addCleanup(env.stop)
        if "NO_COLOR" not in self.colour:
            os.environ.pop("NO_COLOR", None)
        out = io.StringIO()
        vt = Vt100_Output(
            out,
            lambda: Size(rows=self.rows, columns=self.cols),
            term="xterm",
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.interrupted = []
        # Before the screen: it reads `text_weight` as it builds its
        # styles (`Screen._weight`).
        self.settings = {"motion": "on"}
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
            on_interrupt=lambda: self.interrupted.append(1),
            setting=lambda name, default: self.settings.get(name, default),
        )
        self.clock = Clock()
        self.tt = toasts.Toasts(later=self.clock)
        self.tt.attach(self.sc)
        # A transcript to show through: a full screen of it.
        for _ in range(self.rows):
            self.tr.write("x" * 100 + "\n")

    def draw(self) -> PScreen:
        return self.draw_with_mouse()[0]

    def draw_with_mouse(self) -> tuple[PScreen, MouseHandlers]:
        ps, mh = PScreen(), MouseHandlers()

        async def go():
            with set_app(self.sc.app):
                self.sc.app.layout.container.write_to_screen(
                    ps,
                    mh,
                    WritePosition(0, 0, self.cols, self.rows),
                    "",
                    False,
                    None,
                )
                ps.draw_all_floats()
                # What the application does after every render,
                # and what a Window's mouse handler reads to
                # know it may answer.
                self.sc.app.layout.update_parents_relations()

        asyncio.run(go())
        return ps, mh

    def grid(self) -> list[str]:
        ps = self.draw()
        return [
            "".join(ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]

    def row_of(self, rows, needle) -> int:
        for i, r in enumerate(rows):
            if needle in r:
                return i
        self.fail(f"{needle!r} not on screen:\n" + "\n".join(rows))

    def press(self, key):
        kb = self.sc.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(matches, f"nothing is bound to {key!r}")

        class _Event:
            app = self.sc.app
            current_buffer = self.sc.input.buffer

        matches[-1].call(_Event())


class ItRisesAndSinks(_Corner):
    def test_nothing_is_floated_until_a_toast_arrives(self):
        self.assertEqual(self.sc.floats, [])

    def test_a_job_toast_rises_to_the_top_right_corner(self):
        self.tt.push("✓", "job finished", ["make lint · exit 0 · 3s"])
        self.assertEqual(len(self.sc.floats), 1)
        first = self.grid()
        top = self.row_of(first, "job finished")
        self.clock.run(upto=toasts.STEP * toasts.STEPS)  # the rise
        rest = self.grid()
        r = self.row_of(rest, "job finished")
        self.assertLess(r, top, "it rose")
        self.assertEqual(r, 1, "it rests one row from the top")
        row = rest[r]
        # One cell in from the edge, the gap the column gets when it is
        # up.
        self.assertEqual(row[self.cols - 2], "◥", row)
        self.assertEqual(row[self.cols - 1], " ", row)
        self.assertIn("make lint", rest[r + 1])
        self.assertTrue(rest[r + 2].rstrip().endswith("◢"), rest[r + 2])

    def test_it_sinks_after_its_time_and_the_float_goes(self):
        self.tt.push("✓", "job finished", ["make lint"])
        self.clock.run(upto=toasts.STEP * toasts.STEPS)
        self.assertTrue(any("job finished" in r for r in self.grid()))
        left = self.clock.run()  # the linger, then the sink's steps
        self.assertGreater(left, 1)
        self.assertFalse(any("job finished" in r for r in self.grid()))
        self.assertEqual(self.sc.floats, [], "nothing left floating")
        self.assertEqual(self.clock.asked, [], "the burst ended")

    def test_with_motion_off_it_appears_and_goes_without_moving(self):
        self.settings["motion"] = "off"
        self.tt.push("✓", "job finished", ["make lint"])
        self.assertEqual(self.row_of(self.grid(), "job finished"), 1)
        self.assertEqual([a[0] for a in self.clock.asked], [toasts.LINGER])
        self.clock.run()
        self.assertFalse(any("job finished" in r for r in self.grid()))

    def test_it_does_not_cover_the_side_column(self):
        side = sidebar.Sidebar()
        side.attach(self.sc)
        w = side.width(self.cols)
        self.tt.push("✓", "job finished", ["make lint"])
        self.clock.run(upto=1)
        rows = self.grid()
        r = self.row_of(rows, "job finished")
        self.assertEqual(rows[r][self.cols - w], "┆", "the column is drawn")
        self.assertEqual(rows[r][self.cols - w - 2], "◥", rows[r])

    def test_four_toasts_keep_three(self):
        for n in range(4):
            self.tt.push("✓", f"job {n}", ["x"])
        self.assertEqual(len(self.tt.items), toasts.SHOWN)
        self.assertNotIn("job 0", [t.title for t in self.tt.items])


class TheCornerYields(_Corner):
    """A card, a panel, the overlay and the palette stand over the transcript,
    and the corner is the transcript's: the toasts are held while one is up and
    come back when it goes."""

    rows = 24

    def up(self):
        self.tt.push(
            "⌾",
            "bravo-sirius",
            ["hold on"],
            tone="peer",
            stays=True,
            key="peer:b",
            peer="bravo-sirius",
        )
        self.clock.run(upto=1)
        self.assertTrue(any("bravo-sirius" in r for r in self.grid()))

    def test_held_under_every_card_and_view(self):
        self.up()
        cases = {
            "_appr": {"command": "rm -rf build", "description": "d"},
            "_secret": {"label": "key"},
        }
        for name, value in cases.items():
            with self.subTest(card=name):
                setattr(self.sc, name, value)
                self.assertFalse(
                    any("bravo-sirius" in r for r in self.grid()), name
                )
                setattr(self.sc, name, None)
        with self.subTest(card="a 16-row panel"):
            self.sc.show_aside("p", "\n".join(["a"] * 16), rows=16)
            self.assertFalse(any("bravo-sirius" in r for r in self.grid()))
            self.sc._aside = None
        with self.subTest(card="help"):
            self.sc._help = True
            self.assertFalse(any("bravo-sirius" in r for r in self.grid()))
            self.sc._help = False
        self.assertTrue(any("bravo-sirius" in r for r in self.grid()))

    def test_never_taller_than_the_screen_leaves_it(self):
        for n in range(5):
            self.tt.push(
                "⌾",
                f"peer{n}",
                ["a long message " * 6],
                stays=True,
                key=f"peer:{n}",
                peer=f"peer{n}",
            )
        self.clock.run(upto=1)
        self.assertLessEqual(self.tt._float_height(), self.rows - 5)
        rows = self.grid()
        # The composer's rule is still the composer's.
        self.assertTrue(any("Ready" in r or "❯" in r for r in rows[-4:]))


class ARenewalOutlivesTheSink(_Corner):
    def test_the_same_sender_mid_sink_keeps_its_toast(self):
        self.tt.push("✎", "bravo saved a page", ["one"], key="memory:b")
        self.clock.run(upto=toasts.STEP * toasts.STEPS)  # risen
        self.clock.run(upto=toasts.LINGER)  # its time is up: sinking
        self.assertTrue(self.tt.items[0].sinking)
        self.tt.push("✎", "bravo saved a page", ["two"], key="memory:b")
        self.clock.run(upto=toasts.LINGER + 0.5)  # the old sink's steps
        self.assertEqual([t.lines for t in self.tt.items], [["two"]])
        self.assertFalse(self.tt.items[0].sinking)
        self.clock.run()  # and its own time, in the end
        self.assertEqual(self.tt.items, [])


class ThroughTheGlass(_Corner):
    """The transcript shows through the empty part of a toast's lines, in the
    ghost colour."""

    def test_the_transcript_shows_through_after_the_words(self):
        self.tt.push("✓", "job finished", ["ok"])
        self.clock.run(upto=1)
        ps = self.draw()
        rows = self.grid()
        r = self.row_of(rows, "job finished") + 1  # the body row
        x = rows[r].index("ok") + 4
        cell = ps.data_buffer[r][x]
        self.assertEqual(cell.char, "x", "the transcript under the glass")
        self.assertIn(self.sc.theme.ghost, cell.style)

    def test_the_ghost_is_a_role_a_skin_switch_reaches(self):
        from yvsai.ui import roles

        self.assertTrue(roles.is_sentinel(self.sc.theme.ghost))


class OpaqueWithoutColour(_Corner):
    colour = {"NO_COLOR": "", "TERM": "xterm"}

    def test_under_no_color_nothing_shows_through(self):
        self.tt.push("✓", "job finished", ["ok"])
        self.clock.run(upto=1)
        rows = self.grid()
        r = self.row_of(rows, "job finished") + 1
        start = rows[r].index("ok") + 2
        tail = rows[r][start : self.cols - 2]
        self.assertNotIn("x", tail, rows[r])
        # The control: the transcript is there, beside the toast.
        self.assertIn("x", rows[r][: start - 8])


class APeerMessageStays(_Corner):
    def peer(self, text="leave theme.py to me"):
        self.tt.push(
            "⌾",
            "bravo-sirius",
            [text],
            tone="peer",
            stays=True,
            key="peer:bravo-sirius",
            peer="bravo-sirius",
        )
        self.clock.run(upto=1)

    def test_it_asks_for_no_sink_and_says_its_keys(self):
        self.peer()
        self.assertNotIn(
            toasts.LINGER, [a[0] for a in self.clock.asked], "it stays"
        )
        rows = self.grid()
        r = self.row_of(rows, "bravo-sirius")
        self.assertIn("leave theme.py", rows[r + 1])
        self.assertIn("^G reply · esc dismiss", "".join(rows[r : r + 5]))

    def test_the_footer_and_escape_agree_it_is_a_view(self):
        self.peer()
        self.assertEqual(self.sc.context(), keymap.Ctx.TOAST)
        keys = [b.key for b in keymap.footer(keymap.Ctx.TOAST)]
        self.assertEqual(keys[0], "esc")
        self.assertIn("^G", keys)

    def test_escape_dismisses_it_when_nothing_is_running(self):
        from prompt_toolkit.keys import Keys

        self.peer()
        self.press(Keys.Escape)
        self.assertIsNone(self.tt.standing())
        self.clock.run()
        self.assertFalse(any("bravo-sirius" in r for r in self.grid()))

    def test_while_a_turn_runs_escape_stops_it_and_the_message_stays(self):
        # A message landing a moment before Escape must not take the
        # press: nobody opened it, and the turn would run on unsaid.
        from prompt_toolkit.keys import Keys

        self.sc.busy = True
        self.peer()
        self.assertEqual(self.sc.context(), keymap.Ctx.BUSY)
        self.press(Keys.Escape)
        self.assertEqual(self.interrupted, [1], "the turn was stopped")
        self.assertIsNotNone(self.tt.standing(), "and the message stayed")
        # Answered all the same, mid-turn.
        self.press("c-g")
        self.assertEqual(self.sc.input.buffer.text, "tell bravo-sirius: ")

    def test_ctrl_c_keeps_escapes_rungs(self):
        from prompt_toolkit.keys import Keys

        self.peer()
        self.press(Keys.ControlC)
        self.assertIsNone(self.tt.standing())

    def test_a_panel_is_closed_before_it(self):
        from prompt_toolkit.keys import Keys

        self.peer()
        self.sc._aside = {"title": "p", "rows": ["a"]}
        self.press(Keys.Escape)
        self.assertIsNone(self.sc._aside)
        self.assertIsNotNone(self.tt.standing(), "one rung a press")

    def test_ctrl_g_writes_a_reply_line_in_front_of_what_is_typed(self):
        self.peer()
        self.sc.input.buffer.text = "and the README"
        self.press("c-g")
        buf = self.sc.input.buffer
        self.assertEqual(buf.text, "tell bravo-sirius: and the README")
        self.assertEqual(buf.cursor_position, len("tell bravo-sirius: "))
        self.assertIsNone(self.tt.standing())

    def test_ctrl_g_under_a_card_writes_nothing(self):
        # The composer is not what is in front of you with a card up,
        # and under a secret prompt the words would go into a key.
        self.peer()
        for card in ("_secret", "_appr", "_ask"):
            with self.subTest(card=card):
                value = {
                    "_secret": {"label": "key"},
                    "_appr": {"command": "rm x", "description": "d"},
                    "_ask": {"questions": []},
                }[card]
                setattr(self.sc, card, value)
                self.sc.input.buffer.text = ""
                self.press("c-g")
                self.assertEqual(self.sc.input.buffer.text, "")
                self.assertIsNotNone(self.tt.standing())
                setattr(self.sc, card, None)

    def test_ctrl_g_with_nothing_standing_does_nothing(self):
        self.sc.input.buffer.text = "hello"
        self.press("c-g")
        self.assertEqual(self.sc.input.buffer.text, "hello")

    def test_a_second_message_from_the_same_peer_is_one_toast(self):
        self.peer("one")
        self.peer("two")
        self.assertEqual(len(self.tt.items), 1)
        self.assertEqual(self.tt.items[0].lines, ["two"])

    def test_a_strangers_text_is_one_row_and_crops_in_cells(self):
        self.peer(
            "line one\nline two\x1b[31m red 漢字漢字漢字漢字漢字漢字漢字漢字"
        )
        rows = self.grid()
        r = self.row_of(rows, "bravo-sirius")
        body = "".join(rows[r + 1 : r + 4])
        self.assertNotIn("\x1b", body)
        self.assertIn("line one line two", body)
        for row in rows:
            self.assertLessEqual(len(row), self.cols)


def _click(case, x, y, kind=None):
    """A press and a release at a cell, through the handler table the draw
    filled, the way the application dispatches a terminal's report."""
    from prompt_toolkit.data_structures import Point
    from prompt_toolkit.mouse_events import (
        MouseButton,
        MouseEvent,
        MouseEventType,
    )

    kinds = (
        [kind]
        if kind is not None
        else [MouseEventType.MOUSE_DOWN, MouseEventType.MOUSE_UP]
    )
    with set_app(case.sc.app):
        for k in kinds:
            case.mh.mouse_handlers[y][x](
                MouseEvent(Point(x=x, y=y), k, MouseButton.LEFT, frozenset())
            )


class AClickOnAToast(_Corner):
    def setUp(self):
        super().setUp()
        self.tr.clear()
        self.tr.write("top\n")
        self.folds = []
        for n in range(8):
            b = self.tr.add_block("call", [f"body {n}"], f"Read  f{n}.py")
            self.tr.write("\n")
            self.folds.append(b)
        self.tt.push("✓", "job finished", ["make lint"])
        self.clock.run(upto=1)
        self.ps, self.mh = self.draw_with_mouse()
        rows = [
            "".join(self.ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]
        self.top = self.row_of(rows, "job finished")
        self.x = self.cols - 10
        self.floor = next(
            y for y in range(self.top, self.rows) if "◢" in rows[y]
        )

    def head_at(self, y):
        return self.tr.block_at_line(y)

    def below(self) -> int:
        """The first fold head under the toast's floor."""
        return next(
            y for y in range(self.floor + 1, self.rows) if self.head_at(y)
        )

    def test_it_acts_on_no_row_under_it(self):
        under = [self.head_at(y) for y in range(self.top, self.floor + 1)]
        self.assertTrue(any(under), "no fold head under the toast")
        for y in range(self.top, self.floor + 1):
            _click(self, self.x, y)
        self.assertTrue(all(b.collapsed for b in self.folds), "a fold moved")

    def test_it_sends_the_toast_on_its_way(self):
        _click(self, self.x, self.top + 1)
        self.assertTrue(self.tt.items[0].sinking)
        self.clock.run()
        self.assertEqual(self.tt.items, [])

    def test_a_click_beside_it_still_reaches_the_transcript(self):
        """The control: under the toast's last row, the row is the transcript's
        again."""
        blk = self.head_at(self.below())
        _click(self, self.x, self.below())
        self.assertFalse(blk.collapsed)

    def test_the_wheel_over_it_still_scrolls_the_transcript(self):
        from prompt_toolkit.mouse_events import MouseEventType

        for _ in range(40):
            self.tr.write("more\n")
        self.sc._follow = False
        self.sc.body.vertical_scroll = 10
        self.ps, self.mh = self.draw_with_mouse()
        _click(self, self.x, self.top + 1, MouseEventType.SCROLL_UP)
        self.assertLess(self.sc.body.vertical_scroll, 10)

    def test_a_press_on_it_released_on_a_row_opens_nothing_there(self):
        """A press and a release in different places is a drag."""
        from prompt_toolkit.mouse_events import MouseEventType

        blk = self.head_at(self.below())
        blk.collapsed = False  # open, its body row a target
        blk.targets = {0: "/tmp/x"}
        self.tr._touch(0)
        self.ps, self.mh = self.draw_with_mouse()
        body = self.below() + 1
        self.assertEqual(self.tr.target_at_line(body), "/tmp/x")
        opened = []
        self.sc.open_link = lambda t: opened.append(t) or True
        _click(self, self.x, self.top + 1, MouseEventType.MOUSE_DOWN)
        _click(self, self.x, body, MouseEventType.MOUSE_UP)
        self.assertEqual(opened, [])


class LinksUnderAToast(_Corner):
    """A cell keeps the zero-width escapes the transcript put there, and the
    renderer writes them before whatever glyph is in the cell by then."""

    def test_no_link_token_survives_under_a_toast(self):
        from yvsai.ui import links

        url = "https://example.com/" + "a" * 90
        self.tr.clear()
        for _ in range(8):
            self.tr.write("u " + links.mark(url[:110], url) + "\n")
        self.tt.push("✓", "job finished", ["make lint"])
        self.clock.run(upto=1)
        ps = self.draw()
        w = self.tt.toast_width()
        x0 = self.cols - 1 - w  # the gap the column keeps, then the toast
        rows = [
            "".join(ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]
        top = self.row_of(rows, "job finished")
        floor = next(y for y in range(top, self.rows) if "◢" in rows[y])
        # prompt_toolkit keeps the token's id, its \x01 and \x02 taken
        # off, and hands it to the output's `write_raw` as it is.
        tok = links._ID.pattern
        for y in range(top, floor + 1):
            # The control: the link is there, beside the toast.
            self.assertRegex(ps.zero_width_escapes[y][5], tok)
            for x in range(x0, x0 + w):
                self.assertEqual(
                    ps.zero_width_escapes[y][x], "", f"a link at {x},{y}"
                )


class WhatTakesNoCell(_Corner):
    """A combining mark, or the emoji selector after ⚠, takes no cell."""

    def test_every_glyph_takes_the_cells_it_draws(self):
        self.tt.push(
            "⚠️",
            "⚠️ leave theme.py",
            ["café ä́ ok"],
        )
        self.clock.run(upto=1)
        ps = self.draw()
        rows = [
            "".join(ps.data_buffer[y][x].char for x in range(self.cols))
            for y in range(self.rows)
        ]
        top = self.row_of(rows, "leave theme.py")
        floor = next(y for y in range(top, self.rows) if "◢" in rows[y])
        w = self.tt.toast_width()
        x0 = self.cols - 1 - w
        for y in range(top, floor + 1):
            for x in range(x0, x0 + w):
                c = ps.data_buffer[y][x]
                self.assertFalse(
                    c.char and c.width == 0, f"{c.char!r} at {x},{y}"
                )
        # And the caps line up, the row's right edge where it always
        # is.
        self.assertEqual(rows[top][self.cols - 2], "◥", rows[top])
        self.assertEqual(rows[floor][self.cols - 2], "◢", rows[floor])
        body = "".join(rows[top + 1 : floor])
        self.assertIn("café", body.replace("é", "é"))


class TheProgramsNotices(unittest.TestCase):
    """The four doors: what `core/background.py` puts in the corner."""

    def setUp(self):
        self.said = []

        class TT:
            def push(_s, *a, **kw):
                self.said.append((a, kw))

        class Sc:
            toasts = TT()
            side = None

        self.sc = Sc()

    def test_say_finds_the_screens_toasts_and_never_raises(self):
        class App:
            screen = self.sc

        toasts.say(App(), "✓", "job finished", ["x"])
        self.assertEqual(self.said[0][0][1], "job finished")
        toasts.say(object(), "✓", "nobody", [])  # no screen: nothing
        self.assertEqual(len(self.said), 1)

    def test_a_peer_message_stands_and_names_who_to_answer(self):
        from yvsai.core import background, roster

        class App:
            screen = self.sc
            t = theme.get("fool")
            _worker = object()  # a turn is running: nothing is woken

        from yvsai.ui import render

        prev = render._sink
        self.addCleanup(render.set_sink, prev)
        render.set_sink(io.StringIO())
        row = roster.Row(
            name="alpha-polaris", pid=os.getpid(), cwd=os.getcwd()
        )
        with (
            mock.patch.object(roster, "mine", return_value=row),
            mock.patch.object(
                roster,
                "peek_messages",
                return_value=[
                    {"id": "1", "from": "bravo-sirius", "text": "hold on"}
                ],
            ),
        ):
            background.check_peer_messages(App())
        args, kw = self.said[-1]
        self.assertEqual(args[1], "bravo-sirius")
        self.assertTrue(kw["stays"])
        self.assertEqual(kw["peer"], "bravo-sirius")


if __name__ == "__main__":
    unittest.main()
