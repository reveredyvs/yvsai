"""What a turn changed: the working tree as a git tree, written outside it."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import posixpath
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple

from yvsai import paths
from yvsai.core import trace
from yvsai.core.security.findings import Hunk

# An untracked file bigger than this is never hashed into a snapshot.
MAX_UNTRACKED = 2 * 1024 * 1024

# Snapshot objects older than this are cleared at boot.
PRUNE_AFTER = 2 * 24 * 3600

# git's own empty tree, which every repository knows without storing it
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# What one take may hash of the untracked files under the cap: past either, it
# refuses (`last_refusal`) rather than holding the turn.
TAKE_BYTES = 256 * 1024 * 1024
TAKE_FILES = 20_000
TOO_MANY = "too many untracked files to snapshot"

TIMEOUT_S = 30

# A hook is hashed by its content up to this much, and past it by that and its
# change time; a config file bigger than CONFIG_MAX by its metadata.
HOOK_HASHED = 64 * 1024 * 1024
_CHUNK = 1024 * 1024
CONFIG_MAX = 1024 * 1024

# What `git_meta` leaves out of a config's comparison: the settings git writes
# for ordinary work that run nothing and send nothing anywhere new.
_HARMLESS_SECTIONS = frozenset({"gc", "maintenance"})
_HARMLESS_PLAIN = frozenset(
    {
        ("core", "repositoryformatversion"),
        ("core", "filemode"),
        ("core", "bare"),
        ("core", "logallrefupdates"),
        ("core", "ignorecase"),
        ("core", "precomposeunicode"),
        ("core", "autocrlf"),
        ("core", "symlinks"),
        ("user", "name"),
        ("user", "email"),
        ("init", "defaultbranch"),
        ("pull", "rebase"),
        ("push", "autosetupremote"),
        ("push", "default"),
    }
)
_HARMLESS_SUB = frozenset(
    {
        ("branch", "remote"),
        ("branch", "merge"),
        ("branch", "rebase"),
        ("branch", "pushremote"),
        ("branch", "vscode-merge-base"),
        ("remote", "fetch"),
    }
)
_REMOTE_URL = frozenset({"url", "pushurl"})

# What stands in the tree for an untracked file over the cap. Hex too short for
# any secret shape, and no digits a card check could read.
LEFT_OUT = "yvsai: left out of this snapshot, over the size cap"
_PLACEHOLDER = re.compile(re.escape(LEFT_OUT) + r" \([0-9a-f]{12}\)")
NOT_REGULAR = "yvsai: not a regular file, left out of this snapshot"
_NOT_A_FILE = re.compile(re.escape(NOT_REGULAR) + r" \([0-9a-f]{12}\)")

# Inherited GIT_* variables that choose nothing about which repository is read
# or what runs: everything else is dropped.
_KEEP_ENV = frozenset(
    {
        "GIT_CONFIG_GLOBAL",
        "GIT_EXEC_PATH",
        "GIT_CEILING_DIRECTORIES",
        "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    }
)

_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.quotePath=false",
    "-c",
    "core.splitIndex=false",
)

_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_LOOSE = re.compile(r"[0-9a-f]{38,62}")
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_local = threading.local()


def last_refusal() -> str | None:
    """Why this thread's last `take` answered None, or None after one that
    answered a tree."""
    return getattr(_local, "refusal", None)


def placeholder(st: os.stat_result) -> str:
    """The text that stands in a snapshot for a file over the cap."""
    raw = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ino}".encode()
    return f"{LEFT_OUT} ({hashlib.sha256(raw).hexdigest()[:12]})\n"


def is_placeholder(line: str) -> bool:
    return bool(_PLACEHOLDER.fullmatch(line))


def not_a_file(st: os.stat_result) -> str:
    """The text that stands in a snapshot for a path that is not a file: its
    type and metadata hashed, so a change to it is a change."""
    raw = (
        f"{stat.S_IFMT(st.st_mode):o}:{st.st_size}:{st.st_mtime_ns}:"
        f"{st.st_ctime_ns}:{st.st_ino}:{st.st_rdev}"
    ).encode()
    return f"{NOT_REGULAR} ({hashlib.sha256(raw).hexdigest()[:12]})\n"


def is_not_a_file(line: str) -> bool:
    return bool(_NOT_A_FILE.fullmatch(line))


def objects_dir(scope: str | None = None) -> Path:
    """Where a project's snapshot trees live."""
    return paths.security_dir(scope or paths.current_scope()) / "objects"


