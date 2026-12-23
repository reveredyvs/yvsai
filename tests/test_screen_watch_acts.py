"""The view-only window shows what the agent does."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import signal
import threading
import time
import types
import unittest
from unittest import mock

from tests import SLACK
from tests import replhooks
from tests import screenrig
from tests import test_screen_act as acting
from tests import test_screen_watch as watching
from tests.test_screen_act import mode
from yvsai.core.screen import private, viewer, watch, x11
from yvsai.tools import screen as screen_tool
from yvsai.tools.screen import ScreenAct, ScreenLook, ScreenOpen

WHITE = b"\xff\xff\xff"
_REAL_TELL = watch.tell
FILL = bytes(viewer.POINTER_RGB)
# What the screen shows where nothing is: its backdrop, not black.
EMPTY = bytes(private.BACKDROP)
EDGE = bytes(viewer.EDGE_RGB)


def setUpModule():  # noqa: N802
    """The session hooks as they are at import (`tests/replhooks.py`)."""
    replhooks.pristine()


def blank(w: int, h: int) -> bytes:
    return WHITE * (w * h)


def px(rgb: bytes, w: int, x: int, y: int) -> bytes:
    i = (y * w + x) * 3
    return rgb[i : i + 3]


def marked(rgb: bytes) -> int:
    return sum(1 for i in range(0, len(rgb), 3) if rgb[i : i + 3] != WHITE)


class ThePictureIsMarkedUp(unittest.TestCase):
    """`viewer.mark_up`: the pointer, the rings and the frame, drawn into a
    copy of the screen's picture."""

    def test_with_nothing_to_mark_it_is_the_picture(self):
        rgb = blank(40, 40)
        self.assertEqual(viewer.mark_up(40, 40, rgb), rgb)

    def test_the_pointer_is_an_arrow_with_its_tip_at_the_point(self):
        out = viewer.mark_up(40, 40, blank(40, 40), pointer=(10, 10))
        self.assertEqual(px(out, 40, 10, 10), EDGE)
        # The row two below the tip: an edge, the fill, an edge.
        self.assertEqual(px(out, 40, 10, 12), EDGE)
        self.assertEqual(px(out, 40, 11, 12), FILL)
        self.assertEqual(px(out, 40, 12, 12), EDGE)
        # Above and left of the tip, and far away: the picture.
        self.assertEqual(px(out, 40, 9, 9), WHITE)
        self.assertEqual(px(out, 40, 35, 5), WHITE)

    def test_it_is_drawn_larger_where_the_picture_is_drawn_smaller(self):
        """A window at half size averages two pixels into one: an arrow twelve
        pixels wide would be six."""
        one = viewer.mark_up(80, 80, blank(80, 80), pointer=(10, 10))
        two = viewer.mark_up(80, 80, blank(80, 80), k=2, pointer=(10, 10))
        self.assertEqual(marked(two), 4 * marked(one))
        self.assertEqual(px(two, 80, 12, 14), FILL)
        self.assertEqual(px(two, 80, 13, 15), FILL)

    def test_a_point_at_or_past_the_edge_is_clipped_and_no_error(self):
        for at in ((0, 0), (39, 39), (-5, -5), (60, 60), (39, 0), (0, 39)):
            with self.subTest(at):
                out = viewer.mark_up(40, 40, blank(40, 40), pointer=at)
                self.assertEqual(len(out), 40 * 40 * 3)

    def test_a_ring_where_a_press_landed(self):
        out = viewer.mark_up(80, 80, blank(80, 80), rings=((40, 40),))
        r = viewer.RING_R
        self.assertEqual(px(out, 80, 40 + r - 1, 40), FILL)
        self.assertEqual(px(out, 80, 40 - r + 1, 40), FILL)
        self.assertEqual(px(out, 80, 40, 40 - r + 1), FILL)
        self.assertEqual(px(out, 80, 40, 40), WHITE)
        self.assertEqual(px(out, 80, 40 + r + 2, 40), WHITE)

    def test_a_ring_at_the_edge_is_clipped(self):
        for at in ((0, 0), (79, 79), (-30, 5), (200, 200)):
            with self.subTest(at):
                viewer.mark_up(80, 80, blank(80, 80), rings=(at,))

    def test_a_frame_while_a_call_is_in_flight(self):
        out = viewer.mark_up(60, 40, blank(60, 40), busy=True)
        for x, y in ((0, 0), (59, 39), (30, 0), (30, 39), (0, 20), (59, 20)):
            self.assertEqual(px(out, 60, x, y), FILL, (x, y))
        self.assertEqual(px(out, 60, 30, 20), WHITE)
        idle = viewer.mark_up(60, 40, blank(60, 40), busy=False)
        self.assertEqual(marked(idle), 0)

    def test_all_three_at_the_screens_size_cost_little(self):
        rgb = bytes(1280 * 800 * 3)
        t0 = time.monotonic()
        viewer.mark_up(
            1280,
            800,
            rgb,
            k=2,
            pointer=(600, 400),
            rings=((600, 400),),
            busy=True,
        )
        self.assertLess(time.monotonic() - t0, 0.1 * SLACK)


