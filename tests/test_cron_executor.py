"""The executor: what it refuses on its own, and one real fire."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai import paths  # noqa: E402
from yvsai.core.cron import run as cron_run  # noqa: E402
from yvsai.store import cron as store  # noqa: E402

NOW = 1_756_200_000.0


class ExecutorCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", old_home)
                if old_home is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        old_scope = paths.current_scope()
        paths.set_current_scope("test-project")
        self.addCleanup(paths.set_current_scope, old_scope)

    def add(self, name="t", by="user", now=NOW, **kw):
        return store.save(
            name,
            kw.pop("schedule", "0 9 * * *"),
            kw.pop("brief", "check the thing"),
            by=by,
            now=now,
            **kw,
        )

    def last_event(self, name="t"):
        rows = store.runs(name, 1)
        return (rows[0].get("event"), rows[0].get("reason")) if rows else None


class TheExecutorEnforcesItself(ExecutorCase):
    """Every one of these must hold with no ticker in the process."""

    def test_a_task_that_does_not_exist_is_not_a_crash(self):
        self.assertEqual(
            cron_run.run_cron("nope", now=NOW), cron_run.EXIT_NO_TASK
        )

    def test_a_disabled_task_does_not_run(self):
        self.add("t")
        store.update("t", enabled=False)
        self.assertEqual(
            cron_run.run_cron("t", now=NOW), cron_run.EXIT_SKIPPED
        )
        self.assertEqual(self.last_event(), ("skipped", "disabled"))

    def test_a_task_the_model_just_made_is_not_held(self):
        self.add("t", by="model", now=NOW)
        self.assertIsNone(cron_run.ready(store.load("t"), NOW + 1))

    def test_an_expired_task_does_not_run_and_is_removed(self):
        self.add("t", by="model", now=NOW)
        out = cron_run.run_cron("t", now=NOW + store.MODEL_TTL + 1)
        self.assertEqual(out, cron_run.EXIT_SKIPPED)
        self.assertIsNone(store.load("t"))

    def test_an_expiry_leaves_a_trace_the_rmtree_cannot_reach(self):
        """`remove()` is an rmtree over the directory the record lives in, so
        the line written two statements earlier goes with it."""
        from yvsai.core import trace

        seen = []
        self.addCleanup(setattr, trace, "event", trace.event)
        trace.event = lambda kind, **kw: seen.append((kind, kw))
        self.add("t", by="model", now=NOW)
        cron_run.run_cron("t", now=NOW + store.MODEL_TTL + 1)
        self.assertIn("cron_expired", [k for k, _ in seen])

    def test_the_expiry_note_says_what_it_was_and_how_to_keep_one(self):
        t = self.add("t", by="model", now=NOW, brief="check the deploy")
        said = cron_run.expiry_note(t)
        self.assertIn("seven days are up", said)
        self.assertIn("check the deploy", said)
        self.assertIn("/cron keep", said)

    def test_expiry_is_recorded_before_the_task_disappears(self):
        """A task that vanishes without a word is worse than one that never
        expired."""
        self.add("t", by="model", now=NOW)
        cron_run.run_cron("t", now=NOW + store.MODEL_TTL + 1)
        self.assertFalse(paths.cron_task_dir("t").exists())

    def test_a_second_run_of_one_task_is_refused(self):
        """Concurrency is uncapped ACROSS tasks by choice; one task running
        twice at once is the pile-up ordinary cron answers with flock -n."""
        self.add("t")
        with cron_run._Lock("t") as got:
            self.assertTrue(got)
            out = cron_run.run_cron("t", now=NOW)
        self.assertEqual(out, cron_run.EXIT_SKIPPED)
        self.assertEqual(self.last_event(), ("skipped", "overlap"))

    def test_force_reaches_a_disabled_and_unarmed_task(self):
        """`/cron run` is yours: the !cmd and /sudo run rule."""
        t = self.add("t", by="model", now=NOW)
        store.update("t", enabled=False)
        t = store.load("t")
        self.assertIsNotNone(cron_run.ready(t, NOW + 60))
        self.assertIsNone(cron_run.ready(t, NOW + 60, force=True))

    def test_expiry_outranks_force(self):
        """An expired task has no directory left to run."""
        t = self.add("t", by="model", now=NOW)
        self.assertEqual(
            cron_run.ready(t, NOW + store.MODEL_TTL + 1, force=True),
            "expired",
        )


class TheCommandLineHasNoForce(ExecutorCase):
    def test_a_flag_is_refused_rather_than_ignored(self):
        """A flag the model can type is not a guard, and a flag that silently
        does nothing is worse than one that does not exist."""
        self.assertEqual(
            cron_run.main(["t", "--force"]), cron_run.EXIT_NO_TASK
        )
        self.assertEqual(cron_run.main([]), cron_run.EXIT_NO_TASK)
        self.assertEqual(cron_run.main(["--force"]), cron_run.EXIT_NO_TASK)


class TheVerdict(unittest.TestCase):
    def test_it_reads_the_declared_line(self):
        for text, want in (
            ("all quiet\nVERDICT: ok", "ok"),
            ("VERDICT: changed", "changed"),
            ("things broke\nverdict: failed\n", "failed"),
            ("VERDICT:ok", "ok"),
        ):
            with self.subTest(text=text[:20]):
                self.assertEqual(cron_run.parse_verdict(text), want)

    def test_a_run_that_declares_nothing_is_changed(self):
        """Defaulting to silence would make a forgotten line indistinguishable
        from a quiet night."""
        self.assertEqual(
            cron_run.parse_verdict("done, nothing found"), "changed"
        )
        self.assertEqual(cron_run.parse_verdict(""), "changed")

    def test_the_word_in_prose_is_not_a_verdict(self):
        """Anchored to the start of a line, so a model musing about whether the
        verdict is ok does not accidentally declare one."""
        self.assertEqual(
            cron_run.parse_verdict("I think the VERDICT: might be ok later"),
            "changed",
        )


class NobodyIsThereToAsk(unittest.TestCase):
    def test_a_gated_call_is_unanswered_at_once(self):
        """A fire that hangs five minutes per gated call is the no-UI path
        failing open on latency instead of on verdict; and `UNANSWERED` exists
        precisely because "nobody asked" is not "the user said no"."""
        import time as _t

        from yvsai.tools import permissions

        t0 = _t.monotonic()
        got = cron_run.unanswered_hook("rm -rf /", "delete everything")
        self.assertEqual(got, permissions.UNANSWERED)
        self.assertNotEqual(got, "deny")
        self.assertLess(_t.monotonic() - t0, 1.0)

    def test_it_is_not_approval_either(self):
        """approved() asks "was this approved", never "was this denied"."""
        from yvsai.tools import permissions

        self.assertFalse(
            permissions.approved(cron_run.unanswered_hook("anything"))
        )


class TheRunCannotEndWithoutSayingHowItWent(unittest.TestCase):
    """A scheduled run whose answer trails off is a run whose result nobody can
    read."""

    def test_a_declared_verdict_is_distinguishable_from_a_default(self):
        self.assertEqual(cron_run.declared_verdict("VERDICT: ok"), "ok")
        self.assertIsNone(cron_run.declared_verdict("all done!"))
        self.assertEqual(cron_run.parse_verdict("all done!"), "changed")

    def test_the_nudge_asks_for_one_line_and_nothing_else(self):
        said = cron_run.verdict_nudge("dep-audit")
        self.assertTrue(said.startswith("<system_note_"))
        self.assertIn("is not over", said)
        self.assertIn("Nothing else is needed", said)

    def test_a_final_provider_error_ends_the_wait(self):
        """The one thing besides the clock and Esc that may."""
        from yvsai.core import apierr

        class Repl:
            _last_api_error = apierr.Verdict(
                kind="auth", retryable=False, headline="HTTP 401"
            )

        why = cron_run._final_error(Repl())
        self.assertIn("401", why)
        self.assertIn("_final_error(", inspect.getsource(cron_run._fire_inner))

    def test_a_retryable_error_does_not(self):
        # 503 with a wait: `_send`'s own retry policy is the right one,
        # and the loop must not give up on it.
        from yvsai.core import apierr

        class Repl:
            _last_api_error = apierr.Verdict(
                kind="server", retryable=True, headline="HTTP 503"
            )

        self.assertEqual(cron_run._final_error(Repl()), "")

    def test_nor_does_a_turn_that_did_not_fail(self):
        class Repl:
            _last_api_error = None

        self.assertEqual(cron_run._final_error(Repl()), "")

    def test_only_the_clock_can_end_it_instead(self):
        """`max_wall` is the bound, it is per-task, and it is yours."""
        import inspect

        src = inspect.getsource(cron_run._fire_inner)
        self.assertIn("_interrupt.is_set()", src)
        self.assertNotIn("MAX_NUDGES", src)


class AFireRestoresWhatItTouched(ExecutorCase):
    def _with_body(self, body):
        """Drive `_fire` with its body replaced."""
        self.addCleanup(setattr, cron_run, "_fire_inner", cron_run._fire_inner)
        cron_run._fire_inner = body
        return self.add("t")

    def test_the_sink_is_put_back_when_the_body_returns_early(self):
        from yvsai.ui import render

        before = render._sink
        task = self._with_body(lambda *a, **kw: cron_run.EXIT_SKIPPED)
        cron_run._fire(task, NOW, None)
        self.assertIs(render._sink, before)

    def test_and_when_it_raises(self):
        """The two early returns leaked the handle and left the sink pointing
        at it; the next repaint wrote to a closed file."""
        from yvsai.ui import render

        before = render._sink

        def boom(*a, **kw):
            raise RuntimeError("no model")

        task = self._with_body(boom)
        with self.assertRaises(RuntimeError):
            cron_run._fire(task, NOW, None)
        self.assertIs(render._sink, before)

    def test_the_log_handle_is_closed(self):
        seen = {}

        def grab(task, now, due, run_id, log, fh, **_):
            seen["fh"] = fh
            return cron_run.EXIT_OK

        task = self._with_body(grab)
        cron_run._fire(task, NOW, None)
        self.assertTrue(seen["fh"].closed)


class TheForceMarkerIsTheOnlyRoute(ExecutorCase):
    """`/cron run` has to reach a paused task; the CLI must not."""

    def test_a_marker_forces_one_run_and_is_consumed(self):
        self.add("t")
        store.update("t", enabled=False)
        store.arm_once("t")
        self.assertTrue(store.take_force("t"))
        self.assertFalse(store.take_force("t"))

    def test_without_one_a_disabled_task_still_refuses(self):
        self.add("t")
        store.update("t", enabled=False)
        self.assertEqual(
            cron_run.run_cron("t", now=NOW), cron_run.EXIT_SKIPPED
        )
        self.assertEqual(self.last_event(), ("skipped", "disabled"))

    def test_with_one_it_gets_past_the_gate(self):
        """Asked of `ready()` rather than by running: a test that calls
        `run_cron` can reach whatever provider an earlier module left
        configured in this process."""
        self.add("t")
        store.update("t", enabled=False)
        t = store.load("t")
        self.assertEqual(cron_run.ready(t, NOW), "disabled")
        store.arm_once("t")
        self.assertTrue(store.take_force("t"))
        self.assertIsNone(cron_run.ready(t, NOW, force=True))

    def test_the_marker_lives_where_the_model_cannot_write(self):
        from yvsai.tools import permissions

        self.add("t")
        store.arm_once("t")
        marker = str(paths.cron_task_dir("t") / ".force")
        self.assertIsNotNone(
            permissions.tool_hardline("write_file", {"path": marker})
        )


class TheReminderSaysWhereItIs(unittest.TestCase):
    def test_it_lands_every_other_round(self):
        from yvsai.core.harness import cron_reminder

        self.assertTrue(cron_reminder(2, "t"))
        self.assertTrue(cron_reminder(4, "t"))
        self.assertEqual(cron_reminder(3, "t"), "")
        self.assertEqual(cron_reminder(0, "t"), "")

    def test_it_says_the_thing_the_model_cannot_see(self):
        """The other nudges remind a model of something it can look at."""
        from yvsai.core.harness import cron_reminder

        said = cron_reminder(2, "dep-audit")
        self.assertIn("Nobody is at the terminal", said)
        self.assertIn("dep-audit", said)

    def test_it_is_marked_and_inside_the_budget(self):
        from yvsai.core.harness import cron_reminder

        said = cron_reminder(2, "dep-audit").strip()
        self.assertTrue(said.startswith("<system_note_"))
        self.assertLess(len(said), 300)


class TheFireNoteIsHarnessVoiced(unittest.TestCase):
    def test_it_is_marked_and_says_nobody_is_there(self):
        note = cron_run.fire_note("dep-audit", NOW, "UTC")
        self.assertTrue(note.startswith("<system_note_"))
        self.assertIn("dep-audit", note)
        self.assertIn("do not ask questions", note)

    def test_the_whole_note_is_inside_its_container(self):
        import re

        note = cron_run.fire_note("dep-audit", NOW, "UTC")
        m = re.fullmatch(
            r'<system_note_(\w+)\b[^>]*\bkind="[a-z_]+"[^>]*>(.*)'
            r"</system_note_\1>",
            note,
            re.S,
        )
        self.assertIsNotNone(m, note)
        self.assertIn("VERDICT", m.group(2))
        self.assertIn("do not ask questions", m.group(2))

    def test_it_says_who_wrote_the_brief(self):
        """The brief rides in the user's envelope whoever wrote it, and a
        model-made task's brief is the model's text."""
        self.assertIn(
            "written by the user", cron_run.fire_note("t", NOW, "UTC")
        )
        by_model = cron_run.fire_note("t", NOW, "UTC", by="model")
        self.assertIn("written by the model", by_model)
        self.assertNotIn("written by the user", by_model)

    def test_it_renders_in_the_tasks_zone_not_the_process_zone(self):
        """An exported timer runs under whatever environment systemd hands it."""
        a = cron_run.fire_note("t", NOW, "UTC")
        b = cron_run.fire_note("t", NOW, "Asia/Kolkata")
        self.assertNotEqual(a, b)

    def test_a_catch_up_carries_the_arithmetic(self):
        """A catch-up is a fire at the wrong time, and only the brief can know
        whether that matters."""
        note = cron_run.catchup_note(NOW, NOW + 50_000, "UTC")
        self.assertIn("catch-up", note)
        self.assertTrue(note.startswith("<system_note_"))


class TelegramIsOnByDefault(ExecutorCase):
    """Delivery lives in the EXECUTOR rather than the ticker because an
    exported systemd timer fires when no session exists at all, which is
    exactly the case a phone notice is for."""

    def test_a_new_task_delivers_everywhere(self):
        t = self.add("t")
        self.assertEqual(t.deliver, "all")

    def test_a_session_only_task_never_reaches_the_phone(self):
        t = self.add("t", deliver="session")
        self.assertEqual(cron_run._deliver(t, "changed", "x"), "recorded")

    def test_on_change_stays_quiet_on_ok(self):
        """Where the answer goes and whether it goes are two questions, so a
        quiet monitor can still be wired to a phone for the one night it has
        something to say."""
        t = self.add("t", on_change=True)
        self.assertEqual(cron_run._deliver(t, "ok", "nothing"), "quiet")
        self.assertNotEqual(cron_run._deliver(t, "failed", "broke"), "quiet")

    def test_the_message_says_nobody_asked_for_it(self):
        """A message arriving at 3am with a finding and no provenance reads as
        an answer to a question you asked."""
        t = self.add("dep-audit", schedule="0 9 * * 1-5")
        said = cron_run.phone_text(t, "changed", "two are behind", NOW)
        self.assertIn("scheduled task", said.splitlines()[0])
        self.assertIn("nobody asked", said)
        self.assertIn("0 9 * * 1-5", said)

    def test_it_quotes_the_brief_so_the_finding_makes_sense(self):
        t = self.add("t", brief="check every dependency for a newer release")
        said = cron_run.phone_text(t, "ok", "all current", NOW)
        self.assertIn("it was told to: check every dependency", said)

    def test_a_long_brief_is_trimmed_rather_than_sent_whole(self):
        """The finding is the point and a phone is a small screen."""
        t = self.add("t", brief="x " * 400)
        said = cron_run.phone_text(t, "ok", "fine", NOW)
        self.assertLess(len(said.splitlines()[2]), 200)
        self.assertIn("…", said)

    def test_the_verdict_is_not_said_twice(self):
        said = cron_run.phone_text(
            self.add("t"), "ok", "all quiet\nVERDICT: ok", NOW
        )
        self.assertEqual(said.count("VERDICT"), 0)
        self.assertIn("all quiet", said)


class Health(ExecutorCase):
    def test_a_run_that_never_concluded_is_stalled(self):
        """`fired` and `concluded` are two events."""
        self.add("t", max_wall=60)
        store.record("t", {"event": "fired", "run": "r1"}, NOW)
        rows = cron_run.health(NOW + 10_000)
        self.assertEqual([r["state"] for r in rows], ["stalled"])

    def test_a_concluded_run_is_not_stalled(self):
        self.add("t", max_wall=60)
        store.record("t", {"event": "fired", "run": "r1"}, NOW)
        store.record("t", {"event": "concluded", "result": "ok"}, NOW + 5)
        self.assertEqual(cron_run.health(NOW + 100), [])

    def test_a_task_that_should_have_fired_and_did_not_is_overdue(self):
        self.add("t", schedule="0 9 * * *")
        store.record("t", {"event": "concluded", "result": "ok"}, NOW)
        rows = cron_run.health(NOW + 5 * 86400)
        self.assertEqual([r["state"] for r in rows], ["overdue"])

    def test_a_disabled_task_is_never_overdue(self):
        self.add("t")
        store.update("t", enabled=False)
        self.assertEqual(cron_run.health(NOW + 10**6), [])

    def test_every_row_carries_the_tasks_own_zone(self):
        """A schedule is a wall-clock promise."""
        self.add("t", schedule="0 3 * * *", zone="Europe/Berlin")
        store.record("t", {"event": "concluded", "result": "ok"}, NOW)
        rows = cron_run.health(NOW + 5 * 86400)
        self.assertEqual([r.get("zone") for r in rows], ["Europe/Berlin"])

    def test_a_stalled_row_carries_it_too(self):
        self.add("t", max_wall=60, zone="Europe/Berlin")
        store.record("t", {"event": "fired", "run": "r1"}, NOW)
        rows = cron_run.health(NOW + 10_000)
        self.assertEqual(rows[0].get("zone"), "Europe/Berlin")

    def test_health_is_a_read_and_needs_no_running_program(self):
        """Three of the twelve tasks in the worst filed case existed to notice
        exactly this failure and were themselves on the broken scheduler."""
        self.add("t")
        self.assertIsInstance(cron_run.health(NOW), list)


class ThePromptMode(unittest.TestCase):
    """`minimal` is the opt-out, and it has to actually do something."""

    class _Repl:
        pages_mem = None

    def test_minimal_drops_soul_and_lessons(self):
        from yvsai.core.params import HARNESS

        repl = self._Repl()
        cron_run.use_minimal_prompt(repl)
        blocks = repl._system_blocks()
        self.assertIn(HARNESS, blocks)
        self.assertLessEqual(len(blocks), 3)

    def test_minimal_is_byte_identical_between_turns(self):
        repl = self._Repl()
        cron_run.use_minimal_prompt(repl)
        self.assertEqual(repl._system_blocks(), repl._system_blocks())


# --- one real fire ----------------------------------------------------


def _text_chunks(text: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        },
    ]


SEEN: list[dict] = []


class _Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps(
            {"data": [{"id": "stub", "context_length": 128000}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(body)
        if len(SEEN) == 1:
            chunks = _text_chunks("had a look, seems fine")
        else:
            chunks = _text_chunks("nothing to report\nVERDICT: ok")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class ARealFire(unittest.TestCase):
    """`yvsai --cron <name>` as a process, against a stub."""

    @classmethod
    def setUpClass(cls):
        SEEN.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp()
        prev_home = os.environ.get("YVSAI_HOME")
        prev_scope = os.environ.get("YVSAI_SCOPE")
        os.environ["YVSAI_HOME"] = cls.home
        os.environ["YVSAI_SCOPE"] = "cron-e2e"
        import importlib

        importlib.reload(paths)
        from yvsai.store import config_io

        config_io.save(
            paths.providers_file(),
            {
                "stub": {
                    "base_url": f"http://127.0.0.1:{cls.port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        store.save(
            "e2e",
            "0 9 * * *",
            "SENTINEL-BRIEF check whether the deploy finished",
            by="user",
            now=NOW,
            sandbox="off",
            max_wall=60,
        )
        # The ticker's claim, which is what a real in-app fire starts
        # from.
        store.record(
            "e2e",
            {
                "event": "claimed",
                "for": float(int(time.time())),
                "catchup": False,
            },
            time.time(),
        )

        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["YVSAI_SCOPE"] = "cron-e2e"
        env["PYTHONPATH"] = str(ROOT / "src")
        cls.proc = subprocess.run(
            [sys.executable, "-m", "yvsai", "--cron", "e2e"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        cls.prev_home = prev_home
        cls.prev_scope = prev_scope

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        if cls.prev_home is not None:
            os.environ["YVSAI_HOME"] = cls.prev_home
        else:
            os.environ.pop("YVSAI_HOME", None)
        if cls.prev_scope is not None:
            os.environ["YVSAI_SCOPE"] = cls.prev_scope
        else:
            os.environ.pop("YVSAI_SCOPE", None)
        import importlib

        importlib.reload(paths)

    def _events(self):
        os.environ["YVSAI_HOME"] = self.home
        os.environ["YVSAI_SCOPE"] = "cron-e2e"
        return store.runs("e2e", 20)

    def test_it_exits_zero(self):
        self.assertEqual(
            self.proc.returncode,
            0,
            f"stdout={self.proc.stdout[-2000:]}\n"
            f"stderr={self.proc.stderr[-2000:]}",
        )

    def test_the_brief_reached_the_wire(self):
        blob = json.dumps(SEEN)
        self.assertIn("SENTINEL-BRIEF", blob)

    def test_the_fire_note_went_with_it_and_is_marked(self):
        blob = json.dumps(SEEN)
        self.assertIn('kind=\\"cron_fire\\"', blob)
        self.assertIn("scheduled task", blob)

    def test_fired_and_concluded_bracket_the_run(self):
        events = [r.get("event") for r in self._events()]
        self.assertIn("fired", events)
        self.assertIn("concluded", events)
        # newest first
        self.assertEqual(events[0], "concluded")

    def test_the_verdict_was_read(self):
        top = self._events()[0]
        self.assertEqual(top.get("result"), "ok")

    def test_the_run_was_woken_because_it_did_not_say(self):
        """The stub's first answer has no verdict."""
        self.assertGreaterEqual(self._events()[0].get("woke", 0), 1)

    def test_the_wake_asked_for_the_verdict_and_nothing_else(self):
        blob = json.dumps(SEEN)
        self.assertIn("is not over", blob)

    def test_the_transcript_is_beside_the_task(self):
        top = self._events()[0]
        self.assertTrue(Path(top["log"]).exists())
        self.assertIn("cron", top["log"])


