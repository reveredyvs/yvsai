"""The side column's motion."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

# One frame of a burst.
FRAME_S = 0.05
# The glint across a row that arrived.
GLINT_S = 0.6
# The Window bar from the drawn value to the new one.
SLIDE_S = 0.3
# How long a `+N` stays beside the count that grew.
DELTA_S = 3.0
# A new step's fade from muted to its own colour: three frames.
RISE_S = 3 * FRAME_S


@dataclass
class Effects:
    """What one frame draws."""

    glint: dict[tuple[str, str], float] = field(default_factory=dict)
    bars: dict[str, float] = field(default_factory=dict)
    deltas: dict[str, str] = field(default_factory=dict)
    unseen: set[str] = field(default_factory=set)
    rise: dict[str, float] = field(default_factory=dict)
    # Since when each glint has run, for `motion.glint`.
    since: dict[tuple[str, str], float] = field(default_factory=dict)


@dataclass
class _Slide:
    start: float
    target: float
    at: float


def _ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def _fraction(snap) -> float | None:
    w = getattr(snap, "window", None)
    if w is not None and getattr(w, "window", 0):
        return max(0.0, min(1.0, w.used / w.window))
    fog = getattr(snap, "fog", None)
    if fog and fog[1]:
        return max(0.0, min(1.0, fog[0] / 100))
    return None


def _keys(snap) -> set[tuple[str, str]]:
    """The rows a snapshot draws that can be said to arrive."""
    out: set[tuple[str, str]] = set()
    files = getattr(snap, "files", None)
    if files:
        for c in files[0]:
            out.add(("files", f"file:{c.path}"))
    for a in getattr(snap, "agents", []) or []:
        if a.id:
            out.add(("agents", f"agent:{a.id}"))
    for f in getattr(snap, "flows", []) or []:
        out.add(("workflows", f"run:{f.name}"))
    recalled, saved = getattr(snap, "memory", ([], []))
    for n in list(saved) + list(recalled):
        out.add(("memory", f"page:{n}"))
    for p in getattr(snap, "here", []) or []:
        out.add(("here", f"peer:{p.name}"))
    return out


def _counts(snap) -> dict[str, int]:
    out: dict[str, int] = {}
    files = getattr(snap, "files", None)
    if files:
        out["files"] = int(files[1] or 0)
        out["adds"] = int(files[2] or 0)
    u = getattr(snap, "unasked", None)
    if u is not None:
        out["unasked"] = int(u.total or 0)
    lt = getattr(snap, "last_turn", None)
    if lt is not None:
        out["calls"] = int(lt.calls or 0)
    return out


def _signatures(snap) -> dict[str, object]:
    """One value a section, which moves when what the section says does."""
    g = getattr(snap, "goal", None)
    files = getattr(snap, "files", None)
    kit = getattr(snap, "kit", None)
    return {
        "goal": (g.text, g.passed, g.state) if g is not None else None,
        "todo": tuple((i.state, i.text) for i in snap.todos),
        "agents": tuple((a.id or a.name, a.state) for a in snap.agents),
        "workflows": tuple(
            (f.name, f.state, f.phase, f.done) for f in snap.flows
        ),
        "files": tuple(files[1:]) if files else None,
        "kit": (
            tuple((s.name, s.up, s.needs) for s in kit.servers),
            kit.skills_total,
            tuple((p.name, p.problem) for p in kit.plugins),
        )
        if kit is not None
        else None,
        "unasked": snap.unasked.total if snap.unasked is not None else None,
        "memory": (tuple(snap.memory[0]), tuple(snap.memory[1])),
        "git": snap.git,
        "monitors": tuple(
            (j.command, j.watching)
            for j in snap.jobs
            if j.watching and j.finished is None
        ),
        "jobs": tuple((j.command, j.finished) for j in snap.jobs),
        "here": tuple((p.name, p.working, p.file) for p in snap.here),
        "next": tuple((u.what, u.at) for u in snap.nxt),
    }


class Motion:
    """The column's motion state."""

    def __init__(self, on=None) -> None:
        self._on = on or (lambda: True)
        self._lock = threading.Lock()
        self._seen_once = False
        self._keys: set[tuple[str, str]] = set()
        self._counts: dict[str, int] = {}
        self._sigs: dict[str, object] = {}
        self._glints: dict[tuple[str, str], float] = {}
        self._deltas: dict[str, tuple[int, float]] = {}
        self._unseen: set[str] = set()
        self._slide: _Slide | None = None
        self._frac: float | None = None
        self._steps: set[str] | None = None
        self._rises: dict[str, float] = {}

    def _playing(self) -> bool:
        try:
            return bool(self._on())
        except Exception:  # noqa: BLE001
            return False

    # -- facts in -------------------------------------------------------

    def observe(self, snap, now: float, folded) -> None:
        """A snapshot was shown."""
        keys, counts = _keys(snap), _counts(snap)
        sigs, frac = _signatures(snap), _fraction(snap)
        with self._lock:
            if not self._seen_once:
                self._seen_once = True
                self._keys, self._counts, self._sigs = keys, counts, sigs
                self._frac = frac
                return
            for k in keys - self._keys:
                self._glints[k] = now
            for name, n in counts.items():
                grew = n - self._counts.get(name, 0)
                if grew > 0:
                    before = self._deltas.get(name)
                    # A count that grows again inside its
                    # tag's time adds to the tag and starts
                    # its time again.
                    if before is not None and now - before[1] < DELTA_S:
                        grew += before[0]
                    self._deltas[name] = (grew, now)
            for sec, sig in sigs.items():
                if sec in folded and sig != self._sigs.get(sec):
                    self._unseen.add(sec)
            if frac is not None and frac != (
                self._slide.target if self._slide else self._frac
            ):
                drawn = self._bar(now)
                self._slide = _Slide(
                    drawn if drawn is not None else frac, frac, now
                )
            self._keys, self._counts, self._sigs = keys, counts, sigs
            self._frac = frac

    def seen(self, section: str) -> None:
        with self._lock:
            self._unseen.discard(section)

    def steps(self, ids, now: float) -> None:
        """The watch view's calls, by id."""
        ids = set(i for i in ids if i)
        with self._lock:
            if self._steps is not None:
                for i in ids - self._steps:
                    self._rises[i] = now
            self._steps = ids

    def forget_steps(self) -> None:
        """Another agent is watched: its calls are not news."""
        with self._lock:
            self._steps, self._rises = None, {}

    # -- effects out ----------------------------------------------------

    def _bar(self, now: float) -> float | None:
        s = self._slide
        if s is None:
            return self._frac
        k = _ease((now - s.at) / SLIDE_S)
        return s.start + (s.target - s.start) * k

    def frame(self, now: float) -> Effects:
        with self._lock:
            fx = Effects(unseen=set(self._unseen))
            playing = self._playing()
            if not playing:
                if self._frac is not None:
                    fx.bars["window"] = self._frac
                return fx
            bar = self._bar(now)
            if bar is not None:
                fx.bars["window"] = bar
            for k, since in self._glints.items():
                age = now - since
                if 0 <= age <= GLINT_S:
                    fx.glint[k] = age / GLINT_S
                    fx.since[k] = since
            for name, (n, since) in self._deltas.items():
                if 0 <= now - since < DELTA_S:
                    fx.deltas[name] = f"+{n}"
            for i, since in self._rises.items():
                age = now - since
                if 0 <= age < RISE_S:
                    fx.rise[i] = age / RISE_S
            return fx

    def next_due(self, now: float) -> float | None:
        """Seconds until the next frame a burst needs, or None: nothing is
        moving and nothing is waiting to go."""
        if not self._playing():
            return None
        with self._lock:
            self._glints = {
                k: s for k, s in self._glints.items() if now - s <= GLINT_S
            }
            self._rises = {
                k: s for k, s in self._rises.items() if now - s < RISE_S
            }
            self._deltas = {
                k: v for k, v in self._deltas.items() if now - v[1] < DELTA_S
            }
            if self._slide is not None and now - self._slide.at >= SLIDE_S:
                self._slide = None
            if self._glints or self._rises or self._slide is not None:
                return FRAME_S
            if self._deltas:
                return (
                    min(s + DELTA_S for _n, s in self._deltas.values()) - now
                )
            return None

    def active(self, now: float) -> bool:
        return self.next_due(now) is not None


def relight(frags, since: float, now: float, base: str, peak: str):
    """`frags` with one glint swept across their text: each character takes the
    band's step at its place."""
    from yvsai.ui import motion

    text = "".join(x for _s, x in frags)
    runs = motion.glint(len(text), since, now, base, peak, duration=GLINT_S)
    if not runs:
        return list(frags)
    # The band's step per character, over the row's own text.
    per: list[str] = []
    for style, piece in runs:
        per += [style] * len(piece)
    out: list[tuple[str, str]] = []
    i = 0
    for style, piece in frags:
        for ch in piece:
            step = per[i] if i < len(per) else style
            lit = step if motion.level_of(step) > 0 else style
            if out and out[-1][0] == lit:
                out[-1] = (lit, out[-1][1] + ch)
            else:
                out.append((lit, ch))
            i += 1
    return out
