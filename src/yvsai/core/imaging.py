"""Whether an image can be sent at all, and what it costs."""

from __future__ import annotations

import base64
import re
import struct
import subprocess
import time
from pathlib import Path

from yvsai import paths
from yvsai.core import provenance


def refuse_reason(
    local: object = None, sees: bool | None = None
) -> str | None:
    """Why this image cannot be sent, or None to send it."""
    if sees is False:
        return (
            "the last fetch said this model takes text only — /model to "
            "switch to one that sees, or refetch if you think it has changed"
        )
    if sees is True:
        return None
    if local is None:
        return None
    return (
        None
        if local
        else "this model has no vision projector alongside it — no image input"
    )


IMAGE_TOKENS = 1500
AUDIO_TOKENS = 4000
VIDEO_TOKENS = 20000


def token_cost(n: int) -> int:
    """Roughly what `n` images will cost, for saying so before they send."""
    return max(0, int(n)) * IMAGE_TOKENS


MARK = "⧉"
_MARKER = re.compile(r"\[" + re.escape(MARK) + r" (\d+)\]")


def marker(n: int) -> str:
    return f"[{MARK} {n}]"


# The same shape, anchored to the end, for "is the cursor just past one".
_MARKER_BEFORE = re.compile(r"\[" + re.escape(MARK) + r" \d+\]$")
_MARKER_AFTER = re.compile(r"^\[" + re.escape(MARK) + r" \d+\]")


def marker_before(text: str, pos: int) -> int:
    """How many characters of marker end at `pos`."""
    m = _MARKER_BEFORE.search((text or "")[:pos])
    return len(m.group(0)) if m else 0


def marker_after(text: str, pos: int) -> int:
    """How many characters of marker begin at `pos`."""
    m = _MARKER_AFTER.match((text or "")[pos:])
    return len(m.group(0)) if m else 0


def snap_cursor(text: str, pos: int, was: int = -1) -> int:
    """A position that is never INSIDE a marker."""
    t = text or ""
    for m in _MARKER.finditer(t):
        if m.start() < pos < m.end():
            if was >= m.end():
                return m.start()
            if 0 <= was <= m.start():
                return m.end()
            mid = (m.start() + m.end()) / 2
            return m.start() if pos < mid else m.end()
    return pos


def images_dir() -> Path:
    """Where pasted and fetched images live."""
    d = paths.images_dir() / time.strftime("%Y-%m-%d")
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_bytes(data: bytes, suffix: str = "png") -> Path:
    name = time.strftime("%H%M%S") + f"-{int(time.time() * 1e6) % 1000000:06d}"
    p = images_dir() / f"{name}.{suffix.lstrip('.')}"
    p.write_bytes(data)
    return p


# What can read an image off the clipboard, in the order worth trying.
_CLIP = (
    ("wl-paste", ["wl-paste", "--list-types"], ["wl-paste", "--type"]),
    (
        "xclip",
        ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
        ["xclip", "-selection", "clipboard", "-o", "-t"],
    ),
)

# The opening bytes of the formats a clipboard actually carries. A target list
# is a claim; these are the evidence.
_IMAGE_MAGIC = (
    b"\x89PNG",  # PNG
    b"\xff\xd8\xff",  # JPEG, whatever segment opens it
    b"GIF8",  # GIF
    b"BM",  # BMP
    b"RIFF",  # WebP, which is RIFF with WEBP four bytes on
)


def clipboard_help(which=None) -> str:
    """What to install so Ctrl+V can see a picture, or "" when something
    already can."""
    import shutil

    which = which or shutil.which
    if any(which(name) for name, *_argv in _CLIP):
        return ""
    return (
        "no clipboard reader — install xclip (X11) or wl-clipboard "
        "(Wayland) to paste text or an image from the desktop"
    )


