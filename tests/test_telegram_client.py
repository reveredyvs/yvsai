"""A session's end of the phone daemon's socket (`core/telegram/client.py`) and
starting the daemon (`core/telegram/launch.py`), against a real socket served
by `tests/fake_daemon.py`.
"""

import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

from tests import SLACK
from yvsai import paths
from yvsai.core.telegram import client as client_mod
from yvsai.core.telegram import launch, proto
from tests.fake_daemon import FakeDaemon

CONV = {
    "id": 7,
    "uuid": "u-7",
    "folder": "/tmp/p",
    "title": "a conversation",
    "scope": "p",
}


class _Home(unittest.TestCase):
    """Each test in a home of its own, so the socket and the key are its own
    and a daemon left by one test is never met by the next."""

    def setUp(self):
        d = tempfile.mkdtemp(prefix="tg-cl-")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": d})
        p.start()
        self.addCleanup(p.stop)
        self.got: list[dict] = []
        self._got = threading.Condition()

    def on_message(self, msg):
        with self._got:
            self.got.append(msg)
            self._got.notify_all()

    def wait_got(self, pred, timeout=3.0):
        end = time.monotonic() + timeout
        with self._got:
            while True:
                hits = [m for m in self.got if pred(m)]
                if hits:
                    return hits[0]
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._got.wait(left)

    def daemon(self, **kw):
        fake = FakeDaemon(**kw).start()
        self.addCleanup(fake.stop)
        return fake

    def client(self, role="terminal", conv=CONV, **kw):
        c = client_mod.Client(role, conv, self.on_message, **kw)
        self.addCleanup(c.close)
        return c


class HelloCarriesTheKey(_Home):
    def test_the_hello_names_the_key_the_role_and_the_conversation(self):
        key = proto.make_key()
        fake = self.daemon()
        c = self.client()
        self.assertTrue(c.start())
        hello = fake.wait_for(lambda m: m["t"] == "hello")
        self.assertIsNotNone(hello)
        self.assertEqual(hello["key"], key)
        self.assertEqual(hello["role"], "terminal")
        self.assertEqual(hello["conv"], CONV)
        self.assertEqual(hello["pid"], os.getpid())
        self.assertEqual(hello["v"], proto.PROTO)
        self.assertIsNone(proto.check(hello, proto.IN))

    def test_a_launch_token_rides_the_hello(self):
        proto.make_key()
        fake = self.daemon()
        c = self.client(role="headless", launch="tok-1")
        self.assertTrue(c.start())
        hello = fake.wait_for(lambda m: m["t"] == "hello")
        self.assertEqual(hello["launch"], "tok-1")

    def test_no_daemon_is_false_and_quick(self):
        c = self.client()
        t0 = time.monotonic()
        self.assertFalse(c.start())
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_a_refusal_is_false_and_kept(self):
        proto.make_key()
        fake = self.daemon(welcome=False)
        fake.answers["hello"] = lambda m: [{"t": "refused", "why": "key"}]
        c = self.client()
        self.assertFalse(c.start())
        self.assertEqual(c.refused, "key")


class SendNeverBlocks(_Home):
    def test_a_daemon_that_stops_reading_costs_a_send_nothing(self):
        proto.make_key()
        self.daemon(read=False)
        c = self.client()
        self.assertTrue(c.start())
        text = "x" * 16_000
        worst = 0.0
        for _ in range(600):
            t0 = time.monotonic()
            c.send({"t": "progress", "turn": 1, "ev": "call", "doing": text})
            worst = max(worst, time.monotonic() - t0)
        self.assertLess(worst, 0.05 * SLACK)
        # And closing does not wait on the writer stuck in the kernel.
        t0 = time.monotonic()
        c.close()
        self.assertLess(time.monotonic() - t0, 1.5)


