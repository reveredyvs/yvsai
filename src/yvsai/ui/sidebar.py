"""The side column: what is true right now, beside the transcript."""

from __future__ import annotations

import time as _time
import unicodedata
from dataclasses import dataclass, field

from prompt_toolkit.filters import Condition
from prompt_toolkit.layout.containers import ConditionalContainer, Window
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.layout.dimension import Dimension as D

# The full column from this many terminal columns up; the strip below.
FULL_AT = 110
# The full banner's box draws its widest row whole at `_ART_W + 4` cells of
# `render.width()` (the art and a rail and a space at each edge)
try:
    from yvsai.ui.render import _ART_W as _ART

    BANNER_NEED = _ART + 6
except Exception:  # noqa: BLE001
    BANNER_NEED = 89
FULL_MAX_W = 40
# 110 less what the box needs, so the column still opens at 110.
FULL_MIN_W = 21
STRIP_W = 6
STRIP_FLOOR = 80
# The transcript keeps at least this much, or a state is not offered.
BODY_MIN = 40
TICK_EVERY = 1.0
# The transcript's floor while an agent is watched in the widened column.
WATCH_BODY = 48

# What is drawn: the column, its strip, nothing.
STATES = ("full", "strip", "hidden")


def full_width(cols: int) -> int:
    """The full column's cells at `cols`: what the banner's box leaves."""
    return min(FULL_MAX_W, max(FULL_MIN_W, cols - BANNER_NEED))


def fits(state: str, cols: int) -> bool:
    if state == "hidden":
        return True
    if state == "strip":
        return cols - STRIP_W >= BODY_MIN
    return cols - full_width(cols) >= BODY_MIN


def auto_state(cols: int) -> str:
    if cols >= FULL_AT:
        return "full"
    if cols >= STRIP_FLOOR:
        return "strip"
    return "hidden"


# -- the snapshot ---------------------------------------------------------


@dataclass
class Goal:
    text: str
    checks: int = 0
    # How many passed at the last `done` attempt, or None where none has
    # been recorded
    passed: int | None = None
    state: str = ""  # "", "claimed", "stuck", "verifying"


@dataclass
class Todo:
    state: str
    text: str
    lead: str = ""


@dataclass
class Agent:
    name: str
    state: str
    since: float = 0.0
    depth: int = 1
    # Its id, its current step in its own words (the last call's `doing`),
    # and what its trace says it has spent
    id: str = ""
    doing: str = ""
    calls: int = 0
    tokens: int = 0


@dataclass
class Job:
    command: str
    started: float
    finished: float | None = None
    exit: int | None = None
    # What the model asked to be woken at (`job_watch`), in the watch's own
    # few words, or "". A watched job is a monitor and is drawn in its own
    # section.
    watching: str = ""
    title: str = ""


@dataclass
class Server:
    name: str
    up: bool
    needs: str = ""  # "", "sign in", "a wider sign-in", "a token", "failed"
    tools: int = 0


@dataclass
class FlowAgent:
    label: str
    state: str
    step: str = ""
    phase: str = ""
    id: str = ""


@dataclass
class Flow:
    """One workflow run, as the column shows it (`workflow_runs.runs`)."""

    name: str
    state: str
    phase: str = ""
    done: int = 0
    running: int = 0
    started: float = 0.0
    ended: float | None = None
    # The current phase's agents each under the run and in no other
    # section: an agent shown in two places reads as two agents.
    agents: list[FlowAgent] = field(default_factory=list)
    # The phases its script declares, in order, and those it has reached.
    phases: list[str] = field(default_factory=list)
    seen: list[str] = field(default_factory=list)
    # Agents of the current phase not read for the snapshot, counted in the
    # `+N` after its cells (`FLOW_AGENTS_READ`).
    more: int = 0


@dataclass
class WindowFacts:
    """What fills the context window, for the Window section."""

    used: int
    window: int
    compact_at: int = 0
    cache_pct: int | None = None
    talk: int = 0
    tools: int = 0
    prompt: int = 0
    last_delta: int | None = None


@dataclass
class KitPlugin:
    name: str
    hooks: int = 0
    monitors: int = 0
    lsp: int = 0
    problem: str = ""


@dataclass
class Kit:
    """What the session carries: MCP servers, skills, plugins."""

    servers: list[Server] = field(default_factory=list)
    skills_total: int = 0
    skills_used: list[str] = field(default_factory=list)
    plugins: list[KitPlugin] = field(default_factory=list)


@dataclass
class Unasked:
    rows: list = field(default_factory=list)  # tree_trace.Unasked
    total: int = 0
    acts: int = 0
    reads: int = 0
    by_route: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class Peer:
    name: str
    working: bool = False
    file: str = ""


@dataclass
class Upcoming:
    what: str
    at: float


@dataclass
class LastTurn:
    calls: int
    seconds: float
    tokens: int


@dataclass
class Snapshot:
    goal: Goal | None = None
    todos: list[Todo] = field(default_factory=list)
    me: str = ""
    agents: list[Agent] = field(default_factory=list)
    # (percent, tokens used, window), or None before anything is known. The
    # strip's mark; the full column draws `window`.
    fog: tuple[int, int, int] | None = None
    jobs: list[Job] = field(default_factory=list)
    servers: list[Server] = field(default_factory=list)
    flows: list[Flow] = field(default_factory=list)
    # Stage 2. The slow ones are filled from the worker's last result: None
    # or empty until a pass has run.
    flows_available: list[str] = field(default_factory=list)
    files: tuple | None = None  # (rows, files, adds, dels)
    window: WindowFacts | None = None
    kit: Kit | None = None
    unasked: Unasked | None = None
    memory: tuple[list[str], list[str]] = ([], [])  # (recalled, saved)
    git: tuple[int, int, int] | None = None  # (dirty, ahead, behind)
    here: list[Peer] = field(default_factory=list)
    nxt: list[Upcoming] = field(default_factory=list)
    last_turn: LastTurn | None = None
    busy: bool = False


def collect(app) -> Snapshot:
    """What the column shows, read off the program."""
    snap = Snapshot()
    try:
        snap.goal = _goal(app)
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.todos = _todos(app)
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.flows = _flows()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.me, snap.agents = _agents()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.fog = _fog(app)
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.jobs = _jobs()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.servers = _servers()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap.kit = _kit(snap.servers)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import side_facts

        recalled, saved, _sk = side_facts.snapshot()
        snap.memory = (recalled, saved)
    except Exception:  # noqa: BLE001
        pass
    try:
        if not any(f.state == "running" for f in snap.flows):
            snap.flows_available = _available()
    except Exception:  # noqa: BLE001
        pass
    snap.busy = bool(getattr(getattr(app, "screen", None), "busy", False))
    return snap


