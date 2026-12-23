"""Installed plugins: `installed.json` and the cache their files live in."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from yvsai import paths
from yvsai.store import config_io

_HEADER = """yvsai — the plugins installed here, written by /plugin and
plugin_install. Each record names the pinned folder under cache/ its files
are read from and whether it is on; what it RUNS was shown on its card."""

# One folder name: a market, a plugin, a version. A market's name comes off a
# stranger's marketplace file, and this is where it becomes a path.
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_PIN = re.compile(r"[0-9a-f]{12,}")
_MARKS = ".in_use"
_STAGE = ".incoming-"


@dataclass
class Installed:
    id: str  # "<market>/<name>"
    market: str
    name: str
    source: dict  # asdict(Pinned)
    version: str
    path: Path  # cache/<market>/<name>/<sha12>
    enabled: bool = True
    fenced: bool = True
    runs: str = ""  # digest
    runs_list: list[str] = field(default_factory=list)
    runs_format: int = 0
    off_in: list[str] = field(default_factory=list)  # project scopes off
    only_in: list[str] = field(default_factory=list)
    skipped: str = ""  # a declined version
    config_keys: list[str] = field(default_factory=list)
    installed_at: float = 0.0
    updated_at: float = 0.0


skipped_on_load: list[str] = []

# Plans read off version folders, by path.
_plans: dict[str, object] = {}

_verdicts: dict[tuple[str, str, bool], bool] = {}


def _file() -> Path:
    return paths.plugins_dir() / "installed.json"


def _cache() -> Path:
    return paths.plugins_dir() / "cache"


def _read(fresh: bool = False) -> tuple[dict, bool]:
    """The raw records, and whether the file could be read at all: one that
    exists and does not parse is not an empty list, and a prune that took it
    for one would delete every plugin's files."""
    global _cached
    f = _file()
    try:
        st = f.stat()
    except FileNotFoundError:
        return {}, True
    except OSError:
        return {}, False
    key = (str(f), st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    if not fresh and _cached is not None and _cached[0] == key:
        return _cached[1], _cached[2]
    recs, ok = _parse(f)
    _cached = (key, recs, ok)
    return recs, ok


def _parse(f: Path) -> tuple[dict, bool]:
    """The one place the list is read off the disk."""
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    recs = data.get("plugins", {})
    return (recs, True) if isinstance(recs, dict) else ({}, False)


_cached: tuple | None = None


def load() -> dict[str, Installed]:
    """Every readable record, keyed by id, in the file's order."""
    skipped_on_load.clear()
    recs, ok = _read()
    if not ok:
        skipped_on_load.append(
            f"{_file()} does not parse, so no plugin in it was read"
        )
    out: dict[str, Installed] = {}
    for key, rec in recs.items():
        said: list[str] = []
        try:
            inst = _from_record(str(key), rec, said)
        except ValueError as e:
            skipped_on_load.append(f"plugin {key}: {e}")
            continue
        skipped_on_load.extend(f"plugin {key}: {s}" for s in said)
        out[inst.id] = inst
    return out


def save(items: dict[str, Installed]) -> None:
    """Write the whole list, atomically and owner-only (`config_io`)."""
    global _cached
    recs, ok = _read(fresh=True)
    if not ok:
        raise ValueError(
            f"{_file()} does not parse, so it is left as it is — fix or "
            f"remove it, then install again"
        )
    plugins: dict = {}
    for key, rec in recs.items():
        if key in items:
            plugins[key] = _record(items[key])
            continue
        try:
            _from_record(str(key), rec, [])
        except ValueError:
            plugins[key] = rec
    for inst in items.values():
        plugins.setdefault(inst.id, _record(inst))
    try:
        config_io.save(
            _file(), {"version": 1, "plugins": plugins}, header=_HEADER
        )
    finally:
        _cached = None


def _record(inst: Installed) -> dict:
    d = dataclasses.asdict(inst)
    d.pop("id")
    if not d["only_in"]:
        d.pop("only_in")
    if _keep_lines(inst.runs, inst.runs_list):
        d.pop("runs_list")
    elif not d["runs_list"]:
        d.pop("runs_list")
    # Relative to the plugins folder, so a state home that moves takes its
    # plugins with it; load() reads an absolute one too.
    try:
        d["path"] = inst.path.relative_to(paths.plugins_dir()).as_posix()
    except ValueError:
        d["path"] = str(inst.path)
    return d


def _lines_file(digest: str) -> Path | None:
    if not isinstance(digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", digest
    ):
        return None
    return paths.plugins_dir() / "runs" / f"{digest}.json"


def _read_lines(digest: str) -> list[str]:
    from yvsai.store.plugins.runs import digest_of

    f = _lines_file(digest)
    if f is None:
        return []
    try:
        lines = json.loads(f.read_bytes())
    except (OSError, ValueError):
        return []
    if not isinstance(lines, list) or not all(
        isinstance(x, str) for x in lines
    ):
        return []
    return lines if digest_of(lines) == digest else []


def _keep_lines(digest: str, lines) -> bool:
    """Write `lines` as `digest`'s file unless it is there already; True when
    the file holds them, so a record may leave them out."""
    from yvsai.store.plugins.runs import digest_of

    f = _lines_file(digest)
    if f is None or not lines or digest_of(lines) != digest:
        return False
    if _read_lines(digest):
        return True
    tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
    try:
        _mkdirs(f.parent)
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
        )
        try:
            os.write(fd, json.dumps(list(lines), ensure_ascii=False).encode())
        finally:
            os.close(fd)
        os.replace(tmp, f)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    return True


