"""What the typed commands could do and their dialogs never offered."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press, wait_for
from tests.test_pickers_providers import _Providers, _Secrets, _deepseek
from yvsai import commands
from yvsai.backend import providers as prov
from yvsai.backend.providers import Provider
from yvsai.commands import model as M
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def known(line: str) -> bool:
    """The dispatcher's own reading of a line: a command that exists, and a
    verb it declares where it takes no free text."""
    cmd = commands.named(line)
    if cmd is None:
        return False
    arg = line.split(None, 1)[1] if " " in line else ""
    canon, _arg, ok = commands.resolve(cmd, arg)
    if not ok:
        return False
    if cmd.verbs and not cmd.free and arg:
        return canon is not None
    return True


# -- /provider: a provider's own settings ----------------------------------


class _Settings(_Providers):
    def settings(self, name="deepseek"):
        """The provider's page, then its Settings page."""
        self.open()
        self.to(name)
        press(self.sc, "enter")
        self.to("settings")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        return self.grid()

    def rows(self) -> dict:
        return {r.key: r for r in self.sc.dialog.rows()}


class TheProviderPageOpensItsSettings(_Settings):
    def test_a_settings_row_on_its_page(self):
        self.open()
        self.to("deepseek")
        press(self.sc, "enter")
        # Two spaces before: the Price fact says "
        line = self.row_with(self.grid(), "  Settings  ")
        self.assertTrue(line.rstrip("│ ").endswith("›"), line)

    def test_the_settings_page_in_words(self):
        rows = self.settings()
        self.assertIn("Providers › deepseek › Settings", self.top())
        for label in ("Kind", "Default model", "Window", "Thinking", "Price"):
            self.row_with(rows, label)
        self.row_with(rows, "Esc to go back")

    def test_esc_comes_back_to_settings_on_its_page(self):
        self.settings()
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 2)
        self.assertEqual(self.sc.dialog.current().key, "settings")

    def test_every_line_it_can_send_is_a_command(self):
        from tests.test_command_dialogs import composed

        self.settings()
        page = self.sc.dialog.page
        lines = composed(NS(tabs=page.tabs, field=None))
        self.assertTrue(lines)
        for line in lines:
            self.assertTrue(known(line), line)
            self.assertTrue(line.startswith("/provider "), line)


class ItsKind(_Settings):
    def test_the_kind_in_force(self):
        rows = self.settings()
        self.assertIn("API", self.row_with(rows, "Kind"))

    def test_a_step_is_the_typed_line(self):
        self.settings()
        self.to("kind")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/provider kind deepseek subscription"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_its_values_with_a_check_on_the_one_in_force(self):
        self.settings()
        self.to("kind")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.VALUES)
        self.assertIn("✓", self.row_with(self.grid(), "API"))
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/provider kind deepseek subscription"])

    def test_an_explicit_kind_is_read_from_the_provider(self):
        self.items["deepseek"].kind = "subscription"
        self.settings()
        self.to("kind")
        row = self.sc.dialog.current()
        self.assertEqual(row.shown(row.value()), "Subscription")

    def test_both_kinds_are_words_in_the_lists_case(self):
        self.settings()
        self.to("kind")
        press(self.sc, "enter")
        self.assertEqual(
            [shown for _v, shown in self.sc.dialog.page.items],
            ["API", "Subscription"],
        )


class ItsDefaultModel(_Settings):
    def test_the_model_in_force(self):
        rows = self.settings()
        self.assertIn("deepseek-chat", self.row_with(rows, "Default model"))

    def test_a_pick_page_over_its_listed_models(self):
        self.settings()
        self.to("model")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.VALUES)
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertIn("deepseek-chat", labels)
        self.assertIn("deepseek-reasoner", labels)
        self.assertIn("✓", self.row_with(self.grid(), "deepseek-chat"))
        press(self.sc, "reasoner", "enter")
        self.assertEqual(
            self.sent, ["/provider model deepseek deepseek-reasoner"]
        )
        self.assertTrue(self.sc.dialog.is_open, "it switches nothing")

    def test_a_model_not_listed_is_written_in(self):
        self.settings()
        self.to("model")
        press(self.sc, "enter")
        items = self.sc.dialog.items()
        self.assertTrue(items[-1][1].startswith("write a value"), items)
        self.sc.dialog.sel = len(items) - 1
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.sc.dialog.entry.text = ""
        press(self.sc, "deepseek-v4", "enter")
        self.assertEqual(self.sent, ["/provider model deepseek deepseek-v4"])

    def test_a_written_in_id_is_one_word(self):
        self.settings()
        self.to("model")
        row = self.sc.dialog.current()
        with self.assertRaises(ValueError):
            row.check("two words")
        with self.assertRaises(ValueError):
            row.check("   ")

    def test_an_id_no_typed_line_can_carry_is_not_offered(self):
        self.items["deepseek"].models.append("bad id\x1b[31m")
        self.settings()
        self.to("model")
        self.assertNotIn("bad id\x1b[31m", self.sc.dialog.current().values)


