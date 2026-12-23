"""The done gate's pieces: the reasons a child is not finished, and how a
self-review verdict is read.
"""

from __future__ import annotations

import unittest

from yvsai.core import child
from yvsai.core.todo import Todo


class _Repl:
    def __init__(self):
        self.todo = Todo()


class _Spec:
    goal = "find out why the parser is slow"


class WhatKeepsAChildFromFinishing(unittest.TestCase):
    def test_no_plan_is_no_obstacle(self):
        # A pure-research child that never wrote a todo passes the todo
        # condition vacuously
        self.assertEqual(child._gate_reasons(_Repl(), _Spec()), [])

    def test_a_finished_plan_passes(self):
        r = _Repl()
        r.todo.write(
            [
                {"text": "read it", "state": "done"},
                {"text": "report", "state": "done"},
            ]
        )
        self.assertEqual(child._gate_reasons(r, _Spec()), [])

    def test_an_unfinished_plan_is_a_reason(self):
        r = _Repl()
        r.todo.write(
            [
                {"text": "read it", "state": "done"},
                {"text": "report", "state": "doing"},
            ]
        )
        reasons = child._gate_reasons(r, _Spec())
        self.assertEqual(len(reasons), 1)
        self.assertIn("report", reasons[0])


class ReadingASelfReviewVerdict(unittest.TestCase):
    def test_done_passes(self):
        verdict, detail = child._parse_review("DONE")
        self.assertEqual(verdict, "done")
        self.assertEqual(detail, "")

    def test_done_with_a_tail_still_passes(self):
        verdict, _ = child._parse_review("done — the cache is the cause")
        self.assertEqual(verdict, "done")

    def test_more_carries_what_is_missing(self):
        verdict, detail = child._parse_review("MORE: no benchmark yet")
        self.assertEqual(verdict, "more")
        self.assertIn("benchmark", detail)

    def test_more_with_no_detail_is_still_more(self):
        verdict, detail = child._parse_review("MORE")
        self.assertEqual(verdict, "more")
        self.assertTrue(detail)  # 'unspecified', never empty

    def test_blocked_is_its_own_verdict_and_carries_the_need(self):
        # BLOCKED is separate from MORE: MORE is work the child can
        # still do (and is bounded)
        verdict, detail = child._parse_review(
            "BLOCKED: I need the staging DB password"
        )
        self.assertEqual(verdict, "blocked")
        self.assertIn("password", detail)

    def test_a_ramble_is_more_not_done(self):
        verdict, detail = child._parse_review("I think it looks pretty good?")
        self.assertEqual(verdict, "more")
        self.assertTrue(detail)

    def test_empty_is_a_failed_review(self):
        verdict, _ = child._parse_review("")
        self.assertEqual(verdict, "more")


if __name__ == "__main__":
    unittest.main()
