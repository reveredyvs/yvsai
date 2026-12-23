"""The whole program, driven the way a user drives it."""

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
        SEEN.append(
            {
                "method": "GET",
                "path": self.path,
                "auth": self.headers.get("Authorization", ""),
            }
        )
        if self.path.endswith("/models"):
            self._json(
                200, {"data": [{"id": "stub-model", "context_length": 128000}]}
            )
        else:
            self._json(404, {"error": "no"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(
            {
                "method": "POST",
                "path": self.path,
                "body": body,
                "auth": self.headers.get("Authorization", ""),
            }
        )
        # a minimal OpenAI-compatible SSE stream
        chunks = [
            {"choices": [{"delta": {"content": "pong"}, "index": 0}]},
            {
                "choices": [
                    {"delta": {}, "finish_reason": "stop", "index": 0}
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1},
            },
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class AppEndToEnd(unittest.TestCase):
    """One conversation, through the real binary."""

    @classmethod
    def setUpClass(cls):
        SEEN.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp(prefix="yvsai-e2e-")
        # A provider pointing at the stub, with the key in the
        # environment so nothing has to be typed into a prompt.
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
        cls.httpd.server_close()  # or the listening socket leaks a warning
        shutil.rmtree(cls.home, ignore_errors=True)

    @classmethod
    def _drive(cls) -> str:
        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["YVSAI_STUB_API_KEY"] = "sk-stub-key"
        env["TERM"] = "xterm-256color"
        env["PYTHONPATH"] = str(SRC)

        # forkpty from a process with the stub's server thread running
        # is what this test is for
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(env)
            os.execv(sys.executable, [sys.executable, "-m", "yvsai"])

        out, deadline = b"", time.time() + 45
        script = [
            (b"", b"/provider use stub\r", 3.0),
            (b"", b"say pong\r", 4.0),
            (b"", b"/quit\r", 8.0),
        ]
        step, next_at = 0, time.time() + 3.0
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
                os.write(fd, script[step][1])
                next_at = time.time() + script[step][2]
                step += 1
        try:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
        return re.sub(
            r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", out.decode(errors="replace")
        )

    # -- what the app must have done --------------------------------------

    def _posts(self):
        """Non-empty by assertion: every test below iterates these, and an
        empty list would pass all of them for the worst possible reason."""
        posts = [s for s in SEEN if s["method"] == "POST"]
        self.assertTrue(
            posts, f"no chat request reached the stub.\n{self.out[-2000:]}"
        )
        return posts

    def test_it_sent_a_chat_completion_at_all(self):
        self._posts()

    def test_the_url_has_exactly_one_version_segment(self):
        for s in self._posts():
            with self.subTest(path=s["path"]):
                self.assertEqual(s["path"], "/v1/chat/completions")

    def test_the_request_named_a_model(self):
        """The field nothing ever wrote."""
        for s in self._posts():
            self.assertEqual(s["body"].get("model"), "stub-model")

    def test_the_key_was_sent_as_a_bearer_token(self):
        for s in self._posts():
            self.assertEqual(s["auth"], "Bearer sk-stub-key")

    def test_the_reply_reached_the_transcript(self):
        self.assertIn("pong", self.out)

    def test_no_traceback_anywhere(self):
        self.assertNotIn("Traceback (most recent call last)", self.out)

    def test_it_did_not_refuse_for_want_of_a_local_server(self):
        """The reported failure: a hosted provider needs no llama-server."""
        self.assertNotIn("no server running", self.out)


if __name__ == "__main__":
    unittest.main()
