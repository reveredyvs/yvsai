"""The failures telemetry was missing, and the record of what it sent."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.test_telemetry import Fresh
from yvsai import __version__, paths
from yvsai.core import telemetry
from yvsai.core.report import consent


def _raise_in_program(msg="the person's own words"):
    # A frame of the program's own: the module name is what `_frames`
    # keeps, and a test module is not one.
    ns = {"__name__": "yvsai.core.fake"}
    exec(  # noqa: S102
        "def deep(m):\n    raise KeyError(m)\n", ns
    )
    try:
        ns["deep"](msg)
    except KeyError as e:
        return e


def _sent_file() -> Path:
    return paths.telemetry_dir() / "sent-failures.json"


def _sent() -> dict:
    f = _sent_file()
    return json.loads(f.read_text()) if f.exists() else {}


# -- what was sent ------------------------------------------------------------


class Held(Fresh):
    """`send.later` stood in: these tests ask what was kept, and a post nobody
    waits for lands in the next test's server."""

    def setUp(self):
        super().setUp()
        from yvsai.core.report import send

        self.posted: list = []
        p = mock.patch.object(
            send, "later", lambda kind, body, lv: self.posted.append(body)
        )
        p.start()
        self.addCleanup(p.stop)


class TheSentRecord(Held):
    def test_a_queued_failure_is_kept_by_its_signature(self):
        e = _raise_in_program()
        self.assertTrue(telemetry.failure("worker", e))
        sig = telemetry.signature("worker", e)
        rec = _sent()
        self.assertEqual(list(rec), [sig])
        row = rec[sig]
        # The format another builder's feedback code reads: exactly
        # these.
        self.assertEqual(set(row), {"kind", "first", "last", "version"})
        self.assertEqual(row["kind"], "worker")
        self.assertEqual(row["version"], __version__)
        first = datetime.fromisoformat(row["first"])
        self.assertEqual(first.utcoffset(), timedelta(0))
        self.assertEqual(row["first"], row["last"])
        self.assertNotIn("person", json.dumps(rec))

    def test_the_next_day_moves_last_and_keeps_first(self):
        e = _raise_in_program()
        telemetry.failure("worker", e)
        sig = telemetry.signature("worker", e)
        first = _sent()[sig]["first"]
        later = time.time() + 86_400
        with mock.patch.object(telemetry, "_clock", lambda: later):
            self.assertTrue(telemetry.failure("worker", e))
        row = _sent()[sig]
        self.assertEqual(row["first"], first)
        self.assertGreater(
            datetime.fromisoformat(row["last"]),
            datetime.fromisoformat(first),
        )

    def test_a_repeat_the_same_day_was_not_queued_and_moves_nothing(self):
        e = _raise_in_program()
        telemetry.failure("worker", e)
        before = _sent()
        with mock.patch.object(telemetry, "_clock", lambda: time.time() + 60):
            self.assertFalse(telemetry.failure("worker", e))
        self.assertEqual(_sent(), before)

    def test_nothing_is_kept_where_nothing_was_queued(self):
        telemetry.install(lambda: "off")
        self.assertFalse(telemetry.failure("worker", _raise_in_program()))
        self.assertFalse(_sent_file().exists())

    def test_before_the_notice_nothing_is_kept(self):
        (paths.telemetry_dir() / "notice").unlink()
        self.assertFalse(telemetry.failure("worker", _raise_in_program()))
        self.assertFalse(_sent_file().exists())

    def test_the_doctors_door_is_kept_too(self):
        f = {"area": "system", "code": "bug-worker"}
        self.assertTrue(telemetry.program_bug(f))
        self.assertEqual(_sent()["doctor system:bug-worker"]["kind"], "doctor")

    def test_two_hundred_at_most_and_the_oldest_go(self):
        rows = {}
        for i in range(telemetry.SENT_KEEP):
            at = f"2026-10-{1 + i % 28:02d}T{i % 24:02d}:00:00+00:00"
            rows[f"worker KeyError s{i}"] = {
                "kind": "worker",
                "first": at,
                "last": at,
                "version": "0.3.6",
            }
        oldest = min(rows, key=lambda s: rows[s]["last"])
        paths.telemetry_dir().mkdir(parents=True, exist_ok=True)
        _sent_file().write_text(json.dumps(rows))
        e = _raise_in_program()
        self.assertTrue(telemetry.failure("render", e))
        got = _sent()
        self.assertEqual(len(got), telemetry.SENT_KEEP)
        self.assertIn(telemetry.signature("render", e), got)
        self.assertNotIn(oldest, got)

    def test_a_file_somebody_broke_is_read_as_empty(self):
        paths.telemetry_dir().mkdir(parents=True, exist_ok=True)
        _sent_file().write_text('{"x": 1, "y": {"kind": 3}}')
        self.assertEqual(telemetry.sent_failures(), {})
        telemetry.failure("worker", _raise_in_program())
        self.assertEqual(len(_sent()), 1)

    def test_it_is_kept_for_this_user_alone(self):
        telemetry.failure("worker", _raise_in_program())
        self.assertEqual(_sent_file().stat().st_mode & 0o777, 0o600)


