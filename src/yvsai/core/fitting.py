"""Whether a conversation fits where you are, and where else it would go."""

from __future__ import annotations

import re
from dataclasses import dataclass

from yvsai.core.ask import MAX_OPTIONS
from yvsai.mcp.manager import usable_window


def usable(window: int) -> int:
    """How much of a window a conversation may actually occupy."""
    return usable_window(int(window or 0))


def fits(need: int, window: int) -> bool | None:
    """True, False, or None for "the endpoint never said"."""
    if not window or window <= 0:
        return None
    return int(need) <= usable(window)


@dataclass(frozen=True)
class Fit:
    provider: str
    model: str
    window: int
    certain: bool  # False for a window nobody published

    @property
    def ref(self) -> str:
        """`provider:model`: what /model and subagent_spawn both take."""
        return f"{self.provider}:{self.model}"


def candidates(need: int, providers: dict) -> list[Fit]:
    """Everywhere this conversation would go, roomiest first."""
    sure: list[Fit] = []
    maybe: list[Fit] = []
    for name, p in sorted((providers or {}).items()):
        listed = list(getattr(p, "models", None) or [])
        if not listed and getattr(p, "model", ""):
            listed = [p.model]
        for mdl in listed:
            try:
                w = int(p.window(mdl) or 0)
            except Exception:  # noqa: BLE001
                w = 0
            verdict = fits(need, w)
            if verdict is True:
                sure.append(Fit(name, mdl, w, True))
            elif verdict is None:
                maybe.append(Fit(name, mdl, 0, False))
    sure.sort(key=lambda f: -f.window)
    return sure + maybe


# What a provider says when the prompt is too big.
_OVERFLOW = (
    # llama.cpp: request (189599 tokens) exceeds the available context size
    # (32768 tokens), try increasing it
    re.compile(r"exceeds?\s+the\s+available\s+context\s+size\s*\((\d+)", re.I),
    # OpenAI: This model's maximum context length is 128000 tokens,
    # however…
    re.compile(r"maximum\s+context\s+length\s+is\s+(\d+)", re.I),
    re.compile(r"tokens\s*>\s*(\d+)\s*maximum", re.I),
)


def overflow_limit(text: str) -> int | None:
    """The window a provider just refused a request against, or None."""
    s = str(text or "")
    for pat in _OVERFLOW:
        if m := pat.search(s):
            try:
                n = int(m.group(1))
            except (TypeError, ValueError):
                continue
            if n > 0:
                return n
    return None


_SENT = (
    re.compile(r"request\s*\((\d+)\s+tokens\)\s+exceeds?", re.I),
    re.compile(r"you\s+requested\s+(\d+)\s+tokens", re.I),
    re.compile(r"(\d+)\s+tokens\s*>\s*\d+\s*maximum", re.I),
)


def overflow_sent(text: str) -> int | None:
    """How many tokens the provider counted in a request it refused for its
    size, or None."""
    s = str(text or "")
    for pat in _SENT:
        if m := pat.search(s):
            n = int(m.group(1))
            if n > 0:
                return n
    return None


# What the modal offers. Four options is the ceiling and Other is added for
# free, so the list is the answers worth naming rather than every answer.
COMPACT = "Compact this conversation"
FRESH = "Start fresh"
STOP = "Do nothing"


def overflow_question(
    need: int, limit: int, cands: list, saved: str = ""
) -> tuple:
    """(question, options, label -> action) for one that will not fit."""
    from yvsai.core.ask import Option

    where = f"{limit:,}" if limit else "the current window"
    head = (
        f"This conversation is about {need:,} tokens and the model you are "
        f"on holds {where}."
    )
    opts: list = []
    actions: dict[str, str] = {}
    if saved:
        label = f"Switch back to {saved}"
        opts.append(
            Option(label, "the model it was written against — it fit there")
        )
        actions[label] = saved
    for c in cands:
        if len(opts) >= 3:
            break
        if saved and c.ref == saved:
            continue
        label = f"Switch to {c.ref}"
        opts.append(
            Option(
                label,
                f"holds {c.window:,} tokens"
                if c.certain
                else "window not published by that endpoint — it may fit",
            )
        )
        actions[label] = c.ref
    opts.append(
        Option(COMPACT, "summarise the older turns. This cannot be undone")
    )
    actions[COMPACT] = "compact"
    # Always.
    if len(opts) >= MAX_OPTIONS:
        opts = opts[: MAX_OPTIONS - 1]
    opts.append(Option(STOP, "change nothing — the next message may fail"))
    actions[STOP] = "stop"
    return head, opts, {o.label: actions[o.label] for o in opts}
