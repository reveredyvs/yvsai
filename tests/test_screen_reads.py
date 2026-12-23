"""What the screen tools name, the model can read."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import replhooks
from tests import screenrig
from yvsai import paths
from yvsai.core import agents, sandbox

_FIELDS = ("mode", "extra_roots", "extra_reads", "delegation", "hide")
_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_NO_SECCOMP",
    "YVSAI_SANDBOX_FORCE_ABI",
)
_SUBDIRS = ("home", "tmp", "etc", "logs", "shots")


@contextlib.contextmanager
def session(uuid_: str):
    prev = os.environ.get("YVSAI_SESSION")
    paths.set_current_session(uuid_)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("YVSAI_SESSION", None)
        else:
            os.environ["YVSAI_SESSION"] = prev


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", data[:8]
    return struct.unpack(">II", data[16:24])


class _Reads(unittest.TestCase):
    """A fresh session."""

    def setUp(self):
        fields = {k: getattr(sandbox, k) for k in _FIELDS}
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in fields.items()]
        )
        env = {k: os.environ.get(k) for k in _DEGRADE}

        def restore_env():
            for k, v in env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore_env)
        for k in _DEGRADE:
            os.environ.pop(k, None)
        was = agents.me()
        self.addCleanup(agents.set_self, was)
        agents.set_self(None)
        cm = session(str(uuid.uuid4()))
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.sd = paths.screen_dir()
        self.run_dir = paths.screen_run_dir()
        self.addCleanup(shutil.rmtree, self.sd, True)
        self.addCleanup(shutil.rmtree, self.run_dir, True)
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        self.outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, True)
        (self.outside / "f").write_text("secret")
        sandbox.configure("workspace", "")

    def make_screen(self) -> None:
        """The screen's directories as `private.prepare()` leaves them, each
        with a file a test can try to read, and the run directory with a
        stand-in cookie."""
        for name in _SUBDIRS:
            d = self.sd / name
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            (d / "probe").write_text(f"IN-{name.upper()}")
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.run_dir / "cookie").write_text("IN-RUN")

    def screen_entries(self) -> list[str]:
        return [
            d
            for d in sandbox.state_reads()
            if d == str(self.sd) or d.startswith(str(self.sd) + "/")
        ]

    def layers(self) -> list[str]:
        out = []
        if sandbox.available():
            out.append("landlock")
        if sandbox.bwrap_available():
            out.append("bwrap")
        if not out:
            self.skipTest("no read fence on this kernel")
        return out

    def run_in(self, script: str, layer: str = "all"):
        """A real fenced child on one kernel layer alone, the way
        `TheReadSetIsChosen.run_in` builds one."""
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if layer == "landlock":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        elif layer == "bwrap":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "0"
        try:
            argv = sandbox.wrap(
                ["/bin/sh", "-c", script], "workspace", [str(self.work)]
            )
            p = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=60,
                env=screenrig.child_env(),
            )
        finally:
            for k in _DEGRADE:
                os.environ.pop(k, None)
        return p.returncode, p.stdout + p.stderr


class InProcess(_Reads):
    """Item 1: the in-process door, with a session set."""

    def test_logs_and_shots_read_and_the_rest_of_the_screen_does_not(self):
        self.make_screen()
        w = str(self.work)
        self.assertTrue(sandbox.readable(str(self.sd / "logs/probe"), w))
        self.assertTrue(sandbox.readable(str(self.sd / "shots/probe"), w))
        for name in ("home", "tmp", "etc"):
            with self.subTest(name):
                self.assertFalse(
                    sandbox.readable(str(self.sd / name / "probe"), w)
                )
        self.assertFalse(sandbox.readable(str(self.sd), w))
        self.assertFalse(sandbox.readable(str(self.run_dir / "cookie"), w))
        # Read, never written: the read set is not a write root.
        self.assertFalse(sandbox.writable(str(self.sd / "logs/probe"), w))
        self.assertFalse(sandbox.writable(str(self.sd / "shots/probe"), w))

    def test_exactly_the_two_entries_join_the_set(self):
        self.make_screen()
        self.assertEqual(
            sorted(self.screen_entries()),
            sorted([str(self.sd / "logs"), str(self.sd / "shots")]),
        )
        sd = str(self.sd)
        for r in sandbox.read_roots():
            self.assertFalse(sd == r or sd.startswith(r.rstrip("/") + "/"), r)

    def test_with_no_session_the_legacy_path_was_already_readable(self):
        with session(""):
            legacy = paths.screen_dir()
            self.addCleanup(shutil.rmtree, legacy, True)
            self.assertTrue(
                str(legacy).startswith(str(paths.logs_dir()) + "/")
            )
            (legacy / "logs").mkdir(parents=True, exist_ok=True)
            (legacy / "logs" / "probe").write_text("x")
            self.assertTrue(
                sandbox.readable(str(legacy / "logs/probe"), str(self.work))
            )


class TheThreeDoorsAgree(_Reads):
    """Item 2: Landlock alone, the namespace alone, and the in-process door,
    each asked about the same files."""

    def test_each_layer_reads_logs_and_shots_and_not_the_screens_home(self):
        self.make_screen()
        for layer in self.layers():
            with self.subTest(layer=layer):
                code, out = self.run_in(
                    f"cat {self.sd}/logs/probe {self.sd}/shots/probe", layer
                )
                self.assertEqual(code, 0, out)
                self.assertIn("IN-LOGS", out)
                self.assertIn("IN-SHOTS", out)
                for name in ("home", "tmp", "etc"):
                    code, out = self.run_in(
                        f"cat {self.sd}/{name}/probe", layer
                    )
                    self.assertNotEqual(code, 0, (name, out))
                    self.assertNotIn(f"IN-{name.upper()}", out)
                code, out = self.run_in(f"cat {self.run_dir}/cookie", layer)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("IN-RUN", out)

    def test_the_in_process_door_refuses_the_home_and_passes_the_log(self):
        from yvsai.tools import permissions

        self.make_screen()
        w = str(self.work)
        for name in ("logs", "shots"):
            self.assertEqual(
                permissions.sandbox_refusal(
                    "read_file", {"path": str(self.sd / name / "probe")}, w
                ),
                "",
            )
        said = permissions.sandbox_refusal(
            "read_file", {"path": str(self.sd / "home" / "probe")}, w
        )
        self.assertTrue(said.startswith("BLOCKED"), said)

    def test_the_namespace_and_the_stage_spec_carry_both(self):
        self.make_screen()
        logs, shots = str(self.sd / "logs"), str(self.sd / "shots")
        args = sandbox._bwrap_prefix([str(self.work)], "workspace")
        for d in (logs, shots):
            self.assertIn(["--ro-bind", d, d], _triples(args))
        for d in (self.sd, *(self.sd / n for n in ("home", "tmp", "etc"))):
            self.assertNotIn(str(d), args)
        self.assertNotIn(str(self.run_dir), args)
        argv = sandbox.wrap(["/bin/true"], "workspace", [str(self.work)])
        if "--stage" not in argv:
            self.skipTest("no fence on this kernel builds a stage")
        spec = json.loads(argv[argv.index("--stage") + 1])
        self.assertIn(logs, spec["reads"])
        self.assertIn(shots, spec["reads"])
        self.assertNotIn(str(self.sd / "home"), spec["reads"])


def _triples(args: list[str]) -> list[list[str]]:
    return [args[i : i + 3] for i in range(len(args) - 2)]


def _pairs(args: list[str]) -> list[list[str]]:
    return [args[i : i + 2] for i in range(len(args) - 1)]


class ASessionWithNoScreen(_Reads):
    """Item 3: the two directories exist only once a screen has started, and a
    read root that does not exist is the shape of the fresh-home `bwrap: Can't
    find source path` failure."""

    def test_a_fenced_command_runs_and_nothing_is_made(self):
        self.assertFalse(self.sd.exists())
        self.assertEqual(self.screen_entries(), [])
        for layer in self.layers():
            with self.subTest(layer=layer):
                code, out = self.run_in("true", layer)
                self.assertEqual(code, 0, out)
        # Asking made nothing: the screen's directory is prepare()'s.
        self.assertFalse(self.sd.exists())


class ALinkInLogsReadsNothingOutside(_Reads):
    """Item 4: `logs/` is writable from the screen, so a program on it can
    leave a link there."""

    def setUp(self):
        super().setUp()
        self.make_screen()
        self.link = self.sd / "logs" / "link"
        os.symlink(self.outside / "f", self.link)

    def test_the_in_process_door_resolves_first(self):
        from yvsai.tools import permissions

        w = str(self.work)
        # The control beside it: a real file in the same directory
        # reads.
        self.assertTrue(sandbox.readable(str(self.sd / "logs/probe"), w))
        self.assertFalse(sandbox.readable(str(self.link), w))
        said = permissions.sandbox_refusal(
            "read_file", {"path": str(self.link)}, w
        )
        self.assertTrue(said.startswith("BLOCKED"), said)

    def test_a_link_in_the_middle_of_the_path_is_resolved_too(self):
        # A pin: `readable()` resolves the whole path, not only its
        # last component, so a directory link under `logs/` reaches
        # nothing.
        os.symlink(self.outside, self.sd / "logs" / "sub")
        target = str(self.sd / "logs" / "sub" / "f")
        self.assertTrue(os.path.exists(target))
        self.assertFalse(sandbox.readable(target, str(self.work)))

    def test_a_fenced_child_cannot_read_through_it(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                code, out = self.run_in(f"cat {self.sd}/logs/probe", layer)
                self.assertEqual(code, 0, out)
                self.assertIn("IN-LOGS", out)
                code, out = self.run_in(f"cat {self.link}", layer)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("secret", out)


class AChildGetsNeither(_Reads):
    """Item 5."""

    def test_a_terminal_has_both_and_a_child_neither(self):
        self.make_screen()
        both = sorted([str(self.sd / "logs"), str(self.sd / "shots")])
        for spec in (None, SimpleNamespace(depth=0, name="", id="root")):
            with self.subTest(terminal=spec):
                agents.set_self(spec)
                self.assertEqual(sorted(self.screen_entries()), both)
        agents.set_self(SimpleNamespace(depth=1, name="sweep", id="c1"))
        self.assertEqual(self.screen_entries(), [])
        self.assertFalse(
            sandbox.readable(str(self.sd / "logs/probe"), str(self.work))
        )
        for d in both:
            self.assertNotIn(d, sandbox.read_roots())

    def test_a_child_that_cannot_be_told_from_a_terminal_gets_neither(self):
        # Unknown means the narrower set, never the wider one.
        self.make_screen()
        with mock.patch.object(
            agents, "is_child", side_effect=RuntimeError("no answer")
        ):
            self.assertEqual(self.screen_entries(), [])

    def test_an_unknown_answer_leaves_one_trace_row(self):
        # Fail narrow, but findably: "the log cannot be read" with
        # nothing behind it is an afternoon.
        from yvsai.core import trace

        self.make_screen()
        with (
            mock.patch.object(sandbox, "_child_unknown_told", False),
            mock.patch.object(
                agents, "is_child", side_effect=RuntimeError("no answer")
            ),
            mock.patch.object(trace, "event") as ev,
        ):
            sandbox.state_reads()
            sandbox.state_reads()
        rows = [c for c in ev.call_args_list if c.args[0] == "sandbox_reads"]
        self.assertEqual(len(rows), 1, ev.call_args_list)
        self.assertEqual(rows[0].kwargs.get("child"), "unknown")
        self.assertEqual(rows[0].kwargs.get("exc"), "RuntimeError")


class ALinkedScreenDirectoryIsNoEntry(_Reads):
    """Follow-up 1, item 2."""

    def test_a_linked_logs_is_dropped_and_a_real_shots_kept(self):
        self.make_screen()
        shutil.rmtree(self.sd / "logs")
        os.symlink(self.outside, self.sd / "logs")
        self.assertEqual(self.screen_entries(), [str(self.sd / "shots")])
        self.assertNotIn(str(self.sd / "logs"), sandbox.read_roots())
        w = str(self.work)
        self.assertFalse(sandbox.readable(str(self.sd / "logs" / "f"), w))
        self.assertTrue(sandbox.readable(str(self.sd / "shots/probe"), w))
        for layer in self.layers():
            with self.subTest(layer=layer):
                code, out = self.run_in(f"cat {self.sd}/logs/f", layer)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("secret", out)
                code, out = self.run_in(f"cat {self.sd}/shots/probe", layer)
                self.assertEqual(code, 0, out)
                self.assertIn("IN-SHOTS", out)

    def test_a_linked_screen_directory_gives_neither(self):
        real = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, real, True)
        for name in ("logs", "shots"):
            (real / name).mkdir()
            (real / name / "probe").write_text("ELSEWHERE")
        self.sd.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(real, self.sd)
        self.addCleanup(lambda: self.sd.is_symlink() and self.sd.unlink())
        self.assertEqual(self.screen_entries(), [])
        self.assertFalse(
            sandbox.readable(str(self.sd / "logs/probe"), str(self.work))
        )


class TheScreensOwnFence(_Reads):
    """The order is what keeps the screen working: a later bind wins, so the
    supervisor still writes its programs' logs."""

    def test_logs_stays_writable_inside_the_screen(self):
        from yvsai.core.screen import private

        self.make_screen()
        if not sandbox.bwrap_available():
            self.skipTest("no bubblewrap namespace on this machine")
        logs = str(self.sd / "logs")
        args = sandbox._bwrap_prefix(
            private.roots(str(self.work)), "workspace", private.profile()
        )
        trip = _triples(args)
        ro = trip.index(["--ro-bind", logs, logs])
        rw = trip.index(["--bind", logs, logs])
        self.assertGreater(rw, ro)
        shots = str(self.sd / "shots")
        self.assertIn(["--tmpfs", shots], _pairs(args))
        self.assertGreater(
            _pairs(args).index(["--tmpfs", shots]),
            trip.index(["--ro-bind", shots, shots]),
        )


