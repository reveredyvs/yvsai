"""The agent tree's traces, read a few appended bytes at a time."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable

UNASKED_MAX = 200
# A pass reads at most this much of one file, so a trace that grew by a
# gigabyte while nobody looked costs a bounded read, the rest next pass.
READ_MAX = 4 << 20


@dataclass
class Unasked:
    route: str
    tool: str
    row: str
    acts: bool
    by: str
    t: float = 0.0


@dataclass
class AgentTally:
    calls: int = 0
    failed: int = 0
    tokens: int = 0
    last_doing: str = ""
    last_tool: str = ""
    last_t: float = 0.0


@dataclass
class OwnTurn:
    """This terminal's last typed turn: calls, seconds, tokens."""

    calls: int = 0
    tokens: int = 0
    started: float = 0.0
    seconds: float = 0.0


@dataclass
class _File:
    off: int = 0
    tail: bytes = b""


@dataclass
class TreeTrace:
    """`sources()` answers (agent id or "", who, trace path) for every process
    of the tree; "" is this terminal."""

    sources: Callable[[], list[tuple[str, str, Path]]]
    unasked: list[Unasked] = field(default_factory=list)
    unasked_total: int = 0
    unasked_acts: int = 0
    unasked_routes: dict[str, int] = field(default_factory=dict)
    per_agent: dict[str, AgentTally] = field(default_factory=dict)
    own_turn: OwnTurn | None = None
    _files: dict[str, _File] = field(default_factory=dict)

    def poll(self) -> bool:
        """Read what was appended; True when anything new was read."""
        moved = False
        fresh: list[Unasked] = []
        try:
            srcs = list(self.sources())
        except Exception:  # noqa: BLE001
            return False
        for aid, who, path in srcs:
            key = str(path)
            st = self._files.setdefault(key, _File())
            try:
                size = Path(path).stat().st_size
            except OSError:
                continue
            if size < st.off:  # rewritten: read it again
                st.off, st.tail = 0, b""
            if size == st.off:
                continue
            try:
                with open(path, "rb") as f:
                    f.seek(st.off)
                    data = f.read(min(READ_MAX, size - st.off))
            except OSError:
                continue
            st.off += len(data)
            data = st.tail + data
            cut = data.rfind(b"\n") + 1
            st.tail = data[cut:]
            for line in data[:cut].splitlines():
                if self._take(aid, who, line, fresh):
                    moved = True
        if fresh:
            fresh.reverse()
            self.unasked = fresh + self.unasked
            self.unasked.sort(key=lambda u: -u.t)
            del self.unasked[UNASKED_MAX:]
        return moved

    def _take(self, aid: str, who: str, line: bytes, fresh) -> bool:
        if b'"kind"' not in line:
            return False
        try:
            r = json.loads(line)
        except ValueError:
            return False
        if not isinstance(r, dict):
            return False
        kind = r.get("kind")
        if kind == "tool_route":
            fresh.append(
                Unasked(
                    route=str(r.get("route") or ""),
                    tool=str(r.get("tool") or ""),
                    row=str(r.get("row") or ""),
                    acts=bool(r.get("acts")),
                    by=who,
                    t=float(r.get("t") or 0.0),
                )
            )
            self.unasked_total += 1
            if fresh[-1].acts:
                self.unasked_acts += 1
            r_ = fresh[-1].route
            self.unasked_routes[r_] = self.unasked_routes.get(r_, 0) + 1
            return True
        if not aid:
            return self._own(kind, r)
        if kind not in ("tool_run", "tool_result", "turn_end"):
            return False
        a = self.per_agent.setdefault(aid, AgentTally())
        if kind == "tool_run":
            a.calls += 1
            a.last_tool = str(r.get("tool") or "")
            a.last_t = float(r.get("t") or 0.0)
            if not r.get("doing_filled"):
                a.last_doing = str(r.get("doing") or "") or a.last_doing
        elif kind == "tool_result":
            if r.get("ok") is False:
                a.failed += 1
        else:
            prompt = int(r.get("prompt") or 0)
            cached = int(r.get("cached") or 0)
            a.tokens += max(0, prompt - cached) + int(r.get("completion") or 0)
        return True

    def _own(self, kind, r: dict) -> bool:
        """This terminal's turns: a typed line starts one."""
        t = float(r.get("t") or 0.0)
        if kind == "submit":
            self.own_turn = OwnTurn(started=t)
            return True
        own = self.own_turn
        if own is None:
            return False
        if kind == "tool_run":
            own.calls += 1
        elif kind == "turn_end":
            prompt = int(r.get("prompt") or 0)
            cached = int(r.get("cached") or 0)
            own.tokens += max(0, prompt - cached) + int(
                r.get("completion") or 0
            )
            if t and own.started:
                own.seconds = max(0.0, t - own.started)
        else:
            return False
        return True

    def forget(self) -> None:
        """A new conversation: the tallies go, the offsets stay, so what the
        last one wrote is never read again as this one's."""
        self.unasked = []
        self.unasked_total = 0
        self.unasked_acts = 0
        self.unasked_routes = {}
        self.per_agent = {}
        self.own_turn = None


def tree_sources() -> list[tuple[str, str, Path]]:
    """This terminal's trace and every agent's below it, workflow agents
    included."""
    from yvsai import paths

    out: list[tuple[str, str, Path]] = []
    try:
        out.append(("", "you", paths.session_trace_file()))
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import agents

        me = agents.me()
        if me is not None:
            for s in agents.descendants(me.id):
                out.append(
                    (s.id, f"agent {s.name or s.id}", agents.trace_file(s.id))
                )
    except Exception:  # noqa: BLE001
        pass
    return out
