"""The five voice settings: off by default, and every one on a tab."""

from __future__ import annotations

import unittest

from yvsai.commands.config import set_tab
from yvsai.core.params import ALL
from yvsai.core.voice import engines


class TheDefaults(unittest.TestCase):
    def test_voice_is_off(self):
        self.assertIs(ALL["voice"].default, False)
        self.assertIs(ALL["voice"].type, bool)

    def test_parakeet_is_the_engine(self):
        p = ALL["voice_engine"]
        self.assertEqual(p.default, "parakeet")
        self.assertEqual(tuple(p.choices), tuple(engines.ENGINES))

    def test_the_language_is_one_moonshine_has(self):
        p = ALL["voice_language"]
        self.assertEqual(p.default, "en")
        self.assertEqual(set(p.choices), set(engines.MOONSHINE.languages))
        with self.assertRaises(ValueError):
            p.coerce("fr")

    def test_release_puts_it_in_the_composer(self):
        p = ALL["voice_send"]
        self.assertEqual(p.default, "edit")
        self.assertEqual(tuple(p.choices), ("edit", "send"))

    def test_the_microphone_is_the_systems(self):
        self.assertEqual(ALL["voice_mic"].default, "")


class EveryOneHasATab(unittest.TestCase):
    def test_on_behaviour(self):
        for name in (
            "voice",
            "voice_engine",
            "voice_language",
            "voice_send",
            "voice_mic",
        ):
            with self.subTest(name=name):
                self.assertEqual(set_tab(ALL[name]), "behaviour")

    def test_each_says_what_it_is_in_words(self):
        self.assertEqual(ALL["voice"].label, "Voice input")
        self.assertEqual(ALL["voice_mic"].label, "Microphone")


if __name__ == "__main__":
    unittest.main()
