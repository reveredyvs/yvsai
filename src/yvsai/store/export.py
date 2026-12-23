"""A conversation written out as something a user can read."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from yvsai import paths

MAX_SLUG = 60
# A tool result can be a whole build log. Enough to see what happened, far
# short of pasting the log into a document nobody will scroll.
MAX_RESULT = 4000


def slug(title: str) -> str:
    """A filename from a title."""
    text = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    return (text[:MAX_SLUG].strip("-")) or "conversation"


def _body(content: Any) -> str:
    """The text of a message, with the wire framing taken off."""
    from yvsai.core import provenance

    if isinstance(content, str):
        return provenance.strip(content)
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                out.append(provenance.strip(str(part.get("text", ""))))
            elif isinstance(part, dict):
                out.append(f"[{part.get('type', 'part')}]")
        return "\n".join(out)
    return str(content or "")


def render_export(history: list, title: str, limit: int = 0) -> str:
    """The whole conversation as markdown."""
    rows = list(history or [])
    if limit and limit > 0:
        rows = rows[-limit:]
    when = time.strftime("%Y-%m-%d %H:%M")
    out = [f"# {title}", "", f"*{len(rows)} messages · exported {when}*", ""]
    for m in rows:
        role = getattr(m, "role", "?")
        name = getattr(m, "name", "") or ""
        head = role if not name else f"{role} · {name}"
        out.append(f"## {head}")
        out.append("")
        if body := _body(getattr(m, "content", "")).strip():
            out.append(
                body
                if role != "tool"
                else "```\n" + body[:MAX_RESULT] + "\n```"
            )
            out.append("")
        for tc in getattr(m, "tool_calls", None) or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            args = fn.get("arguments", "")
            if not isinstance(args, str):
                args = json.dumps(args)
            out.append(f"**{fn.get('name', '?')}**")
            out.append("")
            out.append("```json")
            out.append(args[:MAX_RESULT])
            out.append("```")
            out.append("")
    return "\n".join(out)


def write_export(history: list, title: str, limit: int = 0) -> Path:
    """Write it and hand back the path."""
    d = paths.exports_dir()
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = d / f"{slug(title)}-{stamp}.md"
    target.write_text(render_export(history, title, limit))
    return target
