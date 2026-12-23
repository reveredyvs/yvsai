"""Models remembered per provider, and the model knowing they exist."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Home(unittest.TestCase):
    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.backend import providers as prov

        importlib.reload(prov)
        self.prov = prov


class AProviderRemembersItsModels(_Home):
    def test_a_fresh_provider_has_none(self):
        p = self.prov.Provider(name="x", base_url="http://h/v1")
        self.assertEqual(p.models, [])

    def test_they_survive_a_save_and_load(self):
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1", model="v4")
        p.models = ["v4", "reasoner"]
        ps.save()
        again = self.prov.Providers()
        again.load()
        self.assertEqual(again.items["deepseek"].models, ["v4", "reasoner"])

    def test_a_file_without_them_still_loads(self):
        from yvsai import paths
        from yvsai.store import config_io

        config_io.save(
            paths.providers_file(),
            {
                "old": {"base_url": "http://h/v1", "model": "m"},
                "_active": "old",
            },
        )
        ps = self.prov.Providers()
        ps.load()
        self.assertEqual(ps.items["old"].models, [])

    def test_no_key_ever_reaches_the_file(self):
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1")
        p.models = ["a", "b"]
        d = p.to_dict()
        self.assertIn("models", d)
        self.assertNotIn("api_key", d)
        self.assertNotIn("key", d)


class TheListChoosesItDoesNotJudge(_Home):
    def test_a_model_outside_the_list_is_still_settable(self):
        # Providers ship models faster than anyone refetches.
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1")
        p.models = ["old-one"]
        p.model = "brand-new-model"
        ps.save()
        again = self.prov.Providers()
        again.load()
        self.assertEqual(again.items["deepseek"].model, "brand-new-model")


class RememberingWhatWasFetched(_Home):
    def test_a_fetch_result_is_stored(self):
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1")
        ps.remember_models(p, ["b", "a", "c"])
        self.assertEqual(p.models, ["a", "b", "c"])

    def test_it_persists(self):
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1")
        ps.remember_models(p, ["a"])
        again = self.prov.Providers()
        again.load()
        self.assertEqual(again.items["deepseek"].models, ["a"])

    def test_an_empty_fetch_does_not_erase_what_is_known(self):
        # A network blip must not look like "this provider has no
        # models".
        ps = self.prov.Providers()
        p = ps.add("deepseek", base_url="http://h/v1")
        ps.remember_models(p, ["a", "b"])
        ps.remember_models(p, [])
        self.assertEqual(p.models, ["a", "b"])

    def test_it_is_bounded(self):
        ps = self.prov.Providers()
        p = ps.add("openrouter", base_url="http://h/v1")
        ps.remember_models(p, [f"m{i}" for i in range(1000)])
        self.assertLessEqual(len(p.models), self.prov.MAX_REMEMBERED)


class TheModelIsToldWhatItCanRun(_Home):
    def _providers(self):
        ps = self.prov.Providers()
        a = ps.add("deepseek", base_url="http://h/v1", model="v4-flash")
        a.models = ["v4-flash", "reasoner"]
        b = ps.add("openrouter", base_url="http://o/v1", model="gpt-oss")
        b.models = ["gpt-oss"]
        ps.active = "deepseek"
        return ps

    def _inventory(self, used=None):
        return self._providers().inventory(used=used)

    def test_it_names_every_provider(self):
        text = self._inventory()
        self.assertIn("deepseek", text)
        self.assertIn("openrouter", text)

    def test_it_marks_the_active_one(self):
        self.assertIn("active", self._inventory().lower())

    def test_it_names_each_providers_current_model(self):
        text = self._inventory()
        self.assertIn("v4-flash", text)  # deepseek's current
        self.assertIn("gpt-oss", text)  # openrouter's current

    def test_it_does_not_dump_the_full_catalog(self):
        # `reasoner` is in deepseek's catalog but is neither current
        # nor used
        self.assertNotIn("reasoner", self._inventory())

    def test_it_lists_the_models_you_have_used(self):
        text = self._inventory(
            used=["deepseek:reasoner", "openrouter:gpt-oss"]
        )
        self.assertIn("used", text.lower())
        self.assertIn("deepseek:reasoner", text)

    def test_using_marks_only_the_active_provider(self):
        text = self._inventory()
        self.assertIn("deepseek (active) — using v4-flash", text)
        self.assertIn("openrouter — gpt-oss", text)  # not "using"

    def test_it_says_how_to_use_them(self):
        # The form the spawn tool takes.
        self.assertIn("provider:model", self._inventory())

    def test_no_providers_is_a_sentence_not_a_blank(self):
        ps = self.prov.Providers()
        self.assertTrue(ps.inventory().strip())

    def test_it_stays_small_enough_for_a_prompt_block(self):
        ps = self.prov.Providers()
        for i in range(6):
            p = ps.add(f"p{i}", base_url="http://h/v1")
            p.models = [f"model-{i}-{j}" for j in range(80)]
        self.assertLess(len(ps.inventory()), 2000)


if __name__ == "__main__":
    unittest.main()
