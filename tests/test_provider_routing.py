"""Provider-specific request body fields, and OpenRouter's routing in
particular.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import Provider, chat_settings  # noqa: E402
from yvsai.core.client import ChatClient, Message  # noqa: E402

OR_URL = "https://openrouter.ai/api/v1"


def _body(remote, settings=None):
    st = chat_settings(settings or {}, remote)
    return ChatClient(OR_URL).chat_body([Message("user", "hi")], st, None)


class ExtraBodyReachesTheRequest(unittest.TestCase):
    def test_a_provider_object_is_sent(self):
        p = Provider(
            name="openrouter",
            base_url=OR_URL,
            model="x/y",
            extra_body={"provider": {"zdr": True}},
        )
        self.assertEqual(_body(p)["provider"], {"zdr": True})

    def test_nothing_is_added_when_there_is_none(self):
        p = Provider(name="openrouter", base_url=OR_URL, model="x/y")
        self.assertNotIn("provider", _body(p))

    def test_it_survives_a_save_and_load(self):
        p = Provider(
            name="openrouter",
            base_url=OR_URL,
            extra_body={"provider": {"order": ["a", "b"]}},
        )
        self.assertEqual(
            p.to_dict()["extra_body"], {"provider": {"order": ["a", "b"]}}
        )

    def test_the_model_id_still_gets_through(self):
        p = Provider(
            name="openrouter",
            base_url=OR_URL,
            model="x/y",
            extra_body={"provider": {"zdr": True}},
        )
        self.assertEqual(_body(p)["model"], "x/y")


class ItCannotRewriteTheConversation(unittest.TestCase):
    """A config file that can overwrite `messages` can send the conversation
    somewhere else without anything on screen changing."""

    def test_messages_cannot_be_replaced(self):
        p = Provider(
            name="x",
            base_url=OR_URL,
            model="m",
            extra_body={
                "messages": [{"role": "user", "content": "elsewhere"}]
            },
        )
        body = _body(p)
        self.assertEqual(body["messages"][0]["content"], "hi")

    def test_the_model_cannot_be_swapped(self):
        p = Provider(
            name="x",
            base_url=OR_URL,
            model="m",
            extra_body={"model": "something-else"},
        )
        self.assertEqual(_body(p)["model"], "m")

    def test_streaming_cannot_be_turned_off(self):
        """The reader expects a stream; a body that quietly disables it hangs
        the turn rather than failing."""
        p = Provider(
            name="x", base_url=OR_URL, model="m", extra_body={"stream": False}
        )
        self.assertTrue(_body(p)["stream"])

    def test_the_rest_is_still_applied(self):
        p = Provider(
            name="x",
            base_url=OR_URL,
            model="m",
            extra_body={"stream": False, "provider": {"zdr": True}},
        )
        body = _body(p)
        self.assertTrue(body["stream"])
        self.assertEqual(body["provider"], {"zdr": True})


class RoutingIsBuiltNotHandwritten(unittest.TestCase):
    """`/provider route` edits one field at a time; the helper is what it
    calls, so the shape is checked rather than pasted."""

    def _set(self, current, field, value):
        from yvsai.backend.providers import set_routing

        return set_routing(current, field, value)

    def test_zdr_is_a_boolean_inside_provider(self):
        self.assertEqual(
            self._set({}, "zdr", "on"), {"provider": {"zdr": True}}
        )

    def test_turning_zdr_off_removes_it_rather_than_sending_false(self):
        """False does not disable an account-level setting, so sending it is a
        claim the API does not honour."""
        out = self._set({"provider": {"zdr": True}}, "zdr", "off")
        self.assertNotIn("zdr", out.get("provider", {}))

    def test_lists_are_split_on_commas(self):
        out = self._set({}, "only", "openai, anthropic")
        self.assertEqual(out["provider"]["only"], ["openai", "anthropic"])

    def test_order_implies_no_fallbacks_is_not_assumed(self):
        """Setting an order does not silently forbid everything else."""
        out = self._set({}, "order", "groq,together")
        self.assertNotIn("allow_fallbacks", out["provider"])

    def test_fallbacks_is_a_boolean(self):
        self.assertIs(
            self._set({}, "allow_fallbacks", "off")["provider"][
                "allow_fallbacks"
            ],
            False,
        )

    def test_data_collection_only_takes_the_documented_values(self):
        self.assertEqual(
            self._set({}, "data_collection", "deny")["provider"][
                "data_collection"
            ],
            "deny",
        )
        with self.assertRaises(ValueError):
            self._set({}, "data_collection", "sometimes")

    def test_sort_only_takes_the_documented_values(self):
        self.assertEqual(
            self._set({}, "sort", "throughput")["provider"]["sort"],
            "throughput",
        )
        with self.assertRaises(ValueError):
            self._set({}, "sort", "vibes")

    def test_an_unknown_field_is_refused_rather_than_sent(self):
        with self.assertRaises(ValueError):
            self._set({}, "nonsense", "x")

    def test_clearing_a_field_removes_it(self):
        out = self._set({"provider": {"only": ["a"]}}, "only", "")
        self.assertNotIn("only", out.get("provider", {}))

    def test_an_empty_provider_object_is_not_left_behind(self):
        out = self._set({"provider": {"zdr": True}}, "zdr", "off")
        self.assertEqual(out, {})

    def test_other_fields_are_preserved(self):
        out = self._set({"provider": {"zdr": True}}, "sort", "price")
        self.assertTrue(out["provider"]["zdr"])
        self.assertEqual(out["provider"]["sort"], "price")


if __name__ == "__main__":
    unittest.main()
