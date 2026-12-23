"""Esc reaches a screen call, and a screen belongs to its conversation."""

from __future__ import annotations

import contextlib
import inspect
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import SLACK
from tests import replhooks
from tests import screenrig
from yvsai import paths
from yvsai.core import backend
from yvsai.core.screen import consent, private, tree, x11
from yvsai.tools import permissions
from yvsai.tools import screen as screen_tool
from yvsai.tools.screen import SCREEN_TOOLS, ScreenLook, _ScreenTool
from yvsai.ui import render, theme

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"

# What a stand-in for a supervisor runs
_DEAF = r"""
import sys
log = sys.argv[1] if len(sys.argv) > 1 else ""
for line in sys.stdin:
    if log:
        with open(log, "a") as f:
            f.write(line)
"""

# A stand-in that answers each request after `argv[1]` seconds: a healthy
# supervisor that happens to be in the middle of a request when Esc lands.
_SLOW = r"""
import json, sys, time
delay = float(sys.argv[1])
for line in sys.stdin:
    req = json.loads(line)
    time.sleep(delay)
    sys.stdout.write(json.dumps({"id": req["id"], "exited": []}) + "\n")
    sys.stdout.flush()
"""

# A program that takes the X server for itself and keeps it
_GRAB = r"""
import ctypes, sys, time
X = ctypes.CDLL("libX11.so.6")
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDisplayString.restype = ctypes.c_char_p
X.XDisplayString.argtypes = [ctypes.c_void_p]
X.XGrabServer.argtypes = [ctypes.c_void_p]
X.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
want = sys.argv[1].encode()
d = X.XOpenDisplay(None)
if not d:
    print("no display", flush=True)
    sys.exit(3)
got = X.XDisplayString(d)
if got != want:
    print("refused: opened %r, was handed %r" % (got, want), flush=True)
    sys.exit(4)
X.XGrabServer(d)
X.XSync(d, 0)
print("grabbed", flush=True)
time.sleep(300)
"""

MARGIN = 1.5


def _clean(test: unittest.TestCase) -> None:
    test.addCleanup(private.resume)
    for name in ("picture_hook", "hosted_hook", "mark_hook", "secret_hook"):
        test.addCleanup(setattr, _ScreenTool, name, _ScreenTool.__dict__[name])
    test.addCleanup(setattr, private, "said", private.said)
    _ScreenTool.hosted_hook = staticmethod(lambda: False)
    _ScreenTool.mark_hook = staticmethod(lambda: None)
    p = mock.patch.object(backend, "is_local", return_value=True)
    p.start()
    test.addCleanup(p.stop)


def _install(test: unittest.TestCase, screen) -> None:
    patcher = mock.patch.object(private, "_current", screen)
    patcher.start()
    test.addCleanup(patcher.stop)


def _in_thread(fn):
    box: dict = {}

    def go():
        t0 = time.monotonic()
        try:
            box["out"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e
        box["took"] = time.monotonic() - t0

    th = threading.Thread(target=go, daemon=True)
    th.start()
    return th, box


def _abort_in(test: unittest.TestCase, seconds: float) -> threading.Timer:
    """Press Esc `seconds` from now, from a thread; cancelled at cleanup, so a
    late press cannot land in the next test."""
    t = threading.Timer(seconds, private.abort)
    t.daemon = True
    test.addCleanup(t.cancel)
    t.start()
    return t


def _esc_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "screen-esc"]


# -- stand-ins ---------------------------------------------------------------


class Peer:
    """An accessibility tree whose application never answers: a look waits
    until the tree is aborted, the way a real `Tree` waits in a select until
    `abort()` shuts its socket down."""

    def __init__(self):
        self.closed = False
        self._gone = threading.Event()
        self.looks = 0

    def look(self, window: str = "", cap: int = tree.CAP, like=None):
        self.looks += 1
        if self._gone.wait(30):
            raise tree.NoTree("the accessibility bus went away")
        raise AssertionError("nothing aborted the tree")

    def abort(self):
        self.closed = True
        self._gone.set()

    def close(self):
        self.abort()


class QuietTree:
    """A tree that answers at once with nothing on it."""

    def __init__(self):
        self.closed = False

    def look(self, window: str = "", cap: int = tree.CAP, like=None):
        return tree.Snapshot(nodes={}, windows=[], left_out=0)

    def abort(self):
        self.closed = True

    def close(self):
        self.closed = True


class StandDisplay:
    """A display with no windows; `windows()` waits on `block` when one is
    given, and raises `Gone` once `proc` has died."""

    def __init__(self, block: threading.Event | None = None, proc=None):
        self.block = block
        self.proc = proc
        self.closed = False
        # `x11.Display`'s count of calls inside Xlib, which the
        # escalation reads: the one wait nothing but the server's end
        # can stop.
        self._inflight = 0
        self.interrupts: list[str] = []

    @property
    def in_xlib(self) -> int:
        return self._inflight

    def interrupt(self):
        self.interrupts.append("interrupt")

    def resume(self):
        self.interrupts.append("resume")

    def windows(self):
        self._inflight += 1
        try:
            if self.block is not None:
                deadline = time.monotonic() + 30
                while not self.block.is_set():
                    if self.proc is not None and self.proc.poll() is not None:
                        raise x11.Gone("the private screen's server is gone")
                    if time.monotonic() > deadline:
                        raise AssertionError("nothing woke the X call")
                    time.sleep(0.02)
            return []
        finally:
            self._inflight -= 1

    def capture(self):
        raise AssertionError("no picture may be taken")

    def close(self):
        self.closed = True


class StandIn(private.Private):
    """A `Private` whose supervisor is a stand-in process the test chose, with
    the display and tree stand-ins in place of the real ones."""

    def __init__(self, argv, the_tree=None, display=None):
        super().__init__()
        self._proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._tree = the_tree if the_tree is not None else QuietTree()
        self.display = display if display is not None else StandDisplay()
        self._run = Path(tempfile.mkdtemp(prefix="yvsai-stop-"))
        self._dir = self._run
        # Fenced, so no tool asks for an agreement first: these are
        # about the stop.
        self.state = "fenced"
        self.started_once = True

    @property
    def tree(self):
        t = self._tree
        if t is None or t.closed:
            raise tree.NoTree("the accessibility bus went away")
        return t


def _stand_in(test, argv, **kw) -> StandIn:
    s = StandIn(argv, **kw)
    p = s._proc

    def end():
        s.stop()
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait(5)

    test.addCleanup(end)
    _install(test, s)
    return s


def _deaf(log: str = "") -> list[str]:
    return [sys.executable, "-c", _DEAF] + ([log] if log else [])


def _answers(delay: float = 0) -> list[str]:
    """A healthy supervisor: every request answered, after `delay`."""
    return [sys.executable, "-c", _SLOW, str(delay)]


# -- abort itself -------------------------------------------------------------


