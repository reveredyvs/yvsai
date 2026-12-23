"""Slash commands: a registry instead of a 595-line if/elif chain."""

from __future__ import annotations

import difflib
from dataclasses import InitVar, dataclass, field
from collections.abc import Callable, Sequence

# ui/palette imports nothing from yvsai, so this is a leaf edge and belongs at
# module scope like any other.
from yvsai.ui.palette import Item


@dataclass
class Command:
    """A command, what it can be given, and what the dispatcher holds it to."""

    name: str
    summary: str = ""
    handler: Callable = None  # type: ignore[assignment]
    group: str = "general"
    aliases: tuple[str, ...] = ()
    # canonical verb -> one-line hint. Order is the order shown.
    verbs: dict[str, str] = field(default_factory=dict)
    # canonical verb -> other spellings the dispatcher folds into it.
    verb_aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Anything that is not a verb is the argument: `/goal ship it`.
    free: bool = False
    # Verbs that cannot be undone.
    confirm: frozenset = field(default_factory=frozenset)
    # The bare form is a view (a panel, a status), so Enter runs it rather
    # than opening the picker.
    view: bool = False
    # Verbs whose output is a listing.
    lists: frozenset = field(default_factory=frozenset)
    redraws: bool = False
    # Verbs that are tabs in this command's own panel, so the picker does
    # not offer them a second time. See compose_choices.
    tabs: tuple[str, ...] = ()
    # Safe to run while a turn is streaming: a view or a switch, never
    # something that edits the conversation or the server.
    live: bool = False
    # The verbs that are, where the whole command is not. `/security on` is
    # a switch and `/security review` is a model call that records and
    # wakes the model.
    live_verbs: frozenset = field(default_factory=frozenset)
    # Callable[[app], list[palette.Item]] -- resolved late, because the
    # interesting sets are discovered at runtime.
    choices: Callable | None = None
    # Non-empty means this command wants free text, and the palette shows a
    # label instead of a list it cannot populate.
    prompt: str = ""
    # The bare form is a DESTINATION, not a listing: Enter submits it, a
    # space still opens the picker. Kept beside `view`, which it implies.
    panel: bool = False
    # The bare form opens a dialog that holds the keyboard
    # (`ui/dialog.py`).
    dialog: bool = False
    switch: Callable[[str], bool] | None = None
    # Forms past the bare one that open the dialog too, asked of the
    # argument: `/set ctx` opens it on that row.
    dialog_on: Callable[[str], bool] | None = None
    # `Command(help=…)` still constructs one: the tests build commands by
    # hand and read `.help`, which is now the generated line.
    help: InitVar[str | None] = None

    def __post_init__(self, help: str | None) -> None:
        if isinstance(help, str) and not self.summary:
            self.summary = help

    @property
    def help(self) -> str:  # noqa: F811
        """The one line: the summary, then the verbs from the table."""
        if self.verbs:
            return f"{self.summary} · {' · '.join(self.verbs)}"
        return self.summary

    def verb_names(self) -> tuple[str, ...]:
        return tuple(self.verbs)

    def canonical(self, word: str) -> str | None:
        """The canonical spelling of a verb, or None when it is not one."""
        w = word.lower()
        if w in self.verbs:
            return w
        for canon, others in self.verb_aliases.items():
            if w in others:
                return canon
        return None

    def matches(self, word: str) -> bool:
        return word == self.name or word in self.aliases


_REGISTRY: dict[str, Command] = {}
_ORDER: list[str] = []


def _as_choices(choices):
    """One shape downstream, whichever shape was declared."""
    if choices is None or callable(choices):
        return choices
    fixed = [c if isinstance(c, Item) else Item(str(c)) for c in choices]
    return lambda _app: list(fixed)


def compose_choices(table: dict[str, str], custom, tabs: Sequence[str] = ()):
    """The picker: every declared verb, then whatever else is live."""
    skip = set(tabs)

    def picks(app):
        try:
            extra = list(custom(app)) if custom is not None else []
        except Exception:  # noqa: BLE001
            extra = []
        written = {getattr(i, "value", ""): i for i in extra}
        # The author's order, untouched, then the verbs they left out.
        missing = [
            Item(v, hint=h)
            for v, h in table.items()
            if v not in written and v not in skip
        ]
        return list(extra) + missing

    return picks


