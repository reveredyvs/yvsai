"""`/plugin` and `/skills` on the picker kit."""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press
from tests.plugin_fixtures import Home, skills_only, with_hook
from yvsai import commands
from yvsai.ui import dialog as D
from yvsai.ui import render, theme
from yvsai.ui.render import visible_len

commands.load()


def _lines(frags) -> list[str]:
    """Fragments as the text lines they draw."""
    return "".join(t for _s, t in frags).split("\n")


class _Plugins(Home, Rig):
    COLS, ROWS = 110, 34

    def setUp(self):
        Home.setUp(self)
        Rig.setUp(self)

    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            screen=self.sc,
            _scope="proj",
        )
        base.update(kw)
        return NS(**base)

    def installed(self, files=None):
        src = self.plugin(files or skills_only("p"))
        p = self.install.prepare(str(src))
        try:
            return self.install.commit(p, True, {})
        finally:
            self.install.discard(p)

    def market(self, name="mk", entries=None):
        from tests.test_plugin_install import market_folder

        return self.install.add_market(str(market_folder(self, name, entries)))

    def open(self, **kw):
        commands.get("plugin").handler(self.app(**kw), "")
        return self.grid()

    def row_keys(self):
        return [r.key for r in self.sc.dialog.rows()]

    def tab(self, name):
        names = [n for n, _r in self.sc.dialog.tabs()]
        while names[self.sc.dialog.tab] != name:
            press(self.sc, "tab")

    def land(self, key):
        """The highlight on the row `key`, by the arrows a user presses."""
        keys = self.row_keys()
        self.assertIn(key, keys)
        while self.sc.dialog.current().key != key:
            press(self.sc, "down")


