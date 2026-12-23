"""What the turn loop needs from whatever is drawing it."""

from __future__ import annotations

from typing import Protocol


class TurnView(Protocol):
    """The transcript operations a turn performs on itself."""

    def mark(self) -> int: ...

    def replace_line(self, idx: int, text: str) -> bool: ...

    def add_block(
        self,
        kind: str,
        lines: list[str],
        summary: str,
        source: list[str] | None = None,
        at: int | None = None,
    ) -> object | None: ...

    def remember(self, idx: int, row: object) -> None: ...

    def checkpoint(self) -> object: ...

    def rewind(self, mark: object) -> bool: ...


class Activity(Protocol):
    """The progress indicator."""

    label: str
    direction: str
    tokens: int
    # Asked by the retry path: on_tok stops the indicator when tokens start
    # arriving, and a wait that follows has to bring it back.
    running: bool

    def start(self) -> None: ...

    def stop(self) -> None: ...


class NullTurnView:
    """A view for a turn nobody is watching."""

    def mark(self) -> int:
        return 0

    def replace_line(self, idx: int, text: str) -> bool:
        return False

    def add_block(
        self,
        kind: str,
        lines: list[str],
        summary: str,
        source: list[str] | None = None,
        at: int | None = None,
    ) -> object | None:
        return None

    def remember(self, idx: int, row: object) -> None:
        return None

    def checkpoint(self) -> object:
        return None

    def rewind(self, mark: object) -> bool:
        return False


class NullActivity:
    """A spinner for a turn nobody is watching."""

    def __init__(self) -> None:
        self.label = ""
        self.direction = ""
        self.tokens = 0
        self.running = False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False