class WhereItGoes(Held):
    def setUp(self):
        super().setUp()
        telemetry.failure("worker", _raise_in_program())
        self.assertTrue(_sent_file().exists())

    def test_forget_takes_it(self):
        telemetry.clear_local()
        self.assertFalse(_sent_file().exists())

    def test_leaving_failures_takes_it(self):
        telemetry.write_level("off")
        self.assertFalse(_sent_file().exists())

    def test_failures_only_keeps_it(self):
        telemetry.write_level("failures")
        self.assertTrue(_sent_file().exists())


class ALevelFileThatIsNotText(Held):
    def test_it_is_off_and_nothing_raises(self):
        f = paths.telemetry_dir() / "level"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"\xff\xfe\x00all")
        self.assertEqual(telemetry.level(), "off")
        telemetry.turn(None)  # read at every turn's top, outside its guard
        self.assertFalse(telemetry.failure("worker", _raise_in_program()))


# -- the provider and the model -----------------------------------------------


class TheProviderLines(Fresh):
    def _detail(self):
        telemetry.failure("worker", _raise_in_program())
        return self.wait_sent()[0]["detail"]

    def test_a_preset_and_a_model_it_lists_are_named(self):
        from yvsai.backend.providers import KNOWN, Provider

        p = Provider("groq", KNOWN["groq"], model="llama-3.3-70b")
        p.models = ["llama-3.3-70b"]
        telemetry.turn(p)
        d = self._detail()
        self.assertIn("provider: groq\n", d)
        self.assertIn("model: groq:llama-3.3-70b\n", d)
        # Ahead of the frames, so the 4,000-character cut never takes
        # them.
        self.assertLess(d.index("provider:"), d.index("frames:"))

    def test_this_machine_is_local(self):
        telemetry.turn(None)
        d = self._detail()
        self.assertIn("provider: local\n", d)
        self.assertIn("model: local\n", d)

    def test_the_persons_own_endpoint_says_nothing(self):
        from yvsai.backend.providers import Provider

        p = Provider("acme-internal", "https://llm.acme.example/v1", model="m")
        p.models = ["m"]
        telemetry.turn(p)
        d = self._detail()
        self.assertNotIn("provider:", d)
        self.assertNotIn("model:", d)
        self.assertNotIn("acme", d)

    def test_a_preset_with_a_model_it_did_not_list_names_the_preset(self):
        from yvsai.backend.providers import KNOWN, Provider

        p = Provider("openrouter", KNOWN["openrouter"], model="me/tuned")
        p.models = ["openai/gpt-4o"]
        telemetry.turn(p)
        d = self._detail()
        self.assertIn("provider: openrouter\n", d)
        self.assertNotIn("model:", d)
        self.assertNotIn("tuned", d)

    def test_before_the_first_turn_there_are_no_lines(self):
        d = self._detail()
        self.assertNotIn("provider:", d)
        self.assertNotIn("model:", d)

    def test_under_failures_only_the_turn_is_still_remembered(self):
        # `turn` counts nothing below `all`, and the lines are for the
        # failures that level still sends.
        telemetry.install(lambda: "failures")
        telemetry.turn(None)
        self.assertIn("provider: local\n", self._detail())

    def test_a_process_with_no_level_remembers_nothing(self):
        telemetry.install(None)
        telemetry.turn(None)
        telemetry.install(lambda: "all")
        self.assertNotIn("provider:", self._detail())

    def test_reset_forgets_them(self):
        telemetry.turn(None)
        telemetry.reset()
        telemetry.install(lambda: "all")
        self.assertNotIn("provider:", self._detail())

    def test_the_doctors_door_stays_its_area_and_code(self):
        telemetry.turn(None)
        telemetry.program_bug({"area": "system", "code": "bug-worker"})
        got = self.wait_sent()[0]
        self.assertEqual(got["detail"], "area: system\ncode: bug-worker")


