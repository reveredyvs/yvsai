"""Where a private screen lives, which state it is in, and its fence."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import itertools
import json
import os
import re
import secrets
import select
import shutil
import signal
import stat
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote

from yvsai import paths
from yvsai.core import launcher as _launcher_mod
from yvsai.core import sandbox, trace
from yvsai.core.screen import bundle, host, tree, x11

STATES = ("fenced", "unsealed", "no_namespace")

SIZE = (1568, 980)

# What an empty screen shows.
BACKDROP = (0x36, 0x36, 0x36)

# The real display's socket directory.
_X11_DIR = "/tmp/.X11-unix"

# The unsealed card says what is true of every unsealed screen, then the cause
# the walk found (`unsealed_card`).
_UNSEALED_OPENING = (
    "The private screen is fenced for files, but not sealed from your "
    "real display: a program on it could open your desktop."
)
_UNSEALED_CARD = _UNSEALED_OPENING + " Run it anyway?"
# Two cards for one state, because `bwrap_available()` is false for two
# different machines
_NO_BWRAP_CARD = (
    "bubblewrap is not installed, so the private screen would run with "
    "no fence at all. Install bubblewrap ({how}) or run it unfenced?"
)
_NO_USERNS_CARD = (
    "This machine does not let bubblewrap make a namespace (unprivileged "
    "user namespaces are switched off), so the private screen would run "
    "with no fence at all. Run it unfenced?"
)

_SUBDIRS = ("home", "tmp", "etc", "shots", "logs")
# What a program on the screen may write of the screen's own directories.
_WRITABLE = ("home", "tmp", "logs")
_MACHINE_ID = re.compile(r"[0-9a-f]{32}\n")


def _as_mounted(path: str) -> set[str]:
    """A path as the namespace will see it, written and resolved."""
    written = "/" + os.path.normpath(path).lstrip("/")
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = written
    return {written, real}


def _touches(seen: set[str], target: str) -> bool:
    """Whether any of `seen` is `target`, under it, or one of its ancestors."""
    for p in seen:
        if p == target or p == "/" or target.startswith(p.rstrip("/") + "/"):
            return True
        if p.startswith(target + "/"):
            return True
    return False


def _runtime_dirs() -> set[str]:
    """The session's runtime directory, by both of its names."""
    out = {f"/run/user/{os.getuid()}"}
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        out |= _as_mounted(xdg)
    return out


def _system_server() -> str | None:
    """The machine's own X server, as the path finds it."""
    return shutil.which("Xvfb")


def server() -> tuple[str, str] | None:
    """The X server a screen started now would run, as `(program, the bundle's
    directory)`, or None where there is none to run."""
    exe = _system_server()
    if exe:
        return exe, ""
    b = bundle.installed()
    if b is not None:
        return str(b / "bin" / "Xvfb"), str(b)
    return None


# "Ask `server()`": the default of the functions a start hands its one decision
# to. None cannot be it: None is an answer, "there is none".
_ASK = object()


def _asked():
    """`server()`, for a function whose own parameter has that name."""
    return server()


def _spec(d, run, srv) -> dict:
    """What the supervisor is told on its command line: where the screen lives,
    how big it is, and the bundle's directory, which it starts the server from
    (`host.server_command`)."""
    spec = {"dir": str(d), "run": str(run), "size": list(SIZE)}
    if srv and srv[1]:
        spec["server"] = srv[1]
    return spec


def roots(cwd: str | None = None) -> list[str]:
    """What the screen's programs may write."""
    own = [str(paths.screen_dir() / name) for name in _WRITABLE]
    own.append(str(paths.screen_run_dir()))
    if sandbox.mode == "readonly":
        return own
    out = sandbox.roots_for(cwd, sandbox.extra_roots)
    for p in own:
        if p not in out:
            out.append(p)
    return out


def profile(cwd: str | None = None, server=_ASK) -> sandbox.Profile:
    """The screen's share of the fence beyond a shell command's."""
    sd = paths.screen_dir()
    reads = ["/etc/fonts"]
    if sandbox.mode == "readonly":
        reads.append(cwd or os.getcwd())
    # The bundled X server, where it is the one this screen runs: read and
    # execute, nothing more, and only that one directory of the state home.
    srv = _asked() if server is _ASK else server
    if srv and srv[1]:
        reads.append(srv[1])
    return sandbox.Profile(
        binds=((str(sd / "tmp"), "/tmp"),),
        ro_binds=tuple(
            (str(sd / "etc" / name), f"/etc/{name}")
            for name in ("passwd", "group", "machine-id")
        ),
        masks=("/sys/kernel/security", str(sd / "shots")),
        reads=tuple(reads),
        proc_write=True,
        die_with_parent=True,
    )


def state(cwd: str | None = None) -> str:
    """What a screen started NOW would be, one of `STATES`; `_walk()` says how,
    and why it is `unsealed` when it is."""
    return _walk(cwd)[0]


def causes(cwd: str | None = None) -> tuple[tuple[str, str, str], ...]:
    """Why a screen started now would be `unsealed`, from the same walk that
    says it is and () for any other state."""
    return _walk(cwd)[1]


