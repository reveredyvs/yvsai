"""Streamable HTTP transport."""

from __future__ import annotations

import base64
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from yvsai.core import sockets
from yvsai.core import trace
from yvsai.mcp import protocol as P
from yvsai.mcp.transport import (
    DEFAULT_TIMEOUT,
    Stopped,
    Transport,
    CredentialsRefused,
    ScopeRefused,
    TransportError,
    parse_challenge,
)

# RFC 9110 token characters
_TCHAR = re.compile(r"^[A-Za-z0-9!#$%&'*+\-.^_`|~]+$")
_SENTINEL = ("=?base64?", "?=")

# Which methods must carry Mcp-Name, and which body field it comes from.
NAME_FIELD = {
    "tools/call": "name",
    "prompts/get": "name",
    "resources/read": "uri",
}


def encode_header(value: str) -> str:
    """Plain ASCII where possible, the Base64 sentinel where not."""
    s = str(value)
    if not s:
        return ""
    plain = (
        all(0x20 <= ord(c) <= 0x7E for c in s)
        and s == s.strip()
        and not (s.startswith(_SENTINEL[0]) and s.endswith(_SENTINEL[1]))
    )
    if plain:
        return s
    return (
        _SENTINEL[0]
        + base64.b64encode(s.encode("utf-8")).decode()
        + _SENTINEL[1]
    )


# -- x-mcp-header ----------------------------------------------------------


def header_annotations(schema: Any) -> list[tuple[tuple[str, ...], str]]:
    """Find `x-mcp-header` annotations, or raise ValueError if any is invalid."""
    found: list[tuple[tuple[str, ...], str]] = []
    seen: set[str] = set()

    def walk(node: Any, path: tuple[str, ...], depth: int) -> None:
        if not isinstance(node, dict) or depth > P.MAX_SCHEMA_DEPTH:
            return
        props = node.get("properties")
        if not isinstance(props, dict):
            return
        for key, sub in props.items():
            if not isinstance(sub, dict):
                continue
            here = path + (str(key),)
            if "x-mcp-header" in sub:
                name = sub["x-mcp-header"]
                if not isinstance(name, str) or not name:
                    raise ValueError(
                        f"x-mcp-header at {'.'.join(here)} is empty"
                    )
                if not _TCHAR.match(name):
                    raise ValueError(
                        f"x-mcp-header {name!r} is not a valid header name"
                    )
                if sub.get("type") not in ("string", "integer", "boolean"):
                    raise ValueError(
                        f"x-mcp-header {name!r} is on a "
                        f"{sub.get('type')} property"
                    )
                if name.lower() in seen:
                    raise ValueError(f"x-mcp-header {name!r} is used twice")
                seen.add(name.lower())
                found.append((here, name))
            walk(sub, here, depth + 1)

    walk(schema, (), 0)
    return found


def param_headers(schema: Any, arguments: dict) -> dict[str, str]:
    """Mirror annotated arguments into Mcp-Param-* headers."""
    out: dict[str, str] = {}
    try:
        annotations = header_annotations(schema)
    except ValueError:
        return out
    for path, name in annotations:
        node: Any = arguments
        for step in path:
            if not isinstance(node, dict) or step not in node:
                node = None
                break
            node = node[step]
        if node is None:
            continue  # absent or null: the header is omitted
        if isinstance(node, bool):
            text = "true" if node else "false"
        elif isinstance(node, int):
            text = str(node)
        elif isinstance(node, str):
            text = node
        else:
            continue
        out[f"Mcp-Param-{name}"] = encode_header(text)
    return out


# -- SSE -------------------------------------------------------------------


def parse_sse(stream, on_notification=None) -> dict | None:
    """Read an SSE response stream and return the final JSON-RPC response."""
    data: list[str] = []
    for raw in stream:
        line = (
            raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        )
        line = line.rstrip("\r\n")
        if line.startswith(":"):
            continue
        if line == "":
            if data:
                msg = _sse_event("\n".join(data))
                data = []
                if msg is None:
                    continue
                if msg.get("id") is not None:
                    return msg  # the response terminates the stream
                if on_notification:
                    on_notification(msg)
            continue
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        return _sse_event("\n".join(data))
    return None


