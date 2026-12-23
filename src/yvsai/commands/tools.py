"""Tools commands."""

from __future__ import annotations

from pathlib import Path

from yvsai.commands import command
from yvsai.ui.palette import Item


from yvsai.ui import render
from yvsai.store import settings as store
from yvsai.core import changes, trace
from yvsai.tools import permissions
from yvsai.tools.rows import home as _from_home
from yvsai.tools.registry import registry


@command(
    "tools",
    "whether the model may call tools at all this session",
    group="tools",
    verbs={
        "on": "let the model call tools; the prompt gains its rules",
        "off": "withhold every tool from it",
    },
    verb_aliases={"on": ("1", "true", "yes"), "off": ("0", "false", "no")},
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: bool(arg.strip()),
)
def cmd_tools(app, arg: str = ""):
    t, R = app.t, render
    import yvsai.commands as C

    if not arg.strip() and C.open_dialog(app, lambda: _tools_spec(app)):
        return
    if not arg.strip():
        # Bare shows state.
        n = len(registry.tools)
        R.info(
            f"tools {'on' if registry.tools_enabled else 'off'} · {n} registered",
            t,
        )
        return
    on = arg.lower() in ("on", "1", "true", "yes")
    was = bool(registry.tools_enabled)
    registry.tools_enabled = on
    app.install_approval_hook()
    changes.changed(
        app,
        "tools",
        was,
        on,
        meaning=(
            f"the model may call its {len(registry.tools)} tools"
            if on
            else "every tool is withheld from the model"
        ),
    )


def _tools_spec(app):
    """One switch, in words."""
    from yvsai.ui import dialog as D

    parked = len(getattr(registry, "parked", {}) or {})
    count = f"{len(registry.tools)} loaded"
    if parked:
        count += f" · {parked} on request"
    row = D.Row(
        "tools",
        "Tool calls",
        D.TOGGLE,
        help="Off withholds every tool from the model for the rest of the "
        "session; on gives them back, and the prompt carries their rules "
        "again.",
        tail="the model may call them",
        get=lambda: registry.tools_enabled,
        default=True,
        line=lambda v: f"/tools {'on' if v else 'off'}",
    )
    return D.Spec(
        "Tools",
        [("tools", [row])],
        subtitle=count,
        placeholder="Search tool settings…",
    )


@command(
    "rag",
    "retrieval over a folder — /rag <folder> indexes it",
    group="tools",
    prompt="folder to index, or 'off'",
    verbs={"off": "stop retrieving from the local documents on every turn"},
    free=True,
    view=True,
    dialog=True,
)
def cmd_rag(app, arg: str = ""):
    t, R = app.t, render
    import yvsai.commands as C

    if not arg and C.open_dialog(app, _rag_spec):
        return
    if not arg:
        if registry.rag_enabled and registry.retrievers:
            where = ", ".join(
                str(getattr(r, "folder", r)) for r in registry.retrievers
            )
            R.info(f"rag on · {where}", t)
        else:
            R.info("rag off — /rag <folder> to index one", t)
        return
    if arg.lower() == "off":
        registry.rag_enabled = False
        R.ok("rag off", t)
    else:
        from yvsai.tools.builtin import FolderRetriever

        r = FolderRetriever(arg)
        n = r.index()
        registry.retrievers = [r]
        registry.rag_enabled = True
        R.ok(f"indexed {n} chunks from {arg}", t)


# A field completes at most this many folders: a folder of thousands still
# costs a keystroke what a user reads.
_FOLDERS_SHOWN = 50


