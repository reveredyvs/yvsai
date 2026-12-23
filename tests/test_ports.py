"""A port that is already taken, and what the program says about it."""

from __future__ import annotations

import http.server
import json
import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def occupied() -> tuple[socket.socket, int]:
    """A real listening socket."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s, s.getsockname()[1]


def spare() -> int:
    s, p = occupied()
    s.close()
    return p


class TakenIsAskedOfTheKernel(unittest.TestCase):
    def test_a_listening_port_is_taken(self):
        from yvsai.backend import ports

        s, p = occupied()
        self.addCleanup(s.close)
        self.assertTrue(ports.taken(p))

    def test_a_free_port_is_not(self):
        # The control. A probe that always says "taken" would send
        # every launch to 8081 and pass the test above.
        from yvsai.backend import ports

        self.assertFalse(ports.taken(spare()))

    def test_reuseaddr_is_set(self):
        # llama-server sets it, so the question being asked has to be
        # "would llama-server bind here" and not "would a stricter
        # socket".
        import inspect

        from yvsai.backend import ports

        self.assertIn("SO_REUSEADDR", inspect.getsource(ports.taken))


class TheWalkIsBounded(unittest.TestCase):
    def test_it_steps_over_what_is_held(self):
        from yvsai.backend import ports

        s, p = occupied()
        self.addCleanup(s.close)
        self.assertNotEqual(ports.next_free(p), p)

    def test_a_free_port_is_returned_unchanged(self):
        from yvsai.backend import ports

        p = spare()
        self.assertEqual(ports.next_free(p), p)

    def test_it_gives_up_rather_than_scanning_the_range(self):
        from yvsai.backend import ports

        p = spare()
        self.assertEqual(ports.next_free(p, tries=0), p)


class TheHolderIsNamed(unittest.TestCase):
    """A port number alone is a fact you then have to go and research."""

    def test_it_finds_our_own_process(self):
        import os

        from yvsai.backend import ports

        s, p = occupied()
        self.addCleanup(s.close)
        who = ports.holder(p)
        self.assertIsNotNone(who, "nothing found holding a port we hold")
        self.assertEqual(who.pid, os.getpid())

    def test_it_names_the_command(self):
        from yvsai.backend import ports

        s, p = occupied()
        self.addCleanup(s.close)
        self.assertTrue(str(ports.holder(p)).strip())

    def test_the_holder_is_one_line(self):
        # It is drawn into a note, and a note is a row. A shell
        # one-liner carries its own newlines in argv.
        from yvsai.backend import ports

        s, p = occupied()
        self.addCleanup(s.close)
        self.assertNotIn("\n", str(ports.holder(p)))

    def test_an_unheld_port_has_no_holder(self):
        # The control.
        from yvsai.backend import ports

        self.assertIsNone(ports.holder(spare()))


class _Answers(http.server.BaseHTTPRequestHandler):
    """Whatever the test put in `body`, at every path."""

    body: dict = {}

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(self.body).encode())

    def log_message(self, *a):  # keep the suite quiet
        pass


class AdoptionAsksForAModel(unittest.TestCase):
    def serve(self, body: dict) -> int:
        cls = type("H", (_Answers,), {"body": body})
        srv = http.server.HTTPServer(("127.0.0.1", 0), cls)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def probe(self, body: dict) -> bool:
        from yvsai.backend.server import ServerManager

        m = ServerManager()
        m.state.port = self.serve(body)
        return m.is_model_server(timeout=2.0)

    def test_a_models_list_is_a_model_server(self):
        self.assertTrue(self.probe({"data": [{"id": "some-model"}]}))

    def test_props_naming_a_model_is_a_model_server(self):
        self.assertTrue(self.probe({"model_path": "/models/some.gguf"}))

    def test_a_stranger_answering_200_is_not(self):
        # THE control, and the decision this whole change turns on.
        # Loosening the probe to "any 200" passes every other test
        # here.
        self.assertFalse(self.probe({"hello": "world"}))

    def test_an_empty_model_list_is_not(self):
        # A server that is up but has nothing loaded cannot answer a
        # request
        self.assertFalse(self.probe({"data": []}))


class AWalkedPortIsNeverSaved(unittest.TestCase):
    """app.py merges state.settings into self.settings and SAVES IT."""

    def test_the_launch_line_and_the_stored_dict_disagree(self):
        import inspect

        from yvsai.backend import server

        src = inspect.getsource(server.ServerManager.start)
        self.assertIn("dict(attempt, port=port)", src)
        self.assertIn("self.state.settings = attempt", src)


class ABindFailureIsNotAFitFailure(unittest.TestCase):
    def test_the_log_needle_exists(self):
        import inspect

        from yvsai.backend import server

        self.assertIn(
            "couldn't bind",
            inspect.getsource(server.ServerManager._tail_error),
        )

    def test_the_chain_stops_rather_than_walking_vram(self):
        import inspect

        from yvsai.backend import server

        src = inspect.getsource(server.ServerManager.start)
        self.assertIn('if "bind" in self.state.last_error.lower():', src)
        self.assertIn("break", src)

    def test_the_port_is_resolved_before_the_chain(self):
        # Order is the whole fix. Resolving inside the loop would ask
        # the bind question five times and still never move the port.
        import inspect

        from yvsai.backend import server

        src = inspect.getsource(server.ServerManager.start)
        # The chain is walked by index now so the loop is a `while`.
        loop = "while i < len(chain)"
        self.assertIn("resolve_port", src)
        self.assertIn(loop, src, "the chain loop is spelled another way")
        self.assertLess(src.index("resolve_port"), src.index(loop))


if __name__ == "__main__":
    unittest.main()


class TheChainStopsAtABindFailure(unittest.TestCase):
    """Behavioural, against a real subprocess that refuses to bind."""

    def setUp(self):
        import os
        import stat
        import tempfile

        d = Path(tempfile.mkdtemp())
        self.counter = d / "runs"
        fake = d / "llama-server-stub"
        fake.write_text(
            "#!/bin/sh\n"
            f"echo x >> {self.counter}\n"
            "echo \"E srv start: couldn't bind HTTP server socket, "
            'hostname: 127.0.0.1, port: 8080"\n'
            "exit 1\n"
        )
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        old = os.environ.get("YVSAI_LLAMA_SERVER")
        os.environ["YVSAI_LLAMA_SERVER"] = str(fake)
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_LLAMA_SERVER", old)
                if old is not None
                else os.environ.pop("YVSAI_LLAMA_SERVER", None)
            )
        )

    def run_start(self) -> tuple[bool, object]:
        from yvsai.backend import models as models_mod
        from yvsai.backend.server import ServerManager

        m = ServerManager()
        m.kill_orphans = lambda: 0  # see the class docstring
        model = models_mod.Model(
            path=Path("/nonexistent.gguf"), name="t", size_bytes=1
        )
        ok = m.start(model, {"port": spare()}, boot_timeout_s=5)
        return ok, m

    def attempts(self) -> int:
        try:
            return len(self.counter.read_text().split())
        except OSError:
            return 0

    def test_it_launches_once_not_five_times(self):
        ok, _ = self.run_start()
        self.assertFalse(ok)
        self.assertEqual(self.attempts(), 1, "the VRAM chain walked anyway")

    def test_the_error_names_the_port(self):
        # What the user actually reads: load() prints "could not start:
        # {last_error}".
        _, m = self.run_start()
        self.assertIn("is in use", m.state.last_error)
        self.assertRegex(m.state.last_error, r"port \d+")

    def test_the_error_is_one_line(self):
        _, m = self.run_start()
        self.assertNotIn("\n", m.state.last_error)
