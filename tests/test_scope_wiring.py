"""Install scope at the user's own doors: Everywhere or Only this project."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from yvsai import paths

SCOPE = "github.com/acme/widget"


def in_scope(test: unittest.TestCase, scope: str = SCOPE) -> None:
    """Open `scope` for the test's length, as boot does (`YVSAI_SCOPE`), with
    no thread scope standing in front of it."""
    p = mock.patch.dict(os.environ, {"YVSAI_SCOPE": scope})
    p.start()
    test.addCleanup(p.stop)
    was = getattr(paths._local, "scope", "")
    paths.set_thread_scope("")
    test.addCleanup(paths.set_thread_scope, was)


class TheTypedFlag(unittest.TestCase):
    """`--scope <where>` right after the verb, and only there."""

    def read(self, text):
        from yvsai.commands.plugin import read_scope

        return read_scope(text)

    def test_no_flag_is_everywhere_and_the_rest_as_typed(self):
        self.assertEqual(
            self.read('fake "a b" -e K=V'), ("everywhere", 'fake "a b" -e K=V')
        )
        self.assertEqual(self.read(""), ("everywhere", ""))

    def test_the_flag_names_the_scope_and_keeps_the_rest_whole(self):
        self.assertEqual(
            self.read('--scope project fake "a  b"'),
            ("project", 'fake "a  b"'),
        )
        self.assertEqual(
            self.read("--scope everywhere npm:x"), ("everywhere", "npm:x")
        )
        self.assertEqual(self.read("--scope Project"), ("project", ""))

    def test_a_word_that_is_neither_is_refused_naming_the_two(self):
        with self.assertRaises(ValueError) as e:
            self.read("--scope local npm:x")
        self.assertIn("everywhere", str(e.exception))
        self.assertIn("project", str(e.exception))
        self.assertIn("local", str(e.exception))

    def test_the_flag_with_nothing_after_it_is_refused(self):
        with self.assertRaises(ValueError) as e:
            self.read("--scope")
        self.assertIn("everywhere", str(e.exception))

    def test_a_trailing_flag_is_part_of_what_was_typed(self):
        # A server's command line is free text: a `--scope` there is
        # its.
        self.assertEqual(
            self.read("fake prog --scope project"),
            ("everywhere", "fake prog --scope project"),
        )


def _servers(path) -> dict:
    import json

    if path is None or not path.exists():
        return {}
    return json.loads(path.read_text())["mcpServers"]


from tests.test_mcp_command_install import FAKE, PY, _Cmd  # noqa: E402


class McpTyped(_Cmd):
    """`/mcp install|add|paste --scope project …`: the card says it is this
    project's, and the entry lands in this project's own file."""

    def setUp(self):
        super().setUp()
        in_scope(self)

    def test_add_with_the_flag_is_this_projects_and_its_card_says_so(self):
        self.run_(f"add --scope project fake {PY} {FAKE}")
        ((card, _),) = self.asked
        self.assertIn(f"fake → {PY} {FAKE}", card)
        self.assertIn("only in this project, widget", card)
        self.assertIn("fake", _servers(paths.project_mcp_file()))
        self.assertEqual(self.on_disk(), {})

    def test_add_with_no_flag_is_the_homes_and_its_card_as_it_was(self):
        self.run_(f"add fake {PY} {FAKE}")
        ((card, _),) = self.asked
        self.assertNotIn("only in this project", card)
        self.assertIn("fake", self.on_disk())
        self.assertEqual(_servers(paths.project_mcp_file()), {})

    def test_install_with_the_flag_says_so_on_its_card(self):
        self.run_("install --scope project io.github.upstash/context7", "deny")
        ((card, _),) = self.asked
        self.assertTrue(card.startswith("context7 → npx"), card)
        self.assertIn("only in this project", card)

    def test_paste_with_the_flag_is_this_projects(self):
        import json

        block = json.dumps(
            {"mcpServers": {"fake": {"command": PY, "args": [FAKE]}}}
        )
        lines = iter([block, ""])
        from types import SimpleNamespace as NS

        from yvsai.commands.mcp import cmd_mcp

        app = NS(
            t=self.t,
            screen=NS(
                ask_approval=lambda *a, **k: "once", run_detached=lambda f: f()
            ),
            ask_secret=lambda *a, **k: "",
            refresh_mcp_tools=lambda: None,
        )
        with mock.patch("builtins.input", lambda *_a: next(lines)):
            cmd_mcp(app, "paste --scope project")
        self.assertIn("fake", _servers(paths.project_mcp_file()))
        self.assertEqual(self.on_disk(), {})

    def test_a_scope_that_is_neither_is_refused_before_any_card(self):
        out = self.run_(f"add --scope local fake {PY} {FAKE}")
        self.assertEqual(self.asked, [])
        self.assertIn("'local' is not where it is installed", out)
        self.assertEqual(self.on_disk(), {})


class McpToken(_Cmd):
    """`/mcp token <name> <VAR>` keys a project server's secret under the
    project's own name, or a second project's `github` would be handed this
    one's token (`mcp_config.secret_name`)."""

    def setUp(self):
        super().setUp()
        in_scope(self)

    def test_a_project_servers_token_is_kept_under_the_projects_name(self):
        from yvsai.mcp import config as mcp_config

        self.run_(f"add --scope project fake {PY} {FAKE}")
        self.secrets = ["sk-here"]
        self.run_("token fake API_KEY")
        key = mcp_config.secret_name("fake", "project", "API_KEY")
        self.assertNotEqual(key, "mcp.fake.API_KEY")
        self.assertEqual(self.keys.get(key), "sk-here")
        self.assertNotIn("mcp.fake.API_KEY", self.keys)
        env = _servers(paths.project_mcp_file())["fake"]["env"]
        self.assertEqual(env["API_KEY"], "${secret:" + key + "}")

    def test_a_home_servers_token_keeps_its_name(self):
        self.run_(f"add fake {PY} {FAKE}")
        self.secrets = ["sk-home"]
        self.run_("token fake API_KEY")
        self.assertEqual(self.keys.get("mcp.fake.API_KEY"), "sk-home")


