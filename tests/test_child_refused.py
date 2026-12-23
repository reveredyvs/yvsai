"""A child whose provider refuses its request says so at once."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

POSTS: list[dict] = []
REFUSAL = "unknown provider for model claude-haiku-4-5"


class _Refusing(BaseHTTPRequestHandler):
    """An endpoint that lists nothing and refuses every completion the way the
    subscription proxy refused `claude-haiku-4-5`."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps({"data": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        try:
            POSTS.append(json.loads(raw))
        except ValueError:
            POSTS.append({})
        b = json.dumps(
            {"error": {"message": REFUSAL, "type": "invalid_request_error"}}
        ).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b)


class ARealChildOnAModelTheProviderRefuses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib

        POSTS.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Refusing)
        port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.home = tempfile.mkdtemp()
        cls._prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = cls.home
        os.environ["PYTHONPATH"] = str(ROOT / "src")

        from yvsai import paths
        from yvsai.store import config_io

        importlib.reload(paths)
        config_io.save(
            paths.providers_file(),
            {
                "sub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "claude-sonnet-5-5",
                },
                "_active": "sub",
            },
        )
        from yvsai.backend import providers as prov
        from yvsai.core import agents
        from yvsai.tools import agent as agent_tools

        prov.providers.items.clear()
        prov.providers.load()
        importlib.reload(agents)
        importlib.reload(agent_tools)
        cls.agents = agents
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.addClassCleanup(agents.set_self, agents.me())
        agents.set_self(cls.root)
        cls.result = agent_tools.AgentSpawn().run(
            role="a careful engineer on this repository",
            goal="improve the jump physics in mario/index.html",
            done_when="the jump feels right",
            report="what changed, by file",
            model="claude-haiku-4-5",
        )
        kids = agents.children_of(cls.root.id)
        cls.kid = kids[0] if kids else None
        deadline = time.time() + 120
        while cls.kid and time.time() < deadline:
            st = agents.read_status(cls.kid.id)
            if st.get("state") in ("finished", "failed") or agents.asleep(st):
                break
            time.sleep(0.3)
        # The report is sent before the state settles; give the inbox
        # the same chance the parent's watcher would.
        time.sleep(0.5)
        cls.final = agents.read_status(cls.kid.id) if cls.kid else {}
        cls.inbox = agents.take_inbox(cls.root.id)

    @classmethod
    def tearDownClass(cls):
        try:
            if cls.kid:
                cls.agents.kill(cls.kid.id)
        except Exception:
            pass
        cls.httpd.shutdown()
        if cls._prev:
            os.environ["YVSAI_HOME"] = cls._prev
        else:
            os.environ.pop("YVSAI_HOME", None)

    def log(self) -> str:
        try:
            return self.agents.log_file(self.kid.id).read_text()[-2000:]
        except Exception:
            return ""

    def test_it_launched(self):
        self.assertIsNotNone(self.kid, self.result)

    def test_one_request_and_no_review_over_it(self):
        self.assertEqual(len(POSTS), 1, self.log())
        sent = json.dumps(POSTS)
        self.assertNotIn("review_ask", sent)
        self.assertNotIn("pushback", sent)

    def test_it_ended_failed_not_waiting(self):
        self.assertEqual(self.final.get("state"), "failed", self.log())
        self.assertFalse(self.agents.asleep(self.final))

    def test_the_report_carries_the_reason_and_the_model(self):
        self.assertEqual(len(self.inbox), 1, self.inbox)
        row = self.inbox[0]
        self.assertEqual(row["from"], self.kid.id)
        self.assertEqual((row.get("meta") or {}).get("status"), "failed")
        self.assertNotIn("then", row.get("meta") or {})
        text = row["text"]
        self.assertIn(REFUSAL, text)
        self.assertIn("claude-haiku-4-5", text)
        self.assertIn("sub", text)
        self.assertNotIn("DONE / MORE", text)


