"""What each model costs and how much it holds, kept per model."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import (  # noqa: E402
    fmt_price,
    fmt_window,
    model_facts,
)

# Shapes taken from the real responses, trimmed.
OPENROUTER = [
    {
        "id": "anthropic/claude-sonnet-4.5",
        "context_length": 1000000,
        "top_provider": {"context_length": 1000000},
        "pricing": {"prompt": "0.000003", "completion": "0.000015"},
    },
    {
        "id": "tencent/hy-mt2-1.8b",
        "context_length": 8192,
        "pricing": {"prompt": "0.000000044", "completion": "0.000000044"},
    },
    {
        "id": "cohere/north-mini-code:free",
        "context_length": 32768,
        "pricing": {"prompt": "0", "completion": "0"},
    },
]
DEEPSEEK = [
    {"id": "deepseek-v4-flash", "object": "model", "owned_by": "deepseek"},
    {"id": "deepseek-v4-pro", "object": "model", "owned_by": "deepseek"},
]


class AWindowBelongsToAModel(unittest.TestCase):
    def test_each_model_keeps_its_own(self):
        f = model_facts(OPENROUTER)
        self.assertEqual(f["anthropic/claude-sonnet-4.5"]["ctx"], 1000000)
        self.assertEqual(f["tencent/hy-mt2-1.8b"]["ctx"], 8192)

    def test_the_biggest_is_not_given_to_the_smallest(self):
        """The bug, stated as a test."""
        f = model_facts(OPENROUTER)
        self.assertNotEqual(f["tencent/hy-mt2-1.8b"]["ctx"], 1000000)

    def test_an_endpoint_that_says_nothing_gets_nothing(self):
        f = model_facts(DEEPSEEK)
        self.assertIn("deepseek-v4-pro", f)
        self.assertEqual(f["deepseek-v4-pro"].get("ctx", 0), 0)

    def test_nothing_is_invented_from_an_empty_list(self):
        self.assertEqual(model_facts([]), {})

    def test_junk_entries_are_skipped_not_fatal(self):
        f = model_facts([None, "nonsense", {}, {"id": "ok"}])
        self.assertEqual(list(f), ["ok"])


class PriceRidesAlong(unittest.TestCase):
    def test_it_is_read_per_token_and_kept(self):
        f = model_facts(OPENROUTER)["anthropic/claude-sonnet-4.5"]
        self.assertAlmostEqual(f["in"], 0.000003)
        self.assertAlmostEqual(f["out"], 0.000015)

    def test_free_is_recorded_as_free_not_as_missing(self):
        """A model priced at 0 and a model with no price are different answers,
        and only one of them is worth showing as 'free'."""
        f = model_facts(OPENROUTER)["cohere/north-mini-code:free"]
        self.assertEqual(f["in"], 0.0)
        self.assertEqual(f["out"], 0.0)
        self.assertIn("in", f)

    def test_an_endpoint_with_no_pricing_has_none(self):
        f = model_facts(DEEPSEEK)["deepseek-v4-pro"]
        self.assertNotIn("in", f)


class WhatItLooksLikeOnScreen(unittest.TestCase):
    def test_a_window_is_readable(self):
        self.assertEqual(fmt_window(8192), "8k")  # 1024-based
        self.assertEqual(fmt_window(131072), "128k")
        self.assertEqual(fmt_window(200000), "200k")  # 1000-based
        self.assertEqual(fmt_window(1000000), "1M")
        self.assertEqual(fmt_window(32768), "32k")

    def test_an_unknown_window_says_so(self):
        self.assertEqual(fmt_window(0), "")

    def test_price_is_per_million_because_per_token_is_unreadable(self):
        # 0.000003/token is $3 per million, and nobody reads the first
        # form.
        self.assertEqual(
            fmt_price({"in": 0.000003, "out": 0.000015}), "$3/$15"
        )

    def test_fractions_survive(self):
        # Trailing zeros stripped: this is a one-line palette hint
        # beside a model name, not an invoice.
        self.assertEqual(
            fmt_price({"in": 0.00000044, "out": 0.0000011}), "$0.44/$1.1"
        )

    def test_free_says_free(self):
        self.assertEqual(fmt_price({"in": 0.0, "out": 0.0}), "free")

    def test_no_price_is_blank_not_zero(self):
        self.assertEqual(fmt_price({}), "")
        self.assertEqual(fmt_price({"ctx": 8192}), "")


if __name__ == "__main__":
    unittest.main()
