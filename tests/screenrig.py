"""The shared rig for the private-screen tests: skips, servers, windows."""

from __future__ import annotations

import atexit
import ctypes
import os
import secrets
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import sandbox  # noqa: E402

# The screen's states, spelled here rather than imported from
# `core/screen/private.py`
STATES = ("fenced", "unsealed", "no_namespace")

# Where `plain_window` puts its window, and what colour it fills it with.
PLAIN_PLACE = (37, 53, 211, 97)
PLAIN_RGB = (255, 0, 0)

_DISPLAY_VARS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY")
_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_NO_SECCOMP",
    "YVSAI_SANDBOX_FORCE_ABI",
)
_FIELDS = ("mode", "extra_roots", "extra_reads", "delegation", "hide")


def need(*programs: str) -> None:
    """Skip, naming the first program this machine does not have."""
    for p in programs:
        if shutil.which(p) is None:
            raise unittest.SkipTest(f"{p} is not installed")
    if "Xvfb" in programs:
        try:
            ctypes.CDLL("libXtst.so.6")
        except OSError:
            raise unittest.SkipTest("libXtst is not installed") from None


def need_tree() -> None:
    """Skip where a screen's bus has no accessibility service to start
    (`at-spi2-core`): the screen runs there, and nothing describes what is on
    it."""
    dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    if not any(
        (Path(d) / "dbus-1/services/org.a11y.Bus.service").is_file()
        for d in dirs.split(":")
        if d
    ):
        raise unittest.SkipTest("at-spi2-core is not installed")


def child_env() -> dict[str, str]:
    """This process's environment with every route to a display taken out."""
    return {k: v for k, v in os.environ.items() if k not in _DISPLAY_VARS}


def _record(cookie: bytes) -> bytes:
    """The wildcard Xauthority record, written out rather than imported."""

    def field(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b

    return (
        struct.pack(">H", 0xFFFF)
        + field(b"")
        + field(b"")
        + field(b"MIT-MAGIC-COOKIE-1")
        + field(cookie)
    )


def _read_number(fd: int, proc: subprocess.Popen, log: Path) -> int:
    """The display number Xvfb writes to `-displayfd`, within ten seconds."""
    buf = b""
    deadline = time.monotonic() + 10
    while not buf.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            raise RuntimeError("Xvfb named no display within ten seconds")
        piece = os.read(fd, 16)
        if not piece:
            tail = log.read_text(errors="replace")[-400:]
            raise RuntimeError(
                f"Xvfb exited ({proc.poll()}) before naming a display: {tail}"
            )
        buf += piece
    return int(buf.strip())


def _stop(proc: subprocess.Popen) -> None:
    """End a process group: TERM first, KILL only if it will not go."""
    if proc.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, 3), (signal.SIGKILL, 3)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            break
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


class Server:
    """A running `bare_server`: unpacks as (number, cookie), and can stop."""

    def __init__(
        self,
        number: int,
        cookie: bytes,
        proc: subprocess.Popen,
        auth: str,
    ):
        self.number, self.cookie, self.proc = number, cookie, proc
        self.pid, self.auth = proc.pid, auth

    def __iter__(self):
        return iter((self.number, self.cookie))

    def stop(self) -> None:
        _stop(self.proc)


@contextmanager
def bare_server(screen: str = "640x480x24", extra: tuple[str, ...] = ()):
    """An unfenced Xvfb with a cookie and no token: yields a `Server`, which
    unpacks as (number, cookie)."""
    need("Xvfb")
    work = Path(tempfile.mkdtemp(prefix="yvsai-rig-"))
    cookie = secrets.token_bytes(16)
    auth = work / "xauth"
    auth.write_bytes(_record(cookie))
    auth.chmod(0o600)
    log = work / "xvfb.log"
    r, w = os.pipe()
    proc = None
    try:
        with open(log, "wb") as err:
            proc = subprocess.Popen(
                [
                    "Xvfb",
                    "-displayfd",
                    str(w),
                    "-screen",
                    "0",
                    screen,
                    "-nolisten",
                    "tcp",
                    "-extension",
                    "GLX",
                    "-noreset",
                    "-auth",
                    str(auth),
                    *extra,
                ],
                pass_fds=(w,),
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                env=child_env(),
                cwd=work,
            )
        os.close(w)
        w = -1
        yield Server(_read_number(r, proc, log), cookie, proc, str(auth))
    finally:
        if w >= 0:
            os.close(w)
        os.close(r)
        if proc is not None:
            _stop(proc)
        shutil.rmtree(work, ignore_errors=True)


