"""The phone end to end: a real daemon process, the headless session it starts,
the fake Bot API and a chat stub, in a sealed home.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.fake_telegram import OWNER, TOKEN, FakeTelegram

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

TITLE_ASK = "name this conversation in under eight words"
TITLE = "Greeting The Phone"

SCRIPT: list[tuple] = []
SEEN: list[dict] = []
_LOCK = threading.Lock()


def _sse(handler, chunks):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Connection", "close")
    handler.end_headers()
    for c in chunks:
        handler.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
        handler.wfile.flush()
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


_USAGE = {"prompt_tokens": 5, "completion_tokens": 1}


def _text(handler, text):
    _sse(
        handler,
        [
            {"choices": [{"delta": {"content": text}, "index": 0}]},
            {
                "choices": [
                    {"delta": {}, "finish_reason": "stop", "index": 0}
                ],
                "usage": _USAGE,
            },
        ],
    )


class _Stub(BaseHTTPRequestHandler):
    """Chat completions from a script."""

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

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if TITLE_ASK in json.dumps(body.get("messages", [])):
            _text(self, TITLE)
            return
        with _LOCK:
            SEEN.append(body)
            step = SCRIPT.pop(0) if SCRIPT else ("text", "ok")
        if step[0] == "slow":
            time.sleep(step[1])
            step = step[2]
        if step[0] == "text":
            _text(self, step[1])
        elif step[0] == "call":
            call = {
                "index": 0,
                "id": f"call_{len(SEEN)}",
                "type": "function",
                "function": {
                    "name": step[1],
                    "arguments": json.dumps(step[2]),
                },
            }
            _sse(
                self,
                [
                    {
                        "choices": [
                            {"delta": {"tool_calls": [call]}, "index": 0}
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {},
                                "finish_reason": "tool_calls",
                                "index": 0,
                            }
                        ],
                        "usage": _USAGE,
                    },
                ],
            )


# Imported by every process of the run before anything else
_GUARD = """
import os
from pathlib import Path
from yvsai.backend import server as _server

_MARK = Path(os.environ["YVSAI_TEST_GUARD"])

def _start(self, *a, **k):
    _MARK.write_text("start")
    raise RuntimeError("a phone run started a server")

def _kill(*a, **k):
    _MARK.write_text("kill_orphans")
    return []

