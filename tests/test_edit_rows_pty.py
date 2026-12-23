"""An edit's rows open, and a long description wraps, on a real screen."""

from __future__ import annotations

import json
import os
import pty
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, SEEN, Driver, FeedHandler  # noqa: E402

DOING = (
    "Reading how the game loop sets its speed so the new level curve "
    "can replace the fixed value without touching the drawing code"
)
GAME = "game.js"
NOTES = "notes.md"
OLD = "\n".join(f"  speed_{i} = 120" for i in range(7))
NEW = "\n".join(f"  speed_{i} = clamp(level * 15, 60, 160)" for i in range(8))


def rounds(home: str):
    game = str(Path(home, GAME))
    return [
        ("Look at the loop first.", 0.05, "read_file", {"path": game}, DOING),
        (
            # Slow to start, so the step holding the read is live
            # while it is: its head is what the live frame reads.
            "Now the notes, then the edit.",
            1.2,
            "write_file",
            {
                "path": str(Path(home, NOTES)),
                "content": "\n".join(f"note {i}" for i in range(1, 21)),
            },
            "Writing the notes",
        ),
        (
            "",
            0.05,
            "edit_file",
            {"path": game, "old_string": OLD, "new_string": NEW},
            "Fixing the speed",
        ),
    ]


class EditsFeed(FeedHandler):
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
        if task and done < len(plan):
            reason, pause, tool, args, doing = plan[done]
            # A silence before the thought, the model working with
            # nothing sent
            time.sleep(pause * 4)
            for k in range(0, len(reason), max(1, len(reason) // 4)):
                emit({"reasoning_content": reason[k : k + len(reason) // 4]})
                time.sleep(0.05)
            emit(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"call_{done}",
                            "type": "function",
                            "function": {
                                "name": tool,
                                "arguments": json.dumps(
                                    {**args, "doing": doing}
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
            emit({"content": "Done. The speed follows the level."})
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


def boot(cols: int, feed: str) -> dict:
    frames: dict = {}
    d = Driver(cols=cols, rows=48, handler=EditsFeed, feed=feed)
    Path(d.home, GAME).write_text(
        "function tick() {\n  // speed\n" + OLD + "\n  draw()\n}\n"
    )
    with d:
        d.httpd.home = d.home
        os.write(d.fd, b"do the task\r")
        end = time.time() + 30
        while time.time() < end and feed == "steps":
            d._pump(0.15)
            rows = band(d.snap())
            if any("↳" in r for r in rows) and any(
                DOING.split()[-1] in r for r in rows
            ):
                frames["live"] = rows
                break
        d._pump_until(b"Turn", 40.0)
        d._pump(0.6)
        frames["turn"] = d.snap()
        frames["game"] = Path(d.home, GAME).read_text()
    return frames


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class _Edits:
    COLS = 0
    FEED = "steps"
    frames: dict = {}

    @classmethod
    def setUpClass(cls):
        cls.frames = boot(cls.COLS, cls.FEED)

    def rows(self):
        return band(self.frames["turn"])

    def test_the_edit_ran(self):
        self.assertIn("clamp(level * 15, 60, 160)", self.frames["game"])

    def test_the_update_is_open_on_its_change(self):
        rows = self.rows()
        at = next(i for i, r in enumerate(rows) if "Update" in r)
        self.assertIn("+8 −7", rows[at])
        self.assertIn("−   speed_0 = 120", rows[at + 1])
        self.assertTrue(
            any("more changed lines" in r for r in rows[at + 1 : at + 9]),
            "\n".join(rows),
        )

    def test_the_write_is_open_on_its_first_lines(self):
        rows = self.rows()
        at = next(i for i, r in enumerate(rows) if "Write" in r)
        self.assertIn("20 lines new", rows[at])
        self.assertIn("+ note 1", rows[at + 1])
        self.assertTrue(
            any("… 14 more lines" in r for r in rows[at + 1 : at + 9]),
            "\n".join(rows),
        )

    def test_no_row_runs_past_the_window(self):
        for r in self.frames["turn"]:
            self.assertLessEqual(len(r), self.COLS, r)


class _LiveStep(_Edits):
    def test_the_description_is_on_two_rows(self):
        self.assertIn("live", self.frames, "never saw the step live")
        rows = self.frames["live"]
        first = next(i for i, r in enumerate(rows) if DOING[:24] in r)
        said = rows[first] + " " + rows[first + 1]
        for word in DOING.split():
            self.assertIn(word, said)
        self.assertIn("↳", rows[first + 2])
        self.assertNotIn("↳", rows[first + 1])


class StepsAt80(_LiveStep, unittest.TestCase):
    COLS = 80


class StepsAt120(_LiveStep, unittest.TestCase):
    COLS = 120


class CallsAt80(_Edits, unittest.TestCase):
    COLS = 80
    FEED = "calls"


if __name__ == "__main__":
    unittest.main()