class McpTypedWithNoProject(_Cmd):
    def setUp(self):
        super().setUp()
        in_scope(self, "global")

    def test_a_project_install_is_refused_before_any_card(self):
        out = self.run_(f"add --scope project fake {PY} {FAKE}")
        self.assertEqual(self.asked, [])
        self.assertIn("no project is open here", out)
        self.assertEqual(self.on_disk(), {})


from tests.dialog_rig import press  # noqa: E402
from tests.test_pickers_mcp import _Mcp, server  # noqa: E402

STEP = "Where should it be installed?"
ASKS = "Before that, it asks where: every project, or this one alone."


class _McpScoped(_Mcp):
    scope = SCOPE

    def servers(self) -> dict:
        got = super().servers()
        mine = server("notes2", connected=True)
        mine.spec.scope = "project"
        got["notes2"] = mine
        return got

    def setUp(self):
        super().setUp()
        in_scope(self, self.scope)


class McpRowsSayWhoseTheyAre(_McpScoped):
    def test_a_project_server_says_this_project_and_a_homes_does_not(self):
        rows = self.open()
        self.assertIn("this project", self.row_with(rows, "notes2"))
        home = next(r for r in rows if "notes " in r and "notes2" not in r)
        self.assertNotIn("this project", home)

    def test_its_page_says_which_file_it_came_from(self):
        self.open()
        self.land("notes2")
        press(self.sc, "enter")
        text = "\n".join(self.grid())
        self.assertIn("this project's mcp.json", text)


class McpListsSayWhoseTheyAre(_McpScoped):
    """The views that are not the dialog: the panel the phone and `/mcp list`
    open, and the listing a process with no screen prints."""

    def test_the_panel_row_says_this_project(self):
        from yvsai.commands.mcp import _panel_tabs

        servers = _panel_tabs(self.app())[0][1]
        line = next(r for r in servers if "notes2" in r)
        self.assertIn("this project", line)
        home = next(r for r in servers if " notes " in r)
        self.assertNotIn("this project", home)

    def test_the_listing_says_this_project(self):
        import io

        from yvsai.commands.mcp import _list
        from yvsai.ui import render

        buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(buf)
        _list(self.app(screen=None))
        out = buf.getvalue()
        at = out.index("notes2")
        self.assertIn("this project", out[at : at + 400])