_server.ServerManager.start = _start
_server.kill_orphans = _kill
"""


def _wait(what, timeout=60.0, step=0.05):
    end = time.monotonic() + timeout
    while True:
        got = what()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(
                f"waited {timeout}s for {what.__doc__ or what}"
            )
        time.sleep(step)


class _Phone(unittest.TestCase):
    """One daemon process per test, on a fresh fake and a fresh home."""

    mode = "yolo"

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        with _LOCK:
            SCRIPT.clear()
            SEEN.clear()
        # Short paths: the socket lives under the home, and a unix
        # address holds 108 bytes.
        self.home = Path(tempfile.mkdtemp(prefix="tge-"))
        self.work = Path(tempfile.mkdtemp(prefix="tge-w-"))
        self.user_home = Path(tempfile.mkdtemp(prefix="tge-u-"))
        self.guard_dir = Path(tempfile.mkdtemp(prefix="tge-g-"))
        (self.guard_dir / "sitecustomize.py").write_text(_GUARD)
        self.mark = self.guard_dir / "mark"
        for d in (self.home, self.work, self.user_home, self.guard_dir):
            self.addCleanup(shutil.rmtree, d, True)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        free = sock.getsockname()[1]
        sock.close()
        (self.home / "providers.toml").write_text(
            '_active = "stub"\n\n'
            "[stub]\n"
            f'base_url = "http://127.0.0.1:{self.port}/v1"\n'
            'model = "stub-model"\n'
            'note = ""\n'
            'auth_header = "Authorization"\n'
            'auth_prefix = "Bearer "\n'
        )
        (self.home / "settings.json").write_text(
            json.dumps(
                {
                    "port": free,
                    "permission_mode": self.mode,
                    "embeddings": False,
                }
            )
        )
        with mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)}):
            from yvsai.store import telegram as store

            cfg = store.load()
            cfg.update(
                {
                    "token": TOKEN,
                    "owner_chat_id": OWNER,
                    "home": str(self.work),
                }
            )
            store.save(cfg)
            self.assertEqual(store.load().get("home"), str(self.work))
            from yvsai import paths

            self.topics_file = paths.telegram_topics_file()
            self.log_file = paths.telegram_daemon_log()
            self.db_file = paths.db_file()
        self.fake = FakeTelegram()
        self.root, _ = self.fake.start()
        self.addCleanup(self.fake.stop)
        self.daemon = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--telegram-daemon"],
            cwd=self.work,
            env=self.env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.addCleanup(self._end)
        self.fake.wait_for("getUpdates", timeout=60)

    def env(self) -> dict:
        env = dict(os.environ)
        for k in ("YVSAI_SESSION", "YVSAI_SCOPE", "DISPLAY"):
            env.pop(k, None)
        env.update(
            {
                "YVSAI_HOME": str(self.home),
                "HOME": str(self.user_home),
                "YVSAI_STUB_API_KEY": "sk-stub-key",
                "PYTHONPATH": f"{self.guard_dir}{os.pathsep}{SRC}",
                "YVSAI_TEST_GUARD": str(self.mark),
                "YVSAI_TELEGRAM_ROOT": self.root,
            }
        )
        return env

    def _end(self):
        """The daemon on SIGTERM, then every session it started, by the name
        they run under: each leads its own session, so the daemon's group is
        not theirs."""
        if self.daemon.poll() is None:
            self.daemon.send_signal(signal.SIGTERM)
            try:
                self.daemon.wait(15)
            except subprocess.TimeoutExpired:
                self.daemon.kill()
                self.daemon.wait(5)
        for pid in self.sessions():
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        if self.daemon.stderr is not None:
            self.daemon.stderr.close()

    def sessions(self) -> list[int]:
        """The pids of the headless sessions of this test's home."""
        out = []
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                argv = (d / "cmdline").read_bytes().split(b"\0")
                env = (d / "environ").read_bytes().split(b"\0")
            except OSError:
                continue
            if b"--telegram-session" not in argv:
                continue
            if f"YVSAI_HOME={self.home}".encode() in env:
                out.append(int(d.name))
        return out

    def log(self) -> str:
        try:
            return self.log_file.read_text(errors="replace")[-4000:]
        except OSError:
            return "(no daemon log)"

    def wait_call(self, method, pred=lambda p: True, timeout=60.0):
        """The params of the first call of `method` that `pred` holds."""

        def found():
            for m, p in list(self.fake.calls):
                if m == method and pred(p):
                    return p
            return None

        try:
            return _wait(found, timeout)
        except AssertionError:
            came = [
                (m, p.get("name") or p.get("text") or "")
                for m, p in list(self.fake.calls)
                if m != "getUpdates"
            ]
            raise AssertionError(
                f"no {method} came; calls: {came}\n"
                f"the daemon said:\n{self.log()}"
            ) from None

    def answer_of(self, method, pred):
        """What the fake answered the first call of `method` `pred` holds."""
        for m, p, r in list(self.fake.answered):
            if m == method and pred(p):
                return r
        return None

    def rows(self) -> list[tuple]:
        if not self.db_file.exists():
            return []
        con = sqlite3.connect(self.db_file)
        try:
            return con.execute(
                "select id, uuid, title from sessions"
            ).fetchall()
        finally:
            con.close()

    def topic_of(self, thread: int) -> dict:
        data = json.loads(self.topics_file.read_text())
        for t in data["topics"]:
            if int(t.get("thread") or 0) == thread:
                return t
        raise AssertionError(f"no topic {thread} in {data}")

    def tearDown(self):
        self.assertFalse(
            self.mark.exists(),
            f"a local server was started or killed: {self.mark}",
        )


