"""What is on a private screen, as text: its accessibility tree."""

from __future__ import annotations

import os
import re
import socket
import struct
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from collections.abc import Callable
from urllib.parse import unquote_to_bytes

from jeepney import (
    DBusAddress,
    HeaderFields,
    MessageType,
    Properties,
    new_method_call,
)
from jeepney.auth import BEGIN, AuthenticationError, Authenticator
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import DBusConnection, DBusConnectionBase, Proxy
from jeepney.io.common import MessageFilters
from jeepney.low_level import calc_msg_size

CAP = 200

# How deep a look goes below the registry's root.
_DEPTH = 30
# Where a flattened name is cut, and with what.
_CUT = 200
_ELLIPSIS = "…"
# A look's other bounds, each against a program on the screen that answers with
# anything at all.
_BUDGET = 5000
_LOOK_WALL = 8.0
_SLOW_RATE = 100.0
_DEAF_PROBE = 1.0
_TEXT_MAX = 400
_DISCARD = 1000
# The largest message one call will parse, set by what a parse at the cap
# COSTS.
_MESSAGE_MAX = 1 << 20
_ON_DEMAND = "manages descendants"
# How many such elements a listing names before it only counts them.
_UNLISTED_SHOWN = 3
_SHOWN_MAX = 2 * CAP
_SHOWING_RULE = ([1 << 25, 0], 1, {}, 1, [0, 0, 0, 0], 1, [], 1, False)
# The same rule turned over and how many of an element's children that do NOT
# show are looked under all the same.
_HIDDEN_RULE = ([1 << 25, 0], 3, {}, 1, [0, 0, 0, 0], 1, [], 1, False)
_HIDDEN_MAX = 4
# How much one read takes off the socket, dropped message or not.
_PIECE = 1 << 16

_REGISTRY = "org.a11y.atspi.Registry"
_ROOT = "/org/a11y/atspi/accessible/root"
_ACC = "org.a11y.atspi.Accessible"
_COMPONENT = "org.a11y.atspi.Component"
_COLLECTION = "org.a11y.atspi.Collection"
_ACTION = "org.a11y.atspi.Action"
_EDITABLE = "org.a11y.atspi.EditableText"
_BUS = "org.freedesktop.DBus"
_DBUS = (_BUS, "/org/freedesktop/DBus")
# What the bus answers for a name with no owner, or one whose owner left.
_NO_OWNER = frozenset(
    {
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "org.freedesktop.DBus.Error.NameHasNoOwner",
    }
)
# The reference AT-SPI answers for "no element here".
_NULL = "/org/a11y/atspi/null"
# Coordinates relative to the element's own window.
_WINDOW_COORDS = 1
_SCREEN_COORDS = 0

# AT-SPI's own names for its roles, indexed by `AtspiRole`, read off the
# `atspi-constants.h` that at-spi2-core 2.52.0 installs.
_ROLES = (
    "invalid",
    "accelerator label",
    "alert",
    "animation",
    "arrow",
    "calendar",
    "canvas",
    "check box",
    "check menu item",
    "color chooser",
    "column header",
    "combo box",
    "date editor",
    "desktop icon",
    "desktop frame",
    "dial",
    "dialog",
    "directory pane",
    "drawing area",
    "file chooser",
    "filler",
    "focus traversable",
    "font chooser",
    "frame",
    "glass pane",
    "html container",
    "icon",
    "image",
    "internal frame",
    "label",
    "layered pane",
    "list",
    "list item",
    "menu",
    "menu bar",
    "menu item",
    "option pane",
    "page tab",
    "page tab list",
    "panel",
    "password text",
    "popup menu",
    "progress bar",
    "push button",
    "radio button",
    "radio menu item",
    "root pane",
    "row header",
    "scroll bar",
    "scroll pane",
    "separator",
    "slider",
    "spin button",
    "split pane",
    "status bar",
    "table",
    "table cell",
    "table column header",
    "table row header",
    "tearoff menu item",
    "terminal",
    "text",
    "toggle button",
    "tool bar",
    "tool tip",
    "tree",
    "tree table",
    "unknown",
    "viewport",
    "window",
    "extended",
    "header",
    "footer",
    "paragraph",
    "ruler",
    "application",
    "autocomplete",
    "editbar",
    "embedded",
    "entry",
    "chart",
    "caption",
    "document frame",
    "heading",
    "page",
    "section",
    "redundant object",
    "form",
    "link",
    "input method window",
    "table row",
    "tree item",
    "document spreadsheet",
    "document presentation",
    "document text",
    "document web",
    "document email",
    "comment",
    "list box",
    "grouping",
    "image map",
    "notification",
    "info bar",
    "level bar",
    "title bar",
    "block quote",
    "audio",
    "video",
    "definition",
    "article",
    "landmark",
    "log",
    "marquee",
    "math",
    "rating",
    "timer",
    "static",
    "math fraction",
    "math root",
    "subscript",
    "superscript",
    "description list",
    "description term",
    "description value",
    "footnote",
    "content deletion",
    "content insertion",
    "mark",
    "suggestion",
    "push button menu",
)

_STATES = (
    "invalid",
    "active",
    "armed",
    "busy",
    "checked",
    "collapsed",
    "defunct",
    "editable",
    "enabled",
    "expandable",
    "expanded",
    "focusable",
    "focused",
    "has tooltip",
    "horizontal",
    "iconified",
    "modal",
    "multi line",
    "multiselectable",
    "opaque",
    "pressed",
    "resizable",
    "selectable",
    "selected",
    "sensitive",
    "showing",
    "single line",
    "stale",
    "transient",
    "vertical",
    "visible",
    "manages descendants",
    "indeterminate",
    "required",
    "truncated",
    "animated",
    "invalid entry",
    "supports autocompletion",
    "selectable text",
    "is default",
    "visited",
    "checkable",
    "has popup",
    "read only",
)

_ACTED = frozenset(
    {
        "push button",
        "toggle button",
        "check box",
        "radio button",
        "menu",
        "menu item",
        "check menu item",
        "radio menu item",
        "link",
        "entry",
        "text",
        "password text",
        "combo box",
        "list item",
        "page tab",
        "slider",
        "spin button",
    }
)
_NAMED = frozenset({"heading", "label", "static", "alert", "dialog", "frame"})
# The states a listing shows, beside an element.
_SHOWN_STATES = ("focused", "checked", "selected", "pressed", "expanded")

_NOT_OURS = "that bus does not belong to the private screen"
_NO_SERVICE = (
    "no accessibility service answers on the private screen's bus "
    "(org.a11y.Bus: {why}); install your distribution's at-spi2-core "
    "package, which provides at-spi-bus-launcher"
)
_LOST = "the connection to the private screen's accessibility bus was lost"
_NO_REGISTRY = "the private screen's accessibility registry did not answer"
_UNREADABLE = (
    "the private screen's accessibility bus answered in a form that "
    "cannot be read"
)
_NO_ANSWER = (
    "the application did not answer in time in a form that can be read"
)
_UNANSWERED_ERRORS = frozenset(
    {
        "org.freedesktop.DBus.Error.NoReply",
        "org.freedesktop.DBus.Error.Timeout",
        "org.freedesktop.DBus.Error.TimedOut",
        "org.freedesktop.DBus.Error.Disconnected",
        "org.freedesktop.DBus.Error.LimitsExceeded",
    }
)


