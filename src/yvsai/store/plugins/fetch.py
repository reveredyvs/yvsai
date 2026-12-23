"""Where a plugin comes from, pinned before a byte of it is read."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import sys
import subprocess
import tarfile
import tempfile
import urllib.error
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from yvsai.store import skill_install as si
from yvsai.store.skills import is_script, unprintable

API = "https://api.github.com"  # tests override
CODELOAD = "https://codeload.github.com"

MAX_UNPACKED: int | None = None
MAX_ENTRIES: int | None = None
MAX_DOWNLOAD: int | None = None
MAX_ANSWER = 256 * 1024
MAX_INFLATED = 4 * 1024 * 1024
# A clone of a plugin repository; generous because it is a network fetch,
# bounded because a git server that never answers must not hold a command.
GIT_TIMEOUT = 300.0
ARCHIVE_EXT = (".zip", ".tar.gz", ".tgz", ".tar")


class Refusal(ValueError):
    """The doctor turns a kind back into its own sentence
    (`core/doctor/extensions.INSTALL_SAID`), the model's door tells it that
    sentence (`install.told`), and telemetry files the failure under it."""

    def __init__(self, text: str, kind: str = "source"):
        super().__init__(text)
        self.kind = kind


# A single folder at an archive's top is the plugin's own folder, the way a zip
# of `myplugin/` is made
_LAYOUT = frozenset(
    {
        "skills",
        "commands",
        "agents",
        "hooks",
        "bin",
        "themes",
        "monitors",
        "output-styles",
        ".claude-plugin",
        ".codex-plugin",
        ".agents",
    }
)

_SHA = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_HEXISH = re.compile(r"^[0-9a-fA-F]{4,40}$")
# What a ref may be: never an option (`-v1` would reach git as one), never a
# climb, nothing a shell or a URL would read twice.
_REF = re.compile(r"^(?!-)(?!.*\.\.)[A-Za-z0-9._/+-]{1,200}$")
# A tag of a tag of a tag is peeled this far and no further.
_TAG_DEPTH = 4
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
_GITHUB_URL = re.compile(r"^https?://(?:www\.)?github\.com/", re.I)
_USAGE = (
    "use owner/repo, owner/repo@ref, owner/repo/path, a github link, a git "
    "https URL with an optional #ref and ::subdir, a folder on this machine, "
    "or a .zip/.tar.gz file"
)


@dataclass
class Pinned:
    """A source and the pin that names its bytes."""

    kind: str  # "github" | "git" | "folder" | "archive" | "npm"
    url: str
    ref: str
    sha: str
    subdir: str = ""
    label: str = ""  # what the card prints
    explicit: bool = False
    version: str = ""  # npm's exact version; "" for every other kind


def hop(url: str) -> bool:
    """Whether a hop may go to `url`: https, and a public address."""
    return urlsplit(url).scheme == "https" and si.public_hop(url)


def resolve(spec: str) -> Pinned:
    """Raises ValueError with a sentence."""
    s = (spec or "").strip().strip("'\"")
    if not s:
        raise Refusal(f"nothing to install — {_USAGE}", kind="source")
    # The card opens with this; named by its repr so the refusal cannot
    # draw the line it carries either.
    if unprintable(s):
        raise Refusal(
            f"{s!r} holds a control character — a source must be printable",
            kind="source",
        )
    return pin(parse(s))


def pin(p: Pinned, verify: bool = True) -> Pinned:
    """`p` with its sha settled and its label written."""
    if p.kind == "npm":
        return _npm_pin(p)
    if p.kind in ("github", "git"):
        p.ref = _asked(p.ref)
    if p.kind == "git":
        p.url = _git_url(p.url)
    if not p.sha:
        p.sha = head_sha(p)
    elif verify and p.kind == "github":
        _hold(p.url, p.ref, p.sha)
    p.label = _label(p)
    return p


def parse(s: str) -> Pinned:
    """The source `s` names, with no network asked: `sha` is set only where `s`
    carries it."""
    if _npm(s):
        return _npm_spec(s)
    local = Path(s).expanduser()
    if s.startswith(("/", "~", "./", "../")) or (
        "://" not in s and not _GITHUB_URL.match(s) and local.exists()
    ):
        return _local(s, local)
    if "://" in s:
        return _url(s)
    if "@" in s and "/" not in s:
        raise Refusal(
            f"{s!r} names a marketplace entry — it is read through its "
            f"marketplace, not fetched as a repository",
            kind="source",
        )
    return _github_shorthand(s)


def _npm(s: str) -> bool:
    low = s.lower()
    if low.startswith("npm:") or (s.startswith("@") and "/" in s):
        return True
    host = (urlsplit(s).hostname or "") if "://" in s else ""
    return host.endswith(("npmjs.com", "npmjs.org"))


def _local(spec: str, p: Path) -> Pinned:
    if p.is_dir():
        return Pinned("folder", str(p.resolve()), "", "")
    if p.is_file() and p.name == "plugin.json":
        root = p.parent
        if root.name in (".claude-plugin", ".codex-plugin"):
            root = root.parent
        return Pinned("folder", str(root.resolve()), "", "")
    if p.is_file() and p.name.lower().endswith(ARCHIVE_EXT):
        return Pinned("archive", str(p.resolve()), "", "")
    raise Refusal(
        f"{spec!r} is not a plugin folder or a .zip/.tar.gz file"
        + ("" if p.exists() else " — nothing is there"),
        kind="source",
    )


def _fragment(frag: str, spec: str) -> tuple[str, str]:
    """`ref::subdir` off a URL's fragment, each checked."""
    ref, _, sub = frag.partition("::")
    ref = ref.strip()
    why = _ref_refusal(ref) if ref else ""
    if why:
        raise Refusal(f"{spec!r}: {why}", kind="ref")
    return ref, _subdir(sub, spec)


def _asked(ref: str) -> str:
    """The ref a lookup asks for: `HEAD` is the default branch, the same as
    naming none, wherever the ref came from."""
    return "" if ref == "HEAD" else ref


def _ref_refusal(ref: str) -> str:
    """Why `ref` cannot name a pin, or "" where it may be looked up."""
    if not _REF.match(ref):
        return f"{ref!r} is not a branch, tag or sha"
    if ref.startswith("refs/"):
        return (
            f"{ref!r} is a full ref name — give a branch or tag by its own "
            f"name (refs/heads/main is main); no other kind of ref is read, "
            f"since a pull request's holds a fork's commits"
        )
    return ""


def _subdir(sub: str, spec: str) -> str:
    sub = (sub or "").strip().strip("/")
    if not sub:
        return ""
    clean = si._clean(sub)
    if clean is None or unprintable(clean):
        raise Refusal(
            f"{spec!r}: the folder {sub!r} leaves the repository",
            kind="source",
        )
    return clean


def _with_ref(kind: str, url: str, ref: str, sub: str) -> Pinned:
    p = Pinned(kind, url, ref, "", sub)
    if _SHA.match(ref):
        p.sha, p.explicit = ref, True
    return p


def _url(s: str) -> Pinned:
    base, _, frag = s.partition("#")
    parts = urlsplit(base)
    path = parts.path.lower()
    if _GITHUB_URL.match(base) and (frag or path.endswith(".git")):
        segs = [x for x in parts.path.split("/") if x]
        repo = "/".join(segs[:2])
        repo = re.sub(r"\.git$", "", repo)
        if len(segs) != 2 or not _REPO.match(repo):
            raise Refusal(
                f"{s!r} is not a repository — {_USAGE}", kind="source"
            )
        ref, sub = _fragment(frag, s)
        return _with_ref("github", repo, ref, sub)
    if (
        _GITHUB_URL.match(base)
        or parts.hostname == "raw.githubusercontent.com"
    ):
        return _github_shorthand(s)
    if path.endswith(ARCHIVE_EXT):
        m = re.fullmatch(r"sha256=([0-9a-fA-F]{64})", frag)
        if not m:
            raise Refusal(
                f"{s!r}: an archive at an address is pinned by its sha256 — "
                f"give it as {base}#sha256=<64 hex>",
                kind="not-pinned",
            )
        return Pinned("archive", base, "", m.group(1).lower())
    if path.endswith(".git") or frag:
        ref, sub = _fragment(frag, s)
        return _with_ref("git", base, ref, sub)
    raise Refusal(
        f"{s!r} is not a git URL (…/name.git), a GitHub link or an archive "
        f"— {_USAGE}",
        kind="source",
    )


