from __future__ import annotations

import pty
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import pty_screen as ps  # noqa: E402
from pty_screen import HAVE_PYTE, Driver  # noqa: E402

MULTI = (
    'python3 -c "import PIL; print(PIL.__version__)" \\\n'
    '  2>/dev/null || echo "(no PIL)"\n'
    "for f in a b; do\n"
    '  echo "File: $f"\n'
    "done"
)
HEREDOC = "python3 - <<'PY'\nfor i in range(3):\n    print('File:', i)\nPY"
URL = (
    "https://github.com/acmecorp/yvsai/blob/main/src/yvsai/gateway/"
    "windows.py#L120-L164?ref=calibrate&window=five-hours"
)
PATH = (
    "/home/sam/.yvsai/projects/github-com-acmecorp-yvsai/sessions/"
    "0123456789abcdef0123456789abcdef/gateway-calibrate.log"
)
QUESTIONS = [
    {
        "header": "Storage",
        "question": "Where should the ledger live?",
        "options": [
            {"label": "SQLite beside config.json", "suggested": True},
            {"label": "JSONL appended per request"},
        ],
    },
    {
        "header": "Surfaces",
        "question": "Which surfaces?",
        "multi": True,
        "options": [{"label": "The band"}, {"label": "The cards"}],
    },
    {"header": "Name", "question": "What name?", "kind": "text"},
]
ANSWER = (
    "Two things landed.\n\n"
    f"- The arithmetic is at {URL} for the curious.\n"
    f"- The log is at {PATH} when it runs.\n"
)


def _rows(frame, start, end):
    """The rows strictly between the first row containing `start` and the first
    row after it containing `end`."""
    out, on = [], False
    for r in frame:
        if not on and start in r:
            on = True
            continue
        if on and end in r:
            break
        if on:
            out.append(r)
    return out


class BandFeed(ps.FeedHandler):
    # Only the first of the four bash rounds thinks.
    def rounds(self):
        return [
            ("Check the imaging library.", "bash", {"command": MULTI}),
            ("", "bash", {"command": HEREDOC}),
            ("", "bash", {"command": "seq 1 40"}),
            ("", "bash", {"command": "ls /nonexistent-xyz"}),
            (
                "Three decisions are the admin's.",
                "ask_user",
                {"questions": QUESTIONS},
            ),
        ]


LONG_ANSWER = (
    "Done. What follows is the whole account, at length, so that the "
    "conversation is large enough to compact.\n\n"
    + "\n\n".join(
        f"Paragraph {i}: " + ("the echo answered and the file was read. " * 9)
        for i in range(110)
    )
)
# About six hundred tokens' worth at two characters a piece
SUMMARY = (
    "## Goal\nCheck eight things in turn and report what each said.\n\n"
    "## Done\n"
    + "\n".join(
        f"- Check {w} ran `echo {w}` and the shell answered {w}."
        for w in "one two three four five six seven eight".split()
    )
    + "\n\n## Open\nNothing is open; every check answered.\n\n"
    "## Decisions\nNone were needed; the checks were reads.\n\n"
    "## Files\nNone were written. pyproject.toml was read for its name.\n\n"
    "## Next\nNothing further unless another check is asked for.\n"
) * 2


class CompactFeed(ps.FeedHandler):
    """Eight rounds a long answer, then a summary request answered slowly
    enough to be watched: three prompt-progress reports, then tokens."""

    def rounds(self):
        words = "one two three four five six seven eight".split()
        return [
            (f"Check number {w}.", "bash", {"command": f"echo {w}"})
            for w in words
        ]

    def summary(self):
        return ([(2000, 8000), (5000, 8000), (8000, 8000)], SUMMARY)


class ApprovalFeed(ps.FeedHandler):
    def rounds(self):
        return [
            ("List the files.", "bash", {"command": MULTI}),
            (
                "Read one.",
                "read_file",
                {"path": str(ROOT / "pyproject.toml"), "limit": 3},
            ),
        ]


@unittest.skipUnless(
    hasattr(pty, "fork") and HAVE_PYTE, "needs a pty and pyte"
)
class _Widths(unittest.TestCase):
    cols = 80
    frames: dict[str, list[str]] = {}

    @classmethod
    def _boot(cls, handler, script, final=ANSWER):
        prev = ps.FINAL
        ps.FINAL = final
        try:
            with Driver(cols=cls.cols, rows=45, handler=handler) as d:
                return d.run(script)
        finally:
            ps.FINAL = prev

    def band(self, frame):
        return _rows(frame, "do the task", "Turn")

    def assertNoRowRunsPastTheEdge(self, frame):
        for r in frame:
            self.assertLessEqual(len(r), self.cols, r)


