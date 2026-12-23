"""A private screen's life: it starts, it runs programs, and it ends."""

from __future__ import annotations

import contextlib
import errno
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import ANY

from tests import replhooks
from tests import screenrig
from tests.screenrig import (
    end_sessions,
    in_sessions,
    path_without,
    processes_naming,
    sweep,
)
from yvsai import paths
from yvsai.core.screen import host, private


@contextlib.contextmanager
def session(uuid: str):
    """This process pointed at another session, and back."""
    prev = os.environ.get("YVSAI_SESSION")
    paths.set_current_session(uuid)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("YVSAI_SESSION", None)
        else:
            os.environ["YVSAI_SESSION"] = prev


def listens_here(number: int, run) -> bool:
    """Whether the X socket listening at `number` is held by a process whose
    command line names `run`."""
    name = f"@/tmp/.X11-unix/X{int(number)}"
    inodes = set()
    with open("/proc/net/unix") as f:
        next(f)
        for line in f:
            cols = line.split()
            # A listening socket is unconnected (st 01) with the
            # accepting flag set (0x10000).
            if (
                len(cols) >= 8
                and cols[-1] == name
                and cols[5] == "01"
                and int(cols[3], 16) & 0x10000
            ):
                inodes.add(f"socket:[{cols[6]}]")
    for pid in processes_naming(run):
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"/proc/{pid}/fd/{fd}") in inodes:
                    return True
            except OSError:
                continue
    return False


def work_dir() -> str:
    """A directory programs on the screen can see in every state."""
    d = paths.screen_dir() / "home" / "work"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


# A sleeper and a program that ignores TERM, each naming the run directory as
# an argument so that `processes_naming` can see it
def sleeper(run) -> list[str]:
    return ["/bin/sh", "-c", "sleep 300; :", "sleeper", str(run)]


def ignorer(run) -> list[str]:
    return [
        "/bin/sh",
        "-c",
        "trap '' TERM; while :; do sleep 1; done",
        "ignorer",
        str(run),
    ]


# The states with no namespace: there a process a program started does not name
# the run directory, and the session id is what finds it.
NO_NAMESPACE = ("no_namespace",)


class Recorded(private.Private):
    """A `Private` that remembers the pid of every program it started."""

    def __init__(self):
        super().__init__()
        self.spawned: list[int] = []
        self.since = screenrig.boot_ticks()

    def spawn(self, argv, cwd):
        pid = super().spawn(argv, cwd)
        self.spawned.append(pid)
        return pid


def leftovers(state: str, sids, since: int) -> list[str]:
    """What is still running in the sessions `sids` and started at or after
    `since` (a `boot_ticks()` mark), ended, and described."""
    if state not in NO_NAMESPACE or not sids:
        return []
    if screenrig.wait_for(
        lambda: not in_sessions(sids, since=since), timeout=3
    ):
        return []
    found = [_cmdline(p) or str(p) for p in in_sessions(sids, since=since)]
    end_sessions(sids, since=since)
    return found


class _Screens(unittest.TestCase):
    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")

    def end_the_limits_survivors(self, s: Recorded) -> None:
        """For a test where the supervisor was SIGKILLed with no namespace: the
        programs themselves are gone (their parent-death signal), and what they
        started is ended here."""
        self.assertIn(s.state, NO_NAMESPACE)
        self.assertTrue(
            screenrig.wait_for(
                lambda: (
                    not (
                        set(in_sessions(s.spawned, since=s.since))
                        & set(s.spawned)
                    )
                ),
                timeout=3,
            ),
            "a program itself outlived its supervisor",
        )
        end_sessions(s.spawned, since=s.since)
        self.assertTrue(
            screenrig.wait_for(
                lambda: not in_sessions(s.spawned, since=s.since), timeout=3
            )
        )

    @contextlib.contextmanager
    def started(self):
        """A started screen, stopped when the block ends however it ends."""
        s = Recorded()
        clean = False
        try:
            s.start()
            yield s
            clean = True
        finally:
            s.stop()
            sweep(paths.screen_run_dir())
            left = leftovers(s.state, s.spawned, s.since)
            if clean and left:
                self.fail(f"left running after the screen ended: {left}")