def _github_shorthand(s: str) -> Pinned:
    """`owner/repo[@ref][/path]` and GitHub's own links, read by
    `skill_install.resolve`."""
    try:
        src = si.resolve(s)
    except ValueError:
        raise Refusal(
            f"{s!r} is not a plugin source — {_USAGE}", kind="source"
        ) from None
    m = re.search(r"/([^/]+/[^/]+)/tar\.gz/(.+)$", src.url)
    if src.kind != "github" or not m:
        raise Refusal(
            f"{s!r} is not a plugin source — {_USAGE}", kind="source"
        )
    repo, ref = m.group(1), m.group(2)
    ref = "" if ref == "HEAD" else ref
    why = _ref_refusal(ref) if ref else ""
    if why:
        raise Refusal(f"{s!r}: {why}", kind="ref")
    return _with_ref("github", repo, ref, _subdir(src.want or "", s))


def _label(p: Pinned) -> str:
    if p.kind == "npm":
        return _npm_label(p)
    sub = f"/{p.subdir}" if p.subdir else ""
    if p.kind == "github":
        ref = f"@{p.ref}" if p.ref and not p.explicit else ""
        return f"{p.url}{ref}{sub} at {p.sha[:12]}"
    if p.kind == "git":
        ref = f"#{p.ref}" if p.ref and not p.explicit else ""
        sub = f"::{p.subdir}" if p.subdir else ""
        return f"{p.url}{ref}{sub} at {p.sha[:12]}"
    return f"{p.url}{sub} (sha256 {p.sha[:12]})"


def head_sha(p: Pinned) -> str:
    """What the source's ref names now: the update check's question, and how a
    pin is settled in the first place."""
    if p.explicit:
        return p.sha
    if p.kind == "npm":
        return _npm_pin(Pinned("npm", p.url, p.ref, "", p.subdir)).sha
    if p.kind == "github":
        return _github_head(p.url, p.ref)
    if p.kind == "git":
        return _ls_remote(p.url, p.ref)
    if p.kind == "folder":
        # Over what installs, a link's copy included: a link's target
        # changing is the folder changing.
        return _digest(_folder_files(Path(p.url), p.subdir, p.url)[0])
    if p.kind == "archive":
        if "://" in p.url:
            if not p.sha:
                raise Refusal(
                    f"{p.url}: an archive at an address is pinned by its "
                    f"sha256, and none was given",
                    kind="not-pinned",
                )
            return p.sha
        return hashlib.sha256(_archive_bytes(Path(p.url))).hexdigest()
    raise Refusal(f"{p.kind!r} is not a kind of source", kind="source")


def _api(repo: str, path: str, accept: str, what: str, absent=False):
    """One GitHub API answer, inflated."""
    if not _REPO.match(repo):
        raise Refusal(f"{repo!r} is not owner/repo", kind="source")
    url = f"{API}/repos/{repo}/{path}"
    try:
        raw = _download(
            url, github=True, cap=MAX_ANSWER, accept=accept, answer=True
        )
    except urllib.error.HTTPError as e:
        # The error is the response, socket and all; left open it is
        # closed by the collector, whenever that runs.
        e.close()
        if e.code in (404, 409, 422):
            if absent:
                return None
            raise Refusal(
                f"{what} (GitHub answered {e.code})", kind="github-refused"
            ) from None
        raise
    return _inflate(raw, url)


def _json(raw: bytes | None):
    try:
        return json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        return None


def _inflate(raw: bytes, what: str) -> bytes:
    """`raw` with a gzip layer undone, to a ceiling: the download door hands
    back the bytes as they arrived, and the program's own headers ask for gzip
    (npm and PyPI failed live as "not JSON" for this)."""
    if raw[:2] != b"\x1f\x8b":
        return raw
    import zlib

    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = d.decompress(raw, MAX_INFLATED + 1)
    except zlib.error:
        raise Refusal(
            f"{what} answered with a broken gzip stream", kind="github-answer"
        ) from None
    if len(out) > MAX_INFLATED or d.unconsumed_tail:
        raise Refusal(
            f"{what} answered more than an answer is", kind="github-answer"
        )
    return out


def _commit_sha(repo: str, ref: str) -> str:
    raw = _api(
        repo,
        f"commits/{quote(ref or 'HEAD', safe='/')}",
        "application/vnd.github.sha",
        f"{repo} has no branch, tag or commit "
        f"{ref or 'on its default branch'!r}",
    )
    text = raw.decode("utf-8", "replace").strip()
    if text.startswith("{"):
        try:
            text = str(json.loads(text).get("sha", ""))
        except (ValueError, AttributeError):
            text = ""
    if not _SHA.match(text):
        raise Refusal(
            f"GitHub's answer for {repo}@{ref or 'HEAD'} is not a commit sha",
            kind="github-answer",
        )
    return text


def _github_head(repo: str, ref: str) -> str:
    """What `ref` names on `repo` now, and only what the repository itself
    names: its default branch, one of its own branches or tags, or a sha (or
    the start of one) on its default branch."""
    ref = _asked(ref)
    if not ref:
        return _commit_sha(repo, "")
    tip = _named(repo, ref)
    if tip is not None:
        return tip
    _unnamed(repo, ref)
    sha = _commit_sha(repo, ref.lower())
    _same(repo, ref, sha)
    _on_line(repo, _commit_sha(repo, ""), sha, f"{repo}'s default branch")
    return sha


def _hold(repo: str, ref: str, sha: str) -> None:
    """Refuse `sha` unless it is on `repo`'s own line: at or behind the tip of
    `ref` where `ref` is one of the repository's branches or tags, the default
    branch's otherwise."""
    if ref and ref != sha:
        tip = _named(repo, ref)
        if tip is not None:
            _on_line(repo, tip, sha, f"{repo}'s {ref}")
            return
        _unnamed(repo, ref)
        _same(repo, ref, sha)
    _on_line(repo, _commit_sha(repo, ""), sha, f"{repo}'s default branch")


def _named(repo: str, ref: str) -> str | None:
    """The commit `ref` names among `repo`'s own branches, then its own tags,
    an annotated tag peeled; None where it is neither."""
    why = _ref_refusal(ref)
    if why:
        raise Refusal(f"{repo}: {why}", kind="ref")
    for space in ("heads", "tags"):
        doc = _json(
            _api(
                repo,
                f"git/ref/{space}/{quote(ref, safe='/')}",
                "application/vnd.github+json",
                "",
                absent=True,
            )
        )
        # Anything but the one exact ref is not this one.
        if isinstance(doc, dict) and doc.get("ref") == f"refs/{space}/{ref}":
            return _peel(repo, doc.get("object"), f"{repo}@{ref}")
    return None


def _peel(repo: str, obj, what: str) -> str:
    """The commit a ref's object is, through annotated tags."""
    for _ in range(_TAG_DEPTH):
        sha = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(sha, str) or not _SHA.match(sha):
            raise Refusal(
                f"GitHub's answer for {what} is not a git object",
                kind="github-answer",
            )
        kind = obj.get("type")
        if kind == "commit":
            return sha
        if kind != "tag":
            raise Refusal(
                f"{what} names a {str(kind)[:20]!r}, not a commit", kind="ref"
            )
        doc = _json(
            _api(
                repo,
                f"git/tags/{sha}",
                "application/vnd.github+json",
                f"{what}: its tag {sha[:12]} cannot be read",
            )
        )
        if not isinstance(doc, dict) or doc.get("sha") != sha:
            raise Refusal(
                f"GitHub's answer for {what}'s tag is not it",
                kind="github-answer",
            )
        obj = doc.get("object")
    raise Refusal(
        f"{what} is a tag of a tag more than {_TAG_DEPTH} deep", kind="ref"
    )


def _unnamed(repo: str, ref: str) -> None:
    """A ref that is no branch or tag is taken only as a sha or the start of
    one, and then held to the default branch."""
    if not _HEXISH.match(ref):
        raise Refusal(
            f"{repo} has no branch or tag {ref!r} — a name is read only as "
            f"one of the repository's own branches or tags, since any other "
            f"ref under its name, a pull request's among them, can hold a "
            f"fork's commits",
            kind="ref",
        )