class TheBandAndTheCard(_Widths):
    """Feed A: four bash calls, one failing, then a three-question card
    answered by hand, then the rich answer."""

    @classmethod
    def setUpClass(cls):
        cls.frames = cls._boot(
            BandFeed,
            [
                ("provider", b"/provider use stub\r", 3.0),
                ("card", b"do the task\r", 60.0, "Storage"),
                ("q2", b"\r", 1.5),
                ("tick", b" ", 1.0),
                ("q3", b"\r", 1.5),
                ("typed", b"ui-rendering", 1.0),
                ("review", b"\r", 1.5),
                ("done", b"\r", 60.0, "Turn"),
            ],
        )

    # -- the band --------------------------------------------------------

    def test_every_band_row_is_on_the_rail(self):
        # The salad: fragments of a multi-line command at column zero,
        # lesson lines between the batch's rows.
        for r in self.band(self.frames["done"]):
            if not r.strip():
                continue
            self.assertTrue(
                r.startswith("  ┆") or r.startswith("▎") or r.startswith("  "),
                r,
            )
            self.assertFalse(r.startswith("for ") or r.startswith("done"), r)
            self.assertNotIn("learned", r)

    def test_the_failure_row_names_the_call(self):
        rows = [r for r in self.band(self.frames["done"]) if "✗" in r]
        self.assertTrue(any("ls /nonexistent-xyz" in r for r in rows), rows)
        self.assertTrue(any("exit 2" in r for r in rows), rows)

    def test_the_batch_head_counts_without_an_ellipsis_in_a_number(self):
        head = [r for r in self.band(self.frames["done"]) if "Bash" in r][0]
        self.assertIn("4 calls", head)
        self.assertIn("1 ✗", head)
        self.assertNotIn("call…", head)

    def test_the_ask_row_names_the_topics_and_counts(self):
        row = [r for r in self.band(self.frames["done"]) if "Ask" in r][0]
        topics = "Storage, Surfaces, Name"
        self.assertIn(topics, row)
        self.assertIn("3 answered", row)

    def test_the_footer_has_no_ellipsis(self):
        foot = [r for r in self.frames["done"] if "Turn" in r][-1]
        self.assertIn("calls", foot)
        self.assertNotIn("…", foot)

    def test_nothing_runs_past_the_edge(self):
        self.assertNoRowRunsPastTheEdge(self.frames["done"])
        self.assertNoRowRunsPastTheEdge(self.frames["card"])

    # -- the card ----------------------------------------------------------

    def test_the_key_line_is_inside_the_frame(self):
        keys = [
            r
            for r in self.frames["card"]
            if r.startswith("│ Esc") or r.startswith("│ esc")
        ]
        self.assertTrue(keys, self.frames["card"])
        self.assertTrue(keys[0].rstrip().endswith("│"), keys[0])

    def test_the_status_line_leads_with_esc(self):
        # The model's question, asked while its turn runs: Esc stops
        # it.
        last = self.frames["card"][-1]
        self.assertIn("Esc to stop", last)

    def test_the_rule_names_the_question(self):
        self.assertTrue(
            any("question 1 of 3 · Storage" in r for r in self.frames["card"]),
            self.frames["card"],
        )
        self.assertFalse(any("Ask…" in r for r in self.frames["card"]))

    def test_the_write_in_row_is_inside_the_frame(self):
        # The banner's scope line also names this worktree, so the row
        # is picked by its frame, not by the word.
        typed = [r for r in self.frames["typed"] if r.startswith("│ ❯ ")]
        self.assertTrue(typed, self.frames["typed"])
        self.assertIn("ui-rendering", typed[0])
        self.assertTrue(typed[0].rstrip().endswith("│"), typed[0])

    def test_recommended_is_said_once(self):
        row = [r for r in self.frames["card"] if "SQLite" in r][0]
        self.assertNotIn("recommended", row)  # the tag, not the label
        self.assertIn("suggested", row)

    # -- the answer --------------------------------------------------------

    def test_a_long_token_wraps_under_its_indent(self):
        answer = _rows(self.frames["done"], "Two things landed", "Turn")
        pieces = [
            r
            for r in answer
            if "github.com" in r
            or "L120" in r
            or "gateway-calibrate" in r
            or "sessions/" in r
        ]
        self.assertGreaterEqual(len(pieces), 2, answer)
        for r in answer:
            if not r.strip():
                continue
            self.assertTrue(r.startswith("  "), repr(r))
            self.assertLessEqual(len(r), self.cols, r)