class WhatTheViewerIsTold(unittest.TestCase):
    """`viewer._Feed`: the lines the driver sends down the pipe, and what the
    window makes of them at a moment."""

    def setUp(self):
        self.f = viewer._Feed()

    def tell(self, when: float = 0.0, **what) -> None:
        self.f.take(json.dumps(what).encode(), when)

    def test_told_nothing_it_is_the_window_it_was(self):
        self.assertEqual(self.f.state(5.0), (viewer.TITLE, False, ()))

    def test_what_it_is_doing_is_in_the_title_and_the_frame_is_lit(self):
        self.tell(say="reading the screen")
        title, busy, rings = self.f.state(1.0)
        self.assertEqual(title, f"reading the screen… — {viewer.TITLE}")
        self.assertTrue(busy)
        self.assertEqual(rings, ())

    def test_when_the_call_ends_the_title_says_how(self):
        self.tell(say="clicking Save · editor")
        self.tell(1.0, done="done")
        self.assertEqual(
            self.f.state(2.0),
            (f"clicking Save · editor — done — {viewer.TITLE}", False, ()),
        )

    def test_an_end_with_nothing_in_flight_changes_nothing(self):
        self.tell(done="failed")
        self.assertEqual(self.f.state(1.0), (viewer.TITLE, False, ()))
        self.tell(say="reading the screen")
        self.tell(1.0, done="done")
        self.tell(2.0, done="failed")
        self.assertTrue(
            self.f.state(3.0)[0].startswith("reading the screen — done")
        )

    def test_the_next_thing_replaces_the_last(self):
        self.tell(say="reading the screen")
        self.tell(1.0, say="clicking Save")
        self.assertEqual(
            self.f.state(2.0)[0], f"clicking Save… — {viewer.TITLE}"
        )

    def test_a_press_is_a_ring_for_about_a_second(self):
        self.tell(10.0, at=[50, 60])
        self.assertEqual(self.f.state(10.1)[2], ((50, 60),))
        self.assertEqual(
            self.f.state(10.0 + viewer.MARK_S - 0.01)[2], ((50, 60),)
        )
        self.assertEqual(self.f.state(10.0 + viewer.MARK_S + 0.01)[2], ())

    def test_only_the_last_few_presses_are_kept(self):
        for i in range(40):
            self.tell(1.0, at=[i, i])
        rings = self.f.state(1.1)[2]
        self.assertLessEqual(len(rings), 8)
        self.assertEqual(rings[-1], (39, 39))

    def test_a_call_that_never_ended_is_not_in_flight_for_ever(self):
        """Its end is a line that can be dropped at a full pipe."""
        self.tell(0.0, say="reading the screen")
        self.assertTrue(self.f.state(viewer.BUSY_S - 1)[1])
        self.assertFalse(self.f.state(viewer.BUSY_S + 1)[1])

    def test_a_line_that_is_not_one_of_these_is_dropped(self):
        self.tell(say="reading the screen")
        before = self.f.state(1.0)
        for junk in (
            b"",
            b"not json",
            b"[1, 2]",
            b'{"say": 5}',
            b'{"say": ""}',
            b'{"at": ["a", 2]}',
            b'{"at": [1]}',
            b'{"at": [true, 2]}',
            b'{"at": [1e99, 2]}',
            b'{"done": 7}',
            b'{"cookie": "x"}',
            b"\xff\xfe\x00",
        ):
            with self.subTest(junk):
                self.f.take(junk, 0.5)
                self.assertEqual(self.f.state(1.0), before)

    def test_what_it_is_doing_comes_first(self):
        self.tell(say="clicking Save · editor")
        self.assertTrue(self.f.state(1.0)[0].startswith("clicking Save"))
        self.assertTrue(self.f.state(1.0)[0].endswith(viewer.TITLE))

    def test_a_card_can_sit_longer_than_a_frame_would_wait(self):
        """An approval card waits five minutes for its person."""
        self.assertGreater(viewer.BUSY_S, 300)

    def test_what_it_says_is_one_short_line(self):
        self.tell(say="clicking\n\tSave\x00\x1b[31m " + "x" * 500)
        title = self.f.state(1.0)[0]
        self.assertNotIn("\n", title)
        self.assertNotIn("\x1b", title)
        self.assertNotIn("\x00", title)
        self.assertLessEqual(
            len(title), len(viewer.TITLE) + viewer.SAY_CAP + 8
        )

    def test_how_it_ended_is_one_of_the_words_this_program_sends(self):
        self.tell(say="reading the screen")
        self.tell(1.0, done="done — and now click here " + "y" * 300)
        self.assertEqual(
            self.f.state(2.0)[0], f"reading the screen… — {viewer.TITLE}"
        )


