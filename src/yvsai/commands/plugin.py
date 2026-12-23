"""/plugin: install, switch, update and make plugins."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from yvsai.commands import command
from yvsai.ui import render
from yvsai.ui.palette import Item

FENCED, UNFENCED, NOT_NOW = "fenced", "unfenced", "not now"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

VERBS = {
    "install": (
        "install a plugin from name@market, a GitHub repo, a git address, "
        "a folder or an archive, after its card"
    ),
    "remove": (
        "uninstall a plugin; its saved settings go and its data folder is kept"
    ),
    "on": "switch a plugin on everywhere, or in this project with here",
    "off": "switch a plugin off everywhere, or in this project with here",
    "update": "check one plugin or all of them for a newer version now",
    "info": "show a plugin's card: what it runs, its pin and its fence",
    "config": "ask again for the settings a plugin reads",
    "fence": "run a plugin's hooks, servers and programs fenced or not",
    "browse": "pick a plugin to install from a marketplace's list",
    "marketplace": "add, remove, list or update the plugin marketplaces",
    "new": "make an empty plugin in a folder you name",
    "pack": (
        "pack your own skills, agent types, servers, hooks and themes into "
        "a plugin"
    ),
    "validate": "read a folder as an install would and show its card",
}


def _choices(_app):
    def item(verb, prompt=""):
        return Item(verb, hint=VERBS[verb], prompt=prompt)

    return [
        item("install", "name@market | owner/repo | url | folder | archive"),
        item("browse", "marketplace name"),
        item("info", "plugin name"),
        item("on", "plugin name [here]"),
        item("off", "plugin name [here]"),
        item("update", "plugin name, or nothing for all"),
        item("config", "plugin name"),
        item("fence", "plugin name on|off"),
        item("remove", "plugin name"),
        item("marketplace", "add <source> | remove <name> | list | update"),
        item("new", "name and folder"),
        item("pack", "name and folder"),
        item("validate", "folder"),
    ]


@command(
    "plugin",
    "plugins: skills, agent types, hooks and MCP servers that install as one",
    group="tools",
    panel=True,
    choices=_choices,
    verbs=VERBS,
    confirm=("remove",),
    view=True,
    dialog=True,
    lists=("info", "validate", "marketplace"),
)
def cmd_plugin(app, arg: str = "") -> None:
    verb, _, rest = arg.partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()
    if verb == "install":
        return _install(app, rest)
    if verb == "remove":
        return _remove(app, rest)
    if verb in ("on", "off"):
        return _switch(app, rest, verb == "on")
    if verb == "update":
        return _update(app, rest)
    if verb == "info":
        return _info(app, rest)
    if verb == "config":
        return _config(app, rest)
    if verb == "fence":
        return _fence(app, rest)
    if verb == "browse":
        return _browse(app, rest)
    if verb == "marketplace":
        return _marketplace(app, rest)
    if verb == "new":
        return _new(app, rest)
    if verb == "pack":
        return _pack(app, rest)
    if verb == "validate":
        return _validate(app, rest)
    import yvsai.commands as C

    if C.open_dialog(app, lambda: _plugin_spec(app)):
        return None
    return _panel(app)


# --------------------------------------------------------------------------
# where an install goes

SCOPES = ("everywhere", "project")


def read_scope(text: str) -> tuple[str, str]:
    """`(scope, what follows)` for what was typed after an install verb."""
    head, _, rest = (text or "").strip().partition(" ")
    if head != "--scope":
        return SCOPES[0], (text or "").strip()
    word, _, rest = rest.strip().partition(" ")
    where = word.lower()
    if where not in SCOPES:
        said = f"{word!r} is not" if word else "--scope needs"
        raise ValueError(
            f"{said} where it is installed: everywhere, or project for "
            f"this project alone"
        )
    return where, rest.strip()


def no_project(scope: str) -> str:
    """Why an install for this project alone cannot be had here, or "": the
    global scope has no project to keep it for."""
    from yvsai import paths

    if scope == "project" and paths.current_scope() == "global":
        return (
            "no project is open here to install it for — install it "
            "everywhere, or open the project's folder"
        )
    return ""


def _scope_card_line(scope: str) -> str:
    """The line an install card for this project alone ends with, the model's
    door's own words (`plugin_tools.PluginInstall.card`)."""
    if scope != "project":
        return ""
    from yvsai import paths

    here = paths.scope_label() or "this one"
    return (
        f"\nonly in this project, {here}: no other project loads it, nor "
        f"what it brings"
    )


def installed_for(inst, scope: str) -> str:
    """Where a plugin is installed, in words, or "" for every project: "this
    project only", "this project and 1 other", "1 other project only"."""
    only = list(getattr(inst, "only_in", None) or [])
    if not only:
        return ""
    if scope in only:
        n = len(only) - 1
        return (
            f"this project and {n} other{'s' * (n != 1)}"
            if n
            else "this project only"
        )
    n = len(only)
    return f"{n} other project{'s' * (n != 1)} only"


def _spec_of(inst) -> str:
    from yvsai.store.plugins import install

    try:
        known = inst.market in install.markets()
    except Exception:  # noqa: BLE001
        known = False
    if known and _plain_word(inst.name):
        return f"{inst.name}@{inst.market}"
    return _source(inst)


def project_open() -> bool:
    """Whether there is a project here to install for."""
    from yvsai import paths

    return paths.current_scope() != "global"


def scope_flag(scope: str) -> str:
    """What a typed line carries for `scope`, its space included: nothing for
    everywhere, so that line is byte for byte the one it always was."""
    return "--scope project " if scope == "project" else ""


SCOPE_STEP = "Where should it be installed?"
ASKS_WHERE = "Before that, it asks where: every project, or this one alone."


def scope_step(line=None, then=None, start: str = "everywhere", tail=None):
    from yvsai import paths
    from yvsai.ui import dialog as D

    here = _one(paths.scope_label()) or "this project"
    why = no_project("project")

    def pick(scope: str, label: str, help: str, off: str = ""):
        return D.Row(
            scope,
            label,
            D.PICK,
            help=help,
            line=(lambda _v, s=scope: line(s)) if line else None,
            page=(lambda s=scope: then(s)) if then else None,
            tail=(tail or {}).get(scope, ""),
            closes=True,
            live=False,
            off=off,
        )

    rows = [
        pick("everywhere", "Everywhere", "In every project, as before."),
        pick(
            "project",
            "Only this project",
            f"Only in {here}; other projects never start or load it.",
            off=why.split(" — ")[0] if why else "",
        ),
    ]
    return D.Page(
        D.LIST,
        SCOPE_STEP,
        tabs=[("", _names_only(rows))],
        sel=1 if start == "project" and not why else 0,
    )


def scoped(row, line, start: str = "everywhere", tail=None):
    """`row`, an install door that knows what it installs, with the scope step
    put in front of it where a project is open."""
    if not project_open():
        return row
    return dataclasses.replace(
        row,
        line=None,
        check=None,
        page=lambda: scope_step(line=line, start=start, tail=tail),
        closes=False,
    )


def scoped_field(row, title, line, about="", placeholder="", complete=None):
    """`row`, a door that opens a field for what to install, with the scope
    step put in front of the field where a project is open."""
    if not project_open():
        return row

    def field(scope: str):
        return source_field(
            title,
            lambda v, s=scope: line(s, v),
            row.check,
            about=about,
            placeholder=placeholder,
            complete=complete,
            key=row.key,
        )

    return dataclasses.replace(
        row,
        line=None,
        check=None,
        page=lambda: scope_step(then=field),
        closes=False,
        help=f"{row.help} {ASKS_WHERE}",
    )


def source_field(
    title: str,
    line,
    check,
    about: str = "",
    placeholder: str = "",
    complete=None,
    key: str = "install",
):
    """A field page that sends `line(check(text))`, for the source an install
    asks after the scope step."""
    from yvsai.ui import dialog as D

    row = D.Row(
        key,
        title,
        D.ACTION,
        help=about,
        check=check,
        line=lambda v: line(str(v).strip()),
        live=False,
        closes=True,
    )
    return D.Page(
        D.FIELD,
        title,
        about=about,
        row=row,
        field=D.Field(
            title,
            line=lambda t: line(str(t).strip()),
            placeholder=placeholder,
            check=check,
            complete=complete,
        ),
    )


def _line(text) -> str:
    """A stranger's text as one plain line, for a panel row."""
    return _CTRL.sub(" ", str(text or ""))


def _say(app, kind: str, text: str) -> None:
    getattr(render, kind)(str(text), app.t)


def _screen(app):
    return getattr(app, "screen", None)


