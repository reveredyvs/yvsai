"""`/cron`: scheduled tasks: what is set, what ran, and what did not."""

from __future__ import annotations

import re
import time

import yvsai.commands as C
from yvsai.commands import command
from yvsai.core.cron import schedule as sched
from yvsai.core.cron import (
    export as cron_export,
    run as cron_run,
    tick as cron_tick,
)
from yvsai import paths
from yvsai.store import cron as store
from yvsai.ui import render
from yvsai.ui.palette import Item

USAGE = (
    "/cron · add <name> <schedule> :<brief> · run <name> · "
    "mode <name> manual|yolo · sandbox <name> off|workspace|readonly · "
    "on|off <name> · "
    "keep <name> · rm <name> · log <name> · export <name> [systemd|launchd|"
    "crontab] · export health"
)

# A mark, never a colour.
_MARKS = {
    "ok": "✓",
    "changed": "◆",
    "failed": "✗",
    "skipped": "·",
    "dropped": "·",
    "fired": "◍",
    "claimed": "◍",
    "removed": "✗",
    "concluded": "◆",
}


def _next(task, now: float, count: int = 1) -> str:
    try:
        s = sched.parse_schedule(task.schedule, task.zone)
    except sched.CronError:
        return "unparseable"
    fires = sched.next_fires(s, now, count, anchor=task.created_at)
    if not fires:
        return "never again"
    return ", ".join(store.local_time(f, task.zone) for f in fires)


def _task_rows(app, now: float):
    tasks = store.all_tasks()
    if not tasks:
        return ["  no scheduled tasks — /cron add <name> <when> :<what>"], []
    pad = max(len(t.name) for t in tasks) + 2
    lines, acts = [], []
    for t in tasks:
        last = store.last(t.name)
        outcome = last.get("result") or last.get("reason") or "never run"
        mark = _MARKS.get(str(outcome), "·")
        state = "on " if t.enabled else "off"
        temp = " ⏳" if t.expires_at else ""
        lines.append(
            f"  {mark} {t.name:<{pad}}{state}  {t.schedule:<14}"
            f"next {_next(t, now):<17}{outcome}{temp}"
        )
        acts.append(t.name)
    lines += ["", "  enter pauses or resumes · /cron run <name> to fire now"]
    acts += [None, None]
    return lines, acts


def _run_rows(now: float):
    rows = []
    for t in store.all_tasks():
        for r in store.runs(t.name, 25):
            rows.append((r.get("at", 0.0), t, r))
    rows.sort(key=lambda x: x[0], reverse=True)
    if not rows:
        return ["  nothing has run yet"]
    out = []
    for at, t, r in rows[:60]:
        event = str(r.get("event", ""))
        what = r.get("result") or r.get("reason") or event
        mark = _MARKS.get(str(what), _MARKS.get(event, "·"))
        detail = str(r.get("summary", ""))[:44]
        out.append(
            f"  {mark} {store.local_time(at, t.zone)}  {t.name:<16}"
            f"{what:<14}{detail}"
        )
    return out


def _health_rows(now: float):
    rows = cron_run.health(now)
    out = ["  the real watchdog is outside — /cron export health", ""]
    if not rows:
        out.append("  every task is on time")
        return out
    for r in rows:
        since = r.get("since") or 0
        # The task's own zone. `health()` puts it on every row and
        # `--cron-health` uses it.
        when = (
            store.local_time(since, r.get("zone", "UTC")) if since else "never"
        )
        out.append(f"  ✗ {r['task']:<20}{r['state']:<12}since {when}")
    return out


def _tabs(app):
    now = time.time()
    lines, acts = _task_rows(app, now)

    def toggle(i):
        if 0 <= i < len(acts) and acts[i]:
            t = store.load(acts[i])
            if t is not None:
                store.update(t.name, enabled=not t.enabled)
            cmd_cron(app, "")

    return [
        ("tasks", lines, toggle),
        ("runs", _run_rows(now), None),
        ("health", _health_rows(now), None),
    ]