class ThePluginDialog(_Plugins):
    def test_bare_opens_four_tabs_in_words(self):
        self.installed()
        rows = self.open()
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()],
            ["Installed", "Discover", "Marketplaces", "Errors"],
        )
        self.row_with(rows, "Plugins")
        self.row_with(rows, "1 installed")
        self.row_with(rows, "Search plugins…")
        line = self.row_with(rows, "❯ p")
        self.assertIn("● on", line)
        self.assertIn("1.0.0", line)
        self.assertIn("›", line)

    def test_the_install_row_is_last_and_said_in_words(self):
        self.installed()
        self.open()
        self.assertEqual(self.row_keys()[-1], "install")
        row = self.sc.dialog.rows()[-1]
        self.assertEqual(row.label, "Install…")
        # Where from, in a few words beside it; the sentence under the
        # list.
        self.assertTrue(row.tail.strip())
        self.assertNotEqual(row.tail, row.said())

    def test_a_pages_rows_say_their_sentence_once(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        rows = self.grid()
        self.assertNotIn("newer version", self.row_with(rows, "  Update"))
        self.assertNotIn("Uninstall", self.row_with(rows, "  Remove…"))
        self.assertNotIn("where this was", self.row_with(rows, "  Back"))
        self.assertNotIn("any project", self.row_with(rows, "❯ On every"))
        self.row_with(rows, "loads none of it in any project")

    def test_enter_opens_the_page_and_esc_comes_back_to_it(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "Plugins › p")
        self.row_with(rows, "Esc to go back")
        for word in ("Version", "1.0.0", "Source", "Fence", "fenced"):
            self.row_with(rows, word)
        self.row_with(rows, "Holds")
        self.row_with(rows, "1 skill")
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, "local/p")
        self.row_with(self.grid(), "❯ p")

    def test_space_switches_it_off_everywhere(self):
        self.installed()
        self.open()
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/plugin off local/p"])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertIn("○ off", self.row_with(self.grid(), "❯ p"))

    def test_off_in_this_project_switches_back_on_here(self):
        inst = self.installed()
        items = self.store.load()
        items[inst.id].off_in = ["proj"]
        self.store.save(items)
        rows = self.open()
        self.assertIn("off here", self.row_with(rows, "❯ p"))
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/plugin on local/p here"])

    def test_the_pages_switches_are_the_typed_lines(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        self.land("on")
        press(self.sc, "space")
        self.land("here")
        press(self.sc, "space")
        self.assertEqual(
            self.sent, ["/plugin off local/p", "/plugin off local/p here"]
        )

    def test_update_sends_its_line_and_closes(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        self.land("update")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin update local/p"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_remove_is_asked_by_the_dispatcher_and_closes(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        self.land("remove")
        self.assertEqual(self.sc.dialog.current().label, "Remove…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin remove local/p"])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("remove", commands.get("plugin").confirm)

    def test_the_fence_page_picks_with_the_typed_line(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        self.land("fence")
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "Plugins › p › Fence")
        self.assertIn("✓", self.row_with(rows, "Fenced"))
        self.land("off")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin fence local/p off"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_where_no_fence_can_be_built_fenced_says_so(self):
        self.installed()
        self.fence = False
        self.open()
        press(self.sc, "enter")
        self.land("fence")
        press(self.sc, "enter")
        on = next(r for r in self.sc.dialog.rows() if r.key == "on")
        self.assertTrue(on.off)

    def test_configure_opens_its_settings_as_rows(self):
        self.installed(with_hook("p"))
        self.open()
        press(self.sc, "enter")
        self.land("configure")
        press(self.sc, "enter")
        self.row_with(self.grid(), "Plugins › p › Settings")
        region = next(r for r in self.sc.dialog.rows() if r.key == "REGION")
        self.assertEqual(region.line("eu"), "/plugin config p REGION eu")

    def test_an_unset_setting_reads_its_default(self):
        files = skills_only("p")
        files[".claude-plugin/plugin.json"] = {
            "name": "p",
            "version": "1.0.0",
            "userConfig": {
                "LEVEL": {
                    "type": "string",
                    "options": ["strict", "normal"],
                    "default": "normal",
                }
            },
        }
        self.installed(files)
        self.open()
        press(self.sc, "enter")
        self.land("configure")
        press(self.sc, "enter")
        level = next(r for r in self.sc.dialog.rows() if r.key == "LEVEL")
        self.assertEqual(level.value(), "normal")
        drawn = self.row_with(self.grid(), "LEVEL")
        self.assertNotIn("—", drawn)
        self.assertEqual(drawn.count("LEVEL"), 1)
        self.assertEqual(level.said(), "One of strict or normal.")

    def test_configure_is_off_where_it_asks_for_nothing(self):
        self.installed()
        self.open()
        press(self.sc, "enter")
        row = next(r for r in self.sc.dialog.rows() if r.key == "configure")
        self.assertTrue(row.off)

    def test_a_category_groups_the_installed(self):
        files = skills_only("p")
        files[".claude-plugin/plugin.json"] = {
            "name": "p",
            "version": "1.0.0",
            "interface": {"category": "Dev", "displayName": "Pretty"},
        }
        self.installed(files)
        rows = self.open()
        self.assertEqual(self.sc.dialog.rows()[0].group, "Dev")
        self.row_with(rows, "Dev")

    def test_grouped_install_sits_under_a_heading_of_its_own(self):
        files = skills_only("p")
        files[".claude-plugin/plugin.json"] = {
            "name": "p",
            "version": "1.0.0",
            "interface": {"category": "Dev"},
        }
        self.installed(files)
        rows = self.open()
        install = next(r for r in self.sc.dialog.rows() if r.key == "install")
        self.assertEqual(install.group, "Add")
        at = rows.index(self.row_with(rows, "Install…"))
        self.assertEqual(rows[at - 1].strip().strip("│").strip(), "Add")

    def test_ungrouped_install_has_no_heading(self):
        self.installed()
        self.open()
        install = next(r for r in self.sc.dialog.rows() if r.key == "install")
        self.assertEqual(install.group, "")


class Discover(_Plugins):
    """The listings already held on disk, and nothing fetched to fill the tab:
    a marketplace that has never been read is said on its own tab and read only
    when somebody asks."""

    MARKETS: tuple = (("mk", None),)

    def setUp(self):
        super().setUp()
        for name, entries in self.MARKETS:
            self.market(name, entries)
        self.fetched = []
        from yvsai.store.plugins import fetch as pf

        def refuse(*a, **k):
            self.fetched.append(a)
            raise AssertionError("fetched on open")

        for target, name in (
            (self.install, "_fetch_market"),
            (pf, "fetch"),
        ):
            p = mock.patch.object(target, name, refuse)
            p.start()
            self.addCleanup(p.stop)

    def test_it_lists_the_held_listing_and_fetches_nothing(self):
        self.open()
        self.tab("Discover")
        keys = self.row_keys()
        self.assertIn("mk:p", keys)
        self.assertIn("mk:n", keys)
        self.assertEqual(self.fetched, [])

    def test_enter_opens_its_page_and_install_is_the_typed_line(self):
        self.open()
        self.tab("Discover")
        self.land("mk:p")
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "Plugins › p")
        self.row_with(rows, "Marketplace")
        self.land("install")
        self.assertEqual(self.sc.dialog.current().label, "Install…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin install p@mk"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_one_that_cannot_install_here_says_why_and_opens_nothing(self):
        self.open()
        self.tab("Discover")
        self.land("mk:n")
        row = self.sc.dialog.current()
        self.assertTrue(row.off.strip())
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sent, [])

    def test_the_install_field_completes_from_the_held_listings(self):
        self.open()
        self.land("install")
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "Plugins › Install")
        self.assertTrue(self.sc.dialog.writing())
        press(self.sc, "p")
        comps = [t for t, _w in self.sc.dialog._completions()]
        self.assertIn("p@mk", comps)
        self.assertNotIn("n@mk", comps)
        press(self.sc, "tab")
        self.assertEqual(self.sc.dialog.entry.text, "p@mk")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin install p@mk"])
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.fetched, [])

    def test_the_install_field_sends_what_was_typed(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "owner/repo", "enter")
        self.assertEqual(self.sent, ["/plugin install owner/repo"])

    def test_an_empty_install_sends_nothing(self):
        self.open()
        self.land("install")
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)


