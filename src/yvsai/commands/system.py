"""System commands."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui import render
from yvsai.store import settings as store
from yvsai.ui import fog, theme, themefit
from yvsai.ui.palette import Item


def _skins(app) -> list[Item]:
    """The skins, with a live marker on the active one."""
    out = []
    for n in theme.SKINS:
        th = theme.get(n)
        mark = "→ " if n == app.theme.name else "  "
        out.append(Item(value=n, label=f"{mark}{th.icon} {n}", hint=th.blurb))
    # After the skins, so the picker still leads with what /skin is for
    out.append(
        Item(
            "new",
            hint=_SKIN_VERBS["new"],
            prompt="name, or name from skin",
        )
    )
    return out


@command(
    "quit",
    "leave the conversation and stop the local server",
    group="system",
    aliases=("q", "exit"),
)
def cmd_quit(app, arg: str = ""):
    t, R = app.t, render
    return False


def _help_lines(width: int) -> list[str]:
    """The command list, as aligned plain rows."""
    import yvsai.commands as C
    from yvsai.ui import palette

    # The palette's six worlds, in its order
    groups: dict[str, list] = {}
    for c in C.all_commands():
        groups.setdefault(palette.world_of(c.group), []).append(c)
    groups = {w: groups[w] for w in palette._ORDER if w in groups} | {
        w: cs for w, cs in groups.items() if w not in palette._ORDER
    }
    widest = max(
        (len(c.name) + (len("/".join(c.aliases)) + 3 if c.aliases else 0))
        for cmds in groups.values()
        for c in cmds
    )
    pad = min(20, widest + 2)
    room = max(12, width - pad - 6)
    out: list[str] = []
    for group, cmds in groups.items():
        if out:
            out.append("")
        out.append(group)
        for cmd in cmds:
            alias = f" ({'/'.join(cmd.aliases)})" if cmd.aliases else ""
            label = f"/{cmd.name}{alias}"
            hint = cmd.help
            if len(hint) > room:
                hint = hint[: room - 1].rstrip() + "…"
            out.append(f"  {label:<{pad}}{hint}")
    return out


HELP_KEYS = (
    "@path inlines a file · !cmd runs a shell command",
    "Esc stops the turn · Ctrl+B backgrounds the running command",
    "Background jobs keep running through Esc · Ctrl+P shows the parameters",
)

# Sixteen rows of a fifty-two command list. Six shows an eighth of it, which is
# a scrollbar with a list attached rather than a list.
HELP_ROWS = 16


def sentence(text: str) -> str:
    """A command's summary as a description: a capital, a full stop."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    if text[0].isalpha():
        text = text[0].upper() + text[1:]
    if text[-1] not in ".!?…":
        text += "."
    return text


def _world_heading(world: str) -> str:
    return world[:1].upper() + world[1:]


def _command_page(cmd):
    """A command's page: what it does, what can follow it with a line each,
    then Run and Back."""
    from yvsai.ui import dialog as D
    from yvsai.ui import palette

    facts = []
    if cmd.aliases:
        facts.append(
            ("Also typed as", " · ".join(f"/{a}" for a in cmd.aliases))
        )
    if cmd.prompt:
        facts.append(("Takes", cmd.prompt))
    facts.append(("Listed under", _world_heading(palette.world_of(cmd.group))))
    section = None
    if cmd.verbs:
        section = (
            "What can follow it",
            [(v, sentence(h), False) for v, h in cmd.verbs.items()],
        )
    name = cmd.name
    return D.Page(
        D.DETAIL,
        f"/{name}",
        facts=facts,
        about=sentence(cmd.summary),
        section=section,
        tabs=[
            (
                "",
                [
                    D.Row(
                        "run",
                        f"Run /{name}",
                        D.ACTION,
                        help=f"Runs /{name} as if you had typed it.",
                        line=lambda _v: f"/{name}",
                        closes=True,
                        # Run /help from /help's own
                        # page would close the list
                        # only to open it again.
                        off="this is the list you are in"
                        if name == "help"
                        else "",
                    ),
                    D.back_row(),
                ],
            )
        ],
    )


