"""Extensions: MCP servers, plugins and skills."""

from __future__ import annotations

import json
import os
import re
import time

from yvsai.core.doctor import Finding
from yvsai.core.doctor._text import name, plain, shown

CODES = {
    "mcp-config-broken": "mcp.json does not parse",
    "mcp-cannot-start": "a server's launcher is not installed",
    "mcp-needs-key": "a server's key is not set",
    "mcp-start-failed": "a server failed to start",
    "mcp-sign-in": "a server needs signing in",
    "mcp-token": "a server refused its token",
    "mcp-ok": "the MCP servers are ready",
    "plugin-waiting": "a plugin waits on its card or loads nothing",
    "plugin-install-failed": "a plugin install failed",
    "lsp-missing": "a plugin's language server is not installed",
    "lsp-ok": "the plugins' language servers are installed",
    "skills-refused": "skills the index refuses",
}

INSTALL_SAID = {
    "not-listed": "its marketplace lists no plugin of that name",
    "entry": "its marketplace entry is not one this program installs",
    "no-market": (
        "no marketplace of that name is added here; /plugin marketplace add "
        "<source> adds one"
    ),
    "no-market-file": "the place it names holds no marketplace listing",
    "market-renamed": (
        "its marketplace now calls itself by another name, so the kept "
        "listing was left as it was"
    ),
    "market-name": "its marketplace's name is not one this program accepts",
    "market-taken": (
        "a marketplace of that name is already added from another source"
    ),
    "moved": (
        "it now comes from another source than the installed one, and that "
        "update needs the card that names both"
    ),
    "model-source": (
        "the model may install a plugin only from GitHub or a marketplace"
    ),
    "unreadable": "its source could not be read",
    "fetch": "it could not be downloaded",
    "no-manifest": (
        "it has no plugin manifest and no folder of skills, commands, "
        "agents or hooks"
    ),
    "files": "its files hold something this program will not install",
    "unfenced": "it runs programs and nothing can fence them on this machine",
    "source": "its source is not one this program can read",
    # What `store/plugins/fetch.py` checked (`fetch.Refusal.kind`).
    "too-large": (
        "it is larger than a plugin may be, more than {unpacked:,} bytes"
    ),
    "too-many-files": (
        "it holds more than {entries:,} files and folders, more than a "
        "plugin may"
    ),
    "not-archive": (
        "what it is made of is not a tar or zip archive this program can read"
    ),
    "not-pinned": "its source is not pinned to a commit or a sha256",
    "bad-pin": "its pin does not name a commit",
    "changed": "its files are not the ones it was pinned to",
    "ref": (
        "the branch, tag or commit it names is not one of its repository's own"
    ),
    "github-refused": "GitHub refused a request about it",
    "github-answer": "GitHub's answer about it could not be read",
    "hop": (
        "one of the addresses it comes from is not https at a public "
        "address, which every hop of a plugin's download must be"
    ),
    "no-folder": "the folder it names is not in its source",
    "no-git": (
        "it is a git source, and this machine's git cannot clone one: "
        "none is installed, or it is older than 2.37"
    ),
    "staging": "the folder it was to be unpacked into already held files",
    "npm-range": (
        "it names a range of npm versions, and a plugin from npm is pinned "
        "to one exact version"
    ),
    "npm-registry": (
        "its npm package is not on the public npm registry, or the "
        "registry's answer was not that package"
    ),
    "npm-not-found": "the npm registry has no such package, version or tag",
    "npm-unpinnable": (
        "the npm registry publishes no sha512 hash to pin its package by"
    ),
    "npm-integrity": (
        "its npm tarball is not the one whose sha512 the registry published"
    ),
}
_SAID_ELSE = "it could not be installed"
# Kinds a second try of the same source cannot change, since the bytes are what
# they are
INSTALL_FINAL = frozenset(
    {
        "too-large",
        "too-many-files",
        "not-archive",
        "files",
        "no-manifest",
        "no-folder",
        "not-pinned",
        "bad-pin",
    }
)