class AbortIsCheap(unittest.TestCase):
    def setUp(self):
        _clean(self)

    def test_with_no_screen_and_nothing_in_flight_it_starts_nothing(self):
        _install(self, None)
        # A timer an earlier test armed ends by itself; wait it out, so
        # what is counted here is this press and nothing else.
        self.assertTrue(screenrig.wait_for(lambda: not _esc_threads(), 5))
        before = set(threading.enumerate())
        t0 = time.monotonic()
        private.abort()
        took = time.monotonic() - t0
        self.assertLess(took, 0.05 * SLACK)
        self.assertTrue(private.aborted())
        self.assertEqual(set(threading.enumerate()) - before, set())
        self.assertEqual(_esc_threads(), [])
        private.resume()
        self.assertFalse(private.aborted())

    def test_it_takes_no_lock_of_the_screen(self):
        s = private.Private()
        peer = Peer()
        s._tree = peer
        _install(self, s)
        inside = private.calling()
        inside.__enter__()
        self.addCleanup(inside.__exit__, None, None, None)
        held = threading.Event()
        release = threading.Event()

        def hold():
            with s._lock, s._tree_lock:
                held.set()
                release.wait(10)

        th = threading.Thread(target=hold, daemon=True)
        th.start()
        self.addCleanup(th.join, 5)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        t0 = time.monotonic()
        private.abort()
        self.assertLess(time.monotonic() - t0, 0.1 * SLACK)
        self.assertTrue(peer.closed, "the in-flight branch never ran")

    def test_the_flag_is_cleared_where_the_others_are(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._submit)
        self.assertIn("private.resume()", src)
        self.assertLess(
            src.index("fetching.resume()"), src.index("private.resume()")
        )
        self.assertLess(
            src.index("private.resume()"), src.index("fetching.resume()") + 400
        )

    def test_and_nowhere_else(self):
        hits = []
        for path in SRC.rglob("*.py"):
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if re.search(r"\bprivate\.resume\(\)", line):
                    hits.append(f"{path.relative_to(SRC)}:{n}")
        self.assertEqual(len(hits), 1, hits)
        self.assertTrue(hits[0].startswith("app.py:"), hits)

    def test_esc_pushes_it(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._on_interrupt)
        self.assertIn("private.abort()", src)
        self.assertLess(
            src.index("Command.abort_running()"), src.index("private.abort()")
        )


# -- the waits ----------------------------------------------------------------


class TheToolsWaitOnTheFlag(unittest.TestCase):
    def setUp(self):
        _clean(self)
        self.look = ScreenLook()

    def test_the_poll_between_looks_ends_at_once(self):
        _abort_in(self, 0.2)
        th, box = _in_thread(lambda: screen_tool._until(lambda: False, 10))
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertLess(box["took"], 0.2 + 0.5)

    def test_esc_ends_a_look_that_is_waiting_inside_a_second(self):
        """The application never answers the look's question, so the look sits
        in the bus's reply wait; Esc shuts the bus down under it."""
        peer = Peer()
        _stand_in(self, _deaf(), the_tree=peer)
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: self.look.run(wait=10))
        th.join(10)
        self.assertFalse(th.is_alive())
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(box["took"], 0.3 + 1.0)
        self.assertEqual(peer.looks, 1, "the look did not reach the bus")

    def test_esc_ends_a_look_with_wait(self):
        _stand_in(self, _answers())
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: self.look.run(wait=10))
        th.join(10)
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(box["took"], 0.3 + 1.0)

    def test_a_stopped_look_reports_a_stop_not_an_empty_screen(self):
        s = _stand_in(self, _answers())
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: self.look.run(wait=10))
        th.join(10)
        result = box.get("out")
        self.assertEqual(result, permissions.STOP_MESSAGE)
        # The control: the screen itself is untouched by a stop.
        self.assertTrue(s.alive)


