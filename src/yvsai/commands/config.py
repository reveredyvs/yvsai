"""Config commands."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.ui import render
from yvsai.ui import setrow
from yvsai.ui import status
from yvsai import paths
from yvsai.backend import providers as prov
from yvsai.core import changes
from yvsai.core.params import ALL, PRESETS, SERVER
from yvsai.store import settings as store
from yvsai.tools.registry import registry


@command(
    "params",
    "show every parameter and its value",
    group="config",
    view=True,
    live=True,
)
def cmd_params(app, arg: str = ""):
    """Every parameter and its value, in a panel."""
    import yvsai.commands as C

    C.show_panel(app, "params", status.param_lines(app))


def _set_rows(app) -> list[Item]:
    """Every parameter, with its current value and its help beside it, and a
    third level of fixed values where the parameter has them."""
    rows = []
    for k, v in sorted(app.settings.items()):
        if k.startswith("_"):
            continue
        p = ALL.get(k)
        # The value as `/set` takes it (`on`, not Python's `True`).
        said = setrow.word(v, p.unit, p.words) if p is not None else str(v)
        hint = f"{said} — {p.help}" if p is not None and p.help else said
        if p is not None and p.choices:
            fixed = [Item(str(c)) for c in p.choices]
            rows.append(
                Item(k, hint=hint, choices=lambda _a, _f=fixed: list(_f))
            )
        else:
            rows.append(Item(k, hint=hint, prompt=f"new value for {k}"))
    return rows


@command(
    "set",
    "every parameter in a dialog, or /set <param> <value>",
    group="config",
    choices=lambda app: _set_rows(app),
    dialog=True,
    switch=lambda arg: len(arg.split(maxsplit=1)) == 2,
    dialog_on=lambda arg: len(arg.split(maxsplit=1)) == 1,
)
def cmd_set(app, arg: str = "") -> None:
    t, R = app.t, render
    bits = arg.split(maxsplit=1)
    if len(bits) < 2:
        if _open_settings(app, bits[0] if bits else ""):
            return
        R.error("usage: /set <param> <value>", t)
        return
    name, raw = bits[0], bits[1]
    p = ALL.get(name)
    if p is None:
        near = [k for k in ALL if name in k][:6]
        R.error(
            f"no parameter {name!r}"
            + (f" — near: {', '.join(near)}" if near else ""),
            t,
        )
        return
    # `""` is the empty text.
    if raw.strip() in ('""', "''"):
        raw = ""
    try:
        val = p.coerce(raw)
    except ValueError as e:
        # Named, always. A typed change leaves no card now, so the
        # error is the only line on screen saying which setting
        # refused.
        said = str(e)
        if not said.startswith(f"{name}:"):
            said = f"{name}: {said}"
        R.error(said, t)
        return
    # A setting another command owns is that command's to put in force.
    if not changes._same(app.settings.get(name, p.default), val):
        try:
            from yvsai.core import plugin_hooks

            project = name in getattr(store, "_project_keys", ())
            proj = paths.project_settings_file() if project else None
            why = plugin_hooks.config_change(
                app,
                "project_settings" if proj is not None else "user_settings",
                str(proj or store.config_file()),
                name,
            )
        except Exception:  # noqa: BLE001
            why = ""
        if why:
            plugin_hooks.refusal_row(t, why)
            return
    owner = _OWNED.get(name)
    if owner is not None:
        owner(app, val)
        return
    old = app.settings.get(name, p.default)

    if changes._same(old, val):
        changes.changed(app, name, old, val, unit=p.unit, words=p.words)
        return
    app.settings[name] = val
    store.save_settings(app.settings)
    if name.startswith("sandbox"):
        from yvsai.core import sandbox as _sb

        _sb.configure(
            str(app.settings.get("sandbox", "off") or "off"),
            str(app.settings.get("sandbox_write", "") or ""),
            str(app.settings.get("sandbox_delegation", "deny") or "deny"),
            secrets=str(app.settings.get("sandbox_hide", "") or ""),
            read=str(app.settings.get("sandbox_read", "") or ""),
        )
    if name == "approve_reads":
        walk = getattr(app, "gate_tools", None)
        if walk is not None:
            walk()
    if name in ("light", "ground", "motion", "text_weight"):
        from yvsai.commands.system import apply_look

        apply_look(app)
    tail = ""
    if p.kind == SERVER:
        tail = "restart to apply"
    elif name == "banner":
        tail = "next start or /new"
    note = p.warn if p.should_warn(val) else ""
    if name == "max_tokens" and not note:
        note = _past_out_limit(app, val)
    changes.changed(
        app,
        name,
        old,
        val,
        unit=p.unit,
        words=p.words,
        tail=tail,
        note=note,
    )


def _past_out_limit(app, val) -> str:
    """A cap above the model's own output limit, said under its row."""
    remote = getattr(app, "remote", None)
    try:
        lim = remote.facts().get("out_limit") if remote is not None else 0
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(lim, int) or lim <= 0:
        return ""
    if not isinstance(val, int) or val <= lim:
        return ""
    return f"this model's limit is {lim:,} tokens; no more is written"


# -- the settings dialog ------------------------------------------------

SAFETY = frozenset(
    {
        "permission_mode",
        "sandbox",
        "sandbox_delegation",
        "sandbox_hide",
        "sandbox_read",
        "sandbox_write",
        "trust_read_only",
        "approve_reads",
    }
)

# The tabs, in their order. Twenty-one groups do not fit a tab strip, so each
# group is placed by hand below and a test holds every parameter to a tab.
SET_TABS = ("safety", "sampling", "server", "behaviour", "look", "memory")
_GROUP_TAB = {
    "core": "sampling",
    "dynatemp": "sampling",
    "penalties": "sampling",
    "dry": "sampling",
    "xtc": "sampling",
    "mirostat": "sampling",
    "generation": "sampling",
    "thinking": "sampling",
    "safety": "behaviour",
    "cadence": "behaviour",
    "agents": "behaviour",
    "cache": "behaviour",
    "voice": "behaviour",
}
# Parameters whose group says less than their subject does.
_LOOK = frozenset(
    {
        "light",
        "ground",
        "motion",
        "banner",
        "sounds",
        "sound_after",
        "hooks",
        "stream_thinking",
        "screen_watch",
        "feed",
    }
)
_MEMORY = frozenset(
    {
        "stage_memory",
        "embeddings",
        "compaction_salience",
        "pages_memory",
        "auto_learn",
        "dream",
        "dream_model",
        "autocompact",
        "compact_at",
        "loop_compact_at",
    }
)


