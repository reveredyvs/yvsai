"""A workflow run: its folder, its fence, its place in the background and the
registry of every run this process holds.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from yvsai import paths

# Set by the terminal (`Repl.run`): a run goes to the background and its result
# starts a turn. Off everywhere else, where the call waits.
BACKGROUND = False
# Called with the `Run` when a background run ends, from the run's own thread;
# the terminal schedules its notice on the UI thread.
on_finished = None
# Called with no argument whenever a run starts, moves (a phase, an agent) or
# ends, from whichever thread it moved on
on_change = None
# The conversation a run reads the user's budget from and starts its agents'
# watcher on (`bind`, from `parent.start_team`).
_app = None

_lock = threading.Lock()
_runs: dict[str, Run] = {}

_ID = re.compile(r"w[0-9a-f]{8}")

# How a run that is not running stands.
ENDED = ("done", "failed", "stopped", "timed out", "interrupted")

LOGS_KEPT = 20
LOG_CHARS = 300

# The most of a run's result read back from its folder: the runner cuts a value
# at `workflow.RESULT_MAX`, and the sentence round it is short.
RESULT_READ = 120_000


def bind(app) -> None:
    global _app
    _app = app


@dataclass
class Run:
    id: str
    name: str
    kind: str
    background: bool = False
    state: str = "running"
    phase: str = ""
    agents_done: int = 0
    agents_running: int = 0
    replayed: int = 0
    tokens: int = 0
    budget: int | None = None
    started: float = field(default_factory=time.time)
    ended: float | None = None
    result: str = ""
    resumed_from: str = ""
    # Who started it: "model" (`workflow_run`) or "person" (a typed name,
    # `/workflows run` or `resume`).
    by: str = "model"
    told: bool = False
    # The phases its script declares, in order (`Source.phases`), and the
    # ones it has reached, in the order it reached them
    phases: list = field(default_factory=list)
    seen: list = field(default_factory=list)
    agents: list = field(default_factory=list)
    conversation: int | None = None
    folder: str = ""
    logs: list = field(default_factory=list)
    why: str = ""
    _run: object = None
    _outcome: object = None
    _meta: dict = field(default_factory=dict)
    _left: bool = False
    _wlock: object = field(default_factory=threading.Lock)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "state": self.state,
            "phase": self.phase,
            "agents_done": self.agents_done,
            "agents_running": self.agents_running,
            "replayed": self.replayed,
            "tokens": self.tokens,
            "budget": self.budget,
            "started": self.started,
            "ended": self.ended,
            "background": self.background,
            "resumed_from": self.resumed_from,
            "by": self.by,
            "phases": list(self.phases),
            "seen": list(self.seen),
            "agents": [
                {"id": a, "label": lb, "phase": ph}
                for a, lb, ph in list(self.agents)
            ],
            "conversation": self.conversation,
            "logs": list(self.logs),
            "why": self.why,
        }

    def event(self, kind: str, text: str, state: str = "") -> None:
        if kind == "phase":
            self.phase = text
            with _lock:
                if text and text not in self.seen:
                    self.seen.append(text)
            # A phase is a few a run, so its tokens are read here,
            # where a run that is then cut off by its terminal
            # leaves a count.
            live = self._run
            if live is not None:
                try:
                    self.tokens = max(self.tokens, int(live.spent()))
                except Exception:  # noqa: BLE001
                    pass
        elif kind == "log":
            line = " ".join(str(text or "").split())[:LOG_CHARS]
            with _lock:
                self.logs.append(line)
                del self.logs[:-LOGS_KEPT]
        elif kind == "agent":
            with _lock:
                if state == "started":
                    self.agents_running += 1
                elif state == "replayed":
                    self.replayed += 1
                    self.agents_done += 1
                elif state in ("reported", "failed", "stopped"):
                    self.agents_running = max(0, self.agents_running - 1)
                    self.agents_done += 1
        _record(self)
        changed()


def changed() -> None:
    """Tell `on_change` a run moved."""
    hook = on_change
    if hook is None:
        return
    try:
        hook()
    except Exception:  # noqa: BLE001
        pass


def runs() -> list[dict]:
    """Every run this process holds, newest first."""
    with _lock:
        rows = list(_runs.values())
    out = []
    for r in sorted(rows, key=lambda r: r.started, reverse=True):
        live = r._run
        if r.state == "running" and live is not None:
            try:
                r.tokens = live.spent()
            except Exception:  # noqa: BLE001
                pass
        out.append(r.as_dict())
    return out


def agent_ids() -> set[str]:
    """Every agent any run here started, ended or not: the side column's Agents
    tree leaves these (and theirs) to the Workflows section."""
    with _lock:
        rows = list(_runs.values())
    return {a[0] for r in rows for a in list(r.agents)}


def agents_of(
    run: dict, live_only: bool = True, steps: bool = True
) -> list[dict]:
    from yvsai.core import agents

    out = []
    for a in run.get("agents") or []:
        aid = str(a.get("id") or "")
        if not aid:
            continue
        try:
            state = str(agents.read_status(aid).get("state", "unknown"))
        except Exception:  # noqa: BLE001
            state = "unknown"
        if live_only and state in agents.DEAD_STATES:
            continue
        out.append(
            {
                "id": aid,
                "label": str(a.get("label") or aid),
                "phase": str(a.get("phase") or ""),
                "state": state,
                "step": _step(aid)
                if steps and state not in agents.DEAD_STATES
                else "",
            }
        )
    return out


def _step(agent_id: str) -> str:
    """What an agent is doing: its last call's verb and subject."""
    try:
        from yvsai.core import agentboard, agents

        path = agents.trace_file(agent_id)
        size = path.stat().st_size
        calls = agentboard.pair_calls(agentboard._read_tail(path, size), 1)
    except Exception:  # noqa: BLE001
        return ""
    if not calls:
        return ""
    c = calls[-1]
    return f"{c.tool} {c.head}".strip()