class McpInstallAsksWhereFirst(_McpScoped):
    """In a project, Install opens the scope step before the source."""

    def to_step(self):
        self.open()
        self.land("install")
        press(self.sc, "enter")

    def test_install_says_it_asks_where(self):
        self.open()
        self.land("install")
        self.assertTrue(self.dlg.current().help.endswith(ASKS))

    def test_install_opens_the_step_with_its_two_rows_in_words(self):
        self.to_step()
        self.assertEqual(self.dlg.page.title, STEP)
        self.assertIn(STEP, self.top())
        keys = [r.key for r in self.dlg.rows()]
        self.assertEqual(keys, ["everywhere", "project"])
        self.assertEqual(self.dlg.current().key, "everywhere")
        text = "\n".join(self.grid())
        self.assertIn("Everywhere", text)
        self.assertIn("Only this project", text)
        self.assertIn("In every project, as before.", text)

    def test_the_project_row_names_the_project(self):
        self.to_step()
        row = self.page_rows()["project"]
        self.assertEqual(
            row.said(),
            "Only in widget; other projects never start or load it.",
        )

    def test_everywhere_then_the_source_sends_todays_line(self):
        self.to_step()
        press(self.sc, "enter")
        from yvsai.ui import dialog as D

        self.assertEqual(self.dlg.page.kind, D.FIELD)
        press(self.sc, "npm:@upstash/context7-mcp", "enter")
        self.assertEqual(self.sent, ["/mcp install npm:@upstash/context7-mcp"])
        self.assertFalse(self.dlg.is_open)

    def test_this_project_then_the_source_sends_the_flag(self):
        self.to_step()
        press(self.sc, "down", "enter")
        press(self.sc, "npm:x", "enter")
        self.assertEqual(self.sent, ["/mcp install --scope project npm:x"])

    def test_an_empty_source_sends_nothing(self):
        self.to_step()
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)

    def test_esc_goes_back_one_level_at_a_time(self):
        self.to_step()
        press(self.sc, "enter", "escape")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "escape")
        self.assertEqual(self.dlg.depth(), 1)
        self.assertTrue(self.dlg.is_open)
        self.assertEqual(self.sent, [])


class McpInstallWithNoProject(_Mcp):
    """In the global scope there is one place to install, so no step."""

    def setUp(self):
        super().setUp()
        in_scope(self, "global")

    def test_install_opens_the_source_at_once(self):
        from yvsai.ui import dialog as D

        self.open()
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        press(self.sc, "npm:x", "enter")
        self.assertEqual(self.sent, ["/mcp install npm:x"])


if __name__ == "__main__":
    unittest.main()


from tests.plugin_fixtures import skills_only, with_hook  # noqa: E402
from tests.test_plugin_command import _Cmd as _PluginCmd  # noqa: E402

OTHER = "github.com/acme/gadget"


class _Plugin(_PluginCmd):
    def setUp(self):
        super().setUp()
        in_scope(self)

    def app(self, *a, **k):
        k.setdefault("scope", SCOPE)
        return super().app(*a, **k)

    def install_p(self, flag: str = "", files=None, **app) -> str:
        src = self.plugin(files or skills_only("p"))
        return self.typed(self.app(**app), f"/plugin install {flag}{src}")

    def record(self, **changes):
        """The record of `local/p`, with `changes` written into it."""
        with self.install.LOCK:
            items = self.store.load()
            inst = items["local/p"]
            for k, v in changes.items():
                setattr(inst, k, v)
            self.store.save(items)
        return inst


