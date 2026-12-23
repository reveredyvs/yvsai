"""The effort slider's drawing: a rule from Faster to Smarter, the levels
spaced under it, a ▲ over the one highlighted.
"""

from __future__ import annotations

from functools import lru_cache

from yvsai.ui import colourmath as cm
from yvsai.ui import motion
from yvsai.ui.render import visible_len

ENDS = ("Faster", "Smarter")
LEVEL = ""
RULE = "class:rule"
ENDS_STYLE = "class:card.note"

# The ramp, coolest first. Roles and never hex: each is fitted per skin and
# time, so a level is as readable as the role it wears.
HEAT = ("muted", "accent", "warn", "error")
# How much of its own role a level not highlighted keeps, over muted.
DIM = 0.6
# How much of a level's role the rule under it takes, over the border, up to
# the ▲. A line, not text: it says how far along, quietly.
RULE_SHARE = 0.45
# The shimmer's peak: the role this far toward the body text, so the band only
# ever adds contrast.
PEAK = 0.55

# The glide: the ▲ moves to its new level over `GLIDE_S`, a frame every
# `GLIDE_FRAME`.
GLIDE_S = 0.16
GLIDE_FRAME = 0.04
SHIMMER_PERIOD = 1.6
SHIMMER_PASSES = 2
SHIMMER_FRAME = 0.08
SHIMMER_BAND = 2.0

# Words for a slot too small for the whole one. Three or four cells, so seven
# levels sit in five-cell slots.
SHORT = {
    "minimal": "min",
    "medium": "med",
    "xhigh": "xhi",
}

# The panel's own key line, longest first; the panel draws the first that fits.
KEYS = (
    "←/→ to adjust · Enter to {use} · Esc to cancel",
    "←→ adjust · enter {use} · esc cancel",
    "←→ · enter · esc",
)
# Where there is nothing to choose: thinking does not apply.
KEYS_INERT = ("Esc to close", "esc")

# What each level is for, in this program's words: the sentence under the
# slider for the highlighted level.
SAID = {
    "none": "No thinking. Replies start at once; right for quick questions"
    " and small, clear edits.",
    "minimal": "A moment's thought before answering. Nearly as quick as"
    " none, a little steadier.",
    "low": "Thinks briefly. A good pace for routine work that still wants"
    " a plan.",
    "medium": "Thinks things through. The everyday balance of speed and care.",
    "high": "Thinks hard before it acts. Slower and costlier, steadier on"
    " tricky changes.",
    "xhigh": "Thinks at length. For hard bugs and designs; expect long"
    " pauses between replies.",
    "max": "No limit on thinking. Can spend many tokens and minutes and"
    " may overthink; keep it for the hardest problems.",
}
# A model whose thinking only turns on and off.
SAID_ON = "Thinking on. This model decides for itself how long it thinks."


def _cells(text: str) -> int:
    return visible_len(str(text))


def heat(n: int) -> list[str]:
    """The role each of `n` levels wears, lowest first: muted at the bottom,
    the error tone at the top, the accent then the warning tone between."""
    if n <= 0:
        return []
    if n == 1:
        return ["muted"]
    out = []
    for i in range(n):
        if i == 0:
            out.append("muted")
        elif i == n - 1:
            out.append("error")
        else:
            out.append("accent" if i / (n - 1) <= 0.5 else "warn")
    return out


def tone(role: str, picked: bool = False) -> str:
    """A level's style class: its role, or its role in bold."""
    return f"class:heat.{role}" + (".pick" if picked else "")


@lru_cache(maxsize=512)
def _mix(a: str, b: str, t: float) -> str:
    return cm.mix(a, b, t)


def dimmed(t, role: str) -> str:
    """A level not highlighted: its role mixed toward muted (`DIM`)."""
    if role == "muted":
        return t.muted
    return _mix(getattr(t, role), t.muted, DIM)


def filled(t, role: str) -> str:
    """The rule under a level, up to the ▲: its role over the border."""
    return _mix(getattr(t, role), t.border, RULE_SHARE)