class OneListingByCategory(Discover):
    """One listing held is grouped by the category its entries give, those with
    none last; several are grouped by listing."""

    MARKETS = (
        (
            "cat",
            [
                {"name": "p", "source": "./plugins/p", "category": "Dev"},
                {
                    "name": "q",
                    "source": "./plugins/p",
                    "category": "Docs",
                    "skills": ["./s"],
                    "hooks": {"Stop": []},
                },
                {"name": "r", "source": "./plugins/p"},
            ],
        ),
    )
    test_it_lists_the_held_listing_and_fetches_nothing = None
    test_enter_opens_its_page_and_install_is_the_typed_line = None
    test_one_that_cannot_install_here_says_why_and_opens_nothing = None
    test_the_install_field_completes_from_the_held_listings = None

    def test_grouped_by_category_with_none_last(self):
        self.open()
        self.tab("Discover")
        self.assertEqual(
            [(r.key, r.group) for r in self.sc.dialog.rows()],
            [("cat:p", "Dev"), ("cat:q", "Docs"), ("cat:r", "Other")],
        )

    def test_what_it_holds_is_said_as_a_list(self):
        self.open()
        self.tab("Discover")
        self.land("cat:q")
        press(self.sc, "enter")
        self.row_with(self.grid(), "hooks, skills")


class TwoListings(OneListingByCategory):
    MARKETS = (*OneListingByCategory.MARKETS, ("mk", None))
    test_grouped_by_category_with_none_last = None
    test_what_it_holds_is_said_as_a_list = None

    def test_two_listings_are_grouped_by_listing(self):
        self.open()
        self.tab("Discover")
        groups = {r.group for r in self.sc.dialog.rows()}
        self.assertEqual(groups, {"cat", "mk"})


class AStrangersListing(Discover):
    MARKETS = (
        (
            "odd",
            [
                {
                    "name": "x; rm -rf ~",
                    "source": "./plugins/p",
                    "description": "line one\nline two\x1b[31m red",
                },
                {"name": "p", "source": "./plugins/p", "description": "ok"},
            ],
        ),
    )

    # The rest of Discover is about "mk", which this home has not added.
    test_it_lists_the_held_listing_and_fetches_nothing = None
    test_enter_opens_its_page_and_install_is_the_typed_line = None
    test_one_that_cannot_install_here_says_why_and_opens_nothing = None
    test_the_install_field_completes_from_the_held_listings = None

    def test_a_strangers_text_is_one_line_and_composes_nothing(self):
        self.open()
        self.tab("Discover")
        rows = self.grid()
        for r in rows:
            self.assertNotIn("\x1b", r)
        bad = next(r for r in self.sc.dialog.rows() if "rm" in r.key)
        self.assertTrue(bad.off)
        self.assertIsNone(bad.page)
        self.assertNotIn("\n", bad.said())


