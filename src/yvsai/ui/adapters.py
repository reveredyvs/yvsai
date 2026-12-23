"""The terminal's side of the turn-loop seam."""

from __future__ import annotations


class TranscriptView:
    """A `TurnView` backed by the real transcript."""

    def __init__(self, transcript) -> None:
        self._t = transcript

    def mark(self) -> int:
        return self._t.mark()

    def replace_line(self, idx: int, text: str) -> bool:
        return self._t.replace_line(idx, text)

    def add_block(
        self,
        kind: str,
        lines: list[str],
        summary: str,
        source: list[str] | None = None,
        at: int | None = None,
    ):
        return self._t.add_block(kind, lines, summary, source, at=at)

    def remember(self, idx: int, row) -> None:
        self._t.remember(idx, row)

    def checkpoint(self):
        return self._t.checkpoint()

    def rewind(self, mark) -> bool:
        return self._t.rewind(mark)


class SpinnerActivity:
    """An `Activity` backed by `render.Spinner`."""

    def __init__(self, spinner) -> None:
        object.__setattr__(self, "_sp", spinner)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_sp"), name)

    def __setattr__(self, name, value) -> None:
        setattr(object.__getattribute__(self, "_sp"), name, value)

    def start(self) -> None:
        self._sp.start()

    def stop(self) -> None:
        self._sp.stop()
