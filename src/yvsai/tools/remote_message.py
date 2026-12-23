"""remote_message_user: the model reaching the user on their phone."""

from __future__ import annotations

from yvsai.tools.registry import Tool


def _as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


class RemoteMessage(Tool):
    display = "Phone"
    name = "remote_message_user"
    dangerous = False
    # Set by `glue.add_tool`, bound to the app, while a phone is attached.
    # None means there is no phone to send to.
    remote_message_hook = None

    description = (
        "Send a message to the user's phone, to answer a message that came "
        "from it or to reach them when they are away: a result, a question, a "
        "heads-up. Write for a phone: short Markdown (bold, lists, code, a "
        "small table). A file goes with present_file. wait: true returns "
        "their reply (they may take a while, or not answer); use it only when "
        "you cannot go on without it."
    )

    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "the message to send to their phone",
            },
            "wait": {
                "type": "boolean",
                "description": (
                    "block for their reply and return it (default false)"
                ),
            },
        },
        "required": ["text"],
    }

    def header(self, args: dict) -> str:
        t = str(args.get("text", "")).strip().replace("\n", " ")
        return (t[:57] + "…") if len(t) > 58 else t

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        t = " ".join(str(args.get("text", "")).split())
        return fog.Prose(t) if t else "a message"

    def view(self, args: dict, result: str) -> dict:
        """The row says what became of the message."""
        r = (result or "").strip()
        low = r.lower()
        if low.startswith(("error", "not sent")):
            what = "not sent"
        elif low.startswith("not confirmed"):
            what = "unconfirmed"
        elif r.startswith("Their reply:"):
            what = "replied"
        elif low.startswith("no reply"):
            what = "no reply"
        elif low.startswith("stopped"):
            what = "stopped"
        else:
            what = "sent"
        return {"kind": "text", "summary": what, "short": what, "text": what}

    def run(self, text: str = "", wait=False, **kw) -> str:
        text = (text or "").strip()
        if not text:
            return "error: remote_message_user needs a `text` to send."
        hook = type(self).remote_message_hook
        if hook is None:
            return (
                "Not sent: no phone is connected to this session. What you "
                "write in your reply stays on the terminal."
            )
        return hook(text, _as_bool(wait))
