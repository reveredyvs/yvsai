"""Group C's conversation surfaces on the picker kit: `/memory`, `/dream`,
`/goal`, `/feedback`, `/agent` and `/diff`.
"""

from __future__ import annotations

import io
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press
from yvsai import commands
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


def printed(fn) -> str:
    """What a call printed, with no screen to draw on."""
    buf = io.StringIO()
    con = render.console()
    old = con.file
    con.file = buf
    try:
        fn()
    finally:
        con.file = old
    return buf.getvalue()


class _On(Rig):
    """A real Screen and an app holding it."""

    COLS, ROWS = 120, 34

    def app(self, **kw):
        base = dict(
            settings={},
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
            _scope="proj",
        )
        base.update(kw)
        return NS(**base)

    def labels(self) -> list[str]:
        return [r.label for r in self.sc.dialog.rows()]

    def land(self, label: str) -> None:
        """Highlight the row called `label` on the page in front."""
        rows = self.sc.dialog.rows()
        for i, r in enumerate(rows):
            if r.label == label:
                self.sc.dialog.sel = i
                return
        self.fail(f"no row {label!r} in {[r.label for r in rows]}")

    def fits(self, opener) -> None:
        """At 80 and 120 columns no row is wider than the screen, and at 60 ×
        14 the dialog collapses rather than reading "window too small"."""
        for cols, rows in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols, rows=rows):
                self.cols, self.rows = cols, rows
                if self.sc.dialog.is_open:
                    self.sc.dialog.close()
                opener()
                grid = self.grid()
                text = "\n".join(grid)
                self.assertNotIn("too small", text.lower())
                for line in grid:
                    self.assertLessEqual(len(line.rstrip()), cols)
                self.assertTrue(self.sc.dialog.is_open)


# -- /memory -------------------------------------------------------------


def _rec(slug, kind="project", pinned=False, desc="", body="", tainted=False):
    return NS(
        slug=slug,
        kind=kind,
        pinned=pinned,
        description=desc,
        body=body or f"{slug} headline\n\nwhy",
        tainted=tainted,
        tier="durable",
        scope="proj",
    )


def _mem(*recs, pages=None):
    pages = pages or {}
    return NS(
        index=NS(all=lambda: list(recs)),
        scope="proj",
        read=lambda name: pages.get(name),
    )


