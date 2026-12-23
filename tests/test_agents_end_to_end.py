"""A parent spawns a real child through the real tool, and gets a report."""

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class _Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = json.dumps({"data": [{"id": "stub"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        chunks = [
            {"choices": [{"delta": {"content": "found three"}, "index": 0}]},
            {
                "choices": [
                    {"delta": {}, "finish_reason": "stop", "index": 0}
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 2},
            },
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class TheWholeLoop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib

        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp()
        cls._prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = cls.home
        os.environ["PYTHONPATH"] = str(ROOT / "src")

        from yvsai import paths
        from yvsai.store import config_io

        importlib.reload(paths)
        pass  # a reported child saves and exits; nothing to shorten
        config_io.save(
            paths.providers_file(),
            {
                "stub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        from yvsai.core import agents
        from yvsai.tools import agent as agent_tools

        importlib.reload(agents)
        importlib.reload(agent_tools)
        cls.agents = agents
        cls.tools = agent_tools

        cls.root = agents.create(goal="the main conversation", depth=0)
        # Put back, not left set.
        cls.addClassCleanup(agents.set_self, agents.me())
        agents.set_self(cls.root)
        cls.result = agent_tools.AgentSpawn().run(
            role="a careful engineer on this repository",
            goal="count the parsers",
            context="src/ has a few",
            done_when="the count is known",
            report="the count in a line",
        )
        kids = agents.children_of(cls.root.id)
        cls.kid = kids[0] if kids else None
        # Wait for it to report and settle on its own.
        deadline = time.time() + 180
        while time.time() < deadline:
            st = agents.read_status(cls.kid.id)
            if st.get("state") in ("finished", "failed") or agents.asleep(st):
                break
            time.sleep(0.3)
        cls.final = agents.read_status(cls.kid.id)
        cls._inbox = agents.take_inbox(cls.root.id)
        cls._report = cls._inbox[0]["text"] if cls._inbox else ""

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

    def test_the_tool_reported_a_start(self):
        self.assertIn("started", self.result)
        self.assertIn(self.kid.id, self.result)

    def test_it_told_the_model_not_to_wait(self):
        """A model that blocks on a background spawn has hung the turn."""
        r = self.result.lower()
        self.assertIn("do not poll", r)
        self.assertIn("do not do the work you just delegated", r)
        self.assertNotIn("end your turn", r)

    def test_the_start_note_is_tagged_as_the_harness(self):
        self.assertTrue(
            self.result.startswith("<system_note_"), self.result[:60]
        )

    def test_a_real_process_ran(self):
        self.assertIsNotNone(self.final.get("pid"))

    def test_it_settled_waiting_for_more(self):
        """Reported, saved and gone, for a message to wake; it ended finished
        before that."""
        self.assertTrue(
            self.agents.asleep(self.final),
            f"{self.final}\n{self.agents.log_file(self.kid.id).read_text()}",
        )

    def test_it_wrote_no_uninvited_file(self):
        self.assertFalse(
            (self.agents.agent_dir(self.kid.id) / "findings.md").exists()
        )

    def test_the_parent_got_the_report(self):
        got = self.__class__._inbox
        self.assertTrue(got, "nothing in the parent's inbox")
        self.assertIn("found three", got[0]["text"])
        self.assertEqual(got[0]["from"], self.kid.id)

    def test_the_report_is_the_deliverable(self):
        self.assertIn("found three", self.__class__._report)

    def test_the_child_could_not_reach_a_grandparent(self):
        # It has no grandparent, but the rule is what matters: a
        # depth-1 agent may address exactly one id.
        self.assertFalse(self.agents.may_message(self.kid.id, "somebody-else"))

    def test_nothing_landed_in_the_working_directory(self):
        for junk in ("findings.md", "spec.json", "status.json"):
            self.assertFalse((ROOT / junk).exists(), junk)


BODIES: list[dict] = []


class _Recording(_Stub):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        try:
            BODIES.append(json.loads(raw))
        except ValueError:
            pass
        self.headers["Content-Length"] = "0"
        chunks = [
            {"choices": [{"delta": {"content": "found three"}, "index": 0}]},
            {
                "choices": [
                    {"delta": {}, "finish_reason": "stop", "index": 0}
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 2},
            },
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class AMessageWakesARealChild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib

        BODIES.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Recording)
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
                "stub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        from yvsai.core import agents
        from yvsai.tools import agent as agent_tools

        importlib.reload(agents)
        importlib.reload(agent_tools)
        cls.agents = agents
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.addClassCleanup(agents.set_self, agents.me())
        agents.set_self(cls.root)
        agent_tools.AgentSpawn().run(
            role="a careful engineer on this repository",
            goal="count the parsers",
            done_when="the count is known",
            report="the count in a line",
        )
        cls.kid = agents.children_of(cls.root.id)[0]
        cls.first = cls._settled()
        cls.first_report = agents.take_inbox(cls.root.id)
        cls.asked = len(BODIES)
        agents.send_any(cls.root.id, cls.kid.id, "and one more thing")
        cls.second = cls._settled(after=cls.first.get("pid"))
        cls.second_report = agents.take_inbox(cls.root.id)
        # And a wake with nothing to carry on from fails, rather than
        # running the goal again from the brief.
        from yvsai.core import agent_state

        cls.before_lost = len(BODIES)
        agent_state.state_file(cls.kid.id).unlink()
        agents.send_any(cls.root.id, cls.kid.id, "a third thing")
        cls.third = cls._settled(after=cls.second.get("pid"))
        cls.third_report = agents.take_inbox(cls.root.id)

    def test_its_report_tells_the_parent_it_waits(self):
        tags = [self.agents.envelope(r) for r in self.first_report]
        self.assertTrue(
            any('then="waiting"' in t for t in tags), tags or self._log()
        )
        failed = " ".join(self.agents.envelope(r) for r in self.third_report)
        self.assertNotIn("then=", failed)

    def test_a_wake_with_its_state_gone_fails_and_says_so(self):
        self.assertEqual(self.third.get("state"), "failed", self._log())
        said = " ".join(r["text"] for r in self.third_report)
        self.assertIn("saved state", said)
        self.assertEqual(len(BODIES), self.before_lost, "it asked the model")

    @classmethod
    def _settled(cls, after=None) -> dict:
        deadline = time.time() + 180
        st: dict = {}
        while time.time() < deadline:
            st = cls.agents.read_status(cls.kid.id)
            moved = after is None or st.get("pid") != after
            if st.get("state") in ("finished", "failed", "died"):
                break
            if moved and cls.agents.asleep(st):
                break
            time.sleep(0.2)
        return st

    @classmethod
    def tearDownClass(cls):
        try:
            cls.agents.kill(cls.kid.id)
        except Exception:  # noqa: BLE001
            pass
        cls.httpd.shutdown()
        if cls._prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = cls._prev

    def _log(self) -> str:
        return self.agents.log_file(self.kid.id).read_text(errors="replace")

    def test_it_reported_and_settled_saved(self):
        self.assertTrue(self.agents.asleep(self.first), self.first)
        self.assertTrue(self.first_report, self._log())

    def test_the_message_woke_it_and_it_settled_again(self):
        self.assertTrue(self.agents.asleep(self.second), self._log())
        self.assertNotEqual(self.second.get("pid"), self.first.get("pid"))
        self.assertTrue(self.second_report, self._log())
        self.assertGreater(
            int(self.second.get("turns") or 0),
            int(self.first.get("turns") or 0),
        )

    def test_its_first_request_awake_carried_the_first_conversation(self):
        awake = [
            b
            for b in BODIES[self.asked :]
            if "and one more thing" in json.dumps(b.get("messages"))
        ]
        self.assertTrue(
            awake, f"no request carried the message\n{self._log()}"
        )
        msgs = awake[0]["messages"]
        at = next(
            i
            for i, m in enumerate(msgs)
            if "and one more thing" in json.dumps(m.get("content"))
        )
        before = [m for m in msgs[:at] if m.get("role") == "assistant"]
        self.assertTrue(
            any("found three" in str(m.get("content")) for m in before),
            "the woken child's request had none of its first life",
        )
        self.assertEqual(msgs[0], BODIES[0]["messages"][0])


FIN_BODIES: list[dict] = []


def _stream(handler, chunks: list[dict]) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Connection", "close")
    handler.end_headers()
    for c in chunks:
        handler.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
        handler.wfile.flush()
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


def _text(t: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": t}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 2},
        },
    ]


class _Finisher(_Stub):
    """A model that does what it is told: answers its task, and once its parent
    has said to finish and the tool is in front of it, calls it."""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        FIN_BODIES.append(body)
        said = json.dumps(body.get("messages") or [])
        names = [t["function"]["name"] for t in body.get("tools") or []]
        if '"agent_finish"' in said:
            _stream(self, _text("Finished; nothing more to do."))
        elif (
            "the work is over, finish now" in said and "agent_finish" in names
        ):
            _stream(
                self,
                [
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "f1",
                                            "type": "function",
                                            "function": {
                                                "name": "agent_finish",
                                                "arguments": "{}",
                                            },
                                        }
                                    ]
                                },
                                "index": 0,
                            }
                        ]
                    },
                    {
                        "choices": [
                            {
                                "delta": {},
                                "finish_reason": "tool_calls",
                                "index": 0,
                            }
                        ],
                        "usage": {"prompt_tokens": 8, "completion_tokens": 2},
                    },
                ],
            )
        else:
            _stream(self, _text("found three"))