def _folders(text: str) -> list[tuple[str, str]]:
    """The folders that complete what is typed, as `(the text with the folder
    in it, "")`: every one is a folder, so a word saying so would be a column
    of the same word."""
    import os

    text = text or ""
    if not text.strip():
        return []
    path = Path(text).expanduser()
    if text.endswith("/") or path.name in ("", "~", ".", ".."):
        base, stem = path, ""
        prefix = text if text.endswith("/") else text + "/"
    else:
        base, stem = path.parent, path.name
        prefix = text[: len(text) - len(stem)]
    names = []
    try:
        with os.scandir(base) as it:
            for e in it:
                if not e.name.startswith(stem):
                    continue
                if e.name.startswith(".") and not stem.startswith("."):
                    continue
                try:
                    if e.is_dir():
                        names.append(e.name)
                except OSError:
                    continue
    except OSError:
        return []
    return [(f"{prefix}{n}/", "") for n in sorted(names)[:_FOLDERS_SHOWN]]


def _a_folder(text: str) -> str:
    """The field's check: a folder that is there, or `off`, which the typed
    form has always read as the switch."""
    said = text.strip()
    if said.lower() == "off":
        return said
    if not said or not Path(said).expanduser().is_dir():
        raise ValueError("not a folder here")
    return said


def _rag_spec():
    """Bare `/rag` where somebody can type: what retrieval reads now, and a
    field for the folder to index, completing folders as they are typed."""
    from yvsai.ui import dialog as D

    on = bool(registry.rag_enabled and registry.retrievers)
    if on:
        where = ", ".join(
            str(getattr(r, "folder", r)) for r in registry.retrievers
        )
        about = (
            f"On, reading from {where}. A folder named here is indexed "
            "in its place."
        )
    else:
        about = (
            "Off. Index a folder of documents and every turn reads the "
            "parts of it that bear on what you ask."
        )
    rows = []
    if on:
        rows.append(
            D.Row(
                "off",
                "Turn retrieval off",
                D.ACTION,
                help="Stops reading the indexed folder on every turn.",
                line=lambda _v: "/rag off",
                closes=True,
            )
        )
    return D.field_spec(
        "Retrieval",
        about,
        D.Field(
            "Folder to index",
            line=lambda text: f"/rag {text.strip()}",
            placeholder="a folder, such as docs/",
            check=_a_folder,
            complete=_folders,
        ),
        rows,
    )


@command(
    "perms",
    "which commands and tools run without asking this session",
    group="wards",
    verbs={"forget": "forget one remembered approval, or every one at once"},
    confirm=["forget"],
    view=True,
    live=True,
    dialog=True,
)
def cmd_perms(app, arg: str = ""):
    t, R = app.t, render
    verb, _, rest = (arg or "").partition(" ")
    if arg == "forget":
        permissions.approvals.forget()
        R.ok("all approvals cleared", t)
        if permissions.approvals.literal_allow:
            R.info(
                "the commands written into allowlist.json by hand stay: "
                "edit that file to drop one",
                t,
            )
    elif verb == "forget" and rest.strip():
        _forget_one(app, rest.strip())
    else:
        import yvsai.commands as C

        s_ = permissions.approvals.summary()
        if not any(s_.values()):
            R.info("nothing approved yet", t)
            return
        if not arg and C.open_dialog(app, _perms_spec):
            return
        lines = []
        for k in ("session", "always", "commands"):
            if not s_[k]:
                continue
            if lines:
                lines.append("")
            lines.append(f"  {k}")
            lines += [f"    · {v}" for v in s_[k]]
        lines += ["", "  /perms forget drops every one of them"]
        # No pick here, where nothing can ask.
        C.show_panel(app, "approved", lines)


def _forget_one(app, grant: str) -> None:
    """`/perms forget <grant>`: one remembered approval, so the next call like
    it asks again."""
    t, R = app.t, render
    a = permissions.approvals
    if grant in getattr(a, "_session", set()) or grant in a.permanent:
        a.forget(grant)
        R.ok(f"forgot: {grant} — it asks again", t)
    elif grant in _tool_grants(a):
        R.error(
            "a tool's approval is not forgotten on its own yet: this "
            "session's ends with it, a saved one is in allowlist.json",
            t,
        )
    elif grant in list(getattr(a, "literal_allow", [])):
        R.error(
            "that line was written into allowlist.json by hand; "
            "remove it there",
            t,
        )
    else:
        R.error(
            f"no remembered approval reads {grant!r} — /perms lists them", t
        )