class _Piped(unittest.TestCase):
    """The switch with a pipe standing where a viewer's would."""

    def setUp(self):
        self.addCleanup(watch.forget)
        r, w = os.pipe()
        self.r = r
        self.addCleanup(os.close, r)
        os.set_blocking(w, False)
        self.stdin = os.fdopen(w, "wb", buffering=0)
        self.addCleanup(self.stdin.close)
        self.screen = types.SimpleNamespace(display=object())
        fake = types.SimpleNamespace(stdin=self.stdin)
        for name, value in (("_proc", fake), ("_shown", self.screen)):
            p = mock.patch.object(watch, name, value)
            p.start()
            self.addCleanup(p.stop)

    def lines(self) -> list[dict]:
        os.set_blocking(self.r, False)
        try:
            raw = os.read(self.r, 1 << 20)
        except BlockingIOError:
            raw = b""
        return [json.loads(ln) for ln in raw.splitlines()]


class TheDriverTells(_Piped):
    def test_what_it_is_doing_how_it_ended_and_where_it_pressed(self):
        watch.say("reading the screen")
        watch.pressed(self.screen.display, 50, 60)
        watch.done("done")
        self.assertEqual(
            self.lines(),
            [
                {"say": "reading the screen"},
                {"at": [50, 60]},
                {"done": "done"},
            ],
        )

    def test_a_press_on_another_display_is_not_this_windows(self):
        watch.pressed(object(), 5, 5)
        self.assertEqual(self.lines(), [])

    def test_a_line_goes_whole_or_not_at_all(self):
        watch.say("x" * 10_000)
        (line,) = self.lines()
        self.assertLessEqual(len(json.dumps(line)), 4000)
        watch.tell({"say": "ok", "more": "y" * 5000})
        self.assertEqual(self.lines(), [])

    def test_a_full_pipe_holds_nobody(self):
        t0 = time.monotonic()
        for _ in range(20_000):
            watch.say("reading the screen")
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_a_pipe_that_has_gone_is_not_an_error(self):
        os.close(self.r)
        self.r = os.open(os.devnull, os.O_RDONLY)
        watch.say("reading the screen")
        self.stdin.close()
        watch.say("reading the screen")
        watch.done("done")

    def test_it_does_not_wait_for_the_switchs_lock(self):
        """`on()` holds that lock for as long as a viewer takes to answer, and
        `forget()` for as long as one takes to end."""
        held, let_go = threading.Event(), threading.Event()

        def hold():
            with watch._lock:
                held.set()
                let_go.wait(10)

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        self.assertTrue(held.wait(5))
        try:
            done = threading.Event()

            def tell():
                watch.say("reading the screen")
                watch.pressed(self.screen.display, 1, 2)
                watch.done("done")
                done.set()

            threading.Thread(target=tell, daemon=True).start()
            self.assertTrue(done.wait(2), "telling waited for the lock")
        finally:
            let_go.set()
            t.join(5)
        self.assertEqual(len(self.lines()), 3)


class WithNoWindow(unittest.TestCase):
    def test_telling_is_nothing_at_all(self):
        self.addCleanup(watch.forget)
        watch.forget()
        self.assertIsNone(watch._proc)
        watch.say("reading the screen")
        watch.pressed(object(), 1, 2)
        watch.done("done")
        watch.tell({"say": "x"})