def _choices(app):
    return [
        Item("add", hint="schedule one", prompt="name when :brief"),
        Item("run", hint="fire one now", prompt="task name"),
        Item(
            "mode",
            hint="manual asks, yolo does not",
            prompt="task name manual|yolo",
        ),
        Item(
            "sandbox",
            hint="the fence it runs inside",
            prompt="task name off|workspace|readonly",
        ),
        Item("on", hint="resume", prompt="task name"),
        Item("off", hint="pause", prompt="task name"),
        Item("keep", hint="stop it expiring", prompt="task name"),
        Item("rm", hint="delete it", prompt="task name"),
        Item("log", hint="its runs", prompt="task name"),
        Item("export", hint="hand the clock to the OS", prompt="task name"),
    ]


@command(
    "cron",
    "scheduled tasks: list them, add one, fire one now",
    group="session",
    panel=True,
    choices=_choices,
    verbs={
        "add": "a task from a name, when it runs and, after a colon, what",
        "run": "fire one scheduled task now rather than at its time",
        "mode": "whether a task asks before acting (manual) or not (yolo)",
        "sandbox": "the fence a task runs inside: off, workspace or readonly",
        "on": "let a task that was switched off fire again",
        "off": "stop it firing, keeping the task",
        "keep": "make a task the model scheduled yours, so it never expires",
        "rm": "delete a scheduled task for good, its results included",
        "log": "what a task did, run by run",
        "export": "a systemd or launchd unit",
        "list": "every task, what ran and the clock's health, as a panel",
    },
    confirm=["rm"],
    view=True,
    lists=("log",),
    dialog=True,
)
def cmd_cron(app, arg: str = "") -> None:
    t, R = app.t, render
    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: _cron_spec(app)):
        return
    if not said or said.lower() == "list":
        screen = getattr(app, "screen", None)
        if screen is None:
            C.show_panel(app, "cron", _task_rows(app, time.time())[0])
            return
        screen.show_aside(
            "cron", "", rows=C.PANEL_ROWS, wrap=False, tabs=_tabs(app)
        )
        return

    verb, _, rest = said.partition(" ")
    rest = rest.strip()
    fn = {
        "add": _add,
        "run": _run,
        "mode": _mode,
        "sandbox": _sandbox,
        "on": _on,
        "off": _off,
        "keep": _keep,
        "rm": _rm,
        "log": _log,
        "export": _export,
    }.get(verb.lower())
    if fn is None:
        R.error(USAGE, t)
        return
    try:
        fn(app, rest)
    except store.CronError as e:
        R.error(str(e), t)


def add_line(form: dict) -> str:
    """The `/cron add` line a form makes: name, when, and the brief after the
    colon, which `_add` reads verbatim."""
    name = "".join(str(form.get("name") or "").split())
    when = " ".join(str(form.get("when") or "").split())
    brief = " ".join(str(form.get("brief") or "").split())
    if not (name and when and brief):
        return ""
    return f"/cron add {name} {when} :{brief}"


class _Held:
    """A task's switch, mode and fence as this dialog has them."""

    def __init__(self, task) -> None:
        self.v = {
            "enabled": task.enabled,
            "mode": task.mode,
            "sandbox": task.sandbox,
        }
        self._asked: dict = {}

    def get(self, field: str):
        return lambda: self.v[field]

    def line(self, field: str, compose):
        def make(value):
            self._asked[field] = value
            return compose(value)

        return make

    def sent(self, field: str):
        def took() -> str:
            if field in self._asked:
                self.v[field] = self._asked.pop(field)
            return ""

        return took


_MODE_SAID = {
    "manual": "Manual asks before it acts; with nobody there to answer, "
    "it stalls and says what it needed.",
    "yolo": "Yolo runs without asking, inside its fence.",
}
_FENCE_SAID = {
    "off": "No fence: its commands can read and write anywhere you can.",
    "workspace": "It writes its working folder and its scratch, and reads "
    "only what the sandbox lists.",
    "readonly": "It reads anything and writes only its scratch.",
}


def _outcome(last: dict, task) -> str:
    """How the last run went, in words, with when in the task's own wall clock."""
    from yvsai.ui import dialog as D

    what = last.get("result") or last.get("reason")
    if not what:
        return "never run"
    at = last.get("at")
    when = store.local_time(at, task.zone) if at else ""
    return " · ".join(x for x in (D.one_line(what), when) if x)


