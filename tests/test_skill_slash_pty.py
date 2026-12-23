"""A skill typed by name, through the real binary under a pty."""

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


def _skill(home: str, name: str, body: str) -> None:
    d = Path(home, "skills", name)
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: answer {name}ly\n---\n\n{body}\n"
    )


def _text(m) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(str(p.get("text", "")) for p in c)
    return str(c or "")


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class ASkillTypedByName(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ps.SEEN.clear()
        d = ps.Driver(cols=100, rows=40)
        _skill(d.home, "terse", "TERSE-SKILL-BODY")
        _skill(d.home, "brisk", "BRISK-SKILL-BODY")
        with d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("typed", b"/terse lite\r", 30.0, "pong"),
                    # "pong" is on screen already: a fixed
                    # wait, which the stub answers in well
                    # under it.
                    ("again", b"and now\r", 8.0),
                    ("listed", b"/bris", 2.0),
                    ("picked", b"\r", 8.0),
                ]
            )
        cls.requests = [
            r["body"]["messages"]
            for r in ps.SEEN
            if r.get("method") == "POST" and "messages" in r.get("body", {})
        ]

    def _turn(self, said: str):
        """The request whose last user message holds `said`."""
        for msgs in self.requests:
            users = [m for m in msgs if m.get("role") == "user"]
            if users and said in _text(users[-1]):
                return msgs
        self.fail(f"no request for {said!r}: {len(self.requests)} sent")

    def test_no_unknown_command(self):
        for name, frame in self.frames.items():
            self.assertFalse(
                any("unknown command" in row for row in frame), name
            )

    def test_the_typed_line_goes_with_the_skill(self):
        msgs = self._turn("/terse lite")
        texts = [_text(m) for m in msgs]
        self.assertEqual(sum("TERSE-SKILL-BODY" in t for t in texts), 1)

    def test_it_is_still_loaded_on_the_next_turn(self):
        msgs = self._turn("and now")
        texts = [_text(m) for m in msgs]
        self.assertEqual(sum("TERSE-SKILL-BODY" in t for t in texts), 1)

    def test_the_list_offers_it_and_enter_sends_it(self):
        self.assertTrue(
            any("/brisk" in row for row in self.frames["listed"]),
            self.frames["listed"][-12:],
        )
        msgs = self._turn("/brisk")
        self.assertTrue(any("BRISK-SKILL-BODY" in _text(m) for m in msgs))


if __name__ == "__main__":
    unittest.main()
