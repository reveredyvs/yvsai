"""The phone daemon: the one process a home that talks to Telegram."""

from __future__ import annotations

import concurrent.futures
import fcntl
import hmac
import itertools
import json
import logging
import os
import queue as _queue
import secrets
import selectors
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field

from yvsai import __version__, paths
from yvsai.core.telegram import cards, format, live, proto, topics
from yvsai.core.telegram import queue as inbox
from yvsai.core.telegram.api import Result
from yvsai.core.telegram.bridge import PollLock

log = logging.getLogger("yvsai.telegram.daemon")

HEADLESS_MAX = 2
LATE_S = 120.0  # a message older than this is marked late
SILENT_IDLE = 60.0  # a key pressed this recently: a card makes no sound
BACKOFF_MAX = 60.0
FILE_MAX = 50 * 1024 * 1024  # the Bot API's upload ceiling
OUT_MAX = 16 * proto.MAX_LINE
DRAIN_S = 5.0  # what a shutdown gives the lanes
YIELD_S = 10.0  # what a shutdown gives a headless session to save
PACE_TICK = 0.25
RETRIES = 3
LANE_WAIT = 120.0  # the longest a router waits on its own send
HEADER_FIELDS = ("model", "mode")

NOT_REACHABLE = "not reachable"
NOT_PAIRED = "no phone is paired"
OFFLINE = "cannot reach Telegram"
GONE = "thread not found"
NO_START = (
    "Not answered yet: no session could be started for this "
    "conversation. Your message is kept and goes to its next session — "
    "send another message here, or open the conversation at a terminal."
)
ENDED = (
    "Not answered yet: this conversation's session ended before it could "
    "answer. Your message is kept and goes to its next session — send "
    "another message here, or open the conversation at a terminal."
)

COMMANDS = [
    {"command": "stop", "description": "stop the running turn"},
    {"command": "new", "description": "a new conversation"},
    {"command": "watch", "description": "mirror the terminal here"},
    {"command": "status", "description": "what is running"},
    {"command": "model", "description": "the model in use"},
    {"command": "mode", "description": "the approval mode"},
    {"command": "compact", "description": "compact the conversation"},
    {
        "command": "repo",
        "description": "the folder this conversation works in",
    },
    {"command": "help", "description": "what the phone can do"},
]

_PHOTO = (".png", ".jpg", ".jpeg", ".webp", ".gif")

KEYBOARD_SAID = (
    "the keyboard here is updated: ⌂ Repos chooses the folder a "
    "conversation works in."
)


class AlreadyRunning(RuntimeError):
    """Another daemon holds the poll lock; `pid` is who."""

    def __init__(self, pid: int):
        super().__init__(f"a phone daemon is already running (pid {pid})")
        self.pid = pid


class TopicGone(Exception):
    """Telegram says the topic a send named is not there any more."""


def _gone(r: Result) -> bool:
    return (
        not r.ok
        and r.kind == "bad_request"
        and GONE in (r.description or "").lower()
    )


def _ok() -> Result:
    return Result(ok=True)


# -- the parts --------------------------------------------------------------


class Lane:
    """One chat's sends, in order, on a thread of its own that waits on its
    queue and nothing else."""

    def __init__(self, name: str):
        self._q: _queue.Queue = _queue.Queue()
        self._thread = threading.Thread(
            target=self._run, name=f"tg-lane-{name}", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            fn, fut = item
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn())
            except BaseException as e:  # noqa: BLE001
                log.exception("a send failed")
                fut.set_exception(e)

    def submit(self, fn) -> concurrent.futures.Future:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        if threading.current_thread() is self._thread:
            try:
                fut.set_result(fn())
            except BaseException as e:  # noqa: BLE001
                fut.set_exception(e)
            return fut
        self._q.put((fn, fut))
        return fut

    def call(self, fn, timeout: float = LANE_WAIT):
        return self.submit(fn).result(timeout)

    def drain(self, timeout: float) -> None:
        """Wait up to `timeout` for what was queued before this."""
        try:
            self.submit(lambda: None).result(timeout)
        except concurrent.futures.TimeoutError:
            pass

    def close(self, timeout: float = 0.0) -> None:
        """Cancel what has not started, let what is running end, and wait up to
        `timeout` for the thread."""
        while True:
            try:
                item = self._q.get_nowait()
            except _queue.Empty:
                break
            if item is not None:
                item[1].cancel()
        self._q.put(None)
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout)


class Client:
    """One connection."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.reader = proto.Reader()
        self.out = bytearray()
        self.lock = threading.Lock()
        self.events = selectors.EVENT_READ
        self.role = ""
        self.pid = 0
        self.conv: dict = {}
        self.uuid = ""  # the conversation this connection holds the lease of
        self.live: Live | None = None
        self.closed = False
        self.overflowed = False
        self.moved_off = ""

    def __repr__(self) -> str:
        return f"<client {self.role or '?'} pid={self.pid} {self.uuid[:8]}>"


@dataclass
class Live:
    """A turn the phone is shown live: its counts, its draft and pace."""

    n: int
    from_phone: bool
    thread: int | None
    turn: live.Turn
    draft: int
    pace: live.Pace = field(default_factory=live.Pace)
    open: bool = True


@dataclass
class Headless:
    """A session the daemon started for a conversation with no owner."""

    uuid: str
    folder: str
    title: str
    token: str
    proc: object = None
    client: Client | None = None
    started: float = 0.0
    moved: bool = False


@dataclass
class Delivery:
    """A message from the phone handed to a conversation and not yet taken by a
    session (`took`)."""

    key: int  # the update's id; below zero for one no update carries
    uuid: str
    msg: dict
    folder: str
    title: str
    thread: int | None
    seq: int = 0
    client: Client | None = None
    held: bool = False
    tries: int = 0  # sessions started for it that ended without taking it

    def where(self) -> dict:
        return {
            "uuid": self.uuid,
            "folder": self.folder,
            "title": self.title,
            "thread": self.thread,
            "msg": self.msg,
        }


@dataclass
class Card:
    """A card on the phone that somebody is waiting on an answer to."""

    client: Client
    id: str
    kind: str
    thread: int | None = None
    mid: int | None = None
    state: dict | None = None
    tapped: bool = False


def _settings() -> dict:
    """`home` and `rich` from telegram.json as written."""
    from yvsai.store import config_io
    from yvsai.store import telegram as store

    try:
        raw = config_io.load(store.config_file())
    except Exception:  # noqa: BLE001
        raw = {}
    home = str(raw.get("home") or "").strip() or paths.home_dir()
    rich = raw.get("rich", True)
    return {"home": os.path.expanduser(home), "rich": rich is not False}


def launch_session(uuid: str, folder: str, token: str):
    """Start a headless session for `uuid` in `folder`."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("YVSAI_SESSION", "YVSAI_SCOPE")
    }
    env["YVSAI_TELEGRAM_LAUNCH"] = token
    cwd = folder if os.path.isdir(folder) else paths.home_dir()
    logf = paths.telegram_daemon_log()
    logf.parent.mkdir(parents=True, exist_ok=True)
    with open(logf, "ab") as err:
        return subprocess.Popen(
            [*paths.self_argv(), "--telegram-session", uuid],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
            start_new_session=True,
            close_fds=True,
        )


# -- the daemon -------------------------------------------------------------