class NotAFile(OSError):
    def __init__(self, path: Path | str):
        super().__init__(f"{path}: not a regular file")
        self.strerror = "not a regular file"


def read_regular(path: Path | str, cap: int, *, follow: bool = False) -> bytes:
    with _open_regular(path, follow) as (fh, _):
        return fh.read(cap + 1)


@contextlib.contextmanager
def _open_regular(path: Path | str, follow: bool):
    """`read_regular`'s checks, yielding the open file and its `fstat`."""
    st = os.stat(path) if follow else os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise NotAFile(path)
    flags = os.O_RDONLY | os.O_NONBLOCK | (0 if follow else os.O_NOFOLLOW)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENXIO):
            raise NotAFile(path) from None
        raise
    with os.fdopen(fd, "rb") as fh:
        now = os.fstat(fh.fileno())
        if not stat.S_ISREG(now.st_mode) or (now.st_dev, now.st_ino) != (
            st.st_dev,
            st.st_ino,
        ):
            raise NotAFile(path)
        yield fh, now


class _Failed(Exception):
    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


def _env(**extra: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GIT_") or k in _KEEP_ENV
    }
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_PAGER="cat",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="none",
    )
    env.update(extra)
    return env


def _last_line(raw: bytes) -> str:
    lines = [x for x in raw.decode("utf-8", "replace").splitlines() if x]
    return lines[-1][:300] if lines else ""


