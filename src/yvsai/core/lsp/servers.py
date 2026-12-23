"""A plugin's language servers: which one takes a file, started when."""

from __future__ import annotations

import atexit
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from yvsai.core.lsp import client as lc

# How long the diagnostics of an edit are waited for: a server that is still
# thinking after this is not holding the turn.
DIAGNOSTICS_WAIT = 2.0
MAX_RESTARTS = 3
# Diagnostics shown in a note, and a message's width there.
SHOWN = 20
MESSAGE_CHARS = 300

# What marks a folder as a project's root, for the walk up from a file. A
# language's own build or package file. `.git` only when none of these is
# found.
MARKERS = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "package.json",
    "tsconfig.json",
    "jsconfig.json",
    "deno.json",
    "go.mod",
    "Cargo.toml",
    "composer.json",
    "Gemfile",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
)
# The environment folders a root's own `.venv` may be called.
VENVS = (".venv", "venv")
# A finding that says an import or module could not be found, in the words the
# common servers use (pyright, pylsp, tsserver, gopls, rust-analyzer).
_UNRESOLVED = re.compile(
    r"(?i)(import .{0,80}could not be (resolved|found)"
    r"|cannot find module|no module named|unresolved import"
    r"|could not import|cannot find package|unresolved module"
    r"|could not resolve)"
)
_PLAIN = re.compile(r"[\w./~+@-]+")


@dataclass
class Conf:
    """One language server as one enabled plugin declares it."""

    pid: str  # the plugin's id, `name@market`
    plugin: str  # the plugin's name
    key: str  # the server's name in its config
    spec: dict
    inst: object = None
    plan: object = None

    @property
    def exts(self) -> dict[str, str]:
        return dict(self.spec.get("extensionToLanguage") or {})

    def ms(self, key: str, default: float) -> float:
        v = self.spec.get(key)
        return v / 1000.0 if isinstance(v, int) and v > 0 else default


@dataclass
class _Entry:
    conf: Conf
    client: lc.Client | None = None
    restarts: int = 0
    why: str = ""  # why it is not running, in this program's words
    gave_up: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class Diagnosis:
    """What a server said about a file after an edit."""

    server: str
    errors: int
    warnings: int
    note: str  # "" when there is nothing to say
    shown: list[str] = field(default_factory=list)


_entries: dict[tuple[str, str, str], _Entry] = {}
# Roots the model pointed (`point`): a folder to the environment it named, ""
# for none named.
_pointed: dict[str, str] = {}
_lock = threading.Lock()
_starting: set = set()
_exit_registered = False


def _active():
    """(record, plan) per plugin on here, in install order: what a plugin ADDS,
    so nothing while a terminal still holds the plugin check."""
    try:
        from yvsai import paths
        from yvsai.store.plugins import loaders

        return loaders._adding(paths.current_scope())
    except Exception:  # noqa: BLE001
        return []


def _plugin(pid: str):
    for inst, plan in _active():
        if inst.id == pid:
            return inst, plan
    return None, None


def configs() -> dict[str, Conf]:
    """Each extension a server takes here, to the server that takes it."""
    out: dict[str, Conf] = {}
    try:
        from yvsai.store.plugins import loaders
    except Exception:  # noqa: BLE001
        loaders = None
    for inst, plan in _active():
        for key, spec in (getattr(plan, "lsp", None) or {}).items():
            if not isinstance(spec, dict):
                continue
            conf = Conf(inst.id, inst.name, str(key), spec, inst, plan)
            for ext in conf.exts:
                held = out.get(ext)
                if held is None:
                    out[ext] = conf
                    continue
                if loaders is not None and (held.pid, held.key) != (
                    conf.pid,
                    conf.key,
                ):
                    loaders.note_lost(
                        f"lsp:{ext}:{conf.pid}:{conf.key}",
                        f"language server {conf.key} of plugin {conf.pid} "
                        f"does not take {ext} files here: {held.key} of "
                        f"{held.pid} was declared first",
                    )
    return out


def configured() -> bool:
    return bool(configs())


def for_path(path: str) -> Conf | None:
    ext = Path(str(path)).suffix
    return configs().get(ext) if ext else None


