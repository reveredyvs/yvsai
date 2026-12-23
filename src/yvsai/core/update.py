"""A newer yvsagent on npm, found and installed by the program itself."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths

REGISTRY = "https://registry.npmjs.org/-/package/yvsagent/dist-tags"
PACKAGE = "yvsagent"
PLATFORM = "yvsai-linux-x64"
EVERY = 600
DAY = 86_400  # how long a failed install waits before the timer tries it
INSTALL_WALL = 900  # a 100 MB package on a slow line
_RELEASE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Outcome:
    kind: str
    version: str = ""
    command: str = ""


NONE = Outcome("none")


def newer(latest, have: str) -> bool:
    a = _RELEASE.fullmatch(str(latest or ""))
    b = _RELEASE.fullmatch(str(have or ""))
    if not a or not b:
        return False
    return tuple(map(int, a.groups())) > tuple(map(int, b.groups()))


def due(state: dict, now: float) -> bool:
    try:
        last = float(state.get("checked_at", 0))
    except (TypeError, ValueError):
        return True
    return now - last >= EVERY


def row(out: Outcome, have: str) -> str:
    """The words for an outcome that says something, on the rail row, the toast
    and the shell door alike."""
    if out.kind == "installed":
        return f"{have} → {out.version} installed · restart to use it"
    if out.kind == "current":
        if out.version and newer(have, out.version):
            return f"{have} · npm's newest is {out.version}"
        return f"{have} is the newest"
    if out.kind == "unreachable":
        return "npm's registry did not answer · try again in a while"
    if out.kind == "busy":
        return f"another yvsai is installing {out.version} now"
    if out.kind == "failed":
        log = str(paths.logs_dir() / "update.log")
        log = log.replace(str(Path.home()), "~", 1)
        return f"installing {out.version} failed · {out.command} · see {log}"
    if out.kind == "not-npm":
        # The conclusion first: a rail row is cut at its tail.
        return "not npm's install, so it never updates itself"
    return f"{out.version} is out · {out.command}"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state))
        tmp.replace(path)
    except OSError:
        pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _take(lock: Path) -> bool:
    """The install lock: an O_EXCL create holding our pid; one left by a
    process that is gone is taken over."""
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                pid = int(lock.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _alive(pid):
                return False
            try:
                lock.unlink()
            except OSError:
                return False
            continue
        except OSError:
            return False
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


def installed_here(exe: Path, root: Path) -> bool:
    """Whether `exe` sits inside npm's global install of this package."""
    try:
        me = Path(exe).resolve()
        homes = [(Path(root) / n).resolve() for n in (PACKAGE, PLATFORM)]
    except OSError:
        return False
    return any(me.is_relative_to(h) for h in homes)


