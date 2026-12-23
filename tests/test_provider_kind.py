"""What a provider costs you, and where an unknown window can be found."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import Provider, borrow_window  # noqa: E402


def _p(name, url, model="", models=(), info=None, kind=""):
    return Provider(
        name=name,
        base_url=url,
        model=model,
        models=list(models),
        info=dict(info or {}),
        kind=kind,
    )


class WhichKindOfEndpointIsThis(unittest.TestCase):
    def test_a_loopback_proxy_with_no_key_is_a_subscription(self):
        p = _p("cliproxy", "http://127.0.0.1:8317/v1")
        self.assertEqual(p.tier(), "subscription")

    def test_a_hosted_endpoint_is_an_api(self):
        p = _p("openrouter", "https://openrouter.ai/api/v1")
        self.assertEqual(p.tier(), "api")

    def test_localhost_by_name_counts_too(self):
        self.assertEqual(
            _p("x", "http://localhost:8317/v1").tier(), "subscription"
        )

    def test_an_explicit_kind_wins_over_the_guess(self):
        """A self-hosted server on localhost is neither, and no rule will ever
        get that right on its own."""
        p = _p("vllm", "http://127.0.0.1:8000/v1", kind="api")
        self.assertEqual(p.tier(), "api")

    def test_and_the_other_way_round(self):
        p = _p("somewhere", "https://example.com/v1", kind="subscription")
        self.assertEqual(p.tier(), "subscription")

    def test_a_nonsense_kind_falls_back_to_the_guess(self):
        p = _p("cliproxy", "http://127.0.0.1:8317/v1", kind="banana")
        self.assertEqual(p.tier(), "subscription")

    def test_it_survives_a_save_and_load(self):
        p = _p("cliproxy", "http://127.0.0.1:8317/v1", kind="subscription")
        self.assertEqual(p.to_dict()["kind"], "subscription")


class AnUnknownWindowIsLookedUpNotGuessed(unittest.TestCase):
    def setUp(self):
        self.catalogue = {
            "openrouter": _p(
                "openrouter",
                "https://openrouter.ai/api/v1",
                models=[
                    "anthropic/claude-opus-5",
                    "anthropic/claude-opus-5:batch",
                    "openai/gpt-5.2",
                ],
                info={
                    "anthropic/claude-opus-5": {"ctx": 1000000},
                    "anthropic/claude-opus-5:batch": {"ctx": 1000000},
                    "openai/gpt-5.2": {"ctx": 400000},
                },
            ),
            "bare": _p("bare", "http://127.0.0.1:8317/v1", models=["x"]),
        }

    def test_a_bare_id_finds_its_namespaced_twin(self):
        self.assertEqual(
            borrow_window("claude-opus-5", self.catalogue), 1000000
        )

    def test_an_exact_id_matches_too(self):
        self.assertEqual(
            borrow_window("openai/gpt-5.2", self.catalogue), 400000
        )

    def test_a_variant_suffix_is_not_the_same_model(self):
        """`claude-opus-5` must not match `…-opus-5:batch`."""
        self.assertEqual(
            borrow_window("claude-opus-5:batch", self.catalogue), 1000000
        )

    def test_nothing_matching_is_unknown_not_a_guess(self):
        self.assertEqual(borrow_window("some-new-model", self.catalogue), 0)

    def test_an_empty_catalogue_is_unknown(self):
        self.assertEqual(borrow_window("claude-opus-5", {}), 0)

    def test_it_never_raises_on_junk(self):
        self.assertEqual(borrow_window("", self.catalogue), 0)
        self.assertEqual(borrow_window(None, self.catalogue), 0)


class TheProviderUsesTheBorrowedWindow(unittest.TestCase):
    def test_window_falls_back_to_the_catalogue(self):
        cat = {
            "openrouter": _p(
                "openrouter",
                "https://openrouter.ai/api/v1",
                models=["anthropic/claude-opus-5"],
                info={"anthropic/claude-opus-5": {"ctx": 1000000}},
            )
        }
        proxy = _p("cliproxy", "http://127.0.0.1:8317/v1", "claude-opus-5")
        self.assertEqual(proxy.window("claude-opus-5"), 0)
        self.assertEqual(proxy.window("claude-opus-5", catalogue=cat), 1000000)

    def test_its_own_answer_still_wins(self):
        """Borrowed is a fallback."""
        cat = {
            "openrouter": _p(
                "openrouter",
                "https://openrouter.ai/api/v1",
                models=["anthropic/claude-opus-5"],
                info={"anthropic/claude-opus-5": {"ctx": 1000000}},
            )
        }
        proxy = _p(
            "cliproxy",
            "http://127.0.0.1:8317/v1",
            "claude-opus-5",
            info={"claude-opus-5": {"ctx": 200000}},
        )
        self.assertEqual(proxy.window("claude-opus-5", catalogue=cat), 200000)


if __name__ == "__main__":
    unittest.main()


class TheSameModelSpeltTwoWays(unittest.TestCase):
    def setUp(self):
        self.cat = {
            "openrouter": _p(
                "openrouter",
                "https://openrouter.ai/api/v1",
                models=[
                    "anthropic/claude-opus-4.8",
                    "anthropic/claude-opus-4.8:batch",
                    "anthropic/claude-haiku-4.5",
                ],
                info={
                    "anthropic/claude-opus-4.8": {"ctx": 1000000},
                    "anthropic/claude-opus-4.8:batch": {"ctx": 500000},
                    "anthropic/claude-haiku-4.5": {"ctx": 200000},
                },
            )
        }

    def test_hyphens_and_dots_are_the_same_model(self):
        self.assertEqual(borrow_window("claude-opus-4-8", self.cat), 1000000)

    def test_the_other_direction_too(self):
        self.assertEqual(borrow_window("claude-opus-4.8", self.cat), 1000000)

    def test_a_dated_id_finds_its_undated_twin(self):
        """The proxy pins releases: claude-haiku-4-5-20251001."""
        self.assertEqual(
            borrow_window("claude-haiku-4-5-20251001", self.cat), 200000
        )

    def test_a_batch_variant_is_still_a_different_product(self):
        """Punctuation is not identity, but a suffix that names a product is."""
        self.assertEqual(
            borrow_window("claude-opus-4-8:batch", self.cat), 500000
        )

    def test_an_unrelated_model_still_finds_nothing(self):
        self.assertEqual(borrow_window("some-other-model", self.cat), 0)

    def test_a_different_version_is_not_a_match(self):
        """4.8 and 4.7 are different models, and collapsing punctuation must
        not collapse the number."""
        self.assertEqual(borrow_window("claude-opus-4-7", self.cat), 0)
