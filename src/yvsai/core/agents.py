"""The agent tree: who exists, who may talk to whom, what they leave behind."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yvsai import paths
from yvsai.core import provenance

# Seq 0 → Seq 1 → Seq 2, and Seq 2 is the floor. Depth is the generation, so an
# agent at the floor exists happily and simply cannot spawn.
MAX_DEPTH = 2
MAX_CHILDREN = 0


def _limit(name: str, fallback: int) -> int:
    try:
        from yvsai.store import settings as store

        return max(1, int(store.load_settings().get(name, fallback)))
    except Exception:  # noqa: BLE001
        return fallback


def max_depth() -> int:
    return _limit("max_agent_depth", MAX_DEPTH)


def max_children() -> int:
    """How many children of one agent may work at once; 0 is no limit."""
    try:
        from yvsai.store import settings as store

        return max(0, int(store.load_settings().get("max_agents", 0)))
    except Exception:  # noqa: BLE001
        return MAX_CHILDREN


def root_of(agent_id: str) -> str:
    """The top of the tree this agent is in: the main conversation."""
    seen, cur = set(), agent_id
    while cur and cur not in seen:
        seen.add(cur)
        spec = read_spec(cur)
        if spec is None or not spec.parent:
            return cur
        cur = spec.parent
    return cur


def load_line(root_id: str, hosted: bool) -> str:
    """What the machine has and how much of it the tree is using, for the model
    to judge whether one more agent is worth it."""
    from yvsai.core import metrics

    parts = []
    if cpu := metrics.cpu_load():
        parts.append(f"{cpu[1]} cores at load {cpu[0]:.1f}")
    if ram := metrics.ram_mib():
        parts.append(
            f"{(ram[1] - ram[0]) / 1024:.1f} of {ram[1] / 1024:.0f} GiB RAM free"
        )
    if (gpu := metrics.gpu_free_mib()) is not None:
        parts.append(f"{gpu / 1024:.1f} GiB GPU memory free")
    parts.append(
        "the model is hosted, so agents run side by side"
        if hosted
        else "the model is the local server, so agents' calls take turns"
    )
    n = tree_working(root_id)
    parts.append(f"{n} agent{'' if n == 1 else 's'} working in this tree")
    return "Load: " + "; ".join(parts) + "."


# Short enough to type at a prompt and paste into a message.
_ID_BYTES = 4


def agents_dir() -> Path:
    d = paths.agents_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def agent_dir(agent_id: str) -> Path:
    d = agents_dir() / agent_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def spec_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "spec.json"


def status_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "status.json"


def inbox_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "inbox.json"


def trace_file(agent_id: str) -> Path:
    """A child traces to its own file, not the shared one."""
    return agent_dir(agent_id) / "trace.jsonl"


def _fmt_args(args: Any) -> str:
    """The arguments, short enough to read at a glance."""
    if not isinstance(args, dict) or not args:
        return ""
    bits = []
    for k, v in list(args.items())[:3]:
        text = str(v).replace("\n", " ")
        if len(text) > 60:
            text = text[:57] + "…"
        bits.append(f"{k}={text}")
    return " ".join(bits)


def activity(agent_id: str, limit: int = 10) -> list[str]:
    """The last `limit` tool calls this agent made, oldest first."""
    f = trace_file(agent_id)
    try:
        lines = f.read_text(errors="replace").splitlines()[-400:]
    except OSError:
        return []
    runs: list[dict] = []
    done: dict[str, list[dict]] = {}
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue  # a torn last line while it is still being written
        kind = r.get("kind")
        if kind == "tool_run":
            runs.append(r)
        elif kind == "tool_result":
            done.setdefault(str(r.get("tool")), []).append(r)
    # The nth call of a tool pairs with its nth result.
    seen: dict[str, int] = {}
    paired: list[tuple[dict, dict]] = []
    for r in runs:
        tool = str(r.get("tool", "?"))
        i = seen.get(tool, 0)
        seen[tool] = i + 1
        results = done.get(tool, [])
        paired.append((r, results[i] if i < len(results) else {}))
    out = []
    for r, res in paired[-max(0, int(limit)) :]:
        tool = str(r.get("tool", "?"))
        mark = "✗" if res.get("ok") is False else "·"
        when = time.strftime("%H:%M:%S", time.localtime(r.get("t", 0)))
        arg = _fmt_args(r.get("args"))
        el = f" {res.get('elapsed')}" if res.get("elapsed") else ""
        out.append(f"{when} {mark} {tool}({arg}){el}")
    return out


def tool_calls(agent_id: str) -> int:
    """How many tool calls it has made."""
    try:
        lines = trace_file(agent_id).read_text(errors="replace").splitlines()
    except OSError:
        return 0
    return sum(1 for line in lines if '"tool_run"' in line)


def manifest_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "manifest.json"


def result_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "result.md"


MANIFEST_FIELDS = (
    "summary",
    "artifacts",
    "sources",
    "files_touched",
    "open_questions",
    "suggested_memories",
    "done",
    "blocked",
)


def write_manifest(agent_id: str, manifest: dict[str, Any]) -> None:
    """The runtime floor, written to the AGENT DIR."""
    d = agent_dir(agent_id)
    d.mkdir(parents=True, exist_ok=True)
    _write_json(manifest_file(agent_id), manifest)
    result_file(agent_id).write_text(
        _manifest_markdown(manifest), encoding="utf-8"
    )


def read_manifest(agent_id: str) -> dict[str, Any]:
    return _read_json(manifest_file(agent_id), {})


def _manifest_markdown(m: dict[str, Any]) -> str:
    lines = [f"# {m.get('summary', '') or '(no summary)'}", ""]
    if m.get("blocked"):
        lines += [f"**Blocked:** {m['blocked']}", ""]
    lines.append(f"**Done:** {bool(m.get('done'))}")
    for label, key in (
        ("Artifacts", "artifacts"),
        ("Files touched", "files_touched"),
        ("Sources", "sources"),
        ("Open questions", "open_questions"),
        ("Suggested memories", "suggested_memories"),
    ):
        vals = m.get(key) or []
        if not vals:
            continue
        lines += ["", f"## {label}"]
        for v in vals:
            if isinstance(v, dict):
                p = v.get("path", "")
                desc = v.get("description", "")
                lines.append(f"- {p}{f' — {desc}' if desc else ''}")
            else:
                lines.append(f"- {v}")
    return "\n".join(lines) + "\n"


def writes_file() -> Path:
    """One index of who wrote what, shared by the whole tree."""
    return agents_dir() / "writes.json"


def approvals_file() -> Path:
    return agents_dir() / "approvals.json"


# --------------------------------------------------------------------------
# Cross-session root presence


def roots_file() -> Path:
    """Global, always: not the session-scoped agents_dir()."""
    return paths.agent_roots_file()


def register_root(root_id: str, session_uuid: str, pid: int) -> None:
    """Announce this process's root so another process's picker can find it."""
    f = roots_file()
    with _locked(f):
        rows = _read_json(f, {})
        if not isinstance(rows, dict):
            rows = {}
        row = rows.get(root_id) or {}
        row.update(
            {
                "session_uuid": session_uuid,
                "pid": int(pid),
                "at": time.time(),
            }
        )
        rows[root_id] = row
        _write_json(f, rows)


def set_root_session(root_id: str, session_id) -> None:
    """Record which conversation this root is on now (changes on /new)."""
    f = roots_file()
    with _locked(f):
        rows = _read_json(f, {})
        if not isinstance(rows, dict) or root_id not in rows:
            return
        rows[root_id]["session_id"] = session_id
        rows[root_id]["at"] = time.time()
        _write_json(f, rows)


def live_roots() -> list[dict]:
    """Roots whose process is still running, newest first."""
    f = roots_file()
    out = []
    with _locked(f):
        rows = _read_json(f, {})
        if not isinstance(rows, dict):
            return []
        keep = {}
        for rid, row in rows.items():
            pid = int(row.get("pid", 0) or 0)
            if pid and _pid_alive(pid):
                keep[rid] = row
                out.append({"id": rid, **row})
        if keep != rows:
            _write_json(f, keep)
    out.sort(key=lambda r: r.get("at", 0), reverse=True)
    return out


# The states an agent is done in. "died" is the one nothing writes: it is
# derived, every time, from whether the process is still there.
DEAD_STATES = ("finished", "killed", "failed", "died")


# Where the kernel says what state a process is in. A machine with no procfs
# has no state letter to read, and there the signal is the answer.
_PROC = Path("/proc")


def _pid_alive(pid: int) -> bool:
    """Whether the process is there and has not exited."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False  # no such process
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    if not (_PROC / "self" / "stat").exists():
        return True
    try:
        stat = (_PROC / str(pid) / "stat").read_text()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.rsplit(")", 1)[-1].split()[:1] != ["Z"]