def _track(run: Run, host) -> None:
    """Note each agent `host` spawns for `run`, with its label."""
    spawn = getattr(host, "_spawn", None)
    if not callable(spawn):
        return

    def tracked(me, prompt, opts, report):
        sid = spawn(me, prompt, opts, report)
        label = str(opts.get("label") or prompt.split("\n", 1)[0])[:80]
        with _lock:
            run.agents.append((sid, label, run.phase))
        _record(run)
        changed()
        return sid

    host._spawn = tracked


def get(run_id: str) -> Run | None:
    with _lock:
        return _runs.get(str(run_id or ""))


def stop(run_id: str) -> bool:
    """End a running workflow and every agent it started."""
    r = get(run_id)
    if r is None or r.state != "running" or r._run is None:
        return False
    try:
        r._run.stop("stopped")
    except Exception:  # noqa: BLE001
        return False
    return True


def dismiss(run_id: str) -> list[str]:
    """Clear an ended run from the list or every ended one for `finished`."""
    want = str(run_id or "").strip()
    with _lock:
        gone = [
            r.id
            for r in _runs.values()
            if r.state != "running" and (want == "finished" or r.id == want)
        ]
        for rid in gone:
            _runs.pop(rid, None)
    if gone:
        changed()
    return gone


def take_finished() -> list[Run]:
    """Background runs that have ended and nobody was told of, each handed over
    once (the jobs' rule: announce exactly once)."""
    with _lock:
        done = [
            r
            for r in _runs.values()
            if r.background and r.state != "running" and not r.told
        ]
        for r in done:
            r.told = True
    return sorted(done, key=lambda r: r.ended or 0)


def running() -> int:
    with _lock:
        return sum(1 for r in _runs.values() if r.state == "running")


def new_id() -> str:
    return "w" + secrets.token_hex(4)


_BUDGET = re.compile(r"(?<![\w.+])\+(\d+(?:\.\d+)?)\s?([kKmM])(?!\w)")


def budget_in(text: str) -> int | None:
    """A `+500k` or `+1.5m` in `text` as tokens, the last one written; None
    where there is none."""
    hits = list(_BUDGET.finditer(str(text or "")))
    if not hits:
        return None
    n, unit = hits[-1].groups()
    scale = 1_000 if unit.lower() == "k" else 1_000_000
    try:
        return int(float(n) * scale) or None
    except ValueError:
        return None


