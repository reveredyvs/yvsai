"""Installing one recipe: the card, the download, a first start, the save."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from yvsai.mcp import config as mcp_config
from yvsai.mcp import recipe as R
from yvsai.mcp.recipe import Recipe

# A first docker pull or npm install of a large server takes minutes, and the
# stop key reaches it the whole time.
WARM_S = 300.0
_TAIL = 600

_running: set[subprocess.Popen] = set()
_lock = threading.Lock()


@dataclass
class Installed:
    ok: bool
    message: str
    tools: int = 0
    refused: bool = False
    sign_in: bool = False


def warm_argv(r: Recipe) -> list[str] | None:
    """The launcher's own download step for this recipe, which runs none of the
    server."""
    if r.kind != "stdio":
        return None
    path = Path(r.command)
    if path.name == "npx":
        pkg = next((a for a in r.args if not a.startswith("-")), "")
        if not pkg:
            return None
        npm = str(path.with_name("npm")) if path.parent != Path() else "npm"
        return [npm, "exec", "--yes", f"--package={pkg}", "--", "true"]
    if path.name == "uvx" and r.args[:1] == ["--from"] and len(r.args) > 1:
        return [r.command, "--from", r.args[1], "python", "-c", "pass"]
    if path.name == "docker" and r.image:
        return [r.command, "pull", r.image]
    return None


def run_warm(argv: list[str], env: dict, timeout: float) -> tuple[int, str]:
    """Its own process group, so the stop key ends whatever npm or uv started
    under it."""
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**os.environ, **env},
            start_new_session=True,
        )
    except OSError as e:
        return 127, f"{argv[0]} could not be started: {e}"
    with _lock:
        _running.add(proc)
    try:
        out, _ = proc.communicate(timeout=timeout)
        text = out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        _kill(proc)
        proc.communicate()
        return 124, f"the download did not finish in {timeout:.0f}s"
    finally:
        with _lock:
            _running.discard(proc)
    if proc.returncode < 0:
        return proc.returncode, "stopped"
    return proc.returncode, text[-_TAIL:].strip()


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


def abort() -> None:
    """The stop key: end a download in flight, here and now."""
    with _lock:
        procs = list(_running)
    for proc in procs:
        _kill(proc)


def card(r: Recipe, scope: str = "everywhere") -> str:
    """What the card says, a line a fact, the command first: the approval is
    for the command and the address, so they lead and are whole."""
    lines = [
        f"{r.name} → {shlex.join(r.argv())}"
        if r.kind == "stdio"
        else f"{r.name} → {r.url}"
    ]
    lines.append(_origin(r))
    if scope == "project":
        from yvsai import paths

        here = paths.scope_label() or "this one"
        lines.append(
            f"only in this project, {here}: no other project starts it, "
            f"and its keys are kept apart from theirs"
        )
    if r.kind == "stdio":
        lines.append(
            "runs on this machine at every start, unfenced: it reaches "
            "your files and the network as you do"
        )
        warm = warm_argv(r)
        if warm:
            lines.append(f"downloads it first: {shlex.join(warm)}")
        if r.passes:
            lines.append(
                "passes into the container only what you give: "
                + ", ".join(r.passes)
            )
        if r.cwd:
            lines.append(f"runs in {r.cwd}")
    else:
        host = urlsplit(r.url).hostname or r.url
        line = f"connects to {host} at every start"
        if r.url.lower().startswith("http://"):
            line += (
                ", in cleartext: plain http, so what it sends and receives "
                "crosses the network unencrypted"
            )
        lines.append(line)
    values = r.env if r.kind == "stdio" else r.headers
    if values:
        said = "sets: " if r.kind == "stdio" else "sends: "
        lines.append(
            said
            + ", ".join(_value(k, v, r.name, scope) for k, v in values.items())
        )
    if r.token:
        lines.append(
            f"sends as its token: {r.token}{_reads(r.token, r.name, scope)}"
        )
    gave = [n.name for n in r.needs if n.name in r.preset]
    if gave:
        lines.append(
            "with what you gave for: "
            + ", ".join(gave)
            + " (into the keyring, never the file)"
        )
    asked = [
        f"{n.name} (secret)" if n.secret else n.name
        for n in r.needs
        if n.name not in r.preset
    ]
    if asked:
        lines.append("asks you for: " + ", ".join(asked))
    if r.optional:
        lines.append(
            "and if you want: " + ", ".join(n.name for n in r.optional)
        )
    if r.disabled:
        lines.append(f"saved off: /mcp on {r.name} starts it")
    if r.disabled_tools:
        lines.append("with these tools off: " + ", ".join(r.disabled_tools))
    lines += r.notes
    return "\n".join(lines)


def _value(key: str, value: str, name: str, scope: str = "everywhere") -> str:
    """One value as the card says it."""
    refs = mcp_config.REF.search(value)
    shown = value if len(value) <= 80 or refs else value[:79] + "…"
    out = f"{key}={shown}{_reads(value, name, scope)}"
    if R._steers(key):
        out += " (changes how the launcher runs)"
    return out


def _reads(value: str, name: str, scope: str = "everywhere") -> str:
    """What a reference in a pasted value reads, where it is not this server's
    own."""
    own = mcp_config.secret_name(name, scope)
    out = []
    # The resolver's own pattern, so the card and the substitution read the
    # same references.
    for kind, key in mcp_config.REF.findall(value):
        if kind == "env":
            out.append(f"{key} from this terminal's environment")
        elif mcp_config.SIGN_IN_KEY.match(key):
            out.append(
                f"{key}, which is a sign-in's own key and is never handed "
                f"to a value: it reads as empty"
            )
        elif key != own and not key.startswith(f"{own}."):
            out.append(
                f"{key}, a key in your keyring, not one this server was "
                f"given here"
            )
    return f" — reads {'; '.join(out)}" if out else ""


def _origin(r: Recipe) -> str:
    if r.source == "registry":
        where = f", source {r.repository}" if r.repository else ""
        return f"published to the MCP registry as {r.record}{where}"
    return {
        "npm": "an npm package, with no registry record",
        "pypi": "a PyPI package, with no registry record",
        "docker": "a docker image, with no registry record",
        "url": "an address you gave, with no registry record",
        "paste": "from the pasted config",
        "command": "the command as given",
    }.get(r.source, "")


def launcher_missing(r: Recipe) -> str:
    """Why this recipe's command cannot start on this machine, with where the
    launcher comes from, or ''."""
    if r.kind != "stdio":
        return ""
    return mcp_config.launcher_problem(r.command)


def taken(name: str, mgr) -> bool:
    """Whether a server of this name is set up here or in the file."""
    if name in mgr.servers:
        return True
    servers, _ = mcp_config.load()
    return name in servers


def install(
    r: Recipe,
    given: dict[str, str],
    mgr,
    *,
    store=None,
    runner=None,
    scope: str = "everywhere",
) -> Installed:
    """Download, start, and save `r` with the user's answers in `given`."""
    from yvsai import paths
    from yvsai.mcp.manager import Server

    if scope == "project" and paths.project_mcp_file() is None:
        return Installed(
            False,
            f"{r.name} not installed: no project is open here to install "
            f"it for — install it everywhere, or open the project's folder",
        )
    if taken(r.name, mgr):
        return Installed(
            False,
            f"a server named {r.name} is already set up; remove it with "
            f"/mcp rm {r.name}, or install this one under another name",
        )
    spec, secrets = r.spec(given, scope)
    if store is None:
        from yvsai.backend import providers as prov

        store = prov.secrets.set
    for key, value in secrets.items():
        store(key, value)
    if spec.disabled:
        mgr.servers[r.name] = Server(spec)
        try:
            mgr.save(r.name)
        except ValueError as e:
            mgr.servers.pop(r.name, None)
            return Installed(False, f"{r.name} was not saved: {e}")
        return Installed(
            True, f"{r.name} installed, off — /mcp on {r.name} starts it"
        )
    warm = warm_argv(r)
    if warm:
        rc, said = (runner or run_warm)(
            warm, mcp_config.launch_env(spec), WARM_S
        )
        if rc != 0:
            return Installed(
                False,
                f"{r.name}: the download failed ({shlex.join(warm)}): "
                f"{said or f'exit {rc}'}",
            )
    mgr.servers[r.name] = Server(spec)
    err = mgr.start(r.name)
    if err:
        server = mgr.servers[r.name]
        refused = getattr(server, "auth_refused", False)
        mgr.stop(r.name)
        if getattr(server, "auth_state", "") == "sign_in":
            server.spec.auth = "oauth"
            try:
                mgr.save(r.name)
            except ValueError as e:
                mgr.servers.pop(r.name, None)
                return Installed(False, f"{r.name} was not saved: {e}")
            return Installed(
                True,
                f"{r.name} installed; it needs signing in before its "
                f"tools can be used",
                refused=True,
                sign_in=True,
            )
        mgr.servers.pop(r.name, None)
        if refused:
            return Installed(
                False,
                f"{r.name} not installed: it refused the credentials it "
                f"was sent",
                refused=True,
            )
        return Installed(False, f"{r.name} did not start: {err}")
    try:
        mgr.save(r.name)
    except ValueError as e:
        mgr.stop(r.name)
        mgr.servers.pop(r.name, None)
        return Installed(False, f"{r.name} started but was not saved: {e}")
    server = mgr.servers[r.name]
    info = server.client.server_info.get("name") if server.client else ""
    count = len(server.tools)
    return Installed(
        True,
        f"{r.name} installed · {info or r.name} · {count} tools",
        tools=count,
    )


def install_asking(
    r: Recipe,
    given: dict[str, str],
    mgr,
    ask=None,
    *,
    store=None,
    runner=None,
    scope: str = "everywhere",
) -> Installed:
    """`install`, and once more with a token where a remote refused the
    connection and none was sent."""
    got = install(r, given, mgr, store=store, runner=runner, scope=scope)
    sent = {**r.preset, **given}.get(R.TOKEN)
    if not got.refused or got.sign_in or r.kind != "http" or sent:
        return got
    token = ask(f"token for {r.name} (secret)") if ask else ""
    if not token:
        return Installed(
            False,
            f"{r.name} not installed: it refused the connection without a "
            f"token",
            refused=True,
        )
    need = R.Need(name=R.TOKEN, secret=True, required=True, where="header")
    with_token = replace(
        r, needs=[n for n in r.needs if n.name != R.TOKEN] + [need]
    )
    again = install(
        with_token,
        {**given, R.TOKEN: token},
        mgr,
        store=store,
        runner=runner,
        scope=scope,
    )
    if again.refused:
        return Installed(
            False,
            f"{r.name} not installed: it refused that token too",
            refused=True,
        )
    return again