class AParentsWordEndsARealChild(unittest.TestCase):
    """A real reading child reports and saves; its parent's message wakes it;
    the request that carries the message offers it `agent_finish`."""

    @classmethod
    def setUpClass(cls):
        import importlib

        FIN_BODIES.clear()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Finisher)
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
                "stub": {
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "model": "stub",
                },
                "_active": "stub",
            },
        )
        from yvsai.core import agents
        from yvsai.tools import agent as agent_tools

        importlib.reload(agents)
        importlib.reload(agent_tools)
        cls.agents = agents
        cls.tools = agent_tools
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.addClassCleanup(agents.set_self, agents.me())
        agents.set_self(cls.root)
        agent_tools.AgentSpawn().run(
            role="a careful engineer on this repository",
            goal="count the parsers",
            done_when="the count is known",
            report="the count in a line",
            access="read",
        )
        cls.kid = agents.children_of(cls.root.id)[0]
        cls.first = AMessageWakesARealChild._settled.__func__(cls)
        cls.first_report = agents.take_inbox(cls.root.id)
        cls.asked = len(FIN_BODIES)
        agents.send_any(
            cls.root.id, cls.kid.id, "the work is over, finish now"
        )
        cls.last = AMessageWakesARealChild._settled.__func__(
            cls, after=cls.first.get("pid")
        )
        cls.last_report = agents.take_inbox(cls.root.id)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.agents.kill(cls.kid.id)
        except Exception:  # noqa: BLE001
            pass
        cls.httpd.shutdown()
        if cls._prev is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = cls._prev

    def _log(self) -> str:
        return self.agents.log_file(self.kid.id).read_text(errors="replace")

    def test_it_first_waited(self):
        self.assertTrue(self.agents.asleep(self.first), self.first)

    def test_the_wake_request_offers_the_finish(self):
        awake = [
            b
            for b in FIN_BODIES[self.asked :]
            if "the work is over" in json.dumps(b.get("messages"))
        ]
        self.assertTrue(awake, self._log())
        names = [t["function"]["name"] for t in awake[0].get("tools") or []]
        self.assertIn("agent_finish", names, self._log())

    def test_it_ended_finished(self):
        self.assertEqual(self.last.get("state"), "finished", self._log())

    def test_its_last_report_does_not_say_it_waits(self):
        self.assertTrue(self.last_report, self._log())
        tags = " ".join(self.agents.envelope(r) for r in self.last_report)
        self.assertNotIn('then="waiting"', tags)
        self.assertIn("Finished", tags)

    def test_nothing_reaches_it_after(self):
        out = self.tools.AgentMessage().run(
            to=self.kid.id, text="one more thing"
        )
        self.assertTrue(str(out).startswith("error"), out)
        self.assertIn("finished", str(out))


if __name__ == "__main__":
    unittest.main()