def _cron_spec(app):
    """The tasks, each a switch with a page; a form to add one; the runs and
    the clock's health one row away."""
    from yvsai.ui import dialog as D

    now = time.time()
    tasks = store.all_tasks()
    rows = []
    for task in tasks:
        n = task.name
        held = _Held(task)
        last = store.last(n)
        when = _next(task, now)
        outcome = _outcome(last, task)

        def switch_line(on, n=n):
            return f"/cron {'on' if on else 'off'} {n}"

        def help_(task=task, held=held, outcome=outcome):
            mode, fence = held.v["mode"], held.v["sandbox"]
            said = f"Last run: {outcome}. Mode {mode}, sandbox {fence}."
            if task.expires_at:
                said += (
                    " The model scheduled it; it expires "
                    f"{store.local_time(task.expires_at, task.zone)}."
                )
            return said

        rows.append(
            D.Row(
                n,
                D.one_line(n),
                D.TOGGLE,
                help=help_,
                get=held.get("enabled"),
                line=held.line("enabled", switch_line),
                note=held.sent("enabled"),
                page=lambda task=task, held=held, when=when, last=last: (
                    _task_page(task, held, when, last)
                ),
                tail=f"{D.one_line(task.schedule)} · next {when}",
                live=False,
                words=f"{task.schedule} {task.mode} {task.sandbox}",
            )
        )
    rows.append(
        D.Row(
            "+add",
            "Add a task",
            D.ACTION,
            help="A name, when it runs and what it does: the form sends "
            "one /cron add line.",
            page=_add_page,
            words="new schedule",
        )
    )
    rows.append(
        D.Row(
            "+runs",
            "Runs and health",
            D.ACTION,
            help="Every task, what ran, what did not, and the clock's "
            "health, as a panel.",
            line=lambda _v: "/cron list",
            closes=True,
        )
    )
    count = len(tasks)
    return D.Spec(
        "Scheduled tasks",
        [("Tasks", rows)],
        subtitle=(
            f"{count} task{'' if count == 1 else 's'}" if count else "none yet"
        ),
        placeholder="Search tasks…",
        about="Space switches a task on or off; Enter opens it.",
    )


