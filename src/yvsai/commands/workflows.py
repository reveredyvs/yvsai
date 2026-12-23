"""`/workflows`: the runs, what can be run, how large, and the switch."""

from __future__ import annotations

import re
import time

from yvsai.commands import command
from yvsai.core import changes
from yvsai.ui import render

SIZES = ("light", "moderate", "heavy")

# A name a saved workflow may take: the sources' own rule for a meta's name
# (`workflow_sources._named`)
_NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,63}")


@command(
    "workflows",
    "workflow runs — what is running, what can be run, its size and the "
    "switch",
    group="agents",
    verbs={
        "off": "no workflow tool at all, and nothing can start one",
        "on": "the model runs a workflow when you ask for one",
        "ultrawork": "the model plans every task as a workflow",
        "size": "how large the model is told to make one: light, moderate "
        "or heavy",
        "run": "start a named workflow in the background, by its name",
        "stop": "end a running workflow and every agent it started",
        "resume": "run an ended run again, replaying what did not change",
        "save": "keep a run's script as your own, in ~/.yvsai/workflows",
        "list": "every run this terminal holds, as a panel",
    },
    view=True,
    live=True,
    lists=("list",),
    dialog=True,
    switch=lambda arg: (
        arg.split()[:1] in (["off"], ["on"], ["ultrawork"])
        or (arg.split()[:1] == ["size"] and len(arg.split()) > 1)
    ),
)
def cmd_workflows(app, arg: str = "") -> None:
    import yvsai.commands as C

    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: _spec(app)):
        return
    verb, _, rest = said.partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()
    t = app.t
    if verb in ("off", "on", "ultrawork"):
        from yvsai.core import workflow

        workflow.set_mode(app, verb)
        return
    if verb == "size":
        _size(app, rest)
        return
    if verb == "stop":
        _stop(app, rest)
        return
    if verb == "save":
        _save(app, rest)
        return
    if verb == "run":
        _run(app, rest)
        return
    if verb == "resume":
        _resume(app, rest)
        return
    # Bare with no screen, or `list`: every run, as a panel.
    lines = _listing()
    if verb == "list" or lines:
        C.show_panel(app, "workflows", lines or ["  no run yet"])
        return
    render.info(
        "no workflow has run here — /workflows run <name> starts one", t
    )


# -- the typed forms -----------------------------------------------------


def _size(app, value: str) -> None:
    from yvsai.store import settings as store
    from yvsai.tools.workflow_tool import SIZES as SAID

    value = value.strip().lower()
    if value not in SIZES:
        render.error("a size is light, moderate or heavy", app.t)
        return
    st = app.settings
    was = str(st.get("workflow_size", "moderate") or "moderate")
    st["workflow_size"] = value
    try:
        store.save_settings(st)
    except Exception:  # noqa: BLE001
        pass
    _redescribe()
    changes.changed(app, "workflow_size", was, value, meaning=SAID[value])


def _redescribe() -> None:
    from yvsai.tools.registry import registry
    from yvsai.tools.workflow_tool import WorkflowRun

    for pool in (registry.tools, registry.parked):
        tool = pool.get("workflow_run")
        if isinstance(tool, WorkflowRun):
            try:
                WorkflowRun.__init__(tool)
            except Exception:  # noqa: BLE001
                pass


def _stop(app, rid: str) -> None:
    from yvsai.core import workflow_runs as wr

    rid = rid.split()[0] if rid.split() else ""
    if not rid:
        render.error(
            "/workflows stop <run id> — the ids are in /workflows", app.t
        )
        return
    if wr.stop(rid):
        render.ok(f"stopping run {rid} and every agent it started", app.t)
        return
    r = wr.get(rid)
    if r is None:
        render.error(f"there is no run {rid} here", app.t)
    else:
        render.info(f"run {rid} is not running (it is {r.state})", app.t)


