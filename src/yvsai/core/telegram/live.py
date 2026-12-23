"""The session reports events and the daemon composes what the phone shows from
them, so every Telegram decision stays in one process. The words are the feed's
own (`ui.steps`), so a turn reads the same on the phone as on the screen, and
the counts come first by what a user checks first.
"""

from __future__ import annotations

from collections import Counter

from yvsai.ui import steps

THINKING = "Thinking…"

_KINDS = ("read", "search", "list", "command", "memread", "memsearch")
_OWN = {"edit_file": "edited", "write_file": "wrote"}


def _clock(secs: float) -> str:
    """`0:42`, `12:05`, `1:02:05`: the live line's clock."""
    s = max(0, int(secs))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _spent(secs: float) -> str:
    """`42s`, `1m 12s`, `1h 1m`: the footer's time."""
    s = max(0, int(secs))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60}s"
    return f"{s // 3600}h {s % 3600 // 60}m"


class Turn:
    """One turn's counts and its current doing, from the session's events."""

    def __init__(self, started: float):
        self.started = started
        self.doing = ""
        self.calls = 0
        self.kinds: Counter = Counter()
        self.tools: Counter = Counter()
        self.failed = 0
        self.denied = 0

    def on_call(self, doing: str, kind: str | None, tool: str = "") -> None:
        """A call began."""
        self.calls += 1
        self.doing = " ".join(str(doing or "").split())
        if not self.doing:
            self.doing = f"Using {tool}" if tool else "Working"
        if kind == "silent":
            return
        if kind:
            self.kinds[kind] += 1
        elif tool:
            self.tools[tool] += 1

    def on_land(self, ok: bool, denied: bool = False) -> None:
        """A call landed."""
        if denied:
            self.denied += 1
        elif not ok:
            self.failed += 1

    def on_think(self) -> None:
        """A thought began."""
        if self.calls:
            self.doing = THINKING

    def words(self) -> list[str]:
        """What ran, in the feed's words: `read 5 files`, `ran 3 commands`,
        `edited 1`, `1 failed`."""
        out: list[str] = []
        for kind in _KINDS:
            if self.kinds[kind]:
                out += steps.done_words({kind: self.kinds[kind]})
        servers = {k: n for k, n in self.kinds.items() if k.startswith("mcp:")}
        out += steps.done_words(servers)
        for tool, verb in _OWN.items():
            if self.tools[tool]:
                out.append(f"{verb} {self.tools[tool]}")
        for tool, n in self.tools.items():
            if tool not in _OWN:
                out.append(f"called {tool} {n} time{'' if n == 1 else 's'}")
        if self.failed:
            out.append(f"{self.failed} failed")
        if self.denied:
            out.append(f"{self.denied} denied")
        return out

    def text(self, now: float) -> str:
        """The live line: the doing, then the counts and the clock."""
        if not self.calls:
            return ""
        tail = " · ".join([*self.words(), _clock(now - self.started)])
        return f"{self.doing}\n{tail}"

    def footer(self, now: float) -> str:
        """The answer's last line: the time first, then the counts."""
        return " · ".join([_spent(now - self.started), *self.words()])


class Pace:
    """When the live line may be sent again."""

    def __init__(self, min_gap: float = 1.0, resend: float = 25.0):
        self.min_gap = min_gap
        self.resend = resend
        self._text: str | None = None
        self._sent = float("-inf")
        self._hold = float("-inf")
        self._now = 0.0

    def due(self, text: str, now: float) -> bool:
        """Whether `text` goes now."""
        self._now = now
        if now < self._hold:
            return False
        gap = now - self._sent
        changed = text != self._text
        if (changed and gap >= self.min_gap) or gap >= self.resend:
            self._text, self._sent = text, now
            return True
        return False

    def backoff(self, seconds: float, now: float | None = None) -> None:
        """Hold every send for `seconds`, from `now` or the last time the pace
        was asked."""
        start = self._now if now is None else now
        self._hold = start + max(0.0, float(seconds))
        self._text = None