class NoTree(RuntimeError):
    """There is no accessibility tree to read on this bus; str is why."""


class NoAnswer(RuntimeError):
    """The application gave no answer this module can read, inside the wall:
    silence, an answer of the wrong shape, or a reference that cannot be put
    into a message at all."""


class Unplaced(NoAnswer):
    """What is under a point cannot be told, and not for want of an answer."""


@dataclass(frozen=True)
class Node:
    id: str
    role: str
    name: str
    states: frozenset[str]
    app: str
    pid: int
    window: str
    box: tuple[int, int, int, int] | None
    frame: tuple[int, int] | None
    ref: tuple[str, str]


@dataclass(frozen=True)
class Snapshot:
    """One look."""

    nodes: dict[str, Node]
    windows: list[str]
    left_out: int
    unanswered: int = 0
    dropped: int = 0
    cut: bool = False
    start: int = 0
    total: int = 0
    unlisted: tuple = ()
    tops: tuple = ()
    # Of `unanswered`, the applications the look's own wall arrived before:
    # unread, and not silent.
    late: int = 0
    find: str = ""
    of: int = 0
    shown: int = 0
    read: int = 0
    took: float = 0.0

    @property
    def slow(self) -> bool:
        return (
            bool(self.late)
            and self.took > 0
            and self.read < self.took * _SLOW_RATE
        )


# -- the two connections ----------------------------------------------------


class _Error(Exception):
    """The peer answered a call with an error; str is the error's name."""


class _Lost(Exception):
    """The connection itself went: a shutdown by `abort()`, or the bus."""


class _Bad(Exception):
    """An answer of the wrong shape, or a reference that cannot be sent."""


class _Wall(Exception):
    """The request's own wall arrived: stop, and keep what there is."""


class _Budget(Exception):
    pass


_PATH_RE = re.compile(r"/|(?:/[A-Za-z0-9_]+)+")
_NAME_RE = re.compile(
    r":[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+"
    r"|[A-Za-z_-][A-Za-z0-9_-]*(?:\.[A-Za-z_-][A-Za-z0-9_-]*)+"
)


def _ref(bus, path) -> tuple[str, str]:
    """A reference an application handed over, checked, or `_Bad`."""
    if not (
        isinstance(bus, str)
        and isinstance(path, str)
        and len(bus) <= 255
        and _NAME_RE.fullmatch(bus)
        and _PATH_RE.fullmatch(path)
    ):
        raise _Bad("a reference that is not a bus name and an object path")
    return bus, path


def _socket_address(address: str) -> str:
    """The socket a D-Bus address names, or `NoTree` without connecting."""
    first = address.split(";", 1)[0]
    transport, sep, rest = first.partition(":")
    if transport != "unix" or not sep:
        raise NoTree(f"{_NOT_OURS}: it is not a unix socket")
    keys = {}
    for part in rest.split(","):
        k, _, v = part.partition("=")
        keys[k] = v
    if keys.get("path"):
        return unquote_to_bytes(keys["path"]).decode("utf-8", "replace")
    if keys.get("abstract"):
        name = unquote_to_bytes(keys["abstract"]).decode("utf-8", "replace")
        return "\0" + name
    raise NoTree(f"{_NOT_OURS}: it names no socket")


def _peer(sock: socket.socket) -> tuple[int, int]:
    """The pid and uid of the process listening at the other end, the pid in
    this process's own numbering."""
    fmt = "3i"
    pid, uid, _gid = struct.unpack(
        fmt,
        sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt)
        ),
    )
    return pid, uid


def _left(deadline: float) -> float:
    """What is left of a wall, or TimeoutError when nothing is."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the wall arrived")
    return left


def _authenticate(sock: socket.socket, deadline: float) -> None:
    """The client half of the D-Bus handshake, on a socket already proved."""
    authr = Authenticator(enable_fds=False, inc_null_byte=False)
    sock.settimeout(_left(deadline))
    sock.sendall(b"\0")
    for req in authr:
        sock.settimeout(_left(deadline))
        sock.sendall(req)
        sock.settimeout(_left(deadline))
        data = sock.recv(1024)
        if not data:
            raise ConnectionResetError("the bus closed the handshake")
        authr.feed(data)
    sock.settimeout(_left(deadline))
    sock.sendall(BEGIN)


class _Bus(DBusConnection):
    """Jeepney's blocking connection, with its `Hello` inside the wall."""

    def __init__(self, sock: socket.socket, deadline: float):
        DBusConnectionBase.__init__(self, sock)
        # Bytes of an oversized message still to drop
        self.drop_left = 0
        try:
            self._filters = MessageFilters()
            self.bus_proxy = Proxy(message_bus, self)
            (name,) = _ask(
                self,
                _left(deadline),
                *_DBUS,
                "org.freedesktop.DBus",
                "Hello",
                want="s",
            )
            self.unique_name = name
        except BaseException:
            self.selector.close()
            raise


def _open(address: str, owns: Callable[[int], bool], deadline: float) -> _Bus:
    """A connection to the bus at `address`, once its peer is proved ours."""
    path = _socket_address(address)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            sock.settimeout(_left(deadline))
            sock.connect(path)
        except OSError as e:
            raise NoTree(
                f"the private screen's bus could not be reached: "
                f"{e.strerror or e}"
            ) from None
        pid, uid = _peer(sock)
        if pid <= 0 or uid != os.getuid() or not owns(pid):
            raise NoTree(_NOT_OURS)
        try:
            _authenticate(sock, deadline)
            return _Bus(sock, deadline)
        except (
            OSError,
            AuthenticationError,
            _Error,
            _Bad,
            _Lost,
        ) as e:
            why = _flat(str(e)) or type(e).__name__
            raise NoTree(
                "the private screen's bus did not complete its handshake: "
                f"{why}"
            ) from None
    except BaseException:
        sock.close()
        raise


def _ask(
    conn: DBusConnection,
    timeout: float,
    dest: str,
    path: str,
    iface: str,
    member: str,
    sig: str | None = None,
    body: tuple = (),
    want: str | None = None,
):
    """One method call and its reply's body, within `timeout`."""
    _ref(dest, path)
    msg = new_method_call(
        DBusAddress(path, bus_name=dest, interface=iface), member, sig, body
    )
    reply = _exchange(conn, timeout, msg)
    if reply.header.message_type is MessageType.error:
        name = reply.header.fields.get(HeaderFields.error_name, "")
        raise _Error(name if isinstance(name, str) else "")
    if want is not None and _signature(reply) != want:
        raise _Bad(f"{member} answered in the wrong shape")
    return reply.body