def _tool_grants(a) -> set[str]:
    """A tool's approvals, which `summary` lists among the commands'."""
    return set(getattr(a, "_tool_session", set())) | set(
        getattr(a, "_tool_permanent", set())
    )


_KEPT = {
    "session": "this session",
    "always": "every session, saved in allowlist.json",
    "commands": "allowlist.json, written by hand",
}
_KEPT_TABS = {
    "session": "This session",
    "always": "Saved",
    "commands": "Allowlist",
}


def _perms_spec():
    """What runs without asking, a tab a kind of keeping, and a page per
    approval saying what it covers and where it is kept, with Forget… and Back.
    """
    from yvsai.ui import dialog as D

    a = permissions.approvals
    s_ = a.summary()
    tools = _tool_grants(a)

    def kind_of(kind: str, grant: str) -> str:
        if kind == "commands":
            return "a pattern"
        return "a tool call" if grant in tools else "a command"

    def page(kind: str, grant: str) -> D.Page:
        off = ""
        if kind == "commands":
            off = "Written into allowlist.json by hand; remove it there"
        elif grant in tools:
            off = "A tool's approval is not forgotten on its own yet"
        elif D.one_line(grant) != grant:
            off = (
                "It spans more than one line, so it cannot be named here; "
                "/perms forget drops every command's approval"
            )
        forget = D.Row(
            "forget",
            "Forget…",
            D.ACTION,
            help=""
            if off
            else "Forgets it, so the next call like it asks again. You are "
            "asked first.",
            tail="asks again next time",
            line=lambda _v, g=grant: f"/perms forget {g}",
            closes=True,
            off=off,
        )
        return D.Page(
            D.DETAIL,
            D.one_line(grant) or "approval",
            facts=[
                ("Runs unasked", _KEPT[kind]),
                ("Kind", kind_of(kind, grant)),
            ],
            code=grant.splitlines()[:8] or [grant],
            tabs=[("", [forget, D.back_row()])],
        )

    tabs = []
    for kind in ("session", "always", "commands"):
        rows = [
            D.Row(
                grant,
                D.one_line(grant) or "(blank)",
                D.ACTION,
                help="Opens the approval: what it covers, where it is "
                "kept, and Forget.",
                tail=kind_of(kind, grant),
                page=lambda kind=kind, grant=grant: page(kind, grant),
            )
            for grant in s_.get(kind, [])
        ]
        if rows:
            tabs.append((_KEPT_TABS[kind], rows))
    n = sum(len(r) for _n, r in tabs)
    return D.Spec(
        "Approvals",
        tabs,
        subtitle=f"{n} run unasked",
        placeholder="Search approvals…",
        about="What runs without asking you.",
    )


@command(
    "yolo",
    "skip approval prompts this session only",
    group="wards",
    verbs={
        "on": "skip the approval card on every command this session",
        "off": "ask on the approval card again before each command",
        "toggle": "flip it to whichever it is not",
    },
    verb_aliases={"on": ("1", "true", "yes"), "off": ("0", "false", "no")},
    live=True,
    # Every form: bare is on, `toggle` flips, and each is the mode alone.
    switch=lambda arg: True,
)
def cmd_yolo(app, arg: str = ""):
    t, R = app.t, render
    want = arg.strip().lower()
    if want == "toggle":
        # What Shift+Tab sends. The flip lives here rather than in the
        # key handler so the UI never has to know the current tier.
        on = not permissions.approvals.session_yolo
    else:
        # Bare `/yolo` means yolo.
        on = want in ("", "on", "1", "true", "yes")
    # Through apply_mode, so the two never disagree.
    apply_mode(app, "yolo" if on else "manual")


