"""A server's question for the user: read, put on the card, answered."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from collections.abc import Callable

from yvsai.core.ask import MAX_LABEL, MAX_OPTIONS, Option, Question

# One card a question; a form past this is somebody else's form, and a card of
# eight tabs gets skimmed
MAX_FIELDS = 6
# How often an answer that does not fit is put back on the card.
MAX_ASKS = 3
MAX_ROUNDS = 4
# The server's message, flattened and cut: it is a stranger's text on the one
# card the user reads before saying yes.
MESSAGE_CHARS = 1500
ARGS_CHARS = 2000
ARG_CHARS = 1000
# How long the card waits, the question card's own.
CARD_WAIT = 600.0

DECLINE = "Decline"
ALLOW = "Allow"
SEND = "Send"
YES, NO = "Yes", "No"

KINDS = ("string", "number", "integer", "boolean", "choice", "choices")


@dataclass
class Field:
    key: str
    title: str
    description: str = ""
    kind: str = "string"
    # (value, label) for a choice; the label is what the card shows.
    choices: list[tuple[str, str]] = field(default_factory=list)
    default: Any = None
    required: bool = False
    rules: dict = field(default_factory=dict)


@dataclass
class Form:
    message: str
    fields: list[Field] = field(default_factory=list)


@dataclass
class Answer:
    """What came of asking: the ElicitResult to send, or a sentence for the
    model in its place (`refusal`), and the outcome in a word for the trace."""

    response: dict | None
    refusal: str = ""
    outcome: str = ""


# Text ----------------------------------------------------------------------

_ESC = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-9;?<=>]*[ -/]*[@-~]|\x1b."
)


def plain(text: Any, limit: int) -> str:
    """`text` as one printable line of at most `limit` characters."""
    s = _ESC.sub("", str(text if text is not None else ""))
    s = "".join(
        " " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c
        for c in s
        if unicodedata.category(c) not in ("Cf", "Co", "Cs", "Cn")
    )
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _arg_line(args: dict) -> str:
    """The call's arguments in a line: `threadId: 1a22, n: 3`."""
    parts = []
    for k, v in (args or {}).items():
        if isinstance(v, (dict, list)):
            v = json.dumps(v, default=str, sort_keys=True)
        parts.append(f"{plain(k, 40)}: {plain(v, ARG_CHARS)}")
    return plain(", ".join(parts), ARGS_CHARS)


# Reading -------------------------------------------------------------------


def _choice_list(spec: dict) -> list[tuple[str, str]] | None:
    """A field's choices as (value, label), from `enum` or a list of `{const,
    title}`; None where it names none."""
    if isinstance(spec.get("enum"), list):
        return [(str(v), str(v)) for v in spec["enum"]]
    for key in ("oneOf", "anyOf"):
        items = spec.get(key)
        if isinstance(items, list) and items:
            out = []
            for it in items:
                if not isinstance(it, dict) or "const" not in it:
                    return None
                out.append(
                    (str(it["const"]), str(it.get("title") or it["const"]))
                )
            return out
    return None


def _field(key: str, spec: Any, required: bool) -> Field | str:
    if not isinstance(spec, dict):
        return f"field {key!r} has no schema"
    title = plain(spec.get("title") or key, 60)
    desc = plain(spec.get("description") or "", 200)
    kind = spec.get("type")
    rules = {
        k: spec[k]
        for k in (
            "minimum",
            "maximum",
            "minLength",
            "maxLength",
            "format",
            "minItems",
            "maxItems",
        )
        if k in spec
    }
    f = Field(key, title, desc, required=required, rules=rules)
    f.default = spec.get("default")
    if kind == "array":
        items = spec.get("items")
        choices = _choice_list(items) if isinstance(items, dict) else None
        if not choices:
            return f"field {key!r} is a list that is not a choice"
        f.kind, f.choices = "choices", choices
        return f
    choices = _choice_list(spec)
    if choices is not None:
        if kind not in (None, "string"):
            return f"field {key!r} is a choice of {kind}"
        f.kind, f.choices = "choice", choices
        return f
    if kind in ("string", "number", "integer", "boolean"):
        f.kind = kind
        return f
    return f"field {key!r} is of type {kind!r}"


