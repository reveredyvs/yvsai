"""A failed command no rule matches is offered the rule it resembles."""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import shellkb  # noqa: E402
from yvsai.store.vectors import VecHit  # noqa: E402


class RuleTexts(unittest.TestCase):
    def test_every_rule_has_a_text_made_of_its_own_words(self):
        texts = shellkb.rule_texts()
        self.assertIn("crlf", texts)
        self.assertIn("CRLF", texts["crlf"])
        self.assertIn("sed -i", texts["crlf"])
        self.assertEqual(len(texts), len(shellkb.RULES))

    def test_the_hint_line_is_the_rules_first_sentence(self):
        self.assertTrue(
            shellkb.hint_line("crlf").startswith("The script has CRLF")
        )


class Resembles(unittest.TestCase):
    def test_above_the_floor_it_names_the_rule_as_a_resemblance(self):
        got = shellkb.resembles(
            [VecHit("crlf", 0.62), VecHit("exec-format", 0.3)]
        )
        self.assertTrue(
            got.startswith("this resembles: crlf — The script has CRLF")
        )
        self.assertNotIn("Fix:", got.split("\n")[0][:20])

    def test_below_the_floor_nothing(self):
        self.assertIsNone(shellkb.resembles([VecHit("crlf", 0.3)]))
        self.assertIsNone(shellkb.resembles([]))

    def test_a_matching_rule_wins_outright(self):
        from yvsai.core import recovery

        err = "bash: ./run.sh: invalid option -- '\\r'\nerror: exit 2"
        # The regex rule fires; the resemblance is not even asked.
        asked = []

        def resemble(text):
            asked.append(text)
            return "this resembles: crlf — X"

        out = recovery.enrich("./run.sh", err, 2, resemble=resemble)
        self.assertIn("hint:", out)
        self.assertEqual(asked, [])

    def test_with_no_rule_the_resemblance_rides_the_error(self):
        from yvsai.core import recovery

        err = "wibble: the frobnicator refused\nerror: exit 7"
        out = recovery.enrich(
            "wibble", err, 7, resemble=lambda e: "this resembles: crlf — X"
        )
        self.assertTrue(out.endswith("this resembles: crlf — X"))
        self.assertEqual(recovery.enrich("wibble", err, 7), err)

    def test_the_turn_loop_hands_enrich_a_resembler(self):
        import inspect

        from yvsai.core.session import Session

        from yvsai.tools import builtin

        self.assertIn("resemble=", inspect.getsource(builtin.Command))
        self.assertIn(
            "Command.resemble = ", inspect.getsource(Session.__init__)
        )
        body = inspect.getsource(Session._shell_resemblance)
        self.assertIn('want("shellrules"', body)


if __name__ == "__main__":
    unittest.main()