@command(
    "mode",
    "the permission mode this session runs under: manual, plan or yolo",
    group="tools",
    verbs={
        "manual": "every write and every shell command asks before it runs",
        "plan": "nothing writes: the model reads, plans and asks for approval",
        "yolo": "nothing asks: every command runs, the hardline tier aside",
    },
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: bool(arg.strip()),
)
def cmd_mode(app, arg: str = ""):
    t, R = app.t, render
    import yvsai.commands as C

    want = arg.strip().lower()
    if not want and C.open_dialog(app, lambda: _mode_spec(app)):
        return
    if not want:
        cur = permissions.approvals.session_mode
        R.console().print(
            f"  [{t.muted}]mode:[/] [{t.label}]{cur.capitalize()}[/]"
            f"  [{t.muted}](manual | plan | yolo)[/]"
        )
        return
    if want not in permissions.MODES:
        R.error(f"unknown mode '{want}' — use manual | plan | yolo", t)
        return
    apply_mode(app, want)


def said(text: str) -> str:
    """A verb table's phrase as a sentence under a picker's rows: the table
    writes "every write asks before it runs" for the palette's hint column, and
    the panel's line under the list reads as prose."""
    text = str(text or "").strip()
    if not text:
        return ""
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "?", "!")) else text + "."


def _mode_spec(app):
    """The three modes in the order Shift+Tab walks them, the one in force
    ticked, each with what it does beside it in a few words and in full under
    the list."""
    from yvsai.commands.config import safety_change
    from yvsai.ui import dialog as D

    import yvsai.commands as C

    verbs = C.get("mode").verbs

    def now() -> str:
        return permissions.approvals.session_mode

    rows = [
        D.Row(
            m,
            m.capitalize(),
            D.PICK,
            help=said(verbs[m]),
            tail=_MODE_SAYS.get(m, ""),
            get=lambda m=m: now() == m,
            line=lambda _v, m=m: "" if now() == m else f"/mode {m}",
            confirm=lambda _o, _n, m=m: (
                None
                if now() == m
                else safety_change("permission_mode", now(), m)
            ),
            closes=True,
        )
        for m in permissions.MODES
    ]
    return D.Spec(
        "Permission mode",
        [("modes", rows)],
        start=now(),
        subtitle=f"now {now().capitalize()}",
        placeholder="Search modes…",
        about="Shift+Tab cycles them from the composer.",
    )


@command(
    "plan",
    "the plan the model wrote in plan mode",
    group="tools",
    view=True,
    live=True,
)
def cmd_plan(app, arg: str = ""):
    """Read the plan."""
    from yvsai.tools import plan as P

    _show_doc(app, "plan", P.read_plan(), P.plan_path())


@command(
    "spec",
    "what the model understood you wanted, before the plan",
    group="tools",
    view=True,
    live=True,
)
def cmd_spec(app, arg: str = ""):
    from yvsai.tools import plan as P

    _show_doc(
        app,
        "spec",
        P.read_spec(),
        P.spec_path(),
        note="approved" if P.spec_approved() else "not approved yet",
    )


@command(
    "approve",
    "approve the spec the model showed you, unlocking the plan",
    group="tools",
)
def cmd_approve(app, arg: str = ""):
    """Approving is a thing YOU do, after reading."""
    from yvsai.tools import plan as P

    t, R = app.t, render
    if not P.read_spec().strip():
        R.error("there is no spec to approve — /mode plan first", t)
        return
    if P.spec_approved():
        if not P.read_plan().strip():
            R.info("no plan yet — the model is still writing it", t)
            return
        # Yolo, not manual.
        apply_mode(app, "yolo")
        app._plan_go = True
        # A queued rejection is stale the moment you approve.
        app._plan_rejected = None
        _wake_and_dismiss(app, "plan")
        R.ok("Plan approved — plan mode is off, starting the work", t)
        R.info("/plan to read it again", t)
        trace.event("plan_approved")
        return
    P.approve()
    app._plan_rejected = None  # see the plan branch above
    _wake_and_dismiss(app, "spec")
    R.ok("Spec approved — writing the plan now", t)
    R.info("/spec to read it again", t)
    trace.event("spec_approved")


