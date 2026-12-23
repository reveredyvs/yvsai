"""The screen tools: the model looks at, and acts on, a private screen."""

from __future__ import annotations

import functools
import itertools
import math
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass

from yvsai import paths
from yvsai.core import trace
from yvsai.core.screen import consent, guard, private, tree, watch, x11
from yvsai.tools.permissions import (
    STOP_ACTED_MESSAGE,
    STOP_MESSAGE,
    approvals,
    approved,
    declared_dangerous,
    is_refusal,
    refusal_message,
)
from yvsai.tools.registry import Tool

# How often a wait looks again, and the most it waits. Each check is a whole
# look, and a look has a wall of its own in `tree.look`.
_POLL = 0.25
_WAIT_MAX = 10.0
# Where a stranger's text is cut: a window title, then anything longer
_TITLE_CAP = 120
_LINE_CAP = 300
_ELLIPSIS = "…"

_REMOTE = (
    "error: the screen is not available in this session — it runs on "
    "this machine and your workspace is elsewhere."
)
_NOT_RUNNING = "no screen is running — screen_open starts one."
_STOPPED = (
    "the private screen stopped — every program on it is gone. "
    "screen_open starts a new one."
)
_EMPTY = "nothing on the screen — no window is open on it."
_UNRECORDED = (
    "BLOCKED: this session cannot record that it looked at a screen that "
    "is not fully fenced."
)

# The pictures' names count up within this process, past any name that is
# already taken, so a picture is never written over an earlier one.
_shot_ids = itertools.count(1)

_last_look: tuple[object, dict[str, tree.Node]] | None = None


def _remember(display, nodes: dict[str, tree.Node], add: bool = False) -> None:
    """Hold a look's elements for `screen_act`."""
    global _last_look
    held = _last_look
    if add and held is not None and held[0] is display:
        _last_look = (display, {**held[1], **nodes})
    else:
        _last_look = (display, dict(nodes))


class _Stopped(Exception):
    """The screen went while a look was reading it."""


# What `picture` may be for a picture to be taken.
_YES = frozenset({"true", "1", "yes"})


def _yes(value) -> bool:
    """True, or one of `_YES` in any case; everything else is no."""
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in _YES


def _flat(text, cap: int | None) -> str:
    """A stranger's text as one line, cut at `cap` characters."""
    out = []
    space = False
    for ch in str(text or ""):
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
    if cap is not None and len(s) > cap:
        return s[:cap] + _ELLIPSIS
    return s


class _Interrupted(Exception):
    """Esc was pressed while a screen tool waited; the call ends here and
    `_ScreenTool` answers it with the stop message."""


def _until(done, seconds: float, poll: float | None = None) -> bool:
    """Call `done()` until it is true or `seconds` have passed; whether it
    became true."""
    deadline = time.monotonic() + seconds
    while True:
        if private.aborted():
            raise _Interrupted()
        if done():
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        if private.aborted(min(_POLL if poll is None else poll, left)):
            raise _Interrupted()
        if time.monotonic() >= deadline:
            return False


def _seconds(wait) -> float:
    """`wait` as seconds between 0 and `_WAIT_MAX`; anything that is not a
    number, NaN included, is no wait at all."""
    try:
        n = float(wait or 0)
    except (TypeError, ValueError):
        return 0.0
    # Infinity is not a number of seconds either: `min` would have turned
    # `inf` into the longest wait there is rather than none.
    if not math.isfinite(n) or n <= 0:
        return 0.0
    return min(n, _WAIT_MAX)


def _said(seconds: float) -> str:
    """Seconds as a user writes them: whole seconds, or one decimal under ten."""
    try:
        n = float(seconds)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(n) or n <= 0:
        return "0"
    r = round(n) if n >= 10 else round(n, 1)
    if r == 0:
        return "0.1"
    if r == int(r):
        return str(int(r))
    return f"{r:.1f}"


def _stoppable(run):
    """`run`, counted in flight while it runs and answered with the stop
    message when Esc was pressed during it."""

    def inner(self, *args, **kwargs):
        try:
            # Counted FIRST and checked second.
            with private.calling():
                # This call's, and never the last one's: set by
                # the tool at the point an act starts, read
                # below on a stop.
                self._acting = False
                if private.aborted():
                    if hasattr(self, "prompt_answered"):
                        self.prompt_answered = False
                    if hasattr(self, "_shown"):
                        self._shown = None
                    trace.event("screen_stopped", tool=self.name, had="")
                    return STOP_MESSAGE
                out = run(self, *args, **kwargs)
        except Exception as e:  # noqa: BLE001
            if not private.aborted():
                raise
            out = f"{type(e).__name__}: {e}"
        if not private.aborted():
            return out
        if isinstance(out, str) and is_refusal(out):
            trace.event("screen_stopped", tool=self.name, had="")
            return out
        acts = declared_dangerous(self)
        had = out if acts and isinstance(out, str) else ""
        trace.event(
            "screen_stopped", tool=self.name, had=_flat(had, _LINE_CAP)
        )
        if acts and getattr(self, "_acting", False) is True:
            return STOP_ACTED_MESSAGE
        return STOP_MESSAGE

    @functools.wraps(run)
    def counted(self, *args, **kwargs):
        watch.say(self._doing)
        out = None
        try:
            out = inner(self, *args, **kwargs)
            return out
        finally:
            watch.done(_ended(out))

    return counted


def _ended(out) -> str:
    """How a call ended, in the words the view-only window takes
    (`viewer._ENDS`), read off what the call answered."""
    if not isinstance(out, str):
        return "failed"
    if out in (STOP_MESSAGE, STOP_ACTED_MESSAGE):
        return "stopped"
    if is_refusal(out):
        return "not approved"
    if out.startswith("BLOCKED"):
        return "refused"
    if out.startswith("error"):
        return "failed"
    return "done"


_ASSIGNS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=\S*")
_PLAIN_WORD = re.compile(r"[A-Za-z0-9._+/~-]+")


def _program(command) -> str:
    """A command's program by its base name alone, for the view-only window's
    title."""
    for word in str(command).split():
        if _ASSIGNS.fullmatch(word):
            continue
        if not _PLAIN_WORD.fullmatch(word):
            break
        return os.path.basename(word)[:40] or "a program"
    return "a program"


# What a probe answers when it has nothing to say: no route, and no prompt
# promised
_NO_ROUTE = ("", False)


def _stoppable_probe(probe):
    """`permit_probe`, counted like `run`, and neutral when Esc lands during
    it."""

    @functools.wraps(probe)
    def counted(self, *args, **kwargs):
        try:
            with private.calling():
                out = probe(self, *args, **kwargs)
        except Exception:  # noqa: BLE001
            if not private.aborted():
                raise
            return _NO_ROUTE
        return _NO_ROUTE if private.aborted() else out

    return counted


class _ScreenTool(Tool):
    """The hooks the screen tools share, set once on this class by `Repl`."""

    picture_hook = None  # (path, "image") -> the sentence for the model
    hosted_hook = None  # () -> whether the model is reached over the network
    mark_hook = None  # () -> None

    def rules(self) -> str:
        """The screen's rules."""
        from yvsai.core.params import SCREEN_RULES

        return SCREEN_RULES

    secret_hook = None  # (title) -> str | None | CANCELLED

    # Whether THIS call has begun to act on the screen
    _acting = False
    # What the view-only window's title says of a call before the call
    # knows more (`_stoppable`).
    _doing = "using the screen"

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        run = cls.__dict__.get("run")
        if run is not None:
            cls.run = _stoppable(run)
        probe = cls.__dict__.get("permit_probe")
        if probe is not None:
            cls.permit_probe = _stoppable_probe(probe)

    def _hook(self, name: str):
        for klass in type(self).__mro__:
            if name in klass.__dict__:
                h = klass.__dict__[name]
                return h.__func__ if isinstance(h, staticmethod) else h
        return None

    def _hosted(self) -> bool:
        """Whether the conversation's model is hosted."""
        h = self._hook("hosted_hook")
        if h is None:
            return True
        try:
            return bool(h())
        except Exception:  # noqa: BLE001
            return True

    def _mark(self) -> None:
        """Mark the conversation as having looked at a screen that is not fully
        fenced, through `mark_hook`."""
        h = self._hook("mark_hook")
        if h is None:
            raise RuntimeError(_UNRECORDED)
        h()


class ScreenLook(_ScreenTool):
    name = "screen_look"
    display = "Look"
    _doing = "reading the screen"
    read_only = False
    dangerous = False
    description = (
        "List what is showing on the private screen: its windows and the "
        "elements in them. Each element is one line — an id (e1, e2, …), "
        "its role and its name — and an id means that element only until "
        "the next look, so look again before using one from an older look. "
        "A window whose program publishes no structure is named as one, "
        "and a program that exited since the last look is listed with its "
        "log. A listing longer than 200 elements says so: page=2 lists "
        "the next 200, numbered on from e201, and the ids of the pages "
        "before it stay good. A picture of the screen is taken only when "
        "picture is true. "
        "With wait, the look answers as soon as the screen differs from "
        "your previous look, or says that nothing changed. With find, "
        "only the elements that match are listed, under the same ids — "
        "far shorter when you know what you are after."
    )
    parameters = {
        "type": "object",
        "properties": {
            "picture": {
                "type": "boolean",
                "description": (
                    "also take a picture of the whole screen — or, with "
                    "window, of that window alone — and put it in front of "
                    "you; false by default, because the listing is usually "
                    "enough"
                ),
            },
            "window": {
                "type": "string",
                "description": (
                    "list only the window with this title, as a look "
                    "prints it; empty for every window"
                ),
            },
            "wait": {
                "type": "number",
                "description": (
                    "seconds, at most 10: waits up to that many seconds for "
                    "the listing to change; a look already in progress is "
                    "finished, so the call can take several seconds "
                    "longer. 0, the default, answers at once"
                ),
            },
            "page": {
                "type": "integer",
                "description": (
                    "which 200 elements of a longer listing, from 1; the "
                    "listing says when there is a next page"
                ),
            },
            "find": {
                "type": "string",
                "description": (
                    "words each listed element must hold in its role or "
                    "name, such as 'save'; case is ignored"
                ),
            },
        },
    }

    def __init__(self):
        self._last: tuple[tuple[object, str, int, str], str] | None = None
        self._paging: tuple[object, str, str] | None = None
        # What the last run showed, for `view()`, which is handed only
        # the arguments and the text.
        self._shown: dict | None = None

    def header(self, args: dict) -> str:
        return _flat(args.get("window") or "", 60)

    def row(self, args: dict) -> str | None:
        """`notes - gedit · "save" · page 2`: what was looked at and how."""
        parts = [_flat(args.get("window") or "", 60) or "the screen"]
        if args.get("picture"):
            parts.append("picture")
        if find := _flat(args.get("find") or "", 30):
            parts.append(f'"{find}"')
        page = _whole(args.get("page"))
        if page is not None and page > 1:
            parts.append(f"page {page}")
        return " · ".join(parts)

    def view(self, args: dict, result: str) -> dict | None:
        """A picture as a file the row can open, a listing as its counts; None
        for a refusal or a screen that is not there, which the row draws as the
        sentence it is."""
        shown = self._shown
        if not shown or not result or result.startswith(("BLOCKED", "error")):
            return None
        if shown.get("path"):
            p = shown["path"]
            try:
                size = os.lstat(p).st_size
            except OSError:
                return None
            return {
                "kind": "file",
                "path": str(p),
                "label": "PNG",
                "size": size,
                "dims": shown["dims"],
            }
        summary = f"{shown['elements']} elements · {shown['windows']} windows"
        # Below 96 columns the field is 14 to 22 cells and the whole
        # form is 23 with two-digit counts
        short = f"{shown['elements']} elements"
        if len(summary) > 24:
            summary = short
        return {
            "kind": "text",
            "summary": summary,
            "short": short,
            "items": [],
        }

    def run(
        self, picture=False, window="", wait=0, page=None, find="", **_
    ) -> str:
        self._shown = None
        if window is not None and not isinstance(window, str):
            return (
                "error: window is a window's title as text, as a look "
                "prints it — leave it out to list every window."
            )
        if find is not None and not isinstance(find, str):
            return (
                "error: find is words as text, such as 'save' — leave it "
                "out to list everything."
            )
        # The words as the walk matches them, so two spellings of one
        # question are one listing to a `wait`.
        find = " ".join((find or "").casefold().split())
        page = 1 if page is None else _whole(page)
        if page is None or page < 1:
            return "error: page is a whole number, 1 or more."
        from yvsai.core import backend

        if not backend.is_local():
            return _REMOTE
        refused = consent.refusal(self._hosted())
        if refused:
            return refused
        s = private.current()
        if not s.alive:
            # A look never starts a screen: in plan mode it changes
            # nothing, and nothing is started to report that it is
            # empty.
            return _STOPPED if s.started_once else _NOT_RUNNING
        # Asked before the screen is read.
        if consent.protected():
            if self._hook("mark_hook") is None:
                return _UNRECORDED
            self._mark()
        window = window or ""
        seconds = _seconds(wait)
        # Owned here rather than inside the look
        exits: list[tuple[int, int, str]] = []
        try:
            return self._look(
                s, window, seconds, _yes(picture), exits, page, find
            )
        except _Stopped:
            return "\n".join(
                [_STOPPED, *(self._exit_line(s, *x) for x in exits)]
            )

    def _look(
        self,
        s,
        window: str,
        seconds: float,
        picture: bool,
        exits: list,
        page: int = 1,
        find: str = "",
    ) -> str:
        key = (s.display, _flat(window, None), page, find)
        last = self._last
        prev = (
            last[1]
            if last and last[0][0] is key[0] and last[0][1:] == key[1:]
            else None
        )
        listing, counts = self._observe(s, window, exits, page, find)
        if seconds > 0:
            base = listing if prev is None else prev
            changed = listing != base or bool(exits)
            if not changed:
                latest = {}

                def moved() -> bool:
                    seen = len(exits)
                    latest["now"] = self._observe(s, window, exits, page, find)
                    return latest["now"][0] != base or len(exits) > seen

                changed = bool(_until(moved, seconds))
                if "now" in latest:
                    listing, counts = latest["now"]
        self._last = (key, listing)
        lines = [listing]
        lines += [self._exit_line(s, *e) for e in exits]
        if seconds > 0 and not changed:
            lines.append(f"nothing changed in {_said(seconds)} s")
        shot = self._picture(s, window) if picture else None
        if shot is not None:
            lines.append(shot["line"])
        self._shown = {
            "elements": counts[0],
            "windows": counts[1],
            "path": shot.get("path") if shot else None,
            "dims": shot.get("dims") if shot else None,
        }
        return "\n".join(lines)

    def _observe(
        self, s, window: str, exits: list, page: int = 1, find: str = ""
    ) -> tuple[str, tuple]:
        """One look: the listing as text, (elements, windows), and any exits
        added to `exits`."""
        d = s.display
        if d is None or not s.alive:
            raise _Stopped()
        try:
            wins = d.windows()
        except x11.Gone:
            raise _Stopped() from None
        want = _flat(window, None)
        if window:
            wins = [w for w in wins if _flat(w.title, None) == want]
        note = ""
        start = (page - 1) * tree.CAP
        try:
            asked = {"start": start} if start else {}
            if find:
                asked["find"] = find
            snap = s.tree.look(window=window, **asked)
        except tree.NoTree as e:
            if not s.alive:
                raise _Stopped() from None
            snap = tree.Snapshot(nodes={}, windows=[], left_out=0)
            note = (
                f"no element can be listed — {_flat(str(e), _LINE_CAP)}. "
                "The windows here can only be worked from a picture: ask "
                "for one with picture=true."
            )
        # Every look is remembered, the last of a wait's included,
        # which is the one whose listing the model is handed.
        of = (d, want, find)
        if not start:
            self._paging = of
            _remember(d, snap.nodes)
        elif snap.nodes or self._paging != of:
            _remember(d, snap.nodes, add=self._paging == of)
            if self._paging != of:
                # Held alone: no first page of this listing is.
                self._paging = None
        exits.extend(s.exited())
        treed = {_flat(t, None) for t in snap.windows}
        tops = [(p, t, f) for t, p, f in getattr(snap, "tops", ())]
        listed = {p for p, _t, _f in tops if p}
        untreed, popups = [], []
        for w in () if start else wins:
            if _flat(w.title, None) in treed:
                continue
            if tree.matching(tops, w.title, (w.w, w.h), w.pid):
                continue
            which = popups if w.pid and w.pid in listed else untreed
            which.append(_flat(w.title, _TITLE_CAP))
        body = tree.render(snap, untreed, [], popups=popups)
        if not body:
            body = (
                f'no window titled "{_flat(window, _TITLE_CAP)}" is showing.'
                if window
                else _EMPTY
            )
        listing = f"{note}\n{body}" if note else body
        shown_windows = len(dict.fromkeys(snap.windows)) + len(untreed)
        return listing, (len(snap.nodes), shown_windows)

    def _framed(
        self, wins: list, window: str, w: int, h: int, rgb: bytes
    ) -> tuple[int, int, bytes, str]:
        """A picture of the whole screen cut to one window, and the words for
        what it shows."""
        want = _flat(window, None)
        name = _flat(window, _TITLE_CAP)
        found = [x for x in wins if _flat(x.title, None) == want]
        if not found:
            return (
                w,
                h,
                rgb,
                f' of the whole screen (no window titled "{name}" is showing)',
            )
        if len(found) > 1:
            return (
                w,
                h,
                rgb,
                f" of the whole screen ({len(found)} windows are titled "
                f'"{name}")',
            )
        win = found[0]
        x0, y0 = max(0, win.x), max(0, win.y)
        x1, y1 = min(w, win.x + win.w), min(h, win.y + win.h)
        if x1 <= x0 or y1 <= y0:
            return (
                w,
                h,
                rgb,
                f' of the whole screen (window "{name}" is off it)',
            )
        cut = x11.crop(w, h, rgb, (x0, y0, x1 - x0, y1 - y0))
        whole = (x1 - x0, y1 - y0) == (win.w, win.h)
        of = (
            f' of window "{name}"'
            if whole
            else f' of the part of window "{name}" that is on the screen'
        )
        above = wins[wins.index(win) + 1 :]
        over = [
            o
            for o in above
            if o.x < x1 and o.x + o.w > x0 and o.y < y1 and o.y + o.h > y0
        ]
        if over:
            top = _flat(over[-1].title, _TITLE_CAP)
            of += (
                f' (window "{top}" covers part of it)'
                if top
                else " (another window covers part of it)"
            )
        return x1 - x0, y1 - y0, cut, of

    def _exit_line(self, s, pid, code, last) -> str:
        """`program 4411 exited with code 3 last line: "no such display"`."""
        line = f"program {int(pid)} exited with code {int(code)}"
        try:
            line += f" — log: {s.log(pid)}"
        except KeyError:
            pass
        tail = _flat(last, _LINE_CAP)
        if tail:
            line += f' — last line: "{tail}"'
        return line

    def _picture(self, s, window: str = "") -> dict:
        """Take a picture, keep it, and hand it to the hook."""
        d = s.display
        if d is None:
            raise _Stopped()
        try:
            wins = d.windows() if window else []
            w, h, rgb = d.capture()
        except x11.Gone:
            raise _Stopped() from None
        except RuntimeError as e:
            return {
                "line": f"no picture was taken: {_flat(str(e), _LINE_CAP)}"
            }
        of = ""
        if window:
            w, h, rgb, of = self._framed(wins, window, w, h, rgb)
        try:
            shots = paths.screen_dir() / "shots"
            private._fresh_dir(shots)
            n = next(_shot_ids)
            while os.path.lexists(shots / f"{n}.png"):
                n = next(_shot_ids)
            path = shots / f"{n}.png"
            private.write_fresh(path, x11.png(w, h, rgb))
        except (OSError, RuntimeError, ValueError) as e:
            return {
                "line": "no picture was taken: it could not be saved — "
                + _flat(str(e), _LINE_CAP)
            }
        head = f"picture {w}×{h}{of}, saved at {path}"
        hook = self._hook("picture_hook")
        if hook is None:
            said = "it cannot be shown to you in this session."
        else:
            try:
                said = str(hook(str(path), "image"))
            # A picture that could not be shown must not end the
            # turn.
            except Exception as e:  # noqa: BLE001
                said = f"it could not be shown: {_flat(str(e), _LINE_CAP)}"
        return {"line": f"{head}: {said}", "path": path, "dims": (w, h)}


