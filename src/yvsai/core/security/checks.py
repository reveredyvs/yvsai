"""The checks that need no model: a secret written into the code, a new
dependency with no pinned version, and one with a known vulnerability.
"""

from __future__ import annotations

import binascii
import fnmatch
import hashlib
import hmac
import json
import math
import os
import re
import stat
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from yvsai import paths
from yvsai.core import fetching, secret_shapes, trace
from yvsai.core.security.findings import CAPS, Finding, Hunk

try:
    import tomllib  # 3.11+
except ModuleNotFoundError:  # pragma: no cover
    # The 3.10 floor has no tomllib; tomli is the same reader under the old
    # name, pinned for <3.11 (`store/config_io.py` asks the same way).
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

MANIFESTS = (
    "requirements*.txt",
    "pyproject.toml",
    "Pipfile",
    "package.json",
    "Cargo.toml",
    "go.mod",
)
LOCKFILES = (
    "package-lock.json",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
    "Cargo.lock",
    "go.sum",
)

OSV_BATCH = "https://api.osv.dev/v1/querybatch"
# An advisory's record, by its id: all a lookup sends is the address.
OSV_VULN = "https://api.osv.dev/v1/vulns/"
# OSV's documented ceiling for a batch; not tried here.
OSV_CHUNK = 1000
# How many distinct advisories a check looks up; past it, one is listed by its
# id at the "none given" severity, and the trace says how many.
LOOKUP_CAP = 50
# How many pages of one batch are followed for a query that has more.
PAGE_CAP = 10
# What an advisory id looks like and so all that may go into the lookup's
# address.
_VULN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
# A tool is given this long, on the review's own thread.
AUDIT_TIMEOUT = 120
# And the whole vulnerability check this long: every tool, the batch and every
# detail. What is left when it runs out is skipped and traced.
WALL = 300

# Where `name = value` with no quotes round the value is an expression, so a
# value after a secret's name is a secret only as a string literal.
_EXPRESSION_EXT = frozenset(
    ".py .pyi .js .jsx .mjs .cjs .ts .tsx .go .rs .java .kt .kts .scala "
    ".c .h .cc .cpp .hpp .cs .rb .php .swift .m .mm .lua .pl .pm .r .dart "
    ".ex .exs .erl .hs .ml .clj .vue .svelte .groovy .gradle .tf .tfvars "
    ".hcl .sql".split()
)

_SECRET_WHY = (
    "A value shaped like a secret was added to the code. Anybody who can "
    "read the repository can read it, and git keeps it after the line is "
    "gone."
)
_SECRET_FIX = (
    "Read it from the environment or a secret store instead, and rotate "
    "it if it was ever committed, pushed or shared."
)
# A bare run of hex or base64 is a shape and nothing more: a hash, an id, a
# test vector and an embedded file are all one.
_RUN_WHY = (
    "A long run of {kind} was added to the code. It may be a key, and a "
    "key in the repository is readable by anybody who can read it; it may "
    "as well be a hash, an id, a test vector or an embedded file."
)
_RUN_FIX = (
    "Read the line: if the run is data and not a credential, dismiss the "
    "finding saying what it is. If it is a credential, read it from the "
    "environment or a secret store instead, and rotate it if it was ever "
    "committed, pushed or shared."
)
# A card, an IBAN or an account number is somebody's, and there is no key to
# rotate; a test value is the common case in code.
_RECORD_WHY = (
    "A number shaped like {what} was added to the code. Anybody who can "
    "read the repository can read it, and git keeps it after the line is "
    "gone."
)
_RECORD_FIX = (
    "Take it out of the code. If it is a test or example value, dismiss "
    "the finding saying so."
)
_RECORD = {
    "card": "a card number",
    "iban": "an IBAN",
    "account": "an account number",
}


def _secret_words(kind: str) -> tuple[str, str, str]:
    """`(title, why, fix)` for a secret finding of `kind`, each in words that
    fit what the shape can know."""
    if kind in _RECORD:
        what = _RECORD[kind]
        return (
            f"{what} written into the code",
            _RECORD_WHY.format(what=what),
            _RECORD_FIX,
        )
    if kind in ("hex", "base64"):
        return (
            f"a long {kind} run that may be a secret",
            _RUN_WHY.format(kind=kind),
            _RUN_FIX,
        )
    return f"a secret written into the code ({kind})", _SECRET_WHY, _SECRET_FIX


_UNPINNED_WHY = (
    "A dependency with no exact version installs whatever the registry "
    "serves on the day, so a release nobody reviewed, or a compromised "
    "one, arrives with no change in this repository."
)


@dataclass(frozen=True)
class Dep:
    """A dependency as a manifest or lockfile declares it."""

    name: str
    version: str
    pinned: bool
    line: int
    ecosystem: str
    path: str = ""


def _base(path: str) -> str:
    return PurePosixPath(str(path or "").replace("\\", "/")).name


def is_manifest(path: str) -> bool:
    return any(fnmatch.fnmatchcase(_base(path), g) for g in MANIFESTS)


def is_lockfile(path: str) -> bool:
    return _base(path) in LOCKFILES


def _clean(text: str) -> str:
    """One line with no control or format character in it."""
    s = str(text or "")
    s = "".join(
        (" " if c.isspace() else "")
        if unicodedata.category(c).startswith("C")
        else c
        for c in s
    )
    return " ".join(s.split())


def _cap(text: str, field: str) -> str:
    """One clean line, inside the field's cap: a record's text is somebody
    else's and may run to pages."""
    one = _clean(text)
    limit = CAPS[field]
    return one if len(one) <= limit else one[: limit - 1].rstrip() + "…"


# ---------------------------------------------------------------- secrets

_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _added_lines(h: Hunk) -> list[tuple[int, str]]:
    """Each added line with its line number in the new file, walked off the
    hunk's own text from its `@@` header: `added` alone has no positions."""
    new = None
    out: list[tuple[int, str]] = []
    for line in h.text.split("\n"):
        m = _HEADER.match(line)
        if m:
            new = int(m.group(1))
            continue
        if new is None or line.startswith("\\"):
            continue
        if line.startswith("+"):
            out.append((new, line[1:]))
            new += 1
        elif not line.startswith("-"):
            new += 1
    if new is None:
        return [(h.start + i, text) for i, text in enumerate(h.added)]
    return out


