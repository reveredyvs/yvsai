"""Code goes to the reviewer and nothing else does. Code is source by extension
(`CODE_EXT`) and the configuration that decides security by its place
(`CODE_PATHS`).
"""

from __future__ import annotations

import difflib
import os
import re
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from yvsai.core import trace
from yvsai.core.security import snapshot
from yvsai.core.security.findings import Hunk, Owed, Store

CODE_EXT = frozenset(
    """
    .py .pyi .js .jsx .mjs .cjs .ts .tsx .go .rs .java .kt .kts .scala .c
    .h .cc .cpp .hpp .cs .rb .php .swift .m .mm .lua .pl .pm .r .dart .ex
    .exs .erl .hs .ml .clj .sh .bash .zsh .ps1 .bat .cmd .sql .tf .tfvars
    .hcl .vue .svelte .html .htm .xml .gradle .service .timer
    """.split()
)

# Matched at any depth and without case. A pattern with no `/` is a file name;
# `**/` is any number of folders.
CODE_PATHS = (
    "Dockerfile",
    "Dockerfile.*",
    "*.Dockerfile",
    "Containerfile",
    "Jenkinsfile",
    "Makefile",
    "Procfile",
    "Vagrantfile",
    "nginx.conf",
    "*.nginx",
    "Caddyfile",
    ".htaccess",
    ".envrc",
    "package.json",
    "pyproject.toml",
    "setup.cfg",
    ".gitignore",
    ".gitattributes",
    ".gitmodules",
    ".pre-commit-config.yaml",
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    ".gitlab-ci.yml",
    "docker-compose*.yml",
    "docker-compose*.yaml",
    "compose*.yaml",
    "compose*.yml",
    "k8s/**/*.yaml",
)

BINARY = "binary"
TOO_LARGE = "too large"
NOT_A_FILE = "not a regular file"
SUBMODULE = "submodule"

KEPT_MAX = 16 * 1024 * 1024


@dataclass(frozen=True)
class Unreviewable:
    """Code the turn changed that no review can read, and why."""

    path: str
    why: str


class TurnScope(NamedTuple):
    """What a review of one turn owes: the hunks to send, the code it cannot
    send, and the sentence saying why."""

    hunks: list[Hunk]
    unreviewable: list[Unreviewable]
    failed: str | None = None