# -- acting -----------------------------------------------------------------

_ACTS = (
    "press",
    "set_text",
    "click",
    "type",
    "key",
    "scroll",
    "drag",
    "ask_password",
)
# The acts that go through the tree to an element and never move the pointer;
# every other act is X input, aimed by this tool.
_THROUGH_TREE = ("press", "set_text", "ask_password")
_KEYBOARD = ("type", "key")
# The buttons a click may name, by X's numbers.
_BUTTONS = {"left": 1, "right": 3, "middle": 2}
_BUTTON_WORD = {1: "", 2: "middle-", 3: "right-"}


# Two single clicks on one spot are a double click to the toolkit that receives
# them, when the second comes inside its double-click time
_DOUBLE_S = 1.0
_DOUBLE_PX = 8
_last_click: tuple[object, float, int, int] | None = None


def _clicked(display, x: int, y: int, ctx: dict) -> None:
    """Remember one plain left click, and forget the last one after any other
    click: a right click starts no double click."""
    global _last_click
    plain = (ctx.get("button", 1), ctx.get("count", 1)) == (1, 1)
    _last_click = (display, time.monotonic(), x, y) if plain else None
    watch.pressed(display, x, y)


def _completes_double(display, x: int, y: int) -> bool:
    last = _last_click
    return (
        last is not None
        and last[0] is display
        and time.monotonic() - last[1] <= _DOUBLE_S
        and abs(last[2] - x) <= _DOUBLE_PX
        and abs(last[3] - y) <= _DOUBLE_PX
    )


# An act as the view-only window's title names it while it runs.
_DOING = {
    "press": "pressing",
    "set_text": "writing into",
    "type": "typing into",
    "key": "sending a key to",
    "scroll": "scrolling",
    "drag": "dragging",
}


def _act_word(ctx: dict) -> str:
    """The act as a card names it: a right click is not approved as a click."""
    return _click_word(ctx) if ctx["act"] == "click" else ctx["act"]


def _done_word(act: str) -> str:
    if act.endswith("click"):
        return act + "ed"
    return {
        "press": "pressed",
        "set_text": "set",
        "type": "typed",
        "key": "pressed",
        "scroll": "scrolled",
        "drag": "dragged",
        "ask_password": "typed, masked",
    }.get(act, act)


def _click_word(ctx: dict) -> str:
    return (
        ("double-" if ctx.get("count", 1) == 2 else "")
        + _BUTTON_WORD[ctx.get("button", 1)]
        + "click"
    )


# The roles `press` is sent to.
_STATEFUL = frozenset(
    {
        "check box",
        "radio button",
        "toggle button",
        "check menu item",
        "radio menu item",
    }
)
_ON = frozenset({"checked", "pressed"})
_STATE_WAIT = 0.5

_PRESSED = frozenset(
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
    }
)
# How much of an application's name a grant is keyed on.
_GRANT_CAP = 64
# Keys that put no character into a field.
_SILENT_KEYS = frozenset(
    {
        "return",
        "kp_enter",
        "tab",
        "iso_left_tab",
        "escape",
        "backspace",
        "delete",
        "kp_delete",
        "iso_enter",
        "home",
        "end",
        "page_up",
        "page_down",
        "prior",
        "next",
        "left",
        "right",
        "up",
        "down",
        "caps_lock",
        "num_lock",
        "scroll_lock",
        "print",
        "pause",
        "menu",
        "shift_l",
        "shift_r",
        "control_l",
        "control_r",
        "alt_l",
        "alt_r",
        "super_l",
        "super_r",
        "meta_l",
        "meta_r",
    }
)


def _inserts(combo: str) -> bool:
    """Whether a key can put text into whatever has the keyboard."""
    last = combo.split("+")[-1].lower()
    return not (last in _SILENT_KEYS or re.fullmatch(r"f\d{1,2}", last))


def _commits(combo: str) -> bool:
    """Whether a key can activate a window's default button."""
    return combo.split("+")[-1].lower() in ("return", "kp_enter", "iso_enter")


def _activates(combo: str) -> bool:
    """Whether a key presses a focused button: space does, as Return does, so
    where nothing is focused it counts with the keys that commit."""
    return combo.split("+")[-1].lower() in ("space", "kp_space")


_PLAIN_HELD = frozenset({"Control_L", "Control_R", "Shift_L", "Shift_R"})


def _shortcut(combo: str) -> bool:
    """Whether a key is held with anything but Shift: a command to the program
    rather than a character or a move, whatever the program makes of it."""
    return any(
        x11._MODIFIERS.get(p.lower(), p) not in ("Shift_L", "Shift_R")
        for p in combo.split("+")[:-1]
    )


# The named keys that run with no card in a window too large to walk
# (`ScreenAct._past`)
_PAST_KEYS = frozenset(
    {
        "tab",
        "iso_left_tab",
        "left",
        "right",
        "up",
        "down",
        "home",
        "end",
        "page_up",
        "page_down",
        "prior",
        "next",
        "backspace",
        "delete",
        "kp_delete",
        "space",
        "caps_lock",
        "num_lock",
    }
)


def _plain(combo: str) -> bool:
    """Whether a key is one character or a listed move, held with nothing but
    Shift."""
    last = combo.split("+")[-1]
    return not _shortcut(combo) and (
        len(last) == 1 or last.lower() in _PAST_KEYS
    )


def _mnemonic(combo: str) -> bool:
    return any(
        x11._MODIFIERS.get(p.lower(), p) not in _PLAIN_HELD
        for p in combo.split("+")[:-1]
    )


# How long the act waits, after the aim, for something in the window to claim
# the keyboard.
_HOLDER_WAIT = 0.5


def _chars(piece: str, strokes: int) -> int:
    """How many characters of `piece` `strokes` keystrokes typed: a CRLF is one
    stroke and two characters."""
    i = k = 0
    while k < strokes and i < len(piece):
        i += 2 if piece[i : i + 2] == "\r\n" else 1
        k += 1
    return i


def _as_judged(now, judged) -> bool:
    return _same(now, judged) and (now.role, now.name) == (
        judged.role,
        judged.name,
    )


def _line_end(text: str) -> str:
    """`text` without the one line ending it may close on."""
    for end in ("\r\n", "\n", "\r"):
        if text.endswith(end):
            return text[: -len(end)]
    return text


def _waited(t) -> float:
    return getattr(t, "waited", None) or getattr(t, "timeout", 0)


def _in_a_popup(where: str, element: bool) -> str:
    """The refusal for `tree.Unplaced`: a point in a popup that nothing places
    among the program's elements."""
    if element:
        return (
            f"BLOCKED: a popup is where {where} would be clicked, and this "
            "program cannot tell which of its entries is there — use press "
            "on the entry you want, or close the popup; nothing was done."
        )
    return (
        f"BLOCKED: {where} is in a popup (a menu or a list), which cannot "
        "be read by position — act on one of its listed entries with "
        "element instead; nothing was done."
    )


def _same(a, b) -> bool:
    """Whether two reads of the tree are one element: by its reference on the
    bus where both carry one, else by everything a look shows."""
    if a is None or b is None:
        return False
    if a.ref and b.ref:
        return tuple(a.ref) == tuple(b.ref)
    return (a.role, a.name, a.pid, a.window) == (
        b.role,
        b.name,
        b.pid,
        b.window,
    )