def _mode(path: str) -> str:
    """How `secret_shapes.find` reads a file: as a program where an unquoted
    value is an expression, and as a file otherwise."""
    return (
        "code"
        if PurePosixPath(path).suffix.lower() in _EXPRESSION_EXT
        else "file"
    )


# The fingerprint's key: 32 random bytes in the project's security folder
_KEY_NAME = "fingerprint.key"
_KEY_BYTES = 32
_KEYS: dict[str, bytes] = {}
_KEY_LOCK = threading.Lock()


def _key_path(scope: str | None) -> Path:
    return paths.security_dir(scope or paths.current_scope()) / _KEY_NAME


def _read_key(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path}: not a regular file")
        data = os.read(fd, _KEY_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) != _KEY_BYTES:
        raise OSError(
            f"{path}: holds {len(data)} bytes, not a {_KEY_BYTES}-byte key; "
            "it is left as it is, since every stored fingerprint was made "
            "with the key it held"
        )
    return data


def _make_key(path: Path) -> bytes:
    """The key, made once: written whole under a name of its own and linked
    into place, which fails where another process got there first, so a reader
    never meets a key half written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{_KEY_NAME}.{os.getpid()}.{os.urandom(4).hex()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        key = os.urandom(_KEY_BYTES)
        view = memoryview(key)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, path)
    except FileExistsError:
        return _read_key(path)
    finally:
        tmp.unlink(missing_ok=True)
    return key


def _key(scope: str | None) -> bytes:
    path = _key_path(scope)
    with _KEY_LOCK:
        key = _KEYS.get(str(path))
        if key is None:
            try:
                key = _read_key(path)
            except FileNotFoundError:
                key = _make_key(path)
            _KEYS[str(path)] = key
        return key


def fingerprint(value: str, *, scope: str | None = None) -> str:
    """What a secret finding keeps of its value: an HMAC-SHA256 under this
    project's key, cut to 24 hex."""
    mac = hmac.new(
        _key(scope),
        str(value).encode("utf-8", "surrogatepass"),
        hashlib.sha256,
    )
    return mac.hexdigest()[:24]


# A secret under a JSON key, `"password": "…"`, which none of the shapes reads
_JSON_SECRET = re.compile(
    r'"(?i:password|passwd|secret|token|api[_-]?key|private[_-]key'
    r'|client[_-]secret)"\s*:\s*"((?:[^"\\\n]|\\.){8,})"'
)
# What names where a secret goes rather than being one.
_JSON_PLACEHOLDER = re.compile(
    r"(?i)changeme|example|^x{3,}|^<.*>$|\$\{|\{\{.*\}\}|^your[_-]"
)


def _json_values(line: str) -> list[str]:
    return [
        m.group(1)
        for m in _JSON_SECRET.finditer(line)
        if not _JSON_PLACEHOLDER.search(m.group(1))
    ]


# A file embedded in the text as a data URI: its type, any parameters, and the
# base64 run.
_DATA_URI = re.compile(
    r"data:([A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+)"
    r"(?:;[A-Za-z0-9.+-]+=[^;,\s\"'()]*)*"
    r";base64,([A-Za-z0-9+/]+={0,2})"
)


def _starts(*heads: bytes):
    return lambda b: any(b.startswith(h) for h in heads)


def _riff(form: bytes):
    return lambda b: b[:4] == b"RIFF" and b[8:12] == form


def _ftyp(*brands: bytes):
    return lambda b: b[4:8] == b"ftyp" and (not brands or b[8:12] in brands)


def _svg(b: bytes) -> bool:
    return b.lstrip(b"\xef\xbb\xbf \t\r\n").startswith((b"<svg", b"<?xml"))