def set_tab(p) -> str:
    """The dialog tab a parameter sits on."""
    if p.name in SAFETY:
        return "safety"
    if p.kind == SERVER:
        return "server"
    if p.name in _LOOK:
        return "look"
    if p.name in _MEMORY:
        return "memory"
    return _GROUP_TAB[p.group]


def set_line(name: str, v) -> str:
    """The line a user types for a value: `/set name value`."""
    if isinstance(v, bool):
        v = "on" if v else "off"
    elif v is None or v == "":
        v = '""'
    return f"/set {name} {v}"


# Steps a number may not be guessed: where the scale is a fixed set of
# meaningful values, they are written down.
_NUMBER_STEPS = {
    "max_tokens": (-1, 1024, 4096, 8192, 16384, 32768, 65536),
    "seed": (-1, 0, 1, 42),
    "port": (8080, 8081, 8082, 8090),
}


def presets(p) -> list:
    """A number's steps, inside its range: the default, and halves and doubles
    of it, the range's ends, or for a short range every value."""
    d = p.default
    lo, hi = p.lo, p.hi
    if p.name in _NUMBER_STEPS:
        cand = set(_NUMBER_STEPS[p.name])
    elif p.type is float:
        if lo is not None and hi is not None:
            span = hi - lo
            cand = {lo + span * f for f in (0, 0.1, 0.25, 0.5, 0.75, 1)}
        elif d and d > 0:
            cand = {d / 4, d / 2, d * 2, d * 4}
        else:
            cand = {0.0, 0.25, 0.5, 1.0, 2.0}
    elif lo is not None and hi is not None and hi - lo <= 20:
        cand = set(range(int(lo), int(hi) + 1))
    elif lo is not None and hi is not None and hi - lo <= 100:
        cand = {lo, hi, *range((int(lo) // 10 + 1) * 10, int(hi), 10)}
    elif d and d > 0:
        cand = {d // 4, d // 2, d * 2, d * 4}
    else:
        cand = {0, 1, 2, 4, 8, 16}
    cand.add(d)
    if lo is not None:
        cand.add(lo)
    if hi is not None and p.name not in _NUMBER_STEPS:
        cand.add(hi)
    out = set()
    for x in cand:
        x = round(float(x), 4) if p.type is float else int(x)
        if lo is not None and x < lo:
            continue
        if hi is not None and x > hi:
            continue
        out.add(x)
    return sorted(out)


def _words(text: str) -> set[str]:
    return set(str(text or "").split())


def _list_change(name: str, old, new) -> str:
    """What a path list's change opens or closes, by its own words."""
    gone = sorted(_words(old) - _words(new))
    came = sorted(_words(new) - _words(old))
    verb = {
        "sandbox_read": ("opens to reads", "closes to reads"),
        "sandbox_write": ("opens to writes", "closes to writes"),
        "sandbox_hide": ("hides from fenced commands", "shows again"),
    }[name]
    said = []
    if came:
        said.append(f"{verb[0]}: {' '.join(came)}")
    if gone:
        said.append(f"{verb[1]}: {' '.join(gone)}")
    if not said:
        return f"{name}: the same paths in another order; nothing moves."
    return f"{name} {'; '.join(said)}."


_SAYS = {
    "sandbox": {
        "off": "shell commands run unfenced, reading and writing "
        "anywhere you can",
        "workspace": "shell commands write only the working folder and "
        "the sandbox's lists, and read only what the read list allows",
        "readonly": "shell commands read anything and write only the "
        "session scratch",
    },
    "sandbox_delegation": {
        "allow": "a fenced command may open a unix socket, which is how "
        "it reaches docker, ssh and their kind",
        "deny": "a fenced command may open no unix socket, its own included",
    },
    "trust_read_only": {
        True: "a command the read-only safelist vouches for runs without "
        "asking in manual mode",
        False: "every shell command asks in manual mode, reads included",
    },
    "approve_reads": {
        True: "every read tool asks before it runs",
        False: "read tools run without asking, as they ship",
    },
}


def safety_change(name: str, old, new) -> str | None:
    """The sentence a change to a safety row is asked with: from what, to what,
    and what that opens or closes."""
    if name not in SAFETY:
        return None
    if name in ("sandbox_read", "sandbox_write", "sandbox_hide"):
        return _list_change(name, old, new)
    if name == "permission_mode":
        import yvsai.commands as C

        mode = C.get("mode")
        says = (mode.verbs if mode is not None else {}).get(str(new), "")
    else:
        says = _SAYS.get(name, {}).get(new, "")

    def word(v):
        return ("on" if v else "off") if isinstance(v, bool) else str(v)

    head = f"{name}: {word(old)} → {word(new)}"
    return f"{head}. {says[:1].upper()}{says[1:]}." if says else f"{head}."


def _param_value(app, p):
    """The value in force."""
    if p.name == "permission_mode":
        from yvsai.tools import permissions

        return permissions.approvals.session_mode
    return app.settings.get(p.name, p.default)


def _param_row(app, p):
    from yvsai.ui import dialog as D

    name = p.name

    def note() -> str:
        said = []
        if name in store._project_keys:
            said.append("saved in this project's settings")
        if p.kind == SERVER:
            said.append("/restart to apply")
        if name == "banner":
            said.append("drawn so at the next start or /new")
        return " · ".join(said)

    common = dict(
        help=p.help,
        get=lambda: _param_value(app, p),
        default=p.default,
        line=lambda v: set_line(name, v),
        confirm=(lambda o, n: safety_change(name, o, n))
        if name in SAFETY
        else None,
        note=note,
        live=False,
        words=f"{p.group} {name}",
    )
    # The row says the setting in words; its key is the name, which is what
    # the line composes and what a search still finds.
    label = p.label or name
    if p.type is bool:
        return D.Row(name, label, D.TOGGLE, **common)
    if p.choices:
        vals = [
            c for c in p.choices if not (c == "off" and "none" in p.choices)
        ]
        return D.Row(name, label, D.CHOICE, values=vals, **common)
    if p.type in (int, float):
        return D.Row(
            name, label, D.NUMBER, values=presets(p), check=p.coerce, **common
        )
    return D.Row(name, label, D.TEXT, check=p.coerce, **common)


def settings_spec(app, start: str = "", filter: str = ""):
    """Every parameter, on its tab, in the table's own order."""
    from yvsai.ui import dialog as D

    tabs: dict[str, list] = {t: [] for t in SET_TABS}
    for p in ALL.values():
        tabs[set_tab(p)].append(_param_row(app, p))
    return D.Spec(
        "Settings",
        [(t, rows) for t, rows in tabs.items() if rows],
        start=start,
        filter=filter,
        about="Each change saves as it is made; a safety row asks first.",
        subtitle=f"{len(ALL)} settings",
        placeholder="Search settings…",
    )


def _open_settings(app, word: str = "") -> bool:
    """Open the dialog, on `word`'s row or filtered by it."""
    import yvsai.commands as C

    exact = word in ALL
    return C.open_dialog(
        app,
        lambda: settings_spec(
            app, start=word if exact else "", filter="" if exact else word
        ),
    )


def _to_advisor(app, val) -> None:
    from yvsai.commands.advisor import cmd_advisor

    cmd_advisor(app, "on" if val else "off")


def _to_mode(app, val) -> None:
    from yvsai.commands.tools import apply_mode

    apply_mode(app, str(val))


def _to_learning(app, val) -> None:
    from yvsai.commands.learning import cmd_auto_learn

    cmd_auto_learn(app, str(val))


def _to_telemetry(app, val) -> None:
    from yvsai.commands.telemetry import set_level

    set_level(app, val)


def _to_workflows(app, val) -> None:
    # The switch's one door: the tool taken out or put back, not only the
    # file written (`workflow.set_mode`).
    from yvsai.core import workflow

    workflow.set_mode(app, str(val))


def _to_workflow_size(app, val) -> None:
    from yvsai.commands.workflows import _size

    _size(app, str(val))


def _to_telegram_rich(app, val) -> None:
    """The phone daemon reads `rich` from telegram.json, never from
    settings.json, so a setting written to the settings file alone would be one
    no daemon ever read."""
    from yvsai.store import telegram as tgstore

    val = bool(val)
    old = bool(app.settings.get("telegram_rich", True))
    app.settings["telegram_rich"] = val
    store.save_settings(app.settings)
    cfg = tgstore.load()
    if cfg.get("rich") is not val:
        cfg["rich"] = val
        tgstore.save(cfg)
    changes.changed(
        app,
        "telegram_rich",
        old,
        val,
        tail="next daemon start",
        meaning="answers go to the user's phone as rich messages first"
        if val
        else "answers go to the user's phone as HTML first",
    )


# The settings a command of their own puts in force. See cmd_set.
_OWNED = {
    "advisor_enabled": _to_advisor,
    "permission_mode": _to_mode,
    "auto_learn": _to_learning,
    "telemetry": _to_telemetry,
    "workflows": _to_workflows,
    "workflow_size": _to_workflow_size,
    # Read by the phone daemon from telegram.json, so written there too.
    "telegram_rich": _to_telegram_rich,
}


def _presets(_app) -> list[Item]:
    """Straight off PRESETS, so a new preset appears here for free."""
    return [
        Item(n, hint=", ".join(f"{k}={v}" for k, v in PRESETS[n].items())[:44])
        for n in PRESETS
    ]


# What each preset is for, beside its name; what it sets is the description
# under the list, which at eighty columns holds two rows and no more.
_PRESET_FOR = {
    "chat": "For conversation",
    "coding": "For code, where names repeat",
    "precise": "For the same answer each time",
    "creative": "For writing: hotter, more words",
    "anti-loop": "For a model stuck repeating itself",
}


def _named(label: str) -> str:
    """A setting's label inside a sentence: lower case, unless its first word
    is a short form that stays upper case (DRY, XTC)."""
    first = label.split(" ", 1)[0]
    if first.isupper() and len(first) > 1:
        return label
    return label[:1].lower() + label[1:]


def _preset_said(name: str) -> str:
    """Every value the preset sets, in /set's words."""
    from yvsai.ui import setrow

    sets = ", ".join(
        f"{_named(ALL[k].label)} {setrow.word(v, ALL[k].unit, ALL[k].words)}"
        for k, v in PRESETS[name].items()
    )
    return f"Sets {sets}."


def _in_force(app, name: str) -> bool:
    return all(
        changes._same(app.settings.get(k, ALL[k].default), v)
        for k, v in PRESETS[name].items()
    )


def _preset_spec(app):
    """The presets as a list, `✓` on the one whose every value is in force and
    the highlight on it; each row says what it is for and everything it sets.
    """
    from yvsai.ui import dialog as D

    rows = [
        D.Row(
            name,
            name.capitalize(),
            D.PICK,
            help=_preset_said(name),
            tail=_PRESET_FOR.get(name, ""),
            get=lambda name=name: _in_force(app, name),
            line=lambda _v, name=name: f"/preset {name}",
            closes=True,
            live=False,
        )
        for name in PRESETS
    ]
    on = next((n for n in PRESETS if _in_force(app, n)), "")
    return D.Spec(
        "Presets",
        [("", rows)],
        start=on,
        subtitle=f"{len(PRESETS)} presets",
        placeholder="Search presets…",
    )


@command(
    "preset",
    "a sampling preset — chat | coding | precise | creative | anti-loop",
    group="config",
    choices=_presets,
    free=True,
    view=True,
    dialog=True,
    switch=lambda arg: arg.strip() in PRESETS,
)
def cmd_preset(app, arg: str = ""):
    t, R = app.t, render
    import yvsai.commands as C

    if not arg and C.open_dialog(app, lambda: _preset_spec(app)):
        return
    if arg in PRESETS:
        moved = {
            k: v
            for k, v in PRESETS[arg].items()
            if not changes._same(app.settings.get(k, ALL[k].default), v)
        }
        if not moved:
            R.info(f"preset {arg} is already in force", t)
            return
        was = {k: app.settings.get(k, ALL[k].default) for k in moved}
        app.settings.update(PRESETS[arg])
        store.save_settings(app.settings)
        for k, v in moved.items():
            changes.changed(
                app,
                k,
                was[k],
                v,
                unit=ALL[k].unit,
                words=ALL[k].words,
                tail=f"preset {arg}",
            )
    elif arg:
        R.error(f"no preset {arg!r} — presets: {' '.join(PRESETS)}", t)
    else:
        R.info("presets: " + " ".join(PRESETS), t)


@command(
    "soul",
    "who this assistant is: the system prompt in ~/.yvsai/soul.md",
    group="config",
    aliases=("sys",),
    verbs={
        "show": "print the soul as the model receives it",
        "edit": "open the system prompt file in your editor",
        "set": "replace it with what follows",
        "reset": "restore the shipped soul, dropping your edits",
        "path": "the file to edit it in, outside yvsai",
    },
    confirm=["set"],
    view=True,
    lists=("show", "path"),
    dialog=True,
)
def cmd_soul(app, arg: str = ""):
    """The system prompt, which lives in ~/.yvsai/soul.md."""
    t, R = app.t, render
    from yvsai.store import soul
    import yvsai.commands as C

    verb = (arg or "").partition(" ")[0].strip().lower()
    if not verb and C.open_dialog(app, lambda: _soul_spec(app)):
        return

    if verb == "edit":
        app.edit_system_prompt()
        return
    if verb == "show":
        R.console().print(soul.store.text() or "(empty)", markup=False)
        return
    if verb == "path":
        R.console().print(f"  [{t.muted}]{soul.store.path()}[/]")
        return
    if verb == "reset":
        path = soul.store.reset()
        app._on_prompt_change()
        R.ok(f"soul reset · {path}", t)
        return
    if verb == "set":
        # An explicit verb, and the dispatcher asks first.
        text = arg.partition(" ")[2].strip()
        if not text:
            R.error("usage: /soul set <text>", t)
            return
        soul.store.write(text)
        app._on_prompt_change()
        R.ok(f"soul set · {soul.store.stats()['tokens']} tokens", t)
        return

    st = soul.store.stats()
    if st["error"]:
        R.warn(st["error"], t)
    R.console().print(soul.store.text() or "(empty)", markup=False)
    R.console().print(
        f"\n  [{t.muted}]{st['tokens']} tokens · {st['path']}[/]",
        no_wrap=True,
        overflow="ignore",
        crop=True,
    )
    # The soul is not the whole prompt, and the difference is the usual
    # surprise: rules the user never wrote, arriving from elsewhere.
    R.console().print(
        f"  [{t.muted}]environment, harness, memory, skills, mcp and lessons "
        f"are appended · /context[/]",
        no_wrap=True,
        overflow="ignore",
        crop=True,
    )
    R.info("/soul edit · /soul reset", t)


# Helpers below the handler, never between it and its decorator: a function
# there is what `@command` would register.

# How much of the soul its page shows: the opening, which is what says who the
# assistant is, and a count of the rest.
_SOUL_LINES = 5


def _soul_page(st: dict, text: str):
    """Where the soul lives, how big it is and how it begins."""
    from yvsai.tools import rows as tool_rows
    from yvsai.ui import dialog as D

    lines = text.splitlines()
    size = f"{st['tokens']} tokens · {len(lines)} line"
    size += "" if len(lines) == 1 else "s"
    facts = [("File", tool_rows.home(st["path"])), ("Size", size)]
    if st.get("comment_chars"):
        facts.append(
            ("Comments", f"{st['comment_chars']:,} characters, never sent")
        )
    if st.get("error"):
        facts.append(("Problem", st["error"]))
    code = lines[:_SOUL_LINES] or ["(empty)"]
    if len(lines) > _SOUL_LINES:
        rest = len(lines) - _SOUL_LINES
        code.append(f"… {rest} more line{'s' if rest != 1 else ''}")
    return D.Page(
        D.DETAIL,
        "soul.md",
        subtitle=f"{st['tokens']} tokens",
        facts=facts,
        code=code,
        tabs=[
            (
                "",
                [
                    D.Row(
                        "show",
                        "Show it whole",
                        D.ACTION,
                        help="The whole soul, as the model receives it. "
                        "The rest of the prompt is added after it; /context "
                        "shows all of it.",
                        line=lambda _v: "/soul show",
                        closes=True,
                        live=False,
                    ),
                    D.back_row(),
                ],
            )
        ],
    )


def _soul_check(text: str) -> str:
    text = text.strip()
    if not text:
        raise ValueError("write the new soul, or Esc to keep the old one")
    return text


def _soul_spec(app):
    """The soul as a small page of rows: where it lives beside the first, whose
    page shows its size and how it begins; then editing it, replacing it on a
    field and resetting it."""
    from yvsai.store import soul
    from yvsai.tools import rows as tool_rows
    from yvsai.ui import dialog as D

    st = soul.store.stats()
    text = soul.store.text()
    rows = [
        D.Row(
            "show",
            "Read it",
            D.ACTION,
            help="Where it lives, how big it is and how it begins.",
            tail=tool_rows.home(st["path"]),
            page=lambda: _soul_page(st, text),
        ),
        D.Row(
            "edit",
            "Edit in your editor",
            D.ACTION,
            help="Opens soul.md in your editor; the next request sends "
            "what you save.",
            line=lambda _v: "/soul edit",
            closes=True,
            live=False,
        ),
        D.Row(
            "set",
            "Replace it",
            D.TEXT,
            help="Writes new text over the whole soul; asked first.",
            show=lambda _v: "",
            check=_soul_check,
            line=lambda v: f"/soul set {v}",
            closes=True,
            live=False,
        ),
        D.Row(
            "reset",
            "Reset to the shipped soul…",
            D.ACTION,
            help="Puts the soul yvsai ships back, dropping your edits.",
            confirm=lambda _o, _n: (
                "Reset the soul? Your edits to it are "
                "dropped and the shipped soul is put back."
            ),
            line=lambda _v: "/soul reset",
            closes=True,
            live=False,
        ),
    ]
    return D.Spec(
        "Soul",
        [("", rows)],
        subtitle=f"{st['tokens']} tokens",
        placeholder="Search…",
    )


# The picker offers the scale from `none` up
_THINK = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@command(
    "think",
    "how hard to think, no restart — none|minimal|low|medium|high|xhigh|max",
    group="config",
    choices=lambda app: [
        Item(
            n,
            label=("→ " if _rz_norm(app.settings.get("think")) == n else "  ")
            + n,
            hint="current" if _rz_norm(app.settings.get("think")) == n else "",
        )
        for n in _THINK
    ],
    free=True,
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: bool(arg.strip()),
)
def cmd_think(app, arg: str = ""):
    t, R = app.t, render
    from yvsai.core import reasoning as rz
    import yvsai.commands as C

    if not arg and C.open_dialog(app, lambda: _think_spec(app)):
        return True
    caps = app._reasoning_caps()
    if not arg:
        cur = rz.normalize(app.settings.get("think", "none"))
        R.info(f"think = {cur}", t)
        # On a hosted endpoint, say what actually goes out and name the
        # provider when it carries its own level.
        remote = getattr(app, "remote", None)
        if remote is not None:
            owner = remote.name if getattr(remote, "think", "") else ""
            cap = app.settings.get("max_tokens", -1)
            R.info(
                rz.explain_hosted(
                    rz.effective(app.settings, remote), cap=cap, owner=owner
                ),
                t,
            )
        else:
            R.info(rz.explain(cur, caps), t)
            R.info(f"this model understands: {caps.describe()}", t)
        R.info("levels: " + " ".join(rz.LEVELS), t)
        return True
    lvl = rz.parse(arg)
    if lvl is None:
        R.error(f"no level {arg.strip()!r} — levels: {' '.join(rz.LEVELS)}", t)
        return True
    old = rz.normalize(app.settings.get("think", "none"))
    if lvl == old:
        changes.changed(app, "think", old, lvl)
        return True
    app.settings["think"] = lvl
    store.save_settings(app.settings)
    # No restart: llama-server takes these per request.
    p = ALL["think"]
    remote = getattr(app, "remote", None)
    try:
        if remote is not None:
            owner = remote.name if getattr(remote, "think", "") else ""
            means = rz.explain_hosted(
                rz.effective(app.settings, remote),
                cap=app.settings.get("max_tokens", -1),
                owner=owner,
            )
        else:
            means = rz.explain(lvl, caps).split("  ⚠", 1)[0]
    except Exception:  # noqa: BLE001
        means = ""
    note = p.warn if p.should_warn(lvl) else ""
    kind, have = _think_fit(app)
    tail = ""
    if kind == "none" and lvl != "none":
        note = "thinking does not apply to this model"
    elif kind == "levels" and (sent := rz.nearest(lvl, have)) != lvl:
        tail = f"sent as {sent}"
    changes.changed(
        app,
        "think",
        old,
        lvl,
        tail=tail,
        note=note,
        meaning=means,
    )


def _think_fit(app) -> tuple[str, list[str]]:
    """What the hosted model in use says of thinking, off the public list."""

    remote = getattr(app, "remote", None)
    if remote is None:
        try:
            have = list(app._reasoning_caps().levels)
        except Exception:  # noqa: BLE001
            have = []
        return ("levels", have) if have else ("", [])
    return _fit_of(remote, "")


def _fit_of(remote, model: str) -> tuple[str, list[str]]:
    """`_think_fit` for one model of one provider: what `/model`'s dial asks of
    every row, where `/think` asks of the model in use."""
    from yvsai.core import reasoning as rz

    try:
        fact = remote.facts(model) if remote is not None else {}
    except Exception:  # noqa: BLE001
        fact = {}
    if fact.get("reasoning") is False:
        return "none", []
    have = [e for e in fact.get("efforts") or () if e in rz.LEVELS]
    if have:
        return "levels", have
    if fact.get("think_toggle"):
        return "toggle", []
    return "", []


def think_levels(app, remote, model: str) -> list[str]:
    """The levels a model has, lowest first: its own with `none` under them,
    off and on where it only toggles, none for a model that does not think, and
    every level where nothing is stated."""
    from yvsai.core import reasoning as rz

    kind, have = _fit_of(remote, model)
    if kind == "none":
        return []
    if kind == "levels":
        return ["none"] + [n for n in _THINK if n in have and n != "none"]
    if kind == "toggle":
        cur = rz.effective(getattr(app, "settings", {}), remote)
        return ["none", cur if cur != "none" else "medium"]
    return list(_THINK)


def _think_spec(app):
    """The effort slider: the levels from Faster to Smarter, the one in force
    under the ▲, a sentence for the one highlighted."""
    from yvsai.core import reasoning as rz
    from yvsai.ui import dialog as D
    from yvsai.ui import slider as S

    remote = getattr(app, "remote", None)

    def now() -> str:
        return rz.effective(app.settings, remote)

    # The levels this model has, where the public list says: its own, on
    # and off, or none at all.
    kind, have = _think_fit(app)
    levels: list[tuple[str, str]] = [(n, n) for n in _THINK]
    if kind == "levels":
        levels = [("none", "none")] + [
            (n, n) for n in _THINK if n in have and n != "none"
        ]
    elif kind == "toggle":
        cur = now()
        levels = [("none", "off"), (cur if cur != "none" else "medium", "on")]
    elif kind == "none":
        # Nothing to choose: the panel says so and draws no slider.
        levels = []

    def said(n: str, label: str) -> str:
        return S.SAID_ON if label == "on" else S.SAID.get(n, "")

    rows = [
        D.Row(
            n,
            label,
            D.PICK,
            help=said(n, label),
            get=lambda n=n: now() == n,
            line=lambda _v, n=n: "" if now() == n else f"/think {n}",
            closes=True,
        )
        for n, label in levels
    ]
    owner = getattr(remote, "think", "") if remote is not None else ""
    note = ""
    if owner:
        note = f"{remote.name} carries its own level, {owner}, over this one."
        about = note
    elif kind == "none":
        about = "This model does not think, so thinking does not apply."
    elif kind == "toggle":
        about = "This model's thinking is on/off only. No restart."
    elif kind == "levels":
        about = "The levels this model has. No restart."
    else:
        about = "How hard to think. No restart: it goes with every request."
    start = rz.nearest(now(), have) if kind == "levels" else now()
    # "use and save": `/think` writes settings.json, and the key line says
    # so rather than promise a session-only change it does not make.
    return D.Spec(
        "Effort",
        [("levels", rows)],
        start=start,
        about=about,
        slider=True,
        use="use and save",
        note=note,
        side=lambda _w: _ultrawork_rows(app),
        side_width=_ULTRAWORK_CELLS,
        on_tab=lambda: _ultrawork_toggle(app),
        under=lambda: _ultrawork_under(app),
    )


# The slider's right-hand column: the workflows switch, its state as a word and
# the key under it.
_ULTRAWORK_STYLE = {
    "off": "class:card.note",
    "on": "class:card.pick",
    "ultrawork": "class:status.warn",
}
_ULTRAWORK_CELLS = len("Ultrawork ultrawork")
ULTRAWORK_UNDER = "Ultrawork: workflows on every task"


def _ultrawork_rows(app) -> list:
    from yvsai.core import workflow

    now = workflow.mode(getattr(app, "settings", None))
    return [
        [
            ("", "Ultrawork "),
            (_ULTRAWORK_STYLE.get(now, ""), now),
        ],
        [("class:card.note", "Tab to toggle")],
    ]


def _ultrawork_toggle(app) -> None:
    """Tab in the slider: the next of off, on, ultrawork, through the one door
    the switch has (`workflow.set_mode`), which saves it, moves the tool and
    draws its Set row."""
    from yvsai.core import changes, workflow

    now = workflow.mode(getattr(app, "settings", None))
    nxt = workflow.next_mode(now)
    steps = getattr(app, "_steps", None)
    if steps is None:
        workflow.set_mode(app, nxt)
        return
    line = f"/workflows {nxt}"
    steps.sent(line)
    steps.take(line)
    items: list = []
    try:
        with changes.collecting(quiet=True) as items:
            workflow.set_mode(app, nxt)
    finally:
        steps.done(line, items)


def _ultrawork_under(app) -> str:
    from yvsai.core import workflow

    if workflow.mode(getattr(app, "settings", None)) == "ultrawork":
        return ULTRAWORK_UNDER
    return ""


def _rz_norm(v) -> str:
    from yvsai.core import reasoning as rz

    return rz.normalize(v)


# /thinking is retired. It folded the last reasoning block, which is what ^R
# does.


def _config_tabs(app):
    """Where it lives, and what it may do without asking."""
    from yvsai.store.db import db as _db
    from yvsai.tools import permissions as _perm

    rows = list(paths.describe())
    # Derived, not eleven. "mcp servers" is exactly eleven characters, so a
    # fixed :<11 left no gap at all and the row read "mcp serversmcp.json".
    pad = max((len(lb) for lb, _ in rows), default=8) + 2
    where = [f"  {paths.home()}", ""]
    for label, path in rows:
        exists = path.exists()
        extra = ""
        if label == "database" and exists:
            extra = f"  ({_db().size_bytes() // 1024} KB)"
        short = str(path).replace(str(paths.home()) + "/", "")
        where.append(
            f"  {'•' if exists else '◦'} {label:<{pad}}{short}{extra}"
        )
    where += [
        "",
        "  nothing is written to the directory you run from;"
        " YVSAI_HOME moves this root",
        "",
        f"  {'api keys':<{pad + 2}}{prov.secrets.backend()}",
    ]

    free, gated = [], []
    for name, tool in sorted(registry.tools.items()):
        (gated if getattr(tool, "dangerous", False) else free).append(name)
    perms = [
        f"  free     {', '.join(free) or '—'}",
        f"  gated    {', '.join(gated) or '—'}",
        "",
    ]
    from yvsai.ui import banner as _banner

    perms.append(f"  ⛨ sandbox {_banner.fence_line(app)}")
    perms.append(
        "  ⧫ every tool asks first"
        if app.settings.get("approve_reads")
        else "  ◦ read-only tools run unprompted"
        " · /set approve_reads on gates them"
    )
    if _perm.approvals.session_yolo or _perm._YOLO_FROZEN:
        # The one row here that is a warning rather than a fact.
        perms.append("  ⚠ YOLO active — approvals skipped")
    s_ = _perm.approvals.summary()
    if any(s_.values()):
        perms += ["", "  approved"]
        for k in ("session", "always", "commands"):
            for v in s_[k]:
                perms.append(f"    {k:<9}{v}")
    return [("storage", where), ("permissions", perms)]


@command(
    "config",
    "where everything is stored, and what runs without asking",
    group="config",
    panel=True,
    view=True,
    live=True,
    dialog=True,
)
def cmd_config(app, arg: str = ""):
    """Two tabs: the files, each a page with where it is and what it holds, and
    the permissions, each a page saying where it is changed."""
    import yvsai.commands as C

    if C.open_dialog(app, lambda: _config_spec(app)):
        return
    tabs = _config_tabs(app)
    screen = getattr(app, "screen", None)
    if screen is None:
        for _name, rows in tabs:
            for ln in rows:
                render.console().print(render.esc(ln), no_wrap=True)
        return
    screen.show_aside("config", "", rows=C.PANEL_ROWS, wrap=False, tabs=tabs)


# Helpers below the handler, never between it and its decorator: a function
# there is what `@command` would register.

# What each of `paths.describe()`'s entries holds, in a sentence. A label with
# none is still listed, and says where it lives instead.
_HOLDS = {
    "soul": "Who the assistant is: the text every request opens with.",
    "project soul": "This project's addition to the soul.",
    "project settings": "The settings this project pins over your own.",
    "settings": "Every value /set changes, where it differs from the "
    "shipped one.",
    "providers": "The hosted providers and their models; their keys live "
    "in the keyring.",
    "allowlist": "What you approved with “always”: commands and "
    "tools that no longer ask.",
    "mcp servers": "The MCP servers started at every start, and how.",
    "hooks": "Your programs run on five events: a question, an approval, "
    "a turn's end, a start and an end.",
    "mcp env": "The environment every MCP server is started with.",
    "telegram": "The phone bridge's pairing and settings.",
    "phone daemon": "The phone bridge's own folder: its socket, key and "
    "queue.",
    "phone socket key": "The key that lets a terminal talk to the phone "
    "daemon.",
    "phone topics": "Which phone topic is which terminal.",
    "keys (fallback)": "API keys kept in a file, only where the machine "
    "has no keyring.",
    "goals": "What each conversation is working towards, and its checks.",
    "agents": "The subagents' tree: their briefs, states and reports.",
    "agent types": "Your own subagent types, and any that replace a "
    "built-in one.",
    "themes": "Your skins, and the files /skin new writes.",
    "terminal fits": "The skins fitted to your terminal's background, "
    "kept between starts.",
    "output styles": "Your output styles, which /output-style picks from.",
    "workflows": "Your own workflows, run by name.",
    "workflow runs": "This session's workflow runs, their scripts and "
    "journals.",
    "scheduled tasks": "Your scheduled tasks (/cron), and their logs.",
    "runs not yet told": "Scheduled runs waiting for the next terminal to "
    "say them.",
    "images": "Pictures pasted into the conversation.",
    "database": "Every conversation, its messages and its search index.",
    "memory pages": "Memory about you, read in every project.",
    "project memory": "This project's memory pages.",
    "dreams": "Where the nightly memory pass is up to.",
    "security findings": "What the security review found, and what it has "
    "read.",
    "skills": "Your skills, each a folder with a SKILL.md.",
    "installed programs": "What /server install and /screen install "
    "unpacked: programs this one starts.",
    "downloaded models": "Models fetched with /model pull.",
    "subscription accounts": "The subscription proxy's settings and the "
    "accounts signed in through it.",
    "telemetry": "Counts not yet sent, and the copies of what was.",
    "feedback tickets": "Your feedback tickets and the secret each is read "
    "back with.",
    "doctor": "What the doctor has said, and which terminals are running.",
    "plugins": "Installed plugins, one folder each.",
    "installed plugins": "Which plugins are installed, and which are on.",
    "history": "What you typed, for the up arrow.",
    "server log": "The local model server's output.",
    "cache": "What can be made again: downloads, builds, the shell's scratch.",
}

_LABEL_WORDS = {"mcp": "MCP", "api": "API"}


def _config_label(label: str) -> str:
    words = [_LABEL_WORDS.get(w, w) for w in label.split(" ")]
    first = words[0]
    words[0] = first if first.isupper() else first[:1].upper() + first[1:]
    return " ".join(words)


# Entries a folder's page counts before it says "or more": the cache can hold
# thousands, and the page is built on Enter.
_COUNT_CAP = 1000


def _what_is_there(path) -> tuple[str, str]:
    """(what it is, how big), read off the disk when its page opens."""
    import os

    try:
        if path.is_dir():
            n = 0
            with os.scandir(path) as it:
                for _e in it:
                    n += 1
                    if n >= _COUNT_CAP:
                        break
            more = " or more" if n >= _COUNT_CAP else ""
            return "folder", f"{n:,}{more} entr{'y' if n == 1 else 'ies'}"
        if path.exists():
            kb = path.stat().st_size / 1024
            size = (
                f"{kb:,.0f} KB" if kb >= 1 else f"{path.stat().st_size} bytes"
            )
            return "file", size
    except OSError:
        return "", "could not be read"
    return "", "not made yet"


def _file_page(label: str, path, said: str):
    from yvsai.tools import rows as tool_rows
    from yvsai.ui import dialog as D

    what, size = _what_is_there(path)
    rows = []
    if what:
        rows.append(
            D.Row(
                "open",
                "Open it",
                D.ACTION,
                help="Hands it to your desktop, as a click on its path does.",
                line=lambda _v: f"/open {path}",
                closes=True,
                live=False,
            )
        )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        _config_label(label),
        subtitle=what or "not made yet",
        about=said,
        facts=[("Path", tool_rows.home(path)), ("Holds", size)],
        tabs=[("", rows)],
    )


def _keys_page():
    """Where the API keys are kept."""
    from yvsai.ui import dialog as D

    try:
        where = prov.secrets.backend()
    except Exception as e:  # noqa: BLE001
        where = f"could not be asked ({type(e).__name__})"
    return D.Page(
        D.DETAIL,
        "API keys",
        subtitle="the keyring",
        about="Keys go to the keyring, never a file you can read, unless "
        "the machine has none. /provider key and /mcp token put them "
        "there.",
        facts=[("Kept in", where)],
        tabs=[("", [D.back_row()])],
    )


def _short_path(path, home) -> str:
    """`path` as its row says it: under the home folder, and with a project's
    folder and a session's folded to `…`."""
    from yvsai.tools import rows as tool_rows

    try:
        parts = list(path.relative_to(home).parts)
    except ValueError:
        return tool_rows.home(path)
    if len(parts) > 2 and parts[0] == "projects":
        parts[1] = "…"
        if len(parts) > 4 and parts[2] == "sessions":
            parts[3] = "…"
    return "/".join(parts) or "."


def _file_rows(app) -> list:
    from yvsai.tools import rows as tool_rows
    from yvsai.ui import dialog as D

    home = paths.home()
    out = [
        D.Row(
            "home",
            "Home folder",
            D.ACTION,
            help="Everything below lives here. Nothing is written to the "
            "folder you run from; YVSAI_HOME moves this root.",
            tail=tool_rows.home(home),
            page=lambda: _file_page(
                "home folder",
                home,
                "Everything below lives here. Nothing is written to the "
                "folder you run from; YVSAI_HOME moves this root.",
            ),
        )
    ]
    for label, path in paths.describe():
        said = _HOLDS.get(label) or f"Kept at {tool_rows.home(path)}."
        short = _short_path(path, home)
        try:
            missing = not path.exists()
        except OSError:
            missing = False
        out.append(
            D.Row(
                label,
                _config_label(label),
                D.ACTION,
                help=said,
                tail=short + (" · not made yet" if missing else ""),
                words=f"{label} {path}",
                page=lambda label=label, path=path, said=said: _file_page(
                    label, path, said
                ),
            )
        )
    out.append(
        D.Row(
            "api keys",
            "API keys",
            D.ACTION,
            help="Where the providers' keys are kept.",
            tail="the keyring",
            page=_keys_page,
        )
    )
    return out


def _fact_page(title: str, value: str, about: str, code=()):
    """A permission's page: what it is now and where it is changed."""
    from yvsai.ui import dialog as D

    return D.Page(
        D.DETAIL,
        title,
        facts=[("Now", value)],
        about=about,
        code=list(code),
        tabs=[("", [D.back_row()])],
    )


def _wrapped(names, width: int = 56) -> list[str]:
    """Names joined and broken to `width`, the inner width of the panel at
    sixty columns: a page is built before it knows the width it is drawn at,
    and a cropped name is no name."""
    import textwrap

    return textwrap.wrap(", ".join(names), width) or ["none"]


def _permission_rows(app) -> list:
    from yvsai.tools import permissions as _perm
    from yvsai.ui import banner as _banner
    from yvsai.ui import dialog as D

    mode = _perm.approvals.session_mode
    import yvsai.commands as C

    try:
        verbs = C.get("mode").verbs or {}
    except Exception:  # noqa: BLE001
        verbs = {}
    mode_said = verbs.get(mode, "")
    mode_said = (
        (mode_said[:1].upper() + mode_said[1:] + ".") if mode_said else ""
    )
    sandbox = str(app.settings.get("sandbox", ALL["sandbox"].default))
    fence = _banner.fence_line(app)
    fence_said = (
        fence[:1].upper() + fence[1:].rstrip(".") + "."
        if fence
        else "The fence round shell commands."
    )
    reads = bool(app.settings.get("approve_reads"))
    reads_word = "ask first" if reads else "run unprompted"
    reads_said = _SAYS["approve_reads"][reads]
    reads_said = reads_said[:1].upper() + reads_said[1:] + "."
    free, gated = [], []
    for name, tool in sorted(registry.tools.items()):
        (gated if getattr(tool, "dangerous", False) else free).append(name)
    approved = _perm.approvals.summary()
    granted = [
        f"{k:<9}{v}"
        for k in ("session", "always", "commands")
        for v in approved.get(k, ())
    ]
    rows = [
        D.Row(
            "mode",
            "Permission mode",
            D.TEXT,
            help=mode_said or "The mode this session runs under.",
            get=lambda: mode,
            show=lambda v: v,
            page=lambda: _fact_page(
                "Permission mode",
                mode,
                f"{mode_said} Shift+Tab, /mode or /set permission_mode "
                "changes it.",
            ),
        ),
        D.Row(
            "sandbox",
            "Sandbox",
            D.TEXT,
            help=fence_said,
            get=lambda: sandbox,
            show=lambda v: v,
            page=lambda: _fact_page(
                "Sandbox",
                sandbox,
                f"{fence_said} /set sandbox changes it, and sandbox_read, "
                "sandbox_write and sandbox_hide its lists; bare /set asks "
                "on a card first.",
            ),
        ),
        D.Row(
            "reads",
            "Read-only tools",
            D.TEXT,
            help=reads_said,
            get=lambda: reads_word,
            show=lambda v: v,
            page=lambda: _fact_page(
                "Read-only tools",
                reads_word,
                f"{reads_said} /set approve_reads changes it.",
            ),
        ),
        D.Row(
            "free",
            "Run without asking",
            D.TEXT,
            help="The tools that put up no card before they run.",
            get=lambda: f"{len(free)} tools",
            show=lambda v: v,
            page=lambda: _fact_page(
                "Run without asking",
                f"{len(free)} tools",
                "These run with no card; /set approve_reads on makes the "
                "ones that read ask too.",
                _wrapped(free),
            ),
        ),
        D.Row(
            "gated",
            "Ask first",
            D.TEXT,
            help="The tools that put up a card, unless the mode or a "
            "stored yes says otherwise.",
            get=lambda: f"{len(gated)} tools",
            show=lambda v: v,
            page=lambda: _fact_page(
                "Ask first",
                f"{len(gated)} tools",
                "In manual mode each of these puts up a card before it runs.",
                _wrapped(gated),
            ),
        ),
        D.Row(
            "approved",
            "Approved",
            D.TEXT,
            help="What you said yes to for this session or always; "
            "/perms takes them back.",
            get=lambda: f"{len(granted)}" if granted else "none",
            show=lambda v: v,
            page=lambda: _fact_page(
                "Approved",
                f"{len(granted)}" if granted else "none",
                "Each a yes you gave on a card. /perms lists them and "
                "takes them back.",
                granted or ["nothing approved yet"],
            ),
        ),
    ]
    return rows


def _config_spec(app):
    """Where everything lives and what may run without asking, as two tabs of
    rows, each opening its page."""
    from yvsai.tools import rows as tool_rows
    from yvsai.ui import dialog as D

    return D.Spec(
        "Config",
        [("Files", _file_rows(app)), ("Permissions", _permission_rows(app))],
        subtitle=tool_rows.home(paths.home()),
        placeholder="Search config…",
    )
