"""A plugin's node dependencies, installed into its data folder."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

# A package.json past this is not read: real ones are a few kilobytes.
PACKAGE_MAX = 1024 * 1024
# The keys of package.json npm reads to install dependencies, and the only ones
# copied.
_KEEP = (
    "dependencies",
    "optionalDependencies",
    "peerDependencies",
    "overrides",
)
_LOCKS = ("package-lock.json", "npm-shrinkwrap.json")
# How long `npm install` may take: a native module building is minutes.
TIMEOUT = 600.0
_STATE = ".yvsai-node.json"


def _read(p: Path) -> dict | None:
    try:
        st = p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > PACKAGE_MAX:
            return None
        data = json.loads(p.read_bytes().decode("utf-8", "replace"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def package(root) -> dict | None:
    """The plugin's own package.json at its root, or None where it is not
    there, not a regular file, too large or not an object."""
    return _read(Path(root) / "package.json")


def _deps(pkg: dict) -> set[str]:
    out: set[str] = set()
    for key in ("dependencies", "optionalDependencies"):
        if isinstance(pkg.get(key), dict):
            out |= {str(k) for k in pkg[key]}
    return out


def wants(root) -> bool:
    """Whether the plugin at `root` declares dependencies to install."""
    pkg = package(root)
    return bool(pkg and _deps(pkg))


def _lock_count(root: Path) -> int:
    for name in _LOCKS:
        lock = _read(root / name)
        pk = lock.get("packages") if lock else None
        if isinstance(pk, dict):
            return sum(1 for k in pk if k)
    return 0


def line(root) -> str:
    """The card's sentence, or "": what `npm install` will install, by count."""
    pkg = package(root)
    if not pkg or not _deps(pkg):
        return ""
    n = len(_deps(pkg))
    locked = _lock_count(Path(root))
    what = (
        f"{locked} package{'' if locked == 1 else 's'}, from its lockfile"
        if locked
        else f"{n} dependenc{'y and what it depends' if n == 1 else 'ies and what they depend'} on"
    )
    return (
        f"runs npm install with install scripts, into its data folder: {what}"
    )


def _wanted(root: Path) -> tuple[dict, dict[str, bytes]] | None:
    """(the package.json to write, the lockfile bytes by name), or None."""
    pkg = package(root)
    if not pkg or not _deps(pkg):
        return None
    out = {"name": "yvsai-plugin-dependencies", "private": True}
    out.update({k: pkg[k] for k in _KEEP if isinstance(pkg.get(k), dict)})
    locks = {}
    for name in _LOCKS:
        p = root / name
        if _read(p) is not None:
            locks[name] = p.read_bytes()
    return out, locks


def _hash(pkg: dict, locks: dict[str, bytes]) -> str:
    h = hashlib.sha256(json.dumps(pkg, sort_keys=True).encode())
    for name in sorted(locks):
        h.update(name.encode() + b"\0" + locks[name])
    return h.hexdigest()


def _where(inst) -> Path:
    from yvsai.store.plugins import store

    return store.data_dir(inst) / "node"