_TTF = _starts(b"\x00\x01\x00\x00", b"true")
_OTF = _starts(b"OTTO")
_WOFF = _starts(b"wOFF")
_WOFF2 = _starts(b"wOF2")
# Each type a data URI may carry, by its own file signature.
_SIGNATURES = {
    "font/woff2": _WOFF2,
    "application/font-woff2": _WOFF2,
    "font/woff": _WOFF,
    "application/font-woff": _WOFF,
    "application/x-font-woff": _WOFF,
    "font/otf": _OTF,
    "font/opentype": _OTF,
    "application/x-font-opentype": _OTF,
    "application/vnd.ms-opentype": _OTF,
    "font/ttf": _TTF,
    "font/truetype": _TTF,
    "application/x-font-ttf": _TTF,
    "application/x-font-truetype": _TTF,
    "font/sfnt": lambda b: _TTF(b) or _OTF(b),
    "image/png": _starts(b"\x89PNG\r\n\x1a\n"),
    "image/apng": _starts(b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": _starts(b"\xff\xd8\xff"),
    "image/jpg": _starts(b"\xff\xd8\xff"),
    "image/gif": _starts(b"GIF87a", b"GIF89a"),
    "image/webp": _riff(b"WEBP"),
    "image/avif": _ftyp(b"avif", b"avis"),
    "image/x-icon": _starts(b"\x00\x00\x01\x00"),
    "image/vnd.microsoft.icon": _starts(b"\x00\x00\x01\x00"),
    "image/svg+xml": _svg,
    "application/pdf": _starts(b"%PDF-"),
    "application/wasm": _starts(b"\x00asm"),
    "audio/wav": _riff(b"WAVE"),
    "audio/x-wav": _riff(b"WAVE"),
    "audio/ogg": _starts(b"OggS"),
    "video/ogg": _starts(b"OggS"),
    # The frame-sync heads are two bytes, too weak: a tagged file only.
    "audio/mpeg": _starts(b"ID3"),
    "video/mp4": _ftyp(),
    "audio/mp4": _ftyp(),
    "video/webm": _starts(b"\x1a\x45\xdf\xa3"),
}
# What of a run is decoded to read its head: 24 bytes, past any signature
# above.
_HEAD_CHARS = 32


def _is_file(mime: str, run: str) -> bool:
    """The run decodes to a head that carries `mime`'s own signature."""
    sig = _SIGNATURES.get(mime.lower())
    if sig is None:
        return False
    head = run[:_HEAD_CHARS]
    head = head[: len(head) - len(head) % 4]
    try:
        raw = binascii.a2b_base64(head)
    except (binascii.Error, ValueError):
        return False
    return bool(sig(raw))


def _embedded_out(text: str) -> str:
    """`text` with the base64 run of every data URI that is a real file of its
    type taken out, so no shape reads it."""
    if ";base64," not in text:
        return text
    return _DATA_URI.sub(
        lambda m: (
            m.group(0)[: m.start(2) - m.start(0)]
            if _is_file(m.group(1), m.group(2))
            else m.group(0)
        ),
        text,
    )


def _line_secrets(path: str, text: str, scope) -> list[tuple[str, str]]:
    """`(kind, fingerprint)` for one line of `path`, read as `secrets` and
    `present` both read it."""
    text = _embedded_out(text)
    mode = _mode(path)
    out = secret_shapes.find(
        text, mode=mode, digest=lambda v: fingerprint(v, scope=scope)
    )
    if mode == "file":
        out += [
            ("named", fingerprint(v, scope=scope)) for v in _json_values(text)
        ]
    return out


def present(path: str, text: str, *, scope: str | None = None) -> set[str]:
    """The fingerprints of every secret `text` holds, read the way `secrets`
    reads an added line of `path` so a finding's fingerprint is in this set
    exactly while its value is still in the file."""
    if is_lockfile(path):
        return set()
    return {
        fp
        for line in str(text or "").split("\n")
        for _kind, fp in _line_secrets(path, line, scope)
    }


def secrets(hunks: list[Hunk], *, scope: str | None = None) -> list[Finding]:
    """A high finding for each secret-shaped value an added line holds, one a
    value however many shapes take it."""
    out: list[Finding] = []
    seen: set = set()
    now = time.time()
    for h in hunks:
        if is_lockfile(h.path):
            continue
        for line_no, text in _added_lines(h):
            for kind, fp in _line_secrets(h.path, text, scope):
                if (h.path, line_no, fp) in seen:
                    continue
                seen.add((h.path, line_no, fp))
                title, why, fix = _secret_words(kind)
                out.append(
                    Finding(
                        id="",
                        severity="high",
                        file=h.path,
                        line=line_no,
                        title=title,
                        why=why,
                        fix=fix,
                        source="secret",
                        found_at=now,
                        hunk=h.key,
                        fingerprint=fp,
                        rule=kind,
                    )
                )
    return out


# ---------------------------------------------------------- manifests

_PYPI_NAME = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")
_EXACT_PY = re.compile(r"^===?\s*([^\s,;*]+)$")
_SEMVER = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_EXACT_CARGO = re.compile(
    r"^=\s*(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$"
)
_NPM_NAME = re.compile(r"(?i)^(?:@[a-z0-9~][\w.~-]*/)?[a-z0-9~][\w.~-]*$")
# What a package.json value names that is not on the registry at all.
_NPM_LOCAL = ("file:", "link:", "workspace:", "portal:")


def _pep508(spec: str) -> tuple[str, str, bool] | None:
    """`(name, version, pinned)` of one requirement or None for a line that is
    not one."""
    s = spec.split(";", 1)[0].strip()
    m = _PYPI_NAME.match(s)
    if not m:
        return None
    name = m.group(1)
    rest = s[m.end() :].strip()
    if rest.startswith("["):
        close = rest.find("]")
        rest = rest[close + 1 :].strip() if close >= 0 else ""
    if rest.startswith("@"):
        return name, "", False
    rest = rest.strip("() ")
    exact = _EXACT_PY.match(rest)
    if exact:
        return name, exact.group(1), True
    return name, rest, False


def _logical_lines(text: str):
    """A requirements file's lines with continuations joined and comments
    dropped, each with the number of the line it began on."""
    held, start = "", 0
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw if not held else held + " " + raw.lstrip()
        if not held:
            start = n
        if line.rstrip().endswith("\\"):
            held = line.rstrip()[:-1]
            continue
        held = ""
        if line.lstrip().startswith("#"):
            continue
        line = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        if line:
            yield start, line


def _requirement(line: str) -> str | None:
    """The requirement on a requirements line, its `--hash` options off, or
    None for an option line."""
    if line.startswith("-"):
        return None
    return re.split(r"\s+--?[a-z]", line, maxsplit=1)[0].strip()


def _requirements(path: str, text: str) -> list[Dep]:
    out = []
    for n, line in _logical_lines(text):
        req = _requirement(line)
        got = _pep508(req) if req else None
        if got:
            name, version, pinned = got
            out.append(Dep(name, version, pinned, n, "PyPI", path))
    return out


def fully_pinned(text: str) -> bool:
    """An option line (`-r`, `-e`, `--index-url`), a URL or a range is not."""
    lines = list(_logical_lines(text))
    if not lines:
        return False
    for _n, line in lines:
        req = _requirement(line)
        got = _pep508(req) if req else None
        if not got or not got[2]:
            return False
    return True


def _toml(text: str) -> dict | None:
    if tomllib is None:  # pragma: no cover
        return None
    try:
        return tomllib.loads(text)
    except (ValueError, TypeError):
        return None


def _line_of(text: str, needle: str) -> int:
    """The first line holding `needle`, 1 where none does."""
    for n, line in enumerate(text.splitlines(), 1):
        if needle in line:
            return n
    return 1


def _key_line(text: str, name: str) -> int:
    """The line a TOML or JSON key is written on."""
    rx = re.compile(r"""^\s*["']?""" + re.escape(name) + r"""["']?\s*[=:]""")
    for n, line in enumerate(text.splitlines(), 1):
        if rx.search(line):
            return n
    return _line_of(text, name)


def _pyproject(path: str, text: str) -> list[Dep]:
    data = _toml(text)
    if not isinstance(data, dict):
        return []
    specs: list[str] = []
    project = data.get("project") or {}
    if isinstance(project, dict):
        specs += [
            s for s in project.get("dependencies") or [] if isinstance(s, str)
        ]
        for group in (project.get("optional-dependencies") or {}).values():
            specs += [s for s in group or [] if isinstance(s, str)]
    for group in (data.get("dependency-groups") or {}).values():
        if isinstance(group, list):
            specs += [s for s in group if isinstance(s, str)]
    out = []
    for spec in specs:
        got = _pep508(spec)
        if got:
            name, version, pinned = got
            out.append(
                Dep(name, version, pinned, _line_of(text, spec), "PyPI", path)
            )
    poetry = ((data.get("tool") or {}).get("poetry")) or {}
    tables = [poetry.get("dependencies"), poetry.get("dev-dependencies")]
    tables += [
        (g or {}).get("dependencies")
        for g in (poetry.get("group") or {}).values()
        if isinstance(g, dict)
    ]
    for table in tables:
        for name, want in (table or {}).items():
            if name.lower() == "python":
                continue
            version = want.get("version") if isinstance(want, dict) else want
            if isinstance(want, dict) and "path" in want:
                continue
            spec = str(version or "").strip()
            # Poetry reads a bare version as exact, and `==` the
            # same.
            exact = re.fullmatch(r"(?:==)?\s*(\d[^\s,*^~<>!=]*)", spec)
            out.append(
                Dep(
                    name,
                    exact.group(1) if exact else spec,
                    bool(exact),
                    _key_line(text, name),
                    "PyPI",
                    path,
                )
            )
    return out


def _pipfile(path: str, text: str) -> list[Dep]:
    data = _toml(text)
    if not isinstance(data, dict):
        return []
    out = []
    for section in ("packages", "dev-packages"):
        for name, want in (data.get(section) or {}).items():
            if isinstance(want, dict):
                if "path" in want or "file" in want:
                    continue
                want = want.get("version", "")
            spec = str(want or "").strip()
            exact = re.fullmatch(r"==\s*([^\s,;*]+)", spec)
            out.append(
                Dep(
                    name,
                    exact.group(1) if exact else spec,
                    bool(exact),
                    _key_line(text, name),
                    "PyPI",
                    path,
                )
            )
    return out


def _package_json(path: str, text: str) -> list[Dep]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    out = []
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        table = data.get(section)
        if not isinstance(table, dict):
            continue
        for name, want in table.items():
            if not isinstance(want, str) or not _NPM_NAME.match(name):
                continue
            spec = want.strip()
            if spec.startswith(_NPM_LOCAL):
                continue
            pinned = bool(_SEMVER.match(spec))
            out.append(
                Dep(name, spec, pinned, _key_line(text, name), "npm", path)
            )
    return out


def _cargo(path: str, text: str) -> list[Dep]:
    data = _toml(text)
    if not isinstance(data, dict):
        return []
    tables = []
    for holder in [data, data.get("workspace") or {}] + list(
        (data.get("target") or {}).values()
    ):
        if not isinstance(holder, dict):
            continue
        for key in ("dependencies", "dev-dependencies", "build-dependencies"):
            if isinstance(holder.get(key), dict):
                tables.append(holder[key])
    out = []
    for table in tables:
        for key, want in table.items():
            name, pinned, version = key, False, ""
            if isinstance(want, str):
                version = want.strip()
            elif isinstance(want, dict):
                if "path" in want or want.get("workspace"):
                    continue
                name = str(want.get("package") or key)
                if "git" in want:
                    # A commit is a pin; a branch or a tag
                    # is not.
                    pinned = bool(want.get("rev"))
                version = str(want.get("version") or "").strip()
            else:
                continue
            exact = _EXACT_CARGO.match(version)
            if exact:
                pinned, version = True, exact.group(1)
            out.append(
                Dep(
                    name,
                    version,
                    pinned,
                    _key_line(text, key),
                    "crates.io",
                    path,
                )
            )
    return out


_GO_REQ = re.compile(r"^\s*(?:require\s+)?([^\s()]+)\s+(v[^\s]+)")


def _go_requires(text: str):
    """Each line of a `go.mod` a requirement stands on, with its number and
    `_GO_REQ`'s match, or None where the line is not one it reads."""
    block = False
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("//", 1)[0].strip()
        if block:
            if line.startswith(")"):
                block = False
                continue
            if not line:
                continue
        elif line.startswith("require") and line.rstrip().endswith("("):
            block = True
            continue
        elif not line.startswith("require "):
            continue
        yield n, _GO_REQ.match(line)


def _go_mod(path: str, text: str) -> list[Dep]:
    return [
        Dep(m.group(1), m.group(2), True, n, "Go", path)
        for n, m in _go_requires(text)
        if m
    ]


# -------------------------------------------------------------- lockfiles


def _package_lock(path: str, text: str) -> list[Dep]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    lines: dict[str, int] = {}
    key_rx = re.compile(r'^\s*"([^"]+)"\s*:\s*\{')
    for n, line in enumerate(text.splitlines(), 1):
        m = key_rx.match(line)
        if m:
            lines.setdefault(m.group(1), n)
    out = []
    packages = data.get("packages")
    if isinstance(packages, dict):
        for key, meta in packages.items():
            if not key or not isinstance(meta, dict) or meta.get("link"):
                continue
            version = meta.get("version")
            name = meta.get("name") or key.rsplit("node_modules/", 1)[-1]
            if isinstance(version, str) and _NPM_NAME.match(str(name)):
                out.append(
                    Dep(name, version, True, lines.get(key, 1), "npm", path)
                )
        return out

    def walk(deps: dict) -> None:
        for name, meta in deps.items():
            if not isinstance(meta, dict):
                continue
            version = meta.get("version")
            if isinstance(version, str) and _SEMVER.match(version):
                out.append(
                    Dep(name, version, True, lines.get(name, 1), "npm", path)
                )
            walk(meta.get("dependencies") or {})

    walk(data.get("dependencies") or {})
    return out


def _pipfile_lock(path: str, text: str) -> list[Dep]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    out = []
    for section in ("default", "develop"):
        for name, meta in ((data or {}).get(section) or {}).items():
            version = str((meta or {}).get("version") or "")
            if version.startswith("=="):
                out.append(
                    Dep(
                        name,
                        version[2:],
                        True,
                        _key_line(text, name),
                        "PyPI",
                        path,
                    )
                )
    return out


_TOML_STR = re.compile(r"""^\s*(name|version|source|type)\s*=\s*(.+?)\s*$""")


def _package_blocks(text: str):
    """`[[package]]` records of a TOML lockfile, read line by line so each
    keeps the line its name is on: `(fields, line)`."""
    rec, line_no, sub = None, 1, ""
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if s == "[[package]]":
            if rec is not None:
                yield rec, line_no
            rec, line_no, sub = {}, n, ""
            continue
        if s.startswith("["):
            sub = s
            continue
        if rec is None:
            continue
        m = _TOML_STR.match(s)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if sub == "[package.source]":
            key = "source." + key
        elif sub:
            continue
        if key == "name":
            line_no = n
        rec.setdefault(key, value.strip('"'))
    if rec is not None:
        yield rec, line_no


def _toml_lock(path: str, text: str) -> list[Dep]:
    base = _base(path)
    eco = "crates.io" if base == "Cargo.lock" else "PyPI"
    out = []
    for rec, n in _package_blocks(text):
        name, version = rec.get("name"), rec.get("version")
        if not name or not version:
            continue
        source = rec.get("source", "")
        if base == "Cargo.lock" and not source.startswith("registry+"):
            continue  # a workspace member, or a git checkout
        if base == "uv.lock" and "registry" not in source:
            continue  # the project itself, a path or a git source
        if base == "poetry.lock" and rec.get("source.type"):
            continue  # a directory, a file, a git or a URL source
        out.append(Dep(name, version, True, n, eco, path))
    return out


def _go_sum(path: str, text: str) -> list[Dep]:
    out, seen = [], set()
    for n, line in enumerate(text.splitlines(), 1):
        parts = line.split()
        if len(parts) < 2:
            continue
        name, version = parts[0], parts[1].split("/", 1)[0]
        if (name, version) not in seen:
            seen.add((name, version))
            out.append(Dep(name, version, True, n, "Go", path))
    return out


def _parser(path: str):
    base = _base(path)
    if fnmatch.fnmatchcase(base, "requirements*.txt"):
        return _requirements
    return {
        "pyproject.toml": _pyproject,
        "Pipfile": _pipfile,
        "package.json": _package_json,
        "Cargo.toml": _cargo,
        "go.mod": _go_mod,
        "package-lock.json": _package_lock,
        "Pipfile.lock": _pipfile_lock,
        "poetry.lock": _toml_lock,
        "uv.lock": _toml_lock,
        "Cargo.lock": _toml_lock,
        "go.sum": _go_sum,
    }.get(base)


# What each registry takes as a package's name.
_NAME_OK = {
    "PyPI": re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"),
    "npm": _NPM_NAME,
    "crates.io": re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"),
    "Go": re.compile(r"[A-Za-z0-9][A-Za-z0-9._~+/-]*"),
}
# Longer than this, a requirement is not one anybody wrote by hand.
_VERSION_MAX = 100


def _a_package(d: Dep) -> bool:
    rx = _NAME_OK.get(d.ecosystem)
    return bool(
        rx
        and len(d.name) <= 214
        and rx.fullmatch(d.name)
        and len(d.version) <= _VERSION_MAX
        and _clean(d.version) == d.version.strip()
    )


_JSON_FORMATS = frozenset(
    {"package.json", "package-lock.json", "Pipfile.lock"}
)
_TOML_FORMATS = frozenset({"pyproject.toml", "Pipfile", "Cargo.toml"})
_TOML_LOCKS = frozenset({"poetry.lock", "uv.lock", "Cargo.lock"})


def declared(path: str, text: str) -> list[Dep] | None:
    """Every dependency a manifest or lockfile declares, or None where that
    cannot be told: any other file, and one that does not parse."""
    parse = _parser(path)
    if parse is None:
        return None
    body = str(text or "")
    base = _base(path)
    if base in _JSON_FORMATS:
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
    elif base in _TOML_FORMATS and not isinstance(_toml(body), dict):
        return None
    try:
        found = parse(path, body)
    except (AttributeError, TypeError, ValueError):
        return None
    return [d for d in found if _a_package(d)]


def read_whole(path: str, text: str) -> list[Dep] | None:
    found = declared(path, text)
    if found is None:
        return None
    body = str(text or "")
    base = _base(path)
    if base in _TOML_LOCKS and not _lock_agrees(body):
        return None
    if _refused_lines(path, body):
        return None
    return found


def _lock_agrees(body: str) -> bool:
    """A TOML lockfile parses, and its `[[package]]` tables are the ones
    `_package_blocks` read, name and version alike."""
    data = _toml(body)
    if not isinstance(data, dict):
        return False
    tables = data.get("package", [])
    if not isinstance(tables, list):
        return False
    parsed = {
        (t["name"], t["version"])
        for t in tables
        if isinstance(t, dict)
        and isinstance(t.get("name"), str)
        and isinstance(t.get("version"), str)
    }
    read = {
        (rec["name"], rec["version"])
        for rec, _n in _package_blocks(body)
        if rec.get("name") and rec.get("version")
    }
    return parsed == read


def _refused_lines(path: str, body: str) -> int:
    """How many lines of a line-read manifest its parser did not read as what
    they say; 0 for every other format."""
    parse = _parser(path)
    base = _base(path)
    if parse is _requirements:
        bad = 0
        for _n, line in _logical_lines(body):
            req = _requirement(line)
            if req is not None and not _pep508(req):
                bad += 1
    elif base == "go.mod":
        bad = sum(1 for _n, m in _go_requires(body) if m is None)
    elif base == "go.sum":
        bad = sum(
            1
            for line in body.splitlines()
            if line.strip() and len(line.split()) < 2
        )
    else:
        return 0
    return bad + sum(1 for d in parse(path, body) if not _a_package(d))


def deps_of(path: str, text: str) -> list[Dep]:
    """Every dependency a manifest or lockfile declares; [] for any other file
    and for one that does not parse (`declared` tells the two apart)."""
    return declared(path, text) or []


def _norm(eco: str, name: str) -> str:
    if eco == "PyPI":
        return re.sub(r"[-_.]+", "-", name).lower()
    if eco == "crates.io":
        return name.lower().replace("_", "-")
    if eco == "npm":
        return name.lower()
    return name


def key_of(d: Dep) -> tuple[str, str]:
    """What a finding about `d` is known by, and asked about again: the package
    as its registry names it, and the requirement or version as declared."""
    return _norm(d.ecosystem, d.name), d.version


def added_deps(path: str, before: str, after: str) -> list[Dep]:
    """What `after` declares that `before` did not, or declares with another
    requirement: the dependencies this change added or changed."""
    old = {
        (d.ecosystem, _norm(d.ecosystem, d.name)): d
        for d in deps_of(path, before)
    }
    out = []
    for d in deps_of(path, after):
        was = old.get((d.ecosystem, _norm(d.ecosystem, d.name)))
        if was is None or (was.version, was.pinned) != (d.version, d.pinned):
            out.append(d)
    return out


def _pin_fix(d: Dep) -> str:
    if d.ecosystem == "npm":
        return (
            f'Pin the exact version it was tested with: "{d.name}": "1.2.3".'
        )
    if d.ecosystem == "crates.io":
        return (
            f'Pin the exact version it was tested with: {d.name} = "=1.2.3".'
        )
    return f"Pin the exact version it was tested with: {d.name}==1.2.3."


def unpinned(deps: list[Dep]) -> list[Finding]:
    """A medium finding for each dependency here that names no exact version."""
    now = time.time()
    return [
        Finding(
            id="",
            severity="medium",
            file=d.path,
            line=d.line,
            title=_cap(f"{d.name} added with no pinned version", "title"),
            why=_UNPINNED_WHY,
            fix=_cap(_pin_fix(d), "fix"),
            source="dependency",
            found_at=now,
            package=key_of(d)[0],
            version=key_of(d)[1],
            rule="unpinned",
        )
        for d in deps
        if not d.pinned
    ]


# -------------------------------------------------------- vulnerabilities

_RANK = {"low": 0, "medium": 1, "high": 2}
_LABELS = {
    "critical": "high",
    "high": "high",
    "moderate": "medium",
    "medium": "medium",
    "low": "low",
    "info": "low",
    "negligible": "low",
}

_CVSS3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
}
_PR = {
    "U": {"N": 0.85, "L": 0.62, "H": 0.27},
    "C": {"N": 0.85, "L": 0.68, "H": 0.5},
}


