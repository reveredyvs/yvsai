"""The loop driver: one iteration, and the ways a loop ends."""

from __future__ import annotations

import inspect
import json
import types
import unittest
from pathlib import Path
from yvsai.core.telegram import glue as tgglue
from unittest import mock


from yvsai import app as app_mod
from yvsai.core import loopdriver
from yvsai.core.client import Message
from yvsai.core.loop import Invocation, Loop
from tests.envelopes import tier_at


class _Goal:
    def __init__(self, text):
        self.text = text


class _Todo:
    def open_items(self):
        return ["write the lexer"]


def _app(loop: Loop, goal=None):
    """A stub carrying the real driver methods and the state they touch."""

    class Stub:
        """Only what the driver reaches for."""

        def _goal_scope(self):
            return "s"

    s = Stub()
    s.loop = loop
    s.todo = _Todo()
    s.history = []
    s.client = object()
    s.remote = None

    class _Srv:
        class state:
            running = True

    s.srv = _Srv()
    s.t = None
    import threading

    s._interrupt = threading.Event()
    s._tg = None  # telegram off unless a test says otherwise
    s._remember_turn = lambda m: s.history.append(m)
    s.reply_calls = []

    # By default a turn "answers". Tests that want a failed turn set
    # s.answers = False.
    s.answers = True

    def _reply():
        s.reply_calls.append(len(s.history))
        if s.answers:
            # A turn that works calls a tool. One that only talks
            # is idle, and three of those pause a plain loop
            # (test_loop_goals).
            s.history.append(
                Message("assistant", "did a thing", tool_calls=[{"id": "1"}])
            )

    s.reply_to_history = _reply
    return s, goal


