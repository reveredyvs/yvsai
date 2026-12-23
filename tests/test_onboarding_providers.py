"""Twenty providers, one paste: the presets, the key check, the picker."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from tests.dialog_rig import Rig, press, wait_for
from yvsai.backend import providers as prov
from yvsai.commands import provider_pick as PP
from yvsai.ui import dialog as D
from yvsai.ui.screen import CANCELLED


class ARunRow(Rig):
    """The kit's one addition for this work: a row whose Enter runs a callable
    rather than composing a line, for what a line must never carry or has no
    command for."""

    def _open(self, rows):
        self.sc.dialog.open(D.Spec("Thing", [("", rows)]))

    def test_enter_runs_it_and_sends_no_line(self):
        ran = []
        self._open(
            [
                D.Row(
                    "paste",
                    "Paste key…",
                    D.ACTION,
                    help="Paste the key.",
                    run=lambda: ran.append(1),
                )
            ]
        )
        press(self.sc, "enter")
        self.assertEqual(ran, [1])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_it_says_enter_to_select(self):
        self._open([D.Row("open", "Get a key", D.ACTION, run=lambda: None)])
        keys = dict(self.sc.dialog.keys())
        self.assertEqual(keys.get("Enter"), "to select")

    def test_a_run_that_raises_costs_the_dialog_nothing(self):
        def boom():
            raise RuntimeError("no")

        self._open([D.Row("x", "Broken", D.ACTION, run=boom)])
        press(self.sc, "enter")
        self.assertTrue(self.sc.dialog.is_open)
        self.assertIn("x", self.sc.dialog.receipts)

    def test_an_action_without_one_still_sends_its_line(self):
        self._open([D.Row("go", "Go", D.ACTION, line=lambda _v: "/go now")])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/go now"])

    def test_soon_runs_on_the_loop_or_at_once_without_one(self):
        got = []
        self.sc.dialog.soon(lambda: got.append(1))
        self.assertEqual(got, [1])


class _Endpoint:
    """An OpenAI-shaped endpoint in this process: `answer(path, headers)` gives
    `(status, body)` or sleeps first; every request's path and Authorization
    header are kept."""

    def __init__(self, answer):
        self.seen: list[tuple[str, str]] = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append(
                    (self.path, self.headers.get("Authorization", ""))
                )
                status, body = answer(self.path, self.headers)
                data = body if isinstance(body, bytes) else body.encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _models(*ids) -> str:
    return json.dumps({"data": [{"id": i} for i in ids]})


class _Checks(unittest.TestCase):
    def serve(self, answer):
        ep = _Endpoint(answer)
        self.addCleanup(ep.close)
        return ep


class TheKeyCheck(_Checks):
    """`check_key` asks the provider's model list with the pasted key, in ten
    seconds at most, and says what came of it in this program's own words."""

    def test_a_key_that_lists_models_works(self):
        ep = self.serve(lambda path, h: (200, _models("b-model", "a-model")))
        got = prov.check_key("openai", "sk-good", base_url=ep.base)
        self.assertIs(got.ok, True)
        self.assertEqual(got.models, ["a-model", "b-model"])
        self.assertEqual(got.said, "✓ 2 models")
        self.assertEqual(ep.seen, [("/v1/models", "Bearer sk-good")])

    def test_one_model_is_said_as_one(self):
        ep = self.serve(lambda path, h: (200, _models("only")))
        got = prov.check_key("openai", "k", base_url=ep.base)
        self.assertEqual(got.said, "✓ 1 model")

    def test_a_refused_key_is_refused(self):
        for status in (401, 403):
            with self.subTest(status=status):
                ep = self.serve(lambda path, h, s=status: (s, "nope"))
                got = prov.check_key("openai", "sk-bad", base_url=ep.base)
                self.assertIs(got.ok, False)
                self.assertEqual(got.models, [])
                self.assertEqual(got.said, "This key was refused")

    def test_the_servers_words_never_reach_the_sentence(self):
        ep = self.serve(
            lambda path, h: (401, "Invalid API key sk-secret-123 for org")
        )
        got = prov.check_key("openai", "sk-secret-123", base_url=ep.base)
        self.assertNotIn("sk-secret", got.said)
        self.assertNotIn("org", got.said)

    def test_a_pasted_key_is_cleaned_before_it_is_sent(self):
        ep = self.serve(lambda path, h: (200, _models("m")))
        prov.check_key("openai", "\x1b[200~ sk-x\n\x1b[201~", base_url=ep.base)
        self.assertEqual(ep.seen[0][1], "Bearer sk-x")

    def test_no_answer_in_time_is_none_and_said(self):
        def slow(path, h):
            time.sleep(3)
            return 200, _models("m")

        ep = self.serve(slow)
        t0 = time.monotonic()
        got = prov.check_key("openai", "k", base_url=ep.base, timeout=0.4)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNone(got.ok)
        self.assertIn("did not answer", got.said)

    def test_a_stop_ends_the_wait(self):
        def slow(path, h):
            time.sleep(5)
            return 200, _models("m")

        ep = self.serve(slow)
        t0 = time.monotonic()
        end = t0 + 0.2
        got = prov.check_key(
            "openai",
            "k",
            base_url=ep.base,
            timeout=10,
            stop=lambda: time.monotonic() > end,
        )
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNone(got.ok)
        self.assertEqual(got.said, "Stopped before an answer came")

    def test_another_error_is_no_verdict_on_the_key(self):
        ep = self.serve(lambda path, h: (500, "no such thing"))
        got = prov.check_key("openai", "k", base_url=ep.base)
        self.assertIsNone(got.ok)
        self.assertIn("HTTP 500", got.said)
        self.assertNotIn("no such thing", got.said)

    def test_no_model_list_at_all_is_said_as_that(self):
        # Qwen, Z.ai, Cohere, Fireworks and Nous document no model list
        # on their OpenAI-shaped roots: a 404 there is the list
        # missing, not the key wrong.
        ep = self.serve(lambda path, h: (404, "no such thing"))
        got = prov.check_key("qwen", "k", base_url=ep.base)
        self.assertIsNone(got.ok)
        self.assertEqual(
            got.said, "127.0.0.1 has no model list, so the key is not checked"
        )

    def test_a_list_that_answers_without_a_key_proves_nothing(self):
        # Hugging Face's router and DeepInfra list their models to
        # anybody, so a list is not a yes to the key, and the sentence
        # says so.
        ep = self.serve(lambda path, h: (200, _models("a", "b")))
        got = prov.check_key("huggingface", "hf_x", base_url=ep.base)
        self.assertIs(got.ok, True)
        self.assertEqual(got.models, ["a", "b"])
        self.assertIn("✓ 2 models", got.said)
        self.assertIn("without a key", got.said)

    def test_openrouter_is_asked_the_list_that_needs_the_key(self):
        # Its /models is a public catalogue; /models/user needs the
        # key.
        ep = self.serve(lambda path, h: (200, _models("m")))
        got = prov.check_key("openrouter", "sk-or-v1-x", base_url=ep.base)
        self.assertIs(got.ok, True)
        self.assertEqual(ep.seen, [("/v1/models/user", "Bearer sk-or-v1-x")])
        self.assertEqual(got.said, "✓ 1 model")

    def test_an_answer_that_is_not_a_model_list(self):
        ep = self.serve(lambda path, h: (200, "<html>hello</html>"))
        got = prov.check_key("openai", "k", base_url=ep.base)
        self.assertIsNone(got.ok)
        self.assertIn("not a model list", got.said)

    def test_a_key_that_works_and_lists_nothing(self):
        ep = self.serve(lambda path, h: (200, _models()))
        got = prov.check_key("openai", "k", base_url=ep.base)
        self.assertIs(got.ok, True)
        self.assertEqual(got.models, [])
        self.assertIn("lists no models", got.said)

    def test_the_preset_address_is_used_without_one_given(self):
        ep = self.serve(lambda path, h: (200, _models("m")))
        with mock.patch.dict(prov.KNOWN, {"openai": ep.base}):
            got = prov.check_key("openai", "k")
        self.assertIs(got.ok, True)

    def test_no_address_is_no_check(self):
        got = prov.check_key("nobody-knows-this", "k")
        self.assertIsNone(got.ok)
        self.assertIn("no address", got.said)

    def test_nothing_pasted_is_no_check(self):
        got = prov.check_key("openai", " \x1b[200~\x1b[201~ ")
        self.assertIsNone(got.ok)
        self.assertEqual(got.said, "Nothing was pasted")