def _walk(cwd: str | None = None):
    """What a screen started NOW would be, one of `STATES`, and every cause of
    `unsealed` the walk found."""
    if not sandbox.bwrap_available():
        return "no_namespace", ()
    found: list[tuple[str, str, str]] = []
    if not sandbox.scoped():
        found.append(("kernel", "", ""))
    laid = [*roots(cwd), *profile(cwd).reads]
    for p in laid:
        if _touches(_as_mounted(p), _X11_DIR):
            found.append(("display", p, _X11_DIR))
    own_run = _as_mounted(str(paths.screen_run_dir()))
    runtime = sorted(_runtime_dirs())
    for p in (*laid, *sandbox.read_roots()):
        seen = _as_mounted(p)
        if seen & own_run or any(
            q.startswith(r.rstrip("/") + "/") for q in seen for r in own_run
        ):
            continue
        for r in runtime:
            if _touches(seen, r):
                found.append(("session", p, r))
                break
    # A path laid in twice is one cause.
    out = tuple(dict.fromkeys(found))
    return ("unsealed" if out else "fenced"), out


def fully_fenced() -> bool:
    """Whether the screen is fenced, the one state that may say so."""
    s = _current
    if s is not None and (s.alive or s.ending):
        return s.state == "fenced"
    return state() == "fenced"


def _install_bwrap(which=None) -> str:
    """How bubblewrap is installed here, from the program's own table."""
    from yvsai.core import deps

    mgr = deps.package_manager(which)
    if mgr is None:
        return "your distribution's `bubblewrap` package"
    return f"`sudo {mgr[1]} bubblewrap`"


def card(which=None) -> str | None:
    """The sentence a user must agree to before a screen starts, or None."""
    s, why = _walk()
    if s == "unsealed":
        return unsealed_card(why)
    if s == "no_namespace":
        if (which or shutil.which)("bwrap"):
            return _NO_USERNS_CARD
        return _NO_BWRAP_CARD.format(how=_install_bwrap(which))
    return None


def _flat(path: str) -> str:
    """A laid-in path on one line: a card and a panel row are single lines, and
    a path is the user's own text, not a second line."""
    return " ".join(str(path).splitlines())


def _cause(kind: str, laid: str, reaches: str, short: bool) -> str:
    """One cause in the user's terms."""
    if kind == "kernel":
        return "this kernel has no abstract-socket scope (added in Linux 6.12)"
    if short:
        return f"{_flat(laid)} is laid in and reaches {reaches}"
    where = (
        "your display's socket directory"
        if kind == "display"
        else "your session's runtime directory"
    )
    return f"{_flat(laid)} is laid into it and reaches {reaches}, {where}"


def unsealed_card(why=()) -> str:
    """The unsealed card, with the causes the walk found, or only what is true
    of every unsealed screen."""
    if not why:
        return _UNSEALED_CARD
    parts = [_cause(*c, short=False) for c in why]
    return (
        f"{_UNSEALED_OPENING} Not sealed because {'; and '.join(parts)}. "
        "Run it anyway?"
    )


def cause_rows(why=()) -> list[str]:
    """`/screen`'s rows under "not sealed", one cause a row, each short enough
    for a panel row at 80 columns where the path allows."""
    return [f"because {_cause(*c, short=True)}" for c in why]


def _own_dir(path) -> None:
    """Make `path` 0700, or accept it only if it is already ours and private."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        st = os.lstat(path)
        if (
            not stat.S_ISDIR(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
        ):
            raise RuntimeError(
                f"the private screen's run directory {path} already exists "
                f"and is not a private directory of this user's; remove it "
                f"and start the screen again"
            ) from None
        return
    # Ours, just made: the umask can only have taken bits away.
    os.chmod(path, 0o700)


def write_fresh(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Put `data` at `path` without ever writing through what is there."""
    path = Path(path)
    parent = path.parent
    st = os.lstat(parent)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError(
            f"{parent} is not a directory of this user's; the private "
            f"screen writes nothing into it"
        )
    tmp = parent / f".{path.name}.{secrets.token_hex(8)}"
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode
    )
    try:
        try:
            # The umask can only have taken bits away from `mode`.
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _fresh_dir(path: Path, mode: int = 0o700) -> None:
    """Make `path` a real directory of ours at `mode`, never through a link."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        os.mkdir(path, mode)
    else:
        if stat.S_ISDIR(st.st_mode):
            if st.st_uid != os.getuid():
                raise RuntimeError(
                    f"the private screen's directory {path} belongs to "
                    f"another user; remove it and start the screen again"
                )
        else:
            os.unlink(path)
            os.mkdir(path, mode)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def _kept_machine_id(path: Path) -> bytes | None:
    """The machine id already there, if it is a regular file with a valid one;
    read `O_NOFOLLOW` and non-blocking, so a link or a fifo planted at the name
    is simply not a valid id."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, 64)
    finally:
        os.close(fd)
    return (
        data
        if _MACHINE_ID.fullmatch(data.decode("ascii", "replace"))
        else None
    )


def prepare() -> None:
    """Make the screen's directories and the files its profile binds in."""
    sd = paths.screen_dir()
    sd.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _fresh_dir(sd)
    for name in _SUBDIRS:
        _fresh_dir(sd / name)
    run = paths.screen_run_dir()
    # The cache candidate's parent is this program's own tree and may not
    # exist yet; the other two candidates sit in directories that do.
    run.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _own_dir(run)
    uid, gid = os.getuid(), os.getgid()
    etc = sd / "etc"
    home = sd / "home"
    write_fresh(
        etc / "passwd", f"user:x:{uid}:{gid}::{home}:/bin/sh\n".encode(), 0o644
    )
    write_fresh(etc / "group", f"user:x:{gid}:\n".encode(), 0o644)
    mid = etc / "machine-id"
    kept = _kept_machine_id(mid)
    write_fresh(mid, kept or (secrets.token_hex(16) + "\n").encode(), 0o644)
    _fresh_dir(sd / "tmp" / ".X11-unix", 0o1777)