def approved_lines(inst: Installed) -> list[str]:
    """The lines `inst`'s digest was taken over, for a card to diff against."""
    if inst.runs_list:
        return list(inst.runs_list)
    return _read_lines(inst.runs)


def slim() -> bool:
    """Move every record's lines that hash to its digest out of the list, once;
    True when the list was written."""
    global _cached
    recs, ok = _read(fresh=True)
    if not ok:
        return False
    changed = False
    for rec in recs.values():
        if not isinstance(rec, dict):
            continue
        lines = rec.get("runs_list")
        if isinstance(lines, list) and _keep_lines(rec.get("runs"), lines):
            del rec["runs_list"]
            changed = True
    if changed:
        try:
            config_io.save(
                _file(), {"version": 1, "plugins": recs}, header=_HEADER
            )
        except OSError:
            return False
        finally:
            _cached = None
    return changed


_LINES_GRACE_S = 3600


def _prune_lines(recs: dict) -> None:
    """Delete the line files no record's digest names, once they are an hour
    old."""
    named = {rec.get("runs") for rec in recs.values() if isinstance(rec, dict)}
    d = paths.plugins_dir() / "runs"
    try:
        entries = list(os.scandir(d))
    except OSError:
        return
    for e in entries:
        stem = e.name[: -len(".json")] if e.name.endswith(".json") else None
        if (
            stem is None
            or stem in named
            or not e.is_file(follow_symlinks=False)
        ):
            continue
        try:
            age = time.time() - e.stat(follow_symlinks=False).st_mtime
            if age >= _LINES_GRACE_S:
                os.unlink(e.path)
        except OSError:
            pass


def _from_record(key: str, rec, said: list[str]) -> Installed:
    """A record read into its type, or ValueError saying why it is set aside; a
    value coerced to its safe side is put in `said`."""
    if not isinstance(rec, dict):
        raise ValueError("the record is not a table")
    market, name = str(rec.get("market", "")), str(rec.get("name", ""))
    _segment(market, "market")
    _segment(name, "plugin name")
    if key != f"{market}/{name}":
        raise ValueError(f"its id is not {market}/{name}")
    path = _version_folder(market, name, rec.get("path"))
    return Installed(
        id=key,
        market=market,
        name=name,
        source=copy.deepcopy(rec["source"])
        if isinstance(rec.get("source"), dict)
        else {},
        version=_str(rec.get("version")),
        path=path,
        enabled=_bool(rec.get("enabled", True), False, "enabled", said),
        fenced=_bool(rec.get("fenced", True), True, "fenced", said),
        runs=_str(rec.get("runs")),
        runs_list=_strs(rec.get("runs_list")),
        runs_format=_int(rec.get("runs_format")),
        off_in=_strs(rec.get("off_in")),
        only_in=_strs(rec.get("only_in")),
        skipped=_str(rec.get("skipped")),
        config_keys=_strs(rec.get("config_keys")),
        installed_at=_float(rec.get("installed_at")),
        updated_at=_float(rec.get("updated_at")),
    )


