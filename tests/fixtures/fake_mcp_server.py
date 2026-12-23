#!/usr/bin/env python3
"""A real MCP server, badly behaved on request."""

import json
import os
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "modern"
MODERN = "2026-07-28"
LEGACY = "2025-06-18"

TOOLS = [
    {
        "name": "echo",
        "description": "Echo the given text back to the caller",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "explode",
        "description": "Always reports a tool execution error",
        "inputSchema": {"type": "object", "additionalProperties": False},
    },
    {
        "name": "needs_input",
        "description": "Asks the client for input",
        "inputSchema": {"type": "object", "additionalProperties": False},
    },
]


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def ok(rid, payload, modern):
    if modern:
        payload = dict(payload, resultType="complete")
    send({"jsonrpc": "2.0", "id": rid, "result": payload})


def err(rid, code, message, data=None):
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    send({"jsonrpc": "2.0", "id": rid, "error": e})


def call(rid, params, modern):
    name = (params or {}).get("name")
    args = (params or {}).get("arguments") or {}
    if name == "echo":
        ok(
            rid,
            {
                "content": [
                    {"type": "text", "text": str(args.get("text", ""))}
                ],
                "isError": False,
            },
            modern,
        )
    elif name == "explode":
        ok(
            rid,
            {
                "content": [{"type": "text", "text": "the tool failed"}],
                "isError": True,
            },
            modern,
        )
    elif name == "needs_input":
        send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "resultType": "input_required",
                    "inputRequests": {
                        "who": {"method": "elicitation/create", "params": {}}
                    },
                    "requestState": "x",
                },
            }
        )
    elif name in ASKING:
        ASKING[name](rid, params, args, modern)
    else:
        err(rid, -32602, f"Unknown tool: {name}")


# Tools that ask the user something before they act, the way the Gmail server
# asks before it reads a thread
CAPS = "io.modelcontextprotocol/clientCapabilities"
SCHEMAS = {
    "none": {"type": "object", "properties": {}},
    "fields": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "Name"},
            "count": {"type": "integer", "minimum": 1, "maximum": 5},
        },
        "required": ["name"],
    },
    # A yes-or-no the server asks with no default, the shape a confirmation
    # with one more question in it takes.
    "box": {
        "type": "object",
        "properties": {
            "archive": {"type": "boolean", "title": "Archive it too"},
        },
        "required": ["archive"],
    },
}
CALLS = {"confirm": 0}