class OneIteration(unittest.TestCase):
    def setUp(self):
        self.p_ready = mock.patch.object(
            loopdriver, "ready_to_send", return_value=True
        )
        self.p_ready.start()
        self.addCleanup(self.p_ready.stop)
        # Quiet the console; the driver narrates through render.
        for fn in ("info", "error", "ok", "warn"):
            p = mock.patch.object(loopdriver.render, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def _step(self, app, goal):
        with mock.patch("yvsai.store.goals.current", return_value=goal):
            loopdriver.step(app)

    def test_first_turn_asks_for_a_goal_from_the_want(self):
        lp = Loop()
        lp.start(Invocation(want="build the app"), now=1000.0)
        app, _ = _app(lp)
        self._step(app, None)  # no goal yet
        note = app.history[0].content  # the injected nudge is appended first
        self.assertIn("build the app", note)
        self.assertIn("set a goal", note.lower())
        self.assertEqual(len(app.reply_calls), 1)

    def test_later_turns_nudge_toward_the_goal(self):
        lp = Loop()
        lp.start(Invocation(want="build the app"), now=1000.0)
        lp.iterations = 4  # not the first
        app, _ = _app(lp)
        self._step(app, _Goal("ship the parser"))
        note = app.history[0].content
        self.assertIn("ship the parser", note)
        self.assertIn("loop turn 5", note)

    def test_interrupt_makes_it_a_no_op(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        app._interrupt.set()
        self._step(app, None)
        self.assertEqual(app.history, [])
        self.assertEqual(app.reply_calls, [])

    def test_an_endless_loop_uses_the_endless_note_from_turn_one(self):
        # Endless never dangles "declare it done"
        lp = Loop()
        lp.start(Invocation(want="make it faster", endless=True), now=1000.0)
        app, _ = _app(lp)
        self._step(app, None)  # turn 1, no goal
        note = app.history[0].content
        self.assertIn("endless loop", note.lower())
        self.assertIn("nothing to declare", note.lower())
        self.assertNotIn("set a goal", note.lower())  # not start_note
        self.assertNotIn("loop turn", note.lower())  # not advance_note


class HowItEnds(unittest.TestCase):
    def setUp(self):
        for fn in ("info", "error", "ok", "warn"):
            p = mock.patch.object(loopdriver.render, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def test_deadline_runs_one_wrapup_then_stops(self):
        lp = Loop()
        lp.start(Invocation(want="x", duration=10), now=1000.0)
        # Force expiry: deadline is 1010, and now() will be past it.
        app, _ = _app(lp)
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                with mock.patch("time.time", return_value=2000.0):
                    loopdriver.step(app)
        self.assertFalse(lp.active)  # stopped
        self.assertEqual(len(app.reply_calls), 1)  # the wrap-up turn
        self.assertTrue(
            any("time is up" in m.content.lower() for m in app.history)
        )

    def test_no_endpoint_stops_after_a_few_misses_not_spins(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        with mock.patch.object(
            loopdriver, "ready_to_send", return_value=False
        ):
            loopdriver.step(app)
            self.assertTrue(lp.active)  # tolerates one miss
            loopdriver.step(app)
            loopdriver.step(app)
        self.assertFalse(lp.active)  # but not forever
        self.assertEqual(app.reply_calls, [])  # never tried to send

    def test_no_progress_stops_rather_than_spins(self):
        # A down server makes _send print and return without raising,
        # so the driver never sees an exception
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        app.answers = False  # the turn "runs" but nothing answers
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                for _ in range(3):
                    loopdriver.step(app)
        self.assertFalse(lp.active)

    def test_a_real_answer_keeps_it_going(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        app.answers = True
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                for _ in range(5):
                    loopdriver.step(app)
        self.assertTrue(lp.active)  # answering turns never trip the guard
        self.assertEqual(lp.fails, 0)

    def test_a_fatal_error_stops_at_once_not_after_three(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        app.answers = False  # the turn fails
        app._last_api_error = _Verdict(False, "the API key was rejected")
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                loopdriver.step(app)
        self.assertFalse(lp.active)  # one fatal turn, not three

    def test_a_transient_error_does_not_stop_early(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        app.answers = False
        app._last_api_error = _Verdict(True, "rate limited")
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                loopdriver.step(app)
        self.assertTrue(lp.active)  # a retryable blip is not a fatal stop

    def test_stopping_restores_a_loop_scoped_yolo(self):
        lp = Loop()
        lp.start(Invocation(want="x", yolo=True), now=1000.0)
        lp.prev_mode = "manual"
        app, _ = _app(lp)
        called = {}
        with mock.patch(
            "yvsai.commands.tools.apply_mode",
            lambda a, m, **kw: called.update(mode=m, **kw),
        ):
            loopdriver.finish(app, "stopped")
        self.assertFalse(lp.active)
        self.assertEqual(called.get("mode"), "manual")  # put back
        self.assertIs(called.get("save"), False)

    def test_stopping_leaves_an_inherited_yolo_alone(self):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        lp.yolo = False
        lp.prev_mode = "yolo"
        app, _ = _app(lp)
        called = {}
        with mock.patch(
            "yvsai.commands.tools.apply_mode",
            lambda a, m: called.setdefault("mode", m),
        ):
            loopdriver.finish(app, "stopped")
        self.assertNotIn("mode", called)  # not touched


class LoopCompaction(unittest.TestCase):
    """In loop mode the auto-compaction ceiling drops from 80% to
    loop_compact_at (70%), so an unattended loop stays lean."""

    def _stub(self, active, pct):
        class Stub:
            maybe_autocompact = app_mod.Repl.maybe_autocompact
            _compact_threshold = app_mod.Repl._compact_threshold
            _autocompact_on = app_mod.Repl._autocompact_on

        s = Stub()
        s.settings = {"autocompact": True, "loop_compact_at": 70}
        s._compact_hold = None
        s.ctx_used = lambda: 0
        s.effective_ctx = lambda: 100
        lp = Loop()
        if active:
            lp.start(Invocation(want="x"), now=1.0)
        s.loop = lp
        s.ctx_pct = lambda: pct
        s.compacted = []
        s.do_compact = lambda **_k: s.compacted.append(True)
        return s

    def test_a_loop_compacts_at_seventy(self):
        s = self._stub(active=True, pct=72)
        s.maybe_autocompact()
        self.assertTrue(s.compacted)  # 72 >= 70

    def test_a_hand_driven_session_still_waits_for_eighty(self):
        s = self._stub(active=False, pct=72)
        s.maybe_autocompact()
        self.assertFalse(s.compacted)  # 72 < 80, so not yet


class _Verdict:
    def __init__(self, retryable, headline):
        self.retryable, self.headline = retryable, headline


class Rescheduling(unittest.TestCase):
    """The next step is armed at once."""

    def test_the_next_step_is_armed_at_once(self):
        import threading

        s = types.SimpleNamespace()
        lp = Loop()
        lp.start(Invocation(want="x"), now=1.0)
        s.loop = lp
        s.scheduled = []
        s._schedule = lambda fn: s.scheduled.append(fn)
        s._interrupt = threading.Event()
        s.t = None
        loopdriver.reschedule_loop(s)
        self.assertEqual(len(s.scheduled), 1)


class _SmartTodo:
    def render(self):
        return "- write tests"

    def open_items(self):
        return ["write tests"]


class _Done:
    def __init__(self, text, done_at, evidence="the tests ran"):
        self.text, self.done_at, self.evidence = text, done_at, evidence
        self.was = ""


class _Goal2:
    def __init__(self, text):
        self.text = text
        self.was = ""


def _smart_app(tc, verdict):
    """A stub the real supervisor runs against, with a canned verdict."""

    class Stub:
        def _goal_scope(self):
            return "s"

    s = Stub()
    lp = Loop()
    lp.start(Invocation(smart=True, want="x"), now=1000.0)
    s.loop = lp
    s.todo = _SmartTodo()
    s.history = []
    s.settings = {"loop_escalate_after": 3, "loop_drift_every": 15}
    s.t = None
    s._remember_turn = lambda m: s.history.append(m)
    for name, fn in (
        ("check", lambda _a, system, prompt: verdict),
        ("checker_label", lambda _a: "checker"),
        ("finding", lambda _a, text, tone="note": None),  # display-only
        ("arm_pause_watcher", lambda _a, goal, gap: None),  # a real timer
    ):
        pt = mock.patch.object(loopdriver, name, fn)
        pt.start()
        tc.addCleanup(pt.stop)
    return s


class SmartSupervision(unittest.TestCase):
    """The drift-check that samples a smart loop between declarations."""

    def setUp(self):
        for fn in ("info", "error", "ok", "warn", "loop_check"):
            p = mock.patch.object(loopdriver.render, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("yvsai.store.goals.done_texts", return_value=[])
        p.start()
        self.addCleanup(p.stop)
        # The phone ping, silenced.
        p = mock.patch.object(
            tgglue, "notify_escalation", lambda *a, **k: None
        )
        p.start()
        self.addCleanup(p.stop)

    def test_no_declaration_runs_a_drift_check(self):
        app = _smart_app(self, "DRIFT — you're refactoring unrelated code")
        app.loop.iterations = 15  # a drift-check turn
        with (
            mock.patch(
                "yvsai.store.goals.last_done",
                return_value=_Done("ship it", 0.0),
            ),
            mock.patch(
                "yvsai.store.goals.current", return_value=_Goal2("ship it")
            ),
        ):
            loopdriver.drift(app, "s")
        self.assertTrue(any("wandered" in m.content for m in app.history))

    def test_drift_ok_stays_quiet(self):
        app = _smart_app(self, "OK — still on the goal")
        app.loop.iterations = 15
        with (
            mock.patch(
                "yvsai.store.goals.last_done",
                return_value=_Done("ship it", 0.0),
            ),
            mock.patch(
                "yvsai.store.goals.current", return_value=_Goal2("ship it")
            ),
        ):
            loopdriver.drift(app, "s")
        self.assertEqual(app.history, [])  # nothing injected


if __name__ == "__main__":
    unittest.main()


class _Remote:
    name = "groq"
    model = "worker-model"


def _checker_app(loop_checker):
    class Stub:
        # `_reviewer_client` is still the Repl's
        _reviewer_client = app_mod.Repl._reviewer_client

    s = Stub()
    s.settings = {"loop_checker": loop_checker}
    s.remote = _Remote()
    s._side_obj = object()
    s._side_client = lambda: s._side_obj
    return s


class CheckerModel(unittest.TestCase):
    def test_empty_uses_the_worker_model(self):
        s = _checker_app("")
        client, remote, model = loopdriver.checker_client(s)
        self.assertIs(client, s._side_obj)
        self.assertIsNone(model)  # None means "leave the worker's id"

    def test_same_provider_overrides_only_the_id(self):
        s = _checker_app("groq:big")
        with (
            mock.patch(
                "yvsai.tools.agent.spawn_target",
                return_value=("groq", "big", ""),
            ),
            mock.patch("yvsai.backend.providers.providers") as P,
        ):
            P.current.return_value = s.remote
            P.items = {"groq": object()}
            client, remote, model = loopdriver.checker_client(s)
        self.assertIs(client, s._side_obj)  # the worker's endpoint
        self.assertEqual(model, "big")

    def test_other_provider_gets_its_own_client(self):
        s = _checker_app("openai:gpt")
        p = types.SimpleNamespace(
            base_url="http://o/v1",
            key=lambda: "k",
            auth_header="Authorization",
            auth_prefix="Bearer ",
            extra_headers={},
        )
        with (
            mock.patch(
                "yvsai.tools.agent.spawn_target",
                return_value=("openai", "gpt", ""),
            ),
            mock.patch("yvsai.backend.providers.providers") as P,
        ):
            P.current.return_value = s.remote  # groq
            P.items = {"openai": p}
            client, remote, model = loopdriver.checker_client(s)
        self.assertIsNot(client, s._side_obj)  # a fresh client, other endpoint
        self.assertEqual(model, "gpt")
        self.assertIs(remote, p)

    def test_ambiguous_falls_back_to_the_worker(self):
        s = _checker_app("bar")
        with (
            mock.patch(
                "yvsai.tools.agent.spawn_target",
                return_value=("", "", "[ambiguous]"),
            ),
            mock.patch("yvsai.backend.providers.providers") as P,
        ):
            P.current.return_value = s.remote
            P.items = {}
            client, remote, model = loopdriver.checker_client(s)
        self.assertIs(client, s._side_obj)
        self.assertIsNone(model)  # a bad setting reviews with the worker's


class CheckerCommand(unittest.TestCase):
    def setUp(self):
        from yvsai.commands import loop as loopcmd

        self.loopcmd = loopcmd
        self.app = types.SimpleNamespace(settings={"loop_checker": ""}, t=None)
        for fn in ("info", "error", "ok", "warn", "result_row"):
            p = mock.patch.object(loopcmd.render, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("yvsai.store.settings.save_settings")
        p.start()
        self.addCleanup(p.stop)

    def test_a_valid_model_is_stored_as_a_pair(self):
        with (
            mock.patch(
                "yvsai.tools.agent.spawn_target",
                return_value=("groq", "big", ""),
            ),
            mock.patch("yvsai.backend.providers.providers") as P,
        ):
            P.current.return_value = None
            self.loopcmd._checker(self.app, "groq:big")
        self.assertEqual(self.app.settings["loop_checker"], "groq:big")

    def test_default_clears_it(self):
        self.app.settings["loop_checker"] = "groq:big"
        self.loopcmd._checker(self.app, "default")
        self.assertEqual(self.app.settings["loop_checker"], "")

    def test_an_ambiguous_name_is_not_stored(self):
        with (
            mock.patch(
                "yvsai.tools.agent.spawn_target",
                return_value=("", "", "[which provider?]"),
            ),
            mock.patch("yvsai.backend.providers.providers") as P,
        ):
            P.current.return_value = None
            self.loopcmd._checker(self.app, "big")
        self.assertEqual(self.app.settings["loop_checker"], "")  # unchanged

    def _here(self):
        here = types.SimpleNamespace(name="cliproxy", model="sonnet")
        P = self.enterContext(mock.patch("yvsai.backend.providers.providers"))
        P.current.return_value = here
        P.items = {"cliproxy": here}

    def test_a_name_with_a_space_is_not_stored(self):
        """The palette composed the line; this is the door that took it."""
        self._here()
        self.loopcmd._checker(self.app, "checker default")
        self.assertEqual(self.app.settings["loop_checker"], "")

    def test_a_plain_name_is_still_taken_where_you_are(self):
        self._here()
        self.loopcmd._checker(self.app, "opus-5")
        self.assertEqual(self.app.settings["loop_checker"], "cliproxy:opus-5")

    def test_the_advisor_door_refuses_it_too(self):
        from yvsai.commands import advisor

        for fn in ("info", "error", "ok", "result_row"):
            self.enterContext(
                mock.patch.object(advisor.render, fn, lambda *a, **k: None)
            )
        self._here()
        self.app.settings["advisor_model"] = ""
        advisor._set_model(self.app, "model default")
        self.assertEqual(self.app.settings["advisor_model"], "")


class LoopCheckerPicker(unittest.TestCase):
    """`/loop checker` opens the model list as a palette third level."""

    def setUp(self):
        import yvsai.commands as C

        C.load()
        from yvsai.ui import palette as pal

        self.pal = pal
        self.app = types.SimpleNamespace()

    def _rows(self, text, provider=None):
        with mock.patch("yvsai.backend.providers.providers") as P:
            P.items = {"groq": provider} if provider else {}
            P.current.return_value = None
            return [r.value for r in self.pal.rows_for(self.app, text)]

    def test_base_loop_is_verbs_plus_checker_not_models(self):
        vals = self._rows("/loop ")
        self.assertEqual(vals, ["smart :", ":", "stop", "status", "checker"])

    def test_checker_space_opens_the_model_list(self):
        p = types.SimpleNamespace(models=["a", "b"], model="a")
        vals = self._rows("/loop checker ", provider=p)
        # The argument alone: the palette puts `checker` in front when
        # the line is composed
        # (test_palette_view.AThirdLevelPickKeepsItsLine).
        self.assertIn("groq:a", vals)
        self.assertIn("groq:b", vals)
        self.assertIn("default", vals)

    def test_still_naming_checker_is_level_two(self):
        # No trailing space: you are still choosing the `checker` row
        # itself, not its values
        vals = self._rows("/loop checker")
        self.assertIn("checker", vals)
        self.assertNotIn("default", vals)

    def test_typing_narrows_the_models(self):
        p = types.SimpleNamespace(models=["opus", "haiku"], model="opus")
        vals = self._rows("/loop checker opus", provider=p)
        self.assertIn("groq:opus", vals)
        self.assertNotIn("groq:haiku", vals)


class _FakeCheckerClient:
    """Scripted stream_chat: each call returns the next (text, calls)."""

    def __init__(self, script):
        self.script, self.i, self.seen, self.sent = script, 0, [], []

    def stream_chat(self, messages, settings, tools=None, **kw):
        self.seen.append(tools)
        self.sent.append([m.content for m in messages])
        r = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        # A stats-shaped stand-in: the check reads reasoning_text off
        # it.
        return r[0], types.SimpleNamespace(reasoning_text=""), r[1]


def _call(name, cid="1", args="{}"):
    return {"id": cid, "function": {"name": name, "arguments": args}}


# What the worker is sent in the tests below: the tool list the judge is
# handed, minus what it may not call.
_WORKERS = (
    "bash",
    "read_file",
    "grep",
    "list_dir",
    "write_file",
    "fetch",
    "goal",
    "todo",
    "memory_write",
    "subagent_spawn",
    "tool_search",
)


def _tool(name):
    return types.SimpleNamespace(
        name=name,
        dangerous=name in ("bash", "write_file", "fetch"),
        schema=lambda: {"type": "function", "function": {"name": name}},
    )


class CheckerReadLoop(unittest.TestCase):
    """The checker reads to verify, but only read tools."""

    def _run(
        self,
        script,
        client=None,
        must_read=(),
        permit=None,
        result="FILE CONTENTS",
    ):
        import threading

        class Stub:
            pass

        s = Stub()
        s.settings = {}
        s.remote = None
        s._interrupt = threading.Event()
        s.loop = Loop()
        self.asked: list = []

        def call_permitted(fn, target, asker=None, args=None):
            self.asked.append((fn, target, asker))
            return permit or (True, "", None)

        s._call_permitted = call_permitted
        self.app = s
        fake = _FakeCheckerClient(script) if client is None else client
        p = mock.patch.object(
            loopdriver,
            "checker_client",
            lambda _a: (None if fake is False else fake, None, None),
        )
        p.start()
        self.addCleanup(p.stop)
        tools = {n: _tool(n) for n in _WORKERS}
        with (
            mock.patch.object(loopdriver.registry, "tools", tools),
            mock.patch.object(
                loopdriver.registry,
                "tool_schemas",
                lambda: [t.schema() for t in tools.values()],
            ),
            mock.patch.object(
                loopdriver.registry,
                "dispatch",
                return_value=result,
            ) as disp,
        ):
            out = loopdriver.check(s, "sys", "prompt", must_read=must_read)
        return out, disp, fake

    def test_it_reads_then_verdicts(self):
        out, disp, _ = self._run(
            [("", [_call("read_file")]), ("MET — every path covered", [])]
        )
        self.assertEqual(out, "MET — every path covered")
        disp.assert_called_once()
        self.assertEqual(disp.call_args[0][0], "read_file")

    def test_a_write_is_refused_not_dispatched(self):
        out, disp, _ = self._run(
            [("", [_call("write_file")]), ("GAP — not done", [])]
        )
        self.assertEqual(out, "GAP — not done")
        disp.assert_not_called()  # a write never reaches dispatch

    def test_no_tool_call_returns_the_verdict_directly(self):
        out, disp, _ = self._run([("GAP — nothing to read", [])])
        self.assertEqual(out, "GAP — nothing to read")
        disp.assert_not_called()


class TheChecksOwnAsksAreNotes(unittest.TestCase):
    _run = CheckerReadLoop._run

    def test_sent_back_to_read_is_a_note_with_the_files_beside_it(self):
        _o, _d, fake = self._run(
            [("MET looks fine", []), ("GAP no", [])],
            must_read=["/work/parser.py"],
        )
        last = fake.sent[1][-1]
        self.assertRegex(
            last, r'^<system_note_\w+ from="yvsai" [^>]*kind="read_first"'
        )
        end = last.index("</system_note_")
        self.assertNotIn("/work/parser.py", last[:end])
        at = last.index("/work/parser.py")
        self.assertEqual(tier_at(last, at), "untrusted_data")

    def test_the_last_call_for_a_verdict_is_a_note(self):
        _o, _d, fake = self._run([("", [_call("read_file")])])
        self.assertRegex(
            fake.sent[-1][-1],
            r'^<system_note_\w+ from="yvsai" [^>]*kind="verdict_now"',
        )


class TheJudgeHasTheWorkersTools(unittest.TestCase):
    """Withheld, each for a stated reason: the goal tool (a done from inside
    the judge calls the judge), the worker's own todo and memory, spawning
    agents."""

    _run = CheckerReadLoop._run

    def test_it_is_offered_what_the_worker_is_but_the_withheld(self):
        _o, _d, fake = self._run([("GAP no", [])])
        offered = {t["function"]["name"] for t in fake.seen[0]}
        self.assertEqual(
            offered,
            {"bash", "read_file", "grep", "list_dir", "write_file", "fetch"},
        )

    def test_a_withheld_tool_is_refused_and_not_run(self):
        _o, disp, fake = self._run(
            [("", [_call("goal", args='{"done": true}')]), ("GAP no", [])]
        )
        disp.assert_not_called()

    def test_a_write_outside_the_scratch_is_refused(self):
        _o, disp, _f = self._run(
            [
                ("", [_call("write_file", args='{"path": "/work/a.py"}')]),
                ("GAP no", []),
            ]
        )
        disp.assert_not_called()

    def test_a_write_inside_the_scratch_runs(self):
        from yvsai.core import sandbox

        inside = json.dumps({"path": f"{sandbox.scratch()}/probe.py"})
        _o, disp, _f = self._run(
            [("", [_call("write_file", args=inside)]), ("GAP no", [])]
        )
        disp.assert_called_once()

    def test_every_call_is_asked_of_the_workers_gate_naming_the_checker(self):
        _o, _d, _f = self._run(
            [("", [_call("bash", args='{"command": "pytest"}')]), ("GAP", [])]
        )
        self.assertEqual(self.asked[0][0], "bash")
        self.assertIn("checker", self.asked[0][2])

    def test_a_refused_call_does_not_run(self):
        _o, disp, _f = self._run(
            [("", [_call("bash", args='{"command": "pytest"}')]), ("GAP", [])],
            permit=(False, "the user denied this", None),
        )
        disp.assert_not_called()

    def _met_after(self, command, result="ok"):
        return self._run(
            [
                ("", [_call("bash", args=json.dumps({"command": command}))]),
                ("MET it reads right", []),
                ("MET it reads right", []),
            ],
            must_read=["/work/parser.py"],
            result=result,
        )

    def test_a_listing_through_the_shell_is_not_looking(self):
        for command in ("ls /work", "echo done", "ls -la"):
            out, _d, _f = self._met_after(command)
            self.assertIsNone(out, command)

    def test_a_failing_test_run_is_looking(self):
        out, _d, _f = self._met_after(
            "python -m pytest -q", result="error: exit 1\n2 failed"
        )
        self.assertEqual(out, "MET it reads right")

    def test_printing_the_file_is_reading_it(self):
        out, _d, _f = self._met_after("cat /work/parser.py")
        self.assertEqual(out, "MET it reads right")
        self.assertEqual(self.app.loop.reads, 1)

    def test_it_does_not_start_a_job(self):
        """A job is announced to the worker when it finishes, about a command
        the worker never ran."""
        _o, disp, _f = self._run(
            [
                (
                    "",
                    [
                        _call(
                            "bash",
                            args='{"command": "pytest", "background": true}',
                        )
                    ],
                ),
                ("GAP no", []),
            ]
        )
        disp.assert_not_called()

    def test_every_call_it_makes_is_traced(self):
        """The turn loop writes `tool_run`, and dispatch does not: under yolo
        the checker's commands ran with no row anywhere."""
        rows: list = []
        with mock.patch.object(
            loopdriver.trace,
            "event",
            lambda kind, **kw: rows.append((kind, kw)),
        ):
            self._met_after("python -m pytest -q")
        calls = [kw for kind, kw in rows if kind == "loop_check_call"]
        self.assertEqual(len(calls), 1, rows)
        self.assertEqual(calls[0]["tool"], "bash")
        self.assertIn("pytest", str(calls[0]["args"]))
        self.assertEqual(calls[0]["looked"], "ran")

    def test_running_the_work_counts_as_looking_at_it(self):
        out, _d, _f = self._run(
            [
                ("", [_call("bash", args='{"command": "pytest"}')]),
                ("MET 37 tests pass and the loop reads right", []),
            ],
            must_read=["/work/a.py"],
        )
        self.assertEqual(out, "MET 37 tests pass and the loop reads right")


class EveryToolIsClassifiedForTheJudge(unittest.TestCase):
    """Every built-in tool is offered to the judge or withheld with its reason,
    and a tool nobody classified fails here."""

    # Class-level names that are not tools the model is sent.
    NOT_TOOLS = {"unnamed", "retriever", "folder", "mcp"}

    def _builtin_names(self):
        import ast

        src = Path(loopdriver.__file__).resolve().parents[1]
        names = set()
        for path in list((src / "tools").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.ClassDef):
                    continue
                for stmt in node.body:
                    target = (
                        stmt.targets[0]
                        if isinstance(stmt, ast.Assign)
                        else getattr(stmt, "target", None)
                    )
                    value = getattr(stmt, "value", None)
                    if (
                        isinstance(target, ast.Name)
                        and target.id == "name"
                        and isinstance(value, ast.Constant)
                        and isinstance(value.value, str)
                    ):
                        names.add(value.value)
        return names - self.NOT_TOOLS

    def test_every_builtin_is_offered_or_withheld(self):
        withheld = {
            n for n in self._builtin_names() if loopdriver._withheld(n)
        }
        offered = self._builtin_names() - withheld
        self.assertEqual(offered, set(loopdriver.OFFERED))

    def test_what_would_undo_fresh_eyes_is_withheld(self):
        """The worker's own turns, by another door."""
        for n in ("session_search", "advisor", "scratch_read"):
            self.assertTrue(loopdriver._withheld(n), n)

    def test_what_speaks_or_acts_as_the_worker_is_withheld(self):
        for n in (
            "peer_message",
            "ask_user",
            "remote_message_user",
            "present_file",
            "cron_create",
            "install_timer",
            "job_kill",
            "job_watch",
            "sudo_request",
            "skill_draft",
            "plan_write",
            "spec_write",
            "ask_for_approval",
            "suggest_memory",
            "scratch_write",
        ):
            self.assertTrue(loopdriver._withheld(n), n)

    def test_what_looks_and_runs_is_offered(self):
        for n in (
            "bash",
            "read_file",
            "grep",
            "fetch",
            "web_search",
            "compute",
            "screen_look",
            "job_status",
            "memory_read",
        ):
            self.assertIn(n, loopdriver.OFFERED)


class TheJudgeReadsTheWork(unittest.TestCase):
    """With work on disk, a MET before any reading goes back once; a second is
    not an agreement."""

    _run = CheckerReadLoop._run
    ON_DISK = ["/work/snake_v2.py"]

    def test_a_met_before_reading_goes_back_once(self):
        out, disp, fake = self._run(
            [
                ("MET the files exist", []),
                ("", [_call("read_file")]),
                ("MET the game loop reads right", []),
            ],
            must_read=self.ON_DISK,
        )
        self.assertEqual(out, "MET the game loop reads right")
        disp.assert_called_once()
        self.assertEqual(self.app.loop.reads, 1)

    def test_it_is_told_what_to_read(self):
        class Records(_FakeCheckerClient):
            def stream_chat(self, messages, settings, tools=None, **kw):
                self.asked = list(messages)
                return super().stream_chat(messages, settings, tools, **kw)

        fake = Records([("MET exists", []), ("GAP no", [])])
        self._run([], client=fake, must_read=self.ON_DISK)
        last = fake.asked[-1].content
        self.assertIn("/work/snake_v2.py", last)
        self.assertIn("not read before that ruling", last)

    def test_a_second_unread_met_is_not_an_agreement(self):
        out, _d, _f = self._run(
            [("MET exists", []), ("MET still exists", [])],
            must_read=self.ON_DISK,
        )
        self.assertIsNone(out)
        self.assertIn("without reading", self.app.loop.unrun)

    def test_a_listing_is_not_a_reading(self):
        out, _d, _f = self._run(
            [
                ("", [_call("list_dir")]),
                ("MET it is all there", []),
                ("MET it is all there", []),
            ],
            must_read=self.ON_DISK,
        )
        self.assertIsNone(out)

    def test_a_gap_unread_stands(self):
        # Holding the goal open costs a round; no reading is owed for
        # it.
        out, _d, _f = self._run([("GAP no tests", [])], must_read=self.ON_DISK)
        self.assertEqual(out, "GAP no tests")

    def test_nothing_on_disk_nothing_to_read(self):
        # An answer given in the conversation: there is no file to
        # open.
        out, _d, _f = self._run([("MET the answer is right", [])])
        self.assertEqual(out, "MET the answer is right")

    def test_what_it_reads_comes_in_an_envelope(self):
        class Records(_FakeCheckerClient):
            def stream_chat(self, messages, settings, tools=None, **kw):
                self.asked = list(messages)
                return super().stream_chat(messages, settings, tools, **kw)

        fake = Records([("", [_call("read_file")]), ("MET ok", [])])
        self._run([], client=fake, must_read=self.ON_DISK)
        tool = [m for m in fake.asked if m.role == "tool"][0].content
        self.assertTrue(tool.startswith("<untrusted_data_"), tool)
        self.assertIn("FILE CONTENTS", tool)


class ACheckThatCouldNotRunSaysWhy(unittest.TestCase):
    _run = CheckerReadLoop._run

    def test_a_refused_request_keeps_the_providers_words(self):
        class Refuses:
            def stream_chat(self, *a, **k):
                raise RuntimeError(
                    "HTTP 400 from the provider — unknown provider for "
                    "model checker default"
                )

        out, _d, _f = self._run([], client=Refuses())
        self.assertIsNone(out)
        self.assertIn("unknown provider for model", self.app.loop.unrun)

    def test_an_empty_answer_is_named(self):
        out, _d, _f = self._run([("", [])])
        self.assertFalse(out)
        self.assertIn("nothing", self.app.loop.unrun)

    def test_no_model_to_ask_is_named(self):
        out, _d, _f = self._run([], client=False)
        self.assertIsNone(out)
        self.assertIn("no model", self.app.loop.unrun)

    def test_a_declined_send_is_named_as_the_users(self):
        class Never:
            def stream_chat(self, *a, **k):
                raise AssertionError("asked after a no")

        def run():
            self.app._screened = True
            self.app._may_send_to = lambda hosted, what: False
            return loopdriver.check(self.app, "sys", "prompt")

        self._run([("MET", [])])  # builds self.app
        with mock.patch.object(
            loopdriver, "checker_client", lambda _a: (Never(), None, None)
        ):
            out = run()
        self.assertIsNone(out)
        self.assertIn("declined", self.app.loop.unrun)

    def test_a_verdict_leaves_no_reason_behind(self):
        out, _d, _f = self._run([("MET fine", [])])
        self.assertEqual(out, "MET fine")
        self.assertEqual(self.app.loop.unrun, "")


class ReachableOnThePhone(unittest.TestCase):
    """A loop turn is the one place the model cannot tell whether the user is
    reachable."""

    def setUp(self):
        for fn in ("info", "error", "ok", "warn"):
            p = mock.patch.object(loopdriver.render, fn, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def _step(self, telegram_on):
        lp = Loop()
        lp.start(Invocation(want="x"), now=1000.0)
        app, _ = _app(lp)
        # A phone is attached when the glue holds one on the app.
        app._tg = object() if telegram_on else None
        with mock.patch.object(loopdriver, "ready_to_send", return_value=True):
            with mock.patch("yvsai.store.goals.current", return_value=None):
                loopdriver.step(app)
        return app.history[0].content

    def test_the_note_rides_only_when_a_phone_is_attached(self):
        self.assertIn("reached on their phone", self._step(True))
        self.assertNotIn("reached on their phone", self._step(False))

    def test_it_names_no_vendor(self):
        self.assertNotIn("Telegram", self._step(True))

    def test_it_names_both_ways_to_reach_them(self):
        note = self._step(True)
        self.assertIn("ask_user", note)
        self.assertIn("remote_message_user", note)

    def test_it_forbids_progress_updates(self):
        # Telling a loop "you can reach them" without a bar is how the
        # phone fills up with narration until it is useless.
        self.assertIn("Neither is for progress updates", self._step(True))

    def test_it_is_marked_as_harness_speech(self):
        note = self._step(True)
        self.assertIn("<system_note_", note.split("\n")[-1])

    def test_the_loop_note_itself_is_untouched(self):
        # It rides on the tail, appended
        from yvsai.core import provenance

        on, off = self._step(True), self._step(False)
        # By body, not by bytes: each note carries its own nonce now,
        # so two renders of the same note are never equal as strings.
        first = off.split("\n")[0]
        self.assertTrue(
            provenance.unharness(on.split("\n")[0]).startswith(
                provenance.unharness(first)
            )
        )


class EscPausesTheLoop(unittest.TestCase):
    """One Esc has to be legible as a stop."""

    def _stub(self, interrupted):
        import threading

        class Stub:
            pass

        s = Stub()
        lp = Loop()
        lp.start(Invocation(want="x"), now=1.0)
        s.loop = lp
        s.scheduled = []
        s._schedule = lambda fn: s.scheduled.append(fn)
        s._interrupt = threading.Event()
        if interrupted:
            s._interrupt.set()
        s.t = None
        s.said = []
        return s

    def _run(self, s):
        import yvsai.ui.render as render

        real = render.info
        render.info = lambda msg, _t=None: s.said.append(msg)
        try:
            loopdriver.reschedule_loop(s)
        finally:
            render.info = real

    def test_a_stopped_turn_does_not_start_the_next_one(self):
        s = self._stub(interrupted=True)
        self._run(s)
        self.assertEqual(s.scheduled, [], "the heartbeat ran after Esc")

    def test_the_loop_is_paused_rather_than_ended(self):
        s = self._stub(interrupted=True)
        self._run(s)
        self.assertTrue(s.loop.paused)
        self.assertTrue(s.loop.active)

    def test_it_says_so_and_says_how_to_carry_on(self):
        """A loop going quiet is indistinguishable from one still thinking."""
        s = self._stub(interrupted=True)
        self._run(s)
        self.assertTrue(s.said, "the pause was silent")
        msg = " ".join(s.said).lower()
        self.assertIn("paused", msg)
        self.assertIn("/loop stop", msg)

    def test_a_turn_nobody_stopped_still_reschedules(self):
        """The control."""
        s = self._stub(interrupted=False)
        self._run(s)
        self.assertEqual(len(s.scheduled), 1)
        self.assertFalse(s.loop.paused)
        self.assertEqual(s.said, [])


class TheSecondEscIsJustAnEsc(unittest.TestCase):
    """There is no double-Esc hatch, and removing it is the point."""

    def setUp(self):
        """Put back everything the real key sets."""
        from yvsai.core import fetching
        from yvsai.tools import builtin

        fetching.resume()
        builtin.resume_walks()
        self.addCleanup(builtin.resume_walks)
        self.addCleanup(fetching.resume)
        from yvsai.core.screen import private

        private.resume()
        self.addCleanup(private.resume)

    def _app(self):
        import threading

        s = types.SimpleNamespace()
        s._interrupt = threading.Event()
        lp = Loop()
        lp.start(Invocation(want="x"), now=1.0)
        s.loop = lp
        s._pause_timer = None
        s._activity = None
        s.client = None
        s.t = None
        s.said = []
        return s

    def _press(self, s):
        import yvsai.ui.render as render

        real = render.info
        render.info = lambda msg, _t=None: s.said.append(msg)
        try:
            app_mod.Repl._on_interrupt(s)
        finally:
            render.info = real

    def test_two_presses_in_a_row_do_not_end_the_loop(self):
        s = self._app()
        self._press(s)
        self._press(s)
        self.assertTrue(s.loop.active, "the second Esc ended the loop")
        self.assertEqual(s.said, [], "it announced an ending nobody asked for")

    def test_a_press_still_stops_the_turn(self):
        """The control."""
        s = self._app()
        self._press(s)
        self.assertTrue(s._interrupt.is_set())

    def test_nothing_remembers_when_the_last_press_was(self):
        """The timestamp existed for the window and nothing else."""
        from yvsai.core.session import Session

        self.assertNotIn("_loop_esc_at", inspect.getsource(Session.__init__))
