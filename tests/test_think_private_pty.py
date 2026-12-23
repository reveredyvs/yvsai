"""A private thought's Think row, read off a real screen in both feeds."""

from __future__ import annotations

import json
import os
import pty
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, ROOT, SEEN, Driver, FeedHandler  # noqa: E402

TOKENS = [219, 340, 57]
READS = [
    {"path": str(ROOT / "pyproject.toml"), "limit": 5},
    {"path": str(ROOT / "Makefile"), "limit": 5},
]
DOING = "Reading the project file and the makefile to see the targets"
ANSWER = "Done. Both files are read."
OPENED = "the provider did not send the thinking text"


class PrivateFeed(FeedHandler):
    """Every reply reports its reasoning and streams none of it."""

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append({"method": "POST", "path": self.path, "body": body})
        msgs = body.get("messages", [])
        done = sum(1 for m in msgs if m.get("role") == "tool")
        task = any(
            m.get("role") == "user" and "do the task" in str(m.get("content"))
            for m in msgs
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(delta, finish=None, usage=None):
            c = {
                "choices": [
                    {"delta": delta, "index": 0, "finish_reason": finish}
                ]
            }
            if usage:
                c["usage"] = usage
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()

        def used(k):
            return {
                "prompt_tokens": 900,
                "completion_tokens": TOKENS[k] + 40,
                "completion_tokens_details": {"reasoning_tokens": TOKENS[k]},
            }

        if task and done < len(READS):
            # The proxy's empty reasoning deltas, and a pause the
            # row's clock counts.
            emit({"reasoning_content": ""})
            time.sleep(0.3)
            emit(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"call_{done}",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": json.dumps(
                                    {**READS[done], "doing": DOING}
                                ),
                            },
                        }
                    ]
                }
            )
            emit({}, "tool_calls", used(done))
        elif task:
            emit({"reasoning_content": ""})
            time.sleep(0.3)
            for k in range(0, len(ANSWER), 6):
                emit({"content": ANSWER[k : k + 6]})
                time.sleep(0.03)
            emit({}, "stop", used(2))
        else:
            emit({"content": "pong"})
            emit({}, "stop", {"prompt_tokens": 1200, "completion_tokens": 3})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def band(rows: list[str]) -> list[str]:
    """The rail rows and the answer's bar between the user's line and the
    footer."""
    start = next(i for i, r in enumerate(rows) if "do the task" in r)
    out = []
    for r in rows[start + 1 :]:
        if "⧫ Turn" in r or "✗ Turn" in r:
            break
        if "┆" in r or "▎" in r:
            out.append(r)
    return out


def rail(rows: list[str]) -> list[str]:
    """The band's own rail rows, without the side column's blank ones."""
    return [r for r in rows if any(f"┆ {m} " in r for m in "✵⧫✗◍⠋")]


def thinks(rows: list[str]) -> list[str]:
    return [r for r in rows if "┆ ✵ Think" in r]


def edge(row: str) -> int:
    side = row.find("┆", row.index("┆") + 1)
    return len((row[:side] if side > 0 else row).rstrip())


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class _Private:
    COLS = 0
    FEED = "calls"
    # The rounds whose Think row stands on the feed; in `feed steps` a
    # thought while a step runs is the step's.
    ON_FEED = (0, 1, 2)
    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        with Driver(
            cols=cls.COLS, rows=40, handler=PrivateFeed, feed=cls.FEED
        ) as d:
            cls.frames = {}
            os.write(d.fd, b"do the task\r")
            d._pump_until("⧫ Turn".encode(), 40.0)
            d._pump(0.6)
            cls.frames["turn"] = d.snap()
            os.write(d.fd, b"\x12")  # ^R: the newest thought opens
            d._pump(1.0)
            cls.frames["opened"] = d.snap()
            os.write(d.fd, b"\x12")
            d._pump(0.6)
            os.write(d.fd, b"\x1c")
            d._pump(1.5)
            cls.frames["moved"] = d.snap()

    def test_every_round_draws_a_private_think_row(self):
        rows = thinks(band(self.frames["turn"]))
        want = [TOKENS[i] for i in self.ON_FEED]
        self.assertEqual(len(rows), len(want), "\n".join(self.frames["turn"]))
        for row, n in zip(rows, want, strict=True):
            self.assertIn("thought privately", row)
            self.assertIn(f"{n} tokens", row)
            self.assertIn("s ⋯", row)

    def test_the_answers_thought_stands_above_it(self):
        rows = band(self.frames["turn"])
        last = max(i for i, r in enumerate(rows) if "┆ ✵ Think" in r)
        bar = next(i for i, r in enumerate(rows) if "▎" in r)
        self.assertLess(last, bar, "\n".join(rows))
        self.assertIn(f"{TOKENS[2]} tokens", rows[last])

    def test_no_blank_row_is_left_between_the_band_and_the_answer(self):
        rows = self.frames["turn"]
        bar = next(i for i, r in enumerate(rows) if "▎" in r)
        # The one gap an answer always opens, and the Think row above
        # it. The side column's rail is the only mark a blank row
        # carries.
        self.assertEqual(
            rows[bar - 1].replace("┆", "").strip(), "", rows[bar - 3 : bar]
        )
        self.assertIn("✵ Think", rows[bar - 2])

    def test_the_row_opens_to_one_line_saying_why(self):
        got = [r for r in self.frames["opened"] if OPENED in r]
        self.assertEqual(len(got), 1, "\n".join(self.frames["opened"]))
        self.assertNotIn(OPENED, "\n".join(self.frames["turn"]))

    def test_every_think_row_follows_the_edge(self):
        before = thinks(band(self.frames["turn"]))
        after = thinks(band(self.frames["moved"]))
        self.assertEqual(len(after), len(before))
        new = {edge(r) for r in after}
        self.assertEqual(len(new), 1, "\n".join(after))
        self.assertNotEqual(new, {edge(r) for r in before})

    def test_no_row_runs_past_the_window(self):
        for r in self.frames["turn"]:
            self.assertLessEqual(len(r), self.COLS, r)


class _Calls(_Private):
    FEED = "calls"

    def test_each_thought_stands_above_the_read_it_came_before(self):
        rows = rail(band(self.frames["turn"]))
        verbs = ["Think" if "✵ Think" in r else "Read" for r in rows]
        self.assertEqual(
            verbs, ["Think", "Read", "Think", "Read", "Think"], rows
        )


class _Steps(_Private):
    FEED = "steps"
    ON_FEED = (0, 2)

    def test_a_thought_while_a_step_runs_folds_into_it(self):
        rows = rail(band(self.frames["turn"]))
        verbs = ["Think" if "✵ Think" in r else "Read" for r in rows]
        self.assertEqual(verbs, ["Think", "Read", "Think"], rows)
        self.assertEqual(
            len([r for r in rows if "Read 2 files" in r]), 1, rows
        )
        self.assertFalse([r for r in rows if f"{TOKENS[1]} tokens" in r], rows)
        self.assertFalse([r for r in rows if "pyproject" in r], rows)


class CallsAt80(_Calls, unittest.TestCase):
    COLS = 80


class CallsAt120(_Calls, unittest.TestCase):
    COLS = 120


class StepsAt80(_Steps, unittest.TestCase):
    COLS = 80


class StepsAt120(_Steps, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