# Listed only where a test boots the real program and the model has to find
# them: `FAKE_MCP_LIST_ASKING=1` in the server's mcp.json `env`.
LISTED_ASKING = [
    {
        "name": "confirm",
        "description": "Asks the user before it acts",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "schema": {"type": "string"},
            },
        },
    },
    {
        "name": "count",
        "description": "How many times confirm was called",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _asks(params) -> bool:
    meta = (params or {}).get("_meta") or {}
    return "elicitation" in (meta.get(CAPS) or {})


def _input_required(rid, requests=None, state=None):
    result = {"resultType": "input_required"}
    if requests is not None:
        result["inputRequests"] = requests
    if state is not None:
        result["requestState"] = state
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def _form(message, schema="none"):
    return {
        "method": "elicitation/create",
        "params": {
            "mode": "form",
            "message": message,
            "requestedSchema": SCHEMAS[schema],
        },
    }


def _text(rid, text, modern, error=False):
    ok(
        rid,
        {"content": [{"type": "text", "text": text}], "isError": error},
        modern,
    )


def confirm(rid, params, args, modern):
    CALLS["confirm"] += 1
    answers = params.get("inputResponses")
    if answers is None:
        if not _asks(params):
            return _text(
                rid,
                "Action could not be completed. This action requires user "
                "confirmation, which this client does not support. Use a "
                "client that supports form elicitation to perform this "
                "action.",
                modern,
                error=True,
            )
        return _input_required(
            rid,
            {
                "confirm": _form(
                    args.get("message", "Read this thread?"),
                    args.get("schema", "none"),
                )
            },
            "s1",
        )
    if params.get("requestState") != "s1":
        return _text(rid, "state lost", modern, error=True)
    got = answers.get("confirm") or {}
    if got.get("action") != "accept":
        return _text(rid, f"declined: {got.get('action')}", modern, error=True)
    content = json.dumps(got.get("content", {}), sort_keys=True)
    _text(rid, f"confirmed {content}", modern)


def count(rid, params, args, modern):
    _text(rid, str(CALLS["confirm"]), modern)


def state_only(rid, params, args, modern):
    # Load shedding: no question, only "ask me again", and a retry that
    # must carry no inputResponses.
    state = params.get("requestState")
    if state is None:
        return _input_required(rid, state="later")
    _text(rid, f"after {state} {sorted(params)}", modern)


def ask_forever(rid, params, args, modern):
    _input_required(rid, {"again": _form("Once more?")}, "again")


def sample(rid, params, args, modern):
    _input_required(
        rid,
        {
            "s": {
                "method": "sampling/createMessage",
                "params": {"messages": [], "maxTokens": 10},
            }
        },
    )


def two(rid, params, args, modern):
    answers = params.get("inputResponses")
    if answers is None:
        return _input_required(
            rid, {"a": _form("First?"), "b": _form("Second?")}
        )
    _text(
        rid,
        json.dumps(
            {k: v.get("action") for k, v in answers.items()}, sort_keys=True
        ),
        modern,
    )


ASKING = {
    "confirm": confirm,
    "count": count,
    "state_only": state_only,
    "ask_forever": ask_forever,
    "sample": sample,
    "two": two,
}


def main():
    modern = MODE in ("modern", "dual", "noisy", "stall")
    if MODE == "noisy":
        # Servers really do print banners on stdout. It must not desync
        # us.
        sys.stdout.write("starting fake server, please wait\n")
        sys.stdout.flush()
        sys.stderr.write("fake: listening on stdio\n")
        sys.stderr.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, rid = msg.get("method"), msg.get("id")
        if rid is None:
            if method == "notifications/cancelled":
                params = msg.get("params") or {}
                sys.stderr.write(
                    f"cancelled {params.get('requestId')} "
                    f"reason={params.get('reason')}\n"
                )
                sys.stderr.flush()
            continue  # a notification; nothing to answer

        if method == "server/discover":
            if MODE == "legacy":
                err(rid, -32601, "Method not found")
                continue
            if MODE == "silent":
                continue  # never answers: client must adapt
            if MODE == "oldversion":
                err(
                    rid,
                    -32022,
                    "Unsupported protocol version",
                    {
                        "supported": ["2025-11-25", "2025-06-18"],
                        "requested": MODERN,
                    },
                )
                continue
            ok(
                rid,
                {
                    "supportedVersions": [MODERN],
                    "capabilities": {"tools": {}},
                    "instructions": "a fake server",
                    "_meta": {
                        "io.modelcontextprotocol/serverInfo": {
                            "name": "fake",
                            "version": "1.0",
                        }
                    },
                },
                True,
            )
            modern = True

        elif method == "initialize":
            if MODE == "modern":
                err(rid, -32601, "This server speaks only 2026-07-28")
                continue
            modern = False
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": LEGACY,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "fake", "version": "1.0"},
                    },
                }
            )

        elif method == "tools/list":
            if MODE == "die":
                sys.exit(0)
            if MODE == "noisy":
                # A progress notification and a reply to an id
                # nobody awaits.
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {"progress": 1},
                    }
                )
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": 99999,
                        "result": {"resultType": "complete"},
                    }
                )
            listed = TOOLS + (
                LISTED_ASKING
                if os.environ.get("FAKE_MCP_LIST_ASKING") == "1"
                else []
            )
            ok(rid, {"tools": listed, "ttlMs": 0}, modern)

        elif method == "tools/call":
            if MODE == "stall":
                # Accepted and never answered: a server that is
                # thinking, which from the client is
                # indistinguishable from one that has hung.
                continue
            call(rid, msg.get("params"), modern)

        else:
            err(rid, -32601, f"Method not found: {method}")


if __name__ == "__main__":
    try:
        main()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
