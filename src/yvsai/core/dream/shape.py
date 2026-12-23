"""What the memory pass writes: item types, their fields, and the sections of
the page each becomes.
"""

from __future__ import annotations

import re

TYPES = (
    "decision",
    "lesson",
    "preference",
    "about_you",
    "fact",
    "project",
    "open",
)

# What the reader writes for each type: (field, what it holds). The brief
# prints these; the parser keeps exactly these.
FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "decision": (
        ("what", "what was decided"),
        ("why", "why, with the reason given"),
        ("rejected", "the options turned down, and why"),
        (
            "decided_by",
            "who decided: the person, or the assistant with their agreement",
        ),
    ),
    "lesson": (
        ("happened", "what happened, in order"),
        ("cause", "the cause, as found"),
        ("cost", "what it cost: time, attempts, a wrong turn"),
        ("next_time", "what to do next time, or keep doing"),
    ),
    "preference": (
        ("rule", "the rule, in the person's own words"),
        ("meaning", "what it means in practice"),
        ("applies", "when it applies"),
        ("exceptions", "when it does not"),
    ),
    "about_you": (
        ("about", "who they are, their setup, their situation"),
        ("meaning", "what it means for how to work with them"),
        ("applies", "when it matters"),
    ),
    "fact": (
        ("what", "the exact command, path, version, value or address"),
        ("source_detail", "where it came from"),
        ("checked", "when and how it was checked"),
    ),
    "project": (
        ("what", "how it is set up, or where it is going"),
        ("why_known", "how that is known"),
        ("apply", "how to use it"),
        ("as_of", "the date it was true on"),
    ),
    "open": (
        ("what", "what is unfinished"),
        ("as_of", "the date"),
        ("next", "the next step"),
        ("blocker", "what blocks it, if anything"),
    ),
}

# The page kind recall weighs, and which store holds it. A page about the user
# reaches every project; everything else stays in its own.
KIND = {
    "decision": "project",
    "lesson": "project",
    "preference": "feedback",
    "about_you": "user",
    "fact": "reference",
    "project": "project",
    "open": "project",
}
ABOUT = {
    t: ("person" if KIND[t] in ("feedback", "user") else "project")
    for t in TYPES
}

_WHAT = ("What", "Why we know", "How to apply", "History")
SECTIONS: dict[str, tuple[str, ...]] = {
    "decision": ("Decision", "Why", "Rejected", "History"),
    "lesson": ("What happened", "Cause", "Cost", "Next time", "History"),
    "preference": ("Rule", "What it means", "When it applies", "History"),
    "about_you": ("About", "What it means", "When it applies", "History"),
    "fact": _WHAT,
    "project": _WHAT,
    "open": _WHAT,
}

STATUSES = ("verified", "assumed")


def type_of_kind(kind: str) -> str:
    """The type a page of an older kind is drawn as."""
    return {
        "feedback": "preference",
        "user": "about_you",
        "reference": "fact",
    }.get(str(kind or ""), "project")


def confidence(value) -> float | None:
    """0.1 to 1.0 in steps of 0.1, or None for anything that is not a number."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return round(min(1.0, max(0.1, v)), 1)


_SECTION = re.compile(r"^## (.+?)\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _plain(text: str) -> str:
    """Section text with no line able to open a section, and nothing else
    changed."""
    out = []
    fenced = False
    for line in str(text or "").strip().splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        elif line.startswith("## "):
            line = " " + line if fenced else f"**{line[3:].strip()}**"
        out.append(line)
    if fenced:
        out.append("```")
    return "\n".join(out).strip()


def _line(text: str) -> str:
    s = " ".join(str(text or "").split())
    return s[2:].strip() if s.startswith("- ") else s


LEAD = "Useful when: "


def canon(t: str, name: str) -> str:
    """A heading as the type's shape spells it, matched however the model cased
    or spaced it; any other heading kept, on one line."""
    flat = " ".join(str(name or "").split())
    for known in SECTIONS.get(t, _WHAT):
        if known.lower() == flat.lower():
            return known
    return flat


def preamble(body: str) -> str:
    """Everything above the first section: the headline, the "Useful when"
    line, and on a page `memory_write` wrote, whatever else it put there."""
    out = []
    for line in str(body or "").splitlines():
        if _SECTION.match(line):
            break
        out.append(line)
    return "\n".join(out).strip()


def _keep(body: str, rendered: str) -> str:
    """A re-rendered body under the old one's preamble, verbatim."""
    pre = preamble(body)
    return f"{pre}\n\n{rendered}" if pre and rendered else pre or rendered


