"""The scratchpad: a per-agent notes buffer that survives compaction."""

from __future__ import annotations

import re

from pathlib import Path

from yvsai.core import agents
from yvsai.tools.registry import Tool

# A scratchpad is notes, not a database. Past this it is being used as storage,
# which is what write_file is for.
MAX_PAD = 100_000


def _pad() -> Path:
    me = agents.me()
    if me is None:
        # No agent identity: a bare unit test, or a path with no tree
        # set up. A temp under the cache rather than a crash.
        from yvsai import paths

        base = paths.cache_dir() / "scratch"
        base.mkdir(parents=True, exist_ok=True)
        return base / "scratch.md"
    return agents.agent_dir(me.id) / "scratch.md"


def _read() -> str:
    try:
        return _pad().read_text(errors="replace")
    except OSError:
        return ""


def _first(text) -> str:
    """The first line with words in it, as one line."""
    for ln in str(text or "").splitlines():
        if ln.strip():
            return " ".join(ln.split())
    return ""


class ScratchWrite(Tool):
    display = "Scratch"
    name = "scratch_write"
    dangerous = False
    description = (
        "Append a note to your scratchpad — a private buffer that outlives "
        "compaction because it is a file, not part of the conversation. Keep "
        "findings, a running plan, anything you will want later in a long "
        "task. scratch_read shows it back, scratch_clear empties it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "the note to append (one line or many)",
            },
        },
        "required": ["text"],
    }

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        note = _first(args.get("text"))
        return fog.Prose(note) if note else "an empty note"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        m = re.search(r"now ([\d,]+) chars", text)
        size = f" · {m.group(1)} chars" if m else ""
        lines = [ln for ln in str(args.get("text") or "").splitlines()]
        return {
            "kind": "text",
            "summary": f"noted{size}",
            "short": "noted",
            "items": [ln for ln in lines if ln.strip()]
            if len(lines) > 1
            else [],
        }

    def run(self, text: str = "", **kw) -> str:
        note = str(text or "").strip()
        if not note:
            return "error: nothing to write"
        cur = _read()
        if len(cur) + len(note) > MAX_PAD:
            return (
                f"error: scratchpad is full ({len(cur):,} chars) — "
                f"scratch_clear to reset, or scratch_read and prune. It is "
                f"for notes, not storage; write a file for the rest."
            )
        with open(_pad(), "a") as f:
            f.write(note + "\n")
        return f"noted — scratchpad is now {len(cur) + len(note) + 1:,} chars"


class ScratchRead(Tool):
    display = "Scratch"
    name = "scratch_read"
    dangerous = False
    description = (
        "Read your scratchpad back — everything you have noted so far. "
        "Survives compaction, so it is where your earlier notes went."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def row(self, args: dict) -> str | None:
        # Never empty, so `_short_args` never fills it from junk.
        return "the scratchpad"

    def view(self, args: dict, result: str) -> dict | None:
        """`read · 78 chars`, and the pad behind the fold."""
        text = str(result or "")
        if text.strip() == "scratchpad is empty":
            return {"kind": "text", "summary": "empty", "short": "empty"}
        n = len(text)
        return {
            "kind": "text",
            "summary": f"read · {n:,} chars",
            "short": "read",
            "items": [ln for ln in text.splitlines() if ln.strip()],
        }

    def run(self, **kw) -> str:
        text = _read()
        return text if text.strip() else "scratchpad is empty"


class ScratchClear(Tool):
    display = "Scratch"
    name = "scratch_clear"
    dangerous = False
    description = "Empty your scratchpad."
    parameters = {"type": "object", "properties": {}, "required": []}

    def row(self, args: dict) -> str | None:
        return "the scratchpad"

    def view(self, args: dict, result: str) -> dict | None:
        return {"kind": "text", "summary": "cleared", "short": "cleared"}

    def run(self, **kw) -> str:
        try:
            _pad().write_text("")
        except OSError as e:
            return f"error: could not clear the scratchpad: {e}"
        return "scratchpad cleared"


SCRATCH_TOOLS = [ScratchWrite(), ScratchRead(), ScratchClear()]
