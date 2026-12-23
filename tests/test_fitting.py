"""Whether a conversation fits where you are, and where else it would."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.fitting import (  # noqa: E402
    candidates,
    fits,
    overflow_limit,
    usable,
)


def _p(name, model="", models=(), info=None):
    from yvsai.backend.providers import Provider

    return Provider(
        name=name,
        base_url=f"https://{name}.example/v1",
        model=model,
        models=list(models),
        info=dict(info or {}),
    )


PROVS = {
    # No windows at all: bare ids, like DeepSeek's real response.
    "deepseek": _p("deepseek", "deepseek-v4-pro", ["deepseek-v4-pro"]),
    "openrouter": _p(
        "openrouter",
        "",
        ["small/8k", "mid/128k", "big/1m"],
        {
            "small/8k": {"ctx": 8192},
            "mid/128k": {"ctx": 131072},
            "big/1m": {"ctx": 1000000},
        },
    ),
}


class FitLeavesRoomToWorkIn(unittest.TestCase):
    def test_a_window_is_not_all_usable(self):
        # COMPACTION_RESERVE holds back 15%: a prefix sized to fill the
        # context leaves compaction nowhere to put a summary.
        self.assertLess(usable(100000), 100000)

    def test_filling_it_to_the_brim_is_not_a_fit(self):
        self.assertFalse(fits(199000, 200000))

    def test_a_real_fit_is_a_fit(self):
        self.assertTrue(fits(50000, 200000))

    def test_an_unknown_window_decides_nothing(self):
        self.assertIsNone(fits(50000, 0))


class WhereElseWouldItGo(unittest.TestCase):
    def test_only_models_that_hold_it(self):
        got = {c.model for c in candidates(190000, PROVS) if c.window}
        self.assertIn("big/1m", got)
        self.assertNotIn("small/8k", got)
        self.assertNotIn("mid/128k", got)

    def test_an_unknown_window_is_offered_as_a_maybe(self):
        """DeepSeek can never be proved to fit."""
        maybes = [c for c in candidates(190000, PROVS) if not c.window]
        self.assertIn("deepseek-v4-pro", [c.model for c in maybes])

    def test_a_maybe_says_so(self):
        c = next(x for x in candidates(190000, PROVS) if not x.window)
        self.assertFalse(c.certain)

    def test_certain_ones_come_first(self):
        got = candidates(190000, PROVS)
        certs = [i for i, c in enumerate(got) if c.certain]
        maybes = [i for i, c in enumerate(got) if not c.certain]
        if certs and maybes:
            self.assertLess(max(certs), min(maybes))

    def test_the_biggest_certain_one_is_first(self):
        got = [c for c in candidates(10000, PROVS) if c.certain]
        self.assertEqual(got[0].model, "big/1m")

    def test_it_is_addressable_as_the_command_takes_it(self):
        for c in candidates(190000, PROVS):
            self.assertIn(":", c.ref)
            self.assertTrue(c.ref.startswith(c.provider + ":"))

    def test_nothing_configured_is_an_empty_list_not_a_crash(self):
        self.assertEqual(candidates(190000, {}), [])


class TheProviderSOwnRefusalIsReadable(unittest.TestCase):
    """The one number that cannot be wrong."""

    def test_llama_cpp(self):
        self.assertEqual(
            overflow_limit(
                "request (189599 tokens) exceeds the available context "
                "size (32768 tokens), try increasing it"
            ),
            32768,
        )

    def test_openai(self):
        self.assertEqual(
            overflow_limit(
                "This model's maximum context length is 128000 tokens, "
                "however you requested 190000 tokens."
            ),
            128000,
        )

    def test_anthropic(self):
        self.assertEqual(
            overflow_limit(
                "prompt is too long: 190000 tokens > 200000 maximum"
            ),
            200000,
        )

    def test_an_unrelated_error_is_not_one_of_these(self):
        self.assertIsNone(overflow_limit("HTTP Error 401: Unauthorized"))
        self.assertIsNone(overflow_limit("connection reset by peer"))
        self.assertIsNone(overflow_limit(""))

    def test_a_rate_limit_mentioning_tokens_is_not_an_overflow(self):
        self.assertIsNone(
            overflow_limit("rate limit reached: 40000 tokens per minute")
        )


if __name__ == "__main__":
    unittest.main()


class TheQuestionOffersMovingBeforeCutting(unittest.TestCase):
    def _q(self, saved=""):
        from yvsai.core.fitting import overflow_question

        return overflow_question(
            190000, 32768, candidates(190000, PROVS), saved
        )

    def test_moving_is_listed_before_compacting(self):
        """The order options are listed in is a recommendation whether or not
        it is meant as one, and only one of these loses your turns."""
        _h, opts, _a = self._q()
        labels = [o.label for o in opts]
        moves = [i for i, x in enumerate(labels) if x.startswith("Switch")]
        cut = labels.index("Compact this conversation")
        self.assertTrue(moves)
        self.assertLess(max(moves), cut)

    def test_the_saved_model_comes_first_of_all(self):
        _h, opts, _a = self._q(saved="deepseek:deepseek-v4-pro")
        self.assertIn("deepseek-v4-pro", opts[0].label)

    def test_it_says_how_big_the_conversation_is_and_what_holds_it(self):
        head, _o, _a = self._q()
        self.assertIn("190,000", head)
        self.assertIn("32,768", head)

    def test_every_label_maps_to_an_action(self):
        _h, opts, actions = self._q(saved="deepseek:deepseek-v4-pro")
        for o in opts:
            self.assertIn(o.label, actions)

    def test_a_switch_maps_to_something_model_can_parse(self):
        _h, _o, actions = self._q()
        for label, act in actions.items():
            if label.startswith("Switch"):
                self.assertIn(":", act)

    def test_it_never_offers_more_than_the_modal_holds(self):
        from yvsai.core.ask import MAX_OPTIONS

        _h, opts, _a = self._q(saved="deepseek:deepseek-v4-pro")
        self.assertLessEqual(len(opts), MAX_OPTIONS)

    def test_compacting_says_it_cannot_be_undone(self):
        _h, opts, _a = self._q()
        cut = next(o for o in opts if o.label.startswith("Compact"))
        self.assertIn("cannot be undone", cut.description)
