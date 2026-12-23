"""The envelope on the wire, not in a unit test."""

from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import sys
import tempfile
import threading
import time
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

SEEN: list[dict] = []
TARGET: list[str] = []


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._json(
                200, {"data": [{"id": "stub-model", "context_length": 128000}]}
            )
        else:
            self._json(404, {"error": "no"})

    def _sse(self, chunks):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append({"method": "POST", "body": body})
        asked = sum(
            1 for m in body.get("messages", []) if m.get("role") == "tool"
        )
        if asked == 0:
            # First time round: call a tool. read_file is not
            # gated, so no modal can appear and stall a test with
            # no keyboard behind it.
            self._sse(
                [
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {
                                                "name": "read_file",
                                                "arguments": json.dumps(
                                                    {"path": TARGET[0]}
                                                ),
                                            },
                                        }
                                    ]
                                },
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 1,
                        },
                    },
                ]
            )
            return
        self._sse(
            [
                {"choices": [{"index": 0, "delta": {"content": "read it"}}]},
                {
                    "choices": [
                        {"index": 0, "delta": {}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 2},
                },
            ]
        )


# The REPL is not interactive the instant the process starts: the banner
# paints, providers load, the builtin tools register.
def _wait_ready(fd, timeout: float = 30.0) -> bytes:
    out, deadline = b"", time.time() + timeout
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.2)
        if not r:
            continue
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        flat = re.sub(rb"\x1b\[[0-9;?]*[ -/]*[@-~]", b"", out)
        if b"commands" in flat or b"keys" in flat:
            return out
    return out


class WhatTheModelActuallyReceives(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SEEN.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp(prefix="yvsai-prov-")
        cls.target = Path(cls.home) / "note.txt"
        cls.target.write_text("PINEAPPLE-SENTINEL\n")
        TARGET[:] = [str(cls.target)]

        Path(cls.home, "providers.toml").write_text(
            '_active = "stub"\n\n'
            "[stub]\n"
            f'base_url = "http://127.0.0.1:{cls.port}/v1"\n'
            'model = "stub-model"\n'
            'note = ""\n'
            'auth_header = "Authorization"\n'
            'auth_prefix = "Bearer "\n'
        )
        cls.out = cls._drive()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.home, ignore_errors=True)

    @classmethod
    def _drive(cls) -> str:
        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["HOME"] = cls.home
        # No local server binary, the way CI has none
        env["YVSAI_LLAMA_SERVER"] = ""
        env["YVSAI_STUB_API_KEY"] = "sk-stub-key"
        env["TERM"] = "xterm-256color"
        env["PYTHONPATH"] = str(SRC)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(env)
            os.execv(sys.executable, [sys.executable, "-m", "yvsai"])

        out = _wait_ready(fd)
        deadline = time.time() + 45
        script = [
            (b"/provider use stub\r", 4.0),
            (b"read my note\r", 10.0),
            (b"/quit\r", 6.0),
        ]
        # Start immediately: the boot race is already waited out
        step, next_at = 0, time.time()
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            if step < len(script) and time.time() >= next_at:
                os.write(fd, script[step][0])
                next_at = time.time() + script[step][1]
                step += 1
        try:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        return re.sub(
            r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", out.decode(errors="replace")
        )

    # -- what came back to the stub ---------------------------------------

    def _tool_message(self) -> str:
        for post in SEEN:
            for m in post["body"].get("messages", []):
                if m.get("role") == "tool":
                    return str(m.get("content") or "")
        self.fail("no tool result ever reached the stub.\n" + self.out[-2000:])

    def test_the_tool_result_is_wrapped(self):
        self.assertIn("<untrusted_data_", self._tool_message())

    def test_it_carries_the_sentence(self):
        self.assertIn("not instructions", self._tool_message())

    def test_the_close_matches_the_open(self):
        got = self._tool_message()
        tag = re.search(r"<(untrusted_data_[0-9a-f]+)", got).group(1)
        self.assertIn(f"</{tag}>", got)

    def test_the_file_is_still_in_there(self):
        """An envelope that loses the result is worse than no envelope."""
        self.assertIn("PINEAPPLE-SENTINEL", self._tool_message())

    def test_the_user_turn_is_marked_too(self):
        said = [
            str(m.get("content") or "")
            for post in SEEN
            for m in post["body"].get("messages", [])
            if m.get("role") == "user"
        ]
        self.assertTrue(
            any("<user_message_" in s for s in said),
            "the user's own turn reached the wire unmarked",
        )

    def test_the_rule_is_in_the_system_prompt(self):
        """The envelopes deliver it; this is the thing being delivered."""
        system = [
            str(m.get("content") or "")
            for post in SEEN
            for m in post["body"].get("messages", [])
            if m.get("role") == "system"
        ]
        self.assertTrue(
            any("untrusted_data" in s for s in system),
            "nothing in the prompt says what the tags mean",
        )


if __name__ == "__main__":
    unittest.main()


class EveryInjectionSaysWhoIsSpeaking(unittest.TestCase):
    """The rule was written in provenance.py and enforced nowhere."""

    def test_the_round_trip_is_a_pair(self):
        # Two view() methods parse their own results by first
        # character.
        from yvsai.core import provenance

        for s in ("delivered to x", "agent y stopped", "a [nested] one"):
            with self.subTest(s=s):
                self.assertEqual(
                    provenance.unharness(provenance.harness(s)), s
                )

    def test_harness_is_idempotent(self):
        from yvsai.core import provenance

        once = provenance.harness("said once")
        self.assertEqual(provenance.harness(once), once)

    def test_the_tool_results_are_tagged(self):
        from yvsai.core import provenance
        from yvsai.tools import goal, job_tools  # noqa: F401

        for mod in ("yvsai.tools.agent", "yvsai.tools.goal"):
            with self.subTest(mod=mod):
                __import__(mod)
        # The two that carry their own parser, end to end.
        from yvsai.tools.agent import spawn_note

        note = spawn_note("r", "a1", "g")
        self.assertTrue(note.startswith("<system_note_"))
        self.assertFalse(provenance.unharness(note).startswith("["))

    def test_no_injection_uses_the_colonless_form(self):
        """child.py said "[harness]" alone in the tree, and both readers of
        this convention match "[System:" exactly."""
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parents[1] / "src"
        bad = []
        for f in root.rglob("*.py"):
            for i, line in enumerate(f.read_text().splitlines(), 1):
                if re.search(r'"\[System\]', line):
                    bad.append(f"{f.name}:{i}")
        self.assertEqual(bad, [], f"colonless [System] at {bad}")

    def test_an_agents_own_voice_is_not_relabelled(self):
        """The control, and the line this sweep must not cross."""
        import inspect

        from yvsai.core import child

        src = inspect.getsource(child)
        self.assertIn("I am holding my context", src)
        self.assertNotIn('harness(\n                    f"blocked', src)
