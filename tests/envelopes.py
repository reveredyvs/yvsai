"""Where a piece of text sits among the containers a message carries."""

from __future__ import annotations

import re

TIERS = (
    "user_message",
    "agent_message",
    "peer_message",
    "untrusted_data",
    "tool_result",
    "system_note",
)
_OPEN = re.compile(r"<(" + "|".join(TIERS) + r")_([0-9a-fA-F]+)\b[^>]*>")


def _at(text: str, part) -> int:
    return part if isinstance(part, int) else text.index(part)


def tier_at(text: str, part) -> str | None:
    """The tier of the innermost container open where `part` starts or None if
    it starts outside every one."""
    at = _at(text, part)
    for m in reversed(list(_OPEN.finditer(text, 0, at))):
        close = f"</{m.group(1)}_{m.group(2)}>"
        if close not in text[m.end() : at]:
            return m.group(1)
    return None


def opening_at(text: str, part) -> str:
    """The opening tag of the innermost container open at `part`."""
    at = _at(text, part)
    for m in reversed(list(_OPEN.finditer(text, 0, at))):
        if f"</{m.group(1)}_{m.group(2)}>" not in text[m.end() : at]:
            return m.group(0)
    return ""
