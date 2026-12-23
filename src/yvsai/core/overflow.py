"""A tool result too large for the window, kept whole on disk."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from yvsai.core import backend
from yvsai.core import provenance

# What a single tool result may occupy before it spills.
LIMIT = 20_000

# What the model reads when it does spill.
BUDGET = 4_000

SUCCESS_BUDGET = 1_500

# How many spill files survive.
KEEP_FILES = 60

# Tools whose result IS the instruction. Same for the other
# instruction-carrying tools: their content is guidance, not reference data.
NEVER_SPILL = frozenset(
    {
        "skill_load",
        "skill_list",
        "skill_draft",
        "agent_type_draft",
        "memory_view",
        "memory_list",
        "goal",
        "todo",
        "session_search",
        "read_file",
    }
)

_FAILED = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?(error|blocked|stopped)\b", re.I)


def looks_failed(text: str) -> bool:
    """Did this result go wrong?"""
    return bool(_FAILED.match(str(text or "")))


def excerpt(text: str, failed: bool, budget: int = BUDGET) -> str:
    """The part of a long result worth reading."""
    s = str(text or "")
    if len(s) <= budget:
        return s
    if not failed:
        return s[:budget]
    head, _, rest = s.partition("\n")
    head = head[:200]
    room = max(0, budget - len(head) - 1)
    return f"{head}\n{rest[-room:]}" if room else head


def spill_note(path: str, cut: int) -> str:
    """What rides on a spilled result."""
    return provenance.system_note(
        f"\n[System: {cut:,} more characters in {path} — grep or sed "
        f"that file for what you need rather than reading it whole.]",
        kind="spill",
    )


# The spill note is a real nonce'd harness container. `wrap()` runs `_defang`
# over its body. It is harness text appended to the tool's output.
_SPILL_OPEN = re.compile(
    r'\n<system_note_[0-9a-fA-F]+\b[^>]*\bkind="spill"[^>]*>'
)


def spill_start(text: str, *, since: int | None) -> int | None:
    """Where an appended spill note begins in a result, or None."""
    s = str(text or "")
    last = None
    for m in _SPILL_OPEN.finditer(s):
        last = m
    if last is None:
        return None
    nonce = re.match(r"\n<system_note_([0-9a-fA-F]+)", last.group(0))
    close = f"</system_note_{nonce.group(1)}>" if nonce else ""
    k = s.find(close, last.end()) if close else -1
    if k < 0 or not provenance.issued(
        s[last.start() + 1 : k + len(close)], since
    ):
        return None
    return last.start()


def results_dir() -> Path:
    d = Path(backend.spill_dir())
    backend.active().mkdir(str(d))
    return d


def prune(root: Path, keep: int = KEEP_FILES) -> None:
    """Drop all but the newest `keep`."""
    try:
        fs = backend.active()
        names = sorted(n for n in fs.list(str(root)) if n.endswith(".txt"))
    except OSError:
        return
    for name in names[: max(0, len(names) - keep)]:
        fs.remove(str(root / name))


def apply(tool: str, text: str) -> str:
    """The result the model sees."""
    s = str(text or "")
    if len(s) <= LIMIT or str(tool or "") in NEVER_SPILL:
        return s
    failed = looks_failed(s)
    shown = excerpt(s, failed, BUDGET if failed else SUCCESS_BUDGET)
    # The program's own answer may hold containers, and a cut through one
    # is a container the history door no longer recognises
    if not failed and not provenance.wraps(tool):
        shown = provenance.cut_head(s, SUCCESS_BUDGET)
    safe = re.sub(r"[^a-z0-9_-]+", "-", str(tool or "tool").lower())[:40]
    try:
        root = results_dir()
        # Wall clock and pid, like the job logs: two results in the
        # same millisecond from two processes must not take the same
        # name.
        stamp = f"{int(time.time() * 1000)}-{os.getpid()}"
        target = root / f"{safe}-{stamp}.txt"
        backend.active().write(str(target), s.encode("utf-8", "replace"))
        prune(root, KEEP_FILES)
        return shown + spill_note(str(target), len(s) - len(shown))
    except OSError:
        return shown + (
            f"\n[{len(s) - len(shown):,} more characters were produced and "
            f"could not be written to disk — narrow the command and run it "
            f"again.]"
        )