if __name__ == "__main__":
    unittest.main()


class TheTaskModeReachesTheModeLine(unittest.TestCase):
    """A yolo task ran in yolo and was TOLD manual."""

    def setUp(self):
        from yvsai.tools import permissions

        a = permissions.approvals
        prev = (a.session_mode, a.session_yolo, a.unattended, a.fired_run)

        def restore():
            a.session_mode, a.session_yolo, a.unattended, a.fired_run = prev

        self.addCleanup(restore)

    def _task(self, mode):
        class T:
            name = "nightly"

        T.mode = mode
        return T()

    def test_a_yolo_task_is_told_yolo(self):
        from yvsai.core.session import _mode_line
        from yvsai.tools import permissions

        permissions.approvals.session_mode = "manual"
        cron_run.arm_permissions(self._task("yolo"))
        self.assertTrue(permissions.approvals.session_yolo)
        self.assertEqual(permissions.approvals.session_mode, "yolo")
        self.assertIn("yolo", _mode_line())
        self.assertNotIn("asks the user", _mode_line())

    def test_a_manual_task_is_told_manual(self):
        from yvsai.core.session import _mode_line
        from yvsai.tools import permissions

        permissions.approvals.session_mode = "yolo"
        cron_run.arm_permissions(self._task("manual"))
        self.assertFalse(permissions.approvals.session_yolo)
        self.assertIn("manual", _mode_line())

    def test_the_fire_goes_through_it(self):
        # The helper is the one place; a fire that set the flags by
        # hand again is the drift this class exists to stop.
        src = inspect.getsource(cron_run._fire_inner)
        self.assertIn("arm_permissions(", src)
        self.assertNotIn("session_yolo =", src)