class WhoseKeyItLooksLike(unittest.TestCase):
    """A key pasted on the wrong provider is said, never refused: only a prefix
    one vendor alone uses names it, and `sk-`, which half of them share, names
    nobody."""

    def test_the_shapes_one_vendor_uses(self):
        for key, want in (
            ("sk-ant-api03-abcdef", "anthropic"),
            ("sk-or-v1-0123abcd", "openrouter"),
            ("gsk_abcdef", "groq"),
            ("xai-abcdef", "xai"),
            ("pplx-abcdef", "perplexity"),
            ("fw_abcdef", "fireworks"),
            ("hf_abcdef", "huggingface"),
            ("csk-abcdef", "cerebras"),
        ):
            with self.subTest(key=key):
                self.assertEqual(prov.key_belongs_to(key), want)

    def test_a_shared_shape_names_nobody(self):
        for key in ("sk-0123456789abcdef0123456789abcdef", "abc", ""):
            with self.subTest(key=key):
                self.assertEqual(prov.key_belongs_to(key), "")

    def test_read_after_what_the_terminal_added(self):
        self.assertEqual(
            prov.key_belongs_to("\x1b[200~ gsk_abc\n\x1b[201~"), "groq"
        )

    def test_a_shape_no_vendor_documents_names_nobody(self):
        for key in ("sk-proj-abcdef", "AIzaSyAbcdef0123"):
            with self.subTest(key=key):
                self.assertEqual(prov.key_belongs_to(key), "")