class EndToEnd(_Reads):
    """Item 6, on a real screen with a session set."""

    def setUp(self):
        super().setUp()
        screenrig.need("Xvfb", "dbus-daemon")
        states = screenrig.buildable()
        if not states:
            self.skipTest("this machine cannot build a fenced screen")
        from yvsai.core import backend
        from yvsai.core.screen import private
        from yvsai.tools.screen import ScreenLook, _ScreenTool

        for name in ("picture_hook", "hosted_hook", "mark_hook"):
            self.addCleanup(
                setattr, _ScreenTool, name, _ScreenTool.__dict__[name]
            )
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        _ScreenTool.picture_hook = staticmethod(lambda p, k: "read image")
        cm = screenrig.force(states[0])
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.state = states[0]
        self.s = private.Private()
        p = mock.patch.object(private, "_current", self.s)
        p.start()
        self.addCleanup(p.stop)
        self.look = ScreenLook()

    def start(self):
        run = paths.screen_run_dir()
        self.addCleanup(screenrig.sweep, run)
        self.addCleanup(self.s.stop)
        self.s.start()
        self.assertEqual(self.s.state, self.state)
        return self.s

    def test_the_log_reads_and_the_picture_copies(self):
        from yvsai.tools.builtin import ReadFile
        from yvsai.tools.registry import Registry

        s = self.start()
        home = self.sd / "home" / "work"
        home.mkdir(parents=True, exist_ok=True)
        pid = s.spawn(
            ["/bin/sh", "-c", "echo SCREEN-READS-LINE; exit 0"], cwd=str(home)
        )
        log = s.log(pid)
        self.assertTrue(str(log).startswith(str(self.sd / "logs") + "/"))
        screenrig.wait_for_text(log)
        reg = Registry()
        reg.add_tool(ReadFile())
        reg.tools_enabled = True
        out = reg.dispatch("read_file", {"path": str(log)})
        self.assertIn("SCREEN-READS-LINE", out)
        self.assertFalse(out.startswith("BLOCKED"), out)

        said = self.look.run(picture=True)
        line = next(ln for ln in said.splitlines() if "saved at " in ln)
        shot = line.split("saved at ", 1)[1].split(": ", 1)[0]
        self.assertTrue(shot.startswith(str(self.sd / "shots") + "/"), shot)
        w, h = s.display.size()
        self.assertIn(f"picture {w}×{h}", line)
        argv = sandbox.wrap(
            ["/bin/sh", "-c", f"cp {shot} {self.work}/copy.png"],
            sandbox.mode,
            sandbox.roots_for(str(self.work), sandbox.extra_roots),
        )
        env = {**screenrig.child_env(), **sandbox.env_for(str(self.work))}
        p = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, env=env
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        copy = (self.work / "copy.png").read_bytes()
        self.assertEqual(_png_size(copy), (w, h))

    def test_a_program_on_a_later_screen_does_not_read_the_pictures(self):
        """Follow-up 1, item 1."""
        from yvsai.core.screen import private

        moved = Path(tempfile.mkdtemp(dir="/var/tmp")) / "screen"
        self.addCleanup(shutil.rmtree, moved.parent, True)
        p = mock.patch.object(paths, "screen_dir", return_value=moved)
        p.start()
        self.addCleanup(p.stop)
        self.sd = moved
        first = self.start()
        said = self.look.run(picture=True)
        line = next(ln for ln in said.splitlines() if "saved at " in ln)
        shot = line.split("saved at ", 1)[1].split(": ", 1)[0]
        self.assertTrue(os.path.isfile(shot), said)
        first.stop()

        self.s = private.Private()
        p = mock.patch.object(private, "_current", self.s)
        p.start()
        self.addCleanup(p.stop)
        s = self.start()
        home = self.sd / "home" / "work"
        home.mkdir(parents=True, exist_ok=True)
        shots = self.sd / "shots"
        pid = s.spawn(
            [
                "/bin/sh",
                "-c",
                f"if head -c4 {shot} >/dev/null 2>&1; then echo SHOT-READ;"
                f" else echo SHOT-UNREAD; fi; echo n=$(ls -A {shots} | wc -l)",
            ],
            cwd=str(home),
        )
        self.assertTrue(screenrig.wait_for(s.exited, timeout=10))
        out = s.log(pid).read_text()
        self.assertIn("SHOT-UNREAD", out)
        self.assertNotIn("SHOT-READ\n", out)
        self.assertIn("n=0", out)
        # The controls: the terminal's own fence still copies it, and a
        # look on this screen still saves a PNG of the screen's size.
        argv = sandbox.wrap(
            ["/bin/sh", "-c", f"cp {shot} {self.work}/copy.png"],
            sandbox.mode,
            sandbox.roots_for(str(self.work), sandbox.extra_roots),
        )
        env = {**screenrig.child_env(), **sandbox.env_for(str(self.work))}
        r = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, env=env
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        said = self.look.run(picture=True)
        line = next(ln for ln in said.splitlines() if "saved at " in ln)
        again = line.split("saved at ", 1)[1].split(": ", 1)[0]
        self.assertEqual(_png_size(Path(again).read_bytes()), s.display.size())