def _cell(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def _crop_cells(text: str, cap: int) -> str:
    """`text` cut to `cap` terminal cells, the ellipsis counted in them."""
    if sum(map(_cell, text)) <= cap:
        return text
    out, n = [], 0
    for ch in text:
        if n + _cell(ch) > cap - 1:
            break
        out.append(ch)
        n += _cell(ch)
    return "".join(out) + _ELLIPSIS


# The keyboard's walk is of one window and is never cut by the listing's cap:
# an element left out of it is an element nobody judged.
_WALK_CAP = 100_000


def _grant(app) -> str:
    """The key an "always" is stored under: `private:<application>`."""
    name = _flat(app, None).lower()[:_GRANT_CAP].strip()
    return "private:" + name if name else ""


# What a route is looked up under when the application has no name: a key
# nothing records, so only yolo, plan mode and a whole-tool grant reach it.
_NO_GRANT = "private:"
_EVERY_TIME = (
    "This program asks every time for an act like this; an answer is "
    "never kept."
)
_PAST_LIMIT = (
    "BLOCKED: what has the keyboard cannot be judged — the window holds "
    "more elements than this program reads in one walk, and the part not "
    "read may be what the keys reach. Keys into it are refused; set_text "
    "writes into one field without them, where the program takes it."
)
_NO_ONE_FIELD = (
    "BLOCKED: what has the keyboard cannot be judged — the window holds "
    "more elements than this program reads in one walk, and what it read "
    "names no one element that has the keyboard. Click the field you want "
    "to type in, then type; set_text writes into one field without keys, "
    "where the program takes it."
)
_OUT_OF_TIME = (
    "BLOCKED: what has the keyboard cannot be judged — reading the window "
    "ran out of time with part of it unread, so nothing was done. Look "
    "again, then send the keys again."
)
_NO_NAME = (
    "It asks each time: the application gives no name an answer could "
    "be kept under."
)


def _whole(value) -> int | None:
    """A whole number from what the model sent, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _thing(role: str, label: str) -> str:
    """`push button "Send"`, or the role alone for an element with no name;
    both flattened, since both are an application's words."""
    role = _flat(role, 40)
    label = _flat(label, _TITLE_CAP)
    return f'{role} "{label}"' if label else role


class _No(Exception):
    """A sentence that ends the call; str is the sentence."""


# `_UNRECORDED`'s twin for an act: `screen_act` refuses to touch a screen that
# is not fully fenced when the conversation cannot be marked.
_ACT_UNRECORDED = (
    "BLOCKED: this session cannot record that it acted on a screen that "
    "is not fully fenced."
)


def _unreadable(e: Exception) -> str:
    """`NoTree` on a screen that is still running: there is no tree to judge an
    act against, so nothing is done."""
    return (
        "BLOCKED: the screen's elements cannot be read — "
        f"{_flat(str(e), _LINE_CAP)} — so no act there can be judged "
        "against the block list, and none was done."
    )


@dataclass(frozen=True)
class Decision:
    """What `screen_act` will do with one call, read off the screen now."""

    refuse: str = ""  # a sentence; the act does not run
    group: str = ""  # the block-list group, when one applies and asks
    route: str = ""  # a standing route: yolo, a stored grant
    ask: bool = False  # run() will put the hook
    key: str = ""  # what an "always" is stored under: "private:<app>"
    what: str = ""  # the card's body
    keep: bool = True  # whether a "session"/"always" answer may be stored


class _Walk(tuple):
    """One walk of a window: (its nodes kept to the program, the ones claiming
    the keyboard, its defaults where the keys commit, the application's name).
    """

    nodes = property(lambda w: w[0])
    focused = property(lambda w: w[1])
    defaults = property(lambda w: w[2])
    app = property(lambda w: w[3])
    partial = property(lambda w: len(w) > 4 and bool(w[4]))

    def sig(self, focus: bool) -> tuple:
        """What an act depends on, for comparing two walks."""

        def key(ns):
            return tuple(sorted((n.role, n.name, n.pid) for n in ns))

        return (key(self.focused) if focus else (), key(self.defaults))


class ScreenAct(_ScreenTool):
    """Change something on the private screen."""

    _doing = "reading the screen before it acts"
    name = "screen_act"
    display = "Screen"
    dangerous = True
    read_only = False
    # Filled by the session for every tool that has the attribute; None in
    # headless use, where anything that would ask is refused instead.
    approval_hook = None
    # What this tool's card calls the answers it stores differently.
    approval_labels = {"always_tool": "this session, every call"}
    prompt_answered: bool | None = None
    description = (
        "Change something on the private screen, using an element id from "
        "your last look. press runs a button's, check box's, menu item's "
        "or link's own action and set_text replaces a field's text — "
        "prefer these two: they need no aiming, and set_text is much "
        "faster than type for long or non-ASCII text. Anything else — a "
        "list row, a tab, a label — is clicked. click and scroll take an "
        "element or a point (x, y); click takes a button (right opens a "
        "context menu) and count 2 for a double click. drag presses at "
        "an element or a point, moves with the button held and lets go "
        "on to_element or at (to_x, to_y). type and key send "
        "keystrokes: with an "
        "element they click it first, so give a field and not a button; "
        "with none they go to the window that has the keyboard. type "
        "carries no tab (send key Tab) and a newline only at its end, "
        "unless the field is multi-line. An element that changed since "
        "your look is refused — look again. The user is "
        "asked first, whatever the mode, before pressing or clicking a "
        "control whose label says it sends or pays, typing into a "
        "password field, and Return beside a default button the toolkit "
        "names; deleting too, on a screen that is not fully fenced. That "
        "check reads labels: a keystroke can still send (Return in a chat "
        "box or a web form), so ask the user before one that would. For a "
        "password field use ask_password: the user types the password "
        "into a masked prompt and you never see it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "act": {
                "type": "string",
                "enum": list(_ACTS),
                "description": (
                    "press (a button's or menu item's own action), "
                    "set_text (replace a field's text), click, type (text "
                    "as keystrokes), key (one key or combination), scroll, "
                    "drag (press, move held, let go somewhere else), or "
                    "ask_password (the user types a password you never see)"
                ),
            },
            "element": {
                "type": "string",
                "description": (
                    "an element id from your last look, such as e5; needed "
                    "for press, set_text and ask_password"
                ),
            },
            "x": {
                "type": "integer",
                "description": (
                    "for click, scroll or the start of a drag at a point "
                    "instead of an element: pixels from the screen's left "
                    "edge"
                ),
            },
            "y": {
                "type": "integer",
                "description": (
                    "for click, scroll or the start of a drag at a point "
                    "instead of an element: pixels from the screen's top "
                    "edge"
                ),
            },
            "text": {
                "type": "string",
                "description": (
                    "for type, the text to type; for set_text, the field's "
                    "new text (empty clears it)"
                ),
            },
            "key": {
                "type": "string",
                "description": (
                    "for key: a key name such as Return, Escape, Tab, F5 or "
                    "a, or a combination such as ctrl+a or shift+Tab; "
                    "punctuation by its name, such as slash, minus or "
                    "period"
                ),
            },
            "amount": {
                "type": "integer",
                "description": (
                    f"for scroll: notches, 1 to {x11.MAX_SCROLL} either way; "
                    "positive scrolls down, negative up"
                ),
            },
            "button": {
                "type": "string",
                "enum": list(_BUTTONS),
                "description": (
                    "for click: which button, left unless said; right "
                    "opens a context menu"
                ),
            },
            "count": {
                "type": "integer",
                "description": "for click: 2 for a double click; 1 unless said",
            },
            "to_element": {
                "type": "string",
                "description": (
                    "for drag: the element id to let go on, from your last "
                    "look"
                ),
            },
            "to_x": {
                "type": "integer",
                "description": (
                    "for drag to a point instead of to_element: pixels from "
                    "the screen's left edge"
                ),
            },
            "to_y": {
                "type": "integer",
                "description": (
                    "for drag to a point instead of to_element: pixels from "
                    "the screen's top edge"
                ),
            },
        },
        "required": ["act"],
    }

    def __init__(self):
        self._shown: dict | None = None

    # -- the row -------------------------------------------------------------

    def header(self, args: dict) -> str:
        """`press OK · zenity`, read off the last look; never the text."""
        act = _flat(args.get("act"), 20)
        el = args.get("element")
        if el:
            look = _last_look
            n = look[1].get(str(el)) if look else None
            if n is None:
                return f"{act} {_flat(el, 20)}"
            label = _flat(n.name, 40) or _flat(n.role, 40)
            return f"{act} {label} · {_flat(n.app, 30)}"
        x, y = _whole(args.get("x")), _whole(args.get("y"))
        if x is not None and y is not None:
            return f"{act} ({x}, {y})"
        if act == "key":
            return f"key {_flat(args.get('key'), 30)}"
        return act

    def row(self, args: dict) -> str | None:
        """`press OK · zenity`, read off the last look; never the text."""
        act = _flat(args.get("act"), 20)
        if act == "click":
            count = 2 if args.get("count") == 2 else 1
            button = _BUTTONS.get(str(args.get("button") or "left"), 1)
            act = _click_word({"count": count, "button": button})
        to = ""
        if act == "drag":
            to = _flat(args.get("to_element") or "", 20)
            tx, ty = _whole(args.get("to_x")), _whole(args.get("to_y"))
            if not to and tx is not None and ty is not None:
                to = f"({tx}, {ty})"
            to = f" to {to}" if to else ""
        el = args.get("element")
        if el:
            look = _last_look
            n = look[1].get(str(el)) if look else None
            if n is None:
                return f"{act} {_flat(el, 20)}{to}"
            label = _flat(n.name, 40) or _flat(n.role, 40)
            return f"{act} {label}{to} · {_flat(n.app, 30)}"
        x, y = _whole(args.get("x")), _whole(args.get("y"))
        if x is not None and y is not None:
            return f"{act} ({x}, {y}){to}"
        if act == "key":
            return f"key {_flat(args.get('key'), 30)}"
        return act

    def view(self, args: dict, result: str) -> dict | None:
        shown = self._shown
        if not shown or not result or result.startswith(("BLOCKED", "error")):
            return None
        # What happened, in a word.
        word = _done_word(str(shown.get("act") or ""))
        return {
            "kind": "text",
            "summary": word,
            "short": word,
            "items": [],
        }

    # -- the decision ------------------------------------------------------

    def decide(self, args: dict) -> Decision:
        """The ONE decision, read off the screen as it is now."""
        return self._decide(args)[0]

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """`(route, asked)` for the result's stamp; permits nothing."""
        d = self.decide(args)
        return d.route, d.ask and not d.refuse

    def _decide(self, args: dict) -> tuple[Decision, dict]:
        try:
            return self._judge(dict(args or {}))
        except _No as e:
            return Decision(refuse=str(e)), {}

    def _judge(self, args: dict) -> tuple[Decision, dict]:
        from yvsai.core import backend

        if not backend.is_local():
            raise _No(_REMOTE)
        refused = consent.refusal(self._hosted())
        if refused:
            raise _No(refused)
        # `run` refuses this before its mark; asked here too, reading
        # and marking nothing, so the probe never promises a card run
        # won't put.
        if consent.protected() and self._hook("mark_hook") is None:
            raise _No(_ACT_UNRECORDED)
        a = self._arguments(args)
        s = private.current()
        if not s.alive:
            raise _No(_STOPPED if s.started_once else _NOT_RUNNING)
        d = s.display
        if d is None:
            raise _No(_STOPPED)
        try:
            return self._read(s, d, a)
        except x11.Gone:
            raise _No(_STOPPED) from None
        except tree.NoTree as e:
            if not s.alive:
                raise _No(_STOPPED) from None
            raise _No(_unreadable(e)) from None
        except tree.NoAnswer:
            if not s.alive:
                raise _No(_STOPPED) from None
            raise _No(
                "BLOCKED: the screen's elements did not answer — look again."
            ) from None
        except (x11.Missing, RuntimeError, OSError, ValueError) as e:
            raise _No(f"error: {_flat(str(e), _LINE_CAP)}") from None

    def _arguments(self, args: dict) -> dict:
        """What this tool can judge with no screen: an unknown act, a missing
        element, a point half given, an amount out of range, nothing to type.
        """
        act = args.get("act")
        if not isinstance(act, str) or act not in _ACTS:
            raise _No(
                f"error: act is one of {', '.join(_ACTS)}, not "
                f"{_flat(act, 30)!r}."
            )
        el = args.get("element")
        if el is None or el == "":
            el = ""
        elif not isinstance(el, str):
            raise _No(
                "error: element is an id from your last look, such as e5."
            )
        el = el.strip()
        pointed = args.get("x") is not None or args.get("y") is not None
        out = {"act": act, "element": el, "x": None, "y": None}
        if act in _THROUGH_TREE:
            if not el:
                raise _No(
                    f"error: {act} needs element, an id from your last look."
                )
            if pointed:
                raise _No(f"error: {act} takes an element, not a point.")
        elif act in ("click", "scroll", "drag"):
            if el and pointed:
                raise _No(
                    f"error: {act} takes an element or x and y, not both."
                )
            if not el:
                x, y = _whole(args.get("x")), _whole(args.get("y"))
                if x is None or y is None:
                    raise _No(
                        f"error: {act} needs element, or both x and y as "
                        "whole numbers."
                    )
                out["x"], out["y"] = x, y
        elif pointed:
            raise _No(
                f"error: {act} takes an element or nothing — to aim at a "
                "point, click there first."
            )
        to_el = args.get("to_element")
        to_x, to_y = args.get("to_x"), args.get("to_y")
        to_pointed = to_x is not None or to_y is not None
        if act != "drag":
            if to_el not in (None, "") or to_pointed:
                raise _No(
                    "error: to_element, to_x and to_y are only for drag — "
                    f"{act} takes none."
                )
        else:
            if to_el in (None, ""):
                to_el = ""
            elif not isinstance(to_el, str):
                raise _No(
                    "error: drag takes to_element as an id from your last "
                    "look, such as e5."
                )
            to_el = to_el.strip()
            if to_el and to_pointed:
                raise _No(
                    "error: drag lets go on to_element or at to_x and to_y, "
                    "not both."
                )
            out.update(to_element=to_el, to_x=None, to_y=None)
            if not to_el:
                tx, ty = _whole(to_x), _whole(to_y)
                if tx is None or ty is None:
                    raise _No(
                        "error: drag needs where to let go: to_element, or "
                        "both to_x and to_y as whole numbers."
                    )
                out["to_x"], out["to_y"] = tx, ty
        button, count = args.get("button"), args.get("count")
        if act != "click":
            if button is not None or count is not None:
                raise _No(
                    f"error: button and count are only for click — {act} "
                    "takes neither."
                )
        else:
            if button is None:
                out["button"] = 1
            elif isinstance(button, str) and button in _BUTTONS:
                out["button"] = _BUTTONS[button]
            else:
                raise _No("error: button is left, right or middle.")
            n = 1 if count is None else _whole(count)
            if n not in (1, 2):
                raise _No("error: count is 1, or 2 for a double click.")
            out["count"] = n
        if act == "scroll":
            n = _whole(args.get("amount"))
            if n is None or n == 0 or abs(n) > x11.MAX_SCROLL:
                raise _No(
                    f"error: amount is a whole number of notches, 1 to "
                    f"{x11.MAX_SCROLL} either way, positive down."
                )
            out["amount"] = n
        text = args.get("text")
        if act == "type" and (not isinstance(text, str) or not text):
            raise _No("error: type needs text.")
        if act == "type" and "\t" in text:
            raise _No(
                "error: type cannot carry a tab — send key Tab, then type "
                "again."
            )
        if act == "set_text" and not isinstance(text, str):
            raise _No(
                "error: set_text needs text — an empty one clears the field."
            )
        if act == "ask_password" and text not in (None, ""):
            # Not echoed: whatever it is, the model should not have
            # it.
            raise _No(
                "error: ask_password takes no text — the user types the "
                "password into a prompt you never see."
            )
        out["text"] = text if act in ("type", "set_text") else ""
        key = args.get("key")
        if act == "key" and (not isinstance(key, str) or not key.strip()):
            raise _No("error: key needs key, a name such as Return or ctrl+a.")
        out["key"] = key.strip() if act == "key" else ""
        return out

    def _read(self, s, d, a: dict) -> tuple[Decision, dict]:
        act, el = a["act"], a["element"]
        ctx: dict = {"s": s, "d": d, **a}
        target = None
        app = window = ""
        # Everything else the act reaches, each judged beside the
        # target with its own kind (None: the act's)
        also: list[tuple[str | None, tree.Node]] = []
        unjudged = False
        commits = ctx["commits"] = act in _KEYBOARD and (
            _commits(a["key"])
            if act == "key"
            else any(c in a["text"] for c in "\r\n")
        )
        # Space presses a focused button: with nothing focused it
        # counts with the keys that commit.
        activates = commits or (
            act in _KEYBOARD
            and (_activates(a["key"]) if act == "key" else " " in a["text"])
        )
        alt = act == "key" and _mnemonic(a["key"])
        ctx["lines"] = act == "type" and "\n" in _line_end(a["text"]).replace(
            "\r", "\n"
        )
        if el:
            target = ctx["node"] = self._live(s.tree, d, el)
            if act == "press" and target.role not in _PRESSED:
                # Before the guard and the card: nothing will
                # be sent, so there is nothing to ask anybody
                # about.
                raise _No(
                    "error: press is for buttons, check boxes, menu items "
                    f"and links — {_flat(el, 20)} is a "
                    f"{_flat(target.role, 40)}. Click it instead "
                    "(act=click, the same element)."
                )
            if act == "ask_password":
                if target.role != "password text":
                    # Strict, because a prompt that typed
                    # the user's secret into a field that
                    # DISPLAYS it would hand it to the next
                    # picture.
                    raise _No(
                        f"BLOCKED: {_flat(el, 20)} does not identify itself "
                        "as a password field (some toolkits do not say) — "
                        "the masked prompt is only offered where the field "
                        "is known to hide what is typed."
                    )
                # The user's own act: no group, no route, no
                # card. One prompt, and the probe promises
                # nothing.
                return Decision(), ctx
            if act == "press":
                self._press_point(s, d, target, el, ctx)
            if act not in _THROUGH_TREE:
                self._point(d, target, el, ctx)
                # What the click reaches is judged too
                x, y = ctx["point"]
                reach = ctx["reach"] = self._under(s.tree, x, y, el, target)
                if reach is not None and not _same(reach, target):
                    also.append((None, reach))
                if act in _KEYBOARD:
                    self._not_behind(s, target, el)
                    walk = self._walk(s, target.window, target.pid, commits)
                    ctx["walk"] = walk.sig(focus=True)
                    held = [n for n in walk.focused if not _same(n, target)]
                    ctx["holders"] = held
                    also += [(None, n) for n in held]
                    also += [("press", n) for n in walk.defaults]
                    if alt:
                        also += [("press", n) for n in walk.nodes]
                    if walk.partial:
                        if len(walk.focused) > 1:
                            raise _No(_NO_ONE_FIELD)
                        unjudged = self._past(act, a, commits, [target, *held])
        elif act in ("click", "scroll", "drag"):
            x, y = a["x"], a["y"]
            sw, sh = d.size()
            if not (0 <= x < sw and 0 <= y < sh):
                raise _No(f"BLOCKED: ({x}, {y}) is off the {sw}×{sh} screen.")
            t = s.tree
            try:
                target = t.at(x, y)
            except tree.Unplaced:
                raise _No(_in_a_popup(f"({x}, {y})", False)) from None
            except tree.NoAnswer:
                raise _No(
                    f"BLOCKED: what is under ({x}, {y}) cannot be judged — "
                    f"the application there did not answer in "
                    f"{_said(_waited(t))} s. Look again, or act on an element."
                ) from None
            ctx["point"] = (x, y)
            # The window a click there reaches, checked again where
            # the click lands.
            top = ctx["top"] = self._top_at(d, x, y)
            if target is None and top is not None:
                # Nothing with structure there: the ordinary
                # gate decides, and the card names the window a
                # click there would reach.
                window, app = top.title, self._app_of(d, top)
        else:
            f = self._keyboard(s, d)
            if f is None:
                raise _No(
                    "BLOCKED: no window has the keyboard — give an element, "
                    "or click where you want to type."
                )
            ctx["window"] = f
            walk = self._walk(s, f.title, f.pid, commits, (f.w, f.h))
            ctx["walk"] = walk.sig(focus=True)
            if len(walk.focused) == 1:
                target = walk.focused[0]
            else:
                # Several claim the keyboard: every one is
                # judged.
                also += [(None, n) for n in walk.focused]
            also += [("press", n) for n in walk.defaults]
            if alt:
                also += [("press", n) for n in walk.nodes]
            unjudged = bool(walk.nodes and not walk.focused and activates)
            if walk.partial:
                # A window too large to walk: the keys go to
                # the ONE element the program says has the
                # keyboard, judged as in any window, or
                # nowhere.
                if len(walk.focused) != 1:
                    raise _No(_NO_ONE_FIELD)
                unjudged = self._past(act, a, commits, walk.focused)
            window, app = f.title, walk.app or self._app_of(d, f)
        if act == "drag":
            for n in self._drop(s, d, a, ctx):
                also += [("type", n), ("activate", n)]
        if ctx["lines"]:
            if target is None or "multi line" not in target.states:
                raise _No(
                    "error: type takes a newline only at the end of its "
                    "text here — type the line, then key Return, then look."
                )
        ctx["target"] = target
        ctx["judged"] = [target, *(n for _, n in also)]
        if target is not None:
            role, label = target.role, target.name
            app, window = target.app, target.window
        else:
            role = label = ""
        ctx.update(role=role, label=label, app=app, title=window)
        # A key that can put a character in is typing, as far as a
        # password field is concerned; Return in one is not.
        kinds = [act]
        if act == "key":
            kinds = ["type" if _inserts(a["key"]) else "key"]
        if (
            act in _KEYBOARD
            and el
            or act == "drag"
            and ctx.get("point") is not None
        ) and _completes_double(d, *ctx["point"]):
            # Keys given an element click it first, and a drag
            # begins with a press: either is the second one on a
            # spot just clicked.
            kinds.append("activate")
        elif act == "click":
            pasting = ctx["pasting"] = a["button"] == 2
            px, py = ctx.get("point") or (a["x"], a["y"])
            twice = a["count"] == 2 or (
                a["button"] == 1 and _completes_double(d, px, py)
            )
            kinds = (["type"] if pasting else []) + (
                ["activate"] if twice else []
            ) or ["click"]
        said = a["key"] if act == "key" else a["text"]
        key = _grant(app)
        fenced = private.fully_fenced()
        judged = [(kinds, role, label, app, window)] + [
            ([k] if k else kinds, n.role, n.name, n.app, n.window)
            for k, n in also
        ]
        group, raised = "", None
        for ks, *seen in judged:
            g = next(
                (
                    g
                    for k in ks
                    if (g := guard.classify(k, *seen[:3]) or "")
                    and guard.asks(g, fenced)
                ),
                "",
            )
            if g:
                group, raised = g, seen
                break
        if group:
            # Ahead of every route, and no route is looked up: yolo
            # and a stored "always" do not reach a Send button.
            r, lb, ap, wn = ctx["raised"] = raised
            what = guard.sentence(
                group,
                _flat(ap, _TITLE_CAP),
                _flat(wn, _TITLE_CAP),
                _flat(r, 40),
                _flat(lb, _TITLE_CAP),
                said
                if r.casefold() == "password text"
                else _flat(said, _LINE_CAP),
                pasted=group == "secret" and bool(ctx.get("pasting")),
                dropped=group == "secret" and act == "drag",
            )
            if act == "drag":
                what += "\n" + self._drag_line(ctx)
            what += "\n" + _EVERY_TIME
            if self.approval_hook is None:
                raise _No(
                    "BLOCKED: this act needs the user's approval and there "
                    "is no interactive session to ask.\n" + what
                )
            return (
                Decision(
                    group=group, ask=True, key=key, what=what, keep=False
                ),
                ctx,
            )
        if unjudged and unjudged is not True:
            # A window too large to walk (`_past`), under its own
            # title where the target has one.
            if unjudged == "past":
                why = (
                    "so what a key like this reaches there was not all "
                    "read, and it may press a button nobody judged"
                )
            else:
                why = (
                    "and what would take the keys there is "
                    f"{_thing(unjudged.role, unjudged.name)}"
                    ", which does not say it is a text field — so where "
                    "the keys go was not all read"
                )
            what = (
                f'The keys go to window "{_flat(window, _TITLE_CAP)}" '
                f"({_flat(app, 60) or 'unknown'}), which holds more "
                f"elements than this program reads in one walk — {why}.\n"
                f"Key: {_flat(said, 60)}\n" + _EVERY_TIME
            )
            if self.approval_hook is None:
                raise _No(
                    "BLOCKED: the window holds more elements than this "
                    "program reads in one walk, so what these keys reach "
                    "there cannot be judged, and there is no interactive "
                    "session to ask."
                )
            return Decision(ask=True, key=key, what=what, keep=False), ctx
        if unjudged:
            what = (
                f'The keys go to window "{_flat(window, _TITLE_CAP)}" '
                f"({_flat(app, 60) or 'unknown'}), and nothing in it says "
                "which element has the keyboard, so this program cannot "
                "tell what they reach — and they commit, so they may press "
                "the window's button.\n"
                f"Key: {_flat(said, 60)}\n" + _EVERY_TIME
            )
            if self.approval_hook is None:
                raise _No(
                    "BLOCKED: nothing in the window says what has the "
                    "keyboard, so where the keys go cannot be judged and "
                    "there is no interactive session to ask. Give an "
                    "element."
                )
            return Decision(ask=True, key=key, what=what, keep=False), ctx
        # A stored yes is for one application, and a drag that lets go
        # in another is not that application's act
        across = act == "drag" and _grant(ctx["to_app"]) != key
        route = approvals.permit_reason(
            "screen_act", (key or _NO_GRANT) if not across else _NO_GRANT
        )
        if route is not None:
            return Decision(route=route, key=key), ctx
        if self.approval_hook is None:
            raise _No(
                "BLOCKED: acting on the private screen needs the user's "
                "approval and there is no interactive session to ask."
            )
        what = self._card(ctx)
        if not key:
            what += "\n" + _NO_NAME
        keep = bool(key) and not across
        return Decision(ask=True, key=key, what=what, keep=keep), ctx

    def _drop(self, s, d, a: dict, ctx: dict) -> list:
        """Where a drag lets go, read as its start is read: an element from the
        last look read again and placed, or a point and what is under it."""
        t = s.tree
        el = a["to_element"]
        if el:
            node = self._live(t, d, el)
            end: dict = {"s": s}
            self._point(d, node, el, end)
            w, (x, y) = end["window"], end["point"]
            reach = self._under(t, x, y, el, node)
            ctx.update(
                to_node=node,
                to_reach=reach,
                to_window=w,
                to_point=(x, y),
                to_app=node.app,
                to_title=node.window,
            )
            if reach is not None and not _same(reach, node):
                return [node, reach]
            return [node]
        x, y = a["to_x"], a["to_y"]
        sw, sh = d.size()
        if not (0 <= x < sw and 0 <= y < sh):
            raise _No(f"BLOCKED: ({x}, {y}) is off the {sw}×{sh} screen.")
        try:
            node = t.at(x, y)
        except tree.Unplaced:
            raise _No(_in_a_popup(f"({x}, {y})", False)) from None
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: what is under ({x}, {y}) cannot be judged — the "
                f"application there did not answer in {_said(_waited(t))} s. "
                "Look again, or let go on an element."
            ) from None
        top = self._top_at(d, x, y)
        if node is not None:
            app, title = node.app, node.window
        elif top is not None:
            app, title = self._app_of(d, top), top.title
        else:
            app = title = ""
        ctx.update(
            to_node=node,
            to_reach=None,
            to_window=top,
            to_point=(x, y),
            to_app=app,
            to_title=title,
        )
        return [node] if node is not None else []

    def _drag_ends(self, ctx: dict) -> tuple[str, str]:
        node = ctx.get("node")
        if node is not None:
            start = _thing(node.role, node.name)
        else:
            start = f"({ctx['x']}, {ctx['y']})"
        x, y = ctx["to_point"]
        far = ctx["to_node"]
        if ctx["to_element"]:
            return start, _thing(far.role, far.name)
        return start, f"({x}, {y})"

    def _drag_line(self, ctx: dict) -> str:
        start, end = self._drag_ends(ctx)
        return f"Drag: from {start} to {end}"

    def _point(self, d, node: tree.Node, el: str, ctx: dict) -> None:
        """The element's window and the screen point at its centre, from the
        element as it is now."""
        spot = self._spot(ctx["s"].tree, node, el)
        try:
            w = self._place(d, node, el)
        except _No:
            if spot is None:
                raise
            w = None
        here = None
        if w is not None:
            bx, by, bw, bh = node.box
            here = (w.x + bx + bw // 2, w.y + by + bh // 2)
        if spot is not None:
            sx, sy, sw, sh = spot
            there = (sx + sw // 2, sy + sh // 2)
            if there != here:

                def holds(v) -> bool:
                    return (
                        not (node.pid and v.pid and v.pid != node.pid)
                        and v.x <= sx
                        and v.y <= sy
                        and sx + sw <= v.x + v.w
                        and sy + sh <= v.y + v.h
                    )

                mine = []
                if node.box is not None:
                    corner = (sx - node.box[0], sy - node.box[1])
                    mine = [
                        v
                        for v in d.windows()
                        if (v.x, v.y) == corner and holds(v)
                    ]
                if len(mine) == 1:
                    w = mine[0]
                elif w is None or not holds(w):
                    raise _No(
                        f"BLOCKED: cannot place {_flat(el, 20)} on the "
                        "screen — use press or set_text, or look with a "
                        "picture."
                    )
                here = there
        ctx["window"], ctx["point"] = w, here

    def _spot(self, t, node: tree.Node, el: str):
        """The element's screen rectangle by its own account, or None; a
        stand-in for a tree that never heard of one is not asked."""
        spot = getattr(t, "spot", None)
        if spot is None:
            return None
        try:
            return spot(node)
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: {_flat(el, 20)} did not answer in "
                f"{_said(_waited(t))} s — look again."
            ) from None

    def _press_point(self, s, d, target: tree.Node, el: str, ctx) -> None:
        """Whether a press can be delivered as the click a user makes:
        `ctx["clicks"]`, with the point and the window when it can."""
        ctx["clicks"] = False
        t = s.tree
        if getattr(t, "spot", None) is None:
            return
        try:
            self._point(d, target, el, ctx)
            reach = t.at(*ctx["point"], near=target)
        except (_No, tree.NoAnswer, x11.Gone, ValueError):
            return
        if _as_judged(reach, target):
            ctx["reach"], ctx["clicks"] = reach, True

    def _under(self, t, x: int, y: int, el: str, near=None):
        """What a point reaches, climbing to the pressable; a point that cannot
        be answered cannot be judged."""
        try:
            return t.at(x, y) if near is None else t.at(x, y, near=near)
        except tree.Unplaced:
            raise _No(_in_a_popup(_flat(el, 20), True)) from None
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: what is under {_flat(el, 20)} cannot be judged — "
                f"the application there did not answer in "
                f"{_said(_waited(t))} s. Look again; nothing was done."
            ) from None

    def _live(self, t, d, el: str) -> tree.Node:
        """The element `el` of the last look, read again now."""
        eid = _flat(el, 20)
        look = _last_look
        seen = look[1].get(el) if look and look[0] is d else None
        if seen is None:
            raise _No(f"BLOCKED: no element {eid} — look again.")
        try:
            now = t.live(seen)
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: {eid} did not answer in {_said(_waited(t))} s — "
                "look again."
            ) from None
        if now is None or now.role != seen.role or now.name != seen.name:
            raise _No(
                f"BLOCKED: {eid} changed since you looked (it was "
                f"{_thing(seen.role, seen.name)}) — look again."
            )
        return now

    def _place(self, d, node: tree.Node, el: str):
        """The X window an element is drawn in, or refused."""
        wins = d.windows()
        frame = tuple(node.frame) if node.frame else None

        def sized(w) -> bool:
            return frame is not None and (w.w, w.h) == frame

        found = [
            w
            for w in wins
            if node.pid and w.pid == node.pid and w.title == node.window
        ]
        if not found:
            found = [w for w in wins if w.title == node.window]
        if not found:
            found = [
                w for w in wins if node.pid and w.pid == node.pid and sized(w)
            ]
        if not found:
            found = [w for w in wins if sized(w)]
        if len(found) > 1:
            found = [w for w in found if sized(w)]
        if len(found) != 1 or node.box is None:
            raise _No(
                f"BLOCKED: cannot place {_flat(el, 20)} on the screen — use "
                "press or set_text, or look with a picture."
            )
        return found[0]

    def _waiting(self, s, pid) -> list:
        """The windows of process `pid` that say they are modal, as (title,
        size)."""
        ask = getattr(s.tree, "modals", None)
        if ask is None or not pid:
            return []
        try:
            return list(ask(pid))
        except tree.NoAnswer:
            raise _No(
                "BLOCKED: where the keys would go cannot be judged — the "
                f"application did not answer in {_said(_waited(s.tree))} s. "
                "Look again, or give an element."
            ) from None

    def _takes_keys(self, s, d, w):
        """The window that takes keys sent to `w`'s program: `w`, or the dialog
        of that program that is waiting for an answer."""
        modal = self._waiting(s, w.pid)
        if not modal:
            return w
        tops = [(w.pid, title, size) for title, size in modal]
        if tree.matching(tops, w.title, (w.w, w.h), w.pid):
            return w
        over = [
            x
            for x in d.windows()
            if not getattr(x, "popup", False)
            and x.pid == w.pid
            and tree.matching(tops, x.title, (x.w, x.h), x.pid)
        ]
        if not over:
            raise _No(
                "BLOCKED: a dialog of this program is waiting for an answer "
                f'— "{_flat(modal[0][0], _TITLE_CAP)}" — and takes its '
                "keys, and its window could not be found on the screen. "
                "Look again; nothing was done."
            )
        return over[-1]

    def _keyboard(self, s, d):
        """The window that keys with no element go to, or None when the screen
        has none."""
        w = d.focused()
        if w is None:
            tops = [x for x in d.windows() if not getattr(x, "popup", False)]
            if not tops:
                return None
            w = tops[-1]
        return self._takes_keys(s, d, w)

    def _hand_over(self, args: dict) -> None:
        """Before keys with no element are judged: give the keyboard to the
        window that takes them, and wait for what holds it there."""
        quiet = (
            _No,
            _Interrupted,
            ValueError,
            x11.Gone,
            x11.Missing,
            tree.NoTree,
            tree.NoAnswer,
            RuntimeError,
            OSError,
        )
        try:
            a = self._arguments(dict(args))
            if a["act"] not in _KEYBOARD or a["element"]:
                return
            s = private.current()
            d = s.display if s.alive else None
            if d is None:
                return
            to = self._keyboard(s, d)
            now = d.focused()
            if to is None or (now is not None and now.xid == to.xid):
                return
            d.focus(to.xid)

            def claimed() -> bool:
                walk = self._walk(s, to.title, to.pid, False, (to.w, to.h))
                return bool(walk.focused) or not walk.nodes

            _until(claimed, _HOLDER_WAIT)
        except quiet:
            return

    def _not_behind(self, s, target: tree.Node, el: str) -> None:
        """Keys aimed at an element whose program has a dialog waiting go to
        the dialog (`_takes_keys`), and the click that aims them is dropped:
        refused unless the element is in that dialog."""
        modal = self._waiting(s, target.pid)
        if not modal:
            return
        own = (target.window, tuple(target.frame or ()))
        if any((t, tuple(f or ())) == own for t, f in modal):
            return
        raise _No(
            "BLOCKED: a dialog of this program is waiting for an answer — "
            f'window "{_flat(modal[0][0], _TITLE_CAP)}" — and it takes the '
            f"keys sent to {_flat(el, 20)}'s window. Act on the dialog; "
            "nothing was done."
        )

    def _top_at(self, d, x: int, y: int):
        """The topmost window containing a point: where a click goes."""
        for w in reversed(d.windows()):
            if w.x <= x < w.x + w.w and w.y <= y < w.y + w.h:
                return w
        return None

    def _app_of(self, d, w) -> str:
        """The application that owns an X window, as the last look named it."""
        look = _last_look
        if not look or look[0] is not d:
            return ""
        for n in look[1].values():
            if (n.pid == w.pid) if (w.pid and n.pid) else n.window == w.title:
                return n.app
        return ""

    @staticmethod
    def _past(act: str, a: dict, commits: bool, takers=()):
        """What a window too large to walk asks about every time: "past" for
        keys that commit and for every key that is neither one character nor a
        listed move."""
        if commits or (act == "key" and not _plain(a["key"])):
            return "past"
        return next((n for n in takers if "editable" not in n.states), False)

    def _walk(
        self, s, title: str, pid: int, commits: bool, size=None
    ) -> _Walk:
        """What keys sent into a window would reach, read NOW: one walk of the
        window, its elements kept to the program, the ones claiming the
        keyboard, and its defaults where the keys commit."""
        judged = (
            "BLOCKED: what has the keyboard cannot be judged — the "
            "application there did not answer. Look again, or give an "
            "element."
        )
        like = {"like": (pid, tuple(size))} if pid and size else {}
        try:
            snap = s.tree.look(window=title, cap=_WALK_CAP, **like)
        except tree.NoAnswer:
            raise _No(judged) from None
        except tree.NoTree:
            if not s.alive:
                raise _No(_STOPPED) from None
            raise _No(judged) from None
        if snap.unanswered - snap.late > 0 or snap.dropped:
            raise _No(judged)
        if snap.late:
            if snap.slow:
                raise _No(f"{_OUT_OF_TIME} {tree.slowly(snap)}")
            raise _No(_OUT_OF_TIME)
        if snap.left_out:
            raise _No(_PAST_LIMIT)
        every = list(snap.nodes.values())
        if not pid and len({n.pid for n in every if n.pid}) > 1:
            raise _No(
                "BLOCKED: what has the keyboard cannot be judged — the "
                "window names no program, and more than one program has a "
                "window of that title. Give an element."
            )
        nodes = [n for n in every if not (pid and n.pid) or n.pid == pid]
        focused = [n for n in nodes if "focused" in n.states]
        defaults = (
            [n for n in nodes if "is default" in n.states] if commits else []
        )
        app = next((n.app for n in nodes if n.app), "")
        return _Walk((nodes, focused, defaults, app, bool(snap.cut)))

    def _card(self, ctx: dict) -> str:
        """The card for an act no group claims: what, in what, to what."""
        lines = [
            f"Act: {_act_word(ctx)} on the private screen",
            f"Application: {_flat(ctx['app'], _TITLE_CAP) or 'unknown'}",
            f"Window: {_flat(ctx['title'], _TITLE_CAP) or 'none'}",
        ]
        if ctx["target"] is not None:
            lines.append(f"Element: {_thing(ctx['role'], ctx['label'])}")
            held = ctx.get("holders") or ()
            if held:
                lines.append(
                    "Keyboard held by: "
                    + ", ".join(_thing(n.role, n.name) for n in held[:3])
                    + " — the keys go there"
                )
            reach = ctx.get("reach")
            if reach is not None and not _same(reach, ctx["target"]):
                lines.append(
                    f"Under the point: {_thing(reach.role, reach.name)}"
                )
        elif ctx.get("x") is not None:
            lines.append(f"Point: ({ctx['x']}, {ctx['y']})")
        if ctx["act"] == "drag":
            x, y = ctx["to_point"]
            far = ctx["to_node"]
            if ctx["to_element"]:
                lines.append(f"Let go on: {_thing(far.role, far.name)}")
            elif far is not None:
                lines.append(
                    f"Let go at: ({x}, {y}), on {_thing(far.role, far.name)}"
                )
            else:
                lines.append(f"Let go at: ({x}, {y})")
            if _grant(ctx["to_app"]) != _grant(ctx["app"]):
                lines.append(
                    "In application: "
                    + (_flat(ctx["to_app"], _TITLE_CAP) or "unknown")
                )
        if ctx["act"] == "key":
            lines.append(f"Key: {_flat(ctx['key'], 60)}")
        elif ctx["text"]:
            lines.append(f"Text: {_flat(ctx['text'], _LINE_CAP)}")
        return "\n".join(lines)

    def _named(self, ctx: dict) -> tuple[str, str]:
        raised = ctx.get("raised")
        app, title = ctx.get("app"), ctx.get("title")
        if raised is not None:
            role, label, app, title = raised
            what = _flat(label, 60) or _flat(role, 40)
        elif ctx.get("target") is not None:
            what = _flat(ctx.get("label"), 60) or _flat(ctx.get("role"), 40)
        elif ctx.get("x") is not None:
            what = f"({ctx['x']}, {ctx.get('y')})"
        else:
            what = "the keyboard"
        return what, _flat(app, 40) or _flat(title, 40) or "unknown"

    def _headline(self, ctx: dict) -> str:
        """The card's one-line second argument: the act and its target, never
        the text."""
        what, where = self._named(ctx)
        return f"screen {_act_word(ctx)} {what} · {where}"

    def _saying(self, ctx: dict) -> str:
        """The act as the view-only window's title says it while it runs: what
        is being done to what, and never the text typed or the key."""
        what, where = self._named(ctx)
        act = str(ctx.get("act") or "acting")
        if act == "click":
            doing = f"{_click_word(ctx)}ing"
        else:
            doing = _DOING.get(act, act)
        if what == "the keyboard":
            doing = {"type": "typing", "key": "sending a key"}.get(act, doing)
            return f"{doing} · {where}"
        return f"{doing} {what} · {where}"

    def _tell(self, ctx: dict, lead: str = "") -> None:
        """Tell the view-only window what this act is, as it starts, or with
        `lead` that it is waiting on a card."""
        try:
            watch.say(lead + self._saying(ctx))
            point = ctx.get("point")
            if (
                not lead
                and ctx.get("act") in ("press", "set_text")
                and not ctx.get("clicks")
                and point is not None
            ):
                watch.pressed(ctx.get("d"), *point)
        except Exception:  # noqa: BLE001
            pass

    # -- the act -----------------------------------------------------------

    def run(
        self,
        act="",
        element="",
        x=None,
        y=None,
        text=None,
        key="",
        amount=None,
        button=None,
        count=None,
        to_element=None,
        to_x=None,
        to_y=None,
        **_,
    ) -> str:
        # Before anything: a refusal, an early return and the password
        # write nothing here, and only an approved card writes True.
        self.prompt_answered = False
        self._shown = None
        # The mark, here and not in `decide`: the probe runs on every
        # turn and describes, it does not act.
        from yvsai.core import backend

        if not backend.is_local():
            return _REMOTE
        refused = consent.refusal(self._hosted())
        if refused:
            return refused
        if consent.protected():
            if self._hook("mark_hook") is None:
                return _ACT_UNRECORDED
            self._mark()
        args = {
            "act": act,
            "element": element,
            "x": x,
            "y": y,
            "text": text,
            "key": key,
            "amount": amount,
            "button": button,
            "count": count,
            "to_element": to_element,
            "to_x": to_x,
            "to_y": to_y,
        }
        self._hand_over(args)
        d, ctx = self._decide(args)
        if d.refuse:
            return d.refuse
        if ctx["act"] == "ask_password":
            return self._password(ctx)
        if d.ask:
            # `decide` refused an ask with nobody to put it to.
            hook = self.approval_hook
            # The card body FIRST: the approval card wraps and
            # scrolls its first argument and never cuts it, and
            # draws the second as one cropped row
            self._tell(ctx, "waiting for your answer: ")
            choice = hook(d.what, self._headline(ctx))
            if not approved(choice):
                return refusal_message(choice)
            self.prompt_answered = True
            if d.keep and d.key:
                approvals.record_tool("screen_act", d.key, choice)
        s = ctx["s"]
        try:
            if d.ask:
                self._again(ctx)
            # From here the screen may have been touched, whatever
            # comes back: a stop past this line says so
            # (`_stoppable`).
            self._acting = True
            self._tell(ctx)
            return self._perform(ctx)
        except _No as e:
            return str(e)
        except x11.Gone:
            return _STOPPED
        except tree.NoTree as e:
            if not s.alive:
                return _STOPPED
            return _unreadable(e)
        except tree.NoAnswer:
            if not s.alive:
                return _STOPPED
            return (
                "BLOCKED: the screen's elements did not answer — look again."
            )
        except x11.BadKey as e:
            return f"error: {_flat(str(e), _LINE_CAP)}"
        except ValueError as e:
            return f"BLOCKED: {_flat(str(e), _LINE_CAP)}"
        except (x11.Missing, RuntimeError, OSError) as e:
            return f"error: {_flat(str(e), _LINE_CAP)}"

    def _again(self, ctx: dict) -> None:
        """Read what the act depends on once more after a card was answered."""
        s, d = ctx["s"], ctx["d"]
        eid = _flat(ctx["element"], 20)
        moved = "changed while you were asked — look again; nothing was done."
        if "node" in ctx:
            was = ctx["node"]
            t = s.tree
            try:
                now = t.live(was)
            except tree.NoAnswer:
                raise _No(
                    f"BLOCKED: {eid} did not answer in {_said(_waited(t))} s "
                    "— look again."
                ) from None
            if now is None or (now.role, now.name) != (was.role, was.name):
                raise _No(f"BLOCKED: {eid} {moved}")
            ctx["node"] = ctx["target"] = now
            if ctx["act"] == "press":
                self._press_point(s, d, now, ctx["element"], ctx)
            elif ctx["act"] not in _THROUGH_TREE:
                self._point(d, now, ctx["element"], ctx)
            if ctx["act"] in _KEYBOARD:
                walk = self._walk(s, now.window, now.pid, ctx["commits"])
                if walk.sig(focus=True) != ctx["walk"]:
                    raise _No(f"BLOCKED: {eid}'s window {moved}")
        elif ctx.get("x") is not None:
            x, y = ctx["x"], ctx["y"]
            t = s.tree
            try:
                now = t.at(x, y)
            except tree.Unplaced:
                raise _No(_in_a_popup(f"({x}, {y})", False)) from None
            except tree.NoAnswer:
                raise _No(
                    f"BLOCKED: what is under ({x}, {y}) cannot be judged — "
                    f"the application there did not answer in "
                    f"{_said(_waited(t))} s. Look again, or act on an element."
                ) from None
            was = ctx["target"]
            if (now is None) != (was is None) or (
                now is not None
                and (now.role, now.name) != (was.role, was.name)
            ):
                raise _No(f"BLOCKED: what is under ({x}, {y}) {moved}")
        else:
            f = d.focused()
            if f is None or f.xid != ctx["window"].xid:
                raise _No(
                    "BLOCKED: the keyboard moved to another window while "
                    "you were asked — look again; nothing was done."
                )
            walk = self._walk(s, f.title, f.pid, ctx["commits"], (f.w, f.h))
            if walk.sig(focus=True) != ctx["walk"]:
                raise _No(f"BLOCKED: what has the keyboard {moved}")
        if ctx["act"] == "drag":
            self._drop_again(ctx, moved)

    def _drop_again(self, ctx: dict, moved: str) -> None:
        """The far end of a drag, read again after its card: the element as it
        is now and where it is now, or what the point reaches and the window
        over it."""
        s, d = ctx["s"], ctx["d"]
        t = s.tree
        was = ctx["to_node"]
        el = ctx["to_element"]
        if el:
            eid = _flat(el, 20)
            try:
                now = t.live(was)
            except tree.NoAnswer:
                raise _No(
                    f"BLOCKED: {eid} did not answer in {_said(_waited(t))} s "
                    "— look again."
                ) from None
            if now is None or (now.role, now.name) != (was.role, was.name):
                raise _No(f"BLOCKED: {eid} {moved}")
            w = self._place(d, now, el)
            bx, by, bw, bh = now.box
            ctx.update(
                to_node=now,
                to_window=w,
                to_point=(w.x + bx + bw // 2, w.y + by + bh // 2),
            )
            return
        x, y = ctx["to_point"]
        try:
            now = t.at(x, y)
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: what is under ({x}, {y}) cannot be judged — the "
                f"application there did not answer in {_said(_waited(t))} s. "
                "Look again, or let go on an element."
            ) from None
        top, had = self._top_at(d, x, y), ctx["to_window"]
        if (
            (now is None) != (was is None)
            or (
                now is not None
                and (now.role, now.name) != (was.role, was.name)
            )
            or (top.xid if top else None) != (had.xid if had else None)
        ):
            raise _No(f"BLOCKED: what is under ({x}, {y}) {moved}")

    def _perform(self, ctx: dict) -> str:
        act, s, d = ctx["act"], ctx["s"], ctx["d"]
        eid = _flat(ctx["element"], 20)
        if act == "press" and ctx.get("clicks"):
            return self._press_by_click(ctx, eid)
        if act in ("press", "set_text"):
            return self._through_tree(ctx)
        if act == "drag":
            return self._drag(ctx, eid)
        if "node" in ctx:
            w, (px, py) = ctx["window"], ctx["point"]
            self._aim(d, w, px, py, eid, keys=act in _KEYBOARD)
            self._lands(ctx, eid)
            node = ctx["node"]
            title = _flat(w.title, _TITLE_CAP)
            to = f'{_thing(node.role, node.name)} in window "{title}"'
            if act == "click":
                d.click(px, py, ctx["button"], ctx["count"])
                _clicked(d, px, py, ctx)
                done = f"{_click_word(ctx)}ed {to}"
            elif act == "scroll":
                n = ctx["amount"]
                d.scroll(px, py, n)
                done = f"scrolled {abs(n)} {'down' if n > 0 else 'up'} on {to}"
            else:
                # Into the element itself: the window has the
                # keyboard now, and a click is what gives it to
                # the field.
                d.click(px, py)
                _clicked(d, px, py, {})
                f = d.focused()
                if f is None or f.xid != w.xid:
                    # Not BLOCKED: the click happened.
                    raise _No(
                        f"error: clicked {to}, but its window lost the "
                        "keyboard, so nothing was typed — look again."
                    )
                aimed = to
                holder = ctx["holder"] = self._holds(ctx, aimed)
                if holder is None:
                    to = f'window "{title}"'
                elif not _same(holder, node):
                    to = (
                        f"{_thing(holder.role, holder.name)} in window "
                        f'"{title}", which kept the keyboard when '
                        f"{_thing(node.role, node.name)} was clicked"
                    )

                def same_holder() -> bool:
                    try:
                        now = self._holds(ctx, aimed)
                    except _No:
                        return False
                    was = ctx["holder"]
                    if now is None or was is None:
                        return now is was
                    return _as_judged(now, was)

                ctx["recheck"] = same_holder
                try:
                    done = self._keys(d, ctx, f"into {to}")
                except (ValueError, x11.BadKey) as e:
                    # Not BLOCKED: the click happened.
                    raise _No(
                        f"error: clicked {to}, then nothing was "
                        f"{'typed' if act == 'type' else 'pressed'}: "
                        f"{_flat(str(e), _LINE_CAP)}"
                    ) from None
            self._show(
                _click_word(ctx) if act == "click" else act,
                node.name or node.role,
                node.app or w.title,
            )
            return done
        if act in ("click", "scroll"):
            x, y = ctx["x"], ctx["y"]
            # Checked where it lands: the pointer first, then the
            # window under it against the one judged, then the
            # click.
            d.move(x, y)
            top, under = ctx.get("top"), d.under_pointer()
            if (under.xid if under else None) != (top.xid if top else None):
                raise _No(
                    f"BLOCKED: another window came under ({x}, {y}) — look "
                    "again; nothing was done."
                )
            word = _click_word(ctx) if act == "click" else act
            if act == "click":
                d.click(x, y, ctx["button"], ctx["count"])
                _clicked(d, x, y, ctx)
            else:
                d.scroll(x, y, ctx["amount"])
            under = d.under_pointer()
            if under is None:
                self._show(word, f"({x}, {y})", "no window")
                return f"{word}ed at ({x}, {y}), over no window"
            title = _flat(under.title, _TITLE_CAP)
            if act == "click":
                try:
                    d.focus(under.xid)
                except ValueError:
                    title += " (the keyboard stayed where it was)"
                done = f'{word}ed at ({x}, {y}) in window "{title}"'
            else:
                n = ctx["amount"]
                done = (
                    f"scrolled {abs(n)} {'down' if n > 0 else 'up'} at "
                    f'({x}, {y}) in window "{title}"'
                )
            self._show(word, f"({x}, {y})", under.title)
            return done
        f = d.focused()
        if f is None:
            raise _No(
                "BLOCKED: window "
                f'"{_flat(ctx["window"].title, _TITLE_CAP)}" did not take '
                "the keyboard — click where you want to type; nothing was "
                "done."
            )
        if f.xid != ctx["window"].xid:
            raise _No(
                "BLOCKED: the keyboard moved to another window — look "
                "again; nothing was done."
            )
        title = _flat(f.title, _TITLE_CAP)

        def same_focus() -> bool:
            try:
                walk = self._walk(
                    s, f.title, f.pid, ctx["commits"], (f.w, f.h)
                )
            except _No:
                return False
            return walk.sig(focus=True) == ctx["walk"]

        ctx["recheck"] = same_focus
        done = self._keys(d, ctx, f'into window "{title}"')
        self._show(act, "", f.title)
        return done

    def _drag(self, ctx: dict, eid: str) -> str:
        """Press at the start, move with the button held, let go at the far
        end."""
        s, d = ctx["s"], ctx["d"]
        t = s.tree
        start, end = self._drag_ends(ctx)
        if "node" in ctx:
            w, (x1, y1) = ctx["window"], ctx["point"]
            self._aim(d, w, x1, y1, eid, keys=False)
            self._lands(ctx, eid)
            node = ctx["node"]
            label, app = node.name or node.role, node.app or w.title
        else:
            x1, y1 = ctx["x"], ctx["y"]
            d.move(x1, y1)
            top, under = ctx.get("top"), d.under_pointer()
            if (under.xid if under else None) != (top.xid if top else None):
                raise _No(
                    f"BLOCKED: another window came under ({x1}, {y1}) — "
                    "look again; nothing was done."
                )
            label, app = start, under.title if under else "no window"
        x2, y2 = ctx["to_point"]
        where = _flat(ctx["to_element"], 20) or f"({x2}, {y2})"
        want = ctx["to_window"]
        want = want.xid if want is not None else None
        over = self._top_at(d, x2, y2)
        if (over.xid if over else None) != want:
            raise _No(
                f"BLOCKED: another window is over {where} now — look again; "
                "nothing was done."
            )
        try:
            now = t.at(x2, y2)
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: what is under {where} cannot be judged now — the "
                f"application there did not answer in {_said(_waited(t))} s. "
                "Look again; nothing was done."
            ) from None
        was, reach = ctx["to_node"], ctx.get("to_reach")
        if not (
            (now is None and was is None)
            or (was is not None and _as_judged(now, was))
            or (reach is not None and _as_judged(now, reach))
        ):
            raise _No(
                f"BLOCKED: something other than what was judged is under "
                f"{where} — look again; nothing was done."
            )

        had = {w.xid for w in d.windows()}
        began = ctx["window"] if "node" in ctx else ctx.get("top")
        own = began.pid if began is not None else None

        def settle() -> bool:
            for w in reversed(d.windows()):
                if w.xid not in had and own and w.pid == own:
                    continue
                if w.x <= x2 < w.x + w.w and w.y <= y2 < w.y + w.h:
                    return w.xid == want
            return want is None

        # The press of a drag is a press: on a spot just clicked it is
        # the second, and the next click there would be.
        _clicked(d, x1, y1, {})
        if not d.drag(x1, y1, x2, y2, settle):
            raise _No(
                f"error: picked up {start}, but another window came under "
                f"{where}, so it was put back where it was and nothing was "
                "dropped — look again."
            )
        self._show("drag", label, app)
        into = ctx["to_window"]
        if into is None:
            return f"dragged {start} to {end}, over no window"
        return (
            f"dragged {start} to {end} in window "
            f'"{_flat(into.title, _TITLE_CAP)}"'
        )

    def _aim(self, d, w, px: int, py: int, eid: str, keys: bool) -> None:
        """Raise the element's window, give it the keyboard, put the pointer on
        the element, and check both took."""
        if getattr(w, "popup", False):
            if keys:
                raise _No(
                    f"BLOCKED: {eid} is in a popup, which has no keyboard "
                    "of its own — click it, then send the keys with no "
                    "element."
                )
        else:
            d.raise_window(w.xid)
            d.focus(w.xid)
        d.move(px, py)
        under = d.under_pointer()
        if under is None or under.xid != w.xid:
            raise _No(f"BLOCKED: another window is over {eid} — look again.")
        if keys:
            f = d.focused()
            if f is None or f.xid != w.xid:
                raise _No(
                    f"BLOCKED: {eid}'s window would not take the keyboard — "
                    "look again."
                )

    def _lands(self, ctx: dict, eid: str) -> None:
        """Anything else refuses, with nothing done."""
        x, y = ctx["point"]
        t = ctx["s"].tree
        try:
            now = (
                t.at(x, y, near=ctx["node"])
                if getattr(t, "spot", None) is not None
                else t.at(x, y)
            )
        except tree.Unplaced:
            raise _No(_in_a_popup(eid, True)) from None
        except tree.NoAnswer:
            raise _No(
                f"BLOCKED: what is under {eid} cannot be judged now — the "
                f"application there did not answer in {_said(_waited(t))} s. "
                "Look again; nothing was done."
            ) from None
        reach = ctx.get("reach")
        if not (
            _as_judged(now, ctx["node"])
            or (reach is not None and _as_judged(now, reach))
        ):
            raise _No(
                f"BLOCKED: something other than {eid} is under the pointer "
                "— look again; nothing was done."
            )

    def _holds(self, ctx: dict, to: str):
        """The one holder, or None."""
        s, node = ctx["s"], ctx["node"]
        verb = "typed" if ctx["act"] == "type" else "pressed"
        away = (
            f"error: clicked {to}, but the keyboard is not where the act "
            f"was aimed, so nothing was {verb} — look again."
        )
        seen: dict = {}

        def claimed() -> bool:
            walk = self._walk(s, node.window, node.pid, ctx["commits"])
            seen["walk"] = walk
            return bool(walk.focused) or not walk.nodes

        try:
            _until(claimed, _HOLDER_WAIT)
        except _Interrupted:
            raise _No(
                f"error: clicked {to}, then the turn was stopped, so nothing "
                f"was {verb}."
            ) from None
        except _No as e:
            if not s.alive or str(e) == _STOPPED:
                raise _No(_STOPPED) from None
            raise _No(
                f"error: clicked {to}, then what holds the keyboard could "
                f"not be read, so nothing was {verb} — look again."
            ) from None
        walk = seen["walk"]
        if walk.nodes and not walk.focused:
            raise _No(
                f"error: clicked {to}, but what has the keyboard could not "
                f"be found, so nothing was {verb} — look again."
            )
        judged = [j for j in ctx["judged"] if j is not None]
        for n in (*walk.focused, *walk.defaults):
            if not any(_as_judged(n, j) for j in judged):
                raise _No(away)
        holder = walk.focused[0] if len(walk.focused) == 1 else None
        # The multi-line exemption belongs to what takes the keys.
        if ctx.get("lines") and (
            holder is None or "multi line" not in holder.states
        ):
            raise _No(
                f"error: clicked {to}, but what holds the keyboard takes one "
                "line, so nothing was typed — type the line, then key "
                "Return, then look."
            )
        return holder

    def _keys(self, d, ctx: dict, where: str) -> str:
        if ctx["act"] == "key":
            name = _flat(ctx["key"], 60)
            try:
                d.key(ctx["key"])
            except x11.Interrupted as e:
                if e.typed:
                    return f"pressed {name} {where} — stopped"
                return f"{name} was not pressed — stopped"
            return f"pressed {name} {where}"
        text = ctx["text"]
        total, sent = len(text), 0

        def stopped(n: int) -> str:
            # One sentence for both stops: between pieces, and
            # inside one.
            return f"typed {n} of {total} characters {where} — stopped"

        recheck = ctx.get("recheck")
        for i in range(0, total, x11.MAX_TEXT):
            if i and self._stop_requested():
                return stopped(sent)
            # The keyboard read again between pieces, so a program
            # that moved it is exposed to one piece and not the
            # whole text.
            if i and recheck is not None and not recheck():
                return (
                    stopped(sent) + ", because what holds the keyboard changed"
                )
            piece = text[i : i + x11.MAX_TEXT]
            try:
                d.type_text(piece)
            except x11.Interrupted as e:
                # Esc inside a piece: `typed` counts this
                # piece's strokes, a CRLF as one; the count is
                # in characters.
                return stopped(sent + _chars(piece, e.typed))
            except ValueError as e:
                if not sent:
                    raise
                raise _No(
                    f"error: typed {sent} of {total} characters {where}, "
                    f"then: {_flat(str(e), _LINE_CAP)}"
                ) from None
            sent += len(piece)
        return f"typed {sent} characters {where}"

    def _stop_requested(self) -> bool:
        """Whether the stop key has been pressed, asked between the pieces of a
        long text: the type stops there, and `_stoppable` answers the call with
        the stop message and traces how much had gone."""
        return private.aborted()

    def _through_tree(self, ctx: dict) -> str:
        """Press and set_text: the element's own action, through the tree."""
        act, s, node = ctx["act"], ctx["s"], ctx["node"]
        eid = _flat(ctx["element"], 20)
        t = s.tree
        try:
            if act == "press":
                ok = t.press(node)
            else:
                ok = t.set_text(node, ctx["text"])
        except tree.NoAnswer:
            return self._unknown(eid, t)
        except tree.NoTree:
            if not s.alive:
                return _STOPPED
            return self._unknown(eid, t)
        except ValueError as e:
            # `set_text`'s refusal names the reason and never the
            # text.
            return f"error: {_flat(str(e), _LINE_CAP)}"
        if not ok:
            return (
                f"error: {act} did nothing on {eid} — it does not take that "
                "action; try click."
            )
        where = (
            f'in window "{_flat(node.window, _TITLE_CAP)}" '
            f"({_flat(node.app, 60) or 'unknown'})"
        )
        self._show(act, node.name or node.role, node.app or node.window)
        if act == "press":
            return (
                f"pressed {_thing(node.role, node.name)} {where}"
                + self._left(t, node)
            )
        return (
            f"set the text of {_thing(node.role, node.name)} {where} — "
            f"{len(ctx['text'])} characters"
        )

    def _press_by_click(self, ctx: dict, eid: str) -> str:
        """A press delivered as one left click on the element (`_press_point`
        has the reason), and said as a press."""
        s, d, node = ctx["s"], ctx["d"], ctx["node"]
        w, (px, py) = ctx["window"], ctx["point"]
        try:
            _until(lambda: not _completes_double(d, px, py), _DOUBLE_S + 0.5)
        except _Interrupted:
            # What the trace keeps of it; the loop puts the stop
            # over it.
            raise _No(
                f"error: the turn was stopped before {eid} was pressed; "
                "nothing was pressed."
            ) from None
        try:
            self._aim(d, w, px, py, eid, keys=False)
            self._lands(ctx, eid)
        except _No as e:
            # What the probe could check the run could not: the
            # window would not come to the front, or something else
            # is under the point now.
            if private.aborted() or not str(e).startswith("BLOCKED:"):
                raise
            return self._through_tree(ctx)
        d.click(px, py)
        _clicked(d, px, py, {})
        where = (
            f'in window "{_flat(node.window, _TITLE_CAP)}" '
            f"({_flat(node.app, 60) or 'unknown'})"
        )
        self._show("press", node.name or node.role, node.app or node.window)
        return f"pressed {_thing(node.role, node.name)} {where}" + self._left(
            s.tree, node
        )

    def _left(self, t, node: tree.Node) -> str:
        """What a press left a check box, a radio button or a toggle reading,
        as the tail of the result; "" for anything else."""
        if node.role not in _STATEFUL:
            return ""
        was = bool(_ON & node.states)
        seen: dict = {}

        def moved() -> bool:
            now = seen["now"] = t.live(node)
            return now is None or bool(_ON & now.states) != was

        try:
            _until(moved, _STATE_WAIT, 0.05)
        except (_Interrupted, tree.NoAnswer, tree.NoTree):
            return ""
        now = seen.get("now")
        if now is None:
            return ""
        on = bool(_ON & now.states)
        if node.role == "toggle button":
            word = "on" if on else "off"
        else:
            word = "checked" if on else "not checked"
        if on == was:
            return (
                f" — it still reads {word}, so the press may not have "
                "taken; look before pressing again"
            )
        return f" — now {word}"

    def _unknown(self, eid: str, t) -> str:
        return (
            f"{eid} did not answer in {_said(_waited(t))} s — "
            "the act may or may not have happened; look again before "
            "repeating it."
        )

    def _show(self, act: str, label: str, app: str) -> None:
        self._shown = {
            "act": act,
            "label": _flat(label, 40),
            "app": _flat(app, 30),
        }

    def _password(self, ctx: dict) -> str:
        """One masked prompt, and the user's answer typed into the field."""
        # A fixed sentence: this path's context names no target the way
        # an act's does, and the prompt is the user's.
        watch.say("asking you for a password")
        s, node = ctx["s"], ctx["node"]
        eid = _flat(ctx["element"], 20)
        hook = self._hook("secret_hook")
        if hook is None:
            return (
                "BLOCKED: there is no interactive session to ask the user "
                "for the password, so nothing was typed."
            )
        field = _flat(node.name, 80) or eid
        title = (
            "password; the private screen's programs can read it: "
            f'"{_crop_cells(_flat(node.app, None), 7) or "unknown"}" '
            f'"{_crop_cells(_flat(node.name, None), 10) or eid}"'
        )
        try:
            answer = hook(title)
        # A prompt that failed types nothing; its error is not
        # repeated, since nothing here may carry what a user
        # half-typed.
        except Exception:  # noqa: BLE001
            return (
                "error: the password prompt could not be put, so nothing "
                "was typed."
            )
        # Four answers, four values: the text, "" for answered blank,
        # CANCELLED (not a str) for Escape, None for nobody answering.
        if answer is None:
            return (
                "BLOCKED: nobody answered the password prompt, so nothing "
                "was typed."
            )
        if not isinstance(answer, str):
            return (
                "BLOCKED: the user cancelled the password prompt, so "
                "nothing was typed."
            )
        if answer == "":
            return (
                "BLOCKED: the password prompt was answered blank, so "
                "nothing was typed."
            )
        n = len(answer)
        t = None
        try:
            # Inside the guard: the screen can end while the prompt
            # is up, and then even asking for its tree is `NoTree`.
            t = s.tree
            now = t.live(node)
            if (
                now is None
                or now.role != "password text"
                or now.name != node.name
            ):
                return (
                    f"BLOCKED: {eid} changed while the password was asked "
                    "for, so nothing was typed — look again."
                )
            # The one act of this path; a stop from here may find
            # it done.
            self._acting = True
            ok = t.set_text(now, answer)
        except ValueError:
            return (
                "error: the password cannot be sent to the field — it holds "
                "a character D-Bus cannot carry — so nothing was typed."
            )
        except tree.NoAnswer:
            return (
                f"{eid} did not answer in "
                f"{_said(_waited(t))} s — the password may or "
                "may not have been typed; look again before asking again."
            )
        except tree.NoTree as e:
            if not s.alive:
                return _STOPPED
            return _unreadable(e)
        except Exception:  # noqa: BLE001
            return (
                f"error: {eid} could not be reached — the password may or "
                "may not have been typed; look again before asking again."
            )
        finally:
            answer = None
        if not ok:
            return (
                f"error: ask_password did nothing on {eid} — it does not "
                "take that action; try click."
            )
        self._show("ask_password", field, node.app or node.window)
        return f"typed into {field} — {n} characters, not shown"


