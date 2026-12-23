"""A marketplace: a file in a repository that lists plugins and where each one
lives.
"""

from __future__ import annotations

import json
import posixpath
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from yvsai.store.plugins import fetch as pf
from yvsai.store.skills import scrubbed, unprintable

# The two marketplaces known from the start, each by the name its own file
# gives.
KNOWN: dict[str, str] = {
    "claude-plugins-official": "anthropics/claude-plugins-official",
    "openai-curated": "openai/plugins",
}

FILES = (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json")
MAX_FILE = 8 * 1024 * 1024
MAX_NAME = 64

COMMAND = "runs a command to find its folder"
HOSTED = "needs a hosted app"
OUTSIDE = "its folder is outside the marketplace"
_INSTALLABLE = ("AVAILABLE", "INSTALLED_BY_DEFAULT")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass
class Entry:
    name: str
    description: str
    version: str
    source: dict  # as written; a bare string is {"source": "local", "path": s}
    runnable: bool
    why: str = ""  # when not runnable, the sentence a listing prints
    # The refusal's kind where the reader raised it with one (`fetch`'s npm
    # refusals), for the doctor's sentence; "" is a plain `entry`.
    why_kind: str = ""
    # What the entry says of the plugin, read for `/plugin browse` and over
    # the manifest's word where the reference puts it there. Never fetched
    # to find out.
    default_enabled: bool | None = None
    display_name: str = ""
    category: str = ""
    badges: tuple[str, ...] = ()


@dataclass
class Market:
    name: str
    pinned: pf.Pinned
    entries: dict[str, Entry]


def read_market(root: Path, name: str, pinned: pf.Pinned) -> Market:
    """The marketplace file under `root`, read into entries."""
    root = Path(root)
    path = None
    for rel in FILES:
        p = root / rel
        try:
            st = p.lstat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            if st.st_size > MAX_FILE:
                raise ValueError(f"{rel} is larger than {MAX_FILE:,} bytes")
            path = p
            break
    if path is None:
        raise ValueError(
            f"{root} holds no marketplace — neither {FILES[0]} nor {FILES[1]}"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as e:
        raise ValueError(f"{path.name} is not JSON: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a marketplace: not an object")
    plugins = data.get("plugins")
    if not isinstance(plugins, list):
        raise ValueError(f"{path.name} is not a marketplace: no plugins list")
    meta = data.get("metadata")
    root_dir = meta.get("pluginRoot") if isinstance(meta, dict) else ""
    root_dir = root_dir if isinstance(root_dir, str) else ""
    entries: dict[str, Entry] = {}
    for item in plugins:
        if not isinstance(item, dict):
            continue
        e = _entry(item, root_dir, pinned)
        # The first of a name holds, as a manifest's first key does.
        entries.setdefault(e.name, e)
    return Market(name, pinned, entries)


def entry_pinned(m: Market, e: Entry) -> pf.Pinned:
    """The pin `e` names, settled: a ref with no sha is resolved the way a
    typed source is, so what is fetched is always a pin."""
    if not e.runnable:
        raise pf.Refusal(e.why, e.why_kind or "entry")
    local = e.source.get("source") == "local"
    p = pf.pin(_parse(m.pinned, e.source), verify=not local)
    p.label = f"{e.name}@{m.name}, {p.label}"
    return p


BADGES = (
    ("hooks", "hooks"),
    ("mcpServers", "MCP"),
    ("skills", "skills"),
    ("commands", "skills"),
    ("agents", "agents"),
    ("bin", "bin"),
    ("lspServers", "LSP"),
    ("workflows", "workflows"),
)


def _badges(item: dict) -> tuple[str, ...]:
    out: list[str] = []
    for key, word in BADGES:
        if item.get(key) not in (None, False) and word not in out:
            out.append(word)
    return tuple(out)


def _shown(value, n: int) -> str:
    if not isinstance(value, str):
        return ""
    text = scrubbed(" ".join(value.split()))
    return text if len(text) <= n else text[: n - 1] + "…"


def _entry(item: dict, root_dir: str, pinned: pf.Pinned) -> Entry:
    raw = item.get("name")
    name = scrubbed(str(raw or "")) or "?"
    desc = item.get("description")
    if not isinstance(desc, str):
        face = item.get("interface")
        desc = face.get("shortDescription") if isinstance(face, dict) else ""
    version = item.get("version")
    face = item.get("interface")
    face = face if isinstance(face, dict) else {}
    source = _source_of(item.get("source"), root_dir)
    why = _name_why(raw) or _hosted_why(item)
    why_kind = ""
    if not why:
        try:
            _parse(pinned, source)
        except ValueError as err:
            why, why_kind = str(err), str(getattr(err, "kind", "") or "")
    return Entry(
        name=name,
        description=scrubbed(desc if isinstance(desc, str) else ""),
        version=scrubbed(str(version)) if version is not None else "",
        source=source,
        runnable=not why,
        why=why,
        why_kind=why_kind,
        default_enabled=(
            item["defaultEnabled"]
            if isinstance(item.get("defaultEnabled"), bool)
            else None
        ),
        display_name=_shown(item.get("displayName"), 60)
        or _shown(face.get("displayName"), 60),
        category=_shown(item.get("category"), 40)
        or _shown(face.get("category"), 40),
        badges=_badges(item),
    )


def _name_why(raw) -> str:
    if (
        isinstance(raw, str)
        and len(raw) <= MAX_NAME
        and _NAME.match(raw)
        and not unprintable(raw)
    ):
        return ""
    shown = scrubbed(str(raw))[:80]
    return (
        f"its name {shown!r} is not a plugin name — lowercase letters, "
        f"digits and hyphens, at most {MAX_NAME}"
    )


def _hosted_why(item: dict) -> str:
    if item.get("apps"):
        return HOSTED
    pol = item.get("policy")
    if not isinstance(pol, dict):
        return ""
    inst = pol.get("installation")
    if inst and inst not in _INSTALLABLE:
        return "its marketplace marks it not available"
    products = pol.get("products")
    if isinstance(products, list) and products and "CODEX" not in products:
        return HOSTED
    return ""


def _source_of(src, root_dir: str) -> dict:
    """The entry's source as a dict: a bare string is a relative folder,
    spelled the way the shared form spells one."""
    if isinstance(src, str):
        return {"source": "local", "path": _rooted(src, root_dir)}
    if isinstance(src, dict):
        out = dict(src)
        if out.get("source") == "local" and isinstance(out.get("path"), str):
            out["path"] = _rooted(out["path"], root_dir)
        return out
    return {"source": type(src).__name__}


def _rooted(path: str, root_dir: str) -> str:
    if not root_dir or path.startswith(("./", "../", "/")):
        return path
    return posixpath.join(root_dir, path)


def _sha(source: dict) -> str:
    sha = source.get("sha") or ""
    if not isinstance(sha, str) or (sha and not pf._SHA.match(sha)):
        raise ValueError("its sha is not a full commit sha")
    return sha


def _ref(source: dict) -> str:
    ref = source.get("ref") or ""
    if not isinstance(ref, str):
        raise ValueError("its ref is not a branch, tag or sha")
    why = pf._ref_refusal(ref) if ref else ""
    if why:
        raise ValueError(f"its ref {why}")
    return ref


def _parse(mp: pf.Pinned, source: dict) -> pf.Pinned:
    """The pin `source` names, with no network asked: `sha` is empty where the
    entry names a ref and no sha."""
    kind = source.get("source")
    path = source.get("path") or ""
    if not isinstance(path, str):
        raise ValueError("its path is not a folder name")
    if kind == "local":
        return _relative(mp, path)
    if kind == "npm":
        return _npm(source, path)
    if kind == "command":
        raise ValueError(COMMAND)
    if kind == "github":
        repo = source.get("repo")
        if not isinstance(repo, str) or not pf._REPO.match(repo):
            raise ValueError("its repo is not owner/repo")
        sub = pf._subdir(path, repo)
        return pf.Pinned("github", repo, _ref(source), _sha(source), sub)
    if kind in ("url", "git-subdir"):
        url = source.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("only https is fetched, and its url is not")
        ref, sha = _ref(source), _sha(source)
        sub = pf._subdir(path, url)
        if pf._GITHUB_URL.match(url):
            segs = [s for s in url.split("#")[0].split("/")[3:] if s]
            repo = re.sub(r"\.git$", "", "/".join(segs))
            if len(segs) != 2 or not pf._REPO.match(repo):
                raise ValueError(f"{url} is not a repository address")
            return pf.Pinned("github", repo, ref, sha, sub)
        return pf.Pinned("git", url, ref, sha, sub)
    if kind == "archive":
        url = source.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError("only https is fetched, and its url is not")
        h = source.get("sha256") or ""
        if not isinstance(h, str) or not pf._SHA256.match(h.lower()):
            raise ValueError("an archive with no sha256 is not pinned")
        return pf.Pinned("archive", url, "", h.lower(), pf._subdir(path, url))
    raise ValueError(
        f"its source {scrubbed(str(kind))!r} is not one read here"
    )


def _npm(source: dict, path: str) -> pf.Pinned:
    """The entry's version is the marketplace's, never the user's, so it moves
    when the entry does."""
    pkg = source.get("package")
    if not isinstance(pkg, str):
        raise pf.NpmRefused("its package is not an npm package name", "source")
    reg = source.get("registry")
    if reg is not None and not (
        isinstance(reg, str)
        and reg.strip().rstrip("/")
        in (pf.PUBLIC_REGISTRY, pf.REGISTRY.rstrip("/"))
    ):
        raise pf.NpmRefused(
            f"its registry {scrubbed(str(reg))[:80]!r} is not the public "
            f"npm registry, the one npm is read from here",
            "npm-registry",
        )
    version = source.get("version")
    if version is not None and not isinstance(version, str):
        raise pf.NpmRefused("its version is not a version", "npm-range")
    return pf.npm_source(
        pkg, version or "", typed=False, subdir=pf._subdir(path, pkg)
    )


def _relative(mp: pf.Pinned, path: str) -> pf.Pinned:
    """A folder of the marketplace's own tree, pinned by the marketplace's pin."""
    p = path.strip()
    if not p or p.startswith("/") or "\\" in p or unprintable(p):
        raise ValueError(OUTSIDE)
    norm = posixpath.normpath(p)
    if norm == ".." or norm.startswith("../"):
        raise ValueError(OUTSIDE)
    rel = "" if norm == "." else norm
    sub = "/".join(x for x in (mp.subdir, rel) if x)
    sha = "" if mp.kind == "folder" else mp.sha
    return pf.Pinned(mp.kind, mp.url, mp.ref, sha, sub, explicit=mp.explicit)