class AScreenStartsAndStops(_Screens):
    def test_it_starts_and_the_driver_can_capture_it(self):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                self.assertTrue(s.alive)
                self.assertEqual(s.state, st)
                self.assertEqual(s.display.size(), private.SIZE)

    def test_a_picture_of_the_whole_screen_goes_out_as_it_is(self):
        """A picture wider than `imaging.MAX_EDGE` (1568) is shrunk by a
        program the machine may not have, at a ratio that blurs text, and with
        none it is replaced by a sentence."""
        from yvsai.core import imaging
        from yvsai.core.screen import x11

        w, h = private.SIZE
        self.assertEqual((w, h), (1568, 980))
        self.assertLessEqual(max(w, h), imaging.MAX_EDGE)
        self.assertEqual(w * 1000, h * 1600, "not the shape he chose")
        self.assertEqual(private._spec("/d", "/r", None)["size"], [w, h])
        self.assertFalse(imaging.too_big(x11.png(w, h, bytes(w * h * 3))))
        # The control: the size as asked would not have.
        self.assertTrue(
            imaging.too_big(x11.png(1600, 1000, bytes(1600 * 1000 * 3)))
        )

    def test_two_screens_get_different_numbers_and_neither_is_the_live_one(
        self,
    ):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st):
                with (
                    session("aaaaaaaa-0000-0000-0000-000000000000"),
                    self.started() as a,
                    session("bbbbbbbb-0000-0000-0000-000000000000"),
                    self.started() as b,
                ):
                    self.assertNotEqual(a.number, b.number)
                    for s, sid in ((a, "aaaaaaaa"), (b, "bbbbbbbb")):
                        with session(sid + "-0000-0000-0000-000000000000"):
                            run = paths.screen_run_dir()
                        self.assertTrue(
                            listens_here(s.number, run), (s.number, run)
                        )
                    self.assertEqual(a.display.size(), private.SIZE)
                    self.assertEqual(b.display.size(), private.SIZE)

    def test_a_spawned_program_gets_the_built_environment_only(self):
        os.environ["SECRET_FROM_THE_SHELL"] = "x"
        self.addCleanup(os.environ.pop, "SECRET_FROM_THE_SHELL", None)
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                work = work_dir()
                out = Path(work) / "env.txt"
                out.unlink(missing_ok=True)
                s.spawn(["/bin/sh", "-c", f"env > {out}"], cwd=work)
                env = screenrig.wait_for_file(out)
                self.assertIn(f"HOME={paths.screen_dir()}/home", env)
                self.assertIn(f"DISPLAY=:{s.number}", env)
                self.assertNotIn("SECRET_FROM_THE_SHELL", env)
                self.assertNotIn("WAYLAND_DISPLAY", env)

    def test_a_program_that_dies_at_once_is_reported_once_with_its_last_line(
        self,
    ):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                s.spawn(
                    ["/bin/sh", "-c", "echo no such display >&2; exit 3"],
                    cwd=work_dir(),
                )
                self.assertEqual(
                    screenrig.wait_for(s.exited), [(ANY, 3, "no such display")]
                )
                self.assertEqual(s.exited(), [])

    def test_stop_leaves_nothing_running(self):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st):
                run = paths.screen_run_dir()
                with self.started() as s:
                    s.spawn(sleeper(run), cwd=work_dir())
                    s.spawn(ignorer(run), cwd=work_dir())
                    self.assertGreaterEqual(
                        len(
                            screenrig.wait_for(
                                lambda run=run: processes_naming(run)
                            )
                        ),
                        5,
                    )
                    s.stop()
                    self.assertFalse(s.alive)
                    self.assertEqual(
                        screenrig.wait_for(
                            lambda run=run: not processes_naming(run),
                            timeout=3,
                        ),
                        True,
                        processes_naming(run),
                    )

    def test_a_program_that_reads_stdin_gets_end_of_file_not_the_protocol(
        self,
    ):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                pid = s.spawn(
                    ["/bin/sh", "-c", "cat; echo done"], cwd=work_dir()
                )
                self.assertEqual(screenrig.wait_for(s.exited)[0][:2], (pid, 0))
                # The pipe still works: `cat` ate no request
                # line.
                self.assertIsInstance(
                    s.spawn(["/bin/true"], cwd=work_dir()), int
                )
                self.assertIn("done", screenrig.wait_for_text(s.log(pid)))

    def test_the_server_does_not_inherit_the_drivers_environment(self):
        os.environ["SECRET_FROM_THE_SHELL"] = "x"
        self.addCleanup(os.environ.pop, "SECRET_FROM_THE_SHELL", None)
        with screenrig.force("no_namespace"), self.started():
            run = paths.screen_run_dir()
            pids = processes_naming(run)
            kinds = set()
            for pid in pids:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    argv0 = f.read().split(b"\0")[0]
                kinds.add(os.path.basename(argv0).decode())
                if "--screen-host" in _cmdline(pid):
                    with self.assertRaises(PermissionError):
                        open(f"/proc/{pid}/environ", "rb").close()
                    continue
                with open(f"/proc/{pid}/environ", "rb") as f:
                    environ = f.read()
                self.assertNotIn(b"SECRET_FROM_THE_SHELL", environ, argv0)
            self.assertIn("Xvfb", kinds)
            self.assertIn("dbus-daemon", kinds)

    def test_no_process_a_program_can_read_carries_the_terminals_environment(
        self,
    ):
        """What a program on the screen can read of its neighbours."""
        os.environ["SECRET_FROM_THE_SHELL"] = "x"
        self.addCleanup(os.environ.pop, "SECRET_FROM_THE_SHELL", None)
        scan = (
            "for d in /proc/[0-9]*; do p=${d#/proc/}; "
            'if e=$(tr "\\0" "\\n" < $d/environ 2>/dev/null); then '
            'case "$e" in *SECRET_FROM_THE_SHELL*) echo "$p leak";; '
            '*) echo "$p read";; esac; fi; done; echo end'
        )
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                work = work_dir()
                out = Path(work) / "environs.txt"
                out.unlink(missing_ok=True)
                s.spawn(["/bin/sh", "-c", f"{{ {scan}; }} > {out}"], cwd=work)
                text = screenrig.wait_for(
                    lambda out=out: (
                        "end\n" in screenrig.wait_for_text(out, timeout=0.2)
                        and out.read_text()
                    )
                )
                self.assertTrue(text, "the scan did not finish")
                seen = dict(
                    ln.split() for ln in text.splitlines() if ln != "end"
                )
                if st in ("fenced", "unsealed"):
                    mine = list(seen)
                else:
                    mine = [
                        str(p)
                        for p in processes_naming(paths.screen_run_dir())
                    ]
                leaks = [p for p in mine if seen.get(p) == "leak"]
                self.assertEqual(leaks, [], text)
                # The control: the program really could read
                # the screen's own processes so a clean list is
                # not an unreadable one.
                self.assertGreaterEqual(
                    sum(1 for p in mine if seen.get(p) == "read"), 2, text
                )

    def test_no_child_writes_to_the_protocol_pipe(self):
        """The server's, the bus's and a program's 0, 1 and 2 are files."""
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            s.spawn(sleeper(run), cwd=work_dir())
            kids = screenrig.wait_for(
                lambda: (
                    [
                        p
                        for p in processes_naming(run)
                        if not _argv0(p).endswith("python")
                        and "--screen-host" not in _cmdline(p)
                    ]
                    if len(processes_naming(run)) >= 4
                    else []
                )
            )
            names = {os.path.basename(_argv0(p)) for p in kids}
            self.assertTrue({"Xvfb", "dbus-daemon", "sh"} <= names, names)
            for pid in kids:
                for fd in (0, 1, 2):
                    where = os.readlink(f"/proc/{pid}/fd/{fd}")
                    self.assertFalse(
                        where.startswith(("pipe:", "socket:")),
                        f"{_argv0(pid)} fd {fd} is {where}",
                    )


def _cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def _argv0(pid: int) -> str:
    return _cmdline(pid).split(" ", 1)[0]


def _is_server(pid: int) -> bool:
    """The machine's own is started as `Xvfb`; the one `/screen install`
    fetched by its full path, which is how the forced run on the bundle found
    this lookup asking for the bare name."""
    return os.path.basename(_argv0(pid)) == "Xvfb"


class TheStateIsTheRunningScreens(_Screens):
    def test_switching_the_fence_on_does_not_rename_a_screen_already_running(
        self,
    ):
        self.addCleanup(sweep, paths.screen_run_dir())
        with screenrig.force("no_namespace"):
            s = private.current()
            s.start()
            self.addCleanup(s.stop)
            if "fenced" not in screenrig.buildable():
                self.skipTest("this machine cannot build a fenced screen")
            # The machine gains its fence while the screen runs.
            with screenrig.force("fenced"):
                self.assertEqual(private.state(), "fenced")
                self.assertEqual(s.state, "no_namespace")
                self.assertFalse(private.fully_fenced())

    def test_a_missing_server_is_a_sentence_with_the_install_command(self):
        with (
            path_without("Xvfb"),
            self.assertRaises(private.Unavailable) as e,
        ):
            private.Private().start()
        self.assertIn("Xvfb", str(e.exception))
        self.assertIn("install", str(e.exception))
        self.assertNotIn("dbus-daemon", str(e.exception))


# The driver the death tests kill. It starts a screen.
_DRIVER = r"""
import sys, threading, time
from yvsai import paths
from yvsai.core import sandbox
from yvsai.core.screen import private
sandbox.configure(sys.argv[1], "", "deny")
flags = sys.argv[2].split(",")
s = private.Private()
if "thread" in flags:
    t = threading.Thread(target=s.start)
    t.start()
    t.join()
    time.sleep(1)
else:
    s.start()
run = str(paths.screen_run_dir())
home = str(paths.screen_dir() / "home")
pids = [
    s.spawn(["/bin/sh", "-c", "sleep 300; :", "sleeper", run], cwd=home),
    s.spawn(["/bin/sh", "-c", "trap '' TERM; while :; do sleep 1; done",
             "ignorer", run], cwd=home),
]
if "stop" in flags:
    pids.append(s.spawn(
        ["/bin/sh", "-c", "sleep 0.5; kill -STOP $PPID; sleep 300; :",
         "stopper", run], cwd=home))
print(run, s.state, *pids, flush=True)
time.sleep(60)
"""


