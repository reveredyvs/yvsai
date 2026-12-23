"""The tool that puts a question in front of the user."""

from __future__ import annotations

import re

from yvsai.core.ask import (
    MAX_OPTIONS,
    MAX_QUESTIONS,
    format_answers,
    normalise_all,
)
from yvsai.tools.registry import Tool
from yvsai.core import provenance

# Long enough to walk away and come back, short enough that a forgotten
# question does not hold the turn open all night.
ASK_TIMEOUT = 600.0


# The result field at sixty columns, the narrowest `_summary_for` draws a short
# form into: fourteen cells, asked of the band rather than written.
def _narrow() -> int:
    from yvsai.ui import fog

    return fog.fields(60)[1]


class AskUser(Tool):
    display = "Ask"
    name = "ask_user"
    dangerous = False
    description = (
        "Put a question to the user with named options and wait for the "
        "answer. For decisions genuinely theirs, where different answers "
        "lead to materially different work.\n\n"
        "Do not ask in prose and stop — that is the move this replaces. "
        "And do not ask what you can settle yourself by reading the code "
        "or taking the conventional default; if you would proceed the same "
        "way whatever they said, do not ask.\n\n"
        "They can write free text instead of choosing, and annotate what "
        "they pick, so read the answer rather than assuming it is a "
        "label.\n\n"
        "kind: 'one' (default) picks one, 'many' ticks several, 'text' is "
        "a write-in box with no options — for a name or a number, not as "
        "an escape from thinking of options."
    )
    parameters = {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "description": (
                    f"Up to {MAX_QUESTIONS} questions at once, each an "
                    f"object with the fields below — one interruption "
                    f"rather than four. Omit for a single question and "
                    f"use the fields directly."
                ),
                "items": {"type": "object"},
            },
            "question": {
                "type": "string",
                "description": (
                    "The question, in full. It is read away from your "
                    "reasoning, so it must stand alone."
                ),
            },
            "header": {
                "type": "string",
                "description": (
                    "Two or three words naming the topic: 'Storage', "
                    "'Auth', 'Scope'."
                ),
            },
            "options": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "description": "the choice, in a few words",
                        },
                        "description": {
                            "type": "string",
                            "description": (
                                "the trade-off it carries, not a "
                                "restatement of the label"
                            ),
                        },
                        "suggested": {
                            "type": "boolean",
                            "description": (
                                "true on the one you would pick. At most "
                                "one, and never written into the label."
                            ),
                        },
                    },
                },
                "description": (
                    f"2 to {MAX_OPTIONS} distinct answers, recommended "
                    f"one first and marked `suggested`. Free text is "
                    f"added automatically — never write an 'Other'."
                ),
            },
            "ask_anyway": {
                "type": "boolean",
                "description": (
                    "Put the question up even when the user already "
                    "answered something like it this session — the result "
                    "says so and quotes them when that happens."
                ),
            },
            "kind": {
                "type": "string",
                "description": ("'one' (default), 'many', or 'text'."),
            },
            "multi": {
                "type": "boolean",
                "description": (
                    "true when several answers can be chosen together; "
                    "phrase the question to suit."
                ),
            },
        },
        # Nothing is required here.
        "required": [],
    }

    # Set by the REPL, exactly as the approval hook is. Left None where
    # there is no terminal, which is answered rather than hung.
    ask_hook = None

    def header(self, args: dict) -> str:
        # Several questions: their topics joined.
        qs = args.get("questions")
        if isinstance(qs, list) and qs:
            names = [
                str(q.get("header") or q.get("question") or "")[:24]
                for q in qs
                if isinstance(q, dict)
            ]
            return " · ".join(n for n in names if n)[:60]
        return str(args.get("header") or args.get("question", ""))[:60]

    def row(self, args: dict) -> str | None:
        # Several questions: their topics joined.
        from yvsai.ui import fog

        qs = args.get("questions")
        if isinstance(qs, list) and qs:
            names = [
                fog._crop_words(
                    " ".join(
                        str(q.get("header") or q.get("question")).split()
                    ),
                    24,
                )
                for q in qs
                if isinstance(q, dict)
                and (q.get("header") or q.get("question"))
            ]
            if len(names) == 1:
                return fog.Prose(names[0])
            return fog.names(names) or "a question"
        one = " ".join(
            str(args.get("header") or args.get("question") or "").split()
        )
        return fog.Prose(one) if one else "a question"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error"):
            return None
        if "no one to ask" in text:
            return {
                "kind": "text",
                "summary": "no one to ask",
                "short": "no one to ask",
                "items": [],
            }
        qs = args.get("questions")
        if isinstance(qs, list) and len(qs) > 1:
            return self._view_several(qs, text)
        got = _answers(text)
        chose, note = got["choice"], got["added"] or got["answer"]
        if not chose and not note:
            return {
                "kind": "text",
                "summary": "no answer",
                "short": "no answer",
                "items": [],
            }
        from yvsai.ui import fog

        if not chose:
            # Free text instead of a label, which this tool's own
            # description says to expect. It is the answer, so it
            # leads.
            cut = fog._crop_words(note, fog.RESULT_MAX)
            return {
                "kind": "text",
                "summary": cut,
                "short": fog._crop_words(note, _narrow()),
                "items": [note[:200]] if cut != note else [],
            }
        chose = chose.replace("; ", ", ")
        return {
            "kind": "text",
            "summary": fog._crop_words(chose, fog.RESULT_MAX),
            "short": fog._crop_words(chose, _narrow()),
            "items": [note[:200]] if note else [],
        }

    @staticmethod
    def _view_several(qs: list, text: str) -> dict:
        """The row for a card of several questions: how many were answered, and
        behind it each topic with what came back."""
        blocks = [b for b in text.split("\n\n") if b.strip()]
        items: list[str] = []
        answered = 0
        for i, q in enumerate(qs):
            topic = ""
            if isinstance(q, dict):
                topic = str(q.get("header") or q.get("question") or "")[:24]
            got = _answers(blocks[i] if i < len(blocks) else "")
            chose, said, note = got["choice"], got["answer"], got["added"]
            # The labels picked are a list, so commas; what the
            # user typed is theirs, semicolons and all.
            answer = chose.replace("; ", ", ") if chose else said
            if answer:
                answered += 1
                if note:
                    answer += f" ({note})"
            items.append(f"{topic}: {answer or 'no answer'}")
        total = len(qs)
        if not answered:
            what = short = "skipped"
        elif answered == total:
            what = short = f"{answered} answered"
        else:
            what, short = (
                f"{answered} of {total} answered",
                f"{answered} of {total}",
            )
        return {
            "kind": "text",
            "summary": what,
            "short": short,
            "items": items,
        }

    answered_before = None

    def run(self, **kw) -> str:
        anyway = bool(kw.pop("ask_anyway", False))
        qs = normalise_all(kw)
        if isinstance(qs, str):
            return qs
        if not anyway:
            # The one fire point: "about to ask" is not observable,
            # the dispatch is.
            before = type(self).__dict__.get("answered_before")
            if isinstance(before, staticmethod):
                before = before.__func__
            if before is not None:
                try:
                    hit = before(_question_text(qs))
                except Exception:  # noqa: BLE001
                    hit = None
                if hit:
                    from yvsai.core import harness as _harness

                    answer, when = hit
                    return _harness.answered_before_note(answer, when)
        if self.ask_hook is None:
            # Headless, or a path with no screen.
            return provenance.system_note(
                "[System: there is no one to ask — this session has no interactive "
                "prompt. Decide it yourself and say which way you went and "
                "why.]",
                kind="run",
            )
        try:
            # Read off the class, not off self.
            hook = type(self).__dict__.get("ask_hook") or self.ask_hook
            if isinstance(hook, staticmethod):
                hook = hook.__func__
            answers = hook(qs, ASK_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            return f"error: could not ask: {e}"
        return format_answers(qs, answers)


_ANSWER = re.compile(
    r'<user_message_(\w+)\b[^>]*\bkind="(choice|answer|added)"[^>]*>\n?'
    r"(.*?)\n?</user_message_\1>",
    re.S,
)
_LINES = {
    "They said: ": "answer",
    "They added: ": "added",
}
_CHOSE = re.compile(r"^They chose: (.*?)(?=</system_note_|$)", re.M)


def _answers(text: str) -> dict[str, str]:
    """What came back for one question: the labels chosen, the words written,
    the words added beside a choice."""
    got = {"choice": "", "answer": "", "added": ""}
    for m in _ANSWER.finditer(text):
        got[m.group(2)] = m.group(3).strip()
    if m := _CHOSE.search(text):
        got["choice"] = m.group(1).strip()
    for line in text.splitlines():
        for lead, kind in _LINES.items():
            if line.startswith(lead) and not got[kind]:
                got[kind] = line[len(lead) :].strip()
    return got


def _question_text(qs) -> str:
    """The questions as one text, for the answered-before measure."""
    parts = []
    for q in qs if isinstance(qs, (list, tuple)) else [qs]:
        text = getattr(q, "question", None)
        if text is None and isinstance(q, dict):
            text = q.get("question", "")
        if text:
            parts.append(str(text))
    return " ".join(parts)


def ask_tools(depth: int) -> list:
    """Only the main conversation gets to ask."""
    return [AskUser()] if depth == 0 else []
