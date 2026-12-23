"""A picture in the transcript, drawn in block-element cells."""

from __future__ import annotations

import itertools
import os
import stat
import sys
import threading
import time
from pathlib import Path

from yvsai.core import pngread
from yvsai.ui import caps, colours
from yvsai.ui import render as R

INDENT = "  "

THUMB_W, THUMB_ROWS = 160, 24
THUMB_H = 2 * THUMB_ROWS

# A presented file is read whole to be decoded; past this it is not.
FILE_CAP = 32 * 1024 * 1024

_MARK_ROOM = 2

# The cells a picture is drawn in, finest first, and the pixels each carries
# across and down.
TIERS = {"sextants": (2, 3), "quadrants": (2, 2), "halves": (1, 2)}

# What somebody types to pick one, `YVSAI_ASCII`'s escape hatch in another
# room: a terminal cannot be asked which glyphs its font has.
ASK = "YVSAI_PICTURE_CELLS"


def _sextant(m: int) -> str:
    """Unicode leaves out the four the older blocks already have."""
    if m in (0, 21, 42, 63):
        return {0: " ", 21: "▌", 42: "▐", 63: "█"}[m]
    return chr(0x1FB00 + m - 1 - (m > 21) - (m > 42))


GLYPHS = {
    "sextants": "".join(_sextant(m) for m in range(64)),
    "quadrants": " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█",
    "halves": " ▀▄█",
}


def glyphs(env=None) -> str:
    """The tier this terminal draws a picture in."""
    e = os.environ if env is None else env
    asked = (e.get(ASK) or "").strip().lower()
    if asked in TIERS:
        return asked
    if e.get("TERM_PROGRAM") == "vscode":
        return "sextants"
    return "quadrants"


