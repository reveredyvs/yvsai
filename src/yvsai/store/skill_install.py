"""Installing a skill somebody else wrote."""

from __future__ import annotations

import io
import os
import posixpath
import re
import shutil
import stat
import tarfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from yvsai.store.skills import (
    MAX_NAME,
    SKIP,
    fold_block_scalars,
    is_script,
    scrubbed,
    unprintable,
)

# A skill is markdown and its attachments. Anything larger than this is not
# one, and the cap is on the archive too.
MAX_ARCHIVE = 20_000_000
MAX_FILE = 2_000_000
# The document skills carry their OOXML schemas so the count is per skill and
# generous
MAX_FILES = 500
# The whole read. Every file of a source is read before the skills in it are
# chosen. A real repository of skills is a few MB unpacked.
MAX_UNPACKED = 100_000_000
MAX_ENTRIES = 20_000

ARCHIVE_EXT = (".skill", ".zip", ".tar.gz", ".tgz", ".tar")
ARCHIVE_DIR = ".archive"

_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


@dataclass
class Entry:
    """One regular file of a source, by its path inside it."""

    path: str
    data: bytes
    mode: int = 0o644


@dataclass
class Sub:
    """A skill inside a skill: its folder relative to the bundle."""

    path: str
    name: str
    description: str


@dataclass
class Candidate:
    name: str
    description: str
    requested_tools: str  # `allowed-tools`, on the card; honoured when loaded
    payload: dict[str, bytes] = field(default_factory=dict)
    scripts: list[str] = field(default_factory=list)
    source: str = ""
    subskills: list[Sub] = field(default_factory=list)
    modes: dict[str, int] = field(default_factory=dict)
    dropped: list[str] = field(default_factory=list)

    def size(self) -> int:
        return sum(len(v) for v in self.payload.values())

    @property
    def slug(self) -> str:
        return slug_for(self.name)


def slug_for(name: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(name).lower()).strip("-")[:MAX_NAME]


@dataclass
class Source:
    """A place a skill can be installed from, resolved but not read."""

    kind: str
    url: str = ""
    path: str = ""
    want: str | None = None
    label: str = ""


def tarball_url(owner_repo: str, ref: str = "HEAD") -> str:
    return f"https://codeload.github.com/{owner_repo}/tar.gz/{ref or 'HEAD'}"


_GITHUB = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/", re.I)
_RAW = re.compile(
    r"^https?://raw\.githubusercontent\.com/([\w.-]+)/([\w.-]+)/([^/]+)/?(.*)$",
    re.I,
)
_USAGE = (
    "use owner/repo, owner/repo/path/to/skill, owner/repo@ref, a github "
    "URL (tree/ and blob/ links included), a folder on this machine, or a "
    ".skill/.zip/.tar.gz file"
)


