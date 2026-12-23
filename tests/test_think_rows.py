from __future__ import annotations

import json
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.registry import Tool as _Tool  # noqa: E402

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

ROUNDS = 3


def _sse(chunks: list[dict]) -> bytes:
    body = b""
    for c in chunks:
        body += b"data: " + json.dumps(c).encode() + b"\n\n"
    return body + b"data: [DONE]\n\n"


def _thinks(text: str, pieces: int = 1) -> list[dict]:
    """`text` as reasoning, in `pieces` chunks of one stream."""
    if not text:
        return []
    step = max(1, len(text) // pieces)
    return [
        {
            "choices": [
                {
                    "delta": {"reasoning_content": text[i : i + step]},
                    "index": 0,
                }
            ]
        }
        for i in range(0, len(text), step)
    ]


def _call(n: int, tool: str) -> list[dict]:
    return [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": f"c_{n}",
                                "function": {
                                    "name": tool,
                                    "arguments": '{"expression": "2+2"}',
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


def _says(text: str) -> list[dict]:
    return [
        {"choices": [{"delta": {"content": text}, "index": 0}]},
        {
            "choices": [{"delta": {}, "finish_reason": "stop", "index": 0}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        },
    ]


def said(n: int) -> str:
    return f"Round {n}: I will work out two plus two.\n"


ANSWER_THOUGHT = "Now I can answer.\n"


class _Echo(_Tool):
    """A tool with no side effects at all, registered for this test."""

    read_only = True
    parameters = {
        "type": "object",
        "properties": {"expression": {"type": "string", "description": "x"}},
        "required": ["expression"],
    }

    def __init__(self, name: str) -> None:
        self.name = name
        self.description = "Echo an expression back. For tests."

    def run(self, expression: str = "") -> str:
        if self.name.startswith("fail"):
            return "error: this one always fails"
        return f"ok: {expression}"


def _register_tools(case, names):
    """Put the echo tools in the real registry, and take them out again."""
    from yvsai.tools.registry import registry

    had = dict(registry.tools)
    was_on = registry.tools_enabled
    registry.tools_enabled = True
    for n in set(names):
        registry.add_tool(_Echo(n))

    def restore():
        registry.tools.clear()
        registry.tools.update(had)
        registry.tools_enabled = was_on

    case.addCleanup(restore)


def _stub_for(plan: list[tuple[str, str]], answer_thought, pieces):
    """A handler that walks `plan`, a (thought, tool) per round, then answers."""

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                msgs = json.loads(raw or b"{}").get("messages") or []
            except ValueError:
                msgs = []
            done = sum(1 for m in msgs if m.get("role") == "tool")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if done < len(plan):
                thought, tool = plan[done]
                chunks = _thinks(thought, pieces) + _call(done + 1, tool)
            else:
                chunks = _thinks(answer_thought, pieces) + _says("four")
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


EMPTY_THOUGHT_S = 1.2


def _recovery_stub():
    """A thought and nothing after it, then a thought and an answer."""

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            text = raw.decode("utf-8", "replace")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if 'kind=\\"thought_only\\"' in text:
                chunks = _thinks("Say it this time.\n") + _says("four")
            else:
                first = _thinks("Weighing it up ")
                self.wfile.write(_sse(first)[: -len(b"data: [DONE]\n\n")])
                self.wfile.flush()
                time.sleep(EMPTY_THOUGHT_S)
                chunks = _thinks("at length.\n") + [
                    {
                        "choices": [
                            {
                                "delta": {},
                                "finish_reason": "stop",
                                "index": 0,
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 9,
                            "completion_tokens": 40,
                        },
                    }
                ]
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Turn(unittest.TestCase):
    """One real turn, rendered into a real Transcript."""

    def run_turn(
        self,
        plan,
        answer_thought=ANSWER_THOUGHT,
        pieces=1,
        handler=None,
        settings=None,
        view=True,
        activity=None,
    ):
        from yvsai.core.client import ChatClient
        from yvsai.core.session import Session
        from yvsai.ui import adapters, render, theme
        from yvsai.ui.screen import Transcript

        _register_tools(self, [tool for _, tool in plan])
        h = handler or _stub_for(plan, answer_thought, pieces)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        prev = (render._width_hook, render._sink, render._transcript)
        self.addCleanup(render.set_transcript, prev[2])
        self.addCleanup(render.set_sink, prev[1])
        self.addCleanup(render.set_width_hook, prev[0])

        tr = Transcript()
        render.set_width_hook(lambda: 100)
        render.set_sink(tr)
        render.set_transcript(tr)
        render.end_batch()
        render._prev_group = None
        self.addCleanup(render.end_batch)

        s = Session()
        s.theme = theme.get("fool")
        if view:
            s.view = adapters.TranscriptView(tr)
        s.settings.update(settings or {})
        if activity is not None:
            s._activity = activity
        s.client = ChatClient(f"http://127.0.0.1:{srv.server_address[1]}/v1")
        s.srv.state.running = True
        # The user's line and the footer are the Repl's to draw, either
        # side of `_send`; drawn here the same way, so the band is the
        # one a terminal closes
        render.user_line("what is two plus two", s.t)
        s._send("what is two plus two")
        if (acc := getattr(s, "_turn_stats", None)) is not None:
            render.turn_footer(s.t, acc)
        self.tr, self.session = tr, s
        return tr

    def rows(self):
        out = []
        for line in self.tr._compose().split("\n"):
            bare = _ANSI.sub("", line)
            if "┆" in bare:
                out.append(bare)
        return out

    def think_rows(self):
        return [r for r in self.rows() if "✵" in r]

    def call_rows(self):
        return [r for r in self.rows() if "✵" not in r and "Turn" not in r]

    def thoughts(self):
        return [b for b in self.tr.blocks.values() if b.kind == "reasoning"]


def plain(rounds=ROUNDS, tool="alpha_echo"):
    return [(said(n), tool) for n in range(1, rounds + 1)]


def failing():
    return [
        (said(1), "alpha_echo"),
        (said(2), "fail_echo"),
        (said(3), "alpha_echo"),
    ]


class ARowForEveryThought(_Turn):
    def test_each_round_that_thinks_draws_its_own_row(self):
        # Three tool rounds and the answering round, each with a
        # thought.
        self.run_turn(plain())
        got = self.think_rows()
        self.assertEqual(
            len(got), ROUNDS + 1, " | ".join(r.strip() for r in got)
        )

    def test_each_row_names_its_own_round(self):
        # The first sentence of THAT round's thought: what the model
        # decided at that point, not what it decided at the start.
        self.run_turn(plain())
        got = self.think_rows()
        for n in range(1, ROUNDS + 1):
            self.assertIn(f"Round {n}", got[n - 1])
        self.assertIn("Now I can answer", got[ROUNDS])

    def test_the_rows_sit_between_the_calls_in_order(self):
        # The point of the ask: the row is where the thought happened.
        self.run_turn(plain())
        kinds = [
            "think" if "✵" in r else "turn" if "Turn" in r else "call"
            for r in self.rows()
        ]
        self.assertEqual(
            kinds,
            ["think", "call"] * ROUNDS + ["think", "turn"],
            "\n".join(self.rows()),
        )

    def test_each_fold_opens_its_own_round_and_no_other(self):
        # A click or ^R opens a round's own reasoning, never the
        # turn's.
        self.run_turn(plain())
        blocks = self.thoughts()
        self.assertEqual(len(blocks), ROUNDS + 1)
        for n, b in enumerate(blocks[:ROUNDS], start=1):
            body = " ".join(_ANSI.sub("", ln) for ln in b.lines)
            self.assertIn(f"Round {n}", body)
            for k in range(1, ROUNDS + 1):
                if k != n:
                    self.assertNotIn(f"Round {k}", body, f"{n} holds {k}")

    def test_each_row_carries_a_duration(self):
        self.run_turn(plain())
        for r in self.think_rows():
            self.assertRegex(r, r"\d+\.\d+s ⋯")

    def test_a_thought_in_many_pieces_is_one_row(self):
        # A stream sends a thought in as many chunks as it likes; the
        # row is for the thought, so it is one row and the whole
        # sentence.
        self.run_turn(plain(), pieces=6)
        got = self.think_rows()
        self.assertEqual(len(got), ROUNDS + 1)
        self.assertIn("Round 1: I will work out two plus two.", got[0])


class TheCounterMovesWhileItThinks(_Turn):
    """The down count is the answer's chunks and the thought's tokens."""

    def test_thinking_moves_the_down_count(self):
        from yvsai.core.view import NullActivity

        thought = "I am working out a careful plan for this. " * 40
        counted = NullActivity()
        self.run_turn(
            [(thought, "alpha_echo")], answer_thought="", activity=counted
        )
        self.assertGreaterEqual(counted.tokens, len(thought) // 4)

    def test_a_turn_with_no_thought_counts_as_before(self):
        from yvsai.core.view import NullActivity

        counted = NullActivity()
        self.run_turn(
            [("", "alpha_echo")], answer_thought="", activity=counted
        )
        self.assertLess(counted.tokens, 40)


class AThoughtFoldsIntoTheStepItIsIn(_Turn):
    """Driven through a real `_send` in the steps feed: round 1's thought has
    no step before it and stands as its own Think row."""

    def test_later_thoughts_fold_into_the_running_step(self):
        from unittest import mock

        from yvsai.ui import steps

        steps.reset()
        steps.set_mode_reader(lambda: "steps")
        self.addCleanup(steps.reset)
        self.addCleanup(steps.set_mode_reader, lambda: "calls")
        open_when_thinking = []
        real = steps.thinking

        def spy():
            was = steps._step is not None
            open_when_thinking.append(was)
            took = real()
            self.assertEqual(took, was)
            self.assertEqual(steps._step is not None, was)
            return took

        with mock.patch.object(steps, "thinking", spy):
            self.run_turn(plain(rounds=2, tool="read_file"))
        self.assertEqual(open_when_thinking[0], False)
        self.assertIn(True, open_when_thinking[1:])
        stepped = [b for b in self.tr.blocks.values() if b.kind == "step"]
        self.assertEqual(len(stepped), 1)
        # Taken into the step, a thought is the step's child and no
        # longer a block of the transcript's own.
        inside = [
            c
            for c in stepped[0].source.children()
            if c.kind == "reasoning" and c.parent is stepped[0]
        ]
        self.assertEqual(len(self.thoughts()), 1)
        self.assertGreaterEqual(len(inside), 1)


class EachRowRedrawsAtANewWidth(_Turn):
    def test_every_row_is_remembered(self):
        from yvsai.ui import fog

        self.run_turn(plain())
        for b in self.thoughts():
            row = self.tr.sources.get(b.anchor)
            self.assertIsInstance(row, fog.Row, f"block at {b.anchor}")
        args = [self.tr.sources[b.anchor].arg for b in self.thoughts()]
        for n in range(1, ROUNDS + 1):
            self.assertIn(f"Round {n}", args[n - 1])

    def test_a_rebake_moves_every_row_to_the_new_edge(self):
        from yvsai.ui import render

        self.run_turn(plain())
        self.tr.rebake(
            60,
            lambda row, w: render.rebake_row(row, self.session.t, w),
            lambda src, w, kind: render.rebake_body(
                src, self.session.t, w, kind
            ),
        )
        got = self.think_rows()
        self.assertEqual(len(got), ROUNDS + 1)
        for r in got:
            self.assertEqual(render.visible_len(r.rstrip()), 60, r)


class AThoughtEndsTheBatch(_Turn):
    def test_the_same_tool_with_a_thought_between_is_a_head_each(self):
        self.run_turn(plain())
        calls = self.call_rows()
        self.assertEqual(
            len(calls), ROUNDS, " | ".join(c.strip() for c in calls)
        )

    def test_calls_with_no_thought_between_still_batch(self):
        plan = [
            (said(1), "alpha_echo"),
            ("", "alpha_echo"),
            ("", "alpha_echo"),
        ]
        self.run_turn(plan, answer_thought="")
        self.assertEqual(len(self.think_rows()), 1)
        calls = self.call_rows()
        self.assertEqual(len(calls), 1, " | ".join(calls))
        self.assertIn("3 calls", calls[0])

    def test_two_different_tools_still_get_their_own_rows(self):
        self.run_turn([(said(1), "alpha_echo"), (said(2), "bravo_echo")])
        self.assertEqual(len(self.call_rows()), 2)

    def test_the_footer_counts_every_call_and_the_failure(self):
        # The counts are the turn's, not the batch's, so more heads
        # must not change what the footer says.
        self.run_turn(failing())
        footer = [r for r in self.rows() if "Turn" in r]
        self.assertEqual(len(footer), 1, self.rows())
        self.assertIn("3 calls", footer[0])
        self.assertIn("1 ✗", footer[0])

    def test_a_failure_lands_under_its_own_round(self):
        self.run_turn(failing())
        rows = self.rows()
        i = next(k for k, r in enumerate(rows) if "Round 2" in r)
        self.assertIn("✗", rows[i + 1], "\n".join(rows))
        self.assertIn("Round 3", rows[i + 2], "\n".join(rows))


class ARoundWithoutAThought(_Turn):
    def test_draws_no_row(self):
        self.run_turn(
            [("", "alpha_echo"), ("", "alpha_echo")], answer_thought=""
        )
        self.assertEqual(self.think_rows(), [])
        self.assertEqual(self.thoughts(), [])

    def test_a_thought_of_nothing_but_blank_lines_draws_no_row(self):
        # A stream may send a newline as reasoning and nothing else.
        # The live row it raised is taken down, and no row with no
        # sentence is left behind.
        self.run_turn(
            [(said(1), "alpha_echo"), ("\n\n", "alpha_echo")],
            answer_thought="",
        )
        self.assertEqual(len(self.think_rows()), 1, self.rows())
        calls = self.call_rows()
        self.assertEqual(len(calls), 1, calls)
        self.assertIn("2 calls", calls[0])


class TheLiveWindowIsPerRound(_Turn):
    def test_stream_thinking_leaves_the_same_band(self):
        self.run_turn(plain())
        off = [re.sub(r"\d+\.\d+s", "Xs", r) for r in self.rows()]
        lines_off = len(self.tr._compose().split("\n"))
        self.run_turn(plain(), settings={"stream_thinking": True})
        on = [re.sub(r"\d+\.\d+s", "Xs", r) for r in self.rows()]
        self.assertEqual(on, off)
        self.assertEqual(len(self.tr._compose().split("\n")), lines_off)


class ARecoveryIsItsOwnRow(_Turn):
    def test_the_re_ask_draws_a_row_that_says_so(self):
        self.run_turn([], handler=_recovery_stub())
        got = self.think_rows()
        self.assertEqual(len(got), 2, "\n".join(self.rows()))
        self.assertIn("Weighing it up", got[0])
        self.assertNotIn("recovered", got[0])
        self.assertIn("Say it this time", got[1])
        self.assertIn("(recovered)", got[1])

    def test_each_row_says_its_own_time(self):
        self.run_turn([], handler=_recovery_stub())
        first, second = self.think_rows()
        took = re.search(r"(\d+\.\d+)s ⋯", first)
        own = re.search(r"(\d+\.\d+)s \(recovered\) ⋯", second)
        self.assertIsNotNone(took, first)
        self.assertIsNotNone(own, second)
        self.assertGreaterEqual(float(took.group(1)), EMPTY_THOUGHT_S - 0.1)
        self.assertLess(float(own.group(1)), EMPTY_THOUGHT_S - 0.1, second)


def _resumed_stub():
    """One reply that thinks, starts its answer, thinks again, and ends."""

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = (
                _thinks("First half of the thought.\n")
                + _says("four")[:1]
                + _thinks("Second half of it.\n")
                + _says("")[1:]
            )
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class AThoughtThatResumesInOneReply(_Turn):
    def test_joins_its_rounds_row_and_leaves_no_live_row(self):
        # The row is the round's: a thought that resumes after the
        # answer began is the same reply's
        self.run_turn([], handler=_resumed_stub())
        got = self.think_rows()
        self.assertEqual(len(got), 1, "\n".join(self.rows()))
        self.assertIn("First half", got[0])
        self.assertFalse(
            [r for r in self.rows() if "Think   …" in r], self.rows()
        )
        (blk,) = self.thoughts()
        body = " ".join(_ANSI.sub("", ln) for ln in blk.lines)
        self.assertIn("First half", body)
        self.assertIn("Second half", body)


class AChildDrawsNothing(_Turn):
    def test_a_headless_turn_of_many_thoughts_runs_to_its_answer(self):
        # The null view's add_block answers None, and a row is
        # remembered only against a block that exists.
        self.run_turn(plain(), view=False)
        self.assertEqual(self.thoughts(), [])
        last = self.session.history[-1]
        self.assertEqual(last.role, "assistant")
        self.assertIn("four", last.content)


if __name__ == "__main__":
    unittest.main()
