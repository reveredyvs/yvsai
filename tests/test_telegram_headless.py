"""A phone session with no terminal (`core/telegram/headless.py`): the real
process, against `tests/fake_daemon.py` for the phone daemon and
`tests/test_print_run`'s stub for the model.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid as _uuid
from pathlib import Path
from unittest import mock

from tests import test_print_run as pr
from tests.fake_daemon import FakeDaemon

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

RUN = (
    "import sys\n"
    "from yvsai.core.telegram import headless\n"
    "sys.exit(headless.main(sys.argv[1:]))\n"
)
TOKEN = "launch-token-for-the-test"


class _Session(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        import threading

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), pr._Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        pr.RELEASE.set()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        pr.SCRIPT.clear()
        pr.SEEN.clear()
        pr.RELEASE.clear()
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-tgh-home-"))
        self.work = Path(tempfile.mkdtemp(prefix="yvsai-tgh-work-"))
        self.guard_dir = Path(tempfile.mkdtemp(prefix="yvsai-tgh-guard-"))
        self.user_home = Path(tempfile.mkdtemp(prefix="yvsai-tgh-user-"))
        for d in (self.home, self.work, self.guard_dir, self.user_home):
            self.addCleanup(shutil.rmtree, d, True)
        (self.guard_dir / "sitecustomize.py").write_text(pr._GUARD)
        self.mark = self.guard_dir / "mark"
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.free_port = sock.getsockname()[1]
        sock.close()
        # The daemon's half lives in this process, so its socket and
        # key are the session's home's.
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        from yvsai.core.telegram import proto

        proto.make_key()
        self.daemon = FakeDaemon()
        self.daemon.answers["hello"] = lambda m: [
            {
                "t": "welcome",
                "v": proto.PROTO,
                "version": "t",
                "lease": True,
            }
        ]
        self.daemon.start()
        self.addCleanup(self.daemon.stop)
        self.procs: list[subprocess.Popen] = []
        self.provider()
        self.settings()

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait(10)
            for f in (p.stdout, p.stderr):
                if f is not None:
                    f.close()

    # -- the world ------------------------------------------------------

    def provider(self, port=None, active=True):
        (self.home / "providers.toml").write_text(
            ('_active = "stub"\n\n' if active else "") + "[stub]\n"
            f'base_url = "http://127.0.0.1:{port or self.port}/v1"\n'
            'model = "stub-model"\n'
            'note = ""\n'
            'auth_header = "Authorization"\n'
            'auth_prefix = "Bearer "\n'
        )

    def settings(self, **kw):
        kw.setdefault("port", self.free_port)
        (self.home / "settings.json").write_text(json.dumps(kw))

    def env(self, **kw):
        env = dict(os.environ)
        for k in ("YVSAI_SESSION", "YVSAI_SCOPE", "DISPLAY"):
            env.pop(k, None)
        env["YVSAI_HOME"] = str(self.home)
        env["HOME"] = str(self.user_home)
        env["YVSAI_STUB_API_KEY"] = "sk-stub-key"
        env["PYTHONPATH"] = f"{self.guard_dir}{os.pathsep}{SRC}"
        env["YVSAI_TEST_GUARD"] = str(self.mark)
        env["YVSAI_NO_SEED"] = "1"
        env["YVSAI_TELEGRAM_LAUNCH"] = TOKEN
        env.update(kw)
        return env

    def start(self, uid: str, argv=None, **env) -> subprocess.Popen:
        cmd = argv or [sys.executable, "-c", RUN, uid]
        p = subprocess.Popen(
            cmd,
            cwd=self.work,
            env=self.env(**env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.procs.append(p)
        return p

    def ended(self, p: subprocess.Popen, timeout: float = 30) -> int:
        try:
            p.wait(timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(10)
            self.fail(f"the session did not end; stderr:\n{self.err(p)}")
        return p.returncode

    def err(self, p) -> str:
        try:
            return (
                (p.stderr.read() or "")[-3000:] if p.poll() is not None else ""
            )
        except (OSError, ValueError):
            return ""

    # -- the daemon's side ---------------------------------------------

    def hello(self, timeout: float = 60.0) -> dict:
        m = self.daemon.wait_for(lambda m: m.get("t") == "hello", timeout)
        self.assertIsNotNone(m, "the session never said hello")
        return m

    def ready(self, timeout: float = 60.0) -> None:
        """Once the session has claimed: its boot and its resume are behind it,
        and a line pushed now is a turn."""
        self.hello(timeout)
        m = self.daemon.wait_for(lambda m: m.get("t") == "claim", timeout)
        self.assertIsNotNone(m, "the session never claimed its conversation")

    def phone(self, text: str, update: int | None = None) -> None:
        msg = {
            "t": "phone_message",
            "mid": 1,
            "text": text,
            "sent_at": time.time(),
        }
        if update is not None:
            msg["update"] = update
        self.daemon.push(msg)

    def said(self, verb: str, update: int, timeout: float = 30.0):
        """The session's `took` or `held` for `update`, or None."""
        return self.daemon.wait_for(
            lambda m: m.get("t") == verb and m.get("update") == update,
            timeout,
        )

    def turn_end(self, after: int = 0, timeout: float = 60.0) -> dict:
        m = self.daemon.wait_for(
            lambda m: (
                m.get("t") == "turn"
                and m.get("phase") == "end"
                and int(m.get("turn") or 0) > after
            ),
            timeout,
        )
        self.assertIsNotNone(m, "the turn never ended")
        return m


