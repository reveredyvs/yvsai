"""The language server client: JSON-RPC over stdio, Content-Length framed."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.lsp import client as lc  # noqa: E402
from yvsai.core.lsp import rpc  # noqa: E402

FAKE = Path(__file__).parent / "fixtures" / "fake_lsp_server.py"


class TheFraming(unittest.TestCase):
    def test_a_message_round_trips(self):
        msg = {"jsonrpc": "2.0", "id": 1, "method": "x", "params": {"é": 1}}
        got = rpc.read_message(io.BytesIO(rpc.encode(msg)))
        self.assertEqual(got, msg)

    def test_the_length_counts_bytes_not_characters(self):
        raw = rpc.encode({"t": "日本"})
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertEqual(int(head.split(b":")[1]), len(body))

    def test_end_of_stream_is_none(self):
        self.assertIsNone(rpc.read_message(io.BytesIO(b"")))

    def test_a_line_that_is_not_a_header_is_not_protocol(self):
        with self.assertRaises(rpc.NotProtocol):
            rpc.read_message(io.BytesIO(b"hello there\n\r\n{}"))

    def test_a_header_with_no_length_is_not_protocol(self):
        with self.assertRaises(rpc.NotProtocol):
            rpc.read_message(io.BytesIO(b"Content-Type: x\r\n\r\n{}"))

    def test_a_body_too_large_is_not_protocol(self):
        big = b"Content-Length: %d\r\n\r\n" % (rpc.MAX_BODY + 1)
        with self.assertRaises(rpc.NotProtocol):
            rpc.read_message(io.BytesIO(big))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.log = self.tmp / "log.jsonl"
        self.src = self.tmp / "a.py"
        self.src.write_text("def thing():\n    pass\n\nthing()\n")

    def client(self, *flags, **kw) -> lc.Client:
        env = dict(os.environ, FAKE_LSP_LOG=str(self.log))
        c = lc.Client(
            "fake",
            [sys.executable, str(FAKE), *flags],
            env=env,
            cwd=str(self.tmp),
            root=str(self.tmp),
            **kw,
        )
        self.addCleanup(c.stop)
        c.start()
        return c

    def sent(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def methods(self) -> list[str]:
        return [m.get("method", "") for m in self.sent()]

    def until(self, ok, wait: float = 3.0) -> None:
        """The server logs what it read in its own time."""
        deadline = time.monotonic() + wait
        while not ok():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)


class TheHandshake(Case):
    def test_initialize_carries_the_root_and_the_options(self):
        self.client(init_options={"x": 1})
        init = next(m for m in self.sent() if m["method"] == "initialize")
        self.assertEqual(init["params"]["initializationOptions"], {"x": 1})
        self.assertEqual(init["params"]["rootUri"], self.tmp.as_uri())
        self.assertEqual(
            init["params"]["workspaceFolders"][0]["uri"], self.tmp.as_uri()
        )
        caps = init["params"]["capabilities"]
        self.assertIn("publishDiagnostics", caps["textDocument"])
        self.until(lambda: "initialized" in self.methods())

    def test_settings_are_sent_as_a_configuration_change(self):
        self.client(settings={"fake": {"strict": True}})
        deadline = time.monotonic() + 3
        while "workspace/didChangeConfiguration" not in self.methods():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        msg = next(
            m
            for m in self.sent()
            if m["method"] == "workspace/didChangeConfiguration"
        )
        self.assertEqual(msg["params"]["settings"], {"fake": {"strict": True}})

    def test_its_own_question_is_answered(self):
        self.client("--ask-config", settings={"fake": {"strict": True}})
        deadline = time.monotonic() + 3
        while True:
            answers = [m for m in self.sent() if m.get("id") == "cfg-1"]
            if answers:
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertEqual(answers[0]["result"], [{"strict": True}])


class TheDocuments(Case):
    def test_open_brings_its_diagnostics(self):
        self.src.write_text("x = 1  # ERROR\ny = 2  # WARN\nz  # INFO\n")
        c = self.client()
        mark = c.diagnostics_mark()
        c.sync(str(self.src), self.src.read_text(), "python")
        got = c.wait_diagnostics(str(self.src), mark, 3.0)
        self.assertEqual(
            [(d["severity"], d["range"]["start"]["line"]) for d in got],
            [(1, 0), (2, 1), (3, 2)],
        )
        self.until(lambda: "textDocument/didSave" in self.methods())
        self.assertIn("textDocument/didOpen", self.methods())

    def test_a_second_sync_is_a_change_with_a_new_version(self):
        c = self.client()
        c.sync(str(self.src), "ok\n", "python")
        mark = c.diagnostics_mark()
        v = c.sync(str(self.src), "bad  # ERROR\n", "python")
        self.assertEqual(v, 2)
        got = c.wait_diagnostics(str(self.src), mark, 3.0, version=v)
        self.assertEqual(len(got), 1)
        change = next(
            m for m in self.sent() if m["method"] == "textDocument/didChange"
        )
        self.assertEqual(change["params"]["textDocument"]["version"], 2)

    def test_no_new_diagnostics_in_time_is_none(self):
        c = self.client("--slow-diagnostics")
        mark = c.diagnostics_mark()
        c.sync(str(self.src), "x  # ERROR\n", "python")
        t0 = time.monotonic()
        self.assertIsNone(c.wait_diagnostics(str(self.src), mark, 0.3))
        self.assertLess(time.monotonic() - t0, 1.5)


class TheQuestions(Case):
    def test_definition_references_and_hover(self):
        c = self.client()
        c.sync(str(self.src), self.src.read_text(), "python")
        uri = self.src.as_uri()
        pos = {"line": 3, "character": 1}
        defs = c.request(
            "textDocument/definition",
            {"textDocument": {"uri": uri}, "position": pos},
        )
        self.assertEqual(
            defs[0]["range"]["start"], {"line": 0, "character": 4}
        )
        refs = c.request(
            "textDocument/references",
            {
                "textDocument": {"uri": uri},
                "position": pos,
                "context": {"includeDeclaration": True},
            },
        )
        self.assertEqual(len(refs), 2)
        hover = c.request(
            "textDocument/hover",
            {"textDocument": {"uri": uri}, "position": pos},
        )
        self.assertIn("thing", hover["contents"]["value"])

    def test_a_request_never_answered_ends_at_the_timeout(self):
        c = self.client("--deaf-hover", request_timeout=0.3)
        c.sync(str(self.src), self.src.read_text(), "python")
        t0 = time.monotonic()
        with self.assertRaises(lc.Timeout):
            c.request(
                "textDocument/hover",
                {
                    "textDocument": {"uri": self.src.as_uri()},
                    "position": {"line": 0, "character": 4},
                },
            )
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertTrue(c.alive())


class ACrash(Case):
    def test_a_stdout_line_that_is_not_protocol_is_a_crash(self):
        with self.assertRaises(lc.Crashed):
            self.client("--noise")

    def test_a_server_that_exits_is_a_crash_and_its_waits_end(self):
        c = self.client("--crash-once", str(self.tmp / "crashed"))
        c.sync(str(self.src), "a\n", "python")
        # The change it dies at: the notice after it may meet a closed pipe.
        with contextlib.suppress(lc.Crashed):
            c.sync(str(self.src), "b\n", "python")
        deadline = time.monotonic() + 3
        while c.alive():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.assertTrue(c.crashed)
        with self.assertRaises(lc.Crashed):
            c.request("textDocument/hover", {})


class TheStop(Case):
    def test_a_stop_leaves_no_process(self):
        c = self.client()
        pid = c.pid
        c.stop()
        self.assertFalse(c.alive())
        self.assertFalse(c.crashed)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.until(lambda: "exit" in self.methods())
        self.assertIn("shutdown", self.methods())

    def test_an_abort_ends_a_wait_at_once(self):
        c = self.client("--deaf-hover", request_timeout=30)
        c.sync(str(self.src), self.src.read_text(), "python")
        import threading

        threading.Timer(0.2, c.abort).start()
        t0 = time.monotonic()
        with self.assertRaises(lc.Stopped):
            c.request(
                "textDocument/hover",
                {
                    "textDocument": {"uri": self.src.as_uri()},
                    "position": {"line": 0, "character": 4},
                },
            )
        self.assertLess(time.monotonic() - t0, 2.0)


if __name__ == "__main__":
    unittest.main()
