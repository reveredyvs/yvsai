"""Who this process is, answered the same way everywhere it is asked."""

from __future__ import annotations

import os


def whoami() -> str:
    """This process's name, as it should read in a memory line or a roster."""
    try:
        from yvsai.core import agents

        spec = agents.me() if agents.is_child() else None
    except Exception:  # noqa: BLE001
        spec = None
    if spec is not None:
        return f"agent {spec.name or str(spec.id)[:8]}"
    # A terminal that has claimed a slot in its directory. A child keeps
    # `agent …` precisely because it is not the default.
    try:
        from yvsai.core import roster

        row = roster.mine()
    except Exception:  # noqa: BLE001
        row = None
    if row is not None and row.name:
        return row.name
    # A terminal. The session uuid is set at boot and carried in the
    # environment, so a child of this process resolves the same one its
    # parent does.
    try:
        from yvsai import paths

        uuid = paths.current_session()
    except Exception:  # noqa: BLE001
        uuid = ""
    if uuid:
        return f"session {uuid[:8]}"
    # No session at all. The pid is not stable across a restart and does
    # not need to be.
    return f"session pid-{os.getpid()}"
