"""Feedback: the report, what is kept of it, and the replies."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tests import SLACK
from yvsai import paths  # noqa: E402
from yvsai.core import feedback  # noqa: E402
from yvsai.core.report import send  # noqa: E402

KEY = "sk-proj-abcdefghijklmnopqrstuvwx1234"
SECRET = "a" * 64


def _pick(answers: list, body: dict):
    """The queued answer for this request."""
    if not answers:
        return {}
    if body.get("kind") in ("reply", "thread"):
        want = str(body.get("ticket"))
        for i, a in enumerate(answers):
            got = a[1] if isinstance(a, tuple) else a
            if isinstance(got, dict) and str(got.get("ticket")) == want:
                return answers.pop(i)
        for i, a in enumerate(answers):
            got = a[1] if isinstance(a, tuple) else a
            if isinstance(got, dict) and "ticket" not in got:
                return answers.pop(i)
    return answers.pop(0)


class _Endpoint(BaseHTTPRequestHandler):
    seen: list = []
    answers: list = []
    legacy = False

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append(body)
        if type(self).legacy and body.get("kind") in ("thread", "say"):
            got = (400, {"error": "kind"})
        else:
            got = _pick(type(self).answers, body)
        status, reply = got if isinstance(got, tuple) else (200, got)
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class _Case(unittest.TestCase):
    """A local endpoint, reports switched on for this test alone, an empty
    telemetry folder and a trace file of our own."""

    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Endpoint)
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/ingest"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        import shutil
        import tempfile

        p = mock.patch.object(send, "ENDPOINT", self.url)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {}, clear=False)
        e.start()
        self.addCleanup(e.stop)
        os.environ.pop("YVSAI_NO_REPORTS", None)
        d = paths.telemetry_dir()
        if d.exists():
            shutil.rmtree(d)
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        _Endpoint.seen.clear()
        _Endpoint.answers.clear()
        _Endpoint.legacy = False
        feedback._LAST.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.trace = Path(tmp.name) / "trace.jsonl"
        t = mock.patch.object(paths, "session_trace_file", lambda: self.trace)
        t.start()
        self.addCleanup(t.stop)
        # No doctor unless a test brings one.
        import yvsai.core as core

        missing = object()
        self.real_doctor = sys.modules.get("yvsai.core.doctor", missing)
        attr = getattr(core, "doctor", missing)

        def restore():
            for where, was in ((None, self.real_doctor), (core, attr)):
                if where is None:
                    if was is missing:
                        sys.modules.pop("yvsai.core.doctor", None)
                    else:
                        sys.modules["yvsai.core.doctor"] = was
                elif was is missing:
                    core.__dict__.pop("doctor", None)
                else:
                    core.doctor = was

        self.addCleanup(restore)
        self.missing = missing
        sys.modules["yvsai.core.doctor"] = None  # an import of it raises
        core.__dict__.pop("doctor", None)

    def rows(self, *recs):
        with self.trace.open("a") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")

    def doctor(self, text="all well"):
        import yvsai.core as core

        mod = types.ModuleType("yvsai.core.doctor")
        mod.report = lambda findings=None, verbose=False, quick=True: text
        sys.modules["yvsai.core.doctor"] = mod
        core.doctor = mod
        return mod


class TheReportsParts(_Case):
    def test_the_body_is_the_persons_words_alone(self):
        r = feedback.compose("the band shears at 60 columns", source="person")
        self.assertEqual(r.body, "the band shears at 60 columns")
        self.assertEqual(r.source, "person")
        for part in ("about", "settings", "doctor", "trace"):
            self.assertIn(part, r.attachments)
        for v in r.attachments.values():
            self.assertIsInstance(v, str)

    def test_a_key_in_the_persons_words_is_taken_out_and_nothing_else(self):
        home = str(Path.home())
        said = f"my key {KEY} broke it, see {home}/notes"
        r = feedback.compose(said, source="person")
        self.assertNotIn("abcdefghijklmnop", r.body)
        # Their own words otherwise stand: they wrote them and see
        # them.
        self.assertIn(f"{home}/notes", r.body)

    def test_the_models_words_are_redacted_whole(self):
        home = str(Path.home())
        said = f"crash in {home}/proj/x.py, mail me@example.org {KEY}"
        r = feedback.compose(said, source="model")
        self.assertNotIn(home, r.body)
        self.assertNotIn("me@example.org", r.body)
        self.assertNotIn("abcdefghijklmnop", r.body)
        self.assertIn("~/proj/x.py", r.body)

    def test_an_empty_report_is_refused(self):
        with self.assertRaises(ValueError):
            feedback.compose("   ", source="person")

    def test_a_report_past_its_size_is_refused_not_cut(self):
        with self.assertRaises(ValueError) as e:
            feedback.compose("x" * (feedback.BODY_MAX + 1), source="person")
        self.assertIn(f"{feedback.BODY_MAX:,}", str(e.exception))

    def test_about_says_version_os_and_architecture(self):
        import platform

        from yvsai import __version__

        about = feedback.compose("x", source="person").attachments["about"]
        self.assertIn(__version__, about)
        self.assertIn(platform.system().lower(), about)
        self.assertIn(platform.machine(), about)

    def test_settings_name_what_changed_and_a_value_only_from_a_list(self):
        from yvsai.core import params

        app = types.SimpleNamespace(
            settings={
                "permission_mode": "manual",
                "advisor_model": "someprovider:secret-model",
                "temperature": params.ALL["temperature"].default,
            }
        )
        got = feedback.compose("x", source="person", app=app)
        s = got.attachments["settings"]
        self.assertIn("permission_mode = manual", s)
        self.assertIn("advisor_model", s)
        self.assertNotIn("secret-model", s)
        self.assertNotIn("temperature", s, "a default is not a change")

    def test_the_doctor_is_asked_quickly_and_its_report_redacted(self):
        home = str(Path.home())
        asked = []
        mod = self.doctor(f"✗ llama-server not found under {home}/bin")
        mod.report = lambda findings=None, verbose=False, quick=True: (
            asked.append(quick) or f"✗ not found under {home}/bin"
        )
        d = feedback.compose("x", source="person").attachments["doctor"]
        self.assertEqual(asked, [True])
        self.assertIn("~/bin", d)
        self.assertNotIn(home, d)

    def test_no_doctor_says_the_check_is_not_available(self):
        d = feedback.compose("x", source="person").attachments["doctor"]
        self.assertIn("not available", d)

    def test_the_real_doctor_is_attached_redacted(self):
        import importlib

        import yvsai.core as core

        real = self.real_doctor
        if real is self.missing:
            sys.modules.pop("yvsai.core.doctor", None)
            real = importlib.import_module("yvsai.core.doctor")
        sys.modules["yvsai.core.doctor"] = real
        core.doctor = real
        d = feedback.compose("x", source="person").attachments["doctor"]
        self.assertIn("yvsai doctor", d)
        self.assertNotIn(str(Path.home()), d)

    def test_a_doctor_that_raises_costs_nothing(self):
        mod = self.doctor()

        def boom(**kw):
            raise RuntimeError("no")

        mod.report = boom
        d = feedback.compose("x", source="person").attachments["doctor"]
        self.assertIn("RuntimeError", d)


class TheContext(_Case):
    """What a report carries beside the words: the provider and model by
    telemetry's allowlist, the session's short id, and the failures this
    install sent in the last week."""

    def _about(self, app=None, **env):
        with mock.patch.dict(os.environ, env):
            return feedback.compose("x", source="person", app=app).attachments[
                "about"
            ]

    def _remote(self, **kw):
        from yvsai.backend.providers import KNOWN

        base = {
            "name": "openai",
            "base_url": KNOWN["openai"],
            "model": "gpt-4o",
            "models": ["gpt-4o"],
        }
        return types.SimpleNamespace(**{**base, **kw})

    def test_a_preset_says_its_name_and_a_public_model(self):
        about = self._about(types.SimpleNamespace(remote=self._remote()))
        self.assertIn("provider openai", about)
        self.assertIn("model openai:gpt-4o", about)

    def test_a_provider_the_person_added_is_custom(self):
        remote = self._remote(
            name="mine", base_url="https://my.host.example/v1", model="ours-7b"
        )
        about = self._about(types.SimpleNamespace(remote=remote))
        self.assertIn("provider custom", about)
        self.assertIn("model custom", about)
        self.assertNotIn("ours-7b", about)
        self.assertNotIn("my.host", about)

    def test_the_local_server_is_local(self):
        about = self._about(types.SimpleNamespace(remote=None))
        self.assertIn("provider local", about)
        self.assertIn("model local", about)

    def test_with_no_app_nothing_is_said_of_a_provider(self):
        # `provider_labels(None)` is the local server, which a report
        # composed with nobody's session in hand would claim falsely.
        self.assertNotIn("provider", self._about(None))
        self.assertNotIn(
            "provider", self._about(types.SimpleNamespace(settings={}))
        )

    def test_a_label_that_raises_costs_the_report_nothing(self):
        from yvsai.core import telemetry

        with mock.patch.object(
            telemetry, "provider_labels", side_effect=RuntimeError("no")
        ):
            about = self._about(types.SimpleNamespace(remote=self._remote()))
        self.assertNotIn("provider", about)
        self.assertIn("yvsai", about)

    def test_the_session_is_named_by_its_first_eight(self):
        sid = "0123456789abcdef0123456789abcdef"
        about = self._about(YVSAI_SESSION=sid)
        self.assertIn("session 01234567", about)
        self.assertNotIn(sid, about)
        for bad in ("../../etc", "zzzzzzzzzzzz", "0123\x1b]0;x\x07abcd"):
            with self.subTest(sid=bad):
                self.assertNotIn("session", self._about(YVSAI_SESSION=bad))

    def _sent(self, data):
        f = paths.telemetry_dir() / "sent-failures.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(data if isinstance(data, str) else json.dumps(data))

    def _ago(self, days):
        from datetime import datetime, timedelta, timezone

        t = datetime.now(timezone.utc) - timedelta(days=days)
        return t.isoformat(timespec="seconds")

    def test_failures_of_the_last_week_ride_along_and_are_on_the_card(self):
        sig = "tool:custom OSError yvsai.tools.builtin:run"
        self._sent(
            {
                sig: {
                    "kind": "tool:custom",
                    "first": self._ago(3),
                    "last": self._ago(1),
                    "version": "0.3.7",
                },
                "turn:empty finish=length": {
                    "kind": "turn:empty",
                    "first": self._ago(30),
                    "last": self._ago(10),
                    "version": "0.3.6",
                },
            }
        )
        r = feedback.compose("x", source="person")
        got = r.attachments["failures"]
        self.assertIn(sig, got)
        self.assertIn("0.3.7", got)
        self.assertNotIn("turn:empty", got, "older than a week")
        self.assertIn(got, r.text())
        self.assertIn("failures", r.text())

    def test_no_file_a_broken_one_or_nothing_recent_leaves_it_out(self):
        self.assertNotIn(
            "failures", feedback.compose("x", source="person").attachments
        )
        for junk in (
            "{not json",
            "[1, 2]",
            "\xff",
            json.dumps({"s": {"kind": "k", "last": self._ago(20)}}),
        ):
            with self.subTest(junk=junk):
                self._sent(junk)
                att = feedback.compose("x", source="person").attachments
                self.assertNotIn("failures", att)

    def test_an_entry_not_in_its_shape_is_dropped(self):
        now = self._ago(0)
        self._sent(
            {
                "good one": {
                    "kind": "worker",
                    "last": now,
                    "version": "0.3.7",
                },
                "no kind": {"last": now, "version": "0.3.7"},
                "bad kind": {"kind": "Thread-1", "last": now},
                "no date": {"kind": "worker"},
                "bad date": {"kind": "worker", "last": "yesterday"},
                "x" * 301: {"kind": "worker", "last": now},
                "esc \x1b]52;c;ZXZp\x07 sig": {"kind": "worker", "last": now},
                "naive date": {"kind": "worker", "last": "2999-01-01T00:00"},
            }
        )
        got = feedback.compose("x", source="person").attachments["failures"]
        self.assertIn("good one", got)
        for gone in ("no kind", "bad kind", "no date", "bad date", "x" * 301):
            self.assertNotIn(gone, got)
        self.assertNotIn("\x1b", got)
        self.assertNotIn("\x07", got)

    def test_a_z_stamp_and_a_naive_one_are_both_read(self):
        from datetime import datetime, timedelta, timezone

        z = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        naive = (datetime.now() - timedelta(days=2)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        self._sent(
            {
                "with z": {"kind": "worker", "last": z, "version": "0.3.7"},
                "naive": {"kind": "worker", "last": naive, "version": "0.3.7"},
            }
        )
        got = feedback.compose("x", source="person").attachments["failures"]
        self.assertIn("with z", got)
        self.assertIn("naive", got)

    def test_it_is_capped_newest_first(self):
        self._sent(
            {
                f"sig {i:03d} " + "y" * 250: {
                    "kind": "worker",
                    "last": self._ago(i / 100),
                    "version": "0.3.7",
                }
                for i in range(200)
            }
        )
        got = feedback.compose("x", source="person").attachments["failures"]
        self.assertLessEqual(len(got), feedback.FAILURES_CHARS)
        self.assertTrue(got.splitlines()[0].count("sig 000"))


class TheTrace(_Case):
    def test_kinds_tools_outcomes_and_error_kinds_stay(self):
        self.rows(
            {"t": 1, "kind": "tool_run", "tool": "bash", "gated": True},
            {"t": 2, "kind": "tool_result", "tool": "bash", "ok": False},
            {
                "t": 3,
                "kind": "turn_error",
                "where": "tool_round",
                "exc": "HTTPError: 400 Bad Request",
            },
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        for word in ("tool_run", "bash", "tool_result", "turn_error"):
            self.assertIn(word, tr)
        self.assertIn('"ok":false', tr)
        self.assertIn('"error":"HTTPError"', tr)

    def test_arguments_and_results_go_through_the_strong_redaction(self):
        home = str(Path.home())
        user = __import__("getpass").getuser()
        host = socket.gethostname()
        self.rows(
            {
                "t": 1,
                "kind": "tool_run",
                "tool": "read_file",
                "args": {"path": f"{home}/work/plan.md"},
            },
            {
                "t": 2,
                "kind": "tool_result",
                "tool": "bash",
                "result": f"jane@example.org {KEY} on {host} 10.1.2.3",
            },
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertIn("~/work/plan.md", tr)
        self.assertNotIn(home, tr)
        self.assertNotIn("jane@example.org", tr)
        self.assertNotIn("abcdefghijklmnop", tr)
        self.assertNotIn("10.1.2.3", tr)
        if len(host) >= 3:
            self.assertNotIn(host, tr.replace("<host>", ""))
        if len(user) >= 3:
            self.assertNotIn(user, tr.replace("<user>", ""))

    def test_a_security_finding_keeps_its_rule_severity_and_source(self):
        self.rows(
            {
                "t": 1,
                "kind": "security_finding",
                "id": "S3",
                "severity": "high",
                "file": "scene/fonts.css",
                "line": 12,
                "source": "secret",
                "rule": "base64",
            },
            {
                "t": 2,
                "kind": "security_finding",
                "severity": "catastrophic",
                "source": "my-own-words",
                "rule": "acme-private-rule",
            },
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        first, second = (
            json.loads(ln)
            for ln in tr.splitlines()
            if '"security_finding"' in ln
        )
        self.assertEqual(
            {k: first.get(k) for k in ("severity", "source", "rule")},
            {"severity": "high", "source": "secret", "rule": "base64"},
        )
        for gone in ("scene/fonts.css", "fonts", "S3"):
            self.assertNotIn(gone, tr)
        self.assertNotIn("line", first)
        for k in ("severity", "source", "rule"):
            self.assertNotIn(k, second)
        for gone in ("catastrophic", "my-own-words", "acme-private-rule"):
            self.assertNotIn(gone, tr)

    def test_the_vocabularies_are_the_reviews_own(self):
        from yvsai.core.security import findings

        self.assertEqual(
            feedback._WORDS["severity"], frozenset(findings.SEVERITIES)
        )
        self.assertEqual(feedback._WORDS["source"], findings.SOURCES)
        self.assertEqual(feedback._WORDS["rule"], findings.RULES)

    def test_a_string_that_is_not_on_the_list_is_dropped(self):
        # A typed line and a phone message are the user's words, and
        # the trace is not where those leave from.
        self.rows(
            {"t": 1, "kind": "submit", "text": "my private plans"},
            {"t": 2, "kind": "tg_recv", "body": "call me at noon"},
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertIn("submit", tr)
        self.assertNotIn("private plans", tr)
        self.assertNotIn("call me", tr)

    def test_escapes_and_controls_are_gone_from_what_the_card_draws(self):
        self.rows(
            {
                "t": 1,
                "kind": "tool_result",
                "tool": "bash",
                "result": "a\x1b]0;owned\x07b\x01c",
            }
        )
        r = feedback.compose("hi\x1b[31m there", source="person")
        self.assertNotIn("\x1b", r.text())
        self.assertNotIn("\x01", r.text())

    def test_the_tail_is_capped_and_keeps_the_newest(self):
        self.rows(
            *(
                {"t": i, "kind": "tool_result", "tool": "bash", "n": i}
                for i in range(5000)
            )
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertLessEqual(len(tr), feedback.TRACE_CHARS)
        self.assertIn('"n":4999', tr)
        self.assertNotRegex(tr, r'"n":0[,}]')

    def test_without_the_trace_drops_it_and_nothing_else(self):
        self.rows({"t": 1, "kind": "tool_run", "tool": "bash"})
        r = feedback.compose("x", source="person")
        bare = r.without_trace()
        self.assertNotIn("trace", bare.attachments)
        self.assertEqual(bare.body, r.body)
        for k in ("about", "settings", "doctor"):
            self.assertEqual(bare.attachments[k], r.attachments[k])
        no = feedback.compose("x", source="person", include_trace=False)
        self.assertNotIn("trace", no.attachments)

    def test_no_trace_file_is_said(self):
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertTrue(tr)

    def test_a_number_is_kept_only_under_a_key_on_the_list(self):
        # `tg_owner` traces the phone's chat id as a bare number; a
        # number is somebody's identifier as easily as it is a count.
        self.rows(
            {"t": 1, "kind": "tg_owner", "chat": 424242424, "user": 99887766},
            {"t": 2, "kind": "tool_result", "tool": "bash", "elapsed": 1.5},
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertIn("tg_owner", tr)
        self.assertNotIn("424242424", tr)
        self.assertNotIn("99887766", tr)
        self.assertIn('"elapsed":1.5', tr)

    def test_the_error_word_is_redacted_and_cleaned(self):
        home = str(Path.home())
        self.rows(
            {
                "t": 1,
                "kind": "turn_error",
                "exc": f"{home}/x.py\x9b2J\x1b]0;t\x07: boom",
            }
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertNotIn(home, tr)
        self.assertNotIn("\x9b", tr)
        self.assertNotIn("\x1b", tr)

    def test_a_home_outside_ascii_is_redacted_and_reads_as_written(self):
        home = "/home/josé"
        self.rows(
            {
                "t": 1,
                "kind": "tool_run",
                "tool": "read_file",
                "args": {"path": f"{home}/notes/plan.md"},
            }
        )
        with mock.patch.object(Path, "home", lambda: Path(home)):
            r = feedback.compose("x", source="person")
        tr = r.attachments["trace"]
        self.assertNotIn("jos", tr)
        self.assertNotIn("\\u00e9", tr)
        self.assertIn("~/notes/plan.md", tr)

    def test_a_call_name_no_tool_holds_is_said_as_custom(self):
        # The name of a call is the model's text: a page can have it
        # call a "tool" named with somebody's words.
        self.rows(
            {"t": 1, "kind": "tool_run", "tool": "read_file"},
            {"t": 2, "kind": "tool_run", "tool": "my_secret_project_x"},
        )
        tr = feedback.compose("x", source="person").attachments["trace"]
        self.assertIn('"tool":"read_file"', tr)
        self.assertNotIn("my_secret_project_x", tr)
        self.assertIn('"tool":"custom"', tr)

    def test_a_registered_tool_of_the_app_is_kept(self):
        self.rows({"t": 1, "kind": "tool_run", "tool": "mcp__notes__find"})
        reg = types.SimpleNamespace(
            tools={"mcp__notes__find": None}, parked={}
        )
        app = types.SimpleNamespace(registry=reg, settings={})
        tr = feedback.compose("x", source="person", app=app).attachments[
            "trace"
        ]
        self.assertIn("mcp__notes__find", tr)


class TheCardIsWhatGoes(_Case):
    def test_the_card_holds_every_byte_that_is_posted(self):
        self.doctor("✓ all six checks passed")
        self.rows({"t": 1, "kind": "tool_run", "tool": "bash"})
        _Endpoint.answers.append({"ticket": 7, "secret": SECRET})
        r = feedback.compose("the fold never opens", source="person")
        got = feedback.submit(r)
        self.assertEqual(got.number, 7)
        sent = _Endpoint.seen[-1]
        self.assertEqual(sent["kind"], "feedback")
        self.assertEqual(sent["source"], "person")
        self.assertEqual(sent["body"], r.body)
        self.assertEqual(sent["attachments"], r.attachments)
        card = r.text()
        self.assertIn(sent["body"], card)
        for v in sent["attachments"].values():
            self.assertIn(v, card)
        # What the door adds is on the card too: the install id leaves.
        for k in ("install", "version", "os", "arch"):
            self.assertIn(str(sent[k]), card)
        extra = set(sent) - {
            "kind",
            "source",
            "body",
            "attachments",
            "install",
            "version",
            "os",
            "arch",
        }
        self.assertEqual(extra, set())

    def test_the_whole_fits_the_feedback_cap(self):
        self.doctor("y " * 100_000)
        self.rows(
            *(
                {"t": i, "kind": "tool_result", "tool": "bash", "n": i}
                for i in range(20_000)
            )
        )
        r = feedback.compose("é" * feedback.BODY_MAX, source="person")
        size = len(
            json.dumps(
                {**r.wire(), **send._who("feedback")},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        )
        self.assertLessEqual(size, send.CAPS["feedback"])


class TheTickets(_Case):
    def _file(self):
        return paths.telemetry_dir() / "tickets.json"

    def test_a_ticket_is_kept_private_with_its_first_line(self):
        _Endpoint.answers.append({"ticket": 12, "secret": SECRET})
        got = feedback.submit(
            feedback.compose("first line\nmore", source="person")
        )
        self.assertEqual((got.number, got.duplicate), (12, False))
        f = self._file()
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        row = json.loads(f.read_text())["tickets"][0]
        self.assertEqual(
            (row["ticket"], row["secret"], row["first"]),
            (12, SECRET, "first line"),
        )
        self.assertTrue(row["sent"])
        self.assertEqual(feedback.said(got), "sent as ticket #12")

    def test_a_duplicate_replaces_the_secret_and_says_already_sent(self):
        _Endpoint.answers.append({"ticket": 12, "secret": SECRET})
        feedback.submit(feedback.compose("same words", source="person"))
        new = "b" * 64
        _Endpoint.answers.append(
            {"ticket": 12, "secret": new, "duplicate": True}
        )
        got = feedback.submit(
            feedback.compose("same  words ", source="person")
        )
        self.assertTrue(got.duplicate)
        rows = json.loads(self._file().read_text())["tickets"]
        self.assertEqual([r["ticket"] for r in rows], [12])
        self.assertEqual(rows[0]["secret"], new)
        self.assertEqual(feedback.said(got), "already sent as ticket #12")

    def test_a_duplicate_this_file_did_not_have_is_added(self):
        _Endpoint.answers.append(
            {"ticket": 3, "secret": SECRET, "duplicate": True}
        )
        feedback.submit(feedback.compose("lost answer", source="person"))
        rows = json.loads(self._file().read_text())["tickets"]
        self.assertEqual([r["ticket"] for r in rows], [3])

    def test_the_same_words_twice_from_here_are_known_before_sending(self):
        _Endpoint.answers.append({"ticket": 5, "secret": SECRET})
        r = feedback.compose("again", source="person")
        self.assertIsNone(feedback.already_sent(r))
        feedback.submit(r)
        self.assertEqual(
            feedback.already_sent(
                feedback.compose(" again ", source="person")
            ),
            5,
        )

    def test_a_refusal_keeps_nothing_and_says_why_in_our_words(self):
        _Endpoint.answers.append((429, {"error": "rate", "x": "<b>hi</b>"}))
        got, why = feedback.send_report(feedback.compose("x", source="person"))
        self.assertIsNone(got)
        self.assertIn("50", why)
        self.assertNotIn("<b>", why)
        self.assertFalse(self._file().exists())

    def test_an_answer_without_a_real_secret_is_not_a_ticket(self):
        _Endpoint.answers.append({"ticket": 9, "secret": "short"})
        self.assertIsNone(
            feedback.submit(feedback.compose("x", source="person"))
        )
        _Endpoint.answers.append({"ticket": "9", "secret": SECRET})
        self.assertIsNone(
            feedback.submit(feedback.compose("y", source="person"))
        )
        self.assertFalse(self._file().exists())

    def test_no_answer_is_said(self):
        with mock.patch.object(send, "ENDPOINT", "http://127.0.0.1:9/x"):
            got, why = feedback.send_report(
                feedback.compose("x", source="person")
            )
        self.assertIsNone(got)
        self.assertIn("no answer", why)
        self.assertNotIn("nothing was filed", why)
        self.assertIn("may have been filed", why)
        self.assertIn("same ticket", why)

    def test_a_broken_tickets_file_reads_as_none_and_raises_nothing(self):
        f = self._file()
        f.parent.mkdir(parents=True, exist_ok=True)
        for junk in (b"\xff\xfe\x00not text", b"{not json", b"[1, 2]"):
            with self.subTest(junk=junk):
                f.write_bytes(junk)
                self.assertEqual(feedback.tickets(), [])
                self.assertEqual(feedback.replies(), [])
                self.assertFalse(feedback.due())

    def test_reading_the_tickets_makes_nothing_on_disk(self):
        # Asked at every start: an install that never sent feedback
        # must not gain a folder and a lock file for it.
        d = paths.telemetry_dir()
        if d.exists():
            for f in sorted(d.rglob("*"), reverse=True):
                f.unlink() if f.is_file() else f.rmdir()
            d.rmdir()
        self.assertEqual(feedback.tickets(), [])
        self.assertFalse(feedback.due())
        self.assertFalse(d.exists())

    def test_a_ticket_filed_and_not_kept_is_said_as_filed(self):
        _Endpoint.answers.append({"ticket": 14, "secret": SECRET})
        with mock.patch.object(
            feedback, "_save", side_effect=OSError("disk full")
        ):
            got, why = feedback.send_report(
                feedback.compose("x", source="person")
            )
        self.assertEqual((got.number, why), (14, ""))
        self.assertEqual(
            feedback.said(got),
            "filed as ticket #14, but it could not be kept on this machine",
        )

    def test_two_processes_keeping_tickets_lose_none(self):
        import subprocess

        script = (
            f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "from yvsai.core import feedback\n"
            "r = feedback.Report('person', 'x', {})\n"
            "base = int(sys.argv[1])\n"
            "for i in range(40):\n"
            "    feedback._keep(base + i, 'a' * 64, r)\n"
        )
        procs = [
            subprocess.Popen([sys.executable, "-c", script, str(base)])
            for base in (1000, 2000, 3000)
        ]
        for p in procs:
            self.assertEqual(p.wait(60), 0)
        kept = {t["ticket"] for t in feedback.tickets()}
        self.assertEqual(len(kept), 120)


def _thread(ticket, *msgs, status="open", fixed_in=None):
    """A thread answer as the server gives it: `msgs` are (id, from, body) and
    come back oldest first."""
    return {
        "ticket": ticket,
        "status": status,
        "fixed_in": fixed_in,
        "messages": [
            {"id": i, "from": who, "body": body, "at": f"2026-11-29T1{i}:00"}
            for i, who, body in msgs
        ],
    }


class TheReplies(_Case):
    """The older backend, the one deployed before threads: `thread` is answered
    `{"error": "kind"}` and the ticket is asked with `reply`."""

    def setUp(self):
        super().setUp()
        _Endpoint.legacy = True

    def _two(self):
        _Endpoint.answers += [
            {"ticket": 1, "secret": SECRET},
            {"ticket": 2, "secret": "c" * 64},
        ]
        feedback.submit(feedback.compose("one", source="person"))
        feedback.submit(feedback.compose("two", source="person"))
        _Endpoint.seen.clear()

    def test_replies_are_asked_with_the_secret_and_marked_new(self):
        self._two()
        _Endpoint.answers += [
            {
                "ticket": 1,
                "reply": "fixed in 0.3.7",
                "replied_at": "2026-11-29",
            },
            {"ticket": 2, "reply": None, "replied_at": None},
        ]
        got = feedback.replies()
        asked = sorted(
            (b["kind"], b["ticket"], b["secret"])
            for b in _Endpoint.seen
            if b["kind"] == "reply"
        )
        self.assertEqual(
            asked, [("reply", "1", SECRET), ("reply", "2", "c" * 64)]
        )
        self.assertIn("thread", {b["kind"] for b in _Endpoint.seen})
        one = next(t for t in got if t["ticket"] == 1)
        self.assertEqual(one["reply"], "fixed in 0.3.7")
        self.assertTrue(one["new"])
        self.assertNotIn("secret", one)
        self.assertEqual(feedback.unseen(), [1])
        feedback.mark_seen([1])
        self.assertEqual(feedback.unseen(), [])
        self.assertFalse(
            next(t for t in feedback.tickets() if t["ticket"] == 1)["new"]
        )

    def test_an_unreadable_ticket_is_not_asked_again(self):
        self._two()
        _Endpoint.answers += [
            {"error": "ticket"},
            {"ticket": 2, "reply": None, "replied_at": None},
        ]
        feedback.replies()
        _Endpoint.seen.clear()
        _Endpoint.answers.append(
            {"ticket": 2, "reply": None, "replied_at": None}
        )
        got = feedback.replies()
        self.assertEqual({b["ticket"] for b in _Endpoint.seen}, {"2"})
        self.assertTrue(next(t for t in got if t["ticket"] == 1)["unreadable"])

    def test_a_secret_replaced_while_its_reply_was_asked_is_not_marked(self):
        self._two()
        fresh = "f" * 64
        real = send.post

        def post(kind, body, level="off"):
            if kind in ("reply", "thread") and body["ticket"] == "1":
                feedback._keep(1, fresh, feedback.Report("person", "one", {}))
                return {"error": "ticket"}
            return real(kind, body, level)

        _Endpoint.answers.append({"ticket": 2, "reply": None})
        with mock.patch.object(send, "post", post):
            got = feedback.replies()
        one = next(t for t in got if t["ticket"] == 1)
        self.assertFalse(one["unreadable"])
        row = next(
            r
            for r in json.loads(
                (paths.telemetry_dir() / "tickets.json").read_text()
            )["tickets"]
            if r["ticket"] == 1
        )
        self.assertEqual(row["secret"], fresh)

    def test_no_network_stops_at_the_first_ticket(self):
        self._two()
        with mock.patch.object(send, "ENDPOINT", "http://127.0.0.1:9/x"):
            feedback.replies()
        self.assertEqual(_Endpoint.seen, [])

    def _three(self):
        for n in (1, 2, 3):
            feedback._keep(
                n, chr(96 + n) * 64, feedback.Report("person", f"r{n}", {})
            )

    def test_replies_are_asked_side_by_side(self):
        self._three()

        def post(kind, body, level="off"):
            time.sleep(0.4)
            n = int(body["ticket"])
            return _thread(n, (1, "us", f"ok {n}"))

        with mock.patch.object(send, "post", post):
            t0 = time.monotonic()
            got = feedback.replies()
            took = time.monotonic() - t0
        self.assertLess(took, 1.0, "three in a row would be 1.2 s")
        self.assertEqual(
            sorted(t["messages"][-1]["body"] for t in got),
            ["ok 1", "ok 2", "ok 3"],
        )
        self.assertFalse(any(t["silent"] for t in got))

    def test_one_deadline_for_all_and_the_late_ones_are_named(self):
        self._three()

        def post(kind, body, level="off"):
            quick = body["ticket"] == "1"
            time.sleep(0.05 if quick else 0.8)
            n = int(body["ticket"])
            return _thread(n, (1, "us", "quick" if quick else "late"))

        f = paths.telemetry_dir() / "tickets.json"
        with mock.patch.object(send, "post", post):
            t0 = time.monotonic()
            got = feedback.replies(deadline=0.3)
            took = time.monotonic() - t0
            self.assertLess(took, 0.7 * SLACK)
            self.assertEqual(
                sorted(t["ticket"] for t in got if t["silent"]), [2, 3]
            )
            one = next(t for t in got if t["ticket"] == 1)
            self.assertEqual(one["messages"][-1]["body"], "quick")
            before = f.read_text()
            time.sleep(0.9)
        self.assertEqual(f.read_text(), before)

    def test_esc_ends_the_wait(self):
        self._three()

        def post(kind, body, level="off"):
            time.sleep(3)
            return {"ticket": body["ticket"], "reply": "never read"}

        start = time.monotonic()
        with mock.patch.object(send, "post", post):
            got = feedback.replies(stop=lambda: time.monotonic() - start > 0.1)
        self.assertLess(time.monotonic() - start, 0.6 * SLACK)
        self.assertTrue(all(t["silent"] for t in got))

    def test_the_daily_ask_is_once_a_day(self):
        self.assertFalse(feedback.due("2026-11-29"))
        self._two()
        self.assertTrue(feedback.due("2026-11-29"))
        _Endpoint.answers += [
            {"ticket": 1, "reply": "thanks", "replied_at": "x"},
            {"ticket": 2, "reply": None, "replied_at": None},
        ]
        self.assertEqual(feedback.check_daily("2026-11-29"), [1])
        self.assertFalse(feedback.due("2026-11-29"))
        _Endpoint.seen.clear()
        self.assertEqual(feedback.check_daily("2026-11-29"), [])
        self.assertEqual(_Endpoint.seen, [])
        # The next day asks both: a ticket with a reply can have
        # another, since a ticket is a conversation now.
        _Endpoint.answers += [
            {"ticket": 1, "reply": "thanks", "replied_at": "x"},
            {"ticket": 2, "reply": None, "replied_at": None},
        ]
        self.assertEqual(feedback.check_daily("2026-11-30"), [])
        self.assertEqual(
            {b["ticket"] for b in _Endpoint.seen if b["kind"] == "reply"},
            {"1", "2"},
        )

    def test_a_reply_changed_is_new_again_and_the_same_one_is_not(self):
        self._two()
        _Endpoint.answers += [
            {"ticket": 1, "reply": "first answer"},
            {"ticket": 2, "reply": None},
        ]
        feedback.replies()
        self.assertEqual([u["ticket"] for u in feedback.untold()], [1])
        self.assertEqual(feedback.tell(1)["kind"], "answer")
        self.assertIsNone(feedback.tell(1), "told once")
        _Endpoint.answers += [
            {"ticket": 1, "reply": "first answer"},
            {"ticket": 2, "reply": None},
        ]
        feedback.replies()
        self.assertEqual(feedback.untold(), [])
        _Endpoint.answers += [
            {"ticket": 1, "reply": "a second answer"},
            {"ticket": 2, "reply": None},
        ]
        feedback.replies()
        self.assertEqual([u["ticket"] for u in feedback.untold()], [1])

    def test_after_the_first_kind_refusal_the_rest_ask_reply(self):
        # One refusal says the backend is the older one: the others go
        # straight to `reply` rather than each paying for the thread.
        self._three()
        asked = []

        def post(kind, body, level="off"):
            asked.append(kind)
            if kind == "thread":
                return {"error": "kind"}
            return {"ticket": int(body["ticket"]), "reply": "r"}

        with (
            mock.patch.object(feedback, "REPLY_ASKERS", 1),
            mock.patch.object(send, "post", post),
        ):
            got = feedback.replies()
        self.assertEqual(asked, ["thread", "reply", "reply", "reply"])
        self.assertFalse(any(t["silent"] for t in got))
        self.assertEqual({t["reply"] for t in got}, {"r"})

    def test_a_0_3_7_ticket_already_read_is_not_told_again(self):
        # tickets.json as 0.3.7 wrote it: a reply shown in the panel.
        f = paths.telemetry_dir() / "tickets.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            json.dumps(
                {
                    "tickets": [
                        {
                            "ticket": 6,
                            "secret": SECRET,
                            "first": "x",
                            "reply": "thanks",
                            "replied_at": "y",
                            "seen": True,
                            "unreadable": False,
                        },
                        {
                            "ticket": 7,
                            "secret": "c" * 64,
                            "first": "x",
                            "reply": "not read yet",
                            "replied_at": "y",
                            "seen": False,
                            "unreadable": False,
                        },
                    ]
                }
            )
        )
        self.assertEqual([u["ticket"] for u in feedback.untold()], [7])
        with mock.patch.object(
            send,
            "post",
            lambda kind, body, level="off": {
                "ticket": int(body["ticket"]),
                "reply": "thanks" if body["ticket"] == "6" else "not read yet",
                "status": "need-info",
            },
        ):
            feedback.replies()
        self.assertEqual([u["ticket"] for u in feedback.untold()], [7])
        self.assertTrue(
            next(t for t in feedback.tickets() if t["ticket"] == 6)["new"]
        )

    def test_a_reply_kept_raw_by_0_3_7_is_the_same_reply_cleaned(self):
        f = paths.telemetry_dir() / "tickets.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        raw = "ok \x1b[31mred\x1b[0m"
        f.write_text(
            json.dumps(
                {
                    "tickets": [
                        {
                            "ticket": 6,
                            "secret": SECRET,
                            "reply": raw,
                            "replied_at": 12,
                            "seen": True,
                        }
                    ]
                }
            )
        )
        with mock.patch.object(
            send, "post", lambda *a, **k: {"ticket": 6, "reply": raw}
        ):
            feedback.replies()
        self.assertEqual(feedback.untold(), [])
        self.assertFalse(feedback.tickets()[0]["new"])


class TheThread(_Case):
    """A backend with threads: a ticket has a status and messages, ours and the
    user's, and every string of it is the server's."""

    def _one(self, n=9, secret=SECRET):
        feedback._keep(n, secret, feedback.Report("person", "it broke", {}))

    def _ask(self, *answers, **kw):
        """`replies()` with `send.post` answering by kind and ticket from
        `answers`, a dict {ticket: answer}; the requests are recorded."""
        table = dict(answers[0]) if answers else {}
        asked = []

        def post(kind, body, level="off"):
            asked.append((kind, dict(body)))
            return table.get(int(body["ticket"]))

        with mock.patch.object(send, "post", post):
            got = feedback.replies(**kw)
        return got, asked

    def _row(self, n=9):
        f = paths.telemetry_dir() / "tickets.json"
        return next(
            r for r in json.loads(f.read_text())["tickets"] if r["ticket"] == n
        )

    def test_the_thread_is_asked_with_the_secret_and_kept(self):
        self._one()
        got, asked = self._ask(
            {
                9: _thread(
                    9,
                    (3, "you", "more detail"),
                    (2, "us", "can you say more?"),
                    status="need-info",
                )
            }
        )
        self.assertEqual(
            asked, [("thread", {"ticket": "9", "secret": SECRET})]
        )
        t = got[0]
        self.assertEqual(t["status"], "need-info")
        self.assertIsNone(t["fixed_in"])
        self.assertEqual(
            [(m["id"], m["from"], m["body"]) for m in t["messages"]],
            [(2, "us", "can you say more?"), (3, "you", "more detail")],
            "oldest first, whatever order it came in",
        )
        self.assertTrue(t["new"])
        self.assertNotIn("secret", t)
        row = self._row()
        self.assertEqual(row["status"], "need-info")
        self.assertEqual(len(row["messages"]), 2)

    def test_a_status_and_a_version_are_held_to_their_shapes(self):
        self._one()
        self._ask({9: _thread(9, status="fixed", fixed_in="0.3.8")})
        self.assertEqual(
            (self._row()["status"], self._row()["fixed_in"]),
            ("fixed", "0.3.8"),
        )
        for bad in ("0.3.8\n", "٠.3.8", "1.2", "0.3.8; rm", 38, None, ""):
            with self.subTest(fixed_in=bad):
                self._ask({9: _thread(9, status="fixed", fixed_in=bad)})
                self.assertIsNone(self._row()["fixed_in"])
                self.assertEqual(self._row()["status"], "fixed")
        for bad in ("closed", "FIXED", "fixed\n", 1, None, ["open"]):
            with self.subTest(status=bad):
                self._ask({9: _thread(9, status=bad, fixed_in="0.3.9")})
                self.assertEqual(self._row()["status"], "fixed")
        self._ask({9: _thread(9, status="open", fixed_in="0.3.9")})
        self.assertEqual(self._row()["status"], "open")
        self.assertIsNone(self._row()["fixed_in"])

    def test_a_message_that_is_not_one_is_dropped(self):
        self._one()
        msgs = [
            {"id": 1, "from": "us", "body": "kept"},
            {"id": 2, "from": "them", "body": "a third side"},
            {"id": True, "from": "us", "body": "a bool is no id"},
            {"id": "3", "from": "us", "body": "a string is no id"},
            {"id": 4, "from": "us", "body": 5},
            {"id": 5, "from": "us"},
            {"id": 6, "from": "us", "body": "   "},
            "not a message",
            {"id": 7, "from": "you", "body": "also kept", "at": 99},
        ]
        got, _ = self._ask(
            {9: {"ticket": 9, "status": "open", "messages": msgs}}
        )
        self.assertEqual(
            [(m["id"], m["body"]) for m in got[0]["messages"]],
            [(1, "kept"), (7, "also kept")],
        )
        self.assertEqual(got[0]["messages"][1]["at"], "")

    def test_every_string_is_cleaned_and_cut(self):
        self._one()
        evil = "ok\x1b]52;c;ZXZpbA==\x07 done \x1b[31mred\x9b2J‮"
        got, _ = self._ask(
            {
                9: {
                    "ticket": 9,
                    "status": "open",
                    "messages": [
                        {"id": 1, "from": "us", "body": evil, "at": evil},
                        {"id": 2, "from": "us", "body": "y" * 50_000},
                    ],
                }
            }
        )
        one, two = got[0]["messages"]
        for s in (one["body"], one["at"]):
            for ch in ("\x1b", "\x9b", "\x07", "‮"):
                self.assertNotIn(ch, s)
        self.assertIn("done", one["body"])
        self.assertLessEqual(len(one["at"]), 40)
        self.assertLessEqual(len(two["body"]), feedback.REPLY_MAX)

    def test_a_servers_time_is_kept_as_a_local_minute(self):
        self._one()
        got, _ = self._ask(
            {
                9: {
                    "ticket": 9,
                    "status": "open",
                    "messages": [
                        {
                            "id": 1,
                            "from": "us",
                            "body": "a",
                            "at": "2026-11-29T16:31:05.123456+00:00",
                        },
                        {"id": 2, "from": "us", "body": "b", "at": "soon"},
                    ],
                }
            }
        )
        one, two = got[0]["messages"]
        self.assertRegex(one["at"], r"^2026-11-(29|30) \d\d:\d\d$")
        self.assertEqual(two["at"], "")

    def test_a_long_thread_is_bounded_and_keeps_the_newest(self):
        self._one()
        msgs = [
            {"id": i, "from": "us", "body": f"m{i} " + "z" * 3_000}
            for i in range(1, 201)
        ]
        got, _ = self._ask(
            {9: {"ticket": 9, "status": "open", "messages": msgs}}
        )
        kept = got[0]["messages"]
        self.assertLessEqual(len(kept), feedback.MESSAGES_KEPT)
        self.assertLessEqual(
            sum(len(m["body"]) for m in kept), feedback.THREAD_CHARS
        )
        self.assertEqual(kept[-1]["id"], 200)

    def test_an_empty_thread_keeps_a_reply_kept_from_before(self):
        # Tickets answered before the messages table have a reply and
        # no message: the thread comes back empty, and the answer
        # stays.
        self._one()
        _Endpoint.legacy = True
        _Endpoint.answers.append({"ticket": 9, "reply": "an old answer"})
        feedback.replies()
        _Endpoint.legacy = False
        got, _ = self._ask({9: _thread(9)})
        self.assertEqual(
            [(m["from"], m["body"]) for m in got[0]["messages"]],
            [("us", "an old answer")],
        )
        # And the same words as a message are not shown twice.
        got, _ = self._ask({9: _thread(9, (4, "us", "an old answer"))})
        self.assertEqual(
            [m["body"] for m in got[0]["messages"]], ["an old answer"]
        )

    def test_a_new_answer_is_told_once_and_the_panel_tells_too(self):
        self._one()
        self._ask({9: _thread(9, (1, "us", "first"))})
        self.assertEqual(
            feedback.untold(),
            [{"ticket": 9, "kind": "answer", "fixed_in": None}],
        )
        self.assertEqual(feedback.tell(9)["kind"], "answer")
        self.assertIsNone(feedback.tell(9))
        self.assertEqual(feedback.untold(), [])
        # Told is not read: the panel still marks it new.
        self.assertTrue(feedback.tickets()[0]["new"])
        # The user's own message is not news.
        self._ask({9: _thread(9, (1, "us", "first"), (2, "you", "thanks"))})
        self.assertEqual(feedback.untold(), [])
        # Ours again is.
        self._ask(
            {
                9: _thread(
                    9, (1, "us", "first"), (2, "you", "x"), (3, "us", "next")
                )
            }
        )
        self.assertEqual([u["ticket"] for u in feedback.untold()], [9])
        feedback.mark_seen([9])
        self.assertEqual(feedback.untold(), [], "the panel tells as well")
        self.assertFalse(feedback.tickets()[0]["new"])

    def test_fixed_is_told_with_its_version_and_other_states_are_not(self):
        self._one()
        self._ask({9: _thread(9, status="need-info")})
        self.assertEqual(feedback.untold(), [], "no message, no row")
        self._ask({9: _thread(9, status="fixed", fixed_in="0.3.8")})
        self.assertEqual(
            feedback.untold(),
            [{"ticket": 9, "kind": "fixed", "fixed_in": "0.3.8"}],
        )
        self._ask(
            {
                9: _thread(
                    9, (5, "us", "done"), status="fixed", fixed_in="0.3.8"
                )
            }
        )
        told = feedback.tell(9)
        self.assertEqual((told["kind"], told["fixed_in"]), ("fixed", "0.3.8"))
        self.assertEqual(feedback.untold(), [])
        # Opened again by somebody, then fixed again, is news again.
        self._ask({9: _thread(9, (5, "us", "done"), status="open")})
        self.assertEqual(feedback.untold(), [])
        self._ask(
            {
                9: _thread(
                    9, (5, "us", "done"), status="fixed", fixed_in="0.3.9"
                )
            }
        )
        self.assertEqual(feedback.untold()[0]["fixed_in"], "0.3.9")

    def test_two_terminals_telling_one_answer_tell_it_once(self):
        self._one()
        self._ask({9: _thread(9, (1, "us", "first"))})
        results = []
        barrier = threading.Barrier(4)

        def go():
            barrier.wait()
            results.append(feedback.tell(9))

        ts = [threading.Thread(target=go) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(sum(1 for r in results if r), 1)

    def test_a_wont_fix_ticket_is_not_asked_daily_and_a_fixed_one_is(self):
        self._one(9, SECRET)
        self._one(10, "c" * 64)
        self._ask(
            {
                9: _thread(9, status="wont-fix"),
                10: _thread(10, status="fixed", fixed_in="0.3.8"),
            }
        )
        self.assertTrue(feedback.due("2026-12-01"))
        asked = []

        def post(kind, body, level="off"):
            asked.append(body["ticket"])
            return _thread(int(body["ticket"]))

        with mock.patch.object(send, "post", post):
            feedback.check_daily("2026-12-01")
        self.assertEqual(asked, ["10"])

    def test_only_wont_fix_tickets_owe_no_daily_ask(self):
        self._one()
        self._ask({9: _thread(9, status="wont-fix")})
        self.assertFalse(feedback.due("2026-12-01"))

    def test_the_older_backend_through_the_real_door(self):
        # Over HTTP, as the 0.3.7-era server answers a kind it does not
        # know: 400 with `{"error": "kind"}`.
        self._one()
        _Endpoint.legacy = True
        _Endpoint.answers.append(
            {"ticket": 9, "reply": "an answer", "replied_at": "z"}
        )
        got = feedback.replies()
        self.assertEqual(
            [b["kind"] for b in _Endpoint.seen], ["thread", "reply"]
        )
        self.assertEqual(got[0]["reply"], "an answer")
        self.assertFalse(got[0]["silent"])


class TheAnswer(_Case):
    """`say`: the user's words on a ticket of theirs."""

    def _one(self, n=9, status="open"):
        feedback._keep(n, SECRET, feedback.Report("person", "it broke", {}))
        if status != "open":
            with mock.patch.object(
                send,
                "post",
                lambda *a, **k: _thread(n, status=status, fixed_in="0.3.8"),
            ):
                feedback.replies()

    def _say(self, n, words, answer=None):
        asked = []

        def post(kind, body, level="off"):
            asked.append((kind, dict(body)))
            return answer

        with mock.patch.object(send, "post", post):
            ok, why = feedback.say(n, words)
        return ok, why, asked

    def test_the_words_go_with_the_secret_keys_taken_out(self):
        self._one()
        ok, why, asked = self._say(
            9, f"still broken, my key {KEY}", {"id": 12, "at": "2026-11-29"}
        )
        self.assertEqual((ok, why), (True, ""))
        kind, body = asked[0]
        self.assertEqual(kind, "say")
        self.assertEqual((body["ticket"], body["secret"]), ("9", SECRET))
        self.assertIn("still broken", body["body"])
        self.assertNotIn("abcdefghijklmnop", body["body"])
        # Kept here, so the panel shows it before the next ask.
        m = feedback.tickets()[0]["messages"][-1]
        self.assertEqual((m["id"], m["from"]), (12, "you"))
        self.assertEqual(m["body"], body["body"])

    def test_an_answer_opens_a_closed_ticket_and_is_not_news(self):
        for status in ("fixed", "wont-fix", "need-info"):
            with self.subTest(status=status):
                paths.telemetry_dir().joinpath("tickets.json").unlink(
                    missing_ok=True
                )
                self._one(9, status)
                feedback.mark_seen([9])
                ok, _, _ = self._say(9, "it is back", {"id": 3, "at": "t"})
                self.assertTrue(ok)
                t = feedback.tickets()[0]
                self.assertEqual((t["status"], t["fixed_in"]), ("open", None))
                self.assertEqual(feedback.untold(), [])
                self.assertTrue(feedback.due("2026-12-02"))

    def test_a_ticket_this_install_does_not_hold_asks_nothing(self):
        self._one()
        ok, why, asked = self._say(44, "hello", {"id": 1})
        self.assertFalse(ok)
        self.assertEqual(asked, [])
        self.assertIn("#44", why)

    def test_a_ticket_the_server_no_longer_knows_asks_nothing(self):
        self._one()
        with mock.patch.object(
            send, "post", lambda *a, **k: {"error": "ticket"}
        ):
            feedback.replies()
        ok, why, asked = self._say(9, "hello", {"id": 1})
        self.assertFalse(ok)
        self.assertEqual(asked, [])
        self.assertIn("no longer knows", why)

    def test_empty_or_too_long_words_ask_nothing(self):
        self._one()
        for words in ("", "   ", "\x1b[31m"):
            with self.subTest(words=words):
                ok, why, asked = self._say(9, words, {"id": 1})
                self.assertFalse(ok)
                self.assertEqual(asked, [])
        ok, why, asked = self._say(9, "x" * (feedback.BODY_MAX + 1))
        self.assertFalse(ok)
        self.assertEqual(asked, [])
        self.assertIn(f"{feedback.BODY_MAX:,}", why)

    def test_the_servers_refusals_are_said_in_our_words(self):
        self._one()
        for err, words in (
            ("rate", "50"),
            ("shape", "could not read"),
            ("kind", "does not take"),
            ("<b>x</b>", "did not take"),
        ):
            with self.subTest(err=err):
                ok, why, _ = self._say(9, "hi", {"error": err})
                self.assertFalse(ok)
                self.assertIn(words, why)
                self.assertNotIn("<b>", why)
        ok, why, _ = self._say(9, "hi", {"error": "ticket"})
        self.assertFalse(ok)
        self.assertIn("no longer knows", why)
        self.assertTrue(feedback.tickets()[0]["unreadable"])

    def test_no_answer_does_not_tell_them_to_send_it_again(self):
        # Nothing folds a second `say` into the first: sent again, the
        # same words are on the ticket twice.
        self._one()
        for answer in (None, {"at": "t"}, {"id": True}):
            with self.subTest(answer=answer):
                ok, why, _ = self._say(9, "hi", answer)
                self.assertFalse(ok)
                self.assertIn("may have", why)
                self.assertNotIn("again", why)
        self.assertEqual(
            [m["from"] for m in feedback.tickets()[0]["messages"]], []
        )

    def test_through_the_real_door(self):
        self._one()
        _Endpoint.answers.append({"id": 30, "at": "2026-11-29T17:00:00Z"})
        ok, why = feedback.say(9, "it is still broken")
        self.assertTrue(ok, why)
        sent = _Endpoint.seen[-1]
        self.assertEqual(
            (sent["kind"], sent["ticket"], sent["body"]),
            ("say", "9", "it is still broken"),
        )
        kept = paths.telemetry_dir() / "sent"
        for f in kept.iterdir() if kept.exists() else []:
            self.assertNotIn(SECRET, f.read_text())


if __name__ == "__main__":
    unittest.main()