# The hosted presets the list offers: the design's twenty and `nous`, which
# stays.
KEYED = {
    "openai",
    "anthropic",
    "google",
    "xai",
    "deepseek",
    "mistral",
    "openrouter",
    "groq",
    "together",
    "fireworks",
    "cerebras",
    "perplexity",
    "moonshot",
    "qwen",
    "zai",
    "minimax",
    "deepinfra",
    "huggingface",
    "cohere",
    "nebius",
    "nous",
}


class ThePresets(unittest.TestCase):
    """`PRESETS` says of each `KNOWN` name what a user choosing it needs: its
    name in words, what it is known for, where its keys are made, and a region
    or a plan where the vendor documents another address."""

    def test_every_known_name_and_no_other(self):
        self.assertEqual(set(prov.PRESETS), set(prov.KNOWN))
        for name, p in prov.PRESETS.items():
            self.assertEqual(p.name, name)

    def test_the_twenty_are_known(self):
        self.assertLessEqual(KEYED, set(prov.KNOWN))
        keyed = {n for n, p in prov.PRESETS.items() if not p.local}
        self.assertEqual(keyed, KEYED)

    def test_a_local_server_takes_no_key(self):
        for name in ("ollama", "lmstudio"):
            p = prov.PRESETS[name]
            self.assertTrue(p.local)
            self.assertEqual(p.key_page, "")

    def test_keys_are_made_at_an_https_page(self):
        for name in KEYED:
            with self.subTest(name=name):
                self.assertTrue(
                    prov.PRESETS[name].key_page.startswith("https://")
                )

    def test_a_title_and_one_sentence_in_words(self):
        for name, p in prov.PRESETS.items():
            with self.subTest(name=name):
                self.assertTrue(p.title.strip())
                about = p.about.strip()
                self.assertTrue(about.endswith("."), about)
                self.assertEqual(about.count(". "), 0, about)
                self.assertLessEqual(len(about), 110, about)

    def test_never_a_price_that_can_go_stale(self):
        for name, p in prov.PRESETS.items():
            words = p.about.lower()
            for stale in ("$", "price", "cheap", "free", "cost", "%"):
                with self.subTest(name=name, word=stale):
                    self.assertNotIn(stale, words)

    def test_the_first_region_or_plan_is_the_preset(self):
        for name, p in prov.PRESETS.items():
            for what in (p.regions, p.plans):
                if what:
                    with self.subTest(name=name):
                        self.assertEqual(what[0][1], prov.KNOWN[name])

    def test_every_other_address_is_a_complete_https_root(self):
        import urllib.parse

        for name, p in prov.PRESETS.items():
            for label, url in (*p.regions, *p.plans):
                with self.subTest(name=name, label=label):
                    self.assertTrue(label.strip())
                    parts = urllib.parse.urlsplit(url)
                    self.assertEqual(parts.scheme, "https")
                    self.assertTrue(parts.path.strip("/"))

    def test_a_region_or_a_plan_never_both(self):
        # Both would be a matrix of addresses no vendor documents.
        for name, p in prov.PRESETS.items():
            with self.subTest(name=name):
                self.assertFalse(p.regions and p.plans)

    def test_a_preset_is_read_only(self):
        p = prov.PRESETS["openai"]
        import dataclasses

        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.title = "x"