def read(params: Any) -> Form | str:
    """A form, or why it cannot be put to anybody."""
    if not isinstance(params, dict):
        return "the question has no parameters"
    mode = params.get("mode") or "form"
    if mode != "form":
        return f"it asked in {plain(mode, 20)!r} mode, which this program does not offer"
    message = plain(params.get("message") or "", MESSAGE_CHARS)
    schema = params.get("requestedSchema")
    if schema is None:
        return Form(message)
    if not isinstance(schema, dict):
        return "its form is not an object"
    props = schema.get("properties") or {}
    if not isinstance(props, dict):
        return "its form's fields are not an object"
    if len(props) > MAX_FIELDS:
        return f"its form has {len(props)} fields, more than {MAX_FIELDS}"
    required = set(schema.get("required") or [])
    fields = []
    for key, spec in props.items():
        f = _field(str(key), spec, key in required)
        if isinstance(f, str):
            return f
        fields.append(f)
    return Form(message, fields)


def shape(params: Any) -> dict:
    """What the trace keeps of a question: its mode and each field's name and
    type."""
    if not isinstance(params, dict):
        return {}
    schema = params.get("requestedSchema")
    props = schema.get("properties") if isinstance(schema, dict) else None
    fields = {}
    if isinstance(props, dict):
        for k, spec in list(props.items())[:20]:
            t = spec.get("type") if isinstance(spec, dict) else None
            fields[plain(k, 40)] = plain(t, 20) if t else "?"
    return {
        "mode": plain(params.get("mode") or "form", 20),
        "schema": schema is not None,
        "fields": fields,
    }


# The card ------------------------------------------------------------------


def _hint(f: Field) -> str:
    r = f.rules
    bits = []
    if f.kind in ("number", "integer"):
        what = "a whole number" if f.kind == "integer" else "a number"
        if "minimum" in r and "maximum" in r:
            what += f" from {r['minimum']} to {r['maximum']}"
        elif "minimum" in r:
            what += f", at least {r['minimum']}"
        elif "maximum" in r:
            what += f", at most {r['maximum']}"
        bits.append(what)
    elif f.kind == "string":
        fmt = r.get("format")
        if fmt:
            bits.append(
                {
                    "email": "an email address",
                    "uri": "an address with its scheme",
                    "date": "a date, YYYY-MM-DD",
                    "date-time": "a date and time, YYYY-MM-DDTHH:MM",
                }.get(fmt, "")
            )
    if f.kind in ("choice", "choices") and not _on_rows(f):
        names = ", ".join(label for _, label in f.choices)
        bits.append(
            ("one of: " if f.kind == "choice" else "any of, by commas: ")
            + plain(names, 300)
        )
    if (
        f.default is not None
        and f.kind not in ("boolean",)
        and not (f.kind in ("choice", "choices") and _on_rows(f))
    ):
        bits.append(f"Enter keeps {plain(f.default, 60)}")
    if f.required:
        bits.append("needed")
    return "; ".join(b for b in bits if b)


def _on_rows(f: Field) -> bool:
    """Whether a choice can be its card's rows: few enough, short enough and
    none the same."""
    labels = [label for _, label in f.choices]
    return (
        len(labels) <= MAX_OPTIONS
        and all(0 < len(x) <= MAX_LABEL for x in labels)
        and len({x.lower() for x in labels}) == len(labels)
        and all(x.lower() not in ("other",) for x in labels)
    )


