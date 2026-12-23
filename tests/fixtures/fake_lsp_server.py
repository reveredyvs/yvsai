"""A tiny language server for the tests: stdio, Content-Length framing."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

ARGS = sys.argv[1:]
LOG = os.environ.get("FAKE_LSP_LOG", "")
OUT = sys.stdout.buffer
IN = sys.stdin.buffer
LOCK = threading.Lock()
DOCS: dict[str, str] = {}


def log(msg: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg) + "\n")


def send(msg: dict) -> None:
    body = json.dumps(msg).encode()
    with LOCK:
        OUT.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        OUT.flush()


def read() -> dict | None:
    length = None
    while True:
        line = IN.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    return json.loads(IN.read(length))


def diagnostics(uri: str, version) -> None:
    out = []
    for n, line in enumerate(DOCS.get(uri, "").splitlines()):
        for word, sev in (
            ("UNRESOLVED", 1),
            ("ERROR", 1),
            ("WARN", 2),
            ("INFO", 3),
        ):
            at = line.find(word)
            if at >= 0:
                message = f"{word.lower()} on line {n + 1}"
                if word == "UNRESOLVED":
                    message = f'Import "pkg{n + 1}" could not be resolved'
                out.append(
                    {
                        "range": {
                            "start": {"line": n, "character": at},
                            "end": {"line": n, "character": at + len(word)},
                        },
                        "severity": sev,
                        "source": "fake",
                        "message": message,
                    }
                )
    params = {"uri": uri, "diagnostics": out}
    if version is not None:
        params["version"] = version
    send(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": params,
        }
    )


def word_at(uri: str, pos: dict) -> str:
    lines = DOCS.get(uri, "").splitlines()
    if pos["line"] >= len(lines):
        return ""
    line = lines[pos["line"]]
    for m in re.finditer(r"\w+", line):
        if m.start() <= pos["character"] <= m.end():
            return m.group(0)
    return ""


def where(uri: str, n: int, start: int, end: int) -> dict:
    return {
        "uri": uri,
        "range": {
            "start": {"line": n, "character": start},
            "end": {"line": n, "character": end},
        },
    }


def answer(msg: dict):
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        if "--slow-init" in ARGS:
            time.sleep(2.0)
        if "--noise" in ARGS:
            OUT.write(b"hello from a server that prints\n")
            OUT.flush()
        return {
            "capabilities": {
                "textDocumentSync": 1,
                "definitionProvider": True,
                "referencesProvider": True,
                "hoverProvider": True,
            },
            "serverInfo": {"name": "fake"},
        }
    if method == "shutdown":
        return None
    doc = (params.get("textDocument") or {}).get("uri", "")
    word = word_at(doc, params.get("position") or {"line": 0, "character": 0})
    if method == "textDocument/hover":
        if "--deaf-hover" in ARGS:
            return ...
        if not word:
            return None
        return {
            "contents": {
                "kind": "markdown",
                "value": f"**{word}** — a hover for the tests",
            }
        }
    if method == "textDocument/definition":
        for n, line in enumerate(DOCS.get(doc, "").splitlines()):
            at = line.find(f"def {word}")
            if word and at >= 0:
                return [where(doc, n, at + 4, at + 4 + len(word))]
        return []
    if method == "textDocument/references":
        out = []
        for n, line in enumerate(DOCS.get(doc, "").splitlines()):
            for m in re.finditer(rf"\b{re.escape(word)}\b", line):
                out.append(where(doc, n, m.start(), m.end()))
        return out
    return None


def main() -> None:
    while True:
        msg = read()
        if msg is None:
            return
        log(msg)
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if "id" in msg and not method:
            continue  # an answer to a question of ours
        if "id" in msg:
            result = answer(msg)
            if result is not ...:
                send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            continue
        if method == "initialized" and "--ask-config" in ARGS:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": "cfg-1",
                    "method": "workspace/configuration",
                    "params": {"items": [{"section": "fake"}]},
                }
            )
        if method == "exit":
            sys.exit(0)
        if method in ("textDocument/didOpen", "textDocument/didChange"):
            td = params["textDocument"]
            if method == "textDocument/didOpen":
                DOCS[td["uri"]] = td["text"]
            else:
                DOCS[td["uri"]] = params["contentChanges"][-1]["text"]
                if "--crash-once" in ARGS:
                    mark = ARGS[ARGS.index("--crash-once") + 1]
                    if not os.path.exists(mark):
                        open(mark, "w").close()
                        os._exit(3)
            version = td.get("version")
            if "--slow-diagnostics" in ARGS:
                threading.Timer(2.0, diagnostics, (td["uri"], version)).start()
            else:
                diagnostics(td["uri"], version)


if __name__ == "__main__":
    log(
        {
            "method": "_started",
            "cwd": os.getcwd(),
            "VIRTUAL_ENV": os.environ.get("VIRTUAL_ENV", ""),
            "PATH": os.environ.get("PATH", ""),
        }
    )
    main()
