"""A command that changes a value reports the change; one place draws it."""

from __future__ import annotations

import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

_local = threading.local()


@dataclass
class Change:
    name: str
    old: Any
    new: Any
    unit: str = ""
    words: dict | None = None
    tail: str = ""
    note: str = ""
    meaning: str = ""
    line: str = ""
    loud: bool = False
    hint: str = ""

    def shown(self, v: Any) -> str:
        from yvsai.ui import setrow

        return setrow.word(v, self.unit, self.words)

    def said(self) -> str:
        """The change in the model's words: what moved, and what it now means
        where the row's note said it."""
        s = f"{self.name}: {self.shown(self.old)} → {self.shown(self.new)}"
        if self.meaning:
            s += f" — {self.meaning}"
        elif self.tail:
            s += f" ({self.tail})"
        if self.note:
            s += f"\nnote: {self.note}"
        return s


@contextmanager
def collecting(quiet: bool = False):
    """Collect what the commands run on this thread report, instead of drawing
    it."""
    prev = getattr(_local, "items", None), getattr(_local, "quiet", False)
    items: list[Change] = []
    _local.items, _local.quiet = items, quiet
    try:
        yield items
    finally:
        _local.items, _local.quiet = prev


def changed(
    app,
    name: str,
    old: Any,
    new: Any,
    *,
    unit: str = "",
    words: dict | None = None,
    tail: str = "",
    note: str = "",
    meaning: str = "",
    loud: bool = False,
    hint: str = "",
) -> bool:
    """Report that `name` moved from `old` to `new`."""
    c = Change(
        name, old, new, unit, words, tail, note, meaning, loud=loud, hint=hint
    )
    if _same(old, new):
        if not getattr(_local, "quiet", False):
            from yvsai.ui import render

            render.info(f"{name} is already {c.shown(new)}", _theme(app))
        return False
    items = getattr(_local, "items", None)
    if items is not None:
        items.append(c)
    else:
        draw(app, [c])
    return True


def _theme(app):
    """A row drawn in the default skin beats a receipt that raised."""
    t = getattr(app, "t", None)
    if t is None:
        from yvsai.ui import theme

        t = theme.get("fool")
    return t


def _same(a: Any, b: Any) -> bool:
    # `True == 1` in Python; a switch and a count are never the same value.
    return (
        type(a) is type(b)
        and a == b
        or (not isinstance(a, bool) and not isinstance(b, bool) and a == b)
    )


def draw(app, items: list[Change]) -> str:
    """Draw each change as its row, its caution under it, and return what the
    model is told about them."""
    from yvsai.ui import render, setrow

    t = _theme(app)
    for c in items:
        then = None
        if c.note or c.hint:

            def then(note=c.note, hint=c.hint):
                if note:
                    render.warn(note, t)
                if hint:
                    render.info(hint, t)

        setrow.draw(
            c.name, c.shown(c.old), c.shown(c.new), t, c.tail, then, c.loud
        )
    return "\n".join(c.said() for c in items)


class Steps:
    """The changes a dialog's steps made, held until it is over."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: Counter = Counter()
        self._running = 0
        self._net: dict[str, Change] = {}

    def sent(self, line: str) -> None:
        """A dialog is about to submit `line` as one of its steps."""
        with self._lock:
            self._waiting[line] += 1

    def waiting(self, line: str) -> bool:
        with self._lock:
            return self._waiting.get(line, 0) > 0

    def take(self, line: str) -> bool:
        """`line` is about to run: True when it is a step."""
        with self._lock:
            if self._waiting.get(line, 0) <= 0:
                return False
            self._waiting[line] -= 1
            if not self._waiting[line]:
                del self._waiting[line]
            self._running += 1
            return True

    def done(self, line: str, items: list[Change]) -> None:
        """A step ran and reported `items`."""
        with self._lock:
            for c in items:
                c.line = line
                was = self._net.get(c.name)
                if was is not None:
                    c.old = was.old
                self._net[c.name] = c
            self._running = max(0, self._running - 1)

    def settle(self, dialog_open: bool) -> list[Change]:
        with self._lock:
            if dialog_open or self._running or self._waiting:
                return []
            net, self._net = self._net, {}
        return [c for c in net.values() if not _same(c.old, c.new)]
