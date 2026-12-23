from __future__ import annotations

import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import sandbox_home  # noqa: E402
from yvsai import paths  # noqa: E402
from yvsai.core.doctor import Finding, auto  # noqa: E402

FAIL = Finding(
    "extensions",
    "fail",
    "the MCP server docs did not start",
    route="program",
    fix="/mcp start docs",
    code="mcp-start-failed",
)
WARN = Finding("extensions", "warn", "a plugin waits", code="plugin-waiting")


class _Sync:
    """`threading.Thread` that runs its target where it is started, so a test
    reads what the thread said without waiting for it."""

    def __init__(self, target=None, **kw):
        self.target = target

    def start(self):
        self.target()


class _Case(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-doctor-auto-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(auto.ENV_OFF, None)
        sync = mock.patch.object(auto.threading, "Thread", _Sync)
        sync.start()
        self.addCleanup(sync.stop)
        self.scans: list = []

        def scan(areas=None):
            self.scans.append(areas)
            return [FAIL, WARN]

        p = self._scan_stub = mock.patch.object(auto, "_scan", scan)
        p.start()
        self.addCleanup(mock.patch.stopall)
        from yvsai.ui import render, theme

        self.buf = io.StringIO()
        render.set_sink(self.buf)
        self.addCleanup(render.set_sink, None)
        self.t = theme.get(theme.DEFAULT)

    def app(self, **kw):
        base = dict(
            t=self.t,
            screen=None,
            _is_child=False,
            _print_run=False,
            _cron_task="",
            _booting=False,
        )
        base.update(kw)
        return SimpleNamespace(**base)


class WhoRunsIt(_Case):
    def test_a_terminal(self):
        self.assertTrue(auto.may_run(self.app()))

    def test_never_a_child_a_print_run_or_a_scheduled_run(self):
        for kw in (
            {"_is_child": True},
            {"_print_run": True},
            {"_cron_task": "nightly"},
            {"_phone_session": True},
        ):
            with self.subTest(**{k: True for k in kw}):
                app = self.app(**kw)
                self.assertFalse(auto.may_run(app))
                auto.after_failure(app, "extensions")
                auto.daily(app, updated=True)
                auto.at_start(app, True)
                self.assertEqual(self.scans, [])
                self.assertFalse(getattr(app, "_doctor_rows", None))

    def test_the_switch(self):
        os.environ[auto.ENV_OFF] = "1"
        self.assertFalse(auto.may_run(self.app()))
        self.assertFalse(auto.mark_start())
        self.assertFalse((paths.doctor_dir() / "running").exists())

    def test_the_suite_sets_it(self):
        import tests  # noqa: F401

        src = Path(tests.__file__).read_text()
        self.assertIn(f'os.environ["{auto.ENV_OFF}"] = "1"', src)


class TheCrashMarker(_Case):
    def marker(self, rec):
        d = paths.doctor_dir() / "running"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{rec.get('pid', 'x')}.json"
        p.write_text(json.dumps(rec))
        return p

    def dead_pid(self):
        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def test_a_first_start_is_clean(self):
        self.assertFalse(auto.mark_start())
        mine = paths.doctor_dir() / "running" / f"{os.getpid()}.json"
        self.assertTrue(mine.exists())
        auto.mark_clean()
        self.assertFalse(mine.exists())

    def test_a_marker_whose_process_is_gone(self):
        left = self.marker({"pid": self.dead_pid(), "start": "1"})
        self.assertTrue(auto.mark_start())
        self.assertFalse(left.exists(), "said once, then gone")
        auto.mark_clean()
        self.assertFalse(auto.mark_start())

    def test_another_terminal_still_running(self):
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.05)
        left = self.marker({"pid": p.pid, "start": auto._started(p.pid)})
        self.assertFalse(auto.mark_start())
        self.assertTrue(left.exists())

    def test_a_reused_pid_is_not_the_terminal(self):
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        left = self.marker({"pid": p.pid, "start": "1"})
        self.assertTrue(auto.mark_start())
        self.assertFalse(left.exists())

    def alive(self):
        p = subprocess.Popen(["sleep", "30"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.05)
        return {"pid": p.pid, "start": auto._started(p.pid)}

    def test_the_marker_names_the_terminal_it_runs_in(self):
        auto.mark_start()
        self.addCleanup(auto.mark_clean)
        mine = paths.doctor_dir() / "running" / f"{os.getpid()}.json"
        rec = json.loads(mine.read_text())
        sid = os.getsid(0)
        if sid == os.getpid():
            self.assertNotIn("lead", rec)
        else:
            self.assertEqual(
                rec["lead"], {"pid": sid, "start": auto._started(sid)}
            )

    def test_a_window_closed_under_it_is_not_a_crash(self):
        # Closing a terminal hangs up its session: the shell goes and
        # so does this program, before its `finally`.
        gone = {"pid": self.dead_pid(), "start": "1"}
        left = self.marker(
            {"pid": self.dead_pid(), "start": "1", "lead": gone}
        )
        self.assertFalse(auto.mark_start())
        self.assertFalse(left.exists(), "cleared all the same")

    def test_a_crash_with_its_shell_still_there_is_one(self):
        left = self.marker(
            {"pid": self.dead_pid(), "start": "1", "lead": self.alive()}
        )
        self.assertTrue(auto.mark_start())
        self.assertFalse(left.exists())

    def test_a_shell_whose_pid_was_reused_is_gone(self):
        lead = {**self.alive(), "start": "1"}
        self.marker({"pid": self.dead_pid(), "start": "1", "lead": lead})
        self.assertFalse(auto.mark_start())

    def test_a_lead_of_any_other_shape_is_read_as_a_crash(self):
        for lead in ("x", [1], {"pid": "1"}, {"pid": 99999999999999999999}):
            with self.subTest(lead=lead):
                self.marker(
                    {"pid": self.dead_pid(), "start": "1", "lead": lead}
                )
                self.assertTrue(auto.mark_start())
                auto.mark_clean()

    def test_a_garbled_marker_is_a_crash(self):
        d = paths.doctor_dir() / "running"
        d.mkdir(parents=True)
        (d / "99.json").write_text("{nope")
        self.assertTrue(auto.mark_start())

    def test_no_marker_can_raise_out_of_a_start(self):
        # A pid past what the kernel takes raised OverflowError out of
        # os.kill, before the banner (the doctor's review).
        for rec in (
            {"pid": 99999999999999999999},
            {"pid": -99999999999999999999},
            {"pid": "1e999"},
            {"pid": [1]},
            {"pid": 3, "start": {"x": 1}},
        ):
            with self.subTest(rec=rec):
                self.marker(rec)
                auto.mark_start()
                mine = paths.doctor_dir() / "running" / f"{os.getpid()}.json"
                self.assertTrue(mine.exists())
                auto.mark_clean()

    def test_a_start_survives_a_marker_folder_it_cannot_read(self):
        d = paths.doctor_dir() / "running"
        d.mkdir(parents=True)
        with mock.patch.object(Path, "glob", side_effect=RuntimeError("x")):
            self.assertFalse(auto.mark_start())


class AfterACrash(_Case):
    def booting_app(self):
        from yvsai.core.session import Session

        class Booting(SimpleNamespace):
            _boot_say = Session._boot_say

        return Booting(
            t=self.t,
            screen=None,
            _is_child=False,
            _print_run=False,
            _cron_task="",
            _booting=True,
            _boot_lock=threading.Lock(),
            _boot_held=[],
        )

    def test_said_under_the_banner_failures_only(self):
        from yvsai.ui import banner

        app = self.booting_app()
        auto.at_start(app, True)
        self.assertEqual(self.scans, [None], "every area")
        self.assertEqual(self.buf.getvalue(), "", "nothing above the banner")
        banner.release_held(app)
        said = self.buf.getvalue()
        # A row under the box, as `drain` draws one after boot.
        self.assertIn("Doctor", said)
        self.assertIn("the MCP server docs did not start", said)
        self.assertIn("/mcp start docs", said)
        self.assertNotIn("a plugin waits", said, "a warning waits to be asked")

    def test_a_clean_start_checks_nothing(self):
        auto.at_start(self.booting_app(), False)
        self.assertEqual(self.scans, [])


class AfterAFailure(_Case):
    def test_that_area_said_at_the_next_line_and_once(self):
        app = self.app()
        auto.after_failure(app, "extensions")
        self.assertEqual(self.scans, [["extensions"]])
        self.assertEqual(
            app._doctor_rows,
            [("the MCP server docs did not start", "/mcp start docs")],
        )
        auto.drain(app)
        self.assertEqual(app._doctor_rows, [])
        self.assertIn("the MCP server docs did not start", self.buf.getvalue())
        auto.after_failure(app, "extensions")
        self.assertEqual(app._doctor_rows, [], "told once a day")

    def test_told_again_the_next_day(self):
        app = self.app()
        auto.after_failure(app, "extensions")
        auto.drain(app)
        p = paths.doctor_dir() / "told.json"
        told = json.loads(p.read_text())
        told = {k: v - auto.DAY - 1 for k, v in told.items()}
        p.write_text(json.dumps(told))
        auto.after_failure(app, "extensions")
        self.assertEqual(len(app._doctor_rows), 1)

    def test_a_told_file_of_any_other_shape_silences_nothing(self):
        # A stamp in the future, or one that is not a number, would
        # keep a code quiet for ever: only a past moment within the day
        # counts.
        p = paths.doctor_dir() / "told.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        code = FAIL.code
        for body in (
            json.dumps({code: 1e18}),
            json.dumps({code: time.time() + 3600}),
            json.dumps({code: True}),
            json.dumps({code: "now"}),
            json.dumps({code: [1]}),
            f'{{"{code}": Infinity}}',
            f'{{"{code}": NaN}}',
            json.dumps([code]),
            json.dumps("x"),
            "{nope",
            "\x00\xff",
        ):
            with self.subTest(body=body):
                p.write_text(body)
                app = self.app()
                auto.after_failure(app, "extensions")
                self.assertEqual(len(app._doctor_rows), 1, body)
                told = json.loads(p.read_text())
                self.assertIsInstance(told, dict)
                self.assertLessEqual(told[code], time.time())

    def test_an_area_it_does_not_know(self):
        auto.after_failure(self.app(), "network")
        self.assertEqual(self.scans, [])

    def test_a_check_that_raises_costs_nothing(self):
        app = self.app()
        with mock.patch.object(auto, "_scan", side_effect=RuntimeError("x")):
            auto.after_failure(app, "extensions")
        self.assertFalse(getattr(app, "_doctor_rows", None))


class OnceADay(_Case):
    def age(self, days):
        p = paths.doctor_dir() / "daily.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"at": time.time() - days * auto.DAY}))

    def test_a_new_home_is_not_checked_beside_its_setup_card(self):
        auto.daily(self.app())
        self.assertEqual(self.scans, [])
        self.assertTrue((paths.doctor_dir() / "daily.json").exists())

    def test_once_a_day(self):
        self.age(2)
        app = self.app()
        auto.daily(app)
        auto.drain(app)
        auto.daily(app)
        self.assertEqual(self.scans, [None])
        self.assertIn("the MCP server docs did not start", self.buf.getvalue())

    def test_the_first_start_after_an_update_runs_anyway(self):
        self.age(2)
        app = self.app()
        auto.daily(app)
        auto.daily(app, updated=True)
        self.assertEqual(self.scans, [None, None])

    def test_silent_with_nothing_failing(self):
        self.age(2)
        app = self.app()
        with mock.patch.object(auto, "_scan", return_value=[WARN]):
            auto.daily(app)
        self.assertFalse(getattr(app, "_doctor_rows", None))


KEY = "sk-" + "Z9y8X7w6V5u4T3s2R1q0" * 2


class TheRealChecks(_Case):
    """Each trigger through the real area check, in the state the failure
    leaves: only `threading` is made synchronous."""

    def setUp(self):
        super().setUp()
        # The real `_scan`, not the stand-in the other classes use.
        self._scan_stub.stop()
        os.environ["YVSAI_LLAMA_SERVER"] = ""
        from yvsai.core import doctor

        self.addCleanup(doctor.attach, None)
        self.doctor = doctor

    def texts(self, app):
        return [t for t, _ in getattr(app, "_doctor_rows", None) or []]

    def test_a_provider_that_refused_its_key(self):
        import json as _json

        from yvsai.backend import providers as prov
        from yvsai.core.session import Session

        (self.home / "providers.json").write_text(
            _json.dumps(
                {
                    "_active": "alpha",
                    "alpha": {
                        "base_url": "https://api.example.org/v1",
                        "kind": "api",
                    },
                }
            )
        )
        key = [KEY]
        kp = mock.patch.object(prov.Provider, "key", lambda _p: key[0])
        kp.start()
        self.addCleanup(kp.stop)

        class Turn(SimpleNamespace):
            _note_key_refused = Session._note_key_refused

        app = Turn(
            t=self.t,
            screen=None,
            _is_child=False,
            _print_run=False,
            _cron_task="",
            _booting=False,
            remote=prov.Providers().current(),
        )
        self.doctor.attach(app)
        app._note_key_refused()
        self.assertNotIn(KEY, repr(app._key_refused), "never the key")
        auto.after_failure(app, "providers", ("provider-key-refused",))
        self.assertIn("alpha (in use) refused its API key", self.texts(app))
        self.assertEqual(app._doctor_rows[0][1], "/provider key alpha")
        # A replaced key is not the refused one.
        key[0] = KEY[::-1]
        app._doctor_rows = []
        (self.home / "doctor" / "told.json").unlink()
        auto.after_failure(app, "providers", ("provider-key-refused",))
        self.assertNotIn("alpha (in use) refused its API key", self.texts(app))

    def test_the_embedder_giving_up(self):
        from yvsai.backend import embedder, server

        emb = SimpleNamespace(failed=True, reason="died twice")
        app = self.app(embeddings=SimpleNamespace(embedder=emb))
        self.doctor.attach(app)
        with (
            mock.patch.object(embedder, "installed", return_value=True),
            mock.patch.object(server, "find_binary", return_value=Path("/x")),
        ):
            auto.after_failure(app, "providers", ("embedder-",))
        self.assertTrue(
            any("embedding server stopped" in t for t in self.texts(app)),
            self.texts(app),
        )

    def test_a_screen_that_cannot_start(self):
        from yvsai.core.screen import private

        if not sys.platform.startswith("linux"):
            self.skipTest("the screen is Linux only")
        app = self.app()
        with mock.patch.object(
            private, "missing", return_value=[("Xvfb", "install xvfb")]
        ):
            auto.after_failure(app, "system", ("screen-",))
        self.assertIn(
            "a private screen cannot start: Xvfb is not installed",
            self.texts(app),
        )

    def test_a_warning_without_its_code_stays_unsaid(self):
        from yvsai.core.screen import private

        if not sys.platform.startswith("linux"):
            self.skipTest("the screen is Linux only")
        app = self.app()
        with mock.patch.object(
            private, "missing", return_value=[("Xvfb", "install xvfb")]
        ):
            auto.after_failure(app, "system")
        self.assertNotIn(
            "a private screen cannot start: Xvfb is not installed",
            self.texts(app),
        )


class TheHandOff(unittest.TestCase):
    """The line `/doctor` hands the model, through the real seams: the bundled
    skill seeded, the typed-skill door, and the queue a line typed mid-turn
    waits in."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-doctor-hand-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)

    def test_it_reaches_the_model_with_the_manual(self):
        from yvsai.app import Repl
        from yvsai.commands import doctor as D
        from yvsai.core import harness
        from yvsai.store import skills

        with mock.patch.dict(os.environ):
            os.environ.pop("YVSAI_NO_SEED", None)
            self.assertIn("yvsai", skills.seed())
        root = mock.patch.object(skills.index, "root", paths.skills_dir())
        root.start()
        self.addCleanup(skills.index.refresh, True)
        self.addCleanup(root.stop)
        skills.index.refresh(force=True)
        app = SimpleNamespace()
        app._attach = lambda *a: Repl._attach(app, *a)
        line = D.hand_off_line([FAIL], app)
        self.assertTrue(line.startswith("/yvsai "))
        self.assertEqual(Repl._typed_skill(None, line), "yvsai")
        send, wait = harness.split_queued([line])
        self.assertEqual((send, wait), ([], [line]), "whole, after the turn")
        # What `_send_line` hands `send` for that line: the user's
        # words are the ask, and the report rides after their envelope
        # as data.
        from yvsai.core import memory_inject, provenance

        voice = Repl._take_attached(app, line)
        self.assertIsNone(Repl._take_attached(app, line), "taken once")
        sent = voice(line)
        self.assertEqual(memory_inject.person_said(sent), line)
        self.assertNotIn(FAIL.text, memory_inject.person_said(sent))
        self.assertIn(FAIL.text, sent)
        self.assertIn(f"<{provenance._TAG}_", sent)
        self.assertLess(sent.index("</user_message_"), sent.index(FAIL.text))

    def test_the_line_takes_its_attachment_on_the_way_to_send(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl._send_line)
        self.assertIn("self._take_attached(text)", src)
        self.assertIn("voice=voice", src)
        send = inspect.getsource(Repl.send)
        self.assertEqual(send.count("voice=voice"), 2, "both _send calls")


class TheSeams(unittest.TestCase):
    """The four failures that call the doctor, and the seam that keeps a child
    quiet."""

    def test_a_session_runs_nothing_and_the_terminal_does(self):
        from yvsai.app import Repl
        from yvsai.core.session import Session

        self.assertIsNot(Repl._doctor_after, Session._doctor_after)
        app = SimpleNamespace()
        with mock.patch.object(auto, "after_failure") as af:
            Session._doctor_after(app, "providers")
            af.assert_not_called()
            Repl._doctor_after(app, "providers", ("embedder-",))
            af.assert_called_once_with(app, "providers", ("embedder-",))

    def test_the_call_sites(self):
        from yvsai.app import Repl
        from yvsai.core.session import Session
        from yvsai.tools import screen

        turn = inspect.getsource(Session._turn)
        self.assertIn('e.verdict.kind == "auth"', turn)
        self.assertIn("self._note_key_refused()", turn)
        self.assertIn('"providers", ("provider-key-refused",)', turn)
        send = inspect.getsource(Session)
        self.assertIn("said = self.embeddings.take_notice()", send)
        start = inspect.getsource(Repl._start_mcp)
        self.assertIn('self._doctor_after("extensions")', start)
        src = inspect.getsource(screen)
        self.assertIn(
            'doctor.after_failure(doctor.live(), "system", ("screen-",))', src
        )

    def test_the_embedder_notice_calls_it(self):
        from yvsai.core.session import Session

        src = inspect.getsource(Session)
        at = src.index("said = self.embeddings.take_notice()")
        self.assertIn(
            'self._doctor_after("providers", ("embedder-",))',
            src[at : at + 400],
        )

    def test_the_terminal_marks_and_checks_its_start(self):
        from yvsai.app import Repl

        run = inspect.getsource(Repl.run)
        self.assertLess(run.index("mark_start()"), run.index("self.boot()"))
        # Inside a try of its own, so nothing a marker holds stops a
        # boot.
        head = run[: run.index("mark_start()")]
        tail = run[run.index("mark_start()") : run.index("self.boot()")]
        self.assertGreater(head.rfind("try:"), head.rfind("self.boot"))
        self.assertIn("except Exception", tail)
        self.assertIn('where="boot"', run)
        self.assertIn("_doctor_auto.mark_clean()", run)
        check = inspect.getsource(Repl._start_update_check)
        self.assertIn("_doctor_auto.daily(self, updated=bool(said))", check)


if __name__ == "__main__":
    unittest.main()