def _verdict(kind="bad_request", retryable=False, status=400, detail=""):
    from yvsai.core.apierr import Verdict

    return Verdict(
        kind=kind,
        retryable=retryable,
        headline="the provider rejected the request as malformed",
        status=status,
        detail=detail or REFUSAL,
    )


class WhenTheTurnEndsOnTheProvider(unittest.TestCase):
    """The decision, apart from the process: what ends the child at once and
    what still goes to the self-review."""

    def decide(self, failed, answered):
        from yvsai.core import child

        return child._refused({"failed": failed, "answered": answered})

    def test_a_refusal_no_retry_fixes_ends_it_whatever_ran_before(self):
        v = _verdict()
        self.assertIs(self.decide(v, 0), v)
        self.assertIs(self.decide(v, 5), v)

    def test_no_request_answered_ends_it_whatever_the_error(self):
        v = _verdict(kind="transport", retryable=True, status=0)
        self.assertIs(self.decide(v, 0), v)

    def test_a_transient_error_after_answers_still_goes_to_review(self):
        v = _verdict(kind="transport", retryable=True, status=0)
        self.assertIsNone(self.decide(v, 3))

    def test_a_turn_that_ended_well_and_a_stop_end_nothing(self):
        from yvsai.core import apierr

        self.assertIsNone(self.decide(None, 0))
        self.assertIsNone(self.decide(apierr.user_stop(), 0))


class TheWatchCountsWhatTheProviderDid(unittest.TestCase):
    def test_answers_are_counted_and_the_last_failure_kept(self):
        from yvsai.core import apierr, child

        replies = iter(["ok", apierr.ApiError(_verdict()), "ok"])

        def turn(*a, **kw):
            got = next(replies)
            if isinstance(got, Exception):
                raise got
            return got

        repl = SimpleNamespace(_turn=turn)
        seen = child._watch_requests(repl)
        self.assertEqual(repl._turn(), "ok")
        with self.assertRaises(apierr.ApiError):
            repl._turn()
        self.assertEqual(seen["answered"], 1)
        self.assertEqual(seen["failed"].kind, "bad_request")
        repl._turn()
        self.assertIsNone(seen["failed"])
        self.assertEqual(seen["answered"], 2)


class TheReportIsThisProgramsWords(unittest.TestCase):
    def spec(self, **kw):
        from yvsai.core import agents

        base = dict(id="k1", goal="g", parent="r", depth=1)
        base.update(kw)
        return agents.Spec(**base)

    def test_it_names_the_model_the_provider_and_its_reason(self):
        from yvsai.core import child

        text = child._refusal_report(
            self.spec(model="claude-haiku-4-5", provider="sub"), _verdict()
        )
        self.assertIn("claude-haiku-4-5", text)
        self.assertIn("sub", text)
        self.assertIn(REFUSAL, text)
        self.assertIn("HTTP 400", text)
        self.assertIn("subagent_spawn", text)

    def test_a_key_the_provider_refused_is_the_user_s_to_fix(self):
        from yvsai.core import child

        text = child._refusal_report(
            self.spec(provider="sub"),
            _verdict(kind="auth", status=401, detail="invalid key"),
        )
        self.assertIn("user", text)
        self.assertNotIn("subagent_spawn", text)

    def test_a_provider_that_never_answered_says_waiting_may_help(self):
        from yvsai.core import child

        text = child._refusal_report(
            self.spec(provider="sub"),
            _verdict(kind="transport", retryable=True, status=0),
        )
        self.assertIn("did not answer", text)

    def test_a_long_reason_is_cut_to_a_line(self):
        from yvsai.core import child

        text = child._refusal_report(
            self.spec(provider="sub"),
            _verdict(detail="x" * 5000 + "\n\nmore"),
        )
        self.assertLess(len(text), 1500)


if __name__ == "__main__":
    unittest.main()