class ItsWindow(_Settings):
    def test_not_set_says_so(self):
        rows = self.settings()
        self.assertIn("not set", self.row_with(rows, "Window"))

    def test_a_window_written_in_is_the_typed_line(self):
        self.settings()
        self.to("context")
        row = self.sc.dialog.current()
        self.assertEqual(row.check("131,072"), 131072)
        self.assertEqual(
            row.line(row.check("131_072")), "/provider context deepseek 131072"
        )

    def test_through_its_values(self):
        self.settings()
        self.to("context")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.VALUES)
        labels = [lb for _v, lb in self.sc.dialog.items()]
        self.assertTrue(labels[-1].startswith("write a value"), labels)
        press(self.sc, "131,072", "enter")
        self.assertEqual(self.sent, ["/provider context deepseek 131072"])

    def test_not_a_number_says_why(self):
        self.settings()
        self.to("context")
        row = self.sc.dialog.current()
        for bad in ("lots", "-5", "1.5"):
            with self.assertRaises(ValueError, msg=bad):
                row.check(bad)

    def test_a_set_window_is_drawn_in_words(self):
        self.items["deepseek"].context = 200000
        rows = self.settings()
        self.assertIn("200,000", self.row_with(rows, "Window"))


class ItsThinking(_Settings):
    def test_following_the_global_dial_says_so(self):
        rows = self.settings()
        self.assertIn("follows /think", self.row_with(rows, "Thinking"))

    def test_a_level_is_the_typed_line(self):
        self.settings()
        self.to("think")
        press(self.sc, "enter", "high", "enter")
        self.assertEqual(self.sent, ["/provider set deepseek think high"])

    def test_clear_is_the_typed_clear(self):
        self.items["deepseek"].think = "low"
        self.settings()
        self.to("think")
        row = self.sc.dialog.current()
        self.assertEqual(row.value(), "low")
        self.assertEqual(row.line(""), "/provider set deepseek think clear")

    def test_every_level_the_typed_form_takes(self):
        from yvsai.core import reasoning as rz

        self.settings()
        self.to("think")
        self.assertEqual(
            list(self.sc.dialog.current().values), ["", *rz.LEVELS]
        )


class ItsPrice(_Settings):
    def test_a_price_opens_a_field_and_sends_the_typed_line(self):
        self.settings()
        self.to("price")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        press(self.sc, "3 15", "enter")
        self.assertEqual(self.sent, ["/provider price deepseek 3 15"])

    def test_one_figure_and_none(self):
        self.settings()
        self.to("price")
        row = self.sc.dialog.current()
        self.assertEqual(
            row.line(row.check(" 2 ")), "/provider price deepseek 2"
        )
        self.assertEqual(
            row.line(row.check("none")), "/provider price deepseek none"
        )

    def test_not_a_price_says_the_typed_forms_words(self):
        self.settings()
        self.to("price")
        row = self.sc.dialog.current()
        for bad in ("cheap", "1 2 3", "-1", ""):
            with self.assertRaises(ValueError, msg=bad) as e:
                row.check(bad)
        self.assertIn("per million", str(e.exception))

    def test_the_price_in_force_is_drawn_and_opens_as_figures(self):
        p = self.items["deepseek"]
        p.declare_price(p.model, 3, 15)
        rows = self.settings()
        self.assertIn("$3/$15", self.row_with(rows, "Price"))
        self.to("price")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.entry.text, "3 15")

    def test_no_model_yet_is_off_and_says_why(self):
        self.items["deepseek"].model = ""
        self.settings()
        self.to("price")
        row = self.sc.dialog.current()
        self.assertTrue(row.off)
        self.assertIn("Default model", row.off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])


class ThePagesFactsPointAtTheRows(_Providers):
    def page(self, **kw):
        self.open()
        self.to("deepseek")
        press(self.sc, "enter")
        return self.grid()

    def test_no_price_names_where_it_is_set(self):
        rows = self.page()
        line = self.row_with(rows, "Price")
        self.assertIn("Settings › Price", line)
        self.assertNotIn("/provider price", line)

    def test_no_model_names_where_it_is_chosen(self):
        self.items["deepseek"].model = ""
        rows = self.page()
        self.assertIn("Settings › Default model", self.row_with(rows, "Model"))