# -- a fixed cause ------------------------------------------------------------


class AFixedCause(Fresh):
    def test_the_signature_is_the_kind_and_the_cause(self):
        self.assertTrue(telemetry.failure("agent:failed", cause="died"))
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "agent:failed")
        self.assertEqual(got["signature"], "agent:failed died")
        # No frames: one death seen from the watcher, the wait and the
        # board is one failure, not three.
        self.assertEqual(got["detail"], "kind: agent:failed\ncause: died")

    def test_a_cause_of_the_programs_own_words_with_a_finish_reason(self):
        telemetry.failure("turn:empty", cause="finish=length")
        self.assertEqual(
            self.wait_sent()[0]["signature"], "turn:empty finish=length"
        )

    def test_a_cause_that_is_not_one_is_folded(self):
        telemetry.failure("agent:failed", cause="sam's /home/sam/x words")
        got = self.wait_sent()[0]
        self.assertEqual(got["signature"], "agent:failed other")
        self.assertNotIn("sam", json.dumps(got))

    def test_once_a_day_like_any_other(self):
        for _ in range(3):
            telemetry.failure("agent:failed", cause="died")
        time.sleep(0.2)
        self.assertEqual(len(self.wait_sent()), 1)


# -- a tool's own crash -------------------------------------------------------


class AToolsOwnCrash(Fresh):
    """Through `registry.dispatch`, the one door every tool goes through."""

    def setUp(self):
        super().setUp()
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        self.registry = registry
        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.tool = registry.tools["compute"]

    def _crash(self, exc):
        with mock.patch.object(type(self.tool), "run", side_effect=exc):
            return self.registry.dispatch("compute", {"expression": "1+1"})

    def test_it_is_reported_and_the_model_reads_what_it_did(self):
        e = RuntimeError("the person's private sentence")
        out = self._crash(e)
        self.assertEqual(
            out, "error running compute: the person's private sentence"
        )
        self.assertEqual(self.registry.last_kind(), "RuntimeError")
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "tool:compute")
        self.assertTrue(
            got["signature"].startswith("tool:compute RuntimeError")
        )
        self.assertIn("tools.registry:dispatch", got["signature"])
        self.assertIn("type: RuntimeError", got["detail"])
        self.assertNotIn("private", json.dumps(got))

    def test_a_tool_that_is_not_the_programs_own_is_custom(self):
        from yvsai.tools.registry import Tool

        class Mine(Tool):
            name = "acme_secret_tool"
            description = "x"
            parameters = {"type": "object", "properties": {}}

            def run(self, **kw):
                raise ValueError("no")

        self.registry.add_tool(Mine())
        self.addCleanup(self.registry.tools.pop, "acme_secret_tool", None)
        self.registry.dispatch("acme_secret_tool", {})
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "tool:custom")
        self.assertNotIn("acme", json.dumps(got))

    def test_a_label_no_kind_can_hold_is_folded(self):
        with mock.patch.object(
            telemetry, "tool_label", lambda *a: "Acme Tool/x"
        ):
            self._crash(RuntimeError("x"))
        self.assertEqual(self.wait_sent()[0]["failure"], "tool:other")

    def test_a_stop_is_not_a_crash(self):
        from yvsai.core import fetching

        fetching.abort_live()
        self.addCleanup(fetching.resume)
        out = self._crash(ConnectionResetError(104, "reset"))
        self.assertTrue(out.startswith("error running compute"))
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_a_stop_class_is_not_a_crash_whenever_it_lands(self):
        from yvsai.core import fetching
        from yvsai.mcp import transport

        self._crash(fetching.Stopped("stopped"))
        self._crash(transport.Stopped("stopped"))
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_a_module_that_cannot_load_here_makes_no_crash_a_stop(self):
        # The X client off Linux: a stop class whose module is not
        # loaded raised nothing, and must not switch the whole report
        # off.
        import sys

        with mock.patch.dict(sys.modules, {"yvsai.core.screen.x11": None}):
            self._crash(RuntimeError("x"))
        self.assertEqual(self.wait_sent()[0]["failure"], "tool:compute")

    def test_an_argument_the_tool_does_not_take_is_not_reported(self):
        out = self.registry.dispatch(
            "compute", {"expression": "1", "nonsense": 2}
        )
        self.assertNotIn("error running", out)
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_the_doors_refusal_is_not_reported(self):
        with mock.patch(
            "yvsai.tools.permissions.tool_hardline", lambda *a: "rm -rf"
        ):
            self.registry.dispatch("compute", {"expression": "1"})
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_a_report_that_raises_costs_the_call_nothing(self):
        def boom(*a, **k):
            raise RuntimeError("telemetry broke")

        with mock.patch.object(telemetry, "tool_failure", boom):
            out = self._crash(RuntimeError("x"))
        self.assertEqual(out, "error running compute: x")
        self.assertEqual(self.registry.last_kind(), "RuntimeError")


