"""What actually goes on the wire to a hosted endpoint."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import Provider, chat_settings  # noqa: E402
from yvsai.core.client import ChatClient, Message, Stats  # noqa: E402


class TheHostedCacheHitIsMeasured(unittest.TestCase):
    """Hosted providers report the cached prefix under
    usage.prompt_tokens_details.cached_tokens, not llama-server's
    timings.cache_n."""

    def _absorb(self, chunk):
        st = Stats()
        ChatClient._absorb_usage(chunk, st)
        return st

    def test_openai_style_cached_tokens_are_read(self):
        st = self._absorb(
            {
                "usage": {
                    "prompt_tokens": 5000,
                    "prompt_tokens_details": {"cached_tokens": 4800},
                }
            }
        )
        self.assertEqual(st.cached_tokens, 4800)

    def test_prompt_tokens_still_read(self):
        st = self._absorb({"usage": {"prompt_tokens": 5000}})
        self.assertEqual(st.prompt_tokens, 5000)

    def test_llama_server_cache_n_still_read(self):
        st = self._absorb({"timings": {"cache_n": 3000}})
        self.assertEqual(st.cached_tokens, 3000)

    def test_a_hit_miss_pair_is_read(self):
        """The shape that reports the hit and the miss separately."""
        st = self._absorb(
            {
                "usage": {
                    "prompt_tokens": 5000,
                    "prompt_cache_hit_tokens": 4736,
                    "prompt_cache_miss_tokens": 264,
                }
            }
        )
        self.assertEqual(st.cached_tokens, 4736)

    def test_a_read_write_pair_is_read_and_the_write_is_not_a_hit(self):
        """Reads are what the cache served."""
        st = self._absorb(
            {
                "usage": {
                    "prompt_tokens": 5000,
                    "cache_read_input_tokens": 4000,
                    "cache_creation_input_tokens": 900,
                }
            }
        )
        self.assertEqual(st.cached_tokens, 4000)

    def test_a_write_alone_is_not_reported_as_a_hit(self):
        st = self._absorb(
            {
                "usage": {
                    "prompt_tokens": 5000,
                    "cache_creation_input_tokens": 4000,
                }
            }
        )
        self.assertEqual(st.cached_tokens, 0)

    def test_an_endpoint_that_says_nothing_reads_as_zero(self):
        """Silence is not a miss and must not be invented as one."""
        st = Stats()
        st.cached_tokens = 4800
        ChatClient._absorb_usage({"usage": {"prompt_tokens": 5000}}, st)
        self.assertEqual(st.cached_tokens, 4800)

    def test_the_stats_line_surfaces_the_hit_rate(self):
        st = self._absorb(
            {
                "usage": {
                    "prompt_tokens": 5000,
                    "prompt_tokens_details": {"cached_tokens": 4800},
                }
            }
        )
        self.assertIn("cache 96%", st.summary())


class TheModelIdReachesTheBody(unittest.TestCase):
    def _body(self, settings):
        c = ChatClient("https://api.deepseek.com/v1")
        return c.chat_body([Message("user", "hi")], settings, None)

    def test_a_hosted_model_is_named_in_the_request(self):
        body = self._body({"_model_id": "deepseek-v4-flash"})
        self.assertEqual(body["model"], "deepseek-v4-flash")

    def test_no_model_id_means_no_field(self):
        """Llama-server ignores it; sending an empty string is worse than
        sending nothing."""
        self.assertNotIn("model", self._body({}))
        self.assertNotIn("model", self._body({"_model_id": ""}))

    def test_the_messages_survive(self):
        body = self._body({"_model_id": "m"})
        self.assertEqual(body["messages"][0]["content"], "hi")

    def test_it_still_streams_with_usage(self):
        body = self._body({})
        self.assertTrue(body["stream"])
        self.assertTrue(body["stream_options"]["include_usage"])


class SettingsCarryTheActiveProvidersModel(unittest.TestCase):
    """The missing half: something has to put _model_id there."""

    def test_a_remote_with_a_pinned_model_supplies_it(self):
        p = Provider(name="deepseek", base_url="x", model="deepseek-v4-pro")
        self.assertEqual(
            chat_settings({"temperature": 0.7}, p)["_model_id"],
            "deepseek-v4-pro",
        )

    def test_the_original_settings_are_not_mutated(self):
        base = {"temperature": 0.7}
        p = Provider(name="d", base_url="x", model="m")
        chat_settings(base, p)
        self.assertNotIn("_model_id", base)

    def test_running_locally_adds_nothing(self):
        self.assertEqual(chat_settings({"a": 1}, None), {"a": 1})

    def test_a_provider_with_no_model_pinned_adds_nothing(self):
        p = Provider(name="d", base_url="x", model="")
        self.assertNotIn("_model_id", chat_settings({}, p))


if __name__ == "__main__":
    unittest.main()
