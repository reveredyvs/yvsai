"""A child, end to end, as a real process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BODIES: list[dict] = []
WRITE_TARGET = ""  # set in setUpClass, inside the temp home
ART: dict = {"inbox": [], "report": ""}
# What the stub answers the self-review check-turn with. "done" → the gate
# passes; "more" → it never passes (the loop-bound test).
REVIEW_MODE = "done"
REVIEW_SEEN = 0  # how many self-review turns the stub has answered


def _text_chunks(text: str) -> list[dict]:
    """The two SSE chunks for a plain text answer: the text, then the stop."""
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        },
    ]


def _tool_call_chunks(call_id: str, name: str, arguments: str) -> list[dict]:
    """The two SSE chunks for one tool call: the call, then the stop."""
    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": arguments,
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
                {"delta": {}, "finish_reason": "tool_calls", "index": 0}
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        },
    ]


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
        BODIES.append(body)
        msgs = body.get("messages", [])
        # Content-driven, not count-driven: the child now runs extra
        # rounds (mark-todos-done, the self-review check-turn)
        from yvsai.core.child import _REVIEW_MARKER

        is_review = any(
            _REVIEW_MARKER.lower() in str(m.get("content", "")).lower()
            for m in msgs
        )
        made = sum(
            1
            for m in msgs
            if m.get("role") == "assistant" and m.get("tool_calls")
        )
        if is_review:
            # The done gate's check-turn.
            global REVIEW_SEEN
            REVIEW_SEEN += 1
            if REVIEW_MODE == "more":
                text = "MORE: needs more detail"
            elif REVIEW_MODE == "blocked":
                text = "BLOCKED: I need the staging password"
            elif REVIEW_MODE == "blocked_once":
                # Blocked first, then DONE
                text = (
                    "BLOCKED: I need the staging password"
                    if REVIEW_SEEN == 1
                    else "DONE"
                )
            else:
                text = "DONE"
            chunks = _text_chunks(text)
        elif made == 0:
            # PLAN. The plan-gate blocks acting tools until a todo
            # exists, so the first move is the todo.
            targs = json.dumps(
                {
                    "items": [
                        {"text": "read parse.py", "state": "doing"},
                        {"text": "report why it is slow", "state": "pending"},
                    ]
                }
            )
            chunks = _tool_call_chunks("t1", "todo", targs)
        elif made == 1:
            # ACT. Every earlier stub returned prose, so no child
            # in the suite dispatched anything.
            args = json.dumps({"path": WRITE_TARGET, "content": "hello"})
            chunks = _tool_call_chunks("c1", "write_file", args)
        elif made == 2:
            # Mark the plan done: the done gate needs every todo
            # item checked.
            dargs = json.dumps(
                {
                    "items": [
                        {"text": "read parse.py", "state": "done"},
                        {"text": "report why it is slow", "state": "done"},
                    ]
                }
            )
            chunks = _tool_call_chunks("t2", "todo", dargs)
        else:
            chunks = _text_chunks("the parser is slow")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for c in chunks:
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class AChildRunsAndReportsBack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        BODIES.clear()
        global REVIEW_MODE, REVIEW_SEEN
        REVIEW_MODE = "done"  # this class exercises the gate passing
        REVIEW_SEEN = 0
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp()
        global WRITE_TARGET
        WRITE_TARGET = str(Path(cls.home) / "work" / "out.txt")
        Path(cls.home, "work").mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["PYTHONPATH"] = str(ROOT / "src")
        cls.env = env

        # A provider the child will find and use. Written the way the
        # app writes it, so the child reads it the way the app reads
        # it.
        from yvsai import paths
        from yvsai.store import config_io

        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = cls.home
        import importlib

        importlib.reload(paths)
        # No linger: the suite should not wait a minute for a child to
        # give up on a follow-up nobody is going to send.
        pass  # a reported child saves and exits; nothing to shorten
        cls.scope = str(Path(cls.home) / "scope-only")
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
        # Seed one skill and one memory note.
        skdir = paths.skills_dir() / "seeded-skill"
        skdir.mkdir(parents=True, exist_ok=True)
        (skdir / "SKILL.md").write_text(
            "---\nname: seeded-skill\n"
            "description: SEEDED-SKILL-MARKER how this user wants it done\n"
            "---\n\nbody\n"
        )
        # Seed a page into the global pages store (always in scope, so
        # a child in any cwd picks it up).
        from yvsai.store.pages import Page, PageStore

        PageStore(paths.global_memory_dir()).write(
            Page(
                kind="fact",
                tier="durable",
                body="SEEDED-MEMORY-MARKER the parser cache lives in "
                "src/parse.py",
            ),
            name="seeded",
        )
        from yvsai.core import agents

        importlib.reload(agents)
        cls.agents = agents
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.kid = agents.create(
            goal="find out why the parser is slow",
            parent=cls.root.id,
            depth=1,
            context="src/parse.py, about 400 lines",
            scope=cls.scope,
            yolo=True,  # inherited from a parent in /yolo
        )
        # No key needed: the stub ignores auth, and this keeps it
        # offline.
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--child", cls.kid.id],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(ROOT),
        )
        cls.out = cls.proc.communicate(timeout=180)[0].decode(
            "utf-8", "replace"
        )
        ART["inbox"] = agents.take_inbox(cls.root.id)
        ART["report"] = ART["inbox"][0]["text"] if ART["inbox"] else ""
        # YVSAI_HOME stays pointed at the temp root for the whole
        # class.
        cls._prev_home = prev

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.kill()
        except Exception:
            pass
        cls.httpd.shutdown()
        if getattr(cls, "_prev_home", None):
            os.environ["YVSAI_HOME"] = cls._prev_home
        else:
            os.environ.pop("YVSAI_HOME", None)

    def test_it_exited_cleanly(self):
        self.assertEqual(
            self.proc.returncode, 0, f"exit {self.proc.returncode}\n{self.out}"
        )

    def test_no_traceback_reached_stdout(self):
        self.assertNotIn("Traceback", self.out)

    def test_it_actually_called_the_model(self):
        self.assertTrue(BODIES, "the child never sent a request")

    def test_its_prompt_carried_the_goal(self):
        sys_msgs = [
            m["content"]
            for b in BODIES
            for m in b.get("messages", [])
            if m.get("role") == "system"
        ]
        self.assertTrue(
            any("why the parser is slow" in str(c) for c in sys_msgs),
            "the goal never reached the system prompt",
        )

    def test_and_the_context_it_was_given(self):
        sys_msgs = [
            m["content"]
            for b in BODIES
            for m in b.get("messages", [])
            if m.get("role") == "system"
        ]
        self.assertTrue(any("src/parse.py" in str(c) for c in sys_msgs))

    def test_its_task_is_its_parents_words_not_the_users(self):
        """The envelope protocol: the brief is written by the agent that
        started this one, so it rides that agent's envelope and no turn the
        child sends says the user typed it."""
        import re

        sys_text = self._system_text()
        at = sys_text.index("why the parser is slow")
        from tests.envelopes import opening_at, tier_at

        self.assertEqual(
            tier_at(sys_text, at),
            "agent_message",
            "the task rides no envelope",
        )
        self.assertRegex(opening_at(sys_text, at), r'kind="brief"')
        users = [
            str(m.get("content", ""))
            for b in BODIES
            for m in b.get("messages", [])
            if m.get("role") == "user"
        ]
        self.assertTrue(users)
        for text in users:
            self.assertIsNone(
                re.search(r'<user_message_\w+ from="user"', text), text[:200]
            )
        self.assertTrue(
            any(
                "why the parser is slow" in t and "<agent_message_" in t
                for t in users
            ),
            "the first turn is not the parent's brief",
        )

    def _system_text(self) -> str:
        return " ".join(
            str(m.get("content", ""))
            for b in BODIES
            for m in b.get("messages", [])
            if m.get("role") == "system"
        )

    def test_the_minimal_prompt_left_the_expensive_blocks_out(self):
        # The whole reason a child is cheap. The default carries
        # HARNESS, the brief, the skills index and memory.
        self.assertNotIn("session started", self._system_text())

    def test_the_minimal_prompt_carries_skills_and_memory(self):
        sys_msgs = self._system_text()
        self.assertIn("seeded-skill", sys_msgs, "skills index did not reach")
        # By its line in the list: a name and what the page is about,
        # which is what proves the store reached the child.
        self.assertIn(
            "- seeded — ", sys_msgs, "memory did not reach the child"
        )

    def test_a_child_carries_no_screen_block(self):
        sys_msgs = self._system_text()
        self.assertNotIn("## The screen", sys_msgs)
        self.assertNotIn("Private screen:", sys_msgs)

    def test_it_wrote_no_file_nobody_asked_for(self):
        self.assertFalse(
            (self.agents.agent_dir(self.kid.id) / "findings.md").exists()
        )

    def test_the_report_still_carries_the_work(self):
        self.assertIn("the parser is slow", ART["report"])

    def test_it_reported_to_its_parent(self):
        got = ART["inbox"]
        self.assertTrue(got, "the parent's inbox is empty")
        self.assertEqual(got[0]["from"], self.kid.id)
        self.assertIn("the parser is slow", got[0]["text"])

    def test_the_summary_does_not_advertise_a_file(self):
        self.assertNotIn("findings", ART["report"].lower())

    def test_the_row_carries_what_the_runtime_observed(self):
        meta = ART["inbox"][0].get("meta") or {}
        self.assertEqual(meta.get("status"), "done", meta)
        self.assertIsInstance(meta.get("calls"), int)
        self.assertGreaterEqual(meta["calls"], 1, meta)
        self.assertIn("files", meta)
        self.assertTrue(meta.get("elapsed"), meta)

    def test_it_ended_waiting_for_more(self):
        st = self.agents.read_status(self.kid.id)
        self.assertEqual(st.get("state"), "waiting")
        self.assertTrue(self.agents.asleep(st))

    def test_it_self_reviewed_before_finishing(self):
        # The done gate runs a check-turn before the report.
        from yvsai.core.child import _REVIEW_MARKER

        sent = any(
            _REVIEW_MARKER.lower() in str(m.get("content", "")).lower()
            for b in BODIES
            for m in b.get("messages", [])
        )
        self.assertTrue(sent, "the child never ran a self-review")

    def test_it_reported_done(self):
        # The gate passed (REVIEW_MODE='done'), so the status records
        # done.
        self.assertTrue(self.agents.read_status(self.kid.id).get("done"))

    def test_the_report_did_not_say_partial(self):
        # The happy path must not carry the not-done banner.
        self.assertNotIn("not fully done", ART["report"].lower())

    def test_it_wrote_a_manifest_floor(self):
        # The runtime writes the record from stamps to the AGENT dir
        # (not the project). Accurate without the model being asked to
        # save anything.
        import json as _json

        mf = self.agents.manifest_file(self.kid.id)
        self.assertTrue(mf.exists(), "no manifest.json floor")
        m = _json.loads(mf.read_text())
        self.assertTrue(m["done"])
        self.assertIn("the parser is slow", m["summary"])
        self.assertIn(WRITE_TARGET, m["files_touched"])
        self.assertTrue(self.agents.result_file(self.kid.id).exists())

    def test_the_manifest_floor_is_not_in_the_working_directory(self):
        self.assertFalse((ROOT / "manifest.json").exists())
        self.assertFalse((ROOT / "result.md").exists())

    def test_the_status_counted_its_turns(self):
        self.assertGreaterEqual(
            self.agents.read_status(self.kid.id).get("turns", 0), 1
        )

    def test_nothing_was_written_to_the_working_directory(self):
        self.assertFalse((ROOT / "findings.md").exists())
        self.assertFalse((ROOT / "spec.json").exists())


if __name__ == "__main__":
    unittest.main()


class TheDecidedFeaturesAreActuallyWired(AChildRunsAndReportsBack):
    """Everything the spawn schema promises, asserted against what ran."""

    def test_the_child_really_dispatched_a_tool(self):
        roles = [m.get("role") for b in BODIES for m in b.get("messages", [])]
        self.assertIn("tool", roles, "no tool result ever went back")

    def test_it_planned_before_it_acted(self):
        # The plan-gate blocks acting tools until a todo exists, so a
        # child's first move is the todo.
        names = [
            (c.get("function") or {}).get("name")
            for b in BODIES
            for m in b.get("messages", [])
            for c in (m.get("tool_calls") or [])
        ]
        self.assertIn("todo", names, "the child never wrote its plan")
        self.assertIn("write_file", names)
        self.assertLess(
            names.index("todo"),
            names.index("write_file"),
            "the child acted before it planned",
        )

    def test_and_the_file_exists(self):
        self.assertTrue(Path(WRITE_TARGET).exists(), WRITE_TARGET)

    def test_the_write_was_recorded_against_this_agent(self):
        rows = self.agents._read_json(self.agents.writes_file(), {})
        self.assertTrue(
            any(v.get("agent") == self.kid.id for v in rows.values()),
            f"note_write never ran: {rows}",
        )

    def test_a_write_outside_the_scope_is_reported(self):
        got = self.agents.read_status(self.kid.id)
        notes = " ".join(got.get("notes") or [])
        self.assertIn("outside the working directory", notes, got)

    def test_the_turns_are_recorded_one_line_each(self):
        # subagent_status(turns=N) reads this.
        recent = self.agents.read_status(self.kid.id).get("recent")
        self.assertTrue(recent, "nothing recorded per turn")
        self.assertTrue(any("turn 1" in r for r in recent))

    def test_inherited_yolo_meant_no_approval_was_filed(self):
        # The child wrote a file under an inherited /yolo.
        self.assertEqual(self.agents.pending_approvals(), [])

    def test_it_did_not_rewrite_the_shared_provider_config(self):
        # A child pinning its own model must not edit the endpoint the
        # rest of the machine uses.
        from yvsai.store import config_io
        from yvsai import paths

        cfg = config_io.load(paths.providers_file())
        self.assertEqual(cfg["stub"]["model"], "stub")


class AChildRunsUnderASession(AChildRunsAndReportsBack):
    """The whole flow again, but with YVSAI_SESSION set."""

    SESSION_UUID = "child-session-uuid-abcdef"

    @classmethod
    def setUpClass(cls):
        os.environ["YVSAI_SESSION"] = cls.SESSION_UUID
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        os.environ.pop("YVSAI_SESSION", None)

    def test_the_tree_lives_under_the_session_directory(self):
        mf = self.agents.manifest_file(self.kid.id)
        self.assertIn(self.SESSION_UUID, str(mf), mf)
        self.assertTrue(mf.exists(), "manifest not under the session dir")

    def test_it_still_reported_under_the_session(self):
        self.assertIn("the parser is slow", ART["report"])


class TheDoneGateIsBounded(unittest.TestCase):
    """A self-review that never passes must not loop forever."""

    @classmethod
    def setUpClass(cls):
        BODIES.clear()
        global REVIEW_MODE, REVIEW_SEEN
        REVIEW_MODE = "more"  # the gate never passes on its own
        REVIEW_SEEN = 0
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp()
        global WRITE_TARGET
        WRITE_TARGET = str(Path(cls.home) / "work" / "out.txt")
        Path(cls.home, "work").mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["PYTHONPATH"] = str(ROOT / "src")

        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = cls.home
        import importlib

        from yvsai import paths
        from yvsai.store import config_io

        importlib.reload(paths)
        pass  # a reported child saves and exits; nothing to shorten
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
        from yvsai.core import agents

        importlib.reload(agents)
        cls.agents = agents
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.kid = agents.create(
            goal="prove a thing that cannot be proven",
            parent=cls.root.id,
            depth=1,
            yolo=True,  # else the write_file round blocks on an absent parent
        )
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--child", cls.kid.id],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(ROOT),
        )
        try:
            cls.out = cls.proc.communicate(timeout=60)[0].decode(
                "utf-8", "replace"
            )
            cls.timed_out = False
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.out = cls.proc.communicate()[0].decode("utf-8", "replace")
            cls.timed_out = True
        cls.inbox = agents.take_inbox(cls.root.id)
        cls.report = cls.inbox[0]["text"] if cls.inbox else ""
        cls._prev_home = prev

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.kill()
        except Exception:
            pass
        cls.httpd.shutdown()
        global REVIEW_MODE
        REVIEW_MODE = "done"
        if getattr(cls, "_prev_home", None):
            os.environ["YVSAI_HOME"] = cls._prev_home
        else:
            os.environ.pop("YVSAI_HOME", None)

    def test_it_did_not_loop_forever(self):
        self.assertFalse(self.timed_out, "the done gate never released")
        self.assertEqual(self.proc.returncode, 0, self.out)

    def test_it_released_after_a_bounded_number_of_reviews(self):
        self.assertLess(
            len(BODIES), 12, f"{len(BODIES)} requests — unbounded?"
        )

    def test_it_reported_a_partial_result_not_a_met_goal(self):
        self.assertIn("not fully done", self.report.lower(), self.report)
        self.assertFalse(self.agents.read_status(self.kid.id).get("done"))

    def test_it_still_ended_waiting_not_failed(self):
        st = self.agents.read_status(self.kid.id)
        self.assertEqual(st.get("state"), "waiting")
        self.assertTrue(self.agents.asleep(st))


class TheBlockedPathAsksTheParent(unittest.TestCase):
    """A child that needs an answer only the parent can give asks the parent,
    holds its context, and resumes on the reply."""

    @classmethod
    def setUpClass(cls):
        BODIES.clear()
        global REVIEW_MODE, REVIEW_SEEN
        REVIEW_MODE = "blocked_once"
        REVIEW_SEEN = 0
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

        cls.home = tempfile.mkdtemp()
        global WRITE_TARGET
        WRITE_TARGET = str(Path(cls.home) / "work" / "out.txt")
        Path(cls.home, "work").mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["YVSAI_HOME"] = cls.home
        env["PYTHONPATH"] = str(ROOT / "src")

        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = cls.home
        import importlib

        from yvsai import paths
        from yvsai.store import config_io

        importlib.reload(paths)
        # No follow-up linger (exit promptly after the final report),
        # but a generous blocked window so the watcher has time to
        # answer.
        config_io.save(
            paths.settings_file(),
            {"agent_linger": 0, "agent_blocked_linger": 30},
        )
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
        from yvsai.core import agents

        importlib.reload(agents)
        cls.agents = agents
        cls.root = agents.create(goal="the main conversation", depth=0)
        cls.kid = agents.create(
            goal="deploy to staging",
            parent=cls.root.id,
            depth=1,
            yolo=True,
        )

        cls.answered = False

        def _play_parent():
            import time as _t

            for _ in range(600):
                st = agents.read_status(cls.kid.id)
                if st.get("state") == "blocked":
                    agents.send(
                        cls.root.id, cls.kid.id, "the password is hunter2"
                    )
                    cls.answered = True
                    return
                if st.get("state") in ("finished", "failed"):
                    return
                _t.sleep(0.05)

        watcher = threading.Thread(target=_play_parent, daemon=True)
        watcher.start()

        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--child", cls.kid.id],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(ROOT),
        )
        try:
            cls.out = cls.proc.communicate(timeout=60)[0].decode(
                "utf-8", "replace"
            )
            cls.timed_out = False
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.out = cls.proc.communicate()[0].decode("utf-8", "replace")
            cls.timed_out = True
        watcher.join(timeout=2)
        # Everything the parent received, in order: the blocked
        # question, then the resumed final report.
        cls.inbox = agents.take_inbox(cls.root.id)
        cls.texts = [m["text"] for m in cls.inbox]
        cls._prev_home = prev

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.kill()
        except Exception:
            pass
        cls.httpd.shutdown()
        global REVIEW_MODE, REVIEW_SEEN
        REVIEW_MODE = "done"
        REVIEW_SEEN = 0
        if getattr(cls, "_prev_home", None):
            os.environ["YVSAI_HOME"] = cls._prev_home
        else:
            os.environ.pop("YVSAI_HOME", None)

    def test_it_reached_the_blocked_state_and_was_answered(self):
        self.assertFalse(self.timed_out, self.out)
        self.assertTrue(self.answered, "the child never reached 'blocked'")

    def test_it_asked_the_parent_holding_its_context(self):
        blocked = [t for t in self.texts if "blocked" in t.lower()]
        self.assertTrue(blocked, self.texts)
        self.assertIn("password", blocked[0].lower())

    def test_it_resumed_and_finished_after_the_reply(self):
        self.assertTrue(
            any("the parser is slow" in t for t in self.texts), self.texts
        )
        st = self.agents.read_status(self.kid.id)
        self.assertEqual(st.get("state"), "waiting")
        self.assertTrue(self.agents.asleep(st))
        self.assertTrue(st.get("done"))
