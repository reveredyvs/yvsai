"""The supervisor of a private screen: one process that owns all of it."""

from __future__ import annotations

import ctypes
import json
import os
import select
import signal
import stat
import subprocess
import time

from yvsai.core.screen import x11

ENV_KEEP = ("PATH", "LANG", "LC_ALL", "TZ")

# How long the server may take to name its display, and the bus to make its
# socket.
_START_WALL = 10
# How long every child has between TERM and KILL, from the brief.
_GRACE = 2
# The most of a program's log read for its last line.
_TAIL = 4096
_WALK = 2

# prctl(2) options, from linux/prctl.h.
_PR_SET_PDEATHSIG = 1
_PR_SET_DUMPABLE = 4
_PR_SET_CHILD_SUBREAPER = 36

_libc = None


def _prctl(option: int, arg: int) -> bool:
    """One prctl call through libc; whether the kernel took it."""
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    return _libc.prctl(option, arg, 0, 0, 0) == 0


def _child_setup(parent: int):
    """What every child of this process runs between fork and exec."""

    def setup() -> None:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != parent:
            os._exit(1)

    return setup


def _children_of(pid: int, task_files: bool = True) -> list[int]:
    """`pid`'s direct children, as the kernel lists them."""
    if task_files:
        out: list[int] = []
        found = False
        try:
            tasks = os.listdir(f"/proc/{pid}/task")
        except OSError:
            tasks = []
        for tid in tasks:
            try:
                with open(f"/proc/{pid}/task/{tid}/children") as f:
                    found = True
                    out += [int(c) for c in f.read().split()]
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                found = True
        if found:
            return out
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if len(fields) > 1 and fields[1] == str(pid):
            out.append(int(name))
    return out


def _alive_in_group(pgid: int) -> list[int]:
    """The processes of group `pgid` that are still running, by pid."""
    out = []
    want = str(pgid).encode()
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                state, _ppid, group = f.read().rsplit(b")", 1)[1].split()[:3]
        except (OSError, ValueError, IndexError):
            continue
        if group != want:
            continue
        if state in (b"Z", b"X") and not _threads_alive(name):
            continue
        out.append(int(name))
    return out


def _threads_alive(pid: str) -> bool:
    """Whether any thread of `pid` but its first is still running."""
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return False
    for tid in tids:
        if tid == pid:
            continue
        try:
            with open(f"/proc/{pid}/task/{tid}/stat", "rb") as f:
                state = f.read().rsplit(b")", 1)[1].split()[0]
        except (OSError, IndexError):
            continue
        if state not in (b"Z", b"X"):
            return True
    return False


def _children_of_self() -> list[int]:
    """This process's direct children."""
    return _children_of(os.getpid())


def screen_env(spec: dict, display: int) -> dict[str, str]:
    """The environment of a program on the screen, built from nothing."""
    run, d = spec["run"], spec["dir"]
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update(
        {
            "DISPLAY": f":{int(display)}",
            "XAUTHORITY": f"{run}/xauth",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/bus",
            "HOME": f"{d}/home",
            "XDG_RUNTIME_DIR": run,
            "GDK_BACKEND": "x11",
            "GSK_RENDERER": "cairo",
            "QT_QPA_PLATFORM": "xcb",
            "QT_ACCESSIBILITY": "1",
            "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",
            "GSETTINGS_BACKEND": "memory",
            "LIBGL_ALWAYS_SOFTWARE": "1",
        }
    )
    return env


class _Failed(Exception):
    """Startup could not finish; str is the sentence the driver relays."""


def server_command(spec: dict, displayfd: int) -> tuple[list[str], str]:
    """`(argv, working directory)` for this screen's X server."""
    w, h = (int(v) for v in spec["size"])
    common = [
        "-displayfd",
        str(displayfd),
        "-screen",
        "0",
        f"{w}x{h}x24",
        "-nolisten",
        "tcp",
    ]
    tail = ["-noreset", "-auth", os.path.join(spec["run"], "xauth")]
    b = spec.get("server")
    if b is None:
        return ["Xvfb", *common, "-extension", "GLX", *tail], spec["dir"]
    if not isinstance(b, str) or not os.path.isabs(b):
        raise _Failed("the X server named for this screen is not a path")
    here = os.path.join(b, "bin")
    data = os.path.join(b, "share", "xkb")
    return (
        [os.path.join(here, "Xvfb"), *common, *tail, "-xkbdir", data],
        here,
    )