class ATreeMadeAfterThePress(unittest.TestCase):
    """`abort()` reaches only a tree it can see, so a tree connected after the
    press, or during it, must not be handed to a look."""

    def setUp(self):
        _clean(self)
        self.s = s = private.Private()
        s._proc = subprocess.Popen(
            _deaf(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        s._run = Path(tempfile.mkdtemp(prefix="yvsai-stop-"))
        self.addCleanup(s.stop)
        _install(self, s)

    def test_no_tree_is_connected_after_the_press(self):
        private.abort()
        with mock.patch.object(tree.Tree, "connect") as connect:
            with self.assertRaises(tree.NoTree):
                _ = self.s.tree
        connect.assert_not_called()

    def test_a_connect_under_way_at_the_press_is_aborted_once_kept(self):
        made = QuietTree()

        def connect(*a, **k):
            time.sleep(0.4)
            return made

        _abort_in(self, 0.1)
        with mock.patch.object(tree.Tree, "connect", connect):
            with private.calling(), self.assertRaises(tree.NoTree):
                _ = self.s.tree
        self.assertTrue(made.closed, "a tree nobody can abort was kept")


class TheWakeByte(unittest.TestCase):
    def setUp(self):
        _clean(self)

    def test_a_stale_byte_is_drained_not_spun_on(self):
        private._wake_fd()
        os.write(private._wake_w, b"\0")
        self.assertFalse(private.aborted())
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        threading.Timer(0.2, os.write, args=(w, b"x")).start()
        got = private._ready([r], [], time.monotonic() + 5, 1.0)
        self.assertEqual(got, ([r], []))
        with self.assertRaises(BlockingIOError):
            os.read(private._wake_r, 1)


class TheSupervisorsReply(unittest.TestCase):
    def setUp(self):
        _clean(self)

    def test_a_request_not_yet_written_is_not_written(self):
        log = Path(tempfile.mkdtemp(prefix="yvsai-stop-")) / "seen"
        log.touch()
        s = _stand_in(self, _deaf(str(log)))
        private.abort()
        t0 = time.monotonic()
        self.assertEqual(s.exited(), [])
        self.assertLess(time.monotonic() - t0, 0.5 * SLACK)
        time.sleep(0.3)
        self.assertEqual(log.read_text(), "", "a request went out after Esc")
        self.assertTrue(s.alive, "a request that never went is no lost screen")

    def test_a_written_request_answered_inside_its_grace_keeps_the_screen(
        self,
    ):
        delay = private._REPLY_GRACE / 3
        s = _stand_in(self, _answers(delay))
        _abort_in(self, delay / 3)
        th, box = _in_thread(s.exited)
        th.join(10)
        self.assertEqual(box.get("out"), [], box)
        self.assertTrue(s.alive)

    def test_a_supervisor_that_never_answers_gets_its_grace_then_is_lost(
        self,
    ):
        """Past the grace the screen is lost, as it would have been at the
        wall."""
        said = []
        private.said = said.append
        s = _stand_in(self, _deaf())
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: ScreenLook().run())
        th.join(private._REQUEST_WALL)
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(box["took"], 0.3 + private._REPLY_GRACE + MARGIN)
        self.assertFalse(s.alive)
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertEqual(said, [], "a lost screen was reported as an Esc kill")


# -- the count ----------------------------------------------------------------


class EveryCallIsCounted(unittest.TestCase):
    def setUp(self):
        _clean(self)

    def test_every_screen_tool_is_counted_while_it_runs_and_not_after(self):
        """In one place, so a tool written later cannot forget to count."""
        self.assertTrue(SCREEN_TOOLS)
        # What each tool needs to get as far as asking where it runs.
        args = {"screen_open": {"command": "true"}}
        for tool in SCREEN_TOOLS:
            with self.subTest(tool=tool.name):
                seen = []
                kw = args.get(tool.name, {})

                def local(seen=seen):
                    seen.append(private.in_flight())
                    return False

                with mock.patch.object(backend, "is_local", local):
                    out = tool.run(**kw)
                self.assertEqual(seen, [1], out)
                self.assertEqual(private.in_flight(), 0)

                def boom(seen=seen):
                    seen.append(private.in_flight())
                    raise RuntimeError("boom")

                with mock.patch.object(backend, "is_local", boom):
                    with self.assertRaises(RuntimeError):
                        tool.run(**kw)
                self.assertEqual(seen, [1, 1])
                self.assertEqual(private.in_flight(), 0)

    def test_a_tool_written_later_is_counted_too(self):
        seen = []

        class Later(_ScreenTool):
            name = "screen_later"

            def run(self, **_):
                seen.append(private.in_flight())
                return "done"

        self.assertEqual(Later().run(), "done")
        self.assertEqual(seen, [1])
        self.assertEqual(private.in_flight(), 0)

    def test_a_call_that_fails_after_esc_returns_the_stop(self):
        class Fails(_ScreenTool):
            name = "screen_fails"

            def run(self, **_):
                private.abort()
                raise RuntimeError("a partial thing went wrong")

        self.assertEqual(Fails().run(), permissions.STOP_MESSAGE)

    def test_how_far_an_act_had_gone_is_traced_and_a_look_is_not(self):
        """The result says the turn stopped; the trace row says how many
        characters of a `type` had gone."""
        rows = []
        p = mock.patch.object(
            screen_tool.trace, "event", lambda k, **f: rows.append((k, f))
        )
        p.start()
        self.addCleanup(p.stop)

        class Types(_ScreenTool):
            name = "screen_types"
            dangerous = True

            def run(self, **_):
                private.abort()
                return "typed 500 of 1200 characters into the field — stopped"

        class Looks(_ScreenTool):
            name = "screen_looks"
            dangerous = False

            def run(self, **_):
                private.abort()
                return 'window "a stranger\'s title"'

        self.assertEqual(Types().run(), permissions.STOP_MESSAGE)
        private.resume()
        self.assertEqual(Looks().run(), permissions.STOP_MESSAGE)
        stopped = [f for k, f in rows if k == "screen_stopped"]
        self.assertEqual(len(stopped), 2, rows)
        self.assertIn("typed 500 of 1200", stopped[0]["had"])
        self.assertEqual(stopped[1]["had"], "")

    def test_the_control_a_failure_with_no_esc_is_not_a_stop(self):
        class Fails(_ScreenTool):
            name = "screen_fails"

            def run(self, **_):
                raise RuntimeError("a real failure")

        with self.assertRaises(RuntimeError):
            Fails().run()


# -- the escalation -----------------------------------------------------------


class TheEscalation(unittest.TestCase):
    """A call into X has no wall, and a program that grabs the server blocks it
    until the server goes away."""

    def setUp(self):
        _clean(self)
        self.said = []
        private.said = self.said.append
        self.rows = []
        real = private.trace.event

        def event(kind, **fields):
            self.rows.append((kind, fields))
            return real(kind, **fields)

        p = mock.patch.object(private.trace, "event", event)
        p.start()
        self.addCleanup(p.stop)

    def blocked(self):
        """A stand-in screen whose X call waits until its server dies."""
        block = threading.Event()
        self.addCleanup(block.set)
        d = StandDisplay(block=block)
        s = _stand_in(self, _deaf(), display=d)
        d.proc = s._proc
        return s, block

    def test_an_x_call_nothing_answers_is_ended_by_killing_the_screen(self):
        s, _block = self.blocked()
        p = s._proc
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: ScreenLook().run())
        th.join(0.3 + private._ESC_GRACE + MARGIN + 5)
        self.assertFalse(th.is_alive())
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(box["took"], 0.3 + private._ESC_GRACE + MARGIN)
        self.assertEqual(p.wait(5), -signal.SIGKILL)
        self.assertFalse(s.alive)
        self.assertEqual(len(self.said), 1, self.said)
        self.assertIn("private screen", self.said[0])
        stops = [f for k, f in self.rows if k == "screen_stop"]
        self.assertEqual(stops, [{"reason": "esc_unanswered"}])

    def test_a_call_that_returns_inside_the_grace_is_never_escalated(self):
        s, block = self.blocked()
        _abort_in(self, 0.1)
        threading.Timer(0.4, block.set).start()
        th, box = _in_thread(lambda: ScreenLook().run())
        th.join(5)
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive)
        self.assertEqual(self.said, [])

    def test_a_call_waiting_outside_xlib_is_never_escalated(self):
        """A blocking `approval` hook, a bus connect: a call can be in flight
        after Esc for reasons that end by themselves, and killing the user's
        programs for one would be Esc ending a healthy screen."""
        s, _block = self.blocked()
        hook = threading.Event()
        self.addCleanup(hook.set)

        class Hooked(_ScreenTool):
            name = "screen_hooked"

            def run(self, **_):
                hook.wait(30)
                return "done"

        th, box = _in_thread(Hooked().run)
        time.sleep(0.2)
        private.abort()
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive)
        self.assertEqual(self.said, [])
        hook.set()
        th.join(5)
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)

    def test_esc_interrupts_the_display_only_while_a_call_is_in_flight(
        self,
    ):
        """The stop that is not a close reaches a long `type` inside X; with
        nothing in flight there is nothing to interrupt."""
        d = StandDisplay()
        _stand_in(self, _deaf(), display=d)
        private.abort()
        self.assertEqual(d.interrupts, [])
        private.resume()
        self.assertEqual(d.interrupts, ["resume"])
        with private.calling():
            private.abort()
        self.assertEqual(d.interrupts, ["resume", "interrupt"])
        private.resume()
        self.assertEqual(d.interrupts[-1], "resume")

    def test_this_python_has_the_lock_the_kill_relies_on(self):
        """An upgrade that drops `Popen._waitpid_lock` goes red here rather
        than quietly turning the escalation off."""
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait(5)
        self.assertTrue(hasattr(p, "_waitpid_lock"))
        self.assertTrue(hasattr(p._waitpid_lock, "acquire"))

    def test_without_that_lock_it_kills_nothing_and_says_so(self):
        s = _stand_in(self, _deaf())
        p = s._proc
        lock = p._waitpid_lock
        del p._waitpid_lock
        self.addCleanup(setattr, p, "_waitpid_lock", lock)
        with mock.patch.object(private.os, "killpg") as killpg:
            self.assertFalse(s._kill_unanswered())
        killpg.assert_not_called()
        self.assertIn(
            ("screen_stop", {"reason": "esc_unanswered_not_killed"}),
            self.rows,
        )

    def test_a_call_started_after_the_press_is_no_reason(self):
        """The snapshot: call A was in flight at the press and leaves inside
        the grace; call B starts after it and blocks in X."""
        s, block = self.blocked()
        a_done = threading.Event()
        self.addCleanup(a_done.set)

        def call_a():
            with private.calling():
                a_done.wait(10)

        ta, _ = _in_thread(call_a)
        time.sleep(0.1)
        private.abort()

        def b_in_x():
            return s.display.in_xlib > 0

        # A tool's `run` is refused at entry while the flag stands, so
        # B is driven into the display directly, under the count.
        def call_b():
            with private.calling():
                s.display.windows()

        tb2, _ = _in_thread(call_b)
        self.assertTrue(screenrig.wait_for(b_in_x, 2))
        a_done.set()
        ta.join(5)
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive)
        self.assertEqual(self.said, [])
        block.set()
        tb2.join(5)

    def test_the_sentence_says_what_a_kill_without_a_namespace_leaves(self):
        """In `no_namespace` the group kill reaches the supervisor, the server
        and the bus; what the programs started themselves survives it, so
        "every program is gone" would be false there."""
        for state, says, not_says in (
            (
                "no_namespace",
                "may still be running",
                "every program on it is gone",
            ),
            ("fenced", "every program on it is gone", "may still be"),
            ("unsealed", "every program on it is gone", "may still be"),
        ):
            with self.subTest(state):
                self.said.clear()
                s, block = self.blocked()
                th, _ = _in_thread(lambda: ScreenLook().run())
                self.assertTrue(
                    screenrig.wait_for(lambda s=s: s.display.in_xlib > 0, 5)
                )
                s.state = state
                private.abort()
                th.join(private._ESC_GRACE + MARGIN + 5)
                self.assertEqual(len(self.said), 1, self.said)
                self.assertIn(says, self.said[0])
                self.assertNotIn(not_says, self.said[0])
                private.resume()

    def test_a_kill_is_said_once_per_screen(self):
        """A second Esc before the blocked call has returned does not signal,
        say or trace again."""
        block = threading.Event()
        self.addCleanup(block.set)
        d = StandDisplay(block=block)  # no proc: it outlives the kill
        _stand_in(self, _deaf(), display=d)
        th, _ = _in_thread(lambda: ScreenLook().run())
        self.assertTrue(screenrig.wait_for(lambda: d.in_xlib > 0, 5))
        private.abort()
        self.assertTrue(
            screenrig.wait_for(lambda: len(self.said) == 1, 5), self.said
        )
        with mock.patch.object(private.os, "killpg") as killpg:
            private.abort()
            time.sleep(private._ESC_GRACE + 0.5)
        killpg.assert_not_called()
        self.assertEqual(len(self.said), 1)
        stops = [f for k, f in self.rows if k == "screen_stop"]
        self.assertEqual(len(stops), 1, stops)
        block.set()
        th.join(5)

    def test_a_restarted_screen_is_killed_again(self):
        """Said once per launched PROCESS, not once per object: the same
        `Private` is started again by `start()`, and a mark on the object would
        leave the second grab a turn Esc cannot stop."""
        s, block = self.blocked()
        first = s._proc
        with mock.patch.object(
            private.os, "killpg", wraps=os.killpg
        ) as killpg:
            th, _ = _in_thread(lambda: ScreenLook().run())
            self.assertTrue(
                screenrig.wait_for(lambda: s.display.in_xlib > 0, 5)
            )
            private.abort()
            th.join(private._ESC_GRACE + MARGIN + 5)
            self.assertFalse(th.is_alive())
            self.assertEqual(killpg.call_count, 1)
            private.resume()

            block2 = threading.Event()
            self.addCleanup(block2.set)
            second = subprocess.Popen(
                _deaf(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

            def end(p=second):
                if p.poll() is None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    p.wait(5)

            self.addCleanup(end)
            self.assertIsNot(second, first)
            s._proc, s._lost = second, False
            s.display = StandDisplay(block=block2, proc=second)
            self.assertTrue(s.alive)

            th, box = _in_thread(lambda: ScreenLook().run())
            self.assertTrue(
                screenrig.wait_for(lambda: s.display.in_xlib > 0, 5)
            )
            private.abort()
            th.join(private._ESC_GRACE + MARGIN + 5)
            self.assertFalse(th.is_alive(), "the second grab was never ended")
            self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
            self.assertEqual(killpg.call_count, 2)
        self.assertEqual(len(self.said), 2, self.said)
        stops = [
            f
            for k, f in self.rows
            if k == "screen_stop" and f.get("reason") == "esc_unanswered"
        ]
        self.assertEqual(len(stops), 2, stops)

    def test_resume_disarms_it(self):
        s, block = self.blocked()
        th, box = _in_thread(lambda: ScreenLook().run())
        time.sleep(0.2)
        private.abort()
        private.resume()
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive)
        self.assertEqual(self.said, [])
        block.set()
        th.join(5)

    def test_one_timer_however_many_presses(self):
        _s, block = self.blocked()
        th, _box = _in_thread(lambda: ScreenLook().run())
        time.sleep(0.2)
        for _ in range(5):
            private.abort()
        self.assertEqual(len(_esc_threads()), 1)
        private.resume()
        block.set()
        th.join(5)

    def test_no_thread_of_ours_once_nothing_is_in_flight(self):
        _s, block = self.blocked()
        th, _box = _in_thread(lambda: ScreenLook().run())
        time.sleep(0.2)
        private.abort()
        block.set()
        th.join(5)
        self.assertTrue(
            screenrig.wait_for(
                lambda: not _esc_threads(), private._ESC_GRACE / 3
            )
        )

    def test_the_kill_never_signals_a_process_already_reaped(self):
        s = _stand_in(self, _deaf())
        p = s._proc
        p.stdin.close()
        p.wait(5)
        with mock.patch.object(private.os, "killpg") as killpg:
            self.assertFalse(s._kill_unanswered())
        killpg.assert_not_called()

    def test_the_kill_never_signals_a_screen_already_being_ended(self):
        s = _stand_in(self, _deaf())
        p, s._proc = s._proc, None
        self.addCleanup(lambda: (p.stdin.close(), p.wait(5)))
        with mock.patch.object(private.os, "killpg") as killpg:
            self.assertFalse(s._kill_unanswered())
        killpg.assert_not_called()


# -- the probe ------------------------------------------------------------


class _Probed(_ScreenTool):
    """A screen tool whose probe reads the screen, as `screen_act`'s does."""

    name = "screen_probed"
    dangerous = True
    via = "display"

    def permit_probe(self, args):
        s = private.current()
        if self.via == "display":
            s.display.windows()
        else:
            s.tree.look()
        return "yolo", True

    def run(self, **_):
        private.current().display.windows()
        return "done"


class TheProbeIsAScreenCall(unittest.TestCase):
    """The loop asks a gated tool's `permit_probe` before `run`, on the same
    worker; `screen_act`'s reads the tree and X."""

    def setUp(self):
        _clean(self)
        self.said = []
        private.said = self.said.append

    def test_every_screen_tool_is_counted_during_its_probe(self):
        args = {
            "screen_act": {"act": "press", "element": "e1"},
            "screen_open": {"command": "true"},
        }
        probed = [t for t in SCREEN_TOOLS if hasattr(t, "permit_probe")]
        self.assertTrue(probed)
        for tool in probed:
            with self.subTest(tool=tool.name):
                seen = []

                def local(seen=seen):
                    seen.append(private.in_flight())
                    return False

                with mock.patch.object(backend, "is_local", local):
                    tool.permit_probe(args.get(tool.name, {}))
                self.assertEqual(seen, [1])
                self.assertEqual(private.in_flight(), 0)

                def boom(seen=seen):
                    seen.append(private.in_flight())
                    raise RuntimeError("boom")

                with mock.patch.object(backend, "is_local", boom):
                    try:
                        tool.permit_probe(args.get(tool.name, {}))
                    except RuntimeError:
                        pass
                self.assertEqual(seen, [1, 1])
                self.assertEqual(private.in_flight(), 0)

    def test_a_probe_blocked_in_x_is_ended_by_the_escalation(self):
        block = threading.Event()
        self.addCleanup(block.set)
        d = StandDisplay(block=block)
        s = _stand_in(self, _deaf(), display=d)
        d.proc = s._proc
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: _Probed().permit_probe({}))
        th.join(0.3 + private._ESC_GRACE + MARGIN + 5)
        self.assertEqual(box.get("out"), ("", False), box)
        self.assertLess(box["took"], 0.3 + private._ESC_GRACE + MARGIN)
        self.assertEqual(len(self.said), 1, "the escalation never ran")

    def test_a_probe_on_a_deaf_tree_returns_at_once(self):
        peer = Peer()
        _stand_in(self, _deaf(), the_tree=peer)
        tool = _Probed()
        tool.via = "tree"
        _abort_in(self, 0.3)
        th, box = _in_thread(lambda: tool.permit_probe({}))
        th.join(5)
        self.assertEqual(box.get("out"), ("", False), box)
        self.assertLess(box["took"], 0.3 + 1.0)
        self.assertTrue(peer.closed)

    def test_a_probe_with_no_press_answers_as_it_would(self):
        _stand_in(self, _deaf())
        self.assertEqual(_Probed().permit_probe({}), ("yolo", True))

    def test_run_does_not_start_with_the_press_standing(self):
        calls = []

        class Recording(StandDisplay):
            def windows(self):
                calls.append("windows")
                return []

        _stand_in(self, _deaf(), display=Recording())
        tool = _Probed()
        tool.prompt_answered = True  # left over from an earlier card
        private.abort()
        self.assertEqual(tool.run(), permissions.STOP_MESSAGE)
        self.assertEqual(calls, [])
        self.assertIs(tool.prompt_answered, False)
        private.resume()
        self.assertEqual(tool.run(), "done")
        self.assertEqual(calls, ["windows"])

    def test_a_press_as_the_call_is_counted_is_seen_at_entry(self):
        """The entry check was asked BEFORE the call was counted: a press
        between the two raised the flag, found nothing in flight, and the whole
        act ran."""
        calls = []

        class Recording(StandDisplay):
            def windows(self):
                calls.append("windows")
                return []

        _stand_in(self, _deaf(), display=Recording())
        real = private.calling
        counted = []

        @contextlib.contextmanager
        def pressed_as_counted():
            with real():
                counted.append(private.in_flight())
                private.abort()
                yield

        rows = []
        tool = _Probed()
        tool.prompt_answered = True  # left over from an earlier card
        tool._shown = "the last call's row"
        with (
            mock.patch.object(private, "calling", pressed_as_counted),
            mock.patch.object(
                screen_tool.trace,
                "event",
                side_effect=lambda kind, **kw: rows.append((kind, kw)),
            ),
        ):
            out = tool.run()
        self.assertEqual(counted, [1], "the stand-in never ran")
        self.assertEqual(calls, [], "the act ran after the press")
        self.assertEqual(out, permissions.STOP_MESSAGE)
        # The entry refusal, exactly: nothing done, the per-call record
        # cleared.
        self.assertIn(
            ("screen_stopped", {"tool": "screen_probed", "had": ""}), rows
        )
        self.assertIs(tool.prompt_answered, False)
        self.assertIsNone(tool._shown)