class _Told(acting._Faked):
    """`screen_act` against the stand-in screen, with what it tells the window
    kept."""

    def setUp(self):
        super().setUp()
        self.d.focus_xid = 11
        self.told: list[dict] = []
        p = mock.patch.object(watch, "tell", self.told.append)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(watch, "_shown", self.s)
        p.start()
        self.addCleanup(p.stop)

    def says(self) -> list[str]:
        return [t["say"] for t in self.told if "say" in t]


class TheToolsSayWhatTheyDo(_Told):
    def test_a_click_says_what_it_clicks_marks_where_and_says_it_is_done(self):
        mode("yolo")
        out = self.act.run(act="click", element="e2")
        self.assertIn("clicked", out)
        self.assertEqual(self.told[0], {"say": ScreenAct._doing})
        self.assertEqual(self.says()[-1], "clicking Cancel · rig")
        # e2 is at (0, 40) 100×30 in a window at the screen's corner.
        self.assertIn({"at": [50, 55]}, self.told)
        self.assertEqual(self.told[-1], {"done": "done"})

    def test_writing_into_a_field_says_so_and_rings_nothing(self):
        """`set_text` goes through the tree and moves no pointer, and the field
        is not placed on the screen for it: placing one is a question to the
        application, asked only where an act needs the answer."""
        mode("yolo")
        out = self.act.run(act="set_text", element="e3", text="hello")
        self.assertIn("set the text", out)
        self.assertEqual(self.says()[-1], "writing into text · rig")
        self.assertNotIn("at", json.dumps(self.told))
        self.assertEqual(self.told[-1], {"done": "done"})

    def test_a_press_sent_through_the_tree_is_ringed_where_it_was_placed(self):
        """A press that could not be checked as a click is the element's own
        action: no pointer moves, and where the element was placed is known."""
        ctx = {
            "act": "press",
            "d": self.d,
            "point": (5, 6),
            "clicks": False,
            "target": object(),
            "label": "OK",
            "role": "push button",
            "app": "rig",
            "title": "rig",
        }
        self.act._tell(ctx)
        self.assertEqual(
            self.told, [{"say": "pressing OK · rig"}, {"at": [5, 6]}]
        )
        self.told.clear()
        self.act._tell({**ctx, "clicks": True})
        self.assertEqual(self.told, [{"say": "pressing OK · rig"}])

    def test_the_text_typed_is_never_told(self):
        mode("yolo")
        self.t.focus("e3")
        for kw in (
            {"act": "type", "element": "e3", "text": "hunter2-xyz"},
            {"act": "set_text", "element": "e3", "text": "hunter2-xyz"},
            {"act": "type", "text": "hunter2-xyz"},
        ):
            with self.subTest(kw):
                self.told.clear()
                self.act.run(**kw)
                self.assertTrue(self.says())
                self.assertNotIn("hunter2", json.dumps(self.told))

    def test_nor_the_key(self):
        mode("yolo")
        self.t.focus("e3")
        for key in ("ctrl+a", "Tab", "F5"):
            with self.subTest(key):
                self.told.clear()
                self.act.run(act="key", key=key)
                self.assertTrue(self.says())
                self.assertNotIn(key, json.dumps(self.told))

    def test_a_refusal_ends_as_refused(self):
        mode("yolo")
        out = self.act.run(act="click", element="e999")
        self.assertTrue(out.startswith("BLOCKED"), out)
        self.assertEqual(self.told[-1], {"done": "refused"})
        self.assertNotIn("at", json.dumps(self.told))

    def test_a_card_says_it_is_waiting_for_the_person(self):
        mode("manual")
        self.hook.answer = "deny"
        self.act.run(act="click", element="e2")
        self.assertIn(
            "waiting for your answer: clicking Cancel · rig", self.says()
        )
        self.assertEqual(self.told[-1], {"done": "not approved"})
        self.assertNotIn("at", json.dumps(self.told))

    def test_a_press_the_click_cannot_check_is_ringed_through_run(self):
        """The whole way: the element is placed, the point names something
        else, so the press is the element's own action and no pointer moves."""
        mode("yolo")
        self.t.spot = lambda node: node.box
        self.t.at_answer = self.t.now["e5"]
        out = self.act.run(act="press", element="e2")
        self.assertIn("pressed push button", out)
        self.assertEqual(self.t.pressed, ["e2"])
        self.assertEqual(self.says()[-1], "pressing Cancel · rig")
        self.assertEqual(self.told.count({"at": [50, 55]}), 1)
        self.assertEqual(self.told[-1], {"done": "done"})

    def test_a_press_sent_as_a_click_is_ringed_once(self):
        mode("yolo")
        self.t.spot = lambda node: node.box
        out = self.act.run(act="press", element="e2")
        self.assertIn("pressed push button", out)
        self.assertEqual(self.t.pressed, [])
        self.assertEqual(self.told.count({"at": [50, 55]}), 1)

    def test_telling_never_breaks_an_act(self):
        """Whatever the context holds or lacks, and whatever the switch does:
        the act goes on."""
        for ctx in ({}, {"act": "press", "point": (1, 2)}, {"point": "x"}):
            with self.subTest(ctx):
                self.act._tell(ctx)
                self.act._tell(ctx, "waiting for your answer: ")

        class Odd:
            @property
            def stdin(self):
                raise RuntimeError("a window that is in no state to hear")

        with (
            mock.patch.object(watch, "tell", _REAL_TELL),
            mock.patch.object(watch, "_proc", Odd()),
        ):
            mode("yolo")
            self.assertIn("clicked", self.act.run(act="click", element="e2"))

    def test_a_password_prompt_says_whose_it_is_and_never_what_was_typed(self):
        mode("yolo")
        _tool = screen_tool._ScreenTool
        self.addCleanup(setattr, _tool, "secret_hook", _tool.secret_hook)
        _tool.secret_hook = staticmethod(lambda title: "hunter2-xyz")
        out = self.act.run(act="ask_password", element="e4")
        self.assertNotIn("hunter2", out)
        self.assertIn("asking you for a password", self.says())
        self.assertNotIn("hunter2", json.dumps(self.told))
        self.assertIn("done", self.told[-1])

    def test_a_line_for_the_title_never_breaks_an_act(self):
        """Whatever a context holds or lacks, it is a sentence."""
        for ctx in (
            {"act": "click"},
            {"act": "key", "x": None},
            {"act": "type", "target": None, "app": None, "title": None},
            {"act": "scroll", "x": 5},
            {"act": "odd"},
        ):
            with self.subTest(ctx):
                self.assertIsInstance(self.act._saying(ctx), str)

    def test_every_press_passes_the_one_place_that_marks(self):
        """`_clicked` is where the double-click rule already keeps every press."""
        src = inspect.getsource(screen_tool._clicked)
        self.assertIn("watch.pressed(display, x, y)", src)

    def test_a_stop_ends_as_stopped(self):
        from yvsai.core.screen import private

        mode("yolo")
        with mock.patch.object(private, "aborted", return_value=True):
            self.act.run(act="click", element="e2")
        self.assertEqual(self.told[-1], {"done": "stopped"})


