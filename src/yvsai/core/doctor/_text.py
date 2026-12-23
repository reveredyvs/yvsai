"""Outside text, made safe to stand beside the program's own."""

from __future__ import annotations

import re
import unicodedata

_SPACE = re.compile(r"\s+")


def plain(text, cap: int = 300) -> str:
    """One printable line of `text`, at most `cap` characters."""
    s = str(text or "")
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if ch in "\t\n\r":
            out.append(" ")
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"):
            continue
        else:
            out.append(ch)
    s = _SPACE.sub(" ", "".join(out)).strip()
    return s if len(s) <= cap else s[: cap - 1].rstrip() + "…"


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,63}")


def name(text) -> str:
    """`text` if it is a plain name, else ''."""
    s = str(text or "")
    return s if _NAME.fullmatch(s) else ""


def shown(text, generic: str) -> str:
    """A name for a sentence: itself when plain, else `generic` ("a provider")."""
    return name(text) or generic