# -- a screen's life ---------------------------------------------------------


class Unavailable(RuntimeError):
    """A screen cannot be started here; str is the sentence for the model."""


# The install command for each program a screen needs, by the family
# /etc/os-release names; with none of them, the package's name alone.
_INSTALL = {
    "Xvfb": {
        "debian": "sudo apt install xvfb",
        "fedora": "sudo dnf install xorg-x11-server-Xvfb",
        "arch": "sudo pacman -S xorg-server-xvfb",
        None: "xvfb",
    },
    "dbus-daemon": {
        "debian": "sudo apt install dbus-daemon",
        "fedora": "sudo dnf install dbus-daemon",
        "arch": "sudo pacman -S dbus",
        None: "dbus-daemon",
    },
}
_FAMILIES = {
    "debian": "debian",
    "ubuntu": "debian",
    "fedora": "fedora",
    "rhel": "fedora",
    "centos": "fedora",
    "arch": "arch",
}


def _family(release: str | None = None) -> str | None:
    """Debian, fedora or arch from `ID` then `ID_LIKE`, or None."""
    if release is None:
        release = ""
        for p in ("/etc/os-release", "/usr/lib/os-release"):
            try:
                release = Path(p).read_text(errors="replace")
                break
            except OSError:
                continue
    fields = {}
    for line in release.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            fields[k.strip()] = v.strip().strip("\"'")
    for word in (
        fields.get("ID", "") + " " + fields.get("ID_LIKE", "")
    ).split():
        if word in _FAMILIES:
            return _FAMILIES[word]
    return None


def missing(srv=_ASK) -> list[tuple[str, str]]:
    """(program, install command) for each program a screen needs and this
    machine does not have: the X server and the session bus."""
    fam = None
    out = []
    if srv is _ASK:
        srv = server()
    for prog in ("Xvfb", "dbus-daemon"):
        have = srv is not None if prog == "Xvfb" else shutil.which(prog)
        if not have:
            if fam is None:
                fam = _family() or ""
            out.append((prog, _INSTALL[prog].get(fam or None)))
    return out


def _not_installed(prog: str, how: str) -> str:
    """One missing program as a sentence that says how to get it: the command
    where the distribution is known, its package where not."""
    if how.startswith("sudo "):
        way = f"install it with `{how}`"
    else:
        way = f"install your distribution's {how} package"
    if prog == "Xvfb" and bundle.offered():
        way += (
            ", or the user can type /screen install for a copy that "
            "needs no administrator's rights"
        )
    return f"{prog} is not installed ({way})"


# The driver's waits.
_READY_WALL = 20
_REQUEST_WALL = 10
# How long `stop()` waits for the supervisor to end everything on its own
# before it kills the supervisor's group itself.
_STOP_WALL = 6
# What Esc leaves a screen call (see `abort`).
_REPLY_GRACE = 1.0
# How long a screen call may stay in flight after Esc before the screen is
# killed so the turn can stop.
_ESC_GRACE = 1.5


# What the supervisor is started with, and the bubblewrap and the stage in
# front of it
_HOST_ENV = ("YVSAI_HOME",)

_ids = itertools.count(1)


def _host_env() -> dict[str, str]:
    env = {
        k: os.environ[k]
        for k in (*host.ENV_KEEP, *_HOST_ENV)
        if k in os.environ
    }
    for k, v in os.environ.items():
        if k.startswith("YVSAI_SANDBOX_"):
            env[k] = v
    return env