class PluginTyped(_Plugin):
    def test_the_flag_installs_it_for_this_project_and_the_card_says_so(self):
        out = self.install_p("--scope project ")
        ((card, _),) = self.cards
        self.assertIn("only in this project, widget", card)
        self.assertEqual(self.store.load()["local/p"].only_in, [SCOPE])
        self.assertIn("installed local/p", out)
        self.assertIn("p:a", self.skills_on(SCOPE))
        self.assertNotIn("p:a", self.skills_on(OTHER))

    def test_no_flag_is_everywhere_and_the_card_as_it_was(self):
        self.install_p()
        ((card, _),) = self.cards
        self.assertNotIn("only in this project", card)
        self.assertEqual(self.store.load()["local/p"].only_in, [])

    def test_a_scope_that_is_neither_is_refused_before_anything(self):
        out = self.install_p("--scope local ")
        self.assertEqual(self.cards, [])
        self.assertIn("'local' is not where it is installed", out)
        self.assertNotIn("reading", out)
        self.assertEqual(self.store.load(), {})

    def test_with_no_project_open_it_is_refused_before_anything(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            out = self.install_p("--scope project ")
        self.assertEqual(self.cards, [])
        self.assertIn("no project is open here", out)
        self.assertEqual(self.store.load(), {})


class PluginRowsSayWhereItIsOn(_Plugin):
    def spec_row(self):
        from yvsai.commands.plugin import _plugin_spec

        spec = _plugin_spec(self.app())
        rows = dict(spec.tabs)["Installed"]
        return next(r for r in rows if r.key == "local/p")

    def test_one_for_this_project_is_on_and_says_so(self):
        self.install_p("--scope project ")
        row = self.spec_row()
        self.assertTrue(row.value())
        self.assertIn("this project only", row.tail)

    def test_one_for_everywhere_says_nothing_of_where(self):
        self.install_p()
        row = self.spec_row()
        self.assertTrue(row.value())
        self.assertNotIn("project", row.tail)

    def test_one_for_another_project_is_not_on_here(self):
        self.install_p("--scope project ")
        self.record(only_in=[OTHER])
        row = self.spec_row()
        self.assertFalse(row.value())
        self.assertEqual(row.shown(row.value()), "not here")
        self.assertIn("1 other project only", row.tail)

    def test_this_one_and_another(self):
        self.install_p("--scope project ")
        self.record(only_in=[SCOPE, OTHER])
        self.assertIn("this project and 1 other", self.spec_row().tail)

    def test_the_panel_reads_the_same(self):
        from yvsai.commands.plugin import _rows

        self.install_p("--scope project ")
        self.record(only_in=[OTHER])
        rows, _ids = _rows(self.app())
        line = next(r for r in rows if " p " in r)
        self.assertIn("○", line)
        self.assertIn("not here", line)
        self.assertIn("1 other project only", line)

    def test_its_page_says_where_it_is_installed(self):
        from yvsai.commands.plugin import _plan_or_none, _plugin_page

        self.install_p("--scope project ")
        inst = self.store.load()["local/p"]
        state = {"on": True, "here": True}
        page = _plugin_page(
            self.app(), inst, _plan_or_none(inst), state, False, ""
        )
        facts = dict(page.facts)
        self.assertEqual(facts["Installed for"], "this project only")
        rows = {r.key: r for r in page.tabs[0][1]}
        self.assertEqual(rows["on"].label, "On")

    def test_on_a_page_of_another_projects_this_project_cannot_be_on(self):
        from yvsai.commands.plugin import _plan_or_none, _plugin_page

        self.install_p("--scope project ")
        inst = self.record(only_in=[OTHER])
        page = _plugin_page(
            self.app(),
            inst,
            _plan_or_none(inst),
            {"on": True, "here": True},
            False,
            "",
        )
        rows = {r.key: r for r in page.tabs[0][1]}
        self.assertIn("another project", rows["here"].off)


class PluginRemoveFromThisProject(_Plugin):
    def test_one_of_several_projects_leaves_the_others_theirs(self):
        self.install_p(
            "--scope project ",
            files=with_hook("p"),
            answers=[(["fenced"], ""), ([], "eu")],
            secrets=["k"],
        )
        self.record(only_in=[SCOPE, OTHER])
        self.assertIn("plugin.local.p.API_KEY", self.keys.into)
        before = dict(self.keys.into)
        out = self.typed(self.app("once"), "/plugin remove p")
        inst = self.store.load()["local/p"]
        self.assertEqual(inst.only_in, [OTHER])
        self.assertIn("this project", out)
        self.assertIn("1 other project", out)
        self.assertEqual(self.keys.into, before)

    def test_one_for_this_project_alone_goes_whole(self):
        self.install_p("--scope project ")
        self.typed(self.app("once"), "/plugin remove p")
        self.assertNotIn("local/p", self.store.load())


class PluginSwitchRuling(_Plugin):
    """`/plugin on` is `/plugin off`'s inverse and never widens: a plugin
    installed for this project alone, switched off and on, is this project's
    alone again."""

    def test_off_and_on_keeps_it_this_projects(self):
        self.install_p("--scope project ")
        self.typed(self.app(), "/plugin off p")
        out = self.typed(self.app(), "/plugin on p")
        inst = self.store.load()["local/p"]
        self.assertTrue(inst.enabled)
        self.assertEqual(inst.only_in, [SCOPE])
        self.assertNotIn("everywhere", out)
        self.assertIn("this project only", out)

    def test_on_everywhere_of_an_everywhere_plugin_says_what_it_said(self):
        self.install_p()
        self.typed(self.app(), "/plugin off p")
        out = self.typed(self.app(), "/plugin on p")
        self.assertIn("p on everywhere", out)

    def test_on_here_for_another_projects_plugin_is_refused_with_the_way(
        self,
    ):
        self.install_p("--scope project ")
        self.record(only_in=[OTHER])
        out = self.typed(self.app(), "/plugin on p here")
        inst = self.store.load()["local/p"]
        self.assertEqual(inst.only_in, [OTHER])
        self.assertIn("another project", out)
        self.assertIn("/plugin install --scope project", out)


class PluginInfoSaysWhere(_Plugin):
    def test_info_names_the_projects_it_is_installed_for(self):
        self.install_p("--scope project ")
        app = self.app()
        out = self.typed(app, "/plugin info p")
        printed = out + " ".join(str(p) for p in self.panels)
        self.assertIn("installed for this project only", printed)


import tests.test_pickers_plugins as _pp  # noqa: E402


class _PluginDialog(_pp._Plugins):
    """`/plugin`'s dialog in a project, a listing held on disk."""

    scope = SCOPE

    def setUp(self):
        super().setUp()
        in_scope(self, self.scope)
        self.market("mk", None)

    def app(self, **kw):
        kw.setdefault("_scope", self.scope)
        return super().app(**kw)

    @property
    def dlg(self):
        return self.sc.dialog


class PluginDialogAsksWhere(_PluginDialog):
    def test_install_says_it_asks_where(self):
        self.open()
        self.land("install")
        self.assertTrue(self.dlg.current().help.endswith(ASKS))

    def test_install_asks_where_then_the_source(self):
        self.open()
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        self.assertEqual([r.key for r in self.dlg.rows()], SCOPES)
        press(self.sc, "down", "enter")
        self.assertTrue(self.dlg.writing())
        press(self.sc, "p")
        comps = [t for t, _w in self.dlg._completions()]
        self.assertIn("p@mk", comps)
        press(self.sc, "tab", "enter")
        self.assertEqual(self.sent, ["/plugin install --scope project p@mk"])
        self.assertFalse(self.dlg.is_open)

    def test_everywhere_sends_todays_line(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "enter", "owner/repo", "enter")
        self.assertEqual(self.sent, ["/plugin install owner/repo"])

    def test_a_listed_plugins_install_asks_where_and_sends_at_once(self):
        self.open()
        self.tab("Discover")
        self.land("mk:p")
        press(self.sc, "enter")
        self.land("install")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/plugin install --scope project p@mk"])
        self.assertFalse(self.dlg.is_open)

    def test_esc_on_the_step_goes_back_to_the_plugins_page(self):
        self.open()
        self.tab("Discover")
        self.land("mk:p")
        press(self.sc, "enter")
        self.land("install")
        press(self.sc, "enter", "escape")
        self.assertEqual(self.dlg.page.title, "p")
        self.assertEqual(self.sent, [])

    def test_a_refused_install_tried_again_asks_where(self):
        from yvsai.core.doctor import extensions

        extensions.record_install(
            "q@mk", self.install.Failed("not there", "not-listed")
        )
        self.open()
        self.tab("Errors")
        press(self.sc, "enter")
        self.land("again")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin install q@mk"])


class PluginDialogWithNoProject(_PluginDialog):
    scope = "global"

    def test_install_opens_the_source_at_once(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "owner/repo", "enter")
        self.assertEqual(self.sent, ["/plugin install owner/repo"])


class PluginBrowseAsksWhere(_PluginDialog):
    def browse(self):
        from yvsai.commands.plugin import _browse_spec

        with mock.patch.object(
            self.install, "markets", lambda: {"mk": "a folder"}
        ):
            self.dlg.open(_browse_spec())

    def test_a_pick_in_browse_asks_where_first(self):
        self.browse()
        self.land("mk:p")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, ["/plugin install --scope project p@mk"])