class AnswersAndSays(_Session):
    def test_a_phone_line_is_a_turn_said_from_start_to_end(self):
        f = self.work / "notes.txt"
        f.write_text("hello\n")
        pr.SCRIPT[:] = [
            ("call", "read_file", {"path": str(f)}),
            ("text", "the-answer-xyzzy"),
        ]
        uid = _uuid.uuid4().hex
        p = self.start(uid)
        hello = self.hello()
        self.assertEqual(hello["role"], "headless")
        self.assertEqual(hello.get("launch"), TOKEN)
        self.ready()
        self.phone("read the notes")
        end = self.turn_end()
        self.assertEqual(end["fallback"], "the-answer-xyzzy")
        self.assertTrue(end["from_phone"])
        verbs = self.daemon.verbs()
        self.assertIn("progress", verbs)
        start = self.daemon.wait_for(
            lambda m: m.get("t") == "turn" and m.get("phase") == "start"
        )
        self.assertTrue(start["from_phone"])
        claim = self.daemon.wait_for(lambda m: m.get("t") == "claim")
        self.assertEqual(claim["conv"]["uuid"], uid)
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))
        self.assertFalse(self.mark.exists())

    def test_the_boot_gates_hold(self):
        """No scheduled task fires and no watch window is armed in a session
        nobody sees; the guard's atexit records both."""
        uid = _uuid.uuid4().hex
        p = self.start(uid)
        self.ready()
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))
        seen = json.loads(Path(str(self.mark) + ".seen").read_text())
        self.assertFalse(seen["ticker"])
        self.assertFalse(seen["watch_auto"])


class ResumesTheRow(_Session):
    def test_a_second_session_for_the_uuid_carries_the_first_turn(self):
        uid = _uuid.uuid4().hex
        pr.SCRIPT[:] = [("text", "first answer")]
        p = self.start(uid)
        self.ready()
        self.phone("remember plover-quasar")
        self.turn_end()
        claim = self.daemon.wait_for(
            lambda m: m.get("t") == "conv" and m["conv"].get("id")
        )
        self.assertIsNotNone(claim, "the first turn's row was never said")
        row = claim["conv"]["id"]
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))

        self.daemon.received.clear()
        pr.SEEN.clear()
        pr.SCRIPT[:] = [("text", "second answer")]
        p = self.start(uid)
        self.ready()
        claim = self.daemon.wait_for(lambda m: m.get("t") == "claim")
        self.assertEqual(claim["conv"]["id"], row)
        self.assertEqual(claim["conv"]["uuid"], uid)
        self.phone("what did I say")
        self.turn_end()
        sent = json.dumps(pr.SEEN[-1]["messages"])
        self.assertIn("plover-quasar", sent)
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))