class ACloseSendsWhatWasQueued(_Home):
    """A terminal lets its conversation go with a `release` and closes on the
    next line; dropped with the queue, the daemon held the lease until it
    noticed the socket end."""

    def test_a_release_before_close_reaches_the_daemon(self):
        proto.make_key()
        fake = self.daemon()
        c = self.client()
        self.assertTrue(c.start())
        for i in range(50):
            c.send({"t": "progress", "turn": 1, "ev": "call", "n": i})
        c.send({"t": "release"})
        c.close(flush=1.0)
        self.assertIsNotNone(fake.wait_for(lambda m: m["t"] == "release"))

    def test_a_daemon_that_stops_reading_holds_it_no_longer(self):
        proto.make_key()
        self.daemon(read=False)
        c = self.client()
        self.assertTrue(c.start())
        for _ in range(300):
            c.send(
                {
                    "t": "progress",
                    "turn": 1,
                    "ev": "call",
                    "doing": "x" * 16_000,
                }
            )
        t0 = time.monotonic()
        c.close(flush=0.5)
        self.assertLess(time.monotonic() - t0, 2.5)


class RequestGetsItsReply(_Home):
    def test_the_reply_with_the_same_id(self):
        proto.make_key()
        fake = self.daemon()
        fake.answers["status"] = lambda m: [
            {"t": "status", "id": "other"},
            {"t": "status", "id": m["id"], "up": True},
        ]
        c = self.client()
        self.assertTrue(c.start())
        r = c.request({"t": "status"}, timeout=2.0)
        self.assertIsNotNone(r)
        self.assertTrue(r["up"])
        sent = fake.wait_for(lambda m: m["t"] == "status")
        self.assertEqual(r["id"], sent["id"])
        self.assertIsNotNone(self.wait_got(lambda m: m.get("id") == "other"))

    def test_only_the_verb_asked_for(self):
        proto.make_key()
        fake = self.daemon()
        fake.answers["say"] = lambda m: [
            {"t": "said", "id": m["id"], "ok": True},
            {"t": "reply", "id": m["id"], "text": "yes"},
        ]
        c = self.client()
        self.assertTrue(c.start())
        r = c.request(
            {"t": "say", "id": "s1", "text": "hi", "wait": True},
            timeout=2.0,
            want=("reply",),
        )
        self.assertEqual(r["text"], "yes")

    def test_no_reply_in_time_is_none(self):
        proto.make_key()
        self.daemon()
        c = self.client()
        self.assertTrue(c.start())
        self.assertIsNone(c.request({"t": "status"}, timeout=0.2))

    def test_not_connected_is_none_at_once(self):
        c = self.client()
        t0 = time.monotonic()
        self.assertIsNone(c.request({"t": "status"}, timeout=5.0))
        self.assertLess(time.monotonic() - t0, 0.5 * SLACK)