# The child `plain_window` runs. It reads the cookie from stdin rather than
# argv. The deadline is for the case where nothing else ends it.
_WINDOW = r"""
import ctypes, sys, time
n, title = int(sys.argv[1]), sys.argv[2]
x, y, w, h, rgb, legacy = (int(v) for v in sys.argv[3:9])
cookie = bytes.fromhex(sys.stdin.read().strip())
X = ctypes.CDLL("libX11.so.6")
X.XSetAuthorization.argtypes = [ctypes.c_char_p, ctypes.c_int,
                                ctypes.c_char_p, ctypes.c_int]
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = ctypes.c_ulong
X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
X.XCreateSimpleWindow.restype = ctypes.c_ulong
X.XCreateSimpleWindow.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
    ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong,
    ctypes.c_ulong]
X.XInternAtom.restype = ctypes.c_ulong
X.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
X.XChangeProperty.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
    ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
X.XStoreName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_char_p]
X.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
X.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
X.XPending.argtypes = [ctypes.c_void_p]
X.XSetAuthorization(b"MIT-MAGIC-COOKIE-1", 18, cookie, len(cookie))
d = X.XOpenDisplay((":%d" % n).encode())
if not d:
    sys.exit(3)
win = X.XCreateSimpleWindow(d, X.XDefaultRootWindow(d), x, y, w, h, 0, 0,
                            rgb)
name = title.encode()
if not legacy:
    X.XChangeProperty(d, win, X.XInternAtom(d, b"_NET_WM_NAME", 0),
                      X.XInternAtom(d, b"UTF8_STRING", 0), 8, 0, name,
                      len(name))
X.XStoreName(d, win, title.encode("latin-1", "replace"))
X.XMapWindow(d, win)
X.XSync(d, 0)
deadline = time.monotonic() + 300
while time.monotonic() < deadline:
    X.XPending(d)
    time.sleep(0.1)
"""

_children: list[subprocess.Popen] = []


def _reap_children() -> None:
    for p in _children:
        if p.poll() is None:
            _stop(p)


atexit.register(_reap_children)


def plain_window(
    number: int, cookie: bytes, title: str, *, legacy: bool = False
) -> subprocess.Popen:
    """Start a child that maps one bare X window, and return it."""
    x, y, w, h = PLAIN_PLACE
    r, g, b = PLAIN_RGB
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _WINDOW,
            str(int(number)),
            title,
            *(
                str(v)
                for v in (x, y, w, h, (r << 16) | (g << 8) | b, int(legacy))
            ),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=child_env(),
    )
    _children.append(proc)
    proc.stdin.write(cookie.hex().encode())
    proc.stdin.close()
    return proc


def stop(proc: subprocess.Popen) -> None:
    """Stop a child this rig started, for a test's `addCleanup`."""
    _stop(proc)


@contextmanager
def force(state: str):
    """Put this process in one of the screen's states, and put it back."""
    if state not in STATES:
        raise ValueError(f"no such screen state: {state!r}")
    fields = {k: getattr(sandbox, k) for k in _FIELDS}
    env = {k: os.environ.get(k) for k in _DEGRADE}
    try:
        for k in _DEGRADE:
            os.environ.pop(k, None)
        sandbox.configure("workspace", "", "deny")
        if state == "unsealed":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        elif state == "no_namespace":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        yield state
    finally:
        for k, v in fields.items():
            setattr(sandbox, k, v)
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def buildable() -> list[str]:
    """The states this machine can really put a screen in."""
    env = {k: os.environ.get(k) for k in _DEGRADE}
    try:
        for k in _DEGRADE:
            os.environ.pop(k, None)
        abi, bwrap = sandbox.abi(), sandbox.bwrap_available()
    finally:
        for k, v in env.items():
            if v is not None:
                os.environ[k] = v
    out = []
    if abi >= 6 and bwrap:
        out.append("fenced")
    if bwrap:
        out.append("unsealed")
    return out + ["no_namespace"]


