"""A real child whose plugin type keeps memory saves a page of its own."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.pluginrig import Rig

ROOT = Path(__file__).resolve().parents[1]

BODIES: list[dict] = []

SCRIBE = (
    "---\ndescription: keeps notes on the parser\nmemory: project\n"
    "---\nYou keep notes on how the parser is laid out.\n"
)


def _stream(handler, chunks: list[dict]) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Connection", "close")
    handler.end_headers()
    for c in chunks:
        handler.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
        handler.wfile.flush()
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


def _done(finish: str) -> dict:
    return {
        "choices": [{"delta": {}, "finish_reason": finish, "index": 0}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 2},
    }


class _Scribe(BaseHTTPRequestHandler):
    """Saves one page when the tool is offered and nothing has answered it yet;
    says it is done after."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps({"data": [{"id": "stub"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        BODIES.append(body)
        msgs = body.get("messages") or []
        names = [t["function"]["name"] for t in body.get("tools") or []]
        answered = any(m.get("role") == "tool" for m in msgs)
        if "memory_write" in names and not answered:
            args = {
                "kind": "project",
                "tier": "durable",
                "name": "parser-layout",
                "description": "How the parser is laid out",
                "body": (
                    "The parser lives in src/p.py.\n\n"
                    "Why: read it on this run.\n\nApply: start there."
                ),
            }
            call = {
                "index": 0,
                "id": "w1",
                "type": "function",
                "function": {
                    "name": "memory_write",
                    "arguments": json.dumps(args),
                },
            }
            _stream(
                self,
                [
                    {
                        "choices": [
                            {"delta": {"tool_calls": [call]}, "index": 0}
                        ]
                    },
                    _done("tool_calls"),
                ],
            )
            return
        _stream(
            self,
            [
                {"choices": [{"delta": {"content": "noted"}, "index": 0}]},
                _done("stop"),
            ],
        )


class ARealChildSavesItsOwnPage(Rig):
    def setUp(self):
        super().setUp()
        BODIES.clear()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Scribe)
        port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        env = mock.patch.dict(os.environ, {"PYTHONPATH": str(ROOT / "src")})
        env.start()
        self.addCleanup(env.stop)
        from yvsai.store import config_io

        config_io.save(
            self.paths.providers_file(),
            {
                "stub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        self.install(extra={"agents/scribe.md": SCRIBE})
        from yvsai.core import agents
        from yvsai.store import agent_types
        from yvsai.tools import agent as agent_tools

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="the main conversation", depth=0)
        agents.set_self(self.root)
        self.out = agent_tools.AgentSpawn().run(
            role="a careful note-taker",
            goal="note how the parser is laid out",
            done_when="a page says it",
            report="the page's name",
            type="p:scribe",
        )
        kids = agents.children_of(self.root.id)
        self.assertTrue(kids, self.out)
        self.kid = kids[0]
        self.addCleanup(agents.kill, self.kid.id)
        deadline = time.time() + 180
        while time.time() < deadline:
            st = agents.read_status(self.kid.id)
            if st.get("state") in ("finished", "failed") or agents.asleep(st):
                break
            time.sleep(0.3)
        self.inbox = agents.take_inbox(self.root.id)

    def _log(self) -> str:
        from yvsai.core import agents

        try:
            return agents.log_file(self.kid.id).read_text(errors="replace")
        except OSError:
            return "(no log)"

    def test_the_whole_road(self):
        from yvsai.core import agent_memory, agents
        from yvsai.store.memory_pages import Memory

        log = self._log()
        first = BODIES[0] if BODIES else {}
        names = [t["function"]["name"] for t in first.get("tools") or []]
        with self.subTest("offered the write tool"):
            self.assertIn("memory_write", names, log)
        with self.subTest("told of its own memory"):
            system = json.dumps(first.get("messages", [])[:1])
            self.assertIn("YOUR OWN MEMORY", system, log)
        page_file = (
            self.paths.project_memory_dir(self.scope)
            / "pages"
            / "parser-layout.md"
        )
        with self.subTest("the page is in the project's store"):
            self.assertTrue(page_file.exists(), log)
        mem = Memory(
            global_dir=self.paths.global_memory_dir(),
            project_dir=self.paths.project_memory_dir(self.scope),
            index_path=self.paths.memory_index_file(self.scope),
            scope=self.scope,
        )
        self.addCleanup(mem.close)
        page = mem.read("parser-layout")
        with self.subTest("signed with the agent's name and its type"):
            self.assertIsNotNone(page, log)
            self.assertEqual(
                page.meta.get("author"), f"agent {self.kid.name}", log
            )
            self.assertEqual(page.meta.get("agent_type"), "p:scribe")
        with self.subTest("the terminal takes it up to announce"):
            rows = agent_memory.take_new(self.root.id, {})
            self.assertEqual([r["slug"] for r in rows], ["parser-layout"])
        with self.subTest("the report's tag counts it"):
            self.assertTrue(self.inbox, log)
            tags = " ".join(agents.envelope(r) for r in self.inbox)
            self.assertIn('pages="1"', tags)


if __name__ == "__main__":
    import unittest

    sys.path.insert(0, str(ROOT / "src"))
    unittest.main()