def _task_page(task, held, when: str, last: dict):
    """One task: when it runs, what it does and how it last went, then
    everything that can be done to it, each the line a user types."""
    from yvsai.ui import dialog as D

    n = task.name
    facts = [
        ("When", task.schedule),
        ("Next", when if held.v["enabled"] else f"{when} — switched off"),
        ("Last run", _outcome(last, task)),
    ]
    if task.expires_at:
        facts.append(
            (
                "Expires",
                f"{store.local_time(task.expires_at, task.zone)} — the "
                "model scheduled it",
            )
        )

    def fence_card(old, new):
        if new != "off" or old == "off":
            return None
        return (
            f"Run {n} with no fence: when it fires, its commands can read "
            "and write anywhere you can."
        )

    rows = [
        D.Row(
            f"run:{n}",
            "Run now",
            D.ACTION,
            help="Fire it now, switched on or not; its result lands in "
            "the conversation.",
            line=lambda _v: f"/cron run {n}",
            note=lambda: "started — its result lands in the conversation",
            live=False,
        ),
        D.Row(
            f"on:{n}",
            "Fires on schedule",
            D.TOGGLE,
            help="Off keeps the task and stops it firing.",
            get=held.get("enabled"),
            line=held.line(
                "enabled", lambda on: f"/cron {'on' if on else 'off'} {n}"
            ),
            note=held.sent("enabled"),
            live=False,
        ),
        D.Row(
            f"mode:{n}",
            "Mode",
            D.CHOICE,
            help=lambda: _MODE_SAID.get(held.v["mode"], ""),
            get=held.get("mode"),
            values=store.MODES,
            line=held.line("mode", lambda m: f"/cron mode {n} {m}"),
            note=held.sent("mode"),
            live=False,
        ),
        D.Row(
            f"sandbox:{n}",
            "Sandbox",
            D.CHOICE,
            help=lambda: _FENCE_SAID.get(held.v["sandbox"], ""),
            get=held.get("sandbox"),
            values=store.FENCES,
            line=held.line("sandbox", lambda f: f"/cron sandbox {n} {f}"),
            note=held.sent("sandbox"),
            confirm=fence_card,
            live=False,
        ),
    ]
    if task.expires_at:
        rows.append(
            D.Row(
                f"keep:{n}",
                "Keep",
                D.ACTION,
                help="The model scheduled it, so it expires; Keep makes it "
                "yours and it never does.",
                line=lambda _v: f"/cron keep {n}",
                note=lambda: "kept — it will not expire",
                live=False,
            )
        )
    rows += [
        D.Row(
            f"log:{n}",
            "Run log",
            D.ACTION,
            help="What it did, run by run, as a panel.",
            line=lambda _v: f"/cron log {n}",
            closes=True,
        ),
        D.Row(
            f"export:{n}",
            "Export",
            D.ACTION,
            help="The systemd unit for it, in a panel; nothing is installed.",
            line=lambda _v: f"/cron export {n}",
            closes=True,
        ),
        D.Row(
            f"rm:{n}",
            "Remove…",
            D.ACTION,
            help="Delete the task and its results for good; it asks first.",
            line=lambda _v: f"/cron rm {n}",
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        D.one_line(n),
        subtitle="on" if held.v["enabled"] else "off",
        about=task.brief,
        facts=facts,
        tabs=[("", rows)],
    )


def _add_page():
    """The form: a name, when, what it does, and one act that sends the whole
    `/cron add` line."""
    from yvsai.ui import dialog as D

    form = {"name": "", "when": "", "brief": ""}

    def kept(key):
        return lambda v: form.__setitem__(key, v)

    def name_ok(text: str) -> str:
        text = text.strip()
        if not store.is_task_name(text):
            raise ValueError(
                "letters, digits, dot, dash and underscore, no spaces"
            )
        return text

    def when_ok(text: str) -> str:
        text = " ".join(text.split())
        try:
            sched.parse_schedule(text, store.local_zone())
        except sched.CronError as e:
            raise ValueError(str(e)) from e
        return text

    rows = [
        D.Row(
            "+name",
            "Name",
            D.TEXT,
            help="One word it is known by.",
            get=lambda: form["name"],
            check=name_ok,
            keep=kept("name"),
        ),
        D.Row(
            "+when",
            "When",
            D.TEXT,
            help="30m once, every 2h, at 2026-11-26 14:30, or five cron "
            "fields: 0 9 * * 1-5.",
            get=lambda: form["when"],
            check=when_ok,
            keep=kept("when"),
        ),
        D.Row(
            "+brief",
            "What it does",
            D.TEXT,
            help="What the task does when it fires, in a sentence.",
            get=lambda: form["brief"],
            keep=kept("brief"),
        ),
        D.Row(
            "+schedule",
            "Schedule it",
            D.ACTION,
            help=lambda: (
                add_line(form)
                or "Fill in a name, when and what it does first."
            ),
            line=lambda _v: add_line(form),
            live=False,
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.LIST,
        "Add a task",
        about="It fires on its schedule and runs what it does as a turn "
        "of its own.",
        tabs=[("", rows)],
    )


def _add(app, rest: str) -> None:
    """`/cron add <name> <schedule> :<brief>`."""
    t, R = app.t, render
    m = re.search(r"(?<!\d):|:(?!\d)", rest)
    head, sep, brief = (
        (rest[: m.start()], ":", rest[m.end() :]) if m else (rest, "", "")
    )
    if not sep or not brief.strip():
        R.error("/cron add <name> <when> :<what to do>", t)
        return
    parts = head.split()
    if len(parts) < 2:
        R.error("/cron add <name> <when> :<what to do>", t)
        return
    name, schedule = parts[0], " ".join(parts[1:])
    now = time.time()
    task = store.save(
        name,
        schedule,
        brief.strip(),
        by="user",
        now=now,
        session=paths.current_session(),
    )
    nexts = _next(task, now, 3)
    R.result_row(
        "Cron",
        f"{task.name} · {task.schedule} · next {nexts}",
        t,
        tail="scheduled",
        lines=[f"{task.name}: {task.schedule}", f"next: {nexts}"],
    )
    if _dst_risky(task):
        R.warn(
            "that lands between 01:00 and 03:00 — the hour DST moves. A "
            "fire in the gap is skipped and never doubled, but pick "
            "another hour if the timing matters",
            t,
        )
    if app.cron is not None:
        app.cron.start()


def _dst_risky(task) -> bool:
    """Whether a wall-clock schedule lands in the hour a DST change moves."""
    if task.kind != "cron":
        return False
    try:
        hours = sched.parse_schedule(task.schedule, task.zone).fields[1]
    except sched.CronError:
        return False
    return bool(hours & {1, 2}) and len(hours) < 24


def _run(app, name: str) -> None:
    """You typed it, so it runs: disabled or not, armed or not."""
    t, R = app.t, render
    if store.load(name) is None:
        R.error(f"no task {name!r}", t)
        return
    store.arm_once(name)
    proc = cron_tick.spawn(name)
    if app.cron is not None:
        # Handed to the ticker rather than waited on.
        app.cron.adopt(name, proc)
        app.cron.start()
        R.ok(f"{name} is running — the result lands here when it is done", t)
        return
    code = proc.wait()
    if code == cron_run.EXIT_OK:
        R.ok(f"{name} finished — /cron log {name}", t)
    elif code == cron_run.EXIT_SKIPPED:
        why = (store.runs(name, 1) or [{}])[0].get("reason", "skipped")
        R.warn(f"{name} did not run: {why}", t)
    else:
        R.error(f"{name} failed — /cron log {name}", t)


def _mode(app, rest: str) -> None:
    """`/cron mode <name> manual|yolo`."""
    t, R = app.t, render
    parts = rest.split()
    if len(parts) != 2 or parts[1] not in store.MODES:
        R.error(f"/cron mode <name> {'|'.join(store.MODES)}", t)
        return
    name, mode = parts
    store.update(name, mode=mode)
    if mode == "manual":
        R.ok(
            f"{name} asks before acting — it will stall on anything it "
            f"was not granted, and say so",
            t,
        )
    else:
        R.ok(f"{name} runs without asking, inside its own fence", t)


def _sandbox(app, rest: str) -> None:
    """`/cron sandbox <name> off|workspace|readonly`."""
    t, R = app.t, render
    parts = rest.split()
    if len(parts) != 2 or parts[1] not in store.FENCES:
        R.error(f"/cron sandbox <name> {'|'.join(store.FENCES)}", t)
        return
    name, fence = parts
    store.update(name, sandbox=fence)
    if fence == "off":
        R.warn(f"{name} runs unfenced — it can write anywhere you can", t)
    else:
        R.ok(f"{name} runs inside the {fence} fence", t)


def _on(app, name: str) -> None:
    store.update(name, enabled=True)
    render.ok(f"{name} is on", app.t)
    if app.cron is not None:
        app.cron.start()


def _off(app, name: str) -> None:
    store.update(name, enabled=False)
    render.ok(f"{name} is paused", app.t)


def _keep(app, name: str) -> None:
    """The one door that makes a model-created task permanent."""
    store.keep(name, time.time())
    render.ok(f"{name} will not expire", app.t)


def _rm(app, name: str) -> None:
    if store.remove(name):
        render.ok(f"deleted {name}", app.t)
    else:
        render.info(f"no task {name!r}", app.t)


def _log(app, name: str) -> None:
    t = store.load(name)
    if t is None:
        render.error(f"no task {name!r}", app.t)
        return
    rows = store.runs(name, 40)
    if not rows:
        C.show_panel(app, f"cron · {name}", ["  it has never run"])
        return
    lines = []
    for r in rows:
        what = r.get("result") or r.get("reason") or r.get("event", "")
        mark = _MARKS.get(str(what), "·")
        lines.append(
            f"  {mark} {store.local_time(r.get('at', 0), t.zone)}  "
            f"{what:<14}{str(r.get('summary', ''))[:60]}"
        )
    C.show_panel(app, f"cron · {name}", lines)


def _export(app, rest: str) -> None:
    """Print the unit."""
    t, R = app.t, render
    parts = rest.split()
    if parts and parts[0] == "health":
        try:
            line = cron_export.health_line().strip()
        except sched.CronError as e:
            R.error(str(e), t)
            return
        C.show_panel(
            app,
            "cron · health watchdog",
            [
                "  put this in real cron — the watchdog only works because",
                "  it is outside the thing it watches:",
                "",
                f"  {line}",
            ],
        )
        return
    if not parts:
        R.error("/cron export <name> [systemd|launchd|crontab]", t)
        return
    name = parts[0]
    kind = parts[1] if len(parts) > 1 else "systemd"
    task = store.load(name)
    if task is None:
        R.error(f"no task {name!r}", t)
        return
    try:
        text, where = cron_export.unit_text(task, kind)
    except sched.CronError as e:
        R.error(str(e), t)
        return
    C.show_panel(
        app,
        f"cron · {name} · {kind}",
        [f"  → {where}", ""]
        + [f"  {ln}" for ln in text.splitlines()]
        + ["", "  ask me to install it, or write it yourself"],
        rows=20,
    )