def _kit(servers: list[Server]) -> Kit:
    from yvsai.core import side_facts

    kit = Kit(servers=list(servers))
    try:
        from yvsai.mcp.manager import manager

        tools = {
            str(sv.name): len(getattr(sv, "tools", []) or [])
            for sv in manager.servers.values()
        }
        for sv in kit.servers:
            sv.tools = tools.get(sv.name, 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.store import skills

        kit.skills_total = len(skills.index.names())
    except Exception:  # noqa: BLE001
        pass
    kit.skills_used = side_facts.snapshot()[2][:4]
    try:
        from yvsai import paths
        from yvsai.store.plugins import loaders
        from yvsai.store.plugins import store as plugin_store

        held = plugin_store.holding()
        for inst, plan in (
            () if held else loaders.active(paths.current_scope())
        ):
            kit.plugins.append(
                KitPlugin(
                    name=str(getattr(inst, "name", "") or ""),
                    hooks=len(getattr(plan, "hooks", []) or []),
                    monitors=len(getattr(plan, "monitors", []) or []),
                    lsp=len(getattr(plan, "lsp", {}) or {}),
                    problem=(
                        "npm install failed"
                        if getattr(inst, "npm_failed", False)
                        else ""
                    ),
                )
            )
    except Exception:  # noqa: BLE001
        pass
    return kit


def _available() -> list[str]:
    """The workflows a name runs, from the index the `/` list reads."""
    from yvsai.core import workflow_sources

    got = workflow_sources.index()
    names = [str(getattr(w, "name", w)) for w in (got or [])]
    return sorted(dict.fromkeys(n for n in names if n))


# -- the slow facts: on the worker, never on a frame ----------------------


def slow_facts(app, tree) -> dict:
    """Files, the window's breakdown, git, the tree's traces, who else is here
    and what is next: every one reads the disk or a subprocess, so the column's
    worker runs this and posts the result."""
    out: dict = {}
    try:
        from yvsai.core import session_files

        out["files"] = session_files.changes()
    except Exception:  # noqa: BLE001
        pass
    try:
        out["window"] = _window(app)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import gitstat

        out["git"] = gitstat.status(app_cwd())
    except Exception:  # noqa: BLE001
        pass
    try:
        tree.poll()
        out["unasked"] = _unasked(tree)
        out["tally"] = dict(tree.per_agent)
        out["last_turn"] = _last_turn(tree)
    except Exception:  # noqa: BLE001
        pass
    try:
        out["here"] = _here()
    except Exception:  # noqa: BLE001
        pass
    try:
        out["nxt"] = _next(app)
    except Exception:  # noqa: BLE001
        pass
    return out


_SLOW_KEYS = ("files", "window", "git", "unasked", "last_turn", "here", "nxt")


def merge(snap: Snapshot, slow: dict) -> Snapshot:
    """The worker's last result put into a snapshot `collect` made: the slow
    sections, and each agent's calls, tokens and current step by its id."""
    for k in _SLOW_KEYS:
        if k in slow:
            setattr(snap, k, slow[k])
    tally = slow.get("tally") or {}
    for a in snap.agents:
        got = tally.get(a.id)
        if got is not None:
            a.calls, a.tokens = got.calls, got.tokens
            a.doing = got.last_doing
    return snap


def app_cwd() -> str:
    import os

    return os.getcwd()


def _window(app) -> WindowFacts | None:
    from yvsai.core import compaction as comp
    from yvsai.mcp.manager import manager as mcp_manager
    from yvsai.store import skills
    from yvsai.tools.registry import registry

    window = int(app.effective_ctx())
    used = int(app.ctx_used())
    if not window:
        return None
    b = comp.breakdown(
        system_prompt=app._system_text(),
        memory_block=(
            app.pages_mem.snapshot()
            if getattr(app, "pages_mem", None) is not None
            else ""
        ),
        skills_block=skills.index.index_block(),
        mcp_block=mcp_manager.index_block(),
        lessons_block="",
        tools=registry.tool_schemas(),
        history=list(app.history),
        ctx_limit=window,
        measured_used=int(getattr(app, "_last_prompt_tokens", 0) or 0),
    )
    by = {bk.id: bk.tokens for bk in b["buckets"]}
    talk = by.get("conversation", 0)
    tools = by.get("tools", 0) + by.get("mcp", 0)
    prompt = sum(
        v for k, v in by.items() if k not in ("conversation", "tools", "mcp")
    )
    try:
        at = int(app.settings.get("compact_at", 80) or 80)
    except Exception:  # noqa: BLE001
        at = 80
    st = getattr(app, "_last_stats", None)
    cache = None
    if st is not None and getattr(st, "prompt_tokens", 0):
        cache = int(100 * (st.cached_tokens or 0) // st.prompt_tokens)
    return WindowFacts(
        used=used,
        window=window,
        # A percent, as `window_rows` reads it for the bar's ┊ and the
        # "compacts at" line; tokens here put the line at 8.6M of 33k.
        compact_at=at,
        cache_pct=cache,
        talk=talk,
        tools=tools,
        prompt=prompt,
    )


def _unasked(tree) -> Unasked | None:
    total = int(tree.unasked_total)
    if not total:
        return None
    acts = int(getattr(tree, "unasked_acts", 0))
    routes = dict(getattr(tree, "unasked_routes", {}) or {})
    return Unasked(
        rows=list(tree.unasked)[:6],
        total=total,
        acts=acts,
        reads=total - acts,
        by_route=sorted(routes.items(), key=lambda kv: (-kv[1], kv[0])),
    )


def _last_turn(tree) -> LastTurn | None:
    own = getattr(tree, "own_turn", None)
    if own is None or not own.calls:
        return None
    return LastTurn(own.calls, float(own.seconds), int(own.tokens))


def _here() -> list[Peer]:
    from yvsai.core import roster

    cwd = app_cwd()
    out = []
    for row in roster.others(roster.live(cwd)):
        if getattr(row, "kind", "terminal") != "terminal":
            continue
        edit = roster.last_edit(cwd, row) or {}
        busy = float(row.busy_since or 0) > float(row.idle_since or 0)
        out.append(Peer(str(row.name), busy, str(edit.get("path") or "")))
    return out[:4]


def _next(app) -> list[Upcoming]:
    import time

    from yvsai.core.cron import schedule
    from yvsai.store import cron

    now = time.time()
    out: list[Upcoming] = []
    # This project's tasks: `all_tasks` reads this project's cron folder.
    for task in cron.all_tasks():
        if not getattr(task, "enabled", True):
            continue
        try:
            sched = schedule.parse_schedule(task.schedule, task.zone)
            at = schedule.next_fire(sched, now, task.created_at)
        except Exception:  # noqa: BLE001
            continue
        if at:
            out.append(Upcoming(str(task.name), float(at)))
    out.sort(key=lambda u: u.at)
    return out[:3]


def _goal(app) -> Goal | None:
    from yvsai.store import checklist, goals

    scope = app._goal_scope()
    g = goals.current(scope)
    if g is None or not getattr(g, "text", ""):
        return None
    n = len(checklist.parse(getattr(g, "checks", "") or ""))
    rv = goals.review(scope) or {}
    if rv.get("text") not in (None, "", g.text):
        rv = {}
    lines = [str(x) for x in rv.get("lines") or []]
    passed = (
        min(n, sum(1 for ln in lines if ln.lstrip().startswith("✓")))
        if lines
        else None
    )
    return Goal(
        text=str(g.text), checks=n, passed=passed, state=rv.get("state", "")
    )


def _todos(app) -> list[Todo]:
    todo = getattr(app, "todo", None)
    out: list[Todo] = []
    for i in list(getattr(todo, "items", []) or []):
        out.append(
            Todo(str(i.get("state", "pending")), str(i.get("text", "")))
        )
        for k in i.get("steps") or []:
            out.append(
                Todo(
                    str(k.get("state", "pending")),
                    str(k.get("text", "")),
                    "  ",
                )
            )
    # A finished plan takes its rows away, the plan strip's rule: a row
    # that always says something spends the screen on a non-event.
    if out and all(t.state == "done" for t in out):
        return []
    return out


# How many runs the column lists: the newest, running ones first. Every run
# this process holds is in /workflows; the column is what is here.
FLOWS_MAX = 6
# How many of a running run's current-phase agents have their status read for
# the snapshot, the newest spawned. The rest are the `+N`.
FLOW_AGENTS_READ = 16


def track(phases, seen, current) -> list[tuple[str, str]]:
    """A run's phase track: each phase with `done`, `now` or `next`."""
    out = [p for p in dict.fromkeys(str(p) for p in phases or ()) if p]
    current = str(current or "")
    if current and current not in out:
        at = 0
        reached = set(seen or ())
        for i, p in enumerate(out):
            if p in reached:
                at = i + 1
        out.insert(at, current)
    cur = out.index(current) if current else -1
    return [
        (p, "done" if i < cur else "now" if i == cur else "next")
        for i, p in enumerate(out)
    ]


def _flows() -> list[Flow]:
    """Every workflow run this process holds, running ones first, then the
    newest ended; a running one with the agents of the phase it is in, or every
    agent where it has no track."""
    from yvsai.core import workflow_runs

    rows = workflow_runs.runs()
    rows.sort(key=lambda r: (r.get("state") != "running", -r["started"]))
    out = []
    for r in rows[:FLOWS_MAX]:
        phase = str(r.get("phase") or "")
        phases = [str(p) for p in r.get("phases") or []]
        seen = [str(p) for p in r.get("seen") or []]
        live, more = [], 0
        if r.get("state") == "running":
            mine = list(r.get("agents") or [])
            if len(track(phases, seen, phase)) >= 2:
                mine = [a for a in mine if str(a.get("phase") or "") == phase]
            more = max(0, len(mine) - FLOW_AGENTS_READ)
            live = workflow_runs.agents_of(
                {"agents": mine[more:]}, live_only=False, steps=False
            )
        out.append(
            Flow(
                name=str(r.get("name") or r.get("id")),
                state=str(r.get("state") or ""),
                phase=phase,
                done=int(r.get("agents_done") or 0),
                running=int(r.get("agents_running") or 0),
                started=float(r.get("started") or 0.0),
                ended=r.get("ended"),
                agents=[
                    FlowAgent(
                        a["label"],
                        a["state"],
                        a.get("step", ""),
                        a.get("phase", ""),
                        str(a.get("id") or ""),
                    )
                    for a in live
                ],
                phases=phases,
                seen=seen,
                more=more,
            )
        )
    return out


def _agents() -> tuple[str, list[Agent]]:
    from yvsai.core import agents, roster

    root = agents.me()
    if root is None:
        return "", []
    # A workflow's agents, and theirs, are the Workflows section's: under
    # the run that started them, and nowhere else.
    try:
        from yvsai.core import workflow_runs

        theirs = workflow_runs.agent_ids()
    except Exception:  # noqa: BLE001
        theirs = set()
    # `descendants` is nearest first and a tree is drawn depth first, every
    # agent under its own parent.
    below: dict[str, list] = {}
    for s in agents.descendants(root.id):
        if s.id in theirs:
            continue
        below.setdefault(s.parent or root.id, []).append(s)
    states = {
        s.id: str(agents.read_status(s.id).get("state", "unknown"))
        for v in below.values()
        for s in v
    }

    # An agent that has ended leaves the column: the column is what is here
    # now, and /agents keeps the record.
    def here(sid: str) -> bool:
        return states.get(sid) not in agents.DEAD_STATES or any(
            here(c.id) for c in below.get(sid, [])
        )

    out: list[Agent] = []

    def walk(parent: str, d: int) -> None:
        for s in below.get(parent, []):
            if not here(s.id):
                continue
            out.append(
                Agent(
                    name=str(s.name or s.id),
                    state=states.get(s.id, "unknown"),
                    since=float(s.created or 0.0),
                    depth=d,
                    id=str(s.id),
                )
            )
            walk(s.id, d + 1)

    walk(root.id, 1)
    row = roster.mine()
    me = row.name if row is not None else ""
    return me, out


def _fog(app) -> tuple[int, int, int]:
    return (
        int(app.ctx_pct()),
        int(app.ctx_used()),
        int(app.effective_ctx()),
    )


def _jobs() -> list[Job]:
    from yvsai.tools import jobs as J

    mine = [j for j in J.all_jobs() if J.belongs_here(j)]
    running = [j for j in mine if j.finished is None]
    done = [j for j in mine if j.finished is not None][-3:]
    return [
        Job(
            str(j.command),
            float(j.started),
            j.finished,
            j.exit,
            watching=J.watch_said(j.id),
            title=getattr(J.watch_of(j.id), "title", "") or j.title,
        )
        for j in running + list(reversed(done))
    ]


def _servers() -> list[Server]:
    from yvsai.mcp.manager import manager

    out = []
    for sv in list(manager.servers.values()):
        if sv.spec.disabled:
            continue
        state = getattr(sv, "auth_state", "")
        needs = ""
        if state == "sign_in":
            needs = "sign in"
        elif state == "scope":
            needs = "a wider sign-in"
        elif state == "token" and not sv.connected:
            needs = "a token"
        elif not sv.connected and sv.error:
            needs = "failed"
        out.append(Server(str(sv.name), bool(sv.connected), needs))
    return out


# -- drawing ----------------------------------------------------------------


def _flat(text: str) -> str:
    """One row's worth of somebody else's text: breaks and tabs become spaces,
    other control characters go."""
    out = []
    for ch in str(text):
        if ch in "\n\r\t":
            out.append(" ")
        elif unicodedata.category(ch) in ("Cc", "Cf"):
            continue
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def _cells(text: str) -> int:
    from yvsai.ui.render import visible_len

    return visible_len(text)


def _fit(text: str, cells: int) -> str:
    """Cropped to `cells` cells, whole glyphs, an ellipsis where it cut."""
    text = str(text)
    if cells <= 0:
        return ""
    if _cells(text) <= cells:
        return text
    out, used = [], 0
    for ch in text:
        w = _cells(ch)
        if used + w > cells - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _ago(seconds: float) -> str:
    from yvsai.core.harness import human_elapsed

    return human_elapsed(max(0.0, seconds))


def _short(n: int) -> str:
    """31k, 1.2M: a token count in the cells a column has."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1000:
        return f"{round(n / 1000)}k"
    return str(n)


# What an agent is doing, as a shape
_AGENT = {
    "starting": "◍",
    "working": "◍",
    "idle": "◍",
    "blocked": "⊘",
    "waiting": "◌",
    "finished": "⧫",
    "failed": "✗",
    "died": "✗",
    "killed": "✗",
}


# How a workflow run ended, as a shape: the band's own marks.
_FLOW = {
    "done": "⧫",
    "failed": "✗",
    "stopped": "✗",
    "timed out": "✗",
    # Brought back with its conversation, never having recorded an end.
    "interrupted": "✗",
}

# A workflow agent's cell: at work, done, failed, or not yet started. Four
# shapes and no more, so a row of them reads at a glance.
_CELL = {
    "working": "◍",
    "idle": "◍",
    "blocked": "◍",
    "waiting": "⧫",
    "finished": "⧫",
    "failed": "✗",
    "died": "✗",
    "killed": "✗",
}

# A phase on the track, by where the run is.
_STEP = {"done": "✓", "now": "◍", "next": "○"}
_SEP = " › "
# How many rows of agent cells a run takes before the rest are `+N`.
CELL_ROWS = 2


def _label(label: str, phase: str) -> str:
    """An agent's label under its phase, without a leading word the phase
    already says: "verify hardware" under Verify is "hardware"."""
    words = _flat(label).split()
    if len(words) > 1 and phase:
        said = {w.strip(":,;·-").casefold() for w in phase.split()}
        if words[0].strip(":,;·-").casefold() in said - {""}:
            return " ".join(words[1:])
    return " ".join(words)


class Sidebar:
    """The column, its strip and the key that moves between them."""

    def __init__(self) -> None:
        self.snap = Snapshot()
        # The user's choice this session or None for the width's own.
        # Never written to the settings file.
        self.choice: str | None = None
        self.screen = None
        self._ticked = 0.0
        # The slow facts: the worker's last result, the tree's traces
        # it reads a few bytes at a time, and the one worker thread.
        from yvsai.core import tree_trace

        self.slow: dict = {}
        self.tree = tree_trace.TreeTrace(tree_trace.tree_sources)
        self._worker = None
        self._again = False
        from yvsai.core import side_facts

        self._gen = side_facts.generation
        self._slow_lock = __import__("threading").Lock()
        self.focused = False
        self.cursor: tuple[str, str] | None = None
        self.folded: set[str] = set()
        self.scroll = 0
        self._hits: list[tuple[str, str]] = []
        self._drawn: dict[int, tuple[str, str]] = {}
        self._height = 0
        self.app = None
        # The watch view (W2), or None: drawn in the widened column at
        # `FULL_AT` and up, standing in for the transcript below it.
        self.watch = None
        self.banner_w = 0
        from yvsai.ui import sidemotion

        self.motion = sidemotion.Motion(on=self._motion_on)
        self._later_fn = None
        self._burst = False
        self._burst_lock = __import__("threading").Lock()
        self._fx = sidemotion.Effects()
        self.container = ConditionalContainer(
            Window(
                content=_Control(self),
                width=lambda: D.exact(self.width(self._cols())),
                # The panel's ground, a role like every colour
                # inside the screen, so `/skin` reaches it.
                style=self._ground,
                always_hide_cursor=True,
            ),
            filter=Condition(lambda: self.state(self._cols()) != "hidden"),
        )

    # -- where it lives -----------------------------------------------------

    def attach(self, screen) -> None:
        self.screen = screen
        screen.side = self
        screen.slots["side"].append(self.container)

    def _cols(self) -> int:
        try:
            return int(self.screen.width())
        except Exception:  # noqa: BLE001
            return 80

    def _theme(self):
        return getattr(self.screen, "theme", None)

    def _ground(self) -> str:
        t = self._theme()
        return f"bg:{t.completion_bg}" if t is not None else ""

    # -- the state ----------------------------------------------------------

    def state(self, cols: int) -> str:
        """What is drawn at `cols`."""
        if self.choice == "hidden":
            return "hidden"
        s = auto_state(cols)
        if s == "hidden" and self.choice == "shown":
            s = "strip"
        if s == "full" and cols - full_width(cols) - 2 < self.banner_w:
            s = "strip"
        return s if fits(s, cols) else "hidden"

    def hold_for(self, cells: int) -> None:
        """The boxed banner was baked `cells` wide."""
        self.banner_w = max(0, int(cells))
        self._invalidate()

    def width(self, cols: int) -> int:
        s = self.state(cols)
        if s == "full":
            if self.watch is not None:
                # W2: watching widens the column to 55% of the
                # terminal, the transcript keeping `WATCH_BODY`
                # beside it.
                return max(
                    full_width(cols),
                    min(cols * 55 // 100, cols - WATCH_BODY),
                )
            return full_width(cols)
        if s == "strip":
            return STRIP_W
        return 0

    def toggle(self, cols: int) -> str:
        r"""`c-\`: hide what is shown, show what is hidden."""
        self.choice = "hidden" if self.state(cols) != "hidden" else "shown"
        if self.state(cols) == "hidden":
            self.focused = False
        self._invalidate()
        return self.state(cols)

    # -- the feed -----------------------------------------------------------

    def show(self, snap: Snapshot) -> None:
        self.snap = snap
        self._observe()
        self._invalidate()

    def _motion_on(self) -> bool:
        fn = getattr(self.screen, "_motion_on", None)
        try:
            return bool(fn()) if callable(fn) else False
        except Exception:  # noqa: BLE001
            return False

    def _observe(self) -> None:
        try:
            self.motion.observe(self.snap, _time.time(), set(self.folded))
        except Exception:  # noqa: BLE001
            return
        self._schedule()

    def _later(self, delay: float, fn) -> bool:
        if self._later_fn is not None:
            self._later_fn(delay, fn)
            return True
        loop = getattr(getattr(self.screen, "app", None), "loop", None)
        if loop is None:
            return False
        try:
            loop.call_soon_threadsafe(lambda: loop.call_later(delay, fn))
        except RuntimeError:  # the loop has closed
            return False
        return True

    def _schedule(self) -> None:
        """The next frame of a burst, if one moves: one call pending at a time,
        and none once nothing moves (`Motion.next_due`)."""
        with self._burst_lock:
            if self._burst:
                return
            due = self.motion.next_due(_time.time())
            if due is None:
                return
            self._burst = True
        if not self._later(max(0.0, due), self._step):
            self._burst = False

    def _step(self) -> None:
        self._burst = False
        self._invalidate()
        self._schedule()

    def refresh(self, app, throttle: bool = False) -> None:
        """Collect and show, with the worker's last result merged in, and ask
        the worker for a fresh one."""
        now = _time.monotonic()
        if throttle and now - self._ticked < TICK_EVERY:
            return
        self._ticked = now
        self.app = app
        with self._slow_lock:
            slow = dict(self.slow)
        self.show(merge(collect(app), slow))
        self._kick(app)

    def _kick(self, app) -> None:
        """One worker at a time; a kick while it runs asks for one more pass
        when it ends, so the last event is never the one dropped."""
        import threading

        with self._slow_lock:
            if self._worker is not None and self._worker.is_alive():
                self._again = True
                return
            self._again = False
            self._worker = threading.Thread(
                target=self._work, args=(app,), name="side-column", daemon=True
            )
            self._worker.start()

    def _work(self, app) -> None:
        from yvsai.core import side_facts

        while True:
            gen = side_facts.generation
            if gen != self._gen:
                self.tree.forget()
                self._gen = gen
            try:
                got = slow_facts(app, self.tree)
            except Exception:  # noqa: BLE001
                got = {}
            with self._slow_lock:
                self.slow = got
                again, self._again = self._again, False
            merge(self.snap, got)
            self._observe()
            w = self.watch
            if w is not None:
                w.poll()
            self._invalidate()
            if not again:
                return

    def join(self, timeout: float | None = None) -> None:
        """For tests: wait for the worker to end."""
        w = self._worker
        if w is not None:
            w.join(timeout)

    def _invalidate(self) -> None:
        sc = self.screen
        if sc is not None:
            try:
                sc.invalidate()
            except Exception:  # noqa: BLE001
                pass

    # -- the rows -----------------------------------------------------------

    def lines(self, width: int, height: int, now: float | None = None):
        """Fragment rows, exactly `width` cells, never more than `height`."""
        now = _time.time() if now is None else now
        t = self._theme()
        if t is None:
            return []
        if (
            self.watch is not None
            and width > STRIP_W
            and self.watch not in (self.screen.slots.get("over") or [])
        ):
            self._hits, self._drawn = [], {}
            return self.watch.lines(width, height, now)
        try:
            self._fx = self.motion.frame(now)
        except Exception:  # noqa: BLE001
            from yvsai.ui import sidemotion

            self._fx = sidemotion.Effects()
        if self.focused and self.cursor and self.cursor[0] in self._fx.unseen:
            # The cursor landed on the section: it has been seen.
            self.motion.seen(self.cursor[0])
            self._fx.unseen.discard(self.cursor[0])
        if width <= STRIP_W:
            rows = self._strip(t)
        else:
            rows = self._full(t, width, None if self.focused else height, now)
            rows = self._lit(t, rows, now)
        self._hits = [getattr(r, "hit", None) for r in rows]
        hits = [h for h in self._hits if h is not None]
        if self.focused and hits and self.cursor not in hits:
            sec = self.cursor[0] if self.cursor else ""
            self.cursor = next((h for h in hits if h[0] == sec), hits[0])
        self._height = max(0, height)
        at = (
            self._hits.index(self.cursor)
            if self.focused and self.cursor in self._hits
            else None
        )
        if at is None:
            self.scroll = 0
        else:
            if at - 1 < self.scroll:
                self.scroll = max(0, at - 1)
            elif at + 1 >= self.scroll + height:
                self.scroll = at + 2 - height
            self.scroll = max(0, min(self.scroll, max(0, len(rows) - height)))
        rows = rows[self.scroll : self.scroll + max(0, height)]
        self._drawn = {
            i: getattr(r, "hit", None)
            for i, r in enumerate(rows)
            if getattr(r, "hit", None) is not None
        }
        rows += [[]] * (max(0, height) - len(rows))
        out = []
        for i, r in enumerate(rows):
            mine = self.focused and at is not None and i == at - self.scroll
            out.append(self._pad(t, r, width, mine))
        return out

    def can_focus(self, cols: int) -> bool:
        return self.state(cols) != "hidden"

    def focus(self) -> None:
        self.focused = True
        self._relayout()
        self._invalidate()

    def _relayout(self) -> None:
        """Lay the rows out at the size last drawn, so a key pressed before the
        next frame acts on what is there (the fold it just made included)."""
        cols = self._cols()
        h = self._height
        if not h:
            try:
                h = int(self.screen.height())
            except Exception:  # noqa: BLE001
                h = 24
        try:
            self.lines(self.width(cols), h)
        except Exception:  # noqa: BLE001
            pass

    def back(self) -> None:
        """Esc in the column: out of a watch view a step, else the keyboard
        goes back to the composer."""
        if self.watch is not None:
            self.watch.escape()
            return
        self.blur()

    def blur(self) -> None:
        if self.focused:
            self.focused = False
            self._invalidate()

    def _hit_list(self) -> list[tuple[str, str]]:
        return [h for h in self._hits if h is not None]

    def _land(self, hit) -> None:
        self.cursor = hit
        self._invalidate()

    def move(self, n: int) -> None:
        if self.watch is not None:
            self.watch.move(n)
            return
        self._relayout()
        hits = self._hit_list()
        if not hits:
            return
        i = hits.index(self.cursor) if self.cursor in hits else 0
        self._land(hits[max(0, min(len(hits) - 1, i + n))])

    def page(self, n: int) -> None:
        self.move(n * max(1, self._height - 2))

    def ends(self, last: bool) -> None:
        self._relayout()
        hits = self._hit_list()
        if hits:
            self._land(hits[-1] if last else hits[0])

    def next_section(self, n: int) -> None:
        self._relayout()
        heads = [h for h in self._hit_list() if h[1] == ""]
        if not heads:
            return
        sec = self.cursor[0] if self.cursor else ""
        i = next((k for k, h in enumerate(heads) if h[0] == sec), 0)
        self._land(heads[max(0, min(len(heads) - 1, i + n))])

    def fold(self) -> None:
        if self.watch is not None:
            self.watch.other(-1)
            return
        if self.cursor and self.cursor[0]:
            self.folded.add(self.cursor[0])
            self._land((self.cursor[0], ""))

    def unfold(self) -> None:
        if self.watch is not None:
            self.watch.other(1)
            return
        if self.cursor:
            self.folded.discard(self.cursor[0])
            self.motion.seen(self.cursor[0])
            self._invalidate()

    def activate(self) -> None:
        """Enter: a folded head opens; anything else does its row's action
        (`ui/side_actions.py`)."""
        if self.watch is not None:
            self.watch.enter()
            return
        hit = self.cursor
        if hit is None:
            return
        if hit[1] == "" and hit[0] in self.folded:
            self.unfold()
            return
        from yvsai.ui import side_actions

        side_actions.act(self, hit)

    # -- watching an agent (W2) -------------------------------------------

    def open_watch(self, key: str) -> None:
        from yvsai.ui import sidewatch

        self._swap_watch(sidewatch.Watch(self, key))

    def _swap_watch(self, w) -> None:
        """Put `w` where the watch view is drawn: the widened column, or the
        transcript's place where the column cannot widen."""
        import threading

        self._unover()
        self.watch = w
        if self.state(self._cols()) != "full" and self.screen is not None:
            over = self.screen.slots["over"]
            if w not in over:
                over.append(w)
        threading.Thread(
            target=lambda: w.poll() and self._invalidate(),
            name="side-watch",
            daemon=True,
        ).start()
        self._invalidate()

    def _unover(self) -> None:
        w = self.watch
        if w is not None and self.screen is not None:
            over = self.screen.slots.get("over") or []
            while w in over:
                over.remove(w)

    def close_watch(self) -> None:
        self._unover()
        self.watch = None
        self._invalidate()

    def click(self, y: int) -> bool:
        hit = self._drawn.get(y)
        if hit is None:
            return False
        self.cursor = hit
        self.activate()
        self._invalidate()
        return True

    def _pad(self, t, frags, width, mine: bool = False):
        """Cropped and padded to `width` cells, the rail first; the cursor's
        row reversed, which NO_COLOR keeps."""
        out = [(t.accent if mine else t.border, "┆")]
        used = 1
        for style, text in frags:
            room = width - used
            if room <= 0:
                break
            piece = text if _cells(text) <= room else _fit(text, room)
            out.append((style, piece))
            used += _cells(piece)
        if used < width:
            out.append(("", " " * (width - used)))
        if mine:
            out = out[:1] + [(f"{st} reverse", x) for st, x in out[1:]]
        return out

    # The full column: sections in the mockup's order, a blank row between.
    def _full(self, t, width, height, now):
        from yvsai.ui import side_sections as ss

        room = width - 1  # the rail
        sections = []
        for key, sec in (
            ("goal", self._goal_rows(t, room)),
            ("todo", self._todo_rows(t, room)),
            ("agents", self._agent_rows(t, room, now)),
            (
                "workflows",
                self._flow_rows(t, room, now)
                or ss.available_rows(self, t, room),
            ),
            ("files", ss.file_rows(self, t, room)),
            ("window", ss.window_rows(self, t, room)),
            ("kit", ss.kit_rows(self, t, room)),
            ("unasked", ss.unasked_rows(self, t, room)),
            ("memory", ss.memory_rows(self, t, room)),
            ("git", ss.git_rows(self, t, room)),
            ("monitors", self._monitor_rows(t, room, now)),
            ("jobs", self._job_rows(t, room, now)),
            ("here", ss.here_rows(self, t, room)),
            ("next", ss.next_rows(self, t, room, now)),
            ("last", ss.last_turn_rows(self, t, room)),
        ):
            if not sec:
                continue
            sec.key = key
            if key != "last":
                # The head is where the cursor stands for the
                # section; folded (`←`), it is all the section
                # draws.
                head = list(sec[0])
                if key in self.folded and len(sec) > 1:
                    del sec[1:]
                    head.append((t.muted, "  ⋯"))
                sec[0] = _tag(head, key)
            sections.append(sec)
        if height is None:
            # Focused: everything, and the view scrolls (`lines`).
            rows: list = [[]]
            for sec in sections:
                rows.extend(sec)
                rows.append([])
            return rows

        # Too tall: the longest section gives a row back first, with
        # the count of what it holds back, until the whole fits.
        def total():
            return 1 + sum(len(s) + 1 for s in sections)

        while sections and total() > height:
            longest = max(sections, key=len)
            # A head, one row and the count is as far as a section
            # goes.
            if len(longest) <= 3:
                break
            if longest.hidden:
                del longest[-1]  # the count, written again below
            del longest[-1]
            longest.hidden += 1
            if longest.hidden == 1:
                # "+1 more" costs the row it stands for: give
                # two back.
                del longest[-1]
                longest.hidden = 2
            longest.append([(t.muted, f"   +{longest.hidden} more")])
        gap = total() > height
        while gap and sum(len(s) for s in sections) + 1 > height:
            longest = max(sections, key=len)
            if len(longest) <= 1:
                break
            del longest[1:]
        rows: list = [[]]
        for s in sections:
            rows.extend(s)
            if not gap:
                rows.append([])
        return rows

    # Which count's tag stands beside which head.
    _DELTA_AT = {"files": ("files", "adds"), "unasked": ("unasked",)}

    def _lit(self, t, rows, now):
        """The frame's motion laid over the rows: the `+N` and the dot on
        heads, the glint on rows that arrived, the shimmer on a head that says
        work is going."""
        fx = self._fx
        real = getattr(getattr(self.screen, "roles", None), "real", None)
        out = []
        for r in rows:
            hit = getattr(r, "hit", None)
            if hit is None:
                out.append(r)
                continue
            frags = list(r)
            sec, key = hit
            if key == "":
                for name in self._DELTA_AT.get(sec, ()):
                    tag = fx.deltas.get(name)
                    if tag:
                        word = "" if name in ("files", "unasked") else " lines"
                        frags.append((f"{t.ok} bold", f"  {tag}{word}"))
                        break
                if sec in fx.unseen:
                    frags.append((f"{t.warn} bold", "  •"))
                if real is not None:
                    frags = _shimmered(frags, now, real)
            if hit in fx.since and real is not None:
                from yvsai.ui import sidemotion

                frags = sidemotion.relight(
                    frags, fx.since[hit], now, real.text, real.accent
                )
            out.append(_tag(frags, sec, key))
        return out

    def _head(self, t, glyph, name, right="", glyph_style=None):
        return [
            (glyph_style or t.primary, f" {glyph} "),
            (f"{t.primary} bold", name),
            (t.muted, f"  {right}" if right else ""),
        ]

    def _goal_rows(self, t, room):
        g = self.snap.goal
        if g is None:
            return _Rows()
        rows = _Rows([self._head(t, "✷", "Goal")])
        text = _flat(g.text)
        wrapped = _wrap(text, room - 3, 2)
        for ln in wrapped:
            rows.append([(t.text, f"   {ln}")])
        if g.checks:
            if g.passed is None:
                marks = "⬦" * min(g.checks, 8)
                said = f"{g.checks} check{'s' if g.checks != 1 else ''}"
            else:
                lit = min(g.passed, 8)
                marks = "⬩" * lit + "⬦" * max(0, min(g.checks, 8) - lit)
                said = f"{g.passed} of {g.checks} checks"
            rows.append([(t.primary, f"   {marks} "), (t.muted, said)])
        state = {
            "claimed": "claimed · waiting on you",
            "stuck": "refused twice · with you",
            "verifying": "verifying",
        }.get(g.state, "")
        if state:
            rows.append([(t.warn, f"   {state}")])
        return rows

    def _todo_rows(self, t, room):
        from yvsai.core.todo import _MARK

        items = self.snap.todos
        if not items:
            return _Rows()
        done = sum(1 for i in items if i.state == "done")
        at = min(len(items), done + 1)
        rows = _Rows([self._head(t, "☰", "Todo", f"{at} of {len(items)}")])
        for i in items:
            mark = _MARK.get(i.state, "▫")
            style = (
                t.muted
                if i.state == "done"
                else t.warn
                if i.state == "doing"
                else t.text
            )
            rows.append(
                _tag(
                    [(style, f"   {i.lead}{mark} "), (style, _flat(i.text))],
                    "todo",
                    f"item:{len(rows) - 1}",
                )
            )
        return rows

    def _agent_rows(self, t, room, now):
        kids = self.snap.agents
        if not kids:
            return _Rows()
        live = sum(
            1 for a in kids if a.state in ("starting", "working", "idle")
        )
        rows = _Rows(
            [self._head(t, "⌬", "Agents", f"{live} working" if live else "")]
        )
        me = _flat(self.snap.me) or "this terminal"
        rows.append(
            _spread(t, [(t.text, f"   {me}")], [(t.muted, "you")], room)
        )
        ended: dict[int, bool] = {}
        for n, a in enumerate(kids):
            # The last of its siblings: nothing after it at its
            # depth before the tree climbs back above it.
            last = True
            for b in kids[n + 1 :]:
                if b.depth < a.depth:
                    break
                if b.depth == a.depth:
                    last = False
                    break
            ended[a.depth] = last
            above = "".join(
                "  " if ended.get(k, True) else "│ " for k in range(1, a.depth)
            )
            lead = "   " + above + ("└ " if last else "├ ")
            mark = _AGENT.get(a.state, "·")
            live = a.state in ("starting", "working", "idle")
            from yvsai.ui import side_sections as ss

            spent = ss.agent_spent(a)
            tail = f"{mark} {spent or a.state}"
            if live and not spent:
                tail += f" · {_ago(now - a.since)}"
            style = t.error if mark == "✗" else t.warn if live else t.muted
            rows.append(
                _tag(
                    _spread(
                        t,
                        [(t.muted, lead), (t.text, _flat(a.name))],
                        [(style, tail)],
                        room,
                    ),
                    "agents",
                    f"agent:{a.id or a.name}",
                )
            )
            rows.extend(ss.agent_detail(self, t, a, room, now))
        return rows

    def _flow_rows(self, t, room, now):
        flows = self.snap.flows
        if not flows:
            return _Rows()
        live = sum(1 for f in flows if f.state == "running")
        rows = _Rows(
            [
                self._head(
                    t, "⇶", "Workflows", f"{live} running" if live else ""
                )
            ]
        )
        for f in flows:
            name = _flat(f.name)
            if f.state != "running":
                mark = _FLOW.get(f.state, "·")
                style = t.ok if f.state == "done" else t.error
                took = (f.ended or now) - f.started
                rows.append(
                    _tag(
                        _beside(
                            [(style, f"   {mark} "), (t.text, name)],
                            [(t.muted, f"{f.state} · {_ago(took)}")],
                            room,
                        ),
                        "workflows",
                        f"run:{f.name}",
                    )
                )
                continue
            rows.append(
                _tag(
                    _beside(
                        [(t.muted, "   "), (t.text, name)],
                        [(t.muted, _ago(now - f.started))],
                        room,
                    ),
                    "workflows",
                    f"run:{f.name}",
                )
            )
            steps = track(f.phases, f.seen, f.phase)
            if len(steps) >= 2:
                rows.append(self._track_row(t, steps, room))
            rows.extend(self._cell_rows(t, f, room))
        return rows

    def _track_row(self, t, steps, room):
        """`Scan ✓ › Verify ◍ › Report ○`, or as much of it round the current
        phase as fits, the rest an ellipsis: never a name cut."""
        avail = room - 3
        n = len(steps)
        cur = next((i for i, (_p, k) in enumerate(steps) if k == "now"), 0)

        def parts(lo, hi):
            out = [None] if lo > 0 else []
            out += list(range(lo, hi + 1))
            return out + ([None] if hi < n - 1 else [])

        def width(lo, hi):
            got = parts(lo, hi)
            return sum(
                1 if i is None else _cells(steps[i][0]) + 2 for i in got
            ) + len(_SEP) * (len(got) - 1)

        lo, hi = 0, n - 1
        if width(lo, hi) > avail:
            for a, b in ((cur - 1, cur + 1), (cur, cur + 1), (cur - 1, cur)):
                lo, hi = max(0, a), min(n - 1, b)
                if width(lo, hi) <= avail:
                    break
            else:
                lo = hi = cur
            # And as much more as fits, what is to come first.
            grew = True
            while grew:
                grew = False
                if hi < n - 1 and width(lo, hi + 1) <= avail:
                    hi, grew = hi + 1, True
                if lo > 0 and width(lo - 1, hi) <= avail:
                    lo, grew = lo - 1, True
        row = [(t.muted, "   ")]
        for k, i in enumerate(parts(lo, hi)):
            if k:
                row.append((t.muted, _SEP))
            if i is None:
                row.append((t.muted, "…"))
                continue
            name, kind = steps[i]
            style = t.accent if kind == "now" else t.muted
            row += [(style, _flat(name)), (style, f" {_STEP[kind]}")]
        return row

    def _cell_rows(self, t, f, room):
        """The agents as cells, several to a row: `◍ hardware ○ files`, at most
        `CELL_ROWS` rows, then `+N` for the rest."""
        avail = room - 5
        cells = []
        agents = f.agents
        if len(track(f.phases, f.seen, f.phase)) >= 2:
            agents = [a for a in agents if a.phase == f.phase]
        for a in agents:
            mark = _CELL.get(a.state, "○")
            style = {
                "◍": t.warn,
                "⧫": t.ok,
                "✗": t.error,
            }.get(mark, t.muted)
            label = _label(a.label, f.phase)
            label = _fit(label, max(1, avail - 2))
            cells.append((mark, style, label, _cells(label) + 2))
        rows: list[list] = []
        line: list = []
        used = 0
        shown = 0
        for c in cells:
            gap = 2 if line else 0
            if line and used + gap + c[3] > avail:
                if len(rows) + 1 >= CELL_ROWS:
                    break
                rows.append(line)
                line, used, gap = [], 0, 0
            line.append(c)
            used += gap + c[3]
            shown += 1
        if line:
            rows.append(line)
        more = f.more + len(cells) - shown

        def wide(r):
            return sum(c[3] for c in r) + 2 * max(0, len(r) - 1)

        if more:
            if rows and wide(rows[-1]) + 2 + len(f"+{more}") > avail:
                if len(rows) < CELL_ROWS:
                    rows.append([])
                else:
                    while (
                        len(rows[-1]) > 1
                        and wide(rows[-1]) + 2 + len(f"+{more}") > avail
                    ):
                        rows[-1].pop()
                        more += 1
            elif not rows:
                rows.append([])
        out = []
        for k, r in enumerate(rows):
            frags = [(t.muted, "     ")]
            for j, (mark, style, label, _w) in enumerate(r):
                if j:
                    frags.append((t.muted, "  "))
                text = t.muted if mark == "⧫" else t.text
                frags += [(style, f"{mark} "), (text, label)]
            if more and k == len(rows) - 1:
                frags.append((t.muted, f"{'  ' if r else ''}+{more}"))
            out.append(frags)
        return out

    def _monitor_rows(self, t, room, now):
        mons = [j for j in self.snap.jobs if j.watching and j.finished is None]
        if not mons:
            return _Rows()
        rows = _Rows([self._head(t, "◉", "Monitors")])
        for n, j in enumerate(mons):
            rows.append(
                _tag(
                    _spread(
                        t,
                        [
                            (t.primary, "   ◉ "),
                            (t.text, _flat(j.title or j.command)),
                        ],
                        [(t.muted, _ago(now - j.started))],
                        room,
                    ),
                    "monitors",
                    f"job:{n}",
                )
            )
            rows.append(
                _tag(
                    [(t.muted, _fit(f"     {_flat(j.watching)}", room))],
                    "monitors",
                    f"job:{n}",
                )
            )
        return rows

    def _job_rows(self, t, room, now):
        jobs = [
            j
            for j in self.snap.jobs
            if not (j.watching and j.finished is None)
        ]
        if not jobs:
            return _Rows()
        rows = _Rows([self._head(t, "⧗", "Jobs")])
        for j in jobs:
            if j.finished is None:
                mark, style = "◍", t.warn
                right = _ago(now - j.started)
            elif j.exit:
                mark, style = "✗", t.error
                right = f"exit {j.exit}"
            else:
                mark, style = "⧫", t.ok
                right = _ago(j.finished - j.started)
            rows.append(
                _tag(
                    _spread(
                        t,
                        [
                            (style, f"   {mark} "),
                            (t.text, _flat(j.title or j.command)),
                        ],
                        [(t.muted, right)],
                        room,
                    ),
                    "jobs",
                    f"job:{len(rows) - 1}",
                )
            )
        return rows

    # The strip: one row a section, a mark and a count.
    def _strip(self, t):
        snap = self.snap
        rows = [[]]
        if snap.goal is not None:
            rows.append([(t.primary, " ✷")])
            g = snap.goal
            if g.checks:
                lit = g.passed or 0
                marks = "⬩" * min(lit, 4) + "⬦" * max(
                    0, min(g.checks, 4) - lit
                )
                rows.append([(t.primary, f" {marks[:4]}")])
        open_ = [i for i in snap.todos if i.state != "done"]
        if open_:
            rows.append([(t.warn, " ☰"), (t.text, f" {len(open_)}")])
        live = [
            a
            for a in snap.agents
            if a.state in ("starting", "working", "idle")
        ]
        if snap.agents:
            n = len(live) or len(snap.agents)
            rows.append(
                [(t.warn if live else t.muted, " ⌬"), (t.text, f" {n}")]
            )
        flows = [f for f in snap.flows if f.state == "running"]
        if flows:
            rows.append([(t.warn, " ⇶"), (t.text, f" {len(flows)}")])
        if snap.fog is not None:
            from yvsai.ui.theme import ctx_mark

            pct = snap.fog[0]
            style = (
                t.error if pct >= 80 else t.warn if pct >= 60 else t.primary
            )
            rows.append([(style, f" {ctx_mark(pct)}")])
        live = [j for j in snap.jobs if j.finished is None]
        mons = [j for j in live if j.watching]
        if mons:
            rows.append([(t.primary, " ◉"), (t.text, f" {len(mons)}")])
        running = [j for j in live if not j.watching]
        if running:
            rows.append([(t.warn, " ⧗"), (t.text, f" {len(running)}")])
        if snap.servers:
            want = [s for s in snap.servers if s.needs or not s.up]
            if want:
                rows.append([(t.warn, " ⇄"), (t.warn, " !")])
            else:
                rows.append(
                    [(t.muted, " ⇄"), (t.text, f" {len(snap.servers)}")]
                )
        return rows


class _Rows(list):
    """A section's rows, with a count of what was held back to fit, and the
    section's key once `_full` has placed it."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.hidden = 0
        self.key = ""


class _Row(list):
    """A row the cursor can stand on: `hit` is (section, key), what Enter and a
    click there act on (`ui/side_actions.py`)."""

    hit: tuple[str, str] = ("", "")


def _shimmered(frags, now, real):
    """A head that says work is going (`1 working`, `2 running`) with the
    composer's working-word shimmer on that part."""
    from yvsai.ui import motion

    out = []
    for style, text in frags:
        if " working" in text or " running" in text:
            out += motion.shimmer(text, now, real.muted, real.user)
        else:
            out.append((style, text))
    return out


def _tag(row, section: str, key: str = "") -> _Row:
    r = _Row(row)
    r.hit = (section, key)
    return r


def _spread(t, left, right, room):
    """`left` then `right` against the right edge, the left cropped first."""
    lw = sum(_cells(x) for _s, x in left)
    rw = sum(_cells(x) for _s, x in right)
    if lw + rw + 1 > room:
        keep = max(0, room - rw - 1)
        out, used = [], 0
        for s, x in left:
            if used >= keep:
                break
            piece = x if used + _cells(x) <= keep else _fit(x, keep - used)
            out.append((s, piece))
            used += _cells(piece)
        left, lw = out, used
    return left + [("", " " * max(1, room - lw - rw))] + right


def _beside(left, right, room):
    """`left`, two spaces and `right` beside it the left's last piece cropped
    in cells only where the two do not fit."""
    lw = sum(_cells(x) for _s, x in left)
    rw = sum(_cells(x) for _s, x in right)
    over = lw + 2 + rw - room
    if over > 0 and left:
        s, x = left[-1]
        left = left[:-1] + [(s, _fit(x, max(1, _cells(x) - over)))]
    return left + [("", "  ")] + right


def _wrap(text: str, cells: int, rows: int) -> list[str]:
    """Words into at most `rows` rows of `cells` cells, the last one cut with
    an ellipsis where words were left over."""
    if cells <= 0 or rows <= 0:
        return []
    out: list[str] = []
    line = ""
    words = text.split()
    for k, w in enumerate(words):
        cand = f"{line} {w}" if line else w
        if _cells(cand) <= cells:
            line = cand
            continue
        if line:
            out.append(line)
        if len(out) == rows:
            out[-1] = _fit(out[-1] + " " + " ".join(words[k:]), cells)
            return out
        line = w
    if line:
        out.append(line)
    if len(out) > rows:
        out = out[: rows - 1] + [_fit(" ".join(out[rows - 1 :]), cells)]
    return [_fit(x, cells) for x in out]


class _Control(UIControl):
    """Draws `Sidebar.lines` at the size the layout gives it."""

    def __init__(self, side: Sidebar) -> None:
        self.side = side

    def create_content(self, width: int, height: int) -> UIContent:
        lines = self.side.lines(width, height)

        def get(i: int):
            return lines[i] if 0 <= i < len(lines) else []

        return UIContent(get_line=get, line_count=len(lines))

    def is_focusable(self) -> bool:
        return False

    def mouse_handler(self, mouse_event):
        """A click on a row moves the cursor there and does what Enter does;
        the wheel moves the cursor."""
        from prompt_toolkit.mouse_events import MouseButton, MouseEventType

        kind = mouse_event.event_type
        if kind == MouseEventType.MOUSE_UP and (
            mouse_event.button == MouseButton.LEFT
        ):
            if self.side.click(mouse_event.position.y):
                return None
        elif kind == MouseEventType.SCROLL_UP:
            self.side.move(-1)
            return None
        elif kind == MouseEventType.SCROLL_DOWN:
            self.side.move(1)
            return None
        return NotImplemented