class ADaemonThatDiesMidCard(_Home):
    """Review Focus 1: a card in flight when the daemon dies resolves to no
    answer, never a refusal; the loss is said once; the client finds the daemon
    again and holds its conversation again."""

    def test_the_card_is_unanswered_and_the_claim_comes_back(self):
        proto.make_key()
        fake = self.daemon()
        launches = []
        with (
            mock.patch.object(client_mod, "RETRY_S", 0.1),
            mock.patch.object(client_mod, "MAX_LAUNCHES", 1000),
            mock.patch.object(
                client_mod.launch,
                "ensure_running",
                lambda timeout=5.0: launches.append(1) or False,
            ),
        ):
            c = self.client(keep=lambda: True)
            self.assertTrue(c.start())
            c.send({"t": "claim", "conv": CONV})
            c.send(
                {
                    "t": "card",
                    "id": "c1",
                    "kind": "approval",
                    "command": "rm x",
                    "buttons": ["once", "deny"],
                }
            )
            self.assertIsNotNone(fake.wait_for(lambda m: m["t"] == "card"))
            claim = fake.wait_for(lambda m: m["t"] == "claim")

            fake.stop()
            answer = self.wait_got(
                lambda m: m["t"] == "answer" and m["id"] == "c1"
            )
            self.assertIsNotNone(answer)
            self.assertIsNone(answer["choice"])
            self.assertIsNotNone(self.wait_got(lambda m: m["t"] == "lost"))

            time.sleep(0.5)
            self.assertEqual([m["t"] for m in self.got].count("lost"), 1)
            self.assertGreaterEqual(len(launches), 1)

            again = self.daemon()
            hello = again.wait_for(lambda m: m["t"] == "hello", timeout=3.0)
            self.assertIsNotNone(hello)
            self.assertEqual(hello["conv"], CONV)
            reclaim = again.wait_for(lambda m: m["t"] == "claim")
            self.assertEqual(reclaim, claim)
            self.assertEqual([m["t"] for m in self.got].count("lost"), 1)
            self.assertNotIn("card", again.verbs())

    def test_an_answered_card_is_not_answered_again(self):
        proto.make_key()
        fake = self.daemon()
        c = self.client()
        self.assertTrue(c.start())
        c.send({"t": "card", "id": "c2", "kind": "approval"})
        fake.wait_for(lambda m: m["t"] == "card")
        fake.push({"t": "answer", "id": "c2", "choice": "once"})
        self.assertIsNotNone(self.wait_got(lambda m: m["t"] == "answer"))
        fake.stop()
        self.assertIsNotNone(self.wait_got(lambda m: m["t"] == "lost"))
        answers = [m for m in self.got if m["t"] == "answer"]
        self.assertEqual([a["choice"] for a in answers], ["once"])

    def test_without_keep_a_loss_ends_it(self):
        proto.make_key()
        fake = self.daemon()
        launches = []
        with mock.patch.object(
            client_mod.launch,
            "ensure_running",
            lambda timeout=5.0: launches.append(1) or False,
        ):
            c = self.client(role="headless")
            self.assertTrue(c.start())
            fake.stop()
            self.assertIsNotNone(self.wait_got(lambda m: m["t"] == "lost"))
            time.sleep(0.2)
        self.assertEqual(launches, [])
        self.assertFalse(c.connected())


class ADaemonThatWillNotStartIsLeftAlone(_Home):
    def test_it_gives_up_and_says_gone(self):
        proto.make_key()
        fake = self.daemon()
        launches = []
        with (
            mock.patch.object(client_mod, "RETRY_S", 0.05),
            mock.patch.object(
                client_mod.launch,
                "ensure_running",
                lambda timeout=5.0: launches.append(1) or False,
            ),
        ):
            c = self.client(keep=lambda: True)
            self.assertTrue(c.start())
            fake.stop()
            self.assertIsNotNone(
                self.wait_got(lambda m: m["t"] == "gone", timeout=3.0)
            )
            time.sleep(0.2)
        self.assertEqual(len(launches), client_mod.MAX_LAUNCHES)
        self.assertFalse(c.connected())