class AFifoAtTheLogPath(_Reads):
    """Follow-up 1, item 3."""

    def call(self, path: str, bound: float = 5.0):
        """A hung call is let go by opening the FIFO's write end, so no thread
        is left."""
        import threading

        from yvsai.tools.builtin import ReadFile
        from yvsai.tools.registry import Registry

        reg = Registry()
        reg.add_tool(ReadFile())
        reg.tools_enabled = True
        got: list[str] = []
        t = threading.Thread(
            target=lambda: got.append(
                reg.dispatch("read_file", {"path": path})
            ),
            daemon=True,
        )
        t.start()
        t.join(bound)
        if t.is_alive():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
                os.close(fd)
            except OSError:
                pass
            t.join(5)
            return None
        return got[0]

    def test_a_fifo_is_refused_in_a_sentence_and_does_not_hang(self):
        self.make_screen()
        fifo = self.sd / "logs" / "7.log"
        os.mkfifo(fifo)
        out = self.call(str(fifo))
        self.assertIsNotNone(out, "read_file never returned on a FIFO")
        self.assertTrue(out.startswith("error:"), out)
        self.assertIn("not a regular file", out)

    def test_a_link_to_a_regular_file_and_a_proc_file_still_read(self):
        self.make_screen()
        link = self.sd / "logs" / "alias.log"
        os.symlink(self.sd / "logs" / "probe", link)
        self.assertIn("IN-LOGS", self.call(str(link)))
        sandbox.configure("off")
        self.assertIn("Name:", self.call("/proc/self/status"))

    def test_a_directory_still_gets_its_own_sentence(self):
        self.make_screen()
        out = self.call(str(self.sd / "logs"))
        self.assertIn("is a directory", out)


