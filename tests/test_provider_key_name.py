"""A key is stored under a name something will read it back by."""

from __future__ import annotations

import unittest

from yvsai.backend.providers import Provider, Providers


class _Store(Providers):
    """A Providers with no disk and no keyring behind it."""

    def __init__(self, names):
        super().__init__()
        self.items = {
            n: Provider(name=n, base_url="https://x/v1", model="m")
            for n in names
        }


class ResolvingAName(unittest.TestCase):
    def setUp(self):
        self.p = _Store(["Entrim", "deepseek", "openrouter"])

    def test_an_exact_name_resolves_to_itself(self):
        self.assertEqual(self.p.resolve("Entrim"), "Entrim")

    def test_a_different_case_resolves_to_the_real_one(self):
        """Typing the name in lower case must reach the provider, not invent a
        second one."""
        self.assertEqual(self.p.resolve("entrim"), "Entrim")
        self.assertEqual(self.p.resolve("ENTRIM"), "Entrim")

    def test_surrounding_space_does_not_matter(self):
        self.assertEqual(self.p.resolve("  entrim "), "Entrim")

    def test_an_unknown_name_resolves_to_nothing(self):
        """None rather than the input."""
        self.assertIsNone(self.p.resolve("entrium"))

    def test_an_empty_name_resolves_to_nothing(self):
        self.assertIsNone(self.p.resolve(""))
        self.assertIsNone(self.p.resolve("   "))

    def test_exact_wins_over_case_folded(self):
        """Two providers differing only in case is a mess someone made, but an
        exact match must still mean itself."""
        p = _Store(["api", "API"])
        self.assertEqual(p.resolve("API"), "API")
        self.assertEqual(p.resolve("api"), "api")


class TheKeyGoesWhereItWillBeRead(unittest.TestCase):
    """The property, not the spelling: whatever name is typed, the secret lands
    under the name the provider looks up."""

    def setUp(self):
        self.p = _Store(["Entrim"])
        self.written: dict[str, str] = {}

    def _store(self, typed: str) -> str | None:
        canonical = self.p.resolve(typed)
        if canonical is None:
            return None
        self.written[canonical] = "sk-new"
        return canonical

    def test_a_lowercase_name_writes_the_providers_name(self):
        self.assertEqual(self._store("entrim"), "Entrim")
        self.assertEqual(list(self.written), ["Entrim"])

    def test_an_unknown_name_writes_nothing_at_all(self):
        self.assertIsNone(self._store("entrium"))
        self.assertEqual(self.written, {})

    def test_the_provider_would_read_back_what_was_written(self):
        self._store("ENTRIM")
        self.assertIn(self.p.items["Entrim"].name, self.written)


if __name__ == "__main__":
    unittest.main()
