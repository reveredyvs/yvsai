"""`/provider`, `/server` and `/subscription` on the picker kit."""

from __future__ import annotations

import io
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press, wait_for
from yvsai import commands
from yvsai.backend import providers as prov
from yvsai.backend.providers import Provider
from yvsai.commands import model as M
from yvsai.ui import dialog as D
from yvsai.ui import render, theme
from yvsai.ui.render import visible_len

commands.load()


class _Secrets:
    """The key store, stood in: nothing here may touch the OS keyring."""

    def __init__(self, have=()):
        self.have = set(have)

    def get(self, name):
        return "sk-test-123456" if name in self.have else None

    def source_of(self, name):
        return "keyring: Fake" if name in self.have else "not set"

    def backend(self):
        return "keyring: Fake"


def _deepseek():
    return Provider(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        models=["deepseek-chat", "deepseek-reasoner"],
    )


def _router():
    return Provider(
        name="router",
        base_url="https://openrouter.ai/api/v1",
        model="a/b",
        extra_body={"provider": {"sort": "price"}},
    )


class _On(Rig):
    COLS, ROWS = 120, 34

    def app(self, **kw):
        base = dict(
            settings={},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
            models=[],
            model=None,
        )
        base.update(kw)
        return NS(**base)

    def text(self) -> str:
        return "\n".join(self.grid())

    def top(self) -> str:
        """The dialog's top rule: the first row holding its corner."""
        return next(r for r in self.grid() if "┌╴" in r)

    def labels(self) -> list[str]:
        return [r.label for r in self.sc.dialog.rows()]

    def to(self, key: str) -> None:
        self.sc.dialog._land_on(key)


# -- /provider -------------------------------------------------------------