def _help_spec():
    """Bare `/help`: every command, under the palette's six worlds in its order
    and by name within each, as the palette lists them."""
    import yvsai.commands as C
    from yvsai.ui import dialog as D
    from yvsai.ui import palette

    def order(c):
        w = palette.world_of(c.group)
        at = (
            palette._ORDER.index(w)
            if w in palette._ORDER
            else len(palette._ORDER)
        )
        return (at, c.name)

    cmds = sorted(C.all_commands(), key=order)
    rows = []
    for c in cmds:
        rows.append(
            D.Row(
                c.name,
                f"/{c.name}",
                D.ACTION,
                help=sentence(c.summary),
                words=" ".join([*(f"/{a} {a}" for a in c.aliases), *c.verbs]),
                group=_world_heading(palette.world_of(c.group)),
                page=lambda c=c: _command_page(c),
            )
        )
    return D.Spec(
        "Commands",
        [("", rows)],
        subtitle=f"{len(rows)} commands",
        placeholder="Search commands…",
    )


@command(
    "help",
    "show every command with a line on what it does",
    group="system",
    aliases=["h", "?"],
    view=True,
    live=True,
    dialog=True,
)
def cmd_help(app, arg: str = ""):
    """Bare is a dialog (`_help_spec`): the commands as the palette groups
    them, searched as typed, each opening its page with Run."""
    import yvsai.commands as C

    if not arg.strip() and C.open_dialog(app, _help_spec):
        return
    lines = _help_lines(render.width() - 2 * 3 - 4)
    body = lines + [""] + ["  " + k for k in HELP_KEYS]
    C.show_panel(app, "commands", body, rows=HELP_ROWS)


# /panel is retired.


_SKIN_VERBS = {
    "night": "the darkest time of the skin, for a dark terminal",
    "dusk": "a dim time, between night and a light terminal",
    "dawn": "a light time on a warm paper ground",
    "day": "the lightest time, for a white terminal",
    "auto": "go back to the time the terminal's own background chose",
    "paint": "draw the theme's ground under everything",
    "clear": "paint no ground, so a transparent terminal shows through",
    "reload": "read your own themes in ~/.yvsai/themes again",
    "icons": (
        "list every mark a theme's icon map can change, with the glyph "
        "drawn now, its default and its ASCII form"
    ),
    "new": (
        "write a theme file of a skin's own seeds to edit, then wear it: "
        "/skin new <name> from <skin>"
    ),
}


def _receipt(app, R) -> None:
    """One line, in the theme's own glyphs and colours, so the line shows the
    palette rather than describing it."""
    th = app.t
    R.console().print(
        f"  [{th.accent}]{th.icon} {th.name}[/] [{th.muted}]{th.light}[/] "
        f"[{th.user}]{th.prompt}[/] [{th.primary}]{th.bullet}[/] "
        f"[{th.tool}]{th.tool_prefix}[/] "
        f"[{th.ok}]✓[/] [{th.warn}]⚠[/] [{th.error}]✗[/]  "
        f"[{th.muted}]{th.blurb}[/]"
    )


def _time_of(app, light: str | None) -> str:
    """The time of day `light` names; `auto` is what the terminal said at boot
    (`Repl._ask_terminal`), night where nothing was asked."""
    light = light or app.settings.get("light", "auto")
    if light == "auto":
        return getattr(app, "_light_seen", "night")
    return light


def _on_terminal(app) -> str | None:
    """The terminal's background where `ground auto` fits to it: the colour
    boot was told (`Repl._ask_terminal`), None under `paint` or `clear` or
    where the terminal said nothing."""
    if app.settings.get("ground", "auto") != "auto":
        return None
    return getattr(app, "_bg_seen", None)


