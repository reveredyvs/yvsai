"""The last seven commands that printed, or held a panel of their own."""

from __future__ import annotations

import io
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from rich.console import Console

from tests.dialog_rig import Rig, press
from yvsai import commands
from yvsai.core.client import Message
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


def printed(fn) -> str:
    """What `fn` printed through the render console, colour off."""
    buf = io.StringIO()
    prev = render._console
    render._console = Console(file=buf, width=120, force_terminal=False)
    try:
        fn()
    finally:
        render._console = prev
    return buf.getvalue()


class _Rest(Rig):
    def app(self, **kw):
        base = dict(
            settings={"compact_at": 80, "autocompact": True},
            t=theme.get("fool", "night"),
            theme=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
            history=[
                Message("system", "s"),
                Message("user", "read the roster"),
                Message("assistant", "done"),
                Message("user", "fix the claim"),
                Message("assistant", "fixed"),
            ],
        )
        base.update(kw)
        return NS(**base)

    @property
    def dlg(self):
        return self.sc.dialog

    def keys(self) -> list[str]:
        return [r.key for r in self.dlg.rows()]

    def row(self, key: str) -> D.Row:
        return next(r for r in self.dlg.rows() if r.key == key)

    def land(self, key: str) -> None:
        for _ in range(len(self.dlg.rows())):
            if self.dlg.current().key == key:
                return
            press(self.sc, "down")
        self.fail(f"no row {key!r}: {self.keys()}")

    def screen(self) -> str:
        return "\n".join(self.grid())


# ---------------------------------------------------------------- /export


