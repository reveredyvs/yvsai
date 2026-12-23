"""Your subscription, served locally."""

from __future__ import annotations

import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import subscription as P  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Stub(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"a-model","object":"model"}]}')

    def log_message(self, *a):  # keep the suite quiet
        pass


class _Served(unittest.TestCase):
    """A real socket, because 'is something listening' is the question."""

    def setUp(self):
        self.port = _free_port()
        self.httpd = HTTPServer(("127.0.0.1", self.port), _Stub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        self.url = f"http://127.0.0.1:{self.port}"


class HealthIsAskedNotRemembered(_Served):
    def test_a_live_endpoint_answers(self):
        self.assertTrue(P.healthy(self.url, timeout=3))

    def test_a_dead_port_does_not(self):
        self.assertFalse(P.healthy(f"http://127.0.0.1:{_free_port()}", 1))

    def test_a_nonsense_url_is_false_not_an_exception(self):
        self.assertFalse(P.healthy("http://nowhere.invalid:1/", 1))
        self.assertFalse(P.healthy("", 1))


class ModelsComeFromTheProxy(_Served):
    def test_it_lists_what_is_served(self):
        self.assertEqual(P.models(self.url, timeout=3), ["a-model"])

    def test_a_dead_endpoint_lists_nothing_rather_than_raising(self):
        self.assertEqual(P.models(f"http://127.0.0.1:{_free_port()}", 1), [])


class StartingAndAdopting(_Served):
    def setUp(self):
        super().setUp()
        P.forget()
        self.addCleanup(P.forget)

    def test_something_already_listening_is_adopted_not_started(self):
        state = P.ensure(self.url, command="", timeout=3)
        self.assertTrue(state.running)
        self.assertFalse(state.ours, "it started a second one over the first")

    def test_nothing_to_start_and_nothing_listening_says_so(self):
        dead = f"http://127.0.0.1:{_free_port()}"
        state = P.ensure(dead, command="", timeout=1)
        self.assertFalse(state.running)
        self.assertTrue(state.error)

    def test_a_command_that_cannot_run_reports_why(self):
        dead = f"http://127.0.0.1:{_free_port()}"
        state = P.ensure(dead, command="/nonexistent/binary --go", timeout=2)
        self.assertFalse(state.running)
        self.assertTrue(state.error)

    def test_it_really_starts_one(self):
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        cmd = (
            f'{sys.executable} -c "import sys;'
            f"from http.server import BaseHTTPRequestHandler,HTTPServer;"
            f"H=type('H',(BaseHTTPRequestHandler,),"
            f"{{'do_GET':lambda s:(s.send_response(200),s.end_headers(),"
            f"s.wfile.write(b'{{}}')),'log_message':lambda s,*a:None}});"
            f"HTTPServer(('127.0.0.1',{port}),H).serve_forever()\""
        )
        state = P.ensure(url, command=cmd, timeout=12)
        self.addCleanup(P.stop)
        self.assertTrue(state.running, state.error)
        self.assertTrue(state.ours, "it started it but did not say so")


class OnlyWhatWeStartedIsOurs(_Served):
    def setUp(self):
        super().setUp()
        P.forget()
        self.addCleanup(P.forget)

    def test_stopping_an_adopted_one_kills_nothing(self):
        """Killing something someone launched in a terminal is destroying work
        nobody asked about."""
        P.ensure(self.url, command="", timeout=3)
        self.assertFalse(P.stop())
        self.assertTrue(P.healthy(self.url, 3), "it killed an adopted one")

    def test_stopping_when_nothing_ran_is_not_an_error(self):
        self.assertFalse(P.stop())


class TheUrlIsNormalisedTheWayProvidersAre(unittest.TestCase):
    def test_a_bare_host_and_port_gets_its_version_segment(self):
        from yvsai.backend.providers import normalise_root

        self.assertEqual(
            normalise_root("http://127.0.0.1:8317"), "http://127.0.0.1:8317/v1"
        )

    def test_health_takes_the_origin_not_the_api_root(self):
        """/v1/models is the surface; the health check must not double it into
        /v1/v1/models."""
        self.assertNotIn("/v1/v1", P.models_url("http://x:1/v1"))


if __name__ == "__main__":
    unittest.main()