def said(kind: object) -> str | None:
    """This program's sentence for an install refused as `kind`, with the limit
    it names read now, or None for a kind it has none for."""
    text = INSTALL_SAID.get(kind) if isinstance(kind, str) else None
    if text is None or "{" not in text:
        return text
    from yvsai.store.plugins import fetch as pf

    return text.format(
        unpacked=pf.MAX_UNPACKED or 0, entries=pf.MAX_ENTRIES or 0
    )


# The launchers `/deps install` puts on PATH, by way of node.
_NODE = ("npx", "node", "npm")

INSTALL_DAYS = 7
INSTALL_KEPT = 20
# A source put back on `/plugin install <source>`, which the panel runs on a
# press
_PART = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}"
_SPEC = re.compile(rf"{_PART}(?:@{_PART}|/{_PART})?")


def _f(level, text, code, **kw) -> Finding:
    return Finding("extensions", level, text, code=code, **kw)


def check(quick: bool, network: bool) -> list:
    out = _mcp()
    out += _plugins()
    out += _lsp()
    out += _installs()
    out += _skills()
    return out


# -- MCP ---------------------------------------------------------------------


def _live_servers():
    try:
        from yvsai.mcp.manager import manager
    except Exception:  # noqa: BLE001
        return None
    servers = getattr(manager, "servers", None)
    return servers or None


def _mcp() -> list:
    from yvsai.mcp import config

    specs, error = config.load()
    if error:
        return [
            _f(
                "fail",
                "mcp.json does not parse, so no MCP server starts",
                "mcp-config-broken",
                detail=plain(error, 400),
                route="program",
                fix="/mcp edit",
            )
        ]
    live = _live_servers()
    out = []
    for nm, spec in specs.items():
        if spec.disabled:
            continue
        server = live.get(nm) if live else None
        out += _server(nm, spec, server)
    if not out and specs:
        n = sum(1 for s in specs.values() if not s.disabled)
        if n:
            out.append(
                _f(
                    "ok",
                    f"{n} MCP server{'' if n == 1 else 's'} configured, "
                    "none with a problem",
                    "mcp-ok",
                )
            )
    return out


def _server(nm: str, spec, server) -> list:
    label = shown(nm, "")
    label = f"MCP server {label}" if label else "an MCP server"
    plain_name = name(nm)
    login = f"/mcp login {plain_name}" if plain_name else "/mcp"
    if server is not None:
        state = getattr(server, "auth_state", "") or ""
        if state in ("sign_in", "scope"):
            return [
                _f(
                    "warn",
                    f"{label} needs signing in",
                    "mcp-sign-in",
                    route="program",
                    fix=login,
                )
            ]
        if state == "token":
            return [
                _f(
                    "fail",
                    f"{label} refused its token",
                    "mcp-token",
                    route="program",
                    fix=f"/mcp token {plain_name}" if plain_name else "/mcp",
                )
            ]
        err = getattr(server, "error", "") or ""
        if err:
            return [
                _f(
                    "fail",
                    f"{label} failed to start",
                    "mcp-start-failed",
                    detail=plain(err, 400),
                    route="program",
                    fix=f"/mcp start {plain_name}" if plain_name else "/mcp",
                )
            ]
        return []
    why = spec.problem()
    if why:
        return [
            _f(
                "fail",
                f"{label} cannot start: what launches it is not here",
                "mcp-cannot-start",
                detail=plain(why, 300),
                route="program",
                fix=(
                    "/deps install"
                    if os.path.basename(spec.command or "") in _NODE
                    else "/mcp"
                ),
            )
        ]
    # A plugin's server reads its keys through the plugin's own config,
    # which `_start_one` asks for itself
    if not getattr(spec, "plugin", "") and spec.missing():
        return [
            _f(
                "fail",
                f"{label} needs a key that is not set",
                "mcp-needs-key",
                detail=plain("; ".join(spec.missing()), 300),
                route="program",
                fix="/mcp",
            )
        ]
    if getattr(spec, "auth", "") == "oauth" and _no_grant(nm):
        return [
            _f(
                "warn",
                f"{label} signs in and holds no sign-in",
                "mcp-sign-in",
                route="program",
                fix=login,
            )
        ]
    return []


def _no_grant(nm: str) -> bool:
    try:
        from yvsai.mcp import oauth

        return oauth.load_grant(nm) is None
    except Exception:  # noqa: BLE001
        return False