# -- a call answered at entry leaves no row --------------------------------


class AStoppedCallLeavesNoRow(unittest.TestCase):
    """`registry.dispatch_view` asks `tool.view(args, result)`, and the phone
    prints its summary as what the tool did."""

    def setUp(self):
        _clean(self)
        # A supervisor that answers: the look's control runs for real.
        _stand_in(self, _answers())

    def stopped(self, tool, args):
        private.abort()
        out = tool.run(**args)
        self.assertEqual(out, permissions.STOP_MESSAGE)
        return out

    def test_every_screen_tool_with_a_view_is_covered(self):
        with_view = sorted(
            t.name for t in SCREEN_TOOLS if "view" in type(t).__dict__
        )
        self.assertEqual(
            with_view, ["screen_act", "screen_look", "screen_open"]
        )

    def test_a_look(self):
        tool = ScreenLook()
        out = tool.run()
        self.assertIsNotNone(
            tool.view({}, out), "the control recorded nothing"
        )
        stopped = self.stopped(tool, {})
        self.assertIsNone(tool.view({}, stopped))
        # The control: after resume the same call records its own row.
        private.resume()
        out = tool.run()
        self.assertIsNotNone(tool.view({}, out), out)

    def test_an_act(self):
        # A real act needs a supervisor that answers and an element on
        # a live screen
        tool = screen_tool.ScreenAct()
        args = {"act": "press", "element": "e1"}
        tool._show("press", "OK", "dialog")
        self.assertIsNotNone(tool.view(args, "pressed OK"))
        stopped = self.stopped(tool, args)
        self.assertIsNone(tool.view(args, stopped))
        private.resume()
        tool._show("press", "OK", "dialog")
        self.assertIsNotNone(tool.view(args, "pressed OK"))

    def test_an_open(self):
        # As for the act: `run` records its row as a plain string on
        # `_shown`; a real start needs a supervisor that spawns.
        tool = screen_tool.ScreenOpen()
        args = {"command": "true"}
        tool._shown = "started · window Untitled"
        self.assertIsNotNone(tool.view(args, "started on the screen"))
        stopped = self.stopped(tool, args)
        self.assertIsNone(tool.view(args, stopped))
        private.resume()
        tool._shown = "started · window Untitled"
        self.assertIsNotNone(tool.view(args, "started on the screen"))


