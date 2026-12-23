"""`security_dismiss`: the model's one door to the security findings."""

from __future__ import annotations

import re

from yvsai import paths
from yvsai.core import trace
from yvsai.tools.registry import Tool

# What a dismissal keeps of its reason, the model's and the user's alike.
REASON_MAX = 300
# What of a reason is read at all, before the shapes are.
_READ_MAX = 4 * REASON_MAX
_LAST_WORD = re.compile(r"\S+\Z")


def kept_reason(text) -> str:
    """A dismissal's reason as the store keeps it: every shape of a secret
    taken out, then cut at `REASON_MAX` with the cut marked."""
    from yvsai.core.secret_shapes import redact

    raw = str(text or "")
    if len(raw) > _READ_MAX:
        head = raw[:_READ_MAX]
        if not raw[_READ_MAX].isspace():
            m = _LAST_WORD.search(head)
            head = head[: m.start()] if m else head
        raw = head
    kept = redact(raw)
    if len(kept) > REASON_MAX:
        kept = kept[: REASON_MAX - 1] + "…"
    return kept


class SecurityDismiss(Tool):
    display = "Dismiss"
    name = "security_dismiss"
    # Closing a finding writes the program's own record of it and nothing
    # else; the user reopens it with one command. Not an escalation.
    dangerous = False
    # Its row is how the user learns of the dismissal, so it never folds
    # into a run of them (`Session._own_row`).
    own_row = True
    description = (
        "Close a security finding, a review's or one of this program's "
        "checks', once you have checked it against the code and it does not "
        "apply, with your reason. "
        "Only for a finding that is wrong about this code: one you fixed "
        "needs no call, since it closes once its line, its manifest or its "
        "lockfile no longer holds it. Any finding may be closed, a secret "
        "included: say in your reply what you dismissed and why. The user "
        "sees the reason on screen and in /security and may reopen it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {
                "type": "string",
                "description": "the finding's id, as the security note "
                "names it, e.g. S3",
            },
            "reason": {
                "type": "string",
                "description": "why it does not apply to this code: what "
                "you read or ran that shows it. Never a secret's value.",
            },
        },
        "required": ["id", "reason"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("id", ""))

    def row(self, args: dict) -> str:
        """`S3 · <reason>`: the id as the store names it and the reason as it
        keeps it, every shape of a secret taken out."""
        from yvsai.core.security.findings import _norm_id
        from yvsai.ui import fog

        fid = _norm_id(str(args.get("id") or "")) or "a finding"
        why = " ".join(kept_reason(args.get("reason")).split())
        return fog.Prose(f"{fid}{fog.SEP}{why}" if why else fid)

    def view(self, args: dict, result: str) -> dict | None:
        """`dismissed` in the result column; a refusal renders as one."""
        if str(result).lstrip().startswith("error"):
            return None
        return {
            "kind": "text",
            "summary": "dismissed",
            "short": "dismissed",
            "items": [],
        }

    def run(self, id: str = "", reason: str = "", **kw) -> str:
        from yvsai.core.security.findings import Store

        store = Store(paths.current_scope())
        try:
            f = store.dismiss(str(id or ""), kept_reason(reason), by="model")
        except ValueError as e:
            return f"error: {e}"
        # The id and who closed it, never the reason: it is free text a
        # model wrote, and a reason about a secret finding can quote
        # it.
        trace.event("security_dismiss", id=f.id, by="model", status=f.status)
        return (
            f"{f.id} dismissed. Say in your reply that you dismissed "
            f"{f.id} and why. The user sees the reason on screen and in "
            f"/security, and /security reopen {f.id} puts it back."
        )


SECURITY_TOOLS = [SecurityDismiss()]
