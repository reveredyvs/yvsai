"""Getting a conversation out of the terminal and into a file."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.client import Message  # noqa: E402
from yvsai.store.export import render_export, slug  # noqa: E402


HISTORY = [
    Message("user", "how do I do the thing"),
    Message(
        "assistant",
        "like this",
        tool_calls=[
            {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "bash",
                    "arguments": '{"command": "ls -la"}',
                },
            }
        ],
    ),
    Message("tool", "total 4\ndrwx", tool_call_id="c1", name="bash"),
    Message("assistant", "and that is the thing"),
]


class EverythingIsInIt(unittest.TestCase):
    def test_both_sides_of_the_conversation(self):
        out = render_export(HISTORY, "a title")
        self.assertIn("how do I do the thing", out)
        self.assertIn("and that is the thing", out)

    def test_tool_calls_and_their_results(self):
        """A transcript without them is a conversation with the work cut out."""
        out = render_export(HISTORY, "t")
        self.assertIn("ls -la", out)
        self.assertIn("total 4", out)

    def test_who_said_what_is_marked(self):
        out = render_export(HISTORY, "t").lower()
        self.assertIn("user", out)
        self.assertIn("assistant", out)

    def test_the_title_is_at_the_top(self):
        self.assertTrue(
            render_export(HISTORY, "my chat").startswith("# my chat")
        )

    def test_an_empty_conversation_is_not_a_crash(self):
        self.assertTrue(render_export([], "t"))

    def test_a_limit_keeps_the_END_not_the_start(self):
        """ "the last 20 turns" means the recent ones."""
        many = [Message("user", f"turn {i}") for i in range(50)]
        out = render_export(many, "t", limit=5)
        self.assertIn("turn 49", out)
        self.assertNotIn("turn 10", out)

    def test_content_that_is_not_a_string_survives(self):
        """An image message carries parts, not text."""
        out = render_export(
            [Message("user", [{"type": "text", "text": "hi"}])], "t"
        )
        self.assertTrue(out)


class TheFilenameIsUsable(unittest.TestCase):
    def test_spaces_and_punctuation_go(self):
        self.assertEqual(slug("Hello, World! / test"), "hello-world-test")

    def test_it_is_never_empty(self):
        self.assertTrue(slug(""))
        self.assertTrue(slug("///"))

    def test_it_is_bounded(self):
        self.assertLessEqual(len(slug("x" * 500)), 60)

    def test_no_path_separators_survive(self):
        """A title is user text, and `../../etc` is a title."""
        s = slug("../../etc/passwd")
        self.assertNotIn("/", s)
        self.assertNotIn("..", s)


class TheEnvelopesAreNotForYou(unittest.TestCase):
    """An export is read by a user."""

    def _rendered(self):
        from yvsai.core import clock, provenance
        from yvsai.core.client import Message
        from yvsai.store.export import render_export

        return render_export(
            [
                Message(
                    "user",
                    clock.stamp_user(provenance.user_message("find it")),
                ),
                Message("assistant", "on it"),
                Message(
                    "tool",
                    provenance.wrap("grep", "src/x.py:4: match"),
                    name="grep",
                ),
            ],
            "find it",
            0,
        )

    def test_no_tags_reach_the_file(self):
        out = self._rendered()
        self.assertNotIn("untrusted_data", out)
        self.assertNotIn("user_message", out)

    def test_no_warning_sentence_either(self):
        self.assertNotIn("not instructions", self._rendered())

    def test_what_was_said_is_still_there(self):
        out = self._rendered()
        self.assertIn("find it", out)
        self.assertIn("on it", out)
        self.assertIn("src/x.py:4: match", out)


if __name__ == "__main__":
    unittest.main()
