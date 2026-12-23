"""Where a workflow's script comes from, and which ones may run unasked."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from yvsai import paths

# The most of a script read. A workflow is a page or two of JavaScript; one
# past this is not one anybody means to put on a card.
SCRIPT_MAX = 256_000

KINDS = ("person", "repo", "plugin", "shipped", "inline", "path")
STRANGERS = ("inline", "path", "repo")

SAID = {
    "person": "your own workflow",
    "repo": "this repository's workflow",
    "plugin": "a plugin's workflow",
    "shipped": "a workflow that ships with yvsai",
    "inline": "a script the model wrote",
    "path": "a script the model named by its path",
}

# Characters that draw as nothing, or reorder what is drawn
_HIDDEN = re.compile(
    r"(?:[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff])"
)
_PHASE = re.compile(r"""\bphase\(\s*(['"`])((?:(?!\1)[^\\\n$]){1,80})\1""")


@dataclass
class Source:
    """One workflow's script and what is known of it."""

    name: str
    kind: str
    text: str
    path: Path | None = None
    meta: dict = field(default_factory=dict)
    # A plugin's record and plan, whose fence it runs under.
    flow: object = None

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def description(self) -> str:
        d = self.meta.get("description")
        return " ".join(d.split())[:200] if isinstance(d, str) else ""

    @property
    def phases(self) -> list[str]:
        """The phases its meta lists, or the `phase('…')` titles its body names
        as plain literals, in order, each once."""
        got = self.meta.get("phases")
        out: list[str] = []
        if isinstance(got, list):
            for p in got:
                title = p.get("title") if isinstance(p, dict) else p
                if isinstance(title, str) and title.strip():
                    out.append(" ".join(title.split())[:80])
        if not out:
            for m in _PHASE.finditer(self.text):
                t = " ".join(m.group(2).split())
                if t and t not in out:
                    out.append(t)
        return out[:12]


def hidden(text: str) -> str:
    """Where `text` holds a character a card would not show, or ""."""
    text = str(text or "")
    m = _HIDDEN.search(text, 1 if text[:1] == "\ufeff" else 0)
    if m is None:
        return ""
    line = text.count("\n", 0, m.start()) + 1
    return (
        f"the script holds U+{ord(m.group()):04X}, a character that draws "
        f"as nothing or reorders what is drawn, on line {line}; a card "
        f"would not show what runs, so it is refused. Write it without one"
    )


def _meta(text: str) -> dict:
    from yvsai.store.plugins import workflows as wf

    try:
        return wf.read_meta(text[: wf.META_CHARS]) or {}
    except Exception:  # noqa: BLE001
        return {}


def _read(path: Path) -> str | None:
    try:
        with open(path, "rb") as f:
            data = f.read(SCRIPT_MAX + 1)
    except OSError:
        return None
    if len(data) > SCRIPT_MAX:
        return None
    return data.decode("utf-8", "replace")


def _named(meta: dict, path: Path) -> str:
    n = meta.get("name")
    if isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9][\w.-]{0,63}", n):
        return n
    return path.stem


def _folder(folder: Path, kind: str) -> dict[str, Source]:
    out: dict[str, Source] = {}
    try:
        files = sorted(p for p in folder.glob("*.js") if p.is_file())
    except OSError:
        return out
    for p in files:
        text = _read(p)
        if text is None:
            continue
        meta = _meta(text)
        name = _named(meta, p)
        out.setdefault(name, Source(name, kind, text, p, meta))
    return out


def shipped_dir() -> Path:
    import yvsai.data

    return Path(yvsai.data.__file__).resolve().parent / "workflows"


def repo_dir(cwd=None) -> Path:
    """A repository's own workflows, read where the session works and never
    written."""
    return Path(cwd or os.getcwd()) / ".yvsai" / "workflows"


def _plugins(scope=None) -> dict[str, Source]:
    from yvsai.core import workflow

    out: dict[str, Source] = {}
    try:
        flows = workflow.installed(scope)
    except Exception:  # noqa: BLE001
        return out
    for name, flow in flows.items():
        text = _read(flow.path)
        if text is None:
            continue
        out[name] = Source(name, "plugin", text, flow.path, _meta(text), flow)
    return out


def _repo(cwd=None) -> dict[str, Source]:
    """The repository's own, where its folder is trusted: an interactive
    terminal reads none of a folder's own files before somebody said yes
    (`core/trust.py`), and a script named here runs by a word."""
    try:
        from yvsai.core import trust

        if trust.withheld(Path(cwd or os.getcwd())):
            return {}
    except Exception:  # noqa: BLE001
        pass
    return _folder(repo_dir(cwd), "repo")


def available(scope=None, cwd=None) -> dict[str, Source]:
    out: dict[str, Source] = {}
    for group in (
        _folder(paths.user_workflows_dir(), "person"),
        _repo(cwd),
        _plugins(scope),
        _folder(shipped_dir(), "shipped"),
    ):
        for name, src in group.items():
            out.setdefault(name, src)
    return out


def find(name: str, scope=None, cwd=None) -> Source | None:
    key = str(name or "").strip()
    if not key:
        return None
    every = available(scope, cwd)
    if key in every:
        return every[key]
    low = {n.lower(): n for n in every}
    if key.lower() in low:
        return every[low[key.lower()]]
    if ":" in key:
        return None
    hits = [
        s
        for n, s in every.items()
        if s.kind == "plugin" and n.lower().split(":", 1)[-1] == key.lower()
    ]
    return hits[0] if len(hits) == 1 else None


def typed(word: str, scope=None, cwd=None) -> Source | None:
    """The workflow a typed `/word` names, of any source, or None."""
    key = str(word or "").strip()
    if not key or any(c.isspace() or c == "/" for c in key):
        return None
    try:
        return find(key, scope, cwd)
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Entry:
    """One named workflow as the `/` list and `/workflows` show it."""

    name: str
    kind: str
    description: str = ""


class Index:
    """Every named workflow, read off the keystroke path."""

    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self.built = False

    def refresh(self, scope=None, cwd=None) -> None:
        try:
            every = available(scope, cwd)
        except Exception:  # noqa: BLE001
            every = {}
        self.entries = [
            Entry(name, src.kind, src.description)
            for name, src in sorted(every.items())
        ]
        self.built = True

    def typed_names(self) -> list[tuple[str, str]]:
        """`(name, the shortest word that reaches it)` for every entry."""
        full = {e.name.lower() for e in self.entries}
        shorts: dict[str, int] = {}
        for e in self.entries:
            if e.kind == "plugin" and ":" in e.name:
                k = e.name.split(":", 1)[1].lower()
                shorts[k] = shorts.get(k, 0) + 1
        out = []
        for e in self.entries:
            word = e.name
            if e.kind == "plugin" and ":" in e.name:
                short = e.name.split(":", 1)[1]
                if (
                    shorts.get(short.lower()) == 1
                    and short.lower() not in full
                ):
                    word = short
            out.append((e.name, word))
        return out


index = Index()


def inline(text: str) -> Source:
    """A script the model wrote, named by its meta or `inline`."""
    text = str(text or "")
    meta = _meta(text)
    n = meta.get("name")
    name = n if isinstance(n, str) and n.strip() else "inline"
    return Source(" ".join(name.split())[:64], "inline", text, None, meta)


def from_path(path: str, cwd=None) -> Source | str:
    """The script at `path`, or why it cannot be read."""
    raw = str(path or "").strip()
    if not raw:
        return "script_path is empty"
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = Path(cwd or os.getcwd()) / p
    try:
        from yvsai.core import sandbox

        why = sandbox.withheld(str(p), cwd=str(cwd or os.getcwd()))
    except Exception:  # noqa: BLE001
        why = ""
    if why:
        return f"{p} cannot be read: {why}"
    if not p.is_file():
        return f"there is no script at {p}"
    text = _read(p)
    if text is None:
        return f"{p} is not a script this reads (past {SCRIPT_MAX:,} bytes)"
    src = inline(text)
    src.kind, src.path = "path", p
    if src.name == "inline":
        src.name = p.stem
    return src


# -------------------------------------------------------------------------- a
# repository's script


def _trust_key(src: Source) -> str:
    folder = os.path.realpath(str(src.path.parent)) if src.path else ""
    return f"{folder}\0{src.sha}"


def _trust() -> dict:
    try:
        data = json.loads(paths.workflow_trust_file().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def trusted(src: Source) -> bool:
    """Whether the user said yes to this repository script as it is."""
    if src.kind != "repo":
        return True
    return _trust_key(src) in _trust()


def trust(src: Source) -> None:
    """Keep the user's yes to this repository script, as it is."""
    if src.kind != "repo":
        return
    data = _trust()
    data[_trust_key(src)] = {"name": src.name, "path": str(src.path)}
    f = paths.workflow_trust_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        os.replace(tmp, f)
    except OSError:
        pass