class TheBandAndTheCardAtSixty(TheBandAndTheCard):
    cols = 60


class TheApprovalCard(_Widths):
    """Feed B: manual mode, a multi-line command asks for approval, is denied,
    and the turn goes on."""

    cols = 80

    @classmethod
    def setUpClass(cls):
        cls.frames = cls._boot(
            ApprovalFeed,
            [
                ("provider", b"/provider use stub\r", 3.0),
                ("manual", b"/mode manual\r", 3.0),
                ("card", b"do the task\r", 60.0, "Approval"),
                ("held", b"", 2.0),
                ("denied", b"d", 60.0, "Turn"),
            ],
        )

    def test_every_letter_is_on_the_card(self):
        card = _rows(self.frames["held"], "Approval", "└")
        text = "\n".join(card)
        for bit in (
            "o Once",
            "s This session",
            "a Always, this target",
            "e Always, every call",
            "❯ d Deny",
        ):
            self.assertIn(bit, text)
        self.assertNotIn("‹", text)

    def test_the_rule_names_the_tool(self):
        self.assertTrue(
            any("approve · Bash" in r for r in self.frames["held"])
        )

    def test_the_waiting_call_says_so(self):
        live = [r for r in self.frames["held"] if "Bash" in r and "┆" in r][0]
        self.assertIn("waiting", live)

    def test_the_status_line_keeps_esc(self):
        self.assertIn("Esc", self.frames["held"][-1])

    def test_a_denial_is_not_a_failure(self):
        rows = self.frames["denied"]
        self.assertTrue(any("denied" in r and "Bash" in r for r in rows))
        foot = [r for r in rows if "Turn" in r][-1]
        self.assertIn("1 denied", foot)
        self.assertNotIn("✗", foot)

    def test_nothing_runs_past_the_edge(self):
        self.assertNoRowRunsPastTheEdge(self.frames["held"])
        self.assertNoRowRunsPastTheEdge(self.frames["denied"])


class TheCompactionRule(_Widths):
    """Feed C: a conversation big enough to compact, `/compact`, and the
    opening rule read while the summary is being made and the veil once it is
    done."""

    cols = 80

    @classmethod
    def setUpClass(cls):
        cls.frames = cls._boot(
            CompactFeed,
            [
                ("provider", b"/provider use stub\r", 3.0),
                ("task", b"do the task\r", 90.0, "Turn"),
                # A second turn, because the tail anchors the
                # last user message
                ("again", b"and again\r", 30.0, "pong"),
                ("reading", b"/compact now\r", 1.5),
                # Reports done at 3 s, tokens for three seconds
                # after: at 4.5 s the second half is half full.
                ("writing", b"", 3.0),
                ("veil", b"", 60.0, "the veil"),
            ],
            final=LONG_ANSWER,
        )

    def _rule(self, name):
        rows = [r for r in self.frames[name] if "compacting" in r]
        self.assertTrue(rows, self.frames[name][-8:])
        return rows[-1]

    @staticmethod
    def _pct(row):
        import re

        m = re.search(r"(\d+)%", row)
        return int(m.group(1)) if m else -1

    def test_the_word_is_beside_the_eye(self):
        r = self._rule("reading")
        self.assertIn("◉ compacting", r)
        self.assertLess(r.index("◉"), r.index("▓") if "▓" in r else 99)

    def test_the_prompt_half_is_the_servers_report(self):
        r = self._rule("reading")
        self.assertIn("▓", r)  # reported, so solid
        self.assertGreater(self._pct(r), 0)
        self.assertLess(self._pct(r), 50)

    def test_the_summary_half_moves_on_tokens(self):
        r = self._rule("writing")
        self.assertGreaterEqual(self._pct(r), 50)
        self.assertGreater(self._pct(r), self._pct(self._rule("reading")))

    def test_the_clock_and_esc_hold_the_right(self):
        r = self._rule("reading")
        self.assertTrue(r.rstrip().endswith("Esc ━◥"), r)

    def test_the_veil_settles_it(self):
        rows = self.frames["veil"]
        self.assertTrue(any("the veil" in r for r in rows), rows[-10:])
        self.assertFalse(any("compacting" in r for r in rows), rows[-10:])

    def test_nothing_runs_past_the_edge(self):
        for name in ("reading", "writing", "veil"):
            self.assertNoRowRunsPastTheEdge(self.frames[name])


if __name__ == "__main__":
    unittest.main()