def _roundup(x: float) -> float:
    """CVSS 3.1's Roundup: up to one decimal, in integers so floating point
    cannot round 4.0 to 4.1."""
    n = round(x * 100000)
    return (
        n / 100000.0 if n % 10000 == 0 else (math.floor(n / 10000) + 1) / 10.0
    )


def _cvss3(vector: str) -> float | None:
    """The base score of a CVSS 3.x vector, or None for one it cannot read."""
    parts = dict(p.split(":", 1) for p in vector.split("/")[1:] if ":" in p)
    try:
        scope = parts["S"]
        iss = 1 - math.prod(1 - _CVSS3["C"][parts[k]] for k in ("C", "I", "A"))
        if scope == "U":
            impact = 6.42 * iss
        elif scope == "C":
            impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15
        else:
            return None
        exploit = (
            8.22
            * _CVSS3["AV"][parts["AV"]]
            * _CVSS3["AC"][parts["AC"]]
            * _PR[scope][parts["PR"]]
            * _CVSS3["UI"][parts["UI"]]
        )
    except KeyError:
        return None
    if impact <= 0:
        return 0.0
    total = impact + exploit if scope == "U" else 1.08 * (impact + exploit)
    return _roundup(min(total, 10.0))


def _level(score: float) -> str:
    return "high" if score >= 7 else "medium" if score >= 4 else "low"