class Export(_Rest):
    def test_bare_opens_the_dialog(self):
        run("export", self.app())
        self.assertTrue(self.dlg.is_open)
        self.assertEqual(self.dlg.spec.title, "Export")
        self.assertEqual(self.keys(), ["all", "last"])
        self.assertTrue(commands.get("export").dialog)

    def test_the_whole_conversation_is_export_all(self):
        run("export", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/export all"])
        self.assertFalse(self.dlg.is_open)

    def test_the_last_messages_is_a_field(self):
        run("export", self.app())
        press(self.sc, "down", "enter", "20", "enter")
        self.assertEqual(self.sent, ["/export 20"])
        self.assertFalse(self.dlg.is_open)

    def test_a_count_that_is_not_one_stays_in_the_field(self):
        run("export", self.app())
        press(self.sc, "down", "enter", "lots", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)
        self.assertEqual(self.dlg.page.kind, D.FIELD)

    def test_it_says_what_the_file_is_and_where_it_lands(self):
        from yvsai import paths
        from yvsai.tools import rows as W

        run("export", self.app())
        said = self.row("all").said()
        self.assertIn("markdown", said)
        self.assertIn(W.home(paths.exports_dir()), said)
        # The system message is in the history and in no export anybody
        # reads as the conversation: four of the five.
        self.assertEqual(self.dlg.page.subtitle, "4 messages")

    def test_with_nothing_to_export_it_says_so_and_opens_nothing(self):
        out = printed(lambda: run("export", self.app(history=[])))
        self.assertFalse(self.dlg.is_open)
        self.assertIn("nothing to export yet", out)

    def test_with_no_screen_bare_exports_the_whole_conversation(self):
        got = []

        def write(history, title, limit):
            got.append(limit)
            return Path("/tmp/x.md")

        with mock.patch("yvsai.store.export.write_export", write):
            printed(lambda: run("export", self.app(screen=None)))
        self.assertEqual(got, [0])

    def test_a_typed_count_still_exports_that_many(self):
        got = []

        def write(history, title, limit):
            got.append(limit)
            return Path("/tmp/x.md")

        self.sc.open_link = lambda _p: True
        with mock.patch("yvsai.store.export.write_export", write):
            printed(lambda: run("export", self.app(), "20"))
            printed(lambda: run("export", self.app(), "all"))
        self.assertEqual(got, [20, 0])
        self.assertFalse(self.dlg.is_open)


# ------------------------------------------------------------------- /log


TRACE = [
    {"t": 1.0, "kind": "turn_start"},
    {"t": 2.0, "kind": "tool_run", "tool": "bash"},
    {"t": 3.0, "kind": "tool_run", "tool": "read_file"},
    {"t": 4.0, "kind": "error", "where": "/x"},
    {"t": 5.0, "kind": "tool_run", "tool": "grep"},
    {"t": 6.0, "kind": "turn_start"},
]


class Log(_Rest):
    def setUp(self):
        super().setUp()
        from yvsai.core.trace import tracer

        self.asked = []

        def tail(n=40, kind=""):
            self.asked.append((n, kind))
            rows = [r for r in TRACE if not kind or r["kind"] == kind]
            return rows[-n:]

        p = mock.patch.object(tracer, "tail", tail)
        p.start()
        self.addCleanup(p.stop)

    def test_bare_lists_the_kinds_present_most_first(self):
        run("log", self.app())
        self.assertEqual(self.dlg.spec.title, "Log")
        self.assertEqual(
            self.keys(), ["recent", "tool_run", "turn_start", "error"]
        )

    def test_each_kind_says_its_count(self):
        run("log", self.app())
        self.assertIn("3", self.row("tool_run").tail)
        self.assertIn("1", self.row("error").tail)

    def test_enter_on_a_kind_sends_its_line(self):
        run("log", self.app())
        self.land("turn_start")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/log turn_start"])
        self.assertFalse(self.dlg.is_open)

    def test_the_last_n_is_a_field_offering_the_bare_forms_thirty(self):
        run("log", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        self.assertIn("30", [v for v, _d in self.dlg._completions()])
        press(self.sc, "100", "enter")
        self.assertEqual(self.sent, ["/log 100"])

    def test_a_count_that_is_not_one_stays_in_the_field(self):
        run("log", self.app())
        press(self.sc, "enter")
        self.dlg.entry.text = "many"
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)

    def test_bare_is_a_dialog_now(self):
        self.assertTrue(commands.opens_dialog("/log"))
        self.assertFalse(commands.opens_dialog("/log 20"))

    def test_with_nothing_traced_it_says_so_and_opens_nothing(self):
        global TRACE
        was, TRACE = TRACE, []
        try:
            out = printed(lambda: run("log", self.app()))
        finally:
            TRACE = was
        self.assertFalse(self.dlg.is_open)
        self.assertIn("nothing traced yet", out)

    def test_a_typed_kind_is_what_it_was(self):
        panels = []
        self.sc.show_aside = lambda title, text, **kw: panels.append(text)
        run("log", self.app(), "error")
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(self.asked[-1], (30, "error"))
        self.assertIn("error", panels[0])

    def test_with_no_dialog_bare_is_the_panel_it_was(self):
        panels = []
        self.sc.show_aside = lambda title, text, **kw: panels.append(title)
        run("log", self.app(_no_dialog=True))
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(panels, ["log"])


# --------------------------------------------------------------- /compact


class _Compactor:
    def __init__(self, pct=42, used=13_760, window=32_768, on=True):
        self.calls = []
        self.pct, self.used, self.window, self.on = pct, used, window, on

    def do_compact(self, manual=False, instructions=""):
        self.calls.append((manual, instructions))

    def ctx_pct(self):
        return self.pct

    def ctx_used(self):
        return self.used

    def effective_ctx(self):
        return self.window

    def _compact_threshold(self):
        return 80

    def _autocompact_on(self):
        return self.on


class Compact(_Rest):
    def app(self, **kw):
        c = kw.pop("compactor", None) or _Compactor()
        self.c = c
        return super().app(
            do_compact=c.do_compact,
            ctx_pct=c.ctx_pct,
            ctx_used=c.ctx_used,
            effective_ctx=c.effective_ctx,
            _compact_threshold=c._compact_threshold,
            _autocompact_on=c._autocompact_on,
            **kw,
        )

    def test_bare_opens_a_page_of_how_full_the_window_is(self):
        run("compact", self.app())
        self.assertEqual(self.dlg.spec.title, "Compact")
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        facts = dict(self.dlg.page.facts)
        self.assertEqual(self.dlg.spec.subtitle, "42% full")
        self.assertNotIn("42%", facts["Window"])
        self.assertIn("13,760", facts["Window"])
        self.assertIn("80%", facts["Compacts at"])
        self.assertEqual(self.c.calls, [])

    def test_autocompaction_off_is_said(self):
        run("compact", self.app(compactor=_Compactor(on=False)))
        self.assertIn("off", dict(self.dlg.page.facts)["Compacts at"])

    def test_compact_now_sends_its_verb(self):
        run("compact", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/compact now"])
        self.assertFalse(self.dlg.is_open)

    def test_keeping_some_words_is_a_field(self):
        run("compact", self.app())
        press(self.sc, "down", "enter")
        self.assertEqual(self.dlg.page.kind, D.FIELD)
        self.assertTrue(self.dlg.page.field.placeholder)
        press(self.sc, "the auth work", "enter")
        self.assertEqual(self.sent, ["/compact the auth work"])

    def test_an_empty_field_sends_nothing(self):
        run("compact", self.app())
        press(self.sc, "down", "enter", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)

    def test_back_closes_and_sends_nothing(self):
        run("compact", self.app())
        press(self.sc, "down", "down")
        self.assertEqual(self.dlg.current().label, "Back")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.dlg.is_open)

    def test_now_compacts_with_no_words(self):
        run("compact", self.app(), "now")
        self.assertEqual(self.c.calls, [(True, "")])
        self.assertFalse(self.dlg.is_open)

    def test_words_are_carried_as_typed(self):
        app = self.app()
        run("compact", app, "focus on the auth work")
        run("compact", app, "now keep the tests")
        self.assertEqual(
            self.c.calls,
            [(True, "focus on the auth work"), (True, "now keep the tests")],
        )

    def test_with_no_screen_bare_compacts_as_it_did(self):
        run("compact", self.app(screen=None))
        self.assertEqual(self.c.calls, [(True, "")])


# ------------------------------------------------------------------ /init


class Init(_Rest):
    def app(self, **kw):
        self.submitted = []
        return super().app(
            _submit=lambda text, echo=True: self.submitted.append(text),
            **kw,
        )

    def found(self, path):
        p = mock.patch("yvsai.core.projectdoc.find", lambda *a: path)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch(
            "yvsai.core.projectdoc.init_target",
            lambda *a: Path("/w/AGENTS.md"),
        )
        q.start()
        self.addCleanup(q.stop)

    def test_with_no_file_write_is_the_one_on(self):
        self.found(None)
        run("init", self.app())
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        self.assertIn("none", dict(self.dlg.page.facts)["Here"].lower())
        self.assertFalse(self.row("write").off)
        self.assertTrue(self.row("revise").off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/init write"])
        self.assertEqual(self.submitted, [])

    def test_with_a_file_revise_is_the_one_on(self):
        self.found(Path("/w/CLAUDE.md"))
        run("init", self.app())
        self.assertIn("CLAUDE.md", dict(self.dlg.page.facts)["Here"])
        self.assertTrue(self.row("write").off)
        self.assertEqual(self.dlg.current().key, "revise")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/init --force"])

    def test_the_row_that_is_off_sends_nothing(self):
        self.found(Path("/w/CLAUDE.md"))
        run("init", self.app())
        press(self.sc, "up")
        self.assertEqual(self.dlg.current().key, "write")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)

    def test_write_starts_the_turn_bare_used_to(self):
        self.found(None)
        app = self.app(screen=None)
        printed(lambda: run("init", app, "write"))
        self.assertEqual(len(self.submitted), 1)
        self.assertIn("AGENTS.md", self.submitted[0])

    def test_write_over_a_file_refuses_as_bare_did(self):
        self.found(Path("/w/CLAUDE.md"))
        out = printed(lambda: run("init", self.app(screen=None), "write"))
        self.assertEqual(self.submitted, [])
        self.assertIn("CLAUDE.md", out)

    def test_force_and_its_spellings_still_revise(self):
        self.found(Path("/w/CLAUDE.md"))
        cmd = commands.get("init")
        for typed in ("--force", "-f", "force"):
            with self.subTest(typed):
                verb, arg, known = commands.resolve(cmd, typed)
                self.assertTrue(known)
                app = self.app(screen=None)
                printed(lambda app=app, arg=arg: run("init", app, arg))
                self.assertEqual(len(self.submitted), 1)

    def test_with_no_screen_bare_writes_as_it_did(self):
        self.found(None)
        printed(lambda: run("init", self.app(screen=None)))
        self.assertEqual(len(self.submitted), 1)


# ---------------------------------------------------------------- /rewind

POINTS = [
    {"n": 1, "when": "21:30", "text": "read the roster", "files": 2},
    {"n": 2, "when": "21:40", "text": "fix the claim", "files": 0},
]


class Rewind(_Rest):
    """Bare `/rewind` and Esc Esc are one dialog: the prompts newest first, and
    behind each a page of what can be put back."""

    def points(self, rows):
        p = mock.patch("yvsai.commands.session.rewind_rows", lambda app: rows)
        p.start()
        self.addCleanup(p.stop)

    def test_bare_lists_the_prompts_newest_first(self):
        self.points(POINTS)
        run("rewind", self.app())
        self.assertEqual(self.dlg.spec.title, "Rewind")
        self.assertEqual(self.keys(), ["2", "1"])
        self.assertIn("fix the claim", self.row("2").label)
        self.assertIn("21:40", self.row("2").tail)
        self.assertIn("2 files", self.row("1").tail)

    def test_enter_opens_the_acts_and_rewinds_nothing(self):
        self.points(POINTS)
        run("rewind", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        self.assertEqual(self.keys()[:3], ["msg", "both", "code"])
        self.assertIn("fix the claim", self.dlg.page.text)

    def test_each_act_sends_its_typed_line(self):
        self.points(POINTS)
        for downs, line in (
            ((), "/rewind 2 msg"),
            (("down",), "/rewind 2 both"),
            (("down", "down"), "/rewind 2 code"),
        ):
            with self.subTest(line):
                run("rewind", self.app())
                press(self.sc, "enter", *downs, "enter")
                self.assertEqual(self.sent[-1], line)
                self.assertFalse(self.dlg.is_open)

    def test_an_older_prompt_sends_its_own_number(self):
        self.points(POINTS)
        run("rewind", self.app())
        press(self.sc, "down", "enter", "enter")
        self.assertEqual(self.sent, ["/rewind 1 msg"])

    def test_the_files_written_since_are_on_its_page(self):
        self.points(POINTS)
        run("rewind", self.app())
        press(self.sc, "down", "enter")
        self.assertIn("2 files", dict(self.dlg.page.facts)["Files"])

    def test_after_a_compaction_only_the_conversation_is_on(self):
        self.points([dict(r, files=None) for r in POINTS])
        run("rewind", self.app())
        self.assertIn("conversation only", self.dlg.spec.subtitle)
        press(self.sc, "enter")
        self.assertFalse(self.row("msg").off)
        for key in ("both", "code"):
            self.assertIn("compaction", self.row(key).off)
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)

    def test_with_nothing_to_go_back_to_it_says_so(self):
        self.points([])
        app = self.app(history=[Message("system", "s")])
        out = printed(lambda: run("rewind", app))
        self.assertIn("nothing to rewind to", out)
        self.assertFalse(self.dlg.is_open)

    def test_with_no_dialog_bare_is_the_panel_it_was(self):
        self.points(POINTS)
        app = self.app(_no_dialog=True)
        with mock.patch("yvsai.commands.show_panel") as panel:
            run("rewind", app)
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(panel.call_args[0][1], "rewind points")

    def test_esc_esc_opens_the_same_dialog(self):
        from yvsai.ui import rewind_pick

        self.sc.rewind_rows = lambda: POINTS
        self.assertTrue(rewind_pick.open(self.sc))
        self.assertEqual(self.dlg.spec.title, "Rewind")
        self.assertEqual(self.keys(), ["2", "1"])

    def test_esc_esc_with_nothing_says_so(self):
        from yvsai.ui import rewind_pick

        self.sc.rewind_rows = lambda: []
        out = printed(lambda: rewind_pick.open(self.sc))
        self.assertIn("nothing to rewind to", out)
        self.assertFalse(self.dlg.is_open)


# ----------------------------------------------------------------- /bench


class Bench(_Rest):
    def app(self, **kw):
        base = dict(client=object(), model=NS(name="qwen3-8b.gguf"))
        base.update(kw)
        return super().app(**base)

    def test_bare_offers_decode_and_prefill(self):
        run("bench", self.app())
        self.assertEqual(self.dlg.spec.title, "Benchmark")
        self.assertEqual(self.keys(), ["decode", "prefill"])
        for key in ("decode", "prefill"):
            self.assertIn("local", self.row(key).said())

    def test_each_sends_its_verb(self):
        run("bench", self.app())
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/bench decode"])
        run("bench", self.app())
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent[-1], "/bench prefill")

    def test_a_hosted_model_is_said_and_runs_nothing(self):
        run("bench", self.app(remote=NS(name="hosted")))
        self.assertTrue(self.row("decode").off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])

    def test_no_server_is_said(self):
        run("bench", self.app(client=None))
        self.assertIn("server", self.row("decode").off)

    def test_decode_runs_the_bare_forms_three_runs(self):
        got = []
        with mock.patch(
            "yvsai.commands.model.bench", lambda a, arg: got.append(arg)
        ):
            run("bench", self.app(screen=None), "decode")
            run("bench", self.app(screen=None), "prefill")
            run("bench", self.app(screen=None))
        self.assertEqual(got, ["decode", "prefill", ""])