def person_budget(app=None) -> int | None:
    """The token target in the user's last typed message, or None."""
    app = app if app is not None else _app
    history = getattr(app, "history", None) or []
    from yvsai.core.memory_inject import person_said

    for m in reversed(history):
        if getattr(m, "role", "") != "user":
            continue
        content = getattr(m, "content", "")
        if not isinstance(content, str):
            try:
                from yvsai.core import provenance

                content = provenance.parts_text(content)
            except Exception:  # noqa: BLE001
                content = ""
        said = person_said(content)
        if said:
            return budget_in(said)
    return None


def _under(path: str, roots) -> bool:
    for r in roots:
        r = os.path.realpath(r).rstrip("/") or "/"
        if r == "/" or path == r or path.startswith(r + "/"):
            return True
    return False


def strict_problem(node: str | None = None) -> str:
    """Why the workflow fence cannot be built here, or ""."""
    from yvsai.core import sandbox

    try:
        ns = sandbox.bwrap_available()
    except Exception:  # noqa: BLE001
        ns = False
    if not ns:
        return (
            "a workflow the model wrote runs in a fence with no network "
            "and nothing to write but its own scratch folder, and that "
            "fence needs a bubblewrap namespace, which this machine cannot "
            "build; so it is refused here"
        )
    node = node or shutil.which("node") or ""
    if not node:
        from yvsai.core import workflow

        return workflow.node_problem()
    # Node's own folder is bound in by `strict_launch` wherever it is so
    # its place is no reason to refuse.
    return ""


def node_reads(node: str) -> tuple[str, ...]:
    """What the workflow fence binds read-only so the Node it starts can run:
    the folder that holds the binary, by the path the kernel resolves, and
    nothing above it."""
    real = os.path.realpath(node)
    return (os.path.dirname(real),)


def strict_launch(scratch: Path, node: str | None = None):
    """`launch(argv)` for the runner: the workflow fence round Node."""
    from yvsai.core import sandbox
    from yvsai.store.plugins import fence

    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)

    def launch(argv):
        wrapped = sandbox.wrap(
            argv,
            "workspace",
            [str(scratch)],
            delegation="deny",
            profile=sandbox.Profile(
                no_network=True,
                reads=node_reads(node or argv[0]),
            ),
            carried=True,
        )
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "LANG": os.environ.get("LANG", "C.UTF-8") or "C.UTF-8",
            "NODE_OPTIONS": "",
        }
        return wrapped, sandbox.carry(env, fence.launcher_env())

    return launch


def _plugin_launch(src, cwd):
    """(node, launch, problem) for a plugin's workflow: its plugin's own fence,
    as `workflow.run_installed` runs one."""
    from yvsai.core import workflow
    from yvsai.store.plugins import fence

    node = shutil.which("node")
    if not node:
        return None, None, workflow.node_problem()
    node = os.path.realpath(node)
    flow = src.flow
    if problem := workflow.fence_problem(node, flow.inst):
        return None, None, problem
    where = str(cwd or os.getcwd())

    def launch(argv):
        return fence.launch(argv, flow.inst, flow.plan, where)

    return node, launch, ""


def fence_for(src, scratch: Path, cwd=None):
    from yvsai.core import workflow_sources as ws

    if src.kind == "plugin" and src.flow is not None:
        return _plugin_launch(src, cwd)
    node = shutil.which("node")
    if not node:
        from yvsai.core import workflow

        return None, None, workflow.node_problem()
    node = os.path.realpath(node)
    problem = strict_problem(node)
    if not problem:
        return node, strict_launch(scratch, node), ""
    if src.kind in ws.STRANGERS:
        return None, None, problem
    return node, None, ""


