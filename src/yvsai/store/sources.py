"""Where a page came from: one frontmatter line, and the sentence a model
reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SOURCES_KEEP = 5

WHO = ("you", "model", "outside")

_ENTRY = re.compile(
    r"^(you|model|outside) (\d+)/(\d+) (\d{4}-\d{2}-\d{2} \d{2}:\d{2})"
    r"(?: (.+))?$"
)


@dataclass(frozen=True)
class Source:
    who: str
    session: int
    seq: int
    at: str
    origin: str = ""


def parse(line: str) -> list[Source]:
    out = []
    for part in str(line or "").split(" | "):
        m = _ENTRY.match(part.strip())
        if m:
            out.append(
                Source(
                    m.group(1),
                    int(m.group(2)),
                    int(m.group(3)),
                    m.group(4),
                    (m.group(5) or "").strip(),
                )
            )
    return out


def _origin(text: str) -> str:
    """An origin that cannot end its entry or the line it is on."""
    return re.sub(r"\s+", " ", str(text or "").replace("|", "%7C")).strip()


def format(srcs: list[Source]) -> str:  # noqa: A001
    out = []
    for s in srcs:
        entry = f"{s.who} {int(s.session)}/{int(s.seq)} {s.at}"
        origin = _origin(s.origin)
        out.append(f"{entry} {origin}" if origin else entry)
    return " | ".join(out)


def merge(
    old: list[Source], new: list[Source], keep: int = SOURCES_KEEP
) -> list[Source]:
    """Newest first, one per address, at most `keep`."""
    seen: set[tuple[int, int]] = set()
    out = []
    for s in sorted([*new, *old], key=lambda s: s.at, reverse=True):
        key = (s.session, s.seq)
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out[:keep]


def line(src: Source) -> str:
    """The sentence a model reads under a page: who, when, and the exact call
    that opens the message."""
    if src.who == "you":
        said = "the person said it"
    elif src.who == "outside":
        said = f"from {src.origin or 'outside'}"
    else:
        said = "the model worked it out"
    return (
        f"source: {said}, {src.at} — "
        f"session_search(session_id={src.session}, around={src.seq})"
    )