def _save(app, rest: str) -> None:
    from yvsai import paths
    from yvsai.core import livereload
    from yvsai.core import workflow_runs as wr
    from yvsai.core import workflow_sources as ws

    parts = rest.split()
    if not parts:
        render.error("/workflows save <run id> [name]", app.t)
        return
    rid = parts[0]
    old = wr.saved(rid)
    if old is None:
        render.error(f"there is no run {rid} of this session to save", app.t)
        return
    meta_name = str(old["meta"].get("name") or "")
    name = parts[1] if len(parts) > 1 else meta_name
    if not _NAME.fullmatch(name or ""):
        render.error(
            f"{name!r} is not a name a workflow can have: a letter or a "
            f"digit, then letters, digits, '.', '-' or '_'",
            app.t,
        )
        return
    text = old["script"]
    if why := ws.hidden(text):
        render.error(f"not saved: {why}", app.t)
        return
    folder = paths.user_workflows_dir()
    dest = folder / f"{name}.js"
    try:
        if dest.exists():
            if dest.read_text("utf-8", "replace") == text:
                render.info(f"already saved as {dest}", app.t)
                return
            render.error(
                f"there is already a workflow at {dest}; give another name",
                app.t,
            )
            return
        folder.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(dest)
    except OSError as e:
        render.error(f"not saved: {e}", app.t)
        return
    ws.index.refresh()
    livereload.note(parts=("workflows",))
    runs_as = ws._named(ws._meta(text), dest)
    tail = (
        f" — it runs as /{runs_as}, the name its meta gives it"
        if runs_as != name
        else f" — /{name} runs it"
    )
    render.ok(f"saved run {rid} as {dest}{tail}", app.t)


def _refused(app) -> str:
    """Why nothing may start here now, or ""."""
    from yvsai.core import workflow
    from yvsai.tools.permissions import approvals

    if getattr(approvals, "session_mode", "") == "plan":
        return (
            "plan mode writes nothing, and a workflow's agents are "
            "writers — /mode to leave it"
        )
    if workflow.mode(getattr(app, "settings", None)) == "off":
        return "workflows are off — /workflows on turns them back on"
    return ""


def _run(app, rest: str) -> None:
    from yvsai.core import workflow
    from yvsai.core import workflow_runs as wr
    from yvsai.core import workflow_sources as ws

    name, _, given = rest.partition(" ")
    if not name:
        render.error("/workflows run <name> [args]", app.t)
        return
    if why := _refused(app):
        render.warn(f"{name} not run: {why}", app.t)
        return
    src = ws.typed(name)
    if src is None:
        names = sorted(ws.available())
        if not render.on_screen():
            # Nothing folds off the screen: the names in the
            # sentence.
            render.error(
                f"there is no workflow {name!r} here; there are: "
                f"{', '.join(names) or 'none'}",
                app.t,
            )
            return
        render.result_row(
            "Flow",
            f"no workflow {name} here",
            app.t,
            mark="✗",
            tail=f"{len(names)} available" if names else "none here",
            lines=names,
        )
        return
    if why := ws.hidden(src.text):
        render.error(f"{src.name} not run: {why}", app.t)
        return
    args = workflow.typed_args(given)
    if not ws.trusted(src):
        shown = getattr(app, "_workflow_shown", None)
        if not callable(shown):
            render.warn(
                f"{src.name} is this repository's and has not been shown "
                f"to you, and there is no screen here to show it on",
                app.t,
            )
            return
        if not shown(src.name, args):
            return
    _started(
        app,
        src,
        wr.start(src, args, budget=wr.budget_in(rest), by="person"),
    )


def _resume(app, rest: str) -> None:
    from yvsai.core import workflow_runs as wr
    from yvsai.tools.workflow_tool import WorkflowRun

    rid = rest.split()[0] if rest.split() else ""
    if not rid:
        render.error("/workflows resume <run id>", app.t)
        return
    if why := _refused(app):
        render.warn(f"run {rid} not resumed: {why}", app.t)
        return
    got = WorkflowRun()._source({"resume": rid})
    if isinstance(got, str):
        render.error(got.removeprefix("error: "), app.t)
        return
    src, old = got
    _started(
        app,
        src,
        wr.start(
            src,
            old.get("args"),
            resume=rid,
            journal_from=old["journal"],
            by="person",
        ),
    )


def _started(app, src, run) -> None:
    from yvsai.core import workflow_runs as wr

    if isinstance(run, str):
        render.error(f"{src.name} not started: {run}", app.t)
        return
    if run.background:
        render.ok(
            f"started {src.name} as run {run.id} — its result starts a "
            f"turn when it ends; /workflows stop {run.id} ends it",
            app.t,
        )
        return
    out = wr.outcome(run)
    _ran(app, src.name, run, out)


