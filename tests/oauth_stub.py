"""An authorization server and an MCP server in this process, one origin, the
shape Notion, Linear and Sentry answer with. Nothing in the suite registers at
a real server: that is a write to a third party (the sign-in design, decision
of the same day).
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer


class Stub:
    def __init__(
        self,
        *,
        prm: str = "path",  # path | root | header-only | none
        challenge: bool = True,
        dcr: bool = True,
        as_meta: dict | None = None,
        iss_in_response: str | None = "",  # "" is the real issuer
        rotate: bool = True,
        scopes: list[str] | None = None,
    ):
        from tests.test_mcp_http import _handler

        self.registered: list[dict] = []
        self.authorized: list[dict] = []
        self.token_calls: list[dict] = []
        self.codes: dict[str, dict] = {}
        self.live: set[str] = set()
        self.refresh: dict[str, str] = {}  # refresh token -> scope
        self.n = 0
        stub = self
        base = _handler("legacy", {})

        class H(base):
            def _json(self, code, payload, headers=None):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _form(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode()
                if "json" in (self.headers.get("Content-Type") or ""):
                    return json.loads(raw or "{}")
                return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}

            def do_GET(self):
                path, _, query = self.path.partition("?")
                q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
                if path in stub.redirects:
                    self.send_response(302)
                    self.send_header("Location", stub.redirects[path])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if path == stub.prm_path() and stub._prm != "none":
                    return self._json(200, stub.prm_doc())
                if path == "/.well-known/oauth-authorization-server":
                    return self._json(200, stub.as_doc())
                if path == "/authorize":
                    stub.authorized.append(q)
                    code = f"code-{len(stub.authorized)}"
                    stub.codes[code] = q
                    back = {"code": code, "state": q.get("state", "")}
                    iss = (
                        stub.issuer
                        if iss_in_response == ""
                        else iss_in_response
                    )
                    if iss is not None:
                        back["iss"] = iss
                    loc = (
                        q["redirect_uri"] + "?" + urllib.parse.urlencode(back)
                    )
                    self.send_response(302)
                    self.send_header("Location", loc)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self):
                path = self.path.partition("?")[0]
                if path == "/register":
                    if not stub._dcr:
                        return self._json(404, {"error": "no"})
                    body = self._form()
                    stub.registered.append(body)
                    return self._json(
                        201,
                        {
                            "client_id": f"client-{len(stub.registered)}",
                            **{
                                k: body[k]
                                for k in ("redirect_uris",)
                                if k in body
                            },
                        },
                    )
                if path == "/token":
                    return self._token(self._form())
                if path == "/mcp":
                    auth = self.headers.get("Authorization") or ""
                    if auth.removeprefix("Bearer ") not in stub.live:
                        n = int(self.headers.get("Content-Length") or 0)
                        self.rfile.read(n)
                        h = {}
                        if challenge:
                            bits = []
                            if stub._prm in ("path", "header-only", "root"):
                                bits.append(
                                    f'resource_metadata="{stub.base}{stub.prm_path()}"'
                                )
                            if scopes:
                                bits.append(f'scope="{" ".join(scopes)}"')
                            h["WWW-Authenticate"] = "Bearer " + ", ".join(bits)
                        return self._json(401, {"error": "unauthorized"}, h)
                    return super().do_POST()
                self._json(404, {"error": "not found"})

            def _token(self, f: dict):
                stub.token_calls.append(f)
                if stub.token_stall:
                    time.sleep(stub.token_stall)
                if stub.token_status:
                    return self._json(stub.token_status, {})
                if stub.token_error:
                    code = 401 if stub.token_error == "invalid_client" else 400
                    return self._json(code, {"error": stub.token_error})
                if f.get("grant_type") == "authorization_code":
                    asked = stub.codes.pop(f.get("code", ""), None)
                    if asked is None:
                        return self._json(400, {"error": "invalid_grant"})
                    want = asked.get("code_challenge", "")
                    got = (
                        base64.urlsafe_b64encode(
                            hashlib.sha256(
                                f.get("code_verifier", "").encode()
                            ).digest()
                        )
                        .rstrip(b"=")
                        .decode()
                    )
                    if got != want or f.get("resource") != asked.get(
                        "resource"
                    ):
                        return self._json(400, {"error": "invalid_grant"})
                    return self._json(200, stub.mint(asked.get("scope", "")))
                if f.get("grant_type") == "refresh_token":
                    rt = f.get("refresh_token", "")
                    if rt not in stub.refresh:
                        return self._json(400, {"error": "invalid_grant"})
                    scope = stub.refresh[rt]
                    if rotate:
                        del stub.refresh[rt]
                    return self._json(
                        200, stub.mint(scope, refresh=rotate, old=rt)
                    )
                return self._json(400, {"error": "unsupported_grant_type"})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.issuer = self.base
        self.url = self.base + "/mcp"
        self._prm = prm
        self._dcr = dcr
        self._as_meta = as_meta or {}
        self._scopes = scopes
        self.token_error = ""
        self.token_status = 0
        self.token_stall = 0.0
        self.redirects: dict[str, str] = {}
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    def prm_path(self) -> str:
        return {
            "path": "/.well-known/oauth-protected-resource/mcp",
            "header-only": "/meta/prm.json",
        }.get(self._prm, "/.well-known/oauth-protected-resource")

    def prm_doc(self) -> dict:
        doc = {"resource": self.url, "authorization_servers": [self.issuer]}
        if self._scopes is None:
            doc["scopes_supported"] = ["read", "write"]
        return doc

    def as_doc(self) -> dict:
        doc = {
            "issuer": self.issuer,
            "authorization_endpoint": self.base + "/authorize",
            "token_endpoint": self.base + "/token",
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "grant_types_supported": ["authorization_code", "refresh_token"],
        }
        if self._dcr:
            doc["registration_endpoint"] = self.base + "/register"
        doc.update(self._as_meta)
        return {k: v for k, v in doc.items() if v is not None}

    def mint(self, scope: str, refresh: bool = True, old: str = "") -> dict:
        self.n += 1
        at = f"at-{self.n}"
        self.live.add(at)
        out = {
            "access_token": at,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": scope,
        }
        if refresh:
            rt = f"rt-{self.n}"
            self.refresh[rt] = scope
            out["refresh_token"] = rt
        elif old:
            self.refresh[old] = scope
        return out

    def expire_all(self):
        """Every access token stops working, as an hour going by does."""
        self.live.clear()


def browse(url: str) -> None:
    """Play the browser: follow the authorize link to the callback."""
    urllib.request.urlopen(url, timeout=10).read()


def landing(url: str) -> str:
    """The address a browser would end on, without visiting it."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        opener.open(url, timeout=10)
    except urllib.error.HTTPError as e:
        return e.headers["Location"]
    raise AssertionError("the authorize link did not redirect")
