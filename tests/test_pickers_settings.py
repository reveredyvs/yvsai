"""`/screen`, `/telegram`, `/preset`, `/soul` and `/config` on the picker kit."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests.dialog_rig import Rig, press, wait_for
from yvsai import commands
from yvsai.core import params
from yvsai.ui import dialog as D
from yvsai.ui import render, theme

commands.load()


def run(name: str, app, arg: str = ""):
    return commands.get(name).handler(app, arg)


class _On(Rig):
    """A command's dialog on a real Screen, and how to read it back."""

    COLS, ROWS = 120, 34

    def app(self, **kw):
        base = dict(
            settings=dict(params.defaults()),
            t=theme.get("fool", "night"),
            screen=self.sc,
            remote=None,
        )
        base.update(kw)
        return NS(**base)

    def labels(self) -> list[str]:
        return [r.label for r in self.sc.dialog.rows()]

    def top(self, rows=None) -> str:
        rows = rows if rows is not None else self.grid()
        return next(r for r in rows if r.lstrip().startswith("┌"))

    def key_line(self, rows=None) -> str:
        rows = rows if rows is not None else self.grid()
        floor = next(
            i for i, r in enumerate(rows) if r.lstrip().startswith("└")
        )
        return rows[floor - 1]

    def on(self, label: str) -> None:
        """Put the highlight on the row `label` by walking to it, never by
        typing: a search would also be a test of the search."""
        rows = self.sc.dialog.rows()
        want = next(i for i, r in enumerate(rows) if r.label == label)
        here = self.sc.dialog.sel
        press(self.sc, *(["down"] * (want - here) or ["up"] * (here - want)))
        self.assertEqual(self.sc.dialog.current().label, label)

    def framed(self, rows) -> None:
        """Nothing reads "window too small", and every row of the frame ends
        where the frame does."""
        self.assertFalse(
            [r for r in rows if "too small" in r.lower()], "\n".join(rows)
        )
        for r in rows:
            if r.startswith("│"):
                self.assertEqual(r.rstrip()[-1], "│", "\n".join(rows))


class _Printed(unittest.TestCase):
    """With no dialog to open the bare form prints what it printed before."""

    def setUp(self):
        self.out = io.StringIO()
        prev = render._sink
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, prev)

    def apps(self, **kw):
        """No screen (a `-p` run); a screen with no dialog (a child's
        stand-in); and a screen whose dialog may not open (the phone)."""
        opened: list = []
        base = dict(
            settings=dict(params.defaults()),
            t=theme.get("fool", "night"),
            remote=None,
        )
        base.update(kw)
        return opened, [
            NS(**base, screen=None),
            NS(**base, screen=NS()),
            NS(
                **base,
                screen=NS(dialog=NS(open=opened.append)),
                _no_dialog=True,
            ),
        ]


# -- /screen -----------------------------------------------------------------


def _private(alive=False, ending=False, number=5):
    return NS(alive=alive, ending=ending, number=number, display=None)


class _Screen(_On):
    fence = "fenced"
    running = False
    alive = False
    carded = ""
    wanted = False
    own_server = None
    stop_label = "Forget the agreement"

    def setUp(self):
        super().setUp()
        from yvsai.core.screen import bundle, consent, private, watch

        s = _private(alive=self.alive)
        for target, attr, value in (
            (consent, "judged", lambda: (self.fence, self.running)),
            (consent, "protected", lambda: self.fence != "fenced"),
            (consent, "carded", self.carded),
            (consent, "shared", False),
            (private, "current", lambda: s),
            (private, "_system_server", lambda: self.own_server),
            (bundle, "offered", lambda: True),
            (bundle, "installed", lambda: None),
            (watch, "wanted", lambda: self.wanted),
        ):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch(
            "yvsai.commands.screen._card_text",
            lambda state, running: (
                "a card" if state in ("unsealed", "no_namespace") else None
            ),
        )
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch(
            "yvsai.commands.screen._on_it", lambda s: "2 windows open on it"
        )
        p.start()
        self.addCleanup(p.stop)

    def open(self, **kw):
        run("screen", self.app(**kw))
        return self.grid()


