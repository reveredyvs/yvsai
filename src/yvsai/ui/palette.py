"""The command palette: a *view* over the composer, never an input owner."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

# Kept in step with CompletionsMenu's own ceiling in screen.py.
MAX_ROWS = 12


@dataclass(frozen=True, slots=True)
class Item:
    """One row."""

    value: str
    label: str = ""
    hint: str = ""
    choices: object = None  # Callable[[app], list[Item]] | None
    prompt: str = ""  # non-empty => this row wants free text
    group: str = ""  # the world group, for the unfiltered first screen
    # This row's bare form opens a panel, so Enter may submit it rather
    # than opening its second level. See Command.panel.
    panel: bool = False
    # What the list draws beside the row, where that is not `hint`.
    about: str = ""

    @property
    def text(self) -> str:
        return self.label or self.value

    def leads(self, spaced: bool) -> str:
        """Where Enter on this row goes next, as the palette's Enter decides it
        (`Screen`'s Enter)."""
        if not self.value or (self.panel and not spaced):
            return ""
        if self.choices:
            return "list"
        if self.prompt:
            return "words"
        return ""

    @property
    def said(self) -> str:
        """The row's words in the list: its sentence, else its hint
        capitalised, on one line."""
        text = self.about or " ".join(str(self.hint or "").split())
        return capital(text)


# The eight groups every command already declares, onto the six the design
# settled.
WORLD: dict[str, str] = {
    "session": "the record",
    "model": "the vessel",
    "config": "the vessel",
    "tools": "the instruments",
    "skills": "the instruments",
    "agents": "the seats",
    "memory": "the archive",
    "learning": "the archive",
    "wards": "the rites",
    "system": "the rites",
}

_ORDER = (
    "the record",
    "the vessel",
    "the instruments",
    "the seats",
    "the archive",
    "the rites",
)

# The groups after the commands: what a typed `/word` reaches that is not a
# command.
SKILLS = "skills"
WORKFLOWS = "workflows"


def heading(group: str) -> str:
    """A group as the list heads it: the world's name as `/help`'s dialog
    spells it, "The record" (`commands.system._world_heading`)."""
    return capital(group)


# Where a summary goes on to say how it is typed: a dash, a dot, a semicolon,
# an ", or" and a colon.
_SEPS = (" — ", " · ", "; ", ", or ", ": ")
_VALUE_LIST = re.compile(r"[\w-]+(\s*\|\s*[\w-]+)+")


def _usage(clause: str, sep: str) -> bool:
    """A clause that says how to type the command rather than what it does."""
    c = clause.strip()
    if c.startswith(("/", "[", "<", "--")):
        return True
    if _VALUE_LIST.fullmatch(c):
        return True
    return sep == " · " and bool(re.fullmatch(r"[\w-]+", c))


def _clauses(text: str) -> list[tuple[str, str]]:
    """`text` as (separator, clause) pairs, the first with no separator."""
    pat = "|".join(re.escape(s) for s in _SEPS)
    parts = re.split(f"({pat})", text)
    out = [("", parts[0])]
    for i in range(1, len(parts), 2):
        out.append((parts[i], parts[i + 1]))
    return out


# A hint's first word that is written in capitals in a sentence.
_ACRONYMS = {
    w: w.upper()
    for w in (
        "api",
        "mcp",
        "url",
        "gpu",
        "cpu",
        "json",
        "ssh",
        "http",
        "https",
        "gguf",
    )
}
_FIRST = re.compile(r"[^\s,;:—]+")
_WORD = re.compile(r"[a-z]+(-[a-z]+)*")


def capital(text: str) -> str:
    """The first letter a capital, as a description under a capitalised label
    reads: the summaries were written for the old hint column, lower case and
    open."""
    text = str(text or "")
    m = _FIRST.match(text)
    if not m:
        return text
    word = m.group(0)
    if word in _ACRONYMS:
        return _ACRONYMS[word] + text[m.end() :]
    if not _WORD.fullmatch(word) or text[m.end() :].startswith(" — "):
        return text
    return text[:1].upper() + text[1:]


def describe(cmd) -> str:
    """What the list says a command does: its summary as one sentence,
    capitalised and closed, without the verbs or the usage."""
    text = " ".join(str(getattr(cmd, "summary", "") or "").split())
    parts = _clauses(text)
    if parts[0][1].startswith("/") and len(parts) > 1 and parts[1][0] == " — ":
        # `/img <path>: attach an image…`: the form, then what it does.
        parts = [("", parts[1][1]), *parts[2:]]
    kept = [parts[0]]
    for sep, clause in parts[1:]:
        if _usage(clause, sep):
            break
        kept.append((sep, clause))
    said = "".join(s + c for s, c in kept).strip().rstrip(" ,;:—-")
    if not said:
        said = text
    said = capital(said)
    if said and said[-1] not in ".!?…":
        said += "."
    return said


def heading_at(rows, i: int, first: int) -> str:
    """The group heading drawn above row `i` when `first` is the top of the
    window: at a group's first row, and at the top for a group that began above
    it."""
    g = rows[i].group
    if not g:
        return ""
    if i == first or rows[i - 1].group != g:
        return g
    return ""


def name_and_args(item: Item) -> tuple[str, str]:
    text = item.text
    lead = f"/{item.value} "
    if item.value and text.startswith(lead) and text[len(lead) :].strip():
        return text[: len(lead) - 1], text[len(lead) :].strip()
    return text, ""


def world_of(group: str) -> str:
    """The world group for a declared one."""
    return WORLD.get(group, "the rites")


@dataclass
class Palette:
    """Derived state."""

    dismissed: bool = False
    index: int = 0
    # The first row in view.
    off: int = 0
    # How many rows each level holds unfiltered, by the text that asks for
    # that level (`/`, `/provider `)
    totals: dict = field(default_factory=dict, repr=False)
    _last_text: str = field(default="", repr=False)

    # -- visibility -------------------------------------------------------

    def open_for(self, text: str, multiline: bool = False) -> bool:
        """A single-line buffer that starts with `/`."""
        # Asked on every frame with the live text, so this is where an
        # edit is noticed.
        self._notice(text)
        if not text.startswith("/"):
            self.totals.clear()
        if multiline or self.dismissed:
            return False
        return text.startswith("/") and "\n" not in text

    def _notice(self, text: str) -> None:
        """A changed line revives a dismissed palette and resets the cursor."""
        if text != self._last_text:
            self._last_text = text
            self.dismissed = False
            self.index = 0
            self.off = 0

    def sync(self, text: str) -> None:
        """Called when the rows are resolved."""
        self._notice(text)

    # -- what the buffer means -------------------------------------------

    @staticmethod
    def parse(text: str) -> tuple[str, str, bool]:
        """`/skin amb` -> ("skin", "amb", True)."""
        body = text[1:] if text.startswith("/") else text
        if " " not in body:
            return body, "", False
        word, rest = body.split(" ", 1)
        return word, rest.lstrip(), True

    # -- filtering --------------------------------------------------------

    @classmethod
    def filter(cls, items: list[Item], query: str) -> list[Item]:
        """Prefix hits, then substring."""
        if not query:
            return list(items)
        q = query.lower()
        pref = [i for i in items if i.value.lower().startswith(q)]
        sub = [i for i in items if i not in pref and cls._hits(i, q)]
        return pref + sub

    @staticmethod
    def _hits(item: Item, q: str) -> bool:
        """Anywhere in the name, but only at a word start in the prose."""
        if q in item.value.lower():
            return True
        prose = f"{item.label} {item.hint}".lower()
        return any(w.startswith(q) for w in re.split(r"[^a-z0-9]+", prose))

    # -- movement ---------------------------------------------------------

    def move(self, delta: int, count: int) -> None:
        """Clamped, not wrapped."""
        if count <= 0:
            self.index = 0
            return
        self.index = max(0, min(count - 1, self.index + delta))

    # -- the line this produces -------------------------------------------

    @staticmethod
    def compose(command: str, value: str = "") -> str:
        """The exact string a user would have typed."""
        return f"/{command} {value}".rstrip()


def _skill_rows(taken: set[str]) -> list[Item]:
    try:
        from yvsai import commands as C
        from yvsai.store import skills

        ix = skills.index
        if not ix._stamp:
            ix.refresh()
        names = list(ix.skills.values())
    except Exception:  # noqa: BLE001
        return []

    def held(word: str) -> bool:
        return word in taken or C.get(word.lower()) is not None

    full = {s.name.lower() for s in names}
    shorts: dict[str, int] = {}
    for s in names:
        if ":" in s.name:
            k = s.name.split(":", 1)[1].lower()
            shorts[k] = shorts.get(k, 0) + 1
    out = []
    for s in names:
        label = s.name
        if not label or any(c.isspace() or c == "/" for c in label):
            continue  # nothing a command word can be
        short = label.split(":", 1)[1] if ":" in label else ""
        if (
            short
            and shorts.get(short.lower()) == 1
            and short.lower() not in full
            and not held(short)
        ):
            label = short
        if held(label):
            continue
        hint = getattr(s, "argument_hint", "") or ""
        out.append(
            Item(
                value=label,
                label=f"/{label} {hint}" if hint else f"/{label}",
                hint=getattr(s, "short", "") or "",
                panel=True,
                group=SKILLS,
            )
        )
    return out


def _workflow_rows(taken: set[str]) -> list[Item]:
    try:
        from yvsai import commands as C
        from yvsai.core import workflow_sources as ws

        ix = ws.index
        if not ix.built:
            ix.refresh()
        names = ix.typed_names()
        about = {e.name: e for e in ix.entries}
    except Exception:  # noqa: BLE001
        return []
    out = []
    for name, word in names:
        if not word or any(c.isspace() or c == "/" for c in word):
            continue
        low = word.lower()
        if low in taken or C.get(low) is not None:
            continue
        e = about.get(name)
        out.append(
            Item(
                value=word,
                label=f"/{word}",
                hint=(e.description if e is not None else "") or "a workflow",
                panel=True,
                group=WORKFLOWS,
            )
        )
    return out


def _skill_prompt(word: str) -> list[Item]:
    """`[Item(prompt=hint)]` for the skill a typed `/word` reaches where it has
    an `argument-hint`, else no opinion."""
    try:
        from yvsai.store import skills

        # The index as it stands, never refreshed on a keystroke: a
        # frame reads memory (`_skill_rows`' rule), and `typed` walks
        # the folder.
        ix = skills.index
        key = str(word or "").lower()
        found = [s for s in ix.skills.values() if s.name.lower() == key]
        if not found and ":" not in key:
            found = [
                s
                for s in ix.skills.values()
                if s.name.lower().split(":", 1)[-1] == key
            ]
        hint = found[0].argument_hint if len(found) == 1 else ""
    except Exception:  # noqa: BLE001
        return []
    return [Item("", prompt=hint)] if hint else []


def rows_for(app, text: str, lookup=None) -> list[Item]:
    """Buffer text in, rows out."""
    from yvsai import commands as C

    get = lookup or C.get
    word, arg, spaced = Palette.parse(text)

    if spaced:
        cmd = get(word)
        if cmd is None:
            # A skill typed by name, with an `argument-hint`: the
            # hint is the prompt, as a command's label is, and
            # Enter sends what is typed.
            return _skill_prompt(word)
        if cmd.choices is None:
            # A command that wants prose answers with its label
            # rather than an empty list.
            if not cmd.prompt:
                return []
            return [Item("", prompt=cmd.prompt, about=describe(cmd))]
        try:
            level2 = list(cmd.choices(app))
        except Exception:  # noqa: BLE001
            return []  # the composer is worse than one that is empty
        # The bare form's row (`command()` puts it first for an acting
        # command) carries the summary as its hint, usage and all
        level2 = [
            replace(it, about=describe(cmd))
            if isinstance(it, Item)
            and not it.value
            and it.label == f"/{cmd.name}"
            and not it.about
            else it
            for it in level2
        ]
        # Third level. A chosen second-level row can carry its own
        # value list (`/loop checker` opening the model picker).
        if " " in arg:
            sub, _, subarg = arg.partition(" ")
            for it in level2:
                if it.value == sub and it.choices:
                    try:
                        return Palette.filter(list(it.choices(app)), subarg)
                    except Exception:  # noqa: BLE001
                        return []
                if it.value == sub and it.prompt:
                    # A chosen row that wants free text:
                    # `/set temperature ` shows its label
                    # and Enter submits what is typed.
                    return [Item("", prompt=it.prompt)]
        return Palette.filter(level2, arg)

    rows = [
        Item(
            value=c.name,
            label=f"/{c.name}",
            # The filter reads the generated help, verbs and all;
            # the list draws one sentence of it.
            hint=c.help,
            about=describe(c),
            # Truthy marks a second level so Enter opens it instead
            # of running the command with no argument.
            choices=bool(c.choices),
            prompt=c.prompt,
            panel=c.view or getattr(c, "dialog", False),
            group=world_of(c.group),
        )
        for c in C.all_commands()
    ]
    skill_rows = _skill_rows({r.value for r in rows})
    flow_rows = _workflow_rows(
        {r.value for r in rows} | {r.value.lower() for r in skill_rows}
    )
    # Grouped, then alphabetical inside a group.
    rows.sort(key=lambda r: (_ORDER.index(r.group), r.value))
    return (
        Palette.filter(rows, word)
        + Palette.filter(skill_rows, word)
        + Palette.filter(flow_rows, word)
    )
