"""Signing a configured remote in: one plan, one card, one run, for the user's
`/mcp login` and the model's `mcp_login` alike.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from yvsai.mcp import oauth

# A client file is a few hundred bytes; past this it is not one.
CLIENT_FILE_MAX = 64 * 1024


@dataclass
class Plan:
    name: str
    url: str
    found: oauth.Discovered
    client: str
    scopes: list[str] = field(default_factory=list)

    @property
    def signs_in_at(self) -> str:
        return urlsplit(self.found.authorization_endpoint).hostname or ""


def _union(*groups) -> list[str]:
    out: list[str] = []
    for g in groups:
        for s in g:
            if s and s not in out:
                out.append(s)
    return out


def plan(mgr, name: str, on_conn=None) -> Plan:
    """What signing `name` in would do, read and checked; raises
    `oauth.SignInError` with the reason it cannot be done."""
    server = mgr.servers.get(name)
    if server is None:
        raise oauth.SignInError(f"no server named {name!r}")
    spec = server.spec
    if spec.kind != "http":
        raise oauth.SignInError(
            f"{name} is a program started here, not a remote server; a "
            f"program like that signs in by itself, if it does"
        )
    found = oauth.discover(spec.url, server.challenge, on_conn=on_conn)
    kept = oauth.load_grant(name)
    had = (
        kept.scope.split()
        if kept is not None and oauth.fits(kept, spec.url)
        else []
    )
    scopes = _union(found.scopes, had, server.wanted_scope.split())
    found.scopes = scopes
    if oauth.load_client(found.issuer) is not None:
        client = "kept"
    elif found.registration_endpoint:
        client = "register"
    else:
        client = "ask"
    return Plan(name, spec.url, found, client, scopes)


def card(p: Plan) -> list[str]:
    """What a yes is for, one line a fact."""
    issuer = urlsplit(p.found.issuer).hostname or p.found.issuer
    lines = [
        f"sign in to {p.name} at {p.signs_in_at}",
        "your browser opens there and you sign in; the token is kept in "
        "the keyring, never in mcp.json, and is sent on every call to "
        f"{p.name} until you sign out with /mcp logout {p.name}",
    ]
    if p.client == "register":
        lines.append(f"registers this program at {issuer} as a client first")
    elif p.client == "ask":
        lines.append(
            f"{issuer} registers no client by itself: you are asked for the "
            f"client id of an app you registered there, or the JSON file "
            f"it gave you"
        )
    if p.scopes:
        lines.append(scopes_line(p.scopes))
    return lines


def short_scopes(scopes: list[str]) -> tuple[str, list[str]]:
    """The folder every scope shares, and each scope's name under it."""
    if not scopes:
        return "", []
    shared = scopes[0]
    for s in scopes[1:]:
        while not s.startswith(shared):
            shared = shared[:-1]
    cut = shared.rfind("/") + 1
    prefix = shared[:cut]
    # A host and a folder at least: two hosts share `https://` and no more,
    # and "each under https://" says nothing (the advisor's review).
    scheme, sep, rest = prefix.partition("://")
    if not sep or not scheme or "/" not in rest or rest.startswith("/"):
        return "", list(scopes)
    if any(len(s) <= len(prefix) for s in scopes):
        return "", list(scopes)
    return prefix, [s[len(prefix) :] for s in scopes]


def scope_names(scopes: list[str]) -> list[str]:
    """Each scope by its last name."""
    out = []
    for s in scopes:
        scheme, sep, rest = s.partition("://")
        if not sep:
            out.append(s)
            continue
        host, _, path = rest.partition("/")
        parts = [x for x in path.split("/") if x]
        out.append(parts[-1] if parts else host or s)
    return out


def scopes_line(scopes: list[str]) -> str:
    """Every scope, the shared folder said once: the attested card's line,
    where a yes is a yes to each of them."""
    prefix, names = short_scopes(scopes)
    n = len(scopes)
    if prefix:
        return (
            f"asks for {n} scope{'s' * (n != 1)}, each under {prefix}: "
            f"{' '.join(names)}"
        )
    return f"asks for: {' '.join(scopes)}"


def run(
    mgr,
    p: Plan,
    *,
    open_browser,
    paste=None,
    ask_client=None,
    stop=None,
    on_conn=None,
    timeout: float = oauth.WAIT_S,
) -> str:
    """Sign in, save, start."""
    oauth.sign_in(
        p.name,
        p.url,
        open_browser=open_browser,
        paste=paste,
        ask_client=ask_client,
        stop=stop,
        timeout=timeout,
        discovered=p.found,
        on_conn=on_conn,
    )
    server = mgr.servers[p.name]
    server.spec.auth = "oauth"
    server.wanted_scope = ""
    mgr.save(p.name)
    mgr.stop(p.name)
    if server.spec.disabled:
        return ""
    return mgr.start(p.name)


def _looks_like_path(value: str) -> bool:
    return value.startswith(("/", "~", "./", "../")) or value.lower().endswith(
        ".json"
    )


def client_file(value: str, issuer: str) -> tuple[str, str] | None:
    """The (client id, secret) in a client file, or None where `value` is a
    client id typed in."""
    text = str(value or "").strip()
    if not text:
        return None
    if not text.startswith("{"):
        if not _looks_like_path(text):
            return None
        path = Path(text).expanduser()
        try:
            if path.stat().st_size > CLIENT_FILE_MAX:
                raise oauth.SignInError(
                    f"{path.name} is too large to be a client file"
                )
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            raise oauth.SignInError(f"there is no file at {path}") from None
        except OSError as e:
            raise oauth.SignInError(
                f"{path.name} could not be read ({e.strerror or e})"
            ) from None
    if len(text) > CLIENT_FILE_MAX:
        raise oauth.SignInError("that is too large to be a client file")
    try:
        data = json.loads(text)
    except ValueError:
        raise oauth.SignInError(
            "that is not a client file: not JSON"
        ) from None
    if not isinstance(data, dict):
        raise oauth.SignInError("that is not a client file")
    got = data.get("installed") or data.get("web") or data
    cid = got.get("client_id") if isinstance(got, dict) else None
    if not isinstance(cid, str) or not cid.strip():
        raise oauth.SignInError("that client file names no client_id")
    host = urlsplit(issuer).hostname or issuer
    made_for = urlsplit(str(got.get("auth_uri") or "")).hostname
    if made_for and made_for != host:
        raise oauth.SignInError(
            f"that client file is for {made_for}, not {host}"
        )
    secret = got.get("client_secret")
    return cid.strip(), secret.strip() if isinstance(secret, str) else ""
