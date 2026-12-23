"""Server definitions, in ~/.yvsai/mcp.json."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yvsai import paths
from yvsai.store import config_io

REF = re.compile(r"\$\{(secret|env):([A-Za-z0-9_.-]+)\}")


def config_file() -> Path:
    return paths.mcp_file()


# What a fresh home starts with.
DEFAULTS: dict[str, dict] = {
    "context7": {
        "command": "npx",
        "args": ["-y", "@upstash/context7-mcp@4.9.1"],
    },
    "sequential-thinking": {
        "command": "npx",
        "args": [
            "-y",
            "@modelcontextprotocol/server-sequential-thinking@2.2.0",
        ],
    },
    "playwright": {
        "command": "npx",
        "args": ["-y", "@playwright/mcp@0.0.86"],
        "enabled": False,
    },
}


def seed() -> bool:
    """Write DEFAULTS when there is no mcp.json at all."""
    if os.environ.get("YVSAI_NO_SEED"):
        return False
    path = config_file()
    if path.exists():
        return False
    config_io.save(path, {"mcpServers": DEFAULTS})
    return True


def env_file() -> Path:
    """The one file that holds every MCP server's environment."""
    return paths.mcp_env_file()


def load_env_file() -> dict[str, str]:
    """`KEY=VALUE` lines from mcp.env, or {}."""
    out: dict[str, str] = {}
    try:
        text = env_file().read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        if s.startswith("export "):
            s = s[len("export ") :]
        key, _, val = s.partition("=")
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def env_signature() -> str:
    """A fingerprint of mcp.env, so a change to it can force a relaunch."""
    try:
        data = env_file().read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()


def launch_env(spec) -> dict[str, str]:
    """The env a server is launched with, on top of the real environment."""
    env = load_env_file()
    env.update({k: resolve(v) for k, v in (spec.env or {}).items()})
    return env


# What a sign-in keeps (`mcp/oauth.py`): a server's grant, refresh token
# included, and a client registration.
SIGN_IN_KEY = re.compile(r"^mcp\.(oauth-client\..+|.+\.oauth)$")


def resolve(value: str) -> str:
    """Substitute ${secret:…} and ${env:…}."""

    def sub(m: re.Match) -> str:
        kind, name = m.group(1), m.group(2)
        if kind == "env":
            return os.environ.get(name, "")
        if SIGN_IN_KEY.match(name):
            return ""
        from yvsai.backend import providers as prov

        try:
            return prov.secrets.get(name) or ""
        except Exception:  # noqa: BLE001
            return ""

    return REF.sub(sub, str(value))


def secret_name(server: str, scope: str = "everywhere", var: str = "") -> str:
    if scope == "project":
        tag = hashlib.sha256(paths.current_scope().encode()).hexdigest()[:12]
        server = f"_p{tag}.{server}"
    return f"mcp.{server}" + (f".{var}" if var else "")


def unresolved(value: str) -> list[str]:
    """Names referenced by this value, for reporting what is missing."""
    return [f"{m.group(1)}:{m.group(2)}" for m in REF.finditer(str(value))]


# Where each launcher comes from.
_LAUNCHERS = {
    "npx": "it comes with Node.js: your package manager's nodejs and npm, "
    "or https://nodejs.org",
    "uvx": "it comes with uv: curl -LsSf https://astral.sh/uv/install.sh "
    "| sh, or pipx install uv",
    "docker": "it is Docker Engine: https://docs.docker.com/engine/install/",
}
_LAUNCHERS["npm"] = _LAUNCHERS["npx"]
_LAUNCHERS["uv"] = _LAUNCHERS["uvx"]
# A plugin workflow runs under node itself (`core/workflow.py`).
_LAUNCHERS["node"] = _LAUNCHERS["npx"]


def launcher_problem(command: str, which=None) -> str:
    """Why `command` cannot start here or ''."""
    which = which or shutil.which
    if not command:
        return "no command and no url"
    if which(command) or Path(command).exists():
        return ""
    fix = _LAUNCHERS.get(Path(command).name)
    return f"{command} is not on PATH" + (f" — {fix}" if fix else "")