class _Providers(_On):
    active = "deepseek"

    def setUp(self):
        super().setUp()
        self.items = {"deepseek": _deepseek(), "router": _router()}
        for target, name, value in (
            (prov.providers, "items", self.items),
            (prov.providers, "active", self.active),
            (prov, "secrets", _Secrets(have=("deepseek",))),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def open(self, **kw):
        remote = self.items.get(self.active) if self.active else None
        kw.setdefault("remote", remote)
        M.cmd_provider(self.app(**kw), "")
        self.assertTrue(self.sc.dialog.is_open)
        return self.grid()


class TheProviderList(_Providers):
    def test_bare_opens_the_list_in_words(self):
        rows = self.open()
        top = self.top()
        self.assertIn("Providers", top)
        self.assertIn("2 providers", top)
        self.row_with(rows, "Search providers…")
        for label in (
            "deepseek",
            "router",
            "Local server",
            "Another endpoint…",
        ):
            self.row_with(rows, label)
        # The command word is not the title (`mcp-BEFORE`'s look).
        self.assertNotIn("╴provider╶", top)

    def test_the_one_in_use_is_checked_and_highlighted(self):
        rows = self.open()
        line = self.row_with(rows, "❯ deepseek")
        self.assertIn("✓", line)
        self.assertNotIn("✓", self.row_with(rows, "router"))
        self.assertNotIn("✓", self.row_with(rows, "Local server"))

    def test_a_row_says_what_it_is_and_what_it_runs(self):
        rows = self.open()
        self.assertIn("deepseek-chat", self.row_with(rows, "❯ deepseek"))
        self.assertIn("API", self.row_with(rows, "❯ deepseek"))

    def test_local_is_checked_when_nothing_hosted_is_in_use(self):
        # `go_local` clears `active`: the two say the same thing.
        with mock.patch.object(prov.providers, "active", None):
            rows = self.open(remote=None)
        self.assertIn("✓", self.row_with(rows, "❯ Local server"))
        self.assertNotIn("✓", self.row_with(rows, "deepseek"))

    def test_local_server_is_one_press(self):
        self.open()
        self.to("local")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/provider use local"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_with_none_configured_it_still_opens_to_add_one(self):
        self.items.clear()
        rows = self.open(remote=None)
        self.row_with(rows, "Another endpoint…")
        self.row_with(rows, "Local server")


class AProvidersPage(_Providers):
    def page(self, name="deepseek"):
        self.open()
        self.to(name)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        return self.grid()

    def test_enter_opens_its_page(self):
        rows = self.page()
        self.assertIn("Providers › deepseek", self.top())
        self.assertIn(
            "https://api.deepseek.com/v1", self.row_with(rows, "Address")
        )
        self.assertIn("set", self.row_with(rows, "Key"))
        self.assertIn("deepseek-chat", self.row_with(rows, "Model"))
        self.assertIn("2", self.row_with(rows, "Models"))
        for act in (
            "Use",
            "Test",
            "Set key…",
            "Refresh models",
            "Remove…",
            "Back",
        ):
            self.row_with(rows, act)
        self.row_with(rows, "Esc to go back")

    def test_the_key_is_never_drawn(self):
        self.page()
        self.assertIn("keyring", self.row_with(self.grid(), "Key"))
        self.assertNotIn("sk-test", self.text())
        self.assertNotIn("123456", self.text())

    def test_a_price_and_a_window_where_they_are_known(self):
        p = self.items["deepseek"]
        p.info = {"deepseek-chat": {"ctx": 131072, "in": 3e-7, "out": 1.2e-6}}
        rows = self.page()
        self.assertIn("128k", self.row_with(rows, "Window"))
        self.assertIn("per million", self.row_with(rows, "Price"))

    def test_use_is_the_first_action(self):
        self.page()
        self.assertEqual(self.sc.dialog.current().label, "Use")

    def test_a_key_not_set_says_so(self):
        rows = self.page("router")
        self.assertIn("not set", self.row_with(rows, "Key"))

    def test_esc_comes_back_to_the_same_row(self):
        self.page("router")
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ router")

    def test_right_opens_the_page_too(self):
        self.open()
        self.to("router")
        press(self.sc, "right")
        self.assertIn("Providers › router", self.top())
        self.assertEqual(self.sent, [])

    def act(self, key, name="deepseek"):
        self.page(name)
        self.to(key)
        press(self.sc, "enter")

    def test_use(self):
        self.act("use", "router")
        self.assertEqual(self.sent, ["/provider use router"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_test_stays_open(self):
        self.act("test")
        self.assertEqual(self.sent, ["/provider test deepseek"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_set_key(self):
        # Asked on the hidden card in place, never as a line the trace
        # keeps; what follows is
        # test_dialog_gaps.TheKeyRowAsksOnTheCard.
        from yvsai.ui.screen import CANCELLED

        asked: list = []
        self.open(ask_secret=lambda *a: asked.append(a) or CANCELLED)
        self.to("deepseek")
        press(self.sc, "enter")
        self.to("key")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: asked))
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_refresh_models(self):
        with mock.patch.object(
            prov.Providers, "model_entries", staticmethod(lambda _p: [])
        ):
            self.act("models")
            self.assertTrue(
                wait_for(lambda: "listed no models" in self.text())
            )
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_remove_closes(self):
        self.act("rm")
        self.assertEqual(self.sent, ["/provider rm deepseek"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_back(self):
        self.act(D.BACK)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.depth(), 1)


class ItsRouting(_Providers):
    def routing(self):
        self.open()
        self.to("router")
        press(self.sc, "enter")
        self.to("routing")
        press(self.sc, "enter")
        return self.grid()

    def test_offered_where_routing_means_something(self):
        self.open()
        self.to("deepseek")
        press(self.sc, "enter")
        self.assertNotIn("Routing", self.text())
        press(self.sc, "escape")
        self.to("router")
        press(self.sc, "enter")
        self.row_with(self.grid(), "Routing")

    def test_the_routing_page(self):
        rows = self.routing()
        self.assertIn("Providers › router › Routing", self.top())
        self.assertIn("price", self.row_with(rows, "Sort"))
        for label in (
            "Data collection",
            "Allow fallbacks",
            "Require parameters",
            "Zero data retention",
            "Order",
            "Only",
            "Ignore",
            "Quantizations",
        ):
            self.row_with(rows, label)

    def test_a_choice_steps_as_the_typed_line(self):
        self.routing()
        self.to("sort")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/provider route router sort throughput"])

    def test_unset_is_the_line_with_no_value(self):
        self.routing()
        self.to("sort")
        press(self.sc, "left")
        self.assertEqual(self.sent, ["/provider route router sort"])

    def test_zero_data_retention_switches(self):
        self.routing()
        self.to("zdr")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/provider route router zdr on"])

    def test_a_list_is_written_in(self):
        self.routing()
        self.to("order")
        press(self.sc, "enter", "a, b", "enter")
        self.assertEqual(self.sent, ["/provider route router order a, b"])


class AddingAProvider(_Providers):
    def field(self):
        self.open()
        self.to("add")
        press(self.sc, "enter")
        return self.grid()

    def test_add_opens_a_field(self):
        rows = self.field()
        self.assertIn("Add provider", self.top())
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.row_with(rows, "Tab to complete")

    def test_it_completes_over_the_presets(self):
        self.field()
        press(self.sc, "op")
        rows = self.grid()
        self.assertIn(
            "https://api.openai.com/v1", self.row_with(rows, "openai")
        )
        self.assertIn("openrouter.ai", self.row_with(rows, "openrouter"))

    def test_a_preset_already_added_is_not_offered(self):
        self.field()
        press(self.sc, "deep")
        # deepseek is added; DeepInfra, a preset since the twenty, is
        # not.
        self.assertNotIn(
            "deepseek", [n for n, _u in self.sc.dialog._completions()]
        )

    def added(self, typed: list[str]) -> None:
        """Typed into the field and added in place: its page opens and no line
        is sent (test_dialog_gaps.AnotherEndpointIsAddedInPlace)."""
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        with mock.patch.object(prov.providers, "save", lambda: None):
            self.field()
            press(self.sc, *typed)
            self.assertTrue(
                wait_for(lambda: self.sc.dialog.page.kind == D.DETAIL)
            )
        self.assertEqual(self.sent, [])

    def test_tab_takes_it_and_enter_adds_it(self):
        self.added(["gro", "tab", "enter"])
        self.assertEqual(self.sc.dialog.page.title, "groq")
        self.assertEqual(self.items["groq"].base_url, prov.KNOWN["groq"])

    def test_a_name_and_an_address(self):
        self.added(["mine https://example.test/v1", "enter"])
        self.assertEqual(self.sc.dialog.page.title, "mine")
        self.assertEqual(
            self.items["mine"].base_url, "https://example.test/v1"
        )

    def test_nothing_typed_sends_nothing_and_says_why(self):
        self.field()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.row_with(self.grid(), "✗ type a provider's name")

    def test_esc_goes_back_to_the_list(self):
        self.field()
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ Another endpoint…")


class ANameFromOutside(_Providers):
    """providers.json is a file a user edits: a name can hold anything, and
    what is drawn is one printable line while the line sent is the name itself.
    """

    def test_drawn_on_one_line_composed_from_its_key(self):
        odd = "evil\x1b[31m\nname"
        self.items[odd] = Provider(name=odd, base_url="https://e.test/v1")
        self.open()
        row = next(r for r in self.sc.dialog.rows() if r.key == odd)
        self.assertNotIn("\x1b", row.label)
        self.assertNotIn("\n", row.label)
        self.to(odd)
        press(self.sc, "enter")
        self.to("use")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/provider use {odd}"])


class TheProviderWithNoScreen(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        for target, name, value in (
            (prov.providers, "items", {"deepseek": _deepseek()}),
            (prov.providers, "active", "deepseek"),
            (prov, "secrets", _Secrets()),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_a_child_prints_the_list(self):
        app = NS(t=theme.get("fool", "night"), settings={}, remote=None)
        M.cmd_provider(app, "")
        said = self.out.getvalue()
        self.assertIn("deepseek", said)
        self.assertIn("secrets:", said)

    def test_the_phone_gets_the_panel_and_never_the_dialog(self):
        opened, shown = [], []
        screen = NS(
            dialog=NS(open=opened.append),
            show_aside=lambda title, *a, **k: shown.append(title),
        )
        app = NS(
            t=theme.get("fool", "night"),
            settings={},
            remote=None,
            screen=screen,
            _no_dialog=True,
        )
        M.cmd_provider(app, "")
        self.assertEqual(opened, [])
        self.assertEqual(shown, ["providers"])


# -- /server ---------------------------------------------------------------


def _srv(running=True, **kw):
    from yvsai.backend.models import Model
    from yvsai.backend.server import ServerState

    loaded = Model(Path("/m/qwen3-8b.gguf"), "qwen3-8b", 5 * 2**30)
    state = ServerState(
        running=running,
        port=8080,
        pid=4242 if running else None,
        loaded_model=loaded if running else None,
        **kw,
    )
    return NS(state=state, logfile=Path("/logs/server.log"))


class _Server(_On):
    def setUp(self):
        super().setUp()
        for target, value in (
            ("yvsai.backend.server.installed_flavour", lambda: "cuda-13"),
            ("yvsai.backend.server.installed_build", lambda: "b12631"),
            ("yvsai.backend.embedder.shipped", lambda: None),
            ("yvsai.backend.embedder.installed", lambda: False),
        ):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def open(self, srv=None, **kw):
        kw.setdefault("srv", srv or _srv())
        kw.setdefault("model", NS(name="qwen3-8b"))
        self.app_ = self.app(**kw)
        M.cmd_server(self.app_, "")
        self.assertTrue(self.sc.dialog.is_open)
        return self.grid()


class TheServer(_Server):
    def test_bare_opens_its_state_and_acts_in_words(self):
        rows = self.open()
        top = self.top()
        self.assertIn("Server", top)
        self.assertIn("running", top)
        self.assertNotIn("╴server╶", top)
        self.row_with(rows, "Search the server's actions…")
        status = self.row_with(rows, "Status")
        for word in ("running", "8080", "qwen3-8b"):
            self.assertIn(word, status)
        for label in (
            "Restart",
            "Stop",
            "Install the best build…",
            "Install a build",
            "Install the embedding model…",
            "Kill every llama-server…",
        ):
            self.row_with(rows, label)

    def test_not_running_says_so(self):
        rows = self.open(_srv(running=False), model=None)
        self.assertIn("not running", self.top())
        self.assertIn("not running", self.row_with(rows, "Status"))

    def test_the_status_page(self):
        self.open(_srv(port_note="8080 was taken", port_holder="python3"))
        self.to("status")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        rows = self.grid()
        self.assertIn("Server › Status", self.top())
        state = self.row_with(rows, "State")
        self.assertIn("8080", state)
        self.assertIn("4242", state)
        self.assertIn("qwen3-8b", self.row_with(rows, "Model"))
        self.assertIn("/logs/server.log", self.row_with(rows, "Log"))
        self.assertIn("8080 was taken", self.row_with(rows, "Port"))
        build = self.row_with(rows, "Build")
        self.assertIn("cuda-13", build)
        self.row_with(rows, "Back")

    def test_no_build_says_how_to_get_one(self):
        with (
            mock.patch("yvsai.backend.server.installed_build", lambda: None),
            mock.patch("yvsai.backend.server.installed_flavour", lambda: ""),
        ):
            self.open()
            self.to("status")
            press(self.sc, "enter")
            build = self.row_with(self.grid(), "Build")
        self.assertIn("none installed", build)

    def act(self, key, **kw):
        self.open(**kw)
        self.to(key)
        press(self.sc, "enter")

    def test_restart_and_stop_are_their_own_typed_lines(self):
        self.act("restart")
        self.assertEqual(self.sent, ["/restart"])
        self.assertFalse(self.sc.dialog.is_open)
        self.act("stop")
        self.assertEqual(self.sent[-1], "/stop")

    def test_restart_with_no_local_model_is_off(self):
        self.act("restart", model=None)
        self.assertEqual(self.sent, [])
        self.assertIn("no local model", self.row_with(self.grid(), "Restart"))

    def test_stop_with_nothing_running_is_off(self):
        self.act("stop", srv=_srv(running=False))
        self.assertEqual(self.sent, [])
        self.assertIn("not running", self.row_with(self.grid(), "Stop"))

    def test_install_the_best_build(self):
        self.act("install")
        self.assertEqual(self.sent, ["/server install"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_named_build_is_chosen_from_its_list(self):
        self.act("build")
        self.assertEqual(self.sent, [])
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertTrue(any(lb.startswith("vulkan") for lb in labels), labels)
        self.assertTrue(
            any("cuda-13" in lb and "installed" in lb for lb in labels), labels
        )
        press(self.sc, "vulkan", "enter")
        self.assertEqual(self.sent, ["/server install vulkan"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_embedding_model(self):
        self.act("embedder")
        self.assertEqual(self.sent, ["/server install embedder"])

    def test_a_shipped_embedding_model_is_off(self):
        with mock.patch(
            "yvsai.backend.embedder.shipped", lambda: Path("/v/m.gguf")
        ):
            self.act("embedder")
        self.assertEqual(self.sent, [])
        self.assertIn(
            "ships with",
            self.row_with(self.grid(), "Install the embedding model…"),
        )

    def test_kill_is_asked_first(self):
        self.open()
        press(self.sc, "kill", "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        self.assertIn("did not start", self.sc._ask[0].question)
        self.sc._resolve_ask([([D.KEEP], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.sent, [])


class TheServerWithNoScreen(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def test_a_child_prints_the_status(self):
        app = NS(t=theme.get("fool", "night"), settings={}, srv=_srv())
        M.cmd_server(app, "")
        self.assertIn("running=True port=8080 pid=4242", self.out.getvalue())

    def test_the_phone_prints_and_opens_nothing(self):
        opened = []
        app = NS(
            t=theme.get("fool", "night"),
            settings={},
            srv=_srv(),
            screen=NS(dialog=NS(open=opened.append)),
            _no_dialog=True,
        )
        M.cmd_server(app, "")
        self.assertEqual(opened, [])
        self.assertIn("running=True", self.out.getvalue())


# -- /subscription ---------------------------------------------------------


class _Keys(_Secrets):
    """The key store with the management password in it, and no way to write: a
    dialog that made a key as it opened would raise here."""

    def __init__(self):
        super().__init__(have=("subscription", "subscription.manage"))


class _Manager:
    accounts_said: list = []

    def __init__(self, origin, password, timeout=10):
        self.timeout = timeout

    def accounts(self):
        if isinstance(self.accounts_said, Exception):
            raise self.accounts_said
        return list(self.accounts_said)


class _Sub(_On):
    installed = Path("/bin/subscription/cli")
    listening = [(1000, "123")]
    holder = ""
    ours = False
    signed = [{"provider": "claude", "email": "me@example.test"}]

    def setUp(self):
        super().setUp()
        from yvsai.core import cliproxy as cp
        from yvsai.core import subscription as sub

        _Manager.accounts_said = self.signed

        def started(*_a, **_k):
            raise AssertionError("the dialog started the subscription")

        for target, name, value in (
            (cp, "installed", lambda: self.installed),
            (cp, "_listeners", lambda _port: self.listening),
            (cp, "check_holder", lambda *_a: self.holder),
            (cp, "Manager", _Manager),
            (cp, "ensure", started),
            (sub, "ensure", started),
            (sub, "_pid", lambda: 77 if self.ours else None),
            (prov, "secrets", _Keys()),
            (prov.providers, "items", {}),
            (prov.providers, "active", None),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def open(self, **kw):
        M.cmd_subscription(self.app(**kw), "")
        self.assertTrue(self.sc.dialog.is_open)
        return self.grid()


class TheSubscription(_Sub):
    def test_bare_opens_its_state_and_accounts_in_words(self):
        rows = self.open()
        top = self.top()
        self.assertIn("Subscription", top)
        self.assertIn("running", top)
        self.assertNotIn("╴subscription╶", top)
        self.row_with(rows, "Search accounts and actions…")
        self.assertIn("running", self.row_with(rows, "Status"))
        self.row_with(rows, "Accounts")
        claude = self.row_with(rows, "Claude")
        self.assertIn("✓", claude)
        self.assertIn("me@example.test", claude)
        chatgpt = self.row_with(rows, "ChatGPT")
        self.assertNotIn("✓", chatgpt)
        self.assertIn("not signed in", chatgpt)
        for label in ("Models", "Start", "Stop"):
            self.row_with(rows, label)
        # Never the program's own name.
        self.assertNotIn("CLIProxy", self.text())

    def test_an_account_signs_in_and_out(self):
        self.open()
        self.to("acct:claude")
        press(self.sc, "enter")
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertEqual(labels[0], "Sign in…")
        self.assertIn("Sign out", labels)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription login claude"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_one_not_signed_in_is_not_offered_a_sign_out(self):
        self.open()
        self.to("acct:chatgpt")
        press(self.sc, "enter")
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertEqual(labels, ["Sign in…"])

    def test_the_acts_are_their_typed_lines(self):
        for key, line in (
            ("status", "/subscription status"),
            ("models", "/subscription models"),
        ):
            with self.subTest(key):
                self.sent.clear()
                self.open()
                self.to(key)
                press(self.sc, "enter")
                self.assertEqual(self.sent, [line])
                self.assertFalse(self.sc.dialog.is_open)

    def test_start_is_off_while_it_runs(self):
        rows = self.open()
        self.assertIn("Running already", self.row_with(rows, "Start"))
        self.to("start")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_stop_is_off_where_this_session_did_not_start_it(self):
        rows = self.open()
        self.assertIn("did not start", self.row_with(rows, "Stop"))

    def test_nothing_is_started_and_no_key_is_made(self):
        # setUp's stand-ins raise on a start, and the key store has no
        # `set`: opening reads and never writes.
        self.open()


class OneThisSessionStarted(_Sub):
    ours = True

    def test_stop(self):
        self.open()
        self.to("stop")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription stop"])


class NotRunning(_Sub):
    listening = []

    def test_start_is_offered_and_who_is_signed_in_is_not_guessed(self):
        rows = self.open()
        self.assertEqual(self.sc.dialog.current().key, "start")
        self.assertIn("not running", self.top())
        self.to("start")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription start"])
        claude = self.row_with(rows, "Claude")
        self.assertNotIn("✓", claude)
        self.assertIn("not known", claude)
        self.assertNotIn("vendor", claude, "its sentence on every row")
        self.assertIn("Not running", self.row_with(rows, "Models"))


class HeldBySomethingElse(_Sub):
    holder = "port 8327 is held by another user (uid 0)"

    def test_the_reason_is_the_state_and_no_account_is_asked(self):
        _Manager.accounts_said = AssertionError("asked a stranger's port")
        rows = self.open()
        self.assertIn("another user", self.row_with(rows, "Status"))


class TheAccountsDoNotAnswer(_Sub):
    def test_the_dialog_still_opens(self):
        from yvsai.core import cliproxy as cp

        _Manager.accounts_said = cp.ManageError("not answering")
        rows = self.open()
        self.row_with(rows, "Claude")


class NotSetUp(_Sub):
    installed = None
    listening = []

    def test_install_and_sign_in(self):
        rows = self.open()
        self.assertEqual(self.sc.dialog.current().key, "install")
        self.assertIn("not set up", self.top())
        self.assertIn("21 MB", self.row_with(rows, "Install…"))
        self.to("install")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription install"])

    def test_signing_in_sets_it_up(self):
        rows = self.open()
        self.assertIn("not signed in", self.row_with(rows, "Grok"))
        self.to("acct:grok")
        press(self.sc, "enter")
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertEqual(labels, ["Sign in…"])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription login grok"])

    def test_start_models_and_status_are_off(self):
        rows = self.open()
        self.assertIn("Not set up", self.row_with(rows, "Status"))
        self.assertIn("Not set up", self.row_with(rows, "Start"))
        self.assertIn("Not set up", self.row_with(rows, "Models"))
        self.to("status")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])


class YourOwn(_Sub):
    """A subscription somebody runs by hand at their own address: its old
    verbs, said by its address, and nothing asked of the built-in one."""

    installed = None

    def test_said_by_its_address(self):
        hand = Provider(
            name="mine",
            base_url="http://127.0.0.1:8317/v1",
            kind="subscription",
        )
        rows = self.open(remote=hand)
        self.assertIn("your own", self.top())
        self.assertIn("127.0.0.1:8317", self.row_with(rows, "Status"))
        self.to("start")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/subscription start"])


class TheSubscriptionAtEveryWidth(_Sub):
    def test_fits(self):
        for cols, height in ((120, 34), (80, 24), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, height
                if self.sc.dialog.is_open:
                    self.sc.dialog.close()
                self.open()
                rows = self.grid()
                self.assertNotIn("too small", "\n".join(rows))
                for r in rows:
                    self.assertLessEqual(visible_len(r.rstrip()), cols, r)


class TheSubscriptionWithNoScreen(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        from yvsai.core import cliproxy as cp

        p = mock.patch.object(cp, "installed", lambda: None)
        p.start()
        self.addCleanup(p.stop)

    def test_a_child_prints_how_to_set_it_up(self):
        app = NS(t=theme.get("fool", "night"), settings={}, remote=None)
        M.cmd_subscription(app, "")
        self.assertIn("/subscription install", self.out.getvalue())

    def test_the_phone_prints_and_opens_nothing(self):
        opened = []
        app = NS(
            t=theme.get("fool", "night"),
            settings={},
            remote=None,
            screen=NS(dialog=NS(open=opened.append)),
            _no_dialog=True,
        )
        M.cmd_subscription(app, "")
        self.assertEqual(opened, [])
        self.assertIn("/subscription install", self.out.getvalue())


# -- every line, every width -----------------------------------------------


def _lines(rows, depth=0) -> list[str]:
    """Every line a list of rows can send: each row's value or pick, each act,
    and every line on the pages behind them."""
    out = []
    for r in rows:
        for act in r.acts:
            out.append(act[1]())
        if r.line is not None:
            if r.kind == D.TOGGLE:
                vals = [True, False]
            elif r.kind in (D.TEXT,) or r.check is not None:
                vals = ["a b"]
            elif r.kind in (D.PICK, D.ACTION):
                vals = [r.key]
            else:
                vals = list(r.values)
            for v in vals:
                line = r.line(v)
                if line:
                    out.append(line)
        if r.page is not None and depth < 4:
            page = r.page()
            for _n, inner in page.tabs:
                out += _lines(inner, depth + 1)
            if page.field is not None and r.line is None:
                out.append(page.field.line("a b"))
    return out


class EveryLineIsATypedCommand(unittest.TestCase):
    """Each line the three dialogs can send is read the way the dispatcher
    reads a typed one: a command that exists, a verb it declares, and never its
    own bare form."""

    def check(self, lines):
        self.assertTrue(lines)
        own = self._testMethodName.removeprefix("test_")
        for line in lines:
            with self.subTest(line=line):
                cmd = commands.named(line)
                self.assertIsNotNone(cmd, line)
                if cmd.name == own:
                    self.assertFalse(commands.opens_dialog(line), line)
                arg = line.split(None, 1)[1] if " " in line else ""
                canon, _arg, known = commands.resolve(cmd, arg)
                self.assertTrue(known, line)
                if cmd.verbs and not cmd.free:
                    self.assertIsNotNone(canon, line)

    def test_provider(self):
        items = {"deepseek": _deepseek(), "router": _router()}
        with (
            mock.patch.object(prov.providers, "items", items),
            mock.patch.object(prov.providers, "active", "router"),
            mock.patch.object(prov, "secrets", _Secrets()),
        ):
            spec = M._provider_spec(NS(remote=items["router"]))
            self.check(_lines([r for _n, rs in spec.tabs for r in rs]))

    def test_server(self):
        app = NS(srv=_srv(), model=NS(name="m"))
        spec = M._server_spec(app)
        self.check(_lines([r for _n, rs in spec.tabs for r in rs]))

    def test_subscription(self):
        from yvsai.core import cliproxy as cp

        _Manager.accounts_said = []
        with (
            mock.patch.object(cp, "installed", lambda: None),
            mock.patch.object(cp, "_listeners", lambda _p: []),
            mock.patch.object(prov.providers, "items", {}),
        ):
            spec = M._sub_spec(NS(remote=None, settings={}))
        self.check(_lines([r for _n, rs in spec.tabs for r in rs]))


class AtEveryWidth(_Providers):
    """Nothing wider than the terminal, and never "too small", at the two
    widths the program is read at and at 60×14."""

    def sizes(self):
        return ((120, 34), (80, 24), (60, 14))

    def assert_fits(self):
        rows = self.grid()
        text = "\n".join(rows)
        self.assertNotIn("too small", text)
        for r in rows:
            self.assertLessEqual(visible_len(r.rstrip()), self.cols, r)

    def each(self, steps):
        for cols, height in self.sizes():
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, height
                self.sc.dialog.close() if self.sc.dialog.is_open else None
                self.sent.clear()
                steps()
                self.assert_fits()

    def test_provider_pages(self):
        def list_():
            self.open()

        def page():
            self.open()
            self.to("router")
            press(self.sc, "enter")

        def routing():
            page()
            self.to("routing")
            press(self.sc, "enter")

        def add():
            self.open()
            self.to("add")
            press(self.sc, "enter", "o")

        for steps in (list_, page, routing, add):
            self.each(steps)

    def test_server_and_its_status(self):
        def server():
            with (
                mock.patch(
                    "yvsai.backend.server.installed_flavour", lambda: ""
                ),
                mock.patch("yvsai.backend.embedder.shipped", lambda: None),
            ):
                M.cmd_server(self.app(srv=_srv(), model=NS(name="m")), "")

        def status():
            server()
            self.to("status")
            press(self.sc, "enter")

        self.each(server)
        self.each(status)


if __name__ == "__main__":
    unittest.main()
