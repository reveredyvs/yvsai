"""What the agent board reads: this session's tree and this folder's terminals,
grouped by what each needs from you.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field

from yvsai.core import agents

# The groups, in the order the board shows them: what each needs from you.
GROUPS = ("needs", "working", "waiting", "done")
TITLES = {
    "needs": "Needs you",
    "working": "Working",
    "waiting": "Waiting",
    "done": "Done",
}

# A shape for every state as well as a colour, so NO_COLOR still says it. `◷`
# is the one mark the board adds (`caps.MARKS["waiting"]`).
NEEDS, WORKING, WAITING, DONE, FAILED, UNKNOWN = "⚠", "◍", "◷", "⧫", "✗", "·"

# How much of a trace a refresh reads: its tail.
TAIL = 64 * 1024
CALLS = 12
_RUN = b'"kind": "tool_run"'

# Formatting characters that reorder or hide text on a terminal.
_INVISIBLE = re.compile("[​-‏‪-‮⁦-⁩﻿]")


def clean(text, one_line: bool = True) -> str:
    """Text a child or a peer wrote, safe to measure and draw."""
    from yvsai.ui.render import _CONTROLS, _ESCAPES

    s = _ESCAPES.sub("", str(text or "").expandtabs(4))
    s = _INVISIBLE.sub("", _CONTROLS.sub("", s))
    return " ".join(s.split()) if one_line else s


@dataclass
class Call:
    """One call off a trace: `ok` is None while it has no result."""

    tool: str
    head: str
    t: float = 0.0
    ok: bool | None = None
    elapsed: str = ""
    doing: str = ""
    summary: str = ""
    id: str = ""


@dataclass
class Entry:
    """One row of the board."""

    key: str  # "agent:<id>" or "peer:<name>"
    kind: str  # "agent" or "terminal"
    id: str  # the agent id, or the roster name
    name: str
    group: str
    state: str
    mark: str
    doing: str = ""
    # The age's origin, and whether it reads "ago"
    since: float = 0.0
    ago: bool = False
    order: float = 0.0
    seq: int = 0
    under: str = ""
    reads_only: bool = False
    brief: list = field(default_factory=list)  # (label, text)
    asks: str = ""  # the approval or the question, whole
    calls: list = field(default_factory=list)
    ncalls: int = 0
    files: list = field(default_factory=list)
    facts: list = field(default_factory=list)  # a peer's row, (label, text)
    color: str = ""

    @property
    def live(self) -> bool:
        return self.group != "done"


def _read_tail(path, size: int, tail: int = TAIL) -> str:
    """The last `tail` bytes of a trace, from its first whole line."""
    start = max(0, size - tail)
    try:
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(size - start)
    except OSError:
        return ""
    if start:
        cut = data.find(b"\n")
        data = data[cut + 1 :] if cut >= 0 else b""
    return data.decode("utf-8", errors="replace")


def call_head(tool: str, args) -> tuple[str, str]:
    """(the tool's display name, its one-line row), the band's own."""
    shown, head = tool, ""
    try:
        from yvsai.core import session as _s

        shown = _s._display(tool)
        if isinstance(args, dict):
            head = str(_s._header(tool, args) or "")
    except Exception:  # noqa: BLE001
        head = ""
    first = next((ln for ln in head.splitlines() if ln.strip()), "")
    return clean(shown), clean(first)


def pair_calls(text: str, limit: int = CALLS) -> list[Call]:
    """Runs paired with their results, oldest first, the last `limit`."""
    runs: list[Call] = []
    waiting: dict[str, deque] = defaultdict(deque)
    by_id: dict[str, Call] = {}
    for line in text.splitlines():
        if '"tool_' not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue  # a torn last line while it is still being written
        kind, tool = r.get("kind"), str(r.get("tool", "?"))
        cid = str(r.get("call_id") or "")
        if kind == "tool_run":
            shown, head = call_head(tool, r.get("args"))
            c = Call(shown, head, float(r.get("t") or 0.0), id=cid)
            if not r.get("doing_filled"):
                c.doing = clean(r.get("doing") or "")
            runs.append(c)
            waiting[tool].append(c)
            if cid:
                by_id[cid] = c
        elif kind == "tool_result":
            # By id where both rows carry one (exact), else the
            # earliest unpaired run of the tool, as before.
            c = by_id.pop(cid, None) if cid else None
            if c is not None:
                try:
                    waiting[tool].remove(c)
                except ValueError:
                    pass
            elif waiting.get(tool):
                c = waiting[tool].popleft()
            if c is None:
                continue
            c.ok = r.get("ok") is not False
            c.elapsed = clean(r.get("elapsed") or "")
            c.summary = clean(r.get("summary") or "")
    return runs[-max(0, limit) :]


class Reader:
    """One board's reads."""

    def __init__(self, cwd: str):
        self.cwd = cwd
        self._counts: dict[str, tuple[int, int]] = {}

    # -- the agents ------------------------------------------------------

    def _count(self, path, size: int) -> int:
        key = str(path)
        off, n = self._counts.get(key, (0, 0))
        if size < off:  # rewritten or rotated: count it again
            off, n = 0, 0
        try:
            with open(path, "rb") as f:
                f.seek(off)
                while off < size:
                    data = f.read(min(1 << 20, size - off))
                    if not data:
                        break
                    end = data.rfind(b"\n") + 1
                    if not end:
                        if off + len(data) >= size:
                            break  # a line still being written; next time
                        # One line longer than a read:
                        # its kind is at its head,
                        # which is in this piece. Count
                        # it and go on.
                        end = len(data)
                    n += data[:end].count(_RUN)
                    off += end
                    f.seek(off)
        except OSError:
            pass
        self._counts[key] = (off, n)
        return n

    def _calls(self, agent_id: str) -> tuple[list[Call], int]:
        path = agents.trace_file(agent_id)
        try:
            size = path.stat().st_size
        except OSError:
            return [], 0
        return pair_calls(_read_tail(path, size)), self._count(path, size)

    def _agents(self) -> list[Entry]:
        me = agents.me()
        if me is None:
            return []
        specs = agents.roster()  # one read; the tree is built from it
        by_id = {s.id: s for s in specs}
        kids: dict[str, list] = defaultdict(list)
        for s in specs:
            kids[s.parent].append(s)
        tree, seen, todo = [], {me.id}, [me.id]
        while todo:
            for s in kids.get(todo.pop(0), []):
                if s.id not in seen:
                    seen.add(s.id)
                    tree.append(s)
                    todo.append(s.id)
        ids = {s.id for s in tree}
        asks: dict[str, dict] = {}
        for req in agents.pending_approvals():
            aid = str(req.get("agent", ""))
            if aid in ids and aid not in asks:
                asks[aid] = req
        return [self._agent(s, by_id, asks.get(s.id)) for s in tree]

    def _agent(self, spec, by_id: dict, req: dict | None) -> Entry:
        st = agents.read_status(spec.id)
        state = str(st.get("state", "unknown"))
        at = float(st.get("at") or 0.0)
        calls, n = self._calls(spec.id)
        name = clean(spec.name or spec.id)
        files = [clean(f) for f in (st.get("files") or []) if f]
        e = Entry(
            key=f"agent:{spec.id}",
            kind="agent",
            id=spec.id,
            name=name,
            group="done",
            state=state,
            mark=UNKNOWN,
            seq=int(spec.depth or 0),
            reads_only=agents.reads_only(spec),
            calls=calls,
            ncalls=n,
            files=files,
            brief=[
                (label, clean(text))
                for label, text in (
                    ("role", spec.role),
                    ("goal", spec.goal),
                    ("done", spec.done_when),
                )
                if str(text or "").strip()
            ],
        )
        try:
            # A worktree it ended with changes in: where they are,
            # since nothing else on the board says so.
            from yvsai.core import worktree

            rec = worktree.record(spec.id)
            if rec.get("outcome") in ("kept", "failed"):
                e.brief.append(
                    (
                        "worktree",
                        clean(
                            f"kept at {rec['path']} — {rec.get('why') or ''}"
                        ),
                    )
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            from yvsai.store import agent_types

            kind = agent_types.get(str(spec.agent_type or ""))
            e.color = kind.color if kind is not None else ""
        except Exception:  # noqa: BLE001
            e.color = ""
        if spec.depth and spec.depth > 1 and spec.parent in by_id:
            up = by_id[spec.parent]
            e.under = f"under {clean(up.name or up.id)}"
        else:
            e.under = f"under {clean(spec.origin) or 'this terminal'}"
        blocked = clean(st.get("blocked") or "")
        if state not in ("blocked", "waiting"):
            # The field is cleared only at the next report, and the
            # resume after an answer writes `working` alone
            blocked = ""
        if req is not None and state not in agents.DEAD_STATES:
            # Before any state: the hook wrote `waiting` while it
            # asks.
            what = clean(f"{req.get('tool', '')} {req.get('target', '')}")
            e.group, e.mark, e.asks = "needs", NEEDS, what
            e.doing = f"approve: {what}"
            e.since = e.order = float(req.get("asked") or at)
        elif blocked:
            # Not the state alone: a question nobody answered in
            # its linger is waited for saved, as `waiting`, and
            # still stands.
            e.group, e.mark, e.asks = "needs", NEEDS, blocked
            e.doing = f"blocked: {blocked}"
            e.since = e.order = at
        elif state in agents.DEAD_STATES or state == "unknown":
            e.group, e.since, e.ago, e.order = "done", at, True, -at
            if state == "finished":
                e.mark = DONE
                k = len(files)
                e.doing = (
                    f"reported · {k} file{'s' * (k != 1)} changed"
                    if k
                    else "reported"
                )
            elif state == "unknown":
                e.doing = "no status on disk"
            else:
                e.mark = FAILED
                why = clean(st.get("error") or "")
                e.doing = f"{state}: {why}" if why else state
        elif agents.waiting(st):
            e.group, e.mark, e.since, e.order = "waiting", WAITING, at, -at
            e.doing = (
                "saved; wakes on a message"
                if agents.asleep(st)
                else "waiting in its process"
            )
        else:
            e.group, e.mark = "working", WORKING
            e.since = e.order = float(spec.created or at)
            last = calls[-1] if calls else None
            doing = (
                (last.doing or f"{last.tool} {last.head}".strip())
                if last
                else state
            )
            e.doing = f"{doing} · {n} call{'s' * (n != 1)}" if n else doing
        return e

    # -- the terminals ---------------------------------------------------

    def _peers(self) -> list[Entry]:
        from yvsai.core import roster

        out = []
        for row in roster.live(self.cwd):
            if row.kind != "terminal" or roster.is_mine(row):
                continue
            out.append(self._peer(row))
        return out

    def _peer(self, row) -> Entry:
        from yvsai.core import roster

        said = clean(row.doing)
        edit = roster.last_edit(self.cwd, row)
        edited = ""
        if edit:
            path = str(edit.get("path", ""))
            try:
                path = os.path.relpath(path, self.cwd)
            except ValueError:
                pass
            ago = roster.ago(float(edit.get("at") or 0.0))
            edited = clean(f"{edit.get('verb') or 'edited'} {path}")
            edited += f" · {ago} ago" if ago else ""
        e = Entry(
            key=f"peer:{row.name}",
            kind="terminal",
            id=row.name,
            name=clean(row.name),
            group="waiting",
            state="",
            mark=WAITING,
            order=-float(row.started or 0.0),
        )
        if row.busy_since:
            e.group, e.mark, e.state = "working", WORKING, "working"
            e.since = float(row.busy_since)
            e.order = float(row.started or row.busy_since)
            e.doing = said or edited or "mid-turn"
        else:
            e.state = "idle" if row.idle_since else ""
            e.since = float(row.idle_since or row.started or 0.0)
            e.order = -e.since
            e.doing = said or "between turns"
        if said:
            e.brief = [(row.doing_kind, said)]
        e.facts = [
            ("name", clean(row.name)),
            ("pid", str(row.pid)),
            ("since", clean(roster._since(row))),
            ("state", clean(roster.state(row)) or "never said"),
            ("goal", clean(row.goal)),
            ("title", clean(row.title)),
            ("last edit", edited),
        ]
        e.facts = [(k, v) for k, v in e.facts if v]
        return e

    def read(self) -> list[Entry]:
        """Every row, grouped and sorted: needs you oldest first, working in
        the order it started so rows hold still, waiting and done newest first.
        """
        rows = self._agents() + self._peers()
        rank = {g: i for i, g in enumerate(GROUPS)}
        rows.sort(key=lambda e: (rank[e.group], e.order, e.name))
        return rows


_NOTE = re.compile(
    r"<system_note_([0-9a-fA-F]+)\b[^>]*>.*?</system_note_\1>", re.S
)


def _said(content) -> str:
    """A stored message as a user reads it: no envelope, no note of this
    program's, every control character gone."""
    from yvsai.core import provenance

    text = provenance.parts_text(content)
    text = _NOTE.sub("", provenance.strip(text))
    return clean(text, one_line=False).strip()


def _stamp(ts: float) -> str:
    from yvsai.core import roster

    return roster.stamp(ts) if ts else "?"


def conversation(entry: Entry) -> list[tuple[str, str]]:
    from yvsai.core import agent_state

    out: list[tuple[str, str]] = []
    st = agents.read_status(entry.id)
    path = agent_state.state_file(entry.id)
    data = agent_state.load(entry.id)
    try:
        saved_at = path.stat().st_mtime if data is not None else 0.0
    except OSError:
        saved_at = 0.0
    if data is not None:
        out.append(("head", f"its conversation, as saved {_stamp(saved_at)}"))
        for m in data.get("history") or []:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role == "user":
                if text := _said(m.get("content")):
                    out.append(("in", text))
            elif role == "assistant":
                if text := _said(m.get("content")):
                    out.append(("out", text))
                for c in m.get("tool_calls") or []:
                    fn = (c or {}).get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except (TypeError, ValueError):
                        args = {}
                    shown, head = call_head(str(fn.get("name", "?")), args)
                    out.append(("call", f"{shown}  {head}".rstrip()))
            elif role == "tool":
                first = next(
                    (ln for ln in _said(m.get("content")).splitlines() if ln),
                    "",
                )
                out.append(("result", first))
        since = [c for c in entry.calls if c.t > saved_at]
        if since:
            out.append(("head", "calls since"))
            out += [("call", f"{c.tool}  {c.head}".rstrip()) for c in since]
        # Woken and then finished: the report is newer than the save.
        out += _report(entry.id, after=saved_at)
    else:
        for label, text in entry.brief:
            out.append(("in", f"{label}: {text}"))
        if entry.calls:
            out.append(("head", "its calls"))
            out += [
                ("call", f"{c.tool}  {c.head}".rstrip()) for c in entry.calls
            ]
        for line in st.get("recent") or []:
            out.append(("out", clean(line)))
        out += _report(entry.id)
    out.append(("reach", reach(entry)))
    return out


def _report(agent_id: str, after: float = 0.0) -> list[tuple[str, str]]:
    """Its `result.md`, when it has one written after `after`."""
    path = agents.result_file(agent_id)
    try:
        if path.stat().st_mtime <= after:
            return []
        report = path.read_text(errors="replace")
    except OSError:
        return []
    if not report.strip():
        return []
    return [
        ("head", "its report"),
        ("report", clean(report, one_line=False).strip()),
    ]


def reach(entry: Entry) -> str:
    """How a user reaches it."""
    if entry.kind == "terminal":
        return (
            f"{entry.name} is another terminal: its conversation is its "
            f"own. The model reaches it with peer_message."
        )
    if not entry.live:
        return (
            f"{entry.name} has ended, so a message would not be delivered. "
            f"/agents clear forgets the ones that have finished."
        )
    return (
        f"To message {entry.name}, ask the model here to tell it; it sends "
        f"with subagent_message, and a saved agent wakes on it. "
        f"/agents kill {entry.id} stops it."
    )


def peer_rows(entry: Entry) -> list[tuple[str, str]]:
    """A terminal stepped into: its roster row in full."""
    return [("fact", f"{k}  {v}") for k, v in entry.facts] + [
        ("reach", reach(entry))
    ]