def _version_folder(market: str, name: str, value) -> Path:
    """The record's folder, as the cache spells it, or ValueError: it must be
    one version folder of this market and name, wherever it resolves."""
    if not isinstance(value, str) or not value:
        raise ValueError("it names no folder")
    p = Path(value)
    if not p.is_absolute():
        p = paths.plugins_dir() / p
    home = _cache() / market / name
    try:
        real, want = p.resolve(), home.resolve()
    except (OSError, RuntimeError):
        raise ValueError(f"its folder {value} cannot be read") from None
    if real.parent != want or not _SEGMENT.fullmatch(real.name):
        raise ValueError(
            f"its folder {value} is not a version folder in the plugin "
            f"cache, so it is not read"
        )
    return home / real.name


def _str(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _strs(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v] if v else []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v if x is not None]
    return [str(v)]


def _float(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _int(v) -> int:
    if isinstance(v, bool):
        return 0
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0", ""}


def _bool(v, fallback: bool, label: str, said: list[str]) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str) and v.strip().lower() in _TRUE | _FALSE:
        return v.strip().lower() in _TRUE
    said.append(
        f"{label} = {v!r} is not on or off; read as "
        f"{'on' if fallback else 'off'}"
    )
    return fallback


def _segment(value: str, what: str) -> None:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise ValueError(
            f"{what} {value!r} is not a plain name — letters, digits, "
            f"'.', '_' and '-', 64 at most, not starting with a dot"
        )


def place(staged_root: Path, plan, market: str, pinned, fenced: bool):
    """Copy a fetched plugin into its version folder and return its record."""
    from yvsai.store.plugins.runs import RUNS_FORMAT, runs_of

    name = str(getattr(plan, "name", ""))
    _segment(market, "market")
    _segment(name, "plugin name")
    src = Path(staged_root)
    if not src.is_dir() or src.is_symlink():
        raise ValueError(f"{src} is not a folder")
    entries = _walk(src)
    pin = _pin_of(pinned) or _tree_sha(src, entries)
    parent = _cache() / market / name
    dest = parent / pin[:12]
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise ValueError(f"{dest} is not a folder this program made")
    _mkdirs(parent)
    if dest.is_dir() and not _same_files(src, entries, dest):
        aside = parent / f"{_STAGE}gone-{dest.name}-{os.getpid()}"
        if aside.exists() and not aside.is_symlink():
            _rmtree(aside)
        _unlock(dest)
        dest.rename(aside)
        _rmtree(aside)
    if not dest.is_dir():
        _copy(src, entries, parent, dest)
    else:
        _unlock(dest)
    _mark(dest)
    rooted = copy.copy(plan)
    rooted.root = dest
    digest, lines = runs_of(rooted, fenced=fenced)
    now = time.time()
    return Installed(
        id=f"{market}/{name}",
        market=market,
        name=name,
        source=_source(pinned),
        version=_str(getattr(plan, "version", "")),
        path=dest,
        enabled=True,
        fenced=bool(fenced),
        runs=digest,
        runs_list=lines,
        runs_format=RUNS_FORMAT,
        config_keys=[str(k) for k in (getattr(plan, "user_config", {}) or {})],
        installed_at=now,
        updated_at=now,
    )


def _walk(root: Path) -> list[tuple[str, bool, int]]:
    """(relative path, is a folder, mode) for everything under `root`, links
    never followed; ValueError naming the first entry that is not a regular
    file or a folder."""
    out: list[tuple[str, bool, int]] = []
    todo = [root]
    while todo:
        d = todo.pop()
        with os.scandir(d) as it:
            for e in sorted(it, key=lambda e: e.name):
                rel = Path(e.path).relative_to(root).as_posix()
                st = os.lstat(e.path)
                if stat.S_ISDIR(st.st_mode):
                    out.append((rel, True, 0))
                    todo.append(Path(e.path))
                elif stat.S_ISREG(st.st_mode):
                    out.append((rel, False, stat.S_IMODE(st.st_mode)))
                elif stat.S_ISLNK(st.st_mode):
                    raise ValueError(f"{rel} is a link, which is not copied")
                else:
                    raise ValueError(
                        f"{rel} is not a regular file or a folder"
                    )
    return sorted(out)


