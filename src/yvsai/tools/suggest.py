"""suggest_memory: a child's propose-only channel to its parent's memory."""

from __future__ import annotations

from yvsai.core import agents
from yvsai.tools.registry import Tool

# A proposal is a line, not an essay, and a run that proposes fifty of them is
# proposing nothing. Past this it is noise the parent has to wade through.
MAX_SUGGESTIONS = 20


class SuggestMemory(Tool):
    display = "Suggest"
    name = "suggest_memory"
    dangerous = False
    description = (
        "Propose a memory for the agent that started you to consider "
        "saving. Use it when you notice a durable preference or fact worth "
        "keeping — a short, reusable pattern, not a play-by-play. You cannot "
        "save memory yourself; this only proposes, and the agent that "
        "started you (and ultimately the person) decides. It rides back in "
        "your report."
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "the memory to propose, in one short line",
            },
        },
        "required": ["text"],
    }

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        t = " ".join(str(args.get("text") or "").split())
        return fog.Prose(t) if t else "a memory"

    def view(self, args: dict, result: str) -> dict | None:
        """`proposed`."""
        text = str(result or "")
        if text.startswith("error"):
            return None
        if text.startswith("already"):
            what, short = "already proposed", "already there"
        else:
            what = short = "proposed"
        return {"kind": "text", "summary": what, "short": short}

    def run(self, text: str = "", **kw) -> str:
        note = str(text or "").strip()
        if not note:
            return "error: nothing to propose"
        me = agents.me()
        if me is None:
            return "error: no agent context — nowhere to propose to"
        st = agents.read_status(me.id)
        cur = list(st.get("suggested_memories") or [])
        if len(cur) >= MAX_SUGGESTIONS:
            return (
                f"error: already proposed {len(cur)} memories — that is "
                f"enough for one run. The parent has to read every one."
            )
        if note in cur:
            return "already proposed — nothing added."
        cur.append(note)
        agents.write_status(me.id, suggested_memories=cur)
        return (
            "proposed — it will ride back in your report for the agent that "
            "started you to decide on. You did not save it; it did not save."
        )


SUGGEST_TOOLS = [SuggestMemory()]