def read_line(proc: subprocess.Popen, timeout: float) -> str:
    """One line of a child's stdout, or "" on the deadline or its end."""
    fd, buf = proc.stdout.fileno(), b""
    deadline = time.monotonic() + timeout
    while not buf.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            return ""
        piece = os.read(fd, 4096)
        if not piece:
            return ""
        buf += piece
    return buf.decode().strip()


def supervisor_of(run) -> int | None:
    """The host pid of the supervisor serving `run`, or None."""
    for pid in processes_naming(run):
        if (
            "--screen-host" in _cmdline(pid)
            and os.path.basename(_argv0(pid)) != "bwrap"
        ):
            return pid
    return None


def proc_state(pid: int) -> str:
    """The one-letter state /proc gives a process: R, S, T, Z…."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return ""


class TheScreenDiesWithItsDriver(_Screens):
    def _driver(self, mode: str, flags: str = "") -> tuple:
        """Start a driver child; (child, run directory, state it built)."""
        err = Path(tempfile.mkdtemp(prefix="yvsai-driver-")) / "stderr"
        self.addCleanup(shutil.rmtree, err.parent, True)
        since = screenrig.boot_ticks()  # before the driver starts anything
        with open(err, "wb") as e:
            child = subprocess.Popen(
                [sys.executable, "-c", _DRIVER, mode, flags],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=e,
                env=screenrig.child_env(),
                start_new_session=True,
            )
        self.addCleanup(child.stdout.close)
        self.addCleanup(screenrig.stop, child)
        line = read_line(child, timeout=30)
        self.assertTrue(line, err.read_text(errors="replace")[-2000:])
        run, built, *pids = line.split()
        self.addCleanup(sweep, run)
        self.programs = (built, [int(p) for p in pids], since)
        # Whatever the test asserts, nothing in those sessions outlives
        # it.
        self.addCleanup(leftovers, *self.programs)
        return child, run, built

    def _dies(self, child, run, want: int = 5) -> None:
        # The control: the screen and its programs are really up.
        self.assertGreaterEqual(
            len(screenrig.wait_for(lambda: processes_naming(run))), want
        )
        os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        self.assertTrue(
            screenrig.wait_for(lambda: not processes_naming(run), timeout=8),
            [_cmdline(p) for p in processes_naming(run)],
        )
        # With no namespace, also nothing a program started
        self.assertEqual(leftovers(*self.programs), [])

    def test_sigkill_of_the_driver_takes_the_screen_down_with_no_namespace(
        self,
    ):
        with screenrig.force("no_namespace"):
            child, run, built = self._driver("workspace")
            self.assertEqual(built, "no_namespace")
            self._dies(child, run)

    def test_with_the_setting_off_the_driver_builds_a_fenced_screen(self):
        """In a process of its own, with nothing forced: the setting is off and
        the screen is fenced all the same."""
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        with screenrig.force("fenced"):
            child, run, built = self._driver("off")
            self.assertEqual(built, "fenced")
            self._dies(child, run)

    def test_and_inside_the_fence(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        with screenrig.force("fenced"):
            child, run, built = self._driver("workspace")
            self.assertEqual(built, "fenced")
            self._dies(child, run)

    def test_it_outlives_the_thread_that_started_it_but_not_its_driver(
        self,
    ):
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st):
                child, run, built = self._driver("workspace", "thread")
                self.assertEqual(built, st)
                self._dies(child, run)

    def test_a_supervisor_a_program_stopped_does_not_keep_the_screen_alive(
        self,
    ):
        """A program SIGSTOPs its own supervisor; the driver is then killed."""
        for st in ("fenced", "unsealed"):
            if st not in screenrig.buildable():
                continue
            with self.subTest(st), screenrig.force(st):
                child, run, built = self._driver("workspace", "stop")
                self.assertEqual(built, st)
                sup = supervisor_of(run)
                self.assertIsNotNone(sup)
                # The control: the supervisor really is
                # stopped.
                self.assertEqual(
                    screenrig.wait_for(lambda sup=sup: proc_state(sup) == "T"),
                    True,
                )
                self._dies(child, run, want=6)


class AProgramCannotReachItsSupervisor(_Screens):
    """C1: a program on a fenced screen shares its supervisor's uid, pid
    namespace and Landlock domain, so what keeps it off the supervisor's
    protocol descriptors is the supervisor being undumpable."""

    _PROBE = (
        "if ls /proc/$PPID/fd >/dev/null 2>&1; then echo 'list allowed'; "
        "else echo 'list refused'; fi; "
        "for f in /proc/$PPID/fd/*; do t=$(readlink $f 2>/dev/null); "
        'if ( exec 3>>$f ) 2>/dev/null; then echo "opened $t"; '
        'else echo "refused $t"; fi; done; '
        # And by number, so the answer does not rest on the listing: a
        # refused listing with an openable entry would still be a
        # route.
        "for n in $(seq 0 31); do "
        "if ( exec 3>>/proc/$PPID/fd/$n ) 2>/dev/null; then "
        'echo "opened #$n"; fi; done; '
        "if ls /proc/self/fd >/dev/null 2>&1 "
        "&& ( exec 3>>/proc/self/fd/1 ) 2>/dev/null; "
        "then echo 'own opened'; else echo 'own refused'; fi; echo end"
    )

    def test_a_program_cannot_open_its_supervisors_pipes(self):
        ran = []
        for st in ("fenced", "unsealed"):
            if st not in screenrig.buildable():
                continue
            ran.append(st)
            with self.subTest(st), screenrig.force(st), self.started() as s:
                work = work_dir()
                out = Path(work) / "fds.txt"
                out.unlink(missing_ok=True)
                s.spawn(
                    ["/bin/sh", "-c", f"{{ {self._PROBE}; }} > {out}"],
                    cwd=work,
                )
                text = screenrig.wait_for(
                    lambda out=out: (
                        "end\n" in screenrig.wait_for_text(out, timeout=0.2)
                        and out.read_text()
                    )
                )
                # The control: the program can list and open
                # its own descriptors, so a refusal is the
                # supervisor's and not the probe's.
                self.assertIn("own opened", text)
                self.assertIn("list refused", text)
                self.assertNotIn("opened pipe:", text)
                self.assertFalse(
                    [
                        ln
                        for ln in text.splitlines()
                        if ln.startswith("opened")
                    ],
                    text,
                )
        if not ran:
            self.skipTest("this machine cannot build a fence")


class ASupervisorThatDiesTakesItsChildren(_Screens):
    def test_sigkill_of_the_supervisor_leaves_nothing_with_no_namespace(self):
        """I1: the server, the bus and every program carry a parent-death
        signal, so a supervisor killed from outside is not a screen's worth of
        orphans."""
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            s.spawn(sleeper(run), cwd=work_dir())
            s.spawn(ignorer(run), cwd=work_dir())
            self.assertGreaterEqual(
                len(screenrig.wait_for(lambda: processes_naming(run))), 5
            )
            os.kill(supervisor_of(run), signal.SIGKILL)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not processes_naming(run), timeout=5
                ),
                [_cmdline(p) for p in processes_naming(run)],
            )
            self.assertFalse(s.alive)
            self.end_the_limits_survivors(s)

    def test_a_daemonised_program_does_not_outlive_stop_with_no_namespace(
        self,
    ):
        """I5: a double fork and `setsid` is what an ordinary daemon does, and
        with no namespace only the supervisor being a subreaper puts such a
        grandchild back where teardown can reach it."""
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            s.spawn(
                [
                    "/bin/sh",
                    "-c",
                    '( setsid sh -c "sleep 300; :" daemon "$1" & ); exit 0',
                    "launcher",
                    str(run),
                ],
                cwd=work_dir(),
            )
            # The control: the daemon is up, and is nobody's child
            # but whoever adopted it.
            self.assertTrue(
                screenrig.wait_for(
                    lambda: any(
                        " daemon " in _cmdline(p)
                        for p in processes_naming(run)
                    )
                )
            )
            s.stop()
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not processes_naming(run), timeout=3
                ),
                [_cmdline(p) for p in processes_naming(run)],
            )


class NotAliveMeansNothingRuns(_Screens):
    def test_a_supervisor_that_stops_answering_is_ended(self):
        """I3: a request that hits its wall marks the screen lost, and a lost
        screen is ended there."""
        with (
            screenrig.force("no_namespace"),
            self.started() as s,
            unittest.mock.patch.object(private, "_REQUEST_WALL", 1),
        ):
            run = paths.screen_run_dir()
            s.spawn(sleeper(run), cwd=work_dir())
            os.kill(supervisor_of(run), signal.SIGSTOP)
            self.assertEqual(s.exited(), [])
            self.assertFalse(s.alive)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not processes_naming(run), timeout=5
                ),
                [_cmdline(p) for p in processes_naming(run)],
            )
            self.end_the_limits_survivors(s)


class TheFenceIsTheBuiltOneUntilTheEndCompletes(_Screens):
    def test_fully_fenced_reads_the_built_state_through_the_wall(self):
        """`fully_fenced()` is read without the lock and a screen found lost
        reads not-alive at once while its end takes seconds."""
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build the fenced state")
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            s.spawn(sleeper(run), cwd=work_dir())
            with (
                unittest.mock.patch.object(private, "_current", s),
                screenrig.force("fenced"),
            ):
                self.assertIs(private.fully_fenced(), False)  # built unfenced
                os.kill(supervisor_of(run), signal.SIGSTOP)
                with unittest.mock.patch.object(private, "_REQUEST_WALL", 1):
                    worker = threading.Thread(target=s.exited, daemon=True)
                    worker.start()
                    # Past the request's wall, inside the
                    # stop wall.
                    self.assertTrue(
                        screenrig.wait_for(lambda: not s.alive, timeout=4)
                    )
                    seen = []
                    while worker.is_alive():
                        said = private.fully_fenced()
                        if s.ending:
                            seen.append(said)
                        time.sleep(0.2)
                    worker.join()
                self.assertGreater(len(seen), 10, "the wall was not waited")
                self.assertNotIn(True, seen)
                self.assertIs(private.fully_fenced(), True)  # today's
            self.end_the_limits_survivors(s)


_STANDIN = r"""
import json, sys, time
mode = sys.argv[1]
if mode == "deaf":
    time.sleep(60)
