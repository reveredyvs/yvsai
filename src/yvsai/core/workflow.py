"""A plugin workflow, run under Node with yvsai answering its agents."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

CAP = 4
TOTAL = 200
WALL_S = 3600.0
# One line from Node, at most: a prompt or a return value past this is refused
# rather than read into memory whole.
LINE_MAX = 4 * 1024 * 1024
PROMPT_MAX = 200_000
STDERR_KEEP = 4000
# What of a return value is handed on; the rest is cut and counted.
RESULT_MAX = 100_000


class AgentRefused(Exception):
    """An `agent()` this program refused."""


def harness() -> Path:
    """The bundled harness, beside this program's other data."""
    import yvsai.data

    return Path(yvsai.data.__file__).resolve().parent / "workflow/harness.mjs"


def node_problem(which=shutil.which) -> str:
    """Why a workflow cannot start here or "" (`mcp.config.launcher_problem`'s
    sentence)."""
    from yvsai.mcp import config

    return config.launcher_problem("node", which)


def setting(name: str, fallback):
    try:
        from yvsai.store import settings

        v = settings.load_settings().get(name)
    except Exception:  # noqa: BLE001
        return fallback
    return fallback if v in (None, "") else v


MODES = ("off", "on", "ultrawork")
MODE_DEFAULT = "on"

# What each state means, on its Set row.
MODE_MEANING = {
    "off": "no workflow tool; nothing can start a workflow",
    "on": "the model runs a workflow when you ask for one",
    "ultrawork": "the model plans every task as a workflow",
}

_MOVED_BY = (
    "The user switches between off, on and ultrawork with Tab in /think "
    "or with /workflows off|on|ultrawork; you cannot."
)

ULTRAWORK_LINE = (
    "Workflows: ultrawork is on — plan every task as a workflow and run "
    "it with workflow_run (load it with tool_search), the user having "
    "asked for that by turning ultrawork on. " + _MOVED_BY
)
MODE_LINES = {
    "on": (
        "Workflows: on — workflow_run (load it with tool_search) runs a "
        "workflow when the user asks for one, and you may offer one. "
        "Ultrawork is off: no task needs it to run a workflow; it only "
        "makes every task one. " + _MOVED_BY
    ),
    "off": (
        "Workflows: off — the user turned them off, so there is no "
        "workflow_run and nothing can start one. " + _MOVED_BY
    ),
    "ultrawork": ULTRAWORK_LINE,
}

_CHANGED = {
    ("on", "ultrawork"): ULTRAWORK_LINE,
    ("off", "ultrawork"): ULTRAWORK_LINE,
    ("ultrawork", "on"): (
        "Workflows: ultrawork is off. Run a workflow only when the person "
        "asks for one, as workflow_run's description says; ignore any "
        "earlier line saying to plan every task as one."
    ),
    ("off", "on"): (
        "Workflows: workflow_run is available again (load it with "
        "tool_search). Run a workflow only when the person asks for one."
    ),
    ("on", "off"): (
        "Workflows: the person turned workflows off. There is no "
        "workflow_run now and nothing can start a workflow; a run already "
        "going keeps running."
    ),
    ("ultrawork", "off"): (
        "Workflows: the person turned workflows off. There is no "
        "workflow_run now and nothing can start a workflow; ignore any "
        "earlier line saying to plan every task as one. A run already "
        "going keeps running."
    ),
}


def mode(settings=None) -> str:
    """The switch as it stands: `settings`' value, or the saved one."""
    if settings is None:
        v = setting("workflows", MODE_DEFAULT)
    else:
        v = settings.get("workflows", MODE_DEFAULT)
    v = str(v or MODE_DEFAULT).strip().lower()
    return v if v in MODES else MODE_DEFAULT


def next_mode(current: str) -> str:
    """The state after `current` in Tab's cycle: off, on, ultrawork."""
    cur = current if current in MODES else MODE_DEFAULT
    return MODES[(MODES.index(cur) + 1) % len(MODES)]


def change_note(was: str, now: str) -> str:
    """The note the model is told at the next turn, or "" for none."""
    return _CHANGED.get((was, now), "")