def _same(repo: str, ref: str, sha: str) -> None:
    if not sha.startswith(ref.lower()):
        raise Refusal(
            f"{repo}: the ref {ref!r} and the pin {sha[:12]} are different "
            f"commits",
            kind="ref",
        )


def _on_line(repo: str, tip: str, sha: str, where: str) -> None:
    """Refuse `sha` unless it is `tip` or behind it on `repo`'s own line."""
    if tip == sha:
        return
    refusal = (
        f"{sha[:12]} is not on {repo}'s own history ({where}) — GitHub "
        f"serves a fork's commits under the parent's name, so a commit "
        f"that cannot be found on the repository's own line is not taken "
        f"as the repository's"
    )
    doc = _json(
        _api(
            repo,
            f"compare/{tip}...{sha}?per_page=1",
            "application/vnd.github+json",
            refusal,
        )
    )
    status = doc.get("status") if isinstance(doc, dict) else None
    if status not in ("identical", "behind"):
        raise Refusal(refusal, kind="ref")


def fetch(p: Pinned, staging: Path, on_hop=None) -> Fetched:
    """Unpack what `p` pins into `staging` and return the plugin's root."""
    if not p.sha:
        raise Refusal(
            f"{p.label or p.url} is not pinned to a sha — nothing is "
            f"fetched that is not",
            kind="not-pinned",
        )
    staging = Path(staging)
    if staging.exists() and any(staging.iterdir()):
        raise Refusal(f"{staging} already holds files", kind="staging")
    staging.mkdir(parents=True, exist_ok=True)
    try:
        files, links = _read(p, staging, on_hop)
        _write(files, staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    root = Fetched(staging)
    root.links = tuple(links)
    return root


def _read(p: Pinned, staging: Path, on_hop):
    """The files `p` pins and the links copied to make some of them."""
    what = p.label or p.url
    noun = _SOURCE.get(p.kind, "source")
    if p.kind == "github":
        if not _REPO.match(p.url) or not _SHA.match(p.sha):
            raise Refusal(f"{what} is not a GitHub pin", kind="bad-pin")
        url = f"{CODELOAD}/{p.url}/tar.gz/{p.sha}"
        data = _download(url, github=True, cap=MAX_DOWNLOAD, on_hop=on_hop)
        return _unpack(data, p.subdir, what, top=True, noun=noun)
    if p.kind == "archive":
        if "://" in p.url:
            data = _download(
                p.url, github=False, cap=MAX_DOWNLOAD, on_hop=on_hop
            )
        else:
            data = _archive_bytes(Path(p.url))
        got = hashlib.sha256(data).hexdigest()
        if got != p.sha:
            raise Refusal(
                f"{what}: its sha256 is {got[:12]}…, not the pinned "
                f"{p.sha[:12]}…",
                kind="changed",
            )
        return _unpack(data, p.subdir, what, top=None, noun=noun)
    if p.kind == "folder":
        files, links = _folder_files(Path(p.url), p.subdir, what)
        got = _digest(files)
        if got != p.sha:
            raise Refusal(
                f"{what} changed since it was pinned — its sha256 is "
                f"{got[:12]}…, not {p.sha[:12]}…",
                kind="changed",
            )
        return files, links
    if p.kind == "git":
        return _clone(p, staging, on_hop)
    if p.kind == "npm":
        return _npm_read(p, on_hop)
    raise Refusal(f"{p.kind!r} is not a kind of source", kind="source")


def _download(
    url: str,
    *,
    github: bool,
    cap: int | None,
    accept: str = "",
    on_hop=None,
    answer: bool = False,
) -> bytes:
    """`fetching.download` behind the gate: `hop`, the GitHub hosts for a
    GitHub pin, then the caller's own question, which can only narrow."""
    from yvsai.core import fetching

    hosts = {urlsplit(API).netloc.lower(), urlsplit(CODELOAD).netloc.lower()}

    def gate(u: str) -> bool:
        if not hop(u):
            return False
        if github and urlsplit(u).netloc.lower() not in hosts:
            return False
        return on_hop is None or bool(on_hop(u))

    extra = (lambda _u: {"Accept": accept}) if accept else None
    try:
        return fetching.download(
            url,
            on_hop=gate,
            timeout=60,
            max_bytes=sys.maxsize if cap is None else cap,
            extra_headers=extra,
        )
    except fetching.TooLarge as e:
        if answer:
            raise Refusal(
                f"{e} — GitHub's answer was longer than an answer is",
                kind="github-answer",
            ) from None
        raise Refusal(
            f"{e} — a plugin's archive may be {cap:,} bytes at most",
            kind="too-large",
        ) from None
    except PermissionError as e:
        where = "GitHub's own hosts over https" if github else "https"
        raise Refusal(
            f"{e} was not fetched — a plugin comes from {where}, at a "
            f"public address, at every hop",
            kind="hop",
        ) from None


def _archive_bytes(p: Path) -> bytes:
    try:
        size = p.stat().st_size
    except OSError as e:
        raise Refusal(f"{p}: {e.strerror or e}", kind="unreadable") from None
    if MAX_DOWNLOAD is not None and size > MAX_DOWNLOAD:
        raise Refusal(
            f"{p} is larger than {MAX_DOWNLOAD:,} bytes", kind="too-large"
        )
    return p.read_bytes()


class _Budget:
    """`skill_install`'s two numbers, read from that module when asked so there
    is one place they live, counted as a source is read."""

    def __init__(self, what: str):
        self.what, self.n, self.size = what, 0, 0

    def take(self, size: int) -> None:
        self.n += 1
        self.size += max(0, size)
        if MAX_ENTRIES is not None and self.n > MAX_ENTRIES:
            raise Refusal(
                f"{self.what} holds more than {MAX_ENTRIES:,} entries — "
                f"too many to be a plugin",
                kind="too-many-files",
            )
        if MAX_UNPACKED is not None and self.size > MAX_UNPACKED:
            raise Refusal(
                f"{self.what} unpacks to more than {MAX_UNPACKED:,} bytes",
                kind="too-large",
            )


def _norm(name: str, what: str) -> str:
    clean = si._clean(name)
    if clean is None:
        raise Refusal(
            f"{name!r} in {what} would be written outside the plugin",
            kind="files",
        )
    return clean


def _within(rel: str, sub: str) -> str | None:
    """`rel` relative to `sub`, or None when it is not inside it."""
    if not sub:
        return rel
    if rel == sub:
        return ""
    if rel.startswith(sub + "/"):
        return rel[len(sub) + 1 :]
    return None


def _kind_of(ftype: str) -> str:
    return {
        "sym": "symbolic link",
        "lnk": "hard link",
        "chr": "character device",
        "blk": "block device",
        "fifo": "fifo",
    }.get(ftype, "special file")


def _refuse_special(rel: str, ftype: str, what: str):
    raise Refusal(
        f"{rel!r} in {what} is a {_kind_of(ftype)} — a plugin carries "
        f"regular files and folders only",
        kind="files",
    )


# -------------------------------------------------------------------------- a
# link

LINK_HOPS = 40
# How many times one path a link reaches may be copied.
LINK_COPIES = 64
# A link's text is a path, and a path is PATH_MAX at most.
_LINK_TEXT = 4096
_SOURCE = {
    "github": "repository",
    "git": "repository",
    "archive": "archive",
    "folder": "folder",
    "npm": "package",
}


class Fetched(type(Path())):
    """A Path, so every caller and every stand-in that hands back a plain one
    reads as the root it always did; a plain Path reads as no links."""

    links: tuple[tuple[str, str], ...] = ()


class _Dead(Exception):
    """Why a link names nothing a plugin may carry: a word for the end of the
    refusal's sentence, the target where the walk gave up where that is not the
    link's own (`via`), and the path a word is about."""

    def __init__(self, why: str, via: str = "", path: str = ""):
        super().__init__(why)
        self.why, self.via, self.path = why, via, path


class _Tree:
    """The fetched source as a link sees it: every entry by its path from the
    source's top ("" is the top), its kind, and for a link the text it holds.
    """

    def __init__(self, noun: str):
        self.noun = noun
        self._kind: dict[str, str] = {"": "dir"}
        self._kids: dict[str, set[str]] = {"": set()}
        self._link: dict[str, tuple[str | None, str]] = {}
        self._file: dict[str, tuple[object, int, int]] = {}

    def add(self, path, kind, ref=None, mode=0, size=0, link=None):
        """An entry."""
        parent = ""
        for name in path.split("/")[:-1]:
            here = f"{parent}/{name}" if parent else name
            self._kids.setdefault(parent, set()).add(name)
            self._kind.setdefault(here, "dir")
            self._kids.setdefault(here, set())
            parent = here
        self._kids.setdefault(parent, set()).add(path.rsplit("/", 1)[-1])
        if kind == "dir":
            self._kind.setdefault(path, "dir")
            self._kids.setdefault(path, set())
            return
        self._kind[path] = kind
        self._file[path] = (ref, mode, size)
        if link is not None:
            self._link[path] = link

    def kind(self, path: str) -> str | None:
        return self._kind.get(path)

    def names(self, path: str) -> list[str]:
        return sorted(self._kids.get(path, ()))

    def target(self, path: str) -> str | None:
        return self._link.get(path, (None, ""))[0]

    def shown(self, path: str) -> str:
        return self._link.get(path, (None, ""))[1]

    def ref(self, path: str):
        return self._file[path][0]

    def mode(self, path: str) -> int:
        return self._file[path][1]

    def size(self, path: str) -> int:
        return self._file[path][2]


class _Disk(_Tree):
    """A folder on this machine as a `_Tree`, asked one entry at a time."""

    def __init__(self, root: Path, noun: str):
        super().__init__(noun)
        self.root = root

    def _at(self, path: str) -> Path:
        return self.root / path if path else self.root

    def _stat(self, path: str):
        if ".git" in path.split("/"):
            return None
        try:
            return os.lstat(self._at(path))
        except OSError:
            return None

    def kind(self, path: str) -> str | None:
        st = self._stat(path)
        if st is None:
            return None
        mode = st.st_mode
        for kind, test in (
            ("file", stat.S_ISREG),
            ("dir", stat.S_ISDIR),
            ("sym", stat.S_ISLNK),
            ("fifo", stat.S_ISFIFO),
            ("chr", stat.S_ISCHR),
            ("blk", stat.S_ISBLK),
        ):
            if test(mode):
                return kind
        return "special"

    def names(self, path: str) -> list[str]:
        try:
            return sorted(n for n in os.listdir(self._at(path)) if n != ".git")
        except OSError:
            return []

    def target(self, path: str) -> str | None:
        try:
            return os.readlink(self._at(path))
        except OSError:
            return None

    def shown(self, path: str) -> str:
        return self.target(path) or ""

    def ref(self, path: str):
        return path

    def mode(self, path: str) -> int:
        st = self._stat(path)
        return st.st_mode & 0o777 if st else 0o644

    def size(self, path: str) -> int:
        st = self._stat(path)
        return st.st_size if st else 0

    def read(self, path: str, what: str) -> bytes:
        """The file at `path`, opened a folder at a time from the root, none of
        them through a link."""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        down = flags | getattr(os, "O_DIRECTORY", 0)
        *folders, name = path.split("/")
        at = -1
        try:
            at = os.open(self.root, down)
            for part in folders:
                inner = os.open(part, down, dir_fd=at)
                os.close(at)
                at = inner
            fd = os.open(name, flags | getattr(os, "O_NONBLOCK", 0), dir_fd=at)
        except OSError as e:
            raise Refusal(
                f"{path!r} in {what} could not be read: {e.strerror or e}",
                kind="unreadable",
            ) from None
        finally:
            if at >= 0:
                os.close(at)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                _refuse_special(path, "special", what)
            return fh.read()


def _follow(tree: _Tree, here: str, text, hard: bool) -> tuple[str, str]:
    """Where a link's `text` lands in `tree`, read from the link's own folder
    `here`."""
    if text is None or (not hard and text.startswith("/")):
        raise _Dead("leaves")
    parts = [] if hard else [p for p in here.split("/") if p]
    queue = text.split("/")
    via, hops, seen = "", 0, set()
    while queue:
        c = queue.pop(0)
        if c in ("", "."):
            continue
        if c == "..":
            if not parts:
                raise _Dead("leaves", via)
            parts.pop()
            continue
        parts.append(c)
        path = "/".join(parts)
        kind = tree.kind(path)
        if kind == "dir":
            continue
        if kind == "file":
            if queue:
                raise _Dead("nothing", via)
            return path, "file"
        if kind in ("sym", "lnk"):
            hops += 1
            key = (path, tuple(queue))
            if key in seen:
                raise _Dead("circle", via)
            if hops > LINK_HOPS:
                raise _Dead("deep", via)
            seen.add(key)
            nxt, via = tree.target(path), tree.shown(path)
            parts.pop()
            if kind == "lnk":
                parts = []
            if nxt is None or (kind == "sym" and nxt.startswith("/")):
                raise _Dead("leaves", via)
            queue = nxt.split("/") + queue
            continue
        raise _Dead(kind or "nothing", via)
    return "/".join(parts), "dir"


def _dead_link(rel, kind, shown, d: _Dead, noun: str, what: str) -> Refusal:
    """The refusal of a link `_follow` found dead: the link, its target as
    written, where the walk gave up where that is another link's target, and
    why."""
    why = {
        "leaves": f"leaves the plugin's {noun}",
        "nothing": f"names nothing in the plugin's {noun}",
        "circle": "goes round in a circle",
        "deep": f"goes through more than {LINK_HOPS} links",
        "many": f"would copy {d.path!r} more than {LINK_COPIES} times",
    }.get(d.why)
    if why is None:
        why = (
            f"names a {_kind_of(d.why)} — a plugin carries regular files "
            f"and folders only"
        )
    on = f", and on through {d.via!r}" if d.via and d.via != shown else ""
    return Refusal(
        f"{rel!r} in {what} is a {_kind_of(kind)} to {shown!r}{on}, which "
        f"{why}",
        kind="files",
    )


class _Copies:
    """The copies the links in a plugin make, planned before a byte of one is
    read."""

    def __init__(self, tree: _Tree, budget, what: str, base: str):
        self.tree, self.budget, self.what = tree, budget, what
        self.out: list[tuple[str, object, int]] = []
        self.links: list[tuple[str, str]] = []
        self.times: dict[str, int] = {}
        self.open = [base]

    def link(self, src: str, rel: str) -> None:
        """The link at `src` in the source, landing at `rel`, and every link
        inside what it names."""
        work: list[tuple[str, str, str, tuple]] = [("link", src, rel, ())]
        while work:
            op, src, rel, owner = work.pop()
            if op == "done":
                self.open.pop()
                continue
            try:
                if op == "link":
                    owner = self._named(src, rel)
                    kind = owner[1]
                    path, got = _follow(
                        self.tree,
                        posixpath.dirname(src),
                        self.tree.target(src),
                        kind == "lnk",
                    )
                    if got == "file":
                        self._file(path, rel)
                        continue
                    src = path
                self._enter(src, rel, owner, work)
            except _Dead as d:
                raise _dead_link(
                    *owner, d, self.tree.noun, self.what
                ) from None

    def _named(self, src: str, rel: str) -> tuple[str, str, str]:
        """The link at `src` as a refusal names it once its target is known to
        be a path that can be quoted on one line."""
        kind = self.tree.kind(src) or "sym"
        shown = self.tree.shown(src)
        if not shown or len(shown) > _LINK_TEXT:
            raise Refusal(
                f"{rel!r} in {self.what} is a {_kind_of(kind)} whose target "
                f"is not a path",
                kind="files",
            )
        if unprintable(shown):
            raise Refusal(
                f"{rel!r} in {self.what} is a {_kind_of(kind)} whose target "
                f"holds a control character: {shown!r}",
                kind="files",
            )
        self.links.append((rel, shown))
        return rel, kind, shown

    def _count(self, path: str) -> None:
        n = self.times[path] = self.times.get(path, 0) + 1
        if n > LINK_COPIES:
            raise _Dead("many", path=path)

    def _file(self, path: str, rel: str) -> None:
        self._count(path)
        self.budget.take(self.tree.size(path))
        self.out.append((rel, self.tree.ref(path), self.tree.mode(path)))

    def _enter(self, path: str, rel: str, owner: tuple, work: list) -> None:
        """The folder at `path`, landing at `rel`: its files copied now, its
        folders and links put on `work`, and a `done` behind them so the folder
        is open while they are."""
        if not path or any(
            a == path or a.startswith(path + "/") for a in self.open
        ):
            raise _Dead("circle")
        self._count(path)
        self.open.append(path)
        work.append(("done", path, rel, owner))
        for name in reversed(self.tree.names(path)):
            src = f"{path}/{name}" if path else name
            to = f"{rel}/{name}"
            if unprintable(to):
                raise Refusal(
                    f"{to!r} in {self.what} holds a control character in "
                    f"its name",
                    kind="files",
                )
            kind = self.tree.kind(src)
            if kind == "file":
                self._file(src, to)
            elif kind == "dir":
                work.append(("enter", src, to, owner))
            elif kind in ("sym", "lnk"):
                work.append(("link", src, to, owner))
            elif kind is not None:
                _refuse_special(to, kind, self.what)


def _leaves_at_once(name: str, kind: str, target: str) -> bool:
    """Whether a link read off a tar stream leaves the archive whatever else
    the archive holds: an absolute target, or one that climbs past the
    archive's top from where the link is."""
    if not target:
        return False
    if kind == "lnk":
        return si._clean(target) is None
    if target.startswith("/"):
        return True
    joined = posixpath.normpath(
        posixpath.join(posixpath.dirname(name), target)
    )
    return joined == ".." or joined.startswith("../")


class _TooBig(Refusal):
    """The decompressed stream went past its ceiling."""

    def __init__(self, text: str):
        super().__init__(text, kind="too-large")


class _Counted:
    """A decompressed stream that counts what it hands out and stops at `cap`.
    tarfile reads a GNU long name or a pax header whole, with one `read(size)`
    of whatever size the header declares."""

    def __init__(self, raw, cap: int | None, what: str):
        self.raw, self.cap, self.what, self.total = raw, cap, what, 0

    def read(self, n: int = -1) -> bytes:
        if self.cap is None:
            return self.raw.read(n)
        left = self.cap - self.total + 1
        if n is None or n < 0 or n > left:
            n = left
        chunk = self.raw.read(n)
        self.total += len(chunk)
        if self.total > self.cap:
            raise _TooBig(
                f"{self.what} decompresses to more than {self.cap:,} bytes"
            )
        return chunk


def _stream_cap() -> int | None:
    """What a whole tar stream may decompress to: the unpacked budget, and a
    header block and its padding for every entry the budget allows."""
    if MAX_UNPACKED is None:
        return None
    return MAX_UNPACKED + 2048 * (MAX_ENTRIES or 0)


def _decompressed(data: bytes):
    """A reader of `data`'s tar stream, by its first bytes."""
    buf = io.BytesIO(data)
    if data[:2] == b"\x1f\x8b":
        import gzip

        return gzip.GzipFile(fileobj=buf)
    if data[:3] == b"BZh":
        import bz2

        return bz2.BZ2File(buf)
    if data[:6] == b"\xfd7zXZ\x00":
        import lzma

        return lzma.LZMAFile(buf)
    return buf


def _tar_kind(m: tarfile.TarInfo) -> str:
    if m.isdir():
        return "dir"
    if m.isfile():
        return "file"
    for kind, test in (
        ("sym", m.issym),
        ("lnk", m.islnk),
        ("chr", m.ischr),
        ("blk", m.isblk),
        ("fifo", m.isfifo),
    ):
        if test():
            return kind
    return "special"


def _strip_of(names: list[str], top) -> int:
    """How many leading folders a member's path loses: codeload's one (`top`
    True), or an archive's single top folder when it is not one of a plugin's
    own component folders."""
    if top:
        return 1
    heads = {n.split("/", 1)[0] for n in names}
    if (
        names
        and len(heads) == 1
        and all("/" in n for n in names)
        and next(iter(heads)) not in _LAYOUT
    ):
        return 1
    return 0


def _rel(name: str, strip: int, sub: str) -> str | None:
    """`name` as a path in the plugin, or None when it is outside it."""
    parts = name.split("/")[strip:]
    if not parts:
        return None
    return _within("/".join(parts), sub)


def _unpack(
    data: bytes,
    sub: str,
    what: str,
    top: bool | None,
    noun: str = "archive",
) -> tuple[list[tuple[str, bytes, int]], list[tuple[str, str]]]:
    """Every file under `sub` in a tarball or a zip, checked before any is
    kept, and the links copied to make some of them (`_pick`)."""
    if data[:4] == b"PK\x03\x04":
        return _unzip(data, sub, what, top, noun)
    budget = _Budget(what)
    stream = _Counted(_decompressed(data), _stream_cap(), what)
    members: list[tuple[str, str, str, int, int, str]] = []
    bodies: dict[str, bytes] = {}
    try:
        tf = tarfile.open(fileobj=stream, mode="r|")
    except _TooBig:
        raise
    except (tarfile.TarError, OSError, EOFError) as e:
        raise Refusal(
            f"{what} is not a tar or zip archive: {e}", kind="not-archive"
        ) from None
    try:
        with tf:
            for m in tf:
                kind = _tar_kind(m)
                budget.take(m.size)
                name = _norm(m.name, what)
                if kind == "special":
                    _refuse_special(name, kind, what)
                if not sub:
                    inside: bool | None = True
                elif top:
                    inside = _rel(name, 1, sub) is not None
                else:
                    inside = None
                where = _rel(name, 1 if top else 0, sub) or name
                if kind in ("chr", "blk", "fifo") and inside:
                    _refuse_special(where, kind, what)
                target = m.linkname if kind in ("sym", "lnk") else ""
                if inside and _leaves_at_once(name, kind, target):
                    raise _dead_link(
                        where, kind, target, _Dead("leaves"), noun, what
                    )
                if kind == "file" and inside is not False:
                    fh = tf.extractfile(m)
                    bodies[name] = fh.read() if fh is not None else b""
                members.append(
                    (name, kind, name, m.mode & 0o777, m.size, target)
                )
    except _TooBig:
        raise
    except (tarfile.TarError, EOFError, OSError) as e:
        raise Refusal(
            f"{what} is not a readable archive: {e}", kind="not-archive"
        ) from None

    def fill(names: set) -> None:
        if missing := {n for n in names if n not in bodies}:
            bodies.update(_bodies(data, missing, what))

    return _pick(
        members, sub, what, top, bodies.__getitem__, budget, noun, fill
    )


def _bodies(data: bytes, want: set[str], what: str) -> dict[str, bytes]:
    """The files `want` names in a tarball, read on a second pass over it: what
    a link in the plugin copies from outside the plugin's folder, whose bytes
    the first pass passed by."""
    stream = _Counted(_decompressed(data), _stream_cap(), what)
    got: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=stream, mode="r|") as tf:
            for m in tf:
                name = si._clean(m.name)
                if name in want and m.isfile():
                    fh = tf.extractfile(m)
                    got[name] = fh.read() if fh is not None else b""
    except _TooBig:
        raise
    except (tarfile.TarError, EOFError, OSError) as e:
        raise Refusal(
            f"{what} is not a readable archive: {e}", kind="not-archive"
        ) from None
    return got