def npm_root() -> Path | None:
    npm = shutil.which("npm")
    if not npm:
        return None
    try:
        p = subprocess.run(
            [npm, "root", "-g"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    root = Path(p.stdout.strip()) if p.returncode == 0 else None
    return root if root and root.is_dir() else None


_ROOT: list = []


def root_once() -> Path | None:
    """`npm root -g`, asked once a process: it is a node start, and a terminal
    asks every ten minutes."""
    if not _ROOT:
        _ROOT.append(npm_root())
    return _ROOT[0]


def npms_own(exe=None) -> bool:
    """Whether this copy is npm's global install, so a terminal knows once
    whether there is anything for its timer to do."""
    root = root_once()
    return root is not None and installed_here(
        Path(exe or paths.self_executable()), root
    )


def npm_install(version: str, show: bool = False) -> bool:
    """`npm install -g` the exact version."""
    npm = shutil.which("npm")
    if not npm:
        return False
    try:
        paths.logs_dir().mkdir(parents=True, exist_ok=True)
        with open(paths.logs_dir() / "update.log", "a") as log:
            log.write(f"\n== {time.strftime('%F %T')} {PACKAGE}@{version}\n")
            log.flush()
            p = subprocess.run(
                [npm, "install", "-g", f"{PACKAGE}@{version}"],
                stdin=subprocess.DEVNULL,
                stdout=None if show else log,
                stderr=None if show else subprocess.STDOUT,
                timeout=INSTALL_WALL,
            )
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0


def _registry():
    from yvsai.core import fetching

    return fetching.get_json(REGISTRY, timeout=20)


def run(
    mode: str,
    have: str,
    *,
    force=False,
    fetch=None,
    npm_root=None,
    exe=None,
    npm_install=npm_install,
    now=None,
    state_path=None,
    lock_path=None,
) -> Outcome:
    """One tick's check, and the install `auto` asks for."""
    if mode not in ("auto", "notify") and not force:
        return NONE
    if mode not in ("auto", "notify"):
        mode = "auto"
    now = time.time() if now is None else now
    state_path = state_path or paths.update_file()
    lock_path = lock_path or paths.update_lock_file()
    state = _load(state_path)
    if not force and not due(state, now):
        # Another terminal holds the window and may have installed in
        # it; this one hears of it here, asking nobody.
        done = state.get("installed")
        if newer(done, have):
            return Outcome("installed", str(done))
        return NONE
    root = (npm_root or root_once)()
    exe = Path(exe or paths.self_executable())
    if root is None or not installed_here(exe, root):
        return Outcome("not-npm") if force else NONE
    state["checked_at"] = now
    _save(state_path, state)
    try:
        tags = (fetch or _registry)()
    except Exception:  # noqa: BLE001
        return Outcome("unreachable") if force else NONE
    latest = tags.get("latest") if isinstance(tags, dict) else None
    if not newer(latest, have):
        if not force:
            return NONE
        ok = _RELEASE.fullmatch(str(latest or ""))
        return Outcome("current", str(latest) if ok else "")
    latest = str(latest)
    if not force and state.get("installed") == latest:
        return Outcome("installed", latest)
    writable = os.access(root, os.W_OK)
    plain = f"npm i -g {PACKAGE}"
    if mode == "notify":
        return Outcome(
            "available", latest, plain if writable else f"sudo {plain}"
        )
    if not writable:
        return Outcome("available", latest, f"sudo {plain}")
    failed = state.get("failed")
    if (
        not force
        and isinstance(failed, dict)
        and failed.get("version") == latest
        and _since(failed.get("at"), now) < DAY
    ):
        return Outcome("available", latest, plain)
    if not _take(lock_path):
        return Outcome("busy", latest) if force else NONE
    try:
        ok = npm_install(latest)
    finally:
        try:
            lock_path.unlink()
        except OSError:
            pass
    if not ok:
        state["failed"] = {"version": latest, "at": now}
        _save(state_path, state)
        return Outcome("failed" if force else "available", latest, plain)
    state.pop("failed", None)
    state.update(installed=latest, said=False)
    _save(state_path, state)
    return Outcome("installed", latest)


def _since(at, now: float) -> float:
    try:
        return now - float(at)
    except (TypeError, ValueError):
        return DAY


USAGE = "usage: yvsai update [--check]"


def main(argv, out=None, err=None, *, env=None, have=None, **doors) -> int:
    """`yvsai update [--check]`: no boot, the answer on the shell."""
    import sys

    out = out or sys.stdout
    err = err or sys.stderr
    env = os.environ if env is None else env
    if have is None:
        from yvsai import __version__ as have
    words = list(argv or [])
    if any(w in ("-h", "--help") for w in words):
        print(USAGE, file=out)
        return 0
    unknown = [w for w in words if w != "--check"]
    if unknown:
        print(f"yvsai update: no option {unknown[0]!r}\n{USAGE}", file=err)
        return 2
    if env.get("YVSAI_SESSION"):
        # The model's shell carries it; so does a user's `!` line,
        # whose terminal has `/update`.
        print(
            "yvsai update: this runs inside yvsai; type /update there",
            file=err,
        )
        return 2
    check = "--check" in words
    install = doors.pop("npm_install", npm_install)

    def shown(version: str) -> bool:
        print(f"installing {version} with npm…", file=out, flush=True)
        return install(version, show=True)

    got = run(
        "notify" if check else "auto",
        have,
        force=True,
        npm_install=shown,
        **doors,
    )
    said = row(got, have)
    if got.kind == "installed":
        print(
            f"{have} → {got.version} installed · a yvsai already open "
            f"keeps {have} until it restarts",
            file=out,
        )
        return 0
    if got.kind == "current" or (check and got.kind == "available"):
        print(said, file=out)
        return 0
    if got.kind == "not-npm":
        said += f" (it runs from {paths.self_executable()})"
    print(f"yvsai update: {said}", file=err)
    return 1


def after_restart(state_path, have: str) -> str | None:
    state_path = Path(state_path or paths.update_file())
    state = _load(state_path)
    if state.get("installed") != have or state.get("said"):
        return None
    state["said"] = True
    _save(state_path, state)
    return f"now {have}"
