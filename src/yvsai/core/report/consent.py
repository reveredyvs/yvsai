"""Who may send what."""

from __future__ import annotations

import os
import time

from yvsai import paths

AUTOMATIC = {
    "usage": ("all",),
    "failure": ("all", "failures"),
    "issues": ("all", "failures"),
}
DELIBERATE = frozenset({"feedback", "reply", "thread", "say", "forget"})
LEVELS = ("all", "failures", "off")
_NO = ("", "0", "false", "no", "off")


def _notice():
    return paths.telemetry_dir() / "notice"


def shown() -> bool:
    return _notice().exists()


def mark_shown() -> None:
    f = _notice()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(time.strftime("%Y-%m-%d %H:%M:%S\n"))


def off_by_env() -> bool:
    if os.environ.get("DO_NOT_TRACK", "").strip().lower() not in _NO:
        return True
    return os.environ.get("YVSAI_TELEMETRY", "").strip().lower() in (
        "off",
        "0",
        "false",
        "no",
    )


def allowed(kind: str, level: str) -> bool:
    from yvsai.core import agents
    from yvsai.core.report import send

    if agents.is_child() or not send.endpoint():
        return False
    if kind in DELIBERATE:
        return True
    levels = AUTOMATIC.get(kind)
    if not levels or off_by_env() or not shown():
        return False
    return level in levels
