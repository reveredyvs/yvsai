"""A real `yvsai --cron <name>` against a scripted stub, for the cron tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _chunk(delta: dict, finish: str | None = None) -> dict:
    choice = {"delta": delta, "index": 0}
    if finish:
        choice["finish_reason"] = finish
    out: dict = {"choices": [choice]}
    if finish:
        out["usage"] = {"prompt_tokens": 9, "completion_tokens": 4}
    return out


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    script: list = []
    seen: list = []
    lock = threading.Lock()

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps({"data": [{"id": "stub", "context_length": 128000}]})
        self._send(200, "application/json", b.encode())

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        with self.lock:
            self.seen.append(body)
            k = len(self.seen) - 1
        step = self.script[min(k, len(self.script) - 1)]
        if step[0] == "status":
            err = json.dumps({"error": {"message": "overloaded"}}).encode()
            self._send(int(step[1]), "application/json", err)
            return
        if step[0] == "call":
            _, name, args = step
            chunks = [
                _chunk(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": f"call_{k}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args),
                                },
                            }
                        ]
                    }
                ),
                _chunk({}, "tool_calls"),
            ]
        else:
            chunks = [_chunk({"content": step[1]}), _chunk({}, "stop")]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class Fire:
    """One real fire."""

    def __init__(self, script: list):
        handler = type("H", (_Handler,), {"script": list(script), "seen": []})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.seen = handler.seen
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.home = tempfile.mkdtemp(prefix="yvsai-fire-")
        self.work = tempfile.mkdtemp(prefix="yvsai-fire-work-")
        self.scope = "cron-fire"
        self.code = None
        self.stderr = ""

    def close(self) -> None:
        self.httpd.shutdown()
        import shutil

        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)

    def _here(self):
        """Point this process's paths at the fire's home, for the store."""
        from yvsai import paths

        os.environ["YVSAI_HOME"] = self.home
        os.environ["YVSAI_SCOPE"] = self.scope
        paths.set_current_scope(self.scope)

    def run(
        self,
        name: str = "t",
        schedule: str = "0 9 * * *",
        brief: str = "check the thing",
        by: str = "user",
        timeout: int = 120,
        claim: bool = True,
        force: bool = False,
        **task,
    ) -> Fire:
        from yvsai import paths
        from yvsai.store import config_io
        from yvsai.store import cron as store

        prev = (
            os.environ.get("YVSAI_HOME"),
            os.environ.get("YVSAI_SCOPE"),
            paths.current_scope(),
        )
        try:
            self._here()
            port = self.httpd.server_address[1]
            config_io.save(
                paths.providers_file(),
                {
                    "stub": {
                        "base_url": f"http://127.0.0.1:{port}/v1",
                        "model": "stub",
                    },
                    "_active": "stub",
                },
            )
            task.setdefault("sandbox", "off")
            task.setdefault("max_wall", 60)
            store.save(
                name, schedule, brief, by=by, now=time.time() - 3600, **task
            )
            if by == "model":
                store.keep(name, time.time())
            # What the in-app clock writes before it spawns a run.
            self.slot = float(int(time.time()))
            if force:
                # What `/cron run` leaves for the run it
                # spawns.
                store.arm_once(name)
            if claim:
                store.record(
                    name,
                    {"event": "claimed", "for": self.slot, "catchup": False},
                    time.time(),
                )
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT / "src")
            proc = subprocess.run(
                [sys.executable, "-m", "yvsai", "--cron", name],
                env=env,
                cwd=self.work,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            self.code = proc.returncode
            self.stderr = proc.stderr
            self.records = store.runs(name, 50)
            self.after = store.load(name)
        finally:
            for key, val in zip(
                ("YVSAI_HOME", "YVSAI_SCOPE"), prev[:2], strict=True
            ):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            paths.set_current_scope(prev[2])
        return self

    @property
    def concluded(self) -> dict:
        return next(
            (r for r in self.records if r.get("event") == "concluded"), {}
        )

    def wire(self) -> str:
        return json.dumps(self.seen)