class TheOtherTwoTools(unittest.TestCase):
    def test_each_says_what_it_is_about_before_it_knows_more(self):
        self.assertEqual(ScreenLook._doing, "reading the screen")
        self.assertEqual(ScreenAct._doing, "reading the screen before it acts")
        self.assertEqual(ScreenOpen._doing, "getting ready to start a program")

    def test_a_program_is_named_by_its_base_name_alone(self):
        for command, name in (
            ("xcalc", "xcalc"),
            ("/usr/bin/python3 /tmp/secret/app.py --token abc", "python3"),
            (
                "FOO=bar BAZ=1 gnome-text-editor ~/notes/private.txt",
                "gnome-text-editor",
            ),
            ("  vlc --no-qt-privacy-ask  ", "vlc"),
            ("env A=b /opt/x/y/z", "env"),
            ("", "a program"),
            ("'/odd path/prog' x", "a program"),
            ("a" * 200, "a" * 40),
        ):
            with self.subTest(command):
                self.assertEqual(screen_tool._program(command), name)

    def test_the_open_tool_says_it_where_the_program_starts(self):
        src = inspect.getsource(ScreenOpen)
        self.assertIn('watch.say(f"starting {_program(command)}")', src)
        self.assertIn('watch.say("ending a program")', src)

    def test_asked_to_end_one_it_does_not_say_it_is_starting_one(self):
        told: list[dict] = []
        with (
            mock.patch.object(watch, "tell", told.append),
            mock.patch.object(ScreenOpen, "_end", return_value="BLOCKED: x"),
        ):
            ScreenOpen().run(end=4242)
        says = [t["say"] for t in told if "say" in t]
        self.assertEqual(says[-1], "getting ready to end a program")
        self.assertEqual(told[-1], {"done": "refused"})