class Daemon:
    def __init__(
        self,
        api,
        launcher=None,
        now=time.time,
        *,
        peer_uid=proto.peer_uid,
        sleep=None,
    ):
        self.api = api
        self.launcher = launcher or launch_session
        self.now = now
        self.peer_uid = peer_uid
        self._stopping = threading.Event()
        self._sleep = sleep or self._stopping.wait
        self.stopped = threading.Event()
        self._lock = threading.RLock()
        self._clients: list[Client] = []
        self._leases: dict[str, Client] = {}
        self._claims: dict[str, Client] = {}
        self._headless: dict[str, Headless] = {}
        self._launches: dict[str, Headless] = {}
        self._waiting: list[Headless] = []
        self._inflight: dict[int, Delivery] = {}
        self._routing: int | None = None  # the update the router is on
        self._seq = itertools.count()
        self._untracked = itertools.count(-1, -1)
        self._cards: dict[str, Card] = {}
        # thread -> (client, say id, conversation): the slot a `say`
        # with `wait` keeps for the next message there.
        self._waits: dict[int, tuple[Client, str, str]] = {}
        self._say_open: dict[tuple[int, str], bool] = {}
        self._pages: dict[tuple[int, str], int | None] = {}
        self._snaps: dict[int | None, dict] = {}
        self._cron_last: dict[str, str] = {}
        self._lanes: dict[int, Lane] = {}
        self._route_ev = threading.Event()
        self._pace_cv = threading.Condition()
        self._threads: list[threading.Thread] = []
        self._poll_lock: PollLock | None = None
        self._lock_fd: int | None = None
        self._listener: socket.socket | None = None
        self._sel: selectors.BaseSelector | None = None
        self._wake_r: socket.socket | None = None
        self._wake_w: socket.socket | None = None
        self._key = ""
        self.started_at = 0.0
        self.bot: dict = {}
        self.topics_on = False
        self.telegram = "connecting"
        self.rung = "rich"
        self.last_poll: tuple[float, float] | None = None
        self.last_error = ""
        self.conflict = False
        cfg = _settings()
        self.home = cfg["home"]
        if not cfg["rich"]:
            self.rung = "html"
        self.owner = self._read_owner()
        self.topics = topics.Map(paths.telegram_topics_file())
        self._closing = False

    @staticmethod
    def _read_owner() -> int:
        from yvsai.store import telegram as store

        try:
            return int(store.load().get("owner_chat_id") or 0)
        except (TypeError, ValueError):
            return 0

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Take the locks, make the key, listen, and start the threads."""
        lock = PollLock()
        if not lock.acquire():
            raise AlreadyRunning(lock.holder_pid())
        self._poll_lock = lock
        dl = paths.telegram_daemon_lock()
        dl.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dl, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            lock.release()
            raise AlreadyRunning(lock.holder_pid()) from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._lock_fd = fd
        self._key = proto.make_key()
        self._listen()
        self.started_at = self.now()
        for name, fn in (
            ("tg-socket", self._serve),
            ("tg-poll", self._poll_loop),
            ("tg-route", self._route_loop),
            ("tg-pace", self._pacer),
        ):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        self._route_ev.set()  # anything written down before a crash

    def _listen(self) -> None:
        path = paths.telegram_socket()
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        sock.listen(16)
        sock.setblocking(False)
        self._listener = sock
        self._sel = selectors.DefaultSelector()
        self._wake_r, self._wake_w = socket.socketpair()
        self._wake_r.setblocking(False)
        self._wake_w.setblocking(False)
        self._sel.register(sock, selectors.EVENT_READ, "listen")
        self._sel.register(self._wake_r, selectors.EVENT_READ, "wake")

    def serve_forever(self) -> None:
        self.stopped.wait()

    def stop(self, timeout: float = 10.0) -> None:
        """End every thread, release the locks and take the socket away."""
        if self._stopping.is_set():
            self.stopped.wait(timeout)
            return
        self._stopping.set()
        self.api.abort()
        self._route_ev.set()
        with self._pace_cv:
            self._pace_cv.notify_all()
        self._wake()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout)
        for lane in list(self._lanes.values()):
            lane.close(DRAIN_S)
        with self._lock:
            for c in list(self._clients):
                self._drop(c)
        for s in (self._listener, self._wake_r, self._wake_w):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        try:
            paths.telegram_socket().unlink()
        except FileNotFoundError:
            pass
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None
        if self._poll_lock is not None:
            self._poll_lock.release()
        self.api.close()
        self.stopped.set()

    def shutdown(self) -> None:
        """`shutdown` from a terminal: what is queued goes, every client is
        told the bridge is off, a headless session is asked to save and given
        `YIELD_S`, then everything stops."""
        self._closing = True
        for lane in list(self._lanes.values()):
            lane.drain(DRAIN_S)
        with self._lock:
            clients = list(self._clients)
            procs = [h.proc for h in self._headless.values() if h.proc]
        for c in clients:
            self.send(c, {"t": "bridge_off"})
            if c.role == "headless":
                self.send(c, {"t": "yield"})
        end = time.monotonic() + YIELD_S
        for p in procs:
            try:
                p.wait(max(0.0, end - time.monotonic()))
            except Exception:  # noqa: BLE001
                pass
        self.stop()

    # -- the socket ----------------------------------------------------------

    def _wake(self) -> None:
        if self._wake_w is not None:
            try:
                self._wake_w.send(b"\0")
            except OSError:
                pass

    def send(self, c: Client, msg: dict) -> None:
        """Queue `msg` for `c`; the socket thread writes it."""
        if c.closed:
            return
        data = proto.encode(msg)
        with c.lock:
            if c.overflowed:
                return
            if len(c.out) + len(data) > OUT_MAX:
                c.overflowed = True
                c.out.clear()
            else:
                c.out += data
        if c.overflowed:
            log.warning("%r has not read %d bytes; dropping it", c, OUT_MAX)
        self._wake()

    def _serve(self) -> None:
        sel = self._sel
        while not self._stopping.is_set():
            try:
                ready = sel.select()
            except (OSError, ValueError):
                return
            for key, ev in ready:
                if key.data == "listen":
                    self._accept()
                elif key.data == "wake":
                    try:
                        while self._wake_r.recv(4096):
                            pass
                    except OSError:
                        pass
                else:
                    c = key.data
                    if ev & selectors.EVENT_READ:
                        self._read(c)
                    if ev & selectors.EVENT_WRITE and not c.closed:
                        self._flush(c)
            with self._lock:
                clients = list(self._clients)
            for c in clients:
                if c.closed:
                    continue
                if c.overflowed:
                    self._close(c)
                    continue
                if c.out:
                    self._flush(c)
                want = selectors.EVENT_READ
                if c.out:
                    want |= selectors.EVENT_WRITE
                if want != c.events and not c.closed:
                    c.events = want
                    try:
                        sel.modify(c.sock, want, c)
                    except (KeyError, ValueError, OSError):
                        pass

    def _accept(self) -> None:
        try:
            sock, _ = self._listener.accept()
        except OSError:
            return
        uid = self.peer_uid(sock)
        if uid != os.getuid():
            self._refuse_raw(sock, "this socket answers its own user only")
            return
        sock.setblocking(False)
        c = Client(sock)
        with self._lock:
            self._clients.append(c)
        self._sel.register(sock, selectors.EVENT_READ, c)

    @staticmethod
    def _refuse_raw(sock: socket.socket, why: str) -> None:
        try:
            sock.setblocking(True)
            sock.settimeout(1.0)
            sock.sendall(proto.encode({"t": "refused", "why": why}))
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _refuse(self, c: Client, why: str) -> None:
        with c.lock:
            data = bytes(c.out) + proto.encode({"t": "refused", "why": why})
            c.out.clear()
        try:
            c.sock.setblocking(True)
            c.sock.settimeout(1.0)
            c.sock.sendall(data)
        except OSError:
            pass
        self._close(c)

    def _flush(self, c: Client) -> None:
        with c.lock:
            if not c.out:
                return
            try:
                n = c.sock.send(c.out)
            except BlockingIOError:
                return
            except OSError:
                n = -1
            if n >= 0:
                del c.out[:n]
        if n < 0:
            self._close(c)

    def _read(self, c: Client) -> None:
        try:
            data = c.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._close(c)
            return
        try:
            msgs = c.reader.feed(data)
        except proto.ProtoError as e:
            self._refuse(c, str(e))
            return
        for msg in msgs:
            if c.closed:
                return
            try:
                self._incoming(c, msg)
            except Exception:  # noqa: BLE001
                log.exception("handling %s", msg.get("t"))

    def _close(self, c: Client) -> None:
        with self._lock:
            if c.closed:
                return
            self._drop(c)

    def _drop(self, c: Client) -> None:
        c.closed = True
        try:
            self._sel.unregister(c.sock)
        except (KeyError, ValueError, OSError, AttributeError):
            pass
        try:
            c.sock.close()
        except OSError:
            pass
        if c in self._clients:
            self._clients.remove(c)
        back = [d for d in self._inflight.values() if d.client is c]
        for d in back:
            d.client = None
        for uuid, h in list(self._headless.items()):
            if h.client is c:
                # Its session is going: a message for the
                # conversation now starts another rather than
                # waiting for this one.
                del self._headless[uuid]
        self._release(c)
        if c.live is not None:
            c.live.open = False
            c.live = None
        for token, card in list(self._cards.items()):
            if card.client is c:
                del self._cards[token]
        for thread, slot in list(self._waits.items()):
            if slot[0] is c:
                del self._waits[thread]
        for key in [k for k in self._say_open if k[0] == id(c)]:
            del self._say_open[key]
        back = [d for d in back if d.client is None]
        if c.moved_off:
            mine = {id(d) for d in back}
            back += [d for d in self._kept(c.moved_off) if id(d) not in mine]
            for d in back:
                if d.uuid == c.moved_off:
                    d.held, d.tries = False, 0
        self._rehome(back)

    # -- what a client says ------------------------------------------------

    def _incoming(self, c: Client, msg: dict) -> None:
        if not c.role:
            self._hello(c, msg)
            return
        why = proto.check(msg, proto.IN)
        if why:
            log.warning("from %r: %s", c, why)
            if msg.get("t") in ("say", "file", "card", "cron") and "id" in msg:
                self.send(
                    c, {"t": "said", "id": msg["id"], "ok": False, "why": why}
                )
            return
        handler = self.VERBS.get(msg["t"])
        if handler is not None:
            handler(self, c, msg)

    def _hello(self, c: Client, msg: dict) -> None:
        why = proto.check(msg, proto.IN)
        if why is None and msg.get("t") != "hello":
            why = "the first line must be hello"
        if why is None and msg.get("v") != proto.PROTO:
            why = (
                f"protocol {msg.get('v')!r}; this daemon speaks {proto.PROTO}"
            )
        if why is None and not hmac.compare_digest(
            str(msg.get("key") or ""), self._key
        ):
            why = "the key does not match"
        if why:
            self._refuse(c, why)
            return
        c.role = msg["role"]
        c.pid = int(msg.get("pid") or 0)
        c.conv = dict(msg.get("conv") or {})
        lease, waiting = False, False
        # The welcome is queued under the lock that grants the lease.
        with self._lock:
            if c.role == "headless":
                h = self._launches.get(str(msg.get("launch") or ""))
                if h is not None:
                    h.client = c
                    # The launch decided the conversation,
                    # whatever the hello names.
                    c.conv["uuid"] = h.uuid
                    if h.moved:
                        c.moved_off = h.uuid
                    elif self._leases.get(h.uuid) is None:
                        self._lease(c, h.uuid)
                        lease = True
            elif c.role == "terminal" and c.conv.get("uuid"):
                lease, waiting = self._claim(c, c.conv)
            t = self.topics.by_uuid(c.conv.get("uuid", ""))
            self.send(
                c,
                {
                    "t": "welcome",
                    "v": proto.PROTO,
                    "version": __version__,
                    "lease": lease,
                    "topic": t.thread if t else None,
                },
            )
            if waiting:
                self.send(
                    c,
                    {
                        "t": "lease",
                        "uuid": c.conv["uuid"],
                        "ok": False,
                        "waiting": True,
                    },
                )
            if c.role == "headless" and not lease:
                self.send(c, {"t": "yield"})
            if lease:
                self._give_kept(c, c.uuid)

    # -- leases --------------------------------------------------------------

    def _claim(self, c: Client, conv: dict) -> tuple[bool, bool]:
        """(got it, waiting for a headless session to yield)."""
        uuid = str(conv.get("uuid") or "")
        if not uuid:
            return False, False
        holder = self._leases.get(uuid)
        if holder is None or holder is c:
            self._lease(c, uuid)
            return True, False
        if holder.role == "headless" and c.role == "terminal":
            self._claims[uuid] = c
            self.send(holder, {"t": "yield"})
            return False, True
        return False, False

    def _lease(self, c: Client, uuid: str) -> None:
        """With the lock held."""
        if c.uuid and c.uuid != uuid:
            self._release(c)
        self._leases[uuid] = c
        c.uuid = uuid

    def _release(self, c: Client) -> None:
        uuid = c.uuid
        if not uuid or self._leases.get(uuid) is not c:
            c.uuid = ""
            return
        del self._leases[uuid]
        c.uuid = ""
        nxt = self._claims.pop(uuid, None)
        if nxt is not None and not nxt.closed:
            self._lease(nxt, uuid)
            self.send(nxt, {"t": "lease", "uuid": uuid, "ok": True})
            self._give_kept(nxt, uuid)

    def owner_of(self, uuid: str) -> Client | None:
        with self._lock:
            c = self._leases.get(uuid) if uuid else None
            return c if c is not None and not c.closed else None

    def _v_claim(self, c: Client, msg: dict) -> None:
        conv = dict(msg.get("conv") or {})
        with self._lock:
            c.conv = {**c.conv, **conv}
            ok, waiting = self._claim(c, conv)
            self.send(
                c,
                {
                    "t": "lease",
                    "uuid": str(conv.get("uuid") or ""),
                    "ok": ok,
                    "waiting": waiting,
                },
            )
            if ok:
                self._give_kept(c, c.uuid)

    def _v_release(self, c: Client, msg: dict) -> None:
        with self._lock:
            self._release(c)

    def _v_conv(self, c: Client, msg: dict) -> None:
        conv = dict(msg.get("conv") or {})
        uuid = str(conv.get("uuid") or "")
        with self._lock:
            old = dict(c.conv)
            c.conv = {**old, **conv}
            moved = uuid and uuid != c.uuid
            if moved:
                self._release(c)
                ok, waiting = self._claim(c, c.conv)
                self.send(
                    c,
                    {"t": "lease", "uuid": uuid, "ok": ok, "waiting": waiting},
                )
                if ok:
                    self._give_kept(c, c.uuid)
        t = self.topics.by_uuid(uuid or c.uuid or c.moved_off)
        if t is None:
            return
        fields = {}
        for k in ("title", "folder", "scope"):
            if c.moved_off and k != "title":
                continue
            if conv.get(k) and conv[k] != getattr(t, k):
                fields[k] = conv[k]
        if "folder" in fields:
            fields["moved_from"] = ""
        if conv.get("id") is not None:
            fields["row"] = conv.get("id")
        if fields:
            self.topics.update(t.thread, **fields)
        if "title" in fields or any(
            conv.get(k) != old.get(k) for k in HEADER_FIELDS
        ):
            self.submit(lambda: self._retitle(t.thread, c, "title" in fields))

    def _retitle(self, thread: int, c: Client, renamed: bool) -> None:
        t = self.topics.by_thread(thread)
        if t is None:
            return
        if renamed:
            self._api(
                "edit_forum_topic",
                self.owner,
                thread,
                topics.name_for(t.title, t.folder),
            )
        self.header(t, c)

    # -- handing a message over --------------------------------------------

    def hand(self, t, msg: dict) -> tuple[str, list[str]]:
        """Give `msg` to `t`'s conversation: its owner, else the session
        started for it."""
        uid = self._routing
        key = uid if uid is not None else next(self._untracked)
        msg["update"] = key
        dl = Delivery(
            key,
            t.uuid,
            msg,
            t.folder or self.home,
            t.title,
            t.thread,
            next(self._seq),
        )
        if uid is not None:
            inbox.route(uid, dl.where())
        with self._lock:
            self._inflight[key] = dl
            return self._place(dl)

    def _place(self, dl: Delivery) -> tuple[str, list[str]]:
        owner = self._leases.get(dl.uuid)
        if owner is not None and not owner.closed and not owner.moved_off:
            self._give_kept(owner, dl.uuid)
            if not owner.closed:
                return "owner", []
        return self._start(dl.uuid, dl.folder, dl.title)

    def _kept(self, uuid: str) -> list[Delivery]:
        """What waits for `uuid`'s next owner, oldest first."""
        return sorted(
            (
                d
                for d in self._inflight.values()
                if d.uuid == uuid and d.client is None
            ),
            key=lambda d: d.seq,
        )

    def _give_kept(self, c: Client, uuid: str) -> None:
        """With the lock held, once `c` has the lease of `uuid`: every message
        kept for the conversation, oldest first."""
        for d in self._kept(uuid):
            if c.closed:
                return
            d.client = c
            self.send(c, d.msg)

    def _rehome(self, back: list[Delivery]) -> None:
        """With the lock held: what a session gave back untaken."""
        if not back or self._stopping.is_set() or self._closing:
            return
        uuids = dict.fromkeys(
            d.uuid for d in sorted(back, key=lambda d: d.seq)
        )
        for uuid in uuids:
            group = [d for d in back if d.uuid == uuid and d.client is None]
            if not group:
                continue
            owner = self._leases.get(uuid)
            if owner is not None and not owner.closed and not owner.moved_off:
                self._give_kept(owner, uuid)
                if not owner.closed:
                    continue
            if all(d.held or d.tries for d in group):
                self._park(uuid, ENDED)
                continue
            for d in group:
                d.tries += 1
            state, titles = self._start(uuid, group[0].folder, group[0].title)
            if state == "waiting":
                from yvsai.core.telegram.routing import waiting

                line, thread = waiting(titles), self._thread_of(group[0])
                self.submit(lambda th=thread, ln=line: self.plain(th, ln))

    def _park(self, uuid: str, line: str) -> None:
        """With the lock held: what is kept for `uuid` has nowhere to go until
        the conversation has an owner again."""
        kept = self._kept(uuid)
        if not kept or self._stopping.is_set() or self._closing:
            return
        thread = self._thread_of(kept[-1])
        self.submit(lambda: self.plain(thread, line))

    def _thread_of(self, d: Delivery):
        t = self.topics.by_uuid(d.uuid)
        return t.thread if t is not None else d.thread

    def _rehand(self, uid: int, where: dict) -> None:
        msg = dict(where.get("msg") or {})
        msg["update"] = uid
        sent_at = msg.get("sent_at")
        if isinstance(sent_at, (int, float)) and self.now() - sent_at > LATE_S:
            msg["late"] = True
        dl = Delivery(
            uid,
            str(where.get("uuid") or ""),
            msg,
            str(where.get("folder") or self.home),
            str(where.get("title") or ""),
            where.get("thread"),
            next(self._seq),
        )
        if not dl.uuid:
            raise ValueError("a routed entry names no conversation")
        with self._lock:
            self._inflight[uid] = dl
            self._place(dl)

    def _v_took(self, c: Client, msg: dict) -> None:
        """The session has the message: its entry leaves the queue."""
        key = msg.get("update")
        with self._lock:
            d = self._inflight.get(key) if isinstance(key, int) else None
            if d is None or d.client is not c:
                return
            del self._inflight[key]
        if key >= 0:
            inbox.done(key)

    def _v_held(self, c: Client, msg: dict) -> None:
        """The session has the message and cannot answer it yet (no model, a
        conversation it cannot open)."""
        key = msg.get("update")
        with self._lock:
            d = self._inflight.get(key) if isinstance(key, int) else None
            if d is not None and d.client is c:
                d.held = True

    # -- headless sessions -------------------------------------------------

    def _start(
        self, uuid: str, folder: str, title: str
    ) -> tuple[str, list[str]]:
        """With the lock held: start (or queue) a session for `uuid`; it is
        handed what is kept for the conversation when it says hello."""
        h = self._headless.get(uuid)
        if h is not None:
            return "running", []
        t = self.topics.by_uuid(uuid)
        if t is not None and t.folder:
            folder = t.folder
        h = Headless(uuid, folder or self.home, title, secrets.token_hex(8))
        self._headless[uuid] = h
        running = list(self._launches.values())
        if len(running) >= HEADLESS_MAX:
            self._waiting.append(h)
            # One with nothing to do makes room: it saves and ends,
            # and the reaper starts the next in its place.
            idle = next((x for x in running if self._idle(x)), None)
            if idle is not None:
                self.send(idle.client, {"t": "yield"})
            return "waiting", [x.title or "a session" for x in running]
        return ("started" if self._launch(h) else "failed"), []

    def _idle(self, h: Headless) -> bool:
        """One holding a message it cannot answer yet is not idle: asked to
        make room, it would end with it."""
        c = h.client
        if c is None or c.closed:
            return False
        if any(d.client is c for d in self._inflight.values()):
            return False
        return c.live is None or not c.live.open

    def _launch(self, h: Headless) -> bool:
        """With the lock held."""
        h.started = self.now()
        self._launches[h.token] = h
        try:
            h.proc = self.launcher(h.uuid, h.folder, h.token)
        except Exception:  # noqa: BLE001
            log.exception("could not start a session for %s", h.uuid)
            self._launches.pop(h.token, None)
            if self._headless.get(h.uuid) is h:
                del self._headless[h.uuid]
            self._park(h.uuid, NO_START)
            return False
        threading.Thread(
            target=self._reap, args=(h,), name="tg-reap", daemon=True
        ).start()
        return True

    def _reap(self, h: Headless) -> None:
        """A session's process ended."""
        try:
            h.proc.wait()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            self._launches.pop(h.token, None)
            ended = self._headless.get(h.uuid) is h
            if ended:
                del self._headless[h.uuid]
            if self._stopping.is_set() or self._closing:
                return
            if ended and h.client is None and h.moved:
                self._rehome(self._kept(h.uuid))
            elif ended and h.client is None:
                self._park(h.uuid, NO_START)
            while self._waiting and len(self._launches) < HEADLESS_MAX:
                nxt = self._waiting.pop(0)
                if self._headless.get(nxt.uuid) is nxt:
                    self._launch(nxt)

    # -- the lanes -----------------------------------------------------------

    def lane(self, chat: int) -> Lane:
        with self._lock:
            lane = self._lanes.get(chat)
            if lane is None:
                lane = self._lanes[chat] = Lane(str(chat))
            return lane

    def submit(self, fn) -> concurrent.futures.Future:
        return self.lane(self.owner).submit(fn)

    def call(self, fn):
        return self.lane(self.owner).call(fn)

    def _api(self, name: str, *args, **kw) -> Result:
        """One Bot API call, a flood wait sat out where it stands (this is the
        lane's own thread), up to `RETRIES` times."""
        r = Result(ok=False, kind="network", description="not sent")
        for attempt in range(RETRIES):
            if self._stopping.is_set():
                return Result(ok=False, kind="network", description="stopped")
            r = getattr(self.api, name)(*args, **kw)
            if r.kind != "retry_after" or attempt == RETRIES - 1:
                return r
            wait = min(max(r.retry_after, 0.5), BACKOFF_MAX)
            if self._stopping.wait(wait):
                return r
        return r

    # -- sending -------------------------------------------------------------

    def text_out(
        self,
        thread: int | None,
        markdown: str,
        *,
        footer: str = "",
        silent: bool = False,
        markup: dict | None = None,
    ) -> Result:
        """Send the model's Markdown to `thread` down the ladder: rich, then
        HTML on a refusal, then plain."""
        rungs = format.RUNGS[format.RUNGS.index(self.rung) :]
        last = Result(ok=False, kind="bad_request", description="nothing sent")
        text, attach = markdown, None
        for rung in rungs:
            parts, whole = format.plan(text, rung)
            parts = _with_footer(parts, footer, rung)
            if not parts:
                return _ok()
            r, sent = self._parts(thread, parts, rung, silent, markup)
            if whole is not None and sent and attach is None:
                attach = whole
            if r.ok:
                last = r
                break
            if _gone(r):
                raise TopicGone()
            if r.kind != "bad_request":
                return r
            if _method_missing(r) and rung != rungs[-1]:
                self.rung = rungs[rungs.index(rung) + 1]
            last = r
            text = format.rest(text, rung, sent)
        if attach is not None and last.ok:
            self._api(
                "send_document",
                self.owner,
                (format.FILE_NAME, attach.encode()),
                **_where(thread),
            )
        return last

    def _parts(self, thread, parts, rung, silent, markup):
        """Send `parts` in order; the last answer and how many went."""
        r = _ok()
        for i, part in enumerate(parts):
            opt = {**_where(thread)}
            if silent:
                opt["disable_notification"] = True
            if markup is not None and i == len(parts) - 1:
                opt["reply_markup"] = markup
            if rung == "rich":
                r = self._api("send_rich_message", self.owner, part, **opt)
            else:
                if rung == "html":
                    opt["parse_mode"] = "HTML"
                opt["link_preview_options"] = {"is_disabled": True}
                r = self._api("send_message", self.owner, part, **opt)
            if not r.ok:
                return r, i
        return r, len(parts)

    def in_topic(self, c: Client | None, uuid: str, send) -> Result:
        """`send(thread)` in the conversation's topic, made where there is
        none; a topic Telegram no longer has is made again, once."""
        t = self.topic_for(uuid, c)
        try:
            return send(t.thread if t else None)
        except TopicGone:
            if t is not None:
                self.topics.drop(t.thread)
            t = self.topic_for(uuid, c)
            try:
                return send(t.thread if t else None)
            except TopicGone:
                return Result(ok=False, kind="bad_request", description=GONE)

    def topic_for(self, uuid: str, c: Client | None = None, **extra):
        """The conversation's topic, made (with its header) where it has none."""
        if not self.topics_on:
            return None
        t = self.topics.by_uuid(uuid) if uuid else None
        if t is not None:
            return t
        touched = bool(extra.pop("touched", False))
        conv = dict(c.conv) if c is not None else {}
        conv.update({k: v for k, v in extra.items() if v})
        return self.make_topic(
            uuid,
            title=conv.get("title", ""),
            folder=conv.get("folder", ""),
            scope=conv.get("scope", ""),
            row=conv.get("id"),
            touched=touched,
            c=c,
        )

    def make_topic(
        self,
        uuid: str,
        *,
        title: str = "",
        folder: str = "",
        scope: str = "",
        row=None,
        name: str | None = None,
        cron_task: str = "",
        touched: bool = False,
        watch: bool = False,
        c: Client | None = None,
    ):
        r = self._api(
            "create_forum_topic",
            self.owner,
            name or topics.name_for(title, folder),
        )
        if not r.ok:
            log.warning("could not make a topic: %s", r.description)
            return None
        now = self.now()
        t = topics.Topic(
            thread=int(r.value["message_thread_id"]),
            uuid=uuid,
            row=row,
            scope=scope,
            folder=folder,
            title=title,
            watch=watch,
            touched=touched,
            cron_task=cron_task,
            made=now,
            last=now,
        )
        self.topics.add(t)
        if not cron_task:
            self.header(t, c)
        return self.topics.by_thread(t.thread)

    def header(self, t, c: Client | None = None) -> None:
        """Send or edit the topic's pinned header."""
        if c is None:
            c = self.owner_of(t.uuid)
        conv = c.conv if c is not None else {}
        running = bool(c is not None and c.live is not None and c.live.open)
        md, kb = cards.header(
            t,
            str(conv.get("model") or ""),
            str(conv.get("mode") or ""),
            running,
        )
        if t.header_mid:
            self._api(
                "edit_rich_message",
                self.owner,
                t.header_mid,
                md,
                reply_markup=kb,
            )
            return
        r = self._api(
            "send_rich_message",
            self.owner,
            md,
            message_thread_id=t.thread,
            disable_notification=True,
            reply_markup=kb,
        )
        if r.ok and isinstance(r.value, dict):
            mid = r.value.get("message_id")
            self.topics.update(t.thread, header_mid=mid)
            self._api("pin_chat_message", self.owner, mid)

    def plain(self, thread: int | None, text: str, **opt) -> Result:
        """A short line of this program's own, as plain text."""
        return self._api(
            "send_message", self.owner, text, **_where(thread), **opt
        )

    def _said(self, c: Client, id_, r: Result) -> None:
        msg = {"t": "said", "id": id_, "ok": bool(r.ok)}
        if not r.ok:
            msg["why"] = r.description or r.kind or "not sent"
        self.send(c, msg)

    # -- the verbs that send ---------------------------------------------

    def reachable(self, c: Client, msg: dict) -> bool:
        """The phone hears from a conversation only where the user reached for
        it from there, asked to watch it, or is away."""
        if c.role == "headless" or msg.get("away"):
            return True
        t = self.topics.by_uuid(c.uuid or c.conv.get("uuid", ""))
        if t is not None and (t.touched or t.watch):
            return True
        lv = c.live
        return bool(lv is not None and lv.open and lv.from_phone)

    def _refused_send(self, c: Client, msg: dict) -> bool:
        why = ""
        if not self.owner:
            why = NOT_PAIRED
        elif not self.reachable(c, msg):
            why = NOT_REACHABLE
        if why:
            self.send(
                c, {"t": "said", "id": msg["id"], "ok": False, "why": why}
            )
        return bool(why)

    def _v_say(self, c: Client, msg: dict) -> None:
        if self._refused_send(c, msg):
            return
        uuid = c.uuid or c.conv.get("uuid", "")
        key = (id(c), str(msg["id"]))
        wait = bool(msg.get("wait"))
        if wait:
            with self._lock:
                self._say_open[key] = False

        def job():
            r = self.in_topic(
                c, uuid, lambda th: self.text_out(th, msg["text"])
            )
            t = self.topics.by_uuid(uuid) if r.ok and wait else None
            with self._lock:
                closed = self._say_open.pop(key, False)
                if t is not None and not closed:
                    self._waits[t.thread] = (c, msg["id"], uuid)
            self._said(c, msg["id"], r)

        self.submit(job)

    def _v_say_close(self, c: Client, msg: dict) -> None:
        """The session's wait for a reply is over."""
        rid = str(msg["id"])
        with self._lock:
            for thread, slot in list(self._waits.items()):
                if slot[0] is c and slot[1] == rid:
                    del self._waits[thread]
            if (id(c), rid) in self._say_open:
                self._say_open[(id(c), rid)] = True

    def _v_file(self, c: Client, msg: dict) -> None:
        if self._refused_send(c, msg):
            return
        path = str(msg["path"])
        try:
            size = os.stat(path).st_size
        except OSError as e:
            self._said(c, msg["id"], Result(ok=False, description=str(e)))
            return
        if size > FILE_MAX:
            self._said(
                c,
                msg["id"],
                Result(ok=False, description="the file is over 50 MB"),
            )
            return
        uuid = c.uuid or c.conv.get("uuid", "")
        photo = path.lower().endswith(_PHOTO)
        caption = str(msg.get("caption") or "")[:1024] or None

        def send(th):
            # `method`, not `name`: a `name = "…"` line is how a
            # tool is declared, and test_harness_coverage read this
            # as one.
            method = "send_photo" if photo else "send_document"
            r = self._api(
                method, self.owner, path, caption=caption, **_where(th)
            )
            if _gone(r):
                raise TopicGone()
            return r

        self.submit(
            lambda: self._said(c, msg["id"], self.in_topic(c, uuid, send))
        )

    def _v_card(self, c: Client, msg: dict) -> None:
        if self._refused_send(c, msg):
            return
        silent = float(msg.get("idle", 1e9) or 0) < SILENT_IDLE
        token = secrets.token_hex(6)
        markup, html = None, False
        state = None
        if msg["kind"] == "question":
            from yvsai.core import ask
            from yvsai.core.telegram import ui

            qs = [ask.normalise(q) for q in (msg.get("questions") or [])]
            bad = next((q for q in qs if isinstance(q, str)), None)
            if bad or not qs:
                self._said(
                    c,
                    msg["id"],
                    Result(ok=False, description=bad or "no questions"),
                )
                return
            state = {
                "qs": qs,
                "ans": [None] * len(qs),
                "idx": 0,
                "token": token,
            }
            text, markup = ui.ask_card(state)
            html = True
        elif msg.get("line"):
            text = cards.literal(msg["line"])
            token = ""
        else:
            try:
                text, markup = cards.approval(
                    str(msg.get("command") or ""),
                    str(msg.get("description") or ""),
                    str(msg.get("asker") or ""),
                    list(msg.get("buttons") or cards.CHOICES),
                    token,
                    at=self.now(),
                )
            except ValueError as e:
                self._said(c, msg["id"], Result(ok=False, description=str(e)))
                return
            if not cards.fits(text):
                self._said(
                    c,
                    msg["id"],
                    Result(ok=False, description="too long for one message"),
                )
                return
        uuid = c.uuid or c.conv.get("uuid", "")

        def send(th):
            opt = {**_where(th), "reply_markup": markup}
            if silent:
                opt["disable_notification"] = True
            # Kept before it is sent: the card is on the phone, and can be
            # tapped, before Telegram's reply to this call is back. What draws
            # on it is a later job of this lane, so it finds `mid` set.
            card = Card(c, str(msg["id"]), msg["kind"], th, None, state)
            if token:
                with self._lock:
                    self._cards[token] = card
            r = None
            try:
                if html:
                    r = self._api(
                        "send_message",
                        self.owner,
                        text,
                        parse_mode="HTML",
                        **opt,
                    )
                else:
                    r = self._api("send_rich_message", self.owner, text, **opt)
            finally:
                if r is not None and r.ok:
                    card.mid = (r.value or {}).get("message_id")
                else:
                    self.take_card(token)
            if _gone(r):
                raise TopicGone()
            return r

        self.submit(
            lambda: self._said(c, msg["id"], self.in_topic(c, uuid, send))
        )

    def _v_card_close(self, c: Client, msg: dict) -> None:
        with self._lock:
            token = next(
                (
                    k
                    for k, v in self._cards.items()
                    if v.client is c and v.id == str(msg["id"])
                ),
                None,
            )
            card = self._cards.pop(token, None) if token else None
        if card is not None:
            at = self.now()
            self.submit(
                lambda: self.close_card(
                    card, str(msg["choice"]), str(msg["by"]), at
                )
            )

    def close_card(self, card: Card, choice: str, by: str, at: float) -> None:
        """Turn a card into its record: the buttons go, and with them any way
        to answer it again."""
        if card.mid is None:
            return
        if card.kind == "question" and card.state is not None:
            from yvsai.core.telegram import ui

            self._api(
                "edit_message_text",
                self.owner,
                card.mid,
                ui.ask_summary(card.state),
                parse_mode="HTML",
            )
            return
        self._api(
            "edit_message_text",
            self.owner,
            card.mid,
            cards.record(choice, by, at),
        )

    def take_card(self, token: str) -> Card | None:
        with self._lock:
            return self._cards.pop(token, None)

    def tap_card(self, token: str) -> Card | None:
        """An approval's tap, taken once."""
        with self._lock:
            card = self._cards.get(token)
            if card is None or card.tapped:
                return None
            card.tapped = True
            return card

    def card(self, token: str) -> Card | None:
        with self._lock:
            return self._cards.get(token)

    def take_wait(self, thread: int) -> tuple[Client, str] | None:
        """One that let it go, or moved to another, waits on nothing there."""
        with self._lock:
            got = self._waits.pop(thread, None)
        if got is None:
            return None
        c, id_, uuid = got
        t = self.topics.by_thread(thread)
        if c.closed or t is None or t.uuid != uuid:
            return None
        if self.owner_of(uuid) is not c:
            return None
        return c, id_

    def _v_watch(self, c: Client, msg: dict) -> None:
        on = bool(msg["on"])
        uuid = c.uuid or c.conv.get("uuid", "")
        if not uuid or not self.owner:
            return

        def job():
            t = self.topics.by_uuid(uuid)
            if t is None and on:
                t = self.topic_for(uuid, c)
            if t is None:
                return
            t = self.topics.update(t.thread, watch=on)
            self.header(t, c)

        self.submit(job)

    def _v_page(self, c: Client, msg: dict) -> None:
        from yvsai.core.telegram import ui

        name = str(msg["name"])
        with self._lock:
            thread = self._pages.pop((id(c), name), None)
        snap = msg.get("snap") if isinstance(msg.get("snap"), dict) else {}
        if thread is None:
            t = self.topics.by_uuid(c.uuid)
            thread = t.thread if t else None
        self._snaps[thread] = snap
        text, kb = ui.render(name, snap)
        self.submit(lambda: self.page_out(thread, text, kb))

    def page_out(self, thread, text: str, kb) -> Result:
        return self._api(
            "send_message",
            self.owner,
            text,
            parse_mode="HTML",
            reply_markup=kb,
            link_preview_options={"is_disabled": True},
            **_where(thread),
        )

    def want_page(self, c: Client, name: str, thread) -> None:
        with self._lock:
            self._pages[(id(c), name)] = thread
        self.send(c, {"t": "want_page", "name": name})

    def last_snap(self, thread) -> dict:
        """The last page snapshot a session sent for this topic, or none."""
        return dict(self._snaps.get(thread) or {})

    def own_snap(self, page: str, thread) -> dict:
        """What the daemon's own pages say: every open conversation for
        Terminals, the topic's watch for Mode."""
        if page == "terminals":
            return {
                "conversations": self.conversations(),
                "bot": str(self.bot.get("username") or ""),
            }
        if page == "mode":
            t = self.topics.by_thread(int(thread)) if thread else None
            return {"watch": bool(t is not None and t.watch)}
        if page == "repos":
            t = self.topics.by_thread(int(thread)) if thread else None
            return {
                "folders": self.repo_folders(self.near(thread)),
                "now": (t.folder or self.home) if t is not None else "",
            }
        return {}

    def near(self, thread) -> str:
        """The folder the Repos page lists the neighbours of: the topic's, or
        in the main view the one the phone last worked in."""
        t = self.topics.by_thread(int(thread)) if thread else None
        if t is not None:
            return t.folder or self.home
        last = max(self.topics.all(), key=lambda x: x.last or 0, default=None)
        return (last.folder or self.home) if last is not None else self.home

    def repo_folders(self, near: str = "") -> list[str]:
        """The folders the Repos page offers, at most `ui.REPOS_SHOWN`."""
        from yvsai.core import trust
        from yvsai.core.telegram import ui

        with self._lock:
            open_ = [
                str(c.conv.get("folder") or "")
                for c in self._leases.values()
                if c.role == "terminal" and not c.closed
            ]
        tops = sorted(self.topics.all(), key=lambda x: -(x.last or 0))
        try:
            kept = trust.folders()
        except Exception:  # noqa: BLE001
            kept = []
        near_kids: list[str] = []
        parent = os.path.dirname(near.rstrip("/")) if near else ""
        if parent:
            try:
                with os.scandir(parent) as it:
                    near_kids = sorted(
                        e.path
                        for e in it
                        if not e.name.startswith(".")
                        and e.is_dir(follow_symlinks=True)
                    )
            except OSError:
                near_kids = []
        out: list[str] = []
        seen: set[str] = set()
        for f in [
            self.home,
            *open_,
            *(t.folder for t in tops),
            *kept,
            *near_kids,
        ]:
            if not f or not os.path.isabs(f):
                continue
            f = os.path.normpath(f)
            if f in seen or not os.path.isdir(f):
                continue
            seen.add(f)
            out.append(f)
            if len(out) >= ui.REPOS_SHOWN:
                break
        return out

    def move(self, thread, folder: str) -> str:
        """Point `thread`'s conversation at `folder` ("moved" | "same" |
        "terminal" | "gone")."""
        with self._lock:
            t = self.topics.by_thread(int(thread))
            if t is None:
                return "gone"
            old = t.folder or self.home
            if os.path.realpath(old) == os.path.realpath(folder):
                return "same"
            owner = self._leases.get(t.uuid)
            if owner is not None and not owner.closed:
                if owner.role == "terminal":
                    return "terminal"
            frm = t.moved_from or old
            if os.path.realpath(frm) == os.path.realpath(folder):
                frm = ""
            self.topics.update(t.thread, folder=folder, moved_from=frm)
            h = self._headless.get(t.uuid)
            if h is not None:
                if any(x is h for x in self._waiting):
                    h.folder = folder
                else:
                    h.moved = True
                    c = h.client
                    if c is not None and not c.closed:
                        c.moved_off = t.uuid
                        self.send(c, {"t": "yield"})
            elif owner is not None and not owner.closed:
                owner.moved_off = t.uuid
                self.send(owner, {"t": "yield"})
            return "moved"

    def conversations(self) -> list[dict]:
        """Every conversation a connection holds, with its topic if it has one:
        the Terminals page's rows."""
        with self._lock:
            held = [
                (u, c) for u, c in self._leases.items() if u and not c.closed
            ]
        out = []
        for uuid, c in held:
            t = self.topics.by_uuid(uuid)
            out.append(
                {
                    "uuid": uuid,
                    "title": str(c.conv.get("title") or ""),
                    "folder": str(c.conv.get("folder") or ""),
                    "running": bool(c.live is not None and c.live.open),
                    "thread": t.thread
                    if t is not None and t.touched
                    else None,
                }
            )
        return out

    def question_on(self, thread) -> tuple[str, Card] | None:
        """A question card in this topic waiting on a written answer: the one
        whose current question is a text one."""
        with self._lock:
            for token, card in self._cards.items():
                st = card.state
                if card.thread != thread or st is None:
                    continue
                if st["qs"][st["idx"]].kind == "text":
                    return token, card
        return None

    def _v_cron(self, c: Client, msg: dict) -> None:
        if not self.owner:
            self._said(c, msg["id"], Result(ok=False, description=NOT_PAIRED))
            return
        task = str(msg["task"])
        text = str(msg["text"])
        self._cron_last[task] = text
        lines = [f"⏱ **{cards.literal(task)}**"]
        if msg.get("verdict"):
            lines.append(cards.literal(msg["verdict"]))
        if msg.get("folder"):
            lines.append(cards.literal(msg["folder"]))
        md = "\n\n".join(["  \n".join(lines), format.untrusted(text)])

        def job():
            t = self.topics.by_cron(task)
            if t is None:
                t = self.make_topic(
                    "",
                    folder=str(msg.get("folder") or ""),
                    title=f"⏱ {task}",
                    name=topics.name_for(f"⏱ {task}", ""),
                    cron_task=task,
                )
            try:
                r = self.text_out(t.thread if t else None, md)
            except TopicGone:
                if t is not None:
                    self.topics.drop(t.thread)
                r = Result(ok=False, kind="bad_request", description=GONE)
            self._said(c, msg["id"], r)

        self.submit(job)

    def cron_last(self, task: str) -> str:
        return self._cron_last.get(task, "")

    def _v_pairing(self, c: Client, msg: dict) -> None:
        from yvsai.core import telegram as tg

        def job():
            if not self.bot:
                r = self.api.get_me()
                if r.ok:
                    self.bot = r.value
            name = str(self.bot.get("username") or "")
            if not name:
                self.send(
                    c,
                    {
                        "t": "pairing",
                        "id": msg["id"],
                        "link": "",
                        "why": OFFLINE,
                    },
                )
                return
            secret = tg.open_pairing()
            self.send(
                c,
                {
                    "t": "pairing",
                    "id": msg["id"],
                    "link": tg.deep_link(name, secret),
                    "expires": self.now() + 600,
                },
            )

        self.submit(job)

    def paired(self, chat: int) -> None:
        self.owner = int(chat)
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            self.send(c, {"t": "paired", "chat": int(chat)})

    def _v_status(self, c: Client, msg: dict) -> None:
        self.send(c, {"t": "status", "id": msg["id"], **self.status()})

    def _v_ping(self, c: Client, msg: dict) -> None:
        self.send(c, {"t": "pong", "id": msg["id"]})

    def _v_shutdown(self, c: Client, msg: dict) -> None:
        if c.role != "terminal":
            return
        if not self._closing:
            self._closing = True
            threading.Thread(
                target=self.shutdown, name="tg-shutdown", daemon=True
            ).start()

    def status(self) -> dict:
        now = self.now()
        with self._lock:
            headless = len(self._headless)
            clients = len(self._clients)
        out = {
            "pid": os.getpid(),
            "uptime": round(now - self.started_at, 1),
            "telegram": self.telegram,
            "last_error": self.last_error,
            "conflict": self.conflict,
            "topics": len(self.topics.all()),
            "topics_on": self.topics_on,
            "queued": len(inbox.pending()),
            "failed": len(inbox.failed_ids()),
            "headless": headless,
            "clients": clients,
            "rung": self.rung,
            "paired": bool(self.owner),
            "bot": str(self.bot.get("username") or ""),
        }
        if self.last_poll is not None:
            out["last_poll_age"] = round(now - self.last_poll[0], 1)
            out["last_poll_ms"] = round(self.last_poll[1])
        return out

    # -- turns and the live line --------------------------------------------

    def _v_turn(self, c: Client, msg: dict) -> None:
        if msg["phase"] == "start":
            self._turn_start(c, msg)
        else:
            self._turn_end(c, msg)

    def _turn_start(self, c: Client, msg: dict) -> None:
        uuid = c.uuid or c.conv.get("uuid", "")
        t = self.topics.by_uuid(uuid)
        from_phone = bool(msg.get("from_phone"))
        watched = bool(t is not None and t.watch)
        if not self.owner or not (from_phone or watched):
            return
        lv = Live(
            n=int(msg["turn"]),
            from_phone=from_phone,
            thread=t.thread if t else None,
            turn=live.Turn(self.now()),
            draft=secrets.randbelow(2**31 - 1) + 1,
        )
        with self._pace_cv:
            if c.live is not None:
                c.live.open = False
            c.live = lv
            self._pace_cv.notify_all()
        typed = str(msg.get("typed") or "")

        def job():
            th = self.topics.by_uuid(uuid)
            if th is not None:
                lv.thread = th.thread
                self.header(th, c)
            if typed and watched and not from_phone:
                md = f"_typed at the terminal_\n\n{cards.literal(typed)}"
                try:
                    self.text_out(lv.thread, md, silent=True)
                except TopicGone:
                    pass

        self.submit(job)

    def _turn_end(self, c: Client, msg: dict) -> None:
        with self._pace_cv:
            lv = c.live
            if lv is None or lv.n != int(msg["turn"]):
                return
            lv.open = False
            c.live = None
        now = self.now()
        answer = str(
            (msg.get("fallback") if lv.from_phone else msg.get("final")) or ""
        )
        footer = lv.turn.footer(now)
        uuid = c.uuid or c.conv.get("uuid", "")

        def job():
            self.in_topic(
                c, uuid, lambda th: self.text_out(th, answer, footer=footer)
            )
            t = self.topics.by_uuid(uuid)
            if t is not None:
                self.header(t, c)

        self.submit(job)

    def _v_progress(self, c: Client, msg: dict) -> None:
        lv = c.live
        if lv is None or not lv.open or lv.n != int(msg["turn"]):
            return
        ev = msg["ev"]
        if ev == "call":
            lv.turn.on_call(
                str(msg.get("doing") or ""),
                msg.get("kind"),
                str(msg.get("tool") or ""),
            )
        elif ev == "land":
            lv.turn.on_land(bool(msg.get("ok", True)), bool(msg.get("denied")))
        elif ev == "think":
            lv.turn.on_think()

    def live_turn(self, draft: int) -> Client | None:
        with self._lock:
            for c in self._clients:
                if (
                    c.live is not None
                    and c.live.open
                    and c.live.draft == draft
                ):
                    return c
        return None

    def _pacer(self) -> None:
        while not self._stopping.is_set():
            with self._pace_cv:
                while not self._stopping.is_set() and not self._lives():
                    self._pace_cv.wait()
            if self._stopping.is_set():
                return
            now = self.now()
            for c, lv in self._lives():
                text = lv.turn.text(now)
                if lv.pace.due(text, now):
                    self.submit(
                        lambda c=c, lv=lv, text=text: self._draft(lv, text)
                    )
            self._stopping.wait(PACE_TICK)

    def _lives(self) -> list[tuple[Client, Live]]:
        with self._lock:
            return [
                (c, c.live)
                for c in self._clients
                if c.live is not None and c.live.open
            ]

    def _draft(self, lv: Live, text: str) -> None:
        if not lv.open:
            return
        r = self.api.send_message_draft(
            self.owner, lv.draft, text, can_stop=True, **_where(lv.thread)
        )
        if r.kind == "retry_after":
            lv.pace.backoff(r.retry_after)

    # -- the poller and the router ----------------------------------------

    def _connect(self) -> bool:
        """Reach Telegram, backing off 1, 2, 4… up to a minute while it cannot
        be reached, then turn topics on and read back whether they are."""
        delay = 1.0
        while not self._stopping.is_set():
            r = self.api.get_me()
            if r.ok:
                self.bot = dict(r.value or {})
                break
            self.last_error = r.kind
            self.telegram = (
                "the bot token was refused"
                if r.kind == "unauthorized"
                else OFFLINE
            )
            self._sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)
        else:
            return False
        self.api.delete_webhook()
        self.api.set_my_settings(
            has_topics_enabled=True, allows_users_to_create_topics=True
        )
        me = self.api.get_me()
        if me.ok:
            self.bot = dict(me.value or {})
        self.topics_on = bool(self.bot.get("has_topics_enabled"))
        self.api.set_my_commands(COMMANDS)
        self._tidy()
        self.telegram = "ok" if self.topics_on else "topics are off"
        return True

    def _tidy(self) -> None:
        """What the bridge before this daemon left, gone: its greeting with the
        old keyboard under it (deleted where it is in this owner's chat), its
        focus file and its instance folder."""
        old = paths.telegram_old_files()
        raw = inbox.read_private(old[0])
        try:
            anchor = json.loads(raw) if raw else None
        except ValueError:
            anchor = None
        if isinstance(anchor, dict):
            chat, mid = anchor.get("chat"), anchor.get("mid")
            if (
                type(chat) is int
                and type(mid) is int
                and self.owner
                and chat == self.owner
            ):
                self.submit(lambda: self._api("delete_message", chat, mid))
        for f in old:
            try:
                if f.is_dir() and not f.is_symlink():
                    shutil.rmtree(f)
                else:
                    f.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("could not remove %s", f, exc_info=True)
        from yvsai.core.telegram import ui

        had = inbox.read_private(paths.telegram_keyboard_file())
        try:
            shown = json.loads(had) if had else None
        except ValueError:
            shown = None
        if self.owner and (
            raw is not None or (had is not None and shown != ui.NAV_ROWS)
        ):
            self.submit(
                lambda: self.plain(
                    None, KEYBOARD_SAID, reply_markup=ui.nav_keyboard()
                )
            )
        self.stamp_keyboard()

    def stamp_keyboard(self) -> None:
        """The keyboard the phone holds now is this one."""
        from yvsai.core.telegram import ui

        try:
            inbox.write_private(
                paths.telegram_keyboard_file(),
                json.dumps(ui.NAV_ROWS, ensure_ascii=False).encode(),
            )
        except OSError:
            log.warning("could not stamp the keyboard", exc_info=True)

    def _poll_loop(self) -> None:
        if not self._connect():
            return
        delay = 1.0
        while not self._stopping.is_set():
            t0 = time.monotonic()
            r = self.api.get_updates(inbox.next_offset())
            if self._stopping.is_set():
                return
            self.last_poll = (self.now(), (time.monotonic() - t0) * 1000)
            if r.ok:
                delay = 1.0
                self.telegram = "ok" if self.topics_on else "topics are off"
                got = r.value or []
                for u in got:
                    if isinstance(u, dict) and "update_id" in u:
                        inbox.put(u)
                if got:
                    self._route_ev.set()
                continue
            self.last_error = r.kind
            if r.kind == "conflict":
                self.conflict = True
            if r.kind == "network":
                self.telegram = OFFLINE
            wait = r.retry_after if r.kind == "retry_after" else delay
            delay = min(delay * 2, BACKOFF_MAX)
            self._sleep(min(wait, BACKOFF_MAX))

    def _route_loop(self) -> None:
        from yvsai.core.telegram import routing

        while not self._stopping.is_set():
            self._route_ev.wait()
            self._route_ev.clear()
            if self._stopping.is_set():
                return
            for update in inbox.pending():
                if self._stopping.is_set():
                    return
                uid = int(update["update_id"])
                with self._lock:
                    if uid in self._inflight:
                        # Handed over and not taken
                        # yet: its session, or the
                        # conversation's next, has it.
                        continue
                try:
                    where = inbox.routed(uid)
                    if where is not None:
                        self._rehand(uid, where)
                    else:
                        self._routing = uid
                        try:
                            routing.handle(self, update)
                        finally:
                            self._routing = None
                except Exception as e:  # noqa: BLE001
                    log.exception("routing update %s", uid)
                    inbox.failed(uid, repr(e))
                    continue
                with self._lock:
                    handed = uid in self._inflight
                if not handed:
                    inbox.done(uid)

    # Every inbound verb but hello, by name
    VERBS = {
        "claim": _v_claim,
        "release": _v_release,
        "conv": _v_conv,
        "turn": _v_turn,
        "progress": _v_progress,
        "say": _v_say,
        "say_close": _v_say_close,
        "file": _v_file,
        "card": _v_card,
        "card_close": _v_card_close,
        "watch": _v_watch,
        "page": _v_page,
        "cron": _v_cron,
        "pairing": _v_pairing,
        "status": _v_status,
        "shutdown": _v_shutdown,
        "ping": _v_ping,
        "took": _v_took,
        "held": _v_held,
    }


def _where(thread) -> dict:
    return {"message_thread_id": thread} if thread else {}


def _method_missing(r: Result) -> bool:
    d = (r.description or "").lower()
    return "not found" in d and "method" in d or "unknown method" in d


def _with_footer(parts: list[str], footer: str, rung: str) -> list[str]:
    """The footer on the answer's last part, or a message of its own where
    there is no answer or it does not fit."""
    if not footer:
        return parts
    if rung == "rich":
        tail = f"_{cards.literal(footer)}_"
        limit = format.RICH_MAX
    elif rung == "html":
        tail = f"<i>{cards.esc(footer)}</i>"
        limit = format.PLAIN_MAX
    else:
        tail, limit = footer, format.PLAIN_MAX
    if not parts:
        return [tail]
    joined = f"{parts[-1]}\n\n{tail}"
    if format.units(joined) <= limit:
        return [*parts[:-1], joined]
    return [*parts, tail]