def running() -> list[str]:
    with _lock:
        return sorted(
            e.conf.key
            for e in _entries.values()
            if e.client and e.client.alive()
        )


def pids() -> list[int]:
    with _lock:
        return [
            e.client.pid
            for e in _entries.values()
            if e.client and e.client.alive()
        ]


class Unavailable(Exception):
    """No server can answer for this file, and why, in plain words."""


def _entry(conf: Conf, root: Path) -> _Entry:
    with _lock:
        k = (conf.pid, conf.key, str(root))
        e = _entries.get(k)
        if e is None or e.conf.spec != conf.spec:
            if e is not None and e.client is not None:
                e.client.stop()
            e = _Entry(conf)
            _entries[k] = e
        return e


def _session() -> Path:
    return Path(os.getcwd()).resolve()


def _inside(p: Path, base: Path) -> bool:
    try:
        p.relative_to(base)
        return True
    except ValueError:
        return False


def project_root(path: str) -> Path:
    """The folder a server for `path` starts at: one the model pointed that
    holds it, else the nearest above it holding a project file, else the
    nearest `.git`, else the session's folder."""
    base = _session()
    try:
        here = Path(path).expanduser().resolve().parent
    except (OSError, RuntimeError):
        return base
    if not _inside(here, base):
        return base
    pointed = [Path(r) for r in _pointed if _inside(here, Path(r))]
    if pointed:
        return max(pointed, key=lambda r: len(r.parts))
    git = None
    for d in (here, *here.parents):
        if any((d / m).exists() for m in MARKERS):
            return d
        if git is None and (d / ".git").exists():
            git = d
        if d == base:
            break
    return git or base


def _venv_at(root: Path) -> Path | None:
    for name in VENVS:
        v = root / name
        if (v / "pyvenv.cfg").is_file() and (v / "bin").is_dir():
            return v
    return None


def project_venv(root: Path) -> Path | None:
    """The environment a server at `root` is given: the one the model pointed,
    else the root's own `.venv` or `venv`."""
    named = _pointed.get(str(root))
    if named:
        return Path(named)
    return _venv_at(root)


def project_env(root: Path) -> dict[str, str]:
    """What a server at `root` gets over its plugin's environment: the
    project's environment as `VIRTUAL_ENV`, and its programs first on `PATH`.
    """
    out: dict[str, str] = {}
    first: list[str] = []
    venv = project_venv(root)
    if venv is not None:
        out["VIRTUAL_ENV"] = str(venv)
        first.append(str(venv / "bin"))
    node = root / "node_modules" / ".bin"
    if node.is_dir():
        first.append(str(node))
    if first:
        out["PATH"] = os.pathsep.join([*first, os.environ.get("PATH", "")])
    return out


def _root_for(conf: Conf, path: str) -> Path:
    """`project_root`, unless the plugin names its own workspace folder."""
    named = conf.spec.get("workspaceFolder") or ""
    if named:
        try:
            from yvsai.store.plugins import fence

            got = fence.substitute(named, conf.inst, conf.plan)
        except Exception:  # noqa: BLE001
            got = ""
        if got:
            return Path(got)
    return project_root(path)


def point(folder: str, env: str = "") -> str:
    """The model's word on where a project is: servers for files under `folder`
    start there, given `env` (a virtual environment) or the folder's own."""
    base = _session()
    try:
        root = Path(folder).expanduser().resolve()
    except (OSError, RuntimeError):
        return f"error: {folder} is not a folder"
    if not _inside(root, base):
        return (
            "error: a language server starts only inside the folder this "
            "session works in"
        )
    if not root.is_dir():
        return f"error: {folder} is not a folder"
    venv = ""
    if env:
        try:
            v = Path(env).expanduser().resolve()
        except (OSError, RuntimeError):
            return f"error: {env} is not a folder"
        if not _inside(v, base):
            return (
                "error: the environment must be inside the folder this "
                "session works in"
            )
        if not (v / "bin").is_dir():
            return f"error: {env} has no bin folder; it is not an environment"
        venv = str(v)
    _pointed[str(root)] = venv
    with _lock:
        held = [
            (k, e)
            for k, e in _entries.items()
            if k[2] == str(root) or _inside(Path(k[2]), root)
        ]
        for k, _e in held:
            del _entries[k]
    for _k, e in held:
        if e.client is not None:
            try:
                e.client.stop()
            except Exception:  # noqa: BLE001
                pass
    got = Path(venv) if venv else _venv_at(root)
    said = (
        f"with the environment {_shown_path(str(got))}"
        if got
        else "with no environment (none named, and the folder holds no "
        ".venv or venv)"
    )
    return (
        f"language servers for files under {_shown_path(str(root))} now "
        f"start there, {said}; the next edit or read of such a file "
        "starts one"
    )