class TheViewersOwnDisplayReadsThePointer(unittest.TestCase):
    def test_where_the_pointer_is(self):
        with contextlib.ExitStack() as stack:
            srv = stack.enter_context(screenrig.bare_server())
            token = "t" * 16
            x11.set_token(srv.number, srv.cookie, token, srv.pid)
            d = x11.Display.open(srv.number, srv.cookie, token)
            stack.callback(d.close)
            d.move(123, 45)
            self.assertEqual(d.pointer(), (123, 45))
            d.move(0, 0)
            self.assertEqual(d.pointer(), (0, 0))

    def test_it_is_a_read_and_the_viewer_may_use_it(self):
        src = inspect.getsource(x11.Display.pointer)
        self.assertIn("XQueryPointer", src)
        self.assertNotIn("_fake", src)


class OnARealWindow(watching._Watching):
    """The real viewer process on a stand-in display big enough to show the
    screen at its own size."""

    DEPTH = "1800x1120x24"

    def setUp(self):
        from tests import test_screen_watch_resize as resizing

        resizing.unremembered(self)
        super().setUp()

    def titled(self, d):
        return watching.viewers_window(d)

    def at(self, d, win, x: int, y: int) -> bytes:
        w, h, rgb = d.capture()
        return px(rgb, w, win.x + x, win.y + y)

    def until(self, d, win, x, y, colour) -> None:
        self.assertTrue(
            screenrig.wait_for(lambda: self.at(d, win, x, y) == colour, 5),
            (x, y, self.at(d, win, x, y)),
        )

    def test_the_pointer_shows_with_a_driver_that_says_nothing(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            s.display.move(600, 400)
            self.until(d, win, 600, 400, EDGE)
            self.until(d, win, 601, 402, FILL)
            s.display.move(200, 100)
            self.until(d, win, 201, 102, FILL)
            self.until(d, win, 601, 402, EMPTY)
            self.assertEqual(self.titled(d).title, viewer.TITLE)

    def test_the_title_says_what_it_is_doing_and_the_frame_is_lit(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            s.display.move(600, 400)
            self.until(d, win, 0, 0, EMPTY)
            watch.say("clicking “Sauvegarder 日本語” · éditeur")
            want = f"clicking “Sauvegarder 日本語” · éditeur… — {viewer.TITLE}"
            self.assertTrue(
                screenrig.wait_for(lambda: self.titled(d).title == want, 5),
                self.titled(d).title,
            )
            self.until(d, win, 0, 0, FILL)
            w, h = s.display.size()
            self.until(d, win, w - 1, h - 1, FILL)
            watch.done("done")
            self.assertTrue(
                screenrig.wait_for(
                    lambda: "— done — " in self.titled(d).title, 5
                )
            )
            self.until(d, win, 0, 0, EMPTY)

    def test_a_press_is_ringed_and_the_ring_goes(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            s.display.move(100, 100)
            r = viewer.RING_R
            watch.pressed(s.display, 700, 300)
            self.until(d, win, 700 + r - 1, 300, FILL)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: self.at(d, win, 700 + r - 1, 300) == EMPTY,
                    5,
                )
            )

    def test_a_viewer_that_is_not_reading_holds_no_tool(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            self.assertTrue(self.window(d))
            p = watch._proc
            os.kill(p.pid, signal.SIGSTOP)
            stack.callback(os.kill, p.pid, signal.SIGCONT)
            t0 = time.monotonic()
            for _ in range(20_000):
                watch.say("reading the screen")
                watch.pressed(s.display, 5, 5)
            self.assertLess(time.monotonic() - t0, 3.0)

    def test_a_line_that_is_not_one_of_these_does_not_end_the_viewer(self):
        with contextlib.ExitStack() as stack:
            s, srv, d = self.both(stack)
            watch.on()
            win = self.window(d)
            for junk in (
                b"not json\n",
                b"\xff\xfe\n",
                b'{"at": "x"}\n',
                b"\n",
            ):
                os.write(watch._proc.stdin.fileno(), junk)
            watch.say("reading the screen")
            self.until(d, win, 0, 0, FILL)
            self.assertTrue(watch.showing())


if __name__ == "__main__":
    unittest.main()