# -- opening ----------------------------------------------------------------

# How long `screen_open` waits for a window, the program's exit, or neither.
# Said in the sentence for the third, so it is a whole number of seconds.
_OPEN_WAIT = 5.0
_FRAME_WAIT = 1.0
_FRAME_POLL = 0.02
# How long a program is given to say that a window just resized has its new
# size.
_FILL_WAIT = 2.0
_FILL_POLL = 0.05
# The kind of window that is an application's own, and so the only kind given
# the whole screen
_FILLED = ("normal",)
_APART, _UNREAD = "apart", "unread"
# How long a program asked to go is given before it is killed, and how long the
# kill is given to be seen
_END_TERM = 2.0
_END_KILL = 1.0
_commands: dict[str, str] = {}
_FLAT = 4


def _fills(w, shape, screen, wins) -> bool:
    """Whether a window that has just opened is one to give the screen."""
    sw, sh = screen
    if getattr(w, "popup", False) or shape.transient:
        return False
    if shape.kinds and shape.kinds[0] not in _FILLED:
        return False
    if (w.x, w.y, w.w, w.h) == (0, 0, sw, sh):
        return False
    most, least = shape.most, shape.least
    if most is not None and (most[0] < sw or most[1] < sh):
        return False
    if least is not None and (least[0] > sw or least[1] > sh):
        return False
    for o in wins:
        if o.xid == w.xid or getattr(o, "popup", False):
            continue
        if (o.w, o.h) != (sw, sh):
            continue
        if w.pid and o.pid:
            if w.pid == o.pid:
                return False
        elif o.title == w.title:
            return False
    return True


