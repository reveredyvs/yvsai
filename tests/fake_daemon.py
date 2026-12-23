"""A stand-in for the phone daemon, for the session half's tests."""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Callable

from yvsai import paths
from yvsai.core.telegram import proto


class FakeDaemon:
    """One listening socket and a thread per client."""

    def __init__(self, *, read: bool = True, welcome: bool = True):
        self.path = str(paths.telegram_socket())
        self.read = read
        self.received: list[dict] = []
        self.conns: list[socket.socket] = []
        self.answers: dict[str, Callable[[dict], list[dict]]] = {}
        if welcome:
            self.answers["hello"] = lambda m: [
                {
                    "t": "welcome",
                    "v": proto.PROTO,
                    "version": "t",
                    "lease": False,
                }
            ]
        self.answers["ping"] = lambda m: [{"t": "pong", "id": m.get("id")}]
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._listener: socket.socket | None = None

    # -- life ----------------------------------------------------------

    def start(self) -> FakeDaemon:
        run = os.path.dirname(self.path)
        os.makedirs(run, mode=0o700, exist_ok=True)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        s.listen(8)
        self._listener = s
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self) -> None:
        """Die: the listener and every connection close, as a killed daemon's
        would, and the socket file goes."""
        self._stop.set()
        if self._listener is not None:
            try:
                self._listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self._listener.close()
        for c in list(self.conns):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass

    # -- what it saw ---------------------------------------------------

    def wait_for(
        self, pred: Callable[[dict], bool], timeout: float = 3.0
    ) -> dict | None:
        """The first message received that `pred` accepts, waiting up to
        `timeout` for it to arrive."""
        end = time.monotonic() + timeout
        with self._cond:
            while True:
                for m in self.received:
                    if pred(m):
                        return m
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def verbs(self) -> list[str]:
        with self._cond:
            return [m.get("t") for m in self.received]

    def push(self, msg: dict, conn: int = -1) -> None:
        """Send `msg` to a client, the newest by default."""
        deadline = time.monotonic() + 3.0
        while not self.conns and time.monotonic() < deadline:
            time.sleep(0.01)
        self.conns[conn].sendall(proto.encode(msg))

    # -- the socket ----------------------------------------------------

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                c, _ = self._listener.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(
                target=self._serve, args=(c,), daemon=True
            ).start()

    def _serve(self, c: socket.socket) -> None:
        reader = proto.Reader()
        greeted = False
        while not self._stop.is_set():
            if greeted and not self.read:
                self._stop.wait(0.05)
                continue
            try:
                data = c.recv(65536)
            except OSError:
                return
            if not data:
                return
            for m in reader.feed(data):
                with self._cond:
                    self.received.append(m)
                    self._cond.notify_all()
                answer = self.answers.get(m.get("t"))
                for out in answer(m) if answer else ():
                    try:
                        c.sendall(proto.encode(out))
                    except OSError:
                        return
                if m.get("t") == "hello":
                    greeted = True
                    if not self.read:
                        break
