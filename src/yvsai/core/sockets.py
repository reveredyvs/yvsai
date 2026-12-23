"""Waking a read that is blocked on a socket."""

from __future__ import annotations

import http.client
import socket as _socket
import urllib.request
from collections.abc import Callable


def opener(*handlers, on_conn: Callable[[object], None]):
    """`build_opener`, with every connection handed to `on_conn` first."""

    def factory(base):
        def make(*a, **kw):
            conn = base(*a, **kw)
            on_conn(conn)
            return conn

        return make

    class _Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(factory(http.client.HTTPConnection), req)

    class _Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(
                factory(http.client.HTTPSConnection),
                req,
                # getattr, not self._context:
                # HTTPSHandler.__init__ always sets it, and the
                # type checker cannot see that through the
                # stdlib stub.
                context=getattr(self, "_context", None),
            )

    return urllib.request.build_opener(*handlers, _Http, _Https)


# Where the socket is, on each of the objects that can be holding one
_WHERE = ("sock", "fp.raw._sock", "fp._sock", "_sock")


def wake(obj) -> bool:
    """Shut the socket `obj` is holding, so a blocked read returns."""
    for path in _WHERE:
        cur = obj
        try:
            for part in path.split("."):
                cur = getattr(cur, part)
        except Exception:  # noqa: BLE001
            continue
        if cur is None:
            continue
        try:
            cur.shutdown(_socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001
            return False
        return True
    return False
