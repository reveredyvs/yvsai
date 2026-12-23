"""What this conversation did that nothing else keeps a list of."""

from __future__ import annotations

import threading

_lock = threading.Lock()
_recalled: list[str] = []
_saved: list[str] = []
_skills: list[str] = []
generation = 0
KEEP = 50


def _add(into: list[str], name: str) -> None:
    name = str(name or "").strip()
    if not name:
        return
    with _lock:
        if name in into:
            into.remove(name)
        into.insert(0, name)
        del into[KEEP:]


def recalled(slugs) -> None:
    for s in sorted(slugs or ()):
        _add(_recalled, s)


def saved(slug: str) -> None:
    _add(_saved, slug)


def skill(name: str) -> None:
    _add(_skills, name)


def snapshot() -> tuple[list[str], list[str], list[str]]:
    """(recalled, saved, skills), newest first."""
    with _lock:
        return list(_recalled), list(_saved), list(_skills)


def reset() -> None:
    global generation
    with _lock:
        _recalled.clear()
        _saved.clear()
        _skills.clear()
        generation += 1