def questions(
    form: Form, server: str, tool: str, args: dict, problem: str = ""
) -> list[Question]:
    """The card: the server's question first, with the call it is about in the
    program's words, then one tab a field."""
    who = plain(server, 40)
    what = plain(tool, 60)
    line = _arg_line(args)
    lead = f"Not sent yet: {problem}. " if problem else ""
    # The server's words first, the call's arguments after: the card cuts a
    # question at four rows, and what it asks is what has to survive the
    # cut.
    head = f"{who} asks you before {what} runs"
    head += f': "{form.message}"' if form.message else "."
    # The line ends the sentence; a value that already ends one is not
    # given a second stop (`Called with body: Thanks..`).
    stop = "" if line.endswith((".", "?", "!", "…")) else "."
    call = f" Called with {line}{stop}" if line else ""
    if form.fields:
        ask = (
            f"{lead}{head}{call} Answer the next tabs; nothing goes to "
            f"{who} until you choose {SEND}."
        )
        yes = Option(SEND, f"send your answers to {who}")
    else:
        ask = f"{lead}{head}{call}"
        yes = Option(ALLOW, f"tell {who} yes, and {what} goes ahead")
    out = [
        Question(
            question=ask,
            header=who[:24],
            options=[
                Option(DECLINE, f"{who} is told no; nothing is sent"),
                yes,
            ],
        )
    ]
    for f in form.fields:
        hint = _hint(f)
        text = f.title + (f" — {f.description}" if f.description else "")
        text += f" ({hint})" if hint else ""
        if f.kind == "boolean":
            rows = [
                Option(YES, suggested=f.default is True),
                Option(NO, suggested=f.default is False),
            ]
            out.append(
                Question(
                    question=text,
                    header=f.title[:24],
                    options=rows if f.default is True else rows[::-1],
                )
            )
        elif f.kind in ("choice", "choices") and _on_rows(f):
            rows = [
                Option(
                    plain(label, MAX_LABEL),
                    suggested=_is_default(f, v),
                )
                for v, label in f.choices
            ]
            if f.kind == "choice":
                rows.sort(key=lambda o: not o.suggested)
            out.append(
                Question(
                    question=text,
                    header=f.title[:24],
                    kind="one" if f.kind == "choice" else "many",
                    options=rows,
                )
            )
        else:
            out.append(
                Question(question=text, header=f.title[:24], kind="text")
            )
    return out


def _is_default(f: Field, value: str) -> bool:
    d = f.default
    if isinstance(d, list):
        return value in [str(x) for x in d]
    return d is not None and str(d) == value


# The answer ----------------------------------------------------------------


def outcome(form: Form, answers: list) -> tuple[str, Any]:
    """`("accept", content)`, `("decline", None)`, `("unanswered", None)` or
    `("unfit", why)`, from the card's (chosen labels, typed note) a question.
    """
    chosen, note = answers[0] if answers else ([], "")
    chosen = [c for c in (chosen or []) if str(c).strip()]
    note = str(note or "").strip()
    yes = SEND if form.fields else ALLOW
    if not chosen and not note:
        return "unanswered", None
    if chosen != [yes] or note:
        return "decline", None
    content: dict = {}
    for i, f in enumerate(form.fields, 1):
        got, typed = answers[i] if i < len(answers) else ([], "")
        value = _value(
            f,
            [c for c in got or [] if str(c).strip()],
            str(typed or "").strip(),
        )
        if isinstance(value, _Unfit):
            return "unfit", f"{f.title}: {value.why}"
        if value is not _OMIT:
            content[f.key] = value
    return "accept", content


class _Unfit:
    def __init__(self, why: str):
        self.why = why


_OMIT = object()


def _value(f: Field, chosen: list[str], typed: str):
    if f.kind == "boolean":
        if chosen in ([YES], [NO]) and not typed:
            return chosen == [YES]
        word = typed.lower()
        if not chosen and word in ("yes", "true", "y"):
            return True
        if not chosen and word in ("no", "false", "n"):
            return False
        if not chosen and not typed:
            return _blank(f)
        return _Unfit("choose Yes or No")
    if f.kind in ("choice", "choices"):
        return _choice_value(f, chosen, typed)
    if chosen:
        return _Unfit("write the answer in")
    if not typed:
        return _blank(f)
    return _typed_value(f, typed)


def _blank(f: Field):
    if f.default is not None:
        return f.default
    if f.required:
        return _Unfit("it is needed")
    return _OMIT


def _choice_value(f: Field, chosen: list[str], typed: str):
    by_label = {plain(label, MAX_LABEL).lower(): v for v, label in f.choices}
    by_value = {v.lower(): v for v, _ in f.choices}
    if chosen and typed:
        return _Unfit("choose, or write in, not both")
    if chosen:
        picked = [by_label.get(c.lower()) for c in chosen]
    elif typed:
        words = (
            [w.strip() for w in typed.split(",")]
            if f.kind == "choices"
            else [typed]
        )
        picked = [
            by_value.get(w.lower()) or by_label.get(w.lower())
            for w in words
            if w
        ]
    else:
        return _blank(f)
    if not picked or any(p is None for p in picked):
        return _Unfit("that is not one of the choices")
    if f.kind == "choice":
        if len(picked) != 1:
            return _Unfit("choose one")
        return picked[0]
    lo, hi = f.rules.get("minItems"), f.rules.get("maxItems")
    if isinstance(lo, int) and len(picked) < lo:
        return _Unfit(f"choose at least {lo}")
    if isinstance(hi, int) and len(picked) > hi:
        return _Unfit(f"choose at most {hi}")
    return picked