class _Typed(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        self.p = _deepseek()
        for target, name, value in (
            (prov.providers, "items", {"deepseek": self.p}),
            (prov.providers, "active", "deepseek"),
            (prov.providers, "save", lambda *a, **k: None),
            (prov, "secrets", _Secrets()),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = NS(
            t=theme.get("fool", "night"),
            settings={},
            remote=None,
            _ctx_cache=None,
        )

    def run_(self, arg):
        M.cmd_provider(self.app, arg)
        return self.out.getvalue()


class TheTypedProviderForms(_Typed):
    def test_kind(self):
        self.assertIn(
            "deepseek is a subscription",
            self.run_("kind deepseek subscription"),
        )
        self.assertEqual(self.p.kind, "subscription")

    def test_model(self):
        self.run_("model deepseek deepseek-reasoner")
        self.assertEqual(self.p.model, "deepseek-reasoner")

    def test_context(self):
        self.assertIn("131,072", self.run_("context deepseek 131,072"))
        self.assertEqual(self.p.context, 131072)

    def test_think(self):
        self.run_("set deepseek think high")
        self.assertEqual(self.p.think, "high")
        self.run_("set deepseek think clear")
        self.assertEqual(self.p.think, "")

    def test_price(self):
        self.assertIn("per million", self.run_("price deepseek 3 15"))
        self.assertEqual(self.p.price(), "$3/$15")


class TheModelListsHint(_Typed):
    """`/provider models <name>` ends saying how to choose one."""

    def test_it_names_the_dialogs_way_as_well(self):
        with (
            mock.patch.object(
                prov.Providers,
                "model_entries",
                lambda p, **k: [{"id": "deepseek-chat"}],
            ),
            mock.patch.object(
                prov.providers, "remember_models", lambda *a: None
            ),
        ):
            said = self.run_("models deepseek")
        self.assertIn("/provider model deepseek <id>", said)
        self.assertIn("Settings › Default model", said)


# -- /model: a model from Hugging Face, and the model in use -----------------


class _Model(Rig):
    COLS, ROWS = 120, 34

    def setUp(self):
        super().setUp()
        self.p = Provider(
            name="sub",
            base_url="https://api.example.test/v1",
            model="m1",
            models=["m1", "m2"],
        )
        for target, name, value in (
            (prov.providers, "items", {"sub": self.p}),
            (prov.providers, "active", "sub"),
            (prov, "secrets", _Secrets()),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def app(self, hosted=False, local=True):
        ms = [NS(name="alpha.gguf", size_gb=1.0, profile={})] if local else []
        return NS(
            t=theme.get("fool", "night"),
            settings={"think": "medium"},
            screen=self.sc,
            remote=self.p if hosted else None,
            models=ms,
            model=ms[0] if ms and not hosted else None,
        )

    def open(self, **kw) -> list[str]:
        M.cmd_model(self.app(**kw), "")
        self.assertTrue(self.sc.dialog.is_open)
        return self.grid()

    def tab(self, name) -> list:
        return dict(self.sc.dialog.spec.tabs)[name]

    def keys(self, name) -> list[str]:
        return [r.key for r in self.tab(name)]


class AModelFromHuggingFace(_Model):
    def to_field(self):
        self.open()
        self.sc.dialog._land_on("pull")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)

    def test_the_last_row_of_the_local_tab(self):
        rows = self.open()
        self.assertEqual(self.keys("local")[-1], "pull")
        row = self.tab("local")[-1]
        self.assertEqual(row.label, "From Hugging Face")
        self.assertEqual(row.kind, D.TEXT)
        line = self.row_with(rows, "From Hugging Face")
        self.assertTrue(line.rstrip("│ ").endswith("…"), line)

    def test_a_link_is_the_typed_pull_and_closes(self):
        self.to_field()
        self.row_with(self.grid(), "huggingface.co/owner/repo")
        press(self.sc, "hf.co/Qwen/Qwen3-0.6B-GGUF", "enter")
        self.assertEqual(self.sent, ["/model pull hf.co/Qwen/Qwen3-0.6B-GGUF"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_repo_and_a_quant(self):
        self.to_field()
        press(self.sc, "owner/repo:Q4_K_M", "enter")
        self.assertEqual(self.sent, ["/model pull owner/repo:Q4_K_M"])

    def test_not_a_model_is_said_in_the_typed_forms_words(self):
        self.to_field()
        press(self.sc, "huggingface.co/datasets/a/b", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "that is a dataset, not a model")

    def test_nothing_typed_sends_nothing(self):
        self.to_field()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_with_no_local_model_the_tab_is_still_there_and_last(self):
        self.open(hosted=True, local=False)
        names = [n for n, _r in self.sc.dialog.spec.tabs]
        self.assertEqual(names, ["sub", "local"])
        self.assertEqual(self.keys("local"), ["pull"])
        # It opens on the provider in use, never on a tab of one row.
        self.assertEqual(self.sc.dialog.current().key, "sub:m1")


class TheLaunchFlagsOfTheModelInUse(_Model):
    """Only the typed command exists."""

    def setUp(self):
        super().setUp()
        from yvsai.backend import modelflags

        self.mf = modelflags
        self.addCleanup(modelflags.clear, "alpha.gguf")

    def to_field(self):
        self.open()
        self.sc.dialog._land_on("flags")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)

    def test_it_stands_before_the_pull_row(self):
        self.open()
        self.assertEqual(self.keys("local")[-2:], ["flags", "pull"])
        row = self.tab("local")[-2]
        self.assertEqual(row.label, "Launch flags")
        self.assertEqual(row.kind, D.TEXT)

    def test_a_line_is_the_typed_command(self):
        self.to_field()
        press(self.sc, "-ngl 99 -t 8", "enter")
        self.assertEqual(self.sent, ["/model flags -ngl 99 -t 8"])

    def test_a_refused_word_is_said_and_nothing_is_sent(self):
        self.to_field()
        press(self.sc, "-t 8 --port 9", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "--port")

    def test_the_kept_line_is_shown_and_is_what_the_field_opens_on(self):
        self.mf.save("alpha.gguf", "-t 8 --numa distribute")
        rows = self.open()
        self.row_with(rows, "-t 8 --numa distribute")
        self.sc.dialog._land_on("flags")
        press(self.sc, "enter")
        self.assertEqual(
            self.sc.dialog.page.field.initial, "-t 8 --numa distribute"
        )

    def test_clear_is_the_typed_clear(self):
        self.to_field()
        press(self.sc, "clear", "enter")
        self.assertEqual(self.sent, ["/model flags clear"])

    def test_not_there_with_a_hosted_model_in_use(self):
        self.open(hosted=True)
        self.assertNotIn("flags", self.keys("local"))

    def test_nor_with_no_local_model(self):
        self.open(hosted=True, local=False)
        self.assertEqual(self.keys("local"), ["pull"])


class TheModelInUse(_Model):
    def test_vision_under_the_model_in_use(self):
        rows = self.open(hosted=True)
        vision = next(r for r in self.tab("sub") if r.key == "vision")
        self.assertEqual(vision.group, "The model in use")
        self.assertEqual(vision.value(), "auto")
        self.row_with(rows, "The model in use")
        self.assertIn("auto", self.row_with(rows, "Vision"))

    def test_a_step_is_the_typed_line(self):
        self.open(hosted=True)
        self.sc.dialog._land_on("vision")
        press(self.sc, "right")
        self.assertEqual(self.sent, ["/model vision on"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_every_value_the_typed_form_takes(self):
        self.open(hosted=True)
        vision = next(r for r in self.tab("sub") if r.key == "vision")
        self.assertEqual(
            [vision.line(v) for v in vision.values],
            ["/model vision auto", "/model vision on", "/model vision off"],
        )

    def test_it_says_what_auto_amounts_to(self):
        self.open(hosted=True)
        vision = next(r for r in self.tab("sub") if r.key == "vision")
        self.assertTrue(vision.said().endswith("Auto: nothing says."))
        # What the endpoint says is auto's answer, not the user's.
        self.p.info = {"m1": {"vision": True}}
        self.assertEqual(vision.value(), "auto")
        self.assertTrue(vision.said().endswith("Auto: it sees them."))
        self.p.info = {"m1": {"vision": False}}
        self.assertTrue(vision.said().endswith("Auto: text only."))

    def test_a_declared_answer_is_read(self):
        self.p.declare_vision("m1", False)
        self.open(hosted=True)
        vision = next(r for r in self.tab("sub") if r.key == "vision")
        self.assertEqual(vision.value(), "off")

    def test_with_nothing_hosted_in_use_there_is_none(self):
        self.open()
        for _n, rows in self.sc.dialog.spec.tabs:
            self.assertNotIn("vision", [r.key for r in rows])
            self.assertNotIn("fast", [r.key for r in rows])

    def test_no_fast_mode_where_the_list_gives_none(self):
        self.open(hosted=True)
        self.assertNotIn("fast", self.keys("sub"))

    def test_fast_mode_where_the_list_gives_one(self):
        self.p.info = {"m1": {"modes": {"fast": {"body": {"speed": "fast"}}}}}
        rows = self.open(hosted=True)
        fast = next(r for r in self.tab("sub") if r.key == "fast")
        self.assertEqual(fast.kind, D.TOGGLE)
        self.assertIn("○ off", self.row_with(rows, "Fast mode"))
        self.sc.dialog._land_on("fast")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/model fast on"])

    def test_fast_mode_on_is_read_and_switched_off(self):
        self.p.info = {"m1": {"modes": {"fast": {"body": {"speed": "fast"}}}}}
        self.p.fast = ["m1"]
        self.open(hosted=True)
        self.sc.dialog._land_on("fast")
        self.assertTrue(self.sc.dialog.current().value())
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/model fast off"])

    def test_every_line_is_a_command(self):
        from tests.test_command_dialogs import composed

        self.p.info = {"m1": {"modes": {"fast": {"body": {"speed": "fast"}}}}}
        self.open(hosted=True)
        lines = composed(self.sc.dialog.spec)
        for want in (
            "/model vision on",
            "/model fast on",
            "/model fast off",
            "/model pull a b",
        ):
            self.assertIn(want, lines)
        for line in lines:
            self.assertTrue(known(line), line)
            self.assertFalse(commands.opens_dialog(line), line)


# -- /mcp: add by command, paste, edit -------------------------------------

from tests.test_pickers_mcp import _Mcp  # noqa: E402
from tests.test_scope_wiring import ASKS, STEP, in_scope  # noqa: E402
from yvsai.commands import mcp as MC  # noqa: E402


class _McpHere(_Mcp):
    """No project open: one place a server goes, so no scope step."""

    def setUp(self):
        super().setUp()
        in_scope(self, "global")

    def servers_tab(self) -> list:
        return dict(self.dlg.spec.tabs)["Servers"]

    def key_order(self) -> list[str]:
        return [r.key for r in self.servers_tab()]

    def to_add(self):
        self.open()
        self.land("add")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)


class TheNewRowsSitUnderInstall(_McpHere):
    def test_after_install_and_before_a_plugins_servers(self):
        self.open()
        keys = self.key_order()
        at = keys.index("install")
        self.assertEqual(keys[at + 1 : at + 4], ["add", "paste", "edit"])

    def test_in_words(self):
        rows = self.open()
        add = self.row_with(rows, "Add by command")
        self.assertTrue(inside(add).endswith("…"), add)
        self.row_with(rows, "Paste a server")
        self.row_with(rows, "Edit mcp.json")


class AddByCommand(_McpHere):
    def test_a_command_is_the_typed_add_and_closes(self):
        self.to_add()
        self.row_with(self.grid(), "name, then its command")
        press(self.sc, "notes2 npx -y pkg@1.0.0", "enter")
        self.assertEqual(self.sent, ["/mcp add notes2 npx -y pkg@1.0.0"])
        self.assertFalse(self.dlg.is_open)

    def test_an_address_and_its_flags_as_typed(self):
        self.to_add()
        press(
            self.sc,
            "docs -e KEY=1 --header 'X-Team: a' https://mcp.example.com/mcp",
            "enter",
        )
        self.assertEqual(
            self.sent,
            [
                "/mcp add docs -e KEY=1 --header 'X-Team: a' "
                "https://mcp.example.com/mcp"
            ],
        )

    def test_a_folder_for_a_name_says_the_typed_forms_words(self):
        self.to_add()
        press(self.sc, "./tools/notes", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "a folder or a link is not a name")

    def test_a_name_it_cannot_take(self):
        self.to_add()
        press(self.sc, "my_server npx", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "a name is letters, digits and single")

    def test_a_flag_with_no_value(self):
        self.to_add()
        press(self.sc, "n -e", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "-e needs a value")

    def test_a_name_alone_asks_for_what_starts_it(self):
        self.to_add()
        press(self.sc, "notes2", "enter")
        self.assertEqual(self.sent, [])
        line = self.row_with(self.grid(), "what starts it")
        self.assertNotIn("usage:", line)

    def test_nothing_typed_sends_nothing(self):
        self.to_add()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)


class PasteAndEdit(_McpHere):
    def test_paste_is_the_typed_paste_and_closes(self):
        self.open()
        self.land("paste")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp paste"])
        self.assertFalse(self.dlg.is_open)

    def test_edit_is_the_typed_edit_and_closes(self):
        self.open()
        self.land("edit")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp edit"])
        self.assertFalse(self.dlg.is_open)


class _McpInAProject(_McpHere):
    def setUp(self):
        super().setUp()
        in_scope(self)


class AddAndPasteAskWhereFirst(_McpInAProject):
    def test_add_says_it_asks_where(self):
        self.open()
        self.land("add")
        self.assertTrue(self.dlg.current().said().endswith(ASKS))

    def test_add_everywhere_is_todays_line(self):
        self.open()
        self.land("add")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        press(self.sc, "notes2 npx -y pkg@1.0.0", "enter")
        self.assertEqual(self.sent, ["/mcp add notes2 npx -y pkg@1.0.0"])

    def test_add_for_this_project_carries_the_flag(self):
        self.open()
        self.land("add")
        press(self.sc, "enter", "down", "enter")
        press(self.sc, "notes2 npx -y pkg@1.0.0", "enter")
        self.assertEqual(
            self.sent, ["/mcp add --scope project notes2 npx -y pkg@1.0.0"]
        )

    def test_the_field_still_checks_after_the_step(self):
        self.open()
        self.land("add")
        press(self.sc, "enter", "enter")
        press(self.sc, "./tools/notes", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "a folder or a link is not a name")

    def test_paste_everywhere_and_for_this_project(self):
        self.open()
        self.land("paste")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp paste"])
        self.sent.clear()
        self.open()
        self.land("paste")
        press(self.sc, "enter", "down", "enter")
        self.assertEqual(self.sent, ["/mcp paste --scope project"])

    def test_edit_asks_nothing(self):
        self.open()
        self.land("edit")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/mcp edit"])


class TheMcpLinesAreCommands(_McpInAProject):
    def test_every_line_is_a_command(self):
        from tests.test_command_dialogs import composed

        self.open()
        lines = composed(self.dlg.spec)
        for want in (
            "/mcp paste",
            "/mcp paste --scope project",
            "/mcp edit",
            "/mcp add a b",
            "/mcp add --scope project a b",
        ):
            self.assertIn(want, lines)
        for line in lines:
            self.assertTrue(known(line), line)
            self.assertFalse(commands.opens_dialog(line), line)


def inside(line: str) -> str:
    return line.rstrip().rstrip("│").rstrip()


class TheTypedAddSaysWhatItSaid(unittest.TestCase):
    SAID = {
        "": "✗ usage: /mcp add <name> [-e KEY=VALUE]… [--header "
        "'Name: value']… [--] <command and args…|https://host/mcp>",
        '"unclosed': "✗ could not read that: No closing quotation",
        "./folder npx": "✗ name first, then what starts it: /mcp add "
        "<name> <command…> — a folder or a link is not a name a published "
        "server installs by its name: /mcp install <registry name, "
        "npm:pkg, pypi:pkg or https address>",
        "my_server npx": "✗ 'my_server' cannot name a server: letters, "
        "digits and single dashes",
        "n -e": "✗ -e needs a value",
        "n -e NOPE": "✗ -e takes KEY=VALUE, not 'NOPE'",
        "n --header nocolon": "✗ --header takes 'Name: value', not 'nocolon'",
        "n --": "✗ usage: /mcp add <name> [-e KEY=VALUE]… [--header "
        "'Name: value']… [--] <command and args…|https://host/mcp>",
    }

    def test_each_refusal(self):
        import re

        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        app = NS(t=theme.get("fool", "night"), screen=None, settings={})
        for raw, want in self.SAID.items():
            out.seek(0)
            out.truncate()
            MC._add(app, raw)
            got = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out.getvalue())
            self.assertEqual(" ".join(got.split()), want, raw)


# -- /lessons: forget every lesson -----------------------------------------

from tests.test_pickers_switches import (  # noqa: E402
    _lesson,
    _lessons_db,
    _On,
    run,
)


class _Lessons(_On):
    def setUp(self):
        super().setUp()
        self.d = _lessons_db(
            self,
            [
                _lesson(5, "active", "run make test, never unittest by hand"),
                _lesson(3, "awaiting", "use the venv's pip, not the system's"),
            ],
        )

    def tab(self, name) -> list:
        return dict(self.sc.dialog.spec.tabs)[name]


class ForgetEveryLesson(_Lessons):
    def test_it_ends_the_first_tab_and_no_other(self):
        run("lessons", self.app(_scope="p"))
        self.assertEqual(self.tab("Active")[-1].key, "clear")
        self.assertNotIn("clear", [r.key for r in self.tab("Awaiting")])
        self.row_with(self.grid(), "Forget every lesson")

    def test_it_is_the_typed_clear_and_closes(self):
        run("lessons", self.app(_scope="p"))
        self.sc.dialog._land_on("clear")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/lessons clear"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_dialog_puts_no_card_of_its_own(self):
        # The verb table asks before `clear` on the approval card, as
        # it does when the line is typed
        run("lessons", self.app(_scope="p"))
        row = self.tab("Active")[-1]
        self.assertEqual(row.key, "clear")
        self.assertIsNone(row.confirm)
        self.assertIn("clear", commands.get("lessons").confirm)

    def test_found_by_typing(self):
        run("lessons", self.app(_scope="p"))
        press(self.sc, *"forget all")
        self.row_with(self.grid(), "Forget every lesson")

    def test_every_line_is_a_command(self):
        from tests.test_command_dialogs import composed

        run("lessons", self.app(_scope="p"))
        lines = composed(self.sc.dialog.spec)
        self.assertIn("/lessons clear", lines)
        for line in lines:
            self.assertTrue(known(line), line)


# -- /provider: another endpoint, added in place ---------------------------

SECRET = "sk-entrim-0123456789abcdef"
ENTRIES = [{"id": "Qwen/Qwen3-Embedding-8B"}, {"id": "entrim-large"}]


class _KeyStore(_Secrets):
    def __init__(self, have=()):
        super().__init__(have)
        self.kept: dict[str, str] = {}

    def set(self, name, secret):
        self.kept[name] = secret
        self.have.add(name)
        return "keyring: Fake"


class _InPlace(_Providers):
    """The dialog's own doors that wait: adding an endpoint, its key and its
    models, each without a line and with nothing in the feed but one row for
    the add."""

    def setUp(self):
        super().setUp()
        self.store = _KeyStore(have=("deepseek",))
        self.listed: list[str] = []
        self.secret = SECRET
        self.asked: list[str] = []
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)
        for target, name, value in (
            (prov, "secrets", self.store),
            (prov.providers, "save", lambda: None),
            (prov, "listed_provider", lambda _n: {}),
            (prov.Providers, "model_entries", staticmethod(self.entries)),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def entries(self, p):
        self.listed.append(p.name)
        if getattr(self, "down", False):
            raise OSError("connection refused")
        return [dict(e) for e in ENTRIES]

    def ask_secret(self, prompt, note=""):
        self.asked.append(note or prompt)
        return self.secret

    def app(self, **kw):
        kw.setdefault("ask_secret", self.ask_secret)
        return super().app(**kw)

    def add(self, text: str) -> None:
        self.open()
        self.to("add")
        press(self.sc, "enter")
        press(self.sc, text, "enter")

    def on_page(self, title: str) -> bool:
        return wait_for(
            lambda: (
                self.sc.dialog.page is not None
                and self.sc.dialog.page.title == title
            )
        )

    def fed(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.out.getvalue())


class AnotherEndpointIsAddedInPlace(_InPlace):
    def test_it_is_added_and_its_page_opens_on_the_key(self):
        self.add("Entrim https://api.entrim.test/v1")
        self.assertTrue(self.on_page("Entrim"))
        p = prov.providers.items["Entrim"]
        self.assertEqual(p.base_url, "https://api.entrim.test/v1")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(self.sc.dialog.current().key, "key")
        self.assertIn("Providers › Entrim", self.top())

    def test_one_row_in_the_feed_and_nothing_else(self):
        self.add("Entrim https://api.entrim.test/v1")
        self.assertTrue(self.on_page("Entrim"))
        fed = [ln for ln in self.fed().splitlines() if ln.strip()]
        self.assertEqual(len(fed), 1, fed)
        self.assertIn("Added", fed[0])
        self.assertIn("provider Entrim", fed[0])
        self.assertIn("api.entrim.test", fed[0])
        for never in ("pick one", "/provider", "context window", "Qwen"):
            self.assertNotIn(never, self.fed())

    def test_while_a_turn_runs_the_feed_is_left_alone(self):
        self.sc.busy = True
        self.add("Entrim https://api.entrim.test/v1")
        self.assertTrue(self.on_page("Entrim"))
        self.assertEqual(self.fed().strip(), "")
        self.assertIn("Entrim", prov.providers.items)

    def test_the_list_behind_it_names_it(self):
        self.add("Entrim https://api.entrim.test/v1")
        self.assertTrue(self.on_page("Entrim"))
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ Entrim")
        self.assertIn("3 providers", self.top())

    def test_a_known_name_alone_brings_its_address(self):
        self.add("groq")
        self.assertTrue(self.on_page("groq"))
        self.assertEqual(
            prov.providers.items["groq"].base_url, prov.KNOWN["groq"]
        )
        self.assertEqual(self.sent, [])

    def test_an_address_where_the_name_goes_is_said_in_the_field(self):
        self.add("https://api.entrim.test/v1")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.row_with(self.grid(), "the name comes first")
        self.assertNotIn("api", prov.providers.items)
        self.assertEqual(self.sent, [])

    def test_more_than_a_name_and_an_address_is_said(self):
        self.add("mine https://a.test/v1 extra")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.row_with(self.grid(), "a name and its address")
        self.assertNotIn("mine", prov.providers.items)

    def test_a_name_nobody_knows_comes_back_to_the_field(self):
        self.add("nowhere")
        self.assertTrue(
            wait_for(
                lambda: (
                    self.sc.dialog.page.kind == D.FIELD
                    and "give its address" in "\n".join(self.grid())
                )
            )
        )
        self.assertNotIn("nowhere", prov.providers.items)
        self.assertEqual(self.sc.dialog.entry.text, "nowhere")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.fed().strip(), "")


class TheKeyRowAsksOnTheCard(_InPlace):
    def key(self, name="deepseek"):
        self.open()
        self.to(name)
        press(self.sc, "right")
        self.to("key")
        press(self.sc, "enter")

    def test_the_card_takes_it_and_no_line_carries_it(self):
        self.key()
        self.assertTrue(wait_for(lambda: self.store.kept))
        self.assertEqual(self.asked, ["key for deepseek"])
        self.assertEqual(self.store.kept, {"deepseek": SECRET})
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_its_models_are_listed_and_settings_is_next(self):
        self.key()
        self.assertTrue(wait_for(lambda: "2 models" in "\n".join(self.grid())))
        self.assertEqual(
            prov.providers.items["deepseek"].models,
            ["Qwen/Qwen3-Embedding-8B", "entrim-large"],
        )
        self.assertEqual(self.sc.dialog.current().key, "settings")

    def test_the_key_is_nowhere_on_screen_or_in_the_feed(self):
        self.key()
        self.assertTrue(wait_for(lambda: "2 models" in "\n".join(self.grid())))
        self.assertNotIn(SECRET, "\n".join(self.grid()))
        self.assertNotIn(SECRET[-6:], "\n".join(self.grid()))
        self.assertNotIn(SECRET, self.fed())
        self.assertNotIn("Qwen", self.fed())

    def test_what_one_page_said_is_not_said_on_another(self):
        self.key()
        self.assertTrue(wait_for(lambda: "2 models" in "\n".join(self.grid())))
        press(self.sc, "escape")
        self.to("router")
        press(self.sc, "right")
        self.assertNotIn("key kept", "\n".join(self.grid()))

    def test_cancelled_keeps_nothing(self):
        from yvsai.ui.screen import CANCELLED

        self.secret = CANCELLED
        self.key()
        self.assertTrue(
            wait_for(lambda: "cancelled" in "\n".join(self.grid()))
        )
        self.assertEqual(self.store.kept, {})

    def test_no_answer_keeps_nothing(self):
        self.secret = None
        self.key()
        self.assertTrue(
            wait_for(lambda: "nothing was kept" in "\n".join(self.grid()))
        )
        self.assertEqual(self.store.kept, {})

    def test_after_an_add_the_flow_is_key_then_settings(self):
        self.add("Entrim https://api.entrim.test/v1")
        self.assertTrue(self.on_page("Entrim"))
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: "Entrim" in self.store.kept))
        self.assertTrue(
            wait_for(lambda: self.sc.dialog.current().key == "settings")
        )
        press(self.sc, "enter")
        self.sc.dialog._land_on("model")
        press(self.sc, "enter")
        self.assertIn("entrim-large", "\n".join(self.grid()))
        fed = [ln for ln in self.fed().splitlines() if ln.strip()]
        self.assertEqual(len(fed), 1, fed)