class Marketplaces(_Plugins):
    def setUp(self):
        super().setUp()
        self.market()

    def test_a_row_a_marketplace_with_what_it_holds(self):
        self.open()
        self.tab("Marketplaces")
        rows = self.grid()
        self.assertIn("2 plugins", self.row_with(rows, "mk"))
        self.assertIn("not read yet", self.row_with(rows, "anthropic"))

    def test_its_page_updates_and_removes_by_the_typed_lines(self):
        self.open()
        self.tab("Marketplaces")
        self.land("market:mk")
        press(self.sc, "enter")
        self.row_with(self.grid(), "Plugins › mk")
        self.land("update")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin marketplace update mk"])
        self.assertFalse(self.sc.dialog.is_open)
        self.open()
        self.tab("Marketplaces")
        self.land("market:mk")
        press(self.sc, "enter")
        self.land("remove")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/plugin marketplace remove mk")
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_built_in_one_is_read_on_request_and_never_removed(self):
        self.open()
        self.tab("Marketplaces")
        self.land("market:claude-plugins-official")
        press(self.sc, "enter")
        keys = self.row_keys()
        self.assertNotIn("remove", keys)
        self.land("update")
        press(self.sc, "enter")
        self.assertEqual(
            self.sent,
            ["/plugin marketplace update claude-plugins-official"],
        )

    def test_add_is_a_field(self):
        self.open()
        self.tab("Marketplaces")
        self.land("add")
        press(self.sc, "enter", "owner/listing", "enter")
        self.assertEqual(self.sent, ["/plugin marketplace add owner/listing"])
        self.assertFalse(self.sc.dialog.is_open)


class Errors(_Plugins):
    def test_none_is_said_in_words_and_sends_nothing(self):
        self.open()
        self.tab("Errors")
        (row,) = self.sc.dialog.rows()
        self.assertEqual(row.label, "No errors")
        self.row_with(self.grid(), "would be listed here")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_a_failed_npm_install_offers_the_retry(self):
        from yvsai.store.plugins import node

        self.installed()
        with mock.patch.object(
            node, "mark", lambda inst: "npm install failed"
        ):
            self.open()
        self.tab("Errors")
        rows = self.grid()
        self.row_with(rows, "npm install failed")
        press(self.sc, "enter")
        self.row_with(self.grid(), "Plugins › p")
        self.land("retry")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin update local/p"])

    def test_a_refused_install_offers_it_again(self):
        from yvsai.core.doctor import extensions

        extensions.record_install(
            "q@mk", self.install.Failed("not there", "not-listed")
        )
        self.open()
        self.tab("Errors")
        row = self.sc.dialog.current()
        self.assertIn("q@mk", row.label)
        # This program's sentence for the kind, never the error's
        # words.
        self.assertIn("lists no plugin of that name", row.said())
        self.assertNotIn("not there", row.said())
        press(self.sc, "enter")
        self.land("again")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/plugin install q@mk"])

    def test_one_a_retry_cannot_change_offers_no_retry(self):
        from yvsai.core.doctor import extensions

        extensions.record_install(
            "q@mk", self.install.Failed("over the limit", "too-large")
        )
        self.open()
        self.tab("Errors")
        press(self.sc, "enter")
        self.assertNotIn("again", self.row_keys())


class ReadingIsCheap(_Plugins):
    """Opening reads what `/plugin` already read: the record and each plugin's
    plan."""

    def test_no_folder_is_hashed_on_open(self):
        from yvsai.store.plugins import runs

        self.installed()
        calls = []
        with mock.patch.object(
            runs, "runs_of", lambda *a, **k: calls.append(a) or ("", [])
        ):
            self.open()
            press(self.sc, "enter", "escape")
            for t in ("Discover", "Marketplaces", "Errors"):
                self.tab(t)
                self.grid()
        self.assertEqual(calls, [])


