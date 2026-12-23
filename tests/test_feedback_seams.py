"""The two halves built apart, run together: telemetry writes what it sent, the
feedback report reads it, and the daily known-issues check asks the server
through the real door. Each half had stood in the other in its own tests, so a
level not passed or a file shape read differently would have stayed green on
both.
"""

from __future__ import annotations

import unittest

from tests.test_telemetry import Fresh, _Endpoint
from yvsai.core import feedback, telemetry


def _crash():
    try:
        {}["missing"]
    except KeyError as e:
        return e


class AFailureSentIsReportedAndAskedAbout(Fresh):
    level = "failures"

    def test_the_report_lists_it_and_the_check_asks_the_server(self):
        self.assertTrue(telemetry.failure("worker", _crash()))
        sent = self.wait_sent(1)
        self.assertEqual([b.get("kind") for b in sent], ["failure"])
        sig = sent[0]["signature"]
        self.assertEqual(list(telemetry.sent_failures()), [sig])

        # The next report names it, read off the file telemetry wrote.
        att = feedback._failures()
        self.assertIsNotNone(att)
        self.assertIn(sig, att)

        # The day's ask goes out at this level, through the real door.
        _Endpoint.seen.clear()
        _Endpoint.reply = {
            "issues": [
                {"signature": sig, "status": "fixed", "fixed_in": "9.9.9"}
            ]
        }
        self.assertTrue(telemetry.issues_due())
        rows = telemetry.check_issues("0.3.8")
        self.assertEqual([b.get("kind") for b in _Endpoint.seen], ["issues"])
        self.assertEqual(_Endpoint.seen[0]["signatures"], [sig])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].fixed_in, "9.9.9")
        self.assertTrue(rows[0].update)

    def test_with_nothing_sent_nothing_is_asked(self):
        # The control: with nothing sent, nothing is owed or asked.
        self.assertFalse(telemetry.issues_due())
        self.assertEqual(telemetry.check_issues("0.3.8"), [])
        self.assertEqual(_Endpoint.seen, [])


if __name__ == "__main__":
    unittest.main()