def _label(value) -> str:
    """A qualitative word mapped to the three levels, "" for none."""
    return _LABELS.get(str(value or "").strip().lower(), "")


def _severity(record: dict) -> str:
    """The three levels, read off an OSV record in one order, the first that
    says anything deciding."""
    if not isinstance(record, dict):
        return "medium"
    said = _label((record.get("database_specific") or {}).get("severity"))
    if said:
        return said
    for aff in record.get("affected") or []:
        if isinstance(aff, dict):
            eco = aff.get("ecosystem_specific") or {}
            said = _label(eco.get("severity") if isinstance(eco, dict) else "")
            if said:
                return said
    for s in record.get("severity") or []:
        if not isinstance(s, dict) or s.get("type") != "CVSS_V3":
            continue
        vector = str(s.get("score") or "")
        score = _cvss3(vector) if vector.startswith("CVSS:3") else None
        if score is not None:
            return _level(score)
    return "medium"


def _fixed_in(record: dict, d: Dep) -> str:
    """The first version an affected range says is fixed, for this package
    where the record names it and for any otherwise; "" for none."""
    if not isinstance(record, dict):
        return ""
    want = _norm(d.ecosystem, d.name)
    mine, other = [], []
    for aff in record.get("affected") or []:
        if not isinstance(aff, dict):
            continue
        pkg = aff.get("package") or {}
        named = (
            _norm(d.ecosystem, str(pkg.get("name") or ""))
            if isinstance(pkg, dict)
            else ""
        )
        for rng in aff.get("ranges") or []:
            for ev in (
                (rng or {}).get("events") or []
                if isinstance(rng, dict)
                else []
            ):
                v = ev.get("fixed") if isinstance(ev, dict) else None
                if isinstance(v, str) and v.strip():
                    (mine if named == want else other).append(v)
    first = (mine or other or [""])[0]
    return first if len(first) <= _VERSION_MAX else ""