def _ran(app, name: str, run, out) -> None:
    """A run that ended in the foreground, as one row: its name, how it ended,
    its agents and its time, with the result folded behind it."""
    from yvsai.core import workflow
    from yvsai.core.harness import human_elapsed

    said = workflow.result_text(name, out) if out else run.result
    if not render.on_screen():
        render.info(said, app.t)
        return
    agents = int(getattr(out, "agents", 0) or 0)
    state = str(getattr(run, "state", "") or "ended")
    took = human_elapsed(
        max(0.0, float(run.ended or time.time()) - float(run.started))
    )
    head = " · ".join(
        (
            f"{name} {state}",
            f"{agents} agent{'' if agents == 1 else 's'}",
            took,
        )
    )
    lines = said.splitlines()
    if run.folder:
        lines.insert(0, f"the whole result: {run.folder}/result.txt")
    failed = state != "done"
    render.result_row(
        "Flow",
        head,
        app.t,
        tail=state if failed else "result",
        mark="✗" if failed else "◈",
        lines=lines,
        tell=True,
    )


# -- what is shown --------------------------------------------------------


def _short(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{round(n / 1000)}k"
    return str(n)


def _took(r: dict, now: float) -> str:
    from yvsai.core.harness import human_elapsed

    end = r.get("ended") or now
    return human_elapsed(max(0.0, float(end) - float(r.get("started") or end)))


def _about(r: dict, now: float) -> str:
    """One run in words: state, phase, agents, tokens against the budget, time
    and who started it."""
    bits = [str(r.get("state") or "")]
    if r.get("phase"):
        bits.append(str(r["phase"]))
    done, live = (
        int(r.get("agents_done") or 0),
        int(r.get("agents_running") or 0),
    )
    agents = f"{done} done"
    if live:
        agents += f", {live} running"
    bits.append(f"agents {agents}")
    tokens = int(r.get("tokens") or 0)
    if r.get("budget"):
        bits.append(f"{_short(tokens)} of {_short(int(r['budget']))} tokens")
    elif tokens:
        bits.append(f"{_short(tokens)} tokens")
    bits.append(_took(r, now))
    bits.append(
        "started by you" if r.get("by") == "person" else "started by the model"
    )
    return " · ".join(b for b in bits if b)


_MARK = {"running": "◍", "done": "⧫"}

# The Available tab's headings, by where a workflow comes from, in the order a
# name runs by: the user's own first.
_SOURCE = {
    "person": "Yours",
    "repo": "This repository",
    "plugin": "From plugins",
    "shipped": "Shipped with yvsai",
}


def _listing() -> list[str]:
    from yvsai.core import workflow

    now = time.time()
    out = []
    for r in workflow.runs():
        mark = _MARK.get(str(r.get("state")), "✗")
        out.append(f"  {mark} {r['id']}  {r['name']}")
        out.append(f"      {_about(r, now)}")
    return out


def _agents(r: dict) -> str:
    done, live = (
        int(r.get("agents_done") or 0),
        int(r.get("agents_running") or 0),
    )
    if not (done or live):
        return "none yet"
    return f"{done} done, {live} running" if live else f"{done} done"


def _tokens(r: dict) -> str:
    tokens = int(r.get("tokens") or 0)
    if r.get("budget"):
        return f"{_short(tokens)} of {_short(int(r['budget']))}"
    return _short(tokens) if tokens else "none counted"


def _run_page(r: dict, now: float):
    """One run: where it is, then what can be done to it."""
    from yvsai.core import workflow_runs as wr
    from yvsai.ui import dialog as D

    rid, state = r["id"], str(r.get("state") or "")
    facts = [("State", state)]
    if r.get("phase"):
        facts.append(("Phase", str(r["phase"])))
    facts += [
        ("Agents", _agents(r)),
        ("Tokens", _tokens(r)),
        ("Time", _took(r, now)),
        ("Started by", "you" if r.get("by") == "person" else "the model"),
    ]
    kept = wr.saved(rid) is not None
    rows = []
    if state == "running":
        rows.append(
            D.Row(
                f"stop:{rid}",
                "Stop the run",
                D.ACTION,
                help="End it and every agent it started.",
                line=lambda _v: f"/workflows stop {rid}",
                closes=True,
            )
        )
    elif kept:
        rows.append(
            D.Row(
                f"resume:{rid}",
                "Resume",
                D.ACTION,
                help="Run it again in the background, replaying what did "
                "not change.",
                line=lambda _v: f"/workflows resume {rid}",
                closes=True,
            )
        )
    if kept:
        rows.append(
            D.Row(
                f"save:{rid}",
                "Save its script",
                D.ACTION,
                help="Keep its script in ~/.yvsai/workflows, to run by its "
                "name.",
                line=lambda _v: f"/workflows save {rid}",
                closes=True,
            )
        )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        D.one_line(r.get("name") or rid),
        subtitle=f"run {rid}",
        facts=facts,
        tabs=[("", rows)],
    )