# --------------------------------------------------------------------------
# Reading and writing


@contextmanager
def _locked(path: Path):
    """Hold an exclusive lock for the length of a read-modify-write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    """Atomic: a crash mid-write must not truncate a mailbox."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    tmp.replace(path)


@dataclass
class Spec:
    """What an agent was asked to be."""

    id: str
    goal: str
    # What a user calls it.
    name: str = ""
    parent: str | None = None
    depth: int = 0
    context: str = ""
    tools: list[str] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    mcp: list[str] = field(default_factory=list)
    scope: str = ""
    artifact: str = ""
    origin: str = ""
    prompt_mode: str = "minimal"  # or "full": chosen per spawn
    # What this agent may do at the door: "write" or "read".
    access: str = "write"
    # Who it is, as its brief will say: the persona line, never the door.
    role: str = ""
    # The rest of the brief, each in its starter's words: how it knows it
    # is finished, what to do and not to do, and the shape of what it hands
    # back.
    done_when: str = ""
    agent_type: str = ""
    do: str = ""
    dont: str = ""
    report: str = ""
    screen: bool = False
    # Inherited at spawn, not read from the child's own settings
    yolo: bool = False
    # The parent's fence as it stood at spawn (`fence_now`): the five
    # `sandbox*` values.
    fence: dict = field(default_factory=dict)
    # Whose child this is, as a process. A child outlives nothing: its
    # whole purpose is reporting to a parent.
    parent_pid: int = 0
    created: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def new_id() -> str:
    return secrets.token_hex(_ID_BYTES)


def may_spawn(depth: int) -> bool:
    """Whether an agent at this depth may have children at all."""
    return depth < max_depth()


def save_spec(spec: Spec) -> None:
    _write_json(spec_file(spec.id), spec.to_dict())


def fence_now() -> dict[str, str]:
    """This process's fence as it is in force now, under the names of the
    settings it is made from."""
    from yvsai.core import sandbox

    return {
        "sandbox": str(sandbox.mode),
        "sandbox_write": str(sandbox.extra_roots or ""),
        "sandbox_read": str(sandbox.extra_reads or ""),
        "sandbox_delegation": str(sandbox.delegation),
        "sandbox_hide": str(sandbox.hide or ""),
    }


def create(
    goal: str,
    parent: str | None = None,
    depth: int = 0,
    **kw: Any,
) -> Spec:
    """Register an agent and lay out its directory."""
    if depth > max_depth():
        raise ValueError(
            f"depth {depth} is past the floor of {max_depth()}: "
            f"Seq 0 spawns Seq 1 spawns Seq 2, and Seq 2 spawns nothing"
        )
    if "origin" not in kw:
        from yvsai.core import roster

        mine = roster.mine()
        up = read_spec(parent) if parent else None
        kw["origin"] = (mine.name if mine else "") or (up.origin if up else "")
    # The spawner's own fence, unless the caller named one: every spawn
    # comes through here, so none can forget it.
    kw.setdefault("fence", fence_now())
    spec = Spec(
        id=new_id(),
        goal=goal,
        parent=parent,
        depth=depth,
        created=time.time(),
        **kw,
    )
    _write_json(spec_file(spec.id), spec.to_dict())
    write_status(spec.id, state="new", turns=0)
    return spec