def theme_for(
    app, name: str, light: str | None = None, recipe=None, times=None
):
    """The theme `name` is worn as, through every door that wears one."""
    if app.settings.get("ground", "auto") == "auto":
        bg = getattr(app, "_bg_seen", None)
        if bg:
            th, why = (
                theme.on_terminal(name, bg)
                if recipe is None
                else theme.fit_recipe(name, recipe, bg)
            )
            if th is not None:
                return th
        else:
            why = "the terminal reported no background"
        told = getattr(app, "_painted_told", None)
        if told is None:
            told = set()
            app._painted_told = told
        if (name, bg, why) not in told:
            told.add((name, bg, why))
            from yvsai.core import trace

            trace.event("look_painted", skin=name, ground=bg or "", why=why)
    if times is not None:
        return times[_time_of(app, light)]
    return theme.get(name, _time_of(app, light))


def wear_marks(app, th, tell: bool = True) -> list[str]:
    from yvsai.ui import caps

    problems = caps.set_marks(getattr(th, "marks", None) or {})
    if not tell or not problems:
        return []
    told = getattr(app, "_marks_told", None)
    if told is None:
        told = set()
        app._marks_told = told
    name = getattr(th, "name", "")
    owed = [p for p in problems if (name, p) not in told]
    told.update((name, p) for p in owed)
    return [f"theme {caps.shown(name)}: {p}" for p in owed]


def _wear(app, th, keep: bool) -> None:
    """Put `th` on screen."""
    owed = wear_marks(app, th, tell=keep)
    app.theme = th
    # A child is `Session` with no terminal, and has neither
    restyle = getattr(app, "restyle", None)
    if restyle is not None:
        restyle()
    banner = getattr(app, "repaint_banner", None)
    if keep and banner is not None:
        banner()
    for line in owed:
        render.warn(line, app.t)


def preview(app, th):
    was = app.theme
    _wear(app, th, keep=False)
    worn = app.theme

    def undo() -> None:
        if app.theme is worn:
            _wear(app, was, keep=False)

    return undo


GROUND_MEANS = {
    "auto": "nothing is painted; the skin is fitted to the terminal's own "
    "background",
    "paint": "the theme's ground is painted under everything",
    "clear": "no ground is painted; the terminal's own shows through",
}


def apply_look(app) -> None:
    """Put the saved `light`, `ground` and `text_weight` on screen."""
    render.set_heavy(app.settings.get("text_weight", "regular") == "heavy")
    sc = getattr(app, "screen", None)
    if sc is not None and hasattr(sc, "set_ground"):
        sc.set_ground(app.settings.get("ground", "auto"))
    name = app.settings.get("_skin", app.theme.name)
    _wear(app, theme_for(app, name), keep=True)


def _skin_rows(app) -> tuple[list, list[str], int]:
    """Every theme there is as plain rows, and the row the current one is on."""
    themes = list(theme.all_themes()) + theme.user_themes()
    bg = _on_terminal(app)
    if bg:
        # The terminal's background names the time, so a skin is one
        # row, worn as `theme_for` wears it as the arrow reaches it
        seen: set[str] = set()
        themes = [
            th
            for th in themes
            if th.name not in seen and not seen.add(th.name)
        ]
    cur = app.theme
    here = 0
    rows = []
    for i, th in enumerate(themes):
        on = (th.name, th.light) == (cur.name, cur.light) or (
            bool(bg) and th.name == cur.name
        )
        if on:
            here = i
        # On the terminal's ground every skin is at the background's
        # time.
        when = themefit.time_of(bg) if bg else th.light
        # The check after the name, as every picker draws the one in
        # force (the design's "Preview lists with ✓").
        rows.append(
            f"{th.icon} {th.name:<10} {when:<6} {'✓' if on else ' '} "
            f"{th.blurb}"
        )
    return themes, rows, here