def command(
    name: str,
    help: str,
    *,
    group: str = "general",
    aliases: tuple[str, ...] = (),
    verbs: dict[str, str] | None = None,
    verb_aliases: dict[str, tuple[str, ...]] | None = None,
    free: bool = False,
    confirm: Sequence[str] = (),
    view: bool = False,
    # True for a command that is safe mid-turn whatever is typed after it;
    # a sequence of verbs for one where only those are.
    live: bool | Sequence[str] = False,
    lists: Sequence[str] = (),
    redraws: bool = False,
    # Verbs whose home is a tab in this command's own panel.
    tabs: Sequence[str] = (),
    choices: Callable | Sequence[str] | None = None,
    prompt: str = "",
    panel: bool = False,
    dialog: bool = False,
    switch: Callable[[str], bool] | None = None,
    dialog_on: Callable[[str], bool] | None = None,
):
    def deco(fn: Callable) -> Callable:
        table = dict(verbs or {})
        if table:
            fixed = compose_choices(table, _as_choices(choices), tabs)(None)
            if not (view or panel):
                # The bare form leads the picker.
                fixed.insert(0, Item("", label=f"/{name}", hint=help))
            lead = fixed[0] if not (view or panel) else None
            inner = compose_choices(table, _as_choices(choices), tabs)
            picks = (  # noqa: E731
                (lambda app: [lead] + inner(app)) if lead else inner
            )
        else:
            picks = _as_choices(choices)
        cmd = Command(
            name=name,
            summary=help,
            handler=fn,
            group=group,
            aliases=aliases,
            verbs=table,
            verb_aliases=dict(verb_aliases or {}),
            free=free,
            confirm=frozenset(confirm),
            view=view or panel,
            live=live is True,
            live_verbs=(
                frozenset() if isinstance(live, bool) else frozenset(live)
            ),
            lists=frozenset(lists),
            redraws=redraws,
            tabs=tuple(tabs),
            choices=picks,
            panel=panel,
            prompt=prompt,
            dialog=dialog,
            switch=switch,
            dialog_on=dialog_on,
        )
        _REGISTRY[name] = cmd
        _ORDER.append(name)
        for a in aliases:
            _REGISTRY[a] = cmd
        return fn

    return deco


# Sixteen rows. Six shows an eighth of a fifty-command list, which is a
# scrollbar with a list attached.
PANEL_ROWS = 16


def capture(fn, *a, **kw) -> list[str]:
    import io
    import re

    from yvsai.ui import render as R

    buf = io.StringIO()
    prev = R._sink
    R.set_sink(buf)
    err = ""
    try:
        fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        # Contained to its own view, and SAID rather than swallowed.
        err = f"  ✗ {type(e).__name__}: {e}"
    finally:
        R.set_sink(prev)
    out = [
        re.sub(r"\x1b\[[0-9;]*m", "", ln).rstrip()
        for ln in buf.getvalue().splitlines()
    ]
    return out + [err] if err else out


RECEIPT_ROWS = 2


def capture_raw(fn, *a, **kw) -> str:
    """Run something that PRINTS and collect exactly what it wrote, ANSI and
    all, so a short receipt can be replayed to the screen unchanged."""
    import io

    from yvsai.ui import render as R

    buf = io.StringIO()
    prev = R._sink
    R.set_sink(buf)
    try:
        fn(*a, **kw)
    finally:
        R.set_sink(prev)
    return buf.getvalue()


def run_listing(app, cmd: Command, arg: str) -> None:
    """Run a view's bare form or listing verb, and hold a listing in a panel."""
    import re

    from yvsai.ui import render as R

    screen = getattr(app, "screen", None)
    before = getattr(screen, "_aside", None)
    raw = capture_raw(cmd.handler, app, arg)
    opened = (
        screen is not None and getattr(screen, "_aside", None) is not before
    )
    lines = [
        re.sub(r"\x1b\[[0-9;]*m", "", ln).rstrip() for ln in raw.splitlines()
    ]
    while lines and not lines[-1]:
        lines.pop()
    if screen is None or opened or len(lines) <= RECEIPT_ROWS:
        # Replayed exactly as written, colour included, to wherever the
        # console is writing right now.
        if raw:
            if R._sink is not None:
                R._sink.write(raw)
            else:
                R.console().file.write(raw)
                R.console().file.flush()
        return
    verb = arg.split(maxsplit=1)[0] if arg else ""
    title = f"{cmd.name} {verb}".strip()
    show_panel(app, title, lines)