class IdleExits(_Session):
    def test_it_ends_once_nothing_has_happened_for_the_idle_time(self):
        p = self.start(_uuid.uuid4().hex, YVSAI_PHONE_IDLE_S="2")
        self.ready()
        began = time.monotonic()
        self.assertEqual(self.ended(p, 30), 0, self.err(p))
        self.assertGreaterEqual(time.monotonic() - began, 1.5)
        self.assertIsNotNone(
            self.daemon.wait_for(lambda m: m.get("t") == "release", 5)
        )


class YieldEnds(_Session):
    def test_a_yield_while_idle_ends_it(self):
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_a_yield_mid_turn_lets_the_turn_finish(self):
        self.settings(permission_mode="yolo")
        pr.SCRIPT[:] = [
            ("call", "bash", {"command": "sleep 2"}),
            ("text", "slept"),
        ]
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("sleep a little")
        self.assertIsNotNone(
            self.daemon.wait_for(
                lambda m: m.get("t") == "turn" and m.get("phase") == "start",
                30,
            )
        )
        self.daemon.push({"t": "yield"})
        end = self.turn_end()
        self.assertEqual(end["fallback"], "slept")
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_bridge_off_ends_it_too(self):
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.daemon.push({"t": "bridge_off"})
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_the_socket_closing_ends_it(self):
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.daemon.stop()
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_sigterm_ends_it_and_lets_the_conversation_go(self):
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        p.terminate()
        self.assertEqual(self.ended(p), 0, self.err(p))
        self.assertIsNotNone(
            self.daemon.wait_for(lambda m: m.get("t") == "release", 5)
        )

    def test_quit_from_the_phone_ends_it(self):
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("/quit")
        self.assertEqual(self.ended(p), 0, self.err(p))


class AMessageIsTakenWhenItRuns(_Session):
    """A phone message is the session's to answer only once it runs."""

    def test_a_line_is_taken_as_its_turn_starts_and_not_before(self):
        self.settings(permission_mode="yolo")
        pr.SCRIPT[:] = [
            ("call", "bash", {"command": "sleep 2"}),
            ("text", "slept"),
            ("text", "second"),
        ]
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("sleep a little", update=51)
        self.assertIsNotNone(self.said("took", 51), "the first was not taken")
        self.phone("and then this", update=52)
        # The first turn sleeps two seconds: the second line waits
        # behind it, and is not the session's yet.
        self.assertIsNone(
            self.said("took", 52, 0.8),
            "a line queued behind a turn was taken before it ran",
        )
        first = self.turn_end()
        self.assertEqual(first["fallback"], "slept")
        self.assertIsNotNone(self.said("took", 52), "the second never ran")
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_a_held_line_is_held_and_not_taken_at_its_idle_end(self):
        self.provider(active=False)
        p = self.start(_uuid.uuid4().hex, YVSAI_PHONE_IDLE_S="3")
        self.ready()
        self.phone("are you there", update=61)
        self.assertIsNotNone(self.said("held", 61), "it was not said held")
        self.assertEqual(self.ended(p, 40), 0, self.err(p))
        self.assertIsNone(self.said("took", 61, 0.2))
        self.assertNotIn("Not run", json.dumps(self.daemon.received))

    def test_a_line_behind_the_turn_it_yields_after_is_left_unsaid(self):
        self.settings(permission_mode="yolo")
        pr.SCRIPT[:] = [
            ("call", "bash", {"command": "sleep 2"}),
            ("text", "slept"),
        ]
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("sleep a little", update=71)
        self.assertIsNotNone(self.said("took", 71))
        self.phone("and then this", update=72)
        self.daemon.push({"t": "yield"})
        self.turn_end()
        self.assertEqual(self.ended(p), 0, self.err(p))
        self.assertIsNone(self.said("took", 72, 0.2))
        self.assertNotIn("Not run", json.dumps(self.daemon.received))
        self.assertEqual(len(pr.SEEN), 2, "the second line was run")

    def test_bridge_off_with_a_held_line_takes_nothing(self):
        self.provider(active=False)
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("are you there", update=81)
        self.assertIsNotNone(self.said("held", 81))
        self.daemon.push({"t": "bridge_off"})
        self.assertEqual(self.ended(p), 0, self.err(p))
        self.assertIsNone(self.said("took", 81, 0.2))

    def test_a_line_left_behind_a_stopped_turn_is_held_at_the_end(self):
        """A stop skips the lines queued behind the turn, as Esc does at a
        terminal."""
        self.settings(permission_mode="yolo")
        pr.SCRIPT[:] = [
            ("call", "bash", {"command": "sleep 20"}),
            ("text", "slept"),
        ]
        p = self.start(_uuid.uuid4().hex, YVSAI_PHONE_IDLE_S="3")
        self.ready()
        self.phone("sleep a while", update=91)
        self.assertIsNotNone(self.said("took", 91))
        self.phone("and then this", update=92)
        self.assertIsNotNone(
            self.daemon.wait_for(
                lambda m: m.get("t") == "turn" and m.get("phase") == "start",
                30,
            )
        )
        self.daemon.push({"t": "stop"})
        self.assertEqual(self.ended(p, 60), 0, self.err(p))
        self.assertIsNotNone(self.said("held", 92, 1), "it was not held")
        self.assertIsNone(self.said("took", 92, 0.1))


