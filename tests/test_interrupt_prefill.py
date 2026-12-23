"""Esc during prefill, before the provider has sent a single byte."""

from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import ChatClient, Message  # noqa: E402

HEADER_DELAY = 6.0


class StallingProvider:
    """Accepts, then holds the response headers back."""

    def __init__(self, delay: float = HEADER_DELAY):
        self.delay = delay
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self._th = threading.Thread(target=self._serve, daemon=True)
        self._th.start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        try:
            conn.recv(65536)
            time.sleep(self.delay)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream\r\n\r\n"
                b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
                b"data: [DONE]\n\n"
            )
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class EscReachesAStreamThatHasNotStartedYet(unittest.TestCase):
    def setUp(self):
        self.server = StallingProvider()
        self.addCleanup(self.server.close)
        self.client = ChatClient(
            base_url=f"http://127.0.0.1:{self.server.port}/v1"
        )

    def _stream_in_background(self):
        box = {}

        def go():
            t0 = time.time()
            try:
                box["out"] = self.client.stream_chat(
                    [Message("user", "x")], {}, None, should_stop=lambda: False
                )
            except BaseException as e:  # noqa: BLE001
                box["exc"] = e
            box["elapsed"] = time.time() - t0

        th = threading.Thread(target=go)
        th.start()
        return box, th

    def test_abort_returns_the_turn_before_the_headers_arrive(self):
        """The whole point of the key: it stops now, not when the provider gets
        round to answering."""
        box, th = self._stream_in_background()
        time.sleep(1.0)
        self.client.abort()
        th.join(timeout=HEADER_DELAY + 4)
        self.assertFalse(th.is_alive(), "stream_chat never returned")
        self.assertLess(
            box["elapsed"],
            HEADER_DELAY - 1.0,
            f"Esc waited out the whole prefill: {box['elapsed']:.1f}s",
        )

    def test_it_reads_as_stopped_and_not_as_a_provider_failure(self):
        """Waking a socket looks exactly like the connection dropping."""
        box, th = self._stream_in_background()
        time.sleep(1.0)
        self.client.abort()
        th.join(timeout=HEADER_DELAY + 4)
        self.assertIsNone(
            box.get("exc"),
            f"a stop raised {type(box.get('exc')).__name__}: {box.get('exc')}",
        )
        self.assertTrue(self.client._aborted)

    def test_a_stream_nobody_stopped_still_arrives(self):
        """The control."""
        box, th = self._stream_in_background()
        th.join(timeout=HEADER_DELAY + 6)
        self.assertFalse(th.is_alive())
        self.assertIsNone(box.get("exc"), box.get("exc"))
        text, _stats, _calls = box["out"]
        self.assertEqual(text, "hi")


class EscLandsBeforeTheSocketExists(unittest.TestCase):
    """The narrower half of the same window, and the longer one."""

    def setUp(self):
        self.server = StallingProvider(delay=0.0)
        self.addCleanup(self.server.close)
        self.client = ChatClient(
            base_url=f"http://127.0.0.1:{self.server.port}/v1"
        )

    def _abort_while_connecting(self):
        """An opener that stops the turn with the request already away."""
        client = self.client
        real = client._opener

        def opener():
            od = real()
            inner = od.open

            def open(*a, **kw):
                client.abort()  # the key, mid-handshake
                return inner(*a, **kw)

            od.open = open
            return od

        client._opener = opener

    def test_a_stream_that_arrives_anyway_is_not_read(self):
        self._abort_while_connecting()
        text, _stats, calls = self.client.stream_chat(
            [Message("user", "x")], {}, None, should_stop=lambda: False
        )
        self.assertEqual(text, "")
        self.assertEqual(calls, [])

    def test_a_stream_nobody_stopped_still_arrives(self):
        """The control, again: the guard must read the flag and not the
        weather."""
        text, _stats, _calls = self.client.stream_chat(
            [Message("user", "x")], {}, None, should_stop=lambda: False
        )
        self.assertEqual(text, "hi")


if __name__ == "__main__":
    unittest.main()
