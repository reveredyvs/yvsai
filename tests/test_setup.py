"""The first-start setup: one question and a walk to a working one down each
answer.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from yvsai import paths
from yvsai.backend import providers as prov
from yvsai.commands import model as model_cmd
from yvsai.commands import setup as SU
from yvsai.ui import render


class FakeStore(dict):
    def get(self, k):
        return dict.get(self, k)

    def set(self, k, v):
        self[k] = v
        return "the test keyring"

    def delete(self, k):
        self.pop(k, None)


class _Screen:
    """Each card answered from a script, in order: a label, or ("", text) for
    something written in."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        a = self.answers.pop(0) if self.answers else None
        if a is None:
            return [([], "")]
        if isinstance(a, tuple):
            return [([a[0]] if a[0] else [], a[1])]
        return [([a], "")]

    def open_link(self, link):
        return True


class _App:
    def __init__(self, screen, secret=None, models=()):
        from yvsai.ui import theme

        self.t = theme.get(theme.DEFAULT)
        self.screen = screen
        self.settings = {}
        self.remote = None
        self.models = list(models)
        self.lines = []
        self.secret = secret
        self.secret_asked = []

    def cmd(self, line):
        self.lines.append(line)
        return True

    def ask_secret(self, prompt, note=""):
        self.secret_asked.append(prompt)
        return self.secret


class _Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-setup-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.store = FakeStore()
        from yvsai.backend import embedder

        # The memory model is there unless a test says otherwise
        for target, name, value in (
            (prov, "secrets", self.store),
            (prov, "providers", prov.Providers()),
            (embedder, "installed", lambda: True),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)

    def said(self):
        return self.buf.getvalue()


class WhenItIsOffered(unittest.TestCase):
    def test_a_homes_first_start(self):
        self.assertTrue(SU.wanted(fresh=True, works=True, env={}))

    def test_a_start_where_nothing_answers(self):
        self.assertTrue(SU.wanted(fresh=False, works=False, env={}))

    def test_not_a_working_home_it_has_seen_before(self):
        self.assertFalse(SU.wanted(fresh=False, works=True, env={}))

    def test_never_when_switched_off(self):
        env = {"YVSAI_NO_SETUP": "1"}
        self.assertFalse(SU.wanted(fresh=True, works=False, env=env))

    def test_an_empty_switch_is_off(self):
        env = {"YVSAI_NO_SETUP": ""}
        self.assertTrue(SU.wanted(fresh=True, works=True, env=env))


class TheFirstCard(_Home):
    def test_four_answers_in_the_chosen_order(self):
        sc = _Screen("Later")
        SU.run(_App(sc))
        q = sc.asked[0]
        self.assertEqual(
            [o.label for o in q.options],
            ["Subscription", "API key", "Local model", "Later"],
        )
        self.assertIn("reach a model", q.question)

    def test_later_asks_nothing_more_and_says_how_to_come_back(self):
        sc = _Screen("Later")
        SU.run(_App(sc))
        self.assertEqual(len(sc.asked), 1)
        self.assertIn("/setup", self.said())

    def test_no_answer_is_later(self):
        sc = _Screen(None)
        app = _App(sc)
        SU.run(app)
        self.assertEqual(len(sc.asked), 1)
        self.assertEqual(app.lines, [])

    def test_with_no_screen_it_says_so(self):
        app = _App(None)
        self.assertFalse(SU.run(app))
        self.assertIn("terminal", self.said())


class TheSubscriptionPath(_Home):
    def signed_in(self, app, rest):
        p = prov.providers.add("subscription", "http://127.0.0.1:8327/v1")
        p.kind = "subscription"
        p.models = ["gpt-6-astra", "claude-opus-5", "claude-sonnet-5"]
        for m, owner in (
            ("gpt-6-astra", "openai"),
            ("claude-opus-5", "anthropic"),
            ("claude-sonnet-5", "anthropic"),
        ):
            p.info[m] = {"owner": owner}
        self.logged.append(rest)
        return True

    def setUp(self):
        super().setUp()
        self.logged = []
        from yvsai.commands import model

        p = mock.patch.object(model, "_sub_login", self.signed_in)
        p.start()
        self.addCleanup(p.stop)

    def test_the_plan_card_lists_every_account(self):
        from yvsai.core import cliproxy

        sc = _Screen("Subscription", None)
        SU.run(_App(sc))
        self.assertEqual(
            [o.label for o in sc.asked[1].options],
            [a.label for a in cliproxy.ACCOUNTS],
        )

    def test_a_plan_is_signed_in_through_the_one_door(self):
        sc = _Screen("Subscription", "Claude")
        app = _App(sc)
        self.assertTrue(SU.run(app))
        self.assertEqual(self.logged, [["claude"]])
        self.assertEqual(len(sc.asked), 2)


