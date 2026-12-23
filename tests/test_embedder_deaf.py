"""An embedding server that answers its health check and never embeds."""

from __future__ import annotations

import http.server
import os
import tempfile
import threading
import time
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from tests.test_embedder import FakeLlama  # noqa: E402
from yvsai.backend import embedder as E  # noqa: E402
from yvsai.core import embeddings as S  # noqa: E402


class _Deaf(FakeLlama):
    """Health and props as a live server answers them; an embedding request is
    read and never answered while `deaf` is set."""

    def do_POST(self):  # noqa: N802
        if not self.server.deaf.is_set():
            return super().do_POST()
        n = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(n)
        self.server.asked.append(time.monotonic())
        self.server.release.wait(30)


def _deaf_server(port: int = 0):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), _Deaf)
    srv.daemon_threads = True
    srv.calls, srv.asked = [], []
    srv.deaf, srv.release = threading.Event(), threading.Event()
    srv.deaf.set()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class _Case(unittest.TestCase):
    TIMEOUT = 0.3

    def setUp(self):
        self.srv = _deaf_server()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.srv.release.set)
        # Short walls, so a test measures how many waits a call makes
        # rather than sitting out ten seconds of each.
        for name, val in (
            ("QUERY_TIMEOUT_S", self.TIMEOUT),
            ("BATCH_TIMEOUT_S", self.TIMEOUT * 4),
        ):
            old = getattr(E, name)
            setattr(E, name, val)
            self.addCleanup(setattr, E, name, old)
        self.emb = E.Embedder(installed=lambda: True)
        self.emb.port = self.srv.server_address[1]
        self.emb.running = True
        self.emb.adopted = True

    def timed(self, fn):
        t0 = time.monotonic()
        out = fn()
        return out, time.monotonic() - t0


class ATimeoutIsNotAskedAgainSmaller(_Case):
    def test_embed_each_gives_up_after_one_wait(self):
        got, took = self.timed(
            lambda: self.emb.embed_each(["recent work"], timeout=self.TIMEOUT)
        )
        self.assertEqual(got, [None])
        self.assertEqual(len(self.srv.asked), 1, self.srv.asked)
        self.assertLess(took, self.TIMEOUT * 2)

    def test_a_refusal_still_falls_back_to_one_at_a_time(self):
        # The control: the ladder is for a server that REFUSED a long
        # input (`-c 512`), which is an answer, and still runs for one.
        self.srv.deaf.clear()
        srv = self.srv
        srv.RequestHandlerClass = type("H", (_Deaf,), {"max_chars": 20})
        got = self.emb.embed_each(["short", "x" * 40])
        self.assertEqual(len(got), 2)
        self.assertIsNotNone(got[0])
        self.assertGreater(len(srv.calls), 1)

    def test_the_goal_measure_waits_the_turns_timeout(self):
        svc = S.Embeddings(None, self.emb, None, enabled=True)
        got, took = self.timed(
            lambda: svc.drift("make the game bigger", "edit_file index.html")
        )
        self.assertIsNone(got)
        self.assertLess(took, self.TIMEOUT * 3, took)
        self.assertEqual(len(self.srv.asked), 1, self.srv.asked)

    def test_a_pages_vector_for_a_write_waits_the_turns_timeout(self):
        svc = S.Embeddings(None, self.emb, None, enabled=True)
        got, took = self.timed(lambda: svc.page_vector_for("a page body"))
        self.assertIsNone(got)
        self.assertLess(took, self.TIMEOUT * 3, took)

    def test_a_timeout_is_traced(self):
        from yvsai.core import trace

        seen = []
        real = trace.event

        def spy(kind, **f):
            seen.append((kind, f))
            return real(kind, **f)

        trace.event = spy
        self.addCleanup(setattr, trace, "event", real)
        self.emb.embed_each(["recent work"], timeout=self.TIMEOUT)
        rows = [f for k, f in seen if k == "embedder_timeout"]
        self.assertEqual(len(rows), 1, seen)
        self.assertEqual(rows[0]["port"], self.srv.server_address[1])
        self.assertTrue(rows[0]["adopted"])
        self.assertGreaterEqual(rows[0]["waited"], self.TIMEOUT * 0.9)


class AServerThatNeverAnswersIsNotBelieved(_Case):
    """The other half."""

    def setUp(self):
        super().setUp()
        from tests.test_embedder import fake_launch_factory

        self.launch = fake_launch_factory()
        self.emb._launch = self.launch
        self.addCleanup(self.emb.stop)

    def test_after_a_timeout_the_next_call_does_not_use_it(self):
        deaf = self.srv.server_address[1]
        self.assertIsNone(self.emb.query("a question"))
        got = self.emb.embed(["cached price"])
        self.assertEqual(len(got), 1)
        self.assertNotEqual(self.emb.port, deaf)
        self.assertEqual(len(self.launch.started), 1)
        self.assertEqual(len(self.srv.asked), 1, "asked the deaf one again")

    def test_a_start_does_not_adopt_one_that_does_not_embed(self):
        # The deaf server on the embedder's own range, where a start
        # looks for one to adopt.
        srv = None
        for port in range(E.PORT, E.PORT + 10):
            try:
                srv = _deaf_server(port)
                break
            except OSError:
                continue
        self.assertIsNotNone(srv, "no free port in the range")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.release.set)
        fresh = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(fresh.stop)
        _, took = self.timed(fresh.start)
        self.assertTrue(fresh.running)
        self.assertFalse(fresh.adopted)
        self.assertNotEqual(fresh.port, srv.server_address[1])
        self.assertEqual(len(self.launch.started), 1)
        self.assertLess(took, 3.0)

    def test_one_that_does_embed_is_still_adopted(self):
        self.srv.deaf.clear()
        srv = None
        for port in range(E.PORT, E.PORT + 10):
            try:
                srv = _deaf_server(port)
                break
            except OSError:
                continue
        srv.deaf.clear()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        fresh = E.Embedder(launch=self.launch, installed=lambda: True)
        self.addCleanup(fresh.stop)
        self.assertTrue(fresh.start())
        self.assertTrue(fresh.adopted)
        self.assertEqual(fresh.port, srv.server_address[1])
        self.assertEqual(self.launch.started, [])


if __name__ == "__main__":
    unittest.main()