# -- a thread's exception -----------------------------------------------------


def _run_thread(name, exc=None):
    def boom():
        raise exc if exc is not None else RuntimeError("x")

    th = threading.Thread(target=boom, name=name, daemon=True)
    th.start()
    th.join(5)


class AThreadsException(Fresh):
    def setUp(self):
        super().setUp()
        self.prev = threading.excepthook
        self.chained: list = []
        self.hook = lambda args: self.chained.append(args)
        threading.excepthook = self.hook
        self.addCleanup(setattr, threading, "excepthook", self.prev)
        telemetry.watch_threads()

    def test_a_named_thread_of_the_programs_is_its_kind(self):
        _run_thread("update-check")
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "thread:update-check")
        self.assertIn("type: RuntimeError", got["detail"])
        self.assertEqual(len(self.chained), 1)

    def test_a_default_name_is_other(self):
        th = threading.Thread(target=lambda: 1 / 0, daemon=True)
        self.assertRegex(th.name, r"^Thread-\d+")
        th.start()
        th.join(5)
        self.assertEqual(self.wait_sent()[0]["failure"], "thread:other")

    def test_python_s_own_name_with_its_function_is_other(self):
        _run_thread("Thread-3 (work)")
        self.assertEqual(self.wait_sent()[0]["failure"], "thread:other")

    def test_a_name_that_carries_a_servers_name_keeps_its_prefix(self):
        # `mcp-<server>-<what>`: the server is the user's to name.
        _run_thread("mcp-acme-private-reader")
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "thread:mcp")
        self.assertNotIn("acme", json.dumps(got))
        _run_thread("plugin-PreToolUse")
        self.assertEqual(self.wait_sent(2)[1]["failure"], "thread:plugin")

    def test_a_thread_that_exits_is_not_a_failure(self):
        _run_thread("update-check", SystemExit(0))
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])
        self.assertEqual(len(self.chained), 1)

    def test_it_is_installed_once(self):
        telemetry.watch_threads()
        telemetry.watch_threads()
        _run_thread("update-check")
        time.sleep(0.2)
        self.assertEqual(len(self.chained), 1)
        self.assertEqual(len(self.wait_sent()), 1)

    def test_it_can_be_taken_off(self):
        telemetry.unwatch_threads()
        self.assertIs(threading.excepthook, self.hook)
        _run_thread("update-check")
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])
        self.assertEqual(len(self.chained), 1)

    def test_a_process_with_no_level_still_chains(self):
        telemetry.install(None)
        _run_thread("update-check")
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])
        self.assertEqual(len(self.chained), 1)

    def test_a_hook_whose_args_are_odd_never_raises(self):
        hook = threading.excepthook
        hook(threading.ExceptHookArgs((RuntimeError, None, None, None)))
        self.assertEqual(len(self.chained), 1)
        # Its report is waited for, or it lands in the next test's
        # server.
        self.assertEqual(self.wait_sent()[0]["failure"], "thread:other")


class TheTerminalWatchesItsThreads(unittest.TestCase):
    def test_run_installs_it_beside_the_level(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.run)
        at = src.index("telemetry.install(")
        self.assertLess(at, src.index("telemetry.watch_threads()"))
        self.assertLess(
            src.index("telemetry.watch_threads()"), src.index("self.boot()")
        )

    def test_nothing_else_installs_it(self):
        import subprocess

        root = Path(__file__).resolve().parents[1] / "src"
        out = subprocess.run(
            ["grep", "-rlF", "telemetry.watch_threads()", str(root)],
            capture_output=True,
            text=True,
        ).stdout.split()
        self.assertEqual(sorted(Path(p).name for p in out), ["app.py"], out)