def _git(
    args: list[str],
    cwd: Path,
    env: dict[str, str],
    config: tuple[str, ...] = (),
    ok: tuple[int, ...] = (0,),
    data: bytes | None = None,
) -> tuple[bytes, int, bytes]:
    """One git call, hardened."""
    try:
        done = subprocess.run(
            ["git", "--no-pager", *_CONFIG, *config, *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            timeout=TIMEOUT_S,
            **(
                {"input": data}
                if data is not None
                else {"stdin": subprocess.DEVNULL}
            ),
        )
    except subprocess.TimeoutExpired:
        raise _Failed(args[0], f"no answer in {TIMEOUT_S}s") from None
    except OSError as e:
        raise _Failed(args[0], str(e)[:300]) from None
    if done.returncode not in ok:
        raise _Failed(
            args[0], _last_line(done.stderr) or f"exit {done.returncode}"
        )
    return done.stdout, done.returncode, done.stderr


def _git_path(root: Path, env: dict[str, str], name: str) -> Path:
    """`$GIT_DIR/<name>` as git resolves it and never `root/.git/…`, which in a
    linked worktree is a file."""
    out, _, _ = _git(["rev-parse", "--git-path", name], root, env)
    return root / os.fsdecode(out.rstrip(b"\n"))


def repo_root(cwd: Path | str) -> Path | None:
    """The top of the work tree `cwd` is in, or None outside one, in a `.git`
    folder or a bare repository, or with no git at all."""
    try:
        out, _, _ = _git(["rev-parse", "--show-toplevel"], Path(cwd), _env())
    except _Failed:
        return None
    top = os.fsdecode(out.rstrip(b"\n"))
    return Path(top) if top else None


def _no_filters(root: Path, env: dict[str, str]) -> tuple[str, ...]:
    """`-c` pairs that switch off every filter driver the config defines."""
    out, rc, _ = _git(
        ["config", "-z", "--get-regexp", r"^filter\."], root, env, ok=(0, 1)
    )
    if rc == 1:
        return ()
    names = set()
    for entry in out.split(b"\0"):
        key = os.fsdecode(entry.split(b"\n", 1)[0])
        if key.count(".") >= 2:
            names.add(key[len("filter.") : key.rindex(".")])
    pairs: list[str] = []
    for name in sorted(names):
        if "=" in name or "\n" in name:
            raise _Failed(
                "config", "a filter driver whose name cannot be switched off"
            )
        for var, value in (
            ("clean", ""),
            ("process", ""),
            ("required", "false"),
        ):
            pairs += ["-c", f"filter.{name}.{var}={value}"]
    return tuple(pairs)


class _Odd(NamedTuple):
    """What of the index copy `add` must not be handed, and what stands in for
    it."""

    left: list[str]
    folders: list[str]
    stand_ins: list[tuple[bytes, str, bytes]]


def _odd_paths(
    root: Path, env: dict[str, str], config: tuple[str, ...]
) -> _Odd:
    """The index copy's entries `add -A` must not reach, read off `ls-files -s`
    and what each path is now."""
    out, _, _ = _git(["ls-files", "-s", "-z"], root, env, config)
    base = os.fsencode(root) + b"/"
    by_dir: dict[bytes, list[tuple[bytes, bool]]] = {}
    last = None
    for raw in out.split(b"\0"):
        tab = raw.find(b"\t")
        if tab < 0:
            continue
        name = raw[tab + 1 :]
        if name == last:  # the stages of a conflict, listed together
            continue
        last = name
        head, _, tail = name.rpartition(b"/")
        by_dir.setdefault(head, []).append((tail, raw.startswith(b"160000 ")))
    left: list[str] = []
    folders: list[str] = []
    stand: list[tuple[bytes, str, bytes]] = []
    for head, names in by_dir.items():
        listed = _listing(base + head) if len(names) >= _LISTED else {}
        prefix = head + b"/" if head else b""
        for tail, gitlink in names:
            entry = listed.get(tail)
            if entry is not None and not gitlink:
                try:
                    if entry.is_file(follow_symlinks=False):
                        continue  # most of them, with no call made
                except OSError:
                    pass
                if _plain(entry):
                    continue
            name = prefix + tail
            try:
                st = os.lstat(base + name)
                mode = st.st_mode
                if stat.S_ISREG(mode) or (stat.S_ISDIR(mode) and not gitlink):
                    continue
                rel = os.fsdecode(name)
                if stat.S_ISLNK(mode):
                    if not gitlink:
                        continue
                    stand.append(
                        (b"120000", rel, os.fsencode(os.readlink(root / rel)))
                    )
                elif stat.S_ISDIR(mode):
                    folders.append(rel)
                else:
                    stand.append((b"100644", rel, not_a_file(st).encode()))
            except FileNotFoundError:
                continue
            except OSError:
                if not gitlink:
                    continue
                rel = os.fsdecode(name)
            left.append(rel)
    return _Odd(left, folders, stand)


_LISTED = 16


def _listing(folder: bytes) -> dict[bytes, os.DirEntry]:
    try:
        with os.scandir(folder) as it:
            return {e.name: e for e in it}
    except OSError:
        return {}


def _plain(entry: os.DirEntry) -> bool:
    """Whether a listed entry is a file, a folder or a link by the type the
    listing gave, or an `lstat` where it gave none."""
    try:
        return (
            entry.is_file(follow_symlinks=False)
            or entry.is_dir(follow_symlinks=False)
            or entry.is_symlink()
        )
    except OSError:
        return False


class _Untracked(NamedTuple):
    big: list[tuple[str, os.stat_result]]
    files: int
    size: int


def _untracked(
    root: Path, env: dict[str, str], config: tuple[str, ...]
) -> _Untracked:
    """The untracked files over the cap, and the count and bytes of the rest,
    which are what a take would hash."""
    out, _, _ = _git(
        ["ls-files", "--others", "--exclude-standard", "-z"], root, env, config
    )
    big, files, size = [], 0, 0
    for raw in out.split(b"\0"):
        if not raw:
            continue
        rel = os.fsdecode(raw)
        try:
            st = os.lstat(root / rel)
        except OSError:
            continue
        if st.st_size > MAX_UNTRACKED:
            big.append((rel, st))
        else:
            files += 1
            size += st.st_size
    return _Untracked(big, files, size)


def _stand_in(
    root: Path,
    env: dict[str, str],
    config: tuple[str, ...],
    tmp: Path,
    entries: list[tuple[bytes, str, bytes]],
) -> None:
    """A blob in the index copy for each `(mode, path, text)`: a placeholder
    for a file over the cap or a path that is not a file, a link's target name
    for a link."""
    names = []
    for i, (_, _, text) in enumerate(entries):
        p = tmp / f"stand-in-{i}"
        p.write_bytes(text)
        names.append(os.fsencode(p))
    out, _, _ = _git(
        ["hash-object", "-w", "--no-filters", "--stdin-paths"],
        root,
        env,
        config,
        data=b"\n".join(names) + b"\n",
    )
    shas = out.decode("ascii").split()
    if len(shas) != len(entries):
        raise _Failed("hash-object", "a placeholder was not written")
    info = b"".join(
        mode + b" " + sha.encode() + b"\t" + os.fsencode(rel) + b"\0"
        for sha, (mode, rel, _) in zip(shas, entries, strict=True)
    )
    _git(["update-index", "-z", "--index-info"], root, env, config, data=info)


def _private(folder: Path) -> None:
    """The objects folder, and its parent if this makes it, at 0700: a snapshot
    holds the text of every file the turn touched."""
    if not folder.parent.is_dir():
        folder.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(folder.parent, 0o700)
    folder.mkdir(exist_ok=True)
    os.chmod(folder, 0o700)


def _refuse(why: str, **fields) -> None:
    _local.refusal = why
    trace.event("security_snapshot_failed", error=why[:300], **fields)


def take(root: Path | str, objects: Path | str) -> str | None:
    """The working tree under `root` as a tree object id in `objects`, or None
    with the reason in `last_refusal()` and traced as
    `security_snapshot_failed`."""
    root, objects = Path(root), Path(objects)
    _local.refusal = None
    step = "folder"
    try:
        _private(objects)
        env = _env()
        index = _git_path(root, env, "index")
        config = _no_filters(root, env)
        with tempfile.TemporaryDirectory(prefix="yvsai-snap-") as tmp:
            copy = Path(tmp) / "index"
            if index.is_file():
                shutil.copy2(index, copy)
            env = _env(
                GIT_INDEX_FILE=str(copy), GIT_OBJECT_DIRECTORY=str(objects)
            )
            survey = _untracked(root, env, config)
            if survey.files > TAKE_FILES or survey.size > TAKE_BYTES:
                mb = survey.size / (1024 * 1024)
                _refuse(
                    f"{TOO_MANY} ({survey.files:,} files, {mb:,.0f} MB)",
                    root=str(root),
                    step="budget",
                    files=survey.files,
                    size=survey.size,
                )
                return None
            spec = Path(tmp) / "pathspec"
            odd = _odd_paths(root, env, config)
            left = [rel for rel, _ in survey.big] + odd.left
            entries = [b"."] + [
                b":(exclude,literal)" + os.fsencode(rel) for rel in left
            ]
            spec.write_bytes(b"\0".join(entries) + b"\0")
            _, rc, err = _git(
                [
                    "add",
                    "-A",
                    "--ignore-errors",
                    f"--pathspec-from-file={spec}",
                    "--pathspec-file-nul",
                ],
                root,
                env,
                config,
                ok=(0, 1),
            )
            if rc == 1:
                trace.event(
                    "security_snapshot_partial",
                    root=str(root),
                    error=_last_line(err),
                )
            if odd.folders:
                _git(
                    ["update-index", "-z", "--stdin"],
                    root,
                    env,
                    config,
                    data=b"".join(os.fsencode(r) + b"\0" for r in odd.folders),
                )
            stand = [
                (b"100644", rel, placeholder(st).encode())
                for rel, st in survey.big
            ] + odd.stand_ins
            if stand:
                _stand_in(root, env, config, Path(tmp), stand)
            out, _, _ = _git(["write-tree", "--missing-ok"], root, env, config)
    except _Failed as e:
        _refuse(
            f"git {e.step} failed: {e.detail}", root=str(root), step=e.step
        )
        return None
    except OSError as e:
        _refuse(f"{step}: {e}", root=str(root), step=step)
        return None
    tree = out.decode("ascii", "replace").strip()
    if not _OID.fullmatch(tree):
        _refuse(
            "git write-tree answered no tree",
            root=str(root),
            step="write-tree",
        )
        return None
    return tree


def _alternate(path: Path) -> str:
    """One entry of GIT_ALTERNATE_OBJECT_DIRECTORIES, which is a list split on
    `:` and takes a C-quoted entry for a path that holds one."""
    s = str(path)
    if ":" not in s and not s.startswith('"'):
        return s
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Changes(NamedTuple):
    """A diff: its hunks, the paths git called binary, which carry none, and
    the submodules moved to another commit or added, whose `Subproject commit`
    line is no hunk either."""

    hunks: list[Hunk]
    binary: set[str]
    submodules: frozenset[str] = frozenset()


def _read_env(root: Path, objects: Path | None, **extra: str) -> dict:
    """An environment that reads this program's snapshot objects with the
    repository's own lent behind them; with no objects folder yet, the
    repository's alone, for its own trees."""
    if objects is None or not objects.is_dir():
        return _env(**extra)
    repo_objects = _git_path(root, _env(), "objects")
    return _env(
        GIT_OBJECT_DIRECTORY=str(objects),
        GIT_ALTERNATE_OBJECT_DIRECTORIES=_alternate(repo_objects),
        **extra,
    )


def changes(
    root: Path | str,
    objects: Path | str,
    a: str,
    b: str,
    paths: list[str] | None = None,
    *,
    text: bool = False,
) -> Changes | None:
    """`try_changes`, with None where git could not diff the trees."""
    got = try_changes(root, objects, a, b, paths, text=text)
    return None if isinstance(got, str) else got


def try_changes(
    root: Path | str,
    objects: Path | str,
    a: str,
    b: str,
    paths: list[str] | None = None,
    *,
    text: bool = False,
) -> Changes | str:
    """The change between two trees, or the sentence saying why git could not
    diff them."""
    root, objects = Path(root), Path(objects)
    try:
        env = _read_env(root, objects, GIT_ATTR_SOURCE=EMPTY_TREE)
        args = [
            "diff-tree",
            "-r",
            "-p",
            "-U3",
            "--no-color",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            *(["--text"] if text else []),
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--end-of-options",
            a,
            b,
        ]
        if paths is not None:
            if not paths:
                return Changes([], set())
            args += ["--", *(":(literal)" + p for p in paths)]
        out, _, _ = _git(args, root, env)
    except _Failed as e:
        return f"git {e.step} failed: {e.detail}"
    return Changes(*_parse(out.decode("utf-8", "surrogateescape")))


def diff_or_none(
    root: Path | str,
    objects: Path | str,
    a: str,
    b: str,
    paths: list[str] | None = None,
) -> list[Hunk] | None:
    """The hunks between two trees, or None where git could not diff them."""
    got = changes(root, objects, a, b, paths)
    return None if got is None else got.hunks


def diff(
    root: Path | str,
    objects: Path | str,
    a: str,
    b: str,
    paths: list[str] | None = None,
) -> list[Hunk]:
    """The hunks between two trees, in path order; a binary file yields none,
    and so does a diff git could not make."""
    return diff_or_none(root, objects, a, b, paths) or []


# -- the patch reader ----------------------------------------------------


def _unquote(s: str) -> str:
    r"""A C-quoted name as git prints one: `"b/say \"hi\".py"`."""
    escapes = dict(
        zip('abtnvfr"\\', (7, 8, 9, 10, 11, 12, 13, 34, 92), strict=True)
    )
    body = s[1:-1] if s.endswith('"') else s[1:]
    out = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if body[i + 1 : i + 4].isdigit() and len(body[i + 1 : i + 4]) == 3:
                out.append(int(body[i + 1 : i + 4], 8) & 0xFF)
                i += 4
                continue
        out += c.encode("utf-8", "surrogateescape")
        i += 1
    return out.decode("utf-8", "surrogateescape")


def _name(raw: str, prefix: str) -> str | None:
    """The path on a `---`/`+++` line, or None for `/dev/null`. git puts a tab
    after a name holding a space; a name that itself ends in a tab is quoted,
    so a bare trailing tab is always git's."""
    if raw.endswith("\t"):
        raw = raw[:-1]
    if raw == "/dev/null":
        return None
    if raw.startswith('"'):
        raw = _unquote(raw)
    return raw[len(prefix) :] if raw.startswith(prefix) else raw


def read_hunk(lines: list[str], i: int, path: str) -> tuple[Hunk | None, int]:
    """The hunk whose `@@` header is `lines[i]`, read by the header's own
    counts, and the index after it."""
    m = _HEADER.match(lines[i])
    if not m:
        return None, i + 1
    old_n = int(m[2]) if m[2] is not None else 1
    new_n = int(m[4]) if m[4] is not None else 1
    body, added = [lines[i]], []
    j, o, n = i + 1, 0, 0
    while j < len(lines) and (o < old_n or n < new_n):
        line = lines[j]
        tag = line[:1]
        if tag == "\\":
            pass
        elif tag == " ":
            o, n = o + 1, n + 1
        elif tag == "-":
            o += 1
        elif tag == "+":
            n += 1
            added.append(line[1:])
        else:
            break
        body.append(line)
        j += 1
    while j < len(lines) and lines[j].startswith("\\"):
        body.append(lines[j])
        j += 1
    hunk = Hunk(
        path=path,
        start=int(m[3]) if new_n else 0,
        lines=new_n,
        text="\n".join(body) + "\n",
        added=tuple(added),
    )
    return hunk, j


def _header_path(rest: str) -> str | None:
    """The path on a `diff --git a/P b/P` line."""
    if rest.startswith('"'):
        i = 1
        while i < len(rest) and rest[i] != '"':
            i += 2 if rest[i] == "\\" else 1
        return _name(rest[: i + 1], "a/")
    n, odd = divmod(len(rest) - 5, 2)
    if odd or n <= 0 or not rest.startswith("a/"):
        return None
    path = rest[2 : 2 + n]
    return path if rest[2 + n :] == " b/" + path else None


_GITLINK = " 160000"


def _parse(text: str) -> tuple[list[Hunk], set[str], frozenset[str]]:
    """The hunks, the binary paths and the moved or added submodules of a
    patch."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    out: list[Hunk] = []
    binary: set[str] = set()
    subs: set[str] = set()
    header: str | None = None
    old: str | None = None
    new: str | None = None
    link: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            header = _header_path(line[len("diff --git ") :])
            old = new = link = None
        elif (
            header
            and line.endswith(_GITLINK)
            and line.startswith(("index ", "new file mode ", "new mode "))
        ):
            link = "moved"
            subs.add(header)
        elif header and line == "deleted file mode 160000":
            link = "gone"
        elif line.startswith("Binary files ") and header:
            binary.add(header)
        elif line.startswith("--- "):
            old = _name(line[4:], "a/")
        elif line.startswith("+++ "):
            new = _name(line[4:], "b/")
        elif line.startswith("@@ ") and (new or old):
            hunk, i = read_hunk(lines, i, new or old)
            if hunk is not None and link is None:
                out.append(hunk)
            continue
        i += 1
    return out, binary, frozenset(subs)


# -- what git runs on its own ---------------------------------------------


def _digest(p: Path) -> str | None:
    """A hook's sha256: of its bytes, of a link's target's name, and of
    anything else its type and metadata with its change time, never its
    content."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"
    h = hashlib.sha256()
    try:
        if stat.S_ISLNK(st.st_mode):
            h.update(b"link:" + os.fsencode(os.readlink(p)))
        elif stat.S_ISREG(st.st_mode):
            _hash_regular(p, h)
        else:
            h.update(_stat_digest(st))
    except FileNotFoundError:
        return None
    except OSError:
        h = hashlib.sha256(_stat_digest(st))
    return h.hexdigest()


def _hash_regular(p: Path, h) -> None:
    with _open_regular(p, False) as (fh, st):
        h.update(b"file:")
        left = HOOK_HASHED
        while left > 0:
            got = fh.read(min(_CHUNK, left))
            if not got:
                return
            h.update(got)
            left -= len(got)
        if fh.read(1):
            h.update(f":past:{st.st_size}:{st.st_ctime_ns}".encode())


def _split_key(key: str) -> tuple[str, str | None, str]:
    """A key as `git config --list` prints it: its section and variable,
    lowercased, and its subsection as written, or None where it has none."""
    section, _, rest = key.partition(".")
    sub, dot, var = rest.rpartition(".")
    return section.lower(), (sub if dot else None), var.lower()


def harmless(key: str) -> bool:
    """Whether a config key is one git writes for ordinary work and that makes
    it run nothing (`_HARMLESS_*`): everything else is compared."""
    section, sub, var = _split_key(key)
    if section in _HARMLESS_SECTIONS:
        return True
    if sub is None:
        return (section, var) in _HARMLESS_PLAIN
    return (section, var) in _HARMLESS_SUB


def _runs_on_use(url: str) -> bool:
    """Whether fetching from or pushing to `url` runs a program on this machine
    that the address itself names: a remote helper, `<transport>::<address>`
    (`ext::`, `fd::` and any other)."""
    return "::" in url


def _stat_digest(st: os.stat_result) -> bytes:
    """Type and metadata, with the change time, which userspace cannot set:
    size and mtime alone survive a rewrite in place and `os.utime`."""
    return (
        f"stat:{stat.S_IFMT(st.st_mode):o}:{st.st_size}:"
        f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_ino}:{st.st_rdev}"
    ).encode()


