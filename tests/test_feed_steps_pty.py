"""The feed in steps, read off a real screen at 80 and 120 columns."""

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

DOING = "Reading how the project is laid out"
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
NOTE = "note.txt"


def rounds(home: str) -> list[tuple[str, float, list[tuple[str, dict]]]]:
    note = str(Path(home, NOTE))
    return [
        (
            "Look at the project first.",
            0.05,
            [
                (
                    "read_file",
                    {"path": str(ROOT / "pyproject.toml"), "limit": 5},
                ),
                ("read_file", {"path": note}),
                ("list_dir", {"path": str(ROOT / "src")}),
            ],
        ),
        (
            "Now find the name, and the missing file.",
            1.0,
            [
                (
                    "grep",
                    {"pattern": "name", "path": str(ROOT / "pyproject.toml")},
                ),
                ("read_file", {"path": str(ROOT / "no-such-file.txt")}),
            ],
        ),
        ("", 0.05, [("bash", {"command": "echo one-two-three"})]),
        (
            "",
            0.05,
            [
                (
                    "edit_file",
                    {"path": note, "old_string": "hello", "new_string": "hi"},
                )
            ],
        ),
    ]


def doing_of(i: int) -> str:
    return {2: "Running the echo", 3: "Fixing the note"}.get(i, DOING)


class StepsFeed(FeedHandler):
    """Several calls a round, each with its `doing`."""

    def do_POST(self):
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

        plan = rounds(self.server.home)
        seen, at = 0, None
        for i, (_r, _p, calls) in enumerate(plan):
            if done == seen:
                at = i
                break
            seen += len(calls)
        if task and at is not None:
            reason, pause, calls = plan[at]
            # The slow part is a silence before the thought, the
            # model working with nothing sent
            time.sleep(pause * 4)
            pause = 0.05
            for k in range(0, len(reason), max(1, len(reason) // 4)):
                emit(
                    {
                        "reasoning_content": reason[
                            k : k + len(reason) // 4 or 1
                        ]
                    }
                )
                time.sleep(pause)
            for j, (tool, args) in enumerate(calls):
                emit(
                    {
                        "tool_calls": [
                            {
                                "index": j,
                                "id": f"call_{at}_{j}",
                                "type": "function",
                                "function": {
                                    "name": tool,
                                    "arguments": json.dumps(
                                        {**args, "doing": doing_of(at)}
                                    ),
                                },
                            }
                        ]
                    }
                )
            emit(
                {},
                "tool_calls",
                {"prompt_tokens": 900, "completion_tokens": 40},
            )
        else:
            emit({"content": "Done. The note is fixed." if task else "pong"})
            emit({}, "stop", {"prompt_tokens": 1200, "completion_tokens": 30})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def band(rows: list[str]) -> list[str]:
    start = next(i for i, r in enumerate(rows) if "do the task" in r)
    out = []
    for r in rows[start + 1 :]:
        if "⧫ Turn" in r or "✗ Turn" in r:
            break
        if "┆" in r:
            out.append(r)
    return out


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class _Steps:
    COLS = 0
    frames: dict[str, list[str]] = {}

    @classmethod
    def setUpClass(cls):
        d = Driver(cols=cls.COLS, rows=40, handler=StepsFeed, feed="steps")
        Path(d.home, NOTE).write_text("hello\n")
        with d:
            d.httpd.home = d.home
            cls.frames = {}
            os.write(d.fd, b"do the task\r")
            end = time.time() + 30
            while time.time() < end:
                d._pump(0.2)
                rows = band(d.snap())
                if any("↳" in r for r in rows) and any(
                    DOING[:20] in r for r in rows
                ):
                    cls.frames["live"] = rows
                    break
            d._pump_until(b"Turn", 40.0)
            d._pump(0.6)
            cls.frames["turn"] = d.snap()
            cls.requests = [s["body"] for s in SEEN if s.get("body")]
            cls.home_note = Path(d.home, NOTE).read_text()

    def live(self) -> list[str]:
        self.assertIn("live", self.frames, "never saw the step live")
        return self.frames["live"]

    def test_the_live_row_says_what_is_being_done(self):
        rows = self.live()
        head = [r for r in rows if DOING[:20] in r]
        self.assertEqual(len(head), 1, "\n".join(rows))
        self.assertTrue(any(ch in head[0] for ch in SPIN), head[0])
        under = rows[rows.index(head[0]) + 1]
        self.assertIn("↳", under)
        self.assertIn("read", under)
        self.assertFalse([r for r in rows if "◍" in r], rows)

    def test_the_finished_step_says_what_ran(self):
        rows = band(self.frames["turn"])
        # Calls with nothing between are one step, commands first, then
        # the reads.
        stepped = [r for r in rows if "Ran 1 command" in r]
        self.assertEqual(len(stepped), 1, "\n".join(rows))
        step = stepped[0]
        self.assertIn("read 3 files", step)
        self.assertIn("1 ✗", step)
        self.assertIn("⋯", step)
        self.assertNotIn(DOING[:12], step)
        # The reads are behind it, not on the screen.
        self.assertFalse([r for r in rows if "pyproject.toml" in r], rows)
        # One Think row, and the step under it.
        verbs = [
            "Think" if "✵ Think" in r else "Step"
            for r in rows
            if "✵ Think" in r or r == step
        ]
        self.assertEqual(verbs, ["Think", "Step"], rows)

    def test_the_command_folds_and_the_edit_keeps_its_row(self):
        rows = band(self.frames["turn"])
        step = next(i for i, r in enumerate(rows) if "Ran 1 command" in r)
        edit = next(i for i, r in enumerate(rows) if "Update" in r)
        self.assertLess(step, edit)
        self.assertFalse(any("Bash" in r for r in rows), rows)
        self.assertEqual(self.home_note, "hi\n")

    def test_no_row_runs_past_the_window(self):
        for r in self.frames["turn"]:
            self.assertLessEqual(len(r), self.COLS, r)

    def test_every_schema_asks_for_it(self):
        tools = next(b.get("tools") for b in self.requests if b.get("tools"))
        for s in tools:
            self.assertIn("doing", s["function"]["parameters"]["properties"])


class At80(_Steps, unittest.TestCase):
    COLS = 80


class At120(_Steps, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
