"""Read what a GGUF declares about itself."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, BinaryIO

MAGIC = b"GGUF"

(
    UINT8,
    INT8,
    UINT16,
    INT16,
    UINT32,
    INT32,
    FLOAT32,
    BOOL,
    STRING,
    ARRAY,
    UINT64,
    INT64,
    FLOAT64,
) = range(13)

_FIXED: dict[int, tuple[str, int]] = {
    UINT8: ("<B", 1),
    INT8: ("<b", 1),
    UINT16: ("<H", 2),
    INT16: ("<h", 2),
    UINT32: ("<I", 4),
    INT32: ("<i", 4),
    FLOAT32: ("<f", 4),
    BOOL: ("<?", 1),
    UINT64: ("<Q", 8),
    INT64: ("<q", 8),
    FLOAT64: ("<d", 8),
}

MAX_ARRAY = 64


def _read(fh: BinaryIO, fmt: str, n: int) -> Any:
    data = fh.read(n)
    if len(data) != n:
        raise EOFError("truncated header")
    return struct.unpack(fmt, data)[0]


def _read_string(fh: BinaryIO) -> str:
    n = _read(fh, "<Q", 8)
    if n > 1 << 20:  # a sane bound on any single key
        raise ValueError("implausible string length")
    return fh.read(n).decode("utf-8", errors="replace")


def _read_value(fh: BinaryIO, vtype: int) -> Any:
    if vtype in _FIXED:
        fmt, size = _FIXED[vtype]
        return _read(fh, fmt, size)
    if vtype == STRING:
        return _read_string(fh)
    if vtype == ARRAY:
        etype = _read(fh, "<I", 4)
        count = _read(fh, "<Q", 8)
        # A tokeniser vocabulary is an array of a quarter-million
        # strings.
        out = []
        if etype in _FIXED:
            _, esize = _FIXED[etype]
            keep = min(count, MAX_ARRAY)
            for _ in range(keep):
                out.append(_read_value(fh, etype))
            if count > keep:
                fh.seek((count - keep) * esize, 1)
            return out
        for i in range(count):
            if i < MAX_ARRAY:
                out.append(_read_value(fh, etype))
            elif etype == STRING:
                fh.seek(_read(fh, "<Q", 8), 1)  # skip, do not decode
            else:
                _read_value(fh, etype)
        return out
    raise ValueError(f"unknown GGUF value type {vtype}")


_cache: dict[tuple, dict] = {}


def read_metadata(path: Path, limit: int = 2048) -> dict[str, Any]:
    """Key/value metadata from a GGUF header. {} if it cannot be read."""
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if key in _cache:
        return _cache[key]
    out = _read_metadata_uncached(path, limit)
    _cache[key] = out
    return out


def _read_metadata_uncached(path: Path, limit: int = 2048) -> dict[str, Any]:
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != MAGIC:
                return {}
            _read(fh, "<I", 4)  # version
            _read(fh, "<Q", 8)  # tensor count
            kv_count = _read(fh, "<Q", 8)
            out: dict[str, Any] = {}
            for _ in range(min(kv_count, limit)):
                key = _read_string(fh)
                vtype = _read(fh, "<I", 4)
                try:
                    out[key] = _read_value(fh, vtype)
                except (ValueError, EOFError, struct.error):
                    break
            return out
    except (OSError, EOFError, ValueError, struct.error):
        return {}


def _first(meta: dict[str, Any], suffix: str) -> Any | None:
    """Architecture-prefixed keys look like `qwen3.block_count`."""
    for k, v in meta.items():
        if k.endswith("." + suffix) or k == suffix:
            return v
    return None


class Shape:
    """What a model is, in the terms that actually affect how it is loaded."""

    def __init__(self, meta: dict[str, Any], size_bytes: int = 0):
        self.meta = meta
        self.size_bytes = size_bytes
        self.arch = str(meta.get("general.architecture", "") or "")
        self.layers = int(_first(meta, "block_count") or 0)
        self.experts = int(_first(meta, "expert_count") or 0)
        self.experts_used = int(_first(meta, "expert_used_count") or 0)
        self.train_ctx = int(_first(meta, "context_length") or 0)
        self.embedding = int(_first(meta, "embedding_length") or 0)
        self.name = str(meta.get("general.name", "") or "")

    @property
    def is_moe(self) -> bool:
        return self.experts > 1

    @property
    def size_gb(self) -> float:
        return self.size_bytes / (1024**3)

    def describe(self) -> str:
        bits = []
        if self.layers:
            bits.append(f"{self.layers} layers")
        if self.is_moe:
            bits.append(f"MoE {self.experts_used}/{self.experts} experts")
        else:
            bits.append("dense")
        if self.train_ctx:
            bits.append(f"trained @ {self.train_ctx // 1024}k")
        if self.size_bytes:
            bits.append(f"{self.size_gb:.1f} GB")
        return " · ".join(bits)


def shape_of(path: Path, size_bytes: int = 0) -> Shape:
    if not size_bytes:
        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0
    return Shape(read_metadata(path), size_bytes)