def _ask(app, question: str, options, header: str = "plugin", kind="one"):
    """One card: (labels picked, what was typed)."""
    from yvsai.core.ask import Question

    try:
        answers = _screen(app).ask_question(
            Question(
                question=question,
                options=list(options),
                header=header,
                kind=kind,
            )
        )
    except Exception:  # noqa: BLE001
        return [], ""
    labels, typed = (answers or [([], "")])[0]
    return [str(x) for x in labels or []], str(typed or "").strip()


def _find(app, name: str):
    """The installed record `name` names or None, said."""
    from yvsai.store.plugins import store

    name = name.strip()
    if not name:
        _say(app, "error", "name a plugin — /plugin shows what is installed")
        return None
    items = store.load()
    if name in items:
        return items[name]
    hits = [i for i in items.values() if i.name == name]
    if len(hits) == 1:
        return hits[0]
    if hits:
        _say(
            app,
            "error",
            f"two plugins are called {name}: "
            + ", ".join(i.id for i in hits)
            + " — name one by its id",
        )
        return None
    _say(app, "error", f"no plugin named {name!r} — /plugin shows them")
    return None


def _plan(inst):
    from yvsai.store.plugins import store

    return store._read_plan(inst.path, inst.name)


def _as_prepared(inst, plan):
    from yvsai.store.plugins import install, store

    return install.Prepared(
        pinned=install._pinned_of(inst.source),
        market=inst.market,
        staged=inst.path,
        plan=plan,
        runs=(inst.runs, store.approved_lines(inst)),
    )


def _print_card(app, text: str) -> None:
    for row in text.splitlines():
        render.console().print(f"  {row}", markup=False, highlight=False)


def _reloaded(app):
    """What the loaders said they read again, as one row's words
    (`livereload.tally`): the counts for the action's row, the names for its
    fold, and every other line for a row of its own (`_done`)."""
    from yvsai.core import livereload
    from yvsai.store.plugins import install

    return livereload.tally(install.reload(app))


def _done(app, verb, text, *, got=None, tail="", mark="◈", lines=()) -> None:
    from yvsai.core import livereload

    lines = list(lines)
    if got is not None:
        if got.counts:
            text = f"{text} · {got.counts}"
        lines += got.detail
    render.result_row(
        verb, _line(text), app.t, tail=tail, mark=mark, lines=lines
    )
    for line in got.rest if got is not None else ():
        livereload.warning_row(app.t, line)


def _act(app, text: str) -> None:
    """A row for something the user must do, the command first: the row's text
    is cut at its tail on a narrow window, and the command is the part they
    need."""
    render.result_row("Plugin", _line(text), app.t, mark="⚠")


def _refused(app, message: str) -> None:
    """A refusal as a ✗ row: the sentence's head on the row and, where it lists
    its reasons after a colon (`p is not installable: a; b`), each reason a
    line behind it."""
    message = str(message or "").strip()
    head, sep, why = message.partition(": ")
    if not sep or len(message) <= 60:
        render.result_row("Plugin", _line(message), app.t, mark="✗")
        return
    reasons = [r.strip() for r in why.split("; ") if r.strip()]
    render.result_row(
        "Plugin",
        _line(head),
        app.t,
        mark="✗",
        tail=f"{len(reasons)} reason{'s' * (len(reasons) != 1)}",
        lines=[message.split(": ", 1)[0] + ":"]
        + [f"  {_line(r)}" for r in reasons],
    )


def _npm(app, lines, draw: bool = True) -> list[str]:
    """`npm install`'s sentences: a failure drawn as its ✗ row (`draw`), with
    the command that tries again on it and the log's path behind it
    (`node.row`); what worked handed back for the caller's fold."""
    from yvsai.store.plugins import node

    kept = []
    for line in lines or ():
        if not node.failed(line):
            kept.append(str(line))
            continue
        if not draw:
            continue
        text, tail, fold = node.row(line)
        render.result_row(
            "Plugin", _line(text), app.t, mark="✗", tail=tail, lines=fold
        )
    return kept


