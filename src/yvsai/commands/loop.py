"""The loop: keep working toward a want while you're away."""

from __future__ import annotations

import time

from yvsai.commands import command
from yvsai.core import loopdriver
from yvsai.core import loop as loop_mod
from yvsai.store import goals
from yvsai.tools import permissions
from yvsai.ui import render
from yvsai.ui.palette import Item


@command(
    "loop",
    "keep working toward a want while you are away — "
    "[smart] [endless] [<time>] [yolo] [:<want>]",
    group="session",
    choices=lambda app: _choices(app),
    verbs={
        "stop": "end the loop and hand the conversation back to you",
        "status": "what the loop is doing, and how long left",
        "checker": "the model that verifies each pass, separate from the worker",
    },
    free=True,
    view=True,
    live=True,
    lists=("status",),
    dialog=True,
    # Naming the checker is a value; starting or stopping a loop acts.
    switch=lambda arg: arg.split()[:1] == ["checker"] and len(arg.split()) > 1,
)
def cmd_loop(app, arg: str = "") -> None:
    t, R = app.t, render
    said = (arg or "").strip()
    import yvsai.commands as C

    if not said and C.open_dialog(app, lambda: _loop_spec(app)):
        return

    # `checker` is a config verb, not a loop invocation. Picking a model
    # from the palette composes `/loop checker provider:model`, and it
    # lands here.
    head = said.split(maxsplit=1)
    if head and head[0].lower() == "checker":
        _checker(app, head[1].strip() if len(head) > 1 else "")
        return

    try:
        inv = loop_mod.parse_invocation(arg)
    except loop_mod.LoopError as e:
        R.error(str(e), t)
        return

    lp = app.loop

    if inv.verb == "stop":
        if not lp.active:
            R.info("no loop is running", t)
        else:
            loopdriver.finish(app, "stopped by you")
        return

    if inv.verb == "status":
        _status(app, lp)
        return

    # Start. A running loop is replaced, not stacked.
    if lp.active:
        R.info("a loop is already running — /loop stop first", t)
        return
    if not inv.want:
        # No want: the goal already open is the anchor. Refused when
        # there is none.
        goal = goals.current(app._goal_scope())
        if goal is None:
            R.error(
                "no goal is open — /loop [smart] [<time>] :<what you want>, "
                "or set one with /goal first",
                t,
            )
            return
        inv.want = goal.text

    now = time.time()
    lp.start(inv, now)
    lp.on_goal = not said.partition(":")[2].strip()
    loopdriver.begin(app)
    lp.prev_mode = permissions.approvals.session_mode
    if inv.yolo and lp.prev_mode != "yolo":
        from yvsai.commands.tools import apply_mode

        apply_mode(app, "yolo", save=False)

    kind = loop_mod.kind_label(inv.smart, inv.endless)
    when = (
        f"for {loop_mod.fmt_duration(inv.duration)}"
        if inv.duration
        else "with no time limit"
    )
    R.ok(f"looping ({kind}) {when} — /loop stop to end", t)
    R.info(f"  {'goal' if lp.on_goal else 'want'}: {inv.want}", t)
    if inv.endless:
        # The whole point of endless: there is no done, so nothing but
        # you (or a broken endpoint) ends it.
        R.info("  (endless: no finish — it keeps working until /loop stop)", t)
    elif not inv.smart:
        R.info(
            "  (plain: no checker — it ends when the goal is marked done; "
            "/loop smart :… adds fresh-eyes review)",
            t,
        )


# The lengths a loop is offered; a write-in takes any `parse_duration` reads
# (`90m`, `1h30m`).
_LENGTHS = ("no limit", "30m", "1h", "2h", "4h", "8h", "12h")


def loop_line(form: dict) -> str:
    """The `/loop` line a form's fields make: the grammar `parse_invocation`
    reads, prefixes in its order and the want after the colon."""
    words = ["/loop"]
    if form.get("kind") in ("smart", "endless"):
        words.append(form["kind"])
    if form.get("time") and form["time"] != "no limit":
        words.append(form["time"])
    if form.get("yolo"):
        words.append("yolo")
    want = " ".join(str(form.get("want") or "").split())
    # Always the colon: with nothing before it and no want, `/loop` alone
    # is the bare form
    return f"{' '.join(words)} :{want}"


_KIND_SAID = {
    "plain": "Plain ends when the goal is marked done.",
    "smart": "Smart: a checker reviews each pass and holds it to the goal.",
    "endless": "Endless has no finish: only /loop stop ends it.",
}