class FakeStore(dict):
    """The keyring, in a dict: a test never writes the user's."""

    def get(self, k):
        return dict.get(self, k)

    def set(self, k, v):
        self[k] = v
        return "the test keyring"

    def delete(self, k):
        self.pop(k, None)


SECRET = "sk-paste-me-0123456789"


class _App:
    """What the picker asks of the program: a screen, the masked prompt, and
    nothing else."""

    def __init__(self, screen, secret=SECRET):
        self.screen = screen
        self.secret = secret
        self.asked: list[str] = []

    def ask_secret(self, prompt, note=""):
        self.asked.append(note or prompt)
        return self.secret


class _Picker(Rig):
    COLS, ROWS = 100, 34

    def setUp(self):
        super().setUp()
        home = Path(tempfile.mkdtemp(prefix="yvsai-onb-"))
        self.addCleanup(shutil.rmtree, home, True)
        sandbox_home(self, home)
        self.store = FakeStore()
        self.ps = prov.Providers()
        self.checks: list[tuple] = []
        self.answer = prov.KeyCheck(
            True, ["qwen-max", "qwen-plus"], "✓ 2 models"
        )
        self.opened: list[str] = []
        self.sc.open_link = lambda target: self.opened.append(target) or True
        for target, name, value in (
            (prov, "secrets", self.store),
            (prov, "providers", self.ps),
            (prov, "check_key", self.fake_check),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # A key somebody exported for a real provider is not this
        # test's.
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in list(os.environ):
            if name.startswith("YVSAI_") and name.endswith("_API_KEY"):
                del os.environ[name]
        self.after: list[str] = []
        self.app = _App(self.sc)

    def fake_check(self, name, key, *, base_url="", timeout=10.0, stop=None):
        self.checks.append((name, key, base_url))
        return self.answer

    def open(self, after=True):
        fn = (lambda app, name: self.after.append(name)) if after else None
        self.assertTrue(PP.open_list(self.app, after=fn))
        return self.sc.dialog

    def to(self, label):
        """The highlight onto the row whose label this is, by search."""
        dlg = self.sc.dialog
        rows = dlg.rows()
        for i, r in enumerate(rows):
            if r.label == label:
                dlg.sel = i
                return r
        self.fail(f"no row {label!r} in {[r.label for r in rows]}")

    def screen_text(self) -> str:
        return "\n".join(self.grid())


class TheList(_Picker):
    def test_opens_with_every_keyed_preset_in_words(self):
        dlg = self.open()
        self.assertEqual(dlg.spec.title, "Add a provider")
        self.assertEqual(dlg.spec.placeholder, "Search providers…")
        labels = [r.label for r in dlg.rows()]
        self.assertEqual(len(labels), len(KEYED))
        self.assertIn("Google Gemini", labels)
        self.assertIn("Moonshot (Kimi)", labels)
        self.assertNotIn("Ollama", labels)
        text = self.screen_text()
        self.assertIn("Add a provider", text)
        self.assertIn("Search providers…", text)

    def test_grouped_makers_then_hosts(self):
        dlg = self.open()
        groups = []
        for r in dlg.rows():
            if r.group not in groups:
                groups.append(r.group)
        self.assertEqual(groups, ["Model makers", "Model hosts"])
        hosts = [r.key for r in dlg.rows() if r.group == "Model hosts"]
        self.assertIn("openrouter", hosts)
        self.assertNotIn("openai", hosts)

    def test_a_check_where_a_key_is_set(self):
        self.ps.add("groq")
        self.store["groq"] = "gsk_x"
        dlg = self.open()
        rows = {r.key: r for r in dlg.rows()}
        self.assertTrue(rows["groq"].value())
        self.assertFalse(rows["openai"].value())
        self.assertIn("1 with a key", dlg.page.subtitle)

    def test_a_key_in_the_environment_counts(self):
        with mock.patch.dict(os.environ, {prov.env_var_for("mistral"): "x"}):
            dlg = self.open()
        rows = {r.key: r for r in dlg.rows()}
        self.assertTrue(rows["mistral"].value())

    def test_search_finds_by_name_title_and_words(self):
        dlg = self.open()
        for typed, want in (("gem", "google"), ("kimi", "moonshot")):
            with self.subTest(typed=typed):
                dlg.filter.text = typed
                self.assertIn(want, [r.key for r in dlg.rows()])
        dlg.filter.text = ""

    def test_no_dialog_on_the_phone_or_with_no_screen(self):
        self.app._no_dialog = True
        self.assertFalse(PP.open_list(self.app))
        self.assertFalse(self.sc.dialog.is_open)
        bare = _App(None)
        self.assertFalse(PP.open_list(bare))

    def test_drawn_whole_at_80_and_120(self):
        for cols in (80, 120):
            with self.subTest(cols=cols):
                self.cols = cols
                self.open()
                text = "\n".join(self.grid())
                self.assertNotIn("too small", text)
                for want in ("Add a provider", "OpenAI", "Anthropic", "GPT"):
                    self.assertIn(want, text)
                self.sc.dialog.close()


class AProvidersPage(_Picker):
    def test_enter_opens_its_page_and_esc_comes_back(self):
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.assertEqual(dlg.depth(), 2)
        text = self.screen_text()
        self.assertIn("Add a provider › Qwen (Alibaba Cloud)", text)
        self.assertIn("Esc to go back", text)
        labels = [r.label for r in dlg.rows()]
        for want in ("Region", "Get a key", "Paste key…", "Back"):
            self.assertIn(want, labels)
        press(self.sc, "escape")
        self.assertEqual(dlg.depth(), 1)
        self.assertEqual(dlg.current().key, "qwen")

    def test_get_a_key_opens_the_page_in_the_browser(self):
        dlg = self.open()
        self.to("Google Gemini")
        press(self.sc, "enter")
        self.to("Get a key")
        press(self.sc, "enter")
        self.assertEqual(self.opened, [prov.PRESETS["google"].key_page])
        self.assertEqual(self.sent, [])
        self.assertTrue(dlg.is_open)

    def test_get_a_key_follows_the_choice(self):
        self.open()
        self.to("MiniMax")
        press(self.sc, "enter")
        self.to("Region")
        press(self.sc, "right")
        self.to("Get a key")
        press(self.sc, "enter")
        self.assertEqual(
            self.opened, [prov.PRESETS["minimax"].key_page_at("China")]
        )

    def test_a_region_is_a_choice_and_sends_nothing(self):
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        region = self.to("Region")
        self.assertEqual(region.value(), "International")
        press(self.sc, "right")
        self.assertEqual(region.value(), "China (Beijing)")
        self.assertEqual(self.sent, [])
        self.assertIn("dashscope.aliyuncs.com", region.said())

    def test_an_address_of_its_own_is_kept_until_another_is_chosen(self):
        # A provider added at an address no choice names (Qwen's docs
        # recommend a workspace's own) keeps it
        own = "https://ws-123.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
        self.ps.add("qwen", own)
        self.store["qwen"] = "sk-old"
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        region = self.to("Region")
        self.assertEqual(region.shown(region.value()), "as added")
        self.assertIn("ws-123.ap-southeast-1.maas.aliyuncs.com", region.said())
        self.to("Paste a new key…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: self.checks))
        self.assertEqual(self.checks[0][2], own)
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        self.assertEqual(self.ps.items["qwen"].base_url, own)

    def test_each_rows_column_leads_with_its_host(self):
        self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        rows = {r.label: r.said() for r in self.sc.dialog.rows()}
        self.assertTrue(
            rows["Region"].startswith("Sent to dashscope-intl.aliyuncs.com.")
        )
        self.assertTrue(
            rows["Get a key"].startswith(
                "Opens modelstudio.console.alibabacloud.com in your browser"
            )
        )
        self.assertIn(prov.PRESETS["qwen"].key_page, rows["Get a key"])
        self.assertTrue(rows["Paste key…"].startswith("Masked, checked with"))
        self.assertNotIn("compatible-mode", rows["Paste key…"])


class ThePaste(_Picker):
    def paste(self, label="Qwen (Alibaba Cloud)", *, region=False):
        dlg = self.open()
        self.to(label)
        press(self.sc, "enter")
        if region:
            self.to("Region")
            press(self.sc, "right")
        self.to("Paste key…")
        press(self.sc, "enter")
        return dlg

    def test_a_working_key_is_kept_and_its_models_offered(self):
        dlg = self.paste()
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        self.assertEqual(self.app.asked, ["Qwen (Alibaba Cloud) API key"])
        self.assertEqual(self.checks, [("qwen", SECRET, prov.KNOWN["qwen"])])
        self.assertEqual(self.store["qwen"], SECRET)
        self.assertEqual(self.ps.items["qwen"].base_url, prov.KNOWN["qwen"])
        self.assertEqual(
            [r.label for r in dlg.rows() if r.kind == D.PICK],
            ["qwen-max", "qwen-plus"],
        )
        text = self.screen_text()
        self.assertIn("✓ 2 models", text)
        self.assertIn("Models", text)

    def test_the_key_is_never_a_line_nor_on_screen(self):
        dlg = self.paste()
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        self.assertEqual(self.sent, [])
        self.assertNotIn(SECRET, self.screen_text())
        self.assertNotIn(SECRET, repr(dlg.receipts) + repr(dlg.error))

    def test_the_chosen_region_is_where_it_is_checked_and_kept(self):
        dlg = self.paste(region=True)
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        china = prov.PRESETS["qwen"].regions[1][1]
        self.assertEqual(self.checks[0][2], china)
        self.assertEqual(self.ps.items["qwen"].base_url, china)

    def test_a_refused_key_is_said_and_not_kept(self):
        self.answer = prov.KeyCheck(False, [], "This key was refused")
        dlg = self.paste()
        self.assertTrue(wait_for(lambda: "qwen:paste" in dlg.error))
        self.assertNotIn("qwen", self.store)
        self.assertEqual(dlg.depth(), 2)
        self.assertIn("This key was refused", self.screen_text())
        # And Enter pastes again.
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: len(self.checks) == 2))

    def test_no_answer_keeps_the_key_and_says_so(self):
        self.answer = prov.KeyCheck(
            None, [], "dashscope-intl.aliyuncs.com did not answer in 10 s"
        )
        dlg = self.paste()
        self.assertTrue(
            wait_for(
                lambda: dlg.receipts.get("qwen:paste", "").startswith(
                    "dashscope"
                )
            )
        )
        self.assertEqual(self.store["qwen"], SECRET)
        self.assertIn("did not answer", self.screen_text())
        self.assertIn("key is kept", dlg.receipts["qwen:paste"])
        labels = [r.label for r in dlg.rows()]
        self.assertIn("Choose a model", labels)

    def test_another_vendors_key_is_said_and_still_checked(self):
        self.app.secret = "sk-ant-api03-abc"
        self.answer = prov.KeyCheck(False, [], "This key was refused")
        dlg = self.paste()
        self.assertTrue(wait_for(lambda: "qwen:paste" in dlg.error))
        self.assertEqual(len(self.checks), 1)
        self.assertIn("Anthropic", dlg.error["qwen:paste"])

    def test_nothing_pasted_keeps_nothing(self):
        for answer in (CANCELLED, ""):
            with self.subTest(answer=answer):
                self.app.secret = answer
                dlg = self.paste()
                self.assertTrue(
                    wait_for(lambda d=dlg: "qwen:paste" in d.receipts)
                )
                self.assertEqual(dlg.receipts["qwen:paste"], "nothing pasted")
                self.assertEqual(self.checks, [])
                self.assertNotIn("qwen", self.store)
                dlg.close()

    def test_leaving_the_page_while_it_checks_keeps_nothing(self):
        started, released = [], []

        def slow(name, key, *, base_url="", timeout=10.0, stop=None):
            started.append(1)
            while not stop():
                time.sleep(0.01)
            released.append(1)
            return prov.KeyCheck(None, [], "Stopped before an answer came")

        with mock.patch.object(prov, "check_key", slow):
            dlg = self.paste()
            self.assertTrue(wait_for(lambda: started))
            press(self.sc, "escape")
            self.assertTrue(wait_for(lambda: released))
        time.sleep(0.05)
        self.assertNotIn("qwen", self.store)
        self.assertNotIn("qwen", self.ps.items)
        self.assertEqual(dlg.depth(), 1)


