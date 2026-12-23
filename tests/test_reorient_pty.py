"""The reorient note reaches the request after a compaction, under a pty."""

from __future__ import annotations

import pty
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pty_screen as ps  # noqa: E402

try:
    import pyte  # noqa: F401

    HAVE_PYTE = True
except ImportError:  # pragma: no cover
    HAVE_PYTE = False

READ = str(ROOT / "pyproject.toml")

# Long enough to compact and no longer
LONG_ANSWER = (
    "Done. What follows is the whole account, at length, so that the "
    "conversation is large enough to compact.\n\n"
    + "\n\n".join(
        f"Paragraph {i}: " + ("the echo answered and the file was read. " * 9)
        for i in range(70)
    )
)

SUMMARY = (
    "## Outstanding\nNone.\n\n## Goal\nrun the task\n\n"
    "## Constraints & preferences\n- none\n\n## Done\n1. read pyproject\n\n"
    "## State\nthe checks ran\n\n## Blocked\nnone\n"
)


class ReorientFeed(ps.FeedHandler):
    def rounds(self):
        words = "two three four five six seven eight".split()
        return [
            ("Read the manifest.", "read_file", {"path": READ, "limit": 3})
        ] + [
            (f"Check number {w}.", "bash", {"command": f"echo {w}"})
            for w in words
        ]

    def summary(self):
        return ([(8000, 8000)], SUMMARY)


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class TheNoteRidesTheNextRequest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prev = ps.FINAL
        ps.FINAL = LONG_ANSWER
        try:
            with ps.Driver(cols=100, rows=45, handler=ReorientFeed) as d:
                cls.frames = d.run(
                    [
                        ("provider", b"/provider use stub\r", 3.0),
                        ("task", b"do the task\r", 90.0, "Turn"),
                        ("again", b"and again\r", 30.0, "pong"),
                        ("compact", b"/compact now\r", 60.0, "the veil"),
                        # No marker: the previous
                        # turn's "pong" is still on
                        # screen, so a wait for it
                        # returns before the request
                        # has gone out. The turn is one
                        # request.
                        ("more", b"one more\r", 12.0),
                    ]
                )
                cls.requests = [
                    r["body"] for r in ps.SEEN if r.get("method") == "POST"
                ]
        finally:
            ps.FINAL = prev

    def _last(self):
        self.assertTrue(self.requests)
        return self.requests[-1]["messages"]

    @staticmethod
    def _text(m) -> str:
        c = m.get("content")
        if isinstance(c, list):
            return " ".join(str(p.get("text", "")) for p in c)
        return str(c or "")

    def test_the_conversation_compacted(self):
        self.assertTrue(
            any("the veil" in r for r in self.frames["compact"]),
            self.frames["compact"][-10:],
        )

    def test_the_note_follows_the_summary(self):
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        msgs = self._last()
        texts = [self._text(m) for m in msgs]
        summ = [i for i, t in enumerate(texts) if SUMMARY_PREAMBLE[:40] in t]
        note = [i for i, t in enumerate(texts) if 'kind="compacted"' in t]
        self.assertEqual(len(summ), 1, [t[:60] for t in texts])
        self.assertEqual(len(note), 1, [t[:60] for t in texts])
        self.assertGreater(note[0], summ[0])

    def test_it_names_the_folded_read(self):
        msgs = self._last()
        note = next(
            self._text(m) for m in msgs if 'kind="compacted"' in self._text(m)
        )
        self.assertIn("pyproject.toml", note)
        self.assertIn("session_search", note)

    def test_the_folded_read_is_no_longer_in_the_request(self):
        msgs = self._last()
        held = [
            m
            for m in msgs
            if m.get("role") == "tool" and "[project]" in self._text(m)
        ]
        self.assertEqual(held, [])


if __name__ == "__main__":
    unittest.main()