# ------------------------------------------------------------------ /skin


class _Looks:
    """An app whose `t` is its theme, as the Repl's is: `_wear` sets `theme`,
    and the receipt reads `t`."""

    def __init__(self, screen, **kw):
        self.screen = screen
        self.theme = theme.get("moon", "dusk")
        self.settings = {"light": "dusk", "ground": "paint"}
        self.remote = None
        self.__dict__.update(kw)

    @property
    def t(self):
        return self.theme


class Skin(_Rest):
    """Bare `/skin` keeps its live preview as a kit dialog."""

    def setUp(self):
        super().setUp()
        import yvsai.store.settings as store

        self.saved = []
        p = mock.patch.object(
            store, "save_settings", lambda s: self.saved.append(dict(s))
        )
        p.start()
        self.addCleanup(p.stop)

    def app(self, **kw):
        return _Looks(self.sc, **kw)

    def keep(self, app):
        """Run the line Enter sent, as the dispatcher would."""
        printed(lambda: run("skin", app, self.sent[-1].split(" ", 1)[1]))

    def test_bare_opens_on_the_skin_in_force(self):
        app = self.app()
        run("skin", app)
        self.assertEqual(self.dlg.spec.title, "Skin")
        self.assertEqual(self.dlg.current().key, "moon")
        self.assertTrue(self.row("moon").value())
        self.assertFalse(self.row("fool").value())
        for name in theme.SKINS:
            self.assertEqual(self.keys().count(name), 1, name)

    def test_an_arrow_wears_the_highlighted_skin(self):
        app = self.app()
        run("skin", app)
        press(self.sc, "down")
        key = self.dlg.current().key
        self.assertNotEqual(key, "moon")
        self.assertEqual(app.theme.name, key)
        self.assertEqual(app.theme.light, "dusk")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.saved, [], "a preview is not a choice")

    def test_escape_puts_back_the_one_in_force(self):
        app = self.app()
        was = app.theme
        run("skin", app)
        press(self.sc, "down", "down", "escape")
        self.assertFalse(self.dlg.is_open)
        self.assertIs(app.theme, was)
        self.assertEqual(self.saved, [])

    def test_enter_keeps_the_highlighted_one(self):
        app = self.app()
        run("skin", app)
        press(self.sc, "down")
        key = self.dlg.current().key
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/skin {key}"])
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(app.theme.name, key, "the close put it back")
        self.keep(app)
        self.assertEqual(app.theme.name, key)
        self.assertEqual(self.saved[-1]["_skin"], key)

    def test_enter_on_the_one_in_force_sends_nothing(self):
        app = self.app()
        was = app.theme
        run("skin", app)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.dlg.is_open)
        self.assertIs(app.theme, was)

    def test_right_opens_its_times_each_worn_as_it_is_reached(self):
        app = self.app()
        run("skin", app)
        press(self.sc, "right")
        self.assertIn("moon", self.dlg.page.title)
        self.assertEqual(self.keys()[:4], [f"moon@{t}" for t in theme.TIMES])
        self.assertEqual(self.dlg.current().key, "moon@dusk")
        self.land("moon@day")
        self.assertEqual((app.theme.name, app.theme.light), ("moon", "day"))
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/skin moon day"])
        self.keep(app)
        self.assertEqual(self.saved[-1]["light"], "day")

    def test_escape_off_the_times_wears_the_skin_again_then_the_old(self):
        app = self.app()
        was = app.theme
        run("skin", app)
        press(self.sc, "down")
        other = self.dlg.current().key
        press(self.sc, "right", "down", "escape")
        self.assertEqual((app.theme.name, app.theme.light), (other, "dusk"))
        press(self.sc, "escape")
        self.assertIs(app.theme, was)

    def test_on_the_terminals_ground_a_skin_has_no_times(self):
        """The terminal's background names the time, so a row is a skin fitted
        to it, and there is no page of times to open."""
        app = self.app(
            settings={"ground": "auto"},
            _bg_seen="#300A24",
            theme=theme.on_terminal("fool", "#300A24")[0],
        )
        run("skin", app)
        self.assertIsNone(self.row("fool").page)
        press(self.sc, "down")
        self.assertTrue(app.theme.terminal_ground)
        self.assertEqual(app.theme.ground, "#300A24")
        press(self.sc, "enter")
        self.keep(app)
        self.assertNotIn("light", self.saved[-1])

    def test_the_typed_forms_open_nothing(self):
        app = self.app()
        for typed in ("ledger day", "dawn"):
            with self.subTest(typed):
                printed(lambda typed=typed: run("skin", app, typed))
                self.assertFalse(self.dlg.is_open)
        self.assertEqual((app.theme.name, app.theme.light), ("ledger", "dawn"))
        self.assertFalse(commands.opens_dialog("/skin icons"))
        self.assertTrue(commands.opens_dialog("/skin"))

    def test_with_no_dialog_bare_is_the_panel_it_was(self):
        app = self.app(_no_dialog=True)
        run("skin", app)
        self.assertFalse(self.dlg.is_open)
        self.assertIn("arrows preview", self.sc._aside["title"])


class TheVerbsAreDeclared(unittest.TestCase):
    """A row's line is a verb the table declares, so the palette and /help
    offer it too, and the dispatcher reads it as a verb."""

    def test_each(self):
        for line, verb in (
            ("/compact now", "now"),
            ("/init write", "write"),
            ("/init --force", "force"),
            ("/bench decode", "decode"),
        ):
            with self.subTest(line):
                cmd = commands.named(line)
                canon, _arg, known = commands.resolve(cmd, line.split()[1])
                self.assertTrue(known)
                self.assertEqual(canon, verb)


if __name__ == "__main__":
    unittest.main()
