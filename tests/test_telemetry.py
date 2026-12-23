"""Telemetry: the daily usage counts and the failure reports."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from yvsai import paths
from yvsai.core import params, telemetry
from yvsai.core.report import consent, send


class _Endpoint(BaseHTTPRequestHandler):
    seen: list = []
    reply: dict = {"ok": True}
    status = 200

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append(body)
        data = json.dumps(type(self).reply).encode()
        self.send_response(type(self).status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


_SRV = None


def _server_url() -> str:
    global _SRV
    if _SRV is None:
        _SRV = HTTPServer(("127.0.0.1", 0), _Endpoint)
        threading.Thread(target=_SRV.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{_SRV.server_port}/ingest"


class Fresh(unittest.TestCase):
    """A home whose telemetry folder is empty, the module forgotten, and
    sending pointed at the test server."""

    level = "all"
    shown = True

    def setUp(self):
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        for k in ("YVSAI_TELEMETRY", "DO_NOT_TRACK", "YVSAI_NO_REPORTS"):
            os.environ.pop(k, None)
        e = mock.patch.object(send, "ENDPOINT", _server_url())
        e.start()
        self.addCleanup(e.stop)
        shutil.rmtree(paths.telemetry_dir(), ignore_errors=True)
        _Endpoint.seen.clear()
        _Endpoint.reply = {"ok": True}
        _Endpoint.status = 200
        telemetry.reset()
        self.addCleanup(telemetry.reset)
        if self.shown:
            consent.mark_shown()
        if self.level is not None:
            telemetry.install(lambda: self.level)

    def day_file(self, day=None):
        return paths.telemetry_dir() / f"usage-{day or telemetry.today()}.json"

    def read_day(self, day=None):
        telemetry.flush()
        f = self.day_file(day)
        return json.loads(f.read_text()) if f.exists() else {}

    def wait_sent(self, n=1, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end and len(_Endpoint.seen) < n:
            time.sleep(0.02)
        return _Endpoint.seen


class TheSetting(unittest.TestCase):
    def test_all_by_default_and_three_values(self):
        p = params.ALL["telemetry"]
        self.assertEqual(p.default, "all")
        self.assertEqual(tuple(p.choices), ("all", "failures", "off"))

    def test_it_is_never_sent_to_a_model(self):
        # An underscore key never rides a request body.
        self.assertTrue(params.ALL["telemetry"].json_key.startswith("_"))

    def test_its_help_says_what_is_sent_and_what_never_is(self):
        h = params.ALL["telemetry"].help
        for word in ("all", "failures", "off", "Never a prompt", "path"):
            self.assertIn(word, h)
        self.assertNotIn("the message with", h)
        self.assertIn("never its message", h)

    def test_it_sits_on_the_behaviour_tab_and_is_not_a_safety_row(self):
        from yvsai.commands import config

        p = params.ALL["telemetry"]
        self.assertEqual(config.set_tab(p), "behaviour")
        self.assertNotIn("telemetry", config.SAFETY)


class TheCounters(Fresh):
    def test_a_command_counts_ok_and_failed_with_its_kind(self):
        telemetry.bump("commands", "/model", outcome="ok")
        telemetry.bump("commands", "/model", outcome="ok")
        telemetry.bump("commands", "/model", outcome="fail", kind="ValueError")
        got = self.read_day()["commands"]["/model"]
        self.assertEqual(got["ok"], 2)
        self.assertEqual(got["fail"], 1)
        self.assertEqual(got["kinds"], {"ValueError": 1})

    def test_a_denial_and_a_stop_are_not_failures(self):
        telemetry.bump("tools", "bash", outcome="denied")
        telemetry.bump("tools", "bash", outcome="stopped")
        got = self.read_day()["tools"]["bash"]
        self.assertEqual((got.get("denied"), got.get("stopped")), (1, 1))
        self.assertNotIn("fail", got)

    def test_a_plain_group_counts(self):
        telemetry.bump("providers", "openai")
        telemetry.bump("providers", "openai", 2)
        self.assertEqual(self.read_day()["providers"], {"openai": 3})

    def test_two_flushes_add_and_never_double(self):
        telemetry.bump("tools", "read_file", outcome="ok")
        telemetry.flush()
        telemetry.bump("tools", "read_file", outcome="ok")
        telemetry.flush()
        telemetry.flush()
        self.assertEqual(self.read_day()["tools"]["read_file"]["ok"], 2)

    def test_another_terminals_counts_are_merged_not_overwritten(self):
        f = self.day_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"tools": {"bash": {"ok": 5}}}))
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day()["tools"]["bash"]["ok"], 6)

    def test_a_bump_lands_in_its_own_days_file(self):
        with mock.patch.object(telemetry, "_clock", lambda: 86_400 * 3):
            day = telemetry.today()
            telemetry.bump("providers", "groq")
        telemetry.flush()
        self.assertEqual(self.read_day(day)["providers"], {"groq": 1})

    def test_a_hostile_name_is_never_stored(self):
        for bad in (
            "/home/sam/secret/plan.md",
            "~/notes.txt",
            "../../etc/passwd",
            "tell me about the merger",
            "a\nb",
            "x" * 200,
            "",
            "C:\\Users\\me",
        ):
            telemetry.bump("tools", bad, outcome="ok")
            telemetry.bump("models", bad)
        raw = self.day_file().read_text() if self.read_day() else ""
        for bad in ("home/sam", "notes.txt", "passwd", "merger", "Users"):
            self.assertNotIn(bad, raw)
        self.assertIn("other", self.read_day()["tools"])

    def test_a_hostile_failure_kind_is_folded(self):
        telemetry.bump(
            "tools", "bash", outcome="fail", kind="/home/sam/x: denied"
        )
        kinds = self.read_day()["tools"]["bash"]["kinds"]
        self.assertEqual(kinds, {"other": 1})

    def test_the_names_a_group_may_hold_are_bounded(self):
        for i in range(telemetry.MAX_NAMES + 20):
            telemetry.bump("providers", f"p{i}")
        got = self.read_day()["providers"]
        self.assertLessEqual(len(got), telemetry.MAX_NAMES + 1)
        self.assertEqual(sum(got.values()), telemetry.MAX_NAMES + 20)

    def test_a_snapshot_replaces_and_never_adds(self):
        telemetry.record_snapshot({"skills": {"brainstorming": 1}})
        telemetry.record_snapshot({"skills": {"custom": 2}})
        self.assertEqual(self.read_day()["skills"], {"custom": 2})

    def test_flush_is_by_time_not_by_thread(self):
        # No timer thread: an idle session sits at zero CPU.
        before = {t.name for t in threading.enumerate()}
        telemetry.bump("tools", "bash", outcome="ok")
        after = {t.name for t in threading.enumerate()}
        self.assertEqual(after - before, set())


class NothingIsCountedWithoutLeave(Fresh):
    def test_off_counts_nothing(self):
        telemetry.install(lambda: "off")
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day(), {})

    def test_failures_only_counts_nothing(self):
        telemetry.install(lambda: "failures")
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day(), {})

    def test_a_process_with_no_level_counts_nothing(self):
        # A child, a -p run and a scheduled run never install a level.
        telemetry.install(None)
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day(), {})

    def test_do_not_track_counts_nothing(self):
        with mock.patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            telemetry.install(lambda: "all")
            telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day(), {})


class BeforeTheNotice(Fresh):
    shown = False

    def test_nothing_is_counted_or_sent_before_the_notice(self):
        telemetry.bump("tools", "bash", outcome="ok")
        self.assertEqual(self.read_day(), {})
        self.assertFalse(telemetry.failure("worker", ValueError("x")))
        old = paths.telemetry_dir() / "usage-2000-01-01.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("{}")
        telemetry.batch("all")
        time.sleep(0.2)
        self.assertEqual(_Endpoint.seen, [])
        self.assertTrue(old.exists(), "nothing touched before the notice")


def _days_ago(n: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - n * 86_400))


class TheBatch(Fresh):
    def put(self, day, counts):
        f = paths.telemetry_dir() / f"usage-{day}.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(counts))
        return f

    def test_finished_days_go_and_today_stays(self):
        a = self.put(_days_ago(2), {"providers": {"openai": 1}})
        b = self.put(_days_ago(1), {"providers": {"groq": 2}})
        today = self.put(telemetry.today(), {"providers": {"xai": 3}})
        got = telemetry.batch("all")
        days = sorted(x["day"] for x in _Endpoint.seen)
        self.assertEqual(days, [_days_ago(2), _days_ago(1)])
        self.assertEqual(sorted(got["sent"]), days)
        self.assertFalse(a.exists() or b.exists(), "deleted once ok")
        self.assertTrue(today.exists())
        body = [x for x in _Endpoint.seen if x["day"] == _days_ago(1)][0]
        self.assertEqual(body["kind"], "usage")
        self.assertEqual(body["counts"], {"providers": {"groq": 2}})

    def test_a_refusal_or_no_answer_keeps_the_day(self):
        f = self.put(_days_ago(1), {"providers": {"openai": 1}})
        _Endpoint.status, _Endpoint.reply = 429, {"error": "rate"}
        got = telemetry.batch("all")
        self.assertTrue(f.exists())
        self.assertEqual(got["kept"], [_days_ago(1)])
        telemetry.reset_stamp()
        with mock.patch.object(send, "ENDPOINT", "http://127.0.0.1:9/x"):
            telemetry.batch("all")
        self.assertTrue(f.exists())

    def test_a_day_the_server_would_refuse_for_age_is_dropped(self):
        f = self.put(_days_ago(40), {"providers": {"openai": 1}})
        got = telemetry.batch("all")
        self.assertFalse(f.exists())
        self.assertEqual(_Endpoint.seen, [])
        self.assertEqual(got["dropped"], [_days_ago(40)])

    def test_once_a_day(self):
        self.put(_days_ago(1), {"providers": {"openai": 1}})
        telemetry.batch("all")
        self.put(_days_ago(2), {"providers": {"openai": 1}})
        telemetry.batch("all")
        self.assertEqual(len(_Endpoint.seen), 1)

    def test_off_and_failures_send_no_usage_and_keep_none(self):
        for level in ("off", "failures"):
            with self.subTest(level=level):
                telemetry.reset_stamp()
                _Endpoint.seen.clear()
                f = self.put(_days_ago(1), {"providers": {"openai": 1}})
                telemetry.batch(level)
                self.assertEqual(_Endpoint.seen, [])
                self.assertFalse(f.exists())

    def test_the_snapshot_is_taken_when_the_batch_is_due(self):
        telemetry.batch("all", snapshot=lambda: {"mcp": {"context7": 1}})
        self.assertEqual(self.read_day()["mcp"], {"context7": 1})
        telemetry.batch("all", snapshot=lambda: {"mcp": {"custom": 9}})
        self.assertEqual(self.read_day()["mcp"], {"context7": 1})

    def test_a_day_flushed_late_is_not_sent_again(self):
        import copy

        day = _days_ago(3)
        D = time.mktime(time.strptime(day + " 12:00", "%Y-%m-%d %H:%M"))
        now = [D]
        c = mock.patch.object(telemetry, "_clock", lambda: now[0])
        c.start()
        self.addCleanup(c.stop)
        for _ in range(100):
            telemetry.bump("tools", "read_file", outcome="ok")
        now[0] = D + 11 * 3600 + 59 * 60 + 40
        telemetry.bump("tools", "read_file", outcome="ok")  # flushes
        now[0] += 10
        telemetry.bump("tools", "read_file", outcome="ok")
        held = copy.deepcopy(telemetry._mem)  # terminal A's memory
        telemetry._mem.clear()
        now[0] = D + 21 * 3600  # terminal B, the next morning
        telemetry.batch("all")
        first = [x for x in _Endpoint.seen if x["day"] == day]
        self.assertEqual(first[0]["counts"]["tools"]["read_file"]["ok"], 101)
        telemetry._mem.update(held)
        telemetry.flush()  # terminal A exits
        self.assertFalse(self.day_file(day).exists())
        now[0] = D + 45 * 3600
        telemetry.batch("all")
        self.assertEqual(
            len([x for x in _Endpoint.seen if x["day"] == day]), 1
        )

    def test_a_day_already_sent_is_never_sent_again(self):
        d = _days_ago(1)
        self.put(d, {"providers": {"openai": 3}})
        telemetry.batch("all")
        f = self.put(d, {"providers": {"openai": 1}})  # a race, or an old file
        stamp = paths.telemetry_dir() / "batch.json"
        s = json.loads(stamp.read_text())
        s.pop("day")
        stamp.write_text(json.dumps(s))
        got = telemetry.batch("all")
        self.assertEqual(len(_Endpoint.seen), 1)
        self.assertFalse(f.exists())
        self.assertEqual(got["sent"], [])

    def test_an_empty_or_unreadable_day_is_never_posted(self):
        e = self.put(_days_ago(1), {})
        z = self.put(_days_ago(2), {"providers": {}})
        u = paths.telemetry_dir() / f"usage-{_days_ago(3)}.json"
        u.write_text("not json")
        telemetry.batch("all")
        self.assertEqual(_Endpoint.seen, [])
        self.assertFalse(e.exists() or z.exists() or u.exists())

    def test_the_stamp_is_read_and_written_under_the_file_lock(self):
        import contextlib

        inside = []
        writes = []
        real_write = telemetry._write_json

        @contextlib.contextmanager
        def lock(*a, **k):
            inside.append(True)
            try:
                yield True
            finally:
                inside.pop()

        def write(f, data):
            writes.append((f.name, bool(inside)))
            real_write(f, data)

        self.put(_days_ago(1), {"providers": {"openai": 1}})
        with (
            mock.patch.object(telemetry, "_file_lock", lock),
            mock.patch.object(telemetry, "_write_json", write),
        ):
            telemetry.batch("all")
        stamps = [w for w in writes if w[0] == "batch.json"]
        self.assertTrue(stamps)
        self.assertTrue(all(held for _n, held in stamps), stamps)

    def test_a_day_too_large_is_fitted_under_the_cap(self):
        big = {
            "tools": {
                f"t{i}": {"ok": 1, "kinds": {f"K{j}": 1 for j in range(6)}}
                for i in range(200)
            }
        }
        self.put(_days_ago(1), big)
        telemetry.batch("all")
        self.assertEqual(len(_Endpoint.seen), 1)
        raw = json.dumps(
            _Endpoint.seen[0], ensure_ascii=False, separators=(",", ":")
        ).encode()
        self.assertLessEqual(len(raw), send.CAPS["usage"])


class NeverBlocksATurn(Fresh):
    """The lock is tried for `LOCK_WAIT` and given up on; what a flush could
    not write stays in memory for the next one."""

    def hold(self):
        import fcntl

        d = paths.telemetry_dir()
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(d / "usage.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def quick(self, fn, within=0.3):
        """Whether `fn` returned within `within` seconds."""
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        t.join(within)
        return not t.is_alive()

    def test_a_flush_that_meets_the_lock_keeps_its_counts(self):
        telemetry.bump("tools", "bash", outcome="ok")  # the first flush
        fd = self.hold()
        try:
            telemetry.bump("tools", "bash", outcome="ok")
            self.assertTrue(self.quick(telemetry.flush), "the flush waited")
            on_disk = json.loads(self.day_file().read_text())
            self.assertEqual(on_disk["tools"]["bash"]["ok"], 1)
        finally:
            os.close(fd)
        telemetry.flush()
        on_disk = json.loads(self.day_file().read_text())
        self.assertEqual(on_disk["tools"]["bash"]["ok"], 2)

    def test_the_wait_is_short(self):
        self.assertLessEqual(telemetry.LOCK_WAIT, 0.05)

    def test_a_failure_that_meets_the_lock_is_not_sent_and_not_held(self):
        fd = self.hold()
        try:
            self.assertTrue(
                self.quick(lambda: telemetry.failure("boom", KeyError("x"))),
                "the failure waited",
            )
        finally:
            os.close(fd)
        time.sleep(0.2)
        self.assertEqual(_Endpoint.seen, [])

    def test_the_failure_record_never_holds_the_process_lock(self):
        import contextlib

        free = []

        def other_thread(got):
            # Taken and given back on the one thread: an RLock is
            # its owner's to release.
            if telemetry._lock.acquire(timeout=0.2):
                telemetry._lock.release()
                got.append(True)
            else:
                got.append(False)

        @contextlib.contextmanager
        def lock(*a, **k):
            got = []
            t = threading.Thread(target=other_thread, args=(got,))
            t.start()
            t.join()
            free.append(got == [True])
            yield True

        with mock.patch.object(telemetry, "_file_lock", lock):
            telemetry._first_today("sig one")
        self.assertEqual(free, [True])


def _program_frames(n, msg="boom"):
    """Raise from frames that are the program's own: a function whose module is
    named under `yvsai`, `n` calls deep."""
    g = {"__name__": "yvsai.core.fake"}
    exec(
        "def deep(n, msg):\n"
        "    if n == 0:\n"
        "        raise KeyError(msg)\n"
        "    deep(n - 1, msg)\n",
        g,
    )
    g["deep"](n, msg)


class TheSignature(unittest.TestCase):
    def _raise(self, msg):
        def inner():
            raise ValueError(msg)

        try:
            inner()
        except ValueError as e:
            return e

    def test_stable_across_messages_and_free_of_line_numbers(self):
        a = telemetry.signature("worker", self._raise("one /home/a/x"))
        b = telemetry.signature("worker", self._raise("two, other words"))
        self.assertEqual(a, b)
        self.assertNotRegex(a, r":\d+")
        self.assertIn("ValueError", a)
        self.assertTrue(a.startswith("worker"))
        self.assertLessEqual(len(a), 300)

    def test_only_the_programs_own_frames(self):
        from yvsai.tools.registry import registry

        try:
            json.loads("{")  # a frame of the standard library
        except ValueError as e:
            sig = telemetry.signature("worker", e)
        self.assertNotIn("json", sig.split(" ", 2)[-1])
        try:
            registry.dispatch_view.__func__(None, None, None)
        except Exception as e:  # noqa: BLE001
            sig = telemetry.signature("worker", e)
        self.assertIn("tools.registry:dispatch_view", sig)
        self.assertNotIn("yvsai.", sig)

    def test_the_last_six_frames(self):
        try:
            _program_frames(10)
        except KeyError as e:
            sig = telemetry.signature("worker", e)
        self.assertEqual(sig.count("core.fake:deep"), 6)


class TheFailures(Fresh):
    def _err(self, msg="boom"):
        try:
            _program_frames(1, msg)
        except KeyError as e:
            return e

    def test_a_worker_exception_sends_its_type_and_frames_and_no_words(self):
        hostile = (
            "summarise the merger memo for the board, "
            "secret-plan.md, C:\\Users\\jane\\notes.txt, "
            "jane.doe@example.org"
        )
        e = self._err(hostile)
        self.assertTrue(telemetry.failure("worker", e))
        got = self.wait_sent()[0]
        self.assertEqual(got["kind"], "failure")
        self.assertEqual(got["failure"], "worker")
        self.assertEqual(got["signature"], telemetry.signature("worker", e))
        d = json.dumps(got)
        for word in (
            "merger",
            "board",
            "secret-plan",
            "jane",
            "notes",
            "Users",
            "example.org",
        ):
            self.assertNotIn(word, d)
        self.assertIn("type: KeyError", got["detail"])
        self.assertIn("core.fake:deep", got["detail"])
        self.assertIn("core.fake:deep", got["signature"])
        self.assertLessEqual(len(got["detail"]), telemetry.DETAIL_MAX)

    def test_a_message_asked_for_is_scrubbed_of_every_file_name(self):
        home = str(Path.home())
        s = telemetry.scrub(
            f"cannot open {home}/work/secret.py, secret-plan.md, "
            "C:\\Users\\jane\\notes.txt or a\\b\\c.log for "
            "me@example.org on yvsai 0.3.6"
        )
        for word in ("secret", "jane", "notes", "c.log", "example.org", home):
            self.assertNotIn(word, s)
        self.assertIn("0.3.6", s, "a version is not a file name")
        e = self._err("cannot read secret-plan.md")
        telemetry.failure("worker", e, message=True)
        d = self.wait_sent()[0]["detail"]
        self.assertIn("message:", d)
        self.assertNotIn("secret-plan", d)

    def test_an_oserror_says_its_errno_and_never_its_file(self):
        try:
            open("/nonexistent/private-plan.txt")  # noqa: SIM115
        except OSError as e:
            telemetry.failure("boot", e)
        d = self.wait_sent()[0]["detail"]
        self.assertIn("errno: ENOENT 2", d)
        self.assertNotIn("private-plan", d)

    def test_an_errno_goes_by_its_name_and_never_its_words(self):
        telemetry.failure("boot", PermissionError(13, "sam's private words"))
        telemetry.failure("worker", OSError(99999, "more of them"))
        details = [x["detail"] for x in self.wait_sent(2)]
        self.assertTrue(any("errno: EACCES 13" in d for d in details), details)
        self.assertTrue(any("errno: E? 99999" in d for d in details), details)
        for d in details:
            self.assertNotIn("private", d)
            self.assertNotIn("more of them", d)
            self.assertNotIn("No such file", d)

    def test_without_its_message_only_its_type_and_frames(self):
        e = self._err("the plugin's own words")
        telemetry.failure("mcp:start", e, message=False)
        d = self.wait_sent()[0]["detail"]
        self.assertIn("KeyError", d)
        self.assertNotIn("own words", d)

    def test_the_same_signature_goes_once_a_day(self):
        for _ in range(5):
            telemetry.failure("worker", self._err("again"))
        time.sleep(0.3)
        self.assertEqual(len(self.wait_sent()), 1)
        telemetry.failure("render", self._err("again"))
        self.assertEqual(len(self.wait_sent(2)), 2)

    def test_tomorrow_it_goes_again(self):
        telemetry.failure("worker", self._err())
        self.wait_sent()
        later = time.time() + 86_400
        with mock.patch.object(telemetry, "_clock", lambda: later):
            telemetry.failure("worker", self._err())
        self.assertEqual(len(self.wait_sent(2)), 2)

    def test_no_more_than_the_servers_daily_cap_is_tried(self):
        for i in range(telemetry.FAILURES_A_DAY + 5):
            telemetry.failure(f"k{i}", self._err())
        time.sleep(0.5)
        self.assertEqual(len(self.wait_sent(telemetry.FAILURES_A_DAY)), 50)

    def test_an_unsafe_kind_is_folded(self):
        telemetry.failure("Worker /home/x", self._err())
        self.assertEqual(self.wait_sent()[0]["failure"], "other")

    def test_off_sends_nothing_and_failures_sends(self):
        telemetry.install(lambda: "off")
        self.assertFalse(telemetry.failure("worker", self._err()))
        telemetry.install(lambda: "failures")
        self.assertTrue(telemetry.failure("worker", self._err()))
        self.assertEqual(len(self.wait_sent()), 1)

    def test_a_process_with_no_level_sends_nothing(self):
        telemetry.install(None)
        self.assertFalse(telemetry.failure("worker", self._err()))

    def test_failure_with_no_exception_takes_the_callers_frames(self):
        self.assertTrue(telemetry.failure("embedder:crashloop"))
        sig = self.wait_sent()[0]["signature"]
        self.assertTrue(sig.startswith("embedder:crashloop"))
        self.assertNotIn("core.telemetry:failure", sig)


class TheDoctorsDoor(Fresh):
    def test_a_finding_is_a_doctor_failure(self):
        from types import SimpleNamespace

        home = str(Path.home())
        f = SimpleNamespace(
            area="server",
            code="health-timeout",
            text=f"llama-server at {home}/bin did not answer",
            detail="",
        )
        self.assertTrue(telemetry.program_bug(f))
        got = self.wait_sent()[0]
        self.assertEqual(got["failure"], "doctor")
        self.assertEqual(got["signature"], "doctor server:health-timeout")
        self.assertNotIn(home, got["detail"])

    def test_only_its_area_and_code_go(self):
        f = {
            "area": "system",
            "code": "bug-worker",
            "text": "acme-merger-bot could not start for sam",
            "detail": "ValueError: summarise the merger memo secret-plan.md",
        }
        self.assertTrue(telemetry.program_bug(f))
        got = self.wait_sent()[0]
        self.assertEqual(got["detail"], "area: system\ncode: bug-worker")
        for word in ("merger", "secret-plan", "ValueError", "sam"):
            self.assertNotIn(word, json.dumps(got))

    def test_a_dict_finding_and_one_with_no_code(self):
        self.assertTrue(
            telemetry.program_bug({"area": "mcp", "text": "x stopped"})
        )
        got = self.wait_sent()[0]
        self.assertEqual(got["signature"], "doctor mcp:unspecified")


class TheStatus(Fresh):
    def test_it_says_what_is_held(self):
        telemetry.bump("tools", "bash", outcome="ok")
        telemetry.bump("commands", "/model", outcome="ok")
        s = telemetry.status()
        self.assertEqual(s["level"], "all")
        self.assertTrue(s["shown"])
        self.assertRegex(s["id"], r"^[0-9a-f]{8}$")
        self.assertEqual(s["today"]["tools"], 1)
        self.assertEqual(s["today"]["commands"], 1)
        self.assertEqual(s["failures_today"], 0)

    def test_clearing_forgets_the_local_counts(self):
        telemetry.bump("tools", "bash", outcome="ok")
        telemetry.flush()
        telemetry.clear_local()
        self.assertEqual(self.read_day(), {})
        self.assertEqual(list(paths.telemetry_dir().glob("usage-*")), [])


if __name__ == "__main__":
    unittest.main()