def write_spec(spec: Spec) -> None:
    _write_json(spec_file(spec.id), spec.to_dict())


_NOISE = {
    "the",
    "a",
    "an",
    "of",
    "for",
    "and",
    "to",
    "in",
    "on",
    "do",
    "make",
    "with",
    "this",
    "that",
    "all",
    "entire",
    "full",
    "please",
    "then",
}


def derive_name(goal: str, taken: set[str], given: bool = False) -> str:
    import re

    if given:
        base = re.sub(r"[^a-z0-9]+", "-", str(goal).lower()).strip("-")[:24]
        base = base.strip("-") or "agent"
    else:
        words = [
            w
            for w in re.findall(r"[a-z0-9]+", str(goal).lower())
            if w not in _NOISE and len(w) > 1
        ]
        base = "-".join(words[:3])[:24].strip("-") or "agent"
    if base not in taken:
        return base
    for n in range(2, 100):
        candidate = f"{base}-{n}"[:24]
        if candidate not in taken:
            return candidate
    return f"{base}-{new_id()[:4]}"[:24]


def resolve(who: str, among: list) -> str:
    """An id or a name, to an id."""
    who = str(who or "").strip()
    for spec in among:
        if spec.id == who:
            return spec.id
    for spec in among:
        if spec.name and spec.name.lower() == who.lower():
            return spec.id
    return who


def read_spec(agent_id: str) -> Spec | None:
    d = _read_json(spec_file(agent_id), None)
    if not isinstance(d, dict) or "id" not in d:
        return None
    known = {f for f in Spec.__dataclass_fields__}
    if "access" not in d and d.get("role") in ("read", "write"):
        d = {**d, "access": d["role"], "role": ""}
    return Spec(**{k: v for k, v in d.items() if k in known})


def reads_only(spec: Any) -> bool:
    """Whether this agent may only read: the one spelling of the question the
    brief, the registry and the spawn floor ask."""
    return getattr(spec, "access", "write") == "read"


def roster() -> list[Spec]:
    """Every agent that has ever been laid out, newest last."""
    out = []
    for d in sorted(agents_dir().iterdir()) if agents_dir().is_dir() else []:
        if not d.is_dir():
            continue
        if (s := read_spec(d.name)) is not None:
            out.append(s)
    return sorted(out, key=lambda s: s.created)


def clip(text: str, limit: int = 100) -> str:
    """Cut at a space, not mid-word."""
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    head = s[:limit].rsplit(" ", 1)[0]
    return (head or s[:limit]).rstrip(",;:") + "…"


# How much of a sibling's goal is a summary.
GOAL_SUMMARY = 70


def siblings_of(agent_id: str) -> list[Spec]:
    """The other agents this one's parent started, that can still be reached."""
    me = read_spec(agent_id)
    if me is None or not me.parent:
        return []
    return [
        s
        for s in children_of(me.parent)
        if s.id != agent_id and is_running(s.id)
    ]


def roster_note(agent_id: str) -> str:
    """Who else is working under the same parent, and roughly on what."""
    others = siblings_of(agent_id)
    if not others:
        return ""
    lines = [
        f"  {s.name or s.id} ({s.id}) — {clip(s.goal, GOAL_SUMMARY)}"
        for s in others
    ]
    return (
        "WORKING ALONGSIDE YOU, started by the same agent:\n"
        + "\n".join(lines)
        + "\nYour report goes to the agent that started you, never to "
        "them. Reach one with subagent_message only when your work "
        "overlaps theirs — a file you are both changing, a finding they "
        "need — and say what you just did (did=...); not to narrate "
        "progress. What they send you comes marked as coming from an "
        "agent, not from the user."
    )


def announce_spawn(spec: Spec) -> None:
    """Tell the agents already working that a new one has joined them."""
    if spec is None or not spec.parent:
        return
    for other in children_of(spec.parent):
        if other.id == spec.id or not is_running(other.id):
            continue
        queue_notice(
            other.id,
            provenance.harness(
                f"a new agent is working alongside you: "
                f"{spec.name or spec.id} ({spec.id}) — "
                f"{clip(spec.goal, GOAL_SUMMARY)}. Reach it with "
                f"subagent_message only if your work overlaps — a file you "
                f"both touch, a finding it needs — and say what you just "
                f"did; otherwise carry on."
            ),
        )


def children_of(agent_id: str) -> list[Spec]:
    return [s for s in roster() if s.parent == agent_id]


# --------------------------------------------------------------------------
# Who am I

# The agent this process *is*.
_self: Spec | None = None


def set_self(spec: Spec | None) -> None:
    global _self
    _self = spec


def me() -> Spec | None:
    return _self


SPEND_FILE = "spend.json"
_TREE_EVERY = 1.0


@dataclass
class TreeSpend:
    paid: float = 0.0
    paid_estimated: bool = False
    worth: float = 0.0
    worth_estimated: bool = False


_tree: tuple[float, TreeSpend] | None = None


def add_spend(paid: float, worth: float, estimated: bool = False) -> None:
    """Add one request's cost to this child's file."""
    import json

    if not is_child() or not (paid or worth):
        return
    try:
        f = agent_dir(_self.id) / SPEND_FILE
        try:
            d = json.loads(f.read_text())
            d = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            d = {}
        d["paid"] = float(d.get("paid") or 0.0) + float(paid or 0.0)
        d["worth"] = float(d.get("worth") or 0.0) + float(worth or 0.0)
        if estimated and paid:
            d["paid_estimated"] = True
        if estimated and worth:
            d["worth_estimated"] = True
        tmp = f.with_name(f"{SPEND_FILE}.{os.getpid()}")
        tmp.write_text(json.dumps(d))
        os.replace(tmp, f)
    except (OSError, TypeError, ValueError):
        pass


