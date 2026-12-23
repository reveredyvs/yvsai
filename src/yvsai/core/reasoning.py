"""One thinking dial, translated per backend."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# The scale, weakest to strongest. Index is the ordering.
LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

# The middle of the scale. A refused level steps toward it: a low level refused
# (a model that cannot disable thinking) steps up, a high one steps down.
_MID = LEVELS.index("medium")

# Token budget per level, used when the backend only understands budgets. 0
# ends thinking immediately; -1 means unrestricted (no budget sent).
BUDGETS: dict[str, int] = {
    "none": 0,
    "minimal": 128,
    "low": 512,
    "medium": 2048,
    "high": 6144,
    "xhigh": 16384,
    "max": -1,
}

# Nearest equivalent for backends with their own named scale.
EFFORT_NAME: dict[str, str] = {
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


@dataclass
class Caps:
    """What the loaded model's template can actually be told."""

    enable_thinking: bool = False  # boolean switch in the template
    effort: bool = False  # named level in the template
    budget: bool = True  # server-side --reasoning-budget always works
    # The named levels the template takes, as the server reads them off it;
    # empty where it says none, which is "every level, as before".
    levels: tuple[str, ...] = ()

    @classmethod
    def from_template(cls, template: str) -> Caps:
        t = (template or "").lower()
        return cls(
            enable_thinking="enable_thinking" in t,
            effort="reasoning_effort" in t or "thinking_effort" in t,
            budget=True,
        )

    @classmethod
    def from_props(cls, props: Any) -> Caps:
        """The caps off a llama-server's `/props` answer: the template, and the
        effort levels the server says the template takes
        (`chat_template_caps.reasoning_effort_levels`)."""
        props = props if isinstance(props, dict) else {}
        caps = cls.from_template(str(props.get("chat_template") or ""))
        said = props.get("chat_template_caps")
        said = (
            said.get("reasoning_effort_levels")
            if isinstance(said, dict)
            else None
        )
        if isinstance(said, list):
            caps.levels = tuple(
                e for e in said if isinstance(e, str) and e in LEVELS
            )
        return caps

    def describe(self) -> str:
        bits = []
        if self.effort:
            bits.append("named levels")
        if self.enable_thinking:
            bits.append("on/off")
        if self.budget:
            bits.append("token budget")
        return " + ".join(bits) if bits else "no reasoning support detected"


def parse(value: Any) -> str | None:
    """`normalize`, except that a word it does not know is None."""
    if value is None or isinstance(value, bool):
        return normalize(value)
    s = str(value).strip().lower()
    probe = normalize(s)
    if probe != "medium":
        return probe
    # "medium" is the fall-through AND a real answer; tell them apart by
    # whether the input is a known spelling or a number.
    if s in LEVELS or s in _ALIASES:
        return probe
    try:
        float(s)
    except ValueError:
        return None
    return probe


def normalize(value: Any) -> str:
    """Accept a level name, a number, or a bool and return a level."""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "medium" if value else "none"
    s = str(value).strip().lower()
    if s in LEVELS:
        return s
    aliases = _ALIASES
    if s in aliases:
        return aliases[s]
    return _from_number(s)


_ALIASES = {
    "off": "none",
    "no": "none",
    "false": "none",
    "0": "none",
    "on": "medium",
    "true": "medium",
    "yes": "medium",
    "xmax": "max",
    "extra": "xhigh",
    "extramax": "max",
    "unlimited": "max",
    "-1": "max",
    "auto": "medium",
}


def _from_number(s: str) -> str:
    """The numeric half of normalize: 1-10 scales, token counts, -1."""
    try:
        n = int(float(s))
    except ValueError:
        return "medium"
    if n < 0:
        return "max"
    if n == 0:
        return "none"
    if n <= 10:  # a 1-10 style dial
        return LEVELS[min(len(LEVELS) - 1, max(1, round(n * 6 / 10)))]
    # otherwise treat it as a raw token budget and find the nearest rung
    best = min(
        (k for k in BUDGETS if BUDGETS[k] > 0),
        key=lambda k: abs(BUDGETS[k] - n),
    )
    return best


