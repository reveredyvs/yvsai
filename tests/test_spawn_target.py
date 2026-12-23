from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.tools.agent import spawn_target  # noqa: E402


def _p(name, model="", models=()):
    from yvsai.backend.providers import Provider

    return Provider(
        name=name,
        base_url=f"https://{name}.example/v1",
        model=model,
        models=list(models),
    )


PROVS = {
    "deepseek": _p("deepseek", "deepseek-v4-pro", ["deepseek-v4-pro"]),
    "openrouter": _p(
        "openrouter", "", ["openai/gpt-5.2", "anthropic/claude-opus-5"]
    ),
}
ACTIVE = PROVS["deepseek"]


class SayingNothingRunsWhatTheParentRuns(unittest.TestCase):
    def test_it_inherits(self):
        prov, model, ask = spawn_target("", ACTIVE, PROVS)
        self.assertEqual((prov, model), ("deepseek", "deepseek-v4-pro"))
        self.assertEqual(ask, "")

    def test_a_local_parent_inherits_nothing_and_that_is_fine(self):
        prov, model, ask = spawn_target("", None, PROVS)
        self.assertEqual((prov, model), ("", ""))
        self.assertEqual(ask, "")


class NamingBothIsUnambiguous(unittest.TestCase):
    def test_it_is_taken_as_given(self):
        prov, model, ask = spawn_target(
            "openrouter:openai/gpt-5.2", ACTIVE, PROVS
        )
        self.assertEqual((prov, model), ("openrouter", "openai/gpt-5.2"))
        self.assertEqual(ask, "")

    def test_a_model_the_list_has_not_seen_is_still_allowed(self):
        """The saved list is what was last fetched, not what exists."""
        _p_, model, ask = spawn_target(
            "openrouter:brand/new-tomorrow", ACTIVE, PROVS
        )
        self.assertEqual(model, "brand/new-tomorrow")
        self.assertEqual(ask, "")

    def test_a_bare_provider_uses_its_own_pinned_model(self):
        prov, model, ask = spawn_target("deepseek:", ACTIVE, PROVS)
        self.assertEqual((prov, model), ("deepseek", "deepseek-v4-pro"))
        self.assertEqual(ask, "")


class AProviderThatDoesNotExistIsAskedAbout(unittest.TestCase):
    def test_it_does_not_launch(self):
        _prov, _model, ask = spawn_target("foo:bar", ACTIVE, PROVS)
        self.assertTrue(ask)

    def test_the_question_names_what_there_is(self):
        _prov, _model, ask = spawn_target("foo:bar", ACTIVE, PROVS)
        self.assertIn("deepseek", ask)
        self.assertIn("openrouter", ask)

    def test_it_does_not_quietly_fall_back_to_the_parent(self):
        prov, _model, ask = spawn_target("foo:bar", ACTIVE, PROVS)
        self.assertTrue(ask, "silently launching on the parent is the bug")
        self.assertNotEqual((prov, ask), ("deepseek", ""))


class ABareModelIsAskedAboutWhenItBelongsElsewhere(unittest.TestCase):
    def test_one_the_parent_lists_just_works(self):
        prov, model, ask = spawn_target("deepseek-v4-pro", ACTIVE, PROVS)
        self.assertEqual(
            (prov, model, ask), ("deepseek", "deepseek-v4-pro", "")
        )

    def test_one_that_belongs_to_another_provider_is_confirmed_first(self):
        _prov, _model, ask = spawn_target("openai/gpt-5.2", ACTIVE, PROVS)
        self.assertTrue(ask)
        self.assertIn("openrouter", ask)

    def test_the_question_spells_the_form_of_the_answer(self):
        _prov, _model, ask = spawn_target("openai/gpt-5.2", ACTIVE, PROVS)
        self.assertIn("openrouter:openai/gpt-5.2", ask)

    def test_an_unknown_name_stays_on_the_parent(self):
        """Nobody lists it, so there is nothing to disambiguate."""
        prov, model, ask = spawn_target("something-new", ACTIVE, PROVS)
        self.assertEqual((prov, model, ask), ("deepseek", "something-new", ""))

    def test_several_providers_offering_it_names_them_all(self):
        provs = dict(PROVS)
        provs["groq"] = _p("groq", "", ["openai/gpt-5.2"])
        _prov, _model, ask = spawn_target("openai/gpt-5.2", ACTIVE, provs)
        self.assertIn("openrouter", ask)
        self.assertIn("groq", ask)