def tree_spend(fresh: bool = False) -> TreeSpend:
    """Every agent's recorded spend under this session, summed."""
    import json
    import time as _time

    global _tree
    now = _time.monotonic()
    if not fresh and _tree is not None and now - _tree[0] < _TREE_EVERY:
        return _tree[1]
    out = TreeSpend()
    try:
        files = list(paths.agents_dir().glob(f"*/{SPEND_FILE}"))
    except (OSError, RuntimeError):
        files = []
    for f in files:
        try:
            d = json.loads(f.read_text())
            paid = float(d.get("paid") or 0.0)
            worth = float(d.get("worth") or 0.0)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        out.paid += max(0.0, paid)
        out.worth += max(0.0, worth)
        out.paid_estimated |= bool(d.get("paid_estimated"))
        out.worth_estimated |= bool(d.get("worth_estimated"))
    _tree = (now, out)
    return out


def forget_tree_spend() -> None:
    global _tree
    _tree = None


def is_child() -> bool:
    """Is this process somebody's subagent?"""
    return _self is not None and getattr(_self, "depth", 0) > 0


def log_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "child.log"


def launch(spec: Spec, relaunch: bool = False):
    """Start a child in its own process."""
    import subprocess

    log = log_file(spec.id)
    # Its scope if it has one, so a relative write lands where the task is
    # rather than wherever the parent happened to be launched from.
    cwd = None
    if spec.scope and os.path.isdir(os.path.expanduser(spec.scope)):
        cwd = os.path.expanduser(spec.scope)
    if relaunch:
        was = str(read_status(spec.id).get("cwd") or "")
        if was and os.path.isdir(was):
            cwd = was
    here = cwd or os.getcwd()
    # Whether its terminal asks before a folder's own files are read in,
    # which the child judges for its own folder (`trust.inherit`).
    from yvsai.core import trust

    with open(log, "ab" if relaunch else "wb") as fh:
        proc = subprocess.Popen(
            [*paths.self_argv(), "--child", spec.id],
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            cwd=cwd,
            env=trust.launch_env(),
            start_new_session=True,
        )
    # The parent closes its copy: the child holds its own descriptor and
    # keeps writing.
    if relaunch:
        write_status(
            spec.id, state="starting", pid=proc.pid, saved=False, woken=True
        )
    else:
        write_status(
            spec.id,
            state="starting",
            pid=proc.pid,
            turns=0,
            woken=False,
            cwd=here,
        )
    return proc


def claim(agent_id: str, pid: int) -> None:
    d = _read_json(spec_file(agent_id), None)
    if isinstance(d, dict):
        d["parent_pid"] = int(pid)
        _write_json(spec_file(agent_id), d)


def parent_alive(spec) -> bool:
    """Whether the process that started this agent is still there."""
    parent = read_spec(spec.parent) if getattr(spec, "parent", "") else None
    if parent is not None and parent.depth > 0 and parent.id != spec.id:
        st = read_status(parent.id)
        if st.get("state") in DEAD_STATES:
            return False
        if asleep(st):
            return parent_alive(parent)
        return True
    pid = getattr(spec, "parent_pid", 0)
    if not pid:
        return True
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, ValueError):
        return False
    except PermissionError:
        return True  # alive, owned by someone else


def descendants(agent_id: str) -> list[Spec]:
    out, seen, todo = [], {agent_id}, [agent_id]
    while todo:
        for s in children_of(todo.pop(0)):
            if s.id not in seen:
                seen.add(s.id)
                out.append(s)
                todo.append(s.id)
    return out


def kill_children(parent_id: str) -> int:
    """Stop every live agent below this one."""
    n = 0
    for spec in descendants(parent_id):
        if read_status(spec.id).get("state") in DEAD_STATES:
            continue
        _kill_one(spec.id)
        n += 1
    from yvsai.core import worktree

    worktree.sweep(parent_id, wait=KILL_WAIT)
    return n


# How long an end of the tree gives the processes it signalled to go before
# their worktrees are judged
KILL_WAIT = 2.0


def forget(agent_id: str) -> None:
    """Remove a finished agent's directory."""
    import shutil

    try:
        shutil.rmtree(agent_dir(agent_id))
    except OSError:
        pass


def kill(agent_id: str) -> bool:
    """Stop an agent and every live agent below it."""
    signalled = _kill_one(agent_id)
    kill_children(agent_id)
    from yvsai.core import worktree

    worktree.release(agent_id, wait=KILL_WAIT)
    return signalled


def _kill_one(agent_id: str) -> bool:
    """Stop one agent, under its wake gate."""
    with _locked(wake_gate(agent_id)):
        return _kill_locked(agent_id)