# -- live screens -------------------------------------------------------------


def _live_state() -> str:
    return "fenced" if "fenced" in screenrig.buildable() else "no_namespace"


class _Live(unittest.TestCase):
    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        _clean(self)
        self.state = _live_state()
        cm = screenrig.force(self.state)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def start(self) -> private.Private:
        s = private.Private()
        _install(self, s)
        run = paths.screen_run_dir()
        self.since = screenrig.boot_ticks()
        self.spawned: list[int] = []
        self.addCleanup(screenrig.sweep, run)
        self.addCleanup(self.assert_nothing_left, run)
        self.addCleanup(s.stop)
        s.start()
        return s

    def spawn(self, s, argv) -> int:
        pid = s.spawn(argv, cwd=str(self.work()))
        self.spawned.append(pid)
        return pid

    def work(self) -> Path:
        d = paths.screen_dir() / "home" / "work"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def assert_nothing_left(self, run):
        gone = screenrig.wait_for(
            lambda: not screenrig.processes_naming(run), timeout=5
        )
        self.assertTrue(
            gone, f"left running: {screenrig.processes_naming(run)}"
        )
        if self.state == "no_namespace" and self.spawned:
            sids = self.spawned
            clear = screenrig.wait_for(
                lambda: not screenrig.in_sessions(sids, since=self.since),
                timeout=3,
            )
            left = screenrig.in_sessions(sids, since=self.since)
            screenrig.end_sessions(sids, since=self.since)
            self.assertTrue(clear, f"left in its sessions: {left}")


