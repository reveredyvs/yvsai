"""One connected MCP server: era detection, tool discovery, tool calls."""

from __future__ import annotations

import threading
import time

from yvsai.core import trace
from yvsai.mcp import protocol as P
from yvsai.mcp.http import HttpTransport
from yvsai.mcp.transport import (
    CredentialsRefused,
    ScopeRefused,
    StdioTransport,
    Transport,
    TransportError,
)

PROBE_TIMEOUT = 10.0
CALL_TIMEOUT = 120.0  # tool calls can be genuinely slow
LIST_TIMEOUT = 30.0
MAX_PAGES = 20  # a cursor that never terminates is a bug, not data


class MCPError(Exception):
    """Something went wrong that the user should see."""


class Client:
    def __init__(
        self,
        name: str,
        transport: Transport,
        call_timeout: float = CALL_TIMEOUT,
        asker=None,
    ):
        self.name = name
        self.transport = transport
        self.call_timeout = call_timeout
        self.asker = asker
        self.modern = True
        self.version = P.MODERN_VERSION
        self.server_info: dict = {}
        self.capabilities: dict = {}
        self.instructions = ""
        self.connected = False
        self.error = ""
        self.tools: list[dict] = []
        self.rejected: list[str] = []
        self._listed_at = 0.0
        self._ttl_ms = 0
        self._lock = threading.Lock()

    # -- low level --------------------------------------------------------

    def _rpc(
        self,
        method: str,
        params: dict | None = None,
        timeout: float = LIST_TIMEOUT,
    ) -> dict:
        rid = self.transport.next_id()
        msg = P.request(
            rid,
            method,
            params,
            modern=self.modern,
            version=self.version,
            capabilities=P.ASKING if self._card() else None,
        )
        resp = self.transport.send(msg, timeout=timeout)
        if not isinstance(resp, dict):
            raise MCPError(f"{self.name}: malformed response")
        err = resp.get("error")
        if isinstance(err, dict):
            raise P.RPCError(
                int(err.get("code", 0)),
                str(err.get("message", "")),
                err.get("data"),
            )
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    # -- connect ----------------------------------------------------------

    def connect(self) -> None:
        try:
            self.transport.start()
            if isinstance(self.transport, StdioTransport):
                self._probe_stdio()
            else:
                self._probe_http()
            self.connected = True
            self.error = ""
            trace.event(
                "mcp_connect",
                server=self.name,
                era=self._era(),
                version=self.version,
                info=self.server_info.get("name", ""),
            )
        except (TransportError, MCPError, P.RPCError) as e:
            self.error = str(e)
            self.connected = False
            trace.event("mcp_connect_failed", server=self.name, error=str(e))
            raise MCPError(str(e)) from e

    def _era(self) -> str:
        return "modern" if self.modern else "legacy"

    def _probe_stdio(self) -> None:
        try:
            result = self._rpc("server/discover", {}, timeout=PROBE_TIMEOUT)
        except P.RPCError as e:
            if not P.is_modern_error(e.code):
                self._go_legacy(restart=False)  # answered, just not modern
                return
            if e.code == P.UNSUPPORTED_VERSION:
                if not self._adopt_version(e.supported_versions()):
                    self._go_legacy(restart=False)
                    return
                result = self._rpc(
                    "server/discover", {}, timeout=PROBE_TIMEOUT
                )
            else:
                raise MCPError(f"{self.name}: {e}") from e
        except TransportError:
            # No answer at all.
            self._go_legacy(restart=True)
            return
        self._adopt_discover(result)

    def _probe_http(self) -> None:
        try:
            result = self._rpc("server/discover", {}, timeout=PROBE_TIMEOUT)
        except P.RPCError as e:
            if not P.is_modern_error(e.code):
                self._go_legacy(restart=False)
                return
            if e.code == P.UNSUPPORTED_VERSION:
                if not self._adopt_version(e.supported_versions()):
                    self._go_legacy(restart=False)
                    return
                result = self._rpc(
                    "server/discover", {}, timeout=PROBE_TIMEOUT
                )
            else:
                raise MCPError(f"{self.name}: {e}") from e
        except TransportError:
            self._go_legacy(restart=False)
            return
        self._adopt_discover(result)

    def _adopt_discover(self, result: dict) -> None:
        supported = [str(v) for v in (result.get("supportedVersions") or [])]
        if supported and not self._adopt_version(supported):
            # A server can implement `server/discover` while only
            # speaking legacy revisions. It answered, so it is not
            # an old server.
            self._go_legacy(restart=False)
            return
        self.capabilities = result.get("capabilities") or {}
        self.server_info = P.server_info(result)
        self.instructions = str(result.get("instructions") or "")
        self._ttl_ms = int(result.get("ttlMs") or 0)
        self._sync_http()

    def _adopt_version(self, supported: list[str]) -> bool:
        """Take the newest version both sides know."""
        if not supported:
            return self.modern
        for v in P.KNOWN_VERSIONS:
            if v in supported:
                self.version = v
                self.modern = v == P.MODERN_VERSION
                self._sync_http()
                return self.modern
        raise MCPError(
            f"{self.name} speaks only {', '.join(supported)}, which this "
            f"client does not know. Update yvsai, or the server."
        )

    def _go_legacy(self, restart: bool) -> None:
        if restart and isinstance(self.transport, StdioTransport):
            self.transport.note(
                "[probe timed out — restarting for legacy handshake]"
            )
            self.transport.close()
            self.transport.start()
        self.modern = False
        self.version = P.LEGACY_VERSION
        self._sync_http()
        self._initialize()

    def _initialize(self) -> None:
        try:
            result = self._rpc(
                "initialize",
                P.initialize_params(self.version),
                timeout=PROBE_TIMEOUT,
            )
        except P.RPCError as e:
            offered = e.supported_versions()
            if not offered:
                raise MCPError(f"{self.name}: initialize failed: {e}") from e
            self._adopt_version(offered)
            self.modern = False  # we are mid-handshake by definition
            self._sync_http()
            result = self._rpc(
                "initialize",
                P.initialize_params(self.version),
                timeout=PROBE_TIMEOUT,
            )
        agreed = str(result.get("protocolVersion") or self.version)
        if agreed not in P.KNOWN_VERSIONS:
            self.transport.note(f"[server chose unknown version {agreed}]")
        self.version = agreed
        self.modern = agreed == P.MODERN_VERSION
        self.capabilities = result.get("capabilities") or {}
        self.server_info = P.server_info(result)
        self.instructions = str(result.get("instructions") or "")
        self._sync_http()
        # Legacy servers may send nothing but pings until this arrives.
        self.transport.notify(P.notification("notifications/initialized"))

    def _sync_http(self) -> None:
        if isinstance(self.transport, HttpTransport):
            self.transport.modern = self.modern
            self.transport.version = self.version

    # -- tools ------------------------------------------------------------

    def fresh(self) -> bool:
        if not self._listed_at:
            return False
        if self._ttl_ms <= 0:
            return True
        return (time.time() - self._listed_at) * 1000 < self._ttl_ms

    def list_tools(self, force: bool = False) -> list[dict]:
        with self._lock:
            if self.tools and self.fresh() and not force:
                return self.tools
            tools: list[dict] = []
            rejected: list[str] = []
            cursor = None
            for _ in range(MAX_PAGES):
                params = {"cursor": cursor} if cursor else {}
                result = self._rpc("tools/list", params)
                self._ttl_ms = int(result.get("ttlMs") or 0)
                for spec in P.iter_tools(result):
                    why = getattr(
                        self.transport, "reject_tool", lambda _t: ""
                    )(spec)
                    if why:
                        rejected.append(f"{spec.get('name')}: {why}")
                        continue
                    schema = P.sanitize_schema(spec.get("inputSchema") or {})
                    spec = dict(spec, inputSchema=schema)
                    if isinstance(self.transport, HttpTransport):
                        self.transport.remember_schema(
                            str(spec["name"]), schema
                        )
                    tools.append(spec)
                cursor = result.get("nextCursor")
                if not cursor:
                    break
            else:
                rejected.append(f"stopped after {MAX_PAGES} pages of tools")
            self.tools, self.rejected = tools, rejected
            self._listed_at = time.time()
        for why in rejected:
            self.transport.note(f"[tool rejected] {why}")
        trace.event(
            "mcp_tools",
            server=self.name,
            count=len(tools),
            rejected=len(rejected),
        )
        return self.tools

    def _card(self):
        """The card door, where somebody is there to answer on it."""
        try:
            return self.asker() if self.asker is not None else None
        except Exception:  # noqa: BLE001
            return None

    def call_tool(
        self, name: str, arguments: dict, said: dict | None = None
    ) -> tuple[str, bool]:
        """Returns (text, ok)."""
        from yvsai.mcp import elicit

        base = {"name": name, "arguments": arguments or {}}
        params = dict(base)
        for rounds in range(elicit.MAX_ROUNDS + 1):
            try:
                result = self._rpc(
                    "tools/call", params, timeout=self.call_timeout
                )
            except P.RPCError as e:
                # A protocol error is about the request, not
                # the world. The model can sometimes fix it, so
                # it is worth returning verbatim.
                return (
                    f"error: {self.name}/{name} rejected the call: {e}",
                    False,
                )
            except (CredentialsRefused, ScopeRefused):
                raise
            except TransportError as e:
                return f"error: {e}", False
            if P.result_type(result) != "input_required":
                break
            if rounds == elicit.MAX_ROUNDS:
                return (
                    f"error: {self.name} kept asking for more before "
                    f"{name} could run, {rounds} times, and was not asked "
                    f"again.",
                    False,
                )
            params = dict(base)
            requests = result.get("inputRequests")
            if requests:
                answers = self._answer(name, arguments or {}, requests)
                if isinstance(answers, str):
                    return answers, False
                params["inputResponses"] = answers
                if said is not None:
                    said["accepted"] = True
            if "requestState" in result:
                params["requestState"] = result["requestState"]

        kind = P.result_type(result)
        if kind != "complete":
            return (
                f"error: {self.name}/{name} returned an unrecognised "
                f"result type {kind!r}.",
                False,
            )

        text = P.flatten_content(result)
        return text, not bool(result.get("isError"))

    def _answer(self, tool: str, arguments: dict, requests) -> dict | str:
        """The user's answers to every question the server put, keyed as it
        keyed them, or the sentence the model reads instead."""
        from yvsai.mcp import elicit

        if not isinstance(requests, dict):
            return (
                f"error: {self.name}/{tool} asked for input in a shape this "
                f"program cannot read, so it did not run."
            )
        keys = elicit.plain(", ".join(str(k) for k in requests), 120)
        card = self._card()
        requests = {
            k: (r if isinstance(r, dict) else {}) for k, r in requests.items()
        }
        for req in requests.values():
            method = req.get("method")
            params = req.get("params")
            mode = params.get("mode") if isinstance(params, dict) else None
            if (
                card is None
                or method != "elicitation/create"
                or not isinstance(params, dict)
                or (mode or "form") != "form"
            ):
                asked = elicit.plain(method or "unknown", 60)
                why = (
                    "nobody is at a terminal to answer it"
                    if card is None
                    else f"{asked} is not something this program answers"
                )
                return (
                    f"error: {self.name}/{tool} needs interactive input "
                    f"({keys}: {asked}), and {why}. Use a different "
                    f"approach, or tell the user."
                )
        out: dict = {}
        for key, req in requests.items():
            params = req["params"]
            got = elicit.ask(card, self.name, tool, arguments, params)
            trace.event(
                "mcp_elicit",
                server=self.name,
                tool=tool,
                key=elicit.plain(key, 40),
                shape=elicit.shape(params),
                outcome=got.outcome,
            )
            if got.response is None:
                return got.refusal
            out[key] = got.response
        return out

    # -- shutdown ---------------------------------------------------------

    def close(self) -> None:
        self.connected = False
        try:
            self.transport.close()
        except Exception:  # noqa: BLE001
            pass

    @property
    def alive(self) -> bool:
        return self.connected and self.transport.alive