@dataclass
class ServerSpec:
    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    token: str = ""
    # "oauth": this remote signs in (`mcp/oauth.py`), its tokens in the
    # keyring under `mcp.<name>.oauth`; "" is the static token above.
    auth: str = ""
    disabled: bool = False
    timeout: float = 0.0
    # Per-tool disable: raw tool names (without the server__ prefix).
    disabled_tools: frozenset[str] = field(default_factory=frozenset)
    # The plugin this server is (`market/name`), "" for one of mcp.json's.
    plugin: str = ""
    scope: str = ""

    @property
    def kind(self) -> str:
        return "http" if self.url else "stdio"

    def argv(self) -> list[str]:
        return [self.command] + [str(a) for a in self.args]

    def missing(self) -> list[str]:
        """Secret references that resolve to nothing."""
        out = []
        for key, val in list(self.env.items()) + [("token", self.token)]:
            for ref in unresolved(val):
                if not resolve(val).strip():
                    out.append(f"{key} needs {ref}")
        return out

    def problem(self) -> str:
        """Why this cannot be launched, or ''."""
        if self.url:
            if not self.url.lower().startswith(("http://", "https://")):
                return f"{self.url} is not an http(s) url"
            return ""
        return launcher_problem(self.command)

    def to_json(self) -> dict:
        out: dict[str, Any] = {}
        if self.url:
            out["url"] = self.url
            if self.headers:
                out["headers"] = self.headers
            if self.token:
                out["token"] = self.token
            if self.auth:
                out["auth"] = self.auth
        else:
            out["command"] = self.command
            if self.args:
                out["args"] = self.args
            if self.env:
                out["env"] = self.env
            if self.cwd:
                out["cwd"] = self.cwd
        if self.disabled:
            out["disabled"] = True
        if self.timeout:
            out["timeout"] = self.timeout
        if self.disabled_tools:
            # Sorted for stable diffs
            out["disabledTools"] = sorted(self.disabled_tools)
        return out


def _spec(name: str, raw: dict, scope: str = "") -> ServerSpec:
    return ServerSpec(
        name=name,
        scope=scope,
        command=str(raw.get("command") or ""),
        args=[str(a) for a in (raw.get("args") or [])],
        env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        cwd=str(raw.get("cwd") or ""),
        url=str(raw.get("url") or ""),
        headers={
            str(k): str(v) for k, v in (raw.get("headers") or {}).items()
        },
        token=str(raw.get("token") or ""),
        # Only a remote signs in this way; a stdio server's own sign-in
        # is its own business (the design's "Not in this").
        auth="oauth" if raw.get("url") and raw.get("auth") == "oauth" else "",
        # `disabled` is what other clients write; `enabled` is what a
        # user reaches for. Accept both rather than silently ignoring
        # one.
        disabled=bool(raw.get("disabled", not raw.get("enabled", True))),
        timeout=float(raw.get("timeout") or 0),
        disabled_tools=frozenset(
            str(t) for t in (raw.get("disabledTools") or [])
        ),
    )


def load() -> tuple[dict[str, ServerSpec], str]:
    """(servers, error)."""
    mine, error = _load_file(config_file())
    project = paths.project_mcp_file()
    if project is not None:
        here, also = _load_file(project, scope="project")
        mine.update(here)
        error = "; ".join(e for e in (error, also) if e)
    return _with_plugins(mine), error


def _load_file(
    path: Path, scope: str = ""
) -> tuple[dict[str, ServerSpec], str]:
    if not path.exists():
        return {}, ""
    try:
        raw = json.loads(path.read_text(errors="replace") or "{}")
    except (OSError, json.JSONDecodeError) as e:
        return {}, f"{path}: {e}"
    block = raw.get("mcpServers")
    if not isinstance(block, dict):
        block = raw if all(isinstance(v, dict) for v in raw.values()) else {}
    out: dict[str, ServerSpec] = {}
    for name, spec in block.items():
        if isinstance(spec, dict):
            out[str(name)] = _spec(str(name), spec, scope)
    return out, ""