def wait_for(fn, timeout: float = 5):
    """Poll `fn()` until it is truthy and return it."""
    deadline = time.monotonic() + timeout
    while True:
        value = fn()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.05)


def wait_for_text(path, timeout: float = 5) -> str:
    """A file's text once it is non-empty, or "" on the deadline."""

    def text():
        try:
            return Path(path).read_text(errors="replace")
        except OSError:
            return ""

    return wait_for(text, timeout)


def wait_for_file(path, timeout: float = 5) -> str:
    """The same wait as `wait_for_text`, for a file that may not exist yet."""
    return wait_for_text(path, timeout)


def by_title(display, title: str):
    """The window on `display` with exactly that title, or None."""
    return next((w for w in display.windows() if w.title == title), None)


def processes_naming(text) -> list[int]:
    """The pids of this user's processes whose command line contains `text`."""
    needle = os.fsencode(str(text))
    me, uid = os.getpid(), os.getuid()
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == me:
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid != uid:
                continue
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd = f.read()
        except OSError:
            continue
        if needle in cmd:
            out.append(int(name))
    return out


def sweep(text) -> None:
    """SIGKILL what is left naming `text`, a test's own run directory."""
    for pid in processes_naming(text):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


@contextmanager
def path_without(program: str):
    """PATH as it is, minus one program."""
    links = Path(tempfile.mkdtemp(prefix="yvsai-path-"))
    prev = os.environ.get("PATH")
    try:
        for d in (prev or "").split(os.pathsep):
            if not d or not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                if name == program or (links / name).exists():
                    continue
                src = os.path.join(d, name)
                if os.access(src, os.X_OK) and not os.path.isdir(src):
                    os.symlink(src, links / name)
        os.environ["PATH"] = str(links)
        yield
    finally:
        if prev is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = prev
        shutil.rmtree(links, ignore_errors=True)


def boot_ticks() -> int:
    with open("/proc/uptime") as f:
        whole, _, frac = f.read().split()[0].partition(".")
    hz = os.sysconf("SC_CLK_TCK")
    return int(whole) * hz + int((frac + "00")[:2]) * hz // 100


def _stat(pid: int) -> tuple[str, int, int] | None:
    """(state, session id, start time) from /proc/<pid>/stat, or None."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return fields[0], int(fields[3]), int(fields[19])
    except (OSError, IndexError, ValueError):
        return None


def _matches(pid: int, want: set[int], since: int) -> bool:
    """Whether `pid` is, right now, a live member of one of `want`'s sessions
    that started at or after `since`."""
    st = _stat(pid)
    return st is not None and st[0] != "Z" and st[1] in want and st[2] >= since


def in_sessions(sids, *, since: int) -> list[int]:
    """The pids of this user's processes in one of the sessions `sids` that
    STARTED at or after `since` (a `boot_ticks()` mark)."""
    want = {int(s) for s in sids}
    if not want:
        return []
    uid, out = os.getuid(), []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid != uid:
                continue
        except OSError:
            continue
        if _matches(int(name), want, since):
            out.append(int(name))
    return out


def end_sessions(sids, *, since: int) -> list[int]:
    """SIGKILL what `in_sessions(sids, since=since)` finds; the pids signalled."""
    want = {int(s) for s in sids}
    done = []
    for pid in in_sessions(want, since=since):
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            continue
        except (AttributeError, OSError):
            fd = None
        if fd is None:
            if _matches(pid, want, since):
                try:
                    os.kill(pid, signal.SIGKILL)
                    done.append(pid)
                except OSError:
                    pass
            continue
        try:
            if _matches(pid, want, since):
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                done.append(pid)
        except OSError:
            pass
        finally:
            os.close(fd)
    return done