SCOPES = ["everywhere", "project"]


from tests.test_skills_command_install import _Cmd as _SkillsCmd  # noqa: E402
from tests.test_skills_command_install import _skill, _write  # noqa: E402


class _SkillsTyped(_SkillsCmd):
    """`/skills` typed in a project: the home's folder and this project's, a
    real index reading both, the card answered by a stand-in."""

    scope = SCOPE

    def setUp(self):
        import tempfile
        from pathlib import Path

        super().setUp()
        in_scope(self, self.scope)
        self.proj = Path(tempfile.mkdtemp()) / "skills"
        has = self.scope != "global"
        self.sk.index = self.sk.SkillIndex(
            self.root, project=lambda: self.proj if has else None
        )
        self.edited: list = []

    def cmd(self, arg: str, answer: str = "once") -> str:
        from types import SimpleNamespace as NS

        from yvsai.commands.skills import cmd_skills

        def ask(what, why, **k):
            self.asked.append((what, why))
            return answer

        app = NS(
            t=self.t,
            screen=NS(ask_approval=ask),
            _on_prompt_change=lambda: None,
            _skills_installed=self.told.append,
            open_in_editor=self.edited.append,
        )
        cmd_skills(app, arg)
        return self.buf.getvalue()


class SkillsInstallTyped(_SkillsTyped):
    def setUp(self):
        super().setUp()
        _write(self.src, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))

    def test_the_flag_installs_into_this_projects_folder(self):
        out = self.cmd(f"install --scope project {self.src / 'pdf'}")
        card, why = self.asked[0]
        self.assertIn("Only this project", card)
        self.assertIn(str(self.proj / "pdf"), card)
        self.assertIn(str(self.proj), why)
        self.assertTrue((self.proj / "pdf/SKILL.md").is_file())
        self.assertFalse((self.root / "pdf").exists())
        self.assertIn("this project only", out)

    def test_no_flag_installs_everywhere_and_the_card_says_so(self):
        out = self.cmd(f"install {self.src / 'pdf'}")
        card, _ = self.asked[0]
        self.assertIn("Everywhere", card)
        self.assertTrue((self.root / "pdf/SKILL.md").is_file())
        self.assertFalse(self.proj.exists())
        self.assertNotIn("this project", out)

    def test_over_a_home_skill_the_card_says_what_it_stands_in_front_of(self):
        _write(self.root, "pdf/SKILL.md", _skill("pdf", "Mine."))
        self.cmd(f"install --scope project {self.src / 'pdf'}")
        card, _ = self.asked[0]
        self.assertIn("used in this project over the installed pdf", card)
        self.assertIn(str(self.root / "pdf"), card)
        self.assertTrue((self.root / "pdf/SKILL.md").is_file())
        self.assertTrue((self.proj / "pdf/SKILL.md").is_file())

    def test_everywhere_under_this_projects_own_is_refused_before_a_card(self):
        _write(self.proj, "pdf/SKILL.md", _skill("pdf", "Ours."))
        out = self.cmd(f"install {self.src / 'pdf'}")
        self.assertEqual(self.asked, [])
        self.assertIn("this project has its own skill named pdf", out)
        self.assertFalse((self.root / "pdf").exists())

    def test_an_unknown_scope_is_refused_naming_the_two(self):
        out = self.cmd(f"install --scope local {self.src / 'pdf'}")
        self.assertEqual(self.asked, [])
        self.assertIn("everywhere", out)
        self.assertIn("project", out)
        self.assertNotIn("reading", out)