def _skip(tool: str, why: str, path: str = "") -> None:
    trace.event(
        "security_skip",
        gate="vulnerability check",
        tool=tool,
        path=path,
        why=why,
    )


def _vuln(
    d: Dep, vid: str, severity: str, summary: str, fixed: list[str], touched
) -> Finding:
    fix = (
        f"Upgrade {d.name} to {_clean(fixed[0])} or later."
        if fixed and _clean(fixed[0])
        else f"Upgrade {d.name} past the affected versions, or replace it."
    )
    return Finding(
        id="",
        severity=severity,
        file=d.path,
        line=d.line,
        title=_cap(
            f"{d.name} {d.version} has a known vulnerability ({vid})", "title"
        ),
        why=_cap(
            summary or "An advisory lists this version as affected.", "why"
        ),
        fix=_cap(fix, "fix"),
        source="vuln",
        found_at=time.time(),
        wakes=_loose(d.name) in touched,
        package=key_of(d)[0],
        version=key_of(d)[1],
        advisory=vid,
        rule="vuln",
    )


def _loose(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name).lower())


def _left(ends: float) -> float:
    return ends - time.monotonic()


# The stop of the check running on this thread (`vulns(should_stop=)`), asked
# at the two places it can wait
_STOP = threading.local()


def _stopped(tool: str, path: str = "") -> bool:
    f = getattr(_STOP, "fn", None)
    if f is not None and f():
        _skip(tool, "stopped", path)
        return True
    return False


