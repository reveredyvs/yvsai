"""`/hooks`: what is bound to what, and a way to fire one by hand."""

from __future__ import annotations

from yvsai import paths
from yvsai.commands import command
from yvsai.core import hooks as hooks_mod
from yvsai.core import sound
from yvsai.ui import render


def _describe(handler: dict) -> str:
    """One handler, as a line somebody can act on."""
    if handler.get("type") == "sound":
        name = str(handler.get("name", ""))
        return f"sound {name}" + (
            "" if sound.sound_file(name) else "  (no such chime)"
        )
    cmd = handler.get("command")
    shown = cmd if isinstance(cmd, str) else " ".join(map(str, cmd or []))
    how = " [blocking]" if handler.get("blocking") else ""
    return f"run {shown}{how}"


# What each event is, in a user's words: the row's label and the first sentence
# of its page.
SAID = {
    "ask": ("Ask", "When the model asks you a question and waits for it."),
    "approval": (
        "Approval",
        "When a call waits for your approval. A handler that exits 2 "
        "refuses it, in its own words; nothing a handler says approves.",
    ),
    "turn_end": (
        "Turn end",
        "When a turn ends that ran longer than the sound delay since you "
        "last did anything.",
    ),
    "session_start": ("Session start", "When a session starts."),
    "session_end": ("Session end", "When a session ends."),
}

# The settings that decide whether a handler runs, listed under the events: the
# same rows `/set` draws, so a change is the same line.
SWITCHES = ("hooks", "sounds", "sound_after")


def _label(event: str) -> str:
    return SAID.get(event, (event.replace("_", " ").capitalize(), ""))[0]


def _why_not(app, handler: dict, player) -> str:
    """Why a bound handler will not run here, or "" where it will: the three
    causes `hooks_mod.active` decides by, said."""
    if not app.settings.get("hooks", True):
        return "hooks are off"
    if handler.get("type") == "sound":
        if not app.settings.get("sounds", False):
            return "sounds are off"
        if player is None:
            return "no player found: chimes are silent"
    return ""


def _hooks_spec(app):
    """The dialog called Hooks: the five events, each with what is bound to it
    and whether it runs, a page each; Reload; and the three switches that
    decide what runs, as `/set` draws them."""
    from dataclasses import replace

    from yvsai.commands import config as cfg
    from yvsai.ui import dialog as D

    player = sound.find_player()
    rows = []
    for event in hooks_mod.EVENTS:
        bound = list(app._hooks.get(event) or [])
        what = ", ".join(_describe(h) for h in bound) or "nothing"
        # Said by its reason where nothing bound runs, never a bare
        # "off": a silent chime has four causes that look the same.
        dark = [_why_not(app, h, player) for h in bound]
        why = "; ".join(sorted(set(dark))) if bound and all(dark) else ""
        when = SAID.get(event, ("", ""))[1]
        help = f"{when} Bound to it: {what}.".strip()
        if why:
            help += f" It does not run here: {why}."
        rows.append(
            D.Row(
                event,
                _label(event),
                D.ACTION,
                help=help,
                tail=f"{what} · {why}" if why else what,
                page=lambda e=event: _event_page(app, e, player),
                live=True,
            )
        )
    rows.append(
        D.Row(
            "reload",
            "Reload",
            D.ACTION,
            help=f"Read {paths.hooks_file().name} again, after an edit. "
            "It is read once at the start otherwise.",
            line=lambda _v: "/hooks reload",
            closes=True,
            live=True,
        )
    )
    for name in SWITCHES:
        p = cfg.ALL.get(name)
        if p is not None:
            rows.append(replace(cfg._param_row(app, p), group="Switches"))
    n = len(hooks_mod.EVENTS)
    return D.Spec(
        "Hooks",
        [("", rows)],
        about="What runs when something happens: a chime, or a command "
        f"you wrote into {paths.hooks_file().name}.",
        subtitle=f"{n} events",
        placeholder="Search hooks…",
    )