class ScreenInWords(_Screen):
    def test_title_state_and_rows(self):
        rows = self.open()
        top = self.top(rows)
        self.assertIn("Private screen", top)
        self.assertIn("fenced", top)
        self.assertEqual(
            self.labels(),
            ["Screen", "Watch window", "Full status", "Install an X server…"],
        )
        self.row_with(rows, "⌕ Search screen settings…")

    def test_the_screen_row_says_its_state(self):
        rows = self.open()
        line = self.row_with(rows, "❯ Screen")
        self.assertIn("not running", line)
        self.assertIn("›", line)
        # The fence in words, as the view begins it, under the list.
        self.row_with(rows, "Fenced — a program on it cannot open your")

    def test_every_row_has_a_sentence(self):
        self.open()
        for r in self.sc.dialog.rows():
            with self.subTest(r.label):
                self.assertTrue(r.said().strip())
                self.assertTrue(r.said().rstrip().endswith("."))

    def test_the_keys_kept_for_search_and_the_typed_verbs(self):
        self.open()
        self.assertEqual(
            [r.key for r in self.sc.dialog.rows()],
            ["private", "watch", "status", "install"],
        )


class ScreenTheLines(_Screen):
    def test_watch_is_a_switch(self):
        self.open()
        self.on("Watch window")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/screen watch on"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_full_status_and_install_close(self):
        for label, line in (
            ("Full status", "/screen status"),
            ("Install an X server…", "/screen install"),
        ):
            with self.subTest(label):
                self.sent.clear()
                self.open()
                self.on(label)
                press(self.sc, "enter")
                self.assertEqual(self.sent, [line])
                self.assertFalse(self.sc.dialog.is_open)


class ScreenThePage(_Screen):
    def page(self):
        self.open()
        press(self.sc, "enter")
        return self.grid()

    def test_enter_opens_its_page_and_esc_comes_back(self):
        rows = self.page()
        self.assertIn("Private screen › Screen", self.top(rows))
        self.assertIn("Esc to go back", self.key_line(rows))
        self.row_with(rows, "Fence")
        self.row_with(rows, "not running")
        press(self.sc, "escape")
        rows = self.grid()
        self.row_with(rows, "❯ Screen")
        self.assertEqual(self.sc.dialog.depth(), 1)

    def test_a_fenced_screen_has_nothing_to_agree_to(self):
        self.page()
        self.on("Agree for this session…")
        self.assertIn("fenced", self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)

    def test_back_goes_back(self):
        self.page()
        self.on("Back")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.depth(), 1)


class ScreenNotSealed(_Screen):
    fence = "unsealed"

    def test_agree_sends_the_typed_line_and_closes(self):
        self.open()
        press(self.sc, "enter")
        self.on("Agree for this session…")
        self.assertFalse(self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/screen private on"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_word_is_its_own(self):
        rows = self.open()
        self.assertIn("not sealed", self.top(rows))
        self.assertNotIn("─╴fenced", self.top(rows))


class ScreenAgreedAlready(_Screen):
    fence = "unsealed"
    carded = "unsealed"

    def test_agree_says_it_was(self):
        self.open()
        press(self.sc, "enter")
        self.on("Agree for this session…")
        self.assertIn("already agreed", self.sc.dialog.current().off)

    def test_an_agreement_with_nothing_running_can_be_forgotten(self):
        self.open()
        press(self.sc, "enter")
        self.on("Forget the agreement")
        self.assertFalse(self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/screen private off"])


class ScreenRunning(_Screen):
    running = True
    alive = True
    stop_label = "Stop the screen"

    def test_the_row_says_where_it_runs(self):
        rows = self.open()
        self.assertIn("running on :5", self.row_with(rows, "❯ Screen"))

    def test_stop_sends_the_typed_line_and_closes(self):
        self.open()
        press(self.sc, "enter")
        self.row_with(self.grid(), "2 windows open on it")
        self.on(self.stop_label)
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/screen private off"])
        self.assertFalse(self.sc.dialog.is_open)


class ScreenStopWithNothing(_Screen):
    def test_stop_says_there_is_nothing(self):
        self.open()
        press(self.sc, "enter")
        self.on(self.stop_label)
        self.assertTrue(self.sc.dialog.current().off)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])


