"""Undo what the memory pass did, and let it read the conversations again."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from yvsai.core.dream import state
from yvsai.core.dream.consolidate import AUTHOR, _when
from yvsai.store.pages import parse_page

_WROTE = re.compile(r"^wrote (\S+)$")
# A section or a History line says what it changed after the name: "edited x
# (section Cause)", "edited x (history)".
_EDITED = re.compile(r"^edited (\S+)(?: \((?:section .+|history)\))?$")
_RENAMED = re.compile(r"^renamed (\S+) → (\S+) \(\d+ links?\)$")
_FORGOT = re.compile(r"^forgot (\S+) — ")
# `updated` is written to the second and `read_at` is not, so a page the pass
# wrote in the second its read began compares a fraction early.
_SLACK = 2.0


class Busy(Exception):
    """A pass holds the project's lock."""


@dataclass
class Plan:
    records: list[Path] = field(default_factory=list)
    renames: list[tuple[str, str]] = field(default_factory=list)
    created: set[str] = field(default_factory=set)
    touched: list[str] = field(default_factory=list)
    # The pages whose text the pass wrote, by their first name
    changed: set[str] = field(default_factory=set)
    forgotten: dict[str, dict] = field(default_factory=dict)
    waiting: int = 0
    marks: int = 0
    cutoff: float | None = None

    @property
    def written(self) -> int:
        return len(self.created)

    @property
    def edited(self) -> int:
        return len(
            [
                n
                for n in self.touched
                if n in self.changed and n not in self.created
            ]
        )

    @property
    def renamed(self) -> int:
        return len(self.renames)

    @property
    def forgotten_n(self) -> int:
        return len(self.forgotten)

    # The card reads these four as one tuple; `forgotten` is the dict.
    def counts(self) -> tuple[int, int, int, int]:
        return (self.written, self.edited, self.renamed, self.forgotten_n)

    def empty(self) -> bool:
        return not (
            self.records or self.touched or self.forgotten or self.marks
        )


def _records(scope: str) -> list[tuple[Path, dict]]:
    """Every record the pass left, inbox and `done/`, in the order its files
    were last written."""
    import json

    out = []
    base = state.dream_dir(scope)
    for sub in ("inbox", "done"):
        d = base / sub
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if p.suffix != ".json" or not p.is_file():
                continue
            try:
                out.append((p, json.loads(p.read_text())))
            except Exception:  # noqa: BLE001
                continue
    out.sort(key=lambda t: (t[0].stat().st_mtime, t[0].name))
    return out


def plan(scope: str) -> Plan:
    """What an undo would do, read off the records, nothing moved."""
    p = Plan()
    origin: dict[str, str] = {}
    seen: set[str] = set()
    reads = []
    for path, record in _records(scope):
        p.records.append(path)
        if path.parent.name == "inbox":
            p.waiting += len(record.get("cands") or [])
        if isinstance(record.get("read_at"), (int, float)):
            reads.append(float(record["read_at"]))
        for entry in record.get("decisions") or []:
            for line in entry.get("result") or []:
                _note(p, str(line), entry, origin, seen)
    p.cutoff = min(reads) if reads else None
    p.marks = len(state.load(scope).get("read") or {})
    return p


def _note(p: Plan, line: str, entry: dict, origin: dict, seen: set) -> None:
    if m := _RENAMED.match(line):
        old, new = m.group(1), m.group(2)
        if (old, new) not in p.renames:
            p.renames.append((old, new))
        first = origin.get(old, old)
        origin[new] = first
        if first not in seen:
            seen.add(first)
            p.touched.append(first)
        return
    if m := _WROTE.match(line):
        name = origin.get(m.group(1), m.group(1))
        p.changed.add(name)
        if name not in seen:
            seen.add(name)
            p.created.add(name)
            p.touched.append(name)
        return
    if m := _EDITED.match(line):
        name = origin.get(m.group(1), m.group(1))
        p.changed.add(name)
        if name not in seen:
            seen.add(name)
            p.touched.append(name)
        return
    if m := _FORGOT.match(line):
        p.forgotten.setdefault(m.group(1), entry)


def _ours(page, cutoff: float | None) -> bool:
    if str(page.meta.get("author", "") or "") != AUTHOR:
        return False
    if cutoff is None:
        return False
    when = _when(str(page.meta.get("updated", "") or ""))
    return when is not None and when >= cutoff - _SLACK


def undo(scope: str, mem, p: Plan | None = None) -> list[str]:
    from yvsai.core import identity, trace

    if not state.take_lock(scope, identity.whoami()):
        raise Busy(scope)
    try:
        p = plan(scope) if p is None else p
        if p.empty():
            return []
        lines: list[str] = []
        for old, new in reversed(p.renames):
            _unrename(mem, old, new, lines)
        for name, entry in p.forgotten.items():
            _unforget(mem, name, entry, lines)
        for name in p.touched:
            _restore(mem, name, p, lines)
        for path in p.records:
            path.unlink(missing_ok=True)
        st = state.load(scope)
        for key in (
            "read",
            "aside",
            "strikes",
            "caught_up",
            "held_local",
            "retry_after",
            "last_error",
        ):
            st.pop(key, None)
        state.save(scope, st)
        trace.event(
            "dream_undo",
            scope=scope,
            records=len(p.records),
            pages=lines,
            marks=p.marks,
        )
        if hasattr(mem, "refresh_snapshot"):
            mem.refresh_snapshot()
        return lines
    finally:
        state.release_lock(scope)


def _stored(mem, name: str):
    store, page = mem._store_and_page(name)
    return store, page


def _unrename(mem, old: str, new: str, lines: list[str]) -> None:
    store, page = _stored(mem, new)
    if page is None or _stored(mem, old)[1] is not None:
        return
    try:
        mem.rename(new, old)
    except ValueError as e:
        lines.append(f"left {new}: could not rename it back ({e})")
        return
    lines.append(f"renamed {new} back to {old}")


def _unforget(mem, name: str, entry: dict, lines: list[str]) -> None:
    if _stored(mem, name)[1] is not None:
        return
    text = str(entry.get("page", "") or "")
    if not text:
        lines.append(f"could not bring back {name}: the record kept no page")
        return
    page = parse_page(text)
    store = (
        mem.global_store
        if entry.get("store") == "global" or mem.project_store is None
        else mem.project_store
    )
    store._atomic_write(store.path(name), text)
    scope = "global" if store is mem.global_store else mem.scope
    mem._reindex(store, name, scope)
    mem._embed_page(name, page, str(page.meta.get("description", "") or ""))
    mem._restamp()
    lines.append(f"brought back {name}")


def _restore(mem, name: str, p: Plan, lines: list[str]) -> None:
    store, page = _stored(mem, name)
    if page is None:
        return
    if not _ours(page, p.cutoff):
        if name in p.changed:
            lines.append(f"left {name}: it was changed since the pass")
        return
    prior = next(
        (v for v in store.versions(name) if not _ours(v, p.cutoff)), None
    )
    if prior is not None:
        version = int(str(prior.meta.get("version", "0") or "0"))
        if version and mem.restore(name, version):
            updated = str(prior.meta.get("updated", "") or "")[:10]
            lines.append(f"restored {name} to its text of {updated}")
            return
    if name in p.created:
        mem.forget(name)
        lines.append(f"deleted {name}")
        return
    lines.append(
        f"kept {name} as the pass left it: no earlier version of it was kept"
    )
