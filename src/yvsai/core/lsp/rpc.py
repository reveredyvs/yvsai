"""JSON-RPC 2.0 framed the way the Language Server Protocol frames it."""

from __future__ import annotations

import json
import re

# A body this large is no answer to anything this program asks; a length past
# it is a server gone wrong, not a large reply.
MAX_BODY = 64 * 1024 * 1024
# A header line, and how many of them a block may hold.
_HEADER = re.compile(rb"([A-Za-z][A-Za-z0-9-]*):[ \t]*(.*)")
_MAX_HEADERS = 16
_MAX_LINE = 4096


class NotProtocol(Exception):
    """What came down the pipe is not an LSP message."""


def encode(msg: dict) -> bytes:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


def read_message(stream) -> dict | None:
    """The next message off `stream`, a binary file."""
    length = None
    lines = 0
    while True:
        line = stream.readline(_MAX_LINE)
        if not line:
            if lines == 0:
                return None
            raise NotProtocol("the stream ended inside a header")
        stripped = line.rstrip(b"\r\n")
        if not stripped:
            if lines == 0:
                # A blank line before any header is not a
                # message either.
                raise NotProtocol("a blank line where a header belongs")
            break
        lines += 1
        if lines > _MAX_HEADERS:
            raise NotProtocol("more header lines than a message has")
        m = _HEADER.fullmatch(stripped)
        if m is None:
            raise NotProtocol("a line that is not a header")
        if m.group(1).lower() == b"content-length":
            try:
                length = int(m.group(2).strip())
            except ValueError:
                raise NotProtocol("a length that is not a number") from None
    if length is None or length < 0:
        raise NotProtocol("a header block with no length")
    if length > MAX_BODY:
        raise NotProtocol("a body larger than any answer")
    body = stream.read(length)
    if len(body) != length:
        raise NotProtocol("the stream ended inside a body")
    try:
        msg = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise NotProtocol("a body that is not JSON") from None
    if not isinstance(msg, dict):
        raise NotProtocol("a body that is not an object")
    return msg