def _kill_locked(agent_id: str) -> bool:
    import signal

    from yvsai.tools.permissions import UNANSWERED

    st = read_status(agent_id)
    write_status(agent_id, state="killed")
    # Its questions go with it. Left pending, the watcher stays alive on
    # them and eventually draws a modal for an agent that no longer exists.
    for req in pending_approvals():
        if req.get("agent") == agent_id:
            answer_approval(req["id"], UNANSWERED)
    pid = st.get("pid")
    if not isinstance(pid, int):
        return False
    # Only a process that IS this agent.
    if not _is_this_agent(pid, agent_id):
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _is_this_agent(pid: int, agent_id: str) -> bool:
    """Whether the process at `pid` was launched as this agent."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    argv = [a for a in raw.decode(errors="replace").split("\0") if a]
    return "--child" in argv and agent_id in argv


def relation(sender_id: str, target_id: str) -> str:
    """How the target stands to the sender: "parent", "child", "sibling" or ""
    for none of those."""
    if sender_id == target_id:
        return ""
    sender = read_spec(sender_id)
    target = read_spec(target_id)
    if sender is None or target is None:
        return ""
    if sender.parent == target_id:
        return "parent"
    if target.parent == sender_id:
        return "child"
    if sender.parent and sender.parent == target.parent:
        return "sibling"
    return ""


def may_message(sender_id: str, target_id: str) -> bool:
    """Only along the edge you own: your own parent, or your own child."""
    return relation(sender_id, target_id) in ("parent", "child")


def _post(to_id: str, msg: dict) -> dict:
    box = inbox_file(to_id)
    with _locked(box):
        rows = _read_json(box, [])
        if not isinstance(rows, list):
            rows = []
        rows.append(msg)
        _write_json(box, rows)
    _wake(to_id)
    return msg


def ask_finish(agent_id: str) -> None:
    """Tell an agent its work is over."""
    for spec in [read_spec(agent_id), *descendants(agent_id)]:
        if spec is None:
            continue
        with _locked(wake_gate(spec.id)):
            st = read_status(spec.id)
            if spec.id != agent_id and st.get("state") in DEAD_STATES:
                continue
            if asleep(st):
                write_status(
                    spec.id, state="finished", saved=False, finish=True
                )
            else:
                write_status(spec.id, finish=True)


_PARENT_SPOKE: set[str] = set()


def heard(agent_id: str, rows: list[dict]) -> None:
    """Note the rows a turn is given; a row from the agent's own parent lets it
    finish itself this turn, and loads the tool that does."""
    spec = read_spec(agent_id)
    if spec is None or not spec.parent:
        return
    if not any(str(r.get("from", "")) == spec.parent for r in rows):
        return
    _PARENT_SPOKE.add(agent_id)
    try:
        from yvsai.tools.registry import registry

        registry.unpark(["agent_finish"])
    except Exception:  # noqa: BLE001
        pass


def parent_spoke(agent_id: str) -> bool:
    return agent_id in _PARENT_SPOKE


def forget_parent(agent_id: str) -> None:
    """The turn has reported: what its parent said was for that turn."""
    _PARENT_SPOKE.discard(agent_id)


def wake_gate(agent_id: str) -> Path:
    """The lock a sender's wake check and the agent's last look at its inbox
    both hold. flock, so a holder that dies leaves no lock behind."""
    return agent_dir(agent_id) / "wake"


_RESERVED: set[str] = set()
_RESERVED_LOCK = threading.Lock()


def reserve(sender_id: str) -> None:
    with _RESERVED_LOCK:
        _RESERVED.add(str(sender_id))


def unreserve(sender_id: str) -> None:
    with _RESERVED_LOCK:
        _RESERVED.discard(str(sender_id))


def reserved(sender_id: str) -> bool:
    with _RESERVED_LOCK:
        return str(sender_id) in _RESERVED


def _for_drain(row) -> bool:
    """A row the ordinary drain may take: valid, and not a reserved sender's."""
    return _valid_message(row) and not reserved(str(row.get("from", "")))


def has_message(agent_id: str) -> bool:
    """A message in the inbox."""
    rows = _read_json(inbox_file(agent_id), [])
    return isinstance(rows, list) and any(_for_drain(r) for r in rows)


def _wake(to_id: str) -> None:
    """A message to an agent that is waiting starts it again."""
    spec = read_spec(to_id)
    if spec is None or spec.depth == 0:
        return
    with _locked(wake_gate(to_id)):
        st = read_status(to_id)
        if not waiting(st) or st.get("finish") or not has_message(to_id):
            return
        if not asleep(st):
            write_status(to_id, state="starting")
            return
        # pid 0 until the relaunch writes its own: the old one is dead,
        # and read against it the agent would be "died" for that
        # moment.
        write_status(to_id, state="starting", saved=False, pid=0)
        try:
            launch(spec, relaunch=True)
        except Exception:  # noqa: BLE001
            # The message stays in the box, and the next one tries
            # again.
            write_status(to_id, state="waiting", saved=True)


def send(
    from_id: str, to_id: str, text: str, meta: dict | None = None
) -> dict:
    """Put a message in an agent's inbox."""
    if not may_message(from_id, to_id):
        raise PermissionError(
            f"{from_id} may not message {to_id}: an agent may address its "
            f"own parent or its own child, and nothing else"
        )
    msg: dict = {"from": from_id, "text": str(text), "at": time.time()}
    if meta:
        msg["meta"] = dict(meta)
    return _post(to_id, msg)


def send_any(
    from_id: str,
    to_id: str,
    text: str,
    kind: str = "agent",
    did: str = "",
    meta: dict | None = None,
) -> dict:
    """Put a message in a parent's, a child's or a sibling's inbox."""
    if from_id == to_id:
        raise PermissionError("an agent may not message itself")
    if read_spec(from_id) is None:
        raise PermissionError(f"no agent named {from_id!r}")
    if read_spec(to_id) is None:
        raise PermissionError(f"no agent named {to_id!r}")
    rel = relation(from_id, to_id)
    if not rel:
        raise PermissionError(
            f"{to_id} is not your parent, your child or a sibling. A "
            f"message that skips a generation has a sender the receiver "
            f"cannot hold responsible: report to your parent, and it "
            f"decides what travels further."
        )
    if rel == "sibling" and not str(did or "").strip():
        raise PermissionError(
            f"{to_id} is a sibling — say what you just did (did=...). It "
            f"shares no conversation with you and cannot weigh a request "
            f"with no account of what led to it."
        )
    if not is_running(to_id):
        raise PermissionError(
            f"{to_id} is not running — a message to it would never be "
            f"delivered. subagent_who lists who is addressable."
        )
    msg: dict = {
        "from": from_id,
        "text": str(text),
        "at": time.time(),
        "kind": "user" if str(kind).lower() == "user" else "agent",
    }
    if str(did or "").strip():
        msg["did"] = str(did).strip()
    if meta:
        msg["meta"] = dict(meta)
    return _post(to_id, msg)


