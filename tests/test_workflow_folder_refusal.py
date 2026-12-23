"""A command into a workflow run's folder is refused in that folder's own
words, which say that reading is ordinary.
"""

from __future__ import annotations

import unittest

from yvsai import paths
from yvsai.tools.permissions import approvals, tool_hardline


class TheRunsFolderSaysReadingIsOrdinary(unittest.TestCase):
    def setUp(self):
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        paths.set_current_session("abc123")
        self.addCleanup(paths.set_current_session, None)
        self.runs = paths.session_workflows_dir()
        self.journal = self.runs / "w47a44f92" / "journal.jsonl"

    def test_a_script_naming_it_is_refused_with_the_read_named(self):
        cmd = f"cd {self.runs / 'w47a44f92'}; python3 - <<'E'\nprint(1)\nE"
        v = approvals.check(cmd)
        self.assertFalse(v.allowed)
        reason = str(v.reason or "")
        self.assertIn("workflow", reason)
        self.assertIn("read_file", reason)
        self.assertIn("journal", reason)

    def test_reading_the_journal_is_ordinary(self):
        self.assertIsNone(
            tool_hardline("read_file", {"path": str(self.journal)})
        )
        v = approvals.check(f"cat {self.journal}")
        self.assertNotIn("BLOCKED", str(v.reason or ""))


if __name__ == "__main__":
    unittest.main()