@command(
    "reject",
    "turn down the spec or plan — /reject <what is wrong>",
    group="tools",
    prompt="what is wrong with it",
    dialog=True,
)
def cmd_reject(app, arg: str = ""):
    """Say no, and say why."""
    from yvsai.tools import plan as P

    t, R = app.t, render
    why = arg.strip()
    on_plan = P.spec_approved() and P.read_plan().strip()
    if not on_plan and not P.read_spec().strip():
        R.info("there is nothing to turn down yet", t)
        return
    kind = "plan" if on_plan else "spec"
    import yvsai.commands as C

    if not why and C.open_dialog(app, lambda: _reject_spec(kind)):
        return
    if kind == "spec" and P.spec_approved():
        # Going back to the what, after having agreed to it.
        P.reset()
    app._plan_go = False
    app._plan_rejected = (kind, why)
    if permissions.approvals.session_mode != "plan":
        apply_mode(app, "plan")
    if why:
        # With a reason there is something to revise toward, so the
        # model is woken to do it
        _wake_and_dismiss(app, kind)
        R.ok(f"{kind.capitalize()} turned down — revising it now", t)
    else:
        R.ok(f"{kind.capitalize()} turned down — the model will revise it", t)
        R.info("say what is wrong, or /reject <reason> next time", t)
    trace.event("plan_rejected", kind=kind, why=why[:200])


def _reject_spec(kind: str):
    """Bare `/reject` where somebody can type: a field asking what is wrong,
    since the reason is the useful half and the rejection without one only
    parks the model until it is told."""
    from yvsai.ui import dialog as D

    return D.field_spec(
        f"Turn down the {kind}",
        f"Say what is wrong with the {kind}. The model revises it toward "
        "that, and nothing it found is wiped.",
        D.Field(
            "What is wrong with it",
            line=lambda text: f"/reject {text.strip()}",
            placeholder="e.g. it leaves out the migration",
        ),
    )


def _wake_and_dismiss(app, kind: str) -> None:
    """Close the decided document's panel and ask the model to continue."""
    app._plan_wake = True
    screen = getattr(app, "screen", None)
    if screen is not None:
        screen.close_aside(kind)


def _show_doc(app, kind: str, body: str, path, note: str = "") -> None:
    """One document in the panel, laid out rather than dumped."""
    import yvsai.commands as C

    from yvsai.ui import mdpanel

    t, R = app.t, render
    if not str(body or "").strip():
        R.info(f"no {kind} yet — /mode plan, then say what you want", t)
        return
    width = max(30, app.width() - 8) if hasattr(app, "width") else 76
    lines = mdpanel.to_lines(body, width)
    lines += ["", f"  {path}"]
    if note:
        lines.append(f"  {note}")
    C.show_panel(app, kind, lines)


def apply_mode(app, want: str, quiet: bool = False, save: bool = True) -> str:
    """Switch mode, announce it, write it down."""
    was = permissions.approvals.session_mode
    permissions.approvals.session_mode = want
    # Keep the legacy yolo flag in sync so nothing reads a stale one.
    permissions.approvals.session_yolo = want == "yolo"
    if save:
        app.settings["permission_mode"] = want
        store.save_settings(app.settings)
    if quiet:
        trace.event("permission_mode", mode=want)
        return want
    mode_change(app, was, want)
    trace.event("permission_mode", mode=want)
    return want


_MODE_SAYS = {
    "manual": "every write asks",
    "plan": "nothing writes",
    "yolo": "nothing asks",
}


def mode_change(app, was: str, want: str) -> bool:
    """The mode's Set row: `mode yolo → plan nothing writes`."""
    import yvsai.commands as C

    verbs = C.get("mode").verbs
    return changes.changed(
        app,
        "mode",
        was,
        want,
        tail=_MODE_SAYS.get(want, ""),
        meaning=verbs.get(want, ""),
        loud=want == "yolo",
    )


def _hms(seconds: float) -> str:
    """A runtime somebody can read."""
    s_ = int(max(0, seconds))
    h, rem = divmod(s_, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m}m {sec}s"
    return f"{m}m {sec}s" if m else f"{sec}s"