class AConversationFromThePhone(_Phone):
    def test_a_message_starts_one_and_a_second_resumes_it(self):
        SCRIPT[:] = [("slow", 1.5, ("text", "hello from the stub"))]
        self.fake.text("say hi")
        made = self.wait_call("createForumTopic")
        self.assertEqual(made["chat_id"], OWNER)
        thread = _wait(
            lambda: (
                (self.answer_of("createForumTopic", lambda p: True) or {})
                .get("result", {})
                .get("message_thread_id")
            )
        )

        # The live line, then the answer with its footer, in the topic.
        draft = self.wait_call(
            "sendMessageDraft",
            lambda p: p.get("message_thread_id") == thread,
        )
        # Empty before the first call: Telegram draws its own
        # "Thinking…".
        self.assertTrue(draft.get("draft_id"))
        self.assertTrue(draft.get("can_stop"))
        rich = self.wait_call(
            "sendRichMessage",
            lambda p: (
                "hello from the stub"
                in p.get("rich_message", {}).get("markdown", "")
            ),
        )
        self.assertEqual(rich.get("message_thread_id"), thread)
        md = rich["rich_message"]["markdown"]
        self.assertRegex(md, r"\n_\d+(\.\d+)?s_$|\n_\d+m \d+s_$")
        draft_at = next(
            i
            for i, (m, p) in enumerate(self.fake.calls)
            if m == "sendMessageDraft"
        )
        rich_at = next(
            i
            for i, (m, p) in enumerate(self.fake.calls)
            if m == "sendRichMessage" and p is rich
        )
        self.assertLess(draft_at, rich_at)

        # Saved, under the topic's own conversation.
        uid = self.topic_of(thread)["uuid"]
        _wait(lambda: any(r[1] == uid for r in self.rows()))

        # The topic is made before anything names the conversation, and
        # follows the title its first line gives it.
        renamed = self.wait_call(
            "editForumTopic", lambda p: p.get("name") == "say hi"
        )
        self.assertEqual(renamed["message_thread_id"], thread)

        # The session ends at /quit; a second message starts another,
        # which resumes the conversation rather than beginning a new
        # one.
        first = _wait(self.sessions)
        self.fake.text("/quit", thread=thread)
        _wait(lambda: not set(first) & set(self.sessions()))
        SCRIPT[:] = [("text", "second answer")]
        self.fake.text("and again", thread=thread)
        self.wait_call(
            "sendRichMessage",
            lambda p: (
                "second answer"
                in p.get("rich_message", {}).get("markdown", "")
            ),
        )
        again = json.dumps(SEEN[-1]["messages"])
        self.assertIn("say hi", again)
        self.assertIn("hello from the stub", again)
        self.assertIn("and again", again)
        self.assertEqual(len({r[0] for r in self.rows() if r[1] == uid}), 1)


class ACardFromThePhone(_Phone):
    mode = "manual"

    def test_a_tap_runs_the_command(self):
        out = self.work / "ran.txt"
        SCRIPT[:] = [
            (
                "call",
                "bash",
                {
                    "command": f"echo e2e-ran > {out}",
                    "doing": "write a file to show the tap ran the command",
                },
            ),
            ("text", "done"),
        ]
        self.fake.text("run it")
        # The approval card, not the topic's header (Watch, New).
        card = self.wait_call(
            "sendRichMessage",
            lambda p: '"a:' in json.dumps(p.get("reply_markup") or {}),
        )
        markup = card["reply_markup"]
        if isinstance(markup, str):
            markup = json.loads(markup)
        buttons = [b for row in markup["inline_keyboard"] for b in row]
        self.assertEqual(len(buttons), 3, buttons)
        self.assertIn("echo e2e-ran", card["rich_message"]["markdown"])
        self.assertFalse(out.exists())
        once = next(b for b in buttons if b["callback_data"].endswith(":once"))
        mid = _wait(
            lambda: (
                (self.answer_of("sendRichMessage", lambda p: p is card) or {})
                .get("result", {})
                .get("message_id")
            )
        )
        self.fake.tap(
            once["callback_data"], mid, thread=card.get("message_thread_id")
        )
        _wait(out.exists)
        self.assertEqual(out.read_text().strip(), "e2e-ran")
        self.wait_call(
            "sendRichMessage",
            lambda p: "done" in p.get("rich_message", {}).get("markdown", ""),
        )
        # The card became a record of the answer, its buttons gone.
        self.wait_call(
            "editMessageText",
            lambda p: p.get("message_id") == mid,
        )


if __name__ == "__main__":
    unittest.main()