class EscDuringAStart(_Live):
    def test_a_press_during_start_ends_it_at_once_with_nothing_left(self):
        """The ready wait takes no grace: Esc ends a start where it is, and the
        half-made screen is killed before any program exists."""
        s = private.Private()
        _install(self, s)
        run = paths.screen_run_dir()
        self.since = screenrig.boot_ticks()
        self.spawned = []
        self.addCleanup(screenrig.sweep, run)
        self.addCleanup(self.assert_nothing_left, run)
        self.addCleanup(s.stop)
        _abort_in(self, 0.1)
        t0 = time.monotonic()
        with self.assertRaises(private.Unavailable):
            s.start()
        self.assertLess(time.monotonic() - t0, 0.1 + 1.0)
        self.assertFalse(s.alive)


class AHealthyScreenSurvivesEsc(_Live):
    def test_esc_during_a_look_with_wait_leaves_the_screen_and_its_program(
        self,
    ):
        s = self.start()
        title = "survives esc"
        screenrig.plain_window(s.number, s.cookie, title)
        self.assertTrue(
            screenrig.wait_for(lambda: screenrig.by_title(s.display, title))
        )
        look = ScreenLook()
        look.run()
        _abort_in(self, 0.5)
        th, box = _in_thread(lambda: look.run(wait=10))
        th.join(10)
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(box["took"], 0.5 + 1.0)
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive)
        self.assertIsNotNone(screenrig.by_title(s.display, title))
        private.resume()
        again = look.run()
        self.assertIn(title, again)
        self.assertNotIn("no element can be listed", again)


class AnOpenWaitingForItsWindow(_Live):
    def test_esc_ends_an_open_waiting_for_its_window(self):
        """`screen_open` waits up to its own five seconds for a window through
        `_until`, so the flag reaches it between polls."""
        from tests.test_screen_open import keep_approvals, mode
        from yvsai.tools.screen import ScreenOpen

        if self.state != "fenced":
            self.skipTest("the leak check for an open needs the namespace")
        keep_approvals(self)
        mode("yolo")
        s = self.start()
        _abort_in(self, 0.5)
        th, box = _in_thread(lambda: ScreenOpen().run(command="sleep 30"))
        th.join(screen_tool._OPEN_WAIT + 5)
        self.assertEqual(box.get("out"), permissions.STOP_ACTED_MESSAGE, box)
        self.assertLess(box["took"], 0.5 + 1.0)
        self.assertTrue(s.alive, "Esc ended a healthy screen")


class ALongTypeSurvivesEsc(_Live):
    def test_esc_ends_a_type_at_the_next_stroke_and_keeps_the_screen(self):
        """A piece of characters the map lacks runs for seconds inside X, on
        rebind settles."""
        said = []
        private.said = said.append
        s = self.start()
        d = s.display
        text = "".join(chr(c) for c in range(0x4E00, 0x4E00 + 120))

        def typing():
            with private.calling():
                d.type_text(text)

        th, box = _in_thread(typing)
        self.assertTrue(
            screenrig.wait_for(lambda: d._spare == [] and len(d._lent) > 1)
        )
        t0 = time.monotonic()
        private.abort()
        th.join(10)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIsInstance(box.get("error"), x11.Interrupted, box)
        time.sleep(private._ESC_GRACE + 0.5)
        self.assertTrue(s.alive, "Esc ended a healthy screen")
        self.assertEqual(said, [])
        private.resume()
        d.type_text("ok")


def _grabbed(test: unittest.TestCase, line: str) -> None:
    """Go on only when the fixture's line says it grabbed the server."""
    if line.startswith("refused"):
        test.fail(f"the grab fixture refused the screen's display: {line!r}")
    if "grabbed" not in line:
        test.skipTest(f"the grab fixture could not be built: {line!r}")


class TheGrabFixturesLine(unittest.TestCase):
    def test_a_refused_grab_fails(self):
        try:
            with self.assertRaises(self.failureException):
                _grabbed(self, "refused: opened b':0', was handed b':7'")
        except unittest.SkipTest as e:
            self.fail(f"a refused grab was skipped: {e}")

    def test_a_fixture_that_could_not_run_skips(self):
        with self.assertRaises(unittest.SkipTest):
            _grabbed(self, "no display")

    def test_a_grab_goes_on(self):
        _grabbed(self, "grabbed")


