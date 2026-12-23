"""Who else is working here, on request."""

from __future__ import annotations

import os
import re

from yvsai.core import identity, roster

# `[goal]` after a doing line in the listing: the roster's kind of doing.
_KIND_TAG = re.compile(r" \[[a-z_]+\]")


_ago = roster.ago


def _edit(row) -> str:
    """` · last edit 2m ago: src/a.py`, or "" when it has written nothing here
    that the edits log still holds."""
    try:
        e = roster.last_edit(os.getcwd(), row)
    except Exception:  # noqa: BLE001
        return ""
    if not e:
        return ""
    path = str(e.get("path", ""))
    try:
        path = os.path.relpath(path, os.getcwd())
    except ValueError:
        pass
    return f" · last edit {_ago(float(e.get('at', 0) or 0))} ago: {path}"


class AgentsHere:
    name = "agents_here"
    dangerous = False
    description = (
        "Who else is working in this directory right now — other terminal "
        "sessions and their sub-agents, each with what it is doing and how "
        "long it has been running. Use it before a large edit, when a file "
        "changed under you, or when a memory note arrives from a name you "
        "do not recognise. It reports only — peer_message is how you say "
        "something to one of them, and the agent tools reach your own "
        "sub-agents."
    )
    parameters = {"type": "object", "properties": {}}

    def schema(self):
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def run(self, **kw) -> str:
        me = identity.whoami()
        try:
            rows = roster.live(os.getcwd())
        except Exception:  # noqa: BLE001
            return "the roster could not be read"
        if not rows:
            return "nobody is registered here, including this session"
        if not roster.others(rows, me):
            # An answer, not "".
            return f"only this session ({me}) is working in {os.getcwd()}"
        out = [f"{len(rows)} in {os.getcwd()}:"]
        for r in rows:
            who = " (you)" if roster.is_mine(r, me) else ""
            kind = (
                f" · {r.parent}'s agent"
                if r.kind == "agent" and r.parent
                else ("" if r.kind != "agent" else " · agent")
            )
            doing = f" — {r.doing} [{r.doing_kind}]" if r.doing else ""
            age = f" · {_ago(r.started)}" if r.started else ""
            now = roster.state(r)
            now = f" · {now}" if now else ""
            out.append(f"  {r.name}{who}{kind}{age}{doing}{now}{_edit(r)}")
        return "\n".join(out)

    def row(self, args: dict) -> str | None:
        # Where it looked.
        return "this directory"

    def view(self, args: dict, result: str) -> dict | None:
        """How many OTHERS are here, in words, with the list behind it."""
        text = str(result).strip()
        rows = [ln.strip() for ln in text.splitlines()[1:] if ln.strip()]
        n = max(0, len(str(result).splitlines()) - 1)
        if text.startswith("only this session"):
            what = "only you"
        elif text.startswith("nobody is registered"):
            what = "nobody here"
        elif text.startswith("the roster could not"):
            what = "unreadable"
        else:
            others = [r for r in rows if "(you)" not in r]
            k = len(others)
            what = f"{k} other{'' if k == 1 else 's'} here"
        return {
            "kind": "text",
            "summary": what,
            "short": what,
            # The `[goal]` tag after a doing line is the roster's
            # kind, plumbing for the model; a user reads the doing
            # itself.
            "items": [_KIND_TAG.sub("", r) for r in rows],
            "count": n,
            "text": f"{n} here",
        }


class PeerMessage:
    """The verb beside the list."""

    name = "peer_message"
    dangerous = False  # it writes a line into a peer's box, nothing else
    description = (
        "Send a message to another session or agent working in this same "
        "directory — a peer terminal, somebody's sub-agent, anyone "
        "agents_here lists. It arrives at their next step; they are told "
        "it came from you and not from the user.\n"
        "Use it before a large edit to a file somebody else is in, when "
        "you have changed something they are relying on, or to answer a "
        "message of theirs.\n"
        "You must say what you just did. They share no conversation with "
        "you and cannot see the file you moved or the decision you took, "
        "so a request with no account of what led to it is one they "
        "cannot weigh."
    )
    parameters = {
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": (
                    "The name agents_here lists, e.g. alpha-polaris. Not "
                    "an id and not a pid."
                ),
            },
            "did": {
                "type": "string",
                "description": (
                    "What you just did, concretely — the file you changed, "
                    "the thing you renamed, the decision you took. One "
                    "sentence. This is what lets them judge the message."
                ),
            },
            "text": {
                "type": "string",
                "description": "What you want to say to them.",
            },
        },
        "required": ["to", "did", "text"],
    }

    def schema(self):
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def run(self, to: str = "", text: str = "", did: str = "", **kw) -> str:
        cwd = os.getcwd()
        if not str(text).strip():
            return "error: there is no message here. `text` is what to say."
        if not str(did).strip():
            return (
                "error: `did` is required — say what you just did, in one "
                "sentence. They cannot see your conversation, so a "
                "message with no account of what led to it is one they "
                "have no way to weigh."
            )
        try:
            msg = roster.post(str(to), cwd, str(text), str(did))
        except LookupError as e:
            return f"error: {e}{self._who_else(cwd)}"
        except OSError as e:
            return f"error: the message could not be written ({e})"
        return _reached(msg_to(msg, to), str(msg.get("reach", "")))

    def _who_else(self, cwd: str) -> str:
        """A refusal that does not say what would have worked is a turn spent
        guessing."""
        try:
            me = identity.whoami()
            names = [r.name for r in roster.others(roster.live(cwd), me)]
        except Exception:  # noqa: BLE001
            return ""
        if not names:
            return ". Nobody else is working here right now."
        return ". Here right now: " + ", ".join(names)

    def row(self, args: dict) -> str | None:
        """`bravo-vega · Stay off fog.py…`: who, then what was said."""
        from yvsai.ui import fog

        to = " ".join(str(args.get("to") or "").split())
        said = " ".join(str(args.get("text") or "").split())
        return fog.Prose(" · ".join(x for x in (to, said) if x) or "a peer")

    def view(self, args: dict, result: str) -> dict | None:
        """What became of the message."""
        text = str(result)
        if text.startswith("error:"):
            return None
        if "has been woken" in text:
            what, short = "delivered, woke it", "woke it"
        elif "has not started" in text:
            what, short = "not started yet", "not started"
        else:
            what = short = "delivered"
        said = str(args.get("text", "")).strip()
        did = " ".join(str(args.get("did", "")).split())
        items = [ln for ln in said.splitlines() if ln.strip()][:6]
        if did:
            items.append(f"after: {did}")
        return {
            "kind": "text",
            "summary": what,
            "short": short,
            "items": items,
        }


def _reached(to: str, reach: str) -> str:
    """What happened to a message, said to the sender."""
    if reach == "woken":
        return f"delivered to {to} — it was idle and has been woken to read it"
    if reach == "working":
        return (
            f"delivered to {to} — it is mid-turn and reads it at its next step"
        )
    if reach == "unstarted":
        return (
            f"sent to {to}, not read yet: that session has not started — "
            "nobody has typed in it — so it is not woken. It reads this "
            "when its first turn starts; do not wait for an answer."
        )
    return f"delivered to {to} — it reads it when its next turn starts"


def msg_to(msg: dict, fallback: str) -> str:
    return str(fallback or msg.get("to") or "?")


ROSTER_TOOLS = [AgentsHere(), PeerMessage()]
