"""The model asking for something to be run as root."""

from __future__ import annotations

from yvsai.tools import sudo
from yvsai.tools.registry import Tool


class SudoRequest(Tool):
    display = "Sudo"
    name = "sudo_request"
    dangerous = False  # it queues text; running it is a separate human act

    description = (
        "Ask the user to run a command as root. You cannot run sudo here — "
        "there is no terminal for a password — so use this instead of putting "
        "sudo in a bash call.\n"
        "Nothing runs when you call it: the command and your reason are shown "
        "to the user, who chooses. Say you have queued it, then carry on with "
        "everything that does not need root."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "the command, without the leading sudo — "
                "e.g. 'apt install -y nginx'",
            },
            "why": {
                "type": "string",
                "description": "why it needs root, in one line. The user "
                "judges the command on this",
            },
        },
        "required": ["command", "why"],
    }

    # Set by the REPL so a queued request appears on screen.
    on_request = None

    def header(self, args: dict) -> str:
        return str(args.get("command", ""))

    def view(self, args: dict, result: str) -> dict | None:
        """Queued, and nothing ran."""
        text = str(result)
        if text.startswith("error"):
            return None
        import re as _re

        m = _re.search(r"Queued as #(\d+)", text)
        if not m:
            return None
        why = " ".join(str(args.get("why") or "").split())
        cmd = " ".join(str(args.get("command") or "").split())
        n = m.group(1)
        return {
            "kind": "text",
            "summary": f"queued #{n} · not run",
            "short": "for you to run",
            "items": [
                x
                for x in (
                    cmd,
                    f"why: {why}" if why else "",
                    f"/sudo run {n} runs it",
                )
                if x
            ],
        }

    def run(self, command: str = "", why: str = "", **kw) -> str:
        try:
            r = sudo.request(command, why)
        except ValueError as e:
            return f"error: {e}"
        n = sudo.pending.index(r) + 1
        if SudoRequest.on_request:
            try:
                SudoRequest.on_request(r, n)
            except Exception:  # noqa: BLE001
                pass
        return (
            f"[Queued as #{n}: {r.as_shell()}. Nothing has run; the user "
            f"decides. Continue with anything that does not depend on it.]"
        )


SUDO_TOOLS = [SudoRequest()]