def _picker(app, R) -> None:
    """Bare `/skin`: the arrows preview, Enter keeps, Escape puts it back."""
    sc = getattr(app, "screen", None)
    if sc is None or not hasattr(sc, "show_aside"):
        # No screen: a child, a test: the list is the answer.
        for n in theme.SKINS:
            th = theme.get(n, _time_of(app, None))
            mark = "→" if n == app.theme.name else " "
            R.console().print(
                f"  {mark} [{th.accent}]{th.icon} {n:<9}[/] "
                f"[{th.user}]{th.prompt}[/] [{th.primary}]{th.bullet}[/] "
                f"[{th.tool}]{th.tool_prefix}[/] "
                f"[{th.ok}]✓[/] [{th.warn}]⚠[/] [{th.error}]✗[/]  "
                f"[{th.muted}]{th.blurb}[/]"
            )
        return
    themes, rows, here = _skin_rows(app)
    was = app.theme
    kept = {"yes": False}
    terminal = bool(_on_terminal(app))

    def shown(i: int):
        # On the terminal's own ground a row names a skin, and the skin
        # is fitted as the arrow reaches it (`termfit` keeps it).
        return theme_for(app, themes[i].name) if terminal else themes[i]

    def move(i: int) -> None:
        if not kept["yes"]:
            _wear(app, shown(i), keep=False)

    def close() -> None:
        if not kept["yes"]:
            _wear(app, was, keep=False)

    def pick(i: int) -> None:
        kept["yes"] = True
        th = shown(i)
        app.settings["_skin"] = th.name
        # A theme of one time has only its own, so picking it says
        # nothing about the time of day; one fitted at four does.
        if theme.fitted(th.name) and not terminal:
            app.settings["light"] = th.light
        store.save_settings(app.settings)
        _wear(app, th, keep=True)
        _receipt(app, R)

    sc.show_aside(
        "Skin · arrows preview, Enter keeps, Esc puts it back",
        "\n".join(rows),
        rows=10,
        wrap=False,
        pick=pick,
        on_move=move,
        on_close=close,
        start=here,
    )


# What each time of day is, on the skin dialog's page of times: one sentence a
# row, never the same one four times over.
_TIME_SAID = {
    "night": "The dark ground.",
    "dusk": "A dark ground, a step lighter.",
    "dawn": "A light ground, a step darker.",
    "day": "The light ground: paper.",
}


def _skin_spec(app):
    """Bare `/skin` as a kit dialog, its preview kept."""
    from yvsai.ui import dialog as D

    was = app.theme
    kept = {"yes": False}
    terminal = bool(_on_terminal(app))
    now = _time_of(app, None)
    themes, _rows, _here = _skin_rows(app)
    names: dict[str, object] = {}
    for th in themes:
        names.setdefault(th.name, th)
    mine = set(theme.user_names())

    def wear(name: str, light: str | None = None) -> None:
        if kept["yes"] or name not in names:
            return
        _wear(app, theme_for(app, name, light), keep=False)

    def chosen(line: str) -> str:
        if line:
            kept["yes"] = True
        return line

    def moved(row) -> None:
        name, _, light = row.key.partition("@")
        wear(name, light or None)

    def closed() -> None:
        if not kept["yes"]:
            _wear(app, was, keep=False)

    def times(name: str) -> D.Page:
        rows = [
            D.Row(
                f"{name}@{t}",
                t,
                D.PICK,
                help=_TIME_SAID.get(t, t),
                get=lambda t=t: (name, t) == (was.name, was.light),
                line=lambda _v, t=t: chosen(
                    ""
                    if (name, t) == (was.name, was.light)
                    else f"/skin {name} {t}"
                ),
                closes=True,
            )
            for t in theme.TIMES
        ]
        page = D.Page(
            D.LIST,
            f"{name} · time of day",
            about="The highlighted time is worn as you move; Enter keeps "
            "it, Esc goes back to the skins.",
            tabs=[("", [*rows, D.back_row()])],
        )
        if was.name == name and was.light in theme.TIMES:
            page.sel = theme.TIMES.index(was.light)
        return page

    rows = []
    for name, th in names.items():
        in_force = name == was.name and (
            terminal or not theme.fitted(name) or was.light == now
        )
        rows.append(
            D.Row(
                name,
                f"{th.icon} {name}",
                D.PICK,
                help=th.blurb or "",
                get=lambda name=name: name == was.name,
                line=lambda _v, name=name, on=in_force: chosen(
                    "" if on else f"/skin {name}"
                ),
                page=(
                    None
                    if terminal or not theme.fitted(name)
                    else (lambda name=name: times(name))
                ),
                closes=True,
                group=("Yours" if name in mine else "Skins") if mine else "",
            )
        )
    sub = (
        "on the terminal's ground"
        if terminal
        else f"at {now} · → for another time"
    )
    return D.Spec(
        "Skin",
        [("", rows)],
        start=was.name,
        subtitle=sub,
        placeholder="Search skins…",
        about="The highlighted skin is worn as you move; Enter keeps it, "
        "Esc puts back the one you had. /skin icons lists every mark.",
        on_move=moved,
        on_close=closed,
    )


