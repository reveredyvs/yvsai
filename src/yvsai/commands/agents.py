"""What your subagents are doing, and stopping one that should not be."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.core import agents
from yvsai.ui import render
from yvsai.ui.palette import Item

_DEAD = agents.DEAD_STATES


def _elapsed(spec) -> str:
    import time

    from yvsai.core.harness import human_elapsed

    return human_elapsed(max(0.0, time.time() - (spec.created or 0.0)))


# What a subagent is doing, as a shape.
_AGENT_MARKS = {
    "starting": "◍",
    "working": "◍",
    "idle": "◍",
    "blocked": "◍",
    "waiting": "◌",
    "finished": "⧫",
    "failed": "✗",
    "died": "✗",
    "killed": "✗",
}


def _agents_tabs(app):
    """One view, and Enter opens the agent you are on."""

    me = agents.me()
    kids = agents.children_of(me.id) if me is not None else []
    if not kids:
        return [("agents", ["  no subagents"], None)]

    lines, acts = [], []
    pad = max(len(s.id) for s in kids) + 2
    for spec in kids:
        st = agents.read_status(spec.id)
        state = st.get("state", "unknown")
        lines.append(
            f"  {_AGENT_MARKS.get(state, '·')} {spec.id:<{pad}}"
            f"{state:<10}{agents.tool_calls(spec.id)} calls · "
            f"{_elapsed(spec)} · "
            f"{render.elide(spec.goal, max(12, render.width() - 44 - pad))}"
        )
        acts.append(spec.id)
    lines += ["", "  enter opens one · /agents kill <id> · /agents clear"]
    acts += [None, None]

    def go(i):
        if 0 <= i < len(acts) and acts[i]:
            cmd_agents(app, acts[i])

    return [("agents", lines, go)]


@command(
    "agents",
    "the agent board — every agent here, by what it needs from you",
    group="agents",
    panel=True,
    # The ACTIONS, and the plain listing.
    choices=lambda _app: [
        Item("kill", hint="stop one", prompt="agent id"),
        Item("clear", hint="forget the ones that have finished"),
    ],
    verbs={
        "list": "every agent of this session's tree as a plain panel, one "
        "row each, enter opening one",
        "kill": "stop a running subagent by its name or id",
        "clear": "forget the finished agents so the panel is short again",
        "accept": "make an agent type the model drafted live: /agents "
        "accept <name> [--scope project]",
    },
    free=True,
    view=True,
    live=True,
)
def cmd_agents(app, arg: str = "") -> None:
    t, R = app.t, render
    verb, _, rest = (arg or "").partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()

    me = agents.me()
    kids = agents.children_of(me.id) if me is not None else []

    if verb == "accept":
        from yvsai.store import agent_types

        words = rest.split()
        scope = "everywhere"
        if "--scope" in words:
            i = words.index("--scope")
            scope = words[i + 1] if i + 1 < len(words) else ""
            words = words[:i] + words[i + 2 :]
        if not words:
            have = ", ".join(agent_types.drafts()) or "none"
            R.error(f"usage: /agents accept <name> — drafts: {have}", t)
            return
        try:
            path = agent_types.accept_draft(words[0], scope=scope)
        except (ValueError, FileExistsError, OSError) as e:
            R.error(str(e), t)
            return
        R.ok(f"agent type {words[0]} is live — {path}", t)
        return

    if verb == "kill":
        if not rest:
            R.error("usage: /agents kill <id>", t)
            return
        if not any(s.id == rest for s in kids):
            R.error(f"{rest} is not one of your subagents", t)
            return
        agents.kill(rest)
        R.ok(f"stopped {rest}", t)
        return

    if verb == "clear":
        gone = [
            s for s in kids if agents.read_status(s.id).get("state") in _DEAD
        ]
        for s in gone:
            agents.forget(s.id)
        R.ok(f"cleared {len(gone)} finished", t)
        return

    if verb and verb != "list":
        # A bare id inspects it: the common case deserves the short
        # spelling.
        spec = next((s for s in kids if s.id == verb), None)
        if spec is None:
            R.error(f"{verb} is not one of your subagents", t)
            return
        import yvsai.commands as C

        st = agents.read_status(spec.id)
        state = st.get("state", "unknown")
        lines = [
            f"  state    {_AGENT_MARKS.get(state, '·')} {state}",
            f"  goal     {spec.goal}",
            f"  work     {agents.tool_calls(spec.id)} tool calls · "
            f"{_elapsed(spec)}",
        ]
        if tool := st.get("tool"):
            lines.append(f"  now      {tool}")
        if err := st.get("error"):
            lines.append(f"  error    ✗ {err}")
        for f in st.get("files") or []:
            lines.append(f"  wrote    {f}")
        for src in st.get("sources") or []:
            lines.append(f"  source   {src}")
        lines += [
            f"  result   {agents.result_file(spec.id)}",
            f"  log      {agents.log_file(spec.id)}",
        ]
        if act := agents.activity(spec.id, 10):
            lines += ["", "  activity"] + [f"    {ln}" for ln in act]
        # A panel, like /jobs N. The list opens the detail and the
        # detail is a place you read, not four screens of the
        # conversation.
        C.show_panel(app, f"agent · {spec.id}", lines)
        return

    import yvsai.commands as C

    screen = getattr(app, "screen", None)
    if screen is not None and not verb:
        # The board. Read here, on the command's own thread so the
        # screen's thread never waits on the disk.
        from yvsai.ui import board

        board.open_board(screen)
        return
    if screen is None:
        if not kids:
            R.info("no subagents", t)
            return
        for s in kids:
            st = agents.read_status(s.id)
            R.info(f"{s.id} · {st.get('state', 'unknown')} · {s.goal[:60]}", t)
        return
    screen.show_aside(
        "agents", "", rows=C.PANEL_ROWS, wrap=False, tabs=_agents_tabs(app)
    )


def _type_rows(_app) -> list:
    """A row per agent type, each asking what the agent should do."""
    from yvsai.store import agent_types

    return [
        Item(
            name,
            hint=f"{k.access}s · {k.description}"[:80],
            prompt="what should it do",
        )
        for name, k in sorted(agent_types.types().items())
    ]


@command(
    "agent",
    "start a subagent of a type on a task: /agent reviewer check the auth "
    "change",
    group="agents",
    choices=_type_rows,
    free=True,
    dialog=True,
)
def cmd_agent(app, arg: str = "") -> None:
    """The task goes to the model as the user's own words and a note asks it to
    spawn that type (`harness.agent_asked_note`)."""
    from yvsai.store import agent_types

    import yvsai.commands as C

    t, R = app.t, render
    kind, _, task = (arg or "").strip().partition(" ")
    task = task.strip()
    if not kind and C.open_dialog(app, _agent_spec):
        return
    known = sorted(agent_types.types())
    if not kind and not R.on_screen():
        R.warn(
            "say which type and what it should do: /agent <type> <task> — "
            "the types are " + ", ".join(known),
            t,
        )
        return
    if not kind:
        R.result_row(
            "Agent",
            "say which type and what it should do: /agent <type> <task>",
            t,
            mark="⚠",
            tail=f"{len(known)} types",
            lines=known,
        )
        return
    if agent_types.get(kind) is None:
        import difflib

        near = difflib.get_close_matches(kind, known, n=1)
        if not R.on_screen():
            hint = f" — did you mean {near[0]}?" if near else ""
            R.error(
                f"no agent type {kind!r}{hint} The types are "
                + ", ".join(known)
                + f"; yours go in {_types_dir()}",
                t,
            )
            return
        R.result_row(
            "Agent",
            f"no type {kind}"
            + (f" — did you mean {near[0]}?" if near else ""),
            t,
            mark="✗",
            tail=f"{len(known)} types",
            lines=[*known, f"yours go in {_types_dir()}"],
        )
        return
    if not task:
        R.warn(
            f"say what it should do: /agent {kind} <task> — an agent with "
            "no task would be guessing",
            t,
        )
        return
    asks = getattr(app, "_agent_asks", None)
    if asks is None:
        asks = app._agent_asks = {}
    asks[task] = kind
    app._submit(task, echo=False)


def _agent_spec():
    """The agent types, those that change files first, each opening the field
    for what it should do; Enter there sends `/agent <type> <task>`."""
    from yvsai.store import agent_types
    from yvsai.ui import dialog as D

    try:
        kinds = sorted(agent_types.types().items())
    except Exception:  # noqa: BLE001
        kinds = []

    def task(text: str) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError(
                "Say what it should do; an agent with no task would be "
                "guessing."
            )
        return body

    rows = []
    for writes in (True, False):
        for name, k in kinds:
            if (getattr(k, "access", "write") != "read") is not writes:
                continue
            said = D.one_line(getattr(k, "description", ""))
            rows.append(
                D.Row(
                    name,
                    D.one_line(name),
                    D.TEXT,
                    help=said or "An agent type with no description.",
                    line=lambda v, n=name: f"/agent {n} {v}",
                    check=task,
                    show=lambda _v: "",
                    closes=True,
                    live=False,
                    words=said,
                    group="Changes files" if writes else "Reads only",
                )
            )
    n = len(rows)
    return D.Spec(
        "Agent",
        [("", rows)],
        about="Start a subagent of a type on a task. The model starts it "
        "and reads its report.",
        subtitle=f"{n} type{'' if n == 1 else 's'}",
        placeholder="Search agent types…",
    )


def _types_dir() -> str:
    from pathlib import Path

    from yvsai import paths

    return str(paths.agent_types_dir()).replace(str(Path.home()), "~")