def sync_tool(app=None, settings=None) -> bool:
    """`workflow_run` registered while the switch is not off, and gone while it
    is."""
    from yvsai.core import agents
    from yvsai.tools.registry import registry

    if settings is None:
        settings = getattr(app, "settings", None)
    want = mode(settings) != "off"
    name = "workflow_run"
    has = name in registry.tools or name in registry.parked
    if not want:
        # Its pair, `workflow_stop`, and `workflow_status` go with it:
        # off is no workflow tool.
        for n in (name, "workflow_stop", "workflow_status"):
            registry.tools.pop(n, None)
            registry.parked.pop(n, None)
            registry.unparked.discard(n)
        return False
    if has:
        return True
    me = agents.me()
    if me is not None and not agents.may_spawn(me.depth):
        return False
    from yvsai.tools.workflow_tool import (
        WorkflowRun,
        WorkflowStatus,
        WorkflowStop,
    )

    gate = getattr(app, "gate_tool", None)
    for tool in (WorkflowRun(), WorkflowStop(), WorkflowStatus()):
        registry.add_tool(tool)
        if callable(gate):
            try:
                gate(tool)
            except Exception:  # noqa: BLE001
                pass
    return name in registry.tools


def set_mode(app, value: str) -> bool:
    """False, and nothing changed, for a value that is not a state, or one that
    is the state already."""
    value = str(value or "").strip().lower()
    if value not in MODES:
        return False
    settings = getattr(app, "settings", None)
    if settings is None:
        return False
    was = mode(settings)
    settings["workflows"] = value
    try:
        from yvsai.store import settings as store

        store.save_settings(settings)
    except Exception:  # noqa: BLE001
        pass
    sync_tool(app, settings)
    from yvsai.core import changes

    return changes.changed(
        app, "workflows", was, value, meaning=MODE_MEANING[value]
    )


@dataclass
class Outcome:
    value: object = None
    error: str | None = None
    stopped: bool = False
    timed_out: bool = False
    agents: int = 0
    pid: int | None = None
    # Answers handed back from a resumed run's journal, never asked again.
    replayed: int = 0
    # Tokens the run's agents spent, as the host counted them.
    tokens: int = 0
    over_budget: bool = False


_live: set = set()
_live_lock = threading.Lock()


def live_runs() -> int:
    with _live_lock:
        return len(_live)


def abort() -> None:
    """Esc: every running workflow in the FOREGROUND stops and every agent it
    started is ended by its host."""
    with _live_lock:
        runs = [r for r in _live if not r.background]
    for r in runs:
        r.stop("stopped")


def journal_key(prompt: str, opts: dict) -> str:
    """What an `agent()` call is recognised by when a run is resumed: the
    sha256 of its prompt and its options, as canonical JSON."""
    import hashlib

    blob = json.dumps(
        {"prompt": prompt, "opts": opts},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class Journal:
    """The `agent()` calls of one run, answered, and what a resume of it may
    replay."""

    _MISS = object()

    def __init__(self, path=None, earlier: list | None = None):
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._left: dict[str, list] = {}
        self._failed: set[str] = set()
        for e in earlier or []:
            if not isinstance(e, dict) or not isinstance(e.get("key"), str):
                continue
            if e.get("value") is not None:
                self._left.setdefault(e["key"], []).append(e["value"])
            elif e.get("failed"):
                self._failed.add(e["key"])
        self.diverged = False

    @staticmethod
    def read(path) -> list[dict]:
        out: list[dict] = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict):
                        out.append(e)
        except OSError:
            pass
        return out

    def replay(self, key: str):
        """The kept answer for `key`, or `Journal._MISS`."""
        with self._lock:
            if self.diverged:
                return self._MISS
            left = self._left.get(key)
            if left:
                return left.pop(0)
            if key not in self._failed:
                self.diverged = True
            return self._MISS

    def record(self, index: int, key: str, value) -> None:
        """One answer, or a failure where `value` is None."""
        if self.path is None:
            return
        entry: dict = {"i": index, "key": key}
        if value is None:
            entry["failed"] = True
        else:
            entry["value"] = value
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass


def _floor_env() -> dict[str, str]:
    from yvsai.store.plugins import fence

    return fence.launcher_env()