def resolve(spec: str) -> Source:
    s = (spec or "").strip().strip("'\"")
    if not s:
        raise ValueError(f"nothing to install — {_USAGE}")
    if unprintable(s):
        raise ValueError(
            f"{s!r} holds a control character — a source must be printable"
        )
    local = Path(s).expanduser()
    if s.startswith(("/", "~", "./", "../")) or (
        not _GITHUB.match(s) and "://" not in s and local.exists()
    ):
        if local.is_dir():
            return Source("folder", path=str(local), label=str(local))
        if local.is_file() and local.name == "SKILL.md":
            return Source("folder", path=str(local.parent), label=str(local))
        if local.is_file() and local.name.lower().endswith(ARCHIVE_EXT):
            return Source("archive", path=str(local), label=str(local))
        raise ValueError(
            f"{spec!r} is not a skill folder or a .skill/.zip/.tar.gz file"
            + ("" if local.exists() else " — nothing is there")
        )
    raw = _RAW.match(s)
    if raw:
        # `fetch` reads a GitHub blob as its raw file, so the address a
        # model holds after reading a SKILL.md is often this one
        owner, repo, ref, path = raw.groups()
        parts = [p for p in (path or "").split("/") if p]
        if parts and parts[-1] == "SKILL.md":
            parts = parts[:-1]
        want = "/".join(parts) or None
        return Source(
            "github",
            url=tarball_url(f"{owner}/{repo}", ref),
            want=want,
            label=f"{owner}/{repo}@{ref}" + (f"/{want}" if want else ""),
        )
    if "://" in s and not _GITHUB.match(s):
        if not s.lower().startswith("https://"):
            raise ValueError(f"{spec!r}: only https is fetched — {_USAGE}")
        tail = s.split("?", 1)[0].lower()
        if tail.endswith(ARCHIVE_EXT):
            return Source("url", url=s, label=s)
        raise ValueError(
            f"{spec!r} is not GitHub and not an archive file — {_USAGE}"
        )
    rest = _GITHUB.sub("", s).split("#", 1)[0].split("?", 1)[0]
    parts = [p for p in rest.rstrip("/").split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"{spec!r} is not a repository — {_USAGE}")
    owner, repo, more = parts[0], parts[1], parts[2:]
    ref = "HEAD"
    if "@" in repo:
        repo, _, ref = repo.partition("@")
    repo = re.sub(r"\.git$", "", repo)
    if len(more) >= 2 and more[0] in ("tree", "blob"):
        kind, ref, more = more[0], more[1], more[2:]
        # A blob is a file and the skill is its folder.
        if kind == "blob" and more:
            more = more[:-1]
    elif more and more[-1] == "SKILL.md":
        more = more[:-1]
    if not re.fullmatch(r"[\w.-]+", owner) or not re.fullmatch(
        r"[\w.-]+", repo
    ):
        raise ValueError(f"{spec!r} is not a repository — {_USAGE}")
    want = "/".join(more) or None
    label = f"{owner}/{repo}" + (f"@{ref}" if ref != "HEAD" else "")
    if want:
        label += f"/{want}"
    return Source(
        "github",
        url=tarball_url(f"{owner}/{repo}", ref),
        want=want,
        label=label,
    )


def parse_source(spec: str) -> tuple[str, str | None]:
    """(tarball url, path within the repo) for a GitHub source."""
    src = resolve(spec)
    if src.kind != "github":
        raise ValueError(f"{spec!r} is not a GitHub repository")
    return src.url, src.want


def download(url: str, timeout: int = 60, on_hop=None) -> bytes:
    """The archive at `url`, through the program's own download door."""
    from yvsai.core import fetching

    return fetching.download(
        url, on_hop=on_hop, timeout=timeout, max_bytes=MAX_ARCHIVE
    )


def public_hop(url: str) -> bool:
    """Whether a hop may be fetched when nobody typed the address: a public
    host only."""
    from yvsai.core import fetching

    v = fetching.check_url(url)
    return v.verdict == "ask" and not v.reason


def read(src: Source, on_hop=None) -> list[Entry]:
    """Every regular file the source holds, read into memory."""
    if src.kind in ("github", "url"):
        return read_archive(download(src.url, on_hop=on_hop))
    p = Path(src.path)
    if src.kind == "archive":
        if p.stat().st_size > MAX_ARCHIVE:
            raise ValueError(f"{p} is larger than {MAX_ARCHIVE:,} bytes")
        return read_archive(p.read_bytes())
    return read_folder(p)


class _Budget:
    """What a read may take in all, counted as it goes."""

    def __init__(self, what: str):
        self.what, self.n, self.size = what, 0, 0

    def take(self, size: int) -> None:
        self.n += 1
        self.size += max(0, size)
        if self.n > MAX_ENTRIES:
            raise ValueError(
                f"{self.what} holds more than {MAX_ENTRIES:,} files — not a "
                f"skill or a repository of them"
            )
        if self.size > MAX_UNPACKED:
            raise ValueError(
                f"{self.what} unpacks to more than {MAX_UNPACKED:,} bytes"
            )