def _checker_row(app):
    """The model that checks a smart loop: a setting of every loop, the same
    row whether one is running or not."""
    from yvsai.ui import dialog as D

    return D.Row(
        "checker",
        "Checker",
        D.CHOICE,
        help="The model that reviews a smart loop's passes; default is "
        "the worker's own.",
        get=lambda: str(app.settings.get("loop_checker") or "") or "default",
        default="default",
        values=["default", *_provider_models(app)],
        line=lambda v: f"/loop checker {v}",
        group="Every smart loop",
    )


def _loop_spec(app):
    """A running loop's state, its stop and the checker; otherwise the start as
    a form whose one action is the line a user would type, checked by the
    grammar that will read it, and the checker under it."""
    from yvsai.ui import dialog as D

    lp = app.loop
    if lp.active:
        return _running_spec(app, lp)

    goal = goals.current(app._goal_scope())
    form = {"kind": "plain", "time": "no limit", "yolo": False, "want": ""}

    def kept(key):
        return lambda v: form.__setitem__(key, v)

    def check_time(text: str) -> str:
        text = text.strip().lower()
        if text in ("", "no limit", "none"):
            return "no limit"
        loop_mod.parse_duration(text)
        return text

    def check_want(text: str) -> str:
        text = " ".join(text.split())
        if not text and goal is None:
            raise ValueError("no goal is open — say what the loop is for")
        return text

    def start(_v) -> str:
        if not form["want"] and goal is None:
            return ""
        return loop_line(form)

    def length_said() -> str:
        if form["time"] == "no limit":
            return (
                "It runs until it is done or stopped. Enter lists lengths "
                "and takes another: 90m, 1h30m."
            )
        return (
            f"It stops after {form['time']}. Enter lists lengths and takes "
            "another: 90m, 1h30m."
        )

    group = "Start a loop"
    rows = [
        D.Row(
            "kind",
            "Kind",
            D.CHOICE,
            help=lambda: _KIND_SAID.get(form["kind"], ""),
            get=lambda: form["kind"],
            default="plain",
            values=("plain", "smart", "endless"),
            keep=kept("kind"),
            group=group,
        ),
        D.Row(
            "time",
            "Length",
            D.CHOICE,
            help=length_said,
            get=lambda: form["time"],
            default="no limit",
            values=_LENGTHS,
            check=check_time,
            keep=kept("time"),
            group=group,
        ),
        D.Row(
            "yolo",
            "Run in yolo",
            D.TOGGLE,
            help="Nothing asks before it runs while the loop does; the "
            "mode goes back when it ends.",
            get=lambda: form["yolo"],
            default=False,
            keep=kept("yolo"),
            group=group,
        ),
        D.Row(
            "want",
            "Works toward",
            D.TEXT,
            help=(
                f"Empty works toward the open goal: {D.one_line(goal.text)}"
                if goal is not None
                else "What it works toward. No goal is open, so one is needed."
            ),
            get=lambda: form["want"],
            check=check_want,
            keep=kept("want"),
            show=lambda v: v or ("the open goal" if goal else "—"),
            group=group,
        ),
        D.Row(
            "start",
            "Start the loop",
            D.ACTION,
            help=lambda: (
                start(None)
                or "No goal is open: write what it works toward first."
            ),
            line=start,
            # yolo is a change of mode, and the form is one Enter
            # from it: asked as the /mode row is, naming where the
            # mode goes back.
            confirm=lambda _o, _n: (
                "This loop runs in yolo: no command asks before it runs "
                "until the loop ends, and the mode goes back to "
                f"{permissions.approvals.session_mode} then."
                if form["yolo"]
                and permissions.approvals.session_mode != "yolo"
                else None
            ),
            closes=True,
            words="go",
            group=group,
        ),
        _checker_row(app),
    ]
    return D.Spec(
        "Loop",
        [("Loop", rows)],
        start="want",
        subtitle="not running",
        placeholder="Search fields…",
        about="A loop keeps working toward what it was given while you "
        "are away.",
    )


def _running_spec(app, lp):
    """The loop that is running: where it stands as a page of facts, its stop,
    and the checker."""
    from yvsai.ui import dialog as D

    kind = loop_mod.kind_label(lp.smart, lp.endless)
    turns = f"{lp.iterations} turn{'' if lp.iterations == 1 else 's'}"

    def stands():
        goal = goals.current(app._goal_scope())
        if lp.deadline is not None:
            left = loop_mod.fmt_duration(lp.remaining(time.time()))
        else:
            left = "no limit — only /loop stop ends it"
        facts = [
            ("Kind", kind),
            ("Turns", str(lp.iterations)),
            ("Goal", goal.text if goal else "not set yet"),
            ("Works toward", lp.want),
            ("Time left", left),
        ]
        if lp.paused:
            facts.append(("Paused", "waiting for you"))
        return D.Page(
            D.DETAIL,
            "Where it stands",
            subtitle=f"{kind} · {turns}",
            facts=facts,
            tabs=[("", [D.back_row()])],
        )

    rows = [
        D.Row(
            "status",
            "Where it stands",
            D.ACTION,
            help="Its kind, its turns, the goal and how long is left.",
            page=stands,
        ),
        D.Row(
            "stop",
            "Stop the loop",
            D.ACTION,
            help="End the loop and hand the conversation back.",
            line=lambda _v: "/loop stop",
            closes=True,
        ),
        _checker_row(app),
    ]
    return D.Spec(
        "Loop",
        [("Loop", rows)],
        subtitle=f"running · {kind} · {turns}",
        about="A loop is running.",
    )