def _zip_link(zf, info) -> str:
    """A zip link's target, which is its member's body; "" for one that is not
    a path which `_Copies` refuses if the plugin needs it."""
    with zf.open(info) as fh:
        raw = fh.read(_LINK_TEXT + 1)
    if len(raw) > _LINK_TEXT:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _unzip(data, sub, what, top, noun="archive"):
    budget = _Budget(what)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise Refusal(
            f"{what} is not a readable zip: {e}", kind="not-archive"
        ) from None
    with zf:

        def read(info):
            # Held to the size the member declared, which the
            # budget counted
            with zf.open(info) as fh:
                body = fh.read(info.file_size + 1)
            if len(body) > info.file_size:
                raise Refusal(
                    f"{info.filename!r} in {what} unpacks past the size it "
                    f"declares",
                    kind="files",
                )
            return body

        try:
            members = []
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o177777
                ftype = stat.S_IFMT(mode)
                if info.is_dir() or ftype == stat.S_IFDIR:
                    kind = "dir"
                elif ftype in (0, stat.S_IFREG):
                    kind = "file"
                elif ftype == stat.S_IFLNK:
                    kind = "sym"
                else:
                    kind = "special"
                budget.take(info.file_size)
                name = _norm(info.filename, what)
                if kind == "special":
                    _refuse_special(name, kind, what)
                target = _zip_link(zf, info) if kind == "sym" else ""
                members.append(
                    (name, kind, info, mode & 0o777, info.file_size, target)
                )
            return _pick(members, sub, what, top, read, budget, noun)
        # A member zipfile cannot read is the archive's fault, refused
        # in words rather than ending the install as an unhandled
        # error.
        except RecursionError:
            raise
        except (
            zipfile.BadZipFile,
            EOFError,
            RuntimeError,
            NotImplementedError,
            zlib.error,
        ) as e:
            raise Refusal(
                f"{what} is not a readable zip: {e}", kind="not-archive"
            ) from None