for line in sys.stdin:
    req = json.loads(line)
    if req.get("op") == "token":
        continue
    if mode == "huge":
        sys.stdout.write("x" * (2 << 20))
        sys.stdout.flush()
        time.sleep(60)
    if req["op"] == "spawn":
        out = json.dumps({"id": req["id"], "pid": 4242})
    elif mode == "entries":
        out = json.dumps({"id": req["id"], "exited": [
            [4242, 3, "a\x1b[31mb\x07" + "x" * 500],
            [1, 2],
            ["x", 1, "y"],
            [True, 0, "z"],
            [4242, None, "q"],
            [999, 0, "a pid nobody spawned"],
        ]})
    elif mode == "garbage":
        out = "this is not json"
    else:  # wrong-id
        out = json.dumps({"id": req["id"] + 1000, "exited": []})
    sys.stdout.write(out + "\n")
    sys.stdout.flush()
"""


_SIGPIPE_DEFAULT = (
    "import signal, sys; signal.signal(signal.SIGPIPE, signal.SIG_DFL); "
    "from yvsai.core.screen import host; "
    "sys.exit(host.host_main(sys.argv[2]))"
)


def unread(fd: int) -> int:
    """How many bytes wait unread in the pipe behind `fd`."""
    import fcntl
    import struct
    import termios

    buf = fcntl.ioctl(fd, termios.FIONREAD, b"\0" * 4)
    return struct.unpack("i", buf)[0]


class ALostScreenIsEndedGracefully(_Screens):
    """A lost screen is ended the way `stop()` ends one and killed only past
    it."""

    def _blocked_then_lost(self, s: Recorded) -> None:
        run = paths.screen_run_dir()
        s.spawn(sleeper(run), cwd=work_dir())
        # The control: the sleeper's own `sleep` is up, in its session.
        self.assertTrue(
            screenrig.wait_for(
                lambda: len(in_sessions(s.spawned, since=s.since)) >= 2
            )
        )
        out = s._proc.stdout.fileno()
        req = s._proc.stdin.fileno()
        os.set_blocking(req, False)
        line = b'{"op": "exited", "id": -7}\n' * 512
        deadline = time.monotonic() + 10
        stuck_since = None
        while time.monotonic() < deadline:
            try:
                os.write(req, line)
                stuck_since = None
            except BlockingIOError:
                now = time.monotonic()
                stuck_since = stuck_since or now
                if unread(out) >= 60000 and now - stuck_since > 0.5:
                    break
                time.sleep(0.05)
        # The control: the reply pipe is full and stays full, so the
        # supervisor is blocked writing into it, with requests queued.
        self.assertGreaterEqual(unread(out), 60000)
        before = unread(out)
        time.sleep(0.5)
        self.assertEqual(unread(out), before)
        with self.assertRaises(BlockingIOError):
            os.write(req, line)
        with unittest.mock.patch.object(private, "_REQUEST_WALL", 1):
            t = time.monotonic()
            self.assertEqual(s.exited(), [])
            self.lose_took = time.monotonic() - t
        self.assertFalse(s.alive)

    def test_a_supervisor_blocked_on_a_reply_still_tears_down_with_no_namespace(
        self,
    ):
        with screenrig.force("no_namespace"), self.started() as s:
            self._blocked_then_lost(s)
            self.assertLess(self.lose_took, 1 + private._STOP_WALL)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not in_sessions(s.spawned, since=s.since),
                    timeout=3,
                ),
                [_cmdline(p) for p in in_sessions(s.spawned, since=s.since)],
            )

    def test_the_programs_do_not_inherit_the_supervisors_ignored_sigpipe(
        self,
    ):
        """The supervisor ignores SIGPIPE, and an ignored signal survives exec;
        `Popen` restores it in every child, so `yes | head` on the screen ends
        the way it does anywhere else."""
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            pid = s.spawn(sleeper(run), cwd=work_dir())

            def ignored(p: int) -> bool:
                with open(f"/proc/{p}/status") as f:
                    mask = next(
                        ln.split()[1] for ln in f if ln.startswith("SigIgn")
                    )
                return bool(int(mask, 16) >> (signal.SIGPIPE - 1) & 1)

            self.assertTrue(ignored(supervisor_of(run)))  # the control
            self.assertFalse(ignored(pid))

    def test_a_broken_pipe_in_the_supervisor_leads_to_its_teardown(self):
        """Asserted from what is left rather than from an exit code, which a
        supervisor killed by SIGPIPE would not give anyway."""
        argv = [sys.executable, "-c", _SIGPIPE_DEFAULT]
        with (
            screenrig.force("no_namespace"),
            unittest.mock.patch.object(
                private.paths, "self_argv", lambda: list(argv)
            ),
            self.started() as s,
        ):
            self._blocked_then_lost(s)
            self.assertTrue(
                screenrig.wait_for(
                    lambda: not in_sessions(s.spawned, since=s.since),
                    timeout=private._STOP_WALL,
                ),
                [_cmdline(p) for p in in_sessions(s.spawned, since=s.since)],
            )


class AccessibilityIsOnFromTheStart(_Screens):
    """A start connects it now, before any program can be started on the
    screen."""

    def test_a_started_screen_already_has_its_tree(self):
        screenrig.need_tree()
        for st in screenrig.buildable():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                t = s._tree
                self.assertIsNotNone(t, "no tree was connected at the start")
                self.assertFalse(t.closed)
                # And it is the one a look is handed: not a
                # second.
                self.assertIs(s.tree, t)

    def test_and_the_switch_is_on_before_anything_is_started(self):
        """Asked of the screen's own bus, by a program on the screen."""
        screenrig.need_tree()
        if not shutil.which("gdbus"):
            self.skipTest("no gdbus to ask the bus with")
        with screenrig.force("no_namespace"), self.started() as s:
            pid = s.spawn(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.a11y.Bus",
                    "--object-path",
                    "/org/a11y/bus",
                    "--method",
                    "org.freedesktop.DBus.Properties.Get",
                    "org.a11y.Status",
                    "IsEnabled",
                ],
                cwd=work_dir(),
            )
            said = screenrig.wait_for(
                lambda: s.log(pid).read_text(errors="replace").strip(), 5
            )
            self.assertEqual(said, "(<true>,)")

    def test_a_screen_with_no_accessibility_service_still_starts(self):
        def none(*a, **k):
            raise private.tree.NoTree("no accessibility service answers")

        with (
            screenrig.force("no_namespace"),
            unittest.mock.patch.object(private.tree.Tree, "connect", none),
            self.started() as s,
        ):
            self.assertTrue(s.alive)
            self.assertIsNone(s._tree)
            with self.assertRaises(private.tree.NoTree):
                s.tree  # noqa: B018

    def test_a_connect_that_breaks_is_not_the_starts_failure(self):
        def boom(*a, **k):
            raise OSError("the bus socket is not there")

        with (
            screenrig.force("no_namespace"),
            unittest.mock.patch.object(private.tree.Tree, "connect", boom),
            self.started() as s,
        ):
            self.assertTrue(s.alive)

    def test_after_the_stop_key_nothing_is_connected(self):
        """After Esc no new tree is made, at a start as at a look: a tree
        connected after the press is one `abort()` never saw."""
        screenrig.need_tree()
        with screenrig.force("no_namespace"), self.started() as s:
            s._tree.close()
            s._tree = None
            private.abort()
            try:
                s._wake()
                self.assertIsNone(s._tree)
            finally:
                private.resume()
            # The control: the same call, with no press standing.
            s._wake()
            self.assertIsNotNone(s._tree)

    def test_a_screen_already_running_is_not_connected_twice(self):
        with screenrig.force("no_namespace"), self.started() as s:
            t = s._tree
            s.start()
            self.assertIs(s._tree, t)