def _client(conf: Conf, root: Path) -> lc.Client:
    """A running client for `conf` at `root`, started or started again as its
    config allows."""
    e = _entry(conf, root)
    with e.lock:
        c = e.client
        if c is not None and c.alive():
            return c
        if c is not None:
            e.why = f"it crashed: {c.why or 'it ended'}"
            e.client = None
            if conf.spec.get("restartOnCrash", True) is False:
                e.gave_up = True
                e.why += (
                    ", and its config sets restartOnCrash false, so it was "
                    "not started again"
                )
                raise Unavailable(f"language server {conf.key} {e.why}")
            limit = conf.spec.get("maxRestarts", MAX_RESTARTS)
            if e.restarts >= limit:
                e.gave_up = True
                e.why += (
                    f", and its {limit} restart"
                    f"{'' if limit == 1 else 's'} are spent; /reload starts "
                    "it again"
                )
                raise Unavailable(f"language server {conf.key} {e.why}")
            e.restarts += 1
        elif e.gave_up:
            raise Unavailable(f"language server {conf.key} {e.why}")
        try:
            e.client = _start(conf, root)
        except lc.Stopped:
            # Esc during the handshake: the user's stop, never the
            # server's failure, so the next file starts it again.
            e.client = None
            raise Unavailable(f"language server {conf.key}: stopped") from None
        except (lc.LspError, OSError, ValueError) as err:
            e.client = None
            e.gave_up = True
            e.why = f"of plugin {conf.pid} could not be started ({err})"
            raise Unavailable(f"language server {conf.key} {e.why}") from None
        e.why = ""
        return e.client


def _start(conf: Conf, root: Path) -> lc.Client:
    from yvsai import paths
    from yvsai.store.plugins import fence

    global _exit_registered
    inst, plan, spec = conf.inst, conf.plan, conf.spec

    def put(text: str, secrets: bool = False) -> str:
        return fence.substitute(text, inst, plan, secrets=secrets)

    argv = [put(spec["command"]), *(put(a) for a in spec.get("args") or [])]
    # The project's environment first, the plugin's own block over it: a
    # `PATH` the plugin sets is its decision.
    env = project_env(root)
    env.update(
        {
            str(k): put(str(v), secrets=True)
            for k, v in (spec.get("env") or {}).items()
        }
    )
    # The fence is laid from the session's folder, as before; the server
    # itself runs in its project's, which is inside it.
    cwd = os.getcwd()
    launched, launch_env = fence.launch(argv, inst, plan, cwd, env)
    log = None
    try:
        logs = paths.logs_dir()
        logs.mkdir(parents=True, exist_ok=True)
        log = open(logs / f"lsp-{conf.plugin}-{conf.key}.log", "ab")  # noqa: SIM115
    except OSError:
        log = None
    c = lc.Client(
        conf.key,
        launched,
        env=launch_env,
        cwd=str(root) if root.is_dir() and _inside(root, _session()) else cwd,
        root=str(root),
        init_options=spec.get("initializationOptions"),
        settings=spec.get("settings"),
        request_timeout=conf.ms("requestTimeout", lc.REQUEST_TIMEOUT),
        startup_timeout=conf.ms("startupTimeout", lc.STARTUP_TIMEOUT),
        shutdown_timeout=conf.ms("shutdownTimeout", lc.SHUTDOWN_TIMEOUT),
        stderr=log,
    )
    # Reachable by Esc while it shakes hands, which a first start makes the
    # edit's turn wait for.
    with _lock:
        _starting.add(c)
    try:
        c.start()
    finally:
        with _lock:
            _starting.discard(c)
        if log is not None:
            log.close()
    if not _exit_registered:
        atexit.register(stop_all)
        _exit_registered = True
    try:
        from yvsai.core import trace

        trace.event("lsp_start", server=conf.key, plugin=conf.pid)
    except Exception:  # noqa: BLE001
        pass
    return c