def _write(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


def saved(run_id: str) -> dict | None:
    """What a run left in its folder: its meta, script, args and journal, or
    None where there is no such run here."""
    if not _ID.fullmatch(str(run_id or "")):
        return None
    held = get(run_id)
    d = (
        Path(held.folder)
        if held is not None and held.folder
        else paths.workflow_run_dir(run_id)
    )
    try:
        meta = json.loads((d / "meta.json").read_text("utf-8"))
        script = (d / "script.js").read_text("utf-8")
    except (OSError, ValueError):
        return None
    try:
        args = json.loads((d / "args.json").read_text("utf-8"))
    except (OSError, ValueError):
        args = None
    from yvsai.core import workflow

    return {
        "meta": meta if isinstance(meta, dict) else {},
        "script": script,
        "args": args,
        "journal": workflow.Journal.read(d / "journal.jsonl"),
    }


def resolver(scope=None, cwd=None):
    """`workflow(name)`'s answer: a named workflow's text, by the same
    precedence a name runs by."""
    from yvsai.core import workflow_sources as ws
    from yvsai.core.workflow import AgentRefused

    def resolve(name: str):
        src = ws.find(name, scope, cwd)
        if src is None:
            raise AgentRefused(f"there is no workflow {name!r} here")
        if why := ws.hidden(src.text):
            raise AgentRefused(f"the workflow {src.name}: {why}")
        if not ws.trusted(src):
            raise AgentRefused(
                f"the workflow {src.name} is this repository's and has not "
                f"been shown to the person yet; run it on its own with "
                f"workflow_run first"
            )
        return src.name, src.text

    return resolve


def start(
    src,
    args=None,
    *,
    background: bool | None = None,
    budget: int | None = None,
    resume: str = "",
    journal_from: list | None = None,
    host=None,
    on_event=None,
    app=None,
    scope=None,
    cwd=None,
    node: str | None = None,
    launch=None,
    by: str = "model",
):
    """Start `src` with `args`; the `Run`, or a sentence where it cannot."""
    from yvsai.core import workflow
    from yvsai.core.workflow_agents import SubagentHost

    background = BACKGROUND if background is None else bool(background)
    app = app if app is not None else _app
    rid = new_id()
    d = paths.workflow_run_dir(rid)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"the run's folder could not be made: {e}"
    scratch = d / "scratch"
    if launch is None:
        node, launch, problem = fence_for(src, scratch, cwd)
        if problem:
            return problem
    _write(d / "script.js", src.text)
    _write(d / "args.json", json.dumps(args, ensure_ascii=False))
    run = Run(
        rid,
        src.name,
        src.kind,
        background=background,
        budget=budget,
        resumed_from=str(resume or ""),
        by="person" if by == "person" else "model",
        phases=_declared(src),
        conversation=_conversation(app),
        folder=str(d),
    )
    run._meta = {
        "name": src.name,
        "kind": src.kind,
        "path": str(src.path or ""),
        "sha256": src.sha,
        "budget": budget,
        "resumed_from": run.resumed_from,
        "started": run.started,
        # The process that holds it, by the kernel's start time as well
        # as its pid, which a later process can be given.
        "session": paths.current_session(),
        **_owner(),
    }
    _record(run)

    def told(*e) -> None:
        run.event(*e)
        if on_event is not None:
            try:
                on_event(*e)
            except Exception:  # noqa: BLE001
                pass

    if host is None:
        host = SubagentHost(src.name, on_event=told, app=app)
    elif hasattr(host, "on_event"):
        # A host that already tells somebody (the typed door's rows)
        # tells the registry as well, first.
        prev = host.on_event

        def both(*e) -> None:
            told(*e)
            if prev is not None:
                prev(*e)

        host.on_event = both
    _track(run, host)
    journal = workflow.Journal(d / "journal.jsonl", journal_from)

    def keep(live) -> None:
        run._run = live

    def go() -> None:
        try:
            out = workflow.run_script(
                src.path or (d / "script.js"),
                args,
                host,
                node=node,
                launch=launch,
                source=src.text,
                name=src.name,
                journal=journal,
                budget=budget,
                resolver=resolver(scope, cwd),
                background=background,
                on_run=keep,
            )
        except Exception as e:  # noqa: BLE001
            out = workflow.Outcome(error=f"{type(e).__name__}: {e}")
        _ended(run, out)

    with _lock:
        _runs[rid] = run
    changed()
    if not background:
        go()
        return run
    threading.Thread(target=go, name=f"workflow-{rid}", daemon=True).start()
    return run


def _declared(src) -> list[str]:
    """The phases `src` declares, in order, or none where it cannot say."""
    try:
        return [str(p) for p in (getattr(src, "phases", None) or [])]
    except Exception:  # noqa: BLE001
        return []


def _ended(run: Run, out) -> None:
    from yvsai.core import trace, workflow

    run._outcome = out
    run.tokens = max(run.tokens, int(getattr(out, "tokens", 0) or 0))
    run.replayed = max(run.replayed, int(getattr(out, "replayed", 0) or 0))
    run.agents_running = 0
    run.result = workflow.result_text(run.name, out)
    run.ended = time.time()
    if run._left:
        run.state = "interrupted"
        run.why = run.why or LEFT
    elif out.stopped:
        run.state = "stopped"
    elif out.timed_out:
        run.state = "timed out"
    elif out.error:
        run.state = "failed"
    else:
        run.state = "done"
    run._run = None
    if run.folder:
        _write(Path(run.folder) / "result.txt", run.result)
    _record(run)
    try:
        trace.event(
            "workflow_run",
            run=run.id,
            workflow=run.name,
            source=run.kind,
            state=run.state,
            agents=out.agents,
            replayed=run.replayed,
            tokens=run.tokens,
            background=run.background,
        )
    except Exception:  # noqa: BLE001
        pass
    changed()
    if run.background and on_finished is not None and not run._left:
        try:
            on_finished(run)
        except Exception:  # noqa: BLE001
            pass


def outcome(run: Run):
    """What the runner returned for an ended run, or None."""
    return run._outcome


def forget_all() -> None:
    """For a test: drop every run this process holds."""
    with _lock:
        _runs.clear()


# -------------------------------------------------------------------------- a
# run's record

LEFT = "its conversation was left while it ran"
QUIT = "the terminal it ran in ended while it ran"

_PLAIN = re.compile(r"[^\W_][\w .,:;/+&()#'-]{0,79}")


def plain(text) -> str:
    """`text` where it is plain enough to say in this program's voice, else ""."""
    s = " ".join(str(text or "").split())
    return s if _PLAIN.fullmatch(s) else ""


def _conversation(app) -> int | None:
    """The conversation (database row) a run started by `app` belongs to, or
    None where it has no row yet (`adopt` gives it one)."""
    sid = getattr(app, "_session_id", None)
    return sid if isinstance(sid, int) and not isinstance(sid, bool) else None


def _started_at(pid: int) -> str:
    """The kernel's start time of `pid`, which a later process given the same
    pid does not share; "" where it cannot be read."""
    try:
        with open(f"/proc/{int(pid)}/stat") as fh:
            stat = fh.read()
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError, ValueError):
        return ""


