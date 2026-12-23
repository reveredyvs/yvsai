"""`agent_type_draft`: the model proposes an agent type."""

from __future__ import annotations

from yvsai.store import agent_types
from yvsai.tools.registry import Tool


class AgentTypeDraft(Tool):
    name = "agent_type_draft"
    dangerous = False  # it cannot take effect, so there is nothing to gate
    description = (
        "Propose a reusable subagent type, for the user to review: a role "
        "you would spawn again — its instructions, whether it may write, "
        "and optionally its model and effort. It is NOT a type afterwards: "
        "the user runs /agents accept <name>. Say you drafted it and carry "
        "on; do not draft the same thing twice."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "short name, lowercase letters, digits and "
                "dashes",
            },
            "description": {
                "type": "string",
                "description": "when to spawn it, in one line — what a "
                "spawn picks it by",
            },
            "access": {
                "type": "string",
                "enum": ["read", "write"],
                "description": "read: it may only look; write: it may "
                "change files and run commands",
            },
            "body": {
                "type": "string",
                "description": "what the agent is told it is: its role, "
                "what to check or do, and how to report",
            },
            "model": {
                "type": "string",
                "description": "a model to run it on, as provider:model; "
                "omit for the session's",
            },
            "effort": {
                "type": "string",
                "description": "a thinking effort level; omit for the "
                "session's",
            },
        },
        "required": ["name", "description", "access", "body"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        name = " ".join(str(args.get("name") or "").split())
        about = " ".join(str(args.get("description") or "").split())
        return fog.Prose(
            " · ".join(x for x in (name, about) if x) or "an agent type"
        )

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error"):
            return None
        name = " ".join(str(args.get("name") or "").split())
        return {
            "kind": "text",
            "summary": "drafted, not live",
            "short": "not live",
            "items": [f"/agents accept {name} makes it live"],
        }

    def run(
        self,
        name: str = "",
        description: str = "",
        access: str = "",
        body: str = "",
        model: str = "",
        effort: str = "",
        **kw,
    ) -> str:
        if not (name and description and access and body):
            return "error: name, description, access and body are required"
        from yvsai.core import trace

        try:
            path = agent_types.draft(
                name, description, access, body, model=model, effort=effort
            )
        except (ValueError, OSError) as e:
            return f"error: {e}"
        trace.event("agent_type_draft", name=name, access=access, model=model)
        return (
            f"[Drafted agent type {name!r} at {path}. Not a type until the "
            f"user runs /agents accept {name}.]"
        )


AGENT_TYPE_TOOLS = [AgentTypeDraft()]