def _signature(msg) -> str:
    sig = msg.header.fields.get(HeaderFields.signature, "")
    return str(sig) if sig else ""


def _exchange(conn, timeout, msg):
    """Send `msg` and read until its answer, within `timeout`."""
    dest = msg.header.fields.get(HeaderFields.destination, "")
    if not (dest.startswith(":") or dest == _BUS):
        raise _Bad("a call to a name not resolved to its owner")
    deadline = time.monotonic() + timeout
    serial = next(conn.outgoing_serial)
    try:
        data = msg.serialise(serial=serial)
    except ValueError:
        raise _Bad("a call that cannot be put into a message") from None
    try:
        conn.sock.sendall(data)
    except OSError as e:
        raise _Lost(str(e)) from None
    discarded = 0
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("no answer in time")
        try:
            reply = _receive(conn, deadline)
        except TimeoutError:
            raise
        except OSError as e:
            raise _Lost(str(e)) from None
        if reply is None:  # an oversized message, being dropped
            discarded += 1
            if discarded > _DISCARD:
                raise TimeoutError("drowned in oversized messages")
            continue
        kind = reply.header.message_type
        sender = reply.header.fields.get(HeaderFields.sender)
        if (
            kind in (MessageType.method_return, MessageType.error)
            and reply.header.fields.get(HeaderFields.reply_serial) == serial
            and (
                sender == dest
                or (sender == _BUS and kind is MessageType.error)
            )
        ):
            return reply
        discarded += 1
        if discarded > _DISCARD:
            raise TimeoutError("drowned in messages that were not the answer")


def _receive(conn, deadline: float):
    p = conn.parser
    while True:
        if conn.drop_left:
            take = min(conn.drop_left, p.buf.bytes_buffered)
            if take:
                p.buf.read(take)
                conn.drop_left -= take
            if conn.drop_left:
                data = _piece(conn, deadline)
                if data:
                    p.buf.write(data)
            continue
        if p.next_msg_size is None and p.buf.bytes_buffered >= 16:
            try:
                size = calc_msg_size(p.buf.peek(16))
            except Exception as e:  # noqa: BLE001
                raise _Lost(f"a message that cannot be read: {e}") from None
            if size > _MESSAGE_MAX:
                conn.drop_left = size
                return None
            p.next_msg_size = size
        if (
            p.next_msg_size is not None
            and p.buf.bytes_buffered >= p.next_msg_size
        ):
            try:
                return p.get_next_message()
            except Exception as e:  # noqa: BLE001
                raise _Lost(f"a message that cannot be read: {e}") from None
        data = _piece(conn, deadline)
        if data:
            p.buf.write(data)


def _piece(conn, deadline: float) -> bytes:
    """Up to `_PIECE` bytes off the socket, waiting at most until `deadline`;
    ConnectionResetError at end of file (a peer gone, or a socket `abort()`
    shut down)."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("no answer in time")
    # Through the connection's own selector and not `select.select`, which
    # refuses a descriptor of 1024 or more with a ValueError no caller here
    # expects.
    if not conn.selector.select(left):
        raise TimeoutError("no answer in time")
    try:
        data = conn.sock.recv(_PIECE)
    except (BlockingIOError, InterruptedError):
        return b""
    if not data:
        raise ConnectionResetError("the bus closed the connection")
    return data


def _prop(conn, timeout, dest, path, iface, name, want):
    """A property's value, unwrapped from its variant, which must hold `want`."""
    msg = Properties(DBusAddress(path, bus_name=dest, interface=iface))
    _ref(dest, path)
    reply = _exchange(conn, timeout, msg.get(name))
    if reply.header.message_type is MessageType.error:
        err = reply.header.fields.get(HeaderFields.error_name, "")
        raise _Error(err if isinstance(err, str) else "")
    if _signature(reply) != "v" or str(reply.body[0][0]) != want:
        raise _Bad(f"{name} answered in the wrong shape")
    return reply.body[0][1]


def _resolve(conn, deadline: float, name: str) -> str:
    """The unique name that owns well-known `name` now."""

    def owner():
        (got,) = _ask(
            conn,
            _left(deadline),
            *_DBUS,
            _BUS,
            "GetNameOwner",
            "s",
            (name,),
            want="s",
        )
        if not got.startswith(":"):
            raise _Bad("an owner that is not a unique name")
        return _ref(got, "/")[0]

    try:
        return owner()
    except _Error as e:
        if str(e) not in _NO_OWNER:
            raise
    _ask(
        conn,
        _left(deadline),
        *_DBUS,
        _BUS,
        "StartServiceByName",
        "su",
        (name, 0),
        want="u",
    )
    return owner()


def _states(words) -> frozenset[str]:
    out = set()
    for w, word in enumerate(words[:2]):
        for bit in range(32):
            i = w * 32 + bit
            if word >> bit & 1 and i < len(_STATES):
                out.add(_STATES[i])
    return frozenset(out)


def _role(number) -> str:
    """The canonical name of a role number; `role <n>` for a number past the
    table, and `role ?` for anything that is not a number, so the reply's own
    text never becomes a role."""
    if type(number) is not int:
        return "role ?"
    if 0 <= number < len(_ROLES):
        return _ROLES[number]
    return f"role {number}"


# -- the tree ---------------------------------------------------------------