class RefreshModelsInPlace(_InPlace):
    def refresh(self):
        self.open()
        self.to("deepseek")
        press(self.sc, "right")
        self.to("models")
        press(self.sc, "enter")

    def test_it_lists_them_on_the_page(self):
        self.refresh()
        self.assertTrue(wait_for(lambda: "2 models" in "\n".join(self.grid())))
        self.assertEqual(self.listed, ["deepseek"])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(self.sc.dialog.current().key, "settings")
        self.assertIn("2 listed", self.row_with(self.grid(), "Models"))
        self.assertEqual(self.fed().strip(), "")

    def test_an_endpoint_that_does_not_answer_says_so(self):
        self.down = True
        self.refresh()
        self.assertTrue(
            wait_for(lambda: "could not list" in "\n".join(self.grid()))
        )
        self.assertEqual(self.fed().strip(), "")


class TheTypedAddIsAsItWas(_InPlace):
    """`/provider add <name> <url>` typed: the add, the key on the card and its
    receipt, byte for byte as before; only the dialog's door moved."""

    def test_its_lines(self):
        self.secret = ""
        app = self.app(screen=None, activate_provider=lambda p: True)
        M.cmd_provider(app, "add Entrim https://api.entrim.test/v1")
        said = [" ".join(ln.split()) for ln in self.fed().splitlines()]
        said = [ln for ln in said if ln]
        self.assertEqual(
            said,
            [
                "┆ ✦ Added Entrim · no key — /provider key Entrim "
                "api.entrim.test",
                "address https://api.entrim.test/v1",
                "or set YVSAI_ENTRIM_API_KEY",
            ],
        )


