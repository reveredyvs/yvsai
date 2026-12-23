"""A language server's word on an edit, in the turn that made it."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests.test_security_deliver import Rig, call, text
from yvsai.core import provenance
from yvsai.core.lsp import servers


def diagnosis(path, **_kw):
    # Built when the loop asks, inside the round: a container minted before
    # the round's mark would be broken as a replay.
    note = (
        provenance.system_note(
            "[System: after this edit the language server fake reports 1 "
            "error in a.py.]",
            kind="lsp_diagnostics",
        )
        + "\n"
        + provenance.wrap("language server fake", "a.py:1:1: error: x")
    )
    return servers.Diagnosis("fake", 1, 0, note, ["a.py:1:1: error: x"])


class AnEditInATurn(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(self)
        self.rig.sess.settings["security_review"] = False

    def tool_message(self) -> str:
        second = self.rig.turn_requests()[1]
        tools = [m for m in second["messages"] if m["role"] == "tool"]
        return json.dumps(tools[-1]["content"])

    def test_the_note_rides_after_the_result_outside_its_envelope(self):
        path = str(self.rig.repo / "a.py")
        with mock.patch.object(
            servers, "after_write", side_effect=diagnosis
        ) as asked:
            self.rig.turn(
                "write it",
                call("write_file", path=path, content="x\n"),
                text("done"),
            )
        asked.assert_called_once()
        self.assertEqual(asked.call_args.args[0], path)
        got = self.tool_message()
        self.assertIn("system_note_", got)
        self.assertIn("lsp_diagnostics", got)
        self.assertIn("a.py:1:1: error: x", got)
        # Whole, not broken as a forgery, and after the tool's own
        # words.
        self.assertNotIn("\\\\<system_note", got)
        close = got.index("</tool_result_")
        self.assertGreater(got.index("lsp_diagnostics"), close)

    def test_the_row_counts_the_issues(self):
        path = str(self.rig.repo / "a.py")
        with mock.patch.object(servers, "after_write", side_effect=diagnosis):
            self.rig.turn(
                "write it",
                call("write_file", path=path, content="x\n"),
                text("done"),
            )
        self.assertIn("1 issue", self.rig.screen_text())

    def test_no_server_adds_nothing(self):
        path = str(self.rig.repo / "a.py")
        with mock.patch.object(servers, "after_write", return_value=None):
            self.rig.turn(
                "write it",
                call("write_file", path=path, content="x\n"),
                text("done"),
            )
        self.assertNotIn("lsp_diagnostics", self.tool_message())
        self.assertNotIn("issue", self.rig.screen_text())

    def test_a_failed_edit_asks_nothing(self):
        path = str(self.rig.repo / "missing.py")
        with mock.patch.object(servers, "after_write") as asked:
            self.rig.turn(
                "edit it",
                call("edit_file", path=path, old_string="a", new_string="b"),
                text("done"),
            )
        asked.assert_not_called()

    def test_a_read_starts_its_server_and_waits_for_nothing(self):
        path = self.rig.repo / "a.py"
        path.write_text("x\n")
        with mock.patch.object(servers, "touch") as touched:
            self.rig.turn(
                "read it",
                call("read_file", path=str(path)),
                text("done"),
            )
        touched.assert_called_once_with(str(path))


if __name__ == "__main__":
    unittest.main()