def _sse_event(payload: str) -> dict | None:
    try:
        msg = json.loads(payload)
    except json.JSONDecodeError:
        return None
    return msg if isinstance(msg, dict) else None


# -- transport -------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn every 3xx into the HTTPError the caller already handles."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(on_conn):
    """One opener per transport, because the connection it publishes is what a
    stop reaches."""
    return sockets.opener(_NoRedirect(), on_conn=on_conn)


class HttpTransport(Transport):
    def __init__(
        self,
        name: str,
        url: str,
        headers: dict | None = None,
        token: str = "",
        bearer=None,
    ):
        super().__init__()
        self.name = name
        self.url = url
        self.extra = dict(headers or {})
        self.token = token
        self.bearer = bearer  # oauth.Bearer, for a server that signs in
        self.version = P.MODERN_VERSION
        self.modern = True
        self.session_id = ""  # legacy servers only
        # Schemas of tools we have listed, for x-mcp-header mirroring.
        self.schemas: dict[str, dict] = {}
        self._lock = threading.Lock()
        # The connections and responses of the requests in flight, and
        # whether the key has been pressed. See abort().
        self._inflight: set = set()
        self._stopped = False

    def start(self) -> None:
        if not self.url.lower().startswith(("http://", "https://")):
            raise TransportError(f"{self.name}: {self.url} is not an http url")
        self._registered()
        trace.event("mcp_start", server=self.name, url=self.url)

    def close(self) -> None:
        self._unregistered()
        trace.event("mcp_stop", server=self.name)

    def abort(self) -> None:
        """Esc."""
        self._stopped = True
        with self._lock:
            objs = tuple(self._inflight)
            self._inflight.clear()
        for obj in objs:
            sockets.wake(obj)

    def resume(self) -> None:
        """A new turn, from the manager."""
        self._stopped = False

    def _publish(self, obj) -> None:
        with self._lock:
            self._inflight.add(obj)

    def _retire(self, obj) -> None:
        with self._lock:
            self._inflight.discard(obj)

    def notify(self, msg: dict) -> None:
        try:
            self._post(msg, timeout=5)
        except (TransportError, urllib.error.URLError, OSError):
            pass

    def send(self, msg: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
        return self._post(msg, timeout)

    # -- request building -------------------------------------------------

    def _headers(self, msg: dict) -> dict[str, str]:
        method = str(msg.get("method") or "")
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"yvsai/{P.CLIENT_INFO['version']}",
            "MCP-Protocol-Version": self.version,
            "Mcp-Method": method,
        }
        params = msg.get("params") or {}
        field = NAME_FIELD.get(method)
        if field and params.get(field) is not None:
            h["Mcp-Name"] = encode_header(str(params[field]))
        if method == "tools/call":
            schema = self.schemas.get(str(params.get("name") or ""))
            if schema:
                h.update(param_headers(schema, params.get("arguments") or {}))
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        h.update(self.extra)
        return h

    def _post(self, msg: dict, timeout: float) -> dict:
        if self.bearer is None:
            return self._post_once(msg, timeout)
        self.token = self._signed_in(self.bearer.token)
        try:
            return self._post_once(msg, timeout)
        except CredentialsRefused:
            pass
        sent = self.token
        self.token = self._signed_in(
            lambda on_conn: self.bearer.renew(sent, on_conn)
        )
        try:
            return self._post_once(msg, timeout)
        except CredentialsRefused as e:
            raise CredentialsRefused(
                f"{self.name}: the server refused its sign-in. Sign in again "
                f"with /mcp login {self.name}.",
                401,
                e.challenge,
                sign_in=True,
            ) from None

    def _signed_in(self, ask) -> str:
        """The access token `ask(on_conn)` answers, or the refusal that says
        why there is none."""
        from yvsai.mcp import oauth

        held: list = []

        def on_conn(conn):
            held.append(conn)
            self._publish(conn)

        try:
            token = ask(on_conn)
        except oauth.SignInError as e:
            if self._stopped:
                raise Stopped(f"{self.name}: stopped") from None
            raise TransportError(
                f"{self.name}: could not renew its sign-in — {e}"
            ) from None
        finally:
            for conn in held:
                self._retire(conn)
        if not token:
            if where := self.bearer.elsewhere():
                why = (
                    f"its sign-in was made for {where}, another address "
                    f"than this one, and is not sent here. Sign in"
                )
            elif self.bearer.grant() is not None:
                why = "its sign-in has run out. Sign in again"
            else:
                why = "not signed in. Sign in"
            raise CredentialsRefused(
                f"{self.name}: {why} with /mcp login {self.name}.",
                401,
                sign_in=True,
            )
        return token

    def _post_once(self, msg: dict, timeout: float) -> dict:
        body = json.dumps(msg).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=body, method="POST", headers=self._headers(msg)
        )

        def on_conn(conn):
            self._publish(conn)
            real = conn.getresponse

            def getresponse():
                try:
                    return real()
                finally:
                    # do_open sets conn.sock = None on the
                    # next line; the response owns the
                    # socket from here.
                    self._retire(conn)

            conn.getresponse = getresponse

        try:
            resp = _opener(on_conn).open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            return self._http_error(e, msg)
        except (urllib.error.URLError, OSError) as e:
            if self._stopped:
                raise Stopped(f"{self.name}: stopped") from None
            raise TransportError(f"{self.name}: {e}") from e

        self._publish(resp)
        try:
            with resp:
                if self._stopped:
                    raise Stopped(f"{self.name}: stopped")
                # A legacy server mints a session on
                # initialize; echo it back or every subsequent
                # request looks like a new client to it.
                if not self.modern:
                    sid = resp.headers.get("Mcp-Session-Id")
                    if sid:
                        self.session_id = sid
                if resp.status == 202:
                    return {}  # accepted notification
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    out = parse_sse(resp, self.on_notification)
                    if out is None:
                        if self._stopped:
                            raise Stopped(f"{self.name}: stopped")
                        raise TransportError(
                            f"{self.name}: response stream closed with "
                            f"no result"
                        )
                    return out
                try:
                    return json.loads(resp.read().decode("utf-8", "replace"))
                except json.JSONDecodeError as e:
                    if self._stopped:
                        raise Stopped(f"{self.name}: stopped") from None
                    raise TransportError(
                        f"{self.name}: bad JSON response: {e}"
                    ) from e
        finally:
            self._retire(resp)

    def _http_error(self, e: urllib.error.HTTPError, msg: dict) -> dict:
        """Read the body before deciding what a 4xx means."""
        if 300 <= e.code < 400:
            # Refused, and named. urllib's own handler re-issues
            # the request to the new Location with every header but
            # the content ones as a GET with no body
            where = e.headers.get("Location", "") if e.headers else ""
            raise TransportError(
                f"{self.name}: the server redirected ({e.code}) to "
                f"{where or 'an unnamed location'}; an MCP endpoint is not "
                f"followed across hosts. Put the new address in mcp.json "
                f"if it is right."
            )
        raw = b""
        try:
            raw = e.read()
        except Exception:  # noqa: BLE001
            pass
        challenge = parse_challenge(
            ", ".join(e.headers.get_all("WWW-Authenticate") or [])
            if e.headers
            else ""
        )
        if e.code == 401:
            # A server with no token of its own whose challenge
            # names its metadata signs in
            signs_in = not self.token and bool(challenge.resource_metadata)
            raise CredentialsRefused(
                f"{self.name}: 401 — the server needs signing in. Sign in "
                f"with /mcp login {self.name}."
                if signs_in
                else f"{self.name}: 401 — the server refused the "
                f"credentials. Set a token with /mcp token {self.name}.",
                401,
                challenge,
                sign_in=signs_in,
            )
        if e.code == 403 and challenge.error == "insufficient_scope":
            raise ScopeRefused(
                f"{self.name}: 403 — the token's scopes are not enough"
                + (
                    f"; it asks for {challenge.scope}"
                    if challenge.scope
                    else ""
                ),
                challenge,
            )
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
            return parsed
        raise TransportError(
            f"{self.name}: HTTP {e.code} {e.reason} "
            f"{raw[:200].decode('utf-8', 'replace')}".strip()
        )

    # -- tool filtering ---------------------------------------------------

    def reject_tool(self, tool: dict) -> str:
        """Why this tool cannot be used over HTTP, or '' if it can."""
        try:
            header_annotations(tool.get("inputSchema") or {})
        except ValueError as e:
            return str(e)
        return ""

    def remember_schema(self, name: str, schema: dict) -> None:
        with self._lock:
            self.schemas[name] = schema
