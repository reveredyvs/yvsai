"""What actually goes on the wire, and to which kind of endpoint."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def body(**settings):
    from yvsai.core.client import ChatClient, Message

    return ChatClient("http://x/v1").chat_body(
        [Message("user", "hi")], {"think": "high", **settings}
    )


def hosted(**settings):
    return body(_hosted=True, _model_id="m", **settings)


class AHostedRequestCarriesOnlyTheAgreedShape(unittest.TestCase):
    def test_no_llama_cpp_sampler_is_volunteered(self):
        b = hosted()
        for k in (
            "top_k",
            "min_p",
            "typical_p",
            "mirostat",
            "mirostat_tau",
            "repeat_penalty",
            "repeat_last_n",
            "dry_multiplier",
            "dry_base",
            "xtc_probability",
            "dynatemp_range",
            "top_n_sigma",
        ):
            with self.subTest(field=k):
                self.assertNotIn(k, b)

    def test_every_field_left_is_one_the_spec_names(self):
        from yvsai.core.params import OPENAI_FIELDS

        allowed = OPENAI_FIELDS | {
            "messages",
            "model",
            "stream",
            "stream_options",
            "tools",
            "tool_choice",
        }
        extra = set(hosted()) - allowed
        self.assertEqual(extra, set(), f"not in the OpenAI shape: {extra}")

    def test_the_standard_ones_still_go(self):
        # The control. Stripping everything would pass the tests above
        # and send a request with no sampling at all.
        b = hosted()
        for k in ("temperature", "top_p", "presence_penalty"):
            with self.subTest(field=k):
                self.assertIn(k, b)

    def test_the_template_control_is_not_sent(self):
        """chat_template_kwargs is how llama.cpp and vLLM reach a chat
        template's own switches."""
        self.assertNotIn("chat_template_kwargs", hosted())

    def test_thinking_still_travels_by_its_standard_name(self):
        self.assertEqual(hosted()["reasoning_effort"], "high")

    def test_the_non_standard_budget_is_not_sent(self):
        self.assertNotIn("reasoning_budget", hosted())


class ADeliberateSettingIsStillHonoured(unittest.TestCase):
    """The rule is not "hosted means OpenAI only"."""

    def test_a_changed_sampler_goes_out(self):
        self.assertEqual(hosted(top_k=40)["top_k"], 40)

    def test_an_unchanged_one_does_not(self):
        from yvsai.core.params import ALL

        self.assertNotIn("top_k", hosted(top_k=ALL["top_k"].default))


class ALocalRequestIsUnchanged(unittest.TestCase):
    """Llama-server understands all of it, and this fix must not quietly take
    away the sampling that a local model is tuned with."""

    def test_the_samplers_are_all_there(self):
        b = body()
        for k in (
            "top_k",
            "min_p",
            "mirostat",
            "repeat_penalty",
            "xtc_probability",
        ):
            with self.subTest(field=k):
                self.assertIn(k, b)

    def test_the_template_control_is_there(self):
        self.assertIn("chat_template_kwargs", body())

    def test_it_carries_the_thinking_state(self):
        self.assertTrue(body()["chat_template_kwargs"]["enable_thinking"])
        self.assertFalse(
            body(think="off")["chat_template_kwargs"]["enable_thinking"]
        )

    def test_the_budget_is_there(self):
        # Under the key llama-server actually reads.
        self.assertIn("reasoning_budget_tokens", body())
        self.assertNotIn("reasoning_budget", body())


class TheFieldListIsNotAGuess(unittest.TestCase):
    def test_every_declared_sampler_is_classified(self):
        """A parameter added later lands on one side or the other by default."""
        from yvsai.core.params import ALL, OPENAI_FIELDS, SAMPLING

        wire = [
            p
            for p in ALL.values()
            if p.kind == SAMPLING and not p.json_key.startswith("_")
        ]
        self.assertTrue(wire)
        # Both groups are non-empty, or the split means nothing.
        self.assertTrue([p for p in wire if p.json_key in OPENAI_FIELDS])
        self.assertTrue([p for p in wire if p.json_key not in OPENAI_FIELDS])


class MinusOneSendsNoCapToAHostToo(unittest.TestCase):
    def test_minus_one_omits_max_tokens_on_a_host(self):
        for level in ("off", "high", "xhigh", "max"):
            with self.subTest(level=level):
                self.assertNotIn(
                    "max_tokens", hosted(think=level, max_tokens=-1)
                )

    def test_the_derived_cap_and_its_constants_are_gone(self):
        from yvsai.core import client

        self.assertFalse(hasattr(client, "hosted_cap"))
        self.assertFalse(hasattr(client, "HOSTED_FLOOR"))
        self.assertFalse(hasattr(client, "HOSTED_CEILING"))

    def test_a_number_you_set_is_still_sent(self):
        self.assertEqual(hosted(max_tokens=4096)["max_tokens"], 4096)

    def test_it_is_still_streamed_which_is_required_above_21333(self):
        self.assertTrue(hosted()["stream"])

    def test_a_deliberate_cap_is_still_exactly_what_was_asked_for(self):
        # The floor is what -1 means, never a minimum imposed on a
        # number somebody typed.
        self.assertEqual(hosted(max_tokens=512)["max_tokens"], 512)


class OffHasToBeSaidOutLoud(unittest.TestCase):
    """Omitting reasoning_effort does not mean off."""

    def test_off_still_reaches_a_hosted_model(self):
        self.assertIn("reasoning_effort", hosted(think="off"))

    def test_and_it_says_none_the_universal_off(self):
        self.assertEqual(hosted(think="off")["reasoning_effort"], "none")
        self.assertEqual(hosted(think="none")["reasoning_effort"], "none")

    def test_a_local_server_still_gets_the_template_switch(self):
        # Unchanged: llama.cpp templates honour thinking through
        # nothing else, and that is the field that reaches them.
        self.assertFalse(
            body(think="off")["chat_template_kwargs"]["enable_thinking"]
        )

    def test_off_is_not_the_same_as_minimal_on_the_local_path(self):
        # The two levels differ where it matters so folding them
        # together on the wire does not merge them here.
        self.assertTrue(
            body(think="minimal")["chat_template_kwargs"]["enable_thinking"]
        )


if __name__ == "__main__":
    unittest.main()
