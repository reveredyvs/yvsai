"""Markdown as it streams."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

NESTED = (
    "the levels:\n\n- top level\n  - one in\n    - two in\n- back to the top\n"
)
FLAT = "the levels:\n\n- one\n- two\n- three\n"


class ListsKeepTheirShape(unittest.TestCase):
    def render(self, md: str) -> list[str]:
        from yvsai.ui import render, theme

        buf = io.StringIO()
        render.set_sink(buf)
        render.set_width_hook(lambda: 80)  # width() is this minus two
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_sink, io.StringIO())
        sw = render.StreamWriter(theme.get(theme.DEFAULT))
        for ch in md:
            sw.feed(ch)
        sw.finish()
        return [
            _ANSI.sub("", ln)
            for ln in buf.getvalue().splitlines()
            if ln.strip()
        ]

    def depths(self, md: str) -> dict[str, int]:
        """Indent of each list ROW, keyed by its text."""
        out = {}
        for row in self.render(md):
            stripped = row.strip()
            if not (stripped.startswith("•") or re.match(r"\d+\.", stripped)):
                continue
            body = re.sub(r"^(?:•|\d+\.)\s*", "", stripped)
            out[body] = len(row) - len(row.lstrip())
        return out

    def test_each_level_is_further_in_than_its_parent(self):
        d = self.depths(NESTED)
        self.assertLess(d["top level"], d["one in"])
        self.assertLess(d["one in"], d["two in"])

    def test_a_sibling_returns_to_its_own_level(self):
        d = self.depths(NESTED)
        self.assertEqual(d["top level"], d["back to the top"])

    def test_a_flat_list_is_unchanged(self):
        # The control.
        d = self.depths(FLAT)
        self.assertEqual(
            len(set(d.values())), 1, f"a flat list drew at {set(d.values())}"
        )

    def test_a_numbered_list_nests_too(self):
        d = self.depths("the levels:\n\n1. first\n   1. inner\n2. second\n")
        self.assertLess(d["first"], d["inner"])
        self.assertEqual(d["first"], d["second"])


class ThereIsOneMarkdownRenderer(unittest.TestCase):
    def test_the_rich_markdown_path_is_gone(self):
        from yvsai.ui import render

        self.assertFalse(
            hasattr(render, "md"),
            "render.md() is back; StreamWriter is the markdown path",
        )

    def test_the_streaming_path_is_still_there(self):
        # The control. Deleting both would pass the test above.
        from yvsai.ui import render

        self.assertTrue(hasattr(render, "StreamWriter"))


if __name__ == "__main__":
    unittest.main()


URL = "https://github.com/acmecorp/yvsai/blob/main/src/yvsai/gateway/windows.py#L120-L164?ref=calibrate&window=five-hours"
PATH = "/home/sam/.yvsai/projects/github-com-acmecorp-yvsai/sessions/0123456789abcdef0123456789abcdef/gateway-calibrate.log"


class ALongTokenKeepsTheIndent(ListsKeepTheirShape):
    """A token longer than the line is split at the width and every piece keeps
    the indent."""

    # The stream's first line carries no indent of its own: the answer's `▎
    # ` gutter is printed ahead of it by the caller.

    def test_in_a_paragraph(self):
        lines = self.render(f"The arithmetic is at {URL} for the curious.\n")
        self.assertGreater(len(lines), 1)
        for ln in lines:
            self.assertLessEqual(len(ln), 78, ln)
        for ln in lines[1:]:
            self.assertTrue(ln.startswith("  "), repr(ln))
        self.assertIn("ref=calibrate", "".join(lines))

    def test_a_bare_path_line(self):
        lines = self.render(f"The log is at {PATH}.\n")
        for ln in lines:
            self.assertLessEqual(len(ln), 78, ln)
        for ln in lines[1:]:
            self.assertTrue(ln.startswith("  "), repr(ln))
        self.assertIn("gateway-calibrate.log", "".join(lines))

    def test_inside_a_bullet(self):
        lines = self.render(f"- see {URL} for the arithmetic\n- and another\n")
        first = [ln for ln in lines if "see" in ln][0]
        self.assertTrue(first.lstrip().startswith("•"), first)
        for ln in lines:
            self.assertLessEqual(len(ln), 78, ln)
        # Continuations sit under the bullet's text, never at column 0.
        tails = [ln for ln in lines if "•" not in ln]
        self.assertTrue(tails, lines)
        for ln in tails:
            self.assertTrue(ln.startswith("    "), repr(ln))
