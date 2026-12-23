"""House style for everything this program says to the model."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())


def injections() -> dict[str, str]:
    """Every program-authored string that reaches the model mid-conversation."""
    from yvsai.core.harness import interject_note, shell_note
    from yvsai.core.overflow import spill_note
    from yvsai.store.skills import loaded_note
    from yvsai.tools.permissions import DENIAL_MESSAGE, REPEAT_MESSAGE

    return {
        "denial": DENIAL_MESSAGE,
        "repeat": REPEAT_MESSAGE.format(n=3),
        "skill_loaded": loaded_note(),
        "shell_quiet": shell_note("ls", "", "out", wake=False).splitlines()[0],
        "shell_wake": shell_note("ls", "", "out", wake=True).splitlines()[0],
        "interject": interject_note("").splitlines()[0],
        "spill": spill_note("/home/x/.yvsai/logs/results/bash-1.txt", 47320)
        .strip()
        .splitlines()[0],
    }


class EveryAsideIsMarkedAsOurs(unittest.TestCase):
    """The claim is unchanged: every aside says it is this program speaking."""

    def test_contained_or_blocked(self):
        from yvsai.core import provenance

        for name, text in injections().items():
            with self.subTest(injection=name):
                self.assertTrue(
                    provenance.is_harness_text(text)
                    or text.startswith("BLOCKED"),
                    f"{name}: {text[:60]}",
                )


class EveryAsideIsShort(unittest.TestCase):
    LIMIT = 300

    def test_none_runs_long(self):
        for name, text in injections().items():
            with self.subTest(injection=name):
                self.assertLess(len(text), self.LIMIT, f"{name}: {len(text)}")

    def test_none_explains_the_design(self):
        """Rationale is for the comment above it, read once by a user, not for
        the prompt, read every turn by a model that cannot act on it."""
        for name, text in injections().items():
            with self.subTest(injection=name):
                low = text.lower()
                for tell in (
                    "because",
                    "the reason",
                    "this program is",
                    "which is why",
                    "in this program",
                ):
                    self.assertNotIn(tell, low, f"{name}")


class ADenialIsNotADeadEnd(unittest.TestCase):
    """ "then stop" left the model stuck holding a task it could not finish."""

    def _denial(self):
        from yvsai.tools.permissions import DENIAL_MESSAGE

        return DENIAL_MESSAGE

    def test_it_says_the_refusal_was_deliberate(self):
        self.assertIn("reason", self._denial().lower())

    def test_it_asks_how_to_proceed(self):
        low = self._denial().lower()
        self.assertIn("ask", low)

    def test_it_does_not_merely_say_stop(self):
        self.assertNotIn("then stop", self._denial().lower())

    def test_it_still_forbids_routing_around_the_gate(self):
        """Asking is allowed."""
        low = self._denial().lower()
        self.assertIn("same outcome", low)
        self.assertIn("do not retry", low)

    def test_harness_says_the_same_thing(self):
        """The rule and the message must not drift apart."""
        from yvsai.core.params import HARNESS

        i = HARNESS.lower().index("a denial")
        self.assertIn("ask", HARNESS.lower()[i : i + 260])


class OneRuleStatedOnce(unittest.TestCase):
    def test_the_do_not_repeat_rule_lives_in_harness(self):
        from yvsai.core.params import HARNESS

        self.assertIn("repeat", HARNESS.lower())

    def test_the_asides_do_not_restate_it(self):
        for name, text in injections().items():
            if name in ("denial", "repeat"):
                continue  # these are the rule itself
            with self.subTest(injection=name):
                low = text.lower()
                for restated in (
                    "do not draft it again",
                    "do not queue it again",
                    "do not repeat this note back",
                ):
                    self.assertNotIn(restated, low)


class HarnessCoversWhatItClaims(unittest.TestCase):
    def test_it_does_not_promise_only_tool_results(self):
        from yvsai.core.params import HARNESS

        self.assertNotIn("added to a tool result", HARNESS)


if __name__ == "__main__":
    unittest.main()
