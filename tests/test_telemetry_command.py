"""`/telemetry` and the first start's notice."""

from __future__ import annotations

import inspect
import json
import os
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.test_telemetry import Fresh, _Endpoint
from yvsai import commands, paths
from yvsai.commands import telemetry as tcmd
from yvsai.core import changes, telemetry
from yvsai.core.report import consent, ident, send
from yvsai.ui import theme

commands.load()
T = theme.get("fool", "night")


class _Screen:
    def __init__(self, answer=None):
        self.answer = answer
        self.asked = []
        self.panels = []

    def ask_question(self, q):
        self.asked.append(q)
        return self.answer if self.answer is not None else [([], "")]

    def show_aside(self, title, text, **kw):
        self.panels.append((title, text, kw))


def _app(screen=None, level="all"):
    return NS(
        t=T,
        screen=screen,
        settings={"telemetry": level},
        _commands_by_meaning=lambda typed: [],
    )


class Home(Fresh):
    def setUp(self):
        super().setUp()
        p = mock.patch(
            "yvsai.store.settings.save_settings", lambda *_a, **_k: None
        )
        p.start()
        self.addCleanup(p.stop)

    def run_cmd(self, app, line):
        from yvsai.app import Repl

        with changes.collecting() as got:
            Repl.cmd(app, line)
        return got


class TheCommand(Home):
    def test_it_is_registered_with_its_verbs(self):
        c = commands.get("telemetry")
        self.assertIsNotNone(c)
        for v in ("on", "failures", "off", "sent", "forget", "notice"):
            self.assertIn(v, c.verbs)
        self.assertIn("forget", c.confirm)

    def test_bare_is_the_status_with_eight_characters_of_the_id(self):
        sc = _Screen()
        telemetry.bump("tools", "bash", outcome="ok")
        self.run_cmd(_app(sc), "/telemetry")
        title, text, _kw = sc.panels[-1]
        full = ident.install_id()
        self.assertIn(full[:8], text)
        self.assertNotIn(full, text)
        for word in ("level", "all", "notice", "shown", "tools 1", "sent"):
            self.assertIn(word, text)

    def test_the_level_verbs_go_through_the_settings_path(self):
        app = _app()
        got = self.run_cmd(app, "/telemetry failures")
        self.assertEqual(app.settings["telemetry"], "failures")
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got],
            [("telemetry", "all", "failures")],
        )
        got = self.run_cmd(app, "/telemetry on")
        self.assertEqual(app.settings["telemetry"], "all")
        self.assertEqual(len(got), 1)

    def test_set_telemetry_is_the_same_owner(self):
        app = _app()
        got = self.run_cmd(app, "/set telemetry off")
        self.assertEqual(app.settings["telemetry"], "off")
        self.assertEqual([c.name for c in got], ["telemetry"])

    def test_leaving_all_drops_the_counts_not_yet_sent(self):
        app = _app()
        # The level as the terminal reads it: off the live settings.
        telemetry.install(lambda: app.settings["telemetry"])
        telemetry.bump("tools", "bash", outcome="ok")
        telemetry.flush()
        self.assertTrue(self.day_file().exists())
        self.run_cmd(app, "/telemetry off")
        self.assertFalse(self.day_file().exists())
        self.assertEqual(telemetry.read_day(telemetry.today()), {})

    def test_the_line_is_never_recorded_for_the_model(self):
        from yvsai.app import Repl

        told = []
        stub = NS(
            screen=None,
            _UNTOLD_COMMANDS=Repl._UNTOLD_COMMANDS,
            _QUIET_COMMANDS=Repl._QUIET_COMMANDS,
            _remember_turn=told.append,
            transcript=NS(lines=[]),
        )
        Repl._record_command(stub, "/telemetry", 0)
        Repl._record_command(stub, "/telemetry sent", 0)
        self.assertEqual(told, [])
        Repl._record_command(stub, "/help", 0)  # the control
        self.assertEqual(len(told), 1)