def show_panel(app, title: str, lines: list[str], rows: int = PANEL_ROWS):
    """Hold a listing over the session instead of writing it into it."""
    from yvsai.ui import render as R

    screen = getattr(app, "screen", None)
    if screen is None:
        R.console().print()
        for ln in lines:
            # Escaped. A help string is prose and prose contains
            # brackets.
            R.console().print(f"  [{app.t.muted}]{R.esc(ln)}[/]", no_wrap=True)
        return
    screen.show_aside(title, "\n".join(lines), rows=rows, wrap=False)


def submit(app, line: str, direct) -> None:
    """Run a panel pick the way a typed line runs."""
    screen = getattr(app, "screen", None)
    fn = getattr(screen, "on_submit", None) if screen is not None else None
    if callable(fn):
        fn(line)
        return
    direct()


def open_dialog(app, spec) -> bool:
    """Open a command's dialog (`ui/dialog.py`) on this app's screen."""
    if getattr(app, "_no_dialog", False):
        return False
    screen = getattr(app, "screen", None)
    dlg = getattr(screen, "dialog", None) if screen is not None else None
    if dlg is None:
        return False
    dlg.open(spec() if callable(spec) else spec)
    return True


def confirmed(app, what: str, why: str) -> bool:
    """Ask once before something that cannot be undone."""
    from yvsai.tools import permissions
    from yvsai.ui import render as R

    t = getattr(app, "t", None)
    screen = getattr(app, "screen", None)
    if screen is None:
        R.info("not done — no screen to ask on; run it in a terminal", t)
        return False
    choice = screen.ask_approval(what, why)
    if not permissions.approved(choice):
        R.info("not done", t)
        return False
    return True


def resolve(cmd: Command, arg: str) -> tuple[str | None, str, bool]:
    """(canonical verb or None, the argument to hand over, known)."""
    if not cmd.verbs or not arg:
        return None, arg, True
    first, _, rest = arg.partition(" ")
    canon = cmd.canonical(first)
    if canon is None:
        return None, arg, cmd.free
    rest = rest.strip()
    return canon, f"{canon} {rest}" if rest else canon, True


def suggest_verb(cmd: Command, word: str) -> str | None:
    """The verb somebody probably meant, or None."""
    if not cmd.verbs or not word:
        return None
    w = word.lower()
    pool = list(cmd.verbs) + [
        a for al in cmd.verb_aliases.values() for a in al
    ]

    # The SHORTEST prefix hit, not the first in table order. `/provider
    # mod` prefixes both `model` and `models`, and the table declares
    # `models` first.
    def shortest(hits):
        return min(hits, key=len) if hits else None

    hit = shortest([v for v in pool if v.startswith(w)])
    hit = hit or shortest([v for v in pool if w in v])
    if hit is None:
        close = difflib.get_close_matches(w, pool, n=1, cutoff=0.6)
        hit = close[0] if close else None
    return None if hit is None else (cmd.canonical(hit) or hit)


def unknown_verb(cmd: Command, typed: str) -> str:
    """What to say when the first word is not one of this command's verbs."""
    near = suggest_verb(cmd, typed)
    head = f"unknown: /{cmd.name} {typed}"
    if near:
        hint = cmd.verbs.get(near, "")
        said = f" — did you mean {near}?" + (f" {hint}." if hint else "")
        return f"{head}{said} All of them: {' · '.join(cmd.verb_names())}"
    return f"{head} — {' · '.join(cmd.verb_names())}"


def say_unknown_verb(cmd: Command, typed: str, t) -> None:
    """`unknown_verb`'s answer as one ✗ row: the near miss and what it does on
    the row, every verb behind it."""
    from yvsai.ui import fog, render

    near = suggest_verb(cmd, typed)
    names = cmd.verb_names()
    # The command is the tail, and with a near miss the line it means: a
    # narrow window crops the sentence first and the tail last.
    if near:
        hint = cmd.verbs.get(near, "")
        said = f"{typed}: not a verb — did you mean {near}?"
        said += f" {hint}." if hint else ""
        tail = f"/{cmd.name} {near}"
    else:
        said = f"{typed}: not a verb — {fog.names(names, show=3)}"
        tail = f"/{cmd.name}"
    render.result_row(
        "Verb",
        said,
        t,
        mark="✗",
        tail=tail,
        lines=[
            f"/{cmd.name} {v}" + (f" — {h}" if (h := cmd.verbs.get(v)) else "")
            for v in names
        ],
    )