class Memory(_On):
    def setUp(self):
        super().setUp()
        from yvsai.tools.pages_tools import PageWrite

        held = mock.patch.object(PageWrite, "pending", [])
        held.start()
        self.addCleanup(held.stop)
        self.held = PageWrite.pending
        self.mem = _mem(
            _rec("build-needs-cuda", desc="The build needs CUDA 12.4"),
            _rec("terse-replies", kind="feedback", desc="Keep replies short"),
            _rec("uses-a-3060", kind="user", pinned=True, desc="RTX 3060"),
            pages={
                "build-needs-cuda": NS(
                    kind="project",
                    tier="durable",
                    body="The build needs CUDA 12.4\n\nwhy",
                    meta={
                        "description": "The build needs CUDA 12.4",
                        "updated": "2026-11-29 14:02",
                        "author": "alpha-polaris",
                        "sources": "you 604/46 2026-09-14 13:22",
                    },
                )
            },
        )

    def open(self, **kw):
        self.app_ = self.app(pages_mem=self.mem, **kw)
        run("memory", self.app_)
        return self.grid()

    def test_bare_opens_the_pages_by_kind(self):
        grid = self.open()
        self.assertTrue(self.sc.dialog.is_open)
        self.row_with(grid, "Memory")
        self.row_with(grid, "3 pages")
        self.row_with(grid, "Search pages…")
        tabs = [n for n, _r in self.sc.dialog.tabs()]
        self.assertEqual(tabs, ["feedback", "about you", "project", "pending"])

    def test_a_row_is_the_page_and_its_description(self):
        grid = self.open()
        self.assertEqual(self.labels(), ["terse-replies"])
        self.row_with(grid, "Keep replies short")
        press(self.sc, "tab")
        rows = self.sc.dialog.rows()
        self.assertTrue(rows[0].value(), "a pinned page carries a check")
        self.assertIn("✓", self.row_with(self.grid(), "uses-a-3060"))

    def test_enter_opens_the_pages_page_and_esc_comes_back(self):
        self.open()
        press(self.sc, "tab", "tab")
        self.assertEqual(self.labels(), ["build-needs-cuda"])
        press(self.sc, "enter")
        grid = self.grid()
        self.assertEqual(self.sc.dialog.page.kind, D.DETAIL)
        self.row_with(grid, "Memory › build-needs-cuda")
        self.row_with(grid, "The build needs CUDA 12.4")
        self.row_with(grid, "2026-11-29 14:02")
        self.row_with(grid, "alpha-polaris")
        self.row_with(grid, "Esc to go back")
        self.assertEqual(
            self.labels(), ["Read in full", "Pinned", "Forget…", "Back"]
        )
        press(self.sc, "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.row_with(self.grid(), "❯ build-needs-cuda")

    def test_read_in_full_sends_view_and_closes(self):
        self.open()
        press(self.sc, "tab", "tab", "enter", "enter")
        self.assertEqual(self.sent, ["/memory view build-needs-cuda"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_pinned_is_a_switch_and_the_list_follows_it(self):
        self.open()
        press(self.sc, "tab", "tab", "enter")
        self.land("Pinned")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/memory pin build-needs-cuda"])
        self.assertTrue(self.sc.dialog.is_open)
        press(self.sc, "escape")
        self.assertTrue(self.sc.dialog.current().value())
        press(self.sc, "enter")
        self.land("Pinned")
        press(self.sc, "space")
        self.assertEqual(self.sent[-1], "/memory unpin build-needs-cuda")

    def test_forget_sends_its_line_and_closes(self):
        self.open()
        press(self.sc, "tab", "tab", "enter")
        self.land("Forget…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/memory forget build-needs-cuda"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_stamp_and_a_source_are_in_words(self):
        import datetime as dt

        stamp = "2026-11-30T15:53:40+00:00"
        local = dt.datetime.fromisoformat(stamp).astimezone()
        page = self.mem.read("build-needs-cuda")
        page.meta["updated"] = stamp
        self.open()
        press(self.sc, "tab", "tab", "enter")
        grid = self.grid()
        self.row_with(grid, local.strftime("%Y-%m-%d %H:%M"))
        self.assertNotIn("T15:53:40", "\n".join(grid))
        self.assertIn("your words", self.row_with(grid, "Source"))

    def test_back_goes_back(self):
        self.open()
        press(self.sc, "tab", "tab", "enter")
        self.land("Back")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertEqual(self.sent, [])

    def test_a_page_with_nothing_to_read_still_opens(self):
        # The store answered nothing for the name (a page forgotten by
        # a peer since the dialog opened): the row's own words stand
        # in.
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.DETAIL)
        self.row_with(self.grid(), "Keep replies short")

    def test_a_writers_text_is_one_line_and_the_line_is_the_key(self):
        self.mem = _mem(
            _rec(
                "odd",
                desc="evil\x1b]0;owned\x07 line\nbreak",
                body="evil\x1b[31m red",
            )
        )
        grid = self.open()
        text = "\n".join(grid)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        press(self.sc, "enter")
        self.land("Forget…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/memory forget odd"])

    def test_the_pending_tab_offers_each_held_write(self):
        self.held += [
            {
                "kind": "feedback",
                "body": "Run tests first\n\nwhy",
                "name": "a",
            },
            {"kind": "project", "body": "Ship on Fridays", "name": "b"},
        ]
        self.open()
        press(self.sc, "s-tab")
        self.assertEqual(
            self.labels()[:4], ["a", "b", "Approve all…", "Reject all…"]
        )
        self.assertIn("Sweep now", self.labels())
        press(self.sc, "down", "enter")
        grid = self.grid()
        self.row_with(grid, "Memory › b")
        self.row_with(grid, "Ship on Fridays")
        self.assertEqual(self.labels(), ["Approve…", "Reject…", "Back"])
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/memory approve 2"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_reject_one_and_all(self):
        self.held += [
            {"kind": "feedback", "body": "x", "name": "a"},
            {"kind": "project", "body": "y", "name": "b"},
        ]
        self.open()
        press(self.sc, "s-tab", "enter")
        self.land("Reject…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/memory reject 1"])
        self.open()
        press(self.sc, "s-tab")
        self.land("Reject all…")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/memory reject")
        self.assertFalse(self.sc.dialog.is_open)

    def test_one_held_write_has_no_all_rows(self):
        self.held.append({"kind": "project", "body": "y", "name": "b"})
        self.open()
        press(self.sc, "s-tab")
        self.assertNotIn("Approve all…", self.labels())

    def test_sweep_is_a_row_and_closes(self):
        self.open()
        press(self.sc, "s-tab")
        self.land("Sweep now")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/memory sweep"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_it_fits(self):
        self.fits(self.open)


class MemoryTyped(unittest.TestCase):
    """`/memory reject` is the typed form of the pending tab's Reject: a held
    write dropped, nothing written."""

    def setUp(self):
        from yvsai.tools.pages_tools import PageWrite

        held = mock.patch.object(
            PageWrite,
            "pending",
            [{"body": "a", "name": "a"}, {"body": "b", "name": "b"}],
        )
        held.start()
        self.addCleanup(held.stop)
        self.held = PageWrite.pending
        self.written: list = []
        self.mem = NS(
            write=lambda *a, **k: self.written.append(a),
            refresh_snapshot=lambda: None,
            scope="proj",
        )
        self.app = NS(t=theme.get("fool", "night"), pages_mem=self.mem)

    def test_reject_one(self):
        out = printed(lambda: run("memory", self.app, "reject 2"))
        self.assertEqual([op["name"] for op in self.held], ["a"])
        self.assertEqual(self.written, [])
        self.assertIn("dropped 1 held write", out)

    def test_reject_all(self):
        printed(lambda: run("memory", self.app, "reject"))
        self.assertEqual(self.held, [])
        self.assertEqual(self.written, [])

    def test_reject_names_a_number_it_does_not_hold(self):
        out = printed(lambda: run("memory", self.app, "reject 9"))
        self.assertEqual(len(self.held), 2)
        self.assertIn("no held write 9", out)

    def test_reject_is_asked_first_like_approve(self):
        self.assertIn("reject", commands.get("memory").confirm)
        self.assertIn("reject", commands.get("memory").verbs)

    def test_the_typed_list_is_unchanged(self):
        mem = NS(
            index=NS(all=lambda: [_rec("a", desc="d")]),
            scope="proj",
        )
        app = NS(t=theme.get("fool", "night"), pages_mem=mem, screen=None)
        out = printed(lambda: run("memory", app))
        self.assertIn("1 page(s)", out)
        self.assertIn("a headline", out)

    def test_from_the_phone_bare_prints(self):
        mem = NS(index=NS(all=lambda: [_rec("a")]), scope="proj")
        app = NS(
            t=theme.get("fool", "night"),
            pages_mem=mem,
            screen=NS(dialog=object()),
            _no_dialog=True,
        )
        out = printed(lambda: run("memory", app))
        self.assertIn("1 page(s)", out)


# -- /dream --------------------------------------------------------------


def _providers(*pairs):
    """A provider table holding `name:model` pairs, read as `/dream model`
    reads it: the saved lists, nothing fetched."""
    from yvsai.backend import providers as prov

    items: dict = {}
    for pair in pairs:
        name, _, model = pair.partition(":")
        items.setdefault(name, NS(models=[], model=""))
        items[name].models.append(model)
    return mock.patch.object(
        prov,
        "providers",
        NS(items=items, current=lambda: None, active=""),
    )


class Dream(_On):
    def setUp(self):
        super().setUp()
        p = _providers("sub:big-model", "sub:small-model")
        p.start()
        self.addCleanup(p.stop)

    def open(self, **settings):
        self.app_ = self.app(
            settings={"dream": True, "dream_model": "", **settings},
            pages_mem=object(),
            _dream_thread=None,
        )
        run("dream", self.app_)
        return self.grid()

    def test_bare_opens_the_pass_in_rows(self):
        grid = self.open()
        self.assertTrue(self.sc.dialog.is_open)
        self.row_with(grid, "Dream")
        self.assertEqual(
            self.labels(),
            [
                "Read this project now",
                "Read every project",
                "Daily pass",
                "Model",
                "Where it stands",
                "Undo the last pass…",
            ],
        )

    def test_read_now_is_its_own_verb_and_closes(self):
        # Bare `/dream` opens this dialog now, so the row cannot send
        # it: the pass is `/dream now`.
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/dream now"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_every_project(self):
        self.open()
        self.land("Read every project")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/dream all"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_daily_pass_is_a_switch(self):
        grid = self.open()
        self.assertIn("● on", self.row_with(grid, "Daily pass"))
        self.land("Daily pass")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/dream off"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_the_model_is_a_choice_of_what_providers_list(self):
        grid = self.open()
        self.assertIn("same as chat", self.row_with(grid, "Model"))
        self.land("Model")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.VALUES)
        values = [v for v, _label in self.sc.dialog.page.items]
        self.assertEqual(
            values, ["default", "sub:big-model", "sub:small-model"]
        )
        press(self.sc, "down", "down", "enter")
        self.assertEqual(self.sent, ["/dream model sub:small-model"])

    def test_a_model_set_by_hand_is_offered_too(self):
        self.open(dream_model="else:kept")
        self.land("Model")
        self.assertEqual(self.sc.dialog.current().value(), "else:kept")
        self.assertIn("else:kept", self.sc.dialog.current().values)

    def test_where_it_stands_and_undo(self):
        self.open()
        self.land("Where it stands")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/dream status"])
        self.assertFalse(self.sc.dialog.is_open)
        self.open()
        self.land("Undo the last pass…")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/dream undo")
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_subtitle_says_the_daily_pass(self):
        self.row_with(self.open(), "daily pass on")
        self.sc.dialog.close()
        self.row_with(self.open(dream=False), "daily pass off")

    def test_it_fits(self):
        self.fits(self.open)