def is_running(agent_id: str) -> bool:
    """Whether a message to this agent would actually be delivered."""
    spec = read_spec(agent_id)
    if spec is None:
        return False
    if spec.depth == 0:
        return True  # the main conversation is always running
    state = read_status(agent_id).get("state", "")
    # "new" and "unknown" are not dead, but they are not running either.
    return state not in DEAD_STATES + ("new", "unknown")


def _valid_message(row: Any) -> bool:
    return (
        isinstance(row, dict)
        and isinstance(row.get("from"), str)
        and isinstance(row.get("text"), str)
    )


def has_mail(agent_id: str) -> bool:
    """Whether anything is waiting, without taking it."""
    rows = _read_json(inbox_file(agent_id), [])
    if isinstance(rows, list) and any(_for_drain(r) for r in rows):
        return True
    notes = _read_json(notices_file(), {})
    return bool(isinstance(notes, dict) and notes.get(agent_id))


def unread_from(reader_id: str, sender_id: str) -> int:
    """How many of this reader's waiting messages came from that sender."""
    rows = _read_json(inbox_file(reader_id), [])
    if not isinstance(rows, list):
        return 0
    return sum(
        1
        for r in rows
        if _valid_message(r) and str(r.get("from", "")) == str(sender_id)
    )


# How many delivered messages an agent keeps.
INBOX_HISTORY_CAP = 200


def history_file(agent_id: str) -> Path:
    return agent_dir(agent_id) / "inbox_history.json"


def take_inbox(agent_id: str) -> list[dict]:
    """Everything waiting, in order."""
    box = inbox_file(agent_id)
    with _locked(box):
        rows = _read_json(box, [])
        if not isinstance(rows, list):
            rows = []
        good = [r for r in rows if _for_drain(r)]
        # A reserved sender's rows stay for the reader that waits on
        # them.
        left = [r for r in rows if _valid_message(r) and not _for_drain(r)]
        if rows and len(left) != len(rows):
            _write_json(box, left)
    if good:
        _archive(agent_id, good)
    return good


def take_from(reader_id: str, sender_ids) -> list[dict]:
    """The waiting messages from these senders only."""
    want = {str(sid) for sid in sender_ids}
    box = inbox_file(reader_id)
    taken: list[dict] = []
    with _locked(box):
        rows = _read_json(box, [])
        if not isinstance(rows, list):
            rows = []
        keep: list[dict] = []
        for r in rows:
            if _valid_message(r) and str(r.get("from", "")) in want:
                taken.append(r)
            else:
                keep.append(r)
        if taken:
            _write_json(box, keep)
    if taken:
        _archive(reader_id, taken)
    return taken


def envelope(row: dict) -> str:
    from_id = str(row.get("from", ""))
    spec = read_spec(from_id)
    who = (
        f"agent {spec.name} ({from_id})"
        if spec is not None and spec.name
        else f"agent {from_id}"
    )
    if row.get("kind") == "user":
        return provenance.user_approved_message(str(row.get("text", "")), who)
    meta = row.get("meta") or {}
    if meta:
        try:
            from yvsai.core import plugin_hooks

            plugin_hooks.subagent_stop(row)
        except Exception:  # noqa: BLE001
            pass
    if str(meta.get("status", "")) == "failed":
        try:
            _tell_failed(from_id, _failed_cause(from_id))
        except Exception:  # noqa: BLE001
            pass
    return provenance.agent_message(
        str(row.get("text", "")),
        who,
        did=str(row.get("did", "") or ""),
        status=str(meta.get("status", "") or ""),
        calls=meta.get("calls"),
        elapsed=str(meta.get("elapsed", "") or ""),
        files=meta.get("files"),
        then=str(meta.get("then", "") or ""),
        worktree=str(meta.get("worktree", "") or ""),
        pages=meta.get("pages"),
    )


def ready_note(rows: list[dict]) -> str:
    """One note for the reports in `rows` whose agent waits for more."""
    names, held = [], False
    for row in rows:
        if str((row.get("meta") or {}).get("then", "")) != "waiting":
            continue
        sid = str(row.get("from", ""))
        spec = read_spec(sid) if sid else None
        name = (spec.name if spec is not None and spec.name else "") or sid
        # One holding a screen or an MCP server waits in its process,
        # so there finishing it frees something.
        held = held or bool(
            spec is not None and (spec.screen or list(spec.mcp or []))
        )
        if name and name not in names:
            names.append(name)
    if not names:
        return ""
    who = ", ".join(f"'{n}'" for n in names)
    cost = (
        "one holding a screen or an MCP server keeps its process until "
        "it is finished"
        if held
        else "a waiting agent runs no process, so leaving one costs nothing"
    )
    try:
        from yvsai.tools.registry import registry

        registry.unpark(["subagent_finish"])
    except Exception:  # noqa: BLE001
        pass
    return provenance.harness(
        f"{who} reported and "
        f"{'is waiting' if len(names) == 1 else 'are waiting, each'} with "
        f"what it read still loaded; {cost}. For the next task in the "
        f"same area, give it to that agent with subagent_message; when "
        f"what it read no longer helps, end it with subagent_finish and "
        f"spawn a fresh one for the new work. A finish is not a kill: it "
        f"ends the agent as finished, what it wrote stays, and a waiting "
        f"one needs no wake for it."
    )


def _archive(agent_id: str, rows: list[dict]) -> None:
    """Add delivered messages to the record."""
    now = time.time()
    f = history_file(agent_id)
    try:
        with _locked(f):
            kept = _read_json(f, [])
            if not isinstance(kept, list):
                kept = []
            kept.extend(
                {
                    "from": str(r.get("from", "")),
                    "text": str(r.get("text", "")),
                    "at": float(r.get("at", 0.0)),
                    "kind": str(r.get("kind", "agent")),
                    "read_at": now,
                }
                for r in rows
            )
            _write_json(f, kept[-INBOX_HISTORY_CAP:])
    except OSError:
        pass