def _drawn(d, w) -> bool:
    """Whether a window has drawn its first frame, read off the screen."""
    sw, sh, rgb = d.capture()
    x0, x1 = max(0, w.x), min(sw, w.x + w.w)
    y0, y1 = max(0, w.y), min(sh, w.y + w.h)
    if x1 <= x0 or y1 <= y0:
        return True
    seen: set = set()
    for y in range(y0, y1, 3):
        row = rgb[(y * sw + x0) * 3 : (y * sw + x1) * 3]
        seen.update(zip(row[0::9], row[1::9], row[2::9], strict=False))
        if len(seen) > _FLAT:
            return True
    return False


# `_ACT_UNRECORDED`'s twin: a program started on a screen that is not fully
# fenced is text from that screen the conversation will hold
_OPEN_UNRECORDED = _ACT_UNRECORDED


def _door(protected: bool) -> str:
    """The gate's door for a card worded for this screen: `private` for a fully
    fenced one, `private-unfenced` for one that is not."""
    return "private-unfenced" if protected else "private"


def _fence_word(protected: bool) -> str:
    return "not fully fenced" if protected else "fully fenced"


def _open_card(command: str, protected: bool) -> str:
    """What the card prints: the command, and where it will run."""
    fence = ", which is not fully fenced" if protected else ""
    return f"{command} (on the private screen{fence})"


