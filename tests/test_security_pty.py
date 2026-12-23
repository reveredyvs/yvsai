"""The security review end to end, in a real terminal."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, SEEN, Driver, FeedHandler  # noqa: E402

# Where the turn writes: set before the boot, read by the handler, which the
# HTTP server constructs and which takes no arguments of ours.
WHERE: dict[str, str] = {}

WRITTEN = "import subprocess, sys\nsubprocess.run(sys.argv[1], shell=True)\n"

FINDING = {
    "severity": "high",
    "file": "app.py",
    "line": 2,
    "title": "a shell command built from a request argument",
    "why": "argv[1] reaches the shell whole, so a ; in it runs a second "
    "command",
    "fix": "pass a list and drop shell=True",
}

REASON = "the argument is a fixed script name the launcher passes, never input"

# A low one, which wakes nobody and is listed on one line after the high one
LOW = {
    "severity": "low",
    "file": "app.py",
    "line": 1,
    "title": "an import of the whole of sys for one name",
    "why": "harmless, and the reviewer said so",
    "fix": "leave it",
}

LOW_REASON = "sys is used for argv and nothing else, which is what it is for"


def _text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(str(p.get("text", "")) for p in c)
    return str(c or "")


def _calls(msgs: list, name: str) -> int:
    return sum(
        1
        for m in msgs
        if m.get("role") == "assistant"
        for tc in (m.get("tool_calls") or [])
        if tc.get("function", {}).get("name") == name
    )


def _called(msgs: list, name: str) -> bool:
    return _calls(msgs, name) > 0


def is_review(body: dict) -> bool:
    msgs = body.get("messages") or []
    return bool(msgs) and 'kind="security_review_ask"' in _text(msgs[-1])


def is_wake(body: dict) -> bool:
    return any(
        'kind="security_review"' in _text(m)
        for m in body.get("messages") or []
    )


class SecurityHandler(FeedHandler):
    """Write the file, answer the review, dismiss what it found."""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN.append(
            {"method": "POST", "path": self.path, "body": body, "auth": ""}
        )
        msgs = body.get("messages") or []
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(delta, finish=None):
            c = {
                "choices": [
                    {"delta": delta, "index": 0, "finish_reason": finish}
                ]
            }
            if finish:
                c["usage"] = {"prompt_tokens": 900, "completion_tokens": 40}
            self.wfile.write(b"data: " + json.dumps(c).encode() + b"\n\n")
            self.wfile.flush()

        def call(name: str, args: dict) -> None:
            emit(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"call_{name}",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args),
                            },
                        }
                    ]
                }
            )
            emit({}, "tool_calls")

        def say(text: str) -> None:
            emit({"content": text})
            emit({}, "stop")

        task = any(
            m.get("role") == "user" and "do the task" in _text(m) for m in msgs
        )
        if is_review(body):
            say(json.dumps(FINDING) + "\n" + json.dumps(LOW))
        elif is_wake(body):
            done = _calls(msgs, "security_dismiss")
            if done == 0:
                call("security_dismiss", {"id": "S1", "reason": REASON})
            elif done == 1:
                call("security_dismiss", {"id": "S2", "reason": LOW_REASON})
            else:
                say("Both dismissed: the argument is never input.")
        elif task and not _called(msgs, "write_file"):
            call("write_file", {"path": WHERE["file"], "content": WRITTEN})
        elif task:
            say("Wrote app.py.")
        else:
            say("pong")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def row_with(frame: list[str], *needles: str) -> int:
    for i, line in enumerate(frame):
        if all(n in line for n in needles):
            return i
    raise AssertionError(f"{needles!r} on no row of:\n" + "\n".join(frame))


@unittest.skipUnless(HAVE_PYTE, "pyte is not installed")
class AReviewedTurn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="yvsai-secpty-")
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        for args in (
            ["init", "-q"],
            ["commit", "-q", "--allow-empty", "-m", "start"],
        ):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                cwd=self.repo,
                check=True,
                capture_output=True,
            )
        WHERE["file"] = str(self.repo / "app.py")
        # The child inherits the folder it is forked in, and the review
        # reads the repository the terminal is in.
        here = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, here)

    def test_the_row_the_wake_and_the_dismissal(self):
        d = Driver(
            cols=120,
            rows=40,
            handler=SecurityHandler,
            env={"YVSAI_NO_SEED": "1"},
        )
        # A window the turn's own request and the review's ask both fit
        # in.
        Path(d.home, "settings.json").write_text(
            json.dumps({"security_review": True, "ctx": 131072})
        )
        with d:
            frames = d.run(
                [("asked", b"do the task\r", 60.0, "Both dismissed")]
            )
            # The store, read off the throwaway home the run used.
            stores = list(
                Path(d.home).glob("projects/*/security/findings.json")
            )
            kept = [
                f
                for s in stores
                for f in json.loads(s.read_text()).get("findings", [])
            ]
        frame = frames["asked"]
        review = row_with(
            frame,
            "Review",
            "2 findings · 1 high · 1 low · this turn",
            "model is told",
        )
        self.assertFalse(
            [ln for ln in frame if "a shell command built" in ln], frame
        )
        # The dismissal is the program's row, the reason on it,
        # whatever the model's reply goes on to say.
        dismiss = row_with(
            frame, "Dismiss", "S1 · the argument is a fixed", "dismissed"
        )
        self.assertLess(review, dismiss, "the row, then the wake's call")
        # Two dismissals are two rows, each its reason: one head over a
        # fold of both would put the reasons out of sight.
        second = row_with(frame, "Dismiss", "S2 · sys is used", "dismissed")
        self.assertEqual(second, dismiss + 1, "\n".join(frame))
        self.assertTrue((self.repo / "app.py").is_file())
        self.assertEqual(
            [(f["id"], f["status"], f["closed_by"]) for f in kept],
            [("S1", "dismissed", "model"), ("S2", "dismissed", "model")],
        )
        asks = [
            s["body"] for s in SEEN if "body" in s and is_review(s["body"])
        ]
        self.assertEqual(len(asks), 1, "one review, one request")
        names = {
            t.get("function", {}).get("name")
            for t in asks[0].get("tools") or []
        }
        self.assertIn(
            "write_file", names, "the review carried the turn's tools"
        )
        self.assertTrue(
            any("do the task" in _text(m) for m in asks[0]["messages"])
        )
        # Nothing the review wrote landed in the repository.
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=self.repo,
            capture_output=True,
            text=True,
        ).stdout.split("\n")
        self.assertEqual(
            [s for s in status if s.strip()], ["?? app.py"], status
        )


if __name__ == "__main__":
    unittest.main()