class _ConfigMeta(NamedTuple):
    settings: str
    remotes: dict[str, str]


def _config_meta(p: Path) -> _ConfigMeta | None:
    """What a config file says, digested for `git_meta`."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    except OSError:
        return _ConfigMeta("unreadable", {})
    head = b""
    try:
        if stat.S_ISLNK(st.st_mode):
            head = b"link:" + os.fsencode(os.readlink(p)) + b"\0"
        raw = read_regular(p, CONFIG_MAX, follow=True)
        if len(raw) > CONFIG_MAX:
            raise NotAFile(p)  # past the cap: its metadata, as below
    except FileNotFoundError:
        return _ConfigMeta(hashlib.sha256(head + b"dangling").hexdigest(), {})
    except NotAFile:
        try:
            got = hashlib.sha256(head + _stat_digest(os.stat(p)))
            return _ConfigMeta(got.hexdigest(), {})
        except OSError:
            return _ConfigMeta("unreadable", {})
    except OSError:
        return _ConfigMeta("unreadable", {})
    with tempfile.TemporaryDirectory(prefix="yvsai-cfg-") as tmp:
        copy = Path(tmp) / "config"
        copy.write_bytes(raw)
        try:
            out, _, _ = _git(
                [
                    "config",
                    "--file",
                    str(copy),
                    "--no-includes",
                    "--list",
                    "-z",
                ],
                Path(tmp),
                _env(),
            )
        except _Failed:
            return _ConfigMeta(
                hashlib.sha256(head + b"unparsable:" + raw).hexdigest(), {}
            )
    kept: list[bytes] = []
    urls: dict[str, list[bytes]] = {}
    for entry in out.split(b"\0"):
        if not entry:
            continue
        key = os.fsdecode(entry.split(b"\n", 1)[0])
        section, sub, var = _split_key(key)
        if section == "remote" and sub is not None and var in _REMOTE_URL:
            urls.setdefault(sub, []).append(entry)
        elif not harmless(key):
            kept.append(entry)
    settings = hashlib.sha256(head + b"keys:" + b"\0".join(kept))
    remotes = {}
    for name, entries in urls.items():
        # A key with no `=` lists with no newline: an empty address.
        values = [os.fsdecode(e.partition(b"\n")[2]) for e in entries]
        runs = any(_runs_on_use(v) for v in values)
        sha = hashlib.sha256(b"\0".join(entries)).hexdigest()
        remotes[name] = ("runs:" if runs else "") + sha
    return _ConfigMeta(settings.hexdigest(), remotes)


def git_meta(root: Path | str) -> dict[str, str]:
    """The sha256 of what the repository's config (and a linked worktree's own,
    where it has one) says, but the few settings known to run nothing
    (`_config_meta`), keyed `config` and `config.worktree`."""
    root = Path(root)
    env = _env()
    try:
        found = {
            name: _git_path(root, env, name)
            for name in ("config", "config.worktree")
        }
        # The common directory's own `hooks/`, never `--git-path
        # hooks`: that answers `core.hooksPath`, which every call here
        # sets to /dev/null.
        common, _, _ = _git(["rev-parse", "--git-common-dir"], root, env)
    except _Failed:
        return {}
    found["hooks"] = root / os.fsdecode(common.rstrip(b"\n")) / "hooks"
    out = {}
    for name in ("config", "config.worktree"):
        got = _config_meta(found[name])
        if got is None:
            continue
        out[name] = got.settings
        for remote, d in got.remotes.items():
            out[f"remote:{name}:{remote}"] = d
    hooks = found["hooks"]
    for folder, dirs, files in os.walk(hooks):
        dirs.sort()
        for f in sorted(
            files
            + [d for d in dirs if os.path.islink(os.path.join(folder, d))]
        ):
            if f.endswith(".sample"):
                continue
            p = Path(folder) / f
            d = _digest(p)
            if d is not None:
                out["hooks/" + p.relative_to(hooks).as_posix()] = d
    return out


def meta_changes(before: dict, after: dict) -> list[tuple[str, str]]:
    """Any other remote added, and a remote removed, are no change: `git remote
    add`, `rename` and `remove` are ordinary work."""
    out: set[tuple[str, str]] = set()
    for name in set(before) | set(after):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        if name.startswith("remote:"):
            file = name.split(":", 2)[1]
            if old is None:
                if new.startswith("runs:"):
                    out.add((file, "helper"))
            elif new is not None:
                out.add((file, "remote"))
            continue
        out.add((name, "hook" if name.startswith("hooks/") else "setting"))
    return sorted(out)


# -- the runner, for the reads a review the user asks for makes ----------


def git(root: Path | str, *args: str) -> str | None:
    """`git <args>` in `root` with this module's hardening: stdout with its
    surrounding whitespace stripped, or None on any failure, a non-zero exit
    among them."""
    if not args:
        return None
    try:
        out, _, _ = _git(list(args), Path(root), _env())
    except _Failed:
        return None
    return out.decode("utf-8", "surrogateescape").strip()


def tree_of(root: Path | str, rev: str) -> str | None:
    """The tree a revision names, or None for one that names nothing, one that
    is empty and one that reads as an option."""
    if not rev or rev.startswith("-") or "\0" in rev or "\n" in rev:
        return None
    out = git(
        root, "rev-parse", "--verify", "--quiet", "--end-of-options",
        rev + "^{tree}",
    )  # fmt: skip
    return out if out and _OID.fullmatch(out) else None


def blob(
    root: Path | str,
    tree: str,
    path: str,
    *,
    objects: Path | str | None = None,
    max_bytes: int = MAX_UNTRACKED,
) -> str | None:
    """A file's exact text at a tree, unstripped and decoded utf-8 with
    surrogateescape, so the bytes come back whole."""
    if not _OID.fullmatch(tree or ""):
        return None
    rel = posixpath.normpath(path or "")
    if (
        rel in (".", "")
        or rel.startswith(("/", "../"))
        or rel == ".."
        or path.startswith("/")
        or "\0" in path
        or "\n" in path
    ):
        return None
    root = Path(root)
    try:
        env = _read_env(root, Path(objects) if objects else None)
        out, _, _ = _git(
            ["cat-file", "--batch-check"],
            root,
            env,
            data=os.fsencode(f"{tree}:{rel}") + b"\n",
        )
        parts = out.decode("ascii", "replace").split()
        if (
            len(parts) != 3
            or parts[1] != "blob"
            or not _OID.fullmatch(parts[0])
        ):
            return None
        if int(parts[2]) > max_bytes:
            return None
        raw, _, _ = _git(
            ["cat-file", "blob", "--end-of-options", parts[0]], root, env
        )
    except (_Failed, ValueError):
        return None
    text = raw.decode("utf-8", "surrogateescape")
    if text.endswith("\n") and (
        is_placeholder(text[:-1]) or is_not_a_file(text[:-1])
    ):
        return None
    return text


# -- pruning -------------------------------------------------------------


def prune(objects: Path | str, now: float | None = None) -> int:
    """Remove loose objects older than `PRUNE_AFTER`, and git's leftover
    temporary files with them; the count is of objects."""
    objects = Path(objects)
    cutoff = (time.time() if now is None else now) - PRUNE_AFTER
    count = 0
    try:
        fans = [
            d for d in objects.iterdir() if d.is_dir() and len(d.name) == 2
        ]
    except OSError:
        return 0
    for fan in fans:
        try:
            entries = list(fan.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                if p.stat().st_mtime >= cutoff:
                    continue
                p.unlink()
            except OSError:
                continue
            if _LOOSE.fullmatch(p.name):
                count += 1
        with contextlib.suppress(OSError):
            fan.rmdir()
    for p in objects.glob("tmp_obj_*"):
        with contextlib.suppress(OSError):
            if p.stat().st_mtime < cutoff:
                p.unlink()
    return count
