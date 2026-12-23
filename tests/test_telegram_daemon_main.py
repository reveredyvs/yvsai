"""`yvsai --telegram-daemon`, the real process: it listens, answers, ends on
SIGTERM with its socket gone, and a second start names the first.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.fake_telegram import OWNER, TOKEN, FakeTelegram
from yvsai import paths
from yvsai.core.telegram import proto

SRC = Path(__file__).resolve().parents[1] / "src"
START_WALL = 60.0


@contextlib.contextmanager
def _at(home: str):
    """This process's paths pointed at the daemon's home for a moment, and put
    back after: never unset (tests/__init__.py set it)."""
    old = os.environ["YVSAI_HOME"]
    os.environ["YVSAI_HOME"] = home
    try:
        yield
    finally:
        os.environ["YVSAI_HOME"] = old


class ARealDaemonProcess(unittest.TestCase):
    owner = OWNER
    token = TOKEN

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tgdm")
        self.user = tempfile.mkdtemp(prefix="tgdu")
        for d in (self.home, self.user):
            self.addCleanup(shutil.rmtree, d, True)
        with _at(self.home):
            from yvsai.store import telegram as store

            store.save({**store.load(), "owner_chat_id": self.owner})
            self.sock_path = paths.telegram_socket()
            self.log_path = paths.telegram_daemon_log()
        self.fake = FakeTelegram()
        self.root, _ = self.fake.start()
        self.addCleanup(self.fake.stop)
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(self._end_all)

    def _env(self) -> dict:
        env = dict(os.environ)
        for k in (
            "YVSAI_SESSION",
            "YVSAI_SCOPE",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "DBUS_SESSION_BUS_ADDRESS",
            "YVSAI_TELEGRAM_API_KEY",
        ):
            env.pop(k, None)
        env.update(
            HOME=self.user,
            YVSAI_HOME=self.home,
            YVSAI_TELEGRAM_ROOT=self.root,
            PYTHONPATH=str(SRC),
            YVSAI_NO_SEED="1",
            YVSAI_LLAMA_SERVER="",
        )
        if self.token:
            env["YVSAI_TELEGRAM_API_KEY"] = self.token
        return env

    def start(self) -> subprocess.Popen:
        p = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--telegram-daemon"],
            env=self._env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.procs.append(p)
        return p

    def run_once(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "yvsai", "--telegram-daemon"],
            env=self._env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=START_WALL,
        )

    def _end_all(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=30)

    def wait_listening(self, p: subprocess.Popen) -> None:
        end = time.monotonic() + START_WALL
        while time.monotonic() < end:
            if self.sock_path.exists():
                return
            if p.poll() is not None:
                _out, err = p.communicate()
                self.fail(f"exited {p.returncode} before listening: {err}")
            time.sleep(0.05)
        self.fail("the socket never appeared")

    def hello(self):
        with _at(self.home):
            sock = proto.connect(5.0)
            sock.sendall(proto.encode(proto.hello("terminal", None)))
        return sock

    def expect(self, sock, t: str, timeout: float = 10.0) -> dict:
        reader = proto.Reader()
        sock.settimeout(timeout)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            data = sock.recv(65536)
            if not data:
                break
            for m in reader.feed(data):
                if m.get("t") == t:
                    return m
        self.fail(f"no {t}")

    def test_it_listens_answers_and_ends_on_sigterm(self):
        p = self.start()
        self.wait_listening(p)
        sock = self.hello()
        self.addCleanup(sock.close)
        self.expect(sock, "welcome")
        sock.sendall(proto.encode({"t": "status", "id": "s"}))
        got = self.expect(sock, "status")
        self.assertEqual(got["pid"], p.pid)
        self.fake.wait_for("getUpdates", timeout=START_WALL)
        p.send_signal(signal.SIGTERM)
        _out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        self.assertFalse(self.sock_path.exists())
        log = self.log_path.read_text()
        self.assertIn(f"pid {p.pid}", log)
        self.assertNotIn(TOKEN, log)

    def test_a_second_start_names_the_first(self):
        p = self.start()
        self.wait_listening(p)
        r = self.run_once()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn(str(p.pid), r.stderr)
        # The first is untouched by the second's refusal.
        self.assertIsNone(p.poll())
        self.assertTrue(self.sock_path.exists())
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0)


class NoTokenSaysSo(ARealDaemonProcess):
    token = ""

    def test_it_says_where_one_goes_and_listens_on_nothing(self):
        r = self.run_once()
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("token", r.stderr)
        self.assertIn("/telegram", r.stderr)
        self.assertFalse(self.sock_path.exists())
        self.assertEqual(self.fake.calls, [])

    def test_said_once_where_stderr_is_the_log(self):
        # How a session launches it: stderr pointed at the log.
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "ab") as err:
            r = subprocess.run(
                [sys.executable, "-m", "yvsai", "--telegram-daemon"],
                env=self._env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                timeout=START_WALL,
            )
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.log_path.read_text().count("no Telegram bot"), 1)

    test_it_listens_answers_and_ends_on_sigterm = None
    test_a_second_start_names_the_first = None


class NoOwnerOnlyPairs(ARealDaemonProcess):
    owner = 0

    def test_it_listens_and_says_it_is_only_pairing(self):
        p = self.start()
        self.wait_listening(p)
        self.fake.wait_for("getUpdates", timeout=START_WALL)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertIn("pairing", self.log_path.read_text())

    test_it_listens_answers_and_ends_on_sigterm = None
    test_a_second_start_names_the_first = None


if __name__ == "__main__":
    unittest.main()