def _link_of(kind: str, target: str, strip: int):
    """What `_Tree.add` keeps of an archive member that is a link: a symbolic
    link's target as written, twice."""
    if kind == "sym":
        return (target, target)
    if kind == "lnk":
        clean = si._clean(target)
        goto = _rel(clean, strip, "") if clean is not None else None
        return (goto, target)
    return None


def _pick(members, sub, what, top, read, budget, noun, fill=None):
    """The plugin's files out of an archive's members and the links copied to
    make some of them."""
    strip = _strip_of([n for n, k, *_ in members if k != "dir"], top)
    tree = _Tree(noun)
    out = []
    linked: list[tuple[str, str]] = []
    found = not sub
    for name, kind, ref, mode, size, target in members:
        src = _rel(name, strip, "")
        if src is None:
            continue
        tree.add(src, kind, ref, mode, size, _link_of(kind, target, strip))
        rel = _within(src, sub)
        if rel is None:
            continue
        found = True
        if not rel or kind == "dir":
            continue
        if unprintable(rel):
            raise Refusal(
                f"{rel!r} in {what} holds a control character in its name",
                kind="files",
            )
        if kind in ("sym", "lnk"):
            linked.append((src, rel))
            continue
        if kind != "file":
            _refuse_special(rel, kind, what)
        out.append((rel, ref, mode))
    if not found:
        raise Refusal(f"{what} has no folder {sub!r}", kind="no-folder")
    copies = _Copies(tree, budget, what, sub)
    for src, rel in linked:
        copies.link(src, rel)
    out += copies.out
    if fill is not None:
        fill({ref for _, ref, _ in out})
    files = [(rel, read(ref), mode) for rel, ref, mode in out]
    return files, sorted(copies.links)


