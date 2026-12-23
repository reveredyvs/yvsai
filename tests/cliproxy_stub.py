"""A stand-in for the subscription proxy (CLIProxyAPI), in-process."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# The sign-in endpoint word -> the kind its accounts are filed under.
KINDS = {
    "anthropic": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "xai": "xai",
    "kimi": "kimi",
    "devin": "devin",
    "meta": "meta",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Proxy:
    """Start with `Proxy(api_key, password)`, read `.origin`, `.stop()`."""

    def __init__(self, api_key: str = "k", password: str = "m") -> None:
        self.api_key = api_key
        self.password = password
        self.pending: dict[str, str] = {}  # state -> endpoint word
        self.done: set[str] = set()
        self.files: list[dict] = []
        self.models = [
            {
                "id": "claude-opus-5",
                "object": "model",
                "owned_by": "anthropic",
            },
            {"id": "gpt-6-astra", "object": "model", "owned_by": "openai"},
        ]
        self.seen: list[tuple[str, str]] = []  # (method, path?query)
        self.webui: list[bool] = []
        self._n = 0
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _manager(self) -> bool:
                got = self.headers.get("X-Management-Key") or ""
                auth = self.headers.get("Authorization") or ""
                if auth.startswith("Bearer "):
                    got = got or auth[7:]
                if not got:
                    self._send(401, {"error": "missing management key"})
                    return False
                if got != stub.password:
                    self._send(401, {"error": "invalid management key"})
                    return False
                return True

            def do_GET(self):  # noqa: N802
                stub.seen.append(("GET", self.path))
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                if u.path == "/v1/models":
                    if self.headers.get("Authorization") != (
                        f"Bearer {stub.api_key}"
                    ):
                        self._send(401, {"error": "Missing API key"})
                        return
                    self._send(200, {"data": stub.models, "object": "list"})
                    return
                if not u.path.startswith("/v0/management/"):
                    self._send(404, {"error": "not found"})
                    return
                if not self._manager():
                    return
                tail = u.path[len("/v0/management/") :]
                if tail.endswith("-auth-url"):
                    word = tail[: -len("-auth-url")]
                    if word not in KINDS:
                        self._send(404, {"error": "not found"})
                        return
                    stub._n += 1
                    state = f"state{stub._n:040d}"
                    stub.pending[state] = word
                    stub.webui.append(
                        (q.get("is_webui") or [""])[0] in ("1", "true")
                    )
                    if word == "kimi":
                        self._send(
                            200,
                            {
                                "expires_in": 1800,
                                "flow": "device",
                                "state": state,
                                "status": "ok",
                                "url": "https://kimi.example/device"
                                "?user_code=2ZWR-B9AN",
                                "user_code": "2ZWR-B9AN",
                            },
                        )
                        return
                    self._send(
                        200,
                        {
                            "state": state,
                            "status": "ok",
                            "url": f"https://{word}.example/authorize"
                            f"?state={state}",
                        },
                    )
                    return
                if tail == "get-auth-status":
                    state = (q.get("state") or [""])[0]
                    if state in stub.done:
                        self._send(200, {"status": "ok"})
                    elif state in stub.pending:
                        self._send(200, {"status": "wait"})
                    else:
                        self._send(
                            200,
                            {
                                "error": "unknown or expired state",
                                "status": "error",
                            },
                        )
                    return
                if tail == "auth-files":
                    self._send(200, {"files": stub.files})
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self):  # noqa: N802
                stub.seen.append(("POST", self.path))
                u = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = None
                if u.path != "/v0/management/oauth-callback":
                    self._send(404, {"error": "not found"})
                    return
                if not self._manager():
                    return
                if not isinstance(body, dict):
                    self._send(
                        400, {"status": "error", "error": "invalid body"}
                    )
                    return
                raw = str(body.get("redirect_url") or "")
                parts = urlsplit(raw)
                if raw and not parts.scheme:
                    self._send(
                        400,
                        {"error": "invalid redirect_url", "status": "error"},
                    )
                    return
                qq = parse_qs(parts.query)
                state = (qq.get("state") or [""])[0]
                if not state:
                    self._send(
                        400, {"error": "state is required", "status": "error"}
                    )
                    return
                if state not in stub.pending:
                    self._send(
                        404,
                        {
                            "error": "unknown or expired state",
                            "status": "error",
                        },
                    )
                    return
                word = stub.pending.pop(state)
                stub.done.add(state)
                kind = KINDS[word]
                stub.files.append(
                    {
                        "name": f"{kind}-you@example.com.json",
                        "provider": kind,
                        "type": kind,
                        "email": "you@example.com",
                        "label": "you@example.com",
                        "status": "active",
                        "status_message": "",
                        "disabled": False,
                        "unavailable": False,
                    }
                )
                self._send(200, {"status": "ok"})

            def do_DELETE(self):  # noqa: N802
                stub.seen.append(("DELETE", self.path))
                u = urlsplit(self.path)
                if u.path != "/v0/management/auth-files":
                    self._send(404, {"error": "not found"})
                    return
                if not self._manager():
                    return
                name = (parse_qs(u.query).get("name") or [""])[0]
                left = [f for f in stub.files if f["name"] != name]
                if len(left) == len(stub.files):
                    self._send(404, {"error": "auth file not found"})
                    return
                stub.files = left
                self._send(200, {"status": "ok"})

        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.port}"

    def finish_in_browser(self, word: str = "anthropic") -> None:
        """The return caught by the proxy itself: the user's browser on this
        machine reached its callback port."""
        for state, w in list(self.pending.items()):
            if w == word:
                self.pending.pop(state)
                self.done.add(state)
                kind = KINDS[word]
                self.files.append(
                    {
                        "name": f"{kind}-you@example.com.json",
                        "provider": kind,
                        "email": "you@example.com",
                        "status": "active",
                        "disabled": False,
                    }
                )

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
