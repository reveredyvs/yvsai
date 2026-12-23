from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

VERDICT = (
    "Two problems.\n"
    "- The retry loop backs off on ANY exception, so a 400 retries "
    "three times before failing.\n"
    "- The jitter is applied after the cap, so max_delay is not a cap.\n"
)


class TheRowCarriesTheVerdict(unittest.TestCase):
    def view(self, result, mode="critic"):
        from yvsai.tools.advisor import AdvisorTool

        return AdvisorTool().view({"mode": mode}, result)

    def test_it_counts_the_concerns(self):
        self.assertIn("2 concerns", self.view(VERDICT)["summary"])

    def test_it_names_the_mode_once(self):
        from yvsai.tools.advisor import AdvisorTool

        self.assertEqual(AdvisorTool().row({"mode": "critic"}), "critique")
        self.assertEqual(AdvisorTool().row({"mode": "advise"}), "advice")
        self.assertNotIn("critic", self.view(VERDICT)["summary"])

    def test_what_it_said_is_kept_as_advice(self):
        self.assertTrue(self.view(VERDICT)["keep_body"])
        self.assertEqual(self.view(VERDICT)["kept_verb"], "Advice")

    def test_one_concern_is_singular(self):
        self.assertIn(
            "1 concern ", self.view("- just the one\n")["summary"] + " "
        )

    def test_prose_with_no_list_still_says_something(self):
        # The control. A verdict that is a paragraph rather than a list
        # must not report "0 concerns", which reads as approval.
        s = self.view("This looks right to me, ship it.")["summary"]
        self.assertNotIn("0 concern", s)
        self.assertIn("words", s)

    def test_an_error_says_so(self):
        self.assertIn("unavailable", self.view("error: no session")["summary"])

    def test_the_verdict_is_kept_behind_the_row(self):
        # Folded, not discarded. A row that says "2 concerns" and opens
        # onto nothing is worse than one that says "done".
        v = self.view(VERDICT)
        self.assertTrue(v["keep_body"])
        self.assertTrue(any("retry loop" in x for x in v["items"]))

    def test_it_asks_for_the_checkers_mark(self):
        self.assertEqual(self.view(VERDICT)["mark"], "⟐")


class TheBandHonoursIt(unittest.TestCase):
    def test_a_tool_can_name_its_own_mark(self):
        from yvsai.ui import fog

        b = fog.Batch(verb="Advisor", arg="critic: retry logic")
        b.add(ok=True, summary="critic · 2 concerns", mark="⟐")
        self.assertEqual(b.rows()[0].mark, "⟐")

    def test_a_failure_still_overrides_it(self):
        # The mark is a tool's opinion of itself; a failure is a fact.
        from yvsai.ui import fog

        b = fog.Batch(verb="Advisor", arg="x")
        b.add(ok=False, summary="unavailable", mark="⟐")
        self.assertEqual(b.rows()[0].mark, "✗")

    def test_a_tool_that_names_nothing_is_unchanged(self):
        # The control. Every other tool still derives its mark from the
        # outcome, which is all of them.
        from yvsai.ui import fog

        b = fog.Batch(verb="Read", arg="a.py")
        b.add(ok=True, summary="40 lines")
        self.assertEqual(b.rows()[0].mark, "⧫")


if __name__ == "__main__":
    unittest.main()
