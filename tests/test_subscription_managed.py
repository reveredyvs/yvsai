"""A subscription served by a proxy this program downloads, runs and signs in
through.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import socket
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from tests.cliproxy_stub import Proxy, free_port
from yvsai import paths
from yvsai.backend import providers as prov
from yvsai.core import cliproxy as C
from yvsai.core import subscription as S


class FakeStore:
    """The keyring, in a dict: a test must never write the user's."""

    def __init__(self):
        self.d: dict[str, str] = {}

    def get(self, name):
        return self.d.get(name)

    def set(self, name, secret):
        self.d[name] = secret
        return "fake"

    def delete(self, name):
        self.d.pop(name, None)


def _tarball(extra=()) -> bytes:
    """Shaped like the real asset: the binary, its LICENSE and two READMEs and
    the example config, flat at the top."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, mode in (
            ("cli-proxy-api", b"#!/bin/sh\necho proxy\n", 0o755),
            ("LICENSE", b"MIT License\n", 0o644),
            ("README.md", b"readme\n", 0o644),
            ("config.example.yaml", b"port: 8317\n", 0o644),
            *extra,
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-sub-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.store = FakeStore()
        p = mock.patch.object(prov, "secrets", self.store)
        p.start()
        self.addCleanup(p.stop)


class ThePin(unittest.TestCase):
    def test_one_version_four_assets_each_with_a_hash(self):
        self.assertEqual(C.VERSION, "8.1.8")
        self.assertEqual(len(C.ASSETS), 4)
        for (system, arch), (name, sha) in C.ASSETS.items():
            self.assertIn(system, ("linux", "darwin"))
            self.assertIn(arch, ("x86_64", "arm64"))
            self.assertTrue(name.startswith(f"CLIProxyAPI_{C.VERSION}_"))
            self.assertEqual(len(sha), 64)

    def test_linux_takes_the_build_without_plugins(self):
        name, _ = C.asset_for("Linux", "x86_64")
        self.assertEqual(
            name, "CLIProxyAPI_8.1.8_linux_amd64_no-plugin.tar.gz"
        )
        name, _ = C.asset_for("Linux", "aarch64")
        self.assertEqual(
            name, "CLIProxyAPI_8.1.8_linux_aarch64_no-plugin.tar.gz"
        )

    def test_a_mac_takes_its_own_by_either_spelling(self):
        self.assertEqual(
            C.asset_for("Darwin", "arm64")[0],
            "CLIProxyAPI_8.1.8_darwin_aarch64.tar.gz",
        )
        self.assertEqual(
            C.asset_for("Darwin", "x86_64")[0],
            "CLIProxyAPI_8.1.8_darwin_amd64.tar.gz",
        )

    def test_a_machine_with_no_build_gets_none(self):
        self.assertIsNone(C.asset_for("Windows", "AMD64"))
        self.assertIsNone(C.asset_for("Linux", "s390x"))

    def test_the_url_is_the_release_asset(self):
        name, _ = C.asset_for("Linux", "x86_64")
        self.assertEqual(
            C.asset_url(name),
            "https://github.com/router-for-me/CLIProxyAPI/releases/download/"
            f"v8.1.8/{name}",
        )


class Installing(_Home):
    def setUp(self):
        super().setUp()
        self.blob = _tarball()
        saved = dict(C.ASSETS)
        self.addCleanup(lambda: (C.ASSETS.clear(), C.ASSETS.update(saved)))
        C.ASSETS[("linux", "x86_64")] = (
            "test.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )

    def fetch(self, url, on_hop=None):
        self.url = url
        return self.blob

    def test_the_binary_and_its_licence_land_under_bin(self):
        self.assertIsNone(C.installed())
        exe = C.install(fetch=self.fetch, system="Linux", machine="x86_64")
        self.assertEqual(
            exe, paths.bin_dir() / "subscription" / "cli-proxy-api"
        )
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertTrue((exe.parent / "LICENSE").is_file())
        self.assertFalse((exe.parent / "README.md").exists())
        self.assertEqual(C.installed(), exe)
        self.assertTrue(self.url.endswith("/test.tar.gz"))

    def test_a_hash_that_differs_installs_nothing(self):
        C.ASSETS[("linux", "x86_64")] = ("test.tar.gz", "0" * 64)
        with self.assertRaises(C.InstallError) as e:
            C.install(fetch=self.fetch, system="Linux", machine="x86_64")
        self.assertIn("sha256", str(e.exception))
        self.assertIsNone(C.installed())

    def test_a_link_for_the_binary_installs_nothing(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("cli-proxy-api")
            info.type = tarfile.SYMTYPE
            info.linkname = "/bin/sh"
            tf.addfile(info)
        self.blob = buf.getvalue()
        C.ASSETS[("linux", "x86_64")] = (
            "test.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )
        with self.assertRaises(C.InstallError):
            C.install(fetch=self.fetch, system="Linux", machine="x86_64")
        self.assertIsNone(C.installed())

    def test_an_asset_without_the_binary_installs_nothing(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("LICENSE")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"MIT"))
        self.blob = buf.getvalue()
        C.ASSETS[("linux", "x86_64")] = (
            "test.tar.gz",
            hashlib.sha256(self.blob).hexdigest(),
        )
        with self.assertRaises(C.InstallError):
            C.install(fetch=self.fetch, system="Linux", machine="x86_64")

    def test_no_build_for_the_machine_is_said(self):
        with self.assertRaises(C.InstallError) as e:
            C.install(fetch=self.fetch, system="Windows", machine="AMD64")
        self.assertIn("no build", str(e.exception))


class TheConfig(_Home):
    def test_keys_are_made_once_and_kept(self):
        a = C.keys(self.store)
        b = C.keys(self.store)
        self.assertEqual(a, b)
        key, pw = a
        self.assertGreaterEqual(len(key), 32)
        self.assertGreaterEqual(len(pw), 32)
        self.assertNotEqual(key, pw)
        # The api key is the provider's own key.
        self.assertEqual(self.store.get(C.PROVIDER), key)

    def test_it_listens_here_alone_with_the_key_and_no_panel(self):
        text = C.config_text("the-key")
        self.assertIn('host: "127.0.0.1"', text)
        self.assertIn(f"port: {C.PORT}", text)
        self.assertIn(f'"{paths.subscription_dir() / "auth"}"', text)
        self.assertIn('- "the-key"', text)
        self.assertIn("disable-control-panel: true", text)
        self.assertIn("allow-remote: false", text)
        self.assertIn("usage-statistics-enabled: false", text)
        # The management password never goes into the file.
        self.assertIn('secret-key: ""', text)

    def test_its_own_port_is_not_the_usual_one(self):
        # A proxy somebody runs by hand sits on 8317; this one must
        # never be taken for it, nor it for this one.
        self.assertNotEqual(C.PORT, 8317)
        self.assertEqual(C.base_url(), f"http://127.0.0.1:{C.PORT}/v1")

    def test_the_launch_carries_the_password_in_its_environment(self):
        argv, env = C.launch(self.store, exe=Path("/x/cli-proxy-api"))
        _, pw = C.keys(self.store)
        self.assertEqual(argv[0], "/x/cli-proxy-api")
        self.assertEqual(argv[1:], ["-config", str(C.config_path())])
        self.assertEqual(env["MANAGEMENT_PASSWORD"], pw)
        self.assertNotIn(pw, " ".join(argv))
        written = C.config_path().read_text()
        self.assertNotIn(pw, written)
        mode = stat.S_IMODE(paths.subscription_dir().stat().st_mode)
        self.assertEqual(mode, 0o700)
        self.assertEqual(stat.S_IMODE(C.config_path().stat().st_mode), 0o600)


class TheProvider(_Home):
    def test_install_registers_a_subscription_provider(self):
        reg = prov.Providers()
        p = C.register(reg, self.store)
        self.assertEqual(p.name, "subscription")
        self.assertEqual(p.base_url, C.base_url())
        self.assertEqual(p.kind, "subscription")
        self.assertEqual(p.key(), C.keys(self.store)[0])
        self.assertTrue(C.is_managed(p))

    def test_a_proxy_somebody_runs_by_hand_is_not_managed(self):
        reg = prov.Providers()
        p = reg.add("cliproxy", "http://127.0.0.1:8317/v1")
        self.assertFalse(C.is_managed(p))


class StartingWithArgvAndEnvironment(unittest.TestCase):
    """The managed proxy is started with an argument list and its own
    environment, never through a shell: the password would otherwise sit in a
    command string, and a path with a space would split."""

    def test_it_runs_the_list_and_hands_it_the_environment(self):
        port = free_port()
        out = Path(tempfile.mkdtemp()) / "env.txt"
        self.addCleanup(shutil.rmtree, out.parent, True)
        script = (
            "import os,sys,http.server as h\n"
            f"open({str(out)!r},'w').write(os.environ.get('MARK',''))\n"
            f"h.HTTPServer(('127.0.0.1',{port}),h.SimpleHTTPRequestHandler)"
            ".serve_forever()\n"
        )
        base = f"http://127.0.0.1:{port}/v1"
        env = dict(os.environ, MARK="from the launch")
        st = S.ensure(base, [sys.executable, "-c", script], env=env)
        self.addCleanup(S.forget)
        self.addCleanup(S.stop)
        self.assertTrue(st.running, st.error)
        self.assertTrue(st.ours)
        self.assertEqual(out.read_text(), "from the launch")


class _Live(_Home):
    def setUp(self):
        super().setUp()
        key, pw = C.keys(self.store)
        self.proxy = Proxy(api_key=key, password=pw)
        self.addCleanup(self.proxy.stop)
        self.m = C.Manager(self.proxy.origin, pw)


class TheModelsNeedTheKey(_Live):
    def test_the_list_is_read_with_the_key(self):
        base = self.proxy.origin + "/v1"
        self.assertEqual(S.models(base), [])
        self.assertEqual(
            S.models(base, key=C.keys(self.store)[0]),
            ["claude-opus-5", "gpt-6-astra"],
        )


class TheAccounts(_Live):
    def test_every_account_the_build_signs_in_is_named(self):
        words = {a.word for a in C.ACCOUNTS}
        self.assertEqual(
            words,
            {"claude", "chatgpt", "google", "grok", "kimi", "devin", "meta"},
        )
        self.assertEqual(C.account("anthropic").word, "claude")
        self.assertEqual(C.account("codex").word, "chatgpt")
        self.assertEqual(C.account("xai").word, "grok")
        self.assertIsNone(C.account("myspace"))

    def test_signed_in_accounts_are_read_off_the_proxy(self):
        self.assertEqual(self.m.accounts(), [])
        self.proxy.files.append(
            {
                "name": "claude-a@b.c.json",
                "provider": "claude",
                "email": "a@b.c",
                "status": "active",
                "disabled": False,
            }
        )
        got = self.m.accounts()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["email"], "a@b.c")

    def test_a_wrong_password_is_an_error_with_its_words(self):
        bad = C.Manager(self.proxy.origin, "nope")
        with self.assertRaises(C.ManageError) as e:
            bad.accounts()
        self.assertIn("invalid management key", str(e.exception))


class SigningIn(_Live):
    def test_the_link_asks_the_proxy_to_catch_the_return_itself(self):
        got = self.m.auth_url(C.account("claude"))
        self.assertTrue(got["url"].startswith("https://anthropic.example/"))
        self.assertTrue(self.proxy.webui[-1])
        self.assertEqual(self.m.status(got["state"]), "wait")

    def test_a_pasted_address_finishes_it(self):
        got = self.m.auth_url(C.account("claude"))
        pasted = f"http://localhost:54545/callback?code=c&state={got['state']}"
        self.m.callback(C.account("claude"), pasted)
        self.assertEqual(self.m.status(got["state"]), "ok")
        self.assertEqual(self.m.accounts()[0]["provider"], "claude")

    def test_the_proxys_refusals_come_back_in_its_words(self):
        self.m.auth_url(C.account("claude"))
        for pasted, words in (
            ("::nope", "invalid redirect_url"),
            ("http://localhost:54545/callback?code=c", "state is required"),
            (
                "http://localhost:54545/callback?code=c&state=other",
                "unknown or expired state",
            ),
        ):
            with self.subTest(pasted=pasted):
                with self.assertRaises(C.ManageError) as e:
                    self.m.callback(C.account("claude"), pasted)
                self.assertIn(words, str(e.exception))

    def test_a_device_account_carries_its_code(self):
        got = self.m.auth_url(C.account("kimi"))
        self.assertEqual(got.get("flow"), "device")
        self.assertEqual(got.get("user_code"), "2ZWR-B9AN")

    def test_signing_out_deletes_the_account(self):
        got = self.m.auth_url(C.account("claude"))
        self.m.callback(
            C.account("claude"),
            f"http://localhost:54545/callback?code=c&state={got['state']}",
        )
        name = self.m.accounts()[0]["name"]
        self.m.delete(name)
        self.assertEqual(self.m.accounts(), [])
        with self.assertRaises(C.ManageError) as e:
            self.m.delete(name)
        self.assertIn("auth file not found", str(e.exception))


class TheSignInWalk(_Live):
    """`login()` is the walk both doors share."""

    def test_a_paste_signs_in(self):
        opened = []

        def paste(prompt, done):
            state = next(iter(self.proxy.pending))
            return f"http://localhost:54545/callback?code=c&state={state}"

        res = C.login(
            self.m,
            C.account("claude"),
            open_browser=opened.append,
            paste=paste,
            poll=0.01,
        )
        self.assertTrue(res.ok, res.message)
        self.assertEqual(len(opened), 1)
        self.assertIn("you@example.com", res.message)

    def test_the_browser_here_finishes_it_without_a_paste(self):
        def paste(prompt, done):
            self.proxy.finish_in_browser("anthropic")
            done.wait(2)
            return ""

        res = C.login(
            self.m,
            C.account("claude"),
            open_browser=lambda link: True,
            paste=paste,
            poll=0.01,
        )
        self.assertTrue(res.ok, res.message)

    def test_nobody_pasting_and_nothing_returning_is_not_signed_in(self):
        res = C.login(
            self.m,
            C.account("claude"),
            open_browser=lambda link: True,
            paste=lambda prompt, done: None,
            poll=0.01,
        )
        self.assertFalse(res.ok)
        self.assertIn("not signed in", res.message)

    def test_a_device_account_shows_the_code_and_waits(self):
        shown = []

        def show(link):
            shown.append(link)
            self.proxy.finish_in_browser("kimi")
            return True

        res = C.login(
            self.m,
            C.account("kimi"),
            open_browser=show,
            paste=None,
            say=shown.append,
            poll=0.01,
            wait=2,
        )
        self.assertTrue(res.ok, res.message)
        self.assertTrue(any("2ZWR-B9AN" in s for s in shown))


class TheNamesSayWhatYouPayFor(_Home):
    def test_the_vendor_is_kept_off_the_list(self):
        facts = prov.model_facts(
            [
                {
                    "id": "claude-opus-5",
                    "object": "model",
                    "owned_by": "anthropic",
                }
            ]
        )
        self.assertEqual(facts["claude-opus-5"]["owner"], "anthropic")

    def test_a_subscription_model_reads_subscription_vendor_model(self):
        reg = prov.Providers()
        for name in ("subscription", "cliproxy"):
            p = reg.add(name, "http://127.0.0.1:9/v1")
            p.kind = "subscription"
            p.info["claude-opus-5"] = {"owner": "anthropic"}
            with self.subTest(name=name):
                self.assertEqual(
                    prov.model_label(p, "claude-opus-5"),
                    "subscription · anthropic · claude-opus-5",
                )

    def test_with_no_vendor_said_it_is_left_out(self):
        reg = prov.Providers()
        p = reg.add("subscription", "http://127.0.0.1:9/v1")
        p.kind = "subscription"
        self.assertEqual(prov.model_label(p, "m1"), "subscription · m1")

    def test_an_api_keeps_its_name(self):
        reg = prov.Providers()
        p = reg.add("deepseek", "https://api.deepseek.com/v1")
        p.kind = "api"
        p.info["deepseek-chat"] = {"owner": "deepseek"}
        self.assertEqual(
            prov.model_label(p, "deepseek-chat"), "deepseek:deepseek-chat"
        )


class TheTokensAreTheProgramsOwn(unittest.TestCase):
    """The accounts' tokens and the proxy's config sit in a folder nothing but
    the proxy and this program write."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = Path(tmp.name) / "u"
        fake.mkdir()
        for patch in (
            mock.patch.dict(
                os.environ,
                {"YVSAI_HOME": str(fake / ".yvsai"), "HOME": str(fake)},
            ),
            mock.patch.object(Path, "home", lambda: fake),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_folder_is_protected(self):
        from yvsai.tools import permissions

        self.assertIn(
            str(paths.subscription_dir()), permissions.protected_dirs()
        )
        for p in (
            paths.subscription_dir() / "auth" / "claude-a.json",
            paths.subscription_dir() / "config.yaml",
        ):
            with self.subTest(path=str(p)):
                self.assertTrue(
                    permissions.tool_hardline(
                        "write_file", {"path": str(p), "content": "x"}
                    )
                )

    def test_a_shell_write_there_is_refused_under_yolo(self):
        from yvsai.tools import permissions

        a = permissions.Approvals()
        a.session_mode, a.session_yolo = "yolo", True
        v = a.check("cp x ~/.yvsai/subscription/auth/claude-a.json")
        self.assertFalse(v.allowed)
        self.assertFalse(getattr(v, "needs_prompt", False))


if __name__ == "__main__":
    unittest.main()


class _Screen:
    """The terminal's card and prompts, scripted."""

    def __init__(self, answer="sign in", pasted=None, then=()):
        self.answer = answer
        self.pasted = pasted
        self.then = list(then)
        self.asked = []
        self.opened = []

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        if len(self.asked) == 1:
            a = self.answer
        else:
            a = self.then.pop(0) if self.then else ""
        return [([a] if a else [], "")]

    def open_link(self, link):
        self.opened.append(link)
        return True

    def ask_secret(self, prompt, done=None):
        return self.pasted() if callable(self.pasted) else self.pasted


class _CmdApp:
    def __init__(self, screen):
        from yvsai.ui import theme

        self.t = theme.get(theme.DEFAULT)
        self.screen = screen
        self.settings = {}
        self.remote = None
        self.lines = []

    def cmd(self, line):
        self.lines.append(line)
        return True


class TheCommand(_Live):
    def setUp(self):
        super().setUp()
        from yvsai.commands import load
        from yvsai.ui import render

        load()
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        p1 = mock.patch.object(C, "PORT", self.proxy.port)
        p2 = mock.patch.object(prov, "providers", prov.Providers())
        p3 = mock.patch.object(
            C, "ensure", lambda store=None: S.State(running=True)
        )
        p4 = mock.patch.dict(os.environ, {"DISPLAY": ":99"})
        for p in (p1, p2, p3, p4):
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, arg, screen):
        import re

        from yvsai.commands import model

        self.app = _CmdApp(screen)
        model.cmd_subscription(self.app, arg)
        return re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def installed(self):
        p = mock.patch.object(C, "installed", lambda: Path("/x/cli-proxy-api"))
        p.start()
        self.addCleanup(p.stop)

    def paste_for(self, word="anthropic"):
        def pasted():
            state = next(s for s, w in self.proxy.pending.items() if w == word)
            return f"http://localhost:54545/callback?code=c&state={state}"

        return pasted

    def test_signing_in_says_whose_client_it_is_first(self):
        self.installed()
        sc = _Screen(answer="cancel")
        out = self.run_cmd("login claude", sc)
        self.assertEqual(len(sc.asked), 1)
        words = sc.asked[0].question
        self.assertIn("Claude", words)
        self.assertIn("did not make", words)
        self.assertIn("refuse", words)
        self.assertNotIn("CLIProxyAPI", words)
        self.assertEqual(sc.opened, [])
        self.assertIn("not signed in", out)

    def test_not_set_up_the_same_card_says_what_it_downloads(self):
        sc = _Screen(answer="cancel")
        self.run_cmd("login claude", sc)
        words = sc.asked[0].question
        self.assertIn("downloads", words)
        self.assertIn("CLIProxyAPI 8.1.8", words)
        self.assertIsNone(C.installed())

    def test_a_yes_and_a_paste_sign_in_and_list_the_models(self):
        self.installed()
        sc = _Screen(answer="sign in", pasted=self.paste_for())
        out = self.run_cmd("login claude", sc)
        self.assertEqual(len(sc.opened), 1)
        self.assertIn("you@example.com", out)
        p = prov.providers.items["subscription"]
        self.assertIn("claude-opus-5", p.models)
        self.assertEqual(
            prov.model_label(p, "claude-opus-5"),
            "subscription · anthropic · claude-opus-5",
        )

    def test_a_sign_in_is_rail_rows_and_the_link_is_its_host(self):
        self.installed()
        sc = _Screen(answer="sign in", pasted=self.paste_for())
        out = self.run_cmd("login claude", sc)
        rows = [ln for ln in out.splitlines() if "┆" in ln]
        said = "\n".join(rows)
        # The band's verb column is seven cells, so every verb fits it.
        for word in ("Plan", "Browser", "Account"):
            self.assertIn(f" {word} ", said)
        self.assertIn("anthropic.example", said)
        self.assertIn("2 models", said)
        self.assertNotIn("state=", out)
        self.assertNotIn("the sign-in link", out)

    def test_with_no_browser_here_the_link_is_printed_whole(self):
        from yvsai.mcp import oauth

        self.installed()
        sc = _Screen(answer="sign in", pasted=self.paste_for())
        with mock.patch.object(oauth, "browser_here", lambda: False):
            out = self.run_cmd("login claude", sc)
        self.assertEqual(sc.opened, [])
        self.assertIn("https://anthropic.example/authorize?state=", out)

    def test_a_download_inside_a_sign_in_does_not_say_to_sign_in(self):
        p = mock.patch.object(C, "install", lambda **k: None)
        p.start()
        self.addCleanup(p.stop)
        sc = _Screen(answer="sign in", pasted=self.paste_for())
        out = self.run_cmd("login claude", sc)
        self.assertIn(" Install ", out)
        self.assertNotIn("/subscription login", out)

    def test_a_sign_in_offers_the_plans_own_models_and_switches(self):
        self.installed()
        sc = _Screen(
            answer="sign in", pasted=self.paste_for(), then=["claude-opus-5"]
        )
        self.run_cmd("login claude", sc)
        self.assertEqual(len(sc.asked), 2)
        self.assertEqual(sc.asked[1].options[0].label, "claude-opus-5")
        self.assertEqual(self.app.lines, ["/model subscription:claude-opus-5"])

    def test_an_account_it_does_not_know_lists_the_ones_it_does(self):
        out = self.run_cmd("login myspace", _Screen())
        self.assertIn("myspace", out)
        for word in ("claude", "chatgpt", "google", "grok", "kimi"):
            self.assertIn(word, out)

    def test_bare_it_shows_every_account_and_who_is_signed_in(self):
        self.installed()
        self.proxy.files.append(
            {
                "name": "claude-a@b.c.json",
                "provider": "claude",
                "email": "a@b.c",
                "status": "active",
                "disabled": False,
            }
        )
        out = self.run_cmd("", None)
        self.assertIn("a@b.c", out)
        for label in ("Claude", "ChatGPT", "Google (Antigravity)", "Grok"):
            self.assertIn(label, out)
        self.assertIn("/subscription login", out)
        self.assertNotIn("CLIProxyAPI", out)

    def test_bare_when_not_set_up_it_says_how(self):
        out = self.run_cmd("", None)
        self.assertIn("/subscription install", out)
        self.assertIn("Claude", out)

    def test_signing_out_removes_the_account(self):
        self.installed()
        self.proxy.files.append(
            {
                "name": "claude-a@b.c.json",
                "provider": "claude",
                "email": "a@b.c",
                "status": "active",
                "disabled": False,
            }
        )
        out = self.run_cmd("logout claude", None)
        self.assertIn("signed out of Claude", out)
        self.assertEqual(self.proxy.files, [])

    def test_install_registers_the_provider(self):
        blob = _tarball()
        saved = dict(C.ASSETS)
        self.addCleanup(lambda: (C.ASSETS.clear(), C.ASSETS.update(saved)))
        key = (
            __import__("platform").system().lower(),
            C._ARCH[__import__("platform").machine().lower()],
        )
        C.ASSETS[key] = ("t.tar.gz", hashlib.sha256(blob).hexdigest())
        with mock.patch.object(
            __import__("yvsai.core.fetching", fromlist=["x"]),
            "download",
            lambda url, on_hop=None: blob,
        ):
            out = self.run_cmd("install", None)
        self.assertIsNotNone(C.installed())
        self.assertIn("subscription", prov.providers.items)
        self.assertIn("/subscription login", out)