class NeverStartsAServer(_Session):
    def test_no_provider_and_no_server_starts_and_kills_nothing(self):
        (self.home / "providers.toml").unlink()
        p = self.start(_uuid.uuid4().hex, YVSAI_PHONE_IDLE_S="2")
        self.ready()
        self.phone("hello?")
        self.assertEqual(self.ended(p, 40), 0, self.err(p))
        self.assertFalse(
            self.mark.exists(), self.mark.exists() and self.mark.read_text()
        )
        self.assertEqual(pr.SEEN, [])


class ALocalLoadIsRefused(unittest.TestCase):
    """`/model N` from the phone would start a llama-server, and `start()` runs
    `kill_orphans` first."""

    def test_start_and_the_sweep_answer_without_running(self):
        from yvsai.backend import server
        from yvsai.core.telegram import headless

        boom = mock.Mock(side_effect=AssertionError("a real start ran"))
        with (
            mock.patch.object(server.ServerManager, "start", boom),
            mock.patch.object(server.ServerManager, "kill_orphans", boom),
        ):
            srv = server.ServerManager()
            headless.refuse_local(srv)
            self.assertFalse(srv.start(object(), {}))
            self.assertEqual(srv.state.last_error, headless.NO_LOCAL)
            self.assertEqual(srv.kill_orphans(), 0)
        boom.assert_not_called()
        self.assertNotIn("Telegram", headless.NO_LOCAL)


class TheTerminalsPathsAreClosed(unittest.TestCase):
    """What only a user at a terminal answers, held off in a session the phone
    daemon started: built in this process with no boot, since each is one
    method asked of the session."""

    def setUp(self):
        from yvsai.core.telegram import headless

        self.s = headless._make()

    def test_a_secret_is_never_read_from_the_tty(self):
        from yvsai import app

        with mock.patch.object(
            app.prov,
            "prompt_secret",
            side_effect=AssertionError("the tty was read"),
        ):
            self.assertIsNone(self.s.ask_secret("key> ", "the key"))

    def test_hooks_fire_only_to_refuse(self):
        from yvsai import app

        fired = []
        with (
            mock.patch.object(app.hooks, "active", return_value={}),
            mock.patch.object(
                app.hooks,
                "fire",
                side_effect=lambda ev, cfg, f: fired.append(ev) or None,
            ),
        ):
            self.s._can_play = False
            self.s._hook("turn_end")
            self.s._hook("ask")
            self.s._hook("approval", command="ls")
        self.assertEqual(fired, ["approval"])

    def test_the_init_offer_is_never_made(self):
        from yvsai.core import projectdoc

        # The note itself stood in, since the working folder of this
        # suite has an instructions file and the real one would answer
        # "" there.
        with mock.patch.object(
            projectdoc, "missing_note", return_value="[offer /init]"
        ):
            self.assertEqual(self.s._missing_doc_note(), "")


