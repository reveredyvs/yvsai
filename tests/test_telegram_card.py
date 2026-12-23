"""The card primitives: HTML escaping, and keyboard builders."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class Escape(unittest.TestCase):
    def _c(self):
        from yvsai.core.telegram import cards as tgcard

        return tgcard

    def test_escapes_the_three_that_matter(self):
        self.assertEqual(
            self._c().esc("a < b & c > d"), "a &lt; b &amp; c &gt; d"
        )

    def test_ampersand_first(self):
        # &lt; must not become &amp;lt
        self.assertEqual(self._c().esc("<"), "&lt;")
        self.assertEqual(self._c().esc("&"), "&amp;")

    def test_a_hostile_grep_result_cannot_inject(self):
        out = self._c().esc("<script>alert(1)</script>")
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)


class Keyboards(unittest.TestCase):
    def _c(self):
        from yvsai.core.telegram import cards as tgcard

        return tgcard

    def test_inline_builds_the_markup(self):
        c = self._c()
        kb = c.inline([[("✅ Approve", "ap:1:y"), ("❌ Deny", "ap:1:n")]])
        self.assertEqual(
            kb,
            {
                "inline_keyboard": [
                    [
                        {"text": "✅ Approve", "callback_data": "ap:1:y"},
                        {"text": "❌ Deny", "callback_data": "ap:1:n"},
                    ]
                ]
            },
        )

    def test_callback_data_over_64_bytes_is_a_loud_error(self):
        c = self._c()
        with self.assertRaises(ValueError):
            c.inline([[("x", "d" * 65)]])

    def test_cb_joins_and_validates(self):
        c = self._c()
        self.assertEqual(c.cb("ap", 12, "y"), "ap:12:y")
        with self.assertRaises(ValueError):
            c.cb("x" * 70)

    def test_reply_keyboard_is_persistent_and_resized(self):
        c = self._c()
        kb = c.reply_keyboard([["◉ Status", "⟳ Loop"], ["⏻ Bridge"]])
        self.assertTrue(kb["resize_keyboard"])
        self.assertTrue(kb.get("is_persistent"))
        self.assertEqual(kb["keyboard"][0][0], {"text": "◉ Status"})


if __name__ == "__main__":
    unittest.main()
