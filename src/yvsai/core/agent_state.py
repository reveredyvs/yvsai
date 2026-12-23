"""A message relaunches it, and this is what the new process is handed back."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from yvsai.core import agents

VERSION = 1


def state_file(agent_id: str) -> Path:
    return agents.agent_dir(agent_id) / "state.json"


def message_to_json(m) -> dict:
    return {
        "role": m.role,
        "content": m.content,
        "tool_calls": m.tool_calls,
        "tool_call_id": m.tool_call_id,
        "name": m.name,
        "reasoning": m.reasoning,
        "at": m.at,
    }


def message_from_json(d: dict):
    from yvsai.core.client import Message

    return Message(
        str(d["role"]),
        d.get("content"),
        tool_calls=d.get("tool_calls"),
        tool_call_id=d.get("tool_call_id"),
        name=d.get("name"),
        reasoning=d.get("reasoning"),
        at=d.get("at"),
    )


def save(agent_id: str, repl, loop: dict[str, Any]) -> None:
    from yvsai.tools import builtin

    data = {
        "version": VERSION,
        "history": [message_to_json(m) for m in repl.history],
        "seen": {
            k: [s.mtime_ns, s.size] for k, s in builtin.state.seen.items()
        },
        "written": {k: list(v) for k, v in repl._written.items()},
        "todo": list(repl.todo.items),
        "peer_edits": sorted(repl._peer_edits_seen),
        "blocks": list(repl._system_blocks()),
        "loop": dict(loop),
    }
    agents._write_json(state_file(agent_id), data)


def load(agent_id: str) -> dict | None:
    """The saved state, or None where there is none that can be used."""
    try:
        data = json.loads(state_file(agent_id).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    return data


def restore(repl, data: dict) -> dict:
    """Put the saved state back on a fresh Session; returns the loop flags."""
    from yvsai.tools import builtin
    from yvsai.tools.builtin import Stamp

    repl.history = [message_from_json(d) for d in data.get("history") or []]
    builtin.state.seen = {
        k: Stamp(int(v[0]), int(v[1]))
        for k, v in (data.get("seen") or {}).items()
    }
    repl._written = {
        k: tuple(v) for k, v in (data.get("written") or {}).items()
    }
    repl.todo.items = list(data.get("todo") or [])
    repl._peer_edits_seen = set(data.get("peer_edits") or [])
    blocks = list(data.get("blocks") or [])
    repl._system_blocks = lambda: list(blocks)
    return dict(data.get("loop") or {})