class Picture:
    """What a picture block is drawn from, and what is drawn of it so far."""

    def __init__(
        self,
        label: str,
        path: str,
        subject: str = "",
        size: tuple[int, int] = (1, 1),
        tier: str = "halves",
        decoder=None,
        muted: str = "",
    ) -> None:
        self.label, self.path, self.subject = label, path, subject
        self.size, self.tier = size, tier
        # The part of the label a narrow cap shortens: the file name or
        # the window title, never the verb or the size.
        self.grid = grid(*size, tier)
        self.decoder = decoder  # until the worker has read it
        self.pixels: pngread.Pixels | None = None
        self.flat = False
        self.why = ""
        self.muted = muted
        self.drawn: dict[tuple[int, int], list[str]] = {}
        self.want: tuple[int, int] | None = None
        self.shown: list[str] = []
        self.block = None
        self.transcript = None
        self.lock = threading.Lock()

    def key(self, cols: int) -> tuple[int, int]:
        """The size, in pixels at the tier's grain, it is drawn at in a window
        `cols` wide with the room `room()` gives."""
        return _target(*self.grid, cols, self.tier, room())

    def cells(self, cols: int) -> int:
        return -(-self.key(cols)[0] // TIERS[self.tier][0])

    def rows(self, cols: int) -> int:
        return -(-self.key(cols)[1] // TIERS[self.tier][1])


class Cap:
    """The picture's head row, remembered so the re-bake redraws it."""

    __slots__ = ("pic",)

    def __init__(self, pic: Picture) -> None:
        self.pic = pic

    def line(self, t, cols: int) -> str:
        pw = self.pic.cells(cols)
        room_ = max(4, cols - len(INDENT) - _MARK_ROOM)
        label = _fit_label(self.pic, room_ - 6)
        want = R.visible_len(label) + 6
        width = min(room_, max(pw, want))
        rule = caps.rule(caps.CAPS[0], label, "━", caps.CAPS[1], width)
        return f"{INDENT}{R._ansi(t.border)}{rule}{R.RESET} ⋯"


def _elide_cells(text: str, cells: int) -> str:
    """`text` cut in the middle to `cells` cells, both ends kept."""
    if R.visible_len(text) <= cells:
        return text
    keep = max(1, cells - 1)
    head = R._cut_cells(text, keep // 2)
    tail, used = "", 0
    for ch in reversed(text):
        w = R.visible_len(ch)
        if used + w > keep - R.visible_len(head):
            break
        tail, used = ch + tail, used + w
    return head + "…" + tail


def _fit_label(pic: Picture, cells: int) -> str:
    """The cap's words in `cells`: the subject shortened first, since
    `caps.rule` drops a label that does not fit and a cap without its words
    names nothing; then, past that, the end cut."""
    label = pic.label
    over = R.visible_len(label) - cells
    if over > 0 and pic.subject and pic.subject in label:
        keep = max(4, R.visible_len(pic.subject) - over)
        label = label.replace(pic.subject, _elide_cells(pic.subject, keep), 1)
    if R.visible_len(label) > cells:
        label = R._cut_cells(label, max(1, cells - 1)) + "…"
    return label


def grid(w: int, h: int, tier: str) -> tuple[int, int]:
    """What a `w`×`h` picture is kept as, in pixels: its footprint at the
    tier's grain."""
    sx, sy = TIERS[tier]
    pw, ph = pngread.fit(w, h, THUMB_W, THUMB_H)
    return sx * pw, max(1, round(ph * sy / 2))


_STEP = 24
_FLAT_SAME, _FLAT_SMOOTH = 0.5, 0.2
_FLAT_PAIRS = 64


def flat(px: pngread.Pixels) -> bool:
    """Whether `px` is a few flat colours with hard edges (a chart, a
    screenshot, a diagram) rather than a photograph."""
    w, h, rgb, shown = px.w, px.h, px.rgb, px.alpha
    cells = [
        None if shown is not None and not shown[i] else rgb[3 * i : 3 * i + 3]
        for i in range(w * h)
    ]
    same = smooth = pairs = 0
    for y in range(h):
        row = cells[y * w : (y + 1) * w]
        below = cells[(y + 1) * w : (y + 2) * w]
        across = zip(row, row[1:], strict=False)
        down = zip(row, below, strict=False)  # nothing below the last row
        for a, b in itertools.chain(across, down):
            pairs += 1
            if a == b:
                same += 1
            elif a is not None and b is not None:
                d = max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))
                if d <= _STEP:
                    smooth += 1
    if pairs < _FLAT_PAIRS:
        return False
    return same >= _FLAT_SAME * pairs and smooth <= _FLAT_SMOOTH * pairs


def _target(
    w: int, h: int, cols: int, tier: str, max_rows: int | None = None
) -> tuple[int, int]:
    """The size in pixels a `w`×`h` picture is drawn at in `cols` cells and at
    most `max_rows` rows: its own, or smaller to fit, never larger, and a whole
    number of cells across."""
    sx, sy = TIERS[tier]
    across = max(1, cols - len(INDENT) - _MARK_ROOM) * sx
    tw, th = w, h
    if tw > across:
        tw, th = across, max(1, round(h * across / w))
    if max_rows is not None and th > max_rows * sy:
        th = max_rows * sy
        tw = max(1, round(w * th / h))
    if tw % sx:
        tw += sx - tw % sx
    return tw, th


# The terminal's rows a picture leaves to everything else: the composer and its
# status line, the cap, and a few rows of the conversation above.
_CHROME, _FEWEST = 8, 6


def _lines() -> int:
    """The terminal's height."""
    try:
        return os.get_terminal_size(sys.__stdout__.fileno()).lines
    except (AttributeError, OSError, ValueError):
        return 40


def room() -> int:
    """The rows a picture may take in this window: `THUMB_ROWS` at most, and
    never so many that the composer and the row it answers go."""
    return max(_FEWEST, min(THUMB_ROWS, _lines() - _CHROME))


def _scaled(
    px: pngread.Pixels, w: int, h: int, flat: bool = False
) -> pngread.Pixels:
    """A copy at `w`×`h` from boxes of `px`: the mean of each, or for a flat
    picture the stroke in it (`pngread` ink); `px` itself when nothing moves.
    """
    if (w, h) == (px.w, px.h):
        return px
    rgb = bytearray()
    alpha = bytearray()
    src, sa = px.rgb, px.alpha
    for oy in range(h):
        y0 = oy * px.h // h
        y1 = max(y0 + 1, (oy + 1) * px.h // h)
        for ox in range(w):
            x0 = ox * px.w // w
            x1 = max(x0 + 1, (ox + 1) * px.w // w)
            rs, gs, bs = bytearray(), bytearray(), bytearray()
            seen = 0
            for y in range(y0, y1):
                base = y * px.w
                for x in range(x0, x1):
                    seen += 1
                    i = base + x
                    if sa is not None and not sa[i]:
                        continue
                    rs.append(src[3 * i])
                    gs.append(src[3 * i + 1])
                    bs.append(src[3 * i + 2])
            n = len(rs)
            if not n:
                rgb += b"\0\0\0"
            elif (
                flat
                and max(
                    max(rs) - min(rs), max(gs) - min(gs), max(bs) - min(bs)
                )
                >= pngread.INK_SPREAD
            ):
                rgb += pngread._ink(bytes(rs), bytes(gs), bytes(bs))
            else:
                rgb += bytes((sum(rs) // n, sum(gs) // n, sum(bs) // n))
            # A flat picture's box is shown when any of it is, as
            # `pngread` samples one: over a transparent ground its
            # strokes are all it has.
            alpha.append(1 if n * 2 >= seen or (flat and n) else 0)
    return pngread.Pixels(
        w, h, bytes(rgb), None if all(alpha) else bytes(alpha)
    )


def _sgr(c: tuple[int, int, int]) -> str:
    r, g, b = c
    if r == 1 and g == 2:
        # `#0102NN` is a role sentinel; a pixel that colour would be
        # recoloured to the theme. One step of green is not visible.
        g = 3
    return f"{r};{g};{b}"


def _mean(cs) -> tuple[int, int, int]:
    n = len(cs)
    return (
        sum(c[0] for c in cs) // n,
        sum(c[1] for c in cs) // n,
        sum(c[2] for c in cs) // n,
    )


# A cell whose pixels spread no more than this in any channel is drawn as one
# colour.
_SOLID = 0


def _split(cs: list) -> tuple[int, tuple, tuple]:
    """(mask, on, off) for a cell's pixels, all shown: the two colours that
    leave the least squared error, split along the channel they spread most in,
    and which pixels take the first."""
    n = len(cs)
    spread = [max(c[k] for c in cs) - min(c[k] for c in cs) for k in range(3)]
    if max(spread) <= _SOLID:
        return 0, (0, 0, 0), _mean(cs)
    axis = spread.index(max(spread))
    order = sorted(range(n), key=lambda i: cs[i][axis])
    tr = sum(c[0] for c in cs)
    tg = sum(c[1] for c in cs)
    tb = sum(c[2] for c in cs)
    tq = sum(c[0] * c[0] + c[1] * c[1] + c[2] * c[2] for c in cs)
    sr = sg = sb = sq = 0
    best, cut = None, 1
    for k in range(1, n):
        c = cs[order[k - 1]]
        sr += c[0]
        sg += c[1]
        sb += c[2]
        sq += c[0] * c[0] + c[1] * c[1] + c[2] * c[2]
        low = sq - (sr * sr + sg * sg + sb * sb) / k
        m = n - k
        high = (tq - sq) - (
            (tr - sr) ** 2 + (tg - sg) ** 2 + (tb - sb) ** 2
        ) / m
        if best is None or low + high < best:
            best, cut = low + high, k
    off = [cs[i] for i in order[:cut]]
    on = [cs[i] for i in order[cut:]]
    mask = 0
    for i in order[cut:]:
        mask |= 1 << i
    return mask, _mean(on), _mean(off)


_DEFAULT = "D"


def rows(
    px: pngread.Pixels,
    cols: int,
    tier: str | None = None,
    flat: bool = False,
    max_rows: int | None = None,
) -> list[str]:
    """The picture as rows of ANSI in `tier`'s cells, `px` being pixels at that
    tier's grain: each row exactly as wide in cells as the picture plus its
    indent, each ending at the default state."""
    tier = tier or glyphs()
    w, h = _target(px.w, px.h, cols, tier, max_rows)
    return _emit(_scaled(px, w, h, flat), tier)


def _emit(px: pngread.Pixels, tier: str) -> list[str]:
    """`px`, a whole number of cells across, as rows of ANSI."""
    sx, sy = TIERS[tier]
    table = GLYPHS[tier]
    full = (1 << (sx * sy)) - 1
    w, h = px.w, px.h
    src, shown = px.rgb, px.alpha
    out: list[str] = []
    for top in range(0, h, sy):
        parts = [INDENT]
        fg = bg = _DEFAULT
        for left in range(0, w, sx):
            cs, bits = [], 0
            hidden = False
            for r in range(sy):
                y = top + r
                for c in range(sx):
                    i = y * w + left + c
                    if y >= h or (shown is not None and not shown[i]):
                        hidden = True
                        continue
                    bits |= 1 << (r * sx + c)
                    cs.append((src[3 * i], src[3 * i + 1], src[3 * i + 2]))
            if not cs:
                options = [(" ", None, _DEFAULT)]
            elif hidden:
                options = [(table[bits], _sgr(_mean(cs)), _DEFAULT)]
            else:
                mask, on, off = _split(cs)
                if mask == 0:
                    c = _sgr(off)
                    options = [(" ", None, c), (table[full], c, None)]
                else:
                    a, b = _sgr(on), _sgr(off)
                    options = [(table[mask], a, b), (table[full ^ mask], b, a)]
                    if not mask & 1:
                        options.reverse()
            best = min(
                options,
                key=lambda o: (
                    (o[1] is not None and o[1] != fg)
                    + (o[2] is not None and o[2] != bg)
                ),
            )
            glyph, want_fg, want_bg = best
            sgr = []
            if want_fg is not None and want_fg != fg:
                sgr.append("39" if want_fg == _DEFAULT else f"38;2;{want_fg}")
                fg = want_fg
            if want_bg is not None and want_bg != bg:
                sgr.append("49" if want_bg == _DEFAULT else f"48;2;{want_bg}")
                bg = want_bg
            if sgr:
                parts.append(f"\x1b[{';'.join(sgr)}m")
            parts.append(glyph)
        parts.append(R.RESET)
        out.append("".join(parts))
    return out


def cannot(depth=None) -> str:
    """Why a picture cannot be drawn on this terminal, or ""."""
    if caps.ASCII_ON:
        return "this terminal asked for ASCII"
    d = depth or colours.detect()
    if d is colours.Depth.NONE:
        return "colour is off"
    if d is colours.Depth.C16:
        return "this terminal shows 16 colours"
    return ""


def _clean(text: str) -> str:
    """A label's words with every control and escape taken out: a file name, or
    a window title a program on the private screen chose."""
    return R._CONTROLS.sub("", R._ESCAPES.sub("", str(text or ""))).strip()


def _label(display: str, header: str, view: dict) -> tuple[str, str]:
    path = str(view.get("path") or "")
    subject = _clean(header) if header and header != path else ""
    if not subject or os.sep in subject:
        # A file name is any bytes but `/` and NUL: an OSC that
        # retitles the window or an SGR is as good a name as any.
        subject = _clean(Path(path).name)
    subject = R.elide(subject, 40)
    dims = view.get("dims") or (0, 0)
    verb = _clean(display).lower() or "file"
    label = _clean(f"{verb} · picture · {subject} {dims[0]}×{dims[1]}")
    return label, subject


def _read(path: str) -> bytes:
    """The file's bytes, if it is a regular file under `FILE_CAP`."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise pngread.Refused("not a regular file", damaged=True)
        os.set_blocking(fd, True)
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(FILE_CAP + 1)
    finally:
        os.close(fd)
    if len(data) > FILE_CAP:
        raise pngread.Refused("too large to draw")
    return data


def show(display: str, header: str, view: dict, t) -> None:
    """Put up the picture a `file` view names, under the row just drawn."""
    tr = R._transcript
    dims = view.get("dims")
    path = str(view.get("path") or "")
    if tr is None or not dims or not path:
        return
    open_ = view.get("picture") == "open"
    label, subject = _label(display, header, view)
    why = cannot()
    decoder = None
    if not why:
        try:
            data = _read(path)
            if data[:8] != pngread.SIGNATURE:
                why = "only PNG is drawn here"
            else:
                decoder = pngread.decode(data)
        except pngread.Refused as e:
            if e.damaged:
                return
            why = str(e)
        except OSError:
            return
    if decoder is None:
        if open_:
            _placeholder(label, why, t)
        return
    R.end_batch()
    R.group("trail")
    if open_:
        tr.collapse_all("picture")
    pic = Picture(
        label,
        path,
        subject,
        (decoder.w, decoder.h),
        glyphs(),
        decoder,
        R._ansi(t.muted),
    )
    cols = R.width()
    cap = Cap(pic)
    # Every row opens the file, at any size the re-bake draws it at
    clean = _clean(path) == path
    tall = -(-pic.grid[1] // TIERS[pic.tier][1])
    pic.want = pic.key(cols)
    pic.shown = [_waiting(pic, cols)]
    blk = tr.add_block(
        "picture",
        pic.shown,
        cap.line(t, cols),
        source=[pic],
        targets={i: path for i in range(tall)} if clean else {},
    )
    pic.block, pic.transcript = blk, tr
    tr.remember(blk.anchor, cap)
    if open_:
        # Opened by the program, not by a user
        tr.toggle(blk)
        blk.reopened = False
    _kick(pic)


def _waiting(pic: Picture, cols: int) -> str:
    return _say(pic, f"{caps.MARKS['box_empty'][0]} drawing…", cols)


def _say(pic: Picture, text: str, cols: int) -> str:
    """One muted row in the block, cut at the window."""
    room_ = max(8, cols - len(INDENT))
    if R.visible_len(text) > room_:
        text = R._cut_cells(text, room_ - 1) + "…"
    return f"{INDENT}{pic.muted}{text}{R.RESET}"


def _placeholder(label: str, why: str, t) -> None:
    """One line where an open picture would have been."""
    R.end_batch()
    R.group("trail")
    mark = caps.MARKS["box_empty"][0]
    text = f"{mark} {label} · not drawn: {why}"
    room_ = max(8, R.width() - len(INDENT))
    if R.visible_len(text) > room_:
        text = R._cut_cells(text, room_ - 1) + "…"
    R.w(f"{INDENT}{R._ansi(t.muted)}{text}{R.RESET}\n")
    R.flush()


# -- the worker ---------------------------------------------------------------

_INK_POINTS = 8

_KEEP = 2

_jobs: list[Picture] = []
_jobs_lock = threading.Lock()
_worker: threading.Thread | None = None


def _kick(pic: Picture) -> None:
    global _worker
    with _jobs_lock:
        if pic not in _jobs:
            _jobs.append(pic)
        if _worker is None:
            _worker = threading.Thread(
                target=_run, name="picture", daemon=True
            )
            _worker.start()


def _run() -> None:
    global _worker
    while True:
        with _jobs_lock:
            if not _jobs:
                _worker = None
                return
            pic = _jobs.pop(0)
        try:
            _serve(pic)
        except Exception:  # noqa: BLE001
            pic.why = pic.why or "could not be drawn"
            pic.pixels = None
            with pic.lock:
                pic.drawn.clear()
            try:
                _serve(pic)
            except Exception:  # noqa: BLE001
                pass


def settle(timeout: float = 10.0) -> bool:
    """Wait until nothing is left to read or draw."""
    deadline = time.monotonic() + timeout
    while True:
        with _jobs_lock:
            w = _worker
        if w is None:
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        w.join(left)


def looks(d: pngread.Decoded, tier: str) -> pngread.Pixels:
    """What `flat` reads: the picture's own pixels at the grain it is kept at,
    never more of them than it has."""
    gw, gh = grid(d.w, d.h, tier)
    return d.points(min(gw, d.w), min(gh, d.h))


def _decode(pic: Picture) -> None:
    """Read the picture into what it is kept as, once: points to tell a flat
    picture from a photograph, then the sampling that one asks for."""
    d, pic.decoder = pic.decoder, None
    if d is None:
        pic.why = pic.why or "could not be read"
        return
    try:
        pic.flat = flat(looks(d, pic.tier))
        if pic.flat:
            pic.pixels = d.sample(*pic.grid, points=_INK_POINTS, ink=True)
        else:
            pic.pixels = d.sample(*pic.grid)
    except pngread.Refused as e:
        pic.why = str(e)


def _draw(pic: Picture, key: tuple[int, int]) -> list[str]:
    """The picture's rows at `key`, or the one row saying why not."""
    if pic.pixels is None:
        cols = key[0] // TIERS[pic.tier][0] + len(INDENT) + _MARK_ROOM
        return [
            _say(
                pic,
                f"{caps.MARKS['box_empty'][0]} not drawn: "
                f"{pic.why or 'could not be read'}",
                cols,
            )
        ]
    return _emit(_scaled(pic.pixels, *key, pic.flat), pic.tier)


def _gone(pic: Picture) -> bool:
    """Whether the block the picture was shown in has left the screen: `/new`,
    `/rewind` or a trim at the cap."""
    tr, blk = pic.transcript, pic.block
    return tr is None or blk is None or tr.blocks.get(blk.anchor) is not blk


def _serve(pic: Picture) -> None:
    if _gone(pic):
        pic.decoder = None
        return
    if pic.pixels is None and not pic.why:
        _decode(pic)
    while True:
        key = pic.want
        if key is None:
            return
        with pic.lock:
            got = pic.drawn.get(key)
        if got is None:
            got = _draw(pic, key)
            with pic.lock:
                pic.drawn[key] = got
                for old in list(pic.drawn)[:-_KEEP]:
                    del pic.drawn[old]
        tr, blk = pic.transcript, pic.block
        if pic.want != key:
            continue
        if tr is not None and blk is not None:
            if tr.redraw_block(blk, got, lambda k=key: pic.want == k):
                pic.shown = got
        if pic.want == key:
            return


def rebake(source, cols: int) -> list[str]:
    """A picture block's body at `cols`, for `render.rebake_body`, on the
    screen's thread."""
    pic = (source or [None])[0]
    if not isinstance(pic, Picture):
        return []
    key = pic.key(cols)
    with pic.lock:
        pic.want = key
        got = pic.drawn.get(key)
    if got is not None:
        pic.shown = got
        return got
    _kick(pic)
    cells = cols - _MARK_ROOM
    return [R._crop_ansi(r, cells) + R.RESET for r in pic.shown] or [
        _waiting(pic, cols)
    ]
