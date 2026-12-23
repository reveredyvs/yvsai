"""The one door telemetry, failure reports and feedback leave by."""

from __future__ import annotations

import getpass
import json
import os
import socket
import stat
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yvsai import paths  # noqa: E402


class TheRedaction(unittest.TestCase):
    def setUp(self):
        from yvsai.core.report import redact

        self.r = redact.redact

    def test_a_key_is_gone(self):
        out = self.r(
            "export OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwx1234"
        )
        self.assertNotIn("abcdefghijklmnop", out)

    def test_the_home_folder_is_a_tilde(self):
        home = str(Path.home())
        out = self.r(f"open {home}/work/secret-project/main.py failed")
        self.assertNotIn(home, out)
        self.assertIn("~/work", out)

    def test_the_user_and_host_names_are_gone(self):
        user = getpass.getuser()
        host = socket.gethostname()
        out = self.r(f"ran as {user} on {host} at noon")
        if len(user) >= 3:
            self.assertNotIn(user, out.replace("<user>", ""))
            self.assertIn("<user>", out)
        if len(host) >= 3:
            self.assertNotIn(host, out.replace("<host>", ""))

    def test_a_short_user_name_inside_a_word_survives(self):
        # A login of "al" must not eat every "al" in "global".
        with mock.patch("getpass.getuser", return_value="al"):
            out = self.r("the global value, said by al")
        self.assertIn("global", out)
        self.assertIn("<user>", out)

    def test_emails_addresses_and_queries_are_gone(self):
        out = self.r(
            "mail jane.doe@example.org from 192.168.1.20 and "
            "fe80::1ff:fe23:4567:890a via https://h.example/p?token=abc&x=1"
        )
        self.assertNotIn("jane.doe", out)
        self.assertNotIn("192.168.1.20", out)
        self.assertNotIn("fe80::1ff", out)
        self.assertNotIn("token=abc", out)
        self.assertIn("https://h.example/p", out)

    def test_a_version_is_not_an_address(self):
        self.assertIn("0.3.6", self.r("yvsai 0.3.6 on python 3.12.3"))

    def test_credentials_in_an_address_are_gone_for_any_scheme(self):
        cases = {
            "psql postgres://app:Sup3rS3cretPw@db:5432/app": (
                "Sup3rS3cretPw",
                "postgres://<cred>@db:5432/app",
            ),
            "redis://:pw@cache:6379": ("pw@", "redis://<cred>@cache:6379"),
            "git clone https://oauth2:glpat-xxxx@gitlab/x.git": (
                "glpat-xxxx",
                "https://<cred>@gitlab/x.git",
            ),
            "git+ssh://deploy:hunter2@git.example.org/r": (
                "hunter2",
                "git+ssh://<cred>@",
            ),
        }
        for text, (gone, kept) in cases.items():
            with self.subTest(text=text):
                out = self.r(text)
                self.assertNotIn(gone, out)
                self.assertIn(kept, out)

    def test_a_password_holding_what_ends_a_path_is_gone_whole(self):
        cases = {
            "postgres://app:pa?ss@db/x": ("pa", "postgres://<cred>@db/x"),
            "postgres://app:pa#ss@db/x": ("pa", "postgres://<cred>@db/x"),
            "https://u:p/a@host/x": ("p/a", "https://<cred>@host/x"),
            "https://u:p?x@host": ("p?x", "https://<cred>@host"),
            "https://u:p@ss@host": ("ss@", "https://<cred>@host"),
            '{"url":"redis://:s3cr3t@cache:6379","x":"y"}': (
                "s3cr3t",
                'redis://<cred>@cache:6379","x":"y"',
            ),
        }
        for text, (gone, kept) in cases.items():
            with self.subTest(text=text):
                out = self.r(text)
                self.assertNotIn(gone, out.replace("<cred>", ""))
                self.assertIn(kept, out)

    def test_an_address_run_on_after_another_still_loses_its_credentials(self):
        for text, gone in (
            ("https://example.com/a,https://u:p@gitlab/x.git", "u:p"),
            ("postgres://h1/db,postgres://app:pw@db/x", "app:pw"),
            ("https://example.com/@user,https://u:p@h/x", "u:p"),
            ("a://x://u:p@h", "u:p"),
        ):
            with self.subTest(text=text):
                out = self.r(text)
                self.assertNotIn(gone, out)
                self.assertIn("<cred>@", out)

    def test_a_run_of_addresses_costs_little(self):
        import time

        for text in ("a://x/@," * 4000, "a://" * 5000 + "u:p@h"):
            t0 = time.monotonic()
            self.r(text)
            self.assertLess(time.monotonic() - t0, 1.0)

    def test_the_query_still_goes_from_an_address_with_credentials(self):
        # `<cred>` has angle brackets, which end the query rule's
        # address.
        out = self.r("https://u:p@h.example/x?q=private-words#frag")
        self.assertNotIn("private-words", out)
        self.assertNotIn("frag", out)
        self.assertIn("https://<cred>@h.example/x", out)

    def test_an_at_in_a_path_or_after_a_port_is_not_a_credential(self):
        for text in (
            "https://example.com/@user",
            "https://example.com:8080/team/@lead",
            "https://h.example/p?mail=x",
        ):
            with self.subTest(text=text):
                self.assertNotIn("<cred>", self.r(text))
        self.assertIn("example.com/@user", self.r("https://example.com/@user"))

    def test_an_email_in_an_address_with_no_dotted_host_is_gone(self):
        out = self.r("ftp://jane.doe@fileserver/pub")
        self.assertNotIn("jane.doe", out)

    def test_an_address_with_no_credentials_is_left_alone(self):
        for text in (
            "https://example.org/a@b",
            "see https://h.example/p and ssh git@github.com",
        ):
            with self.subTest(text=text):
                self.assertNotIn("<cred>", self.r(text))

    def test_a_value_is_walked(self):
        from yvsai.core.report import redact

        home = str(Path.home())
        got = redact.redact_value(
            {"a": [f"{home}/x", {"b": "me@example.org"}], "n": 3, "t": True}
        )
        self.assertEqual(got["a"][0], "~/x")
        self.assertNotIn("example.org", json.dumps(got))
        self.assertEqual((got["n"], got["t"]), (3, True))


