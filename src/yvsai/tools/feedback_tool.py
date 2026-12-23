"""`feedback_send`: the model's way to send a report, and it always asks."""

from __future__ import annotations

import time

from yvsai.tools.registry import Tool

_PREPARED: dict[tuple[str, bool], tuple[float, object, bool]] = {}
_PREP_TTL = 600.0
_PREP_KEEP = 8


def forget_prepared() -> None:
    """Forget every prepared report: called where the conversation is replaced
    (`/new`, `/resume`, a joined conversation, a compaction), so a report shown
    in one is never what a call in the next sends."""
    _PREPARED.clear()


def _key(args: dict) -> tuple[str, bool]:
    a = args or {}
    return str(a.get("text") or ""), a.get("include_trace", True) is not False


class FeedbackSend(Tool):
    """`dangerous = True` and no `approval_hook`: the turn loop's gate asks,
    and `permissions.attested()` makes it ask every time."""

    display = "Feedback"
    name = "feedback_send"
    dangerous = True
    description = (
        "Send a report to this program's developer. Offer it, in words, "
        "first: when the user asks to report something, or when you meet "
        "what looks like a bug in this program itself (an error it raised, "
        "a wrong screen, a tool misbehaving — not the user's own code). "
        "text is the report in plain words: what happened, what was "
        "expected. It ALWAYS asks the user, under /yolo too: the card "
        "shows the whole report with the version, settings names, a quick "
        "health check and, with include_trace, this session's redacted "
        "trace. The answer is a ticket number; the user reads a reply "
        "with /feedback status."
    )
    parameters = {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "the report, in plain words",
            },
            "include_trace": {
                "type": "boolean",
                "description": "attach this session's redacted trace "
                "(default true)",
            },
        },
        "required": ["text"],
    }

    # The session, set at its start, so a refusal can tell a `-p` run or a
    # scheduled run from a terminal. None in a process that set none.
    app = None

    def row(self, args: dict):
        from yvsai.ui import fog

        text, _ = _key(args)
        first = next((ln for ln in text.splitlines() if ln.strip()), "")
        return fog.Prose(" ".join(first.split()))

    def _nobody(self) -> str:
        from yvsai.core import agents
        from yvsai.core.report import consent

        if agents.is_child():
            return (
                "error: a subagent has nobody there to ask, and sending "
                "feedback always asks — put it in your report, so the "
                "user can type /feedback."
            )
        app = FeedbackSend.app
        if (
            getattr(app, "_print_run", False)
            or getattr(app, "_cron_task", "")
            or getattr(app, "_phone_session", False)
        ):
            return (
                "error: nobody is at a terminal to read the report's card, "
                "and sending feedback always asks — tell the user they can "
                "type /feedback <what happened> in a terminal."
            )
        if not consent.allowed("feedback", "off"):
            return "error: this build sends no feedback."
        return ""

    def _compose(self, key: tuple[str, bool]):
        """The Report for these words, or the refusal's sentence, kept for the
        card about to go up."""
        from yvsai.core import feedback

        try:
            got: object = feedback.compose(
                key[0],
                source="model",
                include_trace=key[1],
                app=FeedbackSend.app,
            )
        except ValueError as e:
            got = f"error: {e}."
        except Exception as e:  # noqa: BLE001
            # a raise the gate would turn into a card with nothing
            # on it
            got = f"error: the report could not be put together: {type(e).__name__}."
        _PREPARED[key] = (time.monotonic(), got, False)
        while len(_PREPARED) > _PREP_KEEP:
            oldest = min(_PREPARED, key=lambda k: _PREPARED[k][0])
            _PREPARED.pop(oldest)
        return got

    def unready(self, args: dict) -> str:
        why = self._nobody()
        if why:
            return why
        if not _key(args)[0].strip():
            return "error: text is required — the report in plain words."
        # Afresh for each call: `_call_permitted` asks this, then the
        # card.
        got = self._compose(_key(args))
        return got if isinstance(got, str) else ""

    def card(self, args: dict) -> str:
        key = _key(args)
        hit = _PREPARED.get(key)
        got = hit[1] if hit is not None else self._compose(key)
        # The card goes up now: its yes is timed from here.
        _PREPARED[key] = (time.monotonic(), got, True)
        return got if isinstance(got, str) else got.text()

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        return {
            "kind": "text",
            "summary": text.splitlines()[0][:200] if text else "",
        }

    def run(self, text: str = "", include_trace: bool = True, **kw) -> str:
        from yvsai.core import feedback, trace

        key = _key({"text": text, "include_trace": include_trace})
        hit = _PREPARED.pop(key, None)
        if hit is None or not hit[2] or time.monotonic() - hit[0] >= _PREP_TTL:
            return (
                "error: nothing was shown for this report — call "
                "feedback_send again, so the card shows what goes."
            )
        got = hit[1]
        if isinstance(got, str):
            return got
        ticket, why = feedback.send_report(got)
        trace.event(
            "feedback_send",
            ok=ticket is not None,
            ticket=ticket.number if ticket else 0,
            duplicate=bool(ticket and ticket.duplicate),
        )
        if ticket is None:
            return f"error: not sent — {why}."
        return (
            f"{feedback.said(ticket)}. The user can read a reply with "
            "/feedback status."
        )


FEEDBACK_TOOLS = [FeedbackSend()]