class TheSessionStartsItOnUse(_Home):
    def test_switching_to_it_starts_the_managed_proxy(self):
        from yvsai.core.session import Session

        calls = []
        said = []
        fake = mock.Mock()
        fake.settings = {"subscription_url": "http://127.0.0.1:8317/v1"}
        fake._boot_say = lambda say, text, held=False: said.append(text)
        reg = prov.Providers()
        p = C.register(reg, self.store)
        with (
            mock.patch.object(
                C,
                "ensure",
                lambda store=None: (
                    calls.append(1) or S.State(running=True, ours=True)
                ),
            ),
            mock.patch.object(S, "state", lambda base="": S.State()),
        ):
            ok = Session.ensure_subscription(fake, p)
        self.assertTrue(ok)
        self.assertEqual(calls, [1])

    def test_a_failed_start_says_why(self):
        from yvsai.core.session import Session

        said = []
        fake = mock.Mock()
        fake.settings = {}
        fake._boot_say = lambda say, text, held=False: said.append(text)
        p = C.register(prov.Providers(), self.store)
        with (
            mock.patch.object(
                C, "ensure", lambda store=None: S.State(error="it broke")
            ),
            mock.patch.object(S, "state", lambda base="": S.State()),
        ):
            ok = Session.ensure_subscription(fake, p)
        self.assertFalse(ok)
        self.assertIn("it broke", " ".join(said))