# -- plugins -----------------------------------------------------------------


def _plugins() -> list:
    from yvsai import paths
    from yvsai.store.plugins import loaders

    try:
        lines = loaders.clashes(paths.current_scope())
    except Exception:  # noqa: BLE001
        return []
    return [
        _f(
            "warn",
            plain(line, 300),
            "plugin-waiting",
            route="none",
        )
        for line in lines
    ]


def _lsp() -> list:
    """Each enabled plugin's language servers: a warning for one whose program
    is not here, since a plugin names the binary and never installs it."""
    from yvsai import paths
    from yvsai.store.plugins import loaders

    try:
        from yvsai.core.lsp import servers

        enabled = loaders.active(paths.current_scope())
    except Exception:  # noqa: BLE001
        return []
    missing, found = [], 0
    for inst, plan in enabled:
        for key in sorted(getattr(plan, "lsp", None) or {}):
            spec = plan.lsp[key]
            if servers.found_at(inst, plan, spec):
                found += 1
            else:
                missing.append(
                    f"{inst.id} {key}: {plain(spec.get('command'), 120)}"
                )
    if missing:
        n = len(missing)
        return [
            _f(
                "warn",
                f"{n} plugin language server{'' if n == 1 else 's'} not "
                "installed: a plugin does not install its server's program",
                "lsp-missing",
                detail="; ".join(missing),
                fix="/plugin info <name> names the program to install",
                route="none",
            )
        ]
    if found:
        return [
            _f(
                "ok",
                f"{found} plugin language server"
                f"{'' if found == 1 else 's'} installed",
                "lsp-ok",
            )
        ]
    return []


def _record_file():
    from yvsai import paths

    return paths.doctor_dir() / "plugin-installs.json"


def _read_records() -> list:
    try:
        data = json.loads(_record_file().read_text())
    except (OSError, ValueError):
        return []
    rows = data.get("failed") if isinstance(data, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def _write_records(rows: list) -> None:
    p = _record_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"failed": rows[-INSTALL_KEPT:]}))
        tmp.replace(p)
    except OSError:
        pass


def _spec_kept(spec: str) -> str:
    s = (spec or "").strip()
    return s if _SPEC.fullmatch(s) else ""


def record_install(spec: str, error: Exception | None) -> None:
    """What an install door says when `prepare` refused (`error`) or the
    install went through (None)."""
    try:
        from yvsai.store.plugins import install

        kept = _spec_kept(spec)
        rows = [r for r in _read_records() if r.get("spec") != kept]
        if error is not None:
            rows.append(
                {
                    "spec": kept,
                    "kind": install.kind_of(error),
                    "at": round(time.time(), 1),
                }
            )
        _write_records(rows)
    except Exception:  # noqa: BLE001
        pass


def _installs() -> list:
    since = time.time() - INSTALL_DAYS * 86400
    out = []
    for r in _read_records():
        try:
            at = float(r.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if at < since:
            continue
        raw = r.get("spec")
        spec = _spec_kept(raw) if isinstance(raw, str) else ""
        if raw and not spec:
            continue
        kind = str(r.get("kind") or "")
        why = said(kind) or _SAID_ELSE
        what = f"the plugin {spec}" if spec else "a plugin"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
        if kind in INSTALL_FINAL:
            route, fix = "none", ""
        else:
            route = "program"
            fix = f"/plugin install {spec}" if spec else "/plugin"
        out.append(
            _f(
                "warn",
                f"{what} did not install: {why}",
                "plugin-install-failed",
                detail=f"at {when}",
                route=route,
                fix=fix,
            )
        )
    return out


# -- skills ------------------------------------------------------------------


def _skills() -> list:
    from yvsai.store.skills import SkillIndex

    idx = SkillIndex()
    try:
        idx.refresh()
    except Exception:  # noqa: BLE001
        return []
    errs = list(idx.errors)
    if not errs:
        return []
    n = len(errs)
    return [
        _f(
            "warn",
            f"{n} skill{'' if n == 1 else 's'} the index does not load",
            "skills-refused",
            detail="\n".join(plain(e, 200) for e in errs[:20]),
            route="program",
            fix="/skills",
        )
    ]