class AFireIsNeverDoubled(ExecutorCase):
    """`run_cron` worked out whether the run was a catch-up and then ran
    whatever the answer."""

    def setUp(self):
        super().setUp()
        from unittest import mock

        from yvsai.core.cron import schedule as sched

        self.calls = []

        def fake(task, now, due, slot=None, **_):
            self.calls.append({"due": due, "slot": slot})
            return cron_run.EXIT_OK

        p = mock.patch.object(cron_run, "_fire", fake)
        p.start()
        self.addCleanup(p.stop)
        t = self.add("t", zone="UTC")
        self.slot = sched.next_fire(
            sched.parse_schedule(t.schedule, "UTC"), NOW, t.created_at
        )

    def test_a_timer_at_the_slot_runs_it_for_that_slot(self):
        """Without the in-app clock's stagger: a timer has its own, and a
        nightly task started at 09:00:05 by systemd is on time."""
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 5), cron_run.EXIT_OK
        )
        self.assertEqual([c["slot"] for c in self.calls], [self.slot])

    def test_a_start_just_after_a_finished_run_runs_nothing(self):
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r",
                "result": "ok",
                "for": self.slot,
            },
            self.slot + 120,
        )
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 180), cron_run.EXIT_SKIPPED
        )
        self.assertEqual(self.calls, [])
        self.assertEqual(self.last_event(), ("skipped", "not_due"))

    def test_the_child_the_ticker_claimed_runs(self):
        store.record(
            "t",
            {"event": "claimed", "for": self.slot, "catchup": False},
            self.slot + 40,
        )
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 41), cron_run.EXIT_OK
        )
        self.assertEqual([c["slot"] for c in self.calls], [self.slot])

    def test_cron_run_still_runs_it_whenever(self):
        """The control: `/cron run` is the user asking, slot or none."""
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r",
                "result": "ok",
                "for": self.slot,
            },
            self.slot + 120,
        )
        store.arm_once("t")
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 180), cron_run.EXIT_OK
        )

    def test_a_timer_on_the_minute_runs_the_slot_seconds_after_it(self):
        """An interval is anchored to the second the task was made, and a
        calendar timer fires on the minute."""
        anchor = NOW + 23
        store.save("i", "every 15m", "x", by="user", now=anchor, zone="UTC")
        slot = anchor + 900
        self.assertEqual(
            cron_run.run_cron("i", now=slot - 23), cron_run.EXIT_OK
        )
        self.assertEqual([c["slot"] for c in self.calls], [slot])
        store.record(
            "i",
            {"event": "concluded", "run": "r", "result": "ok", "for": slot},
            slot - 10,
        )
        at, _catchup, _dropped = cron_run.due_now(store.load("i"), slot + 1)
        self.assertIsNone(at)