class TheNameIsDrawnEverywhereAModelIs(_Home):
    """The picker, the listing, the tabs and the status line all name a
    subscription model by plan and vendor; what a pick composes stays
    `provider:model`, which `resolve_choice` reads."""

    def setUp(self):
        super().setUp()
        self.reg = prov.Providers()
        p = self.reg.add("cliproxy", "http://127.0.0.1:8317/v1")
        p.kind = "subscription"
        p.models = ["claude-opus-5"]
        p.model = "claude-opus-5"
        p.info["claude-opus-5"] = {"owner": "anthropic"}
        self.p = p
        self.want = "subscription · anthropic · claude-opus-5"

    def test_the_picker_rows(self):
        from yvsai.commands import model

        app = mock.Mock(models=[], model=None, remote=self.p)
        with mock.patch.object(
            model, "_providers", lambda: {"cliproxy": self.p}
        ):
            items = model._models(app)
        row = next(i for i in items if "claude-opus-5" in i.value)
        self.assertEqual(row.value, "cliproxy:claude-opus-5")
        self.assertIn(self.want, row.label)
        self.assertNotIn("cliproxy", row.label)

    def test_the_printed_listing(self):
        from yvsai.commands import model

        lines = model.render_choices(
            [], {"cliproxy": self.p}, "cliproxy", None
        )
        self.assertTrue(any(self.want in ln for ln in lines), lines)

    def test_the_status_line(self):
        from yvsai.ui import status

        app = mock.Mock(remote=self.p, model=None)
        self.assertEqual(status.model_name(app), self.want)
        self.assertIn(
            "model = model_name(app)",
            __import__("inspect").getsource(status.toolbar),
        )