def _icon_rows() -> list[str]:
    """`/skin icons`: every mark, the glyph drawn for it now, its default and
    its ASCII form."""
    from rich.cells import cell_len

    from yvsai.ui import caps

    def cells(text: str, width: int) -> str:
        return text + " " * max(0, width - cell_len(text))

    names = list(caps.ICONS) + [n for n in caps.MARKS if n in caps.FIXED]
    nw = max(len(n) for n in names + ["name"])
    gw = max(cell_len(caps.glyph_now(n)) for n in names)
    gw = max(gw, len("now"))
    points = {n: f"U+{ord(caps.MARKS[n][0]):04X}" for n in names}
    pw = max(len(p) for p in points.values())
    head = f"{cells('name', nw)}  {cells('now', gw)}  {cells('default', pw)}"
    rows = [f"{head}  ascii", ""]
    for n in names:
        row = (
            f"{cells(n, nw)}  {cells(caps.glyph_now(n), gw)}  "
            f"{cells(points[n], pw)}  {caps.MARKS[n][1]}"
        )
        if n in caps.FIXED:
            row += f"  {caps.FIXED[n]}"
        rows.append(row)
    # Prose wrapped by hand at sixty cells, because the panel crops: a
    # sentence run past its edge loses its end at every width below it.
    import textwrap

    rows.append("")
    rows += textwrap.wrap(
        'A theme file\'s "marks" maps a name to one glyph: "ok": "✔". '
        "A word after a row says why that mark is not in a map:",
        60,
    )
    ww = max(len(w) for w in caps.FIXED_SAID)
    for word, why in caps.FIXED_SAID.items():
        lines = textwrap.wrap(f"its character {why}", 60 - ww - 4)
        rows.append(f"  {word:<{ww}}  {lines[0]}")
        rows += [f"  {'':<{ww}}  {more}" for more in lines[1:]]
    return rows


def _new(app, R, words: list[str]) -> None:
    """`/skin new <name> [from <skin>]`: a file of a skin's own seeds, glyphs
    and an empty icon map, written to the themes folder and worn, as `/skin
    <name>` would wear it."""
    from yvsai.ui import themefile

    t = app.t
    usage = (
        "type /skin new <name>, or /skin new <name> from <skin>, to write "
        "a theme of a skin's seeds into your themes folder and wear it"
    )
    if (
        not words
        or len(words) not in (1, 3)
        or (len(words) == 3 and words[1] != "from")
    ):
        R.warn(usage, t)
        return
    name = words[0]
    if len(words) == 3:
        base = words[2]
        if base not in theme.SKINS:
            R.warn(
                f"no shipped skin called {base} to copy (skins: "
                f"{', '.join(theme.SKINS)})",
                t,
            )
            return
    else:
        base = app.theme.name if app.theme.name in theme.SKINS else None
        base = base or theme.DEFAULT
    why = themefile.name_problem(name)
    if why is not None:
        R.warn(f"{why}; nothing was written", t)
        return
    try:
        path = themefile.write(
            name, themefile.text_of(themefile.copy_of(base))
        )
    except OSError as e:
        R.warn(f"the theme could not be written: {e}", t)
        return
    mine, problems = theme.load_user(path.parent)
    theme.set_user(mine)
    for line in problems:
        R.warn(line, t)
    R.info(f"wrote {path} — {base}'s seeds, yours to edit", t)
    app.settings["_skin"] = name
    store.save_settings(app.settings)
    _wear(app, theme_for(app, name), keep=True)
    _receipt(app, R)