class TwoRunsInOneSecondAreTwoRuns(ExecutorCase):
    """The run id was the second it started, so a `/cron run` and a timer in
    the same second shared one log, appended into each other, and the clock
    said only the first."""

    def test_their_ids_differ(self):
        from unittest import mock

        ids = []
        self.add("t")
        task = store.load("t")
        with mock.patch.object(
            cron_run,
            "_fire_inner",
            lambda task, now, due, run_id, log, fh, **_: (
                ids.append(run_id) or 0
            ),
        ):
            cron_run._fire(task, NOW, None)
            cron_run._fire(task, NOW + 0.4, None)
        self.assertEqual(len(set(ids)), 2, ids)


class AStaleTimerIsRefused(ExecutorCase):
    """See test_cron_export.ATimerIsBoundToWhatWasApproved: the executor half."""

    def setUp(self):
        super().setUp()
        from unittest import mock

        from yvsai.core.cron import schedule as sched

        self.calls = []
        p = mock.patch.object(
            cron_run,
            "_fire",
            lambda *a, **k: self.calls.append(a) or cron_run.EXIT_OK,
        )
        p.start()
        self.addCleanup(p.stop)
        t = self.add("t", zone="UTC")
        store.bind_timer("t", "systemd", [])
        self.slot = sched.next_fire(
            sched.parse_schedule(t.schedule, "UTC"), NOW, t.created_at
        )

    def test_an_edited_task_does_not_run_from_its_timer(self):
        self.add("t", zone="UTC", brief="something else entirely")
        out = cron_run.run_cron("t", now=self.slot + 5)
        self.assertEqual(out, cron_run.EXIT_SKIPPED)
        self.assertEqual(self.calls, [])
        top = store.runs("t", 1)[0]
        self.assertEqual(top.get("reason"), "timer_stale")
        self.assertTrue(top.get("alert"))

    def test_an_unchanged_task_does(self):
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 5), cron_run.EXIT_OK
        )

    def test_the_in_app_clock_is_not_bound_by_it(self):
        """The ticker's claim is the terminal's own clock, which runs the task
        as it stands."""
        self.add("t", zone="UTC", brief="something else entirely")
        store.record(
            "t",
            {"event": "claimed", "for": self.slot, "catchup": False},
            self.slot + 40,
        )
        self.assertEqual(
            cron_run.run_cron("t", now=self.slot + 41), cron_run.EXIT_OK
        )