def lead(body: str) -> str:
    """The page's "Useful when" line, or empty."""
    for line in str(body or "").splitlines():
        if _SECTION.match(line):
            return ""
        if line.startswith(LEAD):
            return line[len(LEAD) :].strip()
    return ""


def render(
    t: str, sections: dict, history: list, lead: str = "", head: str = ""
) -> str:
    """A page body: its headline, its "Useful when" line, the type's sections
    in order, any others after them, History last as dated lines."""
    order = [s for s in SECTIONS.get(t, _WHAT) if s != "History"]
    names = order + [
        str(s) for s in sections if s not in order and str(s) != "History"
    ]
    parts = []
    for name in names:
        text = _plain(sections.get(name, ""))
        if text:
            parts.append(f"## {name}\n{text}")
    lines = [ln for ln in (_line(h) for h in history or []) if ln]
    if lines:
        parts.append("## History\n" + "\n".join(f"- {ln}" for ln in lines))
    first = _line(lead)
    if first:
        parts.insert(0, LEAD + first)
    title = _line(head).lstrip("#").strip()
    if title:
        parts.insert(0, title if not first else f"{title}\n{parts.pop(0)}")
    return "\n\n".join(parts)


def sections(body: str) -> tuple[list[str], dict[str, str], list[str]]:
    """(the section names in order, each one's text, History's lines)."""
    names: list[str] = []
    text: dict[str, list[str]] = {}
    current = None
    for line in str(body or "").splitlines():
        m = _SECTION.match(line)
        if m:
            current = m.group(1)
            if current not in text:
                names.append(current)
                text[current] = []
            continue
        if current is not None:
            text[current].append(line)
    joined = {k: "\n".join(v).strip() for k, v in text.items()}
    history = [
        ln
        for ln in (_line(x) for x in joined.get("History", "").splitlines())
        if ln
    ]
    return names, joined, history


def legacy(body: str) -> bool:
    """A page from before the shapes: no section heading at all."""
    return not sections(body)[0]


def grown(old_body: str, history: list) -> list[str]:
    """History only grows, whatever a rewrite sends."""
    have = sections(old_body)[2] if old_body else []
    out = list(have)
    for h in history or []:
        ln = _line(h)
        if ln and ln not in out:
            out.append(ln)
    return out


def with_section(body: str, t: str, name: str, text: str) -> str:
    """The body with one section replaced, or added where the type's shape puts
    it."""
    names, have, history = sections(body)
    have = {k: v for k, v in have.items() if k != "History"}
    have[name] = text
    order = [s for s in SECTIONS.get(t, _WHAT) if s != "History"]
    known = [s for s in order if s in have]
    rest = [
        s for s in names if s in have and s not in order and s != "History"
    ]
    if name not in known and name not in rest:
        rest.append(name)
    return _keep(body, render(t, {k: have[k] for k in known + rest}, history))


def with_history(body: str, t: str, line: str) -> str:
    names, have, history = sections(body)
    have = {k: v for k, v in have.items() if k != "History"}
    order = [s for s in SECTIONS.get(t, _WHAT) if s != "History"]
    keep = [s for s in order if s in have] + [
        s for s in names if s in have and s not in order
    ]
    return _keep(
        body, render(t, {k: have[k] for k in keep}, grown(body, [line]))
    )