class TheModelPick(_Picker):
    def to_models(self):
        dlg = self.open()
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.to("Paste key…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        return dlg

    def test_a_pick_is_the_typed_model_line_and_then_after(self):
        dlg = self.to_models()
        self.to("qwen-plus")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/model qwen:qwen-plus"])
        self.assertFalse(dlg.is_open)
        self.assertTrue(wait_for(lambda: self.after == ["qwen"]))

    def test_another_model_is_written_in(self):
        dlg = self.to_models()
        self.to("Another model")
        press(self.sc, "enter")
        press(self.sc, "my-own-model", "enter")
        self.assertEqual(self.sent, ["/model qwen:my-own-model"])
        self.assertFalse(dlg.is_open)
        self.assertTrue(wait_for(lambda: self.after == ["qwen"]))

    def test_closing_without_a_model_runs_nothing_after(self):
        dlg = self.to_models()
        dlg.close()
        time.sleep(0.05)
        self.assertEqual(self.after, [])

    def test_a_provider_with_a_key_offers_its_models_at_once(self):
        p = self.ps.add("groq")
        self.ps.remember_models(p, ["llama-a", "llama-b"])
        self.store["groq"] = "gsk_x"
        dlg = self.open()
        self.to("Groq")
        press(self.sc, "enter")
        self.assertEqual(dlg.current().label, "Choose a model")
        press(self.sc, "enter")
        self.assertEqual(
            [r.label for r in dlg.rows() if r.kind == D.PICK],
            ["llama-a", "llama-b"],
        )

    def test_with_no_after_a_pick_only_closes(self):
        dlg = self.open(after=False)
        self.to("Qwen (Alibaba Cloud)")
        press(self.sc, "enter")
        self.to("Paste key…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: dlg.depth() == 3))
        self.to("qwen-max")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/model qwen:qwen-max"])
        self.assertFalse(dlg.is_open)


VERIFIED = {
    "google": "https://generativelanguage.googleapis.com/v1beta/openai",
    "perplexity": "https://api.perplexity.ai/orchestrator/v1",
    "moonshot": "https://api.moonshot.ai/v1",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "zai": "https://api.z.ai/api/paas/v4",
    "minimax": "https://api.minimax.io/v1",
    "deepinfra": "https://api.deepinfra.com/v1/openai",
    "huggingface": "https://router.huggingface.co/v1",
    "cohere": "https://api.cohere.ai/compatibility/v1",
    "nebius": "https://api.tokenfactory.nebius.com/v1",
}


class TheVerifiedAddresses(unittest.TestCase):
    def test_each_new_root_is_the_documented_one(self):
        for name, url in VERIFIED.items():
            with self.subTest(name=name):
                self.assertEqual(prov.KNOWN[name], url)

    def test_the_documented_regions_and_plans(self):
        def where(name):
            p = prov.PRESETS[name]
            return dict(p.regions or p.plans)

        self.assertEqual(
            where("qwen")["China (Beijing)"],
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        self.assertEqual(
            where("minimax")["China"], "https://api.minimax.cn/v1"
        )
        self.assertEqual(
            where("zai")["GLM Coding Plan"],
            "https://api.z.ai/api/coding/paas/v4",
        )
        self.assertEqual(
            where("moonshot")["Kimi Code"], "https://api.kimi.ai/coding/v1"
        )
        self.assertEqual(
            where("openai")["Europe"], "https://eu.api.openai.com/v1"
        )
        self.assertEqual(
            where("xai")["United States"], "https://us.api.x.ai/v1"
        )
        # Nebius says a public endpoint has no regional guarantee, so
        # its regional addresses are not offered as a choice.
        self.assertEqual(prov.PRESETS["nebius"].regions, ())

    def test_a_choice_whose_keys_are_made_elsewhere_names_that_page(self):
        mm = prov.PRESETS["minimax"]
        self.assertEqual(mm.key_page_at("International"), mm.key_page)
        self.assertIn("platform.minimax.cn", mm.key_page_at("China"))
        kimi = prov.PRESETS["moonshot"]
        self.assertEqual(
            kimi.key_page_at("Kimi Code"), "https://www.kimi.com/code/console"
        )
        self.assertEqual(kimi.key_page_at("no such choice"), kimi.key_page)

    def test_every_key_page_override_names_a_choice(self):
        for name, p in prov.PRESETS.items():
            labels = {label for label, _url in (*p.regions, *p.plans)}
            for label, page in p.key_pages:
                with self.subTest(name=name, label=label):
                    self.assertIn(label, labels)
                    self.assertTrue(page.startswith("https://"))


if __name__ == "__main__":
    unittest.main()
