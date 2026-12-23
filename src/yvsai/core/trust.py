"""Everything else works; the model still reads the folder's files with its
tools, where they arrive as data.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from yvsai import paths

FORMAT = 1
# The most of the file read. A line a folder; a file past this is not one this
# program wrote.
MAX_BYTES = 1 << 20
SEED_BUDGET = 50_000
# A folder with more entries than this is looked in by name, never listed.
DIR_CAP = 5_000

README = (
    "The folders whose own files yvsai reads into the model's prompt: "
    "each one's instructions files (AGENTS.md, CLAUDE.md and the like), "
    "its .yvsai/workflows and its plugin suggestions. A folder covers "
    "the folders under it, except the home folder and /, which cover only "
    "themselves. Written by /trust and the card a terminal shows in a "
    "folder nobody trusted."
)

_lock = threading.Lock()
_said: set[str] = set()

_asking = False
_folder = ""
_here = True

# Told the new answer when a retake moves it: the terminal keeps the
# `project_doc` tool beside the file it reads (`commands/trust.py`).
on_change: Callable[[bool], None] | None = None


def _real(folder) -> str:
    return os.path.realpath(os.path.expanduser(str(folder)))


def _shown(p) -> str:
    home = _real("~")
    s = str(p)
    if s == home:
        return "~"
    if s.startswith(home + os.sep):
        return "~" + s[len(home) :]
    return s


def _read() -> tuple[list[str] | None, str]:
    """`(folders, problem)`: None for no file at all, and every folder trusted
    otherwise."""
    f = paths.trusted_file()
    bad = (
        f"{_shown(f)} could not be read as a list of folders, so nothing "
        f"is trusted and every folder asks again; /trust on writes it afresh"
    )
    try:
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, ""
    except OSError:
        return [], bad
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return [], bad
            raw = fh.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return [], bad
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return [], bad
    folders = data.get("folders") if isinstance(data, dict) else None
    if not isinstance(folders, list) or not all(
        isinstance(x, str) for x in folders
    ):
        return [], bad
    # Every entry is written absolute.
    return [os.path.normpath(x) for x in folders if os.path.isabs(x)], ""


def _write(folders: list[str]) -> None:
    """The whole file, atomically: a fresh name made with O_EXCL beside it,
    renamed over it."""
    from yvsai.store import config_io

    f = paths.trusted_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    text = config_io.dumps(
        {"version": FORMAT, "folders": sorted(set(folders))}, README
    )
    fd, tmp = tempfile.mkstemp(dir=f.parent, prefix=f".{f.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), paths.FILE_MODE)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, f)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _covering(p: str, folders: list[str]) -> str:
    """The entry that trusts real path `p`, or ""."""
    if p in folders:
        return p
    only_itself = (_real("~"), os.sep)
    here = Path(p)
    for f in folders:
        if f in only_itself:
            continue
        if Path(f) in here.parents:
            return f
    return ""


def folders() -> list[str]:
    """Every folder trusted, as the file holds them."""
    got, _ = _read()
    return list(got or [])


def covered_by(folder) -> str:
    """The trusted folder that covers `folder` or "" where none does."""
    got, _ = _read()
    return _covering(_real(folder), got or [])


def trusted(folder) -> bool:
    """Whether `folder`'s own files may be read into the prompt."""
    return bool(covered_by(folder))


def trust(folder) -> bool:
    """Trust `folder`."""
    p = _real(folder)
    with _lock:
        got, _ = _read()
        have = list(got or [])
        if _covering(p, have):
            return False
        _write(have + [p])
    return True


def untrust(folder) -> bool:
    """Stop trusting `folder`."""
    p = _real(folder)
    with _lock:
        got, _ = _read()
        have = list(got or [])
        if p not in have:
            return False
        _write([f for f in have if f != p])
    return True


def problem() -> str:
    """Why the file trusts nothing, the first time it is asked, else ""."""
    _, why = _read()
    if not why or why in _said:
        return ""
    _said.add(why)
    return why


def _fold(part: str) -> str:
    """One path component as `paths._safe_scope` folds it."""
    return "".join(c if (c.isalnum() or c in "._-") else "-" for c in part)


def _listing(
    d: str, seen: dict, budget: list[int]
) -> list[tuple[str, str]] | None:
    """`(folded name, path)` of every folder in `d`, listed once for every name
    the seed reads back: the names share their first folders, the home folder
    above all."""
    if d in seen:
        return seen[d]
    out: list[tuple[str, str]] | None = []
    if budget[0] > 0:
        try:
            with os.scandir(d) as it:
                for n, e in enumerate(it, 1):
                    budget[0] -= 1
                    if n > DIR_CAP:
                        out = None
                        break
                    if budget[0] <= 0:
                        break
                    try:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    if f := _fold(e.name):
                        out.append((f, e.path))
        except OSError:
            pass
    seen[d] = out
    return out