def _event_page(app, event: str, player):
    """An event's page: when it fires, what is bound to it between dashed
    rules, whether that runs here, and Test."""
    from yvsai.ui import dialog as D

    bound = list(app._hooks.get(event) or [])
    lines, dark = [], []
    for h in bound:
        why = _why_not(app, h, player)
        dark.append(why)
        lines.append(_describe(h) + (f"  (off: {why})" if why else ""))
    n = len(bound)
    facts = [("Bound", f"{n} handler{'s' * (n != 1)}" if n else "nothing")]
    reasons = "; ".join(sorted({w for w in dark if w}))
    # A test fires what is in force, as the event itself would
    # (`Repl._hook` asks `hooks.active`)
    test = "Fire it now, as the program would: a chime plays, a command runs."
    if bound:
        if not reasons:
            runs = "yes"
        elif all(dark):
            runs = f"no: {reasons}"
            test = (
                "Fire it now, as the program would. Nothing bound to it "
                f"runs here ({reasons}), so nothing will happen."
            )
        else:
            runs = f"some: {reasons}"
            test = (
                "Fire it now, as the program would: what is bound to it "
                f"and in force runs; the rest does not ({reasons})."
            )
        facts.append(("Runs", runs))
    default = hooks_mod.DEFAULT_HOOKS.get(event, [])
    facts.append(
        (
            "From",
            "the defaults" if bound == default else paths.hooks_file().name,
        )
    )
    rows = [
        D.Row(
            "test",
            "Test",
            D.ACTION,
            help=test,
            line=lambda _v: f"/hooks test {event}",
            off="" if bound else "nothing is bound to it",
            live=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        _label(event),
        subtitle="event",
        about=SAID.get(event, ("", ""))[1],
        facts=facts,
        code=lines,
        tabs=[("", rows)],
    )


@command(
    "hooks",
    "what runs when something happens",
    group="tools",
    verbs={
        "test": "fire an event by hand, to hear it or watch it run",
        "reload": "re-read hooks.json without restarting",
    },
    view=True,
    live=True,
    dialog=True,
)
def cmd_hooks(app, arg: str = "") -> None:
    """Bare shows state."""
    import yvsai.commands as C

    t, R = app.t, render
    parts = (arg or "").strip().split()
    verb = parts[0].lower() if parts else ""
    rest = parts[1] if len(parts) > 1 else ""

    if verb == "reload":
        app._hooks, notes = hooks_mod.load(paths.hooks_file())
        for said in notes:
            R.warn(said, t)
        R.ok(f"re-read {paths.hooks_file()}", t)
        return

    if verb == "test":
        if not rest:
            R.info(
                "which one — " + " · ".join(hooks_mod.EVENTS),
                t,
            )
            return
        if rest not in hooks_mod.EVENTS:
            R.error(
                f"no event called {rest} — there is "
                f"{', '.join(hooks_mod.EVENTS)}",
                t,
            )
            return
        why = app._hook(rest, test=True)
        if why:
            R.warn(f"a hook refused it: {why}", t)
        else:
            R.ok(f"fired {rest}", t)
        return

    # Bare, with a screen: the dialog. The phone, a child and `-p` print
    # the panel they always printed.
    if not parts and C.open_dialog(app, lambda: _hooks_spec(app)):
        return

    player = sound.find_player()
    live = hooks_mod.active(app._hooks, app.settings, player is not None)
    lines = []
    for event in hooks_mod.EVENTS:
        bound = app._hooks.get(event) or []
        on = live.get(event) or []
        if not bound:
            lines.append(f"  {event:<14} —")
            continue
        for i, h in enumerate(bound):
            # Say which ones will not run and why, rather than
            # listing what the file says and letting somebody
            # wonder why it is quiet.
            mark = "" if h in on else "  (off)"
            lines.append(
                f"  {event if i == 0 else '':<14} {_describe(h)}{mark}"
            )
    lines += [
        "",
        f"  file    {paths.hooks_file()}"
        + ("" if paths.hooks_file().exists() else "  (none — defaults)"),
        f"  player  {player[0] if player else 'none found — chimes silent'}",
        f"  hooks {'on' if app.settings.get('hooks', True) else 'off'}"
        f" · sounds {'on' if app.settings.get('sounds', True) else 'off'}"
        f" · after {app.settings.get('sound_after', 10)}s",
        "",
        "  /hooks test turn_end to hear one · /hooks reload after an edit",
    ]
    C.show_panel(app, "hooks", lines)
