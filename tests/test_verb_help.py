"""A mistyped verb is answered with the one you meant, and what it does."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands as C  # noqa: E402

C.load()


class TheNearMissIsNamed(unittest.TestCase):
    def test_a_typo_finds_the_verb(self):
        cmd = C.get("provider")
        self.assertEqual(C.suggest_verb(cmd, "refrsh"), "refresh")

    def test_a_prefix_wins_over_a_close_match(self):
        # `suggest` for command names ranks prefix first for this
        # reason
        cmd = C.get("provider")
        self.assertEqual(C.suggest_verb(cmd, "mod"), "model")

    def test_an_alias_is_found_too(self):
        # `ls` is an alias of `list`.
        cmd = C.get("provider")
        self.assertEqual(C.suggest_verb(cmd, "ls"), "list")

    def test_nonsense_gets_no_suggestion(self):
        self.assertIsNone(C.suggest_verb(C.get("provider"), "zzzzzz"))

    def test_a_command_with_no_verbs_suggests_nothing(self):
        self.assertIsNone(C.suggest_verb(C.get("new"), "anything"))


class TheRefusalExplains(unittest.TestCase):
    """What the line actually says, built where it is said."""

    def line(self, name: str, typed: str) -> str:
        return C.unknown_verb(C.get(name), typed)

    def test_it_names_what_was_typed(self):
        self.assertIn("refrsh", self.line("provider", "refrsh"))

    def test_it_leads_with_the_near_miss(self):
        got = self.line("provider", "refrsh")
        self.assertIn("refresh", got)
        self.assertLess(got.index("refresh"), got.index("·"), got)

    def test_it_says_what_that_verb_does(self):
        # The whole point. A name you half-remembered is confirmed by
        # what it does, not by seeing it spelled correctly.
        got = self.line("provider", "refrsh")
        self.assertIn(C.get("provider").verbs["refresh"], got)

    def test_it_still_lists_the_rest(self):
        # The near miss is a guess. The list is the answer when the
        # guess is wrong, so it does not get dropped for being long.
        got = self.line("provider", "refrsh")
        for v in ("list", "add", "price"):
            self.assertIn(v, got)

    def test_with_no_near_miss_it_is_just_the_list(self):
        got = self.line("provider", "zzzzzz")
        self.assertNotIn("did you mean", got)
        self.assertIn("list", got)


class EveryDescriptionSaysSomething(unittest.TestCase):
    """A hint that names nothing new is a row that answers nothing."""

    def test_every_command_has_a_summary(self):
        for c in C.all_commands():
            with self.subTest(cmd=c.name):
                self.assertTrue(c.summary.strip(), "no summary at all")

    def test_every_verb_has_a_hint(self):
        for c in C.all_commands():
            for v, h in c.verbs.items():
                with self.subTest(cmd=c.name, verb=v):
                    self.assertTrue(h.strip(), "a verb with no hint")

    def test_no_hint_is_a_bare_fragment(self):
        thin = [
            f"/{c.name} {v}: {h!r}"
            for c in C.all_commands()
            for v, h in c.verbs.items()
            if len(h.strip()) < 12
        ]
        self.assertEqual(
            thin, [], "hints too short to identify what the verb does"
        )

    def test_the_ones_that_said_nothing(self):
        for name, verb in (
            ("provider", "kind"),
            ("provider", "context"),
            ("provider", "models"),
            ("soul", "show"),
            ("mcp", "start"),
        ):
            with self.subTest(cmd=name, verb=verb):
                h = C.get(name).verbs[verb]
                self.assertGreaterEqual(len(h), 20, h)


if __name__ == "__main__":
    unittest.main()