def state(inst) -> dict:
    """What the last install of `inst`'s dependencies left: `{"for", "ok",
    "said"}`, or {} where none ran."""
    try:
        data = json.loads((_where(inst).parent / _STATE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(inst, digest: str, ok: bool, said: str) -> None:
    p = _where(inst).parent / _STATE
    tmp = p.with_name(p.name + f".{os.getpid()}")
    tmp.write_text(json.dumps({"for": digest, "ok": ok, "said": said}))
    os.replace(tmp, p)


def node_path(inst) -> str:
    """`node_modules` where an install of `inst`'s dependencies worked, else
    ""."""
    if not state(inst).get("ok"):
        return ""
    nm = _where(inst) / "node_modules"
    return str(nm) if nm.is_dir() and not nm.is_symlink() else ""


def mark(inst) -> str:
    """The word `/plugin` adds to a plugin's row, or ""."""
    st = state(inst)
    return "npm install failed" if st and not st.get("ok") else ""


class Said(str):
    """The sentence `install` returns, which is what the state file keeps and
    `/plugin`'s page reads, with what a row needs beside it: whether it worked,
    why not, and the log's path."""

    ok: bool = True
    why: str = ""
    log: str = ""
    name: str = ""


def _said(text: str, inst, ok: bool, why: str = "", log="") -> Said:
    s = Said(text)
    s.ok, s.why, s.log, s.name = ok, why, str(log or ""), inst.name
    return s


def failed(line) -> bool:
    if isinstance(line, Said):
        return not line.ok
    return "could not run" in str(line)


def row(line) -> tuple[str, str, list[str]]:
    """(text, tail, fold) of a failure's row: `npm install failed · /plugin
    update caveman tries again exit 1`, the sentence with the log's path behind
    it."""
    if isinstance(line, Said) and line.name:
        text = f"npm install failed · /plugin update {line.name} tries again"
        fold = [str(line)]
        if line.log:
            fold.append(f"log: {line.log}")
        return text, line.why, fold
    return str(line), "", [str(line)]


def install(inst, plan) -> str:
    """Run `npm install` for `inst` where its package.json asks and has not
    been installed already; the sentence to say, or "" when nothing ran."""
    root = Path(inst.path)
    got = _wanted(root)
    if got is None:
        return ""
    pkg, locks = got
    digest = _hash(pkg, locks)
    if state(inst).get("for") == digest and state(inst).get("ok"):
        return ""
    npm = shutil.which("npm")
    if not npm:
        said = (
            f"{inst.name}'s dependencies were not installed: npm is not on "
            f"this machine. It stays installed; what needs them will not "
            f"work until node and npm are, and /plugin update {inst.name} "
            f"tries again"
        )
        _save(inst, digest, False, said)
        return _said(said, inst, False, "npm is not on this machine")
    where = _where(inst)
    try:
        where.mkdir(parents=True, exist_ok=True)
        (where / "package.json").write_text(json.dumps(pkg, indent=2))
        for name in _LOCKS:
            p = where / name
            if name in locks:
                p.write_bytes(locks[name])
            elif p.exists() and not p.is_symlink():
                p.unlink()
        ok, why = _run(inst, plan, npm, where)
    except OSError as e:
        ok, why = False, str(e.strerror or e)
    if ok:
        said = (
            f"npm install put {inst.name}'s node dependencies in its data "
            f"folder"
        )
    else:
        said = (
            f"npm install failed for {inst.name} ({why}); it stays "
            f"installed and marked, and the log is "
            f"{where.parent / 'npm-install.log'}"
        )
    _save(inst, digest, ok, said)
    log = "" if ok else where.parent / "npm-install.log"
    return _said(said, inst, ok, why, log)


def _install_root(real: str) -> str:
    """The Node install a resolved program sits in: the folder above its `bin`,
    where npm's own `lib/node_modules/npm` lives beside it."""
    up = os.path.dirname(real)
    return os.path.dirname(up) if os.path.basename(up) == "bin" else up


def _outside_reads(paths: list[str]) -> tuple[str, ...]:
    """The install folders of `paths` the fence does not read already, never
    `/` or the home folder itself: binding either would show the plugin
    everything the fence exists to keep from it."""
    from yvsai.core import sandbox

    try:
        readable = [*sandbox.read_roots(), *sandbox.self_paths()]
    except Exception:  # noqa: BLE001
        readable = []
    home = os.path.realpath(os.path.expanduser("~"))
    out: list[str] = []
    for p in paths:
        if not p:
            continue
        root = _install_root(p)
        if root in ("/", home) or root in out:
            continue
        if any(
            root == r or root.startswith(r.rstrip("/") + "/")
            for r in [*map(str, readable), *out]
        ):
            continue
        out.append(root)
    return tuple(out)


def _run(inst, plan, npm: str, where: Path) -> tuple[bool, str]:
    """`npm install` in the plugin's fence."""
    from yvsai.store.plugins import fence

    npm_real = os.path.realpath(npm)
    node = shutil.which("node")
    node_real = os.path.realpath(node) if node else ""
    argv = [npm_real, "install", "--no-audit", "--no-fund", "--omit=dev"]
    extra = {
        "npm_config_cache": str(where / ".npm-cache"),
        "npm_config_update_notifier": "false",
        "npm_config_fund": "false",
        "npm_config_audit": "false",
    }
    if node_real:
        extra["PATH"] = os.pathsep.join(
            [os.path.dirname(node_real), os.environ.get("PATH", "")]
        )
    reads = _outside_reads([node_real, npm_real])
    argv, env = fence.launch(argv, inst, plan, str(where), extra, reads=reads)
    log = where.parent / "npm-install.log"
    try:
        with open(log, "wb") as out:
            done = subprocess.run(
                argv,
                cwd=str(where),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=TIMEOUT,
            )
    except subprocess.TimeoutExpired:
        return False, f"it ran past {int(TIMEOUT)} seconds"
    except OSError as e:
        return False, str(e.strerror or e)
    if done.returncode != 0:
        return False, f"exit {done.returncode}"
    return True, ""