# -- at these sizes --------------------------------------------------------


def frame_holds(test, rows: list[str]) -> None:
    """No "window too small", and every row inside the frame ends on its right
    edge, so none was wider than the screen."""
    text = "\n".join(rows)
    test.assertNotIn("too small", text.lower())
    top = next(i for i, r in enumerate(rows) if "┌" in r)
    floor = next(i for i, r in enumerate(rows) if r.lstrip().startswith("└"))
    for r in rows[top + 1 : floor]:
        test.assertEqual(r.rstrip()[-1:], "│", r)


class _Sizes:
    def landed(self, key: str) -> None:
        self.sc.dialog._land_on(key)
        self.assertEqual(self.sc.dialog.current().key, key)

    def at(self, cols, rows):
        self.cols, self.rows = cols, rows
        for grid in self.every_page():
            if (cols, rows) == (60, 14):
                self.assertNotIn("too small", "\n".join(grid).lower())
            else:
                frame_holds(self, grid)

    def test_at_80(self):
        self.at(80, 24)

    def test_at_120(self):
        self.at(120, 34)

    def test_sixty_by_fourteen(self):
        self.at(60, 14)


class ProviderSettingsAtTheseSizes(_Sizes, _Settings):
    def every_page(self):
        out = []
        self.settings()
        out.append(self.grid())
        for key in ("kind", "model", "context", "think", "price"):
            self.landed(key)
            press(self.sc, "enter")
            out.append(self.grid())
            press(self.sc, "escape")
        return out