def _owner() -> dict:
    pid = os.getpid()
    return {"pid": pid, "pid_start": _started_at(pid)}


def _owner_alive(meta: dict) -> bool:
    """Whether the process a run's record names is still running."""
    try:
        pid = meta.get("pid")
        if type(pid) is not int or not 0 < pid < 2**22:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        want = meta.get("pid_start")
        want = want if isinstance(want, str) else ""
        return not want or _started_at(pid) == want
    except Exception:  # noqa: BLE001
        return False


def _record(run: Run) -> None:
    """Replaced whole, never half written."""
    if not run.folder:
        return
    d = Path(run.folder)
    try:
        with run._wlock:
            data = dict(run._meta)
            data.update(run.as_dict())
            data.pop("id", None)
            data["moved"] = time.time()
            tmp = d / f".meta.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(
                json.dumps(data, indent=1, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, d / "meta.json")
    except Exception:  # noqa: BLE001
        pass


def adopt(conversation) -> None:
    sid = conversation if isinstance(conversation, int) else None
    if sid is None:
        return
    with _lock:
        rows = [
            r for r in _runs.values() if r.conversation is None and not r._left
        ]
    for r in rows:
        r.conversation = sid
        _record(r)


def leave() -> None:
    """The list is cleared."""
    with _lock:
        rows = list(_runs.values())
        _runs.clear()
    for r in rows:
        if r.state != "running":
            continue
        r._left = True
        r.why = LEFT
        live = r._run
        if live is not None:
            try:
                live.stop("stopped")
            except Exception:  # noqa: BLE001
                pass
    if rows:
        changed()