def inbox_history(agent_id: str) -> list[dict]:
    """What this agent has been sent: read first, then what is still waiting."""
    kept = _read_json(history_file(agent_id), [])
    out = [dict(r) for r in kept if isinstance(r, dict)]
    pending = _read_json(inbox_file(agent_id), [])
    if isinstance(pending, list):
        out.extend(
            {
                "from": str(r.get("from", "")),
                "text": str(r.get("text", "")),
                "at": float(r.get("at", 0.0)),
                "kind": str(r.get("kind", "agent")),
                "read_at": None,
            }
            for r in pending
            if _valid_message(r)
        )
    return out[-INBOX_HISTORY_CAP:]


# --------------------------------------------------------------------------
# Status


def write_status(agent_id: str, **fields: Any) -> None:
    f = status_file(agent_id)
    with _locked(f):
        cur = _read_json(f, {})
        if not isinstance(cur, dict):
            cur = {}
        cur.update(fields)
        cur["at"] = time.time()
        _write_json(f, cur)


def read_status(agent_id: str) -> dict:
    """The status on disk, corrected by whether the process still exists."""
    d = _read_json(status_file(agent_id), {})
    if not isinstance(d, dict) or not d:
        return {"state": "unknown"}
    d.setdefault("state", "unknown")
    pid = int(d.get("pid") or 0)
    lives = d["state"] not in DEAD_STATES + ("new", "unknown")
    if lives and not asleep(d) and pid and not _pid_alive(pid):
        d["state"] = "died"
        d.setdefault("error", "the process is gone and no exit was recorded")
        _tell_failed(agent_id, "died")
    return d


def announce_deaths(parent_id: str, notice) -> list[Spec]:
    """Persist and tell each child of `parent_id` that died, ONCE."""
    told: list[Spec] = []
    for spec in children_of(parent_id):
        if reserved(spec.id):
            # A workflow's agent: its death is the workflow's to
            # see.
            continue
        f = status_file(spec.id)
        with _locked(f):
            raw = _read_json(f, {})
            if not isinstance(raw, dict) or raw.get("state") == "died":
                continue
            st = read_status(spec.id)
            if st.get("state") != "died":
                continue
            raw["state"] = "died"
            raw.setdefault("error", st.get("error"))
            raw["at"] = time.time()
            _write_json(f, raw)
        told.append(spec)
        try:
            queue_notice(parent_id, notice(spec))
        except Exception:  # noqa: BLE001
            pass
    return told


# The agents this process has reported as failed (`_tell_failed`)
_told_failed: set[str] = set()
_told_lock = threading.Lock()

# The child's own fixed sentence for a woken agent with no state to carry on
# from (`child._lost_on_wake`).
_WAKE_LOST = "saved state unreadable on wake"


def _tell_failed(agent_id: str, cause: str) -> None:
    """Once per agent per process."""
    with _told_lock:
        if agent_id in _told_failed:
            return
        _told_failed.add(agent_id)
    try:
        from yvsai.core import telemetry

        telemetry.failure("agent:failed", cause=cause)
    except Exception:  # noqa: BLE001
        pass


def _failed_cause(agent_id: str) -> str:
    """Why a report came back `failed`, off the status the runtime wrote and
    never the words."""
    st = read_status(agent_id)
    state = st.get("state")
    if state == "died":
        return "died"
    if state == "failed":
        return "wake" if st.get("error") == _WAKE_LOST else "crashed"
    return "empty"


def waiting(st: dict) -> bool:
    """Reported, and waiting to be given more: saved to disk, or holding a
    screen or an MCP server in its process."""
    return st.get("state") == "waiting"


def asleep(st: dict) -> bool:
    """Waiting with its state saved and no process: a message relaunches it."""
    return waiting(st) and bool(st.get("saved"))


def working(st: dict) -> bool:
    """Alive and not waiting: what a limit, the wait and the bar count."""
    return st.get("state") not in DEAD_STATES and not waiting(st)


def tree_working(root_id: str) -> int:
    """Agents working anywhere under root_id, through saved ones too."""
    n, seen, todo = 0, set(), [root_id]
    while todo:
        for s in children_of(todo.pop()):
            if s.id in seen:
                continue
            seen.add(s.id)
            st = read_status(s.id)
            if st.get("state") in DEAD_STATES:
                continue
            n += working(st)
            todo.append(s.id)
    return n


# --------------------------------------------------------------------------
# Write conflicts


def _norm(path: str) -> str:
    """`/tmp/./x.py` and `/tmp/x.py` are one file, and a conflict check that
    cannot see that is a conflict check that misses."""
    return os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))


def note_write(agent_id: str, path: str) -> str | None:
    """Record a write."""
    key = _norm(path)
    f = writes_file()
    with _locked(f):
        rows = _read_json(f, {})
        if not isinstance(rows, dict):
            rows = {}
        prior = rows.get(key)
        rows[key] = {"agent": agent_id, "at": time.time()}
        _write_json(f, rows)
    _notify_readers(agent_id, key)
    if not isinstance(prior, dict) or prior.get("agent") in (None, agent_id):
        return None
    when = time.strftime("%H:%M:%S", time.localtime(prior.get("at", 0)))
    return provenance.harness(
        f"another agent, {prior['agent']}, wrote {key} at {when}. Yours is "
        f"now current — check you have not undone its work."
    )


# --------------------------------------------------------------------------
# Read→edit awareness across the tree

# One reader's pending notices, capped: a night of edits to a file it never
# re-reads should not grow a list nobody bounded.
NOTICE_CAP = 20


def reads_file() -> Path:
    return agents_dir() / "reads.json"


