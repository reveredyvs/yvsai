"""Reading a secret from a terminal, under a real pty."""

from __future__ import annotations

import os
import pty
import select
import sys
import time
import unittest
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC)

from yvsai.backend.providers import PromptUnavailable, clean_secret  # noqa: E402


def _under_pty(body: str, feed: bytes | None = None, wait_for: bytes = b">"):
    """Run `body` in a child on a real pty; optionally type `feed` at it."""
    pid, fd = pty.fork()
    if pid == 0:  # child
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-c",
                f"import sys; sys.path.insert(0, {SRC!r})\n" + body,
            ],
        )
    out, sent, deadline = b"", feed is None, time.time() + 10
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.2)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        if not sent and wait_for in out:
            time.sleep(0.1)
            os.write(fd, feed)
            sent = True
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        pass
    return out.decode(errors="replace")


BODY = """
from yvsai.backend.providers import prompt_secret, PromptUnavailable
try:
    got = prompt_secret("  key> ", "paste the key")
    print("GOT:" + got, flush=True)
except PromptUnavailable as e:
    print("UNAVAILABLE:" + str(e), flush=True)
"""


class ItReadsFromTheTerminal(unittest.TestCase):
    def test_a_typed_secret_comes_back(self):
        out = _under_pty(BODY, feed=b"sk-typed-secret\n")
        self.assertIn("GOT:sk-typed-secret", out)

    def test_the_prompt_and_note_are_shown(self):
        out = _under_pty(BODY, feed=b"x\n")
        self.assertIn("paste the key", out)
        self.assertIn("key>", out)

    def test_it_does_not_echo_what_was_typed(self):
        """Echo off is the entire point; a key in the scrollback is a leak."""
        out = _under_pty(BODY, feed=b"sk-super-secret-value\n")
        before = out.split("GOT:")[0]
        self.assertNotIn("sk-super-secret-value", before)

    def test_bracketed_paste_markers_are_stripped_on_the_way_in(self):
        out = _under_pty(BODY, feed=b"\x1b[200~sk-pasted-key\x1b[201~\n")
        self.assertIn("GOT:sk-pasted-key", out)

    def test_a_blank_answer_is_an_empty_string_not_a_failure(self):
        out = _under_pty(BODY, feed=b"\n")
        self.assertIn("GOT:", out)
        self.assertNotIn("UNAVAILABLE", out)


class WithNoTerminalItSaysSo(unittest.TestCase):
    def test_it_raises_rather_than_returning_nothing(self):
        import subprocess

        r = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import sys; sys.path.insert(0, {SRC!r})\n" + BODY,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            start_new_session=True,  # detach from the controlling terminal
        )
        self.assertIn("UNAVAILABLE", r.stdout)

    def test_the_exception_is_the_documented_one(self):
        self.assertTrue(issubclass(PromptUnavailable, RuntimeError))

    def test_the_cleaner_is_applied_to_whatever_arrives(self):
        self.assertEqual(clean_secret("\x1b[200~k\x1b[201~"), "k")


if __name__ == "__main__":
    unittest.main()