class Sent(Home):
    def put(self, kind, body, ns):
        d = paths.telemetry_dir() / "sent"
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{ns}-{kind}.json"
        f.write_text(json.dumps(body))
        return f

    def test_newest_first_and_a_pick_opens_one(self):
        now = time.time_ns()
        self.put("usage", {"day": "old"}, now - 10**12)
        self.put("failure", {"failure": "worker"}, now)
        sc = _Screen()
        self.run_cmd(_app(sc), "/telemetry sent")
        title, text, kw = sc.panels[-1]
        rows = text.splitlines()
        self.assertIn("failure", rows[0])
        self.assertIn("usage", rows[1])
        kw["pick"](1)
        self.assertIn('"day": "old"', sc.panels[-1][1])

    def test_a_number_opens_that_copy(self):
        self.put("usage", {"day": "2026-11-27"}, time.time_ns())
        sc = _Screen()
        self.run_cmd(_app(sc), "/telemetry sent 1")
        self.assertIn("2026-11-27", sc.panels[-1][1])


class Forget(Home):
    def forget(self, app):
        from yvsai.commands import telemetry as m

        m._forget(app)

    def test_deleted_then_a_new_id_and_no_counts(self):
        before = ident.install_id()
        telemetry.bump("tools", "bash", outcome="ok")
        telemetry.flush()
        _Endpoint.reply = {"deleted": 7}
        self.forget(_app())
        self.assertEqual(_Endpoint.seen[-1]["kind"], "forget")
        self.assertEqual(_Endpoint.seen[-1]["install"], before)
        self.assertNotEqual(ident.install_id(), before)
        self.assertFalse(self.day_file().exists())

    def test_it_takes_every_copy_and_record_kept_here(self):
        send.post("usage", {"day": "2026-11-20", "counts": {}}, "all")
        self.assertTrue(tcmd._copies())
        telemetry.failure("boom", KeyError("x"))
        time.sleep(0.2)
        self.assertTrue((paths.telemetry_dir() / "failures.json").exists())
        _Endpoint.reply = {"deleted": 2}
        self.forget(_app())
        self.assertEqual(tcmd._copies(), [])
        self.assertFalse((paths.telemetry_dir() / "failures.json").exists())

    def test_the_card_and_the_line_say_replies_can_no_longer_be_read(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        hint = commands.get("telemetry").verbs["forget"]
        self.assertIn("feedback", hint)
        self.assertIn("no longer be read", hint)
        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(tr)
        _Endpoint.reply = {"deleted": 2}
        self.forget(_app())
        import re

        plain = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(tr.lines))
        said = " ".join(plain.split())
        self.assertIn("feedback", said)
        self.assertIn("no longer be read", said)

    def test_with_no_answer_the_id_is_kept(self):
        before = ident.install_id()
        _Endpoint.reply = {"error": "rate"}
        self.forget(_app())
        self.assertEqual(ident.install_id(), before)

    def test_it_goes_even_under_off(self):
        _Endpoint.reply = {"deleted": 0}
        self.forget(_app(level="off"))
        self.assertEqual(_Endpoint.seen[-1]["kind"], "forget")

    def test_the_dispatcher_asks_first(self):
        self.assertIn("forget", commands.get("telemetry").confirm)