def effective(settings: dict | None, remote: Any = None) -> str:
    """The level in force: the provider's own, else the global dial."""
    lvl = getattr(remote, "think", "") if remote is not None else ""
    if not lvl:
        lvl = (settings or {}).get("think", "none")
    return normalize(lvl)


SIDE_THINK = "low"
SIDE_HEADROOM = 4096


def side_call(settings: dict, answer_tokens: int, **extra) -> dict:
    """Settings for a call the user never typed: the session's own, at
    `SIDE_THINK`, with `answer_tokens` for the answer plus room to think."""
    return {
        **settings,
        **extra,
        "think": SIDE_THINK,
        "max_tokens": int(answer_tokens) + SIDE_HEADROOM,
    }


def turn_settings(
    settings: dict, remote: Any = None, override: dict | None = None
) -> dict:
    """Settings for one turn, with the provider's level and any override."""
    out = dict(settings)
    lvl = getattr(remote, "think", "") if remote is not None else ""
    if lvl:
        out["think"] = lvl
    if override:
        out.update(override)
    return out


_floor: dict[str, int] = {}
_ceiling: dict[str, int] = {}
_unsaid: list[tuple[str, str, str]] = []


def reset_steps() -> None:
    """Forget every remembered step."""
    _floor.clear()
    _ceiling.clear()
    _unsaid.clear()


def clamp(level: Any, key: str) -> str:
    """The level `key` will actually accept, given what it has refused."""
    i = LEVELS.index(normalize(level))
    lo = _floor.get(key, 0)
    hi = _ceiling.get(key, len(LEVELS) - 1)
    return LEVELS[max(lo, min(hi, i))]


def step(level: Any, key: str) -> str:
    """Record that `key` refused this level; return the next one to try."""
    frm = clamp(level, key)
    i = LEVELS.index(frm)
    if i < _MID:
        _floor[key] = max(_floor.get(key, 0), i + 1)
    elif i > 0:
        _ceiling[key] = min(_ceiling.get(key, len(LEVELS) - 1), i - 1)
    to = clamp(level, key)
    if to != frm:
        _unsaid.append((key, frm, to))
    return to


def take_unsaid() -> list[tuple[str, str, str]]:
    """The steps not yet announced, drained."""
    out = list(_unsaid)
    _unsaid.clear()
    return out


def nearest(level: Any, efforts) -> str:
    """The model's own effort level nearest `level`, from the levels the public
    list says it has (`scout.fact`'s `efforts`)."""
    lvl = normalize(level)
    have = [e for e in (efforts or ()) if e in LEVELS]
    if lvl == "none" or not have or lvl in have:
        return lvl
    i = LEVELS.index(lvl)
    return min(have, key=lambda e: (abs(LEVELS.index(e) - i), LEVELS.index(e)))


def explain(level: str, caps: Caps) -> str:
    """One line describing what this level will actually do here."""
    level = normalize(level)
    if level == "none":
        return "thinking off — answers directly"
    b = BUDGETS[level]
    budget = "unrestricted" if b < 0 else f"{b} tokens"
    how = []
    if caps.effort:
        how.append(f"effort={EFFORT_NAME[level]}")
    how.append(f"budget={budget}")
    note = ""
    if b < 0 or b >= 6144:
        note = "  ⚠ long silence before the answer on a slow local model"
    return f"{level} — {', '.join(how)}{note}"


def explain_hosted(level: str, cap: int = -1, owner: str = "") -> str:
    """What actually goes out to a hosted endpoint at this level."""
    level = normalize(level)
    src = f" (set by provider {owner})" if owner else ""
    if level == "none":
        return f"thinking off — reasoning_effort=none, no budget{src}"
    if cap and int(cap) > 0:
        room = f"max_tokens {int(cap):,} caps thinking and text together"
    else:
        room = "no max_tokens set — the provider's own default caps it"
    return f"reasoning_effort={EFFORT_NAME[level]}, no budget · {room}{src}"