def _text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _shown_path(path: str) -> str:
    p = Path(path)
    try:
        return str(p.resolve().relative_to(Path(os.getcwd()).resolve()))
    except (ValueError, OSError):
        return str(p)


def _one_line(text) -> str:
    s = " ".join(str(text or "").split())
    for ch in ("\x1b", "\x00"):
        s = s.replace(ch, "")
    return s[:MESSAGE_CHARS]


def _sync(conf: Conf, c: lc.Client, path: str) -> int | None:
    text = _text(path)
    if text is None:
        return None
    lang = conf.exts.get(Path(path).suffix, "plaintext")
    return c.sync(str(Path(path).resolve()), text, lang)


def after_write(path: str, wait: float = DIAGNOSTICS_WAIT) -> Diagnosis | None:
    """The server's errors and warnings for `path` after an edit, waited for up
    to `wait` seconds once the server runs."""
    conf = for_path(path)
    if conf is None or conf.spec.get("diagnostics", True) is False:
        return None
    root = _root_for(conf, path)
    try:
        c = _client(conf, root)
        mark = c.diagnostics_mark()
        version = _sync(conf, c, path)
        if version is None:
            return None
        got = c.wait_diagnostics(
            str(Path(path).resolve()), mark, wait, version=version
        )
    except (Unavailable, lc.LspError):
        return None
    if got is None:
        return None
    return _diagnosis(conf, path, got, root)


def _diagnosis(
    conf: Conf, path: str, diags: list, root: Path | None = None
) -> Diagnosis:
    from yvsai.core import provenance

    shown_path = _shown_path(path)
    lines, errors, warnings, unresolved = [], 0, 0, 0
    for d in diags:
        if not isinstance(d, dict):
            continue
        sev = d.get("severity", 1)
        if sev == 1:
            errors += 1
            word = "error"
        elif sev == 2:
            warnings += 1
            word = "warning"
        else:
            continue
        start = ((d.get("range") or {}).get("start")) or {}
        line = int(start.get("line", 0) or 0) + 1
        col = int(start.get("character", 0) or 0) + 1
        source = _one_line(d.get("source", ""))[:40]
        msg = _one_line(d.get("message", ""))
        if _UNRESOLVED.search(msg):
            unresolved += 1
        tail = f" [{source}]" if source else ""
        lines.append(
            (sev, line, f"{shown_path}:{line}:{col}: {word}: {msg}{tail}")
        )
    lines.sort(key=lambda t: (t[0], t[1]))
    rows = [t[2] for t in lines]
    shown = rows[:SHOWN]
    if len(rows) > SHOWN:
        shown.append(f"… {len(rows) - SHOWN} more")
    if not rows:
        return Diagnosis(conf.key, 0, 0, "", [])
    said = _counted(errors, "error", warnings, "warning")
    note = provenance.system_note(
        f"[System: after this edit the language server {conf.key}, from "
        f"the plugin {conf.pid}, reports {said} in {shown_path}, listed "
        "below. Fix the errors this edit introduced before moving on."
        + _unresolved_said(unresolved, len(rows), root)
        + "]",
        kind="lsp_diagnostics",
    )
    note += "\n" + provenance.wrap(
        f"language server {conf.key}", "\n".join(shown)
    )
    return Diagnosis(conf.key, errors, warnings, note, shown)


