"""What is taken out of a text before it leaves the machine."""

from __future__ import annotations

import getpass
import os
import re
import socket
from pathlib import Path

from yvsai.core import secret_shapes

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL_QUERY = re.compile(r"(https?://[^\s?#\"'<>]+)[?#][^\s\"'<>]*")
# An address of any scheme and what follows it up to whitespace or a quote, for
# `_cred`.
_URL_AUTH = re.compile(
    r"(?<![\w+.-])([A-Za-z][A-Za-z0-9+.-]*://)([^\s\"'<>]+)"
)
_PORT = re.compile(r"[^:]*:\d*")
# Where the next address starts inside one `_URL_AUTH` match: a run with no
# whitespace can hold several, `a/x,https://u:p@h` among them.
_SCHEME = re.compile(r"(?<![\w+.-])[A-Za-z][A-Za-z0-9+.-]*://")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(
    r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])"
)


def _ipv6(m: re.Match) -> str:
    s = m.group(0)
    return "<ip>" if "::" in s or s.count(":") >= 5 else s


def _ipv4(m: re.Match) -> str:
    parts = m.group(0).split(".")
    return "<ip>" if all(int(p) <= 255 for p in parts) else m.group(0)


def _names() -> list[tuple[str, str]]:
    """The login and the host, each matched as a whole word: a login of `al`
    must not take every `al` out of `global`."""
    out = []
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = ""
    if user and user not in ("root", "user"):
        out.append((user, "<user>"))
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    if host and host != "localhost" and len(host) >= 3:
        out.append((host, "<host>"))
    return out


def _homes() -> list[str]:
    seen = []
    for h in (str(Path.home()), os.path.realpath(str(Path.home()))):
        if h and h != "/" and h not in seen:
            seen.append(h)
    return sorted(seen, key=len, reverse=True)


def _cred(m: re.Match) -> str:
    """An address's userinfo as `<cred>`, any scheme."""
    scheme, rest = m.group(1), m.group(2)
    out = []
    while True:
        done = _userinfo(rest)
        if done is not None:
            out.append(scheme + done)
            break
        nxt = _SCHEME.search(rest)
        if nxt is None:
            out.append(scheme + rest)
            break
        out.append(scheme + rest[: nxt.start()])
        scheme, rest = nxt.group(0), rest[nxt.end() :]
    return "".join(out)


def _userinfo(rest: str) -> str | None:
    """What follows a scheme, with its userinfo as `<cred>`; None where it has
    none (`_cred` says which is which)."""
    info, at, host = rest.rpartition("@")
    if not at or not info:
        return None
    head = re.split(r"[/?#]", info, maxsplit=1)[0]
    if head != info and (":" not in head or _PORT.fullmatch(head)):
        return None
    # The query and fragment go here, for any scheme: `<cred>`'s brackets
    # end the address the query rule reads, so it would not reach them.
    return f"<cred>@{re.split(r'[?#]', host, maxsplit=1)[0]}"


def redact(text: str) -> str:
    # The credential first, before any rule that could cut it in half.
    s = _URL_AUTH.sub(_cred, str(text))
    s = secret_shapes.redact(s)
    s = _URL_QUERY.sub(r"\1", s)
    s = _EMAIL.sub("<email>", s)
    for h in _homes():
        s = re.sub(re.escape(h) + r"(?=/|\b|$)", "~", s)
    for name, mark in _names():
        s = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", mark, s)
    s = _IPV4.sub(_ipv4, s)
    s = _IPV6.sub(_ipv6, s)
    return s


def redact_value(v):
    """`redact` over every string of a JSON-shaped value, keys too: a key can
    be a path as easily as a value can."""
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, dict):
        return {redact(str(k)): redact_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [redact_value(x) for x in v]
    return v