def _typed_value(f: Field, typed: str):
    r = f.rules
    if f.kind in ("number", "integer"):
        try:
            n: Any = int(typed) if f.kind == "integer" else float(typed)
        except ValueError:
            return _Unfit(
                "a whole number is needed"
                if f.kind == "integer"
                else "a number is needed"
            )
        if f.kind == "number" and n == int(n) and "." not in typed:
            n = int(n)
        if isinstance(r.get("minimum"), (int, float)) and n < r["minimum"]:
            return _Unfit(f"at least {r['minimum']}")
        if isinstance(r.get("maximum"), (int, float)) and n > r["maximum"]:
            return _Unfit(f"at most {r['maximum']}")
        return n
    lo, hi = r.get("minLength"), r.get("maxLength")
    if isinstance(lo, int) and len(typed) < lo:
        return _Unfit(f"at least {lo} characters")
    if isinstance(hi, int) and len(typed) > hi:
        return _Unfit(f"at most {hi} characters")
    fmt = r.get("format")
    if fmt == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", typed):
        return _Unfit("an email address is needed")
    if fmt == "uri" and not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", typed):
        return _Unfit("an address with its scheme is needed")
    if fmt == "date":
        try:
            date.fromisoformat(typed)
        except ValueError:
            return _Unfit("a date, YYYY-MM-DD, is needed")
    if fmt == "date-time":
        try:
            datetime.fromisoformat(typed)
        except ValueError:
            return _Unfit("a date and time is needed")
    return typed


# Asking --------------------------------------------------------------------


def _hook(event: str, fields: dict) -> Answer | None:
    """A plugin's Elicitation or ElicitationResult hooks: the Answer that
    refuses, where one declined, cancelled or blocked, else None."""
    try:
        from yvsai.core import plugin_hooks
        from yvsai.core import trace as _trace

        out = plugin_hooks.elicitation(event, fields)
    except Exception:  # noqa: BLE001
        return None
    if out.action == "accept":
        _trace.event(
            "plugin_hook_ignored",
            plugin=out.by,
            hook_event=event,
            ignored=["accept"],
        )
    if out.refuse or out.stop or out.action in ("decline", "cancel"):
        return Answer(None, plugin_hooks.refusal(out, event), "hook_declined")
    return None


def ask(
    card: Callable[[list, float], list],
    server: str,
    tool: str,
    args: dict,
    params: Any,
) -> Answer:
    """Put the server's question to the user and say what came of it."""
    from yvsai.tools import permissions

    form = read(params)
    if isinstance(form, str):
        return Answer(
            None,
            f"error: {server} asked the user something this program cannot "
            f"put to them ({form}), so {tool} did not run.",
            "unreadable",
        )
    # A plugin's Elicitation hooks, before the card.
    hooked = _hook(
        "Elicitation",
        {
            "mcp_server_name": server,
            "message": form.message,
            "mode": "form",
            "requested_schema": (params or {}).get("requestedSchema") or {},
        },
    )
    if hooked is not None:
        return hooked
    problem = ""
    for _ in range(MAX_ASKS):
        answers = card(questions(form, server, tool, args, problem), CARD_WAIT)
        word, got = outcome(form, list(answers or []))
        if word in ("accept", "decline"):
            hooked = _hook(
                "ElicitationResult",
                {
                    "mcp_server_name": server,
                    "action": word,
                    "content": got if word == "accept" else {},
                    "mode": "form",
                },
            )
            if hooked is not None and word == "accept":
                return hooked
        if word == "accept":
            return Answer({"action": "accept", "content": got}, "", word)
        if word == "decline":
            return Answer(None, permissions.DENIAL_MESSAGE, word)
        if word == "unanswered":
            return Answer(None, permissions.UNANSWERED_MESSAGE, word)
        problem = got
    return Answer(
        None,
        f"error: the user's answers did not fit what {server} asked for "
        f"({problem}), so {tool} did not run.",
        "unfit",
    )