def _cookie(path: str) -> bytes:
    """The cookie in the Xauthority record the driver wrote at `path`."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _Failed(f"{path} is not a regular file")
        data = os.read(fd, 1024)
    finally:
        os.close(fd)
    at, fields = 2, []
    for _ in range(4):
        if at + 2 > len(data):
            raise _Failed(f"{path} is not an Xauthority record")
        n = int.from_bytes(data[at : at + 2], "big")
        fields.append(data[at + 2 : at + 2 + n])
        at += 2 + n
    if len(fields[3]) != 16:
        raise _Failed(f"{path} does not hold a 16-byte cookie")
    return fields[3]


def _fresh_log(path: str) -> int:
    """A new, empty log at `path`, opened for writing, never through a link."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )


def _last_line(path: str) -> str:
    """The last non-empty line of a log, cut at 300 characters, or ""."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return ""
        os.lseek(fd, max(0, st.st_size - _TAIL), os.SEEK_SET)
        text = os.read(fd, _TAIL).decode("utf-8", "replace")
    finally:
        os.close(fd)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


def _status(pid: int) -> int | None:
    """A child's exit code, or None while it runs."""
    try:
        r = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return None
    if r is None:
        return None
    if r.si_code == os.CLD_EXITED:
        return r.si_status
    return -r.si_status


class _Child:
    __slots__ = ("proc", "log", "reported")

    def __init__(self, proc: subprocess.Popen, log: str):
        self.proc, self.log, self.reported = proc, log, False