class WithNoScreen(_Plugins):
    def test_it_prints_what_it_printed(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        commands.get("plugin").handler(self.app(screen=None), "")
        self.assertIn("browse the marketplaces", out.getvalue())

    def test_from_the_phone_it_is_the_panel(self):
        commands.get("plugin").handler(self.app(_no_dialog=True), "")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(self.sc._aside["title"], "plugins")


class Widths(_Plugins):
    def check(self):
        rows = self.grid()
        self.assertFalse([r for r in rows if "too small" in r.lower()])
        dlg = self.sc.dialog
        for part in (dlg._top(), dlg._tabs_line(), dlg._body()):
            for line in _lines(part):
                self.assertLessEqual(visible_len(line), self.cols, line)

    def test_every_tab_and_page_fits(self):
        self.installed(with_hook("p"))
        self.market()
        for cols, height in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, height
                self.open()
                self.check()
                press(self.sc, "enter")
                self.check()
                press(self.sc, "escape")
                for t in ("Discover", "Marketplaces", "Errors"):
                    self.tab(t)
                    self.check()
                    press(self.sc, "enter")
                    self.check()
                    while self.sc.dialog.depth() > 1:
                        press(self.sc, "escape")
                self.sc.dialog.close()


class _Skills(_Plugins):
    """`skills.index` is a module singleton bound to the home the suite set at
    import, so every name made here is unique to the test, as `test_panel_pick`
    does it."""

    def setUp(self):
        super().setUp()
        import uuid

        from yvsai.store import skills

        tag = uuid.uuid4().hex[:8]
        self.ix = skills.index
        self.skill = f"dig-{tag}"
        self.draft = f"shape-{tag}"
        self.ix.create(self.skill, "when a build fails")
        self.ix.draft(self.draft, "propose a layout", "# body\nsteps\n")
        self.ix.refresh(force=True)
        for name in (self.skill, self.draft):
            self.addCleanup(self._gone, name)
        self.edited = []

    def _gone(self, name):
        import shutil

        for d in (self.ix.root / name, self.ix.drafts_dir() / name):
            shutil.rmtree(d, ignore_errors=True)
        self.ix.refresh(force=True)

    def app(self, **kw):
        kw.setdefault("open_in_editor", self.edited.append)
        return super().app(**kw)

    def open(self, **kw):
        commands.get("skills").handler(self.app(**kw), "")
        return self.grid()


class TheSkillsDialog(_Skills):
    def test_bare_opens_installed_and_drafts_in_words(self):
        rows = self.open()
        self.assertTrue(self.sc.dialog.is_open)
        self.assertEqual(
            [n for n, _r in self.sc.dialog.tabs()], ["Installed", "Drafts"]
        )
        self.row_with(rows, "Skills")
        self.row_with(rows, "Search skills…")
        self.assertIn(self.skill, self.row_keys())

    def test_enter_opens_its_page_and_show_is_the_typed_line(self):
        self.open()
        self.land(self.skill)
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, f"Skills › {self.skill}")
        self.row_with(rows, "when a build fails")
        self.row_with(rows, "SKILL.md")
        self.land("show")
        # Its acts are names; the sentence is the one under the list.
        self.assertNotIn(
            "in your editor", self.row_with(self.grid(), "  Edit")
        )
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/skills show {self.skill}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_edit_is_the_typed_line(self):
        self.open()
        self.land(self.skill)
        press(self.sc, "enter")
        self.land("edit")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/skills edit {self.skill}"])

    def test_esc_comes_back_to_the_row(self):
        self.open()
        self.land(self.skill)
        press(self.sc, "enter", "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sc.dialog.current().key, self.skill)

    def test_install_and_new_are_fields(self):
        self.open()
        self.land("install")
        self.assertEqual(self.sc.dialog.current().label, "Install…")
        press(self.sc, "enter", "owner/repo/skills/pdf", "enter")
        self.assertEqual(self.sent, ["/skills install owner/repo/skills/pdf"])
        self.assertFalse(self.sc.dialog.is_open)
        self.open()
        self.land("new")
        press(self.sc, "enter", "tidy when the tree is messy", "enter")
        self.assertEqual(
            self.sent[-1], "/skills new tidy when the tree is messy"
        )

    def test_grouped_install_and_new_sit_under_a_heading_of_their_own(self):
        from pathlib import Path

        from yvsai.store import skills

        def sk(name, plugin):
            return NS(
                name=name,
                description="does a thing",
                short="does a thing",
                plugin=plugin,
                path=Path("/nonexistent") / name / "SKILL.md",
                allowed_tools=[],
            )

        ix = NS(
            refresh=lambda **k: None,
            skills={
                "mine": sk("mine", ""),
                "kit:jot": sk("kit:jot", "local/kit"),
            },
            drafts=lambda: [],
        )
        with mock.patch.object(skills, "index", ix):
            self.open()
        got = {r.key: r.group for r in self.sc.dialog.rows()}
        self.assertEqual(got["install"], "Add")
        self.assertEqual(got["new"], "Add")
        self.assertEqual(got["kit:jot"], "plugin local/kit")

    def test_ungrouped_install_has_no_heading(self):
        self.open()
        got = {r.key: r.group for r in self.sc.dialog.rows()}
        self.assertEqual(got["install"], "")

    def test_new_wants_a_name_and_a_description(self):
        self.open()
        self.land("new")
        press(self.sc, "enter", "tidy", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)


class Drafts(_Skills):
    def test_enter_on_a_draft_reads_it_and_never_accepts(self):
        self.open()
        self.tab("Drafts")
        self.land(self.draft)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        rows = self.grid()
        self.row_with(rows, f"Skills › {self.draft}")
        self.row_with(rows, "propose a layout")
        # The page opens on reading it, never on the yes.
        self.assertEqual(self.sc.dialog.current().key, "show")

    def test_its_acts_are_the_typed_lines(self):
        for key, line in (
            ("show", f"/skills show-draft {self.draft}"),
            ("accept", f"/skills accept {self.draft}"),
            ("reject", f"/skills reject {self.draft}"),
        ):
            with self.subTest(key=key):
                self.sent.clear()
                self.open()
                self.tab("Drafts")
                self.land(self.draft)
                press(self.sc, "enter")
                self.land(key)
                press(self.sc, "enter")
                self.assertEqual(self.sent, [line])
                self.assertFalse(self.sc.dialog.is_open)

    def test_accept_is_asked_first(self):
        self.open()
        self.tab("Drafts")
        self.land(self.draft)
        press(self.sc, "enter")
        accept = next(r for r in self.sc.dialog.rows() if r.key == "accept")
        self.assertEqual(accept.label, "Accept…")


class SkillsWithNoScreen(_Skills):
    def test_it_prints_what_it_printed(self):
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        commands.get("skills").handler(self.app(screen=None), "")
        self.assertIn(self.skill, out.getvalue())

    def test_from_the_phone_it_is_the_panel(self):
        commands.get("skills").handler(self.app(_no_dialog=True), "")
        self.assertFalse(self.sc.dialog.is_open)
        self.assertEqual(
            [tab[0] for tab in self.sc._aside["tabs"]],
            ["installed", "drafts"],
        )


class SkillsWidths(_Skills):
    def test_every_tab_and_page_fits(self):
        for cols, height in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, height
                self.open()
                for t in ("Installed", "Drafts"):
                    self.tab(t)
                    Widths.check(self)
                    press(self.sc, "enter")
                    Widths.check(self)
                    while self.sc.dialog.depth() > 1:
                        press(self.sc, "escape")
                self.sc.dialog.close()


class TheTypedForms(_Plugins):
    """Every typed form keeps its words: a dialog is for the bare form alone."""

    def test_the_commands_open_dialogs(self):
        for name in ("plugin", "skills"):
            self.assertTrue(commands.get(name).dialog, name)

    def test_reload_stays_one_press(self):
        self.assertFalse(getattr(commands.get("reload"), "dialog", False))


class EveryLineIsACommand(_Skills):
    """Every line any row can send, on the root and on every page below it, put
    to the dispatcher's own reading of it."""

    def setUp(self):
        super().setUp()
        self.installed(with_hook("p"))
        self.market()

    def lines(self, spec):
        from tests.test_command_dialogs import composed

        out = []
        todo = [spec.tabs]
        while todo:
            tabs = todo.pop()
            out += composed(NS(tabs=tabs))
            for _n, rows in tabs:
                for r in rows:
                    if r.page is None or r.off:
                        continue
                    page = r.page()
                    if page.kind == D.FIELD:
                        out.append(r.line("a b"))
                    else:
                        todo.append(page.tabs)
        return out

    def test_every_line(self):
        for name in ("plugin", "skills"):
            with self.subTest(command=name):
                commands.get(name).handler(self.app(), "")
                spec = self.sc.dialog.spec
                self.sc.dialog.close()
                lines = self.lines(spec)
                self.assertTrue(lines)
                for line in lines:
                    cmd = commands.named(line)
                    self.assertIsNotNone(cmd, line)
                    self.assertFalse(commands.opens_dialog(line), line)
                    arg = line.split(None, 1)[1] if " " in line else ""
                    canon, _arg, known = commands.resolve(cmd, arg)
                    self.assertTrue(known, line)
                    self.assertIsNotNone(canon, line)


if __name__ == "__main__":
    unittest.main()