def read_archive(data: bytes) -> list[Entry]:
    """A tarball or a zip, by its first bytes."""
    out: list[Entry] = []
    budget = _Budget("the archive")
    if data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = [
                i
                for i in zf.infolist()
                if not i.is_dir()
                and not stat.S_ISLNK((i.external_attr >> 16) & 0o177777)
            ]
            for info in infos:
                budget.take(min(info.file_size, MAX_FILE))
            for info in infos:
                mode = (info.external_attr >> 16) & 0o777
                if info.file_size > MAX_FILE:
                    out.append(Entry(info.filename, b"", -1))
                    continue
                out.append(Entry(info.filename, zf.read(info), mode or 0o644))
        return out
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for m in tf:
            if not m.isfile():
                continue
            if m.size > MAX_FILE:
                budget.take(0)
                out.append(Entry(m.name, b"", -1))
                continue
            budget.take(m.size)
            fh = tf.extractfile(m)
            if fh is not None:
                out.append(Entry(m.name, fh.read(), m.mode & 0o777))
    return out


def read_folder(root: Path) -> list[Entry]:
    """A folder on this machine, relative to its parent, so the folder's own
    name is the fallback name the way an archive's is."""
    out: list[Entry] = []
    root = root.resolve()
    base = root.parent
    budget = _Budget(str(root))
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
        for f in sorted(filenames):
            p = Path(dirpath) / f
            try:
                st = p.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = str(p.relative_to(base))
            if st.st_size > MAX_FILE:
                budget.take(0)
                out.append(Entry(rel, b"", -1))
                continue
            budget.take(st.st_size)
            out.append(Entry(rel, p.read_bytes(), st.st_mode & 0o777))
    return out


