"""One request or one response, as a line."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator

# A frame is a control message or one file. Above this it is a stream, and a
# stream belongs in chunks.
MAX_FRAME = 8 * 1024 * 1024

_BYTES_TAG = "__b64__"


class ProtocolError(Exception):
    """A frame that could not be read."""


def _pack(value):
    if isinstance(value, (bytes, bytearray)):
        return {_BYTES_TAG: base64.b64encode(bytes(value)).decode()}
    if isinstance(value, (list, tuple)):
        return [_pack(v) for v in value]
    if isinstance(value, dict):
        return {k: _pack(v) for k, v in value.items()}
    return value


def _unpack(value):
    if isinstance(value, dict):
        if set(value) == {_BYTES_TAG}:
            return base64.b64decode(value[_BYTES_TAG])
        return {k: _unpack(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unpack(v) for v in value]
    return value


def encode(op: str, **kw) -> bytes:
    """One frame."""
    body = {"op": op, **{k: _pack(v) for k, v in kw.items()}}
    return json.dumps(body, separators=(",", ":")).encode() + b"\n"


def decode(line: bytes) -> dict:
    if len(line) > MAX_FRAME:
        raise ProtocolError(f"frame of {len(line)} bytes exceeds MAX_FRAME")
    try:
        body = json.loads(line)
    except (ValueError, TypeError) as e:
        raise ProtocolError(f"unreadable frame: {e}") from None
    if not isinstance(body, dict):
        raise ProtocolError("a frame must be an object")
    return {k: _unpack(v) for k, v in body.items()}


def read_frame(stream) -> bytes | None:
    """One frame off `stream`, bounded *before* it is buffered."""
    line = stream.readline(MAX_FRAME + 1)
    if len(line) > MAX_FRAME:
        raise ProtocolError(f"a frame over {MAX_FRAME} bytes was refused")
    if not line or not line.endswith(b"\n"):
        return None
    return line


def frames(stream) -> Iterator[dict]:
    """Every complete frame on `stream`, in order."""
    while (line := read_frame(stream)) is not None:
        yield decode(line)