def opens_dialog(text: str) -> bool:
    """Is this line the bare form of a command whose bare form opens a dialog?"""
    c = named(text)
    if c is None or not c.dialog:
        return False
    words = text.split(maxsplit=1)
    if len(words) == 1:
        return True
    try:
        return c.dialog_on is not None and bool(c.dialog_on(words[1]))
    except Exception:  # noqa: BLE001
        return False


def is_switch(text: str) -> bool:
    """Is this line a form whose whole output is a value change?"""
    c = named(text)
    if c is None or c.switch is None:
        return False
    arg = text[1:].split(maxsplit=1)
    try:
        return bool(c.switch(arg[1].strip() if len(arg) > 1 else ""))
    except Exception:  # noqa: BLE001
        return False


def runs_live(text: str) -> bool:
    """Does this typed line run beside a running turn rather than after it?"""
    c = named(text)
    if c is None:
        return False
    if c.live or opens_dialog(text):
        return True
    if not c.live_verbs:
        return False
    parts = text.split(maxsplit=1)
    canon, _arg, _known = resolve(
        c, parts[1].strip() if len(parts) > 1 else ""
    )
    return canon in c.live_verbs


def named(text: str) -> Command | None:
    """The command a typed line names, or None."""
    if not is_command(text):
        return None
    return get(text[1:].split(maxsplit=1)[0].lower())


def is_command(text: str) -> bool:
    """Is this line a slash command, or a path that happens to start with one?"""
    if not text.startswith("/"):
        return False
    word = text[1:].split(maxsplit=1)[0] if text[1:].split() else ""
    if not word or "/" in word:
        return False
    from pathlib import Path

    try:
        if Path(text.split(maxsplit=1)[0]).exists():
            return False
    except OSError:
        pass
    return True


def get(word: str) -> Command | None:
    return _REGISTRY.get(word)


def all_commands() -> list[Command]:
    """Canonical commands in declaration order, aliases folded in."""
    seen, out = set(), []
    for n in _ORDER:
        c = _REGISTRY[n]
        if c.name not in seen:
            seen.add(c.name)
            out.append(c)
    return out


def names() -> list[str]:
    return [c.name for c in all_commands()]


def groups() -> dict[str, list[Command]]:
    out: dict[str, list[Command]] = {}
    for c in all_commands():
        out.setdefault(c.group, []).append(c)
    return out


# A command or verb whose description sits above this against a typed line is
# offered by meaning.
SUGGEST_FLOOR = 0.40


def command_texts() -> dict[str, str]:
    """Canonical names only; an alias is not a second row."""
    out: dict[str, str] = {}
    for name, cmd in _REGISTRY.items():
        if name != cmd.name:
            continue
        if cmd.summary:
            out[f"/{name}"] = str(cmd.summary)
        for verb, hint in (cmd.verbs or {}).items():
            if hint:
                out[f"/{name} {verb}"] = str(hint)
    return out


def suggest_by_meaning(rank, qvec, n: int = 3) -> list[str]:
    """The commands and verbs nearest a typed line, best first, above
    SUGGEST_FLOOR."""
    if rank is None or qvec is None:
        return []
    try:
        hits = rank("commands", qvec, limit=n + 3)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for h in hits:
        if float(h.score) < SUGGEST_FLOOR:
            break
        out.append(str(h.slug))
        if len(out) >= n:
            break
    return out


def suggest(word: str, n: int = 3) -> list[str]:
    """ "did you mean": prefix and substring hits first, then edit distance."""
    if not word:
        return []
    w = word.lower()
    # Aliases belong in the pool: "/exti" should offer "exit", which is an
    # alias of quit and therefore absent from the canonical name list.
    pool = sorted({*_REGISTRY.keys()})
    pref = [n_ for n_ in pool if n_.startswith(w)]
    sub = [n_ for n_ in pool if w in n_ and n_ not in pref]
    close = [
        n_
        for n_ in difflib.get_close_matches(w, pool, n=n, cutoff=0.6)
        if n_ not in pref and n_ not in sub
    ]
    return (pref + sub + close)[:n]


def load() -> None:
    """Import the command modules so their decorators run."""
    from yvsai.commands import (  # noqa: F401
        session,
        model,
        config,
        tools,
        memory,
        system,
        skills,
        learning,
        mcp,
        sudoq,
        deferred,
        hooks,
        advisor,
        agents,
        goal,
        loop,
        project,
        cron,
        telegram,
        views,
        edits,
        deps,
        screen,
        setup,
        shell,
        plugin,
        security,
        telemetry,
        trust,
        feedback,
        doctor,
        update,
        usage,
        voice,
        workflows,
    )