def _ask_config(app, plan, name: str) -> dict:
    """The values a plugin's `userConfig` asks for, after the yes."""
    from yvsai.core.ask import Option, Question
    from yvsai.store.plugins import userconfig

    out: dict = {}
    for key, spec in (plan.user_config or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        title = _line(spec.get("title") or key)
        desc = _line(spec.get("description") or "")
        if spec.get("sensitive"):
            fn = getattr(app, "ask_secret", None)
            try:
                v = fn(f"{name} · {title}", desc) if callable(fn) else None
            except Exception:  # noqa: BLE001
                v = None
            if isinstance(v, str) and v.strip():
                out[str(key)] = v.strip()
            continue
        opts = spec.get("options")
        choice = (
            [str(o) for o in opts]
            if isinstance(opts, list) and not spec.get("multiple")
            else (
                ["true", "false"] if userconfig.kind(spec) == "boolean" else []
            )
        )
        try:
            answers = _screen(app).ask_question(
                Question(
                    question=f"{name} · {title}"
                    + (f" — {desc}" if desc else ""),
                    kind="one" if choice else "text",
                    options=[Option(c, "") for c in choice],
                    header="plugin config",
                )
            )
        except Exception:  # noqa: BLE001
            answers = None
        picked, typed = (answers or [([], "")])[0]
        raw = str(typed or "").strip() or (str(picked[0]) if picked else "")
        if not raw:
            continue
        try:
            value = userconfig.coerce(spec, raw)
        except ValueError as e:
            _say(app, "warn", f"{key} not kept: {e}")
            continue
        if value:
            out[str(key)] = value
    return out


# --------------------------------------------------------------------------
# install, remove, switch


def _doctor_record(spec: str, error) -> None:
    from yvsai.core.doctor import extensions

    extensions.record_install(spec, error)


def _install(app, spec: str) -> None:
    from yvsai.core.ask import Option
    from yvsai.store.plugins import card, install
    from yvsai.tools import permissions

    # Where, before anything is read: a scope that is no scope, or this
    # project with none open, refused ahead of the download it would waste.
    try:
        scope, spec = read_scope(spec)
    except ValueError as e:
        _say(app, "error", str(e))
        return
    if why := no_project(scope):
        _say(app, "error", why)
        return
    if not spec:
        _say(
            app,
            "error",
            "usage: /plugin install [--scope project] <name@market | "
            "owner/repo[@ref][/path] | git url | folder | archive | "
            "npm:package[@version]>",
        )
        return
    screen = _screen(app)
    if screen is None:
        _say(app, "info", "not installed — no screen to ask on")
        return
    _say(app, "info", f"reading {spec}")
    try:
        p = install.prepare(spec)
    except ValueError as e:
        _refused(app, str(e))
        _doctor_record(spec, e)
        return
    try:
        can = install._can_fence()
        # What it brings runs too, under the same answer: one card, one
        # yes.
        runs = install.runs_all(p)
        name = p.plan.name
        choice = screen.ask_approval(
            card.card(p, can, card.cost(p.plan)) + _scope_card_line(scope),
            f"install the plugin {name}",
        )
        if not permissions.approved(choice):
            _say(app, "info", "not installed")
            return
        fenced = can
        if runs and can:
            picked, _ = _ask(
                app,
                f"Run {name}'s hooks, servers and programs fenced?",
                [
                    Option(
                        FENCED,
                        "they write this folder and their own data folder, "
                        "read their own, reach the network",
                        suggested=True,
                    ),
                    Option(UNFENCED, "with your environment and your access"),
                    Option(NOT_NOW, "install nothing"),
                ],
            )
            if FENCED in picked:
                fenced = True
            elif UNFENCED in picked:
                fenced = False
            else:
                _say(app, "info", "not installed")
                return
        config = _ask_config(app, p.plan, name)
        brought = install.flat_deps(p)
        dep_config = {
            f"{d.market}/{d.plan.name}": _ask_config(app, d.plan, d.plan.name)
            for d in brought
        }
        inst = install.commit(
            p, fenced, config, dep_config=dep_config, scope=scope
        )
    except (ValueError, OSError) as e:
        _refused(app, f"not installed: {e}")
        return
    finally:
        install.discard(p)
    how = "fenced" if inst.fenced else "not fenced"
    if scope == "project":
        how += " · this project only"
    text = f"installed {inst.id} {inst.version} · {how}"
    if brought:
        n = len(brought)
        text += f" · {n} plugin{'s' * (n != 1)} with it"
    _doctor_record(spec, None)
    npm = list(install.after_commit(p, inst) or ())
    got = _reloaded(app)
    plan = p.plan
    fold = [
        f"installed with it: {d.market}/{d.plan.name} "
        f"{d.plan.version}".rstrip()
        for d in brought
    ]
    fold += _npm(app, npm, draw=False)
    if inst.enabled and (said := _onboard_skill(app, plan)):
        fold.append(said)
    lands = plan.skills or plan.commands or plan.agents
    _done(
        app,
        "Plugin",
        text,
        got=got,
        tail="next message" if lands else "",
        mark="✦",
        lines=fold,
    )
    _npm(app, npm)
    if not inst.enabled:
        _act(
            app,
            f"/plugin on {name} switches it on · installed switched off, "
            f"as its manifest says",
        )
    unset = [k for k in plan.user_config or {} if k not in config]
    if unset:
        from yvsai.ui import fog

        _act(app, f"/plugin config {name} · {fog.names(unset, 2)} not set")
    if inst.enabled:
        _onboard(app, plan)


def _onboard_skill(app, plan) -> str:
    if not plan.onboarding_skill:
        return ""
    pending = getattr(app, "_onboard_skills", None)
    if not isinstance(pending, list):
        pending = []
        app._onboard_skills = pending
    if plan.onboarding_skill not in pending:
        pending.append(plan.onboarding_skill)
    return (
        f"its setup skill {plan.onboarding_skill} comes with your next message"
    )


def _onboard(app, plan) -> None:
    from yvsai.core.ask import Option

    _onboard_skill(app, plan)
    if not plan.default_prompts:
        return
    shown = plan.display_name or plan.name
    picked, _ = _ask(
        app,
        f"Send one of {_line(shown)}'s starting prompts?",
        [Option(NOT_NOW, "send nothing")]
        + [Option(_line(t)) for t in plan.default_prompts],
        header="plugin",
    )
    for t in plan.default_prompts:
        if _line(t) in picked:
            send = getattr(app, "_submit", None)
            if callable(send):
                send(_line(t))
            return


def _remove(app, rest: str) -> None:
    from yvsai import paths
    from yvsai.store.plugins import install, store, update

    inst = _find(app, rest)
    if inst is None:
        return
    # From this project, where it is installed for several
    here = paths.current_scope()
    stays = here in inst.only_in and len(inst.only_in) > 1
    try:
        with install.LOCK:
            gone = store.remove(inst.id, scope=here)
    except store.NotHere as e:
        where = ", ".join(e.only_in)
        render.result_row(
            "Plugin",
            f"{inst.id} is not installed for this project · nothing removed",
            app.t,
            mark="⚠",
            lines=[
                f"installed only for: {where}",
                f"/plugin remove {inst.name} in that project takes it off "
                f"there",
            ],
        )
        return
    if not gone:
        _say(app, "error", f"no plugin named {rest!r}")
        return
    if stays:
        got = _reloaded(app)
        n = len(inst.only_in) - 1
        _done(
            app,
            "Plugin",
            f"took {inst.id} off this project · stays for {n} other "
            f"project{'s' * (n != 1)}",
            got=got,
            mark="✦",
            lines=[
                f"installed for: {', '.join(inst.only_in)}",
                "its settings stay with it",
            ],
        )
        return
    install.forget_config(inst)
    update.forget(inst.id)
    got = _reloaded(app)
    data = paths.plugins_dir() / "data" / inst.market / inst.name
    _done(
        app,
        "Plugin",
        f"removed {inst.id} · its saved settings went",
        got=got,
        tail="data kept",
        mark="✦",
        lines=[f"its data folder is kept at {data}"],
    )


def _switch(app, rest: str, on: bool) -> None:
    from yvsai.store.plugins import install, store

    words = rest.split()
    here = len(words) > 1 and words[1].lower() == "here"
    inst = _find(app, words[0] if words else "")
    if inst is None:
        return
    scope = getattr(app, "_scope", "") or "global"
    with install.LOCK:
        items = store.load()
        cur = items.get(inst.id)
        if cur is None:
            _say(app, "error", f"no plugin named {rest!r}")
            return
        if on and here and cur.only_in and scope not in cur.only_in:
            # Installed for other projects alone: a switch never
            # adds a project the record does not name.
            _say(
                app,
                "error",
                f"{cur.name} is installed for another project only — "
                f"/plugin install --scope project {_spec_of(cur)} installs "
                f"it for this one too, its card first",
            )
            return
        if here:
            had = [s for s in cur.off_in if s != scope]
            cur.off_in = had if on else [*had, scope]
        else:
            cur.enabled = on
        store.save(items)
    got = _reloaded(app)
    state = "on" if on else "off"
    where = (
        "in this project"
        if here
        else f"for {installed_for(cur, scope)}"
        if cur.only_in
        else "everywhere"
    )
    # One row: what moved, how many of each kind, where it lands; the names
    # behind it.
    _done(
        app,
        "Plugin",
        f"{cur.name} {state} {where}",
        got=got,
        tail="next message",
    )
    if on and here and not cur.enabled:
        _act(app, f"/plugin on {cur.name} · it is still off everywhere")
    elif on and not here and cur.off_in:
        n = len(cur.off_in)
        _act(
            app,
            f"/plugin on {cur.name} here, in each · still off in {n} "
            f"project{'s' * (n != 1)}",
        )


def _fence(app, rest: str) -> None:
    import yvsai.commands as C
    from yvsai.store.plugins import install, store
    from yvsai.store.plugins.runs import RUNS_FORMAT, runs_of

    words = rest.split()
    setting = words[1].lower() if len(words) > 1 else ""
    if setting not in ("on", "off"):
        _say(app, "error", "usage: /plugin fence <name> on|off")
        return
    inst = _find(app, words[0])
    if inst is None:
        return
    fenced = setting == "on"
    if fenced and not install._can_fence():
        _say(app, "error", "no fence can be built on this machine")
        return
    if not fenced and not C.confirmed(
        app,
        f"/plugin fence {inst.name} off",
        f"run {inst.name}'s hooks, servers and programs with your "
        f"environment and your access",
    ):
        return
    try:
        plan = _plan(inst)
    except Exception as e:  # noqa: BLE001
        _say(app, "error", f"could not read {inst.id}: {e}")
        return
    # The digest is taken again off the folder below, so the folder is
    # asked first whether it is still what its card showed
    if runs_of(plan, fenced=bool(inst.fenced))[0] != inst.runs:
        render.result_row(
            "Plugin",
            f"{inst.name}'s fence is left as it is · its folder changed "
            f"since its card",
            app.t,
            mark="✗",
            tail="card next message",
            lines=[
                f"what {inst.name} runs no longer matches what its card "
                f"showed (its folder changed since the install, or this "
                f"version reads it differently), so it loads nothing and "
                f"its fence is left as it is; its card comes with your "
                f"next message, and the fence can be set once it is "
                f"answered"
            ],
        )
        return
    digest, lines = runs_of(plan, fenced=fenced)
    with install.LOCK:
        items = store.load()
        cur = items.get(inst.id)
        if cur is None:
            return
        cur.fenced, cur.runs, cur.runs_list = fenced, digest, lines
        cur.runs_format = RUNS_FORMAT
        store.save(items)
    got = _reloaded(app)
    _done(
        app,
        "Plugin",
        f"{inst.name} {'fenced' if fenced else 'not fenced'}",
        got=got,
        mark="✦",
    )


def _face(inst) -> tuple[str, str]:
    """(its category, its display name) off its plan, read once a process
    (`store._read_plan`); a plan that cannot be read has neither."""
    from yvsai.store.plugins import store

    try:
        plan = store._read_plan(inst.path, inst.name)
    except Exception:  # noqa: BLE001
        return "", ""
    return (
        getattr(plan, "category", "") or "",
        getattr(plan, "display_name", "") or "",
    )


def _rows(app):
    from yvsai.store.plugins import node, store, update

    scope = getattr(app, "_scope", "") or "global"
    waiting = set(update.waiting())
    rows, ids = [], []
    # Grouped by the category a plugin gives itself, where any does
    faced = [(i, *_face(i)) for i in store.load().values()]
    grouped = any(c for _, c, _ in faced)
    faced.sort(key=lambda f: (grouped and not f[1], f[1].lower(), f[0].id))
    heading = None
    for inst, category, display in faced:
        if grouped and (category or "other") != heading:
            heading = category or "other"
            rows.append(_line(f"  {heading}"))
            ids.append(None)
        # `store.on_here`, the one answer: a plugin installed for
        # another project alone read "on" here, where nothing loads it.
        on = store.on_here(inst, scope)
        mark = "⧫" if on else "○"
        state = _state_word(_state_of(inst, scope))
        extra = " · update waiting" if inst.id in waiting else ""
        if where := installed_for(inst, scope):
            extra += f" · {where}"
        if failed := node.mark(inst):
            extra += f" · {failed}"
        if display and display != inst.name:
            extra += f" · {display}"
        fence = "fenced" if inst.fenced else "not fenced"
        rows.append(
            _line(
                f"  {mark} {inst.name:<20} {inst.version or '?':<10} "
                f"{inst.market:<12} {state} · {fence}{extra}"
            )
        )
        ids.append(inst.id)
    return rows, ids


def _panel(app) -> None:
    import yvsai.commands as C

    from yvsai.store.plugins import install

    # The first row is the marketplaces, Enter opening them.
    shelves = ", ".join(
        _tab(m)
        for m in sorted(install.markets(), key=lambda n: (n not in _TABS, n))
    )
    rows, ids = _rows(app)
    if not rows:
        rows, ids = ["  nothing installed yet"], [None]
    rows = [f"  ⊕ browse the marketplaces · {shelves}"] + rows
    ids = ["browse"] + ids
    rows += ["", "  Enter opens a row · changes reach the model at"]
    rows += ["  your next message"]
    screen = _screen(app)
    if screen is None:
        for r in rows:
            render.console().print(r, markup=False, highlight=False)
        return

    def pick(i: int) -> None:
        if not 0 <= i < len(ids) or ids[i] is None:
            return
        if ids[i] == "browse":
            C.submit(app, "/plugin browse", lambda: cmd_plugin(app, "browse"))
            return
        C.submit(
            app,
            f"/plugin info {ids[i]}",
            lambda: cmd_plugin(app, f"info {ids[i]}"),
        )

    screen.show_aside(
        "plugins", "\n".join(rows), rows=C.PANEL_ROWS, wrap=False, pick=pick
    )


def _plugin_spec(app):
    """Bare `/plugin` on the picker kit: Installed, Discover, Marketplaces and
    Errors."""
    from yvsai.store.plugins import store
    from yvsai.ui import dialog as D

    scope = getattr(app, "_scope", "") or "global"
    items = store.load()
    skipped = list(store.skipped_on_load)
    plans = {i.id: _plan_or_none(i) for i in items.values()}
    held = _held_markets()
    n = len(items)
    tabs = [
        ("Installed", _installed_rows(app, items, plans, held, scope)),
        ("Discover", _discover_rows(held, items)),
        ("Marketplaces", _market_rows(held)),
        ("Errors", _error_rows(items, plans, held, skipped)),
    ]
    return D.Spec(
        "Plugins",
        tabs,
        subtitle=f"{n} installed",
        placeholder="Search plugins…",
        about="Plugins bring skills, agent types, hooks and servers. "
        "A change reaches the model at your next message.",
    )


def _plan_or_none(inst):
    """Its plan as the panel read it (`_face`), or None where it cannot be
    read: a row, never the dialog."""
    try:
        return _plan(inst)
    except Exception:  # noqa: BLE001
        return None


def _held_markets() -> list:
    """`[(name, Market or None, why)]` for every marketplace, the two built in
    first, each read from the copy this machine kept and never fetched."""
    from yvsai.store.plugins import install
    from yvsai.store.plugins import market as pm

    known = install._known()
    out = []
    for name in sorted(install.markets(), key=lambda n: (n not in _TABS, n)):
        rec = known.get(name)
        if not isinstance(rec, dict):
            out.append((name, None, ""))
            continue
        try:
            kept = install._kept_dir(name)
            if not (kept / str(rec.get("file") or "")).is_file():
                out.append((name, None, ""))
                continue
            m = pm.read_market(
                kept, name, install._pinned_of(rec.get("source") or {})
            )
        except (OSError, ValueError) as e:
            out.append(
                (name, None, _one(e) or "its kept listing did not read")
            )
            continue
        out.append((name, m, ""))
    return out


def _one(text) -> str:
    from yvsai.ui import dialog as D

    return D.one_line(text)


def _plain_word(text: str) -> bool:
    """Whether `text` may stand in a typed line as it is: one printable word."""
    return bool(text) and _one(text) == text and " " not in text


def _counted(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"


def _holds(plan) -> str:
    """What a plugin holds, by kind and count, in words."""
    if plan is None:
        return ""
    servers = len(getattr(plan, "servers", {}) or {})
    parts = [
        (len(plan.skills) + len(plan.commands), "skill"),
        (len(plan.agents), "agent type"),
        (len(plan.hooks), "hook"),
        (servers, "MCP server"),
        (len(getattr(plan, "lsp", None) or {}), "language server"),
        (len(plan.bin), "program"),
        (len(plan.themes), "theme"),
        (len(plan.output_styles), "output style"),
        (len(plan.monitors), "monitor"),
        (len(plan.workflows), "workflow"),
    ]
    return ", ".join(_counted(n, w) for n, w in parts if n)


def _installed_rows(app, items, plans, held, scope) -> list:
    """A switch a plugin, Enter its page, and Install… last."""
    from yvsai.store.plugins import node, update
    from yvsai.ui import dialog as D

    waiting = set(update.waiting())
    faced = []
    for inst in items.values():
        plan = plans.get(inst.id)
        category = _one(getattr(plan, "category", "") or "")
        faced.append((inst, plan, category))
    grouped = any(c for _i, _p, c in faced)
    faced.sort(
        key=lambda f: (grouped and not f[2], f[2].lower(), f[0].name, f[0].id)
    )
    rows = []
    for inst, plan, category in faced:
        iid = inst.id
        state = _state_of(inst, scope)
        failed = node.mark(inst)
        display = _one(getattr(plan, "display_name", "") or "")
        about = _one(getattr(plan, "description", "") or "")
        tail = " · ".join(
            b
            for b in (
                display if display and display != inst.name else "",
                _one(inst.version) or "no version",
                _tab(inst.market),
                "fenced" if inst.fenced else "not fenced",
                installed_for(inst, scope),
                "update waiting" if iid in waiting else "",
                failed,
            )
            if b
        )
        rows.append(
            D.Row(
                iid,
                _one(inst.name) or iid,
                D.TOGGLE,
                help=about or f"Installed from {_source(inst)}.",
                get=lambda s=state: s["on"] and s["here"] and s["there"],
                show=lambda _v, s=state: _state_word(s),
                line=lambda v, iid=iid, s=state: _root_switch(iid, s, v),
                live=False,
                tail=tail,
                group=(category or "Other") if grouped else "",
                words=f"{inst.market} {_tab(inst.market)} {display} "
                f"{category} {about}",
                page=lambda inst=inst, plan=plan, s=state, f=failed: (
                    _plugin_page(
                        app, inst, plan, s, inst.id in waiting, f, scope
                    )
                ),
                off="" if _plain_word(iid) else "its id is not one to type",
            )
        )
    rows.append(_grouped(_install_row(held), grouped))
    return rows


def _grouped(row, grouped: bool):
    """`row` under the heading "Add" where the rows above it have headings, and
    as it is where they have none."""
    import dataclasses

    return dataclasses.replace(row, group="Add") if grouped else row


def _state_of(inst, scope: str) -> dict:
    """A row's state, kept and moved by the lines it sends: switched on, not
    switched off here, and installed here."""
    return {
        "on": bool(inst.enabled),
        "here": scope not in inst.off_in,
        "there": not inst.only_in or scope in inst.only_in,
    }


def _state_word(state: dict) -> str:
    if not state["on"]:
        return "off"
    if not state.get("there", True):
        return "not here"
    return "on" if state["here"] else "off here"


def _root_switch(iid: str, state: dict, on: bool) -> str:
    """The list's switch: off is off everywhere; on puts back whichever of the
    two is off."""
    if not on:
        state["on"] = False
        return f"/plugin off {iid}"
    if not state["on"]:
        state["on"] = True
        return f"/plugin on {iid}"
    state["here"] = True
    return f"/plugin on {iid} here"


def _source(inst) -> str:
    src = inst.source if isinstance(inst.source, dict) else {}
    return _one(src.get("label") or src.get("url") or "") or "an unknown place"


def _plugin_page(app, inst, plan, state, waiting, failed, scope=None):
    from yvsai.ui import dialog as D

    if scope is None:
        scope = getattr(app, "_scope", "") or "global"
    state.setdefault("there", not inst.only_in or scope in inst.only_in)
    iid = inst.id
    facts = [
        ("Status", _status(state)),
        ("Installed for", installed_for(inst, scope) or "every project"),
        ("Version", _one(inst.version) or "not given"),
        ("Source", _source(inst)),
        ("Marketplace", _tab(inst.market)),
        ("Fence", "fenced" if inst.fenced else "not fenced"),
        ("Holds", _holds(plan) or ("not read" if plan is None else "nothing")),
    ]
    if waiting:
        facts.append(
            ("Update", "waiting; its card comes with your next message")
        )
    if failed:
        facts.append(("npm", failed))
    asks = bool(plan is not None and plan.user_config)

    def everywhere(v):
        state["on"] = bool(v)
        return f"/plugin {'on' if v else 'off'} {iid}"

    def here(v):
        state["here"] = bool(v)
        return f"/plugin {'on' if v else 'off'} {iid} here"

    only = bool(inst.only_in)
    rows = [
        D.Row(
            "on",
            "On" if only else "On everywhere",
            D.TOGGLE,
            help="Off leaves it installed and loads none of it in the "
            "projects it is installed for."
            if only
            else "Off leaves it installed and loads none of it in any "
            "project.",
            get=lambda: state["on"],
            line=everywhere,
            live=False,
        ),
        D.Row(
            "here",
            "On in this project",
            D.TOGGLE,
            help="Off here keeps it on in the other projects it is "
            "installed for."
            if only
            else "Off here keeps it on in every other project.",
            get=lambda: state["here"] and state["there"],
            line=here,
            live=False,
            off=""
            if state["there"]
            else "it is installed for another project only; install it for "
            "this one with /plugin install --scope project, its card first",
        ),
        D.Row(
            "update",
            "Update",
            D.ACTION,
            help="Check for a newer version now. One that changes what it "
            "runs shows its card first.",
            line=lambda _v: f"/plugin update {iid}",
            live=False,
            closes=True,
        ),
        D.Row(
            "configure",
            "Configure",
            D.ACTION,
            help="The settings it reads, each saved as it is changed.",
            tail=_counted(len(plan.user_config), "setting") if asks else "",
            page=lambda: _configure_page(app, inst, plan),
            off="" if asks else "it asks for no settings",
        ),
        D.Row(
            "fence",
            "Fence",
            D.ACTION,
            help="Whether its hooks, servers and programs run fenced.",
            tail="fenced" if inst.fenced else "not fenced",
            page=lambda: _fence_page(inst),
        ),
        D.Row(
            "remove",
            "Remove…",
            D.ACTION,
            help="Uninstall it. Its saved settings go and its data folder is "
            "kept; you are asked first.",
            line=lambda _v: f"/plugin remove {iid}",
            live=False,
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        _one(inst.name) or iid,
        subtitle=_one(getattr(plan, "display_name", "") or ""),
        facts=facts,
        about=_one(getattr(plan, "description", "") or ""),
        tabs=[("", _names_only(rows))],
    )


def _names_only(rows: list) -> list:
    """A blank `tail` is what the kit draws in place of the sentence."""
    import dataclasses

    return [r if r.tail else dataclasses.replace(r, tail=" ") for r in rows]


def _status(state: dict) -> str:
    if not state["on"]:
        return "off everywhere"
    if not state.get("there", True):
        return "not installed for this project"
    return "on" if state["here"] else "off in this project"


def _configure_page(app, inst, plan):
    from yvsai.ui import dialog as D

    spec = _config_spec(app, inst, plan)
    return D.Page(
        D.LIST,
        "Settings",
        about=spec.about,
        tabs=[("", [*spec.tabs[0][1], D.back_row()])],
    )


def _fence_page(inst):
    """Fenced or not, each the typed `/plugin fence` line."""
    from yvsai.store.plugins import install
    from yvsai.ui import dialog as D

    iid = inst.id
    can = install._can_fence()
    rows = [
        D.Row(
            "on",
            "Fenced",
            D.PICK,
            help="Its hooks, servers and programs write only the session "
            "folder and its own data folder.",
            get=lambda: bool(inst.fenced),
            line=lambda _v: f"/plugin fence {iid} on",
            live=False,
            closes=True,
            off="" if can else "no fence can be built on this machine",
        ),
        D.Row(
            "off",
            "Not fenced",
            D.PICK,
            help="They run with your environment and your access; you are "
            "asked first.",
            get=lambda: not inst.fenced,
            line=lambda _v: f"/plugin fence {iid} off",
            live=False,
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.LIST,
        "Fence",
        about="What its programs may reach.",
        tabs=[("", _names_only(rows))],
    )


_INSTALL_HINT = (
    "name@market, owner/repo, a git address, a folder or an archive"
)


def _install_row(held):
    """Install…: a field whose completions are the plugins the kept listings
    name, and which sends whatever was typed as `/plugin install` does, its
    card first."""
    from yvsai.ui import dialog as D

    def check(raw: str) -> str:
        text = raw.strip()
        if not text:
            raise ValueError("name what to install")
        return text

    about = (
        "Shows its card, every command it runs, before anything is installed."
    )

    def page():
        return D.Page(
            D.FIELD,
            "Install",
            about=about,
            field=D.Field(
                "Source",
                line=lambda t: f"/plugin install {t.strip()}",
                placeholder=_INSTALL_HINT,
                complete=lambda text: _install_completions(held, text),
            ),
        )

    row = D.Row(
        "install",
        "Install…",
        D.ACTION,
        help=f"Install from {_INSTALL_HINT}; its card comes first.",
        tail="from a marketplace, GitHub, a folder or an archive",
        line=lambda v: f"/plugin install {str(v).strip()}",
        check=check,
        page=page,
        live=False,
        closes=True,
        words="add new",
    )
    # In a project, where first and then the same field, the flag on its
    # line for this project alone.
    return scoped_field(
        row,
        "Install",
        lambda s, v: f"/plugin install {scope_flag(s)}{v}",
        about=about,
        placeholder=_INSTALL_HINT,
        complete=lambda text: _install_completions(held, text),
    )


def _install_completions(held, text: str) -> list:
    """`name@market` for each plugin a kept listing can install here, with what
    it does; those the typed words are in."""
    words = text.strip().lower().split()
    out = []
    for name, m, _why in held:
        if m is None:
            continue
        for e in sorted(m.entries.values(), key=lambda e: e.name):
            if not e.runnable or not _plain_word(e.name):
                continue
            spec = f"{e.name}@{name}"
            what = _one(e.description)
            hay = f"{spec} {what} {_tab(name)}".lower()
            if all(w in hay for w in words):
                out.append((spec, what))
    return out


def _discover_rows(held, items) -> list:
    """Every plugin the kept listings name, Enter its page."""
    from yvsai.ui import dialog as D

    have = {(i.market, i.name) for i in items.values()}
    read = [(name, m) for name, m, _why in held if m is not None]
    # Several listings are grouped by listing; one by the category its
    # entries give, those with none last, as `/plugin browse` sorts it.
    several = len(read) > 1
    by_category = not several and any(
        _one(e.category) for _n, m in read for e in m.entries.values()
    )
    rows = []
    for name, m in read:
        for e in sorted(
            m.entries.values(),
            key=lambda e: (not e.category, e.category.lower(), e.name),
        ):
            what = _one(e.description)
            holds = ", ".join(getattr(e, "badges", ()) or ())
            display = _one(e.display_name)
            installed = (name, e.name) in have
            if several:
                group = _tab(name)
            elif by_category:
                group = _one(e.category) or "Other"
            else:
                group = ""
            ok = e.runnable and _plain_word(e.name)
            why = _one(e.why) or "it cannot be installed here"
            rows.append(
                D.Row(
                    f"{name}:{e.name}",
                    _one(e.name),
                    D.ACTION,
                    help=what or "Its listing says nothing of what it does.",
                    tail=" · ".join(
                        b
                        for b in (
                            "installed" if installed else "",
                            display if display and display != e.name else "",
                            holds,
                            what,
                        )
                        if b
                    ),
                    group=group,
                    words=f"{name} {_tab(name)} {display} "
                    f"{_one(e.category)} {holds} {what}",
                    page=(
                        (
                            lambda name=name, e=e, installed=installed: (
                                _discover_page(name, e, installed)
                            )
                        )
                        if ok
                        else None
                    ),
                    off="" if ok else why,
                )
            )
    if not rows:
        rows.append(
            D.Row(
                "none",
                "Nothing read yet",
                D.ACTION,
                off="read a marketplace on the Marketplaces tab",
            )
        )
    return rows


def _discover_page(market: str, e, installed: bool):
    from yvsai.ui import dialog as D

    facts = [
        ("Marketplace", _tab(market)),
        ("Version", _one(e.version) or "not given"),
    ]
    if _one(e.category):
        facts.append(("Category", _one(e.category)))
    holds = ", ".join(getattr(e, "badges", ()) or ())
    facts.append(("Holds", holds or "its listing does not say"))
    facts.append(("Installed", "yes" if installed else "no"))
    rows = [
        scoped(
            D.Row(
                "install",
                "Install…",
                D.ACTION,
                help="Shows its card, every command it runs, before anything "
                "is installed.",
                line=lambda _v: f"/plugin install {e.name}@{market}",
                live=False,
                closes=True,
            ),
            lambda s: f"/plugin install {scope_flag(s)}{e.name}@{market}",
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        _one(e.name),
        subtitle=_one(e.display_name)
        if e.display_name and e.display_name != e.name
        else "",
        facts=facts,
        about=_one(e.description),
        tabs=[("", _names_only(rows))],
    )


def _market_rows(held) -> list:
    """A row a marketplace, Enter its page; Add a marketplace… last."""
    from yvsai.store.plugins import market as pm
    from yvsai.ui import dialog as D

    rows = []
    for name, m, why in held:
        if m is not None:
            tail = _counted(len(m.entries), "plugin")
        elif why:
            tail = "its kept listing did not read"
        else:
            tail = "not read yet"
        rows.append(
            D.Row(
                f"market:{name}",
                _one(_tab(name)),
                D.ACTION,
                help=_market_from(name),
                tail=tail,
                words=f"{name} {'built in' if name in pm.KNOWN else 'added'}",
                page=lambda name=name, m=m, why=why: _market_page(
                    name, m, why
                ),
                off="" if _plain_word(name) else "its name is not one to type",
            )
        )
    rows.append(_add_market_row())
    return rows


def _market_from(name: str) -> str:
    from yvsai.store.plugins import install
    from yvsai.store.plugins import market as pm

    if name in pm.KNOWN:
        return f"Built in, from {pm.KNOWN[name]}."
    rec = install._known().get(name)
    label = _one(rec.get("label") or "") if isinstance(rec, dict) else ""
    return f"Added from {label}." if label else "Added by you."


def _market_page(name: str, m, why: str):
    import time

    from yvsai.store.plugins import install
    from yvsai.store.plugins import market as pm
    from yvsai.ui import dialog as D

    builtin = name in pm.KNOWN
    rec = install._known().get(name)
    facts = [
        ("Name", name),
        ("From", _market_from(name).rstrip(".")),
        (
            "Plugins",
            _counted(len(m.entries), "plugin")
            if m is not None
            else ("its kept listing did not read" if why else "not read yet"),
        ),
    ]
    at = rec.get("fetched_at") if isinstance(rec, dict) else None
    if isinstance(at, (int, float)) and at > 0:
        facts.append(
            ("Read", time.strftime("%Y-%m-%d %H:%M", time.localtime(at)))
        )
    read = m is not None or bool(why)
    rows = [
        D.Row(
            "update",
            "Update" if read else "Read it",
            D.ACTION,
            help="Read its listing again from where it comes from."
            if read
            else "Read its listing for the first time.",
            line=lambda _v: f"/plugin marketplace update {name}",
            live=False,
            closes=True,
        ),
    ]
    if not builtin:
        rows.append(
            D.Row(
                "remove",
                "Remove",
                D.ACTION,
                help="Forget this marketplace. What was installed from it "
                "stays installed.",
                line=lambda _v: f"/plugin marketplace remove {name}",
                live=False,
                closes=True,
            )
        )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        _one(_tab(name)),
        facts=facts,
        about=why,
        tabs=[("", _names_only(rows))],
    )


def _add_market_row():
    from yvsai.ui import dialog as D

    hint = "owner/repo, a git address, a folder or an npm package"

    def check(raw: str) -> str:
        text = raw.strip()
        if not text:
            raise ValueError("name where the marketplace is")
        return text

    def page():
        return D.Page(
            D.FIELD,
            "Add a marketplace",
            about="Its listing is read once and kept; nothing is installed.",
            field=D.Field(
                "Source",
                line=lambda t: f"/plugin marketplace add {t.strip()}",
                placeholder=hint,
            ),
        )

    return D.Row(
        "add",
        "Add a marketplace…",
        D.ACTION,
        help=f"Add a listing of plugins from {hint}.",
        tail="from GitHub, a git address, a folder or npm",
        line=lambda v: f"/plugin marketplace add {str(v).strip()}",
        check=check,
        page=page,
        live=False,
        closes=True,
    )


def _error_rows(items, plans, held, skipped) -> list:
    from yvsai.store.plugins import loaders, node, store
    from yvsai.ui import dialog as D

    rows = []

    def add(key, label, said, acts=(), title=""):
        def page(said=said, acts=acts, title=title or label):
            return D.Page(
                D.DETAIL,
                _one(title),
                about=said,
                tabs=[("", _names_only([*acts, D.back_row()]))],
            )

        rows.append(
            D.Row(
                key,
                _one(label),
                D.ACTION,
                help=said,
                tail=said,
                page=page,
            )
        )

    names: dict[str, list[str]] = {}
    for inst in items.values():
        names.setdefault(inst.name, []).append(inst.id)
        plan = plans.get(inst.id)
        iid = inst.id
        typed = _plain_word(iid)
        if failed := node.mark(inst):
            acts = (
                [
                    D.Row(
                        "retry",
                        "Run npm install again",
                        D.ACTION,
                        help="`/plugin update` runs a failed npm install "
                        "again whatever its version check finds.",
                        line=lambda _v, iid=iid: f"/plugin update {iid}",
                        live=False,
                        closes=True,
                    )
                ]
                if typed
                else []
            )
            add(f"npm:{iid}", inst.name, failed, acts)
        verdict = store._verdicts.get(
            (str(inst.path), inst.runs, bool(inst.fenced))
        )
        if verdict is False:
            add(
                f"altered:{iid}",
                inst.name,
                "its folder changed since its card, so it loads nothing; its "
                "card comes with your next message",
            )
        if plan is None:
            add(f"plan:{iid}", inst.name, "its folder does not read")
        elif plan.problems:
            add(
                f"plan:{iid}",
                inst.name,
                _counted(len(plan.problems), "problem")
                + " in its folder: /plugin info "
                + (iid if typed else "")
                + " shows them",
            )
    for name, ids in sorted(names.items()):
        if len(ids) > 1:
            add(
                f"same:{name}",
                name,
                f"{len(ids)} plugins are called {_one(name)}; the first "
                "installed holds the name and the others load nothing",
            )
    for i, line in enumerate(skipped):
        add(f"record:{i}", "installed.json", _one(line))
    for key in sorted(loaders._lost):
        add(f"lost:{key}", key.split(":", 1)[0], _one(loaders._lost[key]))
    rows.extend(_refused_rows(add))
    for name, _m, why in held:
        if not why:
            continue
        acts = (
            [
                D.Row(
                    "update",
                    "Read it again",
                    D.ACTION,
                    help="Read its listing again from where it comes from.",
                    line=lambda _v, n=name: f"/plugin marketplace update {n}",
                    live=False,
                    closes=True,
                )
            ]
            if _plain_word(name)
            else []
        )
        add(f"market:{name}", _tab(name), why, acts)
    if not rows:
        rows.append(
            D.Row(
                "none",
                "No errors",
                D.ACTION,
                help="An install that failed or was refused, a folder "
                "changed since its card, or a listing that does not read "
                "would be listed here.",
                off="nothing here needs you",
            )
        )
    return rows


def _refused_rows(add) -> list:
    """`add` appends to the rows; nothing is returned."""
    import time

    from yvsai.core.doctor import extensions as X
    from yvsai.ui import dialog as D

    since = time.time() - X.INSTALL_DAYS * 86400
    for i, r in enumerate(X._read_records()):
        try:
            at = float(r.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if at < since:
            continue
        raw = r.get("spec")
        spec = X._spec_kept(raw) if isinstance(raw, str) else ""
        if raw and not spec:
            continue
        kind = str(r.get("kind") or "")
        said = X.said(kind) or "it could not be installed"
        acts = []
        if spec and kind not in X.INSTALL_FINAL:
            acts.append(
                scoped(
                    D.Row(
                        "again",
                        "Try again…",
                        D.ACTION,
                        help="Its card comes first, as for any install.",
                        line=lambda _v, s=spec: f"/plugin install {s}",
                        live=False,
                        closes=True,
                    ),
                    lambda where, s=spec: (
                        f"/plugin install {scope_flag(where)}{s}"
                    ),
                )
            )
        add(
            f"refused:{i}",
            f"{spec or 'a plugin'} not installed",
            said,
            acts,
            title=spec or "Not installed",
        )
    return []


def _info(app, rest: str) -> None:
    from yvsai import paths
    from yvsai.store.plugins import card, update

    inst = _find(app, rest)
    if inst is None:
        return
    try:
        plan = _plan(inst)
    except Exception as e:  # noqa: BLE001
        _say(app, "error", f"could not read {inst.id}: {e}")
        return
    state = "on" if inst.enabled else "off everywhere"
    if inst.off_in:
        state += f", off in {len(inst.off_in)} project(s)"
    if where := installed_for(inst, getattr(app, "_scope", "") or "global"):
        state += f", installed for {where}"
    head = [
        f"{inst.id} · {state} · {'fenced' if inst.fenced else 'not fenced'}",
        f"at {inst.path}",
        f"data {paths.plugins_dir() / 'data' / inst.market / inst.name}",
    ]
    if inst.id in update.waiting():
        head.append("an update waits — it comes with your next message")
    if inst.skipped:
        head.append(f"kept back from {inst.skipped[:12]}")
    # Its language servers, each with where its program is: a plugin names
    # the binary and never installs it.
    from yvsai.core.lsp import servers as lsp

    head += [_line(x) for x in lsp.describe(inst, plan)]
    prep = _as_prepared(inst, plan)
    _print_card(
        app,
        "\n".join(head) + "\n" + card.card(prep, inst.fenced, card.cost(plan)),
    )


def _config(app, rest: str) -> None:
    """`/plugin config <name>`: its settings as a dialog where the screen has
    one, every key asked again where it has not."""
    from yvsai import commands as C
    from yvsai.store.plugins import install

    name, _, more = rest.strip().partition(" ")
    key, _, value = more.strip().partition(" ")
    inst = _find(app, name)
    if inst is None:
        return
    plan = _plan(inst)
    if not plan.user_config:
        _say(app, "info", f"{inst.name} asks for no settings")
        return
    if key:
        return _config_key(app, inst, plan, key, value)
    if C.open_dialog(app, lambda: _config_spec(app, inst, plan)):
        return
    if _screen(app) is None:
        _say(app, "info", "nothing asked — no screen to ask on")
        return
    got = _ask_config(app, plan, inst.name)
    if not got:
        _say(app, "info", "nothing changed")
        return
    install.save_config(inst, plan, got)
    _reloaded(app)
    _say(app, "ok", f"saved {', '.join(sorted(got))} for {inst.name}")


def _config_key(app, inst, plan, key: str, value: str) -> None:
    """One setting, set or asked: the per-key form of `/plugin config`."""
    from yvsai.store.plugins import install, userconfig

    spec = (plan.user_config or {}).get(key)
    if not isinstance(spec, dict):
        _say(
            app,
            "error",
            f"{inst.name} declares no setting {_line(key)!r}: it reads "
            + ", ".join(sorted(map(str, plan.user_config))),
        )
        return
    if spec.get("sensitive"):
        if value.strip():
            _say(
                app,
                "error",
                f"{key} is a secret, so it is asked for on a hidden prompt "
                f"and never taken off a typed line: /plugin config "
                f"{inst.name} {key}",
            )
            return
        fn = getattr(app, "ask_secret", None)
        title = _line(spec.get("title") or key)
        try:
            got = fn(f"{inst.name} · {title}", "") if callable(fn) else None
        except Exception:  # noqa: BLE001
            got = None
        if not (isinstance(got, str) and got.strip()):
            _say(app, "info", "nothing changed")
            return
        install.save_config(inst, plan, {key: got.strip()})
        _reloaded(app)
        _say(app, "ok", f"saved {key} for {inst.name}")
        return
    if not value.strip():
        got = _ask_config(app, _Only(plan, key), inst.name)
        if not got:
            _say(app, "info", "nothing changed")
            return
        install.save_config(inst, plan, got)
        _reloaded(app)
        _say(app, "ok", f"saved {key} for {inst.name}")
        return
    try:
        kept = userconfig.coerce(spec, value)
    except ValueError as e:
        _say(app, "error", f"{key} not set: {e}")
        return
    if kept in ("", []):
        install.forget_value(inst, key)
        _reloaded(app)
        _say(app, "ok", f"{key} unset for {inst.name}")
        return
    install.save_config(inst, plan, {key: kept})
    _reloaded(app)
    shown = ", ".join(kept) if isinstance(kept, list) else kept
    _say(app, "ok", f"{key} = {_line(shown)} for {inst.name}")


class _Only:
    """A plan reduced to one of its settings, for asking that one."""

    def __init__(self, plan, key: str):
        self.user_config = {key: plan.user_config[key]}


def _takes(spec: dict, t: str) -> str:
    """What a setting with no description of its own takes, in words: its name
    beside itself was what the dialog drew before."""
    opts = spec.get("options")
    if isinstance(opts, list) and opts:
        words = [_line(str(o)) for o in opts]
        listed = (
            f"{', '.join(words[:-1])} or {words[-1]}"
            if len(words) > 1
            else words[0]
        )
        return f"{'Any' if spec.get('multiple') else 'One'} of {listed}."
    if t == "boolean":
        return "On or off."
    if t == "number":
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None and hi is not None:
            return f"A number from {lo} to {hi}."
        return "A number."
    if t == "directory":
        return "A folder."
    if t == "file":
        return "A file."
    return ""


def _config_spec(app, inst, plan=None):
    """`/plugin config <name>`'s dialog: a row a setting, each with its type's
    control."""
    from yvsai.store.plugins import install, userconfig
    from yvsai.ui import dialog as D

    plan = plan or _plan(inst)
    have = dict(install.config_of(inst))
    name = inst.name
    rows = []
    for key, spec in (plan.user_config or {}).items():
        key = str(key)
        spec = spec if isinstance(spec, dict) else {}
        title = _line(spec.get("title") or key)
        about = _line(spec.get("description") or "")
        t = userconfig.kind(spec)
        if spec.get("required"):
            about = (about + " · required").strip(" ·")

        def line(v, key=key, spec=spec):
            if isinstance(v, bool):
                v = "true" if v else "false"
            if isinstance(v, list):
                v = ", ".join(map(str, v))
            text = "" if v is None else str(v)
            if not spec.get("sensitive"):
                have[key] = text
            return f"/plugin config {name} {key} {text}".rstrip()

        common = dict(
            help=about or _takes(spec, t),
            live=False,
            words=title,
            line=line,
        )
        d = userconfig.default(spec)
        if d:
            common["default"] = (d == "true") if t == "boolean" else d
        if spec.get("sensitive"):
            rows.append(
                D.Row(
                    key,
                    title,
                    D.ACTION,
                    get=lambda key=key: key in have,
                    show=lambda v: "set" if v else "not set",
                    **dict(
                        common,
                        help=(about + " — " if about else "")
                        + "asked on a hidden prompt, kept in the keyring",
                        line=lambda _v, key=key: (
                            f"/plugin config {name} {key}"
                        ),
                    ),
                )
            )
            continue

        def get(key=key, t=t, d=d):
            v = have.get(key, d)
            if t == "boolean":
                return v == "true"
            return v

        def check(raw, spec=spec):
            return userconfig.coerce(spec, raw)

        opts = spec.get("options")
        if t == "boolean":
            rows.append(D.Row(key, title, D.TOGGLE, get=get, **common))
        elif isinstance(opts, list) and opts and not spec.get("multiple"):
            rows.append(
                D.Row(
                    key,
                    title,
                    D.CHOICE,
                    get=get,
                    values=[str(o) for o in opts],
                    **common,
                )
            )
        elif t == "number":
            rows.append(
                D.Row(
                    key,
                    title,
                    D.NUMBER,
                    get=get,
                    values=_number_presets(spec),
                    check=check,
                    **common,
                )
            )
        else:
            rows.append(
                D.Row(key, title, D.TEXT, get=get, check=check, **common)
            )
    return D.Spec(
        f"plugin config · {name}",
        [(name, rows)],
        about="Each change is saved as it is made; a secret is asked "
        "for on a hidden prompt.",
    )


def _number_presets(spec: dict) -> list:
    """A number row's steps: its bounds and default, where it has them."""
    out = []
    for k in ("min", "default", "max"):
        v = spec.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(v)
    return sorted(set(out))


def _update(app, rest: str) -> None:
    from yvsai.store.plugins import install, store, update

    only = ""
    if rest.strip():
        inst = _find(app, rest)
        if inst is None:
            return
        only = inst.id
    before = {i.id: i.path for i in store.load().values()}
    if not before:
        _say(app, "info", "no plugins installed")
        return
    said: list = []
    checked = update.run_pass(app, said.append, only=only, here=True)
    after = {i.id: i.path for i in store.load().values()}
    got = _reloaded(app) if after != before else None
    for line in said:
        update.row(app, line)
    for line in update.offer(app, only=only):
        update.row(app, line)
    # A failed `npm install` is tried again whatever the version check
    # found: its sentence names this command as the way to.
    retried = install.retry_npm(only)
    for line in _npm(app, retried):
        render.result_row("Plugin", _line(line), app.t, mark="✦")
    if got is not None and (got.counts or got.rest):
        _done(app, "Reload", "the plugins read again", got=got, mark="↻")
    if not checked and not retried:
        render.result_row("Update", "nothing to check", app.t, mark="↻")
    elif checked and not said and not retried:
        n = len(checked)
        render.result_row(
            "Update",
            f"{n} plugin{'s' * (n != 1)} checked · nothing newer",
            app.t,
            mark="↻",
        )


def _browse(app, rest: str) -> None:
    import yvsai.commands as C
    from yvsai.store.plugins import install

    name = rest.strip()
    if not name and C.open_dialog(app, lambda: _browse_spec()):
        return
    if not name:
        names = sorted(install.markets())
        _say(
            app,
            "info",
            "name a marketplace: "
            + ", ".join(names)
            + " — /plugin browse <name>",
        )
        return
    try:
        m = install.load_market(name)
    except ValueError as e:
        _say(app, "error", str(e))
        return
    rows, picks = [], []
    for e in sorted(m.entries.values(), key=lambda e: e.name):
        mark = "⧫" if e.runnable else "✗"
        what = e.description if e.runnable else e.why
        rows.append(
            _line(f"  {mark} {e.name:<24} {e.version or '':<10} {what}")[:160]
        )
        picks.append(e.name if e.runnable else None)
    if not rows:
        rows, picks = [f"  {name} lists no plugins"], [None]
    screen = _screen(app)
    if screen is None:
        for r in rows:
            render.console().print(r, markup=False, highlight=False)
        return

    def pick(i: int) -> None:
        if 0 <= i < len(picks) and picks[i]:
            line = f"/plugin install {picks[i]}@{name}"
            C.submit(
                app, line, lambda: cmd_plugin(app, line[len("/plugin ") :])
            )

    screen.show_aside(
        f"plugins · {name}",
        "\n".join(rows),
        rows=C.PANEL_ROWS,
        wrap=False,
        pick=pick,
    )


# The marketplaces built in, named by whose they are on a tab: the repository
# names say it less plainly than the vendor does.
_TABS = {"claude-plugins-official": "anthropic", "openai-curated": "openai"}


def _tab(market: str) -> str:
    return _TABS.get(market, market)


def _browse_spec():
    """A row is a plugin, the column beside it what it does, and Enter sends
    the install line a user would type, which puts its card up as ever."""
    from yvsai.store.plugins import install
    from yvsai.ui import dialog as D

    names = sorted(install.markets(), key=lambda n: (n not in _TABS, n))
    tabs = []
    for name in names:
        try:
            m = install.load_market(name)
        except ValueError as e:
            tabs.append(
                (
                    _tab(name),
                    [
                        D.Row(
                            f"{name}:",
                            "not read",
                            D.PICK,
                            off=_line(str(e)),
                            words=name,
                        )
                    ],
                )
            )
            continue
        rows = []
        # Grouped by the category the entry gives, those with none
        # last.
        for e in sorted(
            m.entries.values(),
            key=lambda e: (not e.category, e.category.lower(), e.name),
        ):
            what = _line(e.description)
            # What it holds, in words off the entry alone: left
            # blank where the entry does not say, since knowing
            # would mean fetching every plugin.
            holds = " ".join(getattr(e, "badges", ()) or ())
            shown = (
                f"{e.name} · {_line(e.display_name)}"
                if e.display_name and e.display_name != e.name
                else e.name
            )
            rows.append(
                scoped(
                    D.Row(
                        f"{name}:{e.name}",
                        shown,
                        D.PICK,
                        help=" · ".join(
                            b
                            for b in (
                                _line(e.category),
                                what,
                                holds and f"holds {holds}",
                                e.version and f"v{e.version}",
                            )
                            if b
                        ),
                        tail=" · ".join(b for b in (holds, what) if b),
                        line=lambda _v, p=e.name, m=name: (
                            f"/plugin install {p}@{m}"
                        ),
                        closes=True,
                        off="" if e.runnable else _line(e.why),
                        words=f"{name} {_tab(name)} {what} {holds} "
                        f"{_line(e.display_name)} {_line(e.category)}",
                    ),
                    lambda s, p=e.name, m=name: (
                        f"/plugin install {scope_flag(s)}{p}@{m}"
                    ),
                )
            )
        if rows:
            tabs.append((_tab(name), rows))
    return D.Spec(
        "plugins",
        tabs,
        about="Type to search every marketplace. Enter shows what a "
        "plugin runs before anything is installed.",
    )


def _marketplace(app, rest: str) -> None:
    from yvsai.store.plugins import install

    act, _, more = rest.partition(" ")
    act, more = act.strip().lower(), more.strip()
    if act == "add" and more:
        try:
            m = install.add_market(more)
        except ValueError as e:
            _say(app, "error", str(e))
            return
        _say(
            app,
            "ok",
            f"added the marketplace {m.name}: {len(m.entries)} plugin(s) · "
            f"/plugin browse {m.name}",
        )
        return
    if act == "remove" and more:
        if install.remove_market(more):
            _say(
                app,
                "ok",
                f"removed the marketplace {more}; what was installed from "
                f"it stays installed",
            )
        else:
            _say(app, "error", f"no added marketplace named {more!r}")
        return
    if act == "list":
        added = install.added_markets()
        for name, label in sorted(install.markets().items()):
            kind = "added" if name in added else "known"
            render.console().print(
                _line(f"  {name:<28} {kind:<6} {label}"),
                markup=False,
                highlight=False,
            )
        return
    if act == "update":
        names = [more] if more else sorted(install.kept_markets())
        for name in names:
            try:
                m = install.load_market(name, refresh=True)
            except ValueError as e:
                _say(app, "error", str(e))
                continue
            _say(app, "ok", f"{name}: {len(m.entries)} plugin(s)")
        if not names:
            _say(app, "info", "no marketplace has been read yet")
        return
    _say(
        app,
        "error",
        "usage: /plugin marketplace add <source> | remove <name> | list | "
        "update [name]",
    )


def _name_and_folder(app, rest: str, verb_line: str):
    parts = rest.split(maxsplit=1)
    if len(parts) < 2:
        _say(app, "error", f"usage: /plugin {verb_line} <name> <folder>")
        return None, None
    return parts[0], Path(parts[1]).expanduser()


def _new(app, rest: str) -> None:
    from yvsai.store.plugins import pack

    name, folder = _name_and_folder(app, rest, "new")
    if name is None:
        return
    try:
        path = pack.new(name, folder)
    except ValueError as e:
        _say(app, "error", str(e))
        return
    _say(app, "ok", f"made the plugin {name} in {path}")
    _say(app, "info", f"/plugin validate {path} reads it as an install would")


def _pick_label(i: int, pick) -> str:
    from yvsai.store.plugins.runs import _shown

    return f"{i + 1}. {pick.kind} {_shown(pick.name)[:120]}"


def _pack(app, rest: str) -> None:
    from yvsai.core.ask import Option
    from yvsai.store.plugins import pack

    name, folder = _name_and_folder(app, rest, "pack")
    if name is None:
        return
    if _screen(app) is None:
        _say(app, "info", "nothing packed — no screen to ask on")
        return
    have = pack.available()
    if not have:
        _say(app, "info", "nothing of yours to pack yet")
        return
    labels = [_pick_label(i, p) for i, p in enumerate(have)]
    picked, _ = _ask(
        app,
        f"What goes into {name}? Secrets never travel: a key becomes a "
        f"setting the plugin asks for.",
        [Option(lb) for lb in labels],
        header="plugin pack",
        kind="many",
    )
    chosen = [have[i] for i, lb in enumerate(labels) if lb in picked]
    if not chosen:
        _say(app, "info", "nothing packed")
        return
    try:
        path, notes = pack.pack(name, folder, chosen)
    except ValueError as e:
        _say(app, "error", str(e))
        return
    _say(app, "ok", f"packed {len(chosen)} into {path}")
    for n in notes:
        _say(app, "info", n)


def _validate(app, rest: str) -> None:
    from yvsai.store.plugins import card, install, pack

    folder = rest.strip()
    if not folder:
        _say(app, "error", "usage: /plugin validate <folder>")
        return
    where = Path(folder).expanduser()
    try:
        plan = pack.validate(where)
    except (OSError, ValueError) as e:
        _say(app, "error", f"could not read {where}: {e}")
        return
    if plan.problems:
        _say(
            app,
            "error",
            f"{where} is not installable: " + "; ".join(plan.problems[:6]),
        )
        return
    prep = install.Prepared(
        pinned=install._pinned_of(
            {"kind": "folder", "url": str(where), "label": str(where)}
        ),
        market="local",
        staged=where,
        plan=plan,
        runs=("", []),
    )
    _print_card(app, card.card(prep, install._can_fence(), card.cost(plan)))


@command(
    "reload",
    "pick up plugins, MCP servers and skills added or changed since the "
    "last message, here or anywhere else",
    group="tools",
)
def cmd_reload(app, arg: str = ""):
    """What a typed message does before its request (`core/livereload.py`), now
    and for every part whether or not it moved."""
    from yvsai.core import livereload

    livereload.check(app, force=True)
