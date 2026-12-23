"""A server's question on the real card, at 80×24."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

import pty_screen as ps  # noqa: E402

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")

# Longer than the card's four rows hold at 80 columns, ending on a word the
# test looks for.
LONG = (
    "Read the thread “Quarterly invoice from Bob Example” (18 messages, "
    "3 attachments) and mark it as read? Reading it shares its contents "
    "with the assistant, which may quote them back to you. This server "
    "asks before every read so that nothing in your inbox reaches a "
    "model you did not mean it to reach. The last word is ENDMARK"
)


class AskingFeed(ps.FeedHandler):
    def rounds(self):
        return [
            ("Read it.", "fake__confirm", {"message": LONG}),
            ("Count.", "fake__count", {}),
            ("Again.", "fake__confirm", {"message": "Send the second one?"}),
            ("Count.", "fake__count", {}),
        ]


DOWN = b"\x1b[B"


@unittest.skipUnless(ps.HAVE_PYTE, "pyte is a test dependency")
class TheQuestionOnTheCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = ps.Driver(cols=80, rows=24, handler=AskingFeed)
        Path(d.home, "mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fake": {
                            "command": sys.executable,
                            "args": [FAKE, "modern"],
                            "env": {"FAKE_MCP_LIST_ASKING": "1"},
                        }
                    }
                }
            )
        )
        with d:
            d._pump(3.0)
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("first", b"do the task\r", 40.0, "Decline"),
                    ("declined", b"\r", 30.0, "Send the second one"),
                    ("allowed", DOWN + b"\r", 30.0, "Turn"),
                ]
            )
            # The turn's requests, not the titler's that follows
            # them.
            cls.requests = [
                r["body"]
                for r in ps.SEEN
                if r.get("method") == "POST"
                and any(
                    m.get("role") == "tool"
                    for m in r["body"].get("messages", [])
                )
            ]

    def results(self, name):
        """The tool results the model was sent for `name`, in order."""
        last = self.requests[-1]["messages"]
        ids = {
            c["id"]
            for m in last
            if m.get("role") == "assistant"
            for c in m.get("tool_calls") or []
            if c["function"]["name"] == name
        }
        return [
            str(m.get("content"))
            for m in last
            if m.get("role") == "tool" and m.get("tool_call_id") in ids
        ]

    def test_the_whole_question_is_on_the_screen(self):
        """Every word of it, with the card up."""
        text = " ".join(" ".join(self.frames["first"]).split())
        self.assertIn("Decline", text)
        for words in ("nothing in your inbox reaches", "ENDMARK"):
            self.assertIn(words, text.replace("│", " ").replace("  ", " "))
        self.assertIn("fake asks", text)

    @staticmethod
    def said(content: str) -> str:
        import re

        content = re.sub(
            r"<system_note_(\w+)[^>]*>.*?</system_note_\1>",
            "",
            content,
            flags=re.S,
        )
        return re.sub(r"<[^>]*>", "", content).strip().splitlines()[-1]

    def test_enter_alone_declines_and_sends_nothing(self):
        first, _ = self.results("fake__confirm")
        self.assertIn("the user denied this", first)
        self.assertEqual(self.said(self.results("fake__count")[0]), "1")

    def test_the_second_row_allows(self):
        _, second = self.results("fake__confirm")
        self.assertIn("confirmed {}", second)
        self.assertIn('route="the user approved this call"', second)
        # Two more: the call that asked and the retry that answered.
        self.assertEqual(self.said(self.results("fake__count")[1]), "3")


class FieldsFeed(ps.FeedHandler):
    def rounds(self):
        return [
            (
                "One.",
                "fake__confirm",
                {"message": "First form?", "schema": "fields"},
            ),
            (
                "Two.",
                "fake__confirm",
                {"message": "Second form?", "schema": "fields"},
            ),
            (
                "Three.",
                "fake__confirm",
                {"message": "Third form?", "schema": "box"},
            ),
            (
                "Four.",
                "fake__confirm",
                {"message": "Fourth form?", "schema": "fields"},
            ),
            ("Count.", "fake__count", {}),
        ]


# The review reads "Your answers" over the answers since the kit's look; it
# read "review
NAME, COUNT, REVIEW = "Name (needed)", "count (a whole", "Your answers"


@unittest.skipUnless(ps.HAVE_PYTE, "pyte is a test dependency")
class AFormWithFieldsOnTheCard(unittest.TestCase):
    """What the real card hands back for a tab typed into, a yes-or-no and a
    tab passed by with Enter."""

    @classmethod
    def setUpClass(cls):
        d = ps.Driver(cols=80, rows=30, handler=FieldsFeed)
        Path(d.home, "mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fake": {
                            "command": sys.executable,
                            "args": [FAKE, "modern"],
                            "env": {"FAKE_MCP_LIST_ASKING": "1"},
                        }
                    }
                }
            )
        )
        with d:
            d._pump(3.0)
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("one", b"do the task\r", 40.0, "First form?"),
                    ("one-send", DOWN + b"\r", 10.0, NAME),
                    ("one-name", b"Ada\r", 10.0, COUNT),
                    ("one-count", b"3\r", 10.0, REVIEW),
                    ("two", b"\r", 30.0, "Second form?"),
                    ("two-a", b"\r", 10.0, NAME),
                    ("two-b", b"\r", 10.0, COUNT),
                    ("two-c", b"\r", 10.0, REVIEW),
                    ("three", b"\r", 30.0, "Third form?"),
                    ("three-send", DOWN + b"\r", 10.0, "Archive it too ("),
                    ("three-box", b"\r", 10.0, REVIEW),
                    ("four", b"\r", 30.0, "Fourth form?"),
                    ("four-send", DOWN + b"\r", 10.0, NAME),
                    ("four-a", b"\r", 10.0, COUNT),
                    ("four-b", b"\r", 10.0, REVIEW),
                    ("again", b"\r", 10.0, "Not sent yet"),
                    ("again-a", b"\r", 10.0, NAME),
                    ("again-b", b"\r", 10.0, COUNT),
                    ("again-c", b"\r", 10.0, REVIEW),
                    ("end", b"\r", 30.0, "Turn"),
                ]
            )
            cls.requests = [
                r["body"]
                for r in ps.SEEN
                if r.get("method") == "POST"
                and any(
                    m.get("role") == "tool"
                    for m in r["body"].get("messages", [])
                )
            ]

    results = TheQuestionOnTheCard.results
    said = staticmethod(TheQuestionOnTheCard.said)

    def test_filled_and_sent(self):
        first = self.results("fake__confirm")[0]
        self.assertIn('confirmed {"count": 3, "name": "Ada"}', first)
        self.assertIn('route="the user approved this call"', first)

    def test_enter_alone_through_every_tab_declines(self):
        self.assertIn("the user denied this", self.results("fake__confirm")[1])

    def test_a_yes_or_no_passed_by_is_no(self):
        self.assertIn(
            'confirmed {"archive": false}', self.results("fake__confirm")[2]
        )

    def test_a_needed_field_left_blank_puts_the_card_back(self):
        again = " ".join(" ".join(self.frames["again"]).split())
        self.assertIn("Not sent yet: Name: it is needed", again)
        self.assertIn("the user denied this", self.results("fake__confirm")[3])

    def test_the_server_saw_only_what_was_sent(self):
        self.assertEqual(self.said(self.results("fake__count")[0]), "6")


# Numbered, so a frame says exactly which words it shows.
NUMBERED = "STARTMARK " + " ".join(f"w{i:03d}" for i in range(260))
NUMBERED += " ENDMARK"


class LongFeed(ps.FeedHandler):
    def rounds(self):
        return [("Ask.", "fake__confirm", {"message": NUMBERED, "id": "t1"})]


@unittest.skipUnless(ps.HAVE_PYTE, "pyte is a test dependency")
class PageUpBehindTheCard(unittest.TestCase):
    """The copy said above the card is the user's whole look at a long
    question, so PgUp has to reach every row of it."""

    @classmethod
    def setUpClass(cls):
        d = ps.Driver(cols=80, rows=24, handler=LongFeed)
        Path(d.home, "mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "fake": {
                            "command": sys.executable,
                            "args": [FAKE, "modern"],
                            "env": {"FAKE_MCP_LIST_ASKING": "1"},
                        }
                    }
                }
            )
        )
        steps = [
            ("provider", b"/provider use stub\r", 3.0),
            ("card", b"do the task\r", 40.0, "Decline"),
        ] + [(f"up{i}", b"\x1b[5~", 1.0) for i in range(12)]
        with d:
            d._pump(3.0)
            cls.frames = d.run(steps)

    def test_every_row_is_reached(self):
        import re

        seen, words = set(), set()
        for name, rows in self.frames.items():
            if name in ("boot", "provider"):
                continue
            above = "\n".join(rows).split("┌╴Question")[0]
            seen.update(re.findall(r"STARTMARK|ENDMARK|Called with", above))
            words.update(int(w) for w in re.findall(r"w(\d{3})", above))
        self.assertEqual(
            sorted(set(range(260)) - words), [], "rows PgUp never showed"
        )
        self.assertEqual(seen, {"STARTMARK", "ENDMARK", "Called with"})


if __name__ == "__main__":
    unittest.main()