@command(
    "skin",
    "switch skin and time of day, or pick one with a live preview",
    group="system",
    verbs=_SKIN_VERBS,
    choices=_skins,
    free=True,
    view=True,
    lists=("icons",),
    live=True,
    switch=lambda arg: arg.split()[:1] in (["paint"], ["clear"]),
    dialog=True,
)
def cmd_skin(app, arg: str = ""):
    """`/skin fool`, `/skin dusk`, `/skin ledger day`, `/skin clear`."""
    t, R = app.t, render
    words = arg.split()
    if not words:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _skin_spec(app)):
            return
        return _picker(app, R)
    word = words[0]
    if word == "icons":
        import yvsai.commands as C

        C.show_panel(app, "skin icons", _icon_rows())
        return
    if word == "new":
        return _new(app, R, words[1:])
    if word == "reload":
        from yvsai import paths

        mine, problems = theme.load_user(paths.themes_dir())
        theme.set_user(mine)
        for line in problems:
            R.warn(line, t)
        R.result_row(
            "Skin",
            f"your themes: {fog.names(sorted(mine)) or 'none'}",
            t,
            mark="↻",
            tail="reloaded",
            lines=sorted(mine),
        )
        if app.theme.name in mine:
            # At the time it is worn at: a file of seeds has all
            # four, and a reload is not a request for its night.
            light = None if app.theme.terminal_ground else app.theme.light
            _wear(app, theme_for(app, app.theme.name, light), keep=True)
        return
    if word in ("paint", "clear"):
        # The `ground` setting, so its row: a skin and its time keep
        # the palette receipt below
        from yvsai.core import changes

        was = app.settings.get("ground", "auto")
        app.settings["ground"] = word
        store.save_settings(app.settings)
        # The look's door, not the screen alone: leaving `auto` puts
        # the skin's own colours back, fitted to its own ground.
        apply_look(app)
        changes.changed(
            app,
            "ground",
            was,
            word,
            meaning=GROUND_MEANS[word],
        )
        return
    skin = light = None
    known = set(theme.SKINS) | set(theme.user_names())
    for w in words:
        if w in known and skin is None:
            skin = w
        elif (w in theme.TIMES or w == "auto") and light is None:
            light = w
        else:
            import difflib

            pool = sorted(known | set(_SKIN_VERBS))
            near = difflib.get_close_matches(w, pool, n=1, cutoff=0.6)
            hint = f" — did you mean {near[0]}?" if near else ""
            R.warn(
                f"no skin or time of day called {w}{hint} "
                f"(skins: {', '.join(theme.SKINS)}; times: "
                f"{', '.join(theme.TIMES)}, auto)",
                t,
            )
            return
    name = skin or app.settings.get("_skin", app.theme.name)
    if skin is not None:
        app.settings["_skin"] = skin
    if light is not None:
        app.settings["light"] = light
    store.save_settings(app.settings)
    worn = theme_for(app, name, light)
    _wear(app, worn, keep=True)
    _receipt(app, R)
    if light not in (None, "auto") and worn.terminal_ground:
        R.info(
            f"saved {light}; the terminal's background decides the time "
            f"while ground is auto — /skin paint wears {light}",
            t,
        )


def _styles(app) -> list[Item]:
    from yvsai.store import output_styles

    out = [Item("default", hint="the program's own way of answering")]
    for s in output_styles.all_styles().values():
        out.append(Item(s.name, hint=s.description or "no description"))
    return out


def _choose_style(app, R, name: str) -> None:
    """Keep `name` ("" for the default), take the snapshot again and say what
    moved: one row (`core/changes`), landing at the next message."""
    from yvsai.core import changes
    from yvsai.store import output_styles

    was = output_styles.chosen(app.settings) or output_styles.DEFAULT
    if name:
        app.settings[output_styles.KEY] = name
    else:
        app.settings.pop(output_styles.KEY, None)
    store.save_settings(app.settings)
    output_styles.refresh(app.settings)
    changes.changed(
        app,
        "output style",
        was,
        name or output_styles.DEFAULT,
        meaning="from your next message",
    )