class Tree:
    """A proved connection to one private screen's accessibility bus."""

    def __init__(self, bus: _Bus, timeout: float, place=None, names=None):
        self._bus = bus
        # Well-known name -> the unique name that owns it, since a call
        # is addressed only to a unique name (see `_exchange`).
        self._names: dict[str, str] = dict(names or {})
        self.timeout = timeout
        self._place = place
        self._lock = threading.Lock()
        self._closed = False
        # Bus names that timed out during the current request.
        self._hung: set[str] = set()
        # Bus names that timed out in an EARLIER request and have not
        # answered since: asked again each request, for `_DEAF_PROBE`.
        self._deaf: set[str] = set()
        self.waited = timeout
        self._deadline = 0.0
        self._owners: dict[str, tuple[str, int]] = {}
        self._seen: set[tuple[str, str]] = set()
        self._dropped = 0
        self._unlisted: list[tuple] = []

    @classmethod
    def connect(
        cls,
        bus_address: str,
        owns: Callable[[int], bool],
        place: Callable[[], list[tuple]] | None = None,
        timeout: float = 5.0,
    ) -> Tree:
        """The session bus, its accessibility bus's address, the switch turned
        on, and the accessibility bus."""
        deadline = time.monotonic() + timeout

        def service(why) -> NoTree:
            return NoTree(_NO_SERVICE.format(why=_flat(str(why)) or why))

        session = _open(bus_address, owns, deadline)
        try:
            try:
                launcher = _resolve(session, deadline, "org.a11y.Bus")
                (address,) = _ask(
                    session,
                    _left(deadline),
                    launcher,
                    "/org/a11y/bus",
                    "org.a11y.Bus",
                    "GetAddress",
                    want="s",
                )
                switch = Properties(
                    DBusAddress(
                        "/org/a11y/bus",
                        bus_name=launcher,
                        interface="org.a11y.Status",
                    )
                ).set("IsEnabled", "b", True)
                reply = _exchange(session, _left(deadline), switch)
            except _Lost:
                raise NoTree(_LOST) from None
            except TimeoutError:
                raise service("no answer") from None
            except (_Error, _Bad) as e:
                raise service(str(e) or "no address") from None
            if reply.header.message_type is MessageType.error:
                err = reply.header.fields.get(HeaderFields.error_name)
                raise service(err if isinstance(err, str) else "an error")
            try:
                _left(deadline)
            except TimeoutError:
                raise service("no answer") from None
            bus = _open(address, owns, deadline)
        finally:
            session.close()
        try:
            registry = _resolve(bus, deadline, _REGISTRY)
        except (_Error, _Bad, TimeoutError, _Lost):
            bus.close()
            raise NoTree(_NO_REGISTRY) from None
        except BaseException:
            bus.close()
            raise
        # What the handshake left on the socket is a crumb of the
        # connect wall, and it would bound every send from here on.
        bus.sock.settimeout(timeout)
        return cls(bus, timeout, place, names={_REGISTRY: registry})

    @property
    def closed(self) -> bool:
        """Whether this tree can answer no more: closed, aborted, or its
        connection gone."""
        return self._closed

    # -- calls -------------------------------------------------------------

    def _budget(self) -> float:
        """A call's timeout: the per-call one, or what is left of the request's
        wall when that is less."""
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise _Wall()
        return min(self.timeout, left)

    @property
    def deaf(self) -> bool:
        """Whether some application did not answer the last request made of it."""
        return bool(self._deaf)

    def _guard(self, dest, fn):
        if dest in self._hung:
            raise TimeoutError(dest)
        timeout = self._budget()
        probing = dest in self._deaf
        if probing:
            timeout = min(timeout, _DEAF_PROBE)
        try:
            got = fn(timeout)
        except _Lost:
            self._closed = True
            raise
        except TimeoutError:
            # The request's own wall arriving is not the
            # application's silence, and is never remembered as it.
            if not probing and self._deadline - time.monotonic() <= 0:
                raise _Wall() from None
            self._hung.add(dest)
            self._deaf.add(dest)
            self.waited = timeout
            raise
        except (_Error, _Bad):
            # An error, or nonsense, is still an answer.
            self._deaf.discard(dest)
            raise
        self._deaf.discard(dest)
        return got

    def _call(self, dest, path, iface, member, sig=None, body=(), want=None):
        return self._routed(
            dest,
            lambda d, t: _ask(
                self._bus, t, d, path, iface, member, sig, body, want
            ),
        )

    def _get(self, dest, path, iface, name, want):
        return self._routed(
            dest,
            lambda d, t: _prop(self._bus, t, d, path, iface, name, want),
        )

    def _routed(self, dest, fn):
        """`fn(unique name, timeout)` for `dest`, a well-known name sent to its
        owner; when the bus says that owner has gone, the name is resolved
        again and the call made once more."""
        real = self._names.get(dest, dest)
        try:
            return self._guard(dest, lambda t: fn(real, t))
        except _Error as e:
            if dest not in self._names or str(e) not in _NO_OWNER:
                raise
        owner = self._guard(
            _BUS, lambda t: _resolve(self._bus, time.monotonic() + t, dest)
        )
        self._names[dest] = owner
        return self._guard(dest, lambda t: fn(owner, t))

    def _begin(self, wall: float | None = None) -> None:
        """The start of a request, with the lock held: refuse on a dead
        connection, and give every application a fresh chance to answer."""
        if self._closed:
            raise NoTree(_LOST)
        self._hung = set()
        self._owners = {}
        self._seen = set()
        self._dropped = 0
        self._unlisted = []
        self._unread = False
        self._overlong = False
        self._shown = 0
        self._listed = set()
        self._kinds = {}
        self._deadline = time.monotonic() + (
            _LOOK_WALL if wall is None else wall
        )

    def _glance(self, ref) -> tuple[str, str, frozenset[str], tuple | None]:
        """`_read` as a look's walk needs it: the name and the box only of an
        element a listing could keep."""
        bus, path = ref
        role, states = self._kind(ref)
        listable = "showing" in states and (role in _ACTED or role in _NAMED)
        if not listable and _ON_DEMAND not in states:
            return role, "", states, None
        name = self._get(bus, path, _ACC, "Name", "s")[:_TEXT_MAX]
        return role, name, states, self._box(ref) if listable else None

    def _kind(self, ref) -> tuple[str, frozenset[str]]:
        bus, path = ref
        got = self._call(bus, path, _ACC, "GetRole")
        if len(got) != 1:
            raise _Bad("GetRole answered in the wrong shape")
        try:
            (words,) = self._call(bus, path, _ACC, "GetState", want="au")
            states = _states(words)
        except _Error:
            states = frozenset()
        return _role(got[0]), states

    def _box(self, ref) -> tuple | None:
        try:
            (box,) = self._call(
                ref[0],
                ref[1],
                _COMPONENT,
                "GetExtents",
                "u",
                (_WINDOW_COORDS,),
                want="(iiii)",
            )
        except _Error:
            return None
        return tuple(box)

    def _read(self, ref) -> tuple[str, str, frozenset[str], tuple | None]:
        """Role, name, states and window-relative box of one element."""
        bus, path = ref
        got = self._call(bus, path, _ACC, "GetRole")
        if len(got) != 1:
            raise _Bad("GetRole answered in the wrong shape")
        role = _role(got[0])
        name = self._get(bus, path, _ACC, "Name", "s")[:_TEXT_MAX]
        try:
            (words,) = self._call(bus, path, _ACC, "GetState", want="au")
            states = _states(words)
        except _Error:
            states = frozenset()
        try:
            (box,) = self._call(
                bus,
                path,
                _COMPONENT,
                "GetExtents",
                "u",
                (_WINDOW_COORDS,),
                want="(iiii)",
            )
            box = tuple(box)
        except _Error:
            box = None
        return role, name, states, box

    def _children(self, ref) -> list[tuple[str, str]]:
        """An element's children, each reference checked; one that is not a
        reference is dropped and counted, and its siblings stay."""
        (kids,) = self._call(ref[0], ref[1], _ACC, "GetChildren", want="a(so)")
        if len(kids) > _BUDGET:
            self._overlong = True
            kids = kids[:_BUDGET]
        out = []
        for bus, path in kids:
            try:
                out.append(_ref(bus, path))
            except _Bad:
                self._dropped += 1
        return out

    def _held(self, ref, role, name, states, ctx) -> bool:
        """Whether to ask `ref` for its children."""
        if _ON_DEMAND not in states:
            return True
        try:
            n = self._get(ref[0], ref[1], _ACC, "ChildCount", "i")
        except _Error:
            n = None
        except TimeoutError:
            return False
        except _Bad:
            self._dropped += 1
            return False
        if type(n) is not int or n < 0:
            n = None
        elif n <= _BUDGET:
            return True
        self._unlisted.append((role, name, ctx[0], n))
        return False

    def _owner(self, bus_name: str) -> tuple[str, int]:
        """The application name and pid of whoever owns `bus_name`, asked once
        per bus name in a request: the name off its root accessible, the pid
        off the bus."""
        if bus_name in self._owners:
            return self._owners[bus_name]
        try:
            app = self._get(bus_name, _ROOT, _ACC, "Name", "s")[:_TEXT_MAX]
        except (_Error, TimeoutError, _Bad):
            app = ""
        self._owners[bus_name] = (app, self._pid(bus_name))
        return self._owners[bus_name]

    def _pid(self, bus_name: str) -> int:
        try:
            (pid,) = self._call(
                *_DBUS,
                "org.freedesktop.DBus",
                "GetConnectionUnixProcessID",
                "s",
                (bus_name,),
                want="u",
            )
        except (_Error, TimeoutError, _Bad):
            return 0
        return pid

    def _visit(self, ref) -> bool:
        """Whether to walk `ref`: not if this look has been there, and
        `_Budget` once the look has visited `_BUDGET` elements."""
        if ref in self._seen:
            return False
        if len(self._seen) >= _BUDGET:
            raise _Budget()
        self._seen.add(ref)
        return True

    # -- a look ------------------------------------------------------------

    def look(
        self,
        window: str = "",
        cap: int = CAP,
        start: int = 0,
        like: tuple | None = None,
        find: str = "",
    ) -> Snapshot:
        """The screen's elements now, pruned, with ids `e1…eN`."""
        with self._lock:
            self._begin()
            began = time.monotonic()
            # The door: nothing private leaves.
            try:
                raw, windows, unanswered, cut, tops, late = self._walk(
                    window, like
                )
            except _Lost:
                raise NoTree(_LOST) from None
            except (_Error, _Bad, _Wall, _Budget, TimeoutError):
                raise NoTree(_UNREADABLE) from None
            took, read = time.monotonic() - began, len(self._seen)
            dropped = self._dropped
            cut = cut or self._overlong
            unlisted = tuple(self._unlisted)
            tops = tuple(tops)
            shown = self._shown
        nodes, left, total = paged(raw, cap, start, find)
        return Snapshot(
            nodes=nodes,
            windows=windows,
            left_out=left,
            unanswered=unanswered,
            dropped=dropped,
            cut=cut,
            start=start,
            total=total,
            unlisted=unlisted,
            tops=tops,
            late=late,
            find=find if _words(find) else "",
            of=len(_kept(raw)) if _words(find) else 0,
            shown=shown,
            read=read,
            took=took,
        )

    def _walk(self, only: str, like: tuple | None = None):
        raw: list[Node] = []
        windows: list[str] = []
        tops: list[tuple] = []
        try:
            apps = self._children((_REGISTRY, _ROOT))
        except (_Error, TimeoutError, _Bad, _Wall):
            raise NoTree(_NO_REGISTRY) from None
        # Counted by bus name, which is one program however many
        # references the registry lists for it.
        unanswered: set[str] = set()
        late: set[str] = set()
        cut = False
        for i, app_ref in enumerate(apps):
            try:
                self._app(app_ref, only, like, raw, windows, tops)
            except _Wall:
                late = {bus for bus, _path in apps[i:]} - unanswered
                unanswered |= late
                break
            except _Budget:
                cut = True
                break
            if app_ref[0] in self._hung:
                unanswered.add(app_ref[0])
        return raw, windows, len(unanswered), cut, tops, len(late)

    def _app(self, app_ref, only, like, raw, windows, listed) -> None:
        if not self._visit(app_ref):
            return
        try:
            app = self._get(*app_ref, _ACC, "Name", "s")[:_TEXT_MAX]
            tops = self._children(app_ref)
        except (_Error, TimeoutError):
            return
        except _Bad:
            self._dropped += 1
            return
        if app_ref[0] not in self._owners:
            self._owners[app_ref[0]] = (app, self._pid(app_ref[0]))
        for top in tops:
            if not self._visit(top):
                continue
            try:
                role, title, states, box = self._read(top)
            except (_Error, TimeoutError):
                continue
            except _Bad:
                self._dropped += 1
                continue
            if "showing" not in states:
                continue
            try:
                frame, _kind = self._frame(top, box)
            except TimeoutError:
                continue
            # M7's rule: a window is its own reference's owner's.
            pid = self._owner(top[0])[1]
            if only and _flat(title) != _flat(only):
                if not (like and pid and (pid, frame) == tuple(like)):
                    continue
            windows.append(title)
            listed.append((title, pid, frame))
            ctx = (title, frame)
            raw.append(self._node(top, role, title, states, box, ctx))
            if self._held(top, role, title, states, ctx):
                try:
                    self._descend(top, 2, ctx, raw)
                except _Budget:
                    self._showing(top, ctx, raw)
                    raise

    def _showing(self, top, ctx, out) -> None:
        """The budget ran out inside this window: find its showing elements the
        walk did not reach, by asking each element on the way down which of its
        own children show."""
        try:
            self._shown_below(top, 2, ctx, out, [_SHOWN_MAX])
        except _Wall:
            return

    def _shown_below(self, ref, depth, ctx, out, left) -> None:
        """`ref`'s own children that show, and the first few that do not
        (`_HIDDEN_MAX`), each entered in turn."""
        for rule, most in ((_SHOWING_RULE, None), (_HIDDEN_RULE, _HIDDEN_MAX)):
            if depth > _DEPTH or left[0] <= 0:
                return
            # Never a count of 0, which asks for every match there
            # is.
            count = left[0] if most is None else min(most, left[0])
            try:
                (refs,) = self._call(
                    ref[0],
                    ref[1],
                    _COLLECTION,
                    "GetMatches",
                    "(aiia{ss}iaiiasib)uib",
                    (rule, 1, count, False),
                    want="a(so)",
                )
            except (_Error, TimeoutError, _Bad):
                return
            for bus, path in refs[:count]:
                if left[0] <= 0:
                    return
                try:
                    kid = _ref(bus, path)
                except _Bad:
                    self._dropped += 1
                    continue
                # Every element read is counted, new or not:
                # that is what bounds a tree that names an
                # ancestor as a child.
                left[0] -= 1
                try:
                    role, name, states, box = self._glance(kid)
                except (_Error, TimeoutError):
                    continue
                except _Bad:
                    self._dropped += 1
                    continue
                if kid in self._seen:
                    deeper = _ON_DEMAND not in states
                else:
                    self._seen.add(kid)
                    out.append(self._node(kid, role, name, states, box, ctx))
                    self._shown += "showing" in states
                    deeper = self._held(kid, role, name, states, ctx)
                if deeper:
                    self._shown_below(kid, depth + 1, ctx, out, left)

    def _descend(self, ref, depth, ctx, out) -> None:
        if depth > _DEPTH:
            return
        try:
            kids = self._children(ref)
        except (_Error, TimeoutError):
            return
        except _Bad:
            self._dropped += 1
            return
        for kid in kids:
            if not self._visit(kid):
                continue
            try:
                role, name, states, box = self._glance(kid)
            except (_Error, TimeoutError):
                continue
            except _Bad:
                self._dropped += 1
                continue
            out.append(self._node(kid, role, name, states, box, ctx))
            if self._held(kid, role, name, states, ctx):
                self._descend(kid, depth + 1, ctx, out)

    def _node(self, ref, role, name, states, box, ctx) -> Node:
        title, frame = ctx
        app, pid = self._owner(ref[0])
        return Node(
            id="",
            role=role,
            name=name,
            states=states,
            app=app,
            pid=pid,
            window=title,
            box=box,
            frame=frame,
            ref=(ref[0], ref[1]),
        )

    # -- one element, now --------------------------------------------------

    def live(self, node: Node) -> Node | None:
        """The same element read again now; None if it has gone."""
        with self._lock:
            self._begin(self.timeout)
            try:
                role, name, states, box = self._read(node.ref)
            except _Error:
                return None
            except (TimeoutError, _Wall, _Bad, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None
        if "defunct" in states:
            return None
        return replace(node, role=role, name=name, states=states, box=box)

    def spot(self, node: Node) -> tuple[int, int, int, int] | None:
        """Where an element is on the SCREEN, by its own account; None where it
        gives none that can be used."""
        with self._lock:
            self._begin(self.timeout)
            try:
                got = self._extents(node.ref, _SCREEN_COORDS)
            except _Error:
                return None
            except (TimeoutError, _Wall, _Bad, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None
        if got[2] <= 0 or got[3] <= 0 or (got[0], got[1]) == (0, 0):
            return None
        return got

    def _frame(self, ref, box) -> tuple[tuple | None, int]:
        """A top-level window's size as the SCREEN shows it, and the kind of
        coordinates to ask it about a point in."""
        size = (box[2], box[3]) if box else None
        try:
            sx, sy, sw, sh = self._extents(ref, _SCREEN_COORDS)
        except (_Error, _Bad):
            return size, _WINDOW_COORDS
        if sw <= 0 or sh <= 0 or (sw, sh) == size:
            return size, _WINDOW_COORDS
        return (sw, sh), _SCREEN_COORDS

    def _extents(self, ref, kind: int) -> tuple[int, int, int, int]:
        (box,) = self._call(
            ref[0],
            ref[1],
            _COMPONENT,
            "GetExtents",
            "u",
            (kind,),
            want="(iiii)",
        )
        return tuple(box)

    def tops(self) -> tuple[list[tuple], bool]:
        with self._lock:
            self._begin()
            try:
                found = [t[-3:] for t in self._tops()]
                return found, not self._incomplete()
            except (_Wall, TimeoutError, _Bad, _Error, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None

    def at(self, x: int, y: int, near: Node | None = None) -> Node | None:
        """The element under a SCREEN point, read now; None for nothing."""
        if self._place is None:
            return None
        with self._lock:
            self._begin()
            try:
                return self._at(int(x), int(y), near)
            # An error reply that reaches here is silence too: fail
            # closed, since the acting tool refuses on `NoAnswer`.
            except (_Wall, TimeoutError, _Bad, _Error, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None

    def _at(self, x: int, y: int, near: Node | None = None) -> Node | None:
        try:
            placed = list(self._place())
        except Exception:  # noqa: BLE001
            raise NoAnswer(_NO_ANSWER) from None
        for entry in placed:
            title, wx, wy, ww, wh = entry[:5]
            wpid = entry[5] if len(entry) > 5 else None
            if not (wx <= x < wx + ww and wy <= y < wy + wh):
                continue
            tops = self._tops()
            match = matching(tops, title, (ww, wh), wpid)
            if not match and self._incomplete():
                raise NoAnswer(_NO_ANSWER)
            if not match and wpid and wpid in self._listed:
                origins = [(e[1], e[2]) for e in placed if e[5:6] == (wpid,)]
                return self._in_popup(
                    x, y, (wx, wy, ww, wh), near, origins.count((wx, wy)) > 1
                )
            found = None
            for ref, _app, _pid, name, frame in match:
                if self._kinds.get(ref) == _SCREEN_COORDS:
                    n = self._point(ref, x, y, (name, frame), _SCREEN_COORDS)
                else:
                    n = self._point(ref, x - wx, y - wy, (name, frame))
                if n is not None and n.role in _ACTED:
                    return n
                found = found or n
            return found
        return None

    def _in_popup(self, x, y, rect, near, twin: bool) -> Node | None:
        """What is at a point inside a popup, or `Unplaced`."""
        if near is None or twin:
            raise Unplaced(_NO_ANSWER)
        px, py, pw, ph = rect
        try:
            sx, sy, sw, sh = self._extents(near.ref, _SCREEN_COORDS)
            bx, by, _bw, _bh = self._extents(near.ref, _WINDOW_COORDS)
            bus, up = self._get(*near.ref, _ACC, "Parent", "(so)")
        except _Error:
            raise Unplaced(_NO_ANSWER) from None
        inside = (
            (sx, sy) != (0, 0)
            and sw > 0
            and sh > 0
            and px <= sx
            and py <= sy
            and sx + sw <= px + pw
            and sy + sh <= py + ph
        )
        if not inside or (sx - bx, sy - by) != (px, py):
            raise Unplaced(_NO_ANSWER)
        if not bus or up == _NULL:
            raise Unplaced(_NO_ANSWER)
        return self._point(
            _ref(bus, up), x, y, (near.window, near.frame), _SCREEN_COORDS
        )

    def modals(self, pid: int) -> list[tuple[str, tuple | None]]:
        """The showing windows of process `pid` that say they are modal, each
        as (title, size)."""
        with self._lock:
            self._begin()
            try:
                out = []
                for app_ref in self._children((_REGISTRY, _ROOT)):
                    if not pid or self._pid(app_ref[0]) != pid:
                        continue
                    try:
                        tops = self._children(app_ref)
                    except _Error:
                        continue
                    for top in tops:
                        try:
                            _role_, title, states, box = self._read(top)
                        except _Error:
                            continue
                        if "showing" not in states or "modal" not in states:
                            continue
                        out.append((title, self._frame(top, box)[0]))
                return out
            except (_Wall, TimeoutError, _Bad, _Error, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None

    def _incomplete(self) -> bool:
        """The budget reaches `at` only as a cut list; the wall ends the
        request with `_Wall`, which `at` answers with `NoAnswer` before any
        match is tried."""
        return self._unread or self._overlong or self._dropped > 0

    def _tops(self) -> list[tuple]:
        """(ref, app, pid, title, frame) of every showing window."""
        out = []
        # The registry not answering is silence over the whole screen:
        # TimeoutError and _Bad go up to `at`, which says `NoAnswer`.
        apps = self._children((_REGISTRY, _ROOT))
        for app_ref in apps:
            try:
                tops = self._children(app_ref)
            except _Error:
                continue
            except (TimeoutError, _Bad):
                self._unread = True
                continue
            self._listed.add(self._owner(app_ref[0])[1])
            for top in tops:
                try:
                    _role_, title, states, box = self._read(top)
                except _Error:
                    continue
                except (TimeoutError, _Bad):
                    self._unread = True
                    continue
                if "showing" in states and box:
                    try:
                        frame, kind = self._frame(top, box)
                    except TimeoutError:
                        self._unread = True
                        continue
                    self._kinds[top] = kind
                    app, pid = self._owner(top[0])
                    out.append((top, app, pid, title, frame))
        return out

    def _point(self, window, x, y, ctx, kind=_WINDOW_COORDS) -> Node | None:
        """The hit path at a window-relative point, deepest first."""
        deepest = None
        seen = {window}
        here = window
        for _ in range(_DEPTH):
            try:
                ((bus, path),) = self._call(
                    here[0],
                    here[1],
                    _COMPONENT,
                    "GetAccessibleAtPoint",
                    "iiu",
                    (x, y, kind),
                    want="(so)",
                )
            except _Error:
                break
            if not bus or path == _NULL:
                break
            hit = _ref(bus, path)  # unreadable: `NoAnswer`, through `at`
            if hit in seen:
                break
            seen.add(hit)
            deepest = here = hit
        if deepest is None:
            return None
        path = []
        here = deepest
        for _ in range(_DEPTH):
            # Silence on the way up is `NoAnswer` too
            try:
                role, name, states, box = self._read(here)
            except _Error:
                break
            path.append(self._node(here, role, name, states, box, ctx))
            try:
                bus, up_path = self._get(*here, _ACC, "Parent", "(so)")
            except _Error:
                break
            if not bus or up_path == _NULL:
                break
            up = _ref(bus, up_path)
            done = {n.ref for n in path}
            if up == window or up in done:
                break
            here = up
        return _choose(path)

    # -- the two acts ------------------------------------------------------

    def press(self, node: Node) -> bool:
        """The element's first action (`DoAction(0)`), and its answer."""
        return self._act(node, _ACTION, "DoAction", "i", (0,))

    def set_text(self, node: Node, text: str) -> bool:
        """Replace a field's text (`SetTextContents`), and its answer."""
        if not isinstance(text, str):
            raise ValueError("the text to write is not a string")
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(
                "the text cannot be sent: it holds a character D-Bus "
                "cannot carry"
            ) from None
        return self._act(node, _EDITABLE, "SetTextContents", "s", (text,))

    def _act(self, node, iface, member, sig, body) -> bool:
        with self._lock:
            self._begin(self.timeout)
            try:
                (ok,) = self._call(
                    *node.ref, iface, member, sig, body, want="b"
                )
            except _Error as e:
                if str(e) in _UNANSWERED_ERRORS:
                    raise NoAnswer(_NO_ANSWER) from None
                return False
            except (TimeoutError, _Wall, _Bad, _Budget):
                raise NoAnswer(_NO_ANSWER) from None
            except _Lost:
                raise NoTree(_LOST) from None
        return ok is True

    # -- the end -----------------------------------------------------------

    def abort(self) -> None:
        """End a call that is waiting for its reply, from any thread."""
        self._closed = True
        try:
            self._bus.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        self.abort()
        with self._lock:
            try:
                self._bus.close()
            except OSError:
                pass


def matching(tops, title: str, size, pid) -> list:
    """The tree's windows that an X window can be: `tops` is (…, pid, title,
    size) per tree window, last three places, and the rest is the X window's
    own title, size and pid."""
    size = tuple(size)
    found = []
    for t in tops:
        tpid, ttitle, tsize = t[-3:]
        if tsize is None or tuple(tsize) != size:
            continue
        if pid and tpid:
            if pid == tpid:
                found.append(t)
        elif ttitle == title:
            found.append(t)
    titled = [t for t in found if t[-2] == title]
    return titled or found


def _choose(path: list[Node]) -> Node | None:
    """Of a hit path, deepest first, the element a point is said to be on."""
    for i, n in enumerate(path):
        if n.role in _ACTED:
            if not n.name.strip():
                below = next((m.name for m in path[:i] if m.name.strip()), "")
                if below:
                    return replace(n, name=below)
            return n
    return path[0] if path else None


# -- what a look keeps, and how it reads -----------------------------------


def prune(raw: list[Node], cap: int) -> tuple[list[Node], int]:
    keep = _kept(raw)
    return keep[:cap], max(0, len(keep) - cap)


def _kept(raw: list[Node]) -> list[Node]:
    return [
        n
        for n in raw
        if "showing" in n.states
        and (
            (n.role in _ACTED and (n.role != "menu" or n.name.strip()))
            or (n.role in _NAMED and n.name.strip())
        )
    ]


def _words(find: str | None) -> list[str]:
    """What a look was asked to find, as the words every match holds."""
    return (find or "").casefold().split()


def paged(
    raw: list[Node], cap: int, start: int = 0, find: str = ""
) -> tuple[dict[str, Node], int, int]:
    """One page of what a look keeps: its elements by id, how many come after
    it, and how many there are in all."""
    keep = list(enumerate(_kept(raw), 1))
    words = _words(find)
    if words:
        keep = [
            (i, n)
            for i, n in keep
            if all(w in f"{n.role} {n.name}".casefold() for w in words)
        ]
    nodes = {}
    for i, n in keep[start : start + cap]:
        nodes[f"e{i}"] = replace(n, id=f"e{i}")
    return nodes, max(0, len(keep) - start - cap), len(keep)


def _flat(text: str | None) -> str:
    """A stranger's text as one line, cut at `_CUT` characters."""
    out = []
    space = False
    for ch in text or "":
        if (
            ch.isspace()
            or ord(ch) < 0x20
            or 0x7F <= ord(ch) <= 0x9F
            or unicodedata.category(ch) == "Cf"
        ):
            space = True
            continue
        if ch == '"':
            ch = "'"
        if space and out:
            out.append(" ")
        space = False
        out.append(ch)
    s = "".join(out)
    return s[:_CUT] + _ELLIPSIS if len(s) > _CUT else s


def _quoted(text: str) -> str:
    return f'"{_flat(text)}"'


def slowly(snap: Snapshot) -> str:
    took = snap.took
    secs = f"{took:.0f}" if took >= 10 or took == int(took) else f"{took:.1f}"
    return (
        f"It read {snap.read} element{'' if snap.read == 1 else 's'} in "
        f"{secs} s, so a program there is answering slowly. Look again in "
        "a moment; one that stays this slow can be ended: screen_open with "
        "end and the pid it was started with."
    )


def render(
    snap: Snapshot,
    untreed: list[str],
    exited: list[tuple[int, int, str]],
    popups: list[str] | tuple = (),
) -> str:
    """A look as the model reads it: one element a line, under its window."""
    lines = []
    page = snap.start // CAP + 1
    if snap.start and not snap.nodes:
        # Past the end says so and never clamps: a model that cannot
        # tell the last page from page nine keeps asking.
        pages = max(1, -(-snap.total // CAP))
        return (
            f"no page {page}: this listing has {pages} "
            f"{'page' if pages == 1 else 'pages'} ({snap.total} "
            f"{'element' if snap.total == 1 else 'elements'})."
        )
    find = " ".join(snap.find.split())
    if snap.start:
        lines.append(
            f"page {page}: {'matches' if find else 'elements'} "
            f"{snap.start + 1} to "
            f"{snap.start + len(snap.nodes)} of {snap.total}"
        )
    elif find and snap.nodes:
        lines.append(
            f"{snap.total} of {snap.of} elements match {_quoted(find)}"
        )
    elif find and snap.of:
        lines.append(
            f"no element matches {_quoted(find)} among {snap.of} "
            f"element{'' if snap.of == 1 else 's'}."
        )
    by_window: dict[str, list[Node]] = {}
    for n in snap.nodes.values():
        by_window.setdefault(n.window, []).append(n)
    last = ""
    done = set()
    for title in snap.windows:
        if title in done:
            continue
        done.add(title)
        nodes = by_window.get(title, [])
        if (snap.start or find) and not nodes:
            # Every window heads the first page. On a later one,
            # and where only matches are listed, a head with
            # nothing under it reads as a window with no elements.
            continue
        app = next((n.app for n in nodes if n.app), "")
        head = f"window {_quoted(title)}"
        lines.append(f"{head} (app {_quoted(app)})" if app else head)
        for n in nodes:
            line = f"  {n.id} {n.role}"
            if n.name:
                line += f" {_quoted(n.name)}"
            shown = [s for s in _SHOWN_STATES if s in n.states]
            if shown:
                line += f" [{', '.join(shown)}]"
            lines.append(line)
            last = n.window
    alone = (
        f"with window={_quoted(last)} to list that window on its own"
        if last and len(done) > 1
        else ""
    )
    narrow = f"call again {alone}" if alone else ""
    more = (
        f"call again with page={page + 1} for the next "
        f"{min(snap.left_out, CAP)}"
    )
    if snap.left_out and find:
        lines.append(
            f"({snap.left_out} more match{'es' if snap.left_out == 1 else ''}"
            f" — {more})"
        )
    elif snap.left_out and alone:
        lines.append(
            f"({snap.left_out} more elements not shown — {more}, or {alone})"
        )
    elif snap.left_out:
        lines.append(
            f"({snap.left_out} more "
            + (
                "element of this window is"
                if snap.left_out == 1
                else "elements of this window are"
            )
            + f" not listed — {more})"
        )
    if snap.cut:
        tail = f"; {narrow}" if narrow else ""
        also = (
            f", then read {snap.shown} more that the window says are showing"
            if snap.shown
            else ""
        )
        lines.append(
            f"(the look stopped at its limit of {_BUDGET} elements{also}{tail})"
        )
    silent = snap.unanswered - snap.late
    way_out = (
        " One that stays silent can be ended: screen_open with end and "
        "the pid it was started with."
    )
    if silent == 1:
        lines.append(
            "1 application did not answer and is not listed in full." + way_out
        )
    elif silent > 1:
        lines.append(
            f"{silent} applications did not answer and are not listed in full."
            + way_out
        )
    if snap.late:
        one = snap.late == 1
        lines.append(
            f"(the look ran out of time before "
            f"{'1 application was' if one else f'{snap.late} applications were'}"
            " read in full; what it did not reach is not listed. "
            + (
                slowly(snap) + ")"
                if snap.slow
                else "Ask for one window with window= to read less.)"
            )
        )
    if snap.dropped == 1:
        lines.append(
            "1 element answered in a form this program cannot read and "
            "is not listed."
        )
    elif snap.dropped:
        lines.append(
            f"{snap.dropped} elements answered in a form this program "
            "cannot read and are not listed."
        )
    if not snap.start:
        for role, name, window, count in snap.unlisted[:_UNLISTED_SHOWN]:
            what = f"{role} {_quoted(name)}" if name else role
            many = (
                "does not say how many children it has: none of them is "
                "listed."
                if count is None
                else f"has {count:,} children, too many to list: none of "
                "them is here."
            )
            lines.append(
                f"{what} in window {_quoted(window)} {many} Click in it by "
                "x and y (a picture shows where), or type and send keys."
            )
        rest = len(snap.unlisted) - _UNLISTED_SHOWN
        if rest > 0:
            lines.append(
                f"({rest} more element{'' if rest == 1 else 's'} like these)"
            )
    if untreed and snap.unanswered and not silent:
        names = ", ".join(_quoted(t) for t in untreed)
        one = len(untreed) == 1
        lines.append(
            f"{'1 window is' if one else f'{len(untreed)} windows are'} "
            f"drawn that this look did not get to: {names}. Ask for "
            f"{'it' if one else 'one'} with window=."
        )
    elif untreed and snap.unanswered:
        names = ", ".join(_quoted(t) for t in untreed)
        one = len(untreed) == 1
        lines.append(
            f"{'1 window is' if one else f'{len(untreed)} windows are'} "
            f"drawn that this look could not read: {names}. Look again — "
            f"until {'its program answers' if one else 'their programs answer'}"
            f", acts in {'it' if one else 'them'} are refused; a picture "
            f"still shows {'it' if one else 'them'}."
        )
    elif untreed:
        names = ", ".join(_quoted(t) for t in untreed)
        if len(untreed) == 1:
            lines.append(
                f"1 window is drawn that exposes no structure: {names}. "
                "Ask for a picture to work with it."
            )
        else:
            lines.append(
                f"{len(untreed)} windows are drawn that expose no "
                f"structure: {names}. Ask for a picture to work with them."
            )
    if popups:
        # A window of a program listed above that is none of its listed
        # windows: a menu's popup, a combo box's.
        names = ", ".join(_quoted(t) for t in popups)
        one = len(popups) == 1
        lines.append(
            f"{'1 popup' if one else f'{len(popups)} popups'} of a program "
            f"listed above {'is' if one else 'are'} open: {names}. "
            f"{'It has' if one else 'They have'} no list of "
            f"{'its' if one else 'their'} own — what "
            f"{'it shows' if one else 'they show'} is listed under that "
            "program's windows."
        )
    for pid, code, tail in exited:
        line = f"program {int(pid)} exited with code {int(code)}"
        tail = _flat(tail)
        lines.append(f"{line}: {tail}" if tail else line)
    return "\n".join(lines)