class SkillsInstallWithNoProject(_SkillsTyped):
    scope = "global"

    def test_project_is_refused_before_anything_is_read(self):
        _write(self.src, "pdf/SKILL.md", _skill("pdf", "Use for PDFs."))
        out = self.cmd(f"install --scope project {self.src / 'pdf'}")
        self.assertEqual(self.asked, [])
        self.assertIn("no project here", out)
        self.assertNotIn("reading", out)
        self.assertFalse((self.root / "pdf").exists())

    def test_new_and_accept_are_refused_too(self):
        out = self.cmd("new --scope project tidy when the tree is messy")
        self.assertIn("no project here", out)
        self.assertEqual(self.edited, [])
        self.sk.index.draft("shape", "propose a layout", "steps")
        out = self.cmd("accept --scope project shape")
        self.assertEqual(self.asked, [])
        self.assertIn("no project here", out)


class SkillsNewTyped(_SkillsTyped):
    def test_the_flag_makes_it_in_this_projects_folder(self):
        out = self.cmd("new --scope project tidy when the tree is messy")
        made = self.proj / "tidy/SKILL.md"
        self.assertTrue(made.is_file())
        self.assertEqual(self.edited, [str(made)])
        self.assertFalse((self.root / "tidy").exists())
        self.assertIn("this project only", out)

    def test_no_flag_makes_it_in_the_homes(self):
        self.cmd("new tidy when the tree is messy")
        self.assertTrue((self.root / "tidy/SKILL.md").is_file())
        self.assertFalse((self.proj / "tidy").exists())

    def test_the_usage_names_the_flag(self):
        out = self.cmd("new --scope project")
        self.assertIn("/skills new [--scope project]", out)