def _unresolved_said(n: int, total: int, root: Path | None) -> str:
    """ "" otherwise."""
    if root is None or not n or n * 2 < total:
        return ""
    where = _shown_path(str(root)) if root != _session() else "."
    if not _PLAIN.fullmatch(where):
        where = "a folder whose name is not plain"
    venv = project_venv(root)
    had = (
        f"the environment {_shown_path(str(venv))}"
        if venv is not None and _PLAIN.fullmatch(_shown_path(str(venv)))
        else "an environment"
        if venv is not None
        else "no environment"
    )
    door = 'lsp(action="root", path=<project folder>, env=<its environment>)'
    try:
        from yvsai.tools.registry import registry

        if not registry.loaded("lsp"):
            door += ' (tool_search(names=["lsp"]) loads it)'
    except Exception:  # noqa: BLE001
        pass
    return (
        f" {n} say an import could not be found; it started at {where} "
        f"with {had}. If they import for you, {door} points it, or say "
        "these findings are wrong."
    )


def _counted(a: int, an: str, b: int, bn: str) -> str:
    parts = []
    for n, word in ((a, an), (b, bn)):
        if n:
            parts.append(f"{n} {word}{'' if n == 1 else 's'}")
    return " and ".join(parts)


def touch(path: str) -> None:
    """A file was read: start its server if one takes it and is not up, on a
    thread of its own so the read waits for nothing, and open the file in it.
    """
    conf = for_path(path)
    if conf is None:
        return
    root = _root_for(conf, path)
    e = _entry(conf, root)
    if e.client is not None and e.client.alive():
        return

    def go():
        try:
            c = _client(conf, root)
            _sync(conf, c, path)
        except (Unavailable, lc.LspError):
            pass

    threading.Thread(
        target=go, name=f"lsp-start-{conf.key}", daemon=True
    ).start()


ACTIONS = ("definition", "references", "hover")
MAX_LOCATIONS = 50
HOVER_CHARS = 4_000


def _utf16(text: str, line: int, col: int) -> int:
    """A 1-based character column on a 1-based line, as LSP's 0-based UTF-16
    offset: a line holding `日本` counts two units a character only past the
    Basic Multilingual Plane."""
    rows = text.splitlines()
    if not 1 <= line <= len(rows):
        return max(0, col - 1)
    prefix = rows[line - 1][: max(0, col - 1)]
    return len(prefix.encode("utf-16-le")) // 2


def _from_utf16(path: str, line0: int, unit: int) -> int:
    text = _text(path)
    if text is None:
        return unit + 1
    rows = text.splitlines()
    if not 0 <= line0 < len(rows):
        return unit + 1
    row = rows[line0].encode("utf-16-le")[: unit * 2]
    return len(row.decode("utf-16-le", errors="ignore")) + 1


def _where(loc: dict) -> str | None:
    uri = loc.get("uri") or loc.get("targetUri")
    rng = loc.get("range") or loc.get("targetSelectionRange") or {}
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return None
    from urllib.parse import unquote, urlparse

    path = unquote(urlparse(uri).path)
    start = rng.get("start") or {}
    line0 = int(start.get("line", 0) or 0)
    col = _from_utf16(path, line0, int(start.get("character", 0) or 0))
    return f"{_shown_path(path)}:{line0 + 1}:{col}"


def navigate(action: str, path: str, line: int, col: int) -> str:
    """The server's answer to `action` at `path`, `line`, `col` (both 1-based),
    as text for the model."""
    if action not in ACTIONS:
        return f"error: action is one of {', '.join(ACTIONS)}"
    conf = for_path(path)
    if conf is None:
        return (
            f"error: no language server takes {Path(path).suffix or 'this'} "
            "files here; one comes with a plugin"
        )
    text = _text(path)
    if text is None:
        return f"error: {path} could not be read"
    try:
        c = _client(conf, _root_for(conf, path))
        _sync(conf, c, path)
        params = {
            "textDocument": {"uri": Path(path).resolve().as_uri()},
            "position": {
                "line": max(0, line - 1),
                "character": _utf16(text, line, col),
            },
        }
        if action == "references":
            params["context"] = {"includeDeclaration": True}
        got = c.request(f"textDocument/{action}", params)
    except Unavailable as e:
        return f"error: {e}"
    except lc.Timeout:
        return (
            f"error: language server {conf.key} did not answer in "
            f"{c.request_timeout:g} s"
        )
    except lc.Stopped:
        return "error: stopped"
    except lc.LspError as e:
        return f"error: language server {conf.key}: {_one_line(e)}"
    if action == "hover":
        return _hover(got) or "nothing to say about that position"
    locs = (
        got
        if isinstance(got, list)
        else [got]
        if isinstance(got, dict)
        else []
    )
    rows = [w for w in (_where(x) for x in locs if isinstance(x, dict)) if w]
    if not rows:
        return f"no {action} found at {_shown_path(path)}:{line}:{col}"
    n = len(rows)
    head = (
        f"{n} reference{'' if n == 1 else 's'}"
        if action == "references"
        else f"{n} definition{'' if n == 1 else 's'}"
    )
    body = rows[:MAX_LOCATIONS]
    if n > MAX_LOCATIONS:
        body.append(f"… {n - MAX_LOCATIONS} more")
    return head + ":\n" + "\n".join(body)


