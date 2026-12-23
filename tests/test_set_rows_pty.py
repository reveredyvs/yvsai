"""The Set rows in the real program, read off the screen at 80 and 120."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, SEEN, Driver, FeedHandler  # noqa: E402

RIGHT = b"\x1b[C"
LEFT = b"\x1b[D"
ESC = b"\x1b"

SCRIPT = [
    ("provider", b"/provider use stub\r", 3.0),
    ("temp", b"/set temperature 0.5\r", 8.0, "0.6 → 0.5"),
    ("ctx", b"/set ctx 16384\r", 8.0, "16,384 tokens"),
    ("think", b"/think low\r", 8.0, "none → low"),
    ("mode", b"/mode plan\r", 8.0, "→ plan"),
    # Made and taken back inside one dialog: nothing is owed.
    ("opened", b"/set\r", 8.0, "safety"),
    ("filtered", b"hooks", 4.0, "1 of"),
    ("stepped", RIGHT, 2.0),
    ("back", LEFT, 2.0),
    # Esc takes the search off first, then closes the dialog.
    ("unsearched", ESC, 1.5, "⌕ Search…"),
    ("reverted", ESC, 2.5),
    ("opened2", b"/set\r", 8.0, "safety"),
    ("filtered2", b"hooks", 4.0, "1 of"),
    ("stepped2", RIGHT, 2.5),
    ("unsearched2", ESC, 1.5, "⌕ Search…"),
    ("kept", ESC, 8.0, "on → off"),
    ("asked", b"hello\r", 20.0, "pong"),
]


def _rows(frame: list[str]) -> list[str]:
    # The transcript's scrollbar is the grid's last column, `┆`.
    return [
        re.sub(r"\s+", " ", r.split("⚙ Set", 1)[1].rstrip(" ┆")).strip()
        for r in frame
        if "⚙ Set" in r
    ]


class _AtWidth:
    COLS = 80

    @classmethod
    def setUpClass(cls):
        with Driver(cols=cls.COLS, rows=40) as d:
            cls.frames = d.run(SCRIPT)
            cls.posts = [s for s in SEEN if s["method"] == "POST"]

    def screen(self, name: str) -> str:
        return "\n".join(self.frames[name])

    def test_a_typed_change_is_one_row_with_no_card(self):
        frame = self.frames["temp"]
        self.assertEqual(_rows(frame), ["temperature 0.6 → 0.5"])
        text = "\n".join(frame)
        self.assertNotIn("/set temperature", text)

    def test_a_server_parameter_says_restart_on_its_row(self):
        rows = _rows(self.frames["ctx"])
        self.assertEqual(
            rows[-1], "ctx 32,768 tokens → 16,384 tokens restart to apply"
        )
        self.assertNotIn("server parameter", self.screen("ctx"))

    def test_think_comes_back_through_the_capture_as_its_row(self):
        self.assertEqual(_rows(self.frames["think"])[-1], "think none → low")

    def test_the_mode(self):
        self.assertEqual(
            _rows(self.frames["mode"])[-1], "mode yolo → plan nothing writes"
        )
        for gone in ("◈ Plan", "nothing writes. Reading"):
            self.assertNotIn(gone, self.screen("mode"))

    def test_every_row_fits_its_line(self):
        for name, frame in self.frames.items():
            for r in frame:
                self.assertLessEqual(len(r), self.COLS, (name, r))

    def test_a_dialog_step_shows_only_inside_it(self):
        before = len(_rows(self.frames["mode"]))
        for name in ("stepped", "back", "stepped2"):
            self.assertEqual(len(_rows(self.frames[name])), before, name)

    def test_a_change_taken_back_leaves_no_row(self):
        before = len(_rows(self.frames["mode"]))
        self.assertEqual(len(_rows(self.frames["reverted"])), before)

    def test_a_change_kept_is_one_row_when_it_closes(self):
        rows = _rows(self.frames["kept"])
        self.assertEqual(rows[-1], "hooks on → off")
        self.assertEqual(sum(r.startswith("hooks") for r in rows), 1)

    def test_the_model_is_told_each_change_once(self):
        # Consecutive notes reach the wire as one user message, so the
        # whole of what the user role carried is read, in order.
        last = self.posts[-1]["body"]["messages"]
        said = "\n".join(
            str(m.get("content")) for m in last if m.get("role") == "user"
        )
        ran = re.findall(r"the user ran (/[^<]*?) here", said)
        mine = [r for r in ran if r.startswith(("/set ", "/think", "/mode"))]
        self.assertEqual(
            mine,
            [
                "/set temperature 0.5",
                "/set ctx 16384",
                "/think low",
                "/mode plan",
                "/set hooks off",
            ],
        )
        self.assertNotIn("/set hooks on", ran)
        self.assertNotIn("/set", ran)
        # In words, never the rail's gutter or padding.
        self.assertIn("temperature: 0.6 → 0.5", said)
        self.assertIn(
            "ctx: 32,768 tokens → 16,384 tokens (restart to apply)", said
        )
        self.assertIn("mode: yolo → plan — nothing writes", said)
        self.assertIn("hooks: on → off", said)
        self.assertNotIn("┆ ⚙", said)


class _SlowTurn(FeedHandler):
    """One round that takes six seconds, so a dialog opened during it sends its
    step into the real queue."""

    def rounds(self):
        return [("Wait a moment.", "bash", {"command": "sleep 6"})]


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class DuringATurn(unittest.TestCase):
    """A step sent while a turn runs queues behind it, through `_queued` and
    the worker's drain, not a test calling the runner by hand."""

    @classmethod
    def setUpClass(cls):
        with Driver(cols=80, rows=40, handler=_SlowTurn) as d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("task", b"do the task\r", 8.0, "sleep 6"),
                    ("opened", b"/set\r", 8.0, "safety"),
                    ("filtered", b"hooks", 4.0, "1 of"),
                    ("stepped", RIGHT, 1.0, "queued"),
                    ("unsearched", ESC, 1.0, "⌕ Search…"),
                    ("closed", ESC, 1.0),
                    ("ended", b"", 40.0, "on → off"),
                ]
            )

    def test_the_step_queued_and_said_so_only_in_the_dialog(self):
        text = "\n".join(self.frames["stepped"])
        self.assertIn("queued — runs when this turn ends", text)
        self.assertNotIn("queued (", text)

    def test_nothing_is_drawn_until_the_line_has_run(self):
        self.assertEqual(_rows(self.frames["closed"]), [])

    def test_the_row_lands_once_the_turn_ends(self):
        self.assertEqual(_rows(self.frames["ended"]), ["hooks on → off"])


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class AtEighty(_AtWidth, unittest.TestCase):
    COLS = 80


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class AtOneTwenty(_AtWidth, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