class ScreenWithAServerOfItsOwn(_Screen):
    own_server = "/usr/bin/Xvfb"

    def test_install_says_why_and_sends_nothing(self):
        rows = self.open()
        self.on("Install an X server…")
        self.assertIn(
            "has an X server of its own", self.row_with(rows, "Install")
        )
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)


class ScreenFits(_Screen):
    def test_eighty_and_a_hundred_and_twenty(self):
        for cols, rows in ((80, 24), (120, 34)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, rows
                self.framed(self.open())
                press(self.sc, "enter")
                self.framed(self.grid())
                self.sc.dialog.close()

    def test_sixty_by_fourteen(self):
        self.cols, self.rows = 60, 14
        self.framed(self.open())


class ScreenPrinted(_Printed):
    def test_the_view_as_before(self):
        seen = []
        opened, apps = self.apps()
        with mock.patch(
            "yvsai.commands.screen._view", lambda app: seen.append(app)
        ):
            for app in apps:
                run("screen", app)
        self.assertEqual(seen, apps)
        self.assertEqual(opened, [])


# -- /telegram ---------------------------------------------------------------


class _Telegram(_On):
    paired = False
    bridge = False
    has_token = True

    def setUp(self):
        super().setUp()
        from yvsai.store import telegram as tgstore

        cfg = {"owner_chat_id": 42 if self.paired else 0}
        p = mock.patch.object(tgstore, "load", lambda: dict(cfg))
        p.start()
        self.addCleanup(p.stop)

        # The dialog asks whether a token is set, so the switch can say
        # why it sends nothing without one; the answer is all it keeps.
        found = ("123:abc", "keyring") if self.has_token else ("", "")
        p = mock.patch.object(tgstore, "token", lambda: found)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("yvsai.core.telegram.launch.boot_is_on", lambda: False)
        p.start()
        self.addCleanup(p.stop)

    def open(self, **kw):
        b = NS() if self.bridge else None
        run("telegram", self.app(_tg=b, **kw))
        return self.grid()


class TelegramInWords(_Telegram):
    def test_title_state_and_rows(self):
        rows = self.open()
        top = self.top(rows)
        self.assertIn("Telegram", top)
        self.assertIn("not paired yet", top)
        self.assertEqual(
            self.labels(),
            [
                "Phone",
                "Mirror replies",
                "At login",
                "Home folder",
                "Set the bot token…",
                "Full status",
            ],
        )
        self.row_with(rows, "⌕ Search phone settings…")
        self.assertIn("○ off", self.row_with(rows, "❯ Phone"))

    def test_the_keys_are_the_typed_verbs(self):
        self.open()
        self.assertEqual(
            [r.key for r in self.sc.dialog.rows()],
            ["on", "watch", "boot", "home", "token", "status"],
        )

    def test_every_row_has_a_sentence(self):
        self.open()
        for r in self.sc.dialog.rows():
            with self.subTest(r.label):
                self.assertTrue(r.said().rstrip().endswith("."))


class TelegramPaired(_Telegram):
    paired = True
    bridge = True

    def test_paired_and_on(self):
        rows = self.open()
        self.assertIn("paired", self.top(rows))
        self.assertNotIn("not paired", self.top(rows))
        self.assertIn("● on", self.row_with(rows, "❯ Phone"))


class TelegramTheLines(_Telegram):
    def test_the_switches(self):
        self.open()
        press(self.sc, "space")
        self.on("Mirror replies")
        press(self.sc, "space")
        self.assertEqual(self.sent, ["/telegram on", "/telegram watch on"])
        self.assertTrue(self.sc.dialog.is_open)

    def test_the_token_is_asked_for_by_the_command(self):
        self.open()
        self.on("Set the bot token…")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/telegram token"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_full_status(self):
        self.open()
        self.on("Full status")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/telegram status"])
        self.assertFalse(self.sc.dialog.is_open)


class TelegramFits(_Telegram):
    def test_widths(self):
        for cols, rows in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, rows
                self.framed(self.open())
                self.sc.dialog.close()


class TelegramPrinted(_Printed):
    def test_the_status_as_before(self):
        seen = []
        opened, apps = self.apps()
        with mock.patch(
            "yvsai.commands.telegram.telegram_status",
            lambda app: seen.append(app),
        ):
            for app in apps:
                run("telegram", app)
        self.assertEqual(seen, apps)
        self.assertEqual(opened, [])


# -- /preset -----------------------------------------------------------------


class _Preset(_On):
    def open(self, **settings):
        app = self.app()
        app.settings.update(settings)
        run("preset", app)
        return self.grid()


class PresetInWords(_Preset):
    def test_title_count_and_rows(self):
        rows = self.open()
        top = self.top(rows)
        self.assertIn("Presets", top)
        self.assertIn(f"{len(params.PRESETS)} presets", top)
        self.assertEqual(
            self.labels(),
            ["Chat", "Coding", "Precise", "Creative", "Anti-loop"],
        )
        self.row_with(rows, "⌕ Search presets…")

    def test_the_check_is_on_the_one_in_force_and_it_opens_there(self):
        rows = self.open()
        self.assertIn("✓", self.row_with(rows, "❯ Coding"))
        for other in ("Chat", "Precise", "Creative", "Anti-loop"):
            self.assertNotIn("✓", self.row_with(rows, f"  {other} "))

    def test_another_in_force(self):
        rows = self.open(**params.PRESETS["precise"])
        self.assertIn("✓", self.row_with(rows, "❯ Precise"))
        self.assertNotIn("✓", self.row_with(rows, "  Coding "))

    def test_none_in_force(self):
        rows = self.open(temperature=1.3)
        self.assertNotIn("✓", "\n".join(rows))
        self.assertEqual(self.sc.dialog.current().label, "Chat")

    def test_each_says_what_it_sets(self):
        self.open()
        said = {r.key: r.said() for r in self.sc.dialog.rows()}
        self.assertIn("temperature 0.7", said["chat"])
        self.assertIn("presence penalty 1.5", said["chat"])
        self.assertIn("DRY multiplier 0.8", said["creative"])
        self.assertIn("XTC probability 0.5", said["creative"])
        self.assertIn("DRY window 2,048", said["anti-loop"])
        for k, s in said.items():
            with self.subTest(k):
                self.assertTrue(s.endswith("."))


class PresetTheLines(_Preset):
    def test_a_pick_is_the_typed_line_and_closes(self):
        self.open()
        self.on("Chat")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/preset chat"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_the_one_in_force_is_a_yes_to_it(self):
        # As the slider's Enter on the level in force: the typed line,
        # which nets to no change, and the dialog closes.
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/preset coding"])
        self.assertFalse(self.sc.dialog.is_open)


class PresetFits(_Preset):
    def test_widths(self):
        for cols, rows in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, rows
                self.framed(self.open())
                self.sc.dialog.close()


class PresetPrinted(_Printed):
    def test_the_names_as_before(self):
        opened, apps = self.apps()
        for app in apps:
            run("preset", app)
        self.assertEqual(opened, [])
        self.assertEqual(
            self.out.getvalue().count("presets: " + " ".join(params.PRESETS)),
            3,
        )


# -- /soul -------------------------------------------------------------------


SOUL = "\n".join(f"line {i} of the soul" for i in range(1, 13))


class _Soul(_On):
    text = SOUL
    error = ""

    def setUp(self):
        super().setUp()
        from yvsai.store import soul

        home = Path(tempfile.mkdtemp())
        self.path = home / "soul.md"
        body = self.text
        fake = NS(
            text=lambda: body,
            raw=lambda: body,
            path=lambda: self.path,
            stats=lambda: {
                "path": str(self.path),
                "exists": True,
                "chars": len(body),
                "tokens": (len(body) + 3) // 4,
                "comment_chars": 0,
                "error": self.error,
            },
        )
        p = mock.patch.object(soul, "store", fake)
        p.start()
        self.addCleanup(p.stop)

    def open(self):
        run("soul", self.app())
        return self.grid()


class SoulInWords(_Soul):
    def test_title_size_and_rows(self):
        rows = self.open()
        top = self.top(rows)
        self.assertIn("Soul", top)
        self.assertIn(f"{(len(SOUL) + 3) // 4} tokens", top)
        self.assertEqual(
            self.labels(),
            [
                "Read it",
                "Edit in your editor",
                "Replace it",
                "Reset to the shipped soul…",
            ],
        )

    def test_where_it_lives_is_on_the_first_row(self):
        rows = self.open()
        self.assertIn("soul.md", self.row_with(rows, "❯ Read it"))


class SoulThePage(_Soul):
    def test_its_first_lines_and_back(self):
        self.open()
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn("Soul › soul.md", self.top(rows))
        self.row_with(rows, "File")
        self.row_with(rows, "12 lines")
        self.row_with(rows, "line 1 of the soul")
        self.assertNotIn("line 12 of the soul", "\n".join(rows))
        self.row_with(rows, "more lines")
        self.assertIn("Esc to go back", self.key_line(rows))
        press(self.sc, "escape")
        self.row_with(self.grid(), "❯ Read it")

    def test_the_count_of_the_rest_fits_at_eighty_by_twenty_four(self):
        # A detail page's words are cut, not scrolled: the opening and
        # the count of the rest have to fit the smallest common
        # terminal.
        self.cols, self.rows = 80, 24
        self.open()
        press(self.sc, "enter")
        rows = self.grid()
        self.row_with(rows, "line 5 of the soul")
        self.row_with(rows, "… 7 more lines")
        self.row_with(rows, "Show it whole")

    def test_show_it_whole(self):
        self.open()
        press(self.sc, "enter")
        self.on("Show it whole")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/soul show"])
        self.assertFalse(self.sc.dialog.is_open)


class SoulEmpty(_Soul):
    text = ""

    def test_says_it_is_empty(self):
        self.open()
        press(self.sc, "enter")
        self.row_with(self.grid(), "(empty)")


class SoulTheLines(_Soul):
    def test_edit(self):
        self.open()
        self.on("Edit in your editor")
        press(self.sc, "enter")
        self.assertEqual(self.sent, ["/soul edit"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_replace_is_a_field_and_the_typed_line(self):
        self.open()
        self.on("Replace it")
        press(self.sc, "enter")
        self.assertEqual(self.sc.dialog.page.kind, D.FIELD)
        self.assertEqual(self.sc.dialog.entry.text, "")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.sc.dialog.is_open)
        press(self.sc, "Be terse.", "enter")
        self.assertEqual(self.sent, ["/soul set Be terse."])
        self.assertFalse(self.sc.dialog.is_open)

    def test_reset_is_asked_first(self):
        self.open()
        self.on("Reset to the shipped soul…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.assertEqual(self.sent, [])
        q = self.sc._ask[0]
        self.assertIn("edits", q.question)
        self.assertEqual(q.options[0].label, D.KEEP)
        self.sc._resolve_ask([([D.CHANGE], "")])
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent, ["/soul reset"])

    def test_reset_kept(self):
        self.open()
        self.on("Reset to the shipped soul…")
        press(self.sc, "enter")
        self.assertTrue(wait_for(lambda: self.sc._ask is not None))
        self.sc._resolve_ask([([D.KEEP], "")])
        self.assertTrue(wait_for(lambda: self.sc._ask is None))
        self.assertEqual(self.sent, [])


class SoulFits(_Soul):
    def test_widths(self):
        for cols, rows in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, rows
                self.framed(self.open())
                press(self.sc, "enter")
                self.framed(self.grid())
                self.sc.dialog.close()


class SoulPrinted(_Printed):
    def test_the_soul_as_before(self):
        from yvsai.store import soul

        fake = NS(
            text=lambda: "be kind",
            stats=lambda: {"tokens": 2, "path": "/x/soul.md", "error": ""},
        )
        opened, apps = self.apps()
        with mock.patch.object(soul, "store", fake):
            for app in apps:
                run("soul", app)
        self.assertEqual(opened, [])
        self.assertEqual(self.out.getvalue().count("be kind"), 3)


# -- /config -----------------------------------------------------------------


class _Config(_On):
    def setUp(self):
        super().setUp()
        from yvsai import paths
        from yvsai.backend import providers as prov

        d = Path(tempfile.mkdtemp())
        self.there = d / "settings.json"
        self.there.write_text("{}")
        self.missing = d / "hooks.json"
        self.folder = d / "skills"
        self.folder.mkdir()
        (self.folder / "a").mkdir()
        listing = [
            ("settings", self.there),
            ("hooks", self.missing),
            ("skills", self.folder),
            ("mcp servers", d / "mcp.json"),
        ]
        p = mock.patch.object(paths, "describe", lambda: list(listing))
        p.start()
        self.addCleanup(p.stop)

        def no_probe():
            raise AssertionError("the dialog probed the keyring")

        self.probe = mock.patch.object(prov.secrets, "backend", no_probe)
        self.probe.start()
        self.addCleanup(self.probe.stop)

    def open(self):
        run("config", self.app())
        return self.grid()


class ConfigTheFiles(_Config):
    def test_title_tabs_and_rows(self):
        rows = self.open()
        top = self.top(rows)
        self.assertIn("Config", top)
        text = "\n".join(rows)
        self.assertIn("Files", text)
        self.assertIn("Permissions", text)
        self.row_with(rows, "⌕ Search config…")
        self.assertEqual(
            self.labels(),
            [
                "Home folder",
                "Settings",
                "Hooks",
                "Skills",
                "MCP servers",
                "API keys",
            ],
        )

    def test_a_missing_file_says_so(self):
        rows = self.open()
        self.assertIn("not made yet", self.row_with(rows, "Hooks"))
        self.assertIn("settings.json", self.row_with(rows, "Settings"))

    def test_every_row_has_a_sentence(self):
        self.open()
        for r in self.sc.dialog.rows():
            with self.subTest(r.label):
                self.assertTrue(r.said().rstrip().endswith("."))

    def test_enter_opens_its_page_and_esc_comes_back(self):
        self.open()
        self.on("Settings")
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn("Config › Settings", self.top(rows))
        self.row_with(rows, "Path")
        self.row_with(rows, "settings.json")
        self.assertIn("Esc to go back", self.key_line(rows))
        press(self.sc, "escape")
        self.row_with(self.grid(), "❯ Settings")

    def test_open_it_is_the_typed_line(self):
        self.open()
        self.on("Settings")
        press(self.sc, "enter")
        self.on("Open it")
        press(self.sc, "enter")
        self.assertEqual(self.sent, [f"/open {self.there}"])
        self.assertFalse(self.sc.dialog.is_open)

    def test_a_missing_file_has_nothing_to_open(self):
        self.open()
        self.on("Hooks")
        press(self.sc, "enter")
        self.assertEqual([r.label for r in self.sc.dialog.rows()], ["Back"])
        self.row_with(self.grid(), "not made yet")

    def test_a_folder_counts_what_is_in_it(self):
        self.open()
        self.on("Skills")
        press(self.sc, "enter")
        self.row_with(self.grid(), "1 entry")

    def test_the_keyring_is_asked_only_on_its_page(self):
        self.open()
        self.probe.stop()
        from yvsai.backend import providers as prov

        with mock.patch.object(prov.secrets, "backend", lambda: "keyring"):
            self.on("API keys")
            press(self.sc, "enter")
            self.row_with(self.grid(), "keyring")
        self.probe.start()


class ConfigPermissions(_Config):
    def perms(self):
        self.open()
        press(self.sc, "tab")
        return self.grid()

    def test_the_rows(self):
        self.perms()
        self.assertEqual(
            self.labels(),
            [
                "Permission mode",
                "Sandbox",
                "Read-only tools",
                "Run without asking",
                "Ask first",
                "Approved",
            ],
        )

    def test_nothing_here_can_act(self):
        self.perms()
        for r in self.sc.dialog.rows():
            with self.subTest(r.label):
                self.assertIsNone(r.line)
                self.assertFalse(r.acts)
                if r.page is not None:
                    for _n, rows in r.page().tabs:
                        self.assertEqual([x.key for x in rows], [D.BACK])

    def test_a_page_says_where_it_is_changed(self):
        self.perms()
        self.on("Sandbox")
        press(self.sc, "enter")
        rows = self.grid()
        self.assertIn("Config › Sandbox", self.top(rows))
        self.row_with(rows, "/set sandbox")


class ConfigFits(_Config):
    def test_widths(self):
        for cols, rows in ((80, 24), (120, 34), (60, 14)):
            with self.subTest(cols=cols):
                self.cols, self.rows = cols, rows
                self.framed(self.open())
                press(self.sc, "enter")
                self.framed(self.grid())
                self.sc.dialog.close()


class ConfigInAProject(_On):
    """A project's folder is named after its whole path, which pushed the
    file's own name past the column on the real screen: the project's part is
    folded, and its page says the path whole."""

    def test_the_file_is_named_and_the_project_folded(self):
        from yvsai import paths

        scope = "tmp-claude-1000--home-sam-Desktop-a-very-long-project-name"
        mem = paths.home() / "projects" / scope / "memory" / "pages"
        runs = (
            paths.home()
            / "projects"
            / scope
            / "sessions"
            / "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
            / "workflows"
        )
        listing = [("project memory", mem), ("workflow runs", runs)]
        with mock.patch.object(paths, "describe", lambda: list(listing)):
            run("config", self.app())
            rows = self.grid()
        self.assertIn(
            "projects/…/memory/pages", self.row_with(rows, "Project memory")
        )
        self.assertIn(
            "projects/…/sessions/…/workflows",
            self.row_with(rows, "Workflow runs"),
        )
        self.assertNotIn(scope, "\n".join(rows))


class ConfigPrinted(_Printed):
    def test_the_two_views_as_before(self):
        from yvsai.commands import config as C

        tabs = [("storage", ["  where"]), ("permissions", ["  what"])]
        with mock.patch.object(C, "_config_tabs", lambda app: tabs):
            opened, apps = self.apps()
            asides = []
            apps[2].screen.show_aside = lambda *a, **k: asides.append(k)
            for app in apps[:1] + apps[2:]:
                run("config", app)
        self.assertEqual(opened, [])
        self.assertIn("where", self.out.getvalue())
        self.assertEqual(
            [t[0] for t in asides[0]["tabs"]], ["storage", "permissions"]
        )


if __name__ == "__main__":
    unittest.main()