def _same_files(src: Path, entries, dest: Path) -> bool:
    """Whether `dest` holds exactly `src`'s entries: the same paths, the same
    execute bits, the same bytes."""

    def shape(es):
        return [(rel, d, bool(mode & 0o111)) for rel, d, mode in es]

    try:
        there = _walk(dest)
        return shape(there) == shape(entries) and _tree_sha(
            dest, there
        ) == _tree_sha(src, entries)
    except (OSError, ValueError):
        return False


def _copy(src: Path, entries, parent: Path, dest: Path) -> None:
    stage = parent / f"{_STAGE}{dest.name}-{os.getpid()}"
    if stage.exists():
        _rmtree(stage)
    stage.mkdir(mode=0o700)
    try:
        for rel, is_dir, mode in entries:
            target = stage / rel
            if is_dir:
                target.mkdir(mode=0o700)
                continue
            fd = os.open(src / rel, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError(f"{rel} is not a regular file")
                data = f.read()
            target.write_bytes(data)
            target.chmod(0o500 if mode & 0o111 else 0o400)
        stage.rename(dest)
    except BaseException:
        _rmtree(stage)
        raise


def _pin_of(pinned) -> str:
    sha = (
        pinned.get("sha", "")
        if isinstance(pinned, dict)
        else getattr(pinned, "sha", "")
    )
    sha = str(sha or "").lower()
    sha = sha.split(":", 1)[1] if sha.startswith("sha256:") else sha
    return sha if _PIN.fullmatch(sha) else ""


def _tree_sha(root: Path, entries) -> str:
    h = hashlib.sha256()
    for rel, is_dir, _ in entries:
        if is_dir:
            continue
        h.update(rel.encode() + b"\0")
        h.update((root / rel).read_bytes() + b"\0")
    return h.hexdigest()


def _source(pinned) -> dict:
    if dataclasses.is_dataclass(pinned) and not isinstance(pinned, type):
        return dataclasses.asdict(pinned)
    if isinstance(pinned, dict):
        return dict(pinned)
    return dict(vars(pinned)) if hasattr(pinned, "__dict__") else {}


def _mkdirs(d: Path) -> None:
    """Make `d` and whatever is missing above it inside the plugins folder,
    owner-only."""
    top = paths.plugins_dir()
    missing = []
    p = d
    while not p.exists() and p != top.parent:
        missing.append(p)
        p = p.parent
    for p in reversed(missing):
        p.mkdir(mode=0o700, exist_ok=True)
        p.chmod(0o700)


def _read_plan(path: Path, name: str):
    """The one door to the reader, imported here and not at the top: the store
    is read by the loaders, the loaders by the reader's callers."""
    from yvsai.store.plugins import manifest

    return manifest.read_plugin(Path(path), name_hint=name)


def _intact(inst: Installed, plan) -> bool:
    """A record with no digest, and a digest that cannot be taken, are not
    intact."""
    key = (str(inst.path), inst.runs, bool(inst.fenced))
    got = _verdicts.get(key)
    if got is None:
        from yvsai.store.plugins.runs import runs_of

        try:
            digest, _ = runs_of(plan, fenced=bool(inst.fenced))
            got = bool(inst.runs) and digest == inst.runs
        except Exception:  # noqa: BLE001
            got = False
        _verdicts[key] = got
    return got


# --------------------------------------------------------------------------
# the check

_held = False
_settling = threading.RLock()
_checked = threading.Event()
_checked.set()
_owed = False


def hold() -> None:
    """Hold the check until `settle`: what adds answers nothing."""
    global _held, _owed
    _held = True
    _owed = True
    _checked.clear()


def holding() -> bool:
    """Whether the check is held, so what a plugin adds is not read yet."""
    return _held


def owed() -> bool:
    """Whether what the hold kept back is still to be taken again, which the
    terminal's sites ask, where what adds asks `holding`."""
    return _owed


def paid() -> None:
    """The terminal has taken again what the hold kept back."""
    global _owed
    _owed = False


def settle(scope: str) -> None:
    """Take the check for `scope` and let the hold go."""
    global _held
    with _settling:
        if not _held:
            return
        try:
            _active(scope)
        finally:
            _held = False
            _checked.set()


def wait_checked(timeout: float | None = None) -> bool:
    """Whether the check is done, waiting up to `timeout` for it."""
    return _checked.wait(timeout)


def active(scope: str) -> list[tuple[Installed, object]]:
    """The plugins on in `scope`, in install order, each with its plan."""
    if _held:
        settle(scope)
    return _active(scope)


def _active(scope: str) -> list[tuple[Installed, object]]:
    """The plugins on in `scope`, in install order, each with its plan."""
    out = []
    items = sorted(load().values(), key=lambda i: (i.installed_at, i.id))
    for inst in items:
        if not on_here(inst, scope):
            continue
        if inst.path.is_symlink() or not inst.path.is_dir():
            continue
        key = str(inst.path)
        plan = _plans.get(key)
        if plan is None:
            try:
                plan = _read_plan(inst.path, inst.name)
            except Exception:  # noqa: BLE001
                continue
            _plans[key] = plan
        if getattr(plan, "problems", None):
            continue
        if not _intact(inst, plan):
            continue
        try:
            _mark(inst.path)
        except OSError:
            pass
        out.append((inst, plan))
    return out


def altered(scope: str) -> list[Installed]:
    active(scope)
    return [
        inst
        for inst in sorted(load().values(), key=lambda i: i.id)
        if on_here(inst, scope)
        and _verdicts.get((str(inst.path), inst.runs, bool(inst.fenced)))
        is False
    ]


def on_here(inst: Installed, scope: str) -> bool:
    """Whether `inst` is on in `scope`: switched on, not switched off here, and
    installed everywhere or for this project."""
    return (
        inst.enabled
        and scope not in inst.off_in
        and (not inst.only_in or scope in inst.only_in)
    )


def data_dir(inst: Installed) -> Path:
    """The plugin's own folder, `PLUGIN_DATA`, kept across updates: made on
    demand, owner-only."""
    _segment(inst.market, "market")
    _segment(inst.name, "plugin name")
    d = paths.plugins_dir() / "data" / inst.market / inst.name
    _mkdirs(d)
    return d


# -------------------------------------------------------------------------- in
# use, removing


def _marks_dir(version: Path) -> Path:
    return version.parent / _MARKS / version.name


def _mark(version: Path) -> None:
    d = _marks_dir(version)
    _mkdirs(d)
    f = d / str(os.getpid())
    if not f.exists():
        f.touch(mode=0o600)


def _marks(version: Path) -> list[int]:
    try:
        names = os.listdir(_marks_dir(version))
    except OSError:
        return []
    return sorted(int(n) for n in names if n.isdigit())


def _set_marks(version: Path, pids) -> None:
    d = _marks_dir(version)
    _mkdirs(d)
    for n in os.listdir(d):
        (d / n).unlink(missing_ok=True)
    for pid in pids:
        (d / str(pid)).touch(mode=0o600)


def _in_use(version: Path) -> bool:
    from yvsai.core.roster import alive

    return any(alive(pid) for pid in _marks(version))


def mark_in_use(inst: Installed) -> None:
    """This process reads `inst`'s folder: until it exits, nothing deletes it."""
    _mark(inst.path)


class NotHere(Exception):
    """`remove` was asked, for a project, about a plugin installed only for
    others: nothing was removed."""

    def __init__(self, id: str, only_in: list[str]) -> None:
        super().__init__(f"{id} is not installed for this project")
        self.id = id
        self.only_in = list(only_in)


def remove(id: str, scope: str | None = None) -> bool:
    """Take `id` off the list, and its folder with it unless a live process
    still reads it, in which case `prune_old` takes it later."""
    items = load()
    inst = items.get(id)
    if inst is None:
        return False
    if scope is not None and inst.only_in and scope not in inst.only_in:
        raise NotHere(id, inst.only_in)
    if scope is not None and scope in inst.only_in and len(inst.only_in) > 1:
        inst.only_in = [s for s in inst.only_in if s != scope]
        save(items)
        return True
    items.pop(id)
    save(items)
    _plans.pop(str(inst.path), None)
    if not _in_use(inst.path):
        _delete_version(inst.path)
    return True


def prune_old() -> list[Path]:
    """Delete every version folder no record names and no live process reads;
    return what went."""
    recs, ok = _read()
    cache = _cache()
    if not ok or not cache.is_dir():
        return []
    _prune_lines(recs)
    named = set()
    for rec in recs.values():
        v = rec.get("path") if isinstance(rec, dict) else None
        if isinstance(v, str) and v:
            p = Path(v)
            named.add(str(p if p.is_absolute() else paths.plugins_dir() / p))
    gone = []
    for version in _versions(cache):
        if str(version) in named or _in_use(version):
            continue
        if _delete_version(version):
            gone.append(version)
    return gone


def _versions(cache: Path) -> list[Path]:
    out = []
    for market in _plain_dirs(cache):
        for name in _plain_dirs(market):
            for entry in sorted(os.scandir(name), key=lambda e: e.name):
                if entry.name.startswith(_STAGE):
                    _drop_stale_stage(Path(entry.path))
            out += _plain_dirs(name)
    return out


def _plain_dirs(d: Path) -> list[Path]:
    """The folders directly in `d` that are folders and not links, and not this
    program's own dot-folders."""
    try:
        it = sorted(os.scandir(d), key=lambda e: e.name)
    except OSError:
        return []
    return [
        Path(e.path)
        for e in it
        if not e.name.startswith(".") and e.is_dir(follow_symlinks=False)
    ]


def _drop_stale_stage(stage: Path) -> None:
    from yvsai.core.roster import alive

    pid = stage.name.rsplit("-", 1)[-1]
    if pid.isdigit() and not alive(int(pid)) and not stage.is_symlink():
        _rmtree(stage)


def _delete_version(version: Path) -> bool:
    """Delete one version folder and its markers, and the folders above it left
    empty."""
    cache = _cache()
    try:
        if version.is_symlink() or not version.is_dir():
            return False
        real = version.resolve()
        if real.parent.parent.parent != cache.resolve():
            return False
    except (OSError, RuntimeError):
        return False
    _rmtree(real)
    marks = _marks_dir(real)
    if marks.is_dir() and not marks.is_symlink():
        _rmtree(marks)
    for d in (marks.parent, real.parent, real.parent.parent):
        try:
            d.rmdir()
        except OSError:
            break
    memo = (
        paths.plugins_dir()
        / "hashes"
        / real.parent.parent.name
        / real.parent.name
        / f"{real.name}.json"
    )
    try:
        memo.unlink()
    except OSError:
        pass
    for d in (memo.parent, memo.parent.parent):
        try:
            d.rmdir()
        except OSError:
            break
    return True


def _unlock(top: Path) -> None:
    """Write bits back on every folder under `top` (0700), so a delete or a
    rename can empty it; links are never followed."""
    if top.is_symlink() or not top.is_dir():
        return
    try:
        os.chmod(top, 0o700)
    except OSError:
        return
    for dirpath, dirnames, _ in os.walk(top):
        for name in dirnames:
            sub = Path(dirpath) / name
            if not sub.is_symlink():
                try:
                    os.chmod(sub, 0o700)
                except OSError:
                    pass


def _rmtree(p: Path) -> None:
    """`shutil.rmtree` over a version folder."""
    _unlock(p)

    def again(fn, path, _exc):
        try:
            os.chmod(os.path.dirname(path), 0o700)
            if os.path.isdir(path) and not os.path.islink(path):
                os.chmod(path, 0o700)
            fn(path)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(p, onexc=again)
    else:  # `onexc` is 3.12's; the floor is 3.10, which has `onerror`
        shutil.rmtree(p, onerror=again)