class AServerGrab(_Live):
    """A look parked inside X, which only the server's end can wake."""

    def never_asks(self) -> None:
        p = mock.patch.object(x11.Display, "immune", lambda self: False)
        p.start()
        self.addCleanup(p.stop)

    def ended(self, s, said: list, times: int) -> None:
        """The screen is gone and said so. The look wakes on the server's end,
        some milliseconds before the kill that ended it has finished."""
        self.assertTrue(screenrig.wait_for(lambda: not s.alive, 5))
        self.assertTrue(screenrig.wait_for(lambda: len(said) >= times, 5))
        self.assertEqual(len(said), times, said)

    def test_the_grab_fixture_refuses_a_display_it_was_not_handed(self):
        """Handed another display's name, it exits before grabbing: the
        screen's own windows still answer at once."""
        python = "/usr/bin/python3"
        if not os.access(python, os.X_OK):
            self.skipTest("no system python to grab the server with")
        s = self.start()
        run = paths.screen_run_dir()
        pid = self.spawn(
            s, [python, "-c", _GRAB, ":99999", "grabber", str(run)]
        )
        line = screenrig.wait_for_text(s.log(pid), timeout=10)
        self.assertIn("refused", line)
        self.assertNotIn("grabbed", line)
        exits = screenrig.wait_for(s.exited, 10)
        self.assertEqual([(p, c) for p, c, _ in exits], [(pid, 4)])
        t0 = time.monotonic()
        s.display.windows()
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_a_look_behind_a_grab_returns_the_stop_and_the_screen_goes(self):
        python = "/usr/bin/python3"
        if not os.access(python, os.X_OK):
            self.skipTest("no system python to grab the server with")
        said = []
        private.said = said.append
        self.never_asks()
        s = self.start()
        run = paths.screen_run_dir()
        pid = self.spawn(
            s, [python, "-c", _GRAB, f":{s.number}", "grabber", str(run)]
        )
        line = screenrig.wait_for_text(s.log(pid), timeout=10)
        _grabbed(self, line)
        th, box = _in_thread(lambda: ScreenLook().run())
        self.assertTrue(screenrig.wait_for(lambda: s.display.in_xlib > 0, 10))
        t0 = time.monotonic()
        private.abort()
        th.join(private._ESC_GRACE + MARGIN + 10)
        self.assertFalse(th.is_alive(), "the look never returned")
        self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
        self.assertLess(time.monotonic() - t0, private._ESC_GRACE + MARGIN)
        self.ended(s, said, 1)
        private.resume()
        self.assertTrue(
            ScreenLook().run().startswith("the private screen stopped")
        )

    def test_a_restarted_screen_grabbed_again_is_killed_again(self):
        """The same object, started again in the same conversation, and grabbed
        again: Esc ends it again, and nothing is left."""
        python = "/usr/bin/python3"
        if not os.access(python, os.X_OK):
            self.skipTest("no system python to grab the server with")
        said = []
        private.said = said.append
        self.never_asks()
        s = self.start()
        run = paths.screen_run_dir()
        for round_ in (1, 2):
            if round_ == 2:
                s.start()
                self.assertTrue(s.alive)
            pid = self.spawn(
                s, [python, "-c", _GRAB, f":{s.number}", "grabber", str(run)]
            )
            line = screenrig.wait_for_text(s.log(pid), timeout=10)
            _grabbed(self, line)
            th, box = _in_thread(lambda: ScreenLook().run())
            self.assertTrue(
                screenrig.wait_for(lambda: s.display.in_xlib > 0, 10)
            )
            private.abort()
            th.join(private._ESC_GRACE + MARGIN + 10)
            self.assertFalse(th.is_alive(), f"round {round_}: never returned")
            self.assertEqual(box.get("out"), permissions.STOP_MESSAGE, box)
            self.ended(s, said, round_)
            private.resume()


# -- the conversation owns the screen -----------------------------------------


class _App:
    """What `/new` and `/resume` touch on the app."""

    t = theme.get(theme.DEFAULT)
    screen = None
    model = None
    _pct_cache = None
    _ctx_warned = False
    _ctx_cache = None
    _last_prompt_tokens = 0
    _measured_at = 0
    _titles_written = 0

    def __init__(self, history=(), sid=None):
        self.transcript = SimpleNamespace(clear=lambda: None)
        self.history = list(history)
        self.settings = {}
        self._session_id = sid
        self._screened = False

    def effective_ctx(self):
        return 0

    def _replay(self, msgs, turns=0):
        pass


class Recording(private.Private):
    """A screen that says whether it is running and records each stop with what
    the conversation was at that moment."""

    def __init__(self, app, running=True):
        super().__init__()
        self.app = app
        self.running = running
        self.stops: list[tuple] = []

    @property
    def alive(self):
        return self.running

    def stop(self):
        self.stops.append(
            (self.app._session_id, list(self.app.history), consent.shared)
        )
        self.running = False


def _said(test) -> io.StringIO:
    out = io.StringIO()
    test.addCleanup(render.set_sink, render._sink)
    render.set_sink(out)
    return out


def _a_row(text: str = "hello there") -> int:
    from yvsai.store.db import db

    d = db()
    sid = d.new_session("", {})
    d.add_message(sid, 0, "user", text, None, None, None)
    d.add_message(sid, 1, "assistant", "hi", None, None, None)
    d.set_title(sid, text)
    return sid


class TheConversationOwnsTheScreen(unittest.TestCase):
    def setUp(self):
        _clean(self)
        self.addCleanup(consent.reset)

    def test_new_stops_it_before_the_conversation_changes(self):
        from yvsai.commands.session import cmd_new

        out = _said(self)
        here = _a_row("the one being left")
        app = _App(history=[], sid=here)
        s = Recording(app)
        _install(self, s)
        cmd_new(app)
        self.assertEqual(len(s.stops), 1)
        self.assertEqual(s.stops[0][0], here, "stopped after the switch")
        self.assertIn("private screen", out.getvalue())

    def test_new_says_nothing_when_no_screen_ran(self):
        from yvsai.commands.session import cmd_new

        out = _said(self)
        app = _App()
        s = Recording(app, running=False)
        _install(self, s)
        cmd_new(app)
        self.assertNotIn("private screen", out.getvalue())

    def test_resume_stops_it_before_the_conversation_changes(self):
        from yvsai.commands.session import cmd_resume

        out = _said(self)
        here = _a_row("the one open now")
        target = _a_row("the one to reopen")
        app = _App(history=[], sid=here)
        s = Recording(app)
        _install(self, s)
        cmd_resume(app, f"#{target}")
        self.assertEqual(app._session_id, target, "the resume did not run")
        self.assertEqual(len(s.stops), 1)
        self.assertEqual(s.stops[0][0], here, "stopped after the switch")
        self.assertIn("private screen", out.getvalue())

    def test_a_no_at_the_resume_card_keeps_the_screen(self):
        from yvsai.commands.session import cmd_resume
        from yvsai.store.db import db

        _said(self)
        here = _a_row("the one open now")
        target = _a_row("a marked one")
        db().mark_screened(target)
        app = _App(sid=here)
        app.remote = SimpleNamespace(name="somewhere")
        app._share_card = lambda *a, **k: False
        s = Recording(app)
        _install(self, s)
        cmd_resume(app, f"#{target}")
        self.assertEqual(app._session_id, here)
        self.assertEqual(s.stops, [])
        self.assertTrue(s.alive)

    def test_a_yes_at_the_resume_card_survives_the_stop(self):
        """The stop runs before the card's yes is applied and never resets the
        agreement itself, so the yes given at this resume stands."""
        from yvsai.commands.session import cmd_resume
        from yvsai.store.db import db

        _said(self)
        here = _a_row("the one open now")
        target = _a_row("a marked one")
        db().mark_screened(target)
        app = _App(sid=here)
        app.remote = SimpleNamespace(name="somewhere")
        app._share_card = lambda *a, **k: True
        s = Recording(app)
        _install(self, s)
        cmd_resume(app, f"#{target}")
        self.assertEqual(app._session_id, target)
        self.assertEqual(len(s.stops), 1)
        self.assertTrue(consent.shared)

    def test_consent_is_reset_once_at_each_door(self):
        """Already at both doors before this task; a second reset at `/resume`
        would wipe the yes given at that resume's card."""
        from yvsai.commands.session import cmd_resume, reset_for_new

        for fn in (reset_for_new, cmd_resume):
            with self.subTest(fn=fn.__name__):
                self.assertEqual(
                    inspect.getsource(fn).count("consent.reset()"), 1
                )

    def test_after_the_stop_consent_judges_todays_state(self):
        """`consent` judges the running screen's state while one is alive or
        ending; once `stop_current()` has dropped it, the fresh object is
        neither, and today's state is judged."""
        app = _App()
        _install(self, Recording(app))
        private.stop_current()
        self.assertEqual(consent._judged(), private.state())

    def test_screen_private_off_keeps_the_same_screen(self):
        """`/screen private off` stops the screen of the SAME conversation, so
        its next look must still say the screen stopped: that door stops the
        object and never drops it."""
        from yvsai.commands import screen as screen_cmd

        src = inspect.getsource(screen_cmd._private_off)
        self.assertIn("s.stop()", src)
        self.assertNotIn("stop_current", src)
        s = private.Private()
        s.started_once = True
        _install(self, s)
        private.current().stop()
        self.assertIs(private.current(), s)
        self.assertEqual(ScreenLook().run(), screen_tool._STOPPED)

    def test_quitting_stops_the_screen(self):
        """The screen dies with the process in any case and this is the orderly
        teardown, on the exit path, beside the subagents and the server."""
        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        tail = src[src.index("finally:") :]
        self.assertIn("private.stop_current()", tail)