def _folder_files(
    folder: Path, sub: str, what: str, noun: str = "folder"
) -> tuple[list[tuple[str, bytes, int]], list[tuple[str, str]]]:
    """Every file under `folder/sub`, a repository's `.git` left where it is,
    and the links copied to make some of them."""
    base = folder / sub if sub else folder
    try:
        st = base.lstat()
    except OSError:
        raise Refusal(
            f"{what} has no folder {sub or str(folder)!r}", kind="no-folder"
        ) from None
    if stat.S_ISLNK(st.st_mode):
        _refuse_special(sub or str(folder), "sym", what)
    if not stat.S_ISDIR(st.st_mode):
        raise Refusal(f"{base} is not a folder", kind="source")
    root, real = folder.resolve(), base.resolve()
    if sub and root not in real.parents:
        raise Refusal(f"{what}: {sub!r} leaves the folder", kind="source")
    at = real.relative_to(root).as_posix() if real != root else ""
    tree = _Disk(root, noun)
    budget = _Budget(what)
    out: list[tuple[str, bytes, int]] = []
    linked: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            if d == ".git":
                continue
            if (here / d).is_symlink():
                linked.append((here / d).relative_to(base).as_posix())
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            if f == ".git":
                continue
            p = here / f
            rel = p.relative_to(base).as_posix()
            if unprintable(rel):
                raise Refusal(
                    f"{rel!r} in {what} holds a control character in its name",
                    kind="files",
                )
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                linked.append(rel)
                continue
            if not stat.S_ISREG(st.st_mode):
                kind = "fifo" if stat.S_ISFIFO(st.st_mode) else "special"
                _refuse_special(rel, kind, what)
            budget.take(st.st_size)
            out.append((rel, p.read_bytes(), st.st_mode & 0o777))
    copies = _Copies(tree, budget, what, at)
    for rel in sorted(linked):
        if unprintable(rel):
            raise Refusal(
                f"{rel!r} in {what} holds a control character in its name",
                kind="files",
            )
        copies.link(f"{at}/{rel}" if at else rel, rel)
    read: dict[str, bytes] = {}
    for rel, ref, mode in copies.out:
        if ref not in read:
            read[ref] = tree.read(ref, what)
        out.append((rel, read[ref], mode))
    return out, sorted(copies.links)


def _digest(files) -> str:
    """Sha256 over the files in path order, each path and its bytes framed so
    that no two different trees can hash alike by trading a character between a
    name and its content."""
    h = hashlib.sha256()
    for rel, data, _mode in sorted(files, key=lambda f: f[0]):
        h.update(rel.encode("utf-8") + b"\0")
        h.update(str(len(data)).encode() + b"\0")
        h.update(data)
    return h.hexdigest()


def _mode(rel: str, mode: int) -> int:
    if not mode & 0o111:
        return 0o644
    if is_script(rel, mode) or rel.split("/", 1)[0] in ("bin", "hooks"):
        return 0o755
    return 0o644


def _write(files, staging: Path) -> None:
    """Write `files` under `staging`, every path checked first: one that
    appears twice, or that is both a file and a folder, is refused before a
    byte is written."""
    names = [rel for rel, _, _ in files]
    seen: set[str] = set()
    for rel in names:
        if rel in seen:
            raise Refusal(f"{rel!r} appears twice", kind="files")
        seen.add(rel)
    for rel in names:
        d = posixpath.dirname(rel)
        while d:
            if d in seen:
                raise Refusal(
                    f"{d!r} is both a file and a folder", kind="files"
                )
            d = posixpath.dirname(d)
    top = staging.resolve()
    for rel, data, mode in files:
        target = staging / rel
        # Belt to the braces in `_norm`: never write outside the
        # staging folder, whatever let a path through upstream.
        if top not in target.resolve().parents:
            raise Refusal(
                f"{rel!r} would be written outside the plugin", kind="files"
            )
        _folders(target.parent, top)
        target.write_bytes(data)
        target.chmod(_mode(rel, mode))


def _folders(folder: Path, top: Path) -> None:
    """`folder` and every folder above it up to `top`, made from the top down."""
    missing = []
    while folder != top and not folder.is_dir():
        missing.append(folder)
        folder = folder.parent
    for f in reversed(missing):
        f.mkdir(exist_ok=True)


# --------------------------------------------------------------------------
# git


def _git_env(home: str) -> dict[str, str]:
    """Git's whole environment."""
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": home,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        # Empty, not unset: git reads an empty one as "no askpass" and
        # does not fall through to SSH_ASKPASS or a desktop's helper.
        "GIT_ASKPASS": "",
        "LC_ALL": "C",
    }


def _git_config() -> list[str]:
    """The flags every git call here carries. https is the one transport, so
    neither a redirect nor a submodule can move a fetch onto another; no hook
    runs, whatever a clone's own folder holds."""
    return [
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        "-c",
        "http.followRedirects=false",
        "-c",
        "http.proxy=",
    ]


GIT_PIN_VERSION = (2, 37)


