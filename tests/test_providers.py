"""Hosted endpoints: where the request actually goes, and what it carries."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import KNOWN, Provider  # noqa: E402
from yvsai.core.client import ChatClient  # noqa: E402


class BaseUrlIsTheCompleteRoot(unittest.TestCase):
    def test_no_registered_provider_doubles_its_version_segment(self):
        """The bug, generalised so it cannot come back for a new entry."""
        for name, url in KNOWN.items():
            with self.subTest(provider=name):
                built = ChatClient(url).url("chat/completions")
                self.assertNotIn("/v1/v1/", built)
                self.assertTrue(built.endswith("/chat/completions"))

    def test_no_registered_provider_omits_its_version_segment(self):
        import urllib.parse

        for name, url in KNOWN.items():
            with self.subTest(provider=name):
                path = urllib.parse.urlsplit(url).path.strip("/")
                self.assertTrue(
                    path,
                    f"{name}: base_url is a bare host, but base_url is meant "
                    f"to be the complete API root",
                )

    def test_the_url_is_the_base_plus_the_path_and_nothing_else(self):
        c = ChatClient("https://api.openai.com/v1")
        self.assertEqual(
            c.url("chat/completions"),
            "https://api.openai.com/v1/chat/completions",
        )
        self.assertEqual(c.url("models"), "https://api.openai.com/v1/models")

    def test_a_trailing_slash_does_not_produce_a_double(self):
        c = ChatClient("https://api.openai.com/v1/")
        self.assertEqual(
            c.url("chat/completions"),
            "https://api.openai.com/v1/chat/completions",
        )

    def test_the_awkward_shapes_need_no_special_case(self):
        for base, want in (
            (
                "https://api.groq.com/openai/v1",
                "https://api.groq.com/openai/v1/chat/completions",
            ),
            (
                "https://api.fireworks.ai/inference/v1",
                "https://api.fireworks.ai/inference/v1/chat/completions",
            ),
            (
                "https://r.openai.azure.com/openai/v1",
                "https://r.openai.azure.com/openai/v1/chat/completions",
            ),
        ):
            with self.subTest(base=base):
                self.assertEqual(
                    ChatClient(base).url("chat/completions"), want
                )

    def test_the_local_server_is_reached_the_same_way(self):
        """Llama-server serves the OpenAI-compatible routes under /v1, so the
        caller supplies it rather than the client assuming it."""
        c = ChatClient("http://127.0.0.1:8080/v1")
        self.assertEqual(
            c.url("chat/completions"),
            "http://127.0.0.1:8080/v1/chat/completions",
        )

    def test_the_app_gives_the_local_client_a_complete_root(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        self.assertNotIn("ChatClient(self.srv.base_url())", src)


class AddingAnEndpointSwitchesToIt(unittest.TestCase):
    """Adding means intending to use."""

    def _p(self, url):
        return Provider(name="x", base_url=url)

    def test_a_key_was_stored_so_switch(self):
        from yvsai.backend.providers import should_activate

        self.assertTrue(
            should_activate(self._p("https://api.deepseek.com/v1"), True)
        )

    def test_no_key_on_a_remote_endpoint_so_do_not(self):
        from yvsai.backend.providers import should_activate

        self.assertFalse(
            should_activate(self._p("https://api.deepseek.com/v1"), False)
        )

    def test_a_loopback_endpoint_needs_no_key(self):
        from yvsai.backend.providers import should_activate

        for url in (
            "http://127.0.0.1:11434/v1",
            "http://localhost:1234/v1",
            "http://[::1]:1234/v1",
        ):
            with self.subTest(url=url):
                self.assertTrue(should_activate(self._p(url), False))

    def test_a_lookalike_host_is_not_this_machine(self):
        self.assertFalse(self._p("http://localhost.evil.com/v1").is_local)
        self.assertFalse(self._p("https://api.deepseek.com/v1").is_local)

    def test_insecure_still_means_a_key_over_plain_http_to_elsewhere(self):
        self.assertTrue(self._p("http://192.168.1.9:8000/v1").insecure)
        self.assertFalse(self._p("http://127.0.0.1:8000/v1").insecure)
        self.assertFalse(self._p("https://api.deepseek.com/v1").insecure)


class TheContextWindowComesFromTheProvider(unittest.TestCase):
    """The status bar read 32k on a hosted model because effective_ctx fell
    back to the local `ctx` setting."""

    def _pick(self, entries):
        from yvsai.backend.providers import context_from_models

        return context_from_models(entries)

    def test_it_is_read_when_the_endpoint_offers_it(self):
        self.assertEqual(
            self._pick([{"id": "m", "context_length": 128000}]), 128000
        )

    def test_the_other_spellings_are_understood(self):
        for key in ("context_length", "context_window", "max_context_length"):
            with self.subTest(key=key):
                self.assertEqual(self._pick([{"id": "m", key: 64000}]), 64000)

    def test_the_largest_is_taken(self):
        """Asked for on use: take the max the endpoint reports."""
        self.assertEqual(
            self._pick(
                [
                    {"id": "a", "context_length": 32000},
                    {"id": "b", "context_length": 128000},
                ]
            ),
            128000,
        )

    def test_an_endpoint_that_says_nothing_gives_nothing(self):
        """Deepseek /models returns id, object and owned_by."""
        self.assertEqual(
            self._pick(
                [
                    {
                        "id": "deepseek-v4-flash",
                        "object": "model",
                        "owned_by": "deepseek",
                    }
                ]
            ),
            0,
        )

    def test_nonsense_is_ignored_rather_than_trusted(self):
        for bad in ("lots", -1, 0, None, {"a": 1}):
            with self.subTest(value=bad):
                self.assertEqual(
                    self._pick([{"id": "m", "context_length": bad}]), 0
                )


class AddingOneThatExistsKeepsItsSettings(unittest.TestCase):
    """`/provider add` on a name already configured rebuilt it from nothing."""

    def _providers(self, tmp):
        import os

        # Put back when the test ends.
        self.addCleanup(
            os.environ.__setitem__, "YVSAI_HOME", os.environ["YVSAI_HOME"]
        )
        os.environ["YVSAI_HOME"] = tmp
        import importlib

        from yvsai.backend import providers as mod

        importlib.reload(mod)
        return mod

    def test_the_model_survives_a_second_add(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            mod = self._providers(tmp)
            ps = mod.Providers()
            p = ps.add("deepseek")
            p.model = "deepseek-v4-flash"
            p.context = 1_000_000
            ps.save()
            again = ps.add("deepseek")
            self.assertEqual(again.model, "deepseek-v4-flash")
            self.assertEqual(again.context, 1_000_000)

    def test_routing_survives_a_second_add(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            mod = self._providers(tmp)
            ps = mod.Providers()
            p = ps.add("openrouter")
            p.extra_body = {"provider": {"zdr": True}}
            ps.save()
            self.assertEqual(
                ps.add("openrouter").extra_body, {"provider": {"zdr": True}}
            )

    def test_a_new_base_url_is_still_applied(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            mod = self._providers(tmp)
            ps = mod.Providers()
            ps.add("deepseek")
            again = ps.add("deepseek", "https://elsewhere.test/v1")
            self.assertEqual(again.base_url, "https://elsewhere.test/v1")

    def test_a_new_provider_is_unaffected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            mod = self._providers(tmp)
            p = mod.Providers().add("deepseek")
            self.assertEqual(p.model, "")
            self.assertEqual(p.context, 0)


class CompletionOffersEachNameOnce(unittest.TestCase):
    """The completion pool was configured + well-known, concatenated."""

    def _pool(self, configured):
        import tempfile

        from yvsai.backend.providers import Providers

        with tempfile.TemporaryDirectory():
            ps = Providers()
            ps.items = dict.fromkeys(configured)
            return ps.names()

    def test_a_configured_known_provider_appears_once(self):
        pool = self._pool(["deepseek"])
        self.assertEqual(pool.count("deepseek"), 1)

    def test_every_name_is_unique(self):
        pool = self._pool(["deepseek", "openai"])
        self.assertEqual(len(pool), len(set(pool)))

    def test_configured_ones_come_first(self):
        pool = self._pool(["deepseek"])
        self.assertEqual(pool[0], "deepseek")

    def test_a_custom_name_is_kept_alongside_the_known_ones(self):
        pool = self._pool(["my-box"])
        self.assertIn("my-box", pool)
        self.assertIn("openai", pool)


class APastedKeySurvivesTheTerminal(unittest.TestCase):
    """A key is typed into a terminal, and terminals put things in the way."""

    def _clean(self, raw):
        from yvsai.backend.providers import clean_secret

        return clean_secret(raw)

    def test_bracketed_paste_markers_are_stripped(self):
        self.assertEqual(
            self._clean("\x1b[200~sk-abc123def456\x1b[201~"),
            "sk-abc123def456",
        )

    def test_an_ordinary_key_is_untouched(self):
        self.assertEqual(self._clean("sk-abc123def456"), "sk-abc123def456")

    def test_surrounding_whitespace_and_newlines_go(self):
        self.assertEqual(self._clean("  sk-abc123\n"), "sk-abc123")

    def test_stray_control_characters_go(self):
        self.assertEqual(self._clean("sk-\x00abc\x07123"), "sk-abc123")

    def test_pasted_config_is_cleaned_without_being_stripped(self):
        """A JSON block pasted into the UI carries the same markers, and they
        make it unparseable."""
        from yvsai.backend.providers import strip_ansi

        self.assertEqual(
            strip_ansi('\x1b[200~  {"a": 1}\x1b[201~'), '  {"a": 1}'
        )

    def test_an_empty_or_blank_answer_stays_empty(self):
        for raw in ("", "   ", "\x1b[200~\x1b[201~"):
            with self.subTest(raw=repr(raw)):
                self.assertEqual(self._clean(raw), "")

    def test_what_was_actually_stored_would_now_be_repaired(self):
        cleaned = self._clean(
            "\x1b[200~sk-0123456789abcdef0123456789ab\x1b[201~"
        )
        self.assertTrue(cleaned.isprintable())
        self.assertTrue(cleaned.startswith("sk-"))
        self.assertEqual(len(cleaned), 31)


class APastedDocsUrlStillWorks(unittest.TestCase):
    def _add(self, tmp, name, url=""):
        import os

        # Put back when the test ends; see `_providers` above.
        self.addCleanup(
            os.environ.__setitem__, "YVSAI_HOME", os.environ["YVSAI_HOME"]
        )
        os.environ["YVSAI_HOME"] = tmp
        import importlib

        from yvsai.backend import providers as prov

        importlib.reload(prov)
        return prov.Providers().add(name, url)

    def test_a_bare_host_gets_the_version_segment(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            p = self._add(tmp, "deepseek", "https://api.deepseek.com")
            self.assertEqual(p.base_url, "https://api.deepseek.com/v1")

    def test_a_url_that_already_has_a_path_is_left_alone(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            p = self._add(tmp, "custom", "https://x.test/openai/v1")
            self.assertEqual(p.base_url, "https://x.test/openai/v1")

    def test_a_deliberate_root_path_is_left_alone(self):
        """Someone serving the API at the actual root can say so with a
        trailing slash and not have a guess bolted on."""
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            p = self._add(tmp, "custom", "http://127.0.0.1:9000/")
            self.assertEqual(p.base_url, "http://127.0.0.1:9000")


class NativeRoutesHangOffTheOrigin(unittest.TestCase):
    """Llama-server serves the OpenAI-compatible routes under /v1 and its own
    /completion and /health at the root."""

    def test_the_native_completion_route_ignores_the_api_prefix(self):
        c = ChatClient("http://127.0.0.1:8080/v1")
        self.assertEqual(
            c.native_url("completion"), "http://127.0.0.1:8080/completion"
        )

    def test_it_works_when_there_is_no_prefix_either(self):
        c = ChatClient("http://127.0.0.1:8080")
        self.assertEqual(
            c.native_url("completion"), "http://127.0.0.1:8080/completion"
        )


class AuthIsConfigurable(unittest.TestCase):
    """Bearer reaches almost everything."""

    def test_bearer_is_the_default(self):
        h = ChatClient("https://x/v1", api_key="sk-abc")._headers()
        self.assertEqual(h["Authorization"], "Bearer sk-abc")

    def test_no_key_means_no_auth_header(self):
        self.assertNotIn("Authorization", ChatClient("http://x/v1")._headers())

    def test_the_header_name_can_change(self):
        h = ChatClient(
            "https://r.openai.azure.com/openai/v1",
            api_key="sk-abc",
            auth_header="api-key",
            auth_prefix="",
        )._headers()
        self.assertEqual(h["api-key"], "sk-abc")
        self.assertNotIn("Authorization", h)

    def test_extra_headers_are_sent(self):
        h = ChatClient(
            "https://openrouter.ai/api/v1",
            api_key="sk-abc",
            extra_headers={"HTTP-Referer": "https://example.test"},
        )._headers()
        self.assertEqual(h["HTTP-Referer"], "https://example.test")
        self.assertEqual(h["Authorization"], "Bearer sk-abc")

    def test_extra_headers_cannot_silently_drop_the_content_type(self):
        h = ChatClient(
            "https://x/v1", extra_headers={"X-Thing": "1"}
        )._headers()
        self.assertEqual(h["Content-Type"], "application/json")


class ProviderCarriesItsOwnHeaders(unittest.TestCase):
    def test_the_defaults_match_the_common_case(self):
        p = Provider(name="p", base_url="https://x/v1")
        self.assertEqual(p.auth_header, "Authorization")
        self.assertEqual(p.auth_prefix, "Bearer ")
        self.assertEqual(p.extra_headers, {})

    def test_they_survive_a_save_and_load(self):
        p = Provider(
            name="azure",
            base_url="https://r.openai.azure.com/openai/v1",
            auth_header="api-key",
            auth_prefix="",
            extra_headers={"X-Thing": "1"},
        )
        d = p.to_dict()
        self.assertEqual(d["auth_header"], "api-key")
        self.assertEqual(d["auth_prefix"], "")
        self.assertEqual(d["extra_headers"], {"X-Thing": "1"})

    def test_a_key_never_reaches_the_config_file(self):
        d = Provider(name="p", base_url="https://x/v1").to_dict()
        self.assertNotIn("key", d)
        self.assertNotIn("api_key", d)


if __name__ == "__main__":
    unittest.main()
