"""A model from a Hugging Face link: read, listed, verified, put where it is
found.
"""

from __future__ import annotations

import json
import re
import shutil
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

BASE = "https://huggingface.co"
API = f"{BASE}/api/models"
TOKEN_HOST = "huggingface.co"
TOKEN_PAGE = "https://huggingface.co/settings/tokens"
# The keyring key for a Hugging Face token; not a provider's name.
SECRET = "hub.huggingface"

_HOSTS = ("huggingface.co", "hf.co", "www.huggingface.co")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PART = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$", re.I)
# The API answers JSON, gzip where asked; the bound is for a stranger's few
# bytes that expand to gigabytes.
_JSON_MAX = 64 << 20


class HubError(Exception):
    """Something the user can act on, said in a sentence."""


class LinkError(HubError):
    pass


@dataclass
class Ref:
    repo: str
    path: str = ""  # a file the link named
    quant: str = ""  # `owner/repo:Q4_K_M`, upper-cased


@dataclass
class File:
    path: str
    size: int
    sha256: str


@dataclass
class Choice:
    name: str
    files: list[File]
    size: int


@dataclass
class Listing:
    repo: str
    sha: str
    gated: bool
    choices: list[Choice]
    left_out: list[str] = field(default_factory=list)


def _repo(owner: str, name: str) -> str:
    if not (_NAME.match(owner) and _NAME.match(name)) or ".." in (
        owner + name
    ):
        raise LinkError("a Hugging Face model is named owner/repo")
    return f"{owner}/{name}"


def parse(text: str) -> Ref:
    """A pasted link, `hf.co/owner/repo`, or `owner/repo[:QUANT]`."""
    t = (text or "").strip()
    if not t:
        raise LinkError("a Hugging Face model is named owner/repo")
    quant = ""
    if "://" not in t and not t.split("/", 1)[0].lower().endswith(
        ("huggingface.co", "hf.co")
    ):
        bare, _, quant = t.partition(":")
        parts = bare.strip("/").split("/")
        if len(parts) != 2:
            raise LinkError("a Hugging Face model is named owner/repo")
        return Ref(_repo(*parts), "", quant.upper())
    if "://" not in t:
        t = "https://" + t
    u = urlsplit(t)
    if (u.hostname or "").lower() not in _HOSTS:
        raise LinkError(f"{u.hostname or t} is not a Hugging Face address")
    if u.scheme != "https":
        raise LinkError("a Hugging Face link is read over https only")
    parts = [p for p in u.path.split("/") if p]
    if parts and parts[0] in ("datasets", "spaces"):
        raise LinkError(
            f"that is a {parts[0][:-1]}, not a model — a model's address "
            "is huggingface.co/owner/repo"
        )
    if len(parts) < 2:
        raise LinkError("a Hugging Face model is named owner/repo")
    name = parts[1]
    if ":" in name:
        name, _, quant = name.partition(":")
    repo = _repo(parts[0], name)
    path = ""
    if len(parts) > 4 and parts[2] in ("blob", "resolve"):
        path = "/".join(parts[4:])
    return Ref(repo, path, quant.upper())


def _get_json(url: str, token: str | None = None):
    from yvsai.core import fetching

    raw = fetching.download(
        url,
        on_hop=hop,
        timeout=20,
        max_bytes=_JSON_MAX,
        extra_headers=headers_for(token),
    )
    if raw.startswith(b"\x1f\x8b"):
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = d.decompress(raw, _JSON_MAX)
        if d.unconsumed_tail:
            raise HubError(f"{url}: the answer is larger than it may be")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise HubError(f"{url}: the answer is not JSON") from e