class DreamTyped(unittest.TestCase):
    """`/dream now` is the pass the dialog's row starts, and bare `/dream` with
    no screen to draw on still starts it."""

    def setUp(self):
        from yvsai.core.dream import run as dream_run

        self.started: list = []
        for name, value in (
            ("dream_now", lambda app, **kw: self.started.append(kw)),
            ("_running", lambda app: False),
            ("_hosted", lambda app: False),
        ):
            p = mock.patch.object(dream_run, name, value)
            p.start()
            self.addCleanup(p.stop)

    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            settings={"dream": True},
            pages_mem=object(),
            _scope="proj",
            screen=None,
        )
        base.update(kw)
        return NS(**base)

    def test_now_starts_the_pass(self):
        run("dream", self.app(), "now")
        self.assertEqual(
            self.started, [{"all_projects": False, "send_local": True}]
        )

    def test_bare_with_no_screen_still_starts_it(self):
        run("dream", self.app())
        self.assertEqual(len(self.started), 1)

    def test_bare_from_the_phone_still_starts_it(self):
        run("dream", self.app(screen=NS(dialog=object()), _no_dialog=True))
        self.assertEqual(len(self.started), 1)

    def test_now_is_in_the_verb_table(self):
        self.assertIn("now", commands.get("dream").verbs)
        self.assertTrue(commands.get("dream").dialog)