def notices_file() -> Path:
    return agents_dir() / "notices.json"


def note_read(agent_id: str, path: str) -> None:
    """Stamp that this agent has read this file, for the conflict check."""
    key = _norm(path)
    with _locked(reads_file()):
        rows = _read_json(reads_file(), {})
        if not isinstance(rows, dict):
            rows = {}
        readers = rows.get(key)
        if not isinstance(readers, dict):
            readers = {}
        readers[agent_id] = time.time()
        rows[key] = readers
        _write_json(reads_file(), rows)


def note_reads_under(agent_id: str, paths, scope_root: str) -> None:
    """Stamp reads, but only of files under the project cwd."""
    root = _norm(scope_root)
    for p in paths:
        k = _norm(p)
        if k == root or k.startswith(root.rstrip("/") + "/"):
            note_read(agent_id, k)


def _notify_readers(writer_id: str, key: str) -> None:
    """Queue a stale-copy notice to every other agent that read `key`."""
    with _locked(reads_file()):
        rows = _read_json(reads_file(), {})
        if not isinstance(rows, dict):
            return
        readers = rows.get(key)
        if not isinstance(readers, dict):
            return
        others = [a for a in readers if a != writer_id]
        if not others:
            return
        for a in others:
            readers.pop(a, None)
        if readers:
            rows[key] = readers
        else:
            rows.pop(key, None)
        _write_json(reads_file(), rows)
    when = time.strftime("%H:%M:%S", time.localtime())
    for a in others:
        queue_notice(a, _conflict_notice(writer_id, a, key, when))


def _conflict_notice(
    writer_id: str, reader_id: str, key: str, when: str
) -> str:
    """The wording."""
    reader = read_spec(reader_id)
    if reader is not None and reader.parent == writer_id:
        return provenance.harness(
            f"the parent wrote to {key} at {when}, after you read it — "
            f"re-read before building on your copy."
        )
    w = read_spec(writer_id)
    name = (w.name or writer_id) if w is not None else writer_id
    seq = w.depth if w is not None else "?"
    return provenance.harness(
        f"sibling agent {name} (seq {seq}) wrote to {key} at {when}, after "
        f"you read it — your copy may be stale. Read it again before relying "
        f"on it; otherwise ignore this."
    )


def queue_notice(agent_id: str, text: str) -> None:
    with _locked(notices_file()):
        rows = _read_json(notices_file(), {})
        if not isinstance(rows, dict):
            rows = {}
        lst = list(rows.get(agent_id) or [])
        if text not in lst:  # coalesce identical wording
            lst.append(text)
        rows[agent_id] = lst[-NOTICE_CAP:]
        _write_json(notices_file(), rows)


def take_notices(agent_id: str) -> list[str]:
    """Drain this agent's pending read→edit notices."""
    with _locked(notices_file()):
        rows = _read_json(notices_file(), {})
        if not isinstance(rows, dict):
            return []
        out = rows.pop(agent_id, [])
        _write_json(notices_file(), rows)
    return [t for t in (out or []) if isinstance(t, str)]


def ask_approval(agent_id: str, tool: str, target: str) -> dict:
    """File a request and return it."""
    req = {
        "id": new_id(),
        "agent": agent_id,
        "tool": tool,
        "target": str(target),
        "asked": time.time(),
        "answer": None,
    }
    f = approvals_file()
    with _locked(f):
        rows = _read_json(f, [])
        if not isinstance(rows, list):
            rows = []
        rows.append(req)
        _write_json(f, rows)
    return req


def pending_approvals() -> list[dict]:
    rows = _read_json(approvals_file(), [])
    if not isinstance(rows, list):
        return []
    return [
        r
        for r in rows
        if isinstance(r, dict) and r.get("answer") is None and "id" in r
    ]


def answer_approval(req_id: str, choice: str) -> None:
    f = approvals_file()
    with _locked(f):
        rows = _read_json(f, [])
        if not isinstance(rows, list):
            rows = []
        for r in rows:
            if isinstance(r, dict) and r.get("id") == req_id:
                r["answer"] = choice
                r["answered"] = time.time()
        _write_json(f, rows)


def wait_for_answer(
    req_id: str, timeout: float = 300.0, poll: float = 0.25
) -> str:
    """Block until the parent decides, or give up and say nobody did."""
    from yvsai.tools.permissions import UNANSWERED

    deadline = time.time() + timeout
    while True:
        got = approval_answer(req_id)
        if got != UNANSWERED:
            return got
        if time.time() >= deadline:
            return UNANSWERED
        time.sleep(poll)


def approval_hook_for(agent_id: str, tool: str = "bash"):
    """A child's approval_hook, shaped like every other one."""

    def ask(command: str, description: str = "", timeout: float = 300.0):
        req = ask_approval(agent_id, tool, command)
        write_status(agent_id, state="waiting", tool=str(description or ""))
        got = wait_for_answer(req["id"], timeout=timeout)
        write_status(agent_id, state="working")
        return got

    return ask


def watch_approvals(ask, stop, poll: float = 0.3) -> None:
    """Answer children's requests with `ask`, until `stop` is set."""
    from yvsai.tools.permissions import UNANSWERED

    while not stop.is_set():
        for req in pending_approvals():
            try:
                choice = ask(req)
            except Exception:  # noqa: BLE001
                choice = UNANSWERED
            answer_approval(req["id"], choice or UNANSWERED)
        stop.wait(poll)


def approval_answer(req_id: str) -> str:
    """The decision, or UNANSWERED while nobody has made one."""
    from yvsai.tools.permissions import UNANSWERED

    rows = _read_json(approvals_file(), [])
    if not isinstance(rows, list):
        return UNANSWERED
    for r in rows:
        if isinstance(r, dict) and r.get("id") == req_id:
            got = r.get("answer")
            return got if isinstance(got, str) else UNANSWERED
    return UNANSWERED
