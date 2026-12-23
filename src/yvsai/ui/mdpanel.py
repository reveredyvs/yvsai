"""Markdown laid out as plain lines, for the panel."""

from __future__ import annotations

import re

# Inline emphasis the panel cannot honour.
_EMPH = re.compile(r"\*\*(.+?)\*\*|__(.+?)__|(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*")

_H = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")


def _plain(text: str) -> str:
    """One line with its inline markup taken off."""

    def pick(m: re.Match) -> str:
        return m.group(1) or m.group(2) or m.group(3) or ""

    return _EMPH.sub(pick, text)


def _fold(text: str, width: int, first: str = "", rest: str = "") -> list[str]:
    """`text` wrapped to `width`, with a prefix on the first line and another
    on the continuations."""
    room = max(8, width - len(first))
    words, out, line = text.split(), [], ""
    for w in words:
        if not line:
            line = w
        elif len(line) + 1 + len(w) <= room:
            line += " " + w
        else:
            out.append(line)
            line = w
            room = max(8, width - len(rest))
    if line:
        out.append(line)
    if not out:
        return [first.rstrip()] if first.strip() else []
    return [first + out[0]] + [rest + ln for ln in out[1:]]


def to_lines(md: str, width: int = 76) -> list[str]:
    """A markdown document as panel rows."""
    width = max(20, int(width))
    out: list[str] = []
    fenced = False

    def blank() -> None:
        if out and out[-1] != "":
            out.append("")

    for raw in str(md or "").replace("\t", "    ").split("\n"):
        if _FENCE.match(raw):
            fenced = not fenced
            blank()
            continue
        if fenced:
            # Cropped, not folded. A wrapped line of code is a lie
            # about the code, and the panel scrolls sideways for
            # nobody.
            out.append(("  " + raw.rstrip())[:width])
            continue
        line = _plain(raw.rstrip())
        if not line.strip():
            blank()
            continue
        if m := _H.match(line):
            level, text = len(m.group(1)), m.group(2).strip()
            blank()
            out.append(text[:width])
            # Two depths of rule and nothing below that. A third
            # would be a distinction the eye cannot make at this
            # size.
            rule = "═" if level == 1 else "─"
            if level <= 2:
                out.append(rule * min(len(text), width))
            out.append("")
            continue
        if m := _BULLET.match(line):
            indent, marker, text = m.group(1), m.group(2), m.group(3)
            pad = " " * len(indent)
            first = f"{pad}{marker} "
            out += _fold(text, width, first, " " * len(first))
            continue
        out += _fold(line.strip(), width)
    while out and out[-1] == "":
        out.pop()
    return out
