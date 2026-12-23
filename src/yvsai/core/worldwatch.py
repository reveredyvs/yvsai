"""The world-moved notice, hung off a turn."""

from __future__ import annotations

import os
import time

from yvsai.core import trace, world

# How long a session must have been still before a change is somebody else's.
IDLE_AFTER = 180.0


def idle_enough(seconds: float, settings=None) -> bool:
    """Was the session still for long enough that a change is not its own?"""
    if seconds <= 0:
        return False
    try:
        after = float((settings or {}).get("idle_after", IDLE_AFTER))
    except (TypeError, ValueError):
        after = IDLE_AFTER
    return seconds >= after


def invalidate(file_state, change: world.Change, branch_moved: bool) -> None:
    """Drop what the model can no longer claim to have read."""
    if branch_moved:
        file_state.seen.clear()
        return
    for path in change.modified + change.removed:
        file_state.seen.pop(path, None)
        file_state.seen.pop(os.path.abspath(path), None)


def settle(app, root: str, session: str) -> None:
    """Record the world as this turn ends."""
    try:
        world.save(root, session, world.snapshot(root))
        app._world_branch = world.head(root)
    except Exception:  # noqa: BLE001
        pass


def check(app, root: str, session: str, idle: float) -> str:
    """Look, and return the note."""
    if not idle_enough(idle, getattr(app, "settings", None)):
        return ""
    try:
        snap = world.snapshot(root)
    except Exception:  # noqa: BLE001
        return ""
    branch = world.head(root)
    was = getattr(app, "_world_branch", "")
    before = world.load(root, session)
    if before is None:
        before = world.adopt(root, session)
    moved = world.changed(before, snap)
    branch_moved = bool(branch and was and branch != was)
    if not moved and not branch_moved:
        return ""
    # Consumed.
    world.save(root, session, snap)
    app._world_branch = branch
    try:
        from yvsai.tools.builtin import state as file_state

        invalidate(file_state, moved, branch_moved)
    except Exception:  # noqa: BLE001
        pass
    trace.event(
        "world_moved",
        idle=int(idle),
        edited=len(moved.modified),
        added=len(moved.added),
        deleted=len(moved.removed),
        branch=branch_moved,
    )
    # A plugin's FileChanged hooks, one event a file found moved.
    if hook := getattr(app, "_files_moved", None):
        hook(root, moved)
    return world.note(moved, idle=idle, branch=branch, was=was)


def since_last_turn(app) -> float:
    """Seconds since this session finished a turn, 0.0 if it never has."""
    last = getattr(app, "_turn_ended_at", 0.0)
    return (time.time() - last) if last else 0.0
