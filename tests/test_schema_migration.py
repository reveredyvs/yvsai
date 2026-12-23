"""A column added to the schema arrives in databases that already exist."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store.db import Database  # noqa: E402

# The messages table, because that is the one the fixture below can put back to
# its older shape. sessions.settings goes through the same loop.
ADDED = [
    ("messages", "superseded"),
    ("messages", "parts"),
    ("messages", "created"),
]


class AnOlderDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "old.db"

    def _strip(self) -> None:
        """Rebuild `messages` without the columns added since, and claim the
        current version."""
        d = Database(self.path)
        d.add_message(d.new_session("m", {}), 0, "user", "hello")
        c = sqlite3.connect(self.path)
        c.executescript(
            "ALTER TABLE messages RENAME TO m_old;"
            "CREATE TABLE messages ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " session_id INTEGER NOT NULL, seq INTEGER NOT NULL,"
            " role TEXT NOT NULL, content TEXT NOT NULL,"
            " tool_calls TEXT, tool_call_id TEXT, name TEXT);"
            "INSERT INTO messages (id, session_id, seq, role, content,"
            " tool_calls, tool_call_id, name)"
            " SELECT id, session_id, seq, role, content, tool_calls,"
            "        tool_call_id, name FROM m_old;"
            "DROP TABLE m_old;"
            "PRAGMA user_version = 99;"
        )
        c.commit()
        c.close()

    def _columns(self, table: str) -> set[str]:
        c = sqlite3.connect(self.path)
        try:
            return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        finally:
            c.close()

    def test_the_columns_arrive_even_at_a_newer_version_number(self):
        self._strip()
        for table, col in ADDED:
            self.assertNotIn(col, self._columns(table), "the fixture is wrong")

        Database(self.path)  # opening is the whole migration

        for table, col in ADDED:
            with self.subTest(column=col):
                self.assertIn(
                    col,
                    self._columns(table),
                    f"{table}.{col} was skipped — a schema change that "
                    f"reaches nobody is worse than one that fails loudly",
                )

    def test_and_then_a_message_can_actually_be_written(self):
        """The assertion the boot failure was: the columns existing is not the
        point, INSERT succeeding is."""
        self._strip()
        d = Database(self.path)
        sid = d.new_session("m", {})
        d.add_message(sid, 1, "user", "written after the upgrade")
        self.assertEqual(
            [m["content"] for m in d.load_messages(sid)],
            ["written after the upgrade"],
        )

    def test_the_rows_that_were_there_are_still_there(self):
        self._strip()
        d = Database(self.path)
        self.assertIn("hello", [m["content"] for m in d.load_messages(1)])


if __name__ == "__main__":
    unittest.main()
