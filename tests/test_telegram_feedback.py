"""A message's markdown renders on the phone, and a tag a tool printed stays
inert.
"""

from __future__ import annotations

import unittest

from yvsai.core.telegram import format as tgformat


class CleanOutput(unittest.TestCase):
    def test_markdown_renders_rather_than_showing_asterisks(self):
        out = tgformat.to_html("**Waiting mode** — you replied *Ok*")
        self.assertIn("<b>Waiting mode</b>", out)
        self.assertIn("<i>Ok</i>", out)
        self.assertNotIn("**", out)

    def test_a_tag_from_a_tool_stays_inert(self):
        out = tgformat.to_html("a <b>tag</b> a tool printed")
        self.assertIn("&lt;b&gt;", out)  # escaped, not rendered


if __name__ == "__main__":
    unittest.main()