def _status(app, lp) -> None:
    t, R = app.t, render
    if not lp.active:
        R.info(
            "no loop is running — /loop [smart] [<time>] :<what you want>", t
        )
        return
    kind = loop_mod.kind_label(lp.smart, lp.endless)
    R.info(f"loop: {kind}, {lp.iterations} turn(s)", t)
    goal = goals.current(app._goal_scope())
    R.info(f"  goal: {goal.text if goal else '(not set yet)'}", t)
    R.info(f"  want: {lp.want}", t)
    if lp.deadline is not None:
        left = loop_mod.fmt_duration(lp.remaining(time.time()))
        R.info(f"  time left: {left}", t)
    else:
        R.info("  time: no limit — only /loop stop ends it", t)
    if lp.paused:
        R.info("  paused, waiting for you", t)


def _provider_models(app) -> list[str]:
    """Every hosted `provider:model`, the current provider first."""
    out: list[str] = []
    try:
        from yvsai.backend import providers as prov

        items = prov.providers.items
        active = prov.providers.current()
        here = getattr(active, "name", "") or ""
        order = ([here] if here in items else []) + sorted(
            n for n in items if n != here
        )
        for name in order:
            p = items[name]
            listed = list(p.models) or ([p.model] if p.model else [])
            for m in listed:
                pair = f"{name}:{m}"
                if pair not in out:
                    out.append(pair)
    except Exception:  # noqa: BLE001
        pass
    return out


def _checker_models(app) -> list[Item]:
    """The third level under `/loop checker`: the picker rows."""
    rows = [
        Item(
            "default",
            label="checker · default (the worker's own model)",
            hint="clear any override",
        )
    ]
    for pair in _provider_models(app):
        rows.append(
            Item(
                value=pair,
                label=f"checker · {pair}",
                hint="review a smart loop with this model",
            )
        )
    return rows


def _choices(app) -> list[Item]:
    """The `/loop` palette: the start verbs, and `checker`."""
    return [
        Item(
            "smart :",
            hint="supervised — a fresh-eyes checker holds it to the goal",
            prompt="smart :",
        ),
        Item(
            ":",
            hint="plain — re-nudge toward the goal until it is marked done",
            prompt=":",
        ),
        Item("stop", hint="end the running loop"),
        Item("status", hint="goal, time left, iterations"),
        Item(
            "checker",
            hint="which model reviews a smart loop — opens the picker",
            choices=_checker_models,
        ),
    ]


def _checker(app, rest: str) -> None:
    """Read, set, or clear `loop_checker`."""
    t, R = app.t, render
    from yvsai.store import settings as store

    if not rest:
        cur = str(app.settings.get("loop_checker", "") or "")
        R.info(
            f"loop checker: {cur or 'default (same model as the worker)'}", t
        )
        R.info(
            "  pick from /loop checker (the list), or "
            "/loop checker <provider:model> · default to clear",
            t,
        )
        return

    from yvsai.core import changes

    was = str(app.settings.get("loop_checker", "") or "") or "default"
    if rest.lower() in ("default", "off", "none", "clear", "-"):
        app.settings["loop_checker"] = ""
        store.save_settings(app.settings)
        changes.changed(
            app,
            "loop_checker",
            was,
            "default",
            meaning="a smart loop is checked by the worker's own model",
        )
        return

    # Resolve exactly the way a spawn does, so the same names work and the
    # same ambiguity is caught rather than sent to a provider that will
    # 404.
    from yvsai.backend import providers as prov
    from yvsai.tools.agent import spawn_target

    active = prov.providers.current()
    name, model, ask = spawn_target(rest, active, prov.providers.items)
    if ask:
        from yvsai.commands.advisor import say_model_refused

        say_model_refused(ask, "/loop checker", t)
        return
    if not model:
        R.error(f"could not resolve a model from {rest!r}", t)
        return
    if len(model.split()) > 1:
        # No endpoint names a model with a space in it.
        R.error(
            f"{model!r} is not a model name — a model id has no spaces; "
            "pick one from /loop checker",
            t,
        )
        return
    pair = f"{name}:{model}" if name else model
    app.settings["loop_checker"] = pair
    store.save_settings(app.settings)
    changes.changed(app, "loop_checker", was, pair)