def _job_rows(_app) -> list[Item]:
    """Jobs, newest first."""
    try:
        from yvsai.tools import jobs as J

        return [
            Item(
                str(j.id),
                label=f"{j.id}  {j.command[:44]}",
                hint="running" if j.finished is None else "finished",
            )
            for j in reversed(
                [j for j in J.all_jobs() if J.belongs_here(j)][-30:]
            )
        ] + [
            Item("all", hint="including earlier sessions"),
            Item("kill", hint="stop a running job", prompt="job number"),
        ]
    except Exception:  # noqa: BLE001
        return []


@command(
    "jobs",
    "background jobs — /jobs N for one",
    group="agents",
    panel=True,
    choices=_job_rows,
    verbs={
        "all": "every job, the finished ones too, not only what still runs",
        "kill": "stop a running job and every process it started",
    },
    confirm=["kill"],
    free=True,
    view=True,
    live=True,
    dialog=True,
)
def cmd_jobs(app, arg: str = ""):
    """The command the jobs picker had no destination for."""
    t, R = app.t, render
    from yvsai.tools import jobs as J

    verb = arg.strip().lower()
    head = arg.split(maxsplit=1)
    if head and head[0].lower() == "kill":
        _kill_job(app, head[1].strip() if len(head) > 1 else "")
        return
    if verb in ("", "all"):
        # This conversation's, unless you ask for everything.
        every = J.all_jobs()
        rows = (
            every if verb == "all" else [j for j in every if J.belongs_here(j)]
        )
        if not rows:
            R.info(
                "no background jobs"
                + (
                    ""
                    if verb == "all" or len(every) == len(rows)
                    else f" here — /jobs all shows {len(every)} from before"
                ),
                t,
            )
            return
        import yvsai.commands as C

        if not verb and C.open_dialog(app, _jobs_spec):
            return
        lines = []
        for j in rows[-30:]:
            state = (
                "running"
                if j.finished is None
                else f"exit {j.exit}"
                if j.exit is not None
                else "finished"
            )
            # The interface's own three: ◍ running, ⧫ finished, ✗
            # failed.
            mark = "◍" if j.finished is None else "✗" if j.exit else "⧫"
            here = "" if J.belongs_here(j) else " · earlier session"
            lines.append(f"  {mark} {j.id:>3}  {state:<10} {j.command}{here}")
        C.show_panel(app, "jobs" if verb != "all" else "jobs · all", lines)
        return
    try:
        jid = int(arg.strip())
    except ValueError:
        R.error(f"usage: /jobs N — not {arg.strip()!r}", t)
        return
    try:
        st = J.status(jid)
    except Exception as e:  # noqa: BLE001
        R.error(str(e), t)
        return
    import yvsai.commands as C

    mark = (
        "◍"
        if st["state"] == "running"
        else "✗"
        if st["exit"] or st["state"] == "killed"
        else "⧫"
    )
    exit_ = f" · exit {st['exit']}" if st["exit"] is not None else ""
    room = max(24, render.width() - 2 * 3 - 4 - 12)
    lines = [
        f"  status   {mark} {st['state']}{exit_}",
        f"  runtime  {_hms(st['elapsed'])}",
    ]
    # The command hangs under itself. These are shell lines with pipes and
    # paths in them; started at column zero the second line reads as a
    # second command.
    cmd = st["command"].replace("\n", " ")
    first = True
    while cmd:
        head, cmd = cmd[:room], cmd[room:]
        lines.append(f"  {'command ' if first else '        '} {head}")
        first = False
    lines += [f"  log      {st['log']}", "", "  output"]

    # Read the log directly rather than through J.output().
    try:
        data = Path(st["log"]).read_bytes().decode("utf-8", "replace")
    except OSError:
        data = ""
    tail = [ln for ln in data.splitlines() if ln.strip()][-200:]
    lines += [f"    {ln}" for ln in tail] or ["    no output yet"]
    C.show_panel(app, f"job {st['id']}", lines)