class AStaleTimerIsSaidOnce(AStaleTimerIsRefused):
    """Every night the timer fires into the refusal; saying so every night is
    how the line stops being read."""

    def test_the_second_refusal_is_quiet(self):
        self.add("t", zone="UTC", brief="something else entirely")
        cron_run.run_cron("t", now=self.slot + 5)
        cron_run.run_cron("t", now=self.slot + 86400 + 5)
        rows = [
            r for r in store.runs("t", 5) if r.get("reason") == "timer_stale"
        ]
        self.assertEqual([bool(r.get("alert")) for r in rows], [False, True])


class ALongAbsenceIsCountedAndLabelledRight(ExecutorCase):
    """The latest missed fire is the one caught up, and the count is the count."""

    def absent(self, schedule):
        store.save("t", schedule, "x", by="user", now=NOW, zone="UTC")
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "r",
                "result": "ok",
                "for": NOW + 60,
            },
            NOW + 61,
        )
        return cron_run.due_now(store.load("t"), NOW + 3 * 86400 + 30)

    def test_an_interval(self):
        at, catchup, dropped = self.absent("every 1m")
        self.assertEqual(at, NOW + 3 * 86400)
        self.assertTrue(catchup)
        self.assertEqual(dropped, 3 * 1440 - 2)

    def test_a_cron_expression(self):
        at, catchup, dropped = self.absent("* * * * *")
        self.assertEqual(at, NOW + 3 * 86400)
        self.assertTrue(catchup)
        self.assertEqual(dropped, 3 * 1440 - 2)

    def test_a_short_absence_is_unchanged(self):
        """The control: three nightly fires missed, the last caught up."""
        at, catchup, dropped = self.absent("20 9 * * *")
        self.assertEqual(at, NOW + 3 * 86400)
        self.assertEqual(dropped, 2)


