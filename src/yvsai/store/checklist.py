"""A goal's `checks`, as a list of lines that each say who can check them."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Who settles each kind. The order is the order they are checked in and shown
# in: cheap reads first, the network next, commands last.
HARNESS = ("file", "absent", "lines", "url", "run")
PERSON = ("review", "you")
KINDS = HARNESS + PERSON

_LINE = re.compile(r"^\s*([a-z]+)\s*:\s*(.*\S)?\s*$")
_LINES_ARG = re.compile(r"^(\S+|\"[^\"]+\"|'[^']+')\s*(>=|<=|=|>|<)?\s*(\d+)$")


@dataclass(frozen=True)
class Item:
    kind: str
    text: str

    def line(self) -> str:
        return f"{self.kind}: {self.text}"

    @property
    def harness(self) -> bool:
        return self.kind in HARNESS


def who(kind: str) -> str:
    """Who settles this kind, in a few words."""
    return {
        "run": "the harness runs it",
        "file": "the harness reads it",
        "absent": "the harness reads it",
        "lines": "the harness counts them",
        "url": "the harness fetches it",
        "review": "the user judges it",
        "you": "the user does it",
    }.get(kind, "")


def has_kinds(checks: str) -> bool:
    """Was this written with kinds, or is it free text from before them?"""
    for raw in str(checks or "").splitlines():
        m = _LINE.match(raw)
        if m and m.group(1) in KINDS:
            return True
    return False


def parse(checks: str) -> list[Item]:
    """The items, in the order written."""
    text = str(checks or "")
    if not text.strip():
        return []
    if not has_kinds(text):
        return _legacy(text)
    out: list[Item] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        m = _LINE.match(raw)
        if m and m.group(1) in KINDS and m.group(2):
            out.append(Item(m.group(1), m.group(2).strip()))
        elif out and not m:
            # A continuation of the line above
            last = out[-1]
            out[-1] = Item(last.kind, f"{last.text}\n{raw.strip()}")
        else:
            out.append(Item("review", raw.strip()))
    return out


def _legacy(text: str) -> list[Item]:
    """Free text from before the kinds, read as well as it can be."""
    from yvsai.store import verification

    out: list[Item] = []
    for entry in verification.named_checks(text):
        held = ""
        for piece in _split_semicolons(entry):
            if not verification._looks_runnable(piece):
                out.append(Item("review", piece))
                continue
            if not verification.real_steps(piece):
                held = f"{held} && {piece}" if held else piece
                continue
            out.append(Item("run", f"{held} && {piece}" if held else piece))
            held = ""
    return out


def _split_semicolons(entry: str) -> list[str]:
    from yvsai.store import verification

    masked = verification._mask_quotes(entry)
    out, start = [], 0
    for i, c in enumerate(masked):
        if c == ";":
            out.append(entry[start:i])
            start = i + 1
    out.append(entry[start:])
    return [p.strip() for p in out if p.strip()]


# Programs a pipe feeds only to SHOW output. A check judged by its own exit
# code loses nothing when they go.
_DISPLAY = frozenset({"tail", "head", "less", "more", "cat", "tee"})


def read(checks: str) -> tuple[str, list[str]]:
    """The checklist as it will be stored, and a sentence for each thing the
    reading changed, so it can be said back."""
    text = str(checks or "").strip()
    if text and not has_kinds(text):
        text = canonical(parse(text))
    notes: list[str] = []
    lines: list[str] = []
    for raw in text.splitlines():
        m = _LINE.match(raw)
        if m and m.group(1) == "run" and m.group(2):
            bare, gone = undisplay(m.group(2))
            if gone:
                notes.append(
                    f"`{m.group(2).strip()}` is judged as `{bare}` — the "
                    f"harness reads its exit code, so "
                    f"`| {' | '.join(gone)}` was dropped"
                )
                raw = f"run: {bare}"
        lines.append(raw)
    return "\n".join(lines), notes


def undisplay(cmd: str) -> tuple[str, list[str]]:
    """`cmd` without the pagers piped on at its end, and what went."""
    import shlex

    from yvsai.store import verification

    gone: list[str] = []
    text = cmd.strip()
    while True:
        masked = verification._mask_quotes(text)
        i = masked.rfind("|")
        if (
            i <= 0
            or masked[i - 1] in "|>"
            or masked[i + 1 : i + 2] in ("|", "&")
        ):
            break
        tail = text[i + 1 :].strip()
        if any(
            op in verification._mask_quotes(tail) for op in (";", "&", "|")
        ):
            break
        try:
            prog = shlex.split(tail)[0] if tail else ""
        except ValueError:
            break
        if prog not in _DISPLAY:
            break
        gone.insert(0, tail)
        text = text[:i].rstrip()
    return text, gone


def canonical(items: list[Item]) -> str:
    return "\n".join(i.line() for i in items)


def problems(checks: str) -> list[str]:
    """Why each bad line would not work, one sentence each; [] when the
    checklist is fine."""
    out: list[str] = []
    text = str(checks or "")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return out
    from yvsai.store import verification

    for n, raw in enumerate(lines, 1):
        m = _LINE.match(raw)
        where = f"line {n} ({raw.strip()[:60]!r})"
        if not m or m.group(1) not in KINDS:
            out.append(
                f"{where} does not start with a kind — one of "
                f"{', '.join(k + ':' for k in KINDS)}"
            )
            continue
        kind, body = m.group(1), (m.group(2) or "").strip()
        if not body:
            out.append(f"{where} says nothing after `{kind}:`")
            continue
        if kind == "run":
            if not verification._looks_runnable(body):
                out.append(
                    f"{where} reads as a sentence, not a command — the "
                    f"harness will run it in a shell. If it is a judgement "
                    f"write `review:`, if only the user can do it `you:`"
                )
            elif not verification.real_steps(body):
                out.append(
                    f"{where} only sets up (`cd`, `source`, `export`) and "
                    f"checks nothing"
                )
            else:
                for why in verification.unproved(body):
                    out.append(
                        f"{where}: {why}. A check is judged by its exit "
                        f"code — name the command alone, without the pipe "
                        f"or what follows it"
                    )
        elif kind in ("file", "absent"):
            path, _, needle = split_contains(body)
            if not path:
                out.append(f"{where} names no path")
            elif _ and not needle:
                out.append(f"{where} says `contains` and then nothing")
        elif kind == "lines":
            if not _LINES_ARG.match(body):
                out.append(
                    f"{where} should be a path and a count, like "
                    f"`lines: data.csv >= 30`"
                )
        elif kind == "url":
            url = body.split()[0]
            if not re.match(r"https?://\S+$", url):
                out.append(f"{where} is not an http(s) address")
            rest = body[len(url) :].strip()
            if rest and not re.match(r"contains\s+\S", rest):
                out.append(
                    f"{where}: after the address only `contains <text>` "
                    f"is understood"
                )
    return out


def split_contains(body: str) -> tuple[str, bool, str]:
    """`path contains text` → (path, True, text); `path` → (path, False, "")."""
    body = body.strip()
    if body[:1] in "\"'":
        q = body[0]
        end = body.find(q, 1)
        if end < 0:
            return body.strip("\"'"), False, ""
        path, rest = body[1:end], body[end + 1 :].strip()
    else:
        path, _, rest = body.partition(" ")
        rest = rest.strip()
    if not rest:
        return path, False, ""
    word, _, needle = rest.partition(" ")
    if word != "contains":
        # Not understood as a contains-check: the whole thing is the
        # path.
        return body, False, ""
    return path, True, unquote(needle.strip())


def unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        return text[1:-1]
    return text


def lines_arg(body: str) -> tuple[str, str, int] | None:
    """`data.csv >= 30` → ("data.csv", ">=", 30); a bare count means `=`."""
    m = _LINES_ARG.match(body.strip())
    if not m:
        return None
    return unquote(m.group(1)), m.group(2) or "=", int(m.group(3))