# A plugin's program passes `Command.gate` here as on the `bash` door
_PLUGIN_PROGRAM = (
    "BLOCKED: this command runs a plugin's program, and a plugin's "
    "program runs only through bash, under that plugin's own fence and "
    "environment. screen_open does not start one."
)


def _runs_a_plugin(command: str) -> bool:
    try:
        from yvsai.store.plugins import fence

        return bool(fence.programs_named(command))
    except Exception:  # noqa: BLE001
        return False


class ScreenOpen(_ScreenTool):
    """Start a program on the private screen, from a command line."""

    _doing = "getting ready to start a program"
    name = "screen_open"
    display = "Open"
    dangerous = True
    read_only = False
    # Filled by the session for every tool that has the attribute; None in
    # headless use, where anything that would ask is refused instead.
    approval_hook = None
    prompt_answered: bool | None = None
    # The door the shell's gate is asked at, chosen per call by `_as` from
    # the wording the card uses (or would use).
    _asking = threading.local()
    description = (
        "Start a program that has a window, on a private screen you can then "
        "look at and act on. The command line is run by bash exactly as "
        "written and goes through the bash tool's approval check, but an "
        "approval given to one does not carry to the other. It answers "
        f"when a new window appears, when the program exits, or after "
        f"{int(_OPEN_WAIT)} s; then screen_look lists what is on the screen. "
        "For anything without a window use bash. A Chromium-based "
        "browser lists its pages only if started with "
        "--force-renderer-accessibility. With end instead, it "
        "ends a program it started and what that program started — the "
        "way out of one that stopped answering."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": (
                    "the command line that starts the program, e.g. "
                    "'zenity --info --text=hello' or 'gedit notes.txt'"
                ),
            },
            "end": {
                "type": "integer",
                "description": (
                    "instead of command: the pid screen_open gave for a "
                    "program, to end it"
                ),
            },
        },
    }

    def header(self, args: dict) -> str:
        return _flat(args.get("command"), 60)

    def row(self, args: dict) -> str | None:
        end = args.get("end")
        if end not in (None, "", False):
            return f"end pid {_flat(end, 12)}"
        return _flat(args.get("command"), 60)

    @property
    def gate_door(self) -> str:
        """The door `Command.gate` and `Command.permit_probe` ask
        `Approvals.check` at: one per WORDING of the card, because a stored
        answer is an answer to what its card said."""
        door = getattr(ScreenOpen._asking, "door", None)
        return door or _door(consent.protected())

    def _as(self, protected: bool, ask):
        """`ask()`, with the gate's door the one for this wording."""
        ScreenOpen._asking.door = _door(protected)
        try:
            return ask()
        finally:
            ScreenOpen._asking.door = None

    def _before(self, command) -> tuple[str | None, bool]:
        """(the refusal, or None; whether the screen is protected)."""
        from yvsai.core import backend

        # The workspace first, as every screen tool asks it first.
        if not backend.is_local():
            return _REMOTE, False
        from yvsai.tools.permissions import plan_refusal, read_refusal

        door = plan_refusal(self.name, self) or read_refusal(self.name, self)
        if door:
            return door, False
        if not isinstance(command, str) or not command.strip():
            # The shell's own sentence for the same mistake.
            return "error: empty command", False
        if _runs_a_plugin(command):
            return _PLUGIN_PROGRAM, False
        refused = consent.refusal(self._hosted())
        if refused:
            return refused, False
        protected = consent.protected()
        if protected and self._hook("mark_hook") is None:
            return _OPEN_UNRECORDED, protected
        return None, protected

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """`(route, asked)` for the result's stamp; permits nothing."""
        from yvsai.tools.builtin import Command

        command = (args or {}).get("command")
        end = (args or {}).get("end")
        if end is not None:
            # An `end` has a gate of its own (`_end`). Asked as
            # `run` asks it: who of the program is running, which
            # signals nobody.
            refused, _protected, s, pid = self._ending(command, end)
            if refused is not None:
                return "", False
            try:
                if not s.end(pid, "ask"):
                    return "", False
            except (x11.Gone, RuntimeError, OSError, KeyError):
                return "", False
            route = approvals.permit_reason(self.name, _NO_GRANT)
            if route is not None:
                return route, False
            return "", self.approval_hook is not None
        refused, protected = self._before(command)
        if refused is not None:
            return "", False
        return self._as(
            protected,
            lambda: Command.permit_probe(self, {"command": command}),
        )

    def run(self, command="", end=None, **_) -> str:
        # Before anything: only an approved card writes True, and only
        # a program that started leaves a row for `view()`.
        self.prompt_answered = False
        self._shown = None
        if end is not None:
            watch.say("getting ready to end a program")
            return self._end(command, end)
        refused, protected = self._before(command)
        if refused is not None:
            return refused
        from yvsai.core import backend
        from yvsai.tools.builtin import Command

        card = _open_card(command, protected)
        refused = self._as(
            protected, lambda: Command.gate(self, command, card)
        )
        if refused is not None:
            return refused
        # Before the first read of the screen: the window list taken
        # before the spawn is a read, and so is this result's title.
        if protected:
            self._mark()
        # Where `bash` runs a command: the session's directory, which
        # in the CLI is None and means this process's
        where = backend.cwd() or os.getcwd()
        s = private.current()
        exits: list[tuple[int, int, str]] = []
        try:
            return self._open(s, command, where, protected, exits)
        except _Stopped:
            # With the exits already read, or the model hears that
            # the screen stopped and never why.
            return "\n".join([_STOPPED, *self._lines(s, exits, {})])

    def _open(self, s, command: str, where: str, protected: bool, exits):
        from yvsai.core.shellkb import SHELL
        from yvsai.tools.builtin import Command

        ours = not s.alive
        try:
            s.start()
        except private.Unavailable as e:
            # The doctor names what the machine lacks, with its
            # fix.
            from yvsai.core import doctor

            doctor.after_failure(doctor.live(), "system", ("screen-",))
            return str(e)

        def refuse(sentence: str) -> str:
            if ours:
                s.stop()
            return sentence

        # Asked again of the screen that is now running
        refused = consent.refusal(self._hosted())
        if refused:
            return refuse(refused)
        now = consent.protected()
        if now != protected:
            if self.prompt_answered is True:
                return refuse(
                    "BLOCKED: this command was approved to run on a private "
                    f"screen that is {_fence_word(protected)}, and the "
                    f"screen came up {_fence_word(now)} — nothing was "
                    "started. Call again to be asked about it as it is."
                )
            # No card on this call: yolo, a stored answer, a
            # standing rule.
            if now and self._hook("mark_hook") is None:
                return refuse(_OPEN_UNRECORDED)
            refused = self._as(
                now,
                lambda: Command.gate(self, command, _open_card(command, now)),
            )
            if refused is not None:
                return refuse(refused)
            if now:
                self._mark()
        d = s.display
        if d is None or not s.alive:
            raise _Stopped()
        try:
            before = {w.xid for w in d.windows()}
            pid = s.spawn([SHELL, "-c", command], cwd=where)
            self._acting = True
            watch.say(f"starting {_program(command)}")
            try:
                _commands[str(s.log(pid))] = command
            except KeyError:
                pass
        except x11.Gone:
            raise _Stopped() from None
        # The same set the wait catches: one rule for every read here.
        except (x11.Missing, RuntimeError, OSError) as e:
            if not s.alive:
                raise _Stopped() from None
            return f"error: {_flat(str(e), _LINE_CAP)}"
        seen: dict = {}

        def done() -> bool:
            # The one place a stop will be looked at between polls.
            if self._stop_requested():
                seen["stopped"] = True
                return True
            try:
                new = [w for w in d.windows() if w.xid not in before]
            except x11.Gone:
                raise _Stopped() from None
            for e in s.exited():
                if e[0] == pid and "own" not in seen:
                    seen["own"] = e
                else:
                    exits.append(e)
            if new:
                seen["new"] = new
                return True
            if "own" in seen:
                return True
            if not s.alive:
                raise _Stopped()
            return False

        try:
            _until(done, _OPEN_WAIT)
        except _Interrupted:
            # A press between polls, which `_until` raises rather
            # than answers.
            seen["stopped"] = True
        except _Stopped:
            if "own" in seen:
                exits.insert(0, seen["own"])
            raise
        except (x11.Missing, RuntimeError, OSError) as e:
            if not s.alive:
                raise _Stopped() from None
            head = f"error: {_flat(str(e), _LINE_CAP)}"
            return "\n".join([head, *self._lines(s, exits, seen)])
        blank = False
        filled = kept = None
        apart = unread = False
        if "new" in seen and "stopped" not in seen:
            try:
                # Before the frame is waited for, so the frame
                # that is waited for is the one at the size the
                # window keeps.
                seen["new"], filled, kept, why = self._fill(
                    s, d, seen["new"], seen
                )
                apart, unread = why == _APART, why == _UNREAD
                if "stopped" not in seen:
                    blank = not self._framed(s, d, seen["new"][0], seen)
            except _Stopped:
                if "own" in seen:
                    exits.insert(0, seen["own"])
                raise
            self._keyboard_to(d, seen["new"])
        row = None
        if "new" in seen:
            new = seen["new"]
            title = _flat(new[0].title, _TITLE_CAP)
            more = f", and {len(new) - 1} more" if len(new) > 1 else ""
            # Said, since the window is not the size its program
            # chose: in three words where it is the window being
            # named.
            room = ", filling the screen" if filled is new[0] else ""
            head = (
                f'started on the private screen (pid {pid}): window "{title}" '
                f"is up{room}{more}."
            )
            if blank:
                head = (
                    f"{head[:-1]} but still blank after "
                    f"{_said(_FRAME_WAIT)} s — look before you act on it."
                )
            if filled is not None and filled is not new[0]:
                head += (
                    f' Window "{_flat(filled.title, _TITLE_CAP)}" fills '
                    "the screen."
                )
            if kept is not None:
                head += (
                    f' Window "{_flat(kept.title, _TITLE_CAP)}" kept its '
                    "own size: "
                    + (
                        "a program on the screen did not answer, so it "
                        "was not resized."
                        if unread
                        else "its program did not follow a resize to the "
                        "whole screen."
                    )
                )
                if apart:
                    # Put back, and the program's account
                    # of it is still not X's: what is
                    # listed may not be where it says.
                    head += " Look before you act on it."
            # The title cut where the act's row cuts an
            # application's name: it is a stranger's text in a line
            # this program draws.
            row = f'started · window "{_flat(new[0].title, 40)}"'
            if len(new) > 1:
                row += f" +{len(new) - 1}"
        elif "own" in seen:
            _, code, last = seen.pop("own")
            row = f"exited {int(code)} · no window"
            head = (
                f"the program exited with code {int(code)} before any window "
                f"appeared — log: {s.log(pid)}"
            )
            tail = _flat(last, _LINE_CAP)
            if tail:
                head += f' — last line: "{tail}"'
            if code != 0:
                head = "error: " + head
        elif "stopped" in seen:
            head = (
                f"started on the private screen (pid {pid}); stopped before "
                "any window appeared."
            )
            row = "started · wait stopped"
        else:
            head = (
                f"started on the private screen (pid {pid}); no window yet "
                f"after {_said(_OPEN_WAIT)} s. screen_look with wait."
            )
            row = "started · no window yet"
        self._shown = row
        return "\n".join([head, *self._lines(s, exits, seen)])

    # -- ending a program ------------------------------------------------

    def _ending(self, command, end) -> tuple:
        """(the refusal or None, whether the screen is protected, the screen,
        the pid): everything an `end` is refused for before its gate, in one
        place `run` and the probe both ask."""
        from yvsai.core import backend
        from yvsai.tools.permissions import plan_refusal, read_refusal

        none = (False, None, 0)
        if not backend.is_local():
            return (_REMOTE, *none)
        door = plan_refusal(self.name, self) or read_refusal(self.name, self)
        if door:
            return (door, *none)
        pid = _whole(end)
        if pid is None or pid <= 0:
            return (
                "error: end is the pid screen_open gave for the program, a "
                "whole number.",
                *none,
            )
        if not isinstance(command, str | None) or (command or "").strip():
            return (
                "error: give command to start a program or end to end one, "
                "not both.",
                *none,
            )
        refused = consent.refusal(self._hosted())
        if refused:
            return (refused, *none)
        protected = consent.protected()
        if protected and self._hook("mark_hook") is None:
            return (_OPEN_UNRECORDED, protected, None, 0)
        s = private.current()
        if not s.alive:
            said = _STOPPED if s.started_once else _NOT_RUNNING
            return (said, protected, None, 0)
        try:
            s.log(pid)
        except KeyError:
            return (
                f"error: no program {pid} was started by screen_open on "
                "this screen — the pid is in the answer that started it.",
                protected,
                None,
                0,
            )
        return (None, protected, s, pid)

    def _end(self, command, end) -> str:
        """End a program `screen_open` started, and what it started."""
        refused, protected, s, pid = self._ending(command, end)
        if refused is not None:
            return refused
        log = s.log(pid)
        # Before the first read of the screen, as when one is opened:
        # an exit carries the last line a program wrote.
        if protected:
            self._mark()
        d = s.display
        exits: list[tuple[int, int, str]] = []
        own: list = []

        def read_exits() -> None:
            for e in s.exited():
                (own if e[0] == pid and not own else exits).append(e)

        def code() -> str:
            return f"code {int(own[0][1])}" if own else ""

        def count() -> str:
            n = len(d.windows()) if d is not None else 0
            self._shown = f"ended · {n} window{'' if n == 1 else 's'} left"
            if n == 1:
                return "1 window is on the screen now."
            return f"{n} windows are on the screen now."

        def lost(e) -> str:
            if not s.alive:
                return "\n".join([_STOPPED, *self._lines(s, exits, {})])
            return f"error: {_flat(str(e), _LINE_CAP)}"

        failures = (x11.Gone, RuntimeError, OSError, KeyError)
        try:
            running = set(s.end(pid, "ask"))
            if not running:
                read_exits()
                said = f" ({code()})" if own else ""
                head = (
                    f"program {pid} had already ended{said} — log: {log}. "
                    f"{count()}"
                )
                return "\n".join([head, *self._lines(s, exits, {})])
        except failures as e:
            return lost(e)
        if approvals.permit_reason(self.name, _NO_GRANT) is None:
            hook = self.approval_hook
            if hook is None:
                return (
                    "BLOCKED: ending a program needs the user's approval "
                    "and there is no interactive session to ask."
                )
            started = _flat(_commands.get(str(log), ""), _LINE_CAP)
            card = (
                f"End program {pid} on the private screen, and what it started"
            )
            if started:
                card += f"\nIt was started as: {started}"
            # A pid is used again, so no yes is stored, and the
            # card that offers "always" says so.
            card += "\n" + _EVERY_TIME
            choice = hook(card, f"screen end program {pid}")
            if not approved(choice):
                return refusal_message(choice)
            self.prompt_answered = True

        def gone() -> bool:
            return not s.end(pid, "ask")

        killed = stopped = False
        left = closed = True
        try:
            mine = (
                {w.xid for w in d.windows() if w.pid in running}
                if d is not None
                else set()
            )
            left = bool(s.end(pid, "term"))
            self._acting = True
            watch.say("ending a program")
            try:
                if left and not _until(gone, _END_TERM, _FRAME_POLL):
                    killed = True
                    s.end(pid, "kill")
                    left = not _until(gone, _END_KILL, _FRAME_POLL)
                else:
                    left = False
                if mine and not left:
                    closed = _until(
                        lambda: not (mine & {w.xid for w in d.windows()}),
                        _END_KILL,
                        _FRAME_POLL,
                    )
            except _Interrupted:
                stopped = True
            read_exits()
            now = count()
        except failures as e:
            return lost(e)
        tail = self._lines(s, exits, {})
        if stopped:
            self._shown = None
            head = (
                f"program {pid} was asked to end; the turn was stopped "
                "before it was seen to go."
            )
            return "\n".join([head, *tail])
        if left:
            head = (
                f"error: program {pid} was asked to end and then killed, and "
                "something it started is still running — look again."
            )
            return "\n".join([head, *tail])
        how = "it did not go when asked and was killed" if killed else ""
        said = ", ".join(x for x in (how, code()) if x)
        head = f"ended program {pid}" + (f" ({said})" if said else "")
        head += f" — log: {log}. {now}"
        if not closed:
            head += " A window of it is still listed — look again."
        return "\n".join([head, *tail])

    def _fill(self, s, d, new: list, seen: dict) -> tuple:
        place = getattr(d, "place", None)
        shape = getattr(d, "shape", None)
        size = getattr(d, "size", None)
        nothing = (new, None, None, "")
        if place is None or shape is None or size is None:
            return nothing
        why = ""
        try:
            screen = tuple(size())
            wins = d.windows()
            pick = next(
                (w for w in new if _fills(w, shape(w.xid), screen, wins)),
                None,
            )
            if pick is None:
                return nothing
            was = (pick.x, pick.y, pick.w, pick.h)
            place(pick.xid, 0, 0, *screen)
            agreed = False
            try:
                why = self._agreed(s, d, pick, seen)
                agreed = why == ""
            finally:
                if not agreed:
                    try:
                        place(pick.xid, *was)
                    except (x11.Gone, x11.Missing, RuntimeError, OSError):
                        pass
            if why == _APART and "stopped" not in seen:
                why = self._agreed(s, d, pick, seen) and _APART
            now = {w.xid: w for w in d.windows()}
        except x11.Gone:
            raise _Stopped() from None
        except (x11.Missing, RuntimeError, OSError, ValueError):
            if not s.alive:
                raise _Stopped() from None
            return nothing
        new = [now.get(w.xid, w) for w in new]
        mine = now.get(pick.xid)
        if "stopped" in seen or mine is None:
            return new, None, None, ""
        if (mine.x, mine.y, mine.w, mine.h) == (0, 0, *screen):
            return new, mine, None, ""
        # Put back, or resized again by its own program: either way it
        # is not the screen's size, and only the first is worth a
        # sentence.
        return new, None, (None if agreed else mine), why

    def _agreed(self, s, d, pick, seen: dict) -> str:
        """Whether the program's own account of a window just resized agrees
        with X's, waited for up to `_FILL_WAIT`: "" for yes, `_APART` for no,
        `_UNREAD` where it could not be told."""
        verdict: dict = {}

        def done() -> bool:
            w = next((x for x in d.windows() if x.xid == pick.xid), None)
            if w is None:
                verdict["why"] = ""
                return True
            try:
                tops, whole = s.tree.tops()
            except tree.NoTree:
                # Stopped, or no tree on this screen: the first
                # is not agreement, and with the second nothing
                # lists the window anywhere
                if private.aborted():
                    raise _Interrupted() from None
                if not s.alive:
                    raise _Stopped() from None
                verdict["why"] = ""
                return True
            except tree.NoAnswer:
                verdict["why"] = _UNREAD
                return True
            if tree.matching(tops, w.title, (w.w, w.h), w.pid):
                verdict["why"] = ""
                return True
            mine = [
                t
                for t in tops
                if (t[0] == w.pid if w.pid and t[0] else t[1] == w.title)
            ]
            if not mine and whole:
                verdict["why"] = ""
                return True
            verdict["why"] = _APART if mine else _UNREAD
            return False

        try:
            _until(done, _FILL_WAIT, _FILL_POLL)
        except _Interrupted:
            seen["stopped"] = True
            return _APART
        return verdict.get("why", _APART)

    def _keyboard_to(self, d, new: list) -> None:
        """Give the keyboard to the window this call is about to name: what a
        window manager does when a window opens, and a private screen has none.
        """
        tops = [w for w in new if not getattr(w, "popup", False)]
        focus = getattr(d, "focus", None)
        if not tops or focus is None:
            return
        try:
            focus(tops[-1].xid)
        except (ValueError, x11.Gone, x11.Missing, RuntimeError, OSError):
            pass

    def view(self, args: dict, result: str) -> dict | None:
        """Did it start, and is there a window."""
        row = getattr(self, "_shown", None)
        if not row or not result or result.startswith(("BLOCKED", "error")):
            return None
        return {"kind": "text", "summary": row, "short": row, "items": []}

    def _framed(self, s, d, first, seen: dict) -> bool:
        """Whether the window about to be named drew within `_FRAME_WAIT`."""
        try:
            if _until(lambda: _drawn(d, first), _FRAME_WAIT, _FRAME_POLL):
                return True
            return all(w.xid != first.xid for w in d.windows())
        except _Interrupted:
            seen["stopped"] = True
            return True
        except x11.Gone:
            raise _Stopped() from None
        except (x11.Missing, RuntimeError, OSError):
            if not s.alive:
                raise _Stopped() from None
            return True

    def _lines(self, s, exits: list, seen: dict) -> list[str]:
        """Through the look's own line, one door for the format."""
        if "own" in seen:
            exits = [seen["own"], *exits]
        return [ScreenLook._exit_line(self, s, *e) for e in exits]

    def _stop_requested(self) -> bool:
        """Whether the stop key has been pressed, asked between polls of the
        wait."""
        return private.aborted()


SCREEN_TOOLS = [ScreenLook(), ScreenAct(), ScreenOpen()]