class SkillsAcceptTyped(_SkillsTyped):
    def setUp(self):
        super().setUp()
        self.sk.index.draft(
            "shape", "propose a layout", "steps", scope="project"
        )

    def test_the_flag_makes_it_live_in_this_projects_folder(self):
        out = self.cmd("accept --scope project shape")
        card, _ = self.asked[0]
        self.assertIn(str(self.proj / "shape"), card)
        self.assertIn("Only this project", card)
        self.assertTrue((self.proj / "shape/SKILL.md").is_file())
        self.assertIn("this project only", out)

    def test_no_flag_is_the_home_and_the_card_says_what_was_proposed(self):
        self.cmd("accept shape")
        card, _ = self.asked[0]
        self.assertIn(str(self.root / "shape"), card)
        self.assertIn("Everywhere", card)
        self.assertIn("proposed it for this project only", card)
        self.assertIn("/skills accept --scope project shape", card)
        self.assertTrue((self.root / "shape/SKILL.md").is_file())

    def test_the_card_says_nothing_of_a_proposal_it_follows(self):
        self.cmd("accept --scope project shape")
        card, _ = self.asked[0]
        self.assertNotIn("proposed it", card)

    def test_a_no_leaves_it_a_draft(self):
        self.cmd("accept --scope project shape", answer="deny")
        self.assertFalse((self.proj / "shape").exists())
        self.assertIn("shape", [d.name for d in self.sk.index.drafts()])


class _SkillsDialog(_pp._Skills):
    """`/skills`' dialog in a project, the module's own index."""

    scope = SCOPE

    def setUp(self):
        in_scope(self, self.scope)
        super().setUp()
        import shutil

        proj = paths.project_skills_dir()
        if proj is not None:
            self.addCleanup(shutil.rmtree, proj, True)

    def app(self, **kw):
        kw.setdefault("_scope", self.scope)
        return super().app(**kw)

    @property
    def dlg(self):
        return self.sc.dialog


class SkillsDialogAsksWhere(_SkillsDialog):
    def test_install_and_new_say_they_ask_where(self):
        self.open()
        for key in ("install", "new"):
            self.land(key)
            self.assertTrue(self.dlg.current().help.endswith(ASKS), key)

    def test_install_asks_where_then_the_source(self):
        self.open()
        self.land("install")
        self.assertEqual(self.dlg.current().label, "Install…")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        self.assertEqual([r.key for r in self.dlg.rows()], SCOPES)
        press(self.sc, "down", "enter")
        self.assertTrue(self.dlg.writing())
        press(self.sc, "owner/repo/skills/pdf", "enter")
        self.assertEqual(
            self.sent,
            ["/skills install --scope project owner/repo/skills/pdf"],
        )
        self.assertFalse(self.dlg.is_open)

    def test_everywhere_sends_todays_line(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "enter", "owner/repo", "enter")
        self.assertEqual(self.sent, ["/skills install owner/repo"])

    def test_new_asks_where_then_its_name_and_sentence(self):
        self.open()
        self.land("new")
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.title, STEP)
        press(self.sc, "down", "enter", "tidy", "enter")
        self.assertEqual(self.sent, [])  # a name alone is not enough
        press(self.sc, " when the tree is messy", "enter")
        self.assertEqual(
            self.sent,
            ["/skills new --scope project tidy when the tree is messy"],
        )

    def test_a_drafts_accept_asks_where_starting_on_its_proposal(self):
        tag = self.draft.split("-")[1]
        mine = f"here-{tag}"
        self.ix.draft(mine, "for this one", "steps", scope="project")
        self.addCleanup(self._gone, mine)
        for name, sel, line in (
            (self.draft, "everywhere", f"/skills accept {self.draft}"),
            (mine, "project", f"/skills accept --scope project {mine}"),
        ):
            with self.subTest(name=name):
                self.sent.clear()
                self.open()
                self.tab("Drafts")
                self.land(name)
                press(self.sc, "enter")
                self.land("accept")
                press(self.sc, "enter")
                self.assertEqual(self.dlg.page.title, STEP)
                self.assertEqual(self.dlg.current().key, sel)
                self.assertEqual(self.dlg.current().tail, "proposed")
                press(self.sc, "enter")
                self.assertEqual(self.sent, [line])
                self.assertFalse(self.dlg.is_open)

    def test_esc_on_the_step_goes_back_to_the_draft(self):
        self.open()
        self.tab("Drafts")
        self.land(self.draft)
        press(self.sc, "enter")
        self.land("accept")
        press(self.sc, "enter", "escape")
        self.assertEqual(self.dlg.page.title, self.draft)
        self.assertEqual(self.sent, [])