def _every_meta() -> list[Path]:
    """Every run's record under every session folder of every project: a
    conversation resumed in another terminal ran its runs in that terminal's
    session folder."""
    home = paths.home()
    try:
        root = os.path.realpath(home)
    except OSError:
        return []
    out: list[Path] = []
    for pattern in (
        "projects/*/sessions/*/workflows/*/meta.json",
        "sessions/*/workflows/*/meta.json",
    ):
        try:
            found = sorted(home.glob(pattern))
        except OSError:
            continue
        for p in found:
            if not _ID.fullmatch(p.parent.name):
                continue
            try:
                real = os.path.realpath(p)
            except OSError:
                continue
            if not real.startswith(root + os.sep) or p.is_symlink():
                continue
            out.append(p)
    return out


def _read_meta(p: Path) -> dict | None:
    try:
        if not p.is_file() or p.stat().st_size > 1_000_000:
            return None
        got = json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _num(v, fallback=None):
    return (
        float(v)
        if isinstance(v, (int, float)) and not isinstance(v, bool)
        else fallback
    )


def _strs(v) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def _from_meta(rid: str, meta: dict, folder: Path) -> Run | None:
    """The run a record describes, ended; None where it is another live
    terminal's, or a record from before runs recorded where they stood."""
    state = str(meta.get("state") or "")
    if state not in ENDED and state != "running":
        return None
    why = str(meta.get("why") or "")
    started = _num(meta.get("started"), time.time())
    ended = _num(meta.get("ended"))
    if state == "running":
        mine = meta.get("pid") == os.getpid()
        if not mine and _owner_alive(meta):
            return None
        state = "interrupted"
        why = why or (LEFT if mine else QUIT)
        ended = _num(meta.get("moved"), started)
    try:
        result = (folder / "result.txt").read_text("utf-8", "replace")[
            :RESULT_READ
        ]
    except OSError:
        result = ""
    agents = []
    for a in meta.get("agents") or []:
        if isinstance(a, dict) and isinstance(a.get("id"), str):
            agents.append(
                (a["id"], str(a.get("label") or ""), str(a.get("phase") or ""))
            )
    budget = meta.get("budget")
    run = Run(
        rid,
        str(meta.get("name") or rid),
        str(meta.get("kind") or "inline"),
        background=bool(meta.get("background")),
        state=state,
        phase=str(meta.get("phase") or ""),
        agents_done=int(_num(meta.get("agents_done"), 0)),
        agents_running=0,
        replayed=int(_num(meta.get("replayed"), 0)),
        tokens=int(_num(meta.get("tokens"), 0)),
        budget=budget if type(budget) is int else None,
        started=started,
        ended=ended,
        result=result,
        resumed_from=str(meta.get("resumed_from") or ""),
        by="person" if meta.get("by") == "person" else "model",
        told=True,
        phases=_strs(meta.get("phases")),
        seen=_strs(meta.get("seen")),
        agents=agents,
        conversation=meta.get("conversation"),
        folder=str(folder),
        logs=_strs(meta.get("logs"))[-LOGS_KEPT:],
        why=why,
    )
    run._meta = {
        k: meta.get(k)
        for k in (
            "name",
            "kind",
            "path",
            "sha256",
            "budget",
            "resumed_from",
            "started",
            "session",
            "pid",
            "pid_start",
        )
        if k in meta
    }
    if str(meta.get("state") or "") == "running":
        # Written down, so the next resume need not ask the kernel
        # about a pid somebody else may have by then.
        _record(run)
    return run


def restore(conversation) -> list[Run]:
    """A run already listed is not listed twice, and none is started: a resume
    spends agents and tokens, so the user or the model decides."""
    sid = conversation if isinstance(conversation, int) else None
    if sid is None:
        return []
    found: list[Run] = []
    for p in _every_meta():
        rid = p.parent.name
        if get(rid) is not None:
            continue
        meta = _read_meta(p)
        if meta is None or meta.get("conversation") != sid:
            continue
        try:
            run = _from_meta(rid, meta, p.parent)
        except Exception:  # noqa: BLE001
            run = None
        if run is not None:
            found.append(run)
    back = []
    with _lock:
        for r in found:
            if r.id not in _runs:
                _runs[r.id] = r
                back.append(r)
    if back:
        changed()
    return sorted(
        (r for r in back if r.state == "interrupted"), key=lambda r: r.started
    )
