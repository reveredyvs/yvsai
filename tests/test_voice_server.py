"""The voice server: one process a home, the models loaded once."""

from __future__ import annotations

import ast
import base64
import importlib.util
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

SERVER = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "yvsai"
    / "data"
    / "voice"
    / "server.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("voice_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Heard:
    """A stand-in engine: says the file's name, streams what it is fed."""

    loads: list = []

    def __init__(self, engine, lang):
        self.engine, self.lang = engine, lang
        Heard.loads.append((engine, lang))

    def transcribe(self, path, long=False):
        if "broken" in path:
            raise RuntimeError("could not read it")
        return f"heard {Path(path).name}{' long' if long else ''}"

    def stream(self):
        return _Stream()


class _Stream:
    def __init__(self):
        self.n = 0

    def feed(self, pcm):
        self.n += len(pcm)
        return f"{self.n} bytes"

    def close(self):
        return f"done at {self.n}"


class Rig:
    def __init__(self, test, grace=0.3, first_wait=5.0):
        self.mod = _load()
        d = tempfile.mkdtemp(prefix="vs-")
        test.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        self.sock = os.path.join(d, "v.sock")
        self.key = os.path.join(d, "v.key")
        Heard.loads = []
        self.thread = threading.Thread(
            target=self.mod.serve,
            args=(self.sock, self.key, Heard),
            kwargs={"grace": grace, "first_wait": first_wait},
            daemon=True,
        )
        self.thread.start()
        for _ in range(200):
            if os.path.exists(self.sock):
                break
            time.sleep(0.01)

    def connect(self, key=None):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.sock)
        s.settimeout(5)
        f = s.makefile("rwb")
        k = Path(self.key).read_text().strip() if key is None else key
        self.send(f, {"op": "hello", "key": k})
        return s, f

    @staticmethod
    def bye(s, f):
        # A socket's makefile holds it open: both go, or the server
        # never sees the connection end.
        f.close()
        s.close()

    @staticmethod
    def send(f, obj):
        f.write((json.dumps(obj) + "\n").encode())
        f.flush()

    @staticmethod
    def recv(f):
        line = f.readline()
        return json.loads(line) if line else None

    def ask(self, f, obj):
        self.send(f, obj)
        return self.recv(f)


class TheScript(unittest.TestCase):
    def test_imports_nothing_of_this_program(self):
        tree = ast.parse(SERVER.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for n in names:
                self.assertFalse(n.startswith("yvsai"), n)

    def test_the_key_and_socket_are_the_owners_alone(self):
        r = Rig(self)
        self.assertEqual(os.stat(r.key).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(r.sock).st_mode & 0o077, 0)
        r.connect()  # so the server ends at the test's end


class TheProtocol(unittest.TestCase):
    def test_a_wrong_key_is_closed_without_an_answer(self):
        r = Rig(self)
        s, f = r.connect(key="0" * 64)
        self.assertIsNone(r.recv(f))
        r.bye(s, f)

    def test_hello_then_ping(self):
        r = Rig(self)
        s, f = r.connect()
        self.assertEqual(r.recv(f), {"ok": True})
        self.assertEqual(r.ask(f, {"op": "ping"}), {"ok": True})
        r.bye(s, f)

    def test_transcribe_answers_the_text(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        got = r.ask(
            f,
            {"op": "transcribe", "path": "/x/a.wav", "engine": "parakeet"},
        )
        self.assertEqual(got, {"ok": True, "text": "heard a.wav"})
        got = r.ask(
            f,
            {
                "op": "transcribe",
                "path": "/x/b.wav",
                "engine": "parakeet",
                "long": True,
            },
        )
        self.assertEqual(got["text"], "heard b.wav long")
        r.bye(s, f)

    def test_an_engine_is_loaded_once_and_kept(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        for _ in range(3):
            r.ask(f, {"op": "transcribe", "path": "/a.wav", "engine": "p"})
        r.ask(f, {"op": "transcribe", "path": "/a.wav", "engine": "m"})
        self.assertEqual(Heard.loads, [("p", "en"), ("m", "en")])
        r.bye(s, f)

    def test_a_failure_is_an_answer_and_the_server_stays(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        got = r.ask(
            f, {"op": "transcribe", "path": "/broken.wav", "engine": "p"}
        )
        self.assertFalse(got["ok"])
        self.assertIn("could not read it", got["error"])
        self.assertEqual(r.ask(f, {"op": "ping"}), {"ok": True})
        r.bye(s, f)

    def test_an_unknown_op_is_refused(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        got = r.ask(f, {"op": "shell", "cmd": "id"})
        self.assertFalse(got["ok"])
        r.bye(s, f)

    def test_a_stream_is_fed_and_closed(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        opened = r.ask(
            f, {"op": "stream_open", "engine": "moonshine", "lang": "ja"}
        )
        self.assertTrue(opened["ok"])
        sid = opened["id"]
        pcm = base64.b64encode(b"\0" * 320).decode()
        got = r.ask(f, {"op": "stream_feed", "id": sid, "pcm": pcm})
        self.assertEqual(got, {"ok": True, "text": "320 bytes"})
        got = r.ask(f, {"op": "stream_close", "id": sid})
        self.assertEqual(got, {"ok": True, "text": "done at 320"})
        self.assertIn(("moonshine", "ja"), Heard.loads)
        # Closed, it is gone.
        got = r.ask(f, {"op": "stream_feed", "id": sid, "pcm": pcm})
        self.assertFalse(got["ok"])
        r.bye(s, f)


class ItsLife(unittest.TestCase):
    def test_one_client_leaving_keeps_it_for_the_other(self):
        r = Rig(self, grace=0.2)
        a, fa = r.connect()
        r.recv(fa)
        b, fb = r.connect()
        r.recv(fb)
        r.bye(a, fa)
        time.sleep(0.5)
        self.assertTrue(r.thread.is_alive())
        self.assertEqual(r.ask(fb, {"op": "ping"}), {"ok": True})
        r.bye(b, fb)
        r.thread.join(3)
        self.assertFalse(r.thread.is_alive())
        # It takes its socket and key with it.
        self.assertFalse(os.path.exists(r.sock))
        self.assertFalse(os.path.exists(r.key))

    def test_a_client_back_within_the_grace_keeps_it(self):
        r = Rig(self, grace=0.6)
        a, fa = r.connect()
        r.recv(fa)
        r.bye(a, fa)
        time.sleep(0.2)
        b, fb = r.connect()
        self.assertEqual(r.recv(fb), {"ok": True})
        time.sleep(0.8)
        self.assertTrue(r.thread.is_alive())
        r.bye(b, fb)
        r.thread.join(3)
        self.assertFalse(r.thread.is_alive())

    def test_nobody_ever_coming_ends_it(self):
        r = Rig(self, first_wait=0.3)
        r.thread.join(3)
        self.assertFalse(r.thread.is_alive())

    def test_a_second_server_on_a_live_socket_does_not_take_it(self):
        r = Rig(self)
        s, f = r.connect()
        r.recv(f)
        with self.assertRaises(SystemExit):
            r.mod.serve(r.sock, r.key, Heard, grace=0.1, first_wait=0.1)
        self.assertEqual(r.ask(f, {"op": "ping"}), {"ok": True})
        r.bye(s, f)


if __name__ == "__main__":
    unittest.main()
