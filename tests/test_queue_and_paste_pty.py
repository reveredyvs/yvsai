"""The queue and a big paste in the real program, read off the screen."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, SEEN, Driver, FeedHandler  # noqa: E402

ESC = b"\x1b"
UP = b"\x1b[A"
PASTE = "\n".join(f"trace line {i:02d} at frame {i * 7}" for i in range(1, 41))


class _SlowTurn(FeedHandler):
    def rounds(self):
        return [("Wait a moment.", "bash", {"command": "sleep 6"})]


def _posts() -> list[dict]:
    return [s for s in SEEN if s["method"] == "POST"]


def _said(post: dict) -> str:
    return "\n".join(
        str(m.get("content"))
        for m in post["body"]["messages"]
        if m.get("role") == "user"
    )


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class InTheRealProgram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.posts: dict[str, int] = {}
        with Driver(cols=100, rows=40, handler=_SlowTurn) as d:
            cls.frames = {}
            for name, keys, wait, until in (
                ("provider", b"/provider use stub\r", 3.0, None),
                ("task", b"do the task\r", 8.0, "sleep 6"),
                ("queued", b"also check the lint step\r", 4.0, "◷"),
                ("taken", UP, 1.0, None),
                ("again", b"\r", 4.0, "◷"),
                ("sent", ESC, 20.0, "The echo answered"),
                (
                    "pasted",
                    b"why? \x1b[200~" + PASTE.encode() + b"\x1b[201~",
                    4.0,
                    "text 1",
                ),
                ("card", b"\r", 20.0, "hidden"),
            ):
                if until is None:
                    cls.frames[name] = d.run([(name, keys, wait)])[name]
                else:
                    cls.frames[name] = d.run([(name, keys, wait, until)])[name]
                cls.posts[name] = len(_posts())
            cls.sent = _posts()

    def rows(self, name: str) -> list[str]:
        return [r.rstrip() for r in self.frames[name]]

    def opening(self, name: str) -> int:
        rows = self.rows(name)
        return max(i for i, r in enumerate(rows) if r.lstrip().startswith("◤"))

    def test_a_line_typed_during_a_turn_stands_above_the_composer(self):
        rows = self.rows("queued")
        top = self.opening("queued")
        above = "\n".join(rows[top - 3 : top])
        self.assertIn("◷ also check the lint step", above)
        self.assertIn("↑ to edit", above)
        self.assertIn("Esc to stop and send now", above)
        self.assertNotIn("queued (", "\n".join(rows))

    def test_up_takes_it_back_into_the_composer(self):
        rows = self.rows("taken")
        top = self.opening("taken")
        self.assertIn("also check the lint step", rows[top + 1])
        self.assertFalse(any("◷" in r for r in rows))

    def test_esc_stops_the_turn_and_sends_it(self):
        self.assertGreater(self.posts["sent"], self.posts["again"])
        said = _said(self.sent[self.posts["sent"] - 1])
        self.assertIn("also check the lint step", said)
        self.assertFalse(any("◷" in r for r in self.rows("sent")))

    def test_a_big_paste_is_one_token_in_the_composer(self):
        rows = self.rows("pasted")
        line = rows[self.opening("pasted") + 1]
        self.assertIn("why? [⧉ text 1 · 40 lines", line)
        self.assertNotIn("trace line 02", "\n".join(rows))

    def test_it_goes_out_whole(self):
        said = _said(self.sent[-1])
        self.assertIn(f"why? {PASTE}", said)

    def test_the_sent_card_shows_its_head_and_tail(self):
        text = "\n".join(self.rows("card"))
        for i in (1, 4, 39, 40):
            self.assertIn(f"trace line {i:02d}", text)
        for i in (5, 20, 38):
            self.assertNotIn(f"trace line {i:02d}", text)
        self.assertIn("⋯ 34 lines hidden ⋯", text)


if __name__ == "__main__":
    unittest.main()