def _glob(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("(?:^|.*/)" + "".join(out) + "$", re.IGNORECASE)


_CODE_RX = tuple(_glob(p) for p in CODE_PATHS)


def is_code(path: str, head: bytes | str | None = None) -> bool:
    """Whether a repo-relative path is code a reviewer is sent."""
    p = path.replace(os.sep, "/")
    ext = os.path.splitext(p.rsplit("/", 1)[-1])[1].lower()
    if ext in CODE_EXT or any(rx.match(p) for rx in _CODE_RX):
        return True
    if ext or head is None:
        return False
    return (head.encode() if isinstance(head, str) else head)[:2] == b"#!"


def _head(file: Path) -> bytes | None:
    """A regular file's first two bytes, or None."""
    try:
        return snapshot.read_regular(file, 2)[:2]
    except OSError:
        return None


def _rel(root: Path, path: str) -> str | None:
    """A path as a hunk names it: repo-relative and posix."""
    if not os.path.isabs(path):
        rel = os.path.normpath(path).replace(os.sep, "/")
        return None if rel.startswith("../") or rel == ".." else rel
    try:
        rel = Path(os.path.realpath(path)).relative_to(os.path.realpath(root))
    except ValueError:
        return None
    return rel.as_posix()


def _too_large(file: Path) -> bool:
    try:
        return os.stat(file).st_size > snapshot.MAX_UNTRACKED
    except OSError:
        return False


_AT_ONE = re.compile(r"@@ -1(?:,\d+)? |@@ -\d+(?:,\d+)? \+1(?:,\d+)? @@")


def _opens_a_script(h: Hunk) -> bool:
    """Whether the hunk shows `#!` on line 1 of either side, for a script the
    disk no longer says is one: deleted, or its `#!` taken off."""
    lines = h.text.split("\n")
    return (
        len(lines) > 1
        and bool(_AT_ONE.match(lines[0]))
        and lines[1][1:3] == "#!"
    )


def _stand_in(line: str) -> bool:
    return snapshot.is_placeholder(line) or snapshot.is_not_a_file(line)


def _placeholder_hunk(h: Hunk) -> bool:
    body = [x for x in h.text.split("\n")[1:] if x[:1] in ("+", "-")]
    return bool(body) and all(_stand_in(x[1:]) for x in body)


def _not_a_file(h: Hunk, file: Path) -> bool:
    """Whether the hunk's new side is the snapshot's stand-in for a path that
    is not a file, and the path is one on disk: a FIFO, a socket or a device.
    """
    if not h.added or not all(snapshot.is_not_a_file(a) for a in h.added):
        return False
    try:
        mode = os.lstat(file).st_mode
    except OSError:
        return False
    return not (stat.S_ISREG(mode) or stat.S_ISLNK(mode) or stat.S_ISDIR(mode))


def _left_out(h: Hunk) -> bool:
    return bool(h.added) and all(snapshot.is_placeholder(a) for a in h.added)


def _code_by_name_or_head(root: Path, path: str) -> bool:
    return is_code(path) or is_code(path, _head(root / path))


def _changes(
    root: Path,
    objects: Path | str,
    a: str,
    b: str,
    paths: list[str] | None = None,
) -> snapshot.Changes | str:
    """`snapshot.changes`, with each code path git called binary diffed again
    as text: an attribute outside the tree can still say `-diff`."""
    got = snapshot.try_changes(root, objects, a, b, paths)
    if isinstance(got, str):
        return got
    again = sorted(p for p in got.binary if _code_by_name_or_head(root, p))
    if not again:
        return got
    text = snapshot.changes(root, objects, a, b, again, text=True)
    if text is None:
        return got
    seen = {h.path for h in text.hunks}
    return snapshot.Changes(
        got.hunks + text.hunks,
        (got.binary - seen) | text.binary,
        got.submodules,
    )


def _sort(
    root: Path,
    hunks: list[Hunk],
    binary: set[str],
    *,
    store: Store,
    manual: bool,
    code_only: bool,
    submodules: frozenset[str] = frozenset(),
) -> TurnScope:
    """Markers out of the raw change, then the filters every caller shares."""
    code: dict[str, bool] = {}
    scripts = {h.path for h in hunks if _opens_a_script(h)}

    def coded(path: str) -> bool:
        if path not in code:
            code[path] = (
                is_code(path)
                or is_code(path, _head(root / path))
                or is_code(path, b"#!" if path in scripts else None)
            )
        return code[path]

    marked: dict[str, str] = {p: BINARY for p in binary if coded(p)}
    marked.update(dict.fromkeys(submodules, SUBMODULE))
    kept: list[Hunk] = []
    for h in hunks:
        if _left_out(h) and _too_large(root / h.path):
            if coded(h.path):
                marked.setdefault(h.path, TOO_LARGE)
            continue
        if _not_a_file(h, root / h.path):
            if coded(h.path):
                marked.setdefault(h.path, NOT_A_FILE)
            continue
        if (
            not h.added
            and _placeholder_hunk(h)
            and not os.path.lexists(root / h.path)
        ):
            continue
        if "\0" in h.text and coded(h.path):
            marked[h.path] = BINARY
            continue
        kept.append(h)
    kept = [h for h in kept if h.path not in marked]
    if code_only:
        kept = [h for h in kept if coded(h.path)]
    if not manual:
        aside = store.aside()
        kept = [
            h for h in kept if h.key not in aside and not store.reviewed(h.key)
        ]
    seen: set[str] = set()
    out = []
    for h in sorted(kept, key=lambda h: h.path):
        if h.key not in seen:
            seen.add(h.key)
            out.append(h)
    return TurnScope(
        out, [Unreviewable(p, why) for p, why in sorted(marked.items())]
    )


def turn_hunks(
    root: Path | str,
    objects: Path | str,
    start: str,
    end: str,
    store: Store,
    *,
    agent_paths: set[str] = frozenset(),
    manual: bool = False,
    code_only: bool = True,
    agent_base: str | None = None,
) -> TurnScope:
    """What a review of one turn owes, hunks in path order."""
    root = Path(root)
    got = _changes(root, objects, start, end)
    if isinstance(got, str):
        trace.event(
            "security_snapshot_failed",
            root=str(root),
            step="diff-tree",
            error=got[:300],
        )
        return TurnScope([], [], got)
    hunks, binary = list(got.hunks), set(got.binary)
    subs = set(got.submodules)
    agents = {r for r in (_rel(root, p) for p in agent_paths) if r}
    if agents and agent_base and agent_base != start:
        # From the base where it can be diffed; the turn's own hunks
        # for those paths stand where it cannot, rather than none at
        # all.
        based = _changes(root, objects, agent_base, end, sorted(agents))
        if not isinstance(based, str):
            hunks = [h for h in hunks if h.path not in agents] + based.hunks
            binary = (binary - agents) | based.binary
            subs |= based.submodules
    return _sort(
        root,
        hunks,
        binary,
        store=store,
        manual=manual,
        code_only=code_only,
        submodules=frozenset(subs),
    )


def _kept(root: Path, file: Path, added: tuple[str, ...]) -> str | None:
    """How much of what a hunk added the file still holds: `all`, `some` or
    `none` (the file gone is `none`); `NOT_A_FILE` or `TOO_LARGE` where what
    stands at the path is no text to look in, which is said."""
    try:
        if os.path.islink(file):
            real = Path(os.path.realpath(file))
            real.relative_to(os.path.realpath(root))
            file = real
        raw = snapshot.read_regular(file, KEPT_MAX)
    except FileNotFoundError:
        return "none"
    except (snapshot.NotAFile, ValueError):
        return NOT_A_FILE
    except OSError:
        return None
    if len(raw) > KEPT_MAX:
        return TOO_LARGE
    text = raw.decode("utf-8", "surrogateescape")
    have = {line.rstrip("\r") for line in text.split("\n")}
    held = sum(1 for a in added if a.rstrip("\r") in have)
    if held == len(added):
        return "all"
    return "some" if held else "none"


class _Sorted(NamedTuple):
    back: list[Hunk]
    settled: set[str]
    partial: list[Owed]
    lost: list[Owed]
    marked: list[tuple[Owed, str]]


def _sort_owed(root: Path, objects: Path | str, store: Store) -> _Sorted:
    """One diff per pair of trees, narrowed to the paths it owes."""
    pairs: dict[tuple[str, str], list[Owed]] = {}
    for o in store.owed():
        pairs.setdefault((o.start_tree, o.end_tree), []).append(o)
    out = _Sorted([], set(), [], [], [])
    for (a, b), items in pairs.items():
        got = snapshot.diff_or_none(
            root, objects, a, b, sorted({o.path for o in items})
        )
        if got is None:
            out.lost.extend(items)
            continue
        by_key = {h.key: h for h in got}
        for o in items:
            h = by_key.get(o.key)
            if h is None:
                out.lost.append(o)
                continue
            kept = _kept(root, root / h.path, h.added)
            if kept == "all":
                out.back.append(h)
            elif kept == "some":
                out.partial.append(o)
            elif kept == "none":
                out.settled.add(o.key)
            elif kept is not None:
                out.marked.append((o, kept))
    return out


def owed_hunks(
    root: Path | str,
    objects: Path | str,
    store: Store,
    *,
    now: str | None = None,
) -> TurnScope:
    """The hunks earlier reviews could not read, for sending again."""
    root = Path(root)
    found = _sort_owed(root, objects, store)
    store.paid(found.settled)
    back = list(found.back)
    marks = [Unreviewable(o.path, why) for o, why in found.marked]
    failed: str | None = None
    if found.partial and now is None:
        now = snapshot.take(root, objects)
        if now is None:
            failed = snapshot.last_refusal() or "the snapshot failed"
    if not found.partial or now is None:
        return TurnScope(back, marks, failed)
    by_start: dict[str, list[Owed]] = {}
    for o in found.partial:
        by_start.setdefault(o.start_tree, []).append(o)
    for start, items in by_start.items():
        got = _changes(
            root, objects, start, now, sorted({o.path for o in items})
        )
        if isinstance(got, str):
            failed = got
            continue
        fresh = _sort(
            root,
            got.hunks,
            got.binary,
            store=store,
            manual=False,
            code_only=False,
            submodules=got.submodules,
        )
        store.owe([Owed(h.key, h.path, start, now) for h in fresh.hunks])
        said = {u.path for u in fresh.unreviewable}
        store.paid({o.key for o in items if o.path not in said})
        back += fresh.hunks
        marks += fresh.unreviewable
    return TurnScope(
        sorted(back, key=lambda h: h.path),
        sorted(set(marks), key=lambda u: u.path),
        failed,
    )


def lost(root: Path | str, objects: Path | str, store: Store) -> list[Owed]:
    """Owed hunks that can never come back."""
    return _sort_owed(Path(root), objects, store).lost


class Ledger:
    """Outside a repository, the file tools' before-texts for one turn."""

    def __init__(self, root: Path | str | None = None):
        self.root = Path(os.path.realpath(root)) if root else None
        self._before: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def before(self, path: str, text: str | None) -> None:
        full = os.path.abspath(os.path.expanduser(str(path)))
        with self._lock:
            self._before.setdefault(full, text)

    def clear(self) -> None:
        with self._lock:
            self._before.clear()

    def _name(self, full: str) -> str:
        if self.root is not None:
            try:
                return (
                    Path(os.path.realpath(full))
                    .relative_to(self.root)
                    .as_posix()
                )
            except ValueError:
                pass
        return full

    def _scan(self) -> tuple[list[Hunk], set[str], list[str]]:
        """The hunks; the paths whose text holds a NUL, which carry none, since
        difflib would diff them and a review is no place for one; and a
        sentence for each file that could not be read."""
        with self._lock:
            items = sorted(self._before.items())
        out: list[Hunk] = []
        nul: set[str] = set()
        unread: list[str] = []
        for full, old in items:
            # Through a link, since the tool wrote through one, but
            # never waiting on a FIFO's open nor reading without
            # limit (M3).
            try:
                raw = snapshot.read_regular(full, KEPT_MAX, follow=True)
            except FileNotFoundError:
                raw = None
            except OSError as e:
                unread.append(
                    f"could not read {self._name(full)}: {e.strerror or e}"
                )
                continue
            if raw is not None and len(raw) > KEPT_MAX:
                unread.append(f"could not read {self._name(full)}: too large")
                continue
            now = None if raw is None else _text(raw)
            if old == now:
                continue
            name = self._name(full)
            if "\0" in (old or "") or "\0" in (now or ""):
                nul.add(name)
                continue
            lines = list(
                difflib.unified_diff(
                    _lines(old), _lines(now), "a", "b", n=3, lineterm=""
                )
            )[2:]
            i = 0
            while i < len(lines):
                hunk, i = snapshot.read_hunk(lines, i, name)
                if hunk is not None:
                    out.append(hunk)
        return out, nul, unread

    def hunks(self) -> list[Hunk]:
        return self._scan()[0]

    def turn(
        self, store: Store, *, manual: bool = False, code_only: bool = True
    ) -> TurnScope:
        hunks, nul, unread = self._scan()
        got = _sort(
            self.root or Path("/"),
            hunks,
            nul,
            store=store,
            manual=manual,
            code_only=code_only,
        )
        return got._replace(failed="; ".join(unread) or None)


def _text(raw: bytes) -> str:
    """A file's bytes as the text `open()` gave the ledger before: utf-8 with
    surrogateescape, and its newlines made ` `, which is what the before-text
    the tools kept went through."""
    text = raw.decode("utf-8", "surrogateescape")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _lines(text: str | None) -> list[str]:
    if not text:
        return []
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    return lines
