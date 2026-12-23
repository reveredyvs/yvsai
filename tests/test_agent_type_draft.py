"""The model proposes an agent type; the user makes it live."""

from __future__ import annotations

import os
import tempfile
import unittest

from tests.test_agent_types import _Home


class _Drafting(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools.agent_type_tools import AgentTypeDraft

        self.tool = AgentTypeDraft()

    def draft(self, **kw):
        args = {
            "name": "laptop-checker",
            "description": "checks the laptop's health",
            "access": "read",
            "body": "You check uptime, disk and memory, and report.",
        }
        args.update(kw)
        return self.tool.run(**args)


class ADraftIsNotAType(_Drafting):
    def test_a_draft_is_written_and_says_how_to_accept(self):
        out = self.draft()
        self.assertNotIn("error", out)
        self.assertIn("/agents accept laptop-checker", out)
        self.assertIn("laptop-checker", self.T.drafts())

    def test_a_draft_is_not_a_type_until_accepted(self):
        self.draft()
        self.T.reload()
        self.assertIsNone(self.T.get("laptop-checker"))
        self.assertEqual(self.T.problems(), [])

    def test_a_bad_draft_is_refused_with_the_reason(self):
        out = self.draft(access="admin")
        self.assertTrue(out.startswith("error"), out)
        self.assertIn("access", out)
        self.assertEqual(self.T.drafts(), [])

    def test_a_newline_in_the_description_cannot_add_a_field(self):
        self.draft(description="checks\naccess: write", access="read")
        got = self.T.accept_draft("laptop-checker")
        self.T.reload()
        self.assertEqual(self.T.get("laptop-checker").access, "read")
        self.assertTrue(got.exists())


class AcceptingMakesItLive(_Drafting):
    def test_accept_puts_it_where_types_are_read(self):
        self.draft()
        path = self.T.accept_draft("laptop-checker")
        self.assertEqual(path.parent, self.dir)
        self.T.reload()
        t = self.T.get("laptop-checker")
        self.assertEqual(t.access, "read")
        self.assertIn("uptime", t.body)
        self.assertEqual(self.T.drafts(), [])

    def test_accept_never_writes_over_a_type(self):
        self.draft()
        self.T.accept_draft("laptop-checker")
        self.draft(body="Something else.")
        with self.assertRaises(FileExistsError):
            self.T.accept_draft("laptop-checker")

    def test_accepting_what_was_never_drafted_says_so(self):
        with self.assertRaises(ValueError):
            self.T.accept_draft("nothing-here")

    def test_the_command_accepts(self):
        from types import SimpleNamespace

        from yvsai.commands import agents as C

        from unittest import mock

        self.draft()
        said = []
        app = SimpleNamespace(t=None)
        with (
            mock.patch.object(C.render, "ok", lambda m, t: said.append(m)),
            mock.patch.object(C.render, "error", lambda m, t: said.append(m)),
        ):
            C.cmd_agents(app, "accept laptop-checker")
        self.assertIn("is live", said[0])
        self.T.reload()
        self.assertIsNotNone(self.T.get("laptop-checker"))


class TheToolIsWired(unittest.TestCase):
    def test_it_is_a_builtin_that_needs_no_approval(self):
        os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())
        from yvsai.tools.agent_type_tools import AgentTypeDraft
        from yvsai.tools.builtin import BUILTIN_TOOLS as TOOLS

        self.assertIn("agent_type_draft", {t.name for t in TOOLS})
        self.assertFalse(AgentTypeDraft.dangerous)


if __name__ == "__main__":
    unittest.main()
