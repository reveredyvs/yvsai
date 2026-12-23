"""The model asking you something, with options rather than prose."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from yvsai.core import provenance

# Four is the point at which a list stops being a decision and becomes a menu
MAX_OPTIONS = 4

# The row that is always there. Not a label a model may reuse.
OTHER = "Other"

MAX_LABEL = 60
MAX_DESC = 200

# Questions in one call.
MAX_QUESTIONS = 4

# What a question asks for. Explicit, never inferred from whether options
# happen to be present.
KINDS = ("one", "many", "text")


@dataclass
class Option:
    label: str
    description: str = ""
    # The one the model would pick.
    suggested: bool = False


@dataclass
class Question:
    question: str
    options: list[Option] = field(default_factory=list)
    header: str = ""
    kind: str = "one"

    @property
    def multi(self) -> bool:
        """Derived, so there is one place a question's shape is decided."""
        return self.kind == "many"

    def rows(self) -> list[Option]:
        """What the modal shows: the options, then always Other."""
        if self.kind == "text":
            return []
        return [
            *self.options,
            Option(OTHER, "none of these — say what you want instead"),
        ]


def _as_option(raw: Any) -> Option | None:
    if isinstance(raw, str):
        # A model will send ["yes", "no"] sooner or later, and refusing
        # it teaches nothing that accepting it does not.
        text = raw.strip()
        return Option(text[:MAX_LABEL]) if text else None
    if isinstance(raw, dict):
        label = str(raw.get("label", raw.get("text", ""))).strip()
        if not label:
            return None
        desc = str(raw.get("description", raw.get("hint", ""))).strip()
        return Option(
            label[:MAX_LABEL],
            desc[:MAX_DESC],
            bool(raw.get("suggested", raw.get("recommended", False))),
        )
    return None


def normalise(raw: dict) -> Question | str:
    """A Question, or a sentence saying why not."""
    question = str((raw or {}).get("question", "")).strip()
    if not question:
        return "error: question is required — say what you are asking"

    kind = str((raw or {}).get("kind", "")).strip().lower()
    if not kind:
        kind = "many" if (raw or {}).get("multi") else "one"
    if kind not in KINDS:
        return (
            f"error: kind must be one of {', '.join(KINDS)} — "
            f"'one' to pick a single answer, 'many' to tick several, "
            f"'text' for a box to write in. You sent {kind!r}."
        )

    given = (raw or {}).get("options") or []
    if kind == "text":
        if given:
            return (
                "error: a 'text' question takes no options — it is a box to "
                "write in. If the answers are worth naming, use 'one' or "
                "'many' instead; free text is always available anyway."
            )
        return Question(
            question=question,
            options=[],
            header=str((raw or {}).get("header", "")).strip()[:24],
            kind="text",
        )

    if not isinstance(given, list):
        return "error: options must be an array of {label, description}"

    options = [o for o in (_as_option(r) for r in given) if o is not None]
    if len(options) < 2:
        return (
            "error: give at least 2 options. With one there is nothing to "
            "choose; if you only need confirmation, ask in plain text instead."
        )
    if len(options) > MAX_OPTIONS:
        return (
            f"error: at most {MAX_OPTIONS} options, you gave {len(options)}. "
            f"Free text is always available, so the list is for the answers "
            f"worth naming."
        )
    seen = {o.label.lower() for o in options}
    if len(seen) != len(options):
        return "error: two options share a label — they cannot be told apart"
    if OTHER.lower() in seen:
        return f"error: {OTHER!r} is added automatically — do not include it"
    if sum(1 for o in options if o.suggested) > 1:
        return (
            "error: only one option may be 'suggested' — it is the one you "
            "would pick, not the ones you would accept"
        )

    return Question(
        question=question,
        options=options,
        header=str((raw or {}).get("header", "")).strip()[:24],
        kind=kind,
    )


def format_answer(q: Question, chosen: list[str], notes: str) -> str:
    """What goes back to the model."""
    picked = [c for c in (chosen or []) if str(c).strip()]
    note = str(notes or "").strip()
    # Tagged, but only this line. What follows is the user's own answer and
    # must not be dressed as the program speaking.
    asked = f"the user was asked: {q.question}"
    if picked:
        asked += "\nThey chose: " + provenance.defang("; ".join(picked))
    if not picked and not note:
        asked += (
            " They gave no answer. Do not treat that as agreement — say "
            "what you were about to do and wait, or proceed on the "
            "assumption you state plainly."
        )
    parts = [provenance.harness(asked)]
    if note:
        kind = "answer" if q.kind == "text" else "added"
        parts.append(provenance.user_message(note, kind=kind))
    return "\n".join(parts)


def normalise_all(raw: dict) -> list[Question] | str:
    """One question or several, or a sentence saying why not."""
    given = (raw or {}).get("questions")
    if not isinstance(given, list):
        one = normalise(raw)
        return one if isinstance(one, str) else [one]
    if not given:
        return (
            "error: questions is empty — send the questions you want "
            "answered, or use `question` for a single one"
        )
    if len(given) > MAX_QUESTIONS:
        return (
            f"error: at most {MAX_QUESTIONS} questions, you sent "
            f"{len(given)}. Ask the ones the work actually turns on."
        )
    out: list[Question] = []
    for i, item in enumerate(given, 1):
        if not isinstance(item, dict):
            return f"error: question {i} is not an object"
        one = normalise(item)
        if isinstance(one, str):
            return one.replace("error: ", f"error: question {i}: ", 1)
        out.append(one)
    return out


def format_answers(
    questions: list[Question], answers: list[tuple[list[str], str]]
) -> str:
    """Every question and what came back for it."""
    parts = []
    for i, q in enumerate(questions):
        chosen, notes = answers[i] if i < len(answers) else ([], "")
        parts.append(format_answer(q, chosen, notes))
    return "\n\n".join(parts)


# "ask me questions", "question me", "can you ask a few things first".
_INVITED = re.compile(
    r"\b(?:ask|asking)\b[^.?!]{0,40}\b(?:questions?|me)\b"
    r"|\bquestion me\b",
    re.I,
)
# "don't ask", "no questions". Checked first, because the phrase that refuses
# this is built out of the same words that request it.
_NOT_INVITED = re.compile(
    r"\b(?:no|not|don'?t|dont|stop|without|never)\b[^.?!]{0,20}"
    r"\b(?:ask|asking|questions?)\b",
    re.I,
)


def wants_questions(text: str) -> bool:
    """Did the user ask to be asked?"""
    said = str(text or "")
    if _NOT_INVITED.search(said):
        return False
    return bool(_INVITED.search(said))


def ask_note() -> str:
    """What rides on a turn the user asked to be questioned on."""
    return provenance.system_note(
        "[System: they asked to be asked. Look first — read the code, "
        "run the thing, render it — then ask about what you found, with "
        "ask_user rather than prose. A question the files answer is one a "
        "look settles. Include what the sweep turned up that they did not "
        "name; settle the rest yourself.]",
        kind="ask",
    )