def _with_plugins(mine: dict[str, ServerSpec]) -> dict[str, ServerSpec]:
    """mcp.json's servers, and beside them the servers of each plugin enabled
    here."""
    try:
        from yvsai import paths
        from yvsai.store.plugins import loaders

        plugged = loaders.servers(paths.current_scope())
    except Exception:  # noqa: BLE001
        return mine
    out = dict(mine)
    for name, spec in plugged.items():
        if name in out:
            loaders.note_lost(
                f"server:{name}",
                f"{name}: a server of yours in mcp.json has this name — "
                f"plugin {spec.plugin}'s is not started",
            )
            continue
        out[name] = spec
    return out


def save(servers: dict[str, ServerSpec]) -> Path:
    """Through config_io, which is the only writer that sets a mode."""
    path = config_file()
    body = {
        "mcpServers": {
            n: s.to_json()
            for n, s in sorted(servers.items())
            # Nor a project's: it lives in its project's file, and
            # written here it would start in every project.
            if not getattr(s, "plugin", "") and not getattr(s, "scope", "")
        }
    }
    config_io.save(path, body)
    return path


def save_entries(changes: dict[str, ServerSpec | None]) -> Path:
    project = paths.project_mcp_file()
    held = _names_in(project) if project is not None else set()
    by_file: dict[Path, dict[str, ServerSpec | None]] = {}
    for name, spec in changes.items():
        if spec is None:
            where = project if name in held else config_file()
        elif getattr(spec, "scope", "") == "project":
            if project is None:
                raise ValueError(
                    f"{name} is a project's server and no project is open "
                    f"here to keep it in; nothing was written"
                )
            where = project
        else:
            where = config_file()
        by_file.setdefault(where, {})[name] = spec
    if not by_file:
        by_file[config_file()] = {}
    read = {path: _read_for_merge(path) for path in by_file}
    for path, part in by_file.items():
        _merge_into(path, read[path], part)
    return path


def _names_in(path: Path) -> set[str]:
    """The server names a file holds, or none where it cannot be read."""
    got, _ = _load_file(path)
    return set(got)


def _read_for_merge(path: Path) -> dict[str, Any]:
    """`path` as it is now, for a merge, or ValueError where writing over it
    would lose the user's edit."""
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(errors="replace") or "{}")
        except (OSError, json.JSONDecodeError) as e:
            raise ValueError(
                f"{path} does not parse ({e}); nothing was written over it"
            ) from None
        if not isinstance(raw, dict):
            raise ValueError(f"{path} is not a JSON object; left as it is")
    return raw


def _merge_into(
    path: Path, raw: dict[str, Any], changes: dict[str, ServerSpec | None]
) -> Path:
    """Write `changes` over `raw`, the file as `_read_for_merge` read it."""
    block = raw.get("mcpServers")
    if not isinstance(block, dict):
        if raw and all(isinstance(v, dict) for v in raw.values()):
            raw = {"mcpServers": raw}
        block = raw.get("mcpServers") or {}
    block = dict(block)
    for name, spec in changes.items():
        if spec is None:
            block.pop(name, None)
        elif not getattr(spec, "plugin", ""):
            block[name] = spec.to_json()
    raw["mcpServers"] = dict(sorted(block.items()))
    config_io.save(path, raw)
    return path


def parse_snippet(text: str) -> dict[str, ServerSpec]:
    """Read a pasted JSON blob in any of the shapes servers document."""
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("expected a JSON object")
    if isinstance(raw.get("mcpServers"), dict):
        raw = raw["mcpServers"]
    if "command" in raw or "url" in raw:
        return {"server": _spec("server", raw)}
    return {
        str(n): _spec(str(n), s) for n, s in raw.items() if isinstance(s, dict)
    }
