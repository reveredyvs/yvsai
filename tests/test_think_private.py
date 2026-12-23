"""A Think row for a thought the provider kept to itself."""

from __future__ import annotations

import re
import sys
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from test_think_rows import (  # noqa: E402
    _ANSI,
    _Turn,
    _call,
    _says,
    _sse,
    _thinks,
)

TOKENS = 219


def _counted(chunks: list[dict], n: int) -> list[dict]:
    """`chunks` with the last one's usage carrying the provider's own reasoning
    count, as the proxy sends it."""
    out = [dict(c) for c in chunks]
    last = out[-1]
    usage = dict(last.get("usage") or {})
    usage["completion_tokens_details"] = {"reasoning_tokens": n}
    last["usage"] = usage
    return out


def _private_stub(rounds: int, *, answer: int = TOKENS, text: str = ""):
    """`rounds` tool rounds, each reasoning privately, then an answer that
    reasoned `answer` tokens (0: not at all)."""

    class _H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            import json

            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msgs = json.loads(raw or b"{}").get("messages") or []
            done = sum(1 for m in msgs if m.get("role") == "tool")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if done < rounds:
                chunks = _thinks(text) + _counted(
                    _call(done + 1, "alpha_echo"), TOKENS + done
                )
            else:
                chunks = _thinks(text) + _says("four")
                if answer:
                    chunks = _counted(chunks, answer)
            self.wfile.write(_sse(chunks))

        def log_message(self, *a):
            """Silence."""

    return _H


class _Private(_Turn):
    def go(self, **kw):
        # The echo tool registered whatever the stub calls; the plan
        # itself is the stub's.
        return self.run_turn([("", "alpha_echo")], **kw)

    def private_rows(self):
        return [r for r in self.think_rows() if "thought privately" in r]

    def answer_at(self) -> int:
        lines = [_ANSI.sub("", ln) for ln in self.tr._compose().split("\n")]
        return next(i for i, ln in enumerate(lines) if "▎" in ln)

    def think_at(self) -> list[int]:
        lines = [_ANSI.sub("", ln) for ln in self.tr._compose().split("\n")]
        return [i for i, ln in enumerate(lines) if "┆ ✵ Think" in ln]


class ARoundThatThoughtPrivately(_Private):
    def test_draws_a_think_row_with_the_providers_count(self):
        self.go(handler=_private_stub(1, answer=0))
        got = self.private_rows()
        self.assertEqual(len(got), 1, "\n".join(self.rows()))
        self.assertIn(f"thought privately · {TOKENS} tokens", got[0])
        self.assertRegex(got[0], r"\d+\.\d+s ⋯")

    def test_the_row_stands_above_the_call_it_came_before(self):
        self.go(handler=_private_stub(2, answer=0))
        rows = self.rows()
        verbs = [
            "Think" if "✵" in r else "call" for r in rows if "Turn" not in r
        ]
        self.assertEqual(verbs, ["Think", "call", "Think", "call"], rows)
        self.assertIn(f"{TOKENS + 1} tokens", self.private_rows()[1])

    def test_it_is_a_reasoning_block_that_opens_to_one_line(self):
        from yvsai.ui import render

        self.go(handler=_private_stub(1, answer=0))
        (blk,) = self.thoughts()
        self.assertTrue(blk.collapsed)
        body = " ".join(_ANSI.sub("", ln) for ln in blk.lines).split()
        self.assertEqual(" ".join(body), render.PRIVATE_THOUGHT)
        self.assertEqual(
            render.PRIVATE_THOUGHT,
            "the provider did not send the thinking text; only its size",
        )
        # A click opens it, the same toggle every fold answers.
        self.tr.toggle(blk)
        self.assertIn(
            "the provider did not send",
            _ANSI.sub("", self.tr._compose()),
        )

    def test_it_redraws_at_a_new_width(self):
        from yvsai.ui import render

        self.go(handler=_private_stub(1, answer=0))
        (blk,) = self.thoughts()
        self.assertIn(blk.anchor, self.tr.sources)
        self.tr.rebake(
            60,
            lambda row, w: render.rebake_row(row, self.session.t, w),
            lambda src, w, kind: render.rebake_body(
                src, self.session.t, w, kind
            ),
        )
        (row,) = self.private_rows()
        self.assertEqual(render.visible_len(row.rstrip()), 60, row)
        self.assertIn(f"{TOKENS} tokens", row)


class ANumberOnlyWhereTheProviderCountedIt(unittest.TestCase):
    def test_an_estimate_is_no_number(self):
        from yvsai.ui import render

        row = render.private_think_fog(57, counted=False, elapsed=1.0)
        self.assertEqual(row.arg, "thought privately")
        row = render.private_think_fog(57, counted=True, elapsed=1.0)
        self.assertEqual(row.arg, "thought privately · 57 tokens")
        self.assertEqual(row.result, "1.0s ⋯")

    def test_one_token_is_singular(self):
        from yvsai.ui import render

        row = render.private_think_fog(1, counted=True, elapsed=0.2)
        self.assertEqual(row.arg, "thought privately · 1 token")


class AnAnswerThatThoughtPrivately(_Private):
    def test_the_row_stands_above_the_answer(self):
        self.go(handler=_private_stub(0), settings={"think": "low"})
        self.assertEqual(len(self.private_rows()), 1, self.rows())
        (at,) = self.think_at()
        self.assertLess(at, self.answer_at())

    def test_after_a_private_round_the_answer_gets_its_slot_too(self):
        self.go(handler=_private_stub(1))
        ats = self.think_at()
        self.assertEqual(len(ats), 2, self.rows())
        self.assertLess(ats[-1], self.answer_at())

    def test_a_slot_with_no_thought_in_it_leaves_no_row(self):
        self.go(handler=_private_stub(0, answer=0), settings={"think": "low"})
        with_slot = _ANSI.sub("", self.tr._compose())
        self.assertEqual(self.think_rows(), [])
        self.go(handler=_private_stub(0, answer=0))
        without = _ANSI.sub("", self.tr._compose())
        self.assertEqual(
            re.sub(r"\d+\.\d+s", "Xs", with_slot),
            re.sub(r"\d+\.\d+s", "Xs", without),
        )


class AThoughtWithTextIsTheOrdinaryRow(_Private):
    def test_one_row_with_its_sentence_and_no_private_one(self):
        self.go(
            handler=_private_stub(1, answer=0, text="Check it first.\n"),
        )
        got = self.think_rows()
        self.assertEqual(len(got), 2, self.rows())
        self.assertFalse(self.private_rows(), got)
        self.assertIn("Check it first", got[0])

    def test_no_reasoning_at_all_draws_no_row(self):
        self.go(handler=_private_stub(0, answer=0))
        self.assertEqual(self.think_rows(), [])
        self.assertEqual(self.thoughts(), [])


class AChildDrawsNothing(_Private):
    def test_a_headless_turn_still_answers(self):
        self.go(handler=_private_stub(1), view=False)
        self.assertEqual(self.thoughts(), [])
        self.assertIn("four", self.session.history[-1].content)


if __name__ == "__main__":
    unittest.main()
