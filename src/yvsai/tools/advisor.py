"""The advisor tool: the model consulting a reviewer on its own work."""

from __future__ import annotations

from yvsai.tools.registry import Tool


# What each mode is called on the row.
_WORD = {"critic": "critique", "advise": "advice"}


class AdvisorTool(Tool):
    display = "Advisor"
    name = "advisor"
    dangerous = False
    # Set by the app to Repl._advisor. None means no session to consult
    # from.
    advisor_hook = None

    description = (
        "Consult an advisor — a separate, stronger reviewer that reads this "
        "whole conversation and answers, for a second opinion before you "
        "commit.\n"
        "mode='advise': you are unsure or stuck — ask about the approach, the "
        "risks, what to check. mode='critic': before committing a plan or "
        "calling something done, have it adversarially critiqued.\n"
        "`focus` points it at one thing; blank has it weigh in on where you "
        "are. Its answer is advice, not the user speaking."
    )

    parameters = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["advise", "critic"],
                "description": (
                    "advise for guidance, critic for an adversarial review"
                ),
            },
            "focus": {
                "type": "string",
                "description": (
                    "optional — the one thing to advise on or critique"
                ),
            },
        },
        "required": ["mode"],
    }

    def header(self, args: dict) -> str:
        m = str(args.get("mode", "advise"))
        f = str(args.get("focus", "")).strip()
        return f"{m}: {f}"[:60] if f else m

    def row(self, args: dict) -> str | None:
        """`critique · the retry logic`, never `critic: the retry…`."""
        from yvsai.ui import fog

        word = _WORD.get(str(args.get("mode") or "advise"), "advice")
        f = " ".join(str(args.get("focus") or "").split())
        return fog.Prose(f"{word} · {f}" if f else word)

    def view(self, args: dict, result: str) -> dict:
        """What the row says, and what folds behind it."""
        from yvsai.core import provenance

        # The advisor's own words.
        text = provenance.bare(result or "").strip()
        # Concerns, not words: a critique is a list of problems and the
        # count is the thing you decide on.
        n = sum(
            1
            for ln in text.splitlines()
            if ln.strip()[:2] in ("- ", "* ", "1.", "2.", "3.", "4.", "5.")
        )
        if text.lower().startswith("error"):
            what = "unavailable"
        elif n:
            what = f"{n} {'concern' if n == 1 else 'concerns'}"
        else:
            what = f"{len(text.split())} words"
        return {
            "kind": "text",
            "mark": "⟐",
            "summary": what,
            "short": what,
            "items": text.splitlines()[:40],
            "keep_body": True,
            "kept_verb": "Advice",
        }

    def run(self, mode: str = "advise", focus: str = "", **kw) -> str:
        hook = type(self).__dict__.get("advisor_hook") or self.advisor_hook
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        if hook is None:
            return "error: the advisor is not available here"
        return str(hook(str(mode or "advise"), str(focus or "")))
