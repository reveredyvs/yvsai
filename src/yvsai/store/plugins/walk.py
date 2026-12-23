"""A plugin folder walked once per question, and no entry asked twice."""

from __future__ import annotations

import os
from collections.abc import Iterator


def tree(top: str) -> Iterator[tuple[str, list[str], list[str], set[str]]]:
    """(folder, folders in it, other names in it, the names of either that are
    links), for `top` and every folder under it that is not a link."""
    stack = [os.fspath(top)]
    join = os.path.join
    while stack:
        here = stack.pop()
        dirs: list[str] = []
        nondirs: list[str] = []
        links: set[str] = set()
        try:
            listing = os.scandir(here)
        except OSError:
            continue
        broken = False
        with listing:
            while True:
                try:
                    entry = next(listing)
                except StopIteration:
                    break
                except OSError:
                    broken = True
                    break
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                try:
                    if entry.is_symlink():
                        links.add(entry.name)
                except OSError:
                    pass
                (dirs if is_dir else nondirs).append(entry.name)
        if broken:
            continue
        yield here, dirs, nondirs, links
        for name in reversed(dirs):
            if name not in links:
                stack.append(join(here, name))