class ModelAtTheseSizes(_Sizes, _Model):
    def every_page(self):
        self.p.info = {"m1": {"modes": {"fast": {"body": {"speed": "fast"}}}}}
        out = [self.open(hosted=True)]
        self.landed("vision")
        out.append(self.grid())
        press(self.sc, "enter")
        out.append(self.grid())
        press(self.sc, "escape")
        self.landed("fast")
        out.append(self.grid())
        self.landed("pull")
        press(self.sc, "enter")
        out.append(self.grid())
        press(self.sc, "huggingface.co/datasets/a/b", "enter")
        out.append(self.grid())
        return out


class McpAtTheseSizes(_Sizes, _McpInAProject):
    def every_page(self):
        out = [self.open()]
        for key in ("add", "paste", "edit"):
            self.land(key)
            out.append(self.grid())
        self.land("add")
        press(self.sc, "enter")
        out.append(self.grid())
        press(self.sc, "enter")
        out.append(self.grid())
        press(self.sc, "./tools/notes", "enter")
        out.append(self.grid())
        return out


class LessonsAtTheseSizes(_Sizes, _Lessons):
    def every_page(self):
        run("lessons", self.app(_scope="p"))
        self.landed("clear")
        return [self.grid()]


if __name__ == "__main__":
    unittest.main()