class WhoHoldsThePort(unittest.TestCase):
    def listen(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def test_nobody_there_is_no_objection(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.assertEqual(C.check_holder(port), "")

    def test_another_program_of_mine_is_not_the_proxy(self):
        port = self.listen()
        with mock.patch.object(
            C, "installed", lambda: Path("/nonexistent/cli-proxy-api")
        ):
            why = C.check_holder(port)
        self.assertIn(str(port), why)
        self.assertIn("not the subscription", why)

    def mine(self, cmdline):
        port = self.listen()
        me = Path(os.path.realpath(sys.executable))
        ps = [
            mock.patch.object(C, "installed", lambda: me),
            mock.patch.object(C, "_cmdline_of", lambda pid: cmdline(me)),
        ]
        for x in ps:
            x.start()
            self.addCleanup(x.stop)
        return port

    def test_the_installed_program_run_as_this_program_runs_it_is(self):
        port = self.mine(lambda me: [str(me), "-config", str(C.config_path())])
        self.assertEqual(C.check_holder(port), "")

    def test_the_installed_program_run_with_another_config_is_not(self):
        port = self.mine(lambda me: [str(me), "-config", "/tmp/other.yaml"])
        self.assertIn("not the subscription", C.check_holder(port))

    def test_lsof_seeing_nobody_while_something_answers_cannot_tell(self):
        port = self.listen()
        with (
            mock.patch.object(C, "_listeners", lambda port: None),
            mock.patch.object(C, "_lsof_holders", lambda text: []),
        ):
            self.assertIn("cannot tell", C.check_holder(port))

    def test_proc_seeing_nobody_while_something_answers_cannot_tell(self):
        port = self.listen()
        with mock.patch.object(C, "_listening", lambda table, port: []):
            self.assertIn("cannot tell", C.check_holder(port))

    def test_another_users_listener_is_refused_by_its_uid(self):
        port = 8327
        line = (
            "  0: 0100007F:2087 00000000:0000 0A 00000000:00000000 "
            "00:00000000 00000000  4242        0 999999 1 0 100 0 0 10 0\n"
        )
        table = "  sl  local_address rem_address   st ...\n" + line
        found = C._listening(table, port)
        self.assertEqual(found, [(4242, "999999")])
        with mock.patch.object(C, "_holders", lambda port: [(4242, None)]):
            why = C.check_holder(port)
        self.assertIn("another user", why)

    def test_lsof_answers_where_there_is_no_proc(self):
        """A Mac has no /proc and ships lsof; its `-F` lines are a pid then a
        uid per process."""
        self.assertEqual(
            C._lsof_holders("p501\nu501\nf6\np77\nu0\nf3\n"),
            [(501, 501), (0, 77)],
        )

    def test_without_proc_lsof_is_asked_and_a_free_port_is_free(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with mock.patch.object(C, "_listeners", lambda port: None):
            self.assertEqual(C.check_holder(port), "")

    def test_without_proc_or_lsof_it_says_it_cannot_tell(self):
        with (
            mock.patch.object(C, "_listeners", lambda port: None),
            mock.patch.object(C.shutil, "which", lambda name: None),
        ):
            self.assertIn("cannot tell", C.check_holder(8327))

    @unittest.skipUnless(shutil.which("lsof"), "needs lsof")
    def test_without_proc_lsof_names_a_listener_of_mine(self):
        port = self.listen()
        with (
            mock.patch.object(C, "_listeners", lambda port: None),
            mock.patch.object(
                C, "installed", lambda: Path("/nonexistent/cli-proxy-api")
            ),
        ):
            self.assertIn("not the subscription", C.check_holder(port))


class EnsureAsksWhoHoldsThePort(_Home):
    def test_a_squatter_is_refused_and_nothing_is_started(self):
        started = []
        with (
            mock.patch.object(
                C, "check_holder", lambda port=None: "port 8327 is held by x"
            ),
            mock.patch.object(
                C, "installed", lambda: Path("/x/cli-proxy-api")
            ),
            mock.patch.object(
                S, "ensure", lambda *a, **k: started.append(1) or S.State()
            ),
        ):
            st = C.ensure(self.store)
        self.assertFalse(st.running)
        self.assertIn("held by x", st.error)
        self.assertEqual(started, [])

    def test_a_squatter_that_won_the_race_is_refused_after_the_start(self):
        said = iter(["", "port 8327 is held by x"])
        stopped = []
        with (
            mock.patch.object(C, "check_holder", lambda port=None: next(said)),
            mock.patch.object(
                C, "installed", lambda: Path("/x/cli-proxy-api")
            ),
            mock.patch.object(
                S, "ensure", lambda *a, **k: S.State(running=True, ours=True)
            ),
            mock.patch.object(S, "stop", lambda: stopped.append(1) or True),
        ):
            st = C.ensure(self.store)
        self.assertFalse(st.running)
        self.assertIn("held by x", st.error)
        self.assertEqual(stopped, [1])

    def test_the_session_does_not_adopt_one_unasked(self):
        from yvsai.core.session import Session

        said = []
        fake = mock.Mock()
        fake.settings = {}
        fake._boot_say = lambda say, text, held=False: said.append(text)
        p = C.register(prov.Providers(), self.store)
        with (
            mock.patch.object(
                S, "state", lambda base="": S.State(running=True)
            ),
            mock.patch.object(
                C,
                "ensure",
                lambda store=None: S.State(error="port 8327 is held by x"),
            ),
        ):
            ok = Session.ensure_subscription(fake, p)
        self.assertFalse(ok)
        self.assertIn("held by x", " ".join(said))


class TheOldVerbsAskWhoHoldsThePortToo(_Home):
    """`status` and `models` send the key; on the managed proxy they ask the
    kernel first, as a start does (the advisor's review of a4)."""

    def setUp(self):
        super().setUp()
        from yvsai.ui import render

        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.sent = []
        for target, name, value in (
            (prov, "providers", prov.Providers()),
            (C, "installed", lambda: Path("/x/cli-proxy-api")),
            (C, "check_holder", lambda port=None: "port 8327 is held by x"),
            (S, "state", lambda base="": S.State(running=True)),
            (
                S,
                "models",
                lambda base, timeout=5.0, key="": self.sent.append(key) or [],
            ),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_verb(self, verb):
        from yvsai.commands import model

        app = _CmdApp(None)
        app.remote = C.register(prov.providers, self.store)
        model.cmd_subscription(app, verb)
        return self.buf.getvalue()

    def test_status(self):
        out = self.run_verb("status")
        self.assertIn("held by x", out)
        self.assertEqual(self.sent, [])

    def test_models(self):
        out = self.run_verb("models")
        self.assertIn("held by x", out)
        self.assertEqual(self.sent, [])