def _run_tool(
    run, argv: list[str], cwd: Path, path: str, ends: float
) -> dict | None:
    """A tool's JSON answer, or None with the trace saying which."""
    if _stopped(argv[0], path):
        return None
    wait = min(float(AUDIT_TIMEOUT), _left(ends))
    if wait <= 0:
        _skip(argv[0], f"out of time: the check's {WALL}s were spent", path)
        return None
    try:
        done = run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=wait,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        _skip(argv[0], "not installed", path)
        return None
    except subprocess.TimeoutExpired:
        _skip(argv[0], f"no answer in {wait:g}s", path)
        return None
    except OSError as e:
        _skip(argv[0], f"could not start: {e.strerror or e}", path)
        return None
    except ValueError as e:
        _skip(argv[0], f"an answer that could not be read: {e}", path)
        return None
    try:
        out = json.loads(done.stdout or "")
    except ValueError:
        _skip(argv[0], f"exit {done.returncode}, no JSON on stdout", path)
        return None
    return out


def _pip_audit(
    root: Path, path: str, deps: list[Dep], run, touched, ends: float
) -> list[Finding] | None:
    report = _run_tool(
        run,
        [
            "pip-audit",
            "-r",
            str((root / path).resolve()),
            "--no-deps",
            "--disable-pip",
            "-f",
            "json",
        ],
        root,
        path,
        ends,
    )
    rows = report.get("dependencies") if isinstance(report, dict) else report
    if not isinstance(rows, list):
        if report is not None:
            _skip("pip-audit", "an answer with no dependencies in it", path)
        return None
    by = {_norm("PyPI", d.name): d for d in deps}
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        d = by.get(_norm("PyPI", str(row.get("name") or "")))
        for v in row.get("vulns") or []:
            if d is None or not isinstance(v, dict):
                continue
            fixed = [str(x) for x in v.get("fix_versions") or []]
            out.append(
                _vuln(
                    d,
                    str(v.get("id") or "?"),
                    "medium",
                    str(v.get("description") or ""),
                    fixed,
                    touched,
                )
            )
    return out


def _npm_audit(
    root: Path, folder: str, deps: list[Dep], run, touched, ends: float
) -> list[Finding] | None:
    report = _run_tool(
        run,
        ["npm", "audit", "--json", "--package-lock-only"],
        root / folder,
        str(PurePosixPath(folder) / "package-lock.json"),
        ends,
    )
    if not isinstance(report, dict) or "error" in report:
        if report is not None:
            _skip("npm", "an error in place of a report", folder)
        return None
    # The declaring file first, so a finding names package.json where it
    # can and the lockfile only for what nothing declares directly.
    by: dict[str, Dep] = {}
    for d in sorted(deps, key=lambda d: is_lockfile(d.path)):
        by.setdefault(d.name.lower(), d)
    out = []
    vulns = report.get("vulnerabilities")
    if isinstance(vulns, dict):
        for name, meta in vulns.items():
            d = by.get(str(name).lower())
            if d is None or not isinstance(meta, dict):
                continue
            advisories = [
                v for v in meta.get("via") or [] if isinstance(v, dict)
            ]
            if not advisories:
                continue  # vulnerable only through a dependency, listed there
            fix = meta.get("fixAvailable")
            fixed = (
                [str(fix["version"])]
                if isinstance(fix, dict) and fix.get("version")
                else []
            )
            for v in advisories:
                url = str(v.get("url") or "")
                vid = (
                    url.rstrip("/").rsplit("/", 1)[-1]
                    if url
                    else str(v.get("source") or "?")
                )
                sev = _LABELS.get(
                    str(
                        v.get("severity") or meta.get("severity") or ""
                    ).lower(),
                    "medium",
                )
                out.append(
                    _vuln(
                        d, vid, sev, str(v.get("title") or ""), fixed, touched
                    )
                )
        return out
    for adv in (report.get("advisories") or {}).values():
        if not isinstance(adv, dict):
            continue
        d = by.get(str(adv.get("module_name") or "").lower())
        if d is None:
            continue
        url = str(adv.get("url") or "")
        vid = (
            url.rstrip("/").rsplit("/", 1)[-1]
            if url
            else str(adv.get("id") or "?")
        )
        sev = _LABELS.get(str(adv.get("severity") or "").lower(), "medium")
        patched = str(adv.get("patched_versions") or "")
        out.append(
            _vuln(
                d,
                vid,
                sev,
                str(adv.get("title") or ""),
                [patched] if patched else [],
                touched,
            )
        )
    return out


def _osv_version(d: Dep) -> str:
    # OSV's Go records write versions without the module system's `v`.
    return (
        d.version[1:]
        if d.ecosystem == "Go" and d.version.startswith("v")
        else d.version
    )


def _ask(call, url: str, body: dict | None, ends: float):
    """A post of `body`, or a get where it is None, inside what is left of the
    check's wall: the answer, or None with the trace saying why."""
    if _stopped("osv"):
        return None
    wait = min(float(fetching.DEADLINE_S), _left(ends))
    if wait <= 0:
        _skip("osv", f"out of time: the check's {WALL}s were spent")
        return None
    try:
        if body is None:
            return call(url, timeout=wait)
        return call(url, body, timeout=wait)
    except OSError as e:
        _skip("osv", fetching.explain(e))
        return None


def _query(d: Dep) -> dict:
    return {
        "package": {"ecosystem": d.ecosystem, "name": d.name},
        "version": _osv_version(d),
    }


def _flagged(
    deps: list[Dep], post, ends: float
) -> tuple[list[list[str]] | None, bool]:
    """A query whose answer carries `next_page_token` is sent again with it,
    alone."""
    ids: list[list[str]] = [[] for _ in deps]
    todo = [(i, _query(d)) for i, d in enumerate(deps)]
    for page in range(PAGE_CAP):
        nxt: list[tuple[int, dict]] = []
        for at in range(0, len(todo), OSV_CHUNK):
            chunk = todo[at : at + OSV_CHUNK]
            answer = _ask(
                post, OSV_BATCH, {"queries": [q for _, q in chunk]}, ends
            )
            results = (
                answer.get("results") if isinstance(answer, dict) else None
            )
            if not isinstance(results, list) or len(results) != len(chunk):
                if answer is not None:
                    _skip("osv", "an answer that does not match the batch")
                if page == 0:
                    return None, False
                return ids, False
            for (i, _q), result in zip(chunk, results, strict=True):
                result = result if isinstance(result, dict) else {}
                for v in result.get("vulns") or []:
                    vid = v.get("id") if isinstance(v, dict) else None
                    # Only what an advisory id looks like
                    # is one: it is the next request's
                    # address, and the finding's title.
                    if (
                        isinstance(vid, str)
                        and _VULN_ID.fullmatch(vid)
                        and vid not in ids[i]
                    ):
                        ids[i].append(vid)
                token = result.get("next_page_token")
                if isinstance(token, str) and token:
                    nxt.append((i, {**_query(deps[i]), "page_token": token}))
        if not nxt:
            return ids, True
        todo = nxt
    _skip("osv", f"more than {PAGE_CAP} pages of advisories; the rest unread")
    return ids, False