def _hover(got) -> str:
    if not isinstance(got, dict):
        return ""
    contents = got.get("contents")
    parts = []

    def take(c):
        if isinstance(c, str):
            parts.append(c)
        elif isinstance(c, dict):
            parts.append(str(c.get("value", "")))
        elif isinstance(c, list):
            for x in c:
                take(x)

    take(contents)
    return "\n".join(p for p in parts if p).strip()[:HOVER_CHARS]


# --------------------------------------------------------------------------
# for the user


def found_at(inst, plan, spec: dict) -> str:
    """Where the command a server names is, or "" when it is not there."""
    try:
        from yvsai.store.plugins import fence

        command = fence.substitute(spec.get("command", ""), inst, plan)
    except Exception:  # noqa: BLE001
        command = str(spec.get("command", ""))
    if command.startswith("/"):
        return command if os.access(command, os.X_OK) else ""
    return shutil.which(command) or ""


def describe(inst, plan) -> list[str]:
    """One line per language server `plan` declares: the extensions, the
    program and whether it is on PATH, and whether it runs."""
    out = []
    for key in sorted(getattr(plan, "lsp", None) or {}):
        spec = plan.lsp[key]
        exts = ", ".join(sorted(spec.get("extensionToLanguage") or {}))
        command = str(spec.get("command", ""))
        where = found_at(inst, plan, spec)
        found = (
            f"{command} at {where}"
            if where and where != command
            else where
            or f"{command} is not on PATH — a plugin does not install it"
        )
        with _lock:
            held = [
                e
                for k, e in _entries.items()
                if k[0] == inst.id and k[1] == key
            ]
        up = sum(1 for e in held if e.client and e.client.alive())
        why = next((e.why for e in held if e.why), "")
        if up:
            state = "running" + (f" in {up} projects" if up > 1 else "")
        elif why:
            state = why
        else:
            state = "not started"
        out.append(f"language server {key} ({exts}): {found} · {state}")
    return out


def sync_tool() -> bool:
    """The `lsp` tool offered while an enabled plugin brings a language server,
    and taken away when none does."""
    try:
        from yvsai.tools.lsp_tool import LSP_TOOL
        from yvsai.tools.registry import registry
    except Exception:  # noqa: BLE001
        return False
    want = configured()
    held = "lsp" in registry.tools or "lsp" in registry.parked
    if want and not held:
        registry.add_tool(LSP_TOOL)
    elif not want and held:
        registry.remove_tool("lsp")
        registry.parked.pop("lsp", None)
        registry.unparked.discard("lsp")
    return want


def abort() -> None:
    """Esc: every wait on a server ends now; the servers run on."""
    with _lock:
        clients = [e.client for e in _entries.values() if e.client]
        clients += list(_starting)
    for c in clients:
        c.abort()


def stop_all() -> None:
    with _lock:
        entries = list(_entries.values())
    for e in entries:
        if e.client is not None:
            try:
                e.client.stop()
            except Exception:  # noqa: BLE001
                pass
            e.client = None


def reset() -> None:
    """Every server stopped and forgotten, its restarts too: a reload of the
    plugins may have changed which servers there are."""
    stop_all()
    with _lock:
        _entries.clear()
        _pointed.clear()
