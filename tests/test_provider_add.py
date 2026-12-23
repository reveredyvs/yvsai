"""A URL where the name goes."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Fresh(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        from yvsai.backend import providers as P

        self.P = P
        P.providers.items.clear()
        self.addCleanup(P.providers.items.clear)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home


class AUrlWhereTheNameGoes(_Fresh):
    def err(self, name: str) -> str:
        with self.assertRaises(ValueError) as cm:
            self.P.providers.add(name)
        return str(cm.exception)

    def test_it_says_the_first_word_is_the_name(self):
        self.assertIn("NAME", self.err("https://api.abliteration.ai/v1/"))

    def test_it_gives_the_command_to_type(self):
        # The remedy, not the symptom
        self.assertIn(
            "/provider add abliteration https://api.abliteration.ai/v1",
            self.err("https://api.abliteration.ai/v1/"),
        )

    def test_it_does_not_list_presets_at_someone_holding_a_url(self):
        self.assertNotIn(
            "deepseek", self.err("https://api.abliteration.ai/v1/")
        )

    def test_a_real_unknown_name_still_gets_the_list(self):
        # The control. The preset list is the right answer to a NAME
        # nobody recognises, and that path must stay.
        msg = self.err("wat")
        self.assertIn("known", msg)
        self.assertIn("deepseek", msg)


class TheNameComesFromTheRegistrableLabel(unittest.TestCase):
    """`api.` and `www.` carry no identity and the suffix is shared by
    everything, so the name comes from between them."""

    def name(self, url: str) -> str:
        from yvsai.backend.providers import _name_from_url

        return _name_from_url(url)

    def test_it_skips_the_api_label(self):
        self.assertEqual(
            self.name("https://api.abliteration.ai/v1/"), "abliteration"
        )

    def test_it_skips_the_suffix(self):
        self.assertEqual(self.name("https://api.deepseek.com"), "deepseek")

    def test_a_path_does_not_confuse_it(self):
        self.assertEqual(
            self.name("https://openrouter.ai/api/v1"), "openrouter"
        )

    def test_a_port_does_not_either(self):
        self.assertEqual(self.name("http://localhost:8080/v1"), "localhost")


class WhatCountsAsAUrl(unittest.TestCase):
    def looks(self, s: str) -> bool:
        from yvsai.backend.providers import _looks_like_url

        return _looks_like_url(s)

    def test_a_scheme_is_enough(self):
        self.assertTrue(self.looks("https://api.x.ai/v1"))

    def test_a_dotted_host_with_a_path_counts(self):
        # What people paste when the docs omit the scheme.
        self.assertTrue(self.looks("api.groq.com/openai/v1"))

    def test_an_ordinary_name_does_not(self):
        for n in ("abliteration", "my-provider", "deepseek", "local_1"):
            with self.subTest(name=n):
                self.assertFalse(self.looks(n))


class TheRealCommandStillWorks(_Fresh):
    def test_name_then_url_registers_it(self):
        p = self.P.providers.add(
            "abliteration", "https://api.abliteration.ai/v1/"
        )
        self.assertEqual(p.name, "abliteration")

    def test_the_trailing_slash_opts_out_of_repair(self):
        """A bare host is repaired to /v1 on add; a trailing slash says the
        string is already complete."""
        p = self.P.providers.add(
            "abliteration", "https://api.abliteration.ai/v1/"
        )
        self.assertNotIn("/v1/v1", p.base_url)
        self.assertTrue(p.base_url.endswith("/v1"))


if __name__ == "__main__":
    unittest.main()


class RemovingTheActiveEndpointLeavesNoClientOnIt(_Fresh):
    """/provider rm of the ACTIVE provider cleared app.remote and left
    app.client pointed at its URL with the key deleted; the next message failed
    with an auth error rather than 'no provider'."""

    def test_rm_of_the_active_provider_goes_local(self):
        from types import SimpleNamespace as NS

        from yvsai.commands.model import cmd_provider
        from yvsai.ui import theme

        p = self.P.providers.add("ent", "https://ent.example/v1")
        self.P.providers.use("ent")
        calls = []
        app = NS(
            t=theme.get("fool"),
            screen=None,
            remote=p,
            model=None,
            go_local=lambda: calls.append("local"),
        )
        cmd_provider(app, "rm ent")
        self.assertEqual(calls, ["local"])
        self.assertIsNone(app.remote)