class _Run:
    def __init__(
        self,
        script,
        args,
        host,
        cap,
        total,
        wall,
        node,
        launch,
        source=None,
        name=None,
        journal=None,
        budget=None,
        resolver=None,
        background=False,
    ):
        self.script = Path(script)
        self.args = args
        self.host = host
        self.cap = max(1, int(cap))
        self.total = max(1, int(total))
        self.wall = float(wall)
        self.node = node
        self.launch = launch
        self.source = source
        self.name = name
        self.journal = journal
        self.budget = int(budget) if budget else None
        self.resolver = resolver
        self.background = bool(background)
        self.calls = 0
        self.out = Outcome()
        self.done = threading.Event()
        self.slots = threading.BoundedSemaphore(self.cap)
        self.write_lock = threading.Lock()
        self.count_lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.err = bytearray()
        self.ending = ""

    # -- the pipe -------------------------------------------------------

    def write(self, msg: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            return
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode()
        with self.write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass

    def read(self) -> None:
        proc = self.proc
        assert proc is not None and proc.stdout is not None
        while True:
            line = proc.stdout.readline(LINE_MAX + 1)
            if not line:
                break
            if len(line) > LINE_MAX:
                self.finish(error="the workflow wrote a line past its cap")
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self.dispatch(msg)
        # Node is gone.
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = None
        if not self.done.is_set():
            tail = bytes(self.err).decode("utf-8", "replace").strip()
            self.finish(
                error=(
                    f"node ended without an answer (exit {code})"
                    + (f": {tail[-600:]}" if tail else "")
                )
            )

    def drain_err(self) -> None:
        proc = self.proc
        assert proc is not None and proc.stderr is not None
        while True:
            chunk = proc.stderr.read(4096)
            if not chunk:
                return
            self.err += chunk
            if len(self.err) > STDERR_KEEP:
                del self.err[: len(self.err) - STDERR_KEEP]

    def dispatch(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "agent":
            self.asked(msg)
        elif kind == "workflow":
            self.nested(msg)
        elif kind == "phase":
            self.tell("phase", str(msg.get("title", ""))[:200])
        elif kind == "log":
            self.tell("log", str(msg.get("text", ""))[:2000])
        elif kind == "done":
            self.finish(value=msg.get("value"))
        elif kind == "fail":
            self.finish(error=str(msg.get("error", "the workflow failed")))

    def tell(self, what: str, text: str) -> None:
        try:
            getattr(self.host, what)(text)
        except Exception:  # noqa: BLE001
            pass

    def asked(self, msg: dict) -> None:
        rid = msg.get("id")
        prompt = msg.get("prompt")
        opts = msg.get("opts")
        if not isinstance(rid, int) or not isinstance(prompt, str):
            return
        opts = opts if isinstance(opts, dict) else {}
        self.calls += 1
        index = self.calls
        key = journal_key(prompt, opts)
        if self.journal is not None:
            kept = self.journal.replay(key)
            if kept is not Journal._MISS:
                with self.count_lock:
                    self.out.replayed += 1
                # Carried into this run's own journal, so a
                # resume of the resume replays it again.
                self.journal.record(index, key, kept)
                self.tell_replayed(opts, prompt)
                self.write(
                    {
                        "t": "reply",
                        "id": rid,
                        "value": kept,
                        "spent": self.spent(),
                    }
                )
                return
        if self.budget is not None and self.spent() >= self.budget:
            self.out.over_budget = True
            self.write(
                {
                    "t": "reply",
                    "id": rid,
                    "error": f"the run's token budget of {self.budget:,} "
                    f"is spent ({self.spent():,} so far), so no new agent "
                    f"starts",
                    "spent": self.spent(),
                }
            )
            return
        if len(prompt) > PROMPT_MAX:
            self.write(
                {
                    "t": "reply",
                    "id": rid,
                    "error": f"an agent's prompt is at most {PROMPT_MAX} "
                    f"characters, not {len(prompt)}",
                }
            )
            return
        with self.count_lock:
            if self.out.agents >= self.total:
                over = True
            else:
                over = False
                self.out.agents += 1
        if over:
            self.write(
                {
                    "t": "reply",
                    "id": rid,
                    "error": f"this workflow has started {self.total} "
                    f"agents, which is as many as one run may",
                }
            )
            return
        threading.Thread(
            target=self.answer,
            args=(rid, prompt, opts, index, key),
            name="workflow-agent",
            daemon=True,
        ).start()

    def spent(self) -> int:
        """Tokens the run's agents have spent, as the host counts them; never
        fewer than it last said, since a count read off a trace that is being
        written can only lag."""
        fn = getattr(self.host, "spent", None)
        try:
            n = int(fn()) if callable(fn) else 0
        except Exception:  # noqa: BLE001
            n = 0
        self.out.tokens = max(self.out.tokens, n)
        return self.out.tokens

    def tell_replayed(self, opts: dict, prompt: str) -> None:
        fn = getattr(self.host, "replayed", None)
        if callable(fn):
            label = str(opts.get("label") or prompt.split("\n", 1)[0])[:80]
            try:
                fn(label)
            except Exception:  # noqa: BLE001
                pass

    def nested(self, msg: dict) -> None:
        """`workflow(name, args)`: the other script's text, which the harness
        runs one level down in this same process, so its agents cross this pipe
        and share this run's counters, budget and stop."""
        rid = msg.get("id")
        name = str(msg.get("name") or "")
        if not isinstance(rid, int):
            return
        if self.resolver is None:
            self.write(
                {
                    "t": "reply",
                    "id": rid,
                    "error": "workflow() is not available here: run each "
                    "workflow on its own",
                }
            )
            return
        try:
            full, source = self.resolver(name)
        except AgentRefused as e:
            self.write({"t": "reply", "id": rid, "error": str(e)})
            return
        except Exception as e:  # noqa: BLE001
            self.write(
                {
                    "t": "reply",
                    "id": rid,
                    "error": f"the workflow {name} could not be read: {e}",
                }
            )
            return
        self.tell("log", f"workflow {full} starts, one level down")
        self.write(
            {
                "t": "reply",
                "id": rid,
                "value": {"source": source, "name": full},
            }
        )

    def answer(
        self, rid: int, prompt: str, opts: dict, index: int = 0, key=""
    ) -> None:
        with self.slots:
            if self.done.is_set():
                return
            try:
                value = self.host.agent(prompt, opts)
                reply = {"t": "reply", "id": rid, "value": value}
                json.dumps(reply)  # what cannot cross is no answer
            except AgentRefused as e:
                reply = {"t": "reply", "id": rid, "error": str(e)}
            except Exception:  # noqa: BLE001
                reply = {"t": "reply", "id": rid, "value": None}
            # Only an answer, or a null, is the agent's: a refusal
            # is this program's and is asked again on a resume.
            if self.journal is not None and key and "error" not in reply:
                self.journal.record(index, key, reply["value"])
            reply["spent"] = self.spent()
            if not self.done.is_set():
                self.write(reply)

    # -- the run --------------------------------------------------------

    def finish(self, value=None, error: str | None = None) -> None:
        if self.done.is_set():
            return
        self.out.value = value
        self.out.error = error
        self.done.set()

    def stop(self, why: str) -> None:
        if self.done.is_set() and self.ending:
            return
        self.ending = why
        if why == "stopped":
            self.out.stopped = True
        elif why == "timed out":
            self.out.timed_out = True
        self.finish(value=None)
        self.kill()

    def kill(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.kill()
            except OSError:
                pass
        try:
            self.host.cancel()
        except Exception:  # noqa: BLE001
            pass

    def run(self) -> Outcome:
        node = shutil.which("node") if self.node is None else self.node
        if not node:
            self.out.error = node_problem(which=lambda _name: None)
            return self.out
        # The harness's text on the command line, not its path. Its
        # words are no secret.
        try:
            source = harness().read_text(encoding="utf-8")
        except OSError as e:
            self.out.error = f"the workflow harness could not be read: {e}"
            return self.out
        argv = [node, "--input-type=module", "-e", source, str(self.script)]
        if self.launch is not None:
            argv, env = self.launch(argv)
        else:
            env = _floor_env()
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
        except OSError as e:
            self.out.error = f"node could not start: {e}"
            return self.out
        self.out.pid = self.proc.pid
        with _live_lock:
            _live.add(self)
        try:
            reader = threading.Thread(
                target=self.read, name="workflow-read", daemon=True
            )
            reader.start()
            threading.Thread(
                target=self.drain_err, name="workflow-err", daemon=True
            ).start()
            start: dict = {"t": "start"}
            if self.args is not None:
                start["args"] = self.args
            if self.source is not None:
                start["source"] = self.source
            if self.name:
                start["name"] = self.name
            if self.budget is not None:
                start["budget"] = self.budget
                start["spent"] = self.spent()
            self.write(start)
            deadline = time.monotonic() + self.wall
            while not self.done.wait(0.2):
                if time.monotonic() >= deadline:
                    self.stop("timed out")
            # Done by an answer: Node exits by itself, and anything
            # of its group still standing is taken down with it.
            self.kill_node()
            reader.join(5)
        finally:
            with _live_lock:
                _live.discard(self)
            for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    if f is not None:
                        f.close()
                except OSError:
                    pass
        return self.out

    def kill_node(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def run_script(
    script,
    args,
    host,
    *,
    cap: int | None = None,
    total: int = TOTAL,
    wall: float | None = None,
    node: str | None = None,
    launch=None,
    source: str | None = None,
    name: str | None = None,
    journal: Journal | None = None,
    budget: int | None = None,
    resolver=None,
    background: bool = False,
    on_run=None,
) -> Outcome:
    """Run the workflow at `script` with `args`, its agents answered by `host`,
    and return what came of it."""
    if cap is None:
        cap = int(setting("workflow_agents", CAP) or CAP)
    if wall is None:
        wall = 60.0 * float(setting("workflow_minutes", WALL_S / 60))
    run = _Run(
        script,
        args,
        host,
        cap,
        total,
        wall,
        node,
        launch,
        source=source,
        name=name,
        journal=journal,
        budget=budget,
        resolver=resolver,
        background=background,
    )
    if on_run is not None:
        on_run(run)
    return run.run()


@dataclass
class Flow:
    """One installed workflow: its script, the plugin's record and plan (whose
    fence it runs under), and what its meta says of it."""

    name: str
    path: Path
    inst: object
    plan: object
    description: str = ""


def installed(scope: str | None = None) -> dict[str, Flow]:
    """Every workflow of every plugin on here, by its full name."""
    from yvsai import paths
    from yvsai.store.plugins import loaders
    from yvsai.store.plugins import workflows as wf

    scope = paths.current_scope() if scope is None else scope
    out: dict[str, Flow] = {}
    for name, path, inst, plan in loaders.workflow_files(scope):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                meta = wf.read_meta(f.read(wf.META_CHARS)) or {}
        except OSError:
            meta = {}
        desc = meta.get("description")
        desc = " ".join(desc.split())[:200] if isinstance(desc, str) else ""
        out[name] = Flow(name, Path(path), inst, plan, desc)
    return out


def typed(word: str, scope: str | None = None) -> str | None:
    """The workflow a typed `/word` names, or None: the full name, or the one
    workflow whose name after the colon it is."""
    key = str(word or "").strip().lower()
    if not key:
        return None
    flows = installed(scope)
    by_lower = {n.lower(): n for n in flows}
    if key in by_lower:
        return by_lower[key]
    if ":" in key:
        return None
    hits = [n for n in flows if n.lower().split(":", 1)[-1] == key]
    return hits[0] if len(hits) == 1 else None


def typed_args(text: str):
    """What follows a typed workflow's name, as its `args`: JSON where it
    parses as an array, an object or a quoted string and the words as one
    string otherwise."""
    text = str(text or "").strip()
    if not text:
        return None
    if text[0] in '[{"':
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def _under(path: str, roots) -> bool:
    for r in roots:
        r = os.path.realpath(r).rstrip("/") or "/"
        if path == r or path.startswith(r + "/") or r == "/":
            return True
    return False


def fence_problem(node: str, inst, readable=None) -> str:
    """Why Node cannot start inside this plugin's fence, or ""."""
    from yvsai.store.plugins import fence

    if not getattr(inst, "fenced", True) or not fence.can_fence():
        return ""
    if readable is None:
        from yvsai.core import sandbox

        readable = [*sandbox.read_roots(), *sandbox.self_paths()]
    real = os.path.realpath(node)
    if _under(real, readable):
        return ""
    where = os.path.dirname(os.path.dirname(real)) or os.path.dirname(real)
    return (
        f"node is at {real}, which a plugin's fence does not read, so the "
        f"workflow cannot start inside it. /set sandbox_read {where} lets "
        f"the fence read it, or /plugin fence {inst.id} off runs this "
        f"plugin unfenced"
    )


def run_installed(
    full: str, args, host, scope: str | None = None, cwd=None
) -> Outcome:
    """Run the installed workflow `full` under its plugin's fence."""
    flow = installed(scope).get(full)
    if flow is None:
        return Outcome(error=f"no workflow named {full} is on here")
    node = shutil.which("node")
    if not node:
        return Outcome(error=node_problem())
    # By the path the kernel resolves: a version manager's shim is a link
    # from a folder of its own (fnm's under /run/user)
    node = os.path.realpath(node)
    if problem := fence_problem(node, flow.inst):
        return Outcome(error=problem)
    from yvsai.store.plugins import fence

    where = str(cwd or os.getcwd())

    def launch(argv):
        return fence.launch(argv, flow.inst, flow.plan, where)

    return run_script(flow.path, args, host, node=node, launch=launch)


def drive(
    full: str,
    args,
    on_event=None,
    app=None,
    scope: str | None = None,
    budget: int | None = None,
) -> Outcome:
    """Run `full` with its agents as subagents of this tree, and call
    `on_event(kind, text, state)` for each phase, log line and agent ON THE
    CALLER'S THREAD."""
    import queue

    from yvsai.core.workflow_agents import SubagentHost

    events: queue.Queue = queue.Queue()
    host = SubagentHost(full, on_event=lambda *e: events.put(e), app=app)
    box: dict = {}

    def go() -> None:
        from yvsai.core import workflow_runs
        from yvsai.core import workflow_sources as ws

        try:
            src = ws.find(full, scope)
            if src is None:
                box["out"] = run_installed(full, args, host, scope=scope)
                return
            run = workflow_runs.start(
                src,
                args,
                background=False,
                host=host,
                app=app,
                scope=scope,
                budget=budget,
                by="person",
            )
            if isinstance(run, str):
                box["out"] = Outcome(error=run)
            else:
                box["out"] = workflow_runs.outcome(run) or Outcome(
                    error="the workflow gave no answer"
                )
        except Exception as e:  # noqa: BLE001
            box["out"] = Outcome(error=f"{type(e).__name__}: {e}")

    th = threading.Thread(target=go, name="workflow", daemon=True)
    th.start()
    while th.is_alive() or not events.empty():
        try:
            e = events.get(timeout=0.1)
        except queue.Empty:
            continue
        if on_event is not None:
            try:
                on_event(*e)
            except Exception:  # noqa: BLE001
                pass
    return box.get("out") or Outcome(error="the workflow gave no answer")


def result_text(full: str, out: Outcome) -> str:
    """What came of a run, in this program's words, the value after."""
    n = f"{out.agents} agent{'' if out.agents == 1 else 's'}"
    if out.replayed:
        n += f", {out.replayed} more answered from the journal it resumed"
    if out.tokens:
        n += f", {out.tokens:,} tokens"
    if out.over_budget:
        n += "; the budget ran out, so later agents did not start"
    if out.stopped:
        return f"the workflow {full} was stopped ({n} started; each ended)"
    if out.timed_out:
        mins = setting("workflow_minutes", WALL_S / 60)
        return (
            f"the workflow {full} passed its wall of {mins:g} minutes and "
            f"was stopped ({n} started; each ended)"
        )
    if out.error:
        return f"the workflow {full} failed ({n}): {out.error}"
    value = out.value
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, indent=1)
    )
    if len(text) > RESULT_MAX:
        text = (
            text[:RESULT_MAX] + f"\n… cut at {RESULT_MAX} of {len(text)} "
            f"characters"
        )
    return f"the workflow {full} returned ({n}):\n{text}"


def runs() -> list[dict]:
    """Every run this process holds, newest first (`workflow_runs.runs`): id,
    name, kind, state, phase, agents done and running, replayed, tokens,
    budget, started, ended, background, resumed_from."""
    from yvsai.core import workflow_runs

    return workflow_runs.runs()


def stop(run_id: str) -> bool:
    """End a run and every agent it started."""
    from yvsai.core import workflow_runs

    return workflow_runs.stop(run_id)
