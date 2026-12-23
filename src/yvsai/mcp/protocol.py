"""MCP wire protocol: message shapes, version negotiation, result decoding."""

from __future__ import annotations

import json
from typing import Any
from collections.abc import Iterable

from yvsai import __version__

# Versions ------------------------------------------------------------------

MODERN_VERSION = "2026-07-28"
# What to offer a legacy server. The three legacy revisions differ in areas we
# do not use (elicitation, tasks, resource subscriptions).
LEGACY_VERSION = "2025-06-18"
KNOWN_LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
KNOWN_VERSIONS = (MODERN_VERSION,) + KNOWN_LEGACY

# Reserved _meta keys (modern era) ------------------------------------------

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

CLIENT_INFO = {"name": "yvsai", "version": __version__}

# What a request declares where nobody can answer a server's question and what
# a legacy handshake always declares.
CLIENT_CAPABILITIES: dict[str, Any] = {}

# What a modern request declares where a user can answer (`elicit.py`).
ASKING: dict[str, Any] = {"elicitation": {"form": {}}}

# Error codes ---------------------------------------------------------------

HEADER_MISMATCH = -32020
MISSING_CAPABILITY = -32021
UNSUPPORTED_VERSION = -32022

# Only these prove the peer understood the modern protocol. Everything else
# means legacy.
MODERN_ERRORS = (HEADER_MISMATCH, MISSING_CAPABILITY, UNSUPPORTED_VERSION)


def is_modern_error(code: int) -> bool:
    return code in MODERN_ERRORS


class RPCError(Exception):
    """A JSON-RPC error response, carried as an exception."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data

    def supported_versions(self) -> list[str]:
        """The versions named by an UnsupportedProtocolVersion error."""
        if isinstance(self.data, dict):
            got = self.data.get("supported") or self.data.get(
                "supportedVersions"
            )
            if isinstance(got, list):
                return [str(v) for v in got]
        return []


# Message construction ------------------------------------------------------


def request(
    rid: Any,
    method: str,
    params: dict | None = None,
    *,
    modern: bool = True,
    version: str = MODERN_VERSION,
    capabilities: dict | None = None,
) -> dict:
    """A JSON-RPC request, with the per-request `_meta` a modern server needs."""
    p = dict(params or {})
    if modern:
        meta = dict(p.get("_meta") or {})
        meta[META_VERSION] = version
        meta[META_CLIENT_CAPS] = (
            CLIENT_CAPABILITIES if capabilities is None else capabilities
        )
        meta[META_CLIENT_INFO] = CLIENT_INFO
        p["_meta"] = meta
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": p}


def notification(method: str, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "method": method, "params": params or {}}


def initialize_params(version: str = LEGACY_VERSION) -> dict:
    return {
        "protocolVersion": version,
        "capabilities": CLIENT_CAPABILITIES,
        "clientInfo": CLIENT_INFO,
    }


# Result decoding -----------------------------------------------------------


def result_type(result: dict) -> str:
    """`resultType` is required in the modern era and absent before it."""
    if not isinstance(result, dict):
        return "complete"
    return str(result.get("resultType") or "complete")


def server_info(result: dict) -> dict:
    """Self-reported, unverified, display only."""
    if not isinstance(result, dict):
        return {}
    meta = result.get("_meta")
    if isinstance(meta, dict) and isinstance(meta.get(META_SERVER_INFO), dict):
        return meta[META_SERVER_INFO]
    return (
        result.get("serverInfo")
        if isinstance(result.get("serverInfo"), dict)
        else {}
    )


MAX_BLOCK = 20_000


def flatten_content(result: dict, limit: int = MAX_BLOCK) -> str:
    """Turn a CallToolResult into the plain text a model can read."""
    out: list[str] = []
    for block in result.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            out.append(str(block.get("text", "")))
        elif kind in ("image", "audio"):
            mime = block.get("mimeType") or kind
            n = len(str(block.get("data") or "")) * 3 // 4
            out.append(f"[{kind}: {mime}, {n} bytes — not shown]")
        elif kind == "resource_link":
            desc = block.get("description") or block.get("name") or ""
            out.append(f"[resource] {block.get('uri', '')} {desc}".rstrip())
        elif kind == "resource":
            res = block.get("resource") or {}
            if res.get("text") is not None:
                out.append(f"[{res.get('uri', 'resource')}]\n{res['text']}")
            else:
                out.append(
                    f"[resource] {res.get('uri', '')} "
                    f"({res.get('mimeType', 'binary')})"
                )

    # structuredContent duplicates the text block by convention, so it is
    # only worth emitting when the server sent nothing readable.
    if not out and result.get("structuredContent") is not None:
        out.append(json.dumps(result["structuredContent"])[:limit])

    text = "\n".join(s for s in out if s)
    if len(text) > limit:
        text = text[:limit] + f"\n… truncated at {limit} characters"
    return text or "(the tool returned no content)"


# Schema handling -----------------------------------------------------------

MAX_SCHEMA_DEPTH = 12


def sanitize_schema(schema: Any, depth: int = 0) -> dict:
    """Make a server's inputSchema safe to hand to a model's tool caller."""
    if depth > MAX_SCHEMA_DEPTH or not isinstance(schema, dict):
        return {"type": "object"}
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "$ref" and isinstance(v, str) and "://" in v:
            continue  # external reference: never fetched
        if isinstance(v, dict):
            out[k] = sanitize_schema(v, depth + 1)
        elif isinstance(v, list):
            out[k] = [
                sanitize_schema(x, depth + 1) if isinstance(x, dict) else x
                for x in v[:200]
            ]
        else:
            out[k] = v
    if out.get("type") is None and depth == 0:
        out["type"] = "object"
    return out


def one_line(text: Any, width: int = 90) -> str:
    """A description squeezed to a single line, for the cheap tool index."""
    s = " ".join(str(text or "").split())
    return s if len(s) <= width else s[: width - 1] + "…"


def valid_tool_name(name: Any) -> bool:
    s = str(name or "")
    return (
        bool(s) and len(s) <= 128 and all(c.isalnum() or c in "_-." for c in s)
    )


def iter_tools(result: dict) -> Iterable[dict]:
    for t in result.get("tools") or []:
        if isinstance(t, dict) and valid_tool_name(t.get("name")):
            yield t
