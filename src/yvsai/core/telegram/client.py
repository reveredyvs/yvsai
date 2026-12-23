"""A session's connection to the phone daemon."""

from __future__ import annotations

import queue
import secrets
import socket
import threading
import time
from collections.abc import Callable

from yvsai.core.telegram import launch, proto

RETRY_S = 60.0
MAX_LAUNCHES = 3
# Lines waiting for the writer. Past it a send is dropped.
QUEUE_MAX = 256
# How long `start` waits for the daemon's `welcome`.
WELCOME_S = 2.0

_STOP = object()


class _Waiter:
    __slots__ = ("want", "event", "msg")

    def __init__(self, want: tuple[str, ...] | None) -> None:
        self.want = want
        self.event = threading.Event()
        self.msg: dict | None = None


class Client:
    """`keep` says whether a lost daemon is still wanted; None means a loss
    ends the client (a headless session exits with its socket; a cron delivery
    is one message)."""

    def __init__(
        self,
        role: str,
        conv: dict | None,
        on_message: Callable[[dict], None],
        launch: str | None = None,
        *,
        keep: Callable[[], bool] | None = None,
    ) -> None:
        self.role = role
        self.conv = conv
        self.on_message = on_message
        self.launch_token = launch
        self.keep = keep
        self.refused: str | None = None
        self.welcome: dict | None = None
        self._sock: socket.socket | None = None
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._wlock = threading.Lock()
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._waiters: dict[str, _Waiter] = {}
        self._cards: set[str] = set()
        self._claim: dict | None = None
        self._reader = proto.Reader()
        self._reader_t: threading.Thread | None = None
        self._writer_t: threading.Thread | None = None

    # -- the connection ------------------------------------------------

    def connected(self) -> bool:
        return self._ready.is_set()

    def start(self) -> bool:
        """Connects and says hello."""
        sock, early = self._open()
        if sock is None:
            return False
        self._sock = sock
        self._ready.set()
        self._writer_t = threading.Thread(
            target=self._write, name="telegram-client-w", daemon=True
        )
        self._writer_t.start()
        self._reader_t = threading.Thread(
            target=self._read,
            args=(early,),
            name="telegram-client-r",
            daemon=True,
        )
        self._reader_t.start()
        return True

    def _open(self) -> tuple[socket.socket | None, list[dict]]:
        """A connection that has said hello and been welcomed, and what else
        arrived with the welcome; (None, []) where there is none."""
        try:
            sock = proto.connect(WELCOME_S)
        except OSError:
            return None, []
        reader = proto.Reader()
        early: list[dict] = []
        try:
            sock.settimeout(WELCOME_S)
            sock.sendall(
                proto.encode(
                    proto.hello(self.role, self.conv, self.launch_token)
                )
            )
            end = time.monotonic() + WELCOME_S
            while time.monotonic() < end:
                sock.settimeout(max(0.01, end - time.monotonic()))
                data = sock.recv(65536)
                if not data:
                    break
                msgs = reader.feed(data)
                for i, m in enumerate(msgs):
                    if m.get("t") == "refused":
                        self.refused = str(m.get("why") or "refused")
                        sock.close()
                        return None, []
                    if m.get("t") == "welcome":
                        self.welcome = m
                        self.refused = None
                        early = [m] + msgs[i + 1 :]
                        sock.settimeout(None)
                        self._reader = reader
                        return sock, early
        except (OSError, proto.ProtoError):
            pass
        sock.close()
        return None, []

    def close(self, flush: float = 0.0) -> None:
        """No `lost` is said; a card or a request still waiting is answered
        None, so nothing waits out its timeout on a client that is gone."""
        if self._closed.is_set():
            return
        w = self._writer_t
        if flush > 0 and self._ready.is_set() and w is not None:
            try:
                self._q.put(_STOP, timeout=flush)
            except queue.Full:
                pass
            if w is not threading.current_thread():
                w.join(timeout=flush)
        self._closed.set()
        self._ready.clear()
        self._shut(self._sock)
        self._drain()
        try:
            self._q.put_nowait(_STOP)
        except queue.Full:
            pass
        for t in (self._writer_t, self._reader_t):
            if t is not None and t is not threading.current_thread():
                t.join(timeout=1.0)
        self._resolve_all()

    @staticmethod
    def _shut(sock: socket.socket | None) -> None:
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    # -- sending -------------------------------------------------------

    def send(self, msg: dict) -> bool:
        """Queues `msg` for the writer and returns at once."""
        verb = msg.get("t")
        if verb == "claim":
            self._claim = dict(msg)
        elif verb == "release":
            self._claim = None
        elif verb == "conv" and isinstance(msg.get("conv"), dict):
            self.conv = msg["conv"]
            if self._claim is not None:
                self._claim = {**self._claim, "conv": msg["conv"]}
        if not self._ready.is_set():
            return False
        try:
            line = proto.encode(msg)
        except (proto.ProtoError, TypeError, ValueError):
            return False
        if verb == "card" and msg.get("id") is not None:
            with self._lock:
                self._cards.add(str(msg["id"]))
        elif verb == "card_close":
            with self._lock:
                self._cards.discard(str(msg.get("id")))
        try:
            self._q.put_nowait(line)
        except queue.Full:
            return False
        return True

    def request(
        self,
        msg: dict,
        timeout: float,
        want: tuple[str, ...] | None = None,
    ) -> dict | None:
        """Sends `msg` and waits for the message carrying its `id` back (of a
        verb in `want`, where given)."""
        msg = dict(msg)
        rid = str(msg.get("id") or secrets.token_hex(6))
        msg["id"] = rid
        w = _Waiter(tuple(want) if want else None)
        with self._lock:
            self._waiters[rid] = w
        try:
            if not self.send(msg):
                return None
            w.event.wait(timeout)
            return w.msg
        finally:
            with self._lock:
                if self._waiters.get(rid) is w:
                    del self._waiters[rid]

    def _write(self) -> None:
        while True:
            line = self._q.get()
            if line is _STOP or self._closed.is_set():
                return
            with self._wlock:
                sock = self._sock
                if not self._ready.is_set() or sock is None:
                    continue
                try:
                    sock.sendall(line)
                except OSError:
                    # The reader sees the same socket end
                    # and handles the loss; the writer only
                    # stops writing to it.
                    pass

    def _drain(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                return

    # -- receiving -----------------------------------------------------

    def _read(self, early: list[dict]) -> None:
        for m in early:
            self._dispatch(m)
        while not self._closed.is_set():
            sock = self._sock
            lost = False
            try:
                data = sock.recv(65536)
                if not data:
                    lost = True
                else:
                    for m in self._reader.feed(data):
                        self._dispatch(m)
            except (OSError, proto.ProtoError, AttributeError):
                lost = True
            if not lost:
                continue
            if self._closed.is_set():
                return
            self._lost()
            if not self._reconnect():
                return

    def _dispatch(self, msg: dict) -> None:
        if proto.check(msg, proto.OUT) is not None:
            return
        verb = msg.get("t")
        rid = msg.get("id")
        if verb == "answer" and rid is not None:
            with self._lock:
                self._cards.discard(str(rid))
        if rid is not None:
            with self._lock:
                w = self._waiters.get(str(rid))
                if w is not None and (w.want is None or verb in w.want):
                    del self._waiters[str(rid)]
                else:
                    w = None
            if w is not None:
                w.msg = msg
                w.event.set()
                return
        self._tell(msg)

    def _tell(self, msg: dict) -> None:
        try:
            self.on_message(msg)
        except Exception:  # noqa: BLE001
            pass

    def _resolve_all(self) -> None:
        """Every request waiting gets None, every card in flight an answer of
        None."""
        with self._lock:
            waiters = list(self._waiters.values())
            self._waiters.clear()
            cards = sorted(self._cards)
            self._cards.clear()
        for w in waiters:
            w.msg = None
            w.event.set()
        for cid in cards:
            self._tell({"t": "answer", "id": cid, "choice": None})

    def _lost(self) -> None:
        self._ready.clear()
        with self._wlock:
            self._shut(self._sock)
        self._drain()
        self._resolve_all()
        self._tell({"t": "lost"})

    def _wanted(self) -> bool:
        if self.keep is None or self._closed.is_set():
            return False
        try:
            return bool(self.keep())
        except Exception:  # noqa: BLE001
            return False

    def _reconnect(self) -> bool:
        """Finds the daemon again while it is wanted."""
        delay = 1.0
        last_launch: float | None = None
        failed_launches = 0
        while self._wanted():
            sock, early = self._open()
            if sock is None:
                now = time.monotonic()
                if last_launch is None or now - last_launch >= RETRY_S:
                    last_launch = now
                    if launch.ensure_running():
                        failed_launches = 0
                        continue
                    failed_launches += 1
                    if failed_launches >= MAX_LAUNCHES:
                        self._tell({"t": "gone"})
                        return False
                if self._closed.wait(min(delay, RETRY_S)):
                    return False
                delay = min(delay * 2, RETRY_S)
                continue
            with self._wlock:
                self._sock = sock
                claim = self._claim
                try:
                    if claim is not None:
                        sock.sendall(proto.encode(claim))
                except OSError:
                    self._shut(sock)
                    continue
                self._ready.set()
            for m in early:
                self._dispatch(m)
            return True
        return False