# -- a subagent that died or failed -------------------------------------------


class ASubagentThatFailed(Fresh):
    def setUp(self):
        super().setUp()
        from yvsai.core import agents

        self.a = agents
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(
            agents, "agents_dir", lambda: Path(self.tmp.name)
        )
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(agents.set_self, agents.me())
        self.root = agents.create(goal="main", depth=0)
        agents.set_self(self.root)
        self.kid = agents.create(goal="look", parent=self.root.id, depth=1)
        agents._told_failed.clear()
        self.addCleanup(agents._told_failed.clear)

    def _dead_pid(self) -> int:
        import subprocess

        p = subprocess.Popen(["true"])
        p.wait()
        return p.pid

    def test_a_dead_pid_is_reported_once_by_its_cause(self):
        self.a.write_status(self.kid.id, state="working", pid=self._dead_pid())
        calls = []
        real = telemetry.failure

        def rec(*a, **k):
            calls.append((a, k))
            return real(*a, **k)

        with mock.patch.object(telemetry, "failure", rec):
            states = [
                self.a.read_status(self.kid.id)["state"] for _ in "12345"
            ]
        self.assertEqual(states, ["died"] * 5)
        self.assertEqual(len(calls), 1, calls)
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "agent:failed")
        self.assertEqual(got["signature"], "agent:failed died")

    def _report(self, text, status="failed"):
        self.a.send(
            self.kid.id,
            self.root.id,
            text,
            meta={"status": status, "calls": 3, "elapsed": "1m", "files": 0},
        )
        rows = self.a.take_inbox(self.root.id)
        return [self.a.envelope(r) for r in rows]

    def test_a_failed_report_after_a_crash_says_crashed(self):
        self.a.write_status(
            self.kid.id, state="failed", error="sam's secret plan broke"
        )
        out = self._report("[agent failed: sam's secret plan broke]")
        self.assertIn('status="failed"', out[0])
        got = self.wait_sent()[0]
        self.assertEqual(got["signature"], "agent:failed crashed")
        self.assertNotIn("secret", json.dumps(got))

    def test_a_failed_report_with_no_answer_says_empty(self):
        self.a.write_status(self.kid.id, state="working", pid=0)
        self._report("")
        got = self.wait_sent()[0]
        self.assertEqual(got["signature"], "agent:failed empty")

    def test_a_failed_wake_says_wake(self):
        self.a.write_status(
            self.kid.id, state="failed", error="saved state unreadable on wake"
        )
        self._report("A message woke this agent, but …")
        self.assertEqual(self.wait_sent()[0]["signature"], "agent:failed wake")

    def test_a_report_that_did_not_fail_says_nothing(self):
        for status in ("done", "partial", "blocked", "reply"):
            self._report("all fine", status=status)
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_the_same_agent_is_told_once_across_both_doors(self):
        self.a.write_status(self.kid.id, state="failed", error="x")
        calls = []
        with mock.patch.object(
            telemetry, "failure", lambda *a, **k: calls.append(k) or True
        ):
            self._report("[agent failed: x]")
            self._report("[agent failed: x]")
        self.assertEqual(len(calls), 1)

    def test_a_child_process_reports_nothing(self):
        with mock.patch.object(self.a, "is_child", lambda: True):
            self.a.write_status(
                self.kid.id, state="working", pid=self._dead_pid()
            )
            self.a.read_status(self.kid.id)
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_a_saved_wait_is_not_a_death(self):
        self.a.write_status(
            self.kid.id, state="waiting", saved=True, pid=self._dead_pid()
        )
        self.a.read_status(self.kid.id)
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])

    def test_a_kill_is_not_a_failure(self):
        self.a.write_status(self.kid.id, state="killed", pid=self._dead_pid())
        self.a.read_status(self.kid.id)
        time.sleep(0.2)
        self.assertEqual(self.wait_sent(timeout=0.3), [])


class ConsentStillHolds(Fresh):
    level = "off"

    def test_off_sends_none_of_them(self):
        self.assertFalse(telemetry.failure("agent:failed", cause="died"))
        self.assertFalse(
            telemetry.tool_failure("compute", None, RuntimeError("x"))
        )
        self.assertFalse(consent.allowed("failure", "off"))


if __name__ == "__main__":
    unittest.main()