class ThePlansModelCard(TheSubscriptionPath):
    """What a sign-in offers once it is in (`plan_models`), the plan's own
    vendor's models first."""

    def offer(self, *answers):
        from yvsai.core import cliproxy

        self.signed_in(None, ["claude"])
        p = prov.providers.items["subscription"]
        sc = _Screen(*answers)
        app = _App(sc)
        SU.plan_models(app, p, cliproxy.account("claude"))
        return sc, app

    def test_the_plans_own_models_come_first(self):
        sc, app = self.offer("claude-opus-5")
        models = [o.label for o in sc.asked[0].options]
        self.assertEqual(models[:2], ["claude-opus-5", "claude-sonnet-5"])
        self.assertEqual(app.lines, ["/model subscription:claude-opus-5"])

    def test_a_model_written_in_is_taken(self):
        sc, app = self.offer(("", "claude-haiku-5"))
        self.assertEqual(app.lines, ["/model subscription:claude-haiku-5"])

    def test_no_model_picked_says_how_to_pick_one(self):
        sc, app = self.offer(None)
        self.assertEqual(app.lines, [])
        self.assertIn("/model", self.said())


class TheApiKeyPath(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.commands import model

        def refresh(app, p):
            p.models = ["deepseek-chat", "deepseek-reasoner"]
            return len(p.models)

        p = mock.patch.object(model, "_refresh_models", refresh)
        p.start()
        self.addCleanup(p.stop)

    def test_the_provider_card_lists_the_presets_that_take_a_key(self):
        sc = _Screen("API key", None)
        SU.run(_App(sc))
        names = [o.label for o in sc.asked[1].options]
        self.assertEqual(names[:3], ["openai", "anthropic", "openrouter"])
        self.assertIn("deepseek", names)
        self.assertNotIn("ollama", names)
        self.assertNotIn("lmstudio", names)

    def test_a_key_is_stored_and_a_model_switched_to(self):
        sc = _Screen("API key", "deepseek", "deepseek-chat")
        app = _App(sc, secret="sk-test-123456789")
        SU.run(app)
        self.assertIn("deepseek", prov.providers.items)
        self.assertEqual(self.store.get("deepseek"), "sk-test-123456789")
        self.assertIn("platform.deepseek.com", self.said())
        self.assertEqual(app.lines, ["/model deepseek:deepseek-chat"])

    def test_a_cancelled_key_changes_nothing(self):
        from yvsai.ui.screen import CANCELLED

        sc = _Screen("API key", "deepseek")
        app = _App(sc, secret=CANCELLED)
        SU.run(app)
        self.assertIsNone(self.store.get("deepseek"))
        self.assertEqual(app.lines, [])
        self.assertEqual(len(sc.asked), 2)

    def test_a_key_the_endpoint_lists_nothing_for_says_so(self):
        from yvsai.commands import model

        sc = _Screen("API key", "deepseek")
        app = _App(sc, secret="sk-bad")
        with mock.patch.object(model, "_refresh_models", lambda a, p: 0):
            SU.run(app)
        self.assertIn("/provider key deepseek", self.said())
        self.assertEqual(app.lines, [])

    def test_a_provider_already_added_takes_a_key_too(self):
        prov.providers.add("myhost", "http://127.0.0.1:9/v1")
        sc = _Screen("API key", ("", "myhost"), "deepseek-chat")
        app = _App(sc, secret="sk-mine-123456789")
        SU.run(app)
        self.assertEqual(self.store.get("myhost"), "sk-mine-123456789")
        self.assertEqual(app.lines, ["/model myhost:deepseek-chat"])

    def test_what_was_typed_wins_over_the_highlighted_row(self):
        """The card hands back the highlighted row AND the text typed in its
        write-in; a real boot typed "stub" and was given openai's key prompt
        (found driving the cards under a pty)."""
        prov.providers.add("myhost", "http://127.0.0.1:9/v1")
        sc = _Screen("API key", ("openai", "myhost"), "deepseek-chat")
        app = _App(sc, secret="sk-mine-123456789")
        SU.run(app)
        self.assertEqual(self.store.get("myhost"), "sk-mine-123456789")
        self.assertIsNone(self.store.get("openai"))

    def test_a_provider_it_has_no_preset_for_is_named(self):
        sc = _Screen("API key", ("", "myhost"))
        app = _App(sc)
        SU.run(app)
        self.assertIn("/provider add myhost", self.said())
        self.assertEqual(app.secret_asked, [])


class TheLocalPath(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.backend import builds
        from yvsai.backend import server as srv

        self.found = Path("/usr/local/bin/llama-server")
        self.installs = []

        def install(app, flavour=None, hw=None):
            self.installs.append(hw)
            return builds.Installed("cuda-13", Path("/h/x"), ["CUDA0: x"], "")

        gpu = builds.Gpu("NVIDIA GeForce GTX 1070", "595.84", "7.5", 4096)
        for target, name, value in (
            (srv, "find_binary", lambda: self.found),
            (
                builds,
                "probe",
                lambda: builds.Hardware("linux", "x86_64", [gpu]),
            ),
            (model_cmd, "install_build", install),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.model = mock.Mock(size_gb=4.2)
        self.model.name = "qwen3-8b-q4"

    def test_a_model_on_this_machine_is_loaded(self):
        sc = _Screen("Local model", "qwen3-8b-q4")
        app = _App(sc, models=[self.model])
        SU.run(app)
        self.assertEqual(app.lines, ["/model 0"])
        self.assertEqual(self.installs, [])

    def test_with_no_llama_server_the_best_build_is_offered_first(self):
        self.found = None
        sc = _Screen("Local model", "Install", "qwen3-8b-q4")
        app = _App(sc, models=[self.model])
        SU.run(app)
        card = sc.asked[1]
        self.assertIn("llama.cpp", card.question)
        self.assertIn("CUDA 13.5", card.options[0].description)
        self.assertIn("MB", card.options[0].description)
        self.assertEqual(len(self.installs), 1)
        self.assertEqual(self.installs[0].nvidia[0].cc, "7.5")
        self.assertEqual(app.lines, ["/model 0"])

    def pulled(self):
        got = []
        p = mock.patch.object(
            model_cmd, "pull_model", lambda app, link: got.append(link) or True
        )
        p.start()
        self.addCleanup(p.stop)
        return got

    def test_with_no_model_here_a_hugging_face_link_is_asked(self):
        got = self.pulled()
        sc = _Screen("Local model", ("", "Qwen/Qwen3-0.6B-GGUF"))
        SU.run(_App(sc))
        self.assertIn("Hugging Face", sc.asked[1].question)
        self.assertEqual(got, ["Qwen/Qwen3-0.6B-GGUF"])

    def test_the_models_card_offers_hugging_face_beside_them(self):
        got = self.pulled()
        sc = _Screen("Local model", SU.HUB_ROW, ("", "q/Q-GGUF"))
        SU.run(_App(sc, models=[self.model]))
        labels = [o.label for o in sc.asked[1].options]
        self.assertEqual(labels, ["qwen3-8b-q4", SU.HUB_ROW])
        self.assertEqual(got, ["q/Q-GGUF"])

    def test_a_link_typed_on_the_models_card_is_pulled(self):
        got = self.pulled()
        sc = _Screen("Local model", ("", "https://huggingface.co/q/Q-GGUF"))
        SU.run(_App(sc, models=[self.model]))
        self.assertEqual(got, ["https://huggingface.co/q/Q-GGUF"])

    def test_no_link_downloads_nothing_and_says_how_later(self):
        got = self.pulled()
        sc = _Screen("Local model", "Not now")
        SU.run(_App(sc))
        self.assertEqual(got, [])
        self.assertIn("/model pull", self.said())

    def test_not_now_installs_nothing_and_says_how_later(self):
        self.found = None
        sc = _Screen("Local model", "Not now")
        app = _App(sc, models=[self.model])
        SU.run(app)
        self.assertEqual(self.installs, [])
        self.assertEqual(app.lines, [])
        self.assertIn("/server install", self.said())


class TheReplOffersIt(unittest.TestCase):
    """Boots of the real binary: a fresh home puts the card up once the screen
    runs; the suite's own switch keeps every other boot quiet."""

    def boot(self, env):
        from tests.pty_screen import Driver, pyte

        if pyte is None:
            self.skipTest("needs pyte")
        with Driver(cols=100, rows=36, env=env) as d:
            d._pump_until(b"reach a model", 15.0)
            return "\n".join(d.snap())

    def test_a_fresh_home_is_asked(self):
        grid = self.boot({"YVSAI_NO_SETUP": ""})
        self.assertIn("reach a model", grid)
        self.assertIn("Subscription", grid)

    def test_the_list_reaches_a_real_model_switch(self):
        """The whole walk on a real boot: API key, the providers list, a
        provider's page, the key pasted and checked, a model written in."""
        from tests.pty_screen import Driver, pyte

        if pyte is None:
            self.skipTest("needs pyte")
        deepseek = {
            "base_url": "http://127.0.0.1:{port}/v1",
            "model": "",
            "note": "",
            "auth_header": "Authorization",
            "auth_prefix": "Bearer ",
        }
        with Driver(
            cols=100,
            rows=34,
            env={"YVSAI_NO_SETUP": "", "DEEPSEEK_API_KEY": None},
            providers={"deepseek": deepseek},
        ) as d:
            d._pump_until(b"reach a model", 15.0)
            os.write(d.fd, b"\x1b[B")
            d._pump(0.4)
            os.write(d.fd, b"\r")
            d._pump_until(b"Add a provider", 8.0)
            os.write(d.fd, b"deepseek")
            d._pump(0.4)
            os.write(d.fd, b"\r")
            d._pump_until(b"Paste key", 8.0)
            os.write(d.fd, b"\x1b[B")
            d._pump(0.3)
            os.write(d.fd, b"\r")
            d._pump_until(b"DeepSeek API key", 8.0)
            os.write(d.fd, b"sk-test-123456789")
            d._pump(0.3)
            os.write(d.fd, b"\r")
            d._pump_until(b"Choose a model", 10.0)
            os.write(d.fd, b"\r")
            d._pump_until(b"Another model", 8.0)
            os.write(d.fd, b"\r")
            d._pump(0.4)
            os.write(d.fd, b"stub-model")
            d._pump(0.3)
            os.write(d.fd, b"\r")
            d._pump_until(b"step 2 of 4", 15.0)
            grid = "\n".join(d.snap())
        self.assertIn("◣━ stub-model", grid)
        self.assertIn("Setup › Helpers", grid)
        self.assertNotIn("sk-test-123456789", grid)

    def test_the_suites_switch_keeps_it_down(self):
        self.assertEqual(os.environ.get("YVSAI_NO_SETUP"), "1")
        grid = self.boot({})
        self.assertNotIn("reach a model", grid)


if __name__ == "__main__":
    unittest.main()


class TheMemoryModel(_Home):
    """A setup that reached a model offers the model memory is recalled by
    meaning with, where it is missing and something here can run it."""

    def setUp(self):
        super().setUp()
        from yvsai.backend import embedder, server

        self.installs = []
        for target, name, value in (
            (embedder, "installed", lambda: False),
            (server, "find_binary", lambda: Path("/x/llama-server")),
            (
                embedder,
                "install_embedder",
                lambda **kw: self.installs.append(1) or Path("/m.gguf"),
            ),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_setup(self, *answers):
        sc = _Screen("Subscription", *answers)
        app = _App(sc)
        with mock.patch.object(SU, "_subscription", lambda a: True):
            ok = SU.run(app)
        return ok, sc

    def test_offered_after_a_setup_that_worked(self):
        ok, sc = self.run_setup("Install")
        self.assertTrue(ok)
        self.assertIn("memory", sc.asked[-1].question.lower())
        self.assertEqual(self.installs, [1])
        self.assertIn("recalled by meaning", self.said())

    def test_not_now_installs_nothing_and_says_the_command(self):
        self.run_setup("Not now")
        self.assertEqual(self.installs, [])
        self.assertIn("/server install embedder", self.said())

    def test_not_asked_where_it_is_there(self):
        from yvsai.backend import embedder

        with mock.patch.object(embedder, "installed", lambda: True):
            _ok, sc = self.run_setup()
        self.assertEqual(len(sc.asked), 1)

    def test_not_asked_where_nothing_can_run_it(self):
        from yvsai.backend import server

        with (
            mock.patch.object(server, "find_binary", lambda: None),
            mock.patch.object(paths, "vendor_llama", lambda: None),
        ):
            _ok, sc = self.run_setup()
        self.assertEqual(len(sc.asked), 1)
        self.assertIn("/server install", self.said())

    def test_not_asked_after_a_setup_that_failed(self):
        sc = _Screen("Subscription")
        with mock.patch.object(SU, "_subscription", lambda a: False):
            SU.run(_App(sc))
        self.assertEqual(len(sc.asked), 1)
        self.assertEqual(self.installs, [])

    def test_a_failed_download_is_said(self):
        from yvsai.backend import embedder, server

        def boom(**kw):
            raise server.InstallError("sha256 abc is not the pinned def")

        with mock.patch.object(embedder, "install_embedder", boom):
            ok, _sc = self.run_setup("Install")
        self.assertTrue(ok)
        self.assertIn("not the pinned", self.said())

    def test_switched_off_asks_nothing(self):
        sc = _Screen("Subscription")
        app = _App(sc)
        app.settings = {"embeddings": False}
        with mock.patch.object(SU, "_subscription", lambda a: True):
            SU.run(app)
        self.assertEqual(len(sc.asked), 1)