# -- /goal ---------------------------------------------------------------


class _GoalScope:
    """A goal key of the test's own in the throwaway home's goals file."""

    def scoped(self):
        from yvsai.store import goals

        self.goals = goals
        self.scope = f"session/pickers-{type(self).__name__}-{id(self)}"

        def gone():
            goals.clear(self.scope)
            goals._rows(self.scope).clear()
            goals._save(self.scope)

        self.addCleanup(gone)


class Goal(_On, _GoalScope):
    def setUp(self):
        super().setUp()
        self.scoped()

    def open(self, **kw):
        self.app_ = self.app(
            _goal_scope=lambda: self.scope, _goal_offer=None, **kw
        )
        run("goal", self.app_)
        return self.grid()

    def planned(self):
        g = self.goals
        g.set_goal(self.scope, "ship the parser", by="user")
        g.set_plan(
            self.scope,
            route="a then b",
            checks="run: make test",
            rules=["never push"],
            by="user",
        )

    def test_no_goal_is_the_aim_to_write(self):
        grid = self.open()
        self.row_with(grid, "Goal")
        self.row_with(grid, "no goal set")
        self.assertEqual(self.labels(), ["Aim", "Where it stands"])
        self.assertIn("…", self.row_with(grid, "Aim"))

    def test_the_aim_is_a_field_and_a_new_one_closes(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        press(self.sc, "ship it", "enter")
        self.assertEqual(self.sent, ["/goal set ship it"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_an_empty_aim_is_said_and_sends_nothing(self):
        self.open()
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "Say what you are working towards")

    def test_a_goal_is_its_plan_in_rows(self):
        self.planned()
        grid = self.open()
        self.assertEqual(
            self.labels(),
            [
                "Aim",
                "Route",
                "Proof",
                "Risks",
                "Checks",
                "Rules",
                "Where it stands",
                "Clear the goal…",
            ],
        )
        self.assertIn("ship the parser", self.row_with(grid, "Aim"))
        self.assertIn("a then b", self.row_with(grid, "Route"))
        self.row_with(grid, "set by you")
        self.assertIn("1 check settles it", self.row_with(grid, "Checks"))
        self.assertIn("1 bound that holds", self.row_with(grid, "Rules"))

    def test_route_is_a_field_holding_its_text(self):
        self.planned()
        self.open()
        self.land("Route")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.entry.text, "a then b")
        self.sc.dialog.entry.text = "b then a"
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/goal route b then a"])
        self.assertTrue(self.sc.dialog.is_open)
        self.assertIn("b then a", self.row_with(self.grid(), "Route"))

    def test_the_checks_page_says_who_settles_each(self):
        self.planned()
        self.open()
        self.land("Checks")
        press(self.sc, "enter")
        grid = self.grid()
        self.assertEqual(self.sc.dialog.page.kind, D.DETAIL)
        self.row_with(grid, "Goal › Checks")
        self.assertIn("the harness runs it", self.row_with(grid, "make test"))
        self.assertEqual(self.labels(), ["Replace the checks", "Back"])
        press(self.sc, "enter", "run: make lint", "enter")
        self.assertEqual(self.sent, ["/goal checks run: make lint"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_check_nothing_can_settle_is_said_in_the_field(self):
        self.planned()
        self.open()
        self.land("Checks")
        press(self.sc, "enter", "enter", "url: nothing", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        self.row_with(self.grid(), "not an http(s) address")

    def test_rules_say_whose_and_add_one(self):
        self.planned()
        self.open()
        self.land("Rules")
        press(self.sc, "enter")
        self.assertIn("yours", self.row_with(self.grid(), "never push"))
        self.assertEqual(self.labels(), ["Add a rule", "Back"])
        press(self.sc, "enter", "no force", "enter")
        self.assertEqual(self.sent, ["/goal rule no force"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_clear_and_where_it_stands_close(self):
        self.planned()
        self.open()
        self.land("Clear the goal…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/goal clear"])
        self.assertFalse(self.sc.dialog.is_open)
        self.open()
        self.land("Where it stands")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/goal show")
        self.assertFalse(self.sc.dialog.is_open)

    def test_undo_is_offered_where_an_aim_replaced_one(self):
        self.planned()
        self.goals.set_goal(self.scope, "ship the lexer", by="user")
        self.open()
        self.land("Undo the last change")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/goal undo"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_claim_waits_on_you(self):
        self.planned()
        self.goals.claim(self.scope, "it passed", ["you: try it"], [])
        grid = self.open()
        self.row_with(grid, "claimed done")
        self.land("Accept it as done")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/goal accept"])
        self.open()
        self.land("Send it back")
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent[-1], "/goal reopen")
        self.open()
        self.land("Send it back")
        press(self.sc, "enter", "the tests are red", "enter")
        self.assertEqual(self.sent[-1], "/goal reopen the tests are red")

    def test_the_offer_at_start_is_two_rows(self):
        from yvsai.store.goals import Goal as G

        self.app_ = self.app(
            _goal_scope=lambda: self.scope,
            _goal_offer=("session/other", G(text="old\x1b[31m aim")),
        )
        run("goal", self.app_)
        text = "\n".join(self.grid())
        self.assertNotIn("\x1b", text)
        self.assertIn("old", text)
        self.land("Carry it over")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/goal keep"])
        run("goal", self.app_)
        self.land("Start clean")
        press(self.sc, "enter")
        self.assertEqual(self.sent[-1], "/goal drop")

    def test_it_fits(self):
        self.planned()
        self.fits(self.open)


class GoalTyped(unittest.TestCase, _GoalScope):
    def setUp(self):
        self.scoped()

    def app(self, **kw):
        base = dict(
            t=theme.get("fool", "night"),
            _goal_scope=lambda: self.scope,
            screen=None,
        )
        base.update(kw)
        return NS(**base)

    def test_bare_with_no_screen_shows_the_goal(self):
        self.goals.set_goal(self.scope, "ship the parser", by="user")
        out = printed(lambda: run("goal", self.app()))
        self.assertIn("aim: ship the parser", out)

    def test_bare_from_the_phone_shows_it(self):
        out = printed(
            lambda: run(
                "goal",
                self.app(screen=NS(dialog=object()), _no_dialog=True),
            )
        )
        self.assertIn("no goal set", out)

    def test_it_is_a_dialog(self):
        self.assertTrue(commands.get("goal").dialog)


# -- /feedback -----------------------------------------------------------


_TICKETS = [
    {
        "ticket": 12,
        "first": "the bar\x1b[31m flickers\nat 80 columns",
        "status": "open",
        "fixed_in": None,
        "messages": [],
    },
    {
        "ticket": 9,
        "first": "a panel cut its last row",
        "status": "fixed",
        "fixed_in": "0.3.8",
        "messages": [],
    },
]


class Feedback(_On):
    def setUp(self):
        super().setUp()
        from yvsai.core import feedback
        from yvsai.core.report import consent

        self.tickets = list(_TICKETS)
        for target, name, value in (
            (feedback, "tickets", lambda: list(self.tickets)),
            (consent, "allowed", lambda kind, level: self.allowed),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.allowed = True

    def open(self):
        self.app_ = self.app()
        run("feedback", self.app_)
        return self.grid()

    def test_bare_opens_its_rows(self):
        grid = self.open()
        self.row_with(grid, "Feedback")
        self.row_with(grid, "2 reports sent from here")
        self.assertEqual(
            self.labels(),
            ["Write a report", "Your reports", "Answer on a ticket"],
        )
        self.assertIn("…", self.row_with(grid, "Write a report"))
        self.assertNotIn("—", self.row_with(grid, "Write a report"))
        self.assertIn("›", self.row_with(grid, "Answer on a ticket"))

    def test_a_report_is_written_in_the_field_and_goes_to_its_card(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        press(self.sc, "the bar flickers", "enter")
        # The line the user would type: its handler composes the report
        # and puts it on the approval card, which stays what it is.
        self.assertEqual(self.sent, ["/feedback the bar flickers"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_words_that_read_as_a_verb_are_said_not_sent(self):
        for words in ("status", "reply", "reply 12", "Reply #12 more"):
            with self.subTest(words=words):
                self.open()
                press(self.sc, "enter", words, "enter")
                self.assertEqual(self.sent, [])
                self.assertTrue(self.sc.dialog.is_open)
                self.sc.dialog.close()

    def test_a_report_that_starts_with_reply_is_still_a_report(self):
        self.open()
        press(self.sc, "enter", "reply button does nothing", "enter")
        self.assertEqual(self.sent, ["/feedback reply button does nothing"])

    def test_your_reports_is_the_status_panel(self):
        self.open()
        self.land("Your reports")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/feedback status"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_answer_on_a_ticket(self):
        self.open()
        self.land("Answer on a ticket")
        press(self.sc, "enter")
        grid = self.grid()
        self.row_with(grid, "Feedback › Answer on a ticket")
        self.assertEqual(self.labels(), ["#12", "#9"])
        text = "\n".join(grid)
        self.assertNotIn("\x1b", text)
        self.row_with(grid, "flickers")
        self.row_with(grid, "fixed in 0.3.8")
        press(self.sc, "enter", "it still happens", "enter")
        self.assertEqual(self.sent, ["/feedback reply 12 it still happens"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_an_empty_answer_sends_nothing(self):
        self.open()
        self.land("Answer on a ticket")
        press(self.sc, "enter", "enter", "enter")
        self.assertEqual(self.sent, [])

    def test_with_no_tickets_there_is_nothing_to_answer(self):
        self.tickets = []
        grid = self.open()
        self.row_with(grid, "none sent from here yet")
        self.land("Answer on a ticket")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.sc.dialog.depth(), 1)

    def test_a_build_that_sends_none_says_so_on_the_row(self):
        self.allowed = False
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertNotEqual(self.sc.dialog.page.kind, D.FIELD)
        self.row_with(self.grid(), "sends no feedback")

    def test_it_fits(self):
        self.fits(self.open)


class FeedbackTyped(unittest.TestCase):
    def test_bare_from_the_phone_says_its_usage(self):
        app = NS(
            t=theme.get("fool", "night"),
            screen=NS(dialog=object()),
            _no_dialog=True,
        )
        out = printed(lambda: run("feedback", app))
        self.assertIn("usage: /feedback", out)

    def test_it_is_a_dialog(self):
        self.assertTrue(commands.get("feedback").dialog)


# -- /agent --------------------------------------------------------------


def _types():
    return {
        "explorer": NS(
            name="explorer",
            description="Finds where things are and how they connect.",
            access="read",
        ),
        "general": NS(
            name="general",
            description="Does a task end to end, files included.",
            access="write",
        ),
        "odd": NS(
            name="odd",
            description="evil\x1b]0;owned\x07 reader\nwith a break",
            access="read",
        ),
    }


class Agent(_On):
    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        p = mock.patch.object(agent_types, "types", _types)
        p.start()
        self.addCleanup(p.stop)

    def open(self):
        self.app_ = self.app()
        run("agent", self.app_)
        return self.grid()

    def test_bare_lists_the_types_by_what_they_may_do(self):
        grid = self.open()
        self.row_with(grid, "Agent")
        self.row_with(grid, "3 types")
        # Three types on one tab draw no search box; a longer list
        # does.
        self.assertNotIn("⌕", "\n".join(grid))
        self.assertEqual(
            self.sc.dialog.spec.placeholder, "Search agent types…"
        )
        self.assertEqual(self.labels(), ["general", "explorer", "odd"])
        self.row_with(grid, "Changes files")
        self.row_with(grid, "Reads only")
        self.row_with(grid, "Finds where things are")
        self.assertIn("…", self.row_with(grid, "general"))
        # A field to write in, not a value: no "
        self.assertNotIn("—", self.row_with(grid, "general"))

    def test_enter_asks_what_it_should_do(self):
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        press(self.sc, "fix the parser", "enter")
        self.assertEqual(self.sent, ["/agent general fix the parser"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_no_task_is_said_and_sends_nothing(self):
        self.open()
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, [])
        self.row_with(self.grid(), "Say what it should do")

    def test_typing_finds_a_type(self):
        self.open()
        press(self.sc, "expl")
        self.assertEqual(self.sc.dialog.current().label, "explorer")

    def test_a_types_words_are_one_line(self):
        text = "\n".join(self.open())
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)

    def test_it_fits(self):
        self.fits(self.open)


class AgentTyped(unittest.TestCase):
    def test_bare_with_no_dialog_says_how(self):
        for screen, no in ((None, False), (NS(dialog=object()), True)):
            app = NS(
                t=theme.get("fool", "night"), screen=screen, _no_dialog=no
            )
            lines: list = []
            with mock.patch.object(
                render, "warn", lambda text, _t=None, k=lines: k.append(text)
            ):
                run("agent", app)
            self.assertTrue(lines and "say which type" in lines[0])

    def test_it_is_a_dialog(self):
        self.assertTrue(commands.get("agent").dialog)


# -- /diff ---------------------------------------------------------------


class _Changes:
    """Four files this session wrote, as `snapshots.changes` reports them: one
    edited, one made new, one too large to keep, one binary."""

    def changed(self):
        import tempfile
        from pathlib import Path

        from yvsai.core import snapshots

        d = Path(tempfile.mkdtemp(prefix="pickers-diff-"))
        self.edited = d / "edited.txt"
        self.edited.write_text("a\nc\n")
        self.made = d / "made.txt"
        self.made.write_text("x\n")
        self.big = d / "big.bin"
        self.big.write_text("y\n")
        self.raw = d / "raw.bin"
        self.raw.write_bytes(b"\xff\xfe\x00")
        self.wrote = [
            (str(self.edited), b"a\nb\n", True),
            (str(self.made), None, True),
            (str(self.big), None, False),
            (str(self.raw), b"\x00\xff", True),
        ]
        p = mock.patch.object(
            snapshots, "changes", lambda sid: list(self.wrote)
        )
        p.start()
        self.addCleanup(p.stop)


class Diff(_On, _Changes):
    def setUp(self):
        super().setUp()
        self.changed()

    def open(self):
        self.app_ = self.app(_session_id=7)
        run("diff", self.app_)
        return self.grid()

    def test_bare_lists_the_files_with_what_changed(self):
        grid = self.open()
        self.row_with(grid, "Changes")
        self.row_with(grid, "4 files changed this session")
        self.row_with(grid, "Search files…")
        self.assertEqual(
            [lab.rsplit("/", 1)[-1] for lab in self.labels()],
            ["edited.txt", "made.txt", "big.bin", "raw.bin"],
        )
        self.assertIn("+1 −1", self.row_with(grid, "edited.txt"))
        self.assertIn("new file", self.row_with(grid, "made.txt"))
        self.assertIn("too large to diff", self.row_with(grid, "big.bin"))
        self.assertIn("binary", self.row_with(grid, "raw.bin"))
        self.assertIn("›", self.row_with(grid, "edited.txt"))

    def test_the_line_under_the_list_says_it_in_words(self):
        grid = self.open()
        self.row_with(grid, "1 line added and 1 taken out.")
        press(self.sc, "down")
        self.row_with(self.grid(), "A new file of 1 line.")

    def test_enter_opens_the_files_diff(self):
        self.open()
        press(self.sc, "enter")
        grid = self.grid()
        self.assertEqual(self.sc.dialog.page.kind, D.DETAIL)
        self.row_with(grid, "Changes › ")
        self.row_with(grid, "-b")
        self.row_with(grid, "+c")
        self.assertEqual(self.labels(), ["Show the whole diff", "Back"])
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/diff {self.edited}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_diff_keeps_its_indentation(self):
        self.edited.write_text("def f():\n    return 2\n")
        self.wrote[0] = (str(self.edited), b"def f():\n    return 1\n", True)
        self.open()
        press(self.sc, "enter")
        grid = self.grid()
        kept = self.row_with(grid, "·def f():")
        gone = self.row_with(grid, "-    return 1")
        came = self.row_with(grid, "+    return 2")
        col = kept.index("·def")
        self.assertEqual(gone.index("-    return"), col)
        self.assertEqual(came.index("+    return"), col)
        self.assertEqual(gone.index("return"), came.index("return"))

    def test_the_page_says_the_change_in_words(self):
        self.open()
        press(self.sc, "enter")
        self.row_with(self.grid(), "1 line added and 1 taken out.")

    def test_esc_comes_back_to_the_list(self):
        self.open()
        press(self.sc, "down", "enter", "escape")
        self.assertEqual(self.sc.dialog.depth(), 1)
        self.assertIn("made.txt", self.sc.dialog.current().label)

    def test_nothing_changed_opens_nothing(self):
        self.wrote = []
        out = printed(self.open)
        self.assertFalse(self.sc.dialog.is_open)
        self.assertIn("nothing changed on disk this session", out)

    def test_it_fits(self):
        self.fits(self.open)


class DiffTyped(unittest.TestCase, _Changes):
    def setUp(self):
        self.changed()
        self.app = NS(t=theme.get("fool", "night"), _session_id=7, screen=None)

    def test_bare_with_no_screen_prints_every_file(self):
        out = printed(lambda: run("diff", self.app))
        for p in (self.edited, self.made, self.big, self.raw):
            self.assertIn(p.name, out)

    def test_from_the_phone_too(self):
        self.app.screen = NS(dialog=object())
        self.app._no_dialog = True
        out = printed(lambda: run("diff", self.app))
        self.assertIn(self.made.name, out)

    def test_one_path_prints_that_file_alone(self):
        out = printed(lambda: run("diff", self.app, str(self.edited)))
        self.assertIn("edited.txt", out)
        self.assertIn("+c", out)
        self.assertNotIn("made.txt", out)

    def test_a_path_this_session_did_not_write(self):
        out = printed(lambda: run("diff", self.app, "/no/such/file"))
        self.assertIn("no change to /no/such/file this session", out)

    def test_it_is_a_dialog(self):
        self.assertTrue(commands.get("diff").dialog)


if __name__ == "__main__":
    unittest.main()