class TheInstallId(unittest.TestCase):
    def test_it_is_random_kept_private_and_stable(self):
        from yvsai.core.report import ident

        a = ident.install_id()
        self.assertRegex(a, r"^[0-9a-f]{32}$")
        self.assertEqual(ident.install_id(), a)
        f = paths.telemetry_dir() / "id"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    def test_a_reset_makes_a_new_one(self):
        from yvsai.core.report import ident

        a = ident.install_id()
        b = ident.reset()
        self.assertNotEqual(a, b)
        self.assertEqual(ident.install_id(), b)

    def test_a_broken_file_is_replaced(self):
        from yvsai.core.report import ident

        f = paths.telemetry_dir() / "id"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("not an id")
        self.assertRegex(ident.install_id(), r"^[0-9a-f]{32}$")


class Env(unittest.TestCase):
    """Reports are off in the suite (`tests/__init__.py`); these turn them back
    on for one test, before the notice is shown."""

    def setUp(self):
        from yvsai.core.report import consent

        self.c = consent
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        for k in ("YVSAI_TELEMETRY", "DO_NOT_TRACK", "YVSAI_NO_REPORTS"):
            os.environ.pop(k, None)
        n = paths.telemetry_dir() / "notice"
        if n.exists():
            n.unlink()


class WhoMaySendWhat(Env):
    def test_nothing_automatic_before_the_notice(self):
        self.assertFalse(self.c.allowed("usage", "all"))
        self.assertFalse(self.c.allowed("failure", "all"))

    def test_the_levels_after_the_notice(self):
        self.c.mark_shown()
        self.assertTrue(self.c.shown())
        self.assertTrue(self.c.allowed("usage", "all"))
        self.assertTrue(self.c.allowed("failure", "all"))
        self.assertFalse(self.c.allowed("usage", "failures"))
        self.assertTrue(self.c.allowed("failure", "failures"))
        self.assertFalse(self.c.allowed("usage", "off"))
        self.assertFalse(self.c.allowed("failure", "off"))

    def test_a_deliberate_act_needs_no_level(self):
        for kind in ("feedback", "reply", "thread", "say", "forget"):
            with self.subTest(kind=kind):
                self.assertTrue(self.c.allowed(kind, "off"))

    def test_asking_after_known_issues_is_automatic(self):
        self.assertFalse(self.c.allowed("issues", "all"))
        self.c.mark_shown()
        self.assertTrue(self.c.allowed("issues", "all"))
        self.assertTrue(self.c.allowed("issues", "failures"))
        self.assertFalse(self.c.allowed("issues", "off"))
        with mock.patch.dict(os.environ, {"DO_NOT_TRACK": "1"}):
            self.assertFalse(self.c.allowed("issues", "all"))

    def test_the_environment_switches_the_automatic_kinds_off(self):
        self.c.mark_shown()
        for k, v in (("DO_NOT_TRACK", "1"), ("YVSAI_TELEMETRY", "off")):
            with self.subTest(var=k), mock.patch.dict(os.environ, {k: v}):
                self.assertFalse(self.c.allowed("usage", "all"))
                self.assertFalse(self.c.allowed("failure", "all"))
                self.assertTrue(self.c.allowed("feedback", "all"))

    def test_a_child_agent_sends_nothing(self):
        self.c.mark_shown()
        with mock.patch("yvsai.core.agents.is_child", return_value=True):
            for kind in (
                "usage",
                "failure",
                "feedback",
                "reply",
                "thread",
                "say",
                "issues",
                "forget",
            ):
                with self.subTest(kind=kind):
                    self.assertFalse(self.c.allowed(kind, "all"))

    def test_an_unknown_kind_is_refused(self):
        self.c.mark_shown()
        self.assertFalse(self.c.allowed("everything", "all"))