def clipboard_image(run=None, which=None) -> bytes | None:
    """The image on the clipboard, or None when there is not one."""
    import shutil

    run = run or subprocess.run
    which = which or shutil.which

    def ask(argv):
        try:
            r = run(argv, capture_output=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    for name, listing, fetch in _CLIP:
        if not which(name):
            continue
        targets = ask(listing)
        if not targets:
            continue
        offered = targets.decode("utf-8", "replace").split()
        for target in offered:
            if not target.lower().startswith("image/"):
                continue
            blob = ask([*fetch, target])
            if blob and blob.startswith(_IMAGE_MAGIC):
                return blob
    return None


def compose(
    text: str, pasted: list[Path], attached: list[Path] | None = None
) -> list[dict]:
    """Your message as ordered parts, or [] when there is nothing to order."""
    attached = attached or []
    if not pasted and not attached:
        return []
    out: list[dict] = []
    at = 0
    for m in _MARKER.finditer(text or ""):
        i = int(m.group(1)) - 1
        if not 0 <= i < len(pasted):
            continue  # a number nobody pasted; leave it as typed
        before = (text or "")[at : m.start()]
        if before.strip():
            out.append({"type": "text", "text": before})
        out.append({"type": "image", "path": pasted[i]})
        # Where it is, beside what it is.
        out.append(
            {
                "type": "text",
                "text": f"[{MARK} {i + 1} {pasted[i]}]",
                "stamp": False,
            }
        )
        at = m.end()
    tail = (text or "")[at:]
    if tail.strip():
        out.append({"type": "text", "text": tail})
    for p in attached:
        out.append({"type": "image", "path": p})
    return out


# The longest edge an image may have on the wire.
MAX_EDGE = 1568

# What can resize a picture, in the order worth trying.
RESIZERS = ("ffmpeg", "magick", "convert")


def dimensions(data: bytes) -> tuple[int, int] | None:
    """`(width, height)` read off the header, or None if it is not an image
    this knows."""
    d = data or b""
    try:
        if d[:8] == b"\x89PNG\r\n\x1a\n" and d[12:16] == b"IHDR":
            w, h = struct.unpack(">II", d[16:24])
            return int(w), int(h)
        if d[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", d[6:10])
            return int(w), int(h)
        if d[:2] == b"BM" and len(d) >= 26:
            w, h = struct.unpack("<ii", d[18:26])
            return abs(int(w)), abs(int(h))
        if d[:4] == b"RIFF" and d[8:12] == b"WEBP":
            if d[12:16] == b"VP8X":
                w = int.from_bytes(d[24:27], "little") + 1
                h = int.from_bytes(d[27:30], "little") + 1
                return w, h
            if d[12:16] == b"VP8 ":
                w = struct.unpack("<H", d[26:28])[0] & 0x3FFF
                h = struct.unpack("<H", d[28:30])[0] & 0x3FFF
                return int(w), int(h)
        if d[:2] == b"\xff\xd8":
            # Walk the segments to the frame header.
            i = 2
            while i + 9 < len(d):
                if d[i] != 0xFF:
                    i += 1
                    continue
                marker = d[i + 1]
                if 0xC0 <= marker <= 0xCF and marker not in (
                    0xC4,
                    0xC8,
                    0xCC,
                ):
                    h, w = struct.unpack(">HH", d[i + 5 : i + 9])
                    return int(w), int(h)
                seg = struct.unpack(">H", d[i + 2 : i + 4])[0]
                i += 2 + seg
    except (struct.error, IndexError, ValueError):
        return None
    return None


def too_big(data: bytes, max_edge: int = MAX_EDGE) -> bool:
    """Whether either edge is over the cap."""
    wh = dimensions(data)
    return bool(wh and max(wh) > max_edge)


def _shrink(data: bytes, max_edge: int, tools) -> bytes | None:
    """A copy no larger than `max_edge` on its longest edge, or None."""
    import shutil
    import tempfile

    for name in tools:
        exe = shutil.which(name)
        if not exe:
            continue
        with tempfile.TemporaryDirectory(prefix="yvsai-fit-") as d:
            src = Path(d) / "in.png"
            dst = Path(d) / "out.png"
            src.write_bytes(data)
            if name == "ffmpeg":
                # -2 keeps the other edge even and
                # proportional; scale's `min(iw,N)` form never
                # enlarges a smaller image.
                argv = [
                    exe,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(src),
                    "-vf",
                    f"scale='if(gt(iw,ih),min(iw,{max_edge}),-2)'"
                    f":'if(gt(iw,ih),-2,min(ih,{max_edge}))'",
                    str(dst),
                ]
            else:
                argv = [
                    exe,
                    str(src),
                    "-resize",
                    f"{max_edge}x{max_edge}>",
                    str(dst),
                ]
            try:
                r = subprocess.run(argv, capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0 and dst.exists():
                out = dst.read_bytes()
                if out and not too_big(out, max_edge):
                    return out
    return None


def fit(data: bytes, max_edge: int = MAX_EDGE, tools=RESIZERS):
    """`data` at a size the provider will take."""
    if not too_big(data, max_edge):
        return data
    return _shrink(data, max_edge, tools)


def _data_url(part: dict) -> str:
    if part.get("type") != "image_url":
        return ""
    url = (part.get("image_url") or {}).get("url") or ""
    return url if url.startswith("data:") else ""


def fit_media(content, max_edge: int = MAX_EDGE, tools=RESIZERS):
    """`content` with every oversized image shrunk, and how many moved."""
    if not isinstance(content, list):
        return content, 0
    out, n = [], 0
    for part in content:
        url = _data_url(part) if isinstance(part, dict) else ""
        if not url:
            out.append(part)
            continue
        head, _, b64 = url.partition(",")
        try:
            raw = base64.b64decode(b64, validate=False)
        except (ValueError, TypeError):
            out.append(part)
            continue
        if not too_big(raw, max_edge):
            out.append(part)
            continue
        wh = dimensions(raw) or (0, 0)
        smaller = _shrink(raw, max_edge, tools)
        n += 1
        if smaller is None:
            out.append(
                {
                    "type": "text",
                    "text": (
                        provenance.system_note(
                            f"[System: an image {wh[0]}x{wh[1]} was here "
                            f"and could not be sent. It is over the "
                            f"{max_edge}-pixel limit this provider takes, and "
                            f"nothing on this machine can resize it. Capture "
                            f"at a smaller size — a headless browser takes a "
                            f"window size — or install ffmpeg.]",
                            kind="fit_media",
                        )
                    ),
                }
            )
            continue
        new_b64 = base64.b64encode(smaller).decode()
        out.append(
            {
                "type": "image_url",
                "image_url": {"url": f"{head},{new_b64}"},
            }
        )
    return out, n