def _spec(app):
    """The four tabs, read when the dialog opens: the runs off the registry
    (`workflow.runs`), each a page of where it is and what can be done to it;
    what can be run off the index, which is taken again here."""
    from yvsai.core import workflow
    from yvsai.core import workflow_sources as ws
    from yvsai.tools.workflow_tool import SIZES as SAID
    from yvsai.ui import dialog as D

    now = time.time()
    got = workflow.runs()
    # Running first, each half newest first as the registry lists them: a
    # heading is drawn above the first row of a group, so a group's rows
    # sit together.
    ordered = [r for r in got if r.get("state") == "running"] + [
        r for r in got if r.get("state") != "running"
    ]
    runs = []
    for r in ordered:
        rid, state = r["id"], str(r.get("state") or "")
        mark = _MARK.get(state, "✗")
        done = int(r.get("agents_done") or 0)
        n = done + int(r.get("agents_running") or 0)
        tail = f"{mark} {D.one_line(r.get('phase') or state)}"
        if n:
            tail += f" · {done}/{n}"
        tail += f" · {_took(r, now)}"
        runs.append(
            D.Row(
                rid,
                D.one_line(r.get("name") or rid),
                D.ACTION,
                help=f"run {rid} · {_about(r, now)}",
                tail=tail,
                page=lambda r=r: _run_page(r, now),
                group="Running" if state == "running" else "Ended",
                words=f"{rid} {state} {r.get('phase') or ''}",
            )
        )

    ws.index.refresh()
    entries = sorted(
        ws.index.entries,
        key=lambda e: list(_SOURCE).index(e.kind) if e.kind in _SOURCE else 9,
    )
    available = []
    for e in entries:
        said = ws.SAID.get(e.kind, e.kind)
        available.append(
            D.Row(
                e.name,
                D.one_line(e.name),
                D.ACTION,
                help=f"{e.description} ({said})" if e.description else said,
                line=lambda _v, n=e.name: f"/workflows run {n}",
                closes=True,
                group=_SOURCE.get(e.kind, "Elsewhere"),
            )
        )
    st = app.settings
    size = D.Row(
        "workflow_size",
        "Size",
        D.CHOICE,
        help=lambda: (
            "How large the model is told to make a workflow — "
            + SAID.get(str(st.get("workflow_size") or "moderate"), "")
            + ". Advice only: workflow_agents and workflow_minutes are the "
            "hard limits."
        ),
        get=lambda: str(st.get("workflow_size") or "moderate"),
        default="moderate",
        values=list(SIZES),
        line=lambda v: f"/workflows size {v}",
    )
    mode = D.Row(
        "workflows",
        "Mode",
        D.CHOICE,
        help=lambda: workflow.MODE_MEANING.get(workflow.mode(st), ""),
        get=lambda: workflow.mode(st),
        default=workflow.MODE_DEFAULT,
        values=list(workflow.MODES),
        line=lambda v: f"/workflows {v}",
    )
    live = sum(1 for r in got if r.get("state") == "running")
    said = [f"{live} running"] if live else []
    if got:
        said.append(f"{len(got)} run{'' if len(got) == 1 else 's'}")
    return D.Spec(
        "Workflows",
        [
            ("Runs", runs),
            ("Available", available),
            ("Size", [size]),
            ("Mode", [mode]),
        ],
        subtitle=" · ".join(said) or "no run yet",
        placeholder="Search workflows…",
        about="A run started here — typed as /<name>, from Available, or "
        "by the model — is listed under Runs.",
    )
