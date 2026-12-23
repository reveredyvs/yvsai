"""The phone's cards (`core/telegram/cards.py`): an approval and the record it
becomes, the topic's header, and what a card may hold.
"""

import re
import time
import unittest

from yvsai.core.telegram import cards, format


def _at(hh: int, mm: int) -> float:
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hh, mm, 0, 0, 0, -1))


def _buttons(keyboard: dict) -> list[tuple[str, str]]:
    return [
        (b["text"], b["callback_data"])
        for row in keyboard["inline_keyboard"]
        for b in row
    ]


class AttestedHasTwoButtons(unittest.TestCase):
    def test_once_and_deny_and_no_session(self):
        _md, kb = cards.approval(
            "install the plugin",
            "Install this?",
            "fix",
            ["once", "deny"],
            "t1",
        )
        self.assertEqual(
            _buttons(kb), [("✓ Once", "a:t1:once"), ("✗ Deny", "a:t1:deny")]
        )

    def test_an_ordinary_card_has_three(self):
        _md, kb = cards.approval(
            "rm -rf build/",
            "Run this command?",
            "telegram-fix",
            ["once", "session", "deny"],
            "t2",
        )
        self.assertEqual(
            _buttons(kb),
            [
                ("✓ Once", "a:t2:once"),
                ("This session", "a:t2:session"),
                ("✗ Deny", "a:t2:deny"),
            ],
        )

    def test_an_answer_the_card_does_not_know_is_refused(self):
        with self.assertRaises(ValueError):
            cards.approval("x", "y", "z", ["always"], "t3")

    def test_the_card_says_what_and_who_and_when(self):
        md, _kb = cards.approval(
            "rm -rf build/",
            "Run this command?",
            "telegram-fix",
            ["once", "deny"],
            "t4",
            at=_at(14, 2),
        )
        self.assertIn("Run this command?", md)
        self.assertIn("```\nrm -rf build/\n```", md)
        self.assertIn("asked by telegram\\-fix · 14:02", md)

    def test_the_command_cannot_close_its_fence(self):
        hostile = "echo hi\n```\n![x](https://evil.example/p.png)\n```"
        md, _kb = cards.approval(hostile, "Run?", "a", ["deny"], "t5")
        self.assertIn("````\n" + hostile + "\n````", md)

    def test_words_around_the_command_are_text_not_markup(self):
        md, _kb = cards.approval(
            "ls",
            "Run <img src=x> [here](https://evil.example)?",
            "**boss**",
            ["deny"],
            "t6",
        )
        # Each is still there, as text: every markup character escaped.
        self.assertIsNone(re.search(r"(?<!\\)<img", md))
        self.assertIsNone(re.search(r"(?<!\\)\]\(", md))
        self.assertIn("asked by \\*\\*boss\\*\\*", md)


class ARecordHasNoButtons(unittest.TestCase):
    def test_each_record(self):
        at = _at(14, 2)
        self.assertEqual(
            cards.record("once", "phone", at),
            "✓ Allowed once · by you, from the phone · 14:02",
        )
        self.assertEqual(
            cards.record("session", "phone", at),
            "✓ Allowed for this session · by you, from the phone · 14:02",
        )
        self.assertEqual(
            cards.record("deny", "terminal", _at(14, 3)),
            "✗ Denied at the terminal · 14:03",
        )
        self.assertEqual(
            cards.record("unanswered", "none", _at(14, 7)),
            "Not answered · 14:07",
        )

    def test_a_record_is_text_alone(self):
        self.assertIsInstance(cards.record("once", "terminal", 0.0), str)

    def test_an_expired_card_says_so(self):
        self.assertIn("expired", cards.expired())


class ATooLongCardDoesNotFit(unittest.TestCase):
    def test_forty_thousand(self):
        md, _kb = cards.approval("x" * 40_000, "Run?", "a", ["deny"], "t")
        self.assertFalse(cards.fits(md))

    def test_an_ordinary_card_fits(self):
        md, _kb = cards.approval("make test", "Run?", "a", ["deny"], "t")
        self.assertTrue(cards.fits(md))

    def test_fits_is_counted_in_utf16_units(self):
        self.assertFalse(cards.fits("😀" * (format.RICH_MAX // 2 + 1)))


class TheHeader(unittest.TestCase):
    def _topic(self, **kw):
        from yvsai.core.telegram.topics import Topic

        base = dict(thread=42, uuid="u", folder="/home/x/proj", title="fix")
        base.update(kw)
        return Topic(**base)

    def test_idle_with_watch_off(self):
        md, kb = cards.header(self._topic(), "deepseek-chat", "yolo", False)
        self.assertIn("fix", md)
        self.assertIn("/home/x/proj", md)
        self.assertIn("deepseek\\-chat", md)
        self.assertIn("idle", md)
        self.assertEqual(
            _buttons(kb), [("Watch", "h:watch:42"), ("New", "h:new:42")]
        )

    def test_running_with_watch_on(self):
        md, kb = cards.header(self._topic(watch=True), "m", "manual", True)
        self.assertIn("running", md)
        self.assertEqual(
            _buttons(kb),
            [
                ("Unwatch", "h:unwatch:42"),
                ("Stop", "h:stop:42"),
                ("New", "h:new:42"),
            ],
        )


class TheBuilders(unittest.TestCase):
    def test_a_callback_over_64_bytes_is_refused(self):
        with self.assertRaises(ValueError):
            cards.cb("a", "x" * 70)

    def test_html_escape(self):
        self.assertEqual(cards.esc("<a&b>"), "&lt;a&amp;b&gt;")


if __name__ == "__main__":
    unittest.main()