def _style_picker(app, R) -> None:
    """Bare `/output-style`: the styles in a panel, Enter keeps one."""
    from yvsai.store import output_styles

    items = _styles(app)
    cur = (output_styles.chosen(app.settings) or "default").lower()
    here = next(
        (i for i, it in enumerate(items) if it.value.lower() == cur), 0
    )
    rows = [
        f"{'→' if i == here else ' '} {it.value:<24} {it.hint}"
        for i, it in enumerate(items)
    ]
    sc = getattr(app, "screen", None)
    if sc is None or not hasattr(sc, "show_aside"):
        # No screen: a child, a test: the list is the answer.
        for r in rows:
            R.console().print(f"  {R.esc(r)}", no_wrap=True)
        return

    def pick(i: int) -> None:
        v = items[i].value
        _choose_style(app, R, "" if v == "default" else v)

    sc.show_aside(
        "output style · enter keeps, esc leaves it as it is",
        "\n".join(rows),
        rows=10,
        wrap=False,
        pick=pick,
        start=here,
    )


def _style_spec(app):
    """Bare `/output-style`: the styles, a check on the one in force, and Enter
    keeps one through its typed line."""
    from yvsai.store import output_styles
    from yvsai.ui import dialog as D

    items = _styles(app)
    cur = (output_styles.chosen(app.settings) or "default").lower()
    rows = []
    for it in items:
        value = it.value
        rows.append(
            D.Row(
                value.lower(),
                value,
                D.PICK,
                help=sentence(it.hint),
                get=lambda v=value: v.lower() == cur,
                line=lambda _v, v=value: f"/output-style {v}",
                closes=True,
            )
        )
    shown = next((it.value for it in items if it.value.lower() == cur), cur)
    return D.Spec(
        "Output style",
        [("", rows)],
        start=cur,
        subtitle=f"now {shown}",
        placeholder="Search styles…",
        about=f"Yours go in {paths_dir()}.",
    )


@command(
    "output-style",
    "choose how replies read — a style of yours or a plugin's",
    group="system",
    choices=_styles,
    free=True,
    view=True,
    live=True,
    switch=lambda arg: bool(arg.strip()),
    dialog=True,
)
def cmd_output_style(app, arg: str = ""):
    """`/output-style terse`, `/output-style default`, bare for the picker."""
    from yvsai.store import output_styles

    import yvsai.commands as C

    t, R = app.t, render
    name = arg.strip()
    if not name:
        if C.open_dialog(app, lambda: _style_spec(app)):
            return
        return _style_picker(app, R)
    if name.lower() == output_styles.DEFAULT:
        return _choose_style(app, R, "")
    s = output_styles.find(name)
    if s is None:
        import difflib

        pool = [it.value for it in _styles(app)]
        near = difflib.get_close_matches(name, pool, n=1, cutoff=0.6)
        hint = f" — did you mean {near[0]}?" if near else ""
        R.warn(
            f"no output style called {name}{hint} (styles: "
            f"{', '.join(pool)}; yours go in "
            f"{paths_dir()})",
            t,
        )
        return
    _choose_style(app, R, s.name)


def paths_dir() -> str:
    from yvsai import paths

    return str(paths.output_styles_dir())


@command(
    "open",
    "/open <path|url> — hand it to the desktop (or click it)",
    group="system",
    prompt="a path or a URL",
)
def cmd_open(app, arg: str = ""):
    """One row, `↗ Open ~/…/jobs/job-1-1199806.log opened`."""
    t, R = app.t, render
    if not arg:
        R.error("usage: /open <path or url>", t)
    elif app.screen and app.screen.open_link(arg):
        R.result_row("Open", arg, t, mark="↗", path=True, tail="opened")
    else:
        R.result_row(
            "Open", arg, t, mark="✗", path=True, tail="could not open"
        )


# What a row is, as a shape.
LOG_MARKS = {
    "error": "✗",
    "open_link": "⤷",
    "approval": "⚠",
    "shell_verdict": "⚠",
    "tool_run": "◆",
}