class StartedOnceTellsStoppedFromNever(_Screens):
    def test_it_is_set_by_a_start_and_cleared_by_nothing(self):
        with screenrig.force("no_namespace"):
            s = Recorded()
            self.assertIs(s.started_once, False)
            with self.started() as s:
                self.assertIs(s.started_once, True)
            self.assertIs(s.started_once, True)  # after stop()
            with self.started() as s:
                with unittest.mock.patch.object(private, "_LINE_CAP", 4):
                    self.assertEqual(s.exited(), [])
                self.assertFalse(s.alive)
                self.assertIs(s.started_once, True)
                # And a later start that fails does not clear
                # it.
                with (
                    unittest.mock.patch.object(
                        private.x11.Display,
                        "open",
                        side_effect=private.x11.Gone("refused"),
                    ),
                    self.assertRaises(private.Unavailable),
                ):
                    s.start()
                self.assertIs(s.started_once, True)

    def test_a_start_that_failed_leaves_it_unset(self):
        with (
            screenrig.force("no_namespace"),
            unittest.mock.patch.object(
                private.x11.Display,
                "open",
                side_effect=private.x11.Gone("refused"),
            ),
        ):
            s = private.Private()
            self.addCleanup(s.stop)
            with self.assertRaises(private.Unavailable):
                s.start()
            self.assertFalse(s.alive)
            self.assertIs(s.started_once, False)


class Flips(private.Private):
    """A `Private` that records, at the very attribute write which turns
    `alive` from True to False, whether `_ending` was already up."""

    def __setattr__(self, name, value):
        before = "_ending" in self.__dict__ and self.alive
        super().__setattr__(name, value)
        if before and not self.alive:
            self.__dict__.setdefault("flips", []).append((name, self.ending))


class EndingIsUpBeforeAliveFalls(unittest.TestCase):
    """`fully_fenced()` reads without the lock, so the order of two writes is
    the whole guarantee."""

    def standin(self, mode: str) -> Flips:
        s = Flips()
        proc = subprocess.Popen(
            [sys.executable, "-c", _STANDIN, mode],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=screenrig.child_env(),
            start_new_session=True,
        )
        self.addCleanup(screenrig.stop, proc)
        s._proc, s._dir, s.state = (
            proc,
            Path(tempfile.gettempdir()),
            "no_namespace",
        )
        self.addCleanup(s.stop)
        self.assertTrue(s.alive)  # the control
        return s

    def test_on_stop(self):
        s = self.standin("entries")
        s.stop()
        self.assertFalse(s.alive)
        self.assertEqual([e for _, e in s.flips], [True], s.flips)
        self.assertIs(s.ending, False)
        self.assertEqual(s.state, "no_namespace")

    def test_on_a_lost_screen(self):
        s = self.standin("garbage")
        self.assertEqual(s.exited(), [])
        self.assertFalse(s.alive)
        self.assertEqual([e for _, e in s.flips], [True], s.flips)
        self.assertIs(s.ending, False)
        self.assertEqual(s.state, "no_namespace")


