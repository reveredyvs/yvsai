"""The side column's Git row: files not committed, commits ahead and behind."""

from __future__ import annotations

import re
import subprocess

GIT = "git"

_FLAGS = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.untrackedCache=false",
    "-c",
    "diff.external=",
    "-c",
    "status.showUntrackedFiles=normal",
)

_AB = re.compile(r"\[(?:ahead (\d+))?(?:, )?(?:behind (\d+))?\]")


def _env() -> dict[str, str]:
    from yvsai.core.security import snapshot

    return snapshot._env()


def parse(out: str) -> tuple[int, int, int]:
    """(dirty, ahead, behind) from `git status --porcelain=v1 -b`."""
    dirty = ahead = behind = 0
    for line in out.splitlines():
        if line.startswith("## "):
            m = _AB.search(line)
            if m:
                ahead = int(m.group(1) or 0)
                behind = int(m.group(2) or 0)
        elif line.strip():
            dirty += 1
    return dirty, ahead, behind


def status(cwd: str, timeout: float = 2.0) -> tuple[int, int, int] | None:
    """None outside a repository, on a git that fails, or past the wall."""
    try:
        p = subprocess.run(
            [GIT, *_FLAGS, "status", "--porcelain=v1", "-b"],
            cwd=cwd,
            env=_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return parse(p.stdout.decode("utf-8", "replace"))
