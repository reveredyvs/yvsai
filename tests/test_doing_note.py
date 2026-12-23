from __future__ import annotations

import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from test_think_rows import _Echo, _says, _sse  # noqa: E402

LONG = "Checking how the echo tool answers before relying on it for the sum"
SHORT = "Checking the echo"
NOTE = 'kind="doing"'


def _round(n: int, doings: list[str | None]) -> list[dict]:
    """One reply holding a call per entry of `doings`; None sends none."""
    chunks = []
    for j, d in enumerate(doings):
        args = {"expression": "2+2"}
        if d is not None:
            args["doing"] = d
        chunks.append(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": j,
                                    "id": f"c_{n}_{j}",
                                    "function": {
                                        "name": "alpha_echo",
                                        "arguments": json.dumps(args),
                                    },
                                }
                            ]
                        },
                        "index": 0,
                    }
                ]
            }
        )
    chunks.append(
        {
            "choices": [
                {"delta": {}, "finish_reason": "tool_calls", "index": 0}
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 4},
        }
    )
    return chunks


def _stub(plan: list[list[str | None]]):
    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msgs = json.loads(raw or b"{}").get("messages") or []
            done = sum(1 for m in msgs if m.get("role") == "assistant")
            # Rounds are counted by the replies already in the
            # request, since a round holds several tool results.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = (
                _round(done, plan[done]) if done < len(plan) else _says("four")
            )
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Rounds(unittest.TestCase):
    def run_rounds(self, plan):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.tools.registry import registry

        had = dict(registry.tools)
        was_on = registry.tools_enabled
        registry.tools_enabled = True
        registry.add_tool(_Echo("alpha_echo"))

        def restore():
            registry.tools.clear()
            registry.tools.update(had)
            registry.tools_enabled = was_on

        self.addCleanup(restore)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _stub(plan))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        s = Session()
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        s._send("what is two plus two")
        self.session = s
        return [m for m in s.history if m.role == "tool"]

    def noted(self, results) -> list[int]:
        return [i for i, m in enumerate(results) if NOTE in m.content]


class TheNoteItself(unittest.TestCase):
    def test_a_short_one_says_how_many_words_and_the_floor(self):
        from yvsai.core import harness

        note = harness.doing_note(3)
        self.assertIn(NOTE, note)
        self.assertIn("3 words", note)
        self.assertIn("10 or more", note)

    def test_one_word_is_singular(self):
        from yvsai.core import harness

        self.assertIn("1 word,", harness.doing_note(1))

    def test_a_missing_one_says_it_was_missing(self):
        from yvsai.core import harness

        note = harness.doing_note(None)
        self.assertIn(NOTE, note)
        self.assertIn("missing", note)
        self.assertIn("10 or more", note)

    def test_the_floor_is_ten(self):
        from yvsai.core import harness

        self.assertEqual(harness.DOING_WORDS, 10)
        self.assertTrue(harness.doing_short(" ".join(["w"] * 9)))
        self.assertFalse(harness.doing_short(" ".join(["w"] * 10)))
        self.assertTrue(harness.doing_short(""))


class TheModelIsTold(unittest.TestCase):
    def test_the_schema_says_required_and_ten_words(self):
        from yvsai.tools import registry

        self.assertIn("Required", registry.DOING_HELP)
        self.assertIn("10 words or more", registry.DOING_HELP)
        self.assertNotIn("5 to 7", registry.DOING_HELP)

    def test_harness_says_the_same(self):
        from yvsai.core import params

        flat = " ".join(params.HARNESS.split())
        self.assertIn("required", flat)
        self.assertIn("10 words or more", flat)
        self.assertNotIn("5 to 7", flat)


class ARound(_Rounds):
    def test_five_short_calls_are_one_note_on_the_first(self):
        results = self.run_rounds([[SHORT] * 5])
        self.assertEqual(len(results), 5)
        self.assertEqual(self.noted(results), [0])
        self.assertIn("3 words", results[0].content)

    def test_no_note_when_every_one_is_long_enough(self):
        results = self.run_rounds([[LONG, LONG]])
        self.assertEqual(self.noted(results), [])

    def test_the_short_one_carries_it_wherever_it_falls(self):
        results = self.run_rounds([[LONG, SHORT, SHORT]])
        self.assertEqual(self.noted(results), [1])

    def test_a_missing_one_is_said_missing(self):
        results = self.run_rounds([[None]])
        self.assertEqual(self.noted(results), [0])
        self.assertIn("missing", results[0].content)

    def test_once_a_round_not_once_a_turn(self):
        results = self.run_rounds([[SHORT, SHORT], [LONG], [SHORT]])
        self.assertEqual(self.noted(results), [0, 3])

    def test_the_call_still_runs_as_it_was_sent(self):
        results = self.run_rounds([[SHORT]])
        self.assertIn("ok: 2+2", results[0].content)
        self.assertNotIn("BLOCKED", results[0].content)
        # The note follows the tool's own answer, outside its envelope.
        body = results[0].content
        self.assertLess(body.index("ok: 2+2"), body.index(NOTE))
        self.assertRegex(body, re.compile(r"system_note_[0-9a-f]+"))


if __name__ == "__main__":
    unittest.main()