class TheDriverBoundsWhatItReads(unittest.TestCase):
    def standin(self, mode: str) -> private.Private:
        """A `Private` wired to a stand-in rather than a supervisor."""
        s = private.Private()
        proc = subprocess.Popen(
            [sys.executable, "-c", _STANDIN, mode],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=screenrig.child_env(),
            start_new_session=True,
        )
        self.addCleanup(screenrig.stop, proc)
        s._proc, s._dir, s.state = (
            proc,
            Path(tempfile.gettempdir()),
            "no_namespace",
        )
        self.addCleanup(s.stop)
        return s

    def test_bad_exited_entries_are_dropped_and_the_rest_arrive_clean(self):
        s = self.standin("entries")
        self.assertEqual(s.spawn(["/bin/true"], cwd="/"), 4242)
        got = s.exited()
        self.assertEqual(len(got), 1, got)
        pid, code, last = got[0]
        self.assertEqual((pid, code), (4242, 3))
        self.assertLessEqual(len(last), 300)
        self.assertTrue(last.startswith("a [31mb x"), repr(last))
        self.assertFalse(any(ord(c) < 32 for c in last), repr(last))
        self.assertTrue(s.alive)

    def test_a_line_past_the_cap_is_a_lost_screen_ended(self):
        s = self.standin("huge")
        proc = s._proc
        with self.assertRaises(RuntimeError):
            s.spawn(["/bin/true"], cwd="/")
        self.assertFalse(s.alive)
        self.assertIsNotNone(screenrig.wait_for(lambda: proc.poll()))

    def test_a_reply_that_is_not_json_is_a_lost_screen_ended(self):
        s = self.standin("garbage")
        proc = s._proc
        self.assertEqual(s.exited(), [])
        self.assertFalse(s.alive)
        # Ended, and gracefully: a stand-in that reads its stdin meets
        # end of file and exits 0, where a kill would be -9.
        self.assertTrue(
            screenrig.wait_for(lambda: proc.poll() is not None, timeout=3)
        )
        self.assertEqual(proc.returncode, 0)

    def test_a_reply_to_another_request_is_a_lost_screen_ended(self):
        s = self.standin("wrong-id")
        proc = s._proc
        self.assertEqual(s.exited(), [])
        self.assertFalse(s.alive)
        # Ended, and gracefully: a stand-in that reads its stdin meets
        # end of file and exits 0, where a kill would be -9.
        self.assertTrue(
            screenrig.wait_for(lambda: proc.poll() is not None, timeout=3)
        )
        self.assertEqual(proc.returncode, 0)

    def test_a_write_to_a_supervisor_that_reads_nothing_has_a_wall(self):
        s = self.standin("deaf")
        t = time.monotonic()
        with (
            unittest.mock.patch.object(private, "_REQUEST_WALL", 1),
            self.assertRaises(RuntimeError),
        ):
            s.spawn(["/bin/echo", "x" * (1 << 20)], cwd="/")
        # The request's wall, then the graceful end's, which a
        # supervisor that reads nothing sits out in full, then the kill
        # and its reap.
        self.assertLess(time.monotonic() - t, 1 + private._STOP_WALL + 2 + 2)
        self.assertFalse(s.alive)


def children_of(pid: int) -> list[int]:
    """`pid`'s direct children, off its own child list in /proc."""
    out = []
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return out
    for tid in tasks:
        try:
            with open(f"/proc/{pid}/task/{tid}/children") as f:
                out += [int(c) for c in f.read().split()]
        except (OSError, ValueError):
            continue
    return out


# What a program on a fenced screen runs to stop its supervisor and the X
# server
_STOP_BOTH = (
    "for c in $(cat /proc/$PPID/task/*/children); do "
    '[ "$(cat /proc/$c/comm 2>/dev/null)" = Xvfb ] && kill -STOP $c; '
    "done; kill -STOP $PPID"
)


class AStoppedServerCannotHangTheDriver(_Screens):
    """N1: a lost screen is ENDED before its display is closed."""

    def _stop_both(self, s, st, run) -> None:
        if st == "no_namespace":
            # The launched process IS the supervisor when there is
            # no namespace
            sup = s._proc.pid
            server = [k for k in children_of(sup) if _is_server(k)]
            self.assertEqual(len(server), 1)
            os.kill(server[0], signal.SIGSTOP)
            os.kill(sup, signal.SIGSTOP)
        else:
            s.spawn(["/bin/sh", "-c", _STOP_BOTH], cwd=work_dir())
        # The control, read only: both really are stopped.
        sup = supervisor_of(run)
        self.assertEqual(
            screenrig.wait_for(lambda: proc_state(sup) == "T"), True
        )
        server = [k for k in children_of(sup) if _is_server(k)]
        self.assertEqual(len(server), 1)
        self.assertEqual(
            screenrig.wait_for(lambda: proc_state(server[0]) == "T"), True
        )

    def test_a_request_to_a_stopped_screen_returns_and_ends_it(self):
        for st in ("fenced", "no_namespace"):
            if st not in screenrig.buildable():
                continue
            with self.subTest(st), screenrig.force(st):
                run = paths.screen_run_dir()
                s = private.Private()
                worker = None
                try:
                    s.start()
                    self._stop_both(s, st, run)
                    got = {}
                    # The request's wall, then the graceful
                    # end's then the kill and its reap.
                    bound = 1 + private._STOP_WALL + 2 + 2
                    with unittest.mock.patch.object(
                        private, "_REQUEST_WALL", 1
                    ):
                        t = time.monotonic()
                        worker = threading.Thread(
                            target=lambda got=got, s=s: got.setdefault(
                                "v", s.exited()
                            ),
                            daemon=True,
                        )
                        worker.start()
                        worker.join(bound)
                    self.assertFalse(worker.is_alive(), "exited() hung")
                    self.assertLess(time.monotonic() - t, bound)
                    self.assertEqual(got.get("v"), [])
                    self.assertFalse(s.alive)
                    self.assertTrue(
                        screenrig.wait_for(
                            lambda run=run: not processes_naming(run),
                            timeout=5,
                        ),
                        [_cmdline(p) for p in processes_naming(run)],
                    )
                    t = time.monotonic()
                    s.stop()
                    self.assertLess(time.monotonic() - t, 1)
                finally:
                    # The sweep first: a driver stuck in a
                    # close is freed by its server dying,
                    # and only then can `stop()` take the
                    # lock that stuck call holds.
                    sweep(run)
                    if worker is not None:
                        worker.join(10)
                    s.stop()