class _Host:
    """One screen's processes, and the requests that act on them."""

    def __init__(self, spec: dict, token: str = ""):
        self.spec, self.token = spec, token
        self.me = os.getpid()
        self.dir, self.run = spec["dir"], spec["run"]
        self.logs = os.path.join(self.dir, "logs")
        self.number = -1
        self.server: subprocess.Popen | None = None
        self.bus: subprocess.Popen | None = None
        self.children: dict[int, _Child] = {}

    # -- startup ---------------------------------------------------------

    def start(self, stopping) -> None:
        """The server, its number, the bus, then the token."""
        cookie = _cookie(os.path.join(self.run, "xauth"))
        env = screen_env(self.spec, 0)
        del env["DISPLAY"]
        r, wfd = os.pipe()
        try:
            argv, where = server_command(self.spec, wfd)
            log = _fresh_log(os.path.join(self.logs, "server.log"))
            try:
                self.server = subprocess.Popen(
                    argv,
                    pass_fds=(wfd,),
                    preexec_fn=_child_setup(self.me),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    env=env,
                    cwd=where,
                )
            finally:
                os.close(log)
            os.close(wfd)
            wfd = -1
            self.number = self._read_number(r, stopping)
        finally:
            if wfd >= 0:
                os.close(wfd)
            os.close(r)
        self._start_bus(stopping)
        x11.set_token(self.number, cookie, self.token, self.server.pid)

    def _read_number(self, fd: int, stopping) -> int:
        """The number the server writes to `-displayfd`, within the wall."""
        buf = b""
        deadline = time.monotonic() + _START_WALL
        while not buf.endswith(b"\n"):
            left = deadline - time.monotonic()
            if stopping() or left <= 0:
                raise _Failed("the X server named no display in time")
            if not select.select([fd], [], [], min(left, 0.2))[0]:
                continue
            piece = os.read(fd, 16)
            if not piece:
                tail = _last_line(os.path.join(self.logs, "server.log"))
                raise _Failed(
                    f"the X server exited before naming a display: {tail}"
                )
            buf += piece
        return int(buf.strip())

    def _start_bus(self, stopping) -> None:
        """A session bus at `<run>/bus`, waited for until its socket is."""
        sock = os.path.join(self.run, "bus")
        try:
            os.unlink(sock)
        except FileNotFoundError:
            pass
        log = _fresh_log(os.path.join(self.logs, "bus.log"))
        try:
            self.bus = subprocess.Popen(
                [
                    "dbus-daemon",
                    "--session",
                    "--nofork",
                    f"--address=unix:path={sock}",
                ],
                preexec_fn=_child_setup(self.me),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                env=screen_env(self.spec, self.number),
                cwd=self.dir,
            )
        finally:
            os.close(log)
        deadline = time.monotonic() + _START_WALL
        while True:
            try:
                if stat.S_ISSOCK(os.lstat(sock).st_mode):
                    return
            except FileNotFoundError:
                pass
            if self.bus.poll() is not None:
                tail = _last_line(os.path.join(self.logs, "bus.log"))
                raise _Failed(f"the session bus exited: {tail}")
            if stopping() or time.monotonic() >= deadline:
                raise _Failed("the session bus made no socket in time")
            time.sleep(0.05)

    # -- requests --------------------------------------------------------

    def handle(self, line: bytes) -> dict:
        try:
            req = json.loads(line)
        except ValueError:
            return {"error": "a request is one JSON object a line"}
        if not isinstance(req, dict):
            return {"error": "a request is one JSON object a line"}
        rid = req.get("id")
        op = req.get("op")
        if op == "spawn":
            return self._spawn(rid, req.get("argv"), req.get("cwd"))
        if op == "exited":
            return {"id": rid, "exited": self._exited()}
        if op == "end":
            return self._end(rid, req.get("pid"), req.get("how"))
        return {"id": rid, "error": f"no such request: {op!r}"}

    def _spawn(self, rid, argv, cwd) -> dict:
        """Start one program on the screen, its output to `logs/<id>.log`."""
        if (
            type(rid) is not int
            or not isinstance(argv, list)
            or not argv
            or not all(isinstance(a, str) for a in argv)
            or not isinstance(cwd, str)
        ):
            return {"id": rid, "error": "spawn needs an id, an argv and a cwd"}
        path = os.path.join(self.logs, f"{rid}.log")
        try:
            log = _fresh_log(path)
        except OSError as e:
            return {"id": rid, "error": f"its log could not be made: {e}"}
        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=screen_env(self.spec, self.number),
                start_new_session=True,
                preexec_fn=_child_setup(self.me),
            )
        except OSError as e:
            return {
                "id": rid,
                "error": f"{argv[0]} could not start: {e.strerror or e}",
            }
        except ValueError as e:
            # A NUL inside an argument: a refusal of this one
            # request, not the end of the loop that serves every
            # other.
            return {"id": rid, "error": f"{argv[0]} could not start: {e}"}
        finally:
            os.close(log)
        self.children[proc.pid] = _Child(proc, path)
        return {"id": rid, "pid": proc.pid}

    def _end(self, rid, pid, how) -> dict:
        """Ask one program to go, kill it, or only count who is left."""
        if (
            type(rid) is not int
            or type(pid) is not int
            or how not in ("ask", "term", "kill")
        ):
            return {"id": rid, "error": "end needs an id, a pid and how"}
        if pid not in self.children:
            return {"id": rid, "error": "no such program"}
        if how == "term":
            _signal_group(pid, signal.SIGTERM)
        elif how == "kill":
            _signal_group(pid, signal.SIGKILL)
        return {"id": rid, "alive": _alive_in_group(pid)}

    def _exited(self) -> list:
        out = []
        for pid, c in self.children.items():
            if c.reported:
                continue
            code = _status(pid)
            if code is None:
                continue
            c.reported = True
            out.append([pid, code, _last_line(c.log)])
        return out

    # -- the end ---------------------------------------------------------

    def reap_orphans(self) -> None:
        """Reap what reparented here and has exited, and nothing else."""
        own = set(self.children)
        own |= {p.pid for p in (self.server, self.bus) if p is not None}
        for pid in _children_of_self():
            if pid in own:
                continue
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass

    def gone(self) -> bool:
        """Whether the server or the bus has died under the screen."""
        return any(
            p is not None and p.poll() is not None
            for p in (self.server, self.bus)
        )

    def teardown(self) -> None:
        """TERM to everything, KILL to what is left after `_GRACE`."""
        groups = list(self.children)
        for pid in groups:
            _signal_group(pid, signal.SIGTERM)
        known = set(groups)
        known |= {p.pid for p in (self.server, self.bus) if p is not None}
        for pid in _children_of_self():
            if pid not in known:
                _signal_group(pid, signal.SIGTERM)
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        services = [p for p in (self.bus, self.server) if p is not None]
        for p in services:
            if p.poll() is None:
                p.terminate()
        deadline = time.monotonic() + _GRACE
        while time.monotonic() < deadline:
            if all(_status(pid) is not None for pid in groups) and all(
                p.poll() is not None for p in services
            ):
                break
            time.sleep(0.05)
        for pid in groups:
            _signal_group(pid, signal.SIGKILL)
        for p in services:
            if p.poll() is None:
                p.kill()
        for p in [c.proc for c in self.children.values()] + services:
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        _walk_descendants()