class AfterNewALookFindsNoScreen(_Live):
    def test_new_takes_a_live_screen_down_and_a_picture_look_finds_none(
        self,
    ):
        """After /new: not alive, nothing of it running, and a picture look
        straight after says the screen is not running."""
        from yvsai.commands.session import cmd_new

        _said(self)
        s = self.start()
        run = paths.screen_run_dir()
        app = _App()
        cmd_new(app)
        self.assertFalse(s.alive)
        self.assertTrue(
            screenrig.wait_for(
                lambda: not screenrig.processes_naming(run), timeout=5
            ),
            screenrig.processes_naming(run),
        )
        shown = []
        _ScreenTool.picture_hook = staticmethod(
            lambda p, k: shown.append(p) or "read"
        )
        out = ScreenLook().run(picture=True)
        self.assertEqual(out, screen_tool._NOT_RUNNING)
        self.assertIsNot(private.current(), s, "the old screen was kept")
        self.assertNotIn("could not be saved", out)
        self.assertEqual(shown, [])


class AStopSaysWhenTheActHadBegun(unittest.TestCase):
    def setUp(self):
        _clean(self)
        self.rows = []
        p = mock.patch.object(
            screen_tool.trace, "event", lambda k, **f: self.rows.append((k, f))
        )
        p.start()
        self.addCleanup(p.stop)

    def tool(self, begins=True, says='clicked a stranger\'s "Send"'):
        class Acts(_ScreenTool):
            name = "screen_acts"
            dangerous = True

            def run(self, **_):
                if begins:
                    self._acting = True
                private.abort()
                return says

        return Acts()

    def test_an_act_under_way_says_it_may_have_happened(self):
        out = self.tool().run()
        self.assertEqual(out, permissions.STOP_ACTED_MESSAGE)
        self.assertTrue(out.startswith(permissions.STOP_MESSAGE))
        # This program's sentence, and none of the tool's.
        self.assertNotIn("Send", out)
        (row,) = [f for k, f in self.rows if k == "screen_stopped"]
        self.assertIn("Send", row["had"])

    def test_one_stopped_before_it_began_says_only_that_it_stopped(self):
        out = self.tool(begins=False, says="BLOCKED: look again.").run()
        self.assertEqual(out, permissions.STOP_MESSAGE)

    def test_the_mark_is_one_calls_and_not_the_next(self):
        tool = self.tool()
        self.assertEqual(tool.run(), permissions.STOP_ACTED_MESSAGE)
        private.resume()
        type(tool).run = screen_tool._stoppable(
            lambda self, **_: (private.abort(), "BLOCKED: no.")[1]
        )
        self.assertEqual(tool.run(), permissions.STOP_MESSAGE)

    def test_a_call_stopped_at_the_door_never_began(self):
        tool = self.tool()
        tool._acting = True  # left by an earlier call
        private.abort()
        self.assertEqual(tool.run(), permissions.STOP_MESSAGE)

    def test_a_look_never_says_it(self):
        class Looks(_ScreenTool):
            name = "screen_looks"
            dangerous = False

            def run(self, **_):
                self._acting = True  # a mark it has no business setting
                private.abort()
                return 'window "a stranger\'s title"'

        self.assertEqual(Looks().run(), permissions.STOP_MESSAGE)

    def test_a_look_promoted_by_approve_reads_is_still_a_look(self):
        """`approve_reads` sets `dangerous` on every tool so that it asks
        first."""

        class Looks(_ScreenTool):
            name = "screen_looks"
            dangerous = False

            def run(self, **_):
                private.abort()
                return 'window "a stranger\'s title"'

        tool = Looks()
        tool._declared_dangerous = False
        tool.dangerous = True
        self.assertEqual(tool.run(), permissions.STOP_MESSAGE)
        (row,) = [f for k, f in self.rows if k == "screen_stopped"]
        self.assertEqual(row["had"], "")

    def test_a_card_left_unanswered_is_the_tools_own_refusal(self):
        said = permissions.refusal_message(permissions.UNANSWERED)
        out = self.tool(says=said).run()
        self.assertEqual(out, said)
        self.assertTrue(permissions.is_refusal(out))


class TheLoopKeepsTheToolsOwnStop(unittest.TestCase):
    """Once the interrupt is set the loop replaces a result with the stop
    message."""

    def test_the_longer_one_is_kept(self):
        acted = permissions.STOP_ACTED_MESSAGE
        self.assertEqual(permissions.stop_message(acted), acted)

    def test_anything_else_is_the_plain_one(self):
        plain = permissions.STOP_MESSAGE
        for own in (
            "",
            "error: exit -15",
            'clicked "Send"',
            plain,
            "look: " + permissions.STOP_ACTED_MESSAGE,
            permissions.STOP_ACTED_MESSAGE + " and then some",
        ):
            with self.subTest(own=own[:30]):
                self.assertEqual(permissions.stop_message(own), plain)

    def test_it_teaches_what_a_stop_teaches(self):
        """Nothing: neither is a refusal, a failure or a block the repeat guard
        charges."""
        acted = permissions.STOP_ACTED_MESSAGE
        self.assertFalse(permissions.is_refusal(acted))
        self.assertFalse(
            acted.lstrip().lower().startswith(("error", "blocked"))
        )


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