class AnAbandonedLaunchIsEnded(unittest.TestCase):
    def test_a_launch_that_outlives_its_wall_is_killed_and_reaped(self):
        """N3: the caller gave up on it, so nobody else would end it."""
        made = []

        def slow():
            time.sleep(0.5)
            p = subprocess.Popen(
                ["sleep", "30"],
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            made.append(p)
            return p

        def cleanup():
            for p in made:
                if p.poll() is None:
                    p.kill()
                    p.wait()

        self.addCleanup(cleanup)
        with self.assertRaises(TimeoutError):
            private._launcher.run(slow, 0.1)
        # Reaped by the launcher, not merely signalled: `returncode` is
        # set only by a wait.
        self.assertTrue(
            screenrig.wait_for(
                lambda: bool(made) and made[0].returncode is not None,
                timeout=3,
            )
        )
        self.assertEqual(made[0].returncode, -signal.SIGKILL)


class TheDescendantWalkNeedsNoKernelOption(unittest.TestCase):
    def test_the_stat_fallback_finds_the_same_children(self):
        """`/proc/<pid>/task/*/children` exists only with CONFIG_PROC_CHILDREN;
        the fallback reads every /proc/<pid>/stat for its parent, and must
        answer what the primary route does."""
        top = subprocess.Popen(
            ["/bin/sh", "-c", '/bin/sh -c "sleep 30; :" & wait'],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

        def end():
            # The whole tree is in `top`'s session and group, and
            # `top` is unreaped until the wait below, so the group
            # id is its own.
            with contextlib.suppress(OSError):
                os.killpg(top.pid, signal.SIGKILL)
            top.wait(timeout=5)

        self.addCleanup(end)
        mid = screenrig.wait_for(lambda: host._children_of(top.pid))
        self.assertEqual(len(mid), 1, mid)
        leaf = screenrig.wait_for(lambda: host._children_of(mid[0]))
        self.assertEqual(len(leaf), 1, leaf)
        for parent in (top.pid, mid[0], leaf[0]):
            self.assertEqual(
                sorted(host._children_of(parent)),
                sorted(host._children_of(parent, task_files=False)),
                parent,
            )


class TheSessionCheckSignalsOnlyWhatItChecked(unittest.TestCase):
    def _tree(self) -> subprocess.Popen:
        # A session leader started NOW, which starts a `sleep` of its
        # own a second later: one member from before a mark, one from
        # after.
        top = subprocess.Popen(
            ["/bin/sh", "-c", "sleep 1; sleep 30 & wait"],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

        def end():
            # Only while the leader is unreaped: then its group id
            # is still ours. Once a test has reaped it, the id is
            # nobody's.
            if top.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(top.pid, signal.SIGKILL)
            top.wait(timeout=5)

        self.addCleanup(end)
        return top

    def test_a_process_from_before_the_mark_is_neither_listed_nor_signalled(
        self,
    ):
        top = self._tree()
        time.sleep(0.1)  # a clock tick or more after the leader started
        mark = screenrig.boot_ticks()
        late = screenrig.wait_for(
            lambda: [
                p
                for p in host._children_of(top.pid)
                # by its whole line: `sleep 1` is from before
                # the mark
                if _cmdline(p).split() == ["sleep", "30"]
            ],
            timeout=4,
        )
        self.assertEqual(len(late), 1, late)
        self.assertEqual(screenrig.in_sessions([top.pid], since=mark), late)
        self.assertEqual(screenrig.end_sessions([top.pid], since=mark), late)
        self.assertEqual(top.wait(timeout=5), 0)

    def test_the_signal_goes_through_a_pidfd(self):
        if not hasattr(os, "pidfd_open"):
            self.skipTest("no pidfd on this Python")
        top = self._tree()
        time.sleep(0.1)  # a clock tick or more after the leader started
        mark = screenrig.boot_ticks()
        late = screenrig.wait_for(
            lambda: screenrig.in_sessions([top.pid], since=mark), timeout=4
        )
        self.assertTrue(late)

        def by_number(*_a):
            raise AssertionError("signalled by number with a pidfd available")

        with unittest.mock.patch.object(screenrig.os, "kill", by_number):
            self.assertEqual(
                sorted(screenrig.end_sessions([top.pid], since=mark)),
                sorted(late),
            )

    def test_a_pid_that_no_longer_matches_when_pinned_is_not_signalled(self):
        """The listing found a pid; by the time it is pinned, it is some other
        process."""
        stranger = subprocess.Popen(
            ["sleep", "30"], stdin=subprocess.DEVNULL, start_new_session=True
        )
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        mark = screenrig.boot_ticks()
        with unittest.mock.patch.object(
            screenrig, "in_sessions", lambda sids, since: [stranger.pid]
        ):
            self.assertEqual(
                screenrig.end_sessions([os.getpid()], since=mark), []
            )
        self.assertIsNone(stranger.poll())


class ALifeHasNoLooseEnds(_Screens):
    def test_stop_twice_and_stop_on_a_screen_never_started(self):
        private.Private().stop()
        with screenrig.force("no_namespace"), self.started() as s:
            s.stop()
            s.stop()
            self.assertFalse(s.alive)

    def test_start_after_the_supervisor_died(self):
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            first = s.number
            old = s.display
            os.kill(supervisor_of(run), signal.SIGKILL)
            screenrig.wait_for(lambda: not s.alive)
            s.start()
            self.assertTrue(s.alive)
            self.assertIsNot(s.display, old)
            self.assertIsNone(old._handle)
            self.assertEqual(s.display.size(), private.SIZE)
            self.assertIsInstance(first, int)

    def test_a_bus_that_fails_after_the_server_is_up_leaves_nothing(self):
        run = paths.screen_run_dir()
        with (
            screenrig.force("no_namespace"),
            screenrig.path_without("dbus-daemon"),
        ):
            stub = Path(os.environ["PATH"]) / "dbus-daemon"
            stub.write_text("#!/bin/sh\necho no bus for you >&2\nexit 1\n")
            stub.chmod(0o755)
            self.addCleanup(sweep, run)
            with self.assertRaises(private.Unavailable) as e:
                private.Private().start()
            self.assertIn("bus", str(e.exception))
        self.assertTrue(
            screenrig.wait_for(lambda: not processes_naming(run), timeout=5),
            [_cmdline(p) for p in processes_naming(run)],
        )

    def test_fully_fenced_follows_the_machine_again_after_stop(self):
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fenced screen")
        with screenrig.force("no_namespace"):
            s = private.current()
            s.start()
            self.addCleanup(s.stop)
            self.addCleanup(sweep, paths.screen_run_dir())
            # The machine gains its fence while the screen runs.
            with screenrig.force("fenced"):
                self.assertFalse(private.fully_fenced())
                s.stop()
                # The other direction: no screen runs, so the
                # answer is what a screen started now would be.
                self.assertTrue(private.fully_fenced())


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


def group_kill_works() -> bool:
    """Whether this kernel signals a process group through a pidfd (Linux 6.9),
    asked of a child of this process and nothing else."""
    p = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        fd = os.pidfd_open(p.pid)
        try:
            signal.pidfd_send_signal(fd, 0, None, 1 << 2)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)
    except (OSError, AttributeError):
        return False
    finally:
        p.kill()
        p.wait()


class WhatAProgramStartedGoesWithAnUnfencedScreen(_Screens):
    """With no namespace, a supervisor that is KILLED cannot run its teardown."""

    def setUp(self):
        super().setUp()
        if not group_kill_works():
            self.skipTest("this kernel has no group signal through a pidfd")

    def states(self):
        got = [st for st in NO_NAMESPACE if st in screenrig.buildable()]
        self.assertIn("no_namespace", got)
        return got

    def survivors(self, s) -> list[int]:
        return in_sessions(s.spawned, since=s.since)

    def start_a_sleeper(self, s):
        run = paths.screen_run_dir()
        s.spawn(sleeper(run), cwd=work_dir())
        # The shell AND the sleep it started, both in its session.
        self.assertTrue(
            screenrig.wait_for(lambda: len(self.survivors(s)) >= 2),
            self.survivors(s),
        )
        return run

    def test_a_supervisor_killed_from_outside_leaves_nothing_at_the_stop(
        self,
    ):
        for st in self.states():
            with self.subTest(st), screenrig.force(st), self.started() as s:
                run = self.start_a_sleeper(s)
                os.kill(supervisor_of(run), signal.SIGKILL)
                self.assertTrue(
                    screenrig.wait_for(
                        lambda r=run: not processes_naming(r), timeout=5
                    )
                )
                # The control: the leftover is real before the
                # stop.
                self.assertTrue(self.survivors(s), "nothing was left")
                s.stop()
                self.assertTrue(
                    screenrig.wait_for(
                        lambda: not self.survivors(s), timeout=3
                    ),
                    [_cmdline(p) for p in self.survivors(s)],
                )

    def test_the_screens_own_kill_for_esc_ends_them_too(self):
        with screenrig.force("no_namespace"), self.started() as s:
            self.start_a_sleeper(s)
            self.assertTrue(s._kill_unanswered())
            self.assertTrue(
                screenrig.wait_for(lambda: not self.survivors(s), timeout=3),
                [_cmdline(p) for p in self.survivors(s)],
            )

    def test_the_handles_are_closed_when_the_screen_ends(self):
        with screenrig.force("no_namespace"), self.started() as s:
            self.start_a_sleeper(s)
            held = list(s._groups.values())
            self.assertEqual(len(held), 1)
            s.stop()
            self.assertEqual(s._groups, {})
            for fd in held:
                with self.assertRaises(OSError):
                    os.fstat(fd)

    def test_the_control_a_kernel_that_refuses_the_flag_is_sent_nothing(
        self,
    ):
        """An older kernel answers EINVAL for a flag it does not know."""
        sent = []
        real = private._pidfd_signal

        tried = []

        def old_kernel(fd, sig, flags=0):
            if flags:
                tried.append(sig)
                raise OSError(errno.EINVAL, "Invalid argument")
            sent.append(sig)
            return real(fd, sig, flags)

        groups = []
        real_killpg = os.killpg

        def killpg(pgid, sig):
            groups.append(pgid)
            return real_killpg(pgid, sig)

        with screenrig.force("no_namespace"), self.started() as s:
            run = self.start_a_sleeper(s)
            sup = supervisor_of(run)
            with (
                unittest.mock.patch.object(
                    private, "_pidfd_signal", old_kernel
                ),
                unittest.mock.patch.object(private.os, "killpg", killpg),
            ):
                os.kill(sup, signal.SIGKILL)
                self.assertTrue(
                    screenrig.wait_for(
                        lambda: not processes_naming(run), timeout=5
                    )
                )
                s.stop()
            self.assertEqual(tried, [signal.SIGKILL])
            self.assertNotIn(signal.SIGKILL, sent)
            self.assertLessEqual(set(groups), {sup})
            self.assertTrue(self.survivors(s), "the limit did not stand")
            self.end_the_limits_survivors(s)

    def test_the_control_a_pid_the_supervisor_did_not_start_is_not_pinned(
        self,
    ):
        """The pid comes off a pipe."""
        mine = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(mine.wait)
        self.addCleanup(mine.kill)
        with screenrig.force("no_namespace"), self.started() as s:
            s._pin(mine.pid)
            s._pin(os.getpid())
            self.assertEqual(s._groups, {})
            s.stop()
        self.assertIsNone(mine.poll(), "a stranger was signalled")

    def test_the_control_a_descendant_that_left_the_group_survives(self):
        """The limit that remains, and the sentence still says it: a process
        that called `setsid` is in no group this reaches."""
        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            s.spawn(
                [
                    "/bin/sh",
                    "-c",
                    'setsid /bin/sh -c "sleep 300; :" escaped "$1" & wait',
                    "leader",
                    str(run),
                ],
                cwd=work_dir(),
            )
            self.assertTrue(
                screenrig.wait_for(
                    lambda: any(
                        "escaped" in _cmdline(p) for p in processes_naming(run)
                    )
                )
            )
            os.kill(supervisor_of(run), signal.SIGKILL)
            s.stop()
            time.sleep(0.5)
            left = [
                p for p in processes_naming(run) if "escaped" in _cmdline(p)
            ]
            self.assertTrue(left, "the escaped process did not survive")
            self.assertIn(
                "may still be running",
                private._killed_sentence("no_namespace"),
            )
            # Ended here, by the session it made for itself.
            end_sessions(left, since=s.since)

    def test_one_group_that_cannot_be_signalled_does_not_spare_the_next(
        self,
    ):
        """Only "this kernel does not know the flag" ends a sweep early."""
        real = private._pidfd_signal
        refused = []

        def one_refuses(fd, sig, flags=0):
            if sig == signal.SIGKILL and not refused:
                refused.append(fd)
                raise OSError(errno.EPERM, "Operation not permitted")
            return real(fd, sig, flags)

        with screenrig.force("no_namespace"), self.started() as s:
            run = paths.screen_run_dir()
            for _ in range(2):
                s.spawn(sleeper(run), cwd=work_dir())
            self.assertTrue(
                screenrig.wait_for(lambda: len(self.survivors(s)) >= 4),
                self.survivors(s),
            )
            self.assertEqual(len(s._groups), 2)
            os.kill(supervisor_of(run), signal.SIGKILL)
            self.assertTrue(
                screenrig.wait_for(lambda: not processes_naming(run), 5)
            )
            with unittest.mock.patch.object(
                private, "_pidfd_signal", one_refuses
            ):
                s.stop()
            self.assertEqual(len(refused), 1)
            # One sleep is left: the refused group's.
            self.assertTrue(
                screenrig.wait_for(
                    lambda: len(self.survivors(s)) == 1, timeout=3
                ),
                [_cmdline(p) for p in self.survivors(s)],
            )
            self.end_the_limits_survivors(s)

    @contextlib.contextmanager
    def by_number(self):
        """This Python as the compiled build's may be: built against headers
        that name neither call, so both are made by number."""
        with (
            unittest.mock.patch.object(private.os, "pidfd_open", None),
            unittest.mock.patch.object(
                private.signal, "pidfd_send_signal", None
            ),
        ):
            yield

    def test_by_number_the_leftover_goes_all_the_same(self):
        with screenrig.force("no_namespace"), self.started() as s:
            with self.by_number():
                run = self.start_a_sleeper(s)
                self.assertEqual(len(s._groups), 1, "the pin did not hold")
                os.kill(supervisor_of(run), signal.SIGKILL)
                self.assertTrue(
                    screenrig.wait_for(lambda: not processes_naming(run), 5)
                )
                self.assertTrue(self.survivors(s), "nothing was left")
                s.stop()
            self.assertTrue(
                screenrig.wait_for(lambda: not self.survivors(s), timeout=3),
                [_cmdline(p) for p in self.survivors(s)],
            )

    def test_by_number_the_kernels_answers_are_the_errors_the_sweep_reads(
        self,
    ):
        """A flag the kernel does not know is EINVAL, and a process that is
        gone is `ProcessLookupError`."""
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        with self.by_number():
            fd = private._pidfd_open(p.pid)
            self.addCleanup(os.close, fd)
            private._pidfd_signal(fd, 0)
            with self.assertRaises(OSError) as bad:
                private._pidfd_signal(fd, 0, 1 << 30)
            self.assertEqual(bad.exception.errno, errno.EINVAL)
            p.kill()
            p.wait()
            with self.assertRaises(ProcessLookupError):
                private._pidfd_signal(fd, 0)
            with self.assertRaises(ProcessLookupError):
                private._pidfd_signal(fd, 0, 1 << 2)

    def test_under_a_fence_no_pid_is_looked_up_at_all(self):
        """There the number is the namespace's own and names a stranger out
        here; the namespace ends everything, so nothing is pinned."""
        if "fenced" not in screenrig.buildable():
            self.skipTest("this machine cannot build a fence")
        with screenrig.force("fenced"), self.started() as s:
            s.spawn(sleeper(paths.screen_run_dir()), cwd=work_dir())
            self.assertEqual(s._groups, {})


if __name__ == "__main__":
    unittest.main()
