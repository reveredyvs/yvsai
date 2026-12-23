"""Signing in to a remote MCP server, and keeping the sign-in."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import re
import secrets as _random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

from yvsai.core import sockets
from yvsai.mcp.transport import Challenge

MAX_BODY = 1 << 20
TIMEOUT = 15.0
# How long a sign-in waits for the browser: a user reading a consent page and
# typing a password, and Esc reaches it the whole time.
WAIT_S = 300.0
# Refreshed this long before it runs out, so a request is not sent with a token
# that dies on the way.
SKEW = 60.0
CLIENT_NAME = "yvsai"


class SignInError(Exception):
    """A sign-in that cannot go on, in a sentence for the user."""


class Unreachable(SignInError):
    """The authorization server could not be asked: the network, a 5xx, an
    answer that is not OAuth's."""


class Refused(SignInError):
    """The authorization server refused, in OAuth's own words (`error`)."""

    def __init__(self, message: str, error: str):
        super().__init__(message)
        self.error = error


# -- where a sign-in may go ------------------------------------------------


def _origin(url: str) -> str:
    p = urlsplit(url)
    port = f":{p.port}" if p.port else ""
    return f"{p.scheme.lower()}://{(p.hostname or '').lower()}{port}"


def _loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


def _is_public(url: str) -> bool:
    from yvsai.store.skill_install import public_hop

    return public_hop(url)


