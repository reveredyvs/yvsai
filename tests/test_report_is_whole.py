"""A child's last message is its whole report, and a workflow's agent has
nobody to ask.
"""

from __future__ import annotations

import unittest

from yvsai.core import child
from yvsai.core import workflow_agents as wa


class ThePushbackAsksForTheWholeAnswer(unittest.TestCase):
    def test_it_says_the_last_message_is_the_report(self):
        text = child._pushback(["2 todo items are not done"]).lower()
        self.assertIn("last message", text)
        self.assertIn("whole report", text)
        self.assertNotIn("don't repeat work already recorded", text)


class AWorkflowAgentHasNobodyToAsk(unittest.TestCase):
    def test_its_context_says_so(self):
        text = wa.CONTEXT.lower()
        self.assertIn("nobody", text)
        self.assertIn("blocked", text)

    def test_its_report_shape_says_the_last_message_is_read(self):
        self.assertIn("last message", wa.REPORT.lower())


if __name__ == "__main__":
    unittest.main()