class EnsureRunningStartsOne(_Home):
    STUB = textwrap.dedent(
        """
        import json, os, socket, sys, time
        path = os.environ["FAKE_DAEMON_SOCKET"]
        with open(os.environ["FAKE_DAEMON_ARGV"], "w") as f:
            json.dump(sys.argv[1:], f)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX)
        s.bind(path)
        s.listen(4)
        s.settimeout(20)
        end = time.time() + 20
        while time.time() < end:
            try:
                c, _ = s.accept()
            except socket.timeout:
                break
            for line in c.makefile("rb"):
                m = json.loads(line)
                if m["t"] == "hello":
                    c.sendall(b'{"t":"welcome","v":1,"version":"x",'
                              b'"lease":false}\\n')
                elif m["t"] == "ping":
                    c.sendall((json.dumps({"t": "pong", "id": m["id"]})
                               + "\\n").encode())
                elif m["t"] == "shutdown":
                    os.unlink(path)
                    sys.exit(0)
            c.close()
        """
    )

    def test_the_socket_appears_and_stop_ends_it(self):
        d = tempfile.mkdtemp(prefix="tg-stub-")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, True))
        stub = os.path.join(d, "stub.py")
        argv_file = os.path.join(d, "argv.json")
        with open(stub, "w") as f:
            f.write(self.STUB)
        proto.make_key()
        env = {
            "FAKE_DAEMON_SOCKET": str(paths.telegram_socket()),
            "FAKE_DAEMON_ARGV": argv_file,
        }
        self.assertFalse(launch.running())
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(
                launch.paths, "self_argv", lambda: [sys.executable, stub]
            ),
        ):
            self.assertTrue(launch.ensure_running(timeout=5.0))
        self.assertTrue(launch.running())
        self.assertTrue(os.path.exists(paths.telegram_socket()))
        with open(argv_file) as f:
            import json

            self.assertEqual(json.load(f), ["--telegram-daemon"])
        self.assertTrue(launch.stop(timeout=5.0))
        self.assertFalse(launch.running())

    def test_running_is_said_without_starting_another(self):
        proto.make_key()
        self.daemon()
        spawned = []
        with mock.patch.object(
            launch.subprocess, "Popen", lambda *a, **k: spawned.append(a)
        ):
            self.assertTrue(launch.ensure_running(timeout=1.0))
        self.assertEqual(spawned, [])


class AShutdownIsHeard(_Home):
    """`/telegram off` said "the phone daemon did not stop" with the daemon
    running on, no shutdown begun."""

    def serve(self):
        import socket as _socket

        os.makedirs(
            os.path.dirname(str(paths.telegram_socket())), exist_ok=True
        )
        lst = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        lst.bind(str(paths.telegram_socket()))
        lst.listen(4)
        self.addCleanup(lst.close)
        heard: list[str] = []

        def one(conn):
            buf = b""
            with conn:
                conn.settimeout(3.0)
                try:
                    while b"\n" not in buf:
                        data = conn.recv(65536)
                        if not data:
                            return
                        buf += data
                    line, _, buf = buf.partition(b"\n")
                    proto.Reader().feed(line + b"\n")
                    time.sleep(0.3)
                    conn.sendall(
                        proto.encode(
                            {
                                "t": "welcome",
                                "v": proto.PROTO,
                                "version": "t",
                                "lease": False,
                            }
                        )
                    )
                except OSError:
                    heard.append("lost")
                    return
                rest = proto.Reader()
                for m in rest.feed(buf):
                    heard.append(m["t"])
                while True:
                    try:
                        data = conn.recv(65536)
                    except OSError:
                        return
                    if not data:
                        return
                    for m in rest.feed(data):
                        heard.append(m["t"])
                        if m["t"] == "ping":
                            conn.sendall(
                                proto.encode({"t": "pong", "id": m["id"]})
                            )

        def accept():
            while True:
                try:
                    conn, _ = lst.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(conn,), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()
        return heard

    def test_the_shutdown_reaches_a_daemon_slow_to_welcome(self):
        proto.make_key()
        heard = self.serve()
        launch._ask({"t": "shutdown"}, "terminal", None, 2.0)
        end = time.monotonic() + 3.0
        while time.monotonic() < end and not heard:
            time.sleep(0.05)
        time.sleep(0.2)
        self.assertNotIn("lost", heard, "the welcome found the socket closed")
        self.assertIn("shutdown", heard)

    def test_stop_waits_as_long_as_a_shutdown_takes(self):
        import inspect

        from yvsai.core.telegram import daemon

        wait = inspect.signature(launch.stop).parameters["timeout"].default
        self.assertGreater(wait, daemon.DRAIN_S + daemon.YIELD_S)


if __name__ == "__main__":
    unittest.main()