class WhitespaceIsNotAnInstruction(unittest.TestCase):
    def test_blanks_inherit(self):
        for raw in ("", "   ", "\n"):
            with self.subTest(raw=raw):
                prov, model, ask = spawn_target(raw, ACTIVE, PROVS)
                self.assertEqual(ask, "")
                self.assertEqual(prov, "deepseek")

    def test_spacing_around_the_colon_survives(self):
        prov, model, ask = spawn_target(
            " openrouter : openai/gpt-5.2 ", ACTIVE, PROVS
        )
        self.assertEqual(
            (prov, model, ask), ("openrouter", "openai/gpt-5.2", "")
        )


class _Refetch:
    def __init__(self, adds=(), answers=True):
        self.asked = []
        self.adds = list(adds)
        self.answers = answers

    def __call__(self, p):
        self.asked.append(p.name)
        if self.answers:
            p.models = sorted(set(p.models) | set(self.adds))
        return self.answers


def _fresh():
    return {n: _p(n, p.model, list(p.models)) for n, p in PROVS.items()}


class AModelTheEndpointDoesNotListIsRefused(unittest.TestCase):
    """The list was "never a whitelist" because lists lag; asking the endpoint
    again answers the lag, so the spawn asks once and refuses a model still
    absent."""

    def test_it_is_asked_for_again_once_and_then_refused(self):
        provs = _fresh()
        ask_again = _Refetch()
        prov, model, ask = spawn_target(
            "something-new", provs["deepseek"], provs, ask_again
        )
        self.assertEqual(ask_again.asked, ["deepseek"])
        self.assertTrue(ask.startswith("error:"), ask)
        self.assertIn("something-new", ask)
        self.assertIn("deepseek-v4-pro", ask)

    def test_one_the_endpoint_names_when_asked_again_launches(self):
        provs = _fresh()
        ask_again = _Refetch(adds=["something-new"])
        got = spawn_target(
            "something-new", provs["deepseek"], provs, ask_again
        )
        self.assertEqual(got, ("deepseek", "something-new", ""))
        self.assertEqual(ask_again.asked, ["deepseek"])

    def test_an_endpoint_that_lists_nothing_launches_as_before(self):
        provs = _fresh()
        provs["deepseek"].models = []
        ask_again = _Refetch()
        got = spawn_target(
            "something-new", provs["deepseek"], provs, ask_again
        )
        self.assertEqual(got, ("deepseek", "something-new", ""))
        self.assertEqual(ask_again.asked, [])

    def test_a_listed_model_and_an_inherited_one_ask_nothing(self):
        provs = _fresh()
        ask_again = _Refetch()
        for raw in ("deepseek-v4-pro", "", "deepseek:"):
            with self.subTest(raw=raw):
                _prov, _model, ask = spawn_target(
                    raw, provs["deepseek"], provs, ask_again
                )
                self.assertEqual(ask, "")
        self.assertEqual(ask_again.asked, [])

    def test_provider_model_is_held_to_that_provider_s_list(self):
        provs = _fresh()
        ask_again = _Refetch()
        _prov, _model, ask = spawn_target(
            "openrouter:brand/new-tomorrow",
            provs["deepseek"],
            provs,
            ask_again,
        )
        self.assertEqual(ask_again.asked, ["openrouter"])
        self.assertTrue(ask.startswith("error:"), ask)
        # Another provider's ids in the form a spawn takes them.
        self.assertIn("openrouter:openai/gpt-5.2", ask)

    def test_an_endpoint_that_did_not_answer_is_said_to_have_not(self):
        provs = _fresh()
        _prov, _model, ask = spawn_target(
            "something-new",
            provs["deepseek"],
            provs,
            _Refetch(answers=False),
        )
        self.assertTrue(ask.startswith("error:"), ask)
        self.assertIn("did not answer", ask)

    def test_the_refusal_leaves_the_way_out_open(self):
        provs = _fresh()
        _prov, _model, ask = spawn_target(
            "something-new", provs["deepseek"], provs, _Refetch()
        )
        self.assertIn("leave model empty", ask)


if __name__ == "__main__":
    unittest.main()