def listing(ref: Ref, get=None, token: str | None = None) -> Listing:
    """The GGUF files of `ref.repo` at its current commit, as choices: a split
    model is one choice with every part, and only what `models.discover()`
    would show is offered."""
    from yvsai.backend import models

    get = get or _get_json
    info = get(f"{API}/{ref.repo}", token)
    sha = str(info.get("sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise HubError(f"{ref.repo}: the API named no commit")
    tree = get(f"{API}/{ref.repo}/tree/{sha}?recursive=true", token)
    ggufs = [
        x
        for x in tree
        if isinstance(x, dict)
        and x.get("type") == "file"
        and str(x.get("path", "")).lower().endswith(".gguf")
    ]
    named = [
        s.get("rfilename", "")
        for s in info.get("siblings") or []
        if str(s.get("rfilename", "")).lower().endswith(".gguf")
    ]
    if len(named) > len(ggufs):
        raise HubError(
            f"{ref.repo}: the file listing came back incomplete "
            f"({len(ggufs)} of {len(named)} GGUF files)"
        )
    if not ggufs:
        short = ref.repo.split("/")[1]
        raise LinkError(
            f"{ref.repo} has no GGUF file, and llama.cpp runs GGUF — a "
            "repository of the original weights is not one. Search "
            f"huggingface.co for {short} GGUF"
        )
    left_out: list[str] = []
    groups: dict[tuple[str, str], dict] = {}
    for x in ggufs:
        path = str(x["path"])
        size = int(x.get("size") or 0)
        oid = str((x.get("lfs") or {}).get("oid") or "")
        base = path.rsplit("/", 1)[-1]
        if not models.is_chat_gguf(base, size):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", oid):
            left_out.append(f"{path} (no sha256 to check it against)")
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        m = _PART.match(base)
        stem = m["stem"] if m else base[: -len(".gguf")]
        g = groups.setdefault(
            (folder, stem), {"n": int(m["n"]) if m else 1, "files": {}}
        )
        g["files"][int(m["i"]) if m else 1] = File(path, size, oid)
    choices = []
    for (_folder, stem), g in groups.items():
        if sorted(g["files"]) != list(range(1, g["n"] + 1)):
            left_out.append(f"{stem} (only some of its {g['n']} parts)")
            continue
        files = [g["files"][i] for i in sorted(g["files"])]
        choices.append(Choice(stem, files, sum(f.size for f in files)))
    if ref.path:
        choices = [
            c for c in choices if any(f.path == ref.path for f in c.files)
        ]
        if not choices:
            raise LinkError(f"{ref.repo} has no model file {ref.path}")
    if ref.quant:
        choices = [c for c in choices if ref.quant in c.name.upper()]
        if not choices:
            raise LinkError(f"{ref.repo} has no {ref.quant} file")
    if not choices:
        raise LinkError(
            f"{ref.repo} has no GGUF model this can check and run"
            + (f": {'; '.join(left_out)}" if left_out else "")
        )
    choices.sort(key=lambda c: c.size)
    return Listing(ref.repo, sha, bool(info.get("gated")), choices, left_out)


def fit(size: int, vram: int, ram: int) -> str:
    if vram and size <= 0.9 * vram:
        return "fits the GPU"
    if ram and size <= 0.8 * ram:
        if not vram:
            return "fits in memory"
        share = int(100 * 0.9 * vram / size)
        return f"fits in memory, about {share}% on the GPU"
    return "larger than this machine's memory"


# The quants a card leads with, in this order.
COMMON = (
    "Q4_K_M",
    "Q5_K_M",
    "Q6_K",
    "Q8_0",
    "Q3_K_M",
    "IQ4_XS",
    "Q4_K_S",
    "Q5_K_S",
    "Q4_0",
    "Q2_K",
    "BF16",
    "F16",
)
_QUANT = re.compile(
    r"(?:^|[-_.])((?:UD-)?I?Q\d[A-Z0-9_]*|BF16|F16|F32)$", re.IGNORECASE
)


def quant_of(name: str) -> str:
    """The quant a file's name ends in, upper-cased; "" for none."""
    m = _QUANT.search(name)
    return m.group(1).upper() if m else ""


def order(choices: list[Choice]) -> list[Choice]:
    """The card's order: `COMMON` first, as listed, then the rest from the
    smallest."""
    rank = {q: i for i, q in enumerate(COMMON)}
    return sorted(
        choices,
        key=lambda c: (
            rank.get(quant_of(c.name), len(COMMON)),
            c.size,
        ),
    )


def ram_bytes() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def hop(url: str) -> bool:
    """Whether a hop may go to `url`: https, Hugging Face's own hosts, and a
    public address."""
    from yvsai.store.skill_install import public_hop

    u = urlsplit(url)
    host = (u.hostname or "").lower()
    ours = host in _HOSTS or host.endswith((".hf.co", ".huggingface.co"))
    return u.scheme == "https" and ours and public_hop(url)


def headers_for(token: str | None):
    """Each hop's own headers: the file as sent, never re-encoded (its sha256
    is of the bytes), and the token for `huggingface.co` alone."""

    def extra(url: str) -> dict:
        out = {"Accept-Encoding": "identity"}
        if token and (urlsplit(url).hostname or "").lower() == TOKEN_HOST:
            out["Authorization"] = f"Bearer {token}"
        return out

    return extra


def target(listing: Listing) -> Path:
    from yvsai import paths

    owner, name = listing.repo.split("/")
    return paths.models_dir() / owner / name


def download(
    listing: Listing,
    choice: Choice,
    token: str | None = None,
    on_progress=None,
) -> Path:
    """Fetch every file of `choice` at the listing's commit, verified, then
    publish them together; returns the first."""
    from yvsai.core import fetching

    dest = target(listing)
    stage = dest.with_name(dest.name + ".download")
    want = [f for f in choice.files if not _present(dest, f)]
    need = sum(f.size for f in want)
    if want:
        dest.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest.parent).free
        if free < need + (1 << 30):
            raise HubError(
                f"not enough free disk space: {choice.name} is "
                f"{need / 1e9:.1f} GB and {free / 1e9:.1f} GB is free"
            )
    if stage.exists():
        shutil.rmtree(stage)
    done = 0
    try:
        for f in want:
            stage.mkdir(parents=True, exist_ok=True)
            base = done
            fetching.download_to_file(
                f"{BASE}/{listing.repo}/resolve/{listing.sha}/{quote(f.path)}",
                _staged(stage, f),
                sha256=f.sha256,
                max_bytes=f.size,
                on_hop=hop,
                timeout=30,
                extra_headers=headers_for(token),
                on_progress=(
                    (lambda n, b=base: on_progress(b + n, need))
                    if on_progress
                    else None
                ),
            )
            done += f.size
        dest.mkdir(parents=True, exist_ok=True)
        for f in want:
            _staged(stage, f).replace(dest / Path(f.path).name)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    if on_progress is not None:
        on_progress(need, need)
    return dest / Path(choice.files[0].path).name


def _staged(stage: Path, f: File) -> Path:
    """Where a part waits for the others: a `.part` name."""
    return stage / (Path(f.path).name + ".part")


def _present(dest: Path, f: File) -> bool:
    p = dest / Path(f.path).name
    try:
        return p.is_file() and p.stat().st_size == f.size
    except OSError:
        return False
