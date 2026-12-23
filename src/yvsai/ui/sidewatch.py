"""Watching an agent from the side column."""

from __future__ import annotations

import threading
import time as _time

from prompt_toolkit.layout.containers import Window
from prompt_toolkit.layout.controls import UIContent, UIControl

from yvsai.ui.sidebar import _ago, _cells, _fit, _flat, _short, _wrap

# The calls a view keeps, newest last; the board keeps twelve.
WATCH_CALLS = 200
# How much of a trace's end is read to find them.
WATCH_TAIL = 512 * 1024

_STATE = {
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


class Watch:
    """One agent's watch view, or one workflow run's."""

    takes_keys = True

    def __init__(self, side, key: str, back: Watch | None = None):
        self.side = side
        kind, _, name = key.partition(":")
        self.kind = "run" if kind == "run" else "agent"
        self.agent_id = name if self.kind == "agent" else ""
        self.run = name if self.kind == "run" else ""
        self.back = back
        self.calls: list = []
        self.ncalls = 0
        self.failed = 0
        self.tokens = 0
        self.spec = None
        self.status: dict = {}
        self.report: list[str] = []
        self._stamp = None
        # The first row in view, or None to follow the end.
        self.off: int | None = None
        self.sel = 0  # a run's selected agent
        self._lock = threading.Lock()
        self.window = Window(content=_Control(self), always_hide_cursor=True)

    def __pt_container__(self):
        return self.window

    # -- reading ----------------------------------------------------------

    def poll(self) -> bool:
        """Read what moved; True when anything did."""
        if self.kind != "agent" or not self.agent_id:
            return False
        try:
            return self._poll()
        except Exception:  # noqa: BLE001
            return False

    def _poll(self) -> bool:
        from yvsai.core import agentboard, agents

        aid = self.agent_id
        path = agents.trace_file(aid)
        try:
            st = path.stat()
            stamp = (st.st_size, st.st_mtime_ns)
        except OSError:
            stamp = (0, 0)
        try:
            sp = agents.status_file(aid).stat()
            stamp += (sp.st_size, sp.st_mtime_ns)
        except Exception:  # noqa: BLE001
            pass
        if stamp == self._stamp:
            return False
        text = (
            agentboard._read_tail(path, stamp[0], WATCH_TAIL)
            if stamp[0]
            else ""
        )
        every = agentboard.pair_calls(text, limit=10**9)
        tokens = 0
        for line in text.splitlines():
            if '"turn_end"' not in line:
                continue
            try:
                import json

                r = json.loads(line)
            except ValueError:
                continue
            tokens += max(
                0, int(r.get("prompt") or 0) - int(r.get("cached") or 0)
            )
            tokens += int(r.get("completion") or 0)
        spec = agents.read_spec(aid)
        status = agents.read_status(aid)
        report: list[str] = []
        if (
            str(status.get("state")) in agents.DEAD_STATES
            or status.get("state") == "waiting"
        ):
            try:
                got = agents.result_file(aid).read_text(errors="replace")
                report = [ln for ln in got.splitlines() if ln.strip()][:4]
            except OSError:
                pass
        tally = getattr(getattr(self.side, "tree", None), "per_agent", {}).get(
            aid
        )
        with self._lock:
            self.calls = every[-WATCH_CALLS:]
            self.ncalls = tally.calls if tally else len(every)
            self.failed = (
                tally.failed
                if tally
                else sum(1 for c in every if c.ok is False)
            )
            self.tokens = tally.tokens if tally and tally.tokens else tokens
            self.spec, self.status, self.report = spec, status, report
            self._stamp = stamp
        self._tell_motion(every)
        return True

    def _tell_motion(self, calls) -> None:
        m = getattr(self.side, "motion", None)
        if m is None:
            return
        m.steps([c.id or f"{c.tool}@{c.t}" for c in calls], _time.time())
        sched = getattr(self.side, "_schedule", None)
        if callable(sched):
            sched()

    # -- keys ---------------------------------------------------------------

    def move(self, n: int) -> None:
        if self.kind == "run":
            agents = self._run_agents()
            if agents:
                self.sel = max(0, min(len(agents) - 1, self.sel + n))
        else:
            self.off = max(
                0, (self.off if self.off is not None else 10**6) + n
            )
        self._invalidate()

    def other(self, n: int) -> None:
        """The previous or next agent of the tree, workflow agents too."""
        ids = self._tree_ids()
        if self.kind != "agent" or not ids:
            return
        i = ids.index(self.agent_id) if self.agent_id in ids else -1
        self.agent_id = ids[(i + n) % len(ids)]
        self._stamp, self.off, self.calls = None, None, []
        m = getattr(self.side, "motion", None)
        if m is not None:
            # Another agent's calls are not news.
            m.forget_steps()
        self.poll()
        self._invalidate()

    def enter(self) -> None:
        """On a run, watch its selected agent; on an agent, nothing."""
        if self.kind != "run":
            return
        agents = self._run_agents()
        if not agents or not agents[self.sel].id:
            return
        self.side._swap_watch(
            Watch(self.side, f"agent:{agents[self.sel].id}", back=self)
        )

    def escape(self) -> bool:
        """Back one step; True when the view closed."""
        if self.back is not None:
            self.side._swap_watch(self.back)
            return False
        self.side.close_watch()
        return True

    def _invalidate(self) -> None:
        self.side._invalidate()

    # -- what it shows --------------------------------------------------------

    def _tree_ids(self) -> list[str]:
        snap = self.side.snap
        ids = [a.id for a in snap.agents if a.id]
        for f in snap.flows:
            ids += [a.id for a in f.agents if a.id and a.id not in ids]
        return ids

    def _flow(self):
        return next(
            (f for f in self.side.snap.flows if f.name == self.run), None
        )

    def _run_agents(self) -> list:
        f = self._flow()
        return list(f.agents) if f is not None else []

    def lines(self, width: int, height: int, now: float | None = None):
        now = _time.time() if now is None else now
        t = self.side._theme()
        if t is None:
            return []
        room = width - 1
        m = getattr(self.side, "motion", None)
        try:
            self._rise = m.frame(now).rise if m is not None else {}
        except Exception:  # noqa: BLE001
            self._rise = {}
        rows = (
            self._run_rows(t, room, now)
            if self.kind == "run"
            else (self._agent_rows(t, room, now))
        )
        height = max(0, height)
        # Follow the end unless the user scrolled up; never past it.
        top = max(0, len(rows) - height)
        if self.off is not None and self.kind == "agent":
            top = min(self.off, top)
            if top == max(0, len(rows) - height):
                self.off = None
        rows = rows[top : top + height]
        rows += [[]] * (height - len(rows))
        return [self.side._pad(t, r, width) for r in rows]

    def _agent_rows(self, t, room, now):
        with self._lock:
            spec, status = self.spec, dict(self.status)
            calls, report = list(self.calls), list(self.report)
            ncalls, failed, tokens = self.ncalls, self.failed, self.tokens
        name = _flat(getattr(spec, "name", "") or self.agent_id)
        kind = _flat(getattr(spec, "agent_type", "") or "")
        model = _flat(getattr(spec, "model", "") or "")
        access = (
            "reads only" if getattr(spec, "access", "") == "read" else "writes"
        )
        about = " · ".join(x for x in (kind, model, access) if x)
        rows = [
            _spread_row(
                t,
                [(f"{t.primary} bold", f" {name}"), (t.muted, f"  {about}")],
                [(t.muted, "watch only")],
                room,
            )
        ]
        state = str(status.get("state") or "unknown")
        mark = _STATE.get(state, "·")
        since = float(getattr(spec, "created", 0.0) or 0.0)
        age = f" · {_ago(now - since)}" if since else ""
        ids = self._tree_ids()
        where = (
            f" · agent {ids.index(self.agent_id) + 1} of {len(ids)}"
            if self.agent_id in ids
            else ""
        )
        spent = f"{ncalls} call{'s' if ncalls != 1 else ''}"
        if tokens:
            spent += f" · {_short(tokens)} tokens"
        if failed:
            spent += f" · {failed} ✗"
        style = t.error if mark == "✗" else t.warn if mark == "◍" else t.muted
        rows.append([(style, f" {mark} {state}{age}")])
        rows.append([(t.muted, f" {spent}{where}")])
        goal = _flat(getattr(spec, "goal", "") or "")
        for ln in _wrap(goal, room - 2, 2):
            rows.append([(t.text, f" {ln}")])
        rows.append([])
        last = None
        for c in calls:
            doing = _flat(c.doing)
            if doing and doing != last:
                rows.append([(t.text, " " + doing)])
            last = doing or last
            rows.append(self._call_row(t, c, room, bool(doing)))
        if report:
            rows.append([])
            rows.append([(f"{t.primary} bold", " Report")])
            for ln in report:
                rows.append([(t.muted, "   " + _flat(ln))])
        return rows

    def _call_row(self, t, c, room, under: bool):
        lead = "   " if under else " "
        if c.ok is None:
            mark, style = "↳ ", t.warn
        elif c.ok:
            mark, style = "✓ ", t.ok
        else:
            mark, style = "✗ ", t.error
        left = [
            (style, lead + mark),
            (t.text, _flat(c.tool) + "  "),
            (t.muted, _flat(c.head)),
        ]
        rise = getattr(self, "_rise", {}).get(c.id or f"{c.tool}@{c.t}")
        if rise is not None:
            # Rising: from the muted colour to its own over three
            # frames (a terminal cannot move a row by less than a
            # cell).
            fade = self._fade(t, rise)
            left = [(fade, x) for _s, x in left]
        right = []
        said = _flat(c.summary)
        if said:
            right.append((t.muted, said))
        if c.elapsed:
            right.append((t.muted, ("  " if said else "") + _flat(c.elapsed)))
        return _spread_row(t, left, right, room) if right else left

    def _fade(self, t, level: float) -> str:
        """The muted colour stepped toward the text's, in real colours where
        the screen has them; muted alone where it has not."""
        real = getattr(
            getattr(getattr(self.side, "screen", None), "roles", None),
            "real",
            None,
        )
        if real is None or level <= 0:
            return t.muted
        from yvsai.ui import motion

        return motion._style(real.muted, real.text, motion._level(level))

    def _run_rows(self, t, room, now):
        f = self._flow()
        if f is None:
            return [[(t.muted, " (the run is no longer listed)")]]
        took = (f.ended or now) - f.started if f.started else 0
        rows = [
            _spread_row(
                t,
                [
                    (f"{t.primary} bold", " ⇶ " + _flat(f.name)),
                    (t.muted, f"  {f.state} · {_ago(took)}"),
                ],
                [(t.muted, "watch only")],
                room,
            )
        ]
        from yvsai.ui.sidebar import track

        steps = track(f.phases, f.seen, f.phase)
        if len(steps) >= 2:
            rows.append(self.side._track_row(t, steps, room))
        rows.append([])
        agents = self._run_agents()
        self.sel = min(self.sel, max(0, len(agents) - 1))
        for i, a in enumerate(agents):
            mark = _STATE.get(a.state, "○")
            row = [
                (t.warn if mark == "◍" else t.muted, f" {mark} "),
                (t.text, _flat(a.label)),
                (t.muted, "  " + _flat(a.step) if a.step else ""),
            ]
            if i == self.sel:
                row = [(f"{s} reverse", x) for s, x in row]
            rows.append(row)
        if f.more:
            rows.append([(t.muted, f"   +{f.more} more")])
        return rows


def _spread_row(t, left, right, room):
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


class _Control(UIControl):
    """Draws the view where it stands in for the transcript."""

    def __init__(self, watch: Watch) -> None:
        self.watch = watch

    def create_content(self, width: int, height: int) -> UIContent:
        lines = self.watch.lines(width, height)

        def get(i: int):
            return lines[i] if 0 <= i < len(lines) else []

        return UIContent(get_line=get, line_count=len(lines))

    def is_focusable(self) -> bool:
        return False