class Look:
    """The slider's colour and motion on a live screen, one per dialog."""

    def __init__(self, screen, alive) -> None:
        self.screen = screen
        self.alive = alive
        # A test's stand-in for the loop's call_later: (delay, fn).
        self.later = None
        self._spec = None
        self._key = None
        self._sel = None
        self._from = 0.0
        self._to = 0
        self._t0: float | None = None
        self._lit_at: float | None = None
        self._pending = False

    # -- what the screen says ----------------------------------------

    def _ask(self, name: str, default):
        try:
            return getattr(self.screen, name)()
        except Exception:  # noqa: BLE001
            return default

    def _now(self) -> float:
        return float(self._ask("_now", 0.0))

    def _moving(self) -> bool:
        return bool(self._ask("_motion_on", False))

    def _deep(self) -> bool:
        return bool(self._ask("_gradients", False))

    def _real(self):
        return self.screen.roles.real

    # -- state -------------------------------------------------------

    def bind(self, spec) -> None:
        """A new panel starts still and lights once at its first frame."""
        if spec is not self._spec:
            self._spec = spec
            self._key = self._sel = None
            self._t0 = self._lit_at = None

    def mark(self, sel: int, at: int, key) -> int:
        """Where the ▲ is drawn: `at` at rest, a step of the way there while it
        glides."""
        now = self._now()
        if key != self._key:
            fresh = self._key is None
            self._key, self._sel, self._to, self._t0 = key, sel, at, None
            if fresh:
                self._light(now)
            return at
        if sel != self._sel:
            pos = self._pos(now)
            self._sel, self._to = sel, at
            if self._moving():
                self._from, self._t0 = pos, now
            else:
                self._t0 = None
            self._light(now)
        return round(self._pos(now))

    def _pos(self, now: float) -> float:
        if self._t0 is None:
            return float(self._to)
        p = (now - self._t0) / GLIDE_S
        if p >= 1 or p < 0:
            self._t0 = None
            return float(self._to)
        eased = 1 - (1 - p) ** 3
        return self._from + (self._to - self._from) * eased

    def _gliding(self, now: float) -> bool:
        return self._t0 is not None and now - self._t0 < GLIDE_S

    def _lit(self, now: float) -> bool:
        return (
            self._lit_at is not None
            and now - self._lit_at < SHIMMER_PERIOD * SHIMMER_PASSES
        )

    def moved(self) -> None:
        """The highlight moved, or the panel opened: light the word for its
        passes."""
        self._light(self._now())

    def _light(self, now: float) -> None:
        self._lit_at = now if self._moving() else None
        self._schedule(now)

    # -- frames ------------------------------------------------------

    def _schedule(self, now: float) -> None:
        if self._pending or not self._moving():
            return
        if self._gliding(now):
            delay = GLIDE_FRAME
        elif self._lit(now):
            delay = SHIMMER_FRAME
        else:
            return
        self._pending = True
        if not self._after(delay, self._step):
            self._pending = False

    def _after(self, delay: float, fn) -> bool:
        if self.later is not None:
            self.later(delay, fn)
            return True
        try:
            loop = self.screen.app.loop
        except Exception:  # noqa: BLE001
            return False
        if loop is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(lambda: loop.call_later(delay, fn))
        except RuntimeError:
            return False
        return True

    def _step(self) -> None:
        self._pending = False
        try:
            alive = bool(self.alive())
        except Exception:  # noqa: BLE001
            alive = False
        if not alive:
            self._t0 = self._lit_at = None
            return
        try:
            self.screen.invalidate()
        except Exception:  # noqa: BLE001
            pass
        self._schedule(self._now())

    # -- styles ------------------------------------------------------

    def level(self, role: str, picked: bool) -> str:
        """A level's style: the role bold where it is highlighted, mixed toward
        muted where not and a mix can be drawn, the class else."""
        if picked or not self._deep():
            return tone(role, picked)
        return f"fg:{dimmed(self._real(), role)}"

    def fill(self, role: str) -> str | None:
        """The rule's style under a level up to the ▲, or None for the plain
        rule."""
        if not self._deep():
            return None
        return f"fg:{filled(self._real(), role)}"

    def word(self, text: str, role: str) -> list[tuple[str, str]] | None:
        """The highlighted word a cell at a time while a shimmer crosses it, or
        None when it rests."""
        if not text or not self._moving():
            return None
        now = self._now()
        lit = self._lit(now)
        if not (lit or getattr(self.screen, "busy", False)):
            return None
        real = self._real()
        base = getattr(real, role)
        peak = _mix(real.text, base, PEAK)
        start = self._lit_at if lit else 0.0
        frags = motion.shimmer(
            text,
            now - start,
            base,
            peak,
            period=SHIMMER_PERIOD,
            band=SHIMMER_BAND,
        )
        return [(f"{st} bold", ch) for st, ch in frags]