def _fresh_log(path: Path) -> int:
    """A new log at `path`, for reading and writing, never through a link."""
    path = Path(path)
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}"
    fd = os.open(
        tmp,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        os.replace(tmp, path)
    except BaseException:
        os.close(fd)
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return fd


def _tail(fd: int, limit: int = 600) -> str:
    """The end of what the supervisor wrote to its stderr, on one line."""
    try:
        size = os.fstat(fd).st_size
        data = os.pread(fd, limit, max(0, size - limit))
    except OSError:
        return ""
    return " ".join(data.decode("utf-8", "replace").split())


# The most the driver holds of one line from the supervisor.
_LINE_CAP = 1 << 20
# The most of a program's last line the driver passes on.
_LAST_CAP = 300


def _clean(text: str) -> str:
    """A program's last line made safe to show: every character that is not
    printable becomes a space, and the whole is cut at `_LAST_CAP`."""
    out = "".join(c if c.isprintable() else " " for c in text)
    return out[:_LAST_CAP]


_Launcher = _launcher_mod.Launcher
_launcher = _Launcher("screen-launcher", who="the screen's launcher")


class Private:
    """One private screen: a supervisor this process started, and a connection
    to its display that has passed the token check."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._lost = False
        self._buf = b""
        self._dir: Path | None = None
        self._logs: dict[int, Path] = {}
        # program pid → a pidfd pinned on it, only where no namespace
        # ends what it starts (`_pin`, `_sweep`).
        self._groups: dict[int, int] = {}
        self._reported: set[int] = set()
        self.number = -1
        self.cookie = b""
        self._token = ""
        self.state = ""
        # Why the screen as BUILT is unsealed, from the walk that set
        # its state; () for any other state and for a screen not yet
        # up.
        self.causes: tuple = ()
        self.roots: list[str] = []
        self.profile: sandbox.Profile | None = None
        self.display: x11.Display | None = None
        self._tree: tree.Tree | None = None
        self._tree_lock = threading.Lock()
        self._run: Path | None = None
        self._esc_killed: subprocess.Popen | None = None
        # Whether a start of this object ever succeeded.
        self.started_once = False
        # How many starts of this object have succeeded.
        self.launch = 0
        # True while `_end` runs: the seconds in which a screen reads
        # not-alive and is still running. `fully_fenced()` reads it.
        self._ending = False

    @property
    def alive(self) -> bool:
        """Whether the supervisor is running and has not been lost."""
        p = self._proc
        return p is not None and not self._lost and p.poll() is None

    @property
    def ending(self) -> bool:
        """Read without the lock, like `alive`."""
        return self._ending

    def log(self, pid: int) -> Path:
        """Where a program started with `spawn()` writes its output."""
        try:
            return self._logs[pid]
        except KeyError:
            raise KeyError(
                f"no program {pid} was started on this screen"
            ) from None

    # -- start -----------------------------------------------------------

    def start(self) -> None:
        """Start the screen, or do nothing if it is running; `Unavailable` with
        the sentence when it cannot."""
        with self._lock:
            if self.alive:
                return
            # A screen that died on its own: its supervisor's
            # handle and its display connection both go before a
            # new one is made.
            self._end_then_close()
            srv = server()
            gone = missing(srv)
            if gone:
                raise Unavailable(
                    "the private screen cannot start: "
                    + "; ".join(_not_installed(p, how) for p, how in gone)
                )
            (st, why), rts = _walk(), roots()
            prof = profile(server=srv)
            if _fenced_only and st != "fenced":
                raise Unavailable(_not_fenced(st, why))
            try:
                prepare()
                d, run = paths.screen_dir(), paths.screen_run_dir()
                cookie = secrets.token_bytes(16)
                token = secrets.token_hex(16)
                write_fresh(run / "xauth", x11.xauth_record(cookie))
                errfd = _fresh_log(d / "logs" / "host.log")
            except (RuntimeError, OSError) as e:
                raise Unavailable(
                    f"the private screen cannot start: {e}"
                ) from None
            self.causes = ()
            try:
                self._launch(st, rts, prof, d, run, cookie, token, errfd, srv)
                self.causes = why
            finally:
                os.close(errfd)
        # Outside the lock: `tree` asks `alive`, which takes it.
        self._wake()
        self._watched()

    def _wake(self) -> None:
        """Switch the screen's accessibility on now, before any program can be
        started on it, by connecting its tree."""
        try:
            self.tree  # noqa: B018
        except Exception as e:  # noqa: BLE001
            trace.event("screen_a11y", on=False, why=str(e)[:200])

    def _watched(self) -> None:
        """Open the user's view-only window, if they asked to watch
        (`watch.py`)."""
        try:
            from yvsai.core.screen import watch

            watch.screen_started(self)
        except Exception as e:  # noqa: BLE001
            trace.event("screen_watch", ok=False, why=str(e)[:200])

    def _launch(
        self, st, rts, prof, d, run, cookie, token, errfd, srv=None
    ) -> None:
        spec = json.dumps(_spec(d, run, srv))
        argv = paths.self_argv() + ["--screen-host", spec]
        if st in ("fenced", "unsealed"):
            try:
                argv = sandbox.wrap(
                    argv,
                    "workspace",
                    rts,
                    delegation="allow",
                    profile=prof,
                )
            except (sandbox.NeedsNamespace, ValueError) as e:
                raise Unavailable(
                    f"the private screen cannot start: {e}"
                ) from None
        # The job's own copy of the log, closed by the job
        own = os.dup(errfd)

        def launch():
            try:
                return subprocess.Popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=own,
                    env=_host_env(),
                    cwd=str(d),
                    start_new_session=True,
                )
            finally:
                os.close(own)

        try:
            self._proc = _launcher.run(launch, _READY_WALL)
        except (OSError, TimeoutError) as e:
            raise Unavailable(
                f"the private screen cannot start: {e}"
            ) from None
        self._lost, self._buf = False, b""
        self._logs, self._reported = {}, set()
        try:
            if not self._write({"op": "token", "token": token}, grace=0):
                raise Unavailable(
                    "the private screen did not start: its supervisor "
                    "took no token — " + (_tail(errfd) or "it had gone")
                )
            line = self._line(_READY_WALL, grace=0)
            try:
                ready = json.loads(line) if line is not None else None
            except ValueError:
                ready = None
            if not isinstance(ready, dict) or ready.get("ready") is not True:
                why = (
                    ready.get("error")
                    if isinstance(ready, dict)
                    and isinstance(ready.get("error"), str)
                    else _tail(errfd) or "its supervisor did not answer"
                )
                raise Unavailable(
                    f"the private screen did not start: {_clean(why)}"
                )
            number = ready.get("display")
            if type(number) is not int or number < 0:
                raise Unavailable(
                    "the private screen did not start: its supervisor "
                    "named no display"
                )
            try:
                self.display = x11.Display.open(number, cookie, token)
                # A program on the screen that grabs the server
                # holds every other client until it lets go;
                # this one asks to be served all the same
                # (`Display.immune`).
                self.display.immune()
                self._paint()
            except (x11.Missing, x11.NotOurs, x11.Gone, OSError) as e:
                raise Unavailable(
                    f"the private screen did not start: {e}"
                ) from None
        except BaseException:
            self._end_then_close(at_once=True)
            raise
        self.number, self.cookie, self.state = number, cookie, st
        self._token = token
        self.roots, self.profile = list(rts), prof
        self._dir = d
        self._run = run
        self.started_once = True
        self.launch += 1

    # -- the pipe ----------------------------------------------------------

    def _write(self, req: dict, grace: float = _REPLY_GRACE) -> bool:
        """Write one request within `_REQUEST_WALL`; whether it all went."""
        fd = self._proc.stdin.fileno()
        os.set_blocking(fd, False)
        view = memoryview((json.dumps(req) + "\n").encode())
        deadline = time.monotonic() + _REQUEST_WALL
        while view:
            if _ready([], [fd], deadline, grace) is None:
                return False
            try:
                view = view[os.write(fd, view) :]
            except BlockingIOError:
                continue
            except OSError:
                return False
        return True

    def _line(self, wall: float, grace: float = _REPLY_GRACE) -> bytes | None:
        """One line from the supervisor within `wall` seconds, or None."""
        fd = self._proc.stdout.fileno()
        deadline = time.monotonic() + wall
        while b"\n" not in self._buf:
            if len(self._buf) > _LINE_CAP:
                return None
            if _ready([fd], [], deadline, grace) is None:
                return None
            piece = os.read(fd, 65536)
            if not piece:
                return None
            self._buf += piece
        line, self._buf = self._buf.split(b"\n", 1)
        if len(line) > _LINE_CAP:
            return None
        return line

    def _ask(self, req: dict) -> dict | None:
        """Send one request and read its reply; None when the screen is lost,
        which also ENDS it."""
        if not self.alive:
            return None
        # After Esc a request not yet written is not written: None, the
        # screen untouched, and the caller's tool says the turn
        # stopped.
        if _aborted.is_set():
            return None
        if not self._write(req):
            self._lose()
            return None
        line = self._line(_REQUEST_WALL)
        try:
            reply = json.loads(line) if line is not None else None
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or reply.get("id") != req["id"]:
            self._lose()
            return None
        return reply

    def _lose(self) -> None:
        """End a screen found lost now, not at the next `stop()`."""
        self._end_then_close()

    def _end_then_close(self, at_once: bool = False) -> None:
        """End the screen, THEN close its display."""
        self._end(at_once=at_once)
        # The tree beside the display: its close only shuts two
        # sockets, so it never waits here under the lock.
        t, self._tree = self._tree, None
        if t is not None:
            t.close()
        if self.display is not None:
            d, self.display = self.display, None
            try:
                d.close()
            except (x11.Gone, x11.Missing, RuntimeError):
                pass

    # -- the tree ----------------------------------------------------------

    def owns(self, pid: int) -> bool:
        """Whether a host pid is a process of this screen's own session."""
        p = self._proc
        if p is None or type(pid) is not int or pid <= 0 or not self.alive:
            return False
        try:
            same = os.getsid(pid) == p.pid
        except OSError:
            return False
        return same and self._proc is p and self.alive

    def _paint(self) -> None:
        """The backdrop, as the screen starts."""
        try:
            self.display.backdrop(BACKDROP)
        except (x11.Gone, x11.Missing):
            raise
        except (RuntimeError, ValueError, OSError):
            pass

    @property
    def tree(self) -> tree.Tree:
        """`tree.NoTree` when no screen runs, or with the sentence the connect
        gave."""
        with self._tree_lock:
            t = self._tree
            if t is not None and not t.closed:
                return t
            if not self.alive or self._run is None:
                raise tree.NoTree("the private screen is not running")
            if _aborted.is_set():
                raise tree.NoTree("the turn was stopped")
            t = tree.Tree.connect(
                "unix:path=" + quote(str(self._run / "bus"), safe="/"),
                owns=self.owns,
                place=self._place,
            )
            # Kept, then asked again: a screen that ended while
            # this one connected has already taken `_tree`
            self._tree = t
            if not self.alive:
                self._tree = None
                t.close()
                raise tree.NoTree("the private screen is not running")
            if _aborted.is_set():
                t.abort()
                raise tree.NoTree("the turn was stopped")
            return t

    def _place(self) -> list[tuple]:
        """The screen's X windows topmost first, as `Tree.at` takes them:
        (title, x, y, w, h, pid)."""
        d = self.display
        if d is None:
            return []
        try:
            windows = d.windows()
        except (x11.Gone, x11.Missing, RuntimeError, OSError):
            return []
        return [(w.title, w.x, w.y, w.w, w.h, w.pid) for w in windows[::-1]]

    # -- programs ----------------------------------------------------------

    def spawn(self, argv: list[str], cwd: str) -> int:
        """Start `argv` on the screen in `cwd`; its pid."""
        with self._lock:
            k = next(_ids)
            reply = self._ask(
                {"op": "spawn", "id": k, "argv": list(argv), "cwd": str(cwd)}
            )
            if reply is None:
                raise RuntimeError("the private screen is not running")
            pid = reply.get("pid")
            if type(pid) is not int or pid <= 0:
                err = reply.get("error")
                raise RuntimeError(
                    _clean(err)
                    if isinstance(err, str)
                    else "the program did not start"
                )
            self._logs[pid] = self._dir / "logs" / f"{k}.log"
            self._pin(pid)
            return pid

    def _pin(self, pid: int) -> None:
        """Keep a handle on a program's process group, where nothing else will
        end what the program starts."""
        if self.state in ("fenced", "unsealed"):
            return
        p = self._proc
        if p is None or p.returncode is not None:
            return
        self._prune()
        try:
            fd = _pidfd_open(pid)
        except (OSError, ValueError, TypeError):
            trace.event("screen_group", pinned=False, why="no handle")
            return
        try:
            got = _parent_and_group(pid)
            _pidfd_signal(fd, 0)
            ours = got == (p.pid, pid) and p.returncode is None
        except OSError:
            ours = False
        if not ours:
            os.close(fd)
            trace.event("screen_group", pinned=False, why="not its child")
            return
        self._groups[pid] = fd

    def _prune(self) -> None:
        """Let go of the handles whose group has nobody left in it, so a long
        session does not hold one per program it ever started."""
        for pid, fd in list(self._groups.items()):
            try:
                _pidfd_signal(fd, 0, _PIDFD_SIGNAL_PROCESS_GROUP)
            except ProcessLookupError:
                if self._groups.pop(pid, None) is not None:
                    os.close(fd)
            except OSError:
                return

    def _sweep(self) -> None:
        """End what this screen's programs left running, and let go of the
        handles."""
        sent = refused = 0
        unsupported = False
        while True:
            try:
                _pid, fd = self._groups.popitem()
            except KeyError:
                break
            try:
                if not unsupported:
                    _pidfd_signal(
                        fd, signal.SIGKILL, _PIDFD_SIGNAL_PROCESS_GROUP
                    )
                    sent += 1
            except ProcessLookupError:
                pass
            except OSError as e:
                # Only "this kernel does not know the flag" is
                # about every group. Anything else is about
                # this one, and the rest still go.
                if e.errno in (errno.EINVAL, errno.ENOSYS):
                    unsupported = True
                else:
                    refused += 1
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if sent or refused or unsupported:
            trace.event(
                "screen_group",
                ended=sent,
                refused=refused,
                unsupported=unsupported,
            )

    def exited(self) -> list[tuple[int, int, str]]:
        with self._lock:
            reply = self._ask({"op": "exited", "id": next(_ids)})
            entries = reply.get("exited") if reply is not None else None
            if not isinstance(entries, list):
                return []
            out = []
            for e in entries:
                if not (isinstance(e, list) and len(e) == 3):
                    continue
                pid, code, last = e
                if (
                    type(pid) is not int
                    or type(code) is not int
                    or not isinstance(last, str)
                    or pid not in self._logs
                    or pid in self._reported
                ):
                    continue
                self._reported.add(pid)
                out.append((pid, code, _clean(last)))
            return out

    def end(self, pid: int, how: str) -> list[int]:
        """Ask a program started with `spawn()` to go ("term"), kill it
        ("kill") or do neither ("ask"); the processes of its group that are
        still running, by pid."""
        if how not in ("ask", "term", "kill"):
            raise ValueError(f"how is ask, term or kill, not {how!r}")
        with self._lock:
            self.log(pid)
            reply = self._ask(
                {"op": "end", "id": next(_ids), "pid": pid, "how": how}
            )
            if reply is None:
                raise RuntimeError("the private screen is not running")
            alive = reply.get("alive")
            if not isinstance(alive, list) or not all(
                type(p) is int for p in alive
            ):
                err = reply.get("error")
                raise RuntimeError(
                    _clean(err)
                    if isinstance(err, str)
                    else "the program could not be ended"
                )
            return alive

    # -- stop --------------------------------------------------------------

    def stop(self) -> None:
        """End the supervisor and everything on it, then close the display."""
        with self._lock:
            self._end_then_close()

    def _kill_unanswered(self) -> bool:
        """Kill the screen for Esc, without this object's lock; whether the
        signal was sent."""
        p = self._proc
        if p is None:
            return False
        lock = getattr(p, "_waitpid_lock", None)
        if lock is None:
            # Never a blind signal: a screen left hanging is
            # recoverable, a SIGKILL to a recycled group id is not.
            trace.event("screen_stop", reason="esc_unanswered_not_killed")
            return False
        if not lock.acquire(timeout=_REPLY_GRACE):
            return False
        try:
            if self._proc is not p or p.returncode is not None:
                return False
            if self._esc_killed is p:
                return False
            self._esc_killed = p
            _kill_group(p)
            # And what its programs started, where no namespace
            # ends them: the supervisor is dead, so nothing else
            # will.
            self._sweep()
            return True
        finally:
            lock.release()

    def _end(self, at_once: bool = False) -> None:
        """End the supervisor this object started, if there is one."""
        self._ending = True
        try:
            p, self._proc = self._proc, None
            self._lost = True
            if p is None:
                return
            if at_once and p.poll() is None:
                _kill_group(p)
            for pipe in (p.stdout, p.stdin):
                try:
                    pipe.close()
                except OSError:
                    pass
            try:
                p.wait(timeout=_STOP_WALL)
            except subprocess.TimeoutExpired:
                _kill_group(p)
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            self._sweep()
            self._ending = False


_kill_group = _launcher_mod.kill_group


# -- what a program started, where no namespace ends it ---------------------
_PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2
_NR_PIDFD_SEND_SIGNAL, _NR_PIDFD_OPEN = 424, 434
_sys = None


def _syscall(*args) -> int:
    global _sys
    if _sys is None:
        _sys = ctypes.CDLL(None, use_errno=True).syscall
    got = _sys(*args)
    if got < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return got


def _pidfd_open(pid: int) -> int:
    """A descriptor pinned on `pid`, close-on-exec as the kernel makes it;
    OSError when there is no such process or no such call."""
    fn = getattr(os, "pidfd_open", None)
    return fn(pid) if fn is not None else _syscall(_NR_PIDFD_OPEN, pid, 0)


def _pidfd_signal(fd: int, sig: int, flags: int = 0) -> None:
    fn = getattr(signal, "pidfd_send_signal", None)
    if fn is not None:
        fn(fd, sig, None, flags)
    else:
        _syscall(_NR_PIDFD_SEND_SIGNAL, fd, int(sig), None, flags)


def _parent_and_group(pid: int) -> tuple[int, int] | None:
    """(parent pid, process group) of `pid` off /proc, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            rest = f.read(4096).rsplit(b")", 1)[1].split()
        return int(rest[1]), int(rest[2])
    except (OSError, IndexError, ValueError):
        return None


# Whether this process's screens start fully fenced or not at all: a
# subagent's. See `only_fenced`.
_fenced_only = False


def only_fenced(on: bool = True) -> None:
    """This process starts a screen in the `fenced` state or does not start
    one."""
    global _fenced_only
    _fenced_only = bool(on)


def fenced_only() -> bool:
    return _fenced_only


_STATE_WORD = {
    "unsealed": "not sealed",
    "no_namespace": "not fenced",
}


def _not_fenced(st: str, why=(), spawning: bool = False) -> str:
    """The refusal for a subagent's screen that would not be fenced: to the
    child that asked to start one, or (`spawning`) to the agent asking for a
    child with one."""
    move = (
        "spawn it without a screen, or work the screen yourself"
        if spawning
        else "do this part without a screen, or report that it needs "
        "the main conversation's"
    )
    return (
        "a subagent's private screen runs fully fenced or not at all, "
        f"and on this machine it would be {_STATE_WORD.get(st, st)} — "
        f"{move}"
    )


_current: Private | None = None
_current_lock = threading.Lock()


def current() -> Private:
    """This process's one screen, made on first ask and never started by
    asking: `start()` is the only thing that starts it."""
    global _current
    with _current_lock:
        if _current is None:
            _current = Private()
        return _current


ENDED_WITH_CONVERSATION = (
    "stopped the private screen — it belonged to the conversation just "
    "left, and every program on it has closed"
)


def stop_current() -> bool:
    global _current
    # Swapped out first, under the lock, and stopped after
    with _current_lock:
        s = _current
        _current = None
    if s is None:
        return False
    was = s.alive
    s.stop()
    return was


SET_ASIDE = (
    "moved the private screen's pictures and logs from the conversation "
    "just left to {path}; the next screen starts with none"
)
SET_ASIDE_FAILED = (
    "could not move the private screen's {what} from the conversation "
    "just left ({error}): still in {where}, where the next conversation "
    "can read them"
)
_ASIDE = ("shots", "logs")


def _real_dir(path) -> bool:
    """Whether `path` itself is a directory of this user's."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def _holds_something(path) -> bool:
    """Whether a real directory has anything in it, listed through a descriptor
    opened `O_NOFOLLOW`, so a link swapped in after the `lstat` fails the open
    rather than being listed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        return bool(os.listdir(fd))
    except OSError:
        return True
    finally:
        os.close(fd)


def set_aside() -> str | None:
    sd = paths.screen_dir()
    if not _real_dir(sd):
        return None
    todo = [
        n for n in _ASIDE if _real_dir(sd / n) and _holds_something(sd / n)
    ]
    if not todo:
        return None
    moved: list[str] = []
    failed: list[str] = []
    error = ""
    dest = None
    try:
        dest = _next_aside(paths.screen_earlier_dir())
    except OSError as e:
        failed, error = list(todo), e.strerror or type(e).__name__
    else:
        for n in todo:
            try:
                os.rename(sd / n, dest / n)
            except OSError as e:
                failed.append(n)
                error = e.strerror or type(e).__name__
            else:
                moved.append(n)
    try:
        trace.event(
            "screen_aside",
            moved=moved,
            to=str(dest) if moved else "",
            failed=failed,
            error=error,
        )
    except Exception:  # noqa: BLE001
        pass
    if not failed:
        return SET_ASIDE.format(path=dest)
    what = " and ".join(
        {"shots": "pictures", "logs": "logs"}[n] for n in failed
    )
    where = " and ".join(str(sd / n) for n in failed)
    line = SET_ASIDE_FAILED.format(what=what, error=error, where=where)
    if moved:
        went = "pictures" if "shots" in moved else "logs"
        line += f"; the {went} went to {dest}"
    return line


def _next_aside(base: Path) -> Path:
    try:
        os.mkdir(base, 0o700)
    except FileExistsError:
        if not _real_dir(base):
            raise NotADirectoryError(
                20, "not a directory of this user's", str(base)
            ) from None
    taken = [int(n) for n in os.listdir(base) if n.isdigit()]
    n = max(taken, default=0) + 1
    while True:
        try:
            os.mkdir(base / str(n), 0o700)
        except FileExistsError:
            n += 1
            continue
        return base / str(n)


# -- the stop key ------------------------------------------------------------

_KILLED = (
    "the private screen was stopped: a call into it did not come back "
    "after Esc, so the turn could not stop any other way — every program "
    "on it is gone."
)
# The same, where no namespace ends what the programs started: the kill reaches
# the supervisor, the server and the bus, and nothing further.
_KILLED_UNFENCED = (
    "the private screen was stopped: a call into it did not come back "
    "after Esc, so the turn could not stop any other way — the screen was "
    "ended, and programs its programs started may still be running."
)


def _killed_sentence(built: str) -> str:
    """What the user is told about an Esc kill, by the state the screen was
    BUILT in."""
    return _KILLED if built in ("fenced", "unsealed") else _KILLED_UNFENCED


# How a sentence reaches the user's screen, set by the Repl: `(text) -> None`.
# None in a child and in tests, where the trace row is all there is.
said = None

_aborted = threading.Event()
_aborted_at = 0.0
# Bumped by every `resume()`, so a timer armed before it knows it is stale.
_epoch = 0
_wake_r = -1
_wake_w = -1
_wake_lock = threading.Lock()
# The screen tool calls in flight, as an immutable set rebound under
# `_calls_lock` by the calls themselves and read without it by `abort()`
_calls: frozenset[int] = frozenset()
_calls_lock = threading.Lock()
_call_ids = itertools.count(1)
_timer: threading.Timer | None = None
_arming = threading.Lock()


def aborted(wait: float = 0) -> bool:
    """Whether Esc has been pressed since the last `resume()`; with `wait`,
    waits up to that many seconds for it."""
    if wait > 0:
        return _aborted.wait(wait)
    return _aborted.is_set()


def in_flight() -> int:
    """How many screen tool calls are running now."""
    return len(_calls)


@contextlib.contextmanager
def calling():
    """Count one screen tool call in for as long as it runs."""
    global _calls
    k = next(_call_ids)
    with _calls_lock:
        _calls = _calls | {k}
    try:
        yield
    finally:
        with _calls_lock:
            _calls = _calls - {k}
            idle = not _calls
        t = _timer
        if idle and t is not None:
            t.cancel()


def abort() -> None:
    """Esc: end whatever screen call is waiting, from any thread."""
    global _aborted_at
    if not _aborted.is_set():
        _aborted_at = time.monotonic()
    _aborted.set()
    if _wake_w >= 0:
        try:
            os.write(_wake_w, b"\0")
        except OSError:
            pass  # full: it is readable already, which is all a wake is
    calls = _calls
    if not calls:
        return
    s = _current
    t = s._tree if s is not None else None
    if t is not None:
        try:
            t.abort()
        except Exception:  # noqa: BLE001
            pass
    d = s.display if s is not None else None
    if d is not None:
        try:
            d.interrupt()
        except Exception:  # noqa: BLE001
            pass
    _arm(calls)


def resume() -> None:
    """A new turn: clear the flag."""
    global _epoch
    _epoch += 1
    _drain()
    _aborted.clear()
    t = _timer
    if t is not None:
        t.cancel()
    s = _current
    d = s.display if s is not None else None
    if d is not None:
        try:
            d.resume()
        except Exception:  # noqa: BLE001
            pass


def _wake_fd() -> int:
    global _wake_r, _wake_w
    if _wake_r < 0:
        with _wake_lock:
            if _wake_r < 0:
                r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
                _wake_w, _wake_r = w, r
    return _wake_r


def _drain() -> None:
    if _wake_r < 0:
        return
    try:
        while os.read(_wake_r, 4096):
            pass
    except OSError:
        pass


def _ready(rfds: list, wfds: list, deadline: float, grace: float):
    """`select` on `rfds` and `wfds` until one is ready or None at `deadline`."""
    while True:
        wake = _wake_fd()
        stopping = _aborted.is_set()
        end = min(deadline, _aborted_at + grace) if stopping else deadline
        left = end - time.monotonic()
        if left <= 0:
            return None
        r, w, _ = select.select(
            rfds if stopping else [*rfds, wake], wfds, [], left
        )
        if wake in r:
            r = [f for f in r if f != wake]
            if not _aborted.is_set():
                _drain()  # stale: left by an abort a resume raced
        if r or w:
            return r, w


def _arm(calls: frozenset[int]) -> None:
    """Arm the one escalation timer for `calls`, unless one is armed."""
    global _timer
    if not _arming.acquire(blocking=False):
        return
    try:
        t = _timer
        if t is not None and t.is_alive():
            return
        t = threading.Timer(_ESC_GRACE, _escalate, args=(calls, _epoch))
        t.name = "screen-esc"
        t.daemon = True
        _timer = t
        t.start()
    finally:
        _arming.release()


def _escalate(calls: frozenset[int], epoch: int) -> None:
    if _epoch != epoch or not _aborted.is_set() or not (calls & _calls):
        return
    s = _current
    d = s.display if s is not None else None
    if d is None or not getattr(d, "in_xlib", 0):
        return
    if not s._kill_unanswered():
        return
    trace.event("screen_stop", reason="esc_unanswered")
    h = said
    if h is not None:
        try:
            h(_killed_sentence(s.state))
        except Exception:  # noqa: BLE001
            pass
