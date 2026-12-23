"""The feed in steps: the reads, searches and listings of one step of the work,
folded into one row that says what the model is doing.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

from yvsai.ui.theme import Theme

# The columns a step's rows are drawn in from, past the rail.
INDENT = 3
# One revolution of the live row's spinner.
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
# The mark under the live row that names the call in flight.
CALL_MARK = "↳"
# What an open step's head ends with, where a folded one says `⋯`.
OPEN_MARK = "⌄"
WAITING = "working on the next step"
THINKING = "thinking"
THINKING_LONG = "almost done thinking"
LONG_THOUGHT = 15.0

# What reads the `feed` setting. A terminal installs its own (`Repl.run`).
_mode = lambda: "calls"  # noqa: E731

_lock = threading.RLock()
_step: dict | None = None
# Where thoughts drawn since the last boundary begin: a step that opens after
# them takes them in, since the thought is the step's.
_pending: int | None = None
# The call about to be drawn, from `note_call`.
_call: dict | None = None
# A count of rounds, so calls of one round stay in one step whatever their
# descriptions say.
_round = 0
_in_call = False


def set_mode_reader(fn) -> None:
    """Install what says `steps` or `calls`."""
    global _mode
    _mode = fn


def active() -> bool:
    from yvsai.ui import render

    if render._transcript is None:
        return False
    try:
        return str(_mode() or "steps") == "steps"
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- folding


_SEARCH = frozenset(
    {"find", "grep", "rg", "ag", "ack", "locate", "which", "whereis"}
)
_READ = frozenset(
    {
        "cat",
        "head",
        "tail",
        "less",
        "more",
        "wc",
        "stat",
        "file",
        "strings",
        "jq",
        "awk",
        "cut",
        "sort",
        "uniq",
        "tr",
    }
)
_LIST = frozenset({"ls", "tree", "du"})
_QUIET = frozenset({"echo", "printf", "true", "false", ":"})
_SPLIT = re.compile(r"\|\||&&|[|;\n]")
_FIND_ACTS = re.compile(r"^-(?:exec|execdir|ok|okdir|delete|fprint\S*|fls)$")
_REDIRECT = re.compile(r"(\d*)(>>?|<)\s*(\S+)")


def _bash_kind(command: str) -> str | None:
    cmd = str(command or "").strip()
    if not cmd or "$(" in cmd or "`" in cmd or "<<" in cmd:
        return None
    for m in _REDIRECT.finditer(cmd):
        op, target = m.group(2), m.group(3)
        if op == "<":
            continue
        if target not in ("/dev/null", "&1", "&2"):
            return None
    seen: set[str] = set()
    for part in _SPLIT.split(cmd):
        words = part.strip().split()
        if not words:
            continue
        head = words[0]
        if head in _QUIET:
            continue
        if head not in _SEARCH | _READ | _LIST:
            return None
        if head == "sort" and any(
            w.startswith("-o") or w.startswith("--output") for w in words
        ):
            return None
        if head == "find" and any(_FIND_ACTS.match(w) for w in words[1:]):
            return None
        seen.add(head)
    if not seen:
        return None
    if seen & _SEARCH:
        return "search"
    if seen & _LIST:
        return "list"
    return "read"


def classify(fn: str, args: dict | None) -> str | None:
    """How a call folds into a step, or None for a row of its own."""
    fn = str(fn or "")
    args = args if isinstance(args, dict) else {}
    if fn == "read_file":
        return "read"
    if fn in ("grep", "glob"):
        return "search"
    if fn == "list_dir":
        return "list"
    if fn == "bash":
        if args.get("background"):
            return None
        return _bash_kind(str(args.get("command", "") or "")) or "command"
    if fn == "memory_read":
        return "memread"
    if fn in ("memory_search", "memory_list"):
        return "memsearch"
    if fn == "todo":
        return "silent"
    if "__" in fn:
        server = fn.split("__", 1)[0]
        return f"mcp:{server}" if server else None
    return None


# The verb a description written for the model opens with.
_GERUND = {
    "Read": "Reading",
    "Grep": "Searching for",
    "Glob": "Finding",
    "List": "Listing",
    "Bash": "Running",
    "Write": "Writing",
    "Update": "Editing",
    "Fetch": "Fetching",
    "Web": "Searching the web for",
    "Memory": "Looking in memory for",
    "Todo": "Updating the todo",
}


def filled(display: str, header: str) -> str:
    from yvsai.ui import fog

    verb = fog.verb_for(display)
    word = _GERUND.get(verb, f"Using {verb}")
    head = fog._flat(str(header or "")).strip()
    if verb == "Todo":
        return word
    return f"{word} {head}".strip() if head else word


# ------------------------------------------------------------------ rows


_NOUNS = {
    "command": ("ran", "command", "commands"),
    "read": ("read", "file", "files"),
    "search": ("searched", "pattern", "patterns"),
    "list": ("listed", "directory", "directories"),
    "memread": ("recalled", "memory", "memories"),
}
_LIVE = {
    "command": ("command", "commands"),
    "read": ("read", "reads"),
    "search": ("search", "searches"),
    "list": ("listing", "listings"),
    "memread": ("memory read", "memory reads"),
    "memsearch": ("memory search", "memory searches"),
}
_ORDER = ("command", "read", "search", "list", "memread", "memsearch")


def _servers(counts: dict) -> list[tuple[str, int]]:
    return [
        (k[4:], n) for k, n in counts.items() if k.startswith("mcp:") and n
    ]


def done_words(counts: dict) -> list[str]:
    out: list[str] = []
    for k in _ORDER:
        n = counts.get(k, 0)
        if not n:
            continue
        if k == "memsearch":
            out.append("searched memories")
            continue
        verb, one, many = _NOUNS[k]
        out.append(f"{verb} {n} {one if n == 1 else many}")
    for server, n in _servers(counts):
        out.append(f"called {server} {n} time{'' if n == 1 else 's'}")
    return out


def live_words(counts: dict) -> list[str]:
    """The running counts under the live row: `3 reads · 1 search`."""
    out: list[str] = []
    for k in _ORDER:
        n = counts.get(k, 0)
        if n:
            one, many = _LIVE[k]
            out.append(f"{n} {one if n == 1 else many}")
    for server, n in _servers(counts):
        out.append(f"{n} {server} call{'' if n == 1 else 's'}")
    return out


def _secs(s: float) -> str:
    if s < 1:
        return ""
    if s < 60:
        return f"{s:.0f}s"
    from yvsai.core.clock import took

    return took(s)


@dataclass(slots=True)
class StepRow:
    """A step's head, and all that is kept of it, so a resize draws it again
    (`render.rebake_row`)."""

    live: bool
    doing: str = ""
    current: str = ""
    counts: dict = field(default_factory=dict)
    fails: int = 0
    denied: int = 0
    calls: int = 0
    secs: float = 0.0
    phase: int = 0
    hold: str = ""
    # Seconds since the last call landed, while nothing is in flight and
    # the model is the one working; None while a call runs.
    waiting: float | None = None
    # Seconds the model has been thinking inside this step; None when it is
    # not.
    thinking: float | None = None

    def line(self, t: Theme, cols: int) -> str:
        from yvsai.ui import render

        return render._render_to_line(markup(self, t, cols))


def markup(row: StepRow, t: Theme, cols: int) -> str:
    """The step's head as rich markup, every row exactly `cols` cells."""
    from yvsai.ui import fog
    from yvsai.ui.render import esc, visible_len

    g = fog.GUTTER
    room = max(4, cols - len(g) - 2)
    fail = f"{row.fails} ✗" if row.fails else ""
    if row.live:
        clock = row.hold or _secs(row.secs) or "…"
        spin = SPIN[row.phase % len(SPIN)]
        text_room = max(1, room - visible_len(clock) - 1)
        doing, more = _two_rows(fog._flat(row.doing), text_room, room)
        gap = " " * max(1, room - visible_len(doing) - visible_len(clock))
        head = (
            f"[{t.border}]{g}[/][{t.accent}]{spin}[/] "
            f"[{t.text}]{esc(doing)}[/]{gap}[{t.muted}]{esc(clock)}[/]"
        )
        if more:
            pad = " " * max(0, room - visible_len(more))
            head += f"\n[{t.border}]{g}[/]  [{t.text}]{esc(more)}{pad}[/]"
        lead = f"  {CALL_MARK} "
        tail = live_words(row.counts)
        if row.denied:
            tail.append(f"{row.denied} denied")
        if fail:
            tail.append(fail)
        tail_s = ("  · " + " · ".join(tail)) if tail else ""
        wide = room + 2
        avail = max(1, wide - len(lead))
        if visible_len(tail_s) > avail // 2:
            tail_s = fog._crop_tail(tail_s, avail // 2)
        now = fog._flat(row.current)
        if row.thinking is not None:
            now = THINKING if row.thinking < LONG_THOUGHT else THINKING_LONG
            if row.thinking >= 1:
                now += f" · {_secs(row.thinking)}"
        elif row.waiting is not None:
            now = WAITING
            if row.waiting >= 1:
                now += f" · {_secs(row.waiting)}"
        cur = fog._elide(now, max(1, avail - visible_len(tail_s)))
        sub = fog._cut(f"{lead}{cur}{tail_s}", wide)
        pad = " " * max(0, wide - visible_len(sub))
        # The failure count keeps its tone on the second row too, so
        # under NO_COLOR the ✗ and its number still say it.
        sub_m = esc(sub + pad)
        if fail and fail in sub_m:
            a, _, b = sub_m.rpartition(esc(fail))
            sub_m = (
                f"[{t.muted}]{a}[/][{t.error}]{esc(fail)}[/][{t.muted}]{b}[/]"
            )
        else:
            sub_m = f"[{t.muted}]{sub_m}[/]"
        return f"{head}\n[{t.border}]{g}[/]{sub_m}"
    words = done_words(row.counts) or [
        f"{row.calls} call{'' if row.calls == 1 else 's'}"
    ]
    words[0] = words[0][:1].upper() + words[0][1:]
    clock = _secs(row.secs)
    deny = f"{row.denied} denied" if row.denied else ""
    ends = [x for x in (deny, fail, clock) if x]
    end_s = "".join(f" · {x}" for x in ends) + " ⋯"
    # Shed whole counts from the end, never half of one: `listed 1…` says a
    # number and loses what it counts.
    fit = max(1, room - visible_len(end_s))
    shown = list(words)
    body = " · ".join(shown)
    while len(shown) > 1 and visible_len(body) > fit:
        shown.pop()
        body = " · ".join(shown) + " · …"
    body = fog._crop_words(body, fit)
    mark = "✗" if row.calls and row.fails >= row.calls else "⧫"
    colour = t.error if mark == "✗" else t.ok
    pad = " " * max(0, room - visible_len(body) - visible_len(end_s))
    out = f"[{t.border}]{g}[/][{colour}]{mark}[/] [{t.text}]{esc(body)}[/]"
    if deny:
        out += f"[{t.muted}] · {esc(deny)}[/]"
    if fail:
        out += f"[{t.muted}] · [/][{t.error}]{esc(fail)}[/]"
    if clock:
        out += f"[{t.muted}] · {esc(clock)}[/]"
    return out + f"[{t.muted}] ⋯{pad}[/]"


def _two_rows(text: str, first: int, second: int) -> tuple[str, str]:
    """`text` on at most two rows, `first` cells then `second`."""
    from yvsai.ui import fog
    from yvsai.ui.render import visible_len

    text = " ".join(str(text or "").split())
    if visible_len(text) <= first:
        return text, ""
    # Read no further than two rows and a little
    text = fog._cut(text, first + second + 8)
    line, rest = "", text
    at, used = 0, 0
    for i, ch in enumerate(text):
        if ch == " ":
            if used > first:
                break
            at = i
        used += visible_len(ch)
    if at > 0:
        line, rest = text[:at], text[at + 1 :]
    else:
        line = fog._cut(text, first)
        rest = text[len(line) :].lstrip()
    return line, fog._crop_words(rest, second)


def _indent(line: str) -> str:
    """A row of a step's body, one level in, past the rail."""
    if line == "":
        return line
    at = line.find("┆ ")
    if at < 0:
        return " " * INDENT + line
    at += 2
    return line[:at] + " " * INDENT + line[at:]


class StepBody:
    """What a step's body is: its calls and thoughts, each a unit of the rows
    today's feed drew for it, so the step draws them again at a new width and
    each keeps its own fold."""

    def __init__(self, t: Theme, cols: int) -> None:
        self.t = t
        self.cols = cols
        self.units: list[dict] = []
        self.block = None

    # -- composing

    def _ordered(self) -> list[dict]:
        return [u for u in self.units if u["failed"]] + [
            u for u in self.units if not u["failed"]
        ]

    def compose(self) -> list[str]:
        out: list[str] = []
        for u in self._ordered():
            for _line, _src, blk, text in u["parts"]:
                shown = blk.render() if blk is not None else text
                out.extend(_indent(r) for r in shown.split("\n"))
        return out

    def child_at(self, off: int):
        """The child block whose head is on body row `off`, or None."""
        row = 0
        for u in self._ordered():
            for _line, _src, blk, text in u["parts"]:
                shown = blk.render() if blk is not None else text
                n = shown.count("\n") + 1
                if row <= off < row + n:
                    if blk is None:
                        return None
                    head = blk.header().count("\n") + 1
                    return blk if off < row + head else None
                row += n
        return None

    def children(self) -> list:
        return [
            blk for u in self.units for _l, _s, blk, _t in u["parts"] if blk
        ]

    # -- drawing again

    def redraw(self, cols: int) -> list[str]:
        """Every row at `cols` (the band's width): a remembered row drawn again
        at the step's inner width, an open child's body too, a folded one's
        owed until it is opened."""
        self.cols = cols
        for u in self.units:
            self._redraw_unit(u)
        return self.compose()

    def adopt(self, unit: dict) -> None:
        """Take a unit in."""
        self.units.append(unit)
        self._redraw_unit(unit)

    def _redraw_unit(self, u: dict) -> None:
        from yvsai.ui import fog, render

        inner = max(20, self.cols - INDENT)
        parts = []
        for line, src, blk, text in u["parts"]:
            if src is not None:
                try:
                    drawn = render.rebake_row(src, self.t, inner)
                except Exception:  # noqa: BLE001
                    drawn = text
                if isinstance(drawn, list):
                    drawn = "\n".join(drawn)
                text = drawn
                if blk is not None:
                    blk.summary = drawn
            elif blk is None and render.visible_len(text) > inner:
                # A row nothing remembers: cropped to the room
                # it has.
                text = render._render_to_line(
                    render.esc(fog._cut(render.plain_text(text), inner))
                )
            if blk is not None and blk.source:
                if blk.collapsed:
                    blk.owed = True
                else:
                    self._draw_child(blk, inner)
            parts.append((line, src, blk, text))
        u["parts"] = parts

    def _draw_child(self, blk, inner: int) -> None:
        from yvsai.ui import render

        try:
            blk.lines = render.rebake_body(blk.source, self.t, inner, blk.kind)
        except Exception:  # noqa: BLE001
            pass
        blk.owed = False

    def toggled(self, blk) -> None:
        """A child opened or folded: draw it if it is owed, then the step's own
        rows again."""
        if not blk.collapsed and blk.owed:
            self._draw_child(blk, max(20, self.cols - INDENT))
        if self.block is not None:
            self.block.lines = self.compose()


# ------------------------------------------------------------- the state


def new_round() -> None:
    """A model reply begins: its calls are one round."""
    global _round
    with _lock:
        _round += 1


def note_call(fn: str, args: dict | None, doing: str, given: bool) -> None:
    """The call about to be drawn, and its description."""
    global _call
    with _lock:
        _call = {
            "fn": str(fn or ""),
            "kind": classify(fn, args),
            "doing": " ".join(str(doing or "").split()),
            "given": bool(given),
        }


def _quiet(a: int, b: int, kinds=()) -> bool:
    from yvsai.ui import render

    tr = render._transcript
    with tr._lock:
        if a > b or b > len(tr.lines):
            return False
        for i in range(a, b):
            blk = tr.blocks.get(i)
            if blk is not None:
                if blk.kind not in kinds:
                    return False
                continue
            if tr.lines[i] not in ("", "\x00drop"):
                return False
    return True


def _live_row() -> StepRow:
    s = _step
    from yvsai.ui import render

    return StepRow(
        live=True,
        doing=s["doing"],
        current=s["current"],
        counts=dict(s["counts"]),
        fails=s["fails"],
        denied=s.get("denied", 0),
        calls=s["calls"],
        secs=time.monotonic() - s["t0"],
        phase=s["phase"],
        hold=render._live_hold,
        waiting=(
            None
            if s.get("since") is None
            else max(0.0, time.monotonic() - s["since"])
        ),
        thinking=(
            None
            if s.get("thinking") is None
            else max(0.0, time.monotonic() - s["thinking"])
        ),
    )


def _draw_head() -> None:
    from yvsai.ui import render

    s = _step
    blk = s["blk"]
    row = _live_row()
    try:
        blk.summary = row.line(s["t"], render.width())
    except Exception:  # noqa: BLE001
        return
    render._transcript.remember(blk.anchor, row)
    render._transcript.refresh(blk)


def _open(t: Theme, at: int) -> None:
    """Open a step at line `at`, taking in what is already there."""
    global _step, _pending
    from yvsai.ui import render

    tr = render._transcript
    body = StepBody(t, render.width())
    for part in tr.take_from(at):
        body.adopt(_unit([part], failed=False))
    _step = {
        "t": t,
        "body": body,
        "doing": _call["doing"] if _call else "",
        "key": (_call["doing"] if _call and _call["given"] else ""),
        "round": _round,
        "current": "",
        "counts": {},
        "fails": 0,
        "denied": 0,
        "calls": 0,
        "t0": time.monotonic(),
        "last": time.monotonic(),
        "phase": 0,
        "blk": None,
    }
    row = _live_row()
    blk = tr.add_block(
        "step", body.compose(), row.line(t, render.width()), source=body
    )
    for child in body.children():
        child.parent = blk
    body.block = blk
    _step["blk"] = blk
    tr.remember(blk.anchor, row)
    _pending = None


def _unit(parts: list, failed: bool) -> dict:
    return {
        "failed": failed,
        "parts": [
            (ln, src, blk, ln if blk is None else "") for ln, src, blk in parts
        ],
    }


def begin_call(t: Theme, display: str, header: str) -> bool:
    """A call is about to be drawn."""
    from yvsai.ui import fog, render

    with _lock:
        if not active():
            return False
        c = _call
        if c is None or c["kind"] is None:
            close()
            return False
        tr = render._transcript
        here = tr.mark()
        s = _step
        keep = s is not None and _quiet(s["blk"].anchor + 1, here)
        if not keep:
            close()
            start = here
            if _pending is not None and _quiet(_pending, here):
                start = _pending
            _open(t, start)
            s = _step
        if c["given"] and c["doing"]:
            s["doing"] = c["doing"]
            if not s["key"] or s["round"] != _round:
                s["key"] = c["doing"]
        elif not s["doing"]:
            s["doing"] = c["doing"]
        s["round"] = _round
        verb = fog.verb_for(display)
        s["current"] = f"{verb} {fog._flat(str(header or ''))}".strip()
        s["since"] = None
        _draw_head()
        return True


def taking() -> bool:
    """Whether the call being drawn now is the step's."""
    return _step is not None and _call is not None and _call.get("taken")


def mark_taken() -> None:
    if _call is not None:
        _call["taken"] = True


def pending_call() -> bool:
    """Whether a call was noted and nothing has drawn it yet."""
    return _call is not None and not _call.get("taken") and active()


def done_call() -> None:
    """A call that kept its own row has been drawn: forget it, so a row drawn
    later with no call before it is not taken for this one."""
    global _call
    with _lock:
        if _call is not None and not _call.get("taken"):
            _call = None


def start_unit() -> None:
    global _in_call
    _in_call = True


def land(start: int, ok: bool, denied: bool = False) -> None:
    """A call the step took has been drawn from line `start`: take its rows
    into the step and count it."""
    global _in_call, _call
    from yvsai.ui import render

    with _lock:
        _in_call = False
        s = _step
        c = _call
        _call = None
        if s is None or render._transcript is None:
            return
        tr = render._transcript
        parts = tr.take_from(start)
        unit = _unit(parts, failed=not ok and not denied)
        s["body"].adopt(unit)
        for _l, _s, blk, _t in unit["parts"]:
            if blk is not None:
                blk.parent = s["blk"]
        kind = (c or {}).get("kind")
        if kind and kind != "silent":
            s["counts"][kind] = s["counts"].get(kind, 0) + 1
        s["calls"] += 1
        if not ok and not denied:
            s["fails"] += 1
        if denied:
            s["denied"] = s.get("denied", 0) + 1
        s["last"] = time.monotonic()
        # Nothing of this step is in flight now: what runs next is the
        # model, until it asks for another call or says something.
        s["current"] = ""
        s["since"] = s["last"]
        s["blk"].lines = s["body"].compose()
        _draw_head()


def thinking() -> bool:
    """A thought has begun."""
    with _lock:
        if _in_call:
            return False
        s = _step
        if s is None:
            return False
        s["thinking"] = time.monotonic()
        s["since"] = None
        s["current"] = ""
        try:
            _draw_head()
        except Exception:  # noqa: BLE001
            pass
        return True


def thought(at: int) -> None:
    """A thought was drawn at line `at`."""
    from yvsai.ui import render

    with _lock:
        s = _step
        tr = render._transcript
        if s is None or tr is None or _in_call:
            return None
        if at <= s["blk"].anchor or not _quiet(s["blk"].anchor + 1, at):
            return None
        parts = tr.take_from(at)
        unit = _unit(parts, failed=False)
        s["body"].adopt(unit)
        for _l, _s, blk, _t in unit["parts"]:
            if blk is not None:
                blk.parent = s["blk"]
        s["thinking"] = None
        # The step's time covers the thought, and what runs next is the
        # model again, until it asks for a call or says something.
        s["last"] = s["since"] = time.monotonic()
        s["blk"].lines = s["body"].compose()
        _draw_head()
    return None


def close() -> None:
    """Finish the open step: its head becomes the row of what ran."""
    global _step
    from yvsai.ui import render

    with _lock:
        if _in_call:
            return
        s = _step
        _step = None
        if s is None or render._transcript is None:
            return
        row = StepRow(
            live=False,
            counts=dict(s["counts"]),
            fails=s["fails"],
            denied=s.get("denied", 0),
            calls=s["calls"],
            secs=s["last"] - s["t0"],
        )
        blk = s["blk"]
        try:
            blk.summary = row.line(s["t"], render.width())
        except Exception:  # noqa: BLE001
            return
        blk.collapsed = True
        render._transcript.remember(blk.anchor, row)
        render._transcript.refresh(blk)


def boundary() -> None:
    """Prose to the user, their own line, the turn's end: the step ends, and a
    thought before it belongs to nothing open."""
    global _pending
    with _lock:
        if _in_call:
            return
        close()
        _pending = None


def reset() -> None:
    """Forget everything: `/new`, a test."""
    global _step, _pending, _call, _in_call
    with _lock:
        _step = _pending = _call = None
        _in_call = False


def pulse() -> None:
    """Tick the live row."""
    with _lock:
        s = _step
        if s is None:
            return
        s["phase"] += 1
        _draw_head()


def rebake_body(source: StepBody, t: Theme, cols: int) -> list[str]:
    return source.redraw(cols)