class TheDescriptorIsWhatIsChecked(_Reads):
    """The correction to item 3."""

    BOUND = 3.0

    def setUp(self):
        super().setUp()
        self.make_screen()
        self.path = self.sd / "logs" / "9.log"
        self.path.write_text("REGULAR-TEXT\n")
        self.keep = self.sd / "keep"
        self.keep.mkdir()

    def release(self) -> None:
        for f in sorted(self.keep.iterdir()):
            try:
                os.close(os.open(f, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass

    def test_a_flipping_name_never_holds_a_read_past_the_bound(self):
        import threading

        from yvsai.tools.builtin import ReadFile
        from yvsai.tools.registry import Registry

        stop = threading.Event()

        def flip():
            k = 0
            while not stop.is_set():
                k += 1
                fifo = self.keep / str(k)
                os.mkfifo(fifo)
                tmp = self.sd / "logs" / ".swap"
                os.link(fifo, tmp)
                os.replace(tmp, self.path)
                tmp.write_text("REGULAR-TEXT\n")
                os.replace(tmp, self.path)

        flipper = threading.Thread(target=flip, daemon=True)
        reg = Registry()
        reg.add_tool(ReadFile())
        reg.tools_enabled = True
        results: list[str] = []
        slow, readers = 0, []
        flipper.start()
        try:
            for _ in range(100):
                got: list[str] = []
                t = threading.Thread(
                    target=lambda got=got: got.append(
                        reg.dispatch("read_file", {"path": str(self.path)})
                    ),
                    daemon=True,
                )
                t.start()
                t.join(self.BOUND)
                if t.is_alive():
                    slow += 1
                    readers.append(t)
                    continue
                results.append(got[0])
        finally:
            stop.set()
            flipper.join(5)
            for _ in range(50):
                self.release()
                readers = [t for t in readers if t.is_alive()]
                if not readers:
                    break
                for t in readers:
                    t.join(0.1)
        self.assertEqual(readers, [], "a reader is still parked")
        self.assertEqual(slow, 0, f"{slow} of 100 reads passed the bound")
        for out in results:
            self.assertTrue(
                "REGULAR-TEXT" in out or out.startswith("error:"), out
            )

    def test_a_fifo_with_a_silent_writer_is_refused_before_any_read(self):
        import threading

        from yvsai.core.backend import LocalBackend

        fifo = self.sd / "logs" / "silent.log"
        os.mkfifo(fifo)
        writer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        got: list = []

        def read():
            try:
                got.append(LocalBackend().read(str(fifo)))
            except OSError as e:
                got.append(e)

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t.join(self.BOUND)
        hung = t.is_alive()
        os.close(writer)
        t.join(5)
        self.assertFalse(hung, "the read waited on a silent writer")
        self.assertIsInstance(got[0], OSError)
        self.assertIn("not a regular file", str(got[0]))

    def test_ordinary_reads_are_byte_for_byte_what_they_were(self):
        from yvsai.core.backend import LocalBackend

        big = self.work / "big.bin"
        data = os.urandom(3 * 1024 * 1024 + 17)
        big.write_bytes(data)
        b = LocalBackend()
        self.assertEqual(b.read(str(big)), data)
        self.assertEqual(b.read(str(big), 0, 8192), data[:8192])
        self.assertEqual(b.read(str(big), 1000, 50), data[1000:1050])
        self.assertEqual(b.read(str(big), len(data) - 5), data[-5:])
        self.assertEqual(b.read(str(big), len(data) + 10), b"")
        link = self.work / "link.bin"
        os.symlink(big, link)
        self.assertEqual(b.read(str(link), 7, 9), data[7:16])
        self.assertIn(b"Name:", b.read("/proc/self/status"))
        with self.assertRaises(IsADirectoryError):
            b.read(str(self.work))
        with self.assertRaises(FileNotFoundError):
            b.read(str(self.work / "absent"))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