def look(dialog) -> Look:
    """The dialog's `Look`, made at its first slider and bound to the panel now
    open."""
    lk = getattr(dialog, "_slider_look", None)
    if lk is None:

        def alive() -> bool:
            return bool(
                dialog.is_open
                and dialog.is_slider()
                and dialog.spec is lk._spec
            )

        lk = Look(dialog.screen, alive)
        dialog._slider_look = lk
    lk.bind(dialog.spec)
    return lk


def _slots(names: list[str], span: int) -> int:
    """The width of one slot, or 0 where the names do not fit `span`."""
    n = len(names)
    if n == 0 or span <= 0:
        return 0
    slot = span // n
    need = max(_cells(w) for w in names) + (1 if n > 1 else 0)
    return slot if slot >= need else 0


def lay(
    labels: list[str],
    sel: int,
    width: int,
    ends: tuple[str, str] = ENDS,
    look: Look | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[str]]:
    """The rule row, the levels row, and the words drawn for each label (an
    empty string for a label not drawn at this width)."""
    width = max(1, int(width))
    labels = [str(x) for x in labels] or [""]
    sel = max(0, min(int(sel), len(labels) - 1))
    for short, with_ends in (
        (False, True),
        (True, True),
        (False, False),
        (True, False),
    ):
        names = [SHORT.get(w, w) if short else w for w in labels]
        left = f"{ends[0]} " if with_ends else ""
        right = f" {ends[1]}" if with_ends else ""
        span = width - _cells(left) - _cells(right)
        slot = _slots(names, span)
        if slot:
            return _draw(names, sel, left, right, span, slot, look)
    return _alone(labels, sel, width, look)


def _runs(styles: list[str], fill: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for st in styles:
        if out and out[-1][0] == st:
            out[-1] = (st, out[-1][1] + fill)
        else:
            out.append((st, fill))
    return out


def _picked(name: str, role: str, look: Look | None) -> list:
    frags = look.word(name, role) if look is not None else None
    return frags or [(tone(role, True), name)]


def _draw(names, sel, left, right, span, slot, look=None):
    roles = heat(len(names))
    lw = _cells(left)
    width = lw + span + _cells(right)
    pad = (span - slot * len(names)) // 2
    starts = []
    for i, w in enumerate(names):
        starts.append(lw + pad + i * slot + (slot - _cells(w)) // 2)
    w = names[sel]
    at = starts[sel] + (_cells(w) - 1) // 2
    if look is not None:
        at = look.mark(sel, at, (tuple(names), width))
        at = max(lw, min(lw + span - 1, at))
    rule: list[tuple[str, str]] = []
    if left:
        rule.append((ENDS_STYLE, left))
    a = at - lw
    # The rule up to the ▲ carries the ramp, each cell the tone of the
    # level whose slot it lies in; past it, the rule.
    under = []
    for k in range(a):
        i = max(0, min(len(names) - 1, (k - pad) // slot))
        under.append((look.fill(roles[i]) if look else None) or RULE)
    rule += _runs(under, "─")
    rule.append((tone(roles[sel], True), "▲"))
    rule.append((RULE, "─" * (span - a - 1)))
    if right:
        rule.append((ENDS_STYLE, right))
    row: list[tuple[str, str]] = []
    x = 0
    for i, (s, name) in enumerate(zip(starts, names, strict=True)):
        if s > x:
            row.append((LEVEL, " " * (s - x)))
        if i == sel:
            row += _picked(name, roles[i], look)
        else:
            style = look.level(roles[i], False) if look else tone(roles[i])
            row.append((style, name))
        x = s + _cells(name)
    if x < width:
        row.append((LEVEL, " " * (width - x)))
    return rule, row, list(names)


def _alone(labels, sel, width, look=None):
    """The highlighted level alone under its ▲, in the middle."""
    role = heat(len(labels))[sel]
    w = labels[sel]
    if _cells(w) > width:
        w = SHORT.get(w, w)[: max(1, width)]
    s = max(0, (width - _cells(w)) // 2)
    at = s + (_cells(w) - 1) // 2
    rule = [
        (RULE, "─" * at),
        (tone(role, True), "▲"),
        (RULE, "─" * max(0, width - at - 1)),
    ]
    row = [(LEVEL, " " * s)]
    row += _picked(w, role, look)
    row.append((LEVEL, " " * max(0, width - s - _cells(w))))
    shown = ["" for _ in labels]
    shown[sel] = w
    return rule, row, shown


def keys_line(width: int, use: str, inert: bool = False) -> str:
    """The panel's key line: the longest form that fits `width`."""
    forms = KEYS_INERT if inert else tuple(k.format(use=use) for k in KEYS)
    for k in forms:
        if _cells(k) <= width:
            return k
    return forms[-1][: max(0, width)]