class NoModelIsSaid(_Session):
    def test_the_phone_is_told_why_and_the_move(self):
        (self.home / "providers.toml").unlink()
        p = self.start(_uuid.uuid4().hex, YVSAI_PHONE_IDLE_S="3")
        self.ready()
        said = self.daemon.wait_for(
            lambda m: m.get("t") == "say" and m.get("kind") == "notice", 30
        )
        self.assertIsNotNone(said, "nothing was said of the missing model")
        self.assertIn("/model", said["text"])
        self.assertNotIn("Telegram", said["text"])
        self.ended(p, 40)

    def test_a_line_waits_for_a_model_and_runs_once_there_is_one(self):
        """The move the notice names is reachable: the session stays, a line
        from the phone is held rather than lost, and once a model answers it is
        the turn it would have been."""
        # Configured and not chosen: nothing answers until the phone
        # chooses it.
        self.provider(active=False)
        pr.SCRIPT[:] = [("text", "now-i-can")]
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("are you there")
        held = self.daemon.wait_for(
            lambda m: (
                m.get("t") == "say"
                and m.get("kind") == "notice"
                and "held" in m.get("text", "")
            ),
            30,
        )
        self.assertIsNotNone(held, "the held line was not said")
        self.assertEqual(pr.SEEN, [])
        self.phone("/provider use stub")
        end = self.turn_end()
        self.assertEqual(end["fallback"], "now-i-can")
        self.assertIn("are you there", json.dumps(pr.SEEN[-1]["messages"]))
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))


class TheLineIsInTheEnvironment(_Session):
    def test_the_model_is_told_no_terminal_is_open(self):
        from yvsai.core.session import PHONE_SESSION_LINE

        pr.SCRIPT[:] = [("text", "ok")]
        p = self.start(_uuid.uuid4().hex)
        self.ready()
        self.phone("hi")
        self.turn_end()
        system = " ".join(
            str(m.get("content", ""))
            for m in pr.SEEN[0]["messages"]
            if m.get("role") == "system"
        )
        self.assertIn(PHONE_SESSION_LINE.strip(), system)
        self.assertNotIn("Telegram", PHONE_SESSION_LINE)
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))


class Refusals(_Session):
    def test_inside_yvsai_it_refuses_and_says_no_hello(self):
        p = self.start(_uuid.uuid4().hex, YVSAI_SESSION="abc")
        self.assertEqual(self.ended(p), 2)
        self.assertNotIn("hello", self.daemon.verbs())

    def test_no_daemon_is_exit_1(self):
        self.daemon.stop()
        p = self.start(_uuid.uuid4().hex)
        self.assertEqual(self.ended(p, 60), 1)
        self.assertFalse(self.mark.exists())


class ThroughTheCommandLine(_Session):
    """The daemon starts `yvsai --telegram-session <uuid>`, so the real entry
    point is what runs: its umask, its PYTHONPATH and its TLS store first, then
    this door."""

    def argv(self, uid: str) -> list[str]:
        return [sys.executable, "-m", "yvsai", "--telegram-session", uid]

    def test_the_first_argument_starts_a_phone_session(self):
        uid = _uuid.uuid4().hex
        p = self.start(uid, argv=self.argv(uid))
        self.ready()
        self.daemon.push({"t": "yield"})
        self.assertEqual(self.ended(p), 0, self.err(p))

    def test_inside_yvsai_it_is_refused_by_the_entry_point_too(self):
        uid = _uuid.uuid4().hex
        p = self.start(uid, argv=self.argv(uid), YVSAI_SESSION="abc")
        self.assertEqual(self.ended(p), 2, self.err(p))
        self.assertNotIn("hello", self.daemon.verbs())


if __name__ == "__main__":
    unittest.main()