def _osv(
    deps: list[Dep], post, get, touched, ends: float
) -> tuple[list[Finding], bool]:
    """The findings, and whether the check finished: every page read, every
    advisory looked up."""
    flagged, complete = _flagged(deps, post, ends)
    if flagged is None:
        return [], False
    order: list[str] = []
    for ids in flagged:
        order += [v for v in ids if v not in order]
    asked = order[:LOOKUP_CAP]
    left = len(order) - len(asked)
    if left > 0:
        complete = False
        _skip(
            "osv",
            f"{left} advisories past the first {LOOKUP_CAP} were listed by "
            "their ids alone, at medium",
        )
    records: dict[str, dict] = {}
    for vid in asked:
        got = _ask(get, OSV_VULN + vid, None, ends)
        if got is None:
            # One failed lookup ends the lookups: every other would
            # wait out the same network, and the ids are enough to
            # list each.
            complete = False
            break
        if isinstance(got, dict):
            records[vid] = got
    out = []
    for d, ids in zip(deps, flagged, strict=True):
        for vid in ids:
            rec = records.get(vid, {})
            fixed = _fixed_in(rec, d)
            out.append(
                _vuln(
                    d,
                    vid,
                    _severity(rec),
                    str(rec.get("summary") or ""),
                    [fixed] if fixed else [],
                    touched,
                )
            )
    return out, complete


def _inside(root: Path, path: str) -> bool:
    p = PurePosixPath(str(path).replace("\\", "/"))
    return not p.is_absolute() and ".." not in p.parts


@dataclass
class VulnReport:
    """What one run of `vulns` can vouch for, which a list of findings does not
    say and settling needs."""

    done: set[str] = field(default_factory=set)
    asked: dict[str, set[str]] = field(default_factory=dict)
    held: set[tuple[str, str, str]] = field(default_factory=set)


def vulns(
    root: Path,
    manifests: dict[str, str],
    touched: set[str],
    run=None,
    post=None,
    get=None,
    should_stop=None,
    report: VulnReport | None = None,
) -> list[Finding]:
    """Known vulnerabilities in every pinned dependency of the manifests and
    lockfiles in `manifests` (repo-relative path to its text now)."""
    was = getattr(_STOP, "fn", None)
    _STOP.fn = should_stop
    rep = report if report is not None else VulnReport()
    try:
        return _vulns(root, manifests, touched, run, post, get, rep)
    finally:
        _STOP.fn = was


def _vulns(root, manifests, touched, run, post, get, rep) -> list[Finding]:
    run = run or subprocess.run
    post = post or fetching.post_json
    get = get or fetching.get_json
    ends = time.monotonic() + WALL
    root = Path(root)
    touched = {_loose(t) for t in touched}
    files = {
        p: t for p, t in manifests.items() if _inside(root, p) and _parser(p)
    }
    deps = {
        p: [d for d in deps_of(p, t) if d.pinned and d.version]
        for p, t in files.items()
    }
    out: list[Finding] = []
    covered: set[str] = set()
    for path, text in files.items():
        if not fnmatch.fnmatchcase(_base(path), "requirements*.txt"):
            continue
        if not deps[path] or not fully_pinned(text):
            continue
        try:
            disk = (root / path).read_text(errors="replace")
        except OSError:
            continue
        if not fully_pinned(disk):
            continue
        got = _pip_audit(root, path, deps[path], run, touched, ends)
        if got is not None:
            out += got
            covered.add(path)
            rep.done.add(path)
            rep.asked[path] = {key_of(d)[0] for d in deps[path]}
            rep.held |= {(path, f.package, f.advisory) for f in got}
    folders = sorted(
        {
            str(PurePosixPath(p).parent)
            for p in files
            if _base(p) in ("package.json", "package-lock.json")
        }
    )
    for folder in folders:
        lock = root / folder / "package-lock.json"
        if not lock.is_file():
            continue
        mine = [
            p
            for p in files
            if str(PurePosixPath(p).parent) == folder
            and _base(p) in ("package.json", "package-lock.json")
        ]
        lock_rel = str(PurePosixPath(folder) / "package-lock.json")
        held = deps.get(lock_rel) or [
            d
            for d in deps_of(lock_rel, lock.read_text(errors="replace"))
            if d.version
        ]
        got = _npm_audit(
            root,
            folder,
            [d for p in mine for d in deps[p]] + held,
            run,
            touched,
            ends,
        )
        if got is not None:
            out += got
            covered.update(mine)
            # npm reads the lockfile, which resolves every
            # requirement of the folder, ranges included, and
            # answers by package name.
            for p in mine:
                rep.done.add(p)
                rep.asked[p] = {key_of(d)[0] for d in deps_of(p, files[p])}
                rep.held |= {(p, f.package, f.advisory) for f in got}
    rest: dict[tuple[str, str, str], Dep] = {}
    holders: dict[tuple[str, str, str], set[str]] = {}
    order = sorted(files, key=lambda p: (is_lockfile(p), p))
    left = [p for p in order if p not in covered]
    for path in left:
        rep.asked[path] = {key_of(d)[0] for d in deps[path]}
        for d in deps[path]:
            k = (d.ecosystem, _norm(d.ecosystem, d.name), _osv_version(d))
            rest.setdefault(k, d)
            holders.setdefault(k, set()).add(path)
    complete = True
    if rest:
        found, complete = _osv(list(rest.values()), post, get, touched, ends)
        out += found
        by = {key_of(d): holders[k] for k, d in rest.items()}
        for f in found:
            for p in by.get((f.package, f.version), {f.file}):
                rep.held.add((p, f.package, f.advisory))
    if complete:
        rep.done.update(left)
    seen, unique = set(), []
    for f in out:
        key = (f.file, f.title)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique
