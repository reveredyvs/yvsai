"""One command for "what can I run, and switch me to it"."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.commands.model import resolve_choice  # noqa: E402


def _P(name, model="", models=None, info=None):
    """A real Provider, not a stand-in."""
    from yvsai.backend.providers import Provider

    return Provider(
        name=name,
        base_url=f"https://{name}.example/v1",
        model=model,
        models=list(models or []),
        info=dict(info or {}),
    )


class ChoosingLocally(unittest.TestCase):
    def setUp(self):
        self.provs = {"deepseek": _P("deepseek", "v4", ["v4", "reasoner"])}

    def test_a_number_is_still_a_local_model(self):
        kind, a, b = resolve_choice("1", 3, self.provs)
        self.assertEqual((kind, a), ("local", 1))

    def test_a_number_out_of_range_is_refused(self):
        kind, a, _ = resolve_choice("9", 3, self.provs)
        self.assertEqual(kind, "error")
        self.assertIn("9", a)


class ChoosingHosted(unittest.TestCase):
    def setUp(self):
        self.provs = {
            "deepseek": _P("deepseek", "v4", ["v4", "reasoner"]),
            "openrouter": _P("openrouter", "gpt-oss", ["gpt-oss"]),
        }

    def test_provider_and_model(self):
        self.assertEqual(
            resolve_choice("deepseek:reasoner", 2, self.provs),
            ("hosted", "deepseek", "reasoner"),
        )

    def test_a_bare_provider_keeps_its_current_model(self):
        self.assertEqual(
            resolve_choice("deepseek", 2, self.provs),
            ("hosted", "deepseek", "v4"),
        )

    def test_a_model_not_in_the_saved_list_is_accepted(self):
        self.assertEqual(
            resolve_choice("deepseek:brand-new", 2, self.provs),
            ("hosted", "deepseek", "brand-new"),
        )

    def test_an_unknown_provider_names_the_ones_there_are(self):
        kind, msg, _ = resolve_choice("nope:x", 2, self.provs)
        self.assertEqual(kind, "error")
        self.assertIn("deepseek", msg)
        self.assertIn("openrouter", msg)

    def test_a_colon_with_no_model_is_the_bare_form(self):
        self.assertEqual(
            resolve_choice("deepseek:", 2, self.provs),
            ("hosted", "deepseek", "v4"),
        )

    def test_nothing_at_all_is_a_listing(self):
        self.assertEqual(resolve_choice("", 2, self.provs)[0], "list")

    def test_a_word_that_is_neither_is_refused(self):
        self.assertEqual(resolve_choice("banana", 2, self.provs)[0], "error")


class TheListingShowsBoth(unittest.TestCase):
    def test_it_names_local_and_hosted(self):
        from yvsai.commands.model import render_choices

        lines = render_choices(
            ["qwen-7b", "llama-3"],
            {"deepseek": _P("deepseek", "v4", ["v4", "reasoner"])},
            active="deepseek",
            local_current=None,
        )
        text = "\n".join(lines)
        self.assertIn("qwen-7b", text)
        self.assertIn("deepseek:reasoner", text)

    def test_the_current_one_is_marked(self):
        from yvsai.commands.model import render_choices

        text = "\n".join(
            render_choices(
                [],
                {"deepseek": _P("deepseek", "v4", ["v4", "reasoner"])},
                active="deepseek",
                local_current=None,
            )
        )
        self.assertIn("←", text)

    def test_a_provider_with_no_saved_models_still_appears(self):
        from yvsai.commands.model import render_choices

        text = "\n".join(
            render_choices(
                [], {"x": _P("x", "m")}, active=None, local_current=None
            )
        )
        self.assertIn("x", text)


if __name__ == "__main__":
    unittest.main()


class ThePaletteOffersBoth(unittest.TestCase):
    """What typing `/model` actually puts in front of you."""

    class _M:
        def __init__(self, name):
            self.name = name
            self.size_gb = 2.8
            self.profile = {}

    class _App:
        pass

    def _app(self):
        app = self._App()
        app.models = [self._M("Qwen3.5-4B"), self._M("Qwen3.6-35B")]
        app.model = app.models[0]
        return app

    def _items(self, providers):
        from unittest import mock

        from yvsai.commands import model as mod

        with mock.patch.object(mod, "_providers", return_value=providers):
            return mod._models(self._app())

    def test_local_models_are_there(self):
        vals = [i.value for i in self._items({})]
        self.assertEqual(vals, ["0", "1"])

    def test_hosted_models_are_there_too(self):
        items = self._items(
            {"deepseek": _P("deepseek", "v4", ["v4", "reasoner"])}
        )
        vals = [i.value for i in items]
        self.assertIn("deepseek:v4", vals)
        self.assertIn("deepseek:reasoner", vals)

    def test_the_value_is_what_the_command_parses(self):
        """A palette selection composes the line a user would have typed, so
        the value has to be an argument resolve_choice accepts."""
        provs = {"deepseek": _P("deepseek", "v4", ["v4"])}
        for item in self._items(provs):
            with self.subTest(value=item.value):
                kind, _a, _b = resolve_choice(item.value, 2, provs)
                self.assertIn(kind, ("local", "hosted"))

    def test_a_provider_with_no_saved_models_still_offers_itself(self):
        items = self._items({"groq": _P("groq")})
        self.assertIn("groq", [i.value for i in items])

    def test_local_stays_first(self):
        items = self._items({"deepseek": _P("deepseek", "v4", ["v4"])})
        self.assertEqual([i.value for i in items][:2], ["0", "1"])


class TheHintCarriesWindowAndPrice(unittest.TestCase):
    def _hint(self, model, info):
        from yvsai.commands.model import model_hint

        return model_hint(_P("openrouter", model, [model], info), model)

    def test_it_names_the_window(self):
        self.assertIn("1M", self._hint("big", {"big": {"ctx": 1000000}}))

    def test_it_names_the_price(self):
        h = self._hint("m", {"m": {"in": 0.000003, "out": 0.000015}})
        self.assertIn("$3/$15", h)

    def test_it_names_both_when_both_are_known(self):
        h = self._hint(
            "m", {"m": {"ctx": 200000, "in": 0.0000005, "out": 0.0000015}}
        )
        self.assertIn("200k", h)
        self.assertIn("$0.50/$1.5", h)

    def test_an_endpoint_that_says_nothing_gets_no_fake_zeros(self):
        """DeepSeek returns bare ids."""
        h = self._hint("deepseek-v4-pro", {})
        self.assertNotIn("0k", h)
        self.assertNotIn("$0", h)
        self.assertEqual(h, "hosted")