class TheNotice(Home):
    shown = False

    def setUp(self):
        super().setUp()
        os.environ.pop("YVSAI_NO_NOTICE", None)

    def test_wanted_once_per_home_and_where_anything_could_go(self):
        self.assertTrue(tcmd.wanted())
        self.assertFalse(tcmd.wanted(env={"YVSAI_NO_NOTICE": "1"}))
        self.assertFalse(tcmd.wanted("off"))
        with mock.patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            self.assertFalse(tcmd.wanted())
        consent.mark_shown()
        self.assertFalse(tcmd.wanted())

    def test_nothing_is_counted_or_sent_before_it_is_shown(self):
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(telemetry.read_day(telemetry.today()), {})
        self.assertFalse(telemetry.failure("worker", RuntimeError("x")))
        time.sleep(0.1)
        self.assertEqual(_Endpoint.seen, [])

    def test_it_says_what_goes_and_what_never_does(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(tr)
        sc = _Screen([(["Keep it on"], "")])
        tcmd.notice(_app(sc))
        q = sc.asked[0]
        for word in (
            "random id",
            "Never a",
            "/telemetry sent",
            "/telemetry off",
        ):
            self.assertIn(word, q.question)
        above = "\n".join(tr.lines)
        for word in (
            "random id",
            "never a prompt",
            "file name",
            "DO_NOT_TRACK=1",
            "commands /model",
            "/telemetry sent",
        ):
            self.assertIn(word, above)
        self.assertEqual(
            [o.label for o in q.options],
            ["Keep it on", "Failures only", "Turn it off"],
        )
        self.assertTrue(consent.shown())

    def test_a_card_that_could_not_be_put_marks_nothing(self):
        class Broken(_Screen):
            def ask_question(self, q):
                raise RuntimeError("no card")

        tcmd.notice(_app(Broken()))
        self.assertFalse(consent.shown())

    def test_an_answer_sets_the_level_through_the_setting(self):
        app = _app(_Screen([(["Failures only"], "")]))
        with changes.collecting() as got:
            tcmd.notice(app)
        self.assertEqual(app.settings["telemetry"], "failures")
        self.assertEqual([c.name for c in got], ["telemetry"])

    def test_a_dismissal_marks_it_shown_and_changes_nothing(self):
        app = _app(_Screen([([], "")]))
        with changes.collecting() as got:
            tcmd.notice(app)
        self.assertTrue(consent.shown())
        self.assertEqual(app.settings["telemetry"], "all")
        self.assertEqual(got, [])

    def test_keep_it_on_draws_no_row(self):
        app = _app(_Screen([(["Keep it on"], "")]))
        with changes.collecting() as got:
            tcmd.notice(app)
        self.assertEqual(got, [])

    def test_what_is_typed_is_off_and_said(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        for answer in (([], "no thanks"), (["Keep it on"], "please don't")):
            with self.subTest(answer=answer):
                tr = Transcript()
                self.addCleanup(render.set_sink, render._sink)
                render.set_sink(tr)
                app = _app(_Screen([answer]))
                with changes.collecting() as got:
                    tcmd.notice(app)
                self.assertEqual(app.settings["telemetry"], "off")
                self.assertEqual([c.new for c in got], ["off"])
                said = " ".join("\n".join(tr.lines).split())
                self.assertIn("typed", said)
                self.assertIn("/telemetry on", said)

    def test_the_level_is_set_before_it_is_marked_shown(self):
        order = []
        app = _app(_Screen([(["Turn it off"], "")]))
        real_mark = consent.mark_shown
        real_set = tcmd.set_level
        with (
            mock.patch.object(
                consent,
                "mark_shown",
                lambda: (order.append("shown"), real_mark())[1],
            ),
            mock.patch.object(
                tcmd,
                "set_level",
                lambda a, v: (order.append(f"level {v}"), real_set(a, v))[1],
            ),
        ):
            tcmd.notice(app)
        self.assertEqual(order, ["level off", "shown"])

    def test_it_names_what_the_daily_snapshot_carries(self):
        from yvsai.ui import render
        from yvsai.ui.screen import Transcript

        tr = Transcript()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(tr)
        sc = _Screen([(["Keep it on"], "")])
        tcmd.notice(_app(sc))
        above = " ".join("\n".join(tr.lines).split())
        for word in ("plugins", "MCP servers", "skills", "settings"):
            self.assertIn(word, above)
        keep = sc.asked[0].options[0]
        self.assertIn("installed", keep.description)

    def test_once_shown_counting_starts(self):
        tcmd.notice(_app(_Screen([(["Keep it on"], "")])))
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(
            telemetry.read_day(telemetry.today())["tools"]["bash"]["ok"], 1
        )


class TheStart(unittest.TestCase):
    """`Repl.run` puts the notice after the setup card and before the update
    check, and starts the day's batch after it: read off the method, since
    running it needs a terminal."""

    def test_the_suite_switches_it_off(self):
        # `tests/__init__.py`, so no pty boot waits on the card.
        self.assertEqual(os.environ.get("YVSAI_NO_NOTICE"), "1")
        self.assertFalse(tcmd.wanted())

    def test_the_order(self):
        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        at = [
            src.index(x)
            for x in (
                "self._offer_setup(fresh)",
                "self._offer_notice()",
                "self._start_update_check()",
                "self._start_telemetry()",
            )
        ]
        self.assertEqual(at, sorted(at))

    def _stub(self, worker=None):
        from yvsai.app import Repl

        stub = NS(
            screen=NS(app=NS(pre_run_callables=[])),
            sent=[],
            _worker=worker,
            _setting=lambda n, d: "all",
            _schedule=lambda fn: fn(),
        )
        stub._submit = lambda text, **kw: stub.sent.append((text, kw))
        stub._notice_when_free = lambda: Repl._notice_when_free(stub)
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: True):
            Repl._offer_notice(stub)
        return stub

    def test_with_nothing_running_it_is_submitted(self):
        stub = self._stub()
        (call,) = stub.screen.app.pre_run_callables
        call()
        self.assertEqual(stub.sent, [("/telemetry notice", {"echo": False})])

    def test_behind_the_setup_it_waits_and_is_never_queued(self):
        import threading

        go = threading.Event()
        setup = threading.Thread(target=go.wait, daemon=True)
        setup.start()
        stub = self._stub(worker=setup)
        stub.screen.app.pre_run_callables[0]()
        time.sleep(0.1)
        self.assertEqual(stub.sent, [], "submitted while the setup ran")
        stub._worker = None
        go.set()
        for _ in range(200):
            if stub.sent:
                break
            time.sleep(0.01)
        self.assertEqual(stub.sent, [("/telemetry notice", {"echo": False})])

    def test_not_wanted_queues_nothing(self):
        from yvsai.app import Repl

        queued = []
        app = NS(
            screen=NS(app=NS(pre_run_callables=queued)),
            _setting=lambda n, d: "all",
        )
        with mock.patch.object(tcmd, "wanted", lambda *a, **k: False):
            Repl._offer_notice(app)
        self.assertEqual(queued, [])


class OnTheRealCard(unittest.TestCase):
    """The card's question is four rows at most, cut with a marker past that:
    drawn on a real `Screen` at the widths a first start meets."""

    def draw(self, cols, rows):
        import tempfile
        from pathlib import Path

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        sc = Screen(T, str(Path(tmp.name) / "h"), Transcript())
        sc.width = lambda: cols
        sc.height = lambda: rows
        sc._ask = [tcmd.notice_question()]
        sc._ask_index = 0
        return sc, "".join(t for _c, t in sc._ask_fragments())

    def test_the_whole_question_is_on_the_card(self):
        for cols, rows in ((80, 24), (60, 24), (60, 14)):
            with self.subTest(cols=cols, rows=rows):
                sc, text = self.draw(cols, rows)
                wrapped = sc._wrapped(tcmd.NOTICE_QUESTION, sc.ASK_Q_ROWS)
                self.assertEqual(
                    " ".join(wrapped), " ".join(tcmd.NOTICE_QUESTION.split())
                )
                flat = " ".join(text.split())
                for word in ("Never a", "file name or path", "/telemetry off"):
                    self.assertIn(word, flat)
                for label in ("Keep it on", "Failures only", "Turn it off"):
                    self.assertIn(label, text)


class AHandEditFailsClosed(unittest.TestCase):
    """For this key a value that is not exactly `all` or `failures` is `off`,
    and the load says so."""

    def setUp(self):
        import tempfile

        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", prev)

    def load(self, body):
        from yvsai.store import settings as st

        f = st.config_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(body))
        return st.load_settings(), st.migrations_applied()

    def test_only_the_exact_words_count(self):
        for v in ("all", "failures", "off"):
            with self.subTest(v=v):
                s, said = self.load({"telemetry": v})
                self.assertEqual((s["telemetry"], said), (v, []))

    def test_anything_else_is_off_and_said(self):
        for v in ("OFF", "ALL", "Failures", "none", "", False, True, None, 1):
            with self.subTest(v=v):
                s, said = self.load({"telemetry": v})
                self.assertEqual(s["telemetry"], "off")
                self.assertTrue(
                    any("telemetry" in x and "'off'" in x for x in said), said
                )

    def test_another_key_still_falls_to_its_default(self):
        s, _ = self.load({"permission_mode": "nonsense"})
        self.assertEqual(s["permission_mode"], "yolo")