def _walk_descendants() -> None:
    """Kill and reap whatever is still a child of this process, until none is
    or `_WALK` runs out."""
    deadline = time.monotonic() + _WALK
    while time.monotonic() < deadline:
        kids = _children_of_self()
        if not kids:
            return
        for pid in kids:
            _signal_group(pid, signal.SIGKILL)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                break
        time.sleep(0.05)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except OSError:
        pass


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _send(fd: int, obj: dict) -> None:
    _write_all(fd, (json.dumps(obj) + "\n").encode())


def _read_token(fd: int, wake: int, stopping, buf: bytearray) -> str:
    """The driver's first line, `{"op": "token", ...}`, within the wall."""
    deadline = time.monotonic() + _START_WALL
    while b"\n" not in buf:
        left = deadline - time.monotonic()
        if stopping() or left <= 0:
            return ""
        ready = select.select([fd, wake], [], [], min(left, 0.5))[0]
        if wake in ready:
            os.read(wake, 64)
        if fd in ready:
            piece = os.read(fd, 65536)
            if not piece:
                return ""
            buf += piece
    line, _, rest = bytes(buf).partition(b"\n")
    buf[:] = rest
    try:
        req = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(req, dict) or req.get("op") != "token":
        return ""
    token = req.get("token")
    return token if isinstance(token, str) else ""


def host_main(spec_json: str) -> int:
    """Run one screen until the driver lets go of it."""
    parent = os.getppid()
    _prctl(_PR_SET_DUMPABLE, 0)
    _prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)
    if os.getppid() != parent:
        return 1
    spec = json.loads(spec_json)
    proto_in, proto_out = os.dup(0), os.dup(1)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)

    stop = {"now": False}
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)

    def on_term(_sig, _frame):
        stop["now"] = True

    signal.signal(signal.SIGTERM, on_term)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    buf = bytearray()
    token = _read_token(proto_in, wake_r, lambda: stop["now"], buf)
    host = _Host(spec, token)
    try:
        if not token:
            try:
                _send(
                    proto_out,
                    {"ready": False, "error": "the driver sent no token"},
                )
            except OSError:
                pass
            return 1
        try:
            host.start(lambda: stop["now"])
        except Exception as e:  # noqa: BLE001
            _send(proto_out, {"ready": False, "error": str(e) or repr(e)})
            return 1
        try:
            _send(proto_out, {"ready": True, "display": host.number})
        except OSError:
            return 0
        while not stop["now"]:
            while b"\n" in buf:
                line, _, rest = bytes(buf).partition(b"\n")
                buf[:] = rest
                if not line.strip():
                    continue
                try:
                    _send(proto_out, host.handle(line))
                except OSError:
                    return 0
            ready = select.select([proto_in, wake_r], [], [], 0.5)[0]
            if wake_r in ready:
                os.read(wake_r, 64)
            host.reap_orphans()
            if host.gone():
                return 1
            if proto_in not in ready:
                continue
            piece = os.read(proto_in, 65536)
            if not piece:
                return 0
            buf += piece
        return 0
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        host.teardown()