class SkillsRowsSayWhoseTheyAre(_SkillsDialog):
    def setUp(self):
        super().setUp()
        self.mine = f"ours-{self.skill.split('-')[1]}"
        self.ix.create(self.mine, "when this project builds", scope="project")
        self.ix.refresh(force=True)
        self.addCleanup(self._gone, self.mine)

    def test_a_project_skill_says_this_project_and_a_homes_does_not(self):
        rows = {r.key: r for r in self.open() and self.dlg.rows()}
        self.assertTrue(rows[self.mine].tail.startswith("this project"))
        self.assertNotIn("this project", rows[self.skill].tail)

    def test_its_page_says_which_folder_it_came_from(self):
        self.open()
        self.land(self.mine)
        press(self.sc, "enter")
        text = "\n".join(self.grid())
        self.assertIn("this project's skills folder", text)

    def test_over_a_homes_skill_its_page_says_which_it_stands_in_front_of(
        self,
    ):
        self.ix.create(self.mine, "the home's copy")
        self.ix.refresh(force=True)
        self.open()
        self.land(self.mine)
        press(self.sc, "enter")
        text = "\n".join(self.grid())
        self.assertIn("this project's skills folder", text)
        self.assertIn("Over", text)
        self.assertIn("every other project", text)


class SkillsDialogWithNoProject(_SkillsDialog):
    scope = "global"

    def test_install_and_new_open_their_fields_at_once(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "owner/repo", "enter")
        self.assertEqual(self.sent, ["/skills install owner/repo"])

    def test_accept_sends_todays_line_at_once(self):
        self.open()
        self.tab("Drafts")
        self.land(self.draft)
        press(self.sc, "enter")
        self.land("accept")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/skills accept {self.draft}"])


class AProjectsSkillsAreReadUnderTheFence(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from yvsai.core import sandbox

        was = (sandbox.mode, sandbox.extra_roots, sandbox.delegation)
        self.addCleanup(lambda: sandbox.configure(*was))
        in_scope(self)
        self.work = Path(tempfile.mkdtemp())
        self.proj = paths.project_skills_dir()
        self.addCleanup(shutil.rmtree, self.proj, True)
        (self.proj / "tidy").mkdir(parents=True)
        (self.proj / "tidy/SKILL.md").write_text("PROJECTSKILL")
        sandbox.configure("workspace", "")

    def test_in_process_it_reads_and_does_not_write(self):
        from yvsai.core import sandbox

        f = str(self.proj / "tidy/SKILL.md")
        self.assertIn(str(self.proj), sandbox.state_reads())
        self.assertTrue(sandbox.readable(f, str(self.work)))
        self.assertFalse(sandbox.writable(f, str(self.work)))

    def test_a_fenced_shell_reads_it(self):
        import subprocess

        from yvsai.core import sandbox

        if not (sandbox.available() or sandbox.bwrap_available()):
            self.skipTest("no read fence on this kernel")
        argv = sandbox.wrap(
            ["/bin/cat", str(self.proj / "tidy/SKILL.md")],
            "workspace",
            [str(self.work)],
        )
        p = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        self.assertIn("PROJECTSKILL", p.stdout + p.stderr)


class WithNoProjectTheFenceAddsNothing(unittest.TestCase):
    def test_none_is_not_a_folder_named_none(self):
        import tempfile

        from yvsai.core import sandbox

        in_scope(self, "global")
        # `str(None)` is "None", which is a folder in some working
        # folder.
        here = os.getcwd()
        d = tempfile.mkdtemp()
        os.mkdir(os.path.join(d, "None"))
        os.chdir(d)
        self.addCleanup(os.chdir, here)
        reads = sandbox.state_reads()
        self.assertNotIn("None", reads)
        self.assertFalse(any(r.endswith("/None") for r in reads), reads)
