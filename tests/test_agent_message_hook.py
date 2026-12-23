"""`subagent_message` can ask, at the keyboard."""

from __future__ import annotations

import unittest

from tests import replhooks
from yvsai.core import agents, parent
from yvsai.core.session import Session
from yvsai.tools import permissions
from yvsai.tools.registry import registry


def setUpModule():  # noqa: N802
    replhooks.pristine()


class _Team(unittest.TestCase):
    def setUp(self):
        r = registry
        tools, parked = dict(r.tools), dict(r.parked)

        def put_back():
            r.tools.clear()
            r.tools.update(tools)
            r.parked.clear()
            r.parked.update(parked)

        self.addCleanup(put_back)
        self.addCleanup(agents.set_self, agents.me())
        agents.set_self(None)
        self.asked: list[tuple[str, str]] = []
        self.answer = "deny"
        self.s = Session()
        self.s.approval_prompt = self.prompt

    def prompt(self, command, description, **kw):
        self.asked.append((command, description))
        return self.answer

    def message(self):
        return registry.tools["subagent_message"]


class TheTerminalCanBeAsked(_Team):
    def test_start_team_hands_the_tool_its_hook(self):
        parent.start_team(self.s)
        self.assertIsNotNone(self.message().approval_hook)

    def test_a_user_kind_message_puts_the_card(self):
        parent.start_team(self.s)
        kid = agents.create(goal="k", parent=agents.me().id, depth=1)
        out = self.message().run(to=kid.id, text="carry on", kind="user")
        self.assertEqual(len(self.asked), 1)
        self.assertIn(kid.id, self.asked[0][0])
        self.assertEqual(out, permissions.DENIAL_MESSAGE)
        self.assertNotIn("no interactive session", out)

    def test_the_probe_promises_the_prompt_the_tool_puts(self):
        parent.start_team(self.s)
        kid = agents.create(goal="k", parent=agents.me().id, depth=1)
        self.assertEqual(
            self.message().permit_probe(
                {"to": kid.id, "text": "carry on", "kind": "user"}
            ),
            ("", True),
        )

    def test_the_control_an_agents_own_message_asks_nobody(self):
        parent.start_team(self.s)
        kid = agents.create(goal="k", parent=agents.me().id, depth=1)
        self.message().run(to=kid.id, text="carry on")
        self.assertEqual(self.asked, [])

    def test_a_session_that_cannot_gate_still_gets_its_team(self):
        """`start_team` is called on a bare object in the tree's own tests, and
        boot must not be lost to a hook."""
        parent.start_team(object())
        self.assertIn("subagent_message", registry.tools)
        self.assertIsNone(self.message().approval_hook)


if __name__ == "__main__":
    unittest.main()