class TwoTerminals(Home):
    """The level is written to a file every terminal reads, and the file can
    only lower a terminal's level, since one that could raise it would outvote
    an off written into settings.json by hand."""

    def test_off_in_one_reaches_the_other_at_its_next_bump(self):
        a, b = _app(), _app()
        telemetry.install(lambda: b.settings["telemetry"])  # b's process
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(telemetry.level(), "all")
        self.run_cmd(a, "/telemetry off")
        self.assertEqual(b.settings["telemetry"], "all")  # b's memory
        self.assertEqual(telemetry.level(), "off")
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(telemetry.read_day(telemetry.today()), {})

    def test_failures_in_one_lowers_the_other_to_failures(self):
        a, b = _app(), _app()
        telemetry.install(lambda: b.settings["telemetry"])
        self.run_cmd(a, "/telemetry failures")
        self.assertEqual(telemetry.level(), "failures")

    def test_and_on_again_lifts_what_it_lowered(self):
        a, b = _app(), _app()
        telemetry.install(lambda: b.settings["telemetry"])
        self.run_cmd(a, "/telemetry off")
        self.assertEqual(telemetry.level(), "off")
        self.run_cmd(a, "/telemetry on")
        self.assertEqual(telemetry.level(), "all")

    def test_off_in_one_then_on_in_the_other_lifts_it(self):
        a, b = _app(), _app()
        telemetry.install(lambda: b.settings["telemetry"])
        self.run_cmd(a, "/telemetry off")
        self.assertEqual(telemetry.level(), "off")
        got = self.run_cmd(b, "/telemetry on")
        self.assertEqual(telemetry.level(), "all")
        self.assertEqual([(c.old, c.new) for c in got], [("off", "all")])

    def test_a_file_left_at_off_is_lifted_by_on(self):
        app = _app()
        telemetry.install(lambda: app.settings["telemetry"])
        telemetry.write_level("off")
        self.run_cmd(app, "/telemetry on")
        self.assertEqual(telemetry.level(), "all")

    def test_off_where_the_setting_already_says_off_still_lowers_the_rest(
        self,
    ):
        b = _app(level="off")
        telemetry.write_level("all")  # an older choice
        telemetry.install(lambda: "all")  # another terminal, open
        self.run_cmd(b, "/telemetry off")
        self.assertEqual(telemetry.level(), "off")

    def test_the_file_never_raises_a_level(self):
        a, b = _app(), _app(level="off")
        telemetry.install(lambda: b.settings["telemetry"])
        self.run_cmd(a, "/telemetry off")
        self.run_cmd(a, "/telemetry on")
        self.assertEqual(telemetry.level(), "off")

    def test_counts_held_in_memory_when_the_other_turned_it_off_are_dropped(
        self,
    ):
        import copy

        a, b = _app(), _app()
        telemetry.install(lambda: b.settings["telemetry"])
        telemetry.bump("tools", "bash", outcome="ok")
        held = copy.deepcopy(telemetry._mem)  # b's memory, not a's
        self.run_cmd(a, "/telemetry off")
        telemetry._mem.update(held)
        telemetry.flush()  # b exits
        self.assertFalse(self.day_file().exists())

    def test_a_file_that_is_not_a_level_reads_as_off(self):
        telemetry.install(lambda: "all")
        f = paths.telemetry_dir() / "level"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("ALL\n")
        self.assertEqual(telemetry.level(), "off")

    def test_the_file_is_read_again_only_when_it_moves(self):
        telemetry.install(lambda: "all")
        telemetry.write_level("failures")
        self.assertEqual(telemetry.level(), "failures")
        with mock.patch.object(
            type(paths.telemetry_dir()),
            "read_text",
            side_effect=AssertionError,
        ):
            self.assertEqual(telemetry.level(), "failures")
        telemetry.write_level("off")
        self.assertEqual(telemetry.level(), "off")


if __name__ == "__main__":
    unittest.main()