def _kill_job(app, rest: str) -> None:
    """`/jobs kill N`."""
    t, R = app.t, render
    from yvsai.tools import jobs as J

    try:
        jid = int(rest)
    except ValueError:
        R.error("usage: /jobs kill N — the job's number, from /jobs", t)
        return
    j = next((j for j in J.all_jobs() if j.id == jid), None)
    if j is None:
        R.error(f"no job {jid}", t)
        return
    if j.finished is not None or j.stale or j.killed:
        R.info(f"job {jid} had already ended", t)
        return
    try:
        J.kill(jid)
    except (KeyError, OSError) as e:
        R.error(f"could not stop job {jid}: {e}", t)
        return
    R.ok(f"stopped job {jid} and what it started", t)


def _job_state(j) -> str:
    """A job's state in words, as the list says it beside the command."""
    if j.killed:
        return "killed"
    if j.stale:
        return "ended with an earlier session"
    if j.finished is None:
        return f"running · {_hms(j.elapsed())}"
    if j.exit is not None:
        return f"exit {j.exit}"
    return "finished"


_TAIL_BYTES = 16_384
_TAIL_LINES = 8


def _log_tail(path) -> list[str]:
    """The last non-empty lines of a log, read from its end only."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - _TAIL_BYTES))
            data = f.read(_TAIL_BYTES)
    except OSError:
        return []
    text = data.decode("utf-8", "replace")
    return [ln for ln in text.splitlines() if ln.strip()][-_TAIL_LINES:]


def _jobs_spec():
    """The background jobs, this conversation's and then earlier ones', running
    first and then newest, and a page per job."""
    from yvsai.tools import jobs as J
    from yvsai.ui import dialog as D

    def page(j) -> D.Page:
        jid = j.id
        acts = []
        if j.finished is None and not (j.stale or j.killed):
            acts.append(
                D.Row(
                    "kill",
                    "Kill…",
                    D.ACTION,
                    help="Stops it and every process it started. You are "
                    "asked first.",
                    tail="stops it",
                    line=lambda _v, jid=jid: f"/jobs kill {jid}",
                    closes=True,
                )
            )
        acts += [
            D.Row(
                "output",
                "Output",
                D.ACTION,
                help="Shows everything it has written, in a panel.",
                tail="in a panel",
                line=lambda _v, jid=jid: f"/jobs {jid}",
                closes=True,
            ),
            D.Row(
                "log",
                "Open log",
                D.ACTION,
                help="Hands the log file to the desktop to open.",
                tail="on the desktop",
                line=lambda _v, log=str(j.log): f"/open {log}",
            ),
            D.back_row(),
        ]
        lines = j.command.splitlines() or [""]
        command = D.one_line(lines[0]) + (" …" if len(lines) > 1 else "")
        tail = _log_tail(j.log)
        return D.Page(
            D.DETAIL,
            f"Job {jid}",
            facts=[
                ("Command", command),
                ("Status", _job_state(j)),
                ("Log", _from_home(j.log)),
            ],
            about=(
                "The last lines it wrote:"
                if tail
                else "It has written nothing yet."
            ),
            code=tail,
            tabs=[("", acts)],
        )

    def rows(js) -> list:
        ordered = sorted(
            js, key=lambda j: (j.finished is not None, -int(j.id))
        )
        return [
            D.Row(
                str(j.id),
                D.one_line(j.command) or f"job {j.id}",
                D.ACTION,
                help="Opens the job: its state, the end of its log, and "
                "what can be done with it.",
                tail=_job_state(j),
                page=lambda j=j: page(j),
            )
            for j in ordered[:60]
        ]

    every = J.all_jobs()
    here = [j for j in every if J.belongs_here(j)]
    before = [j for j in every if not J.belongs_here(j)]
    tabs = [
        (name, rows(js))
        for name, js in (("Here", here), ("Earlier", before))
        if js
    ]
    n = sum(1 for j in here if j.finished is None and not j.stale)
    return D.Spec(
        "Jobs",
        tabs,
        subtitle=f"{n} running",
        placeholder="Search jobs…",
        about="Commands that run in the background.",
    )
