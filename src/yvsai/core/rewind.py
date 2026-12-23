"""Going back to an earlier message in the conversation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from yvsai.core import compaction as comp
from yvsai.core import provenance

# The first line of the preamble a compaction writes. Same derivation as
# app.py's, and imported from here now so the two cannot drift.
SUMMARY_HEAD = comp.SUMMARY_PREAMBLE.split("\n")[0]

LABEL_WIDTH = 72


def _text(content: Any) -> str:
    """Readable text out of a body that may be a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(p.get("text", ""))
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return str(content or "")


@dataclass(frozen=True)
class Point:
    """Somewhere you can go back to."""

    n: int
    index: int
    text: str

    def label(self) -> str:
        """One line for the menu."""
        one = " ".join(self.text.split()) or "(no text)"
        head = f"{self.n}. "
        room = LABEL_WIDTH - len(head)
        if len(one) > room:
            one = one[: room - 1] + "…"
        return head + one


def spoken(text: str) -> str:
    """What the user actually typed, out of what history stored."""
    from yvsai.core import provenance

    s = provenance.strip(str(text or ""))
    return _STAMP.sub("", s, count=1).strip()


_STAMP = re.compile(r"^\s*\[\d{4}-\d{2}-\d{2}[^\]]*\]\s*")


def _is_harness_turn(body: str) -> bool:
    """Is this user-role message the program rather than the user?"""
    return provenance.is_harness_text(body)


def points(history: list) -> list[Point]:
    """Every message you TYPED, in order, numbered from one."""
    out: list[Point] = []
    for i, m in enumerate(history):
        if getattr(m, "role", "") != "user":
            continue
        body = _text(getattr(m, "content", ""))
        if body.startswith(SUMMARY_HEAD) or _is_harness_turn(body):
            continue
        out.append(Point(n=len(out) + 1, index=i, text=spoken(body)))
    return out


def compacted(history: list) -> bool:
    """Whether a compaction summary stands in the history."""
    return any(
        _text(getattr(m, "content", "")).startswith(SUMMARY_HEAD)
        for m in history
    )


# What a rewind may put back.
BOTH = "Conversation and files"
TALK = "Conversation only"
FILES = "Files only"

_WORDS = {
    "both": BOTH,
    "all": BOTH,
    "code": FILES,
    "files": FILES,
    "file": FILES,
    "msg": TALK,
    "message": TALK,
    "messages": TALK,
    "conversation": TALK,
    "talk": TALK,
    "chat": TALK,
}


def choices(has_files: bool) -> list:
    """The options to put on screen, given whether any file changed."""
    from yvsai.core.ask import Option

    talk = Option(
        label=TALK,
        description=(
            "go back to just before that message; leave every file as it "
            "is now"
        ),
        suggested=not has_files,
    )
    if not has_files:
        return [talk]
    return [
        Option(
            label=BOTH,
            description=(
                "the conversation and the files it wrote, back to how they "
                "were at that message"
            ),
            suggested=True,
        ),
        talk,
        Option(
            label=FILES,
            description=(
                "put the files back but keep talking from here — for when "
                "the code went wrong and the plan did not"
            ),
        ),
    ]


def plan_for(answer: object) -> tuple[bool, bool]:
    """(rewind the conversation, rewind the files) for a chosen label."""
    a = str(answer or "")
    if a == BOTH:
        return (True, True)
    if a == TALK:
        return (True, False)
    if a == FILES:
        return (False, True)
    return (False, False)


def parse_arg(arg: str) -> tuple[int, str]:
    """`/rewind 4 code` -> (4, FILES)."""
    parts = str(arg or "").split()
    if not parts:
        return (0, "")
    try:
        n = int(parts[0])
    except ValueError:
        return (0, "")
    if len(parts) == 1:
        return (n, "")
    return (n, _WORDS.get(parts[1].strip().lower(), "?"))


def cut(history: list, n: int) -> tuple[list, str]:
    """History as it stood before point `n`, and the prompt you sent there."""
    for p in points(history):
        if p.n == n:
            return list(history[: p.index]), p.text
    return list(history), ""
