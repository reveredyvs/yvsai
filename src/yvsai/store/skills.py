"""Skills: reusable procedures the model loads on demand."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yvsai import paths
from yvsai.core import provenance

# What Tier 1 shows of a description.
DESC_IN_INDEX = 250
MAX_NAME = 64
MAX_BODY = 24_000  # a skill longer than this is a document, not a skill
# How much of a SKILL.md is read for its frontmatter.
FM_READ = 65_536
SCRIPT_EXT = frozenset(
    {
        ".py",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".js",
        ".cjs",
        ".mjs",
        ".ts",
        ".rb",
        ".pl",
        ".php",
        ".lua",
        ".ps1",
        ".bat",
        ".cmd",
    }
)


def is_script(rel: str, mode: int = 0) -> bool:
    """A markdown file marked 777 is still markdown."""
    name = rel.rsplit("/", 1)[-1]
    ext = ("." + name.rsplit(".", 1)[1].lower()) if "." in name else ""
    if ext in SCRIPT_EXT:
        return True
    return not ext and bool(mode & 0o111)


# A runner's namespace in front of a skill's name: `plugin:name`.
_NAMESPACED = re.compile(r"^[A-Za-z0-9][\w-]*:(?!/)(\S+)$")


def unprintable(text: str) -> bool:
    """Whether `text` holds a control or format character: a newline, an
    escape, a bidi override."""
    if text.isascii() and text.isprintable():
        return False
    import unicodedata

    return any(unicodedata.category(ch) in ("Cc", "Cf") for ch in text)


def scrubbed(text: str) -> str:
    """`text` with each control or format character made a `?`."""
    import unicodedata

    return "".join(
        "?" if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in text
    )


def loaded_note() -> str:
    """The note that rides after every loaded skill, built for each load."""
    return provenance.system_note(
        "[System: this skill is now active. Follow it. To use a skill it "
        "names, call skill_load — one inside it by the path listed. To run "
        "a script it names, use bash with the script's path under the "
        "folder above.]",
        kind="loaded",
    )


def _seed_source() -> Path | None:
    """The bundled skills tree read through importlib.resources so it resolves
    the same from a source checkout and from the compiled build, where it is
    package data beside soul.md."""
    try:
        from importlib import resources

        p = resources.files("yvsai") / "data" / "skills"
        return Path(str(p)) if p.is_dir() else None
    except (ImportError, ModuleNotFoundError, OSError):
        return None


last_added: list[str] = []


def seed(dest: Path | None = None, source: Path | None = None) -> list[str]:
    import os
    import shutil

    last_added.clear()
    if os.environ.get("YVSAI_NO_SEED"):
        return []
    src = source if source is not None else _seed_source()
    if src is None or not src.is_dir():
        return []
    dest = dest if dest is not None else paths.skills_dir()
    dest.mkdir(parents=True, exist_ok=True)
    # The names already dealt with, whether or not their directory is still
    # here.
    marker = dest / ".seeded"
    try:
        done = set(marker.read_text().split())
    except OSError:
        done = set()
    files_marker = dest / ".seeded-files"
    try:
        offered = set(files_marker.read_text().splitlines())
    except OSError:
        offered = set()
    installed, shipped = [], set()
    for d in sorted(src.iterdir()):
        if not (d / "SKILL.md").is_file():
            continue
        files = _shipped_files(d)
        shipped.update(f"{d.name}/{rel}" for rel in files)
        here = dest / d.name
        if d.name not in done and not here.exists():
            shutil.copytree(d, here)
            installed.append(d.name)
            continue
        if here.is_symlink() or not here.is_dir():
            continue
        for rel in files:
            key = f"{d.name}/{rel}"
            if key in offered:
                continue
            if _add_missing(d / rel, here, rel):
                last_added.append(key)
    if installed:
        done.update(installed)
        marker.write_text("\n".join(sorted(done)) + "\n")
    if not shipped <= offered:
        files_marker.write_text("\n".join(sorted(offered | shipped)) + "\n")
    return installed


def seed_note() -> str:
    """What the last `seed()` added to skills this home had, in a line."""
    if not last_added:
        return ""
    per: dict[str, int] = {}
    for key in last_added:
        name = key.split("/", 1)[0]
        per[name] = per.get(name, 0) + 1
    n = len(last_added)
    return (
        f"skills: added {n} file{'' if n == 1 else 's'} the bundled skills "
        f"ship with and yours lacked — "
        + ", ".join(f"{k} ({v})" for k, v in sorted(per.items()))
        + "; nothing you have was changed"
    )


def _shipped_files(d: Path) -> list[str]:
    """Every regular file a bundled skill ships, relative and sorted."""
    out = []
    for f in sorted(d.rglob("*")):
        rel = f.relative_to(d)
        if any(p in SKIP or p.startswith(".") for p in rel.parts[:-1]):
            continue
        if f.is_file() and not f.is_symlink():
            out.append(rel.as_posix())
    return out


def _add_missing(src: Path, skill: Path, rel: str) -> bool:
    import os
    import shutil

    target = skill / rel
    if os.path.lexists(target):
        return False
    root = skill.resolve()
    parent = target.parent
    # Each folder on the way that already exists must be a real folder
    # inside the skill, not a link to somewhere else.
    probe = skill
    for part in Path(rel).parts[:-1]:
        probe = probe / part
        if probe.is_symlink() or (probe.exists() and not probe.is_dir()):
            return False
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if not parent.resolve().is_relative_to(root):
            return False
        shutil.copy2(src, target)
    except OSError:
        return False
    return True


DRAFTS = ".drafts"  # where the model may write; the index never reads it
SKIP = {
    ".git",
    ".github",
    "__pycache__",
    "node_modules",
    ".venv",
    ".archive",
    DRAFTS,
}


@dataclass
class Skill:
    name: str
    description: str
    path: Path
    platforms: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)
    plugin: str = ""
    kind: str = "skill"
    # A command a manifest's `commands` map writes inline (`content`): its
    # body, where every other skill's is read off `path`.
    text: str | None = None
    # Where it is installed: "everywhere", the home's folder, or "project",
    # this project's own (`paths.project_skills_dir`)
    scope: str = "everywhere"

    @property
    def short(self) -> str:
        """The index line's description: one line, whole up to `DESC_IN_INDEX`,
        cut on a word past it."""
        d = " ".join(self.description.split())
        if len(d) <= DESC_IN_INDEX:
            return d
        cut = d[: DESC_IN_INDEX - 1]
        if " " in cut[DESC_IN_INDEX // 2 :]:
            cut = cut[: cut.rfind(" ")]
        return cut.rstrip(" ,;:") + "…"

    def body(self) -> str:
        """The markdown after the frontmatter."""
        if self.text is not None:
            text = self.text
        else:
            try:
                raw = self.path.read_text(errors="replace")
            except OSError as e:
                return f"(could not read skill: {e})"
            text = _split(raw)[1]
        if not self.plugin:
            return text[:MAX_BODY]
        from yvsai.store.plugins import loaders

        text = _plugin_text(text, self.plugin)
        if self.kind == "command":
            return loaders.command_body(text)
        return text[:MAX_BODY]

    @property
    def argument_hint(self) -> str:
        """Its `argument-hint` (`argumentHint` in a manifest's command map):
        shown beside it in the `/` list and once its name is typed."""
        raw = self.meta.get("argument-hint")
        if raw in (None, "", []):
            raw = self.meta.get("argumentHint")
        if isinstance(raw, list):
            raw = " ".join(f"[{x}]" for x in raw)
        text = scrubbed(" ".join(str(raw or "").split()))
        return text[:60]

    @property
    def allowed_tools(self) -> list[str]:
        """The rules its `allowed-tools` lists (`allowedTools` in a manifest's
        command map): what runs without a card in the turn it is loaded in."""
        from yvsai.store.plugins.runs import rules

        raw = self.meta.get("allowed-tools")
        if raw in (None, "", []):
            raw = self.meta.get("allowedTools")
        return rules(raw) if raw not in (None, "", []) else []

    def usable_here(self) -> bool:
        """Platform gate."""
        if not self.platforms:
            return True
        want = {"linux": "linux", "macos": "darwin", "windows": "win32"}
        return any(
            sys.platform.startswith(want.get(p, p)) for p in self.platforms
        )


_FM = re.compile(r"\A﻿?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.S)


def _split(text: str) -> tuple[dict[str, Any], str]:
    """(frontmatter, body)."""
    m = _FM.match(text)
    if not m:
        return {}, text
    return _parse_fm(m.group(1)), text[m.end() :]


def _scalar(v: str) -> Any:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_scalar(x) for x in inner.split(",")]
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    return v


def fold_block_scalars(block: str) -> str:
    """Collapse YAML `key: >` and `key: |` blocks onto their key line."""
    out: list[str] = []
    lines = block.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^([A-Za-z0-9_-]+):\s*([|>])[+-]?\s*$", line)
        if not m:
            out.append(line)
            i += 1
            continue
        key, style = m.group(1), m.group(2)
        i += 1
        body: list[str] = []
        while i < len(lines) and (
            not lines[i].strip() or lines[i][:1] in " \t"
        ):
            body.append(lines[i].strip())
            i += 1
        text = " ".join(b for b in body if b).strip()
        out.append(f"{key}: {text}")
    return "\n".join(out)


def _parse_fm(block: str) -> dict[str, Any]:
    """Top-level `key: value`, plus `- item` lists."""
    out: dict[str, Any] = {}
    key: str | None = None
    for line in fold_block_scalars(block).split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.lstrip().startswith("- ") and key:
            out.setdefault(key, [])
            if isinstance(out[key], list):
                out[key].append(_scalar(line.lstrip()[2:]))
            continue
        if line[:1] in (" ", "\t"):  # nested: record it, don't parse it
            continue
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        key = k.strip()
        if key in out:
            # The first spelling of a key holds.
            key = None
            continue
        val = _scalar(v)
        out[key] = val if v.strip() else []
    return out


_NAMED_FILE = re.compile(
    r"(?<![\w/.-])([\w./-]+\.(?:md|py|sh|js|ts|txt|json|ya?ml|html|xsd))\b"
)


def _listing(folder: Path, sub_dirs: set[str], body: str) -> list[str]:
    """The lines under a loaded skill that say what is in its folder."""
    rows: list[str] = []
    every: list[str] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return rows
    for p in entries:
        if p.name.startswith(".") or p.name in SKIP:
            continue
        if p.is_file() and not p.is_symlink():
            every.append(p.name)
            if p.name != "SKILL.md":
                rows.append(f"  {p.name}")
            continue
        if not p.is_dir() or p.is_symlink() or p.name in sub_dirs:
            continue
        files = sorted(
            (f for f in p.rglob("*") if f.is_file() and not f.is_symlink()),
            key=lambda f: (len(f.relative_to(p).parts), str(f)),
        )
        files = [
            f
            for f in files
            if not any(
                part in SKIP or part.startswith(".")
                for part in f.relative_to(p).parts[:-1]
            )
        ]
        every += [str(f.relative_to(folder)) for f in files]
        rels = [str(f.relative_to(p)) for f in files]
        scripts = [
            r
            for r, f in zip(rels, files, strict=True)
            if is_script(r, f.stat().st_mode)
        ]
        n = len(files)
        count = f"{n} file{'' if n == 1 else 's'}"
        if scripts:
            shown = ", ".join(scripts[:12])
            more = (
                f" and {len(scripts) - 12} more" if len(scripts) > 12 else ""
            )
            rows.append(f"  {p.name}/ — {count}; scripts: {shown}{more}")
        else:
            shown = ", ".join(rels[:6]) + (", …" if n > 6 else "")
            rows.append(f"  {p.name}/ — {count}: {shown}")
    out = ["", "In the folder:"] + rows if rows else []
    # A name the text gives that the disk spells otherwise
    lower = {e.lower(): e for e in every}
    seen: set[str] = set()
    for m in _NAMED_FILE.finditer(body or ""):
        said = m.group(1).lstrip("./")
        if said in seen or said in every:
            continue
        seen.add(said)
        real = lower.get(said.lower())
        if real and real != said:
            out.append(f"The text says {said}; the file is {real}.")
    return out


class SkillIndex:
    """Scans the skills directory."""

    def __init__(self, root: Path | None = None, extra=None, project=None):
        self.root = root or paths.skills_dir()
        # A callable returning `[(name, path, plugin id, kind)]`: the
        # skills and commands of the plugins enabled here
        # (`plugin_entries`).
        self.extra = extra
        # A callable returning this project's own skills folder, or
        # None where there is no project (`paths.project_skills_dir`).
        self.project = project
        self.skills: dict[str, Skill] = {}
        self.shadowed: dict[str, Path] = {}
        self._stamp: tuple = ()
        self.errors: list[str] = []
        self._snapshot: str | None = None

    def project_root(self) -> Path | None:
        """This project's skills folder, or None: no project, no callable, or
        one that names the home's own folder."""
        if self.project is None:
            return None
        try:
            got = self.project()
        except Exception:  # noqa: BLE001
            return None
        if got is None:
            return None
        got = Path(got)
        return None if got == self.root else got

    def root_for(self, scope: str = "everywhere") -> Path:
        """The folder an install, an accept or a new skill writes for `scope`:
        "everywhere" the home's, "project" this project's."""
        if scope == "everywhere":
            return self.root
        if scope != "project":
            raise ValueError(
                f"{scope!r} is not a scope — everywhere or project"
            )
        got = self.project_root()
        if got is None:
            raise ValueError(
                "there is no project here to install it for — this "
                "folder has no project of its own, so install it "
                "everywhere"
            )
        return got

    def _roots(self) -> list[tuple[str, Path]]:
        """(scope, folder) in the order a name is taken: this project's own
        first, so it wins a name the home also holds."""
        out = []
        proj = self.project_root()
        if proj is not None:
            out.append(("project", proj))
        out.append(("everywhere", self.root))
        return out

    def _extras(self) -> list[tuple[str, Path, str, str]]:
        if self.extra is None:
            return []
        try:
            return list(self.extra() or [])
        except Exception:  # noqa: BLE001
            return []

    def _fingerprint(self, extras=()) -> tuple:
        """(path, mtime) for every SKILL.md and which plugin entries are in
        force, so turning a plugin on or off is a change too."""
        out = []
        for _, root in self._roots():
            if not root.is_dir():
                continue
            for f in self._skill_files(root):
                try:
                    out.append((str(f), f.stat().st_mtime_ns))
                except OSError:
                    continue
        plugged = tuple((n, str(f), pid, k) for n, f, pid, k in extras)
        if not out and not plugged:
            return ()
        return (tuple(sorted(out)), plugged)

    def _skill_files(self, root: Path | None = None):
        """Every top-level skill's SKILL.md under `root` (the home's where none
        is named), in a fixed order."""
        import os

        root = self.root if root is None else root
        for dirpath, dirnames, filenames in os.walk(root):
            if "SKILL.md" in filenames and Path(dirpath) != root:
                dirnames[:] = []
                yield Path(dirpath) / "SKILL.md"
                continue
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP and not d.startswith(".")
            )

    def refresh(self, force: bool = False) -> SkillIndex:
        extras = self._extras()
        fp = self._fingerprint(extras)
        if not force and fp == self._stamp and self.skills:
            return self
        self._stamp = fp
        self.skills = {}
        self.shadowed = {}
        self.errors = []
        for scope, root in self._roots():
            self._take(scope, root)
        for name, f, pid, kind in extras:
            sk = self._plugin_entry(name, Path(f), pid, kind)
            if sk is None or not sk.usable_here():
                continue
            if name in self.skills:
                said = (
                    f"{name}: a skill of yours has this name — plugin "
                    f"{pid}'s is not listed"
                )
                self.errors.append(said)
                _lost(f"skill:{name}", said)
                continue
            self.skills[name] = sk
        return self

    def _take(self, scope: str, root: Path) -> None:
        """Index one folder's skills, as `scope`'s."""
        for f in self._skill_files(root) if root.is_dir() else ():
            sk = self._read(f)
            if sk is None or not sk.usable_here():
                continue
            sk.scope = scope
            name = sk.name
            if name in self.skills:
                held = self.skills[name]
                if held.scope != scope:
                    self.shadowed[name] = f
                    continue
                # The folder named for the skill keeps the
                # name; one that only claims it does not,
                # whichever sorts first.
                if f.parent.name == name and held.path.parent.name != name:
                    self.errors.append(
                        f"{name}: duplicate — {held.path} shadowed"
                    )
                    self.skills[name] = sk
                else:
                    self.errors.append(f"{name}: duplicate — {f} shadowed")
                continue
            self.skills[name] = sk

    def _plugin_entry(
        self, name: str, f: Path, pid: str, kind: str
    ) -> Skill | None:
        """A plugin's skill or command under the name its manifest gave it: its
        frontmatter cannot claim another."""
        if kind != "command":
            sk = self._read(f, name=name)
            if sk is not None:
                sk.plugin = pid
            return sk
        from yvsai.store.plugins import loaders

        # A `commands` map entry: its own fields over the file's
        # frontmatter, its body inline or the file.
        given = loaders.command_meta(pid, name)
        inline = given.get("content") if isinstance(given, dict) else None
        if isinstance(inline, str):
            fm, body = {}, inline
        else:
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    fm, body = _split(fh.read(FM_READ))
            except OSError as e:
                self.errors.append(f"{f}: {e}")
                return None
        for key, as_skill in (
            ("description", "description"),
            ("argumentHint", "argument-hint"),
            ("model", "model"),
            ("allowedTools", "allowed-tools"),
        ):
            if given.get(key):
                fm[as_skill] = given[key]
        desc = loaders.command_description(fm, body)
        if not desc:
            self.errors.append(f"{name}: no description — not indexed")
            return None
        return Skill(
            name=name,
            description=desc,
            path=f,
            meta=fm,
            plugin=pid,
            kind="command",
            text=inline if isinstance(inline, str) else None,
        )

    def _read(
        self, f: Path, name: str | None = None, errors: list | None = None
    ) -> Skill | None:
        """One SKILL.md's index entry, or None with the reason recorded."""
        errors = self.errors if errors is None else errors
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                head = fh.read(FM_READ)
        except OSError as e:
            errors.append(f"{f}: {e}")
            return None
        fm, _ = _split(head)
        name = name or str(fm.get("name") or f.parent.name).strip()[:MAX_NAME]
        desc = str(fm.get("description") or "").strip()
        if not name:
            errors.append(f"{f}: no name")
            return None
        if not desc:
            # Without a description the model cannot tell whether
            # to load it, so it would sit in the prompt costing
            # tokens for nothing.
            why = (
                "its frontmatter does not close"
                if head.startswith("---") and not fm
                else "no description"
            )
            errors.append(f"{name}: {why} — not indexed")
            return None
        plats = fm.get("platforms") or ()
        if isinstance(plats, str):
            plats = (plats,)
        return Skill(
            name=name,
            description=desc,
            path=f,
            platforms=tuple(str(p) for p in plats),
            meta=fm,
        )

    # -- tiers ------------------------------------------------------------

    def index_block(self) -> str:
        """Tier 1."""
        if self._snapshot is None:
            return self.refresh_snapshot()
        return self._snapshot

    def refresh_snapshot(self) -> str:
        """Re-take the snapshot."""
        self._snapshot = self._build_block()
        return self._snapshot

    def _build_block(self) -> str:
        self.refresh()
        if not self.skills:
            return ""
        from yvsai.core import provenance

        lines = [
            "## Skills",
            "Procedures for specific kinds of work. If one matches what you "
            "are about to do, call skill_load(name) FIRST and follow it — it "
            "is how that work is done here.",
            # One header for the section rather than a marker per
            # line.
            provenance.SKILLS_HEADER,
            "",
        ]
        entries = "\n".join(
            f"- {' '.join(s.name.split())}: {s.short}"
            for s in sorted(self.skills.values(), key=lambda x: x.name)
        )
        lines.append(provenance.defang(entries))
        return "\n".join(lines)

    # -- one skill --------------------------------------------------------

    def find(self, name: str) -> Skill | None:
        """An index name, or a bundle's path to a skill inside it."""
        self.refresh()
        key = str(name or "").strip().strip("/")
        if key in self.skills:
            return self.skills[key]
        if (ns := _NAMESPACED.match(key)) and ns.group(1) != key:
            return self.find(ns.group(1))
        top, _, rest = key.partition("/")
        parent = self.skills.get(top)
        if parent is None or not rest:
            return None
        base = parent.path.parent.resolve()
        d = (base / rest).resolve()
        f = d / "SKILL.md"
        if base not in d.parents or not f.is_file():
            return None
        return self._read(f, name=key, errors=[])

    def typed(self, word: str) -> str | None:
        """The skill a user's `/word` names, or None."""
        self.refresh()
        key = str(word or "").strip().lower()
        if not key:
            return None
        by_lower = {n.lower(): n for n in self.skills}
        if key in by_lower:
            return by_lower[key]
        if ":" in key:
            return None
        hits = [n for n in self.skills if n.lower().split(":", 1)[-1] == key]
        return hits[0] if len(hits) == 1 else None

    def subskills(self, s: Skill) -> list[tuple[str, Skill]]:
        """(path relative to `s`'s folder, entry) for each skill inside it:
        every SKILL.md below it with none in between."""
        import os

        base = s.path.parent
        out: list[tuple[str, Skill]] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP and not d.startswith(".")
            )
            if Path(dirpath) == base:
                continue
            if "SKILL.md" in filenames:
                dirnames[:] = []
                rel = str(Path(dirpath).relative_to(base))
                sub = self._read(Path(dirpath) / "SKILL.md", errors=[])
                if sub is not None:
                    out.append((rel, sub))
        return out

    def view(self, name: str) -> str:
        """Tier 2."""
        self.refresh()
        s = self.find(name)
        if s is None:
            return self._missing(str(name or ""))
        if s.kind == "command":
            return "\n".join(
                [
                    f"# {s.name}",
                    f"From the plugin {s.plugin}.",
                    "",
                    s.description,
                    "",
                    s.body().strip(),
                ]
            )
        folder = s.path.parent.resolve()
        out = [
            f"# {s.name}",
            f"Folder: {folder} — paths in this text are relative to it.",
            "",
            s.description,
            "",
            s.body().strip(),
        ]
        subs = self.subskills(s)
        out += _listing(folder, {rel for rel, _ in subs}, s.body())
        if subs:
            out += [
                "",
                f"Skills inside this one — load one with "
                f'skill_load("{s.name}/{subs[0][0]}"):',
            ]
            out += [
                f"  {s.name}/{rel}: {' '.join(sub.description.split())}"
                for rel, sub in subs
            ]
        if "/" in s.name:
            out += ["", f"Part of {s.name.split('/', 1)[0]}."]
        if s.plugin:
            out += ["", f"From the plugin {s.plugin}."]
        return "\n".join(out)

    def _missing(self, name: str) -> str:
        key = name.strip()
        inside = []
        for top in self.skills.values():
            for rel, sub in self.subskills(top):
                leaf = rel.rsplit("/", 1)[-1]
                if key and key in (leaf, str(sub.meta.get("name") or "")):
                    inside.append(f"{top.name}/{rel}")
        if inside:
            return (
                f"error: {key!r} is a skill inside another — "
                f'skill_load("{inside[0]}") loads it.'
            )
        near = [n for n in self.skills if key.lower() in n.lower()]
        if not near:
            import difflib

            near = difflib.get_close_matches(key, list(self.skills), 3, 0.5)
        hint = f" Did you mean: {', '.join(near)}?" if near else ""
        return (
            f"error: no skill named {key!r}."
            f"{hint or ' The Skills list in your prompt has every name.'}"
        )

    def names(self) -> list[str]:
        self.refresh()
        return sorted(self.skills)

    # -- drafts -----------------------------------------------------------

    def _slug(self, name: str, strict: bool = False) -> str:
        """A directory name from a skill name."""
        raw = (name or "").strip()
        if strict and (
            "/" in raw or "\\" in raw or raw.startswith(".") or not raw
        ):
            raise ValueError(
                f"{name!r} is not a skill name — lowercase letters, digits "
                f"and hyphens only"
            )
        slug = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")[:MAX_NAME]
        if not slug:
            raise ValueError("name must contain a letter or digit")
        return slug

    def drafts_dir(self) -> Path:
        """The home's `.drafts/`, whatever scope a draft is proposed for: the
        index reads neither scope's drafts, and one folder of them is one list
        for the user to review."""
        return self.root / DRAFTS

    def _proposed(self, slug: str) -> Path:
        """Only "project" is written; none is the home, which is what every
        draft from before scopes means."""
        return self.drafts_dir() / f"{slug}.scope"

    # What a draft may carry beside its body. A helper script and a
    # reference or two, not an archive: an install is skill_install's.
    DRAFT_FILES = 50
    DRAFT_FILE_BYTES = 200_000

    def draft(
        self,
        name: str,
        description: str,
        body: str = "",
        files: dict | None = None,
        scope: str = "everywhere",
    ) -> Path:
        """Write a proposed skill somewhere the index does not look."""
        slug = self._slug(name, strict=True)
        if (self.root_for(scope) / slug / "SKILL.md").exists():
            raise FileExistsError(
                f"{slug} already exists — a draft may not overwrite a skill "
                f"you approved"
            )
        extra = self._draft_files(files or {})
        d = self.drafts_dir() / slug
        if d.exists():
            import shutil

            shutil.rmtree(d)
        d.mkdir(parents=True)
        f = d / "SKILL.md"
        one_line = " ".join(str(description or "").split())
        f.write_text(
            "---\n"
            f"name: {slug}\n"
            f"description: {one_line}\n"
            "---\n\n" + (body or "").strip() + "\n"
        )
        for rel, text in extra.items():
            target = d / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        proposed = self._proposed(slug)
        if scope == "project":
            proposed.write_text("project\n")
        else:
            proposed.unlink(missing_ok=True)
        return f

    def _draft_files(self, files: dict) -> dict[str, str]:
        """`files` checked: relative paths inside the draft, no dot-folder, not
        SKILL.md, within the count and the size."""
        import posixpath

        if not isinstance(files, dict):
            raise ValueError("files must map a path to its text")
        if len(files) > self.DRAFT_FILES:
            raise ValueError(
                f"a draft carries at most {self.DRAFT_FILES} files"
            )
        out: dict[str, str] = {}
        for rel, text in files.items():
            raw = str(rel or "").replace("\\", "/")
            norm = posixpath.normpath(raw) if raw else ""
            parts = norm.split("/")
            if unprintable(raw):
                raise ValueError(
                    f"{rel!r} holds a control character — a file name "
                    f"must be printable"
                )
            if (
                not raw
                or raw.startswith("/")
                or norm in (".", "SKILL.md")
                or ".." in parts
                or any(p.startswith(".") for p in parts)
            ):
                raise ValueError(
                    f"{rel!r} is not a path inside the draft — relative, "
                    f"no '..', no dot-folder, and not SKILL.md"
                )
            body = str(text or "")
            if len(body.encode()) > self.DRAFT_FILE_BYTES:
                raise ValueError(
                    f"{rel} is over {self.DRAFT_FILE_BYTES:,} bytes"
                )
            out[norm] = body
        return out

    def drafts(self) -> list[Skill]:
        d = self.drafts_dir()
        if not d.is_dir():
            return []
        out = []
        for f in sorted(d.glob("*/SKILL.md")):
            fm, _ = _split(f.read_text(errors="replace"))
            try:
                asked = self._proposed(f.parent.name).read_text().strip()
            except OSError:
                asked = ""
            out.append(
                Skill(
                    name=str(fm.get("name") or f.parent.name),
                    description=str(fm.get("description") or ""),
                    path=f,
                    scope="project" if asked == "project" else "everywhere",
                )
            )
        return out

    def accept_refusal(self, name: str, scope: str = "everywhere") -> str:
        """Why the draft `name` cannot go live in `scope`, or ""."""
        slug = self._slug(name)
        if not (self.drafts_dir() / slug / "SKILL.md").exists():
            return f"no draft named {slug!r}"
        try:
            dest = self.root_for(scope) / slug
        except ValueError as e:
            return str(e)
        if (dest / "SKILL.md").exists():
            return f"{slug} already exists at {dest}"
        held = self.find(slug)
        if held is None or (scope == "project" and held.scope != "project"):
            return ""
        if scope != "project" and held.scope == "project":
            return (
                f"this project has its own skill named {slug}, at "
                f"{held.path.parent}, and goes on using it over one made "
                f"live everywhere — accept it for this project only, or "
                f"reject the draft"
            )
        return (
            f"a skill named {slug} is already installed at "
            f"{held.path.parent} — reject the draft, or draft it under "
            f"another name"
        )

    @staticmethod
    def _tree(d: Path) -> tuple[list[tuple[str, bool]], str]:
        """(path, is a script) for every file under `d`, and a sha256 over the
        same pass: each path, whether it runs, its bytes."""
        import hashlib

        h = hashlib.sha256()
        files = []
        for f in sorted(d.rglob("*")):
            if f.is_symlink() or not f.is_file():
                continue
            rel = str(f.relative_to(d))
            script = is_script(rel, f.stat().st_mode)
            files.append((rel, script))
            h.update(rel.encode() + b"\0")
            h.update(b"x" if script else b"-")
            h.update(f.read_bytes() + b"\0")
        return files, h.hexdigest()

    def draft_snapshot(self, name: str) -> tuple[list[tuple[str, bool]], str]:
        """A draft's files and the digest of that one reading, for the accept
        card and then `accept(digest=)`."""
        d = self.drafts_dir() / self._slug(name)
        if not (d / "SKILL.md").exists():
            raise KeyError(f"no draft named {self._slug(name)!r}")
        return self._tree(d)

    def draft_files(self, name: str) -> list[tuple[str, bool]]:
        """(path, is a script) for every file of a draft, sorted."""
        return self.draft_snapshot(name)[0]

    def draft_digest(self, name: str) -> str:
        return self.draft_snapshot(name)[1]

    def accept(
        self, name: str, digest: str | None = None, scope: str = "everywhere"
    ) -> Path:
        """Make a draft live, in `scope`'s folder: the home's, the default, or
        this project's."""
        import os
        import shutil

        slug = self._slug(name)
        src = self.drafts_dir() / slug
        root = self.root_for(scope)  # a ValueError where there is none
        if why := self.accept_refusal(name, scope):
            if why.startswith("no draft"):
                raise KeyError(why)
            raise FileExistsError(why)
        root.mkdir(parents=True, exist_ok=True)
        dest = root / slug
        if digest is None:
            shutil.move(str(src), str(dest))
        else:
            # A dot-folder at the root: the index walk passes it
            # by. In the folder it goes live in, so the last step
            # is a rename there.
            staged = root / f".accepting-{slug}-{os.getpid()}"
            os.rename(src, staged)
            if self._tree(staged)[1] != digest:
                if src.exists():
                    shutil.rmtree(staged)  # a newer draft is in its place
                else:
                    os.rename(staged, src)
                raise ValueError(
                    f"the draft {slug} changed after it was shown — run "
                    f"/skills accept {slug} again to see it as it is now"
                )
            os.rename(staged, dest)
        self._proposed(slug).unlink(missing_ok=True)
        self.refresh(force=True)
        self.refresh_snapshot()
        return dest

    def reject(self, name: str) -> bool:
        """Drop a draft."""
        import shutil

        d = self.drafts_dir() / self._slug(name)
        if not (d / "SKILL.md").exists():
            return False
        shutil.rmtree(d, ignore_errors=True)
        self._proposed(self._slug(name)).unlink(missing_ok=True)
        return True

    def create(
        self,
        name: str,
        description: str,
        body: str = "",
        scope: str = "everywhere",
    ) -> Path:
        """Scaffold a new skill, in the home's folder or this project's."""
        slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:MAX_NAME]
        if not slug:
            raise ValueError("name must contain a letter or digit")
        d = self.root_for(scope) / slug
        d.mkdir(parents=True, exist_ok=True)
        f = d / "SKILL.md"
        if f.exists():
            raise FileExistsError(f"{slug} already exists at {f}")
        f.write_text(
            "---\n"
            f"name: {slug}\n"
            f"description: {description.strip()}\n"
            "---\n\n"
            + (
                body.strip()
                or "Write the procedure here. Numbered steps work well.\n"
                "Anything in this body is loaded only when the skill is used.\n"
            )
        )
        self.refresh(force=True)
        self.refresh_snapshot()
        return f

    def stats(self) -> dict:
        self.refresh()
        block = self.index_block()
        return {
            "count": len(self.skills),
            "index_chars": len(block),
            "index_tokens": (len(block) + 3) // 4,
            "errors": list(self.errors),
            "root": str(self.root),
            # This project's own folder, "" where there is no
            # project.
            "project": str(self.project_root() or ""),
        }


def plugin_entries() -> list[tuple[str, Path, str, str]]:
    """The skills and commands of the plugins enabled in this project."""
    from yvsai.store.plugins import loaders

    return loaders.skill_entries(paths.current_scope())


def _plugin_text(text: str, pid: str) -> str:
    """A plugin skill's text with its own variables written out, the version
    and data folders of the plugin enabled here."""
    from yvsai.store.plugins import fence, loaders

    got = loaders.plugin(pid)
    if got is None:
        return text
    inst, plan = got
    return fence.substitute(text, inst, plan, env=False, placeholder=True)


def _lost(key: str, sentence: str) -> None:
    try:
        from yvsai.store.plugins import loaders

        loaders.note_lost(key, sentence)
    except Exception:  # noqa: BLE001
        pass


index = SkillIndex(extra=plugin_entries, project=paths.project_skills_dir)