class TheCatchUpNoteSaysWhichDay(unittest.TestCase):
    """ "a catch-up for 09:00; it is now 09:05"."""

    def test_another_day_is_named(self):
        said = cron_run.catchup_note(NOW, NOW + 3 * 86400 + 300, "UTC")
        self.assertIn("26 Aug", said)

    def test_the_same_day_is_just_the_time(self):
        said = cron_run.catchup_note(NOW, NOW + 600, "UTC")
        self.assertNotIn("Aug", said)


class ASkipThatRanNothingOwesTheSlot(AStaleTimerIsRefused):
    def test_the_in_app_clock_still_runs_the_slot_after_a_stale_refusal(self):
        from yvsai.core.cron import schedule as sched

        self.add("t", zone="UTC", brief="something else entirely")
        cron_run.run_cron("t", now=self.slot + 5)
        at, _c, _d = cron_run.due_now(
            store.load("t"), self.slot + sched.MAX_JITTER + 5
        )
        self.assertEqual(at, self.slot)

    def test_an_old_not_yet_armed_row_still_does_not_consume_the_slot(self):
        """The arming delay is gone, but `runs.jsonl` files written while it
        stood still hold `not_yet_armed` rows."""
        store.save("o", "1m", "x", by="user", now=NOW, zone="UTC")
        store.record(
            "o", {"event": "skipped", "reason": "not_yet_armed"}, NOW + 120
        )
        at, _c, _d = cron_run.due_now(store.load("o"), NOW + 150)
        self.assertEqual(at, NOW + 60)

    def test_the_stale_alert_is_said_once_per_version_whatever_ran_between(
        self,
    ):
        self.add("t", zone="UTC", brief="something else entirely")
        cron_run.run_cron("t", now=self.slot + 5)
        store.record(
            "t",
            {
                "event": "concluded",
                "run": "x",
                "result": "ok",
                "for": self.slot,
            },
            self.slot + 300,
        )
        cron_run.run_cron("t", now=self.slot + 86400 + 5)
        rows = [
            r for r in store.runs("t", 10) if r.get("reason") == "timer_stale"
        ]
        self.assertEqual([bool(r.get("alert")) for r in rows], [False, True])


class AHandRunSaysWhoAskedForIt(ExecutorCase):
    def test_the_marker_carries_the_session_and_the_run_carries_it_on(self):
        from unittest import mock

        got = {}
        self.add("t")
        old = paths.current_session()
        paths.set_current_session("asker-uuid")
        self.addCleanup(paths.set_current_session, old)
        store.arm_once("t")
        with mock.patch.object(
            cron_run,
            "_fire",
            lambda task, now, due, **kw: got.update(kw) or cron_run.EXIT_OK,
        ):
            cron_run.run_cron("t", now=NOW)
        self.assertEqual(got.get("asked_by"), "asker-uuid")
