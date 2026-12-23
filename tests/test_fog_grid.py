"""The fog band's grid."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

WIDTHS = (60, 80, 100, 120)


class TheGrid(unittest.TestCase):
    def row(self, **kw):
        from yvsai.ui import fog

        base = dict(
            mark="⧫", verb="Fetch", arg="https://x.dev/a", result="200"
        )
        base.update(kw)
        return fog.Row(**base)

    def test_a_row_is_exactly_the_width_asked_for(self):
        from yvsai.ui import fog
        from yvsai.ui.render import visible_len

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                line = fog.plain(self.row(), cols)
                self.assertEqual(visible_len(line), cols)

    def test_the_verb_column_is_the_same_everywhere(self):
        from yvsai.ui import fog

        at = []
        for verb in ("Web", "Fetch", "Bash", "Compute", "Read"):
            line = fog.plain(self.row(verb=verb), 80)
            at.append(line.index(verb))
        self.assertEqual(len(set(at)), 1, f"verb drifted: {at}")

    def test_the_result_is_flush_right(self):
        from yvsai.ui import fog

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                line = fog.plain(self.row(result="200"), cols)
                self.assertTrue(
                    line.rstrip().endswith("200"), repr(line[-12:])
                )

    def test_a_long_argument_keeps_both_ends(self):
        from yvsai.ui import fog

        url = (
            "https://www.htx.com/news/polymarket-2025-in-depth-report-on-"
            "six-profit-models-startin-505NYdQo/"
        )
        line = fog.plain(self.row(arg=url), 80)
        self.assertIn("htx.com", line)
        self.assertIn("505NYdQo", line)
        self.assertIn("…", line)

    def test_the_argument_never_reaches_the_result(self):
        from yvsai.ui import fog

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                line = fog.plain(
                    self.row(arg="x" * 400, result="5 calls"), cols
                )
                self.assertTrue(line.rstrip().endswith("5 calls"))
                self.assertIn("  ", line, "no gap between arg and result")

    def test_a_seven_letter_verb_does_not_shear_the_argument(self):
        # "compute", "message", "scratch", "suggest" and "present" are
        # all seven.
        from yvsai.ui import fog

        short = fog.plain(self.row(verb="Web"), 80)
        longv = fog.plain(self.row(verb="Compute"), 80)
        self.assertEqual(short.index("http"), longv.index("http"))

    def test_the_gutter_marks_every_row(self):
        from yvsai.ui import fog

        for cols in WIDTHS:
            with self.subTest(cols=cols):
                self.assertTrue(fog.plain(self.row(), cols).startswith("  ┆ "))

    def test_a_narrow_result_never_loses_its_tail(self):
        # The silent truncation. At 60 columns "21 calls · 20 ✓ 1 ✗"
        # cropped to "21 calls · 20 ✓".
        from yvsai.ui import fog

        line = fog.plain(
            self.row(result="21 calls · 20 ✓  1 ✗", arg="make test"), 60
        )
        self.assertIn("1 ✗", line)
        self.assertIn("21", line)

    def test_a_narrow_result_keeps_its_head_too(self):
        from yvsai.ui import fog

        line = fog.plain(
            self.row(result="exit 2 · unexpected EOF", arg="x"), 60
        )
        self.assertIn("exit 2", line)

    def test_a_row_with_no_result_is_still_full_width(self):
        # todo and who carry no result; the row must not collapse or
        # the band stops being a grid.
        from yvsai.ui import fog
        from yvsai.ui.render import visible_len

        self.assertEqual(visible_len(fog.plain(self.row(result=""), 80)), 80)


class TheVerbColumn(unittest.TestCase):
    """Every tool's name, fitted into seven columns."""

    def displays(self) -> list[str]:
        """Every tool's display name."""
        import os
        import tempfile

        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.cron import CRON_TOOLS

        tools = list(BUILTIN_TOOLS) + list(CRON_TOOLS)
        return [getattr(t, "display", "") or t.name for t in tools]

    def test_every_tool_fits_the_column(self):
        from yvsai.ui import fog

        found = self.displays()
        self.assertGreater(len(found), 10, "the tool list came back empty")
        for display in found:
            with self.subTest(display=display):
                self.assertLessEqual(len(fog.verb_for(display)), fog.VERB_W)

    def test_no_two_different_names_collapse_to_one_verb(self):
        """Two tools may share a verb only if they share a name."""
        from yvsai.ui import fog

        seen: dict[str, str] = {}
        for display in self.displays():
            verb = fog.verb_for(display)
            key = display.lower()
            if verb in seen and seen[verb] != key:
                self.fail(f"{display!r} and {seen[verb]!r} both -> {verb!r}")
            seen[verb] = key

    def test_the_settled_names(self):
        from yvsai.ui import fog

        self.assertEqual(fog.verb_for("Message"), "Message")
        self.assertEqual(fog.verb_for("Message user"), "Notify")
        self.assertEqual(fog.verb_for("Bash"), "Bash")
        self.assertEqual(fog.verb_for("Web"), "Web")

    def test_an_unknown_tool_still_gets_a_verb(self):
        # MCP tools arrive at runtime with names nobody here chose.
        from yvsai.ui import fog

        v = fog.verb_for("some-extremely-long-mcp-tool-name")
        self.assertLessEqual(len(v), fog.VERB_W)
        self.assertTrue(v.strip())


if __name__ == "__main__":
    unittest.main()