class _Endpoint(BaseHTTPRequestHandler):
    seen: list = []
    reply: dict = {"ok": True}
    status = 200

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        type(self).seen.append({"headers": dict(self.headers), "body": body})
        data = json.dumps(type(self).reply).encode()
        self.send_response(type(self).status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class TheSend(Env):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), _Endpoint)
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/ingest"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        super().setUp()
        from yvsai.core.report import send

        self.s = send
        _Endpoint.seen.clear()
        _Endpoint.reply = {"ok": True}
        _Endpoint.status = 200
        p = mock.patch.object(send, "ENDPOINT", self.url)
        p.start()
        self.addCleanup(p.stop)
        self.c.mark_shown()

    def test_it_says_who_and_what_and_nothing_else(self):
        from yvsai import __version__
        from yvsai.core.report import ident

        got = self.s.post("usage", {"day": "2026-11-28", "counts": {}}, "all")
        self.assertEqual(got, {"ok": True})
        body = _Endpoint.seen[0]["body"]
        self.assertEqual(body["kind"], "usage")
        self.assertEqual(body["install"], ident.install_id())
        self.assertEqual(body["version"], __version__)
        self.assertTrue(body["os"] and body["arch"])
        h = {k.lower(): v for k, v in _Endpoint.seen[0]["headers"].items()}
        self.assertEqual(h["apikey"], self.s.PUBLIC_KEY)
        self.assertNotIn("authorization", h)
        self.assertNotIn("mozilla", h.get("user-agent", "").lower())

    def test_a_copy_is_kept_before_it_goes(self):
        self.s.post("failure", {"failure": "worker", "signature": "s"}, "all")
        kept = sorted((paths.telemetry_dir() / "sent").iterdir())
        self.assertEqual(json.loads(kept[-1].read_text())["kind"], "failure")
        self.assertEqual(stat.S_IMODE(kept[-1].stat().st_mode), 0o600)

    def test_a_reply_or_forget_request_keeps_no_copy(self):
        # A reply request carries the ticket's secret, and a copy of it
        # under `sent/` would be the secret written down twice.
        sent = paths.telemetry_dir() / "sent"
        before = sorted(sent.iterdir()) if sent.exists() else []
        self.s.post("reply", {"ticket": "4", "secret": "e" * 64}, "off")
        self.s.post("forget", {}, "off")
        self.assertEqual(len(_Endpoint.seen), 2, "both still went")
        after = sorted(sent.iterdir()) if sent.exists() else []
        self.assertEqual(after, before)
        for f in after:
            self.assertNotIn("e" * 64, f.read_text())

    def test_a_thread_or_an_answer_keeps_no_copy(self):
        # Both carry the ticket's secret, as a reply request does.
        sent = paths.telemetry_dir() / "sent"
        before = sorted(sent.iterdir()) if sent.exists() else []
        secret = "d" * 64
        self.s.post("thread", {"ticket": "4", "secret": secret}, "off")
        self.s.post(
            "say", {"ticket": "4", "secret": secret, "body": "still"}, "off"
        )
        self.assertEqual(len(_Endpoint.seen), 2, "both still went")
        after = sorted(sent.iterdir()) if sent.exists() else []
        self.assertEqual(after, before)
        for f in after:
            self.assertNotIn(secret, f.read_text())

    def test_the_new_kinds_have_the_servers_caps(self):
        # The edge function's own table (`telemetry/supabase/functions/
        # ingest/index.ts`)
        self.assertEqual(self.s.CAPS["thread"], 2_048)
        self.assertEqual(self.s.CAPS["say"], 131_072)
        self.assertEqual(self.s.CAPS["issues"], 32_768)
        big = {"ticket": "4", "secret": "d" * 64, "body": "x" * 131_072}
        self.assertIsNone(self.s.post("say", big, "off"))
        self.assertEqual(_Endpoint.seen, [])
        sigs = {"signatures": ["s"]}
        self.assertEqual(self.s.post("issues", sigs, "all"), {"ok": True})
        kept = sorted((paths.telemetry_dir() / "sent").iterdir())
        self.assertEqual(json.loads(kept[-1].read_text())["kind"], "issues")

    def test_the_copies_are_pruned(self):
        for _ in range(self.s.KEEP + 5):
            self.s.post("failure", {"failure": "w", "signature": "s"}, "all")
        kept = list((paths.telemetry_dir() / "sent").iterdir())
        self.assertLessEqual(len(kept), self.s.KEEP)

    def test_what_is_not_allowed_never_leaves(self):
        sent = paths.telemetry_dir() / "sent"
        before = len(list(sent.iterdir())) if sent.exists() else 0
        self.assertIsNone(self.s.post("usage", {"counts": {}}, "off"))
        self.assertEqual(_Endpoint.seen, [])
        after = len(list(sent.iterdir())) if sent.exists() else 0
        self.assertEqual(after, before, "nothing kept of what never left")

    def test_a_body_past_its_cap_never_leaves(self):
        big = {"day": "2026-11-28", "counts": {"x": "y" * 20_000}}
        self.assertIsNone(self.s.post("usage", big, "all"))
        self.assertEqual(_Endpoint.seen, [])

    def test_a_refusal_is_the_servers_answer(self):
        _Endpoint.status = 429
        _Endpoint.reply = {"error": "rate"}
        got = self.s.post("usage", {"day": "2026-11-28", "counts": {}}, "all")
        self.assertEqual(got, {"error": "rate"})

    def test_no_network_is_none_and_never_raises(self):
        with mock.patch.object(self.s, "ENDPOINT", "http://127.0.0.1:9/x"):
            self.assertIsNone(
                self.s.post(
                    "failure", {"failure": "w", "signature": "s"}, "all"
                )
            )

    def test_a_build_with_no_endpoint_sends_nothing(self):
        with mock.patch.object(self.s, "ENDPOINT", ""):
            self.assertIsNone(self.s.post("feedback", {"body": "x"}, "all"))
            self.assertFalse(self.c.allowed("feedback", "all"))

    def test_later_runs_off_the_callers_thread(self):
        done = threading.Event()
        self.s.later(
            "failure",
            {"failure": "w", "signature": "s"},
            "all",
            then=lambda got: done.set(),
        )
        self.assertTrue(done.wait(10))
        self.assertEqual(len(_Endpoint.seen), 1)


class TheSuiteSendsNothing(unittest.TestCase):
    def test_the_suite_switches_it_off(self):
        self.assertEqual(os.environ.get("YVSAI_NO_REPORTS"), "1")


class TheFolderIsTheProgramsOwn(unittest.TestCase):
    """The install id, the notice marker and the tickets' secrets."""

    def setUp(self):
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        self.file = paths.telemetry_dir() / "notice"

    def test_writes_are_refused_under_yolo_and_reading_is_ordinary(self):
        from yvsai.tools.permissions import protected_dirs, tool_hardline

        self.assertIn(str(paths.telemetry_dir()), protected_dirs())
        for cmd in (f"touch {self.file}", f"echo x > {self.file}"):
            with self.subTest(cmd=cmd):
                v = self.a.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("telemetry", str(v.reason or ""))
        self.assertIsNotNone(
            tool_hardline("write_file", {"path": str(self.file)})
        )
        self.assertIsNone(tool_hardline("read_file", {"path": str(self.file)}))


if __name__ == "__main__":
    unittest.main()