def _frontmatter(raw: bytes) -> tuple[str, str, str]:
    """(name, description, allowed-tools) from a SKILL.md, best effort."""
    text = raw.decode("utf-8", "replace").lstrip("﻿")
    m = re.match(r"\s*---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.S)
    block = fold_block_scalars(m.group(1)) if m else ""
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            k, _, v = line.partition(":")
            # The first spelling of a key holds, as the index's
            # parser holds it: a second `name:` further down is not
            # a rename.
            fields.setdefault(k.strip().lower(), v.strip().strip("\"'"))
    # Scrubbed: each of these is drawn on the install card.
    return (
        scrubbed(fields.get("name", "")),
        scrubbed(fields.get("description", "")),
        scrubbed(fields.get("allowed-tools", "")),
    )


def _clean(path: str) -> str | None:
    """A path rebuilt from the entry's name, or None when it would leave
    wherever it is unpacked: absolute, or climbing out with `..`."""
    if not path or path.startswith("/") or posixpath.isabs(path):
        return None
    norm = posixpath.normpath(path.replace("\\", "/"))
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def _within(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(folder + "/")


def _matches(folder: str, want: str) -> bool:
    """`want` names `folder` by its last components."""
    return folder == want or folder.endswith("/" + want)


def find_skills(source, want: str | None = None) -> list[Candidate]:
    """Every skill in an archive (bytes) or a list of entries, with its files
    already vetted."""
    entries = read_archive(source) if isinstance(source, bytes) else source
    files: dict[str, Entry] = {}
    for e in entries:
        p = _clean(e.path)
        if p is not None:
            files[p] = e
    dirs = sorted(
        {
            posixpath.dirname(p)
            for p, e in files.items()
            if posixpath.basename(p) == "SKILL.md" and e.mode >= 0
        }
    )
    want_dir = (want or "").strip().strip("/") or None
    if want_dir and want_dir.endswith("SKILL.md"):
        want_dir = posixpath.dirname(want_dir) or None
    if want_dir:
        every = {posixpath.dirname(p) for p in files}
        scopes: set[str] = set()
        for d in every:
            while d:
                if _matches(d, want_dir):
                    scopes.add(d)
                d = posixpath.dirname(d)
        if not scopes:
            return []
        # The outermost of what matched: a match inside another match
        # is already within it.
        scopes = {
            s
            for s in scopes
            if not any(o != s and _within(s, o) for o in scopes)
        }
    else:
        scopes = {""}
    bases: list[str] = []
    for scope in sorted(scopes):
        inside = [d for d in dirs if _within(d, scope)]
        for d in inside:
            above = [
                o
                for o in inside
                if o != d and _within(d, o) and _within(o, scope)
            ]
            if not above:
                bases.append(d)
    out = []
    for base in sorted(set(bases)):
        c = _candidate(base, files, dirs)
        if c is not None:
            out.append(c)
    return out


def _candidate(base: str, files: dict, dirs: list[str]) -> Candidate | None:
    payload: dict[str, bytes] = {}
    modes: dict[str, int] = {}
    dropped: list[str] = []
    for p, e in sorted(files.items()):
        if not _within(p, base) or p == base:
            continue
        rel = p[len(base) + 1 :] if base else p
        if any(part in SKIP for part in rel.split("/")[:-1]):
            continue
        if unprintable(rel):
            # Named by its repr, so the refusal cannot draw it
            # either.
            dropped.append(f"{rel!r} (a control character in its name)")
            continue
        if e.mode < 0:
            dropped.append(f"{rel} (over {MAX_FILE:,} bytes)")
            continue
        if len(payload) >= MAX_FILES:
            dropped.append(f"{rel} (past {MAX_FILES} files)")
            continue
        payload[rel] = e.data
        modes[rel] = e.mode
    if "SKILL.md" not in payload:
        return None
    name, desc, tools = _frontmatter(payload["SKILL.md"])
    name = name or posixpath.basename(base) or "skill"
    subs: list[Sub] = []
    nested = [d for d in dirs if d != base and _within(d, base)]
    for d in nested:
        if any(o != d and _within(d, o) for o in nested):
            continue
        rel = d[len(base) + 1 :] if base else d
        if any(part in SKIP for part in rel.split("/")) or unprintable(rel):
            continue
        sn, sd, _ = _frontmatter(files[f"{d}/SKILL.md"].data)
        subs.append(Sub(rel, sn or posixpath.basename(d), sd))
    return Candidate(
        name=name,
        description=desc,
        requested_tools=tools,
        payload=payload,
        scripts=sorted(p for p in payload if is_script(p, modes.get(p, 0))),
        source=base,
        subskills=subs,
        modes=modes,
        dropped=dropped,
    )


def refusal(
    c: Candidate, root: Path, held=None, scope: str = "everywhere"
) -> str:
    """Why `c` should not be installed under `root`, or ""."""
    if c.dropped:
        return f"{c.name} cannot be installed whole — " + "; ".join(
            c.dropped[:3]
        )
    if not c.description.strip():
        return (
            f"{c.name}'s SKILL.md has no description, so the skills index "
            f"would not list it — nothing to install"
        )
    if not _SLUG.match(c.slug):
        return f"{c.name!r} is not a usable skill name"
    dest = root / c.slug
    if held is None or held.path.parent.resolve() == dest.resolve():
        return ""
    theirs = getattr(held, "scope", "everywhere")
    if scope == "project" and theirs != "project":
        return ""
    if scope != "project" and theirs == "project":
        return (
            f"this project has its own skill named {c.name}, at "
            f"{held.path.parent}, and goes on using it over one installed "
            f"everywhere — install it for this project only, with replace, "
            f"or remove this project's first"
        )
    return (
        f"a skill named {c.name} is already installed at "
        f"{held.path.parent}; this one would be shadowed by it"
    )


def root_for(scope: str = "everywhere") -> Path:
    """The folder `scope` installs into (`SkillIndex.root_for`): the home's
    skills, or this project's own."""
    from yvsai.store import skills

    return skills.index.root_for(scope)


def scope_line(scope: str = "everywhere") -> str:
    """Where an install goes, in the words the user chose it by, for the top of
    a card: the path on the line under it says the folder, and this says who
    sees it."""
    if scope == "project":
        from yvsai import paths

        here = paths.scope_label() or paths.current_scope()
        return (
            f"Only this project ({here}) — no other project sees it, and "
            f"here it is used over one of the same name installed "
            f"everywhere"
        )
    return "Everywhere — every project can load it"


def card_line(
    c: Candidate, dest: Path, replaced: bool = False, over: Path | None = None
) -> str:
    """What can act comes first: drawn at 80 columns for the docx skill, the
    scripts line sat below 61 file names and off the card."""
    bits = [f"{c.name} → {dest}"]
    if over is not None:
        bits.append(
            f"used in this project over the installed {c.name} at {over}, "
            f"which every other project keeps"
        )
    if replaced:
        bits.append(f"replaces the installed {c.slug} (kept under .archive/)")
    if c.requested_tools:
        bits.append(
            f"asks for tools {c.requested_tools} (they run without a card "
            f"in a turn it is loaded in)"
        )
    if c.subskills:
        k = len(c.subskills)
        bits.append(
            f"with {k} skill{'' if k == 1 else 's'} inside: "
            + ", ".join(s.path for s in c.subskills)
        )
    bits.append("scripts: " + (", ".join(c.scripts) if c.scripts else "none"))
    n = len(c.payload)
    bits.append(f"{n} file{'' if n == 1 else 's'}:")
    folders: dict[str, list[str]] = {}
    for rel in sorted(c.payload):
        d, _, f = rel.rpartition("/")
        folders.setdefault(d, []).append(f)
    for d in sorted(folders, key=lambda x: (x != "", x)):
        bits.append(f"  {d + '/' if d else './'} {', '.join(folders[d])}")
    return "\n".join(bits)


def install(
    candidate: Candidate,
    root: Path | None = None,
    replace: bool = False,
    *,
    scope: str = "everywhere",
) -> Path:
    """Write the skill under `root`, or where `scope` names when no root is
    given (`root_for`): everywhere, the default, or this project only."""
    if root is None:
        root = root_for(scope)
    slug = candidate.slug
    if not _SLUG.match(slug):
        raise ValueError(f"{candidate.name!r} is not a usable skill name")
    if candidate.dropped:
        raise ValueError(
            f"{candidate.name} cannot be installed whole — "
            + "; ".join(candidate.dropped[:3])
            + (
                f" and {len(candidate.dropped) - 3} more"
                if len(candidate.dropped) > 3
                else ""
            )
        )
    root.mkdir(parents=True, exist_ok=True)
    dest = root / slug
    if dest.exists() and not replace:
        raise FileExistsError(f"{slug} is already installed at {dest}")
    stage = root / f".incoming-{slug}-{os.getpid()}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()
    top = stage.resolve()
    try:
        for rel, data in sorted(candidate.payload.items()):
            target = (stage / rel).resolve()
            # Belt to the braces in `_clean`: never write outside
            # the skill, even if something upstream lets a bad path
            # through.
            if top not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            mode = candidate.modes.get(rel, 0o644)
            target.chmod(
                0o755 if (mode & 0o111 and is_script(rel, mode)) else 0o644
            )
        if dest.exists():
            kept = (
                root / ARCHIVE_DIR / f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}"
            )
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(kept))
        stage.rename(dest)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return dest


def install_all(
    candidates,
    root: Path | None = None,
    report: bool = False,
    *,
    scope: str = "everywhere",
):
    """Install a set, skipping what is already there, under `root` or where
    `scope` names (`install`)."""
    if root is None:
        root = root_for(scope)
    done, skipped = [], []
    for c in candidates:
        try:
            if (root / c.slug).exists():
                skipped.append((c.name, "already installed"))
                continue
            install(c, root)
            done.append(c)
        except (ValueError, OSError) as e:
            skipped.append((c.name, str(e)[:80]))
    return (done, skipped) if report else done
