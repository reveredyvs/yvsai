"""The list you pick a conversation out of is readable."""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import settings as store  # noqa: E402
from yvsai.store.db import Database  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402


class Titles(unittest.TestCase):
    def test_a_command_note_is_not_a_title(self):
        self.assertEqual(
            store.listing_title(
                "[I ran the command /new in this app myself]", 7
            ),
            "session 7",
        )

    def test_a_harness_note_is_not_a_title(self):
        self.assertEqual(
            store.listing_title("[System: the user ran /resume 0 here]", 7),
            "session 7",
        )

    def test_a_line_this_program_printed_is_not_a_title(self):
        for raw in (
            "◆ brave npx -y @brave/brave-search-mcp-server 8 tools",
            "✓ adopted running server · Qwen3.5-4B",
            "⚠ settings: max_tokens was frozen into your settings file",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(store.listing_title(raw, 3), "session 3")

    def test_only_the_first_line_of_a_stored_title(self):
        got = store.listing_title("real title\nand its output\nand more", 3)
        self.assertEqual(got, "real title")
        self.assertNotIn("\n", got)

    def test_a_real_title_is_left_alone(self):
        for raw in (
            "hello baby",
            "Do a final whole-branch code review of the NewsFetch branch",
            "ask me questions",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(store.listing_title(raw, 3), raw)

    def test_a_bracket_you_typed_survives(self):
        self.assertEqual(
            store.listing_title("[TODO] fix the parser", 3),
            "[TODO] fix the parser",
        )


class TheRows(unittest.TestCase):
    def setUp(self):
        import yvsai.store.db as dbm

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name) / "t.db")
        old = dbm._db
        dbm._db = db
        self.addCleanup(lambda: setattr(dbm, "_db", old))
        for title in [
            "hi",
            "Do a final whole-branch code review of the NewsFetch branch "
            "and write up everything you find in one long report",
            "[I ran the command /new in this app myself]",
        ] + [f"conversation {i}" for i in range(12)]:
            sid = db.new_session("m", {})
            db.set_title(sid, title)
            db.add_message(sid, 0, "user", "x")
            db.add_message(sid, 1, "assistant", "y")

    def drawn(self, cols: int = 100) -> list[str]:
        class Sink(StringIO):
            def isatty(self):
                return True

        from yvsai.commands import session as session_cmds

        sink = Sink()
        render.set_sink(sink)
        render.set_width_hook(lambda: cols)
        try:
            fake = type("F", (), {"t": theme.get(theme.DEFAULT)})()
            session_cmds.cmd_resume(fake, "")
        finally:
            render.set_sink(None)
            render.set_width_hook(None)
        plain = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", sink.getvalue())
        return [ln.rstrip() for ln in plain.split("\n") if ln.strip()]

    def test_no_row_overruns_the_terminal(self):
        for cols in (60, 80, 100, 140):
            with self.subTest(cols=cols):
                for row in self.drawn(cols):
                    self.assertLessEqual(len(row), cols, repr(row))

    def test_the_columns_line_up(self):
        """Every hint starts in the same column, or it is not a table."""
        rows = [r for r in self.drawn() if " msg" in r]
        self.assertGreater(len(rows), 10, "need past row 9 for this to bite")
        starts = {r.index(" msg") for r in rows}
        self.assertEqual(
            len(starts), 1, f"the hint starts in {len(starts)} columns"
        )

    def test_the_titles_start_in_one_column(self):
        """Right-aligned index, so row 9 and row 10 begin their titles in the
        same place."""
        rows = [r for r in self.drawn() if " msg" in r]
        cols = {r.index("conversation") for r in rows if "conversation" in r}
        self.assertGreater(len(rows), 10, "need past row 9 for this to bite")
        self.assertEqual(len(cols), 1, f"titles start in columns {cols}")


if __name__ == "__main__":
    unittest.main()
