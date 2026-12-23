"""A model's window and price where its own endpoint says nothing."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend import scout  # noqa: E402
from yvsai.backend.providers import Provider  # noqa: E402

# Shaped like OpenRouter's /api/v1/models answer, cut to what is read.
PAYLOAD = {
    "data": [
        {
            "id": "anthropic/claude-sonnet-5.5",
            "context_length": 1_000_000,
            "pricing": {"prompt": "0.000003", "completion": "0.000015"},
        },
        {
            "id": "deepseek/deepseek-chat",
            "context_length": 163_840,
            "pricing": {"prompt": "0.0000003", "completion": "0.0000012"},
        },
    ]
}


class _Home(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "model-catalogue.json"
        scout.forget()

    def tearDown(self) -> None:
        scout.forget()
        self.dir.cleanup()

    def fetch(self):
        self.calls = getattr(self, "calls", 0) + 1
        return PAYLOAD


class TheRefresh(_Home):
    def test_a_refresh_keeps_each_models_window_and_price(self) -> None:
        self.assertTrue(
            scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        )
        facts = scout.facts(path=self.path)
        got = facts["anthropic/claude-sonnet-5.5"]
        self.assertEqual(got["ctx"], 1_000_000)
        self.assertAlmostEqual(got["in"], 0.000003)
        self.assertAlmostEqual(got["out"], 0.000015)

    def test_it_keeps_facts_and_not_the_whole_answer(self) -> None:
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        kept = json.loads(self.path.read_text())
        self.assertEqual(kept["fetched_at"], 1000.0)
        self.assertNotIn("data", kept)

    def test_within_a_day_nothing_is_asked(self) -> None:
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        scout.refresh(
            fetch=self.fetch, now=1000.0 + scout.EVERY - 1, path=self.path
        )
        self.assertEqual(self.calls, 1)

    def test_after_a_day_it_is_asked_again(self) -> None:
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        scout.refresh(
            fetch=self.fetch, now=1000.0 + scout.EVERY + 1, path=self.path
        )
        self.assertEqual(self.calls, 2)

    def test_a_failed_ask_keeps_what_was_kept_and_raises_nothing(self) -> None:
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)

        def down():
            raise OSError("no network")

        self.assertFalse(
            scout.refresh(
                fetch=down, now=1000.0 + 2 * scout.EVERY, path=self.path
            )
        )
        self.assertIn("deepseek/deepseek-chat", scout.facts(path=self.path))

    def test_an_answer_with_no_models_replaces_nothing(self) -> None:
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        self.assertFalse(
            scout.refresh(
                fetch=lambda: {"data": []},
                now=1000.0 + 2 * scout.EVERY,
                path=self.path,
            )
        )
        self.assertIn("deepseek/deepseek-chat", scout.facts(path=self.path))

    def test_nothing_kept_is_no_facts(self) -> None:
        self.assertEqual(scout.facts(path=self.path), {})

    def test_a_broken_file_is_no_facts(self) -> None:
        self.path.write_text("{not json")
        self.assertEqual(scout.facts(path=self.path), {})


class TheLookup(_Home):
    """The scout is the last place looked, never the first."""

    def setUp(self) -> None:
        super().setUp()
        scout.refresh(fetch=self.fetch, now=1000.0, path=self.path)
        scout.use(self.path)

    def sub(self) -> Provider:
        # What a subscription proxy lists: bare ids and nothing else.
        return Provider(
            name="subscription",
            base_url="http://127.0.0.1:8327/v1",
            model="claude-sonnet-5-5",
            models=["claude-sonnet-5-5"],
        )

    def test_a_bare_id_finds_its_window_with_nothing_configured(self) -> None:
        p = self.sub()
        self.assertEqual(p.window(catalogue={"subscription": p}), 1_000_000)

    def test_a_configured_provider_outranks_the_scout(self) -> None:
        p = self.sub()
        other = Provider(
            name="mine",
            base_url="https://example.invalid/v1",
            info={"claude-sonnet-5.5": {"ctx": 200_000}},
        )
        self.assertEqual(
            p.window(catalogue={"subscription": p, "mine": other}), 200_000
        )

    def test_the_endpoints_own_window_outranks_everything(self) -> None:
        p = self.sub()
        p.info = {"claude-sonnet-5-5": {"ctx": 64_000}}
        self.assertEqual(p.window(catalogue={"subscription": p}), 64_000)

    def test_no_catalogue_asked_for_borrows_nothing(self) -> None:
        # A caller that passes no catalogue asks for the endpoint's own
        # answer alone; that stays true.
        self.assertEqual(self.sub().window(), 0)

    def test_an_unknown_model_is_still_unknown(self) -> None:
        p = self.sub()
        p.model = "nobody-has-this-1"
        self.assertEqual(p.window(catalogue={"subscription": p}), 0)

    def test_a_price_is_found_and_says_whose_it_is(self) -> None:
        p = self.sub()
        fact, src = p.price_fact(catalogue={"subscription": p})
        self.assertAlmostEqual(fact["in"], 0.000003)
        self.assertEqual(src, scout.NAME)

    def test_the_scout_is_not_skipped_by_a_provider_of_the_same_vendor(
        self,
    ) -> None:
        # A provider called `openrouter` with no facts of its own must
        # not hide the scout through `skip=`.
        p = Provider(
            name="openrouter",
            base_url="https://openrouter.ai/api/v1",
            model="deepseek-chat",
        )
        self.assertEqual(p.window(catalogue={"openrouter": p}), 163_840)


class TheSwitch(unittest.TestCase):
    def test_the_suite_never_asks_the_network(self) -> None:
        # tests/__init__.py sets it, as it sets YVSAI_NO_SETUP.
        self.assertFalse(scout.enabled())

    def test_switched_off_no_thread_starts(self) -> None:
        self.assertIsNone(scout.start())

    def test_a_terminal_asks_at_its_start(self) -> None:
        import inspect

        from yvsai.app import Repl

        self.assertIn("scout.start()", inspect.getsource(Repl.run))


if __name__ == "__main__":
    unittest.main()


# Shaped like models.dev's /api.json, cut to what is read: providers keyed by
# id, each with models keyed by id, prices per MILLION tokens.
MD = {
    "abacus": {
        "id": "abacus",
        "models": {
            "claude-3-7-sonnet-20250219": {
                "limit": {"context": 150_000},
                "cost": {"input": 9, "output": 30},
            }
        },
    },
    "anthropic": {
        "id": "anthropic",
        "models": {
            "claude-3-7-sonnet-20250219": {
                "limit": {"context": 200_000, "output": 64_000},
                "cost": {"input": 3, "output": 15, "cache_read": 0.3},
            },
            "claude-sonnet-5.5": {
                "limit": {"context": 7},
                "cost": {"input": 99, "output": 99},
            },
        },
    },
}


class ASecondPublicList(_Home):
    def refresh(self, now=1000.0, fetch=None, fetch_md=None):
        return scout.refresh(
            fetch=fetch or self.fetch,
            fetch_md=fetch_md or (lambda: MD),
            now=now,
            path=self.path,
        )

    def test_a_model_only_it_lists_is_found(self):
        self.refresh()
        got = scout.facts(path=self.path)["claude-3-7-sonnet-20250219"]
        self.assertEqual(got["ctx"], 200_000)
        # Per million there, per token here, the unit the arithmetic
        # uses.
        self.assertAlmostEqual(got["in"], 0.000003)
        self.assertAlmostEqual(got["out"], 0.000015)
        self.assertAlmostEqual(got["cache_in"], 0.0000003)

    def test_the_vendors_own_listing_beats_a_resellers(self):
        self.refresh()
        got = scout.facts(path=self.path)["claude-3-7-sonnet-20250219"]
        self.assertEqual(got["ctx"], 200_000)

    def test_models_dev_wins_where_both_list_a_model(self):
        self.refresh()
        facts = scout.facts(path=self.path)
        self.assertEqual(facts["claude-sonnet-5.5"]["ctx"], 7)
        self.assertNotIn("anthropic/claude-sonnet-5.5", facts)

    def test_one_source_failing_keeps_its_last_answer(self):
        self.refresh()

        def down():
            raise OSError("no network")

        self.refresh(now=1000.0 + 2 * scout.EVERY, fetch_md=down)
        facts = scout.facts(path=self.path)
        self.assertIn("claude-3-7-sonnet-20250219", facts)
        self.assertIn("deepseek/deepseek-chat", facts)

    def test_a_bare_old_id_finds_its_window(self):
        self.refresh()
        scout.use(self.path)
        p = Provider(
            name="subscription",
            base_url="http://127.0.0.1:8327/v1",
            model="claude-3-7-sonnet-20250219",
        )
        self.assertEqual(p.window(catalogue={"subscription": p}), 200_000)

    def test_switched_off_neither_list_is_asked(self):
        # The suite's switch: a refresh with no fetch of its own asks
        # nothing over the network.
        self.assertFalse(scout.enabled())
        self.assertFalse(scout.refresh(now=1000.0, path=self.path))
        self.assertEqual(scout.facts(path=self.path), {})


FULL = {
    "anthropic": {
        "id": "anthropic",
        "name": "Anthropic",
        "env": ["ANTHROPIC_API_KEY"],
        "api": "https://api.anthropic.com/v1",
        "doc": "https://docs.anthropic.com/models",
        "models": {
            "claude-opus-4-8": {
                "id": "claude-opus-4-8",
                "name": "Claude Opus 4.8",
                "description": "Top tier",
                "family": "claude-opus",
                "attachment": True,
                "reasoning": True,
                "reasoning_options": [
                    {"type": "toggle"},
                    {"type": "effort", "values": ["low", "high", "max"]},
                ],
                "tool_call": True,
                "structured_output": True,
                "temperature": False,
                "knowledge": "2026-01",
                "release_date": "2026-05-28",
                "last_updated": "2026-05-29",
                "modalities": {
                    "input": ["text", "image", "pdf"],
                    "output": ["text"],
                },
                "open_weights": False,
                "status": "beta",
                "canonical_model_id": "anthropic/claude-opus-4-8",
                "limit": {"context": 1_000_000, "output": 128_000},
                "cost": {
                    "input": 5,
                    "output": 25,
                    "cache_read": 0.5,
                    "cache_write": 6.25,
                    "context_over_200k": {"input": 10, "output": 37.5},
                },
                "experimental": {
                    "modes": {
                        "fast": {
                            "cost": {"input": 10, "output": 50},
                            "provider": {"body": {"speed": "fast"}},
                        }
                    }
                },
            }
        },
    }
}


class EverythingItSays(_Home):
    """Each model keeps every fact models.dev gives, prices per token,
    `scout.fact` the one door."""

    def setUp(self):
        super().setUp()
        scout.refresh(
            fetch=lambda: {"data": []},
            fetch_md=lambda: FULL,
            now=1000.0,
            path=self.path,
        )
        scout.use(self.path)

    def test_every_fact_is_kept(self):
        f = scout.fact("claude-opus-4-8")
        self.assertEqual(f["ctx"], 1_000_000)
        self.assertEqual(f["out_limit"], 128_000)
        self.assertAlmostEqual(f["cache_write"], 0.00000625)
        self.assertAlmostEqual(f["long_in"], 0.00001)
        self.assertAlmostEqual(f["long_out"], 0.0000375)
        self.assertEqual(f["family"], "claude-opus")
        self.assertEqual(f["released"], "2026-05-28")
        self.assertEqual(f["updated"], "2026-05-29")
        self.assertEqual(f["knowledge"], "2026-01")
        self.assertEqual(f["status"], "beta")
        self.assertEqual(f["name"], "Claude Opus 4.8")
        self.assertEqual(f["description"], "Top tier")
        self.assertEqual(f["canonical"], "anthropic/claude-opus-4-8")
        self.assertIs(f["open_weights"], False)

    def test_what_it_can_do(self):
        f = scout.fact("claude-opus-4-8")
        self.assertIs(f["vision"], True)
        self.assertIs(f["pdf"], True)
        self.assertIs(f["audio"], False)
        self.assertIs(f["tools"], True)
        self.assertIs(f["structured"], True)
        self.assertIs(f["temperature"], False)
        self.assertIs(f["reasoning"], True)
        self.assertIs(f["think_toggle"], True)
        self.assertEqual(f["efforts"], ["low", "high", "max"])

    def test_a_mode_keeps_its_own_price_and_request(self):
        fast = scout.fact("claude-opus-4-8")["modes"]["fast"]
        self.assertAlmostEqual(fast["in"], 0.00001)
        self.assertEqual(fast["body"], {"speed": "fast"})

    def test_found_however_the_id_is_spelled(self):
        self.assertEqual(
            scout.fact("anthropic/claude-opus-4.8")["ctx"], 1_000_000
        )
        self.assertEqual(scout.fact("nobody-has-this"), {})

    def test_the_providers_are_kept_too(self):
        p = scout.providers()["anthropic"]
        self.assertEqual(p["env"], ["ANTHROPIC_API_KEY"])
        self.assertEqual(p["api"], "https://api.anthropic.com/v1")
        self.assertEqual(p["name"], "Anthropic")

    def test_openrouter_fills_a_field_models_dev_leaves_out(self):
        md = {"x": {"models": {"m-1": {"limit": {"context": 9}}}}}
        orr = {
            "data": [
                {
                    "id": "x/m-1",
                    "context_length": 99,
                    "pricing": {
                        "prompt": "0.000001",
                        "completion": "0.000002",
                    },
                }
            ]
        }
        scout.refresh(
            fetch=lambda: orr,
            fetch_md=lambda: md,
            now=1000.0 + 2 * scout.EVERY,
            path=self.path,
        )
        f = scout.fact("m-1")
        self.assertEqual(f["ctx"], 9)
        self.assertAlmostEqual(f["in"], 0.000001)


class TheCanonicalId(_Home):
    """A reseller lists a model under an id of its own and names the vendor's
    id as `canonical_model_id`."""

    def refresh(self, md):
        scout.refresh(
            fetch=lambda: {"data": []},
            fetch_md=lambda: md,
            now=1000.0,
            path=self.path,
        )
        scout.use(self.path)

    def test_found_by_its_canonical_id(self):
        self.refresh(
            {
                "reseller": {
                    "models": {
                        "rs-opus-fast": {
                            "limit": {"context": 123_000},
                            "canonical_model_id": "vendor/opus-9",
                        }
                    }
                }
            }
        )
        self.assertEqual(scout.fact("opus-9")["ctx"], 123_000)
        self.assertEqual(scout.fact("vendor/opus-9")["ctx"], 123_000)

    def test_a_listed_id_outranks_a_canonical_naming_it(self):
        self.refresh(
            {
                "anthropic": {"models": {"opus-9": {"limit": {"context": 7}}}},
                "reseller": {
                    "models": {
                        "rs-opus": {
                            "limit": {"context": 99},
                            "canonical_model_id": "anthropic/opus-9",
                        }
                    }
                },
            }
        )
        self.assertEqual(scout.fact("opus-9")["ctx"], 7)
        self.assertEqual(scout.fact("rs-opus")["ctx"], 99)