def _named(d: str, rest: str) -> list[tuple[str, str]]:
    """A name that folded a space or another character is not found this way,
    and is asked."""
    out: list[tuple[str, str]] = []
    cuts = [i for i, c in enumerate(rest) if c == "-"] + [len(rest)]
    for i in cuts:
        part = rest[:i]
        if not part or part in (".", ".."):
            continue
        p = os.path.join(d, part)
        try:
            if stat.S_ISDIR(os.lstat(p).st_mode):
                out.append((part, p))
        except OSError:
            continue
    return out


def _unfold(name: str, budget: list[int], seen: dict) -> list[str]:
    """Every folder on this disk whose path folds to `name`, two at most: past
    one there is no answer to give."""
    hits: list[str] = []

    def walk(d: str, rest: str) -> None:
        listed = _listing(d, seen, budget)
        for f, path in listed if listed is not None else _named(d, rest):
            if len(hits) > 1:
                return
            if rest == f:
                hits.append(path)
            elif rest.startswith(f + "-"):
                walk(path, rest[len(f) + 1 :])

    walk(os.sep, name)
    return [h for h in hits if paths._safe_scope(h) == name]


def _ran_in() -> list[str]:
    """The folders a terminal of this home opened in or ended a turn in, read
    back off the cache's folded names (see the module docstring)."""
    names: set[str] = set()
    for where in ("roster", "world"):
        try:
            with os.scandir(paths.cache_dir() / where) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        names.add(e.name)
        except OSError:
            continue
    state = _real(paths.home())
    budget = [SEED_BUDGET]
    seen: dict = {}
    out: set[str] = set()
    for name in sorted(names):
        hits = _unfold(name, budget, seen)
        if len(hits) != 1:
            continue
        p = _real(hits[0])
        if p == state or p.startswith(state + os.sep):
            continue
        out.add(p)
    return sorted(out)


def seed_once() -> list[str] | None:
    """An empty list is written too, so the seed runs once."""
    with _lock:
        if os.path.lexists(paths.trusted_file()):
            return None
        found = _ran_in()
        _write(found)
    return found


def install(env=None, folder=None) -> list[str] | None:
    """Take this process's answer: whether it asks, the folder it works in, and
    whether that folder is trusted."""
    global _asking, _folder, _here
    env = os.environ if env is None else env
    _asking = not env.get("YVSAI_NO_TRUST")
    _folder = _real(folder or os.getcwd())
    _here = not _asking
    seeded = None
    if _asking:
        try:
            seeded = seed_once()
        except OSError:
            seeded = None
    _here = (not _asking) or trusted(_folder)
    return seeded


# The word a launch carries to a child: its terminal asks.
ASKS = "YVSAI_TRUST_ASKS"


def launch_env(env=None) -> dict:
    """The environment a child is started with."""
    out = dict(os.environ if env is None else env)
    if _asking:
        out[ASKS] = "1"
    else:
        out.pop(ASKS, None)
    return out


def inherit(env=None, folder=None) -> None:
    """A child's answer: whether the terminal that started it asks, and if so
    whether this child's folder is trusted, read off the file with no card and
    no seed."""
    global _asking, _folder, _here
    env = os.environ if env is None else env
    _asking = bool(env.get(ASKS)) and not env.get("YVSAI_NO_TRUST")
    _folder = _real(folder or os.getcwd())
    _here = (not _asking) or trusted(_folder)


def asking() -> bool:
    """Whether this process asks before it reads a folder's own files."""
    return _asking


def folder() -> str:
    """The folder this process's answer is about."""
    return _folder


def retake() -> bool:
    """Take the answer again, at a cold point; whoever listens is told where it
    moved."""
    global _here
    was = _here
    _here = (not _asking) or trusted(_folder)
    if _here != was and on_change is not None:
        try:
            on_change(_here)
        except Exception:  # noqa: BLE001
            pass
    return _here


def withheld(folder=None) -> bool:
    """Whether this process keeps `folder`'s own files out of the prompt: its
    own folder by the answer it works with, any other by the file."""
    if not _asking:
        return False
    if folder is None:
        return not _here
    p = _real(folder)
    if p == _folder:
        return not _here
    return not trusted(p)