def _may_fetch(url: str, home: str) -> str:
    """Why this program may not reach `url` for a sign-in to `home`, or ''."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return f"{url} is not an http(s) address"
    if _origin(url) == _origin(home):
        if p.scheme == "https" or _loopback(url):
            return ""
        return f"{url} is plain http, and a sign-in goes over https only"
    if p.scheme != "https":
        return f"{url} is plain http, and a sign-in goes over https only"
    if not _is_public(url):
        return f"{url} is not a public address"
    return ""


def _host(url: str) -> str:
    return urlsplit(url).hostname or url


# -- HTTP, with no redirect followed ----------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ARG002
        return None


_opener: urllib.request.OpenerDirector | None = None


def _plain_opener() -> urllib.request.OpenerDirector:
    global _opener
    if _opener is None:
        _opener = urllib.request.build_opener(_NoRedirect)
    return _opener


def _request(
    method: str,
    url: str,
    data: bytes | None = None,
    headers=None,
    on_conn=None,
):
    """One request, no redirect followed."""
    from yvsai import __version__

    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "User-Agent": f"yvsai/{__version__}",
            **(headers or {}),
        },
    )
    opener = (
        _plain_opener()
        if on_conn is None
        else sockets.opener(_NoRedirect, on_conn=on_conn)
    )
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return r.status, r.read(MAX_BODY + 1)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(MAX_BODY + 1)
        except Exception:  # noqa: BLE001
            body = b""
        return e.code, body
    except (urllib.error.URLError, OSError, ValueError) as e:
        why = getattr(e, "reason", e)
        raise Unreachable(f"could not reach {_host(url)}: {why}") from None


def _doc(status: int, body: bytes) -> dict | None:
    if status != 200 or len(body) > MAX_BODY:
        return None
    try:
        out = json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None
    return out if isinstance(out, dict) else None


def _get_json(url: str, home: str, on_conn=None) -> dict | None:
    if _may_fetch(url, home):
        return None
    return _doc(*_request("GET", url, on_conn=on_conn))


def _said(body: bytes) -> str:
    """What a refusing endpoint said, short and scrubbed."""
    from yvsai.store.skills import scrubbed

    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        doc = None
    if isinstance(doc, dict) and doc.get("error"):
        text = str(doc.get("error"))
        if doc.get("error_description"):
            text += f": {doc['error_description']}"
    else:
        text = body[:200].decode("utf-8", "replace")
    return scrubbed(text)[:200] or "no reason given"


# -- discovery ---------------------------------------------------------------


@dataclass
class Discovered:
    home: str
    resource: str  # its canonical URI, the `resource` parameter
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str = ""
    iss_supported: bool = False
    scopes: list[str] = field(default_factory=list)
    legacy: bool = False


_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]{1,64}")
SCOPE_TOKENS = 20


def scope_tokens(words) -> list[str]:
    """What a server names as scopes kept to scope-tokens and to `SCOPE_TOKENS`
    of them."""
    out: list[str] = []
    for w in words:
        w = str(w)
        if _SCOPE_TOKEN.fullmatch(w) and w not in out:
            out.append(w)
        if len(out) == SCOPE_TOKENS:
            break
    return out


def canonical(url: str) -> str:
    """RFC 8707's resource identifier: lowercase scheme and host, no fragment,
    and no trailing slash unless that is the whole path."""
    p = urlsplit(url.strip())
    path = p.path.rstrip("/")
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def _prm_candidates(url: str, challenge: Challenge | None) -> list[str]:
    out = []
    if challenge is not None and challenge.resource_metadata:
        out.append(challenge.resource_metadata)
    p = urlsplit(url)
    base, path = f"{p.scheme}://{p.netloc}", p.path.rstrip("/")
    if path:
        out.append(f"{base}/.well-known/oauth-protected-resource{path}")
    out.append(f"{base}/.well-known/oauth-protected-resource")
    return out


def _as_candidates(issuer: str) -> list[str]:
    p = urlsplit(issuer)
    base, path = f"{p.scheme}://{p.netloc}", p.path.rstrip("/")
    if path:
        return [
            f"{base}/.well-known/oauth-authorization-server{path}",
            f"{base}/.well-known/openid-configuration{path}",
            f"{issuer.rstrip('/')}/.well-known/openid-configuration",
        ]
    return [
        f"{base}/.well-known/oauth-authorization-server",
        f"{base}/.well-known/openid-configuration",
    ]


def _same_issuer(a: str, b: str) -> bool:
    """RFC 8414 section 3.3: identical."""
    return a == b or a.rstrip("/") == b.rstrip("/")


def discover(
    url: str, challenge: Challenge | None = None, on_conn=None
) -> Discovered:
    """How to sign in to the MCP server at `url`, read and checked."""
    prm = None
    for u in _prm_candidates(url, challenge):
        prm = _get_json(u, url, on_conn)
        if prm is not None:
            break
    if prm is not None:
        servers = [
            s
            for s in prm.get("authorization_servers") or []
            if isinstance(s, str)
        ]
        if not servers:
            raise SignInError(
                f"{_host(url)}'s metadata names no authorization server"
            )
        named = str(prm.get("resource") or "") or url
        if _origin(named) != _origin(url):
            raise SignInError(
                f"the metadata {_host(url)} answered with is for another "
                f"server, {named}, so it is not followed"
            )
        # Sent as the document names it (RFC 9728 section 3.3: it IS
        # the identifier), never rewritten
        resource, issuer = named, servers[0]
        supported = prm.get("scopes_supported")
    else:
        resource, issuer, supported = canonical(url), _origin(url), None
    if why := _may_fetch(issuer, url):
        raise SignInError(f"its authorization server cannot be used: {why}")
    meta = None
    for u in _as_candidates(issuer):
        meta = _get_json(u, url, on_conn)
        if meta is not None:
            break
    if meta is None:
        raise SignInError(
            f"{_host(issuer)} answers no authorization-server metadata, so "
            f"there is no sign-in to follow; if the server takes a token, "
            f"set one with /mcp token"
        )
    if not _same_issuer(str(meta.get("issuer") or ""), issuer):
        raise SignInError(
            f"{_host(issuer)}'s metadata names another issuer, "
            f"{meta.get('issuer')!r}, so it is not used"
        )
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise SignInError(
            f"{_host(issuer)} does not list S256 among its PKCE methods, and "
            f"a sign-in without it is refused"
        )
    ends = {}
    for key in ("authorization_endpoint", "token_endpoint"):
        ep = str(meta.get(key) or "")
        if not ep:
            raise SignInError(f"{_host(issuer)}'s metadata has no {key}")
        if why := _may_fetch(ep, url):
            raise SignInError(f"its {key} cannot be used: {why}")
        ends[key] = ep
    reg = str(meta.get("registration_endpoint") or "")
    if reg and _may_fetch(reg, url):
        reg = ""
    if challenge is not None and challenge.scope:
        scopes = scope_tokens(challenge.scope.split())
    elif isinstance(supported, list):
        scopes = scope_tokens(str(s) for s in supported)
    else:
        scopes = []
    return Discovered(
        home=url,
        resource=resource,
        issuer=str(meta["issuer"]),
        authorization_endpoint=ends["authorization_endpoint"],
        token_endpoint=ends["token_endpoint"],
        registration_endpoint=reg,
        iss_supported=bool(
            meta.get("authorization_response_iss_parameter_supported")
        ),
        scopes=scopes,
        legacy=prm is None,
    )


# -- the client, per authorization server -----------------------------------


@dataclass
class Client:
    issuer: str
    client_id: str
    client_secret: str = ""
    redirect_uri: str = ""
    port: int = 0
    registered: bool = True


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/callback"


def _client_key(issuer: str) -> str:
    return (
        "mcp.oauth-client." + hashlib.sha256(issuer.encode()).hexdigest()[:16]
    )


def _secrets():
    from yvsai.backend import providers as prov

    return prov.secrets


def load_client(issuer: str) -> Client | None:
    raw = _secrets().get(_client_key(issuer))
    try:
        c = Client(**json.loads(raw)) if raw else None
    except (TypeError, ValueError):
        return None
    return c if c is not None and c.issuer == issuer else None


def save_client(c: Client) -> None:
    _secrets().set(_client_key(c.issuer), json.dumps(asdict(c)))


def register(d: Discovered, port: int, on_conn=None) -> Client:
    """Dynamic Client Registration, as a native application with one loopback
    redirect."""
    redirect = redirect_uri(port)
    body = {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "native",
    }
    status, raw = _request(
        "POST",
        d.registration_endpoint,
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
        on_conn=on_conn,
    )
    doc = _doc(200 if status in (200, 201) else status, raw) or {}
    cid = str(doc.get("client_id") or "")
    if not cid:
        raise SignInError(
            f"{_host(d.issuer)} would not register this program: {_said(raw)}"
        )
    back = doc.get("redirect_uris")
    if isinstance(back, list) and back and redirect not in back:
        raise SignInError(
            f"{_host(d.issuer)} registered another redirect than this "
            f"program's, so it is not used"
        )
    return Client(
        d.issuer,
        cid,
        client_secret=str(doc.get("client_secret") or ""),
        redirect_uri=redirect,
        port=port,
    )


# -- the browser's round trip ------------------------------------------------


class Listener:
    """One loopback callback, on 127.0.0.1 alone."""

    def __init__(self, port: int = 0):
        listener = self

        class H(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, *a):  # noqa: ARG002
                pass

            def do_GET(self):
                with listener._lock:
                    take = (
                        self.path.partition("?")[0] == "/callback"
                        and not listener.got
                    )
                    if take:
                        listener.got = (
                            f"http://127.0.0.1:{listener.port}{self.path}"
                        )
                if not take:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                page = (
                    b"<!doctype html><title>yvsai</title><p>The answer reached "
                    b"yvsai. You can close this tab and go back to the terminal."
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

        self.got = ""
        self._lock = threading.Lock()
        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def browser_here() -> bool:
    """Whether a browser opened here can show the user anything: a display on
    Linux, always on a Mac."""
    import os
    import sys

    if sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def pkce() -> tuple[str, str]:
    verifier = _random.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize_url(
    d: Discovered, c: Client, state: str, challenge: str, scopes: list[str]
) -> str:
    q = {
        "response_type": "code",
        "client_id": c.client_id,
        "redirect_uri": c.redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": d.resource,
    }
    if scopes:
        q["scope"] = " ".join(scopes)
    sep = "&" if urlsplit(d.authorization_endpoint).query else "?"
    return d.authorization_endpoint + sep + urllib.parse.urlencode(q)


def read_callback(address: str, c: Client, state: str, d: Discovered) -> str:
    """The code out of the address the browser came back to, checked: the
    redirect this program registered, its own state, the issuer RFC 9207's
    table asks for."""
    got, want = urlsplit(address.strip()), urlsplit(c.redirect_uri)
    if (got.scheme, got.hostname, got.port, got.path) != (
        want.scheme,
        want.hostname,
        want.port,
        want.path,
    ):
        raise SignInError(
            f"that address is not where the sign-in comes back "
            f"({c.redirect_uri}); paste the whole address the browser "
            f"ended on"
        )
    q = {k: v[0] for k, v in urllib.parse.parse_qs(got.query).items()}
    if q.get("state") != state:
        raise SignInError(
            "the answer does not carry the state this program sent, so it "
            "is not this sign-in's; not signed in"
        )
    iss = q.get("iss")
    if iss is not None and iss != d.issuer:
        raise SignInError(
            "the answer names another issuer than the server being signed "
            "in at, so it was refused unread"
        )
    if iss is None and d.iss_supported:
        raise SignInError(
            "the server promised to name its issuer in the answer and did "
            "not, so it was refused unread"
        )
    if q.get("error"):
        from yvsai.store.skills import scrubbed

        desc = q.get("error_description") or ""
        raise SignInError(
            "the sign-in was refused: "
            + scrubbed(q["error"])[:80]
            + (f": {scrubbed(desc)[:200]}" if desc else "")
        )
    if not q.get("code"):
        raise SignInError("the answer carries no code; not signed in")
    return q["code"]


# -- tokens ------------------------------------------------------------------


@dataclass
class Grant:
    issuer: str
    client_id: str
    token_endpoint: str
    resource: str
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    scope: str = ""
    client_secret: str = ""


def _oauth_error(body: bytes) -> str:
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return ""
    err = doc.get("error") if isinstance(doc, dict) else None
    return err if isinstance(err, str) else ""


def _token_call(
    form: dict, token_endpoint: str, home: str, on_conn=None
) -> dict:
    if why := _may_fetch(token_endpoint, home):
        raise SignInError(f"the token endpoint cannot be used: {why}")
    status, raw = _request(
        "POST",
        token_endpoint,
        urllib.parse.urlencode(form).encode(),
        {"Content-Type": "application/x-www-form-urlencoded"},
        on_conn=on_conn,
    )
    doc = _doc(status, raw)
    if doc is None or not doc.get("access_token"):
        err = _oauth_error(raw)
        if 400 <= status < 500 and err:
            raise Refused(
                f"{_host(token_endpoint)} refused: {_said(raw)}", err
            )
        raise Unreachable(
            f"{_host(token_endpoint)} gave no token (HTTP {status}): "
            f"{_said(raw)}"
        )
    kind = str(doc.get("token_type") or "Bearer")
    if kind.lower() != "bearer":
        raise SignInError(
            f"{_host(token_endpoint)} gave a {kind} token, not a bearer"
        )
    return doc


def _expiry(doc: dict) -> float:
    try:
        n = float(doc.get("expires_in") or 0)
    except (TypeError, ValueError):
        n = 0
    return time.time() + n if n > 0 else 0.0


def _client_gone(issuer: str, e: Refused) -> None:
    """A registration the server no longer knows is dropped, or every later
    sign-in fails on it (the review): `invalid_client`."""
    if e.error == "invalid_client":
        forget_client(issuer)


def exchange(
    d: Discovered,
    c: Client,
    code: str,
    verifier: str,
    scopes: list[str],
    on_conn=None,
) -> Grant:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": c.redirect_uri,
        "client_id": c.client_id,
        "code_verifier": verifier,
        "resource": d.resource,
    }
    if c.client_secret:
        form["client_secret"] = c.client_secret
    try:
        doc = _token_call(form, d.token_endpoint, d.home, on_conn)
    except Refused as e:
        _client_gone(d.issuer, e)
        raise
    return Grant(
        issuer=d.issuer,
        client_id=c.client_id,
        client_secret=c.client_secret,
        token_endpoint=d.token_endpoint,
        resource=d.resource,
        access_token=str(doc["access_token"]),
        refresh_token=str(doc.get("refresh_token") or ""),
        expires_at=_expiry(doc),
        scope=str(doc.get("scope") or " ".join(scopes)),
    )


def refresh(g: Grant, on_conn=None) -> Grant:
    form = {
        "grant_type": "refresh_token",
        "refresh_token": g.refresh_token,
        "client_id": g.client_id,
        "resource": g.resource,
    }
    if g.client_secret:
        form["client_secret"] = g.client_secret
    try:
        doc = _token_call(form, g.token_endpoint, g.resource, on_conn)
    except Refused as e:
        _client_gone(g.issuer, e)
        raise
    return Grant(
        **{
            **asdict(g),
            "access_token": str(doc["access_token"]),
            "refresh_token": str(doc.get("refresh_token") or g.refresh_token),
            "expires_at": _expiry(doc),
            "scope": str(doc.get("scope") or g.scope),
        }
    )


def _grant_key(name: str) -> str:
    return f"mcp.{name}.oauth"


def load_grant(name: str) -> Grant | None:
    raw = _secrets().get(_grant_key(name))
    if not raw:
        return None
    try:
        return Grant(**json.loads(raw))
    except (TypeError, ValueError):
        return None


def save_grant(name: str, g: Grant) -> None:
    _secrets().set(_grant_key(name), json.dumps(asdict(g)))


def forget_client(issuer: str) -> None:
    _secrets().delete(_client_key(issuer))


def forget(name: str) -> None:
    """Sign out of `name`: its tokens, and the client this program registered
    at its authorization server, which registers again in one call; a client id
    the user gave is theirs to keep."""
    g = load_grant(name)
    _secrets().delete(_grant_key(name))
    if g is not None:
        kept = load_client(g.issuer)
        if kept is not None and kept.registered:
            forget_client(g.issuer)


# -- the sign-in -------------------------------------------------------------


def _client(
    d: Discovered, ask_client, on_conn=None
) -> tuple[Client, Listener]:
    kept = load_client(d.issuer)
    if kept is not None:
        try:
            return kept, Listener(kept.port)
        except OSError:
            if not kept.registered:
                raise SignInError(
                    f"port {kept.port} is in use, and the client you "
                    f"registered at {_host(d.issuer)} comes back there; "
                    f"free it and sign in again"
                ) from None
    listener = Listener(0)
    try:
        if d.registration_endpoint:
            c = register(d, listener.port, on_conn)
        else:
            given = (
                ask_client(d.issuer, redirect_uri(listener.port))
                if ask_client
                else None
            )
            cid, secret = given or ("", "")
            if not cid:
                raise SignInError(
                    f"{_host(d.issuer)} registers no client by itself, and "
                    f"no client id was given: register an app there with "
                    f"the callback {redirect_uri(listener.port)} and sign "
                    f"in again with its client id, or, if the server takes "
                    f"a token, set one with /mcp token"
                )
            c = Client(
                d.issuer,
                cid,
                client_secret=secret,
                redirect_uri=redirect_uri(listener.port),
                port=listener.port,
                registered=False,
            )
    except BaseException:
        listener.close()
        raise
    save_client(c)
    return c, listener


def sign_in(
    name: str,
    url: str,
    challenge: Challenge | None = None,
    *,
    open_browser,
    paste=None,
    ask_client=None,
    stop=None,
    timeout: float = WAIT_S,
    discovered: Discovered | None = None,
    on_conn=None,
) -> Grant:
    """Sign the user in to `name` at `url` and keep the tokens."""
    run = _Run(on_conn)
    with _active_lock:
        _active.add(run)
    try:
        return _sign_in(
            name,
            url,
            challenge,
            run,
            open_browser,
            paste,
            ask_client,
            lambda: run.stopped.is_set() or bool(stop and stop()),
            timeout,
            discovered,
        )
    except SignInError:
        if run.stopped.is_set():
            raise SignInError(
                "stopped: the sign-in was not finished"
            ) from None
        raise
    finally:
        with _active_lock:
            _active.discard(run)


class _Run:
    """One sign-in in flight: what the stop key reaches."""

    def __init__(self, on_conn=None):
        self.stopped = threading.Event()
        self.conns: list = []
        self._outer = on_conn

    def on_conn(self, conn) -> None:
        self.conns.append(conn)
        if self._outer is not None:
            self._outer(conn)


_active: set[_Run] = set()
_active_lock = threading.Lock()


def abort() -> None:
    """The stop key: end every sign-in in flight."""
    with _active_lock:
        runs = list(_active)
    for run in runs:
        run.stopped.set()
        for conn in list(run.conns):
            sockets.wake(conn)


def _sign_in(
    name,
    url,
    challenge,
    run,
    open_browser,
    paste,
    ask_client,
    stop,
    timeout,
    discovered,
) -> Grant:
    on_conn = run.on_conn
    d = discovered or discover(url, challenge, on_conn=on_conn)
    if stop():
        raise SignInError("stopped: the sign-in was not finished")
    c, listener = _client(d, ask_client, on_conn)
    done = threading.Event()
    try:
        verifier, chal = pkce()
        state = _random.token_urlsafe(24)
        link = authorize_url(d, c, state, chal, d.scopes)
        opened = bool(open_browser(link))
        address = _wait_for_answer(
            listener, paste, done, opened, stop, timeout
        )
        code = read_callback(address, c, state, d)
        grant = exchange(d, c, code, verifier, d.scopes, on_conn)
        save_grant(name, grant)
        return grant
    finally:
        done.set()
        listener.close()


PASTE_PROMPT = (
    "signing in — if your browser is on another machine, paste the whole "
    "address it ended on after signing in (that page will not load)"
)


def _wait_for_answer(listener, paste, done, opened, stop, timeout) -> str:
    """The address the sign-in came back to: the listener's, or the one the
    user pasted, whichever is first."""
    pasted: list = []

    def ask():
        try:
            pasted.append(paste(PASTE_PROMPT, done))
        except Exception as e:  # noqa: BLE001
            pasted.append(e)

    if paste is not None:
        threading.Thread(target=ask, daemon=True).start()
    end = time.monotonic() + timeout
    while True:
        if listener.got:
            return listener.got
        if pasted:
            value = pasted[0]
            if isinstance(value, Exception):
                raise SignInError(f"could not ask for the address: {value}")
            if value is None:
                raise SignInError("stopped: the sign-in was not finished")
            if str(value).strip():
                return str(value).strip()
            if not opened:
                raise SignInError(
                    "there is no browser here, and no address came back"
                )
            pasted.clear()  # blank: the browser may still answer
        if stop is not None and stop():
            raise SignInError("stopped: the sign-in was not finished")
        if not opened and paste is None:
            raise SignInError(
                "there is no browser here, and nothing to paste the "
                "address into"
            )
        if time.monotonic() > end:
            raise SignInError("nobody finished the sign-in in time")
        time.sleep(0.05)


# -- the bearer a transport sends --------------------------------------------


def _lock_path(name: str):
    from yvsai import paths

    d = paths.cache_dir() / "mcp-signin"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{hashlib.sha256(name.encode()).hexdigest()[:16]}.lock"


_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


@contextmanager
def _held(name: str):
    """This server's refresh, one at a time: a thread lock for this process,
    `flock` on a file for every other."""
    with _locks_lock:
        lock = _locks.setdefault(name, threading.Lock())
    with lock, open(_lock_path(name), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _expiring(g: Grant) -> bool:
    return bool(g.expires_at) and g.expires_at - time.time() < SKEW


def fits(g: Grant, url: str) -> bool:
    p = urlsplit(url)
    if p.scheme != "https" and not _loopback(url):
        return False
    return _origin(g.resource) == _origin(url)


class Bearer:
    """The access token for one server at one address, refreshed when it runs
    out and when the server refuses it."""

    def __init__(self, name: str, url: str):
        self.name = name
        self.url = url

    def grant(self) -> Grant | None:
        """The kept sign-in, where it is one for this address."""
        g = load_grant(self.name)
        return g if g is not None and fits(g, self.url) else None

    def elsewhere(self) -> str:
        """The origin a kept sign-in that does not fit was made for."""
        g = load_grant(self.name)
        return (
            _origin(g.resource)
            if g is not None and not fits(g, self.url)
            else ""
        )

    def token(self, on_conn=None) -> str | None:
        g = self.grant()
        if g is None:
            return None
        if _expiring(g):
            return self.renew(g.access_token, on_conn)
        return g.access_token

    def renew(self, sent: str, on_conn=None) -> str | None:
        """A fresh token after `sent` was refused or ran out, or None: the user
        has to sign in again."""
        with _held(self.name):
            g = self.grant()
            if g is None:
                return None
            if g.access_token != sent and not _expiring(g):
                return g.access_token
            if not g.refresh_token:
                return None
            try:
                fresh = refresh(g, on_conn)
            except Refused:
                return None
            save_grant(self.name, fresh)
            return fresh.access_token