def _git_version() -> tuple[int, ...]:
    git = shutil.which("git")
    if not git:
        return ()
    try:
        out = subprocess.run(
            [git, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            env={"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else ()


def _resolve_public(host: str, port: int) -> list[str]:
    """Every address `host` resolves to, each of them public, or a ValueError
    naming the one that is not."""
    import socket

    from yvsai.core import fetching

    try:
        infos = fetching._resolve_within(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise Refusal(f"cannot resolve {host}: {e}", kind="fetch") from None
    out: list[str] = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        note = fetching._describe(ip)
        if note or ip.is_unspecified:
            raise Refusal(
                f"{host} resolves to {ip}, a {note or 'reserved address'} — "
                f"a plugin comes from a public address",
                kind="hop",
            )
        if str(ip) not in out:
            out.append(str(ip))
    if not out:
        raise Refusal(f"cannot resolve {host}", kind="fetch")
    return out


_HOST = re.compile(
    r"^(?:[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?\.)*"
    r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$"
)


def _git_url(url: str) -> str:
    """`url` with its host spelled the one way it is resolved and pinned, which
    is the spelling git hands curl: lower case, and one trailing dot dropped.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or url.startswith("-"):
        raise Refusal(
            f"{url} was not fetched — a git source is cloned over https "
            f"and no other transport",
            kind="hop",
        )
    if parts.username or parts.password:
        raise Refusal(
            f"{parts.hostname}: a git URL with a user in it is not cloned",
            kind="source",
        )
    typed = parts.hostname
    if not typed.isascii():
        raise Refusal(
            f"{typed!r}: a git source's host is given in ASCII, its xn-- "
            f"form — the name it is checked and pinned by has to be the one "
            f"curl looks up, and the two IDNA standards spell some names "
            f"differently",
            kind="source",
        )
    host = typed[:-1] if typed.endswith(".") else typed
    try:
        port = parts.port
    except ValueError:
        port = 0
    if port == 0:
        raise Refusal(f"{url}: its port is not a port", kind="source")
    try:
        ip = ipaddress.ip_address(host) if "%" not in host else None
    except ValueError:
        ip = None
    last = host.rsplit(".", 1)[-1]
    numeric = last.isdigit() or re.fullmatch(r"0x[0-9a-f]*", last)
    if ip is None and numeric:
        raise Refusal(
            f"{typed!r} reads as an address — give it as a dotted quad "
            f"(8.8.8.8), the one spelling curl and the pin agree on",
            kind="source",
        )
    if ip is None and not _HOST.match(host):
        raise Refusal(
            f"{typed!r} is not a host name a git source can be pinned to",
            kind="source",
        )
    netloc = f"[{host}]" if ip is not None and ip.version == 6 else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit(("https", netloc, parts.path, parts.query, ""))


def _git_pin(url: str, on_hop=None) -> tuple[str, list[str]]:
    """The URL git is to be handed and the flag that holds it to the address
    its host was checked at, after every other question a git source is asked.
    """
    url = _git_url(url)
    have = _git_version()
    if not have:
        raise Refusal(
            "git is not installed, so a git URL cannot be read", kind="no-git"
        )
    if have < GIT_PIN_VERSION:
        raise Refusal(
            f"git {'.'.join(map(str, have))} is older than 2.37, which a git "
            f"source needs: it is how the clone is held to the address its "
            f"host was checked at",
            kind="no-git",
        )
    if on_hop is not None and not on_hop(url):
        raise Refusal(
            f"{url} was not fetched — refused at its first hop", kind="hop"
        )
    parts = urlsplit(url)
    host = parts.hostname
    port = 443 if parts.port is None else parts.port
    ip = _resolve_public(host, port)[0]
    addr = f"[{ip}]" if ":" in ip else ip
    return url, ["-c", f"http.curloptResolve={host}:{port}:{addr}"]


def _git(
    args: list[str], url: str, home: str, pin: list[str], cwd=None
) -> str:
    """Run git, polled so the stop key reaches a clone that is waiting on a
    slow server; its stdout, or ValueError with git's own last line."""
    from yvsai.core import fetching

    git = shutil.which("git")
    if not git:
        raise Refusal(
            "git is not installed, so a git URL cannot be read", kind="no-git"
        )
    proc = subprocess.Popen(
        [git, *_git_config(), *pin, *args],
        cwd=cwd,
        env=_git_env(home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    import time

    ends = time.monotonic() + GIT_TIMEOUT
    out = err = b""
    while True:
        try:
            out, err = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            late = time.monotonic() > ends
            if fetching.stopped() or late:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.communicate()
                if late:
                    raise Refusal(
                        f"{url}: git did not finish in {GIT_TIMEOUT:g}s",
                        kind="fetch",
                    ) from None
                raise fetching.Stopped(f"{url}: stopped") from None
    if proc.returncode != 0:
        lines = err.decode("utf-8", "replace").strip().splitlines()
        last = lines[-1] if lines else f"exit {proc.returncode}"
        raise Refusal(f"{url}: git says {last[:300]}", kind="fetch")
    return out.decode("utf-8", "replace")


def _ls_remote(url: str, ref: str) -> str:
    """The sha a branch or tag names on the server, or its HEAD's."""
    ref = _asked(ref)
    why = _ref_refusal(ref) if ref else ""
    if why:
        raise Refusal(why, kind="ref")
    url, pin = _git_pin(url)
    want = ref or "HEAD"
    with tempfile.TemporaryDirectory(prefix="yvsai-git-") as home:
        text = _git(["ls-remote", url, want], url, home, pin)
    refs: dict[str, str] = {}
    for line in text.splitlines():
        sha, _, name = line.partition("\t")
        if _SHA.match(sha.strip()):
            refs[name.strip()] = sha.strip()
    for name in (
        ["HEAD"]
        if not ref
        else [
            f"refs/heads/{ref}",
            f"refs/tags/{ref}^{{}}",
            f"refs/tags/{ref}",
        ]
    ):
        if name in refs:
            return refs[name]
    raise Refusal(f"{url} has no branch or tag {want!r}", kind="ref")


def _clone(p: Pinned, staging: Path, on_hop):
    """Clone without a checkout beside the staging folder, check out the pinned
    sha, prove HEAD is it, and read the work tree as a folder."""
    if not _SHA.match(p.sha):
        raise Refusal(f"{p.sha!r} is not a commit sha", kind="bad-pin")
    url, pin = _git_pin(p.url, on_hop)
    with tempfile.TemporaryDirectory(
        prefix=".git-", dir=staging.parent
    ) as home:
        work = str(Path(home) / "clone")
        _git(
            [
                "clone",
                "--no-checkout",
                "--quiet",
                "--",
                url,
                work,
            ],
            p.url,
            home,
            pin,
        )
        held = (
            _git(
                ["for-each-ref", "--contains", p.sha, "--format=%(refname)"],
                p.url,
                home,
                pin,
                work,
            )
            if _has(p.sha, p.url, home, pin, work)
            else ""
        )
        if not held.strip():
            raise Refusal(
                f"{p.sha[:12]} is not on any of {p.url}'s branches or tags",
                kind="ref",
            )
        _git(
            ["checkout", "--quiet", "--detach", p.sha], p.url, home, pin, work
        )
        head = _git(["rev-parse", "HEAD"], p.url, home, pin, work).strip()
        if head != p.sha:
            raise Refusal(
                f"{p.url}: checked out {head[:12]}, not {p.sha[:12]}",
                kind="changed",
            )
        return _folder_files(
            Path(work), p.subdir, p.label or p.url, noun="repository"
        )


def _has(sha: str, url: str, home: str, pin: list[str], work: str) -> bool:
    """Whether the clone holds `sha` as a commit at all."""
    try:
        _git(["cat-file", "-e", f"{sha}^{{commit}}"], url, home, pin, work)
    except ValueError:
        return False
    return True


# --------------------------------------------------------------------------
# npm

# The one registry read. Tests point `REGISTRY` at a stand-in; a marketplace
# entry may name `PUBLIC_REGISTRY` and nothing else.
PUBLIC_REGISTRY = "https://registry.npmjs.org"
REGISTRY = PUBLIC_REGISTRY  # tests override

# npm's own rule for a new package's name: lowercase, URL-safe, a scope in
# front at most, 214 characters.
_NPM_NAME = re.compile(
    r"^(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*\Z"
)
_NPM_NAME_MAX = 214
# An exact version: X.Y.Z with a pre-release at most.
_NPM_VERSION = re.compile(
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z"
)
_NPM_TAG = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}\Z")
_NPM_RANGE = re.compile(r"[\^~<>=*|\s]|^[vV=]?\d|^[xX]\Z")
_NPM_PAGE = re.compile(
    r"^https://(?:www\.)?npmjs\.com/package/((?:@[^/?#]+/)?[^/?#]+)"
    r"(?:/v/([^/?#]+))?/?\Z"
)
_SHA512_HEX = re.compile(r"^[0-9a-f]{128}\Z")
_NPM_USAGE = "give an npm package as npm:<name> or npm:<name>@<version or tag>"


class NpmRefused(Refusal):
    """An npm source refused, with the word the doctor and telemetry read it by
    (`install.kind_of`, `core/doctor/extensions.py`'s table)."""

    def __init__(self, text: str, kind: str):
        super().__init__(text, kind)


def npm_source(name: str, ref: str, *, typed: bool, subdir: str = ""):
    """The npm pin `name@ref` names, with no network asked: the name and the
    ref checked, the version and the hash left to `pin`."""
    name = (name or "").strip()
    if len(name) > _NPM_NAME_MAX or not _NPM_NAME.match(name):
        raise NpmRefused(
            f"{name!r} is not an npm package name — lowercase letters, "
            f"digits and -._~, a @scope/ in front at most; {_NPM_USAGE}",
            "source",
        )
    what, want = _npm_ref(name, ref)
    exact = what == "version"
    return Pinned(
        "npm",
        name,
        want if exact else (ref or "").strip(),
        "",
        subdir,
        explicit=typed and exact,
    )


def _npm_spec(s: str) -> Pinned:
    from urllib.parse import unquote

    if s[:4].lower() == "npm:":
        rest = s[4:].strip()
    elif "://" in s:
        m = _NPM_PAGE.match(s)
        if not m:
            raise NpmRefused(
                f"{s!r} is not an npm package's page — {_NPM_USAGE}",
                "source",
            )
        return npm_source(unquote(m.group(1)), m.group(2) or "", typed=True)
    else:
        rest = s
    if rest.startswith("@"):
        name, _, ref = rest[1:].partition("@")
        name = "@" + name
    else:
        name, _, ref = rest.partition("@")
    return npm_source(name, ref, typed=True)


def _npm_ref(name: str, ref: str) -> tuple[str, str]:
    """("version", "1.2.3") for an exact version, ("tag", t) for a tag,
    `latest` where nothing is asked; a range is refused."""
    ref = (ref or "").strip()
    if not ref:
        return "tag", "latest"
    bare = ref[1:] if ref[:1] in "vV=" and ref[1:2].isdigit() else ref
    if _NPM_VERSION.match(bare):
        return "version", bare
    if _NPM_RANGE.search(ref) or not _NPM_TAG.match(ref):
        raise NpmRefused(
            f"{name}@{ref!r} names a range of versions, or none — name an "
            f"exact version (1.2.3) or a tag (latest): a plugin from npm "
            f"is pinned to one version and the hash of its files",
            "npm-range",
        )
    return "tag", ref


def _npm_pin(p: Pinned) -> Pinned:
    """`p` settled off the registry: the exact version its ref names now and
    the sha512 published for it."""
    q = npm_source(p.url, p.ref, typed=p.explicit, subdir=p.subdir)
    what, want = _npm_ref(q.url, q.ref)
    version, sha, _tarball = _npm_settle(q.url, want, exact=what == "version")
    p.ref, p.version, p.sha = q.ref, version, sha
    p.label = _npm_label(p)
    return p


def _npm_label(p: Pinned) -> str:
    tag = (
        "" if _NPM_VERSION.match(p.ref or "") else f", tag {p.ref or 'latest'}"
    )
    sub = f", folder {p.subdir}" if p.subdir else ""
    return f"npm {p.url} {p.version or '?'}{tag}{sub} (sha512 {p.sha[:12]})"


def _npm_path(name: str) -> str:
    """The name as the registry's path spells it: a scope's slash is `%2f`."""
    return name.replace("/", "%2f")


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(str(url or ""))
    return parts.scheme.lower(), (parts.netloc or "").lower()


def _npm_get(url: str, *, cap: int, what: str, on_hop=None) -> bytes:
    """One answer from the registry, through `_download` and its gate, narrowed
    to the registry's own origin: a redirect elsewhere ends the read."""
    home = _origin(REGISTRY)
    left: list[str] = []

    def only_registry(u: str) -> bool:
        if _origin(u) != home:
            left.append(u)
            return False
        return on_hop is None or bool(on_hop(u))

    try:
        return _download(url, github=False, cap=cap, on_hop=only_registry)
    except urllib.error.HTTPError as e:
        e.close()
        if e.code == 404:
            raise NpmRefused(
                f"the npm registry has no {what}", "npm-not-found"
            ) from None
        raise
    except ValueError:
        if left:
            raise NpmRefused(
                f"{what} was not fetched — the registry sent it to another "
                f"address, and npm is read from {REGISTRY} alone",
                "npm-registry",
            ) from None
        raise


def _npm_doc(name: str, want: str) -> dict:
    """The manifest of one version, by its number or a dist-tag."""
    url = f"{REGISTRY.rstrip('/')}/{_npm_path(name)}/{want}"
    what = f"{name}@{want}"
    raw = _npm_get(url, cap=MAX_INFLATED, what=what)
    doc = _json(_inflate(raw, url))
    if not isinstance(doc, dict):
        raise NpmRefused(
            f"the npm registry's answer for {what} is not a package's version",
            "npm-registry",
        )
    return doc


def _npm_settle(name: str, want: str, *, exact: bool) -> tuple[str, str, str]:
    """(the exact version, its sha512 as hex, its tarball's address) for
    `want`, a version or a tag."""
    doc = _npm_doc(name, want)
    version = doc.get("version")
    if (
        doc.get("name") != name
        or not isinstance(version, str)
        or not _NPM_VERSION.match(version)
        or (exact and version != want)
    ):
        raise NpmRefused(
            f"the npm registry's answer for {name}@{want} is not that "
            f"package's version",
            "npm-registry",
        )
    dist = doc.get("dist") if isinstance(doc.get("dist"), dict) else {}
    sha = _npm_sha512(dist.get("integrity"), f"{name} {version}")
    tarball = dist.get("tarball")
    if (
        not isinstance(tarball, str)
        or _origin(tarball) != _origin(REGISTRY)
        or not urlsplit(tarball).path.startswith("/")
    ):
        raise NpmRefused(
            f"{name} {version}: its tarball is not on the npm registry — "
            f"nothing is fetched from another address",
            "npm-registry",
        )
    return version, sha, tarball


def _npm_sha512(integrity, what: str) -> str:
    """The sha512 an `integrity` string names, as hex."""
    import base64
    import binascii

    found: set[str] = set()
    for part in integrity.split() if isinstance(integrity, str) else []:
        algo, dash, b64 = part.partition("-")
        if algo.lower() != "sha512" or not dash:
            continue
        try:
            raw = base64.b64decode(b64.split("?", 1)[0], validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        if len(raw) != 64:
            raise NpmRefused(
                f"{what}: the sha512 the npm registry publishes for it is "
                f"not a sha512",
                "npm-unpinnable",
            )
        found.add(raw.hex())
    if len(found) != 1:
        why = (
            "two different sha512 hashes"
            if found
            else "no sha512 hash, and a sha1 is not a pin"
        )
        raise NpmRefused(
            f"{what}: the npm registry publishes {why} — a plugin from npm "
            f"is pinned by its sha512",
            "npm-unpinnable",
        )
    return found.pop()


def _npm_read(p: Pinned, on_hop):
    """The pinned version's tarball, held to the pin and unpacked like an
    archive: its one top folder (`package/`) stripped, `skill_install`'s budget
    and the special-file rule as for any other."""
    what = p.label or f"npm {p.url}"
    if (
        len(p.url) > _NPM_NAME_MAX
        or not _NPM_NAME.match(p.url)
        or not _NPM_VERSION.match(p.version or "")
        or not _SHA512_HEX.match(p.sha or "")
    ):
        raise NpmRefused(f"{what} is not an npm pin", "npm-unpinnable")
    _version, sha, tarball = _npm_settle(p.url, p.version, exact=True)
    if sha != p.sha:
        raise NpmRefused(
            f"{what}: the npm registry now publishes sha512 {sha[:12]}… for "
            f"{p.url} {p.version}, not the pinned {p.sha[:12]}…",
            "npm-integrity",
        )
    data = _npm_get(
        tarball,
        cap=MAX_DOWNLOAD,
        what=f"tarball of {p.url} {p.version}",
        on_hop=on_hop,
    )
    got = hashlib.sha512(data).hexdigest()
    if got != p.sha:
        raise NpmRefused(
            f"{what}: its tarball's sha512 is {got[:12]}…, not the "
            f"{p.sha[:12]}… the registry published",
            "npm-integrity",
        )
    return _unpack(data, p.subdir, what, top=True, noun="package")