@command(
    "log",
    "recent harness activity — /log <n> · /log <kind>",
    panel=True,
    choices=lambda _app: [
        Item("tool", hint="tool calls only"),
        Item("link", hint="links seen"),
        Item("20", hint="the last 20 events"),
        Item("100", hint="the last 100 events"),
    ],
    group="system",
    free=True,
    view=True,
    live=True,
    dialog=True,
)
def cmd_log(app, arg: str = "") -> None:
    """Everything the harness did, from the structured trace."""
    from yvsai.core.trace import tracer

    t, R = app.t, render
    if not arg.strip():
        import yvsai.commands as C

        recent = tracer.tail(LOG_RECENT)
        if recent and C.open_dialog(app, lambda: _log_spec(recent)):
            return
    parts = arg.split()
    n = 30
    kind = ""
    for p_ in parts:
        if p_.isdigit():
            n = int(p_)
        else:
            kind = p_
    rows = tracer.tail(n, kind)
    if not rows:
        R.info("nothing traced yet" + (f" for {kind!r}" if kind else ""), t)
        R.console().print(f"  [{t.muted}]{tracer.path()}[/]")
        return
    import time as _tm

    import yvsai.commands as C

    lines = []
    for r in rows:
        when = _tm.strftime("%H:%M:%S", _tm.localtime(r.get("t", 0)))
        kind_ = r.get("kind", "?")
        rest = {k: v for k, v in r.items() if k not in ("t", "kind", "s")}
        lines.append(
            f"  {LOG_MARKS.get(kind_, ' ')} {when} {kind_:<14} {rest}"
        )
    lines += ["", f"  {tracer.size() // 1024} KB · {tracer.path()}"]
    C.show_panel(app, "log", lines)


LOG_RECENT = 500
# The bare form's own count, which the field holds as it opens.
LOG_SHOWN = 30


def _a_number_of_rows(text: str) -> int:
    try:
        n = int(str(text).strip())
    except ValueError:
        raise ValueError("a whole number of rows, such as 100") from None
    if n < 1:
        raise ValueError("one row at least")
    return n


def _log_spec(recent: list[dict]):
    """Bare `/log`: how many of the newest rows to show, then each kind the
    recent trace holds with its count, most first."""
    import re
    from collections import Counter

    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    counts = Counter(
        str(r.get("kind", "")) for r in recent if isinstance(r, dict)
    )
    kinds = sorted(
        (
            k
            for k in counts
            if re.fullmatch(r"[A-Za-z0-9_.:-]+", k) and not k.isdigit()
        ),
        key=lambda k: (-counts[k], k),
    )
    rows = [
        D.Row(
            "recent",
            "The newest rows",
            D.TEXT,
            help=f"The last N rows of every kind, newest last; "
            f"{LOG_SHOWN} is what /log showed bare.",
            # Empty, and drawn as nothing: a field holding 30 sent
            # nothing on Enter, a value equal to the one in force
            # being no change.
            get=lambda: "",
            show=lambda _v: "",
            check=_a_number_of_rows,
            line=lambda v: f"/log {v}",
            placeholder="How many rows, such as 100",
            complete=lambda t: [
                (str(k), f"the last {k} rows")
                for k in (30, 100, 500)
                if str(k).startswith(t.strip())
            ],
            closes=True,
            group="Recent",
        )
    ]
    for k in kinds:
        n = counts[k]
        mark = LOG_MARKS.get(k, "")
        rows.append(
            D.Row(
                k,
                f"{mark} {k}" if mark else k,
                D.PICK,
                help=f"The last {min(n, LOG_SHOWN)} {k} rows, newest last.",
                tail=W.count(n, "row"),
                line=lambda _v, k=k: f"/log {k}",
                closes=True,
                group="By kind",
            )
        )
    return D.Spec(
        "Log",
        [("", rows)],
        subtitle=f"the last {W.count(len(recent), 'row')}",
        placeholder="Search kinds…",
        about="What the program did, from its trace: a call, a card, an "
        "error, a link opened.",
    )
