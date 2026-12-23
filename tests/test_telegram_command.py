"""/telegram: the user's door to the phone daemon."""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands, paths
from yvsai.core import changes
from yvsai.store import telegram as tgstore
from yvsai.ui import render, theme

from tests.dialog_rig import Rig, press

commands.load()
T = theme.get("fool", "night")


class _Screen:
    """The approval card and the panel, recorded."""

    def __init__(self, answer="once"):
        self.answer = answer
        self.cards: list[tuple[str, str]] = []
        self.panels: list[tuple[str, str]] = []

    def ask_approval(self, what, why, *a, **kw):
        self.cards.append((what, why))
        return self.answer

    def show_aside(self, title, text, **kw):
        self.panels.append((title, text))


class _Phone:
    """What `glue.attach` hands back: sends recorded, a `request` that answers
    `pairing` with `link`."""

    def __init__(self, link="https://t.me/yvsbot?start=SECRET42", why=""):
        self.sent: list[dict] = []
        self.asked: list[tuple[dict, tuple]] = []
        self.link = link
        self.why = why
        phone = self

        class _Client:
            def request(self, msg, timeout, want=None):
                phone.asked.append((msg, want))
                out = {"t": "pairing", "id": "x", "link": phone.link}
                if phone.why:
                    out["why"] = phone.why
                return out

            def connected(self):
                return True

        self.client = _Client()

    def send(self, msg):
        self.sent.append(msg)
        return True


def _app(screen=None):
    return NS(
        t=T,
        screen=screen,
        settings={"telegram_rich": True},
        _tg=None,
        _commands_by_meaning=lambda typed: [],
    )


class _Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = {
            "YVSAI_HOME": str(root / "state"),
            "HOME": str(root / "home"),
            tgstore.TOKEN_ENV: "123:abc",
        }
        (root / "home").mkdir()
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch(
            "yvsai.store.settings.save_settings", lambda *_a, **_k: None
        )
        p.start()
        self.addCleanup(p.stop)
        self.out = io.StringIO()
        render.set_sink(self.out)
        self.addCleanup(render.set_sink, None)
        self.root = root

    def run_cmd(self, app, line: str) -> list:
        from yvsai.commands.telegram import cmd_telegram

        with changes.collecting() as got:
            cmd_telegram(app, line)
        return got

    def said(self) -> str:
        return re.sub(r"\s+", " ", self.out.getvalue())

    def pair(self, owner: int = 42) -> None:
        cfg = tgstore.load()
        cfg["owner_chat_id"] = owner
        tgstore.save(cfg)


def _patched(test, **fns):
    for name, fn in fns.items():
        p = mock.patch(f"yvsai.core.telegram.{name}", fn)
        p.start()
        test.addCleanup(p.stop)


class OnStartsAndAttaches(_Home):
    def setUp(self):
        super().setUp()
        self.started: list[float] = []
        self.attached: list = []
        self.phone = _Phone()

        def ensure(timeout=5.0):
            self.started.append(timeout)
            return True

        def attach(app, role="terminal", token=None):
            self.attached.append(app)
            app._tg = self.phone
            return self.phone

        _patched(
            self,
            **{
                "launch.ensure_running": ensure,
                "launch.running": lambda timeout=1.0: False,
                "glue.attach": attach,
            },
        )

    def test_it_starts_the_daemon_and_attaches_this_terminal(self):
        self.pair()
        app = _app(_Screen())
        got = self.run_cmd(app, "on")
        self.assertEqual(len(self.started), 1)
        self.assertEqual(self.attached, [app])
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got], [("telegram", False, True)]
        )
        # Paired already: nothing is asked of the daemon about pairing.
        self.assertEqual(self.phone.asked, [])
        self.assertEqual(app.screen.panels, [])

    def test_unpaired_it_draws_the_daemons_pairing_link(self):
        app = _app(_Screen())
        self.run_cmd(app, "on")
        self.assertEqual(len(self.phone.asked), 1)
        msg, want = self.phone.asked[0]
        self.assertEqual(msg["t"], "pairing")
        self.assertEqual(tuple(want), ("pairing",))
        self.assertEqual(len(app.screen.panels), 1)
        title, text = app.screen.panels[0]
        self.assertIn("https://t.me/yvsbot?start=SECRET42", text)
        self.assertIn("/start SECRET42", text)
        # The QR is drawn in half blocks.
        self.assertTrue(any(c in text for c in "▀▄█"))

    def test_a_daemon_that_cannot_reach_the_service_says_why(self):
        self.phone.link = ""
        self.phone.why = "cannot reach Telegram"
        app = _app(_Screen())
        self.run_cmd(app, "on")
        self.assertEqual(app.screen.panels, [])
        self.assertIn("cannot reach Telegram", self.said())

    def test_the_home_defaults_to_the_folder_it_was_run_in(self):
        self.pair()
        self.run_cmd(_app(_Screen()), "on")
        self.assertEqual(tgstore.load()["home"], os.getcwd())

    def test_a_home_already_chosen_is_kept(self):
        self.pair()
        cfg = tgstore.load()
        cfg["home"] = str(self.root)
        tgstore.save(cfg)
        self.run_cmd(_app(_Screen()), "on")
        self.assertEqual(tgstore.load()["home"], str(self.root))

    def test_the_rich_setting_reaches_the_daemons_file(self):
        self.pair()
        app = _app(_Screen())
        app.settings["telegram_rich"] = False
        self.run_cmd(app, "on")
        self.assertIs(tgstore.load()["rich"], False)

    def test_already_on_is_said_and_no_row_drawn(self):
        self.pair()
        app = _app(_Screen())
        app._tg = self.phone
        with mock.patch(
            "yvsai.core.telegram.launch.running", lambda timeout=1.0: True
        ):
            got = self.run_cmd(app, "on")
        self.assertEqual(got, [])
        self.assertIn("already on", self.said())

    def test_a_daemon_that_will_not_start_names_its_log(self):
        app = _app(_Screen())
        with mock.patch(
            "yvsai.core.telegram.launch.ensure_running",
            lambda timeout=5.0: False,
        ):
            got = self.run_cmd(app, "on")
        self.assertEqual(got, [])
        self.assertEqual(self.attached, [])
        self.assertIn(paths.telegram_daemon_log().name, self.said())

    def test_no_token_gives_the_steps_and_starts_nothing(self):
        app = _app(_Screen())
        with mock.patch.dict(os.environ, {tgstore.TOKEN_ENV: ""}):
            with mock.patch(
                "yvsai.store.telegram.token", lambda: ("", "nowhere")
            ):
                self.run_cmd(app, "on")
        self.assertEqual(self.started, [])
        self.assertIn("BotFather", self.said())


class NoTokenIsSaidOnce(_Home):
    """Each press of the dialog's phone switch sent `/telegram on`, and each
    answered with the refusal and the four steps."""

    def no_token(self):
        p = mock.patch("yvsai.store.telegram.token", lambda: ("", "nowhere"))
        p.start()
        self.addCleanup(p.stop)

    def row(self, app, key="on"):
        from yvsai.commands.telegram import _telegram_spec

        spec = _telegram_spec(app)
        rows = [r for _tab, rs in spec.tabs for r in rs]
        return next(r for r in rows if r.key == key)

    def test_the_dialogs_switch_says_why_on_its_row(self):
        self.no_token()
        row = self.row(_app(_Screen()))
        self.assertIn("token", row.off)
        self.assertEqual(self.said(), "")

    def test_with_a_token_the_switch_moves(self):
        self.assertEqual(self.row(_app(_Screen())).off, "")

    def test_the_token_row_stays_open_without_one(self):
        self.no_token()
        self.assertEqual(self.row(_app(_Screen()), "token").off, "")

    def test_a_second_on_is_one_line(self):
        self.no_token()
        app = _app(_Screen())
        self.run_cmd(app, "on")
        first = self.out.getvalue()
        self.run_cmd(app, "on")
        second = self.out.getvalue()[len(first) :]
        self.assertIn("BotFather", first)
        self.assertNotIn("BotFather", second)
        self.assertEqual(len(second.strip().splitlines()), 1, second)
        self.assertIn("/telegram token", second)

    def test_status_still_gives_the_steps_when_asked(self):
        self.no_token()
        app = _app(_Screen())
        self.run_cmd(app, "on")
        mark = len(self.out.getvalue())
        self.run_cmd(app, "status")
        self.assertIn("BotFather", self.out.getvalue()[mark:])


class TheSwitchOnARealScreen(Rig):
    """The press itself, on a real Screen through its key processor: with no
    token, every arrow and Space on the phone switch sends nothing and writes
    nothing into the conversation; the reason is on the row."""

    def test_pressing_it_sends_nothing(self):
        from yvsai.commands.telegram import _telegram_spec

        app = _app(self.sc)
        with (
            mock.patch("yvsai.store.telegram.token", lambda: ("", "")),
            mock.patch("yvsai.core.telegram.glue.phone", lambda app: None),
        ):
            spec = _telegram_spec(app)
        self.sc.dialog.open(spec)
        before = list(self.tr.lines)
        for _ in range(5):
            press(self.sc, "right", "left", "space")
        self.assertEqual(self.sent, [])
        self.assertEqual(list(self.tr.lines), before)
        self.assertIn("no bot token yet", "\n".join(self.grid()))


class OffStops(_Home):
    def setUp(self):
        super().setUp()
        self.stopped: list[int] = []
        self.detached: list = []

        def stop(timeout=10.0):
            self.stopped.append(1)
            return True

        def detach(app):
            self.detached.append(app)
            app._tg = None

        _patched(
            self,
            **{
                "launch.stop": stop,
                "launch.running": lambda timeout=1.0: True,
                "glue.detach": detach,
                "glue.drop_tool": lambda: None,
            },
        )

    def test_it_lets_go_and_stops_the_daemon(self):
        app = _app(_Screen())
        app._tg = _Phone()
        got = self.run_cmd(app, "off")
        self.assertEqual(self.detached, [app])
        self.assertEqual(self.stopped, [1])
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got], [("telegram", True, False)]
        )

    def test_already_off_stops_nothing(self):
        app = _app(_Screen())
        with mock.patch(
            "yvsai.core.telegram.launch.running", lambda timeout=1.0: False
        ):
            got = self.run_cmd(app, "off")
        self.assertEqual(got, [])
        self.assertEqual(self.stopped, [])
        self.assertIn("already off", self.said())

    def test_a_daemon_that_will_not_stop_says_so(self):
        app = _app(_Screen())
        with mock.patch(
            "yvsai.core.telegram.launch.stop", lambda timeout=10.0: False
        ):
            got = self.run_cmd(app, "off")
        self.assertEqual(got, [])
        self.assertIn(paths.telegram_daemon_log().name, self.said())

    def test_a_boot_unit_is_named_as_the_way_it_comes_back(self):
        unit = paths.telegram_unit_file()
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\n")
        got = self.run_cmd(_app(_Screen()), "off")
        self.assertEqual(len(got), 1)
        self.assertIn("/telegram boot off", got[0].hint)


class BootWritesTheUnit(_Home):
    def setUp(self):
        super().setUp()
        self.calls: list[tuple] = []

        def systemctl(*args):
            self.calls.append(args)
            return 0, ""

        self.running = False
        _patched(
            self,
            **{
                "launch._systemctl": systemctl,
                "launch.running": lambda timeout=1.0: self.running,
            },
        )
        self.unit = paths.telegram_unit_file()

    def test_the_card_names_the_file_and_the_command(self):
        screen = _Screen(answer="deny")
        self.run_cmd(_app(screen), "boot on")
        self.assertEqual(len(screen.cards), 1)
        what, why = screen.cards[0]
        self.assertIn(str(self.unit), what)
        self.assertIn("ExecStart=", what)
        self.assertIn("--telegram-daemon", what)
        # Refused: nothing written, nothing enabled.
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.calls, [])

    def test_confirmed_it_writes_the_unit_the_card_showed(self):
        screen = _Screen()
        planted = {
            "SOME_PROVIDER_KEY": "sk-should-not-land",
            "PATH": "/opt/x/bin:/usr/bin",
        }
        with mock.patch.dict(os.environ, planted):
            got = self.run_cmd(_app(screen), "boot on")
        body = self.unit.read_text()
        self.assertIn(body.strip(), screen.cards[0][0])
        start = [ln for ln in body.splitlines() if ln.startswith("ExecStart=")]
        self.assertEqual(len(start), 1)
        self.assertTrue(start[0].endswith('"--telegram-daemon"'))
        self.assertIn("WantedBy=default.target", body)
        self.assertIn('Environment="PATH=/opt/x/bin:/usr/bin"', body)
        names = {
            m.group(1)
            for m in re.finditer(r'^Environment="?([A-Z_]+)=', body, re.M)
        }
        # PATH, and the state home only because it is set here.
        self.assertEqual(names, {"PATH", "YVSAI_HOME"})
        self.assertNotIn("sk-should-not-land", body)
        self.assertNotIn("123:abc", body)
        self.assertIn(("daemon-reload",), self.calls)
        self.assertIn(("enable", "--now", self.unit.name), self.calls)
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got],
            [("telegram boot", False, True)],
        )

    def test_with_the_daemon_already_up_it_is_only_enabled(self):
        self.running = True
        self.run_cmd(_app(_Screen()), "boot on")
        self.assertIn(("enable", self.unit.name), self.calls)
        self.assertNotIn(("enable", "--now", self.unit.name), self.calls)

    def test_a_control_character_is_refused_before_any_card(self):
        screen = _Screen()
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin\nExecStartPre=x"}):
            self.run_cmd(_app(screen), "boot on")
        self.assertEqual(screen.cards, [])
        self.assertFalse(self.unit.exists())

    def test_systemctl_refusing_is_said_with_the_command(self):
        def no(*args):
            self.calls.append(args)
            return 1, "Failed to connect to bus"

        with mock.patch("yvsai.core.telegram.launch._systemctl", no):
            self.run_cmd(_app(_Screen()), "boot on")
        out = self.said()
        self.assertIn("Failed to connect to bus", out)
        self.assertIn("systemctl --user", out)

    def test_off_disables_and_removes_the_file(self):
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text("[Service]\n")
        got = self.run_cmd(_app(_Screen()), "boot off")
        self.assertFalse(self.unit.exists())
        self.assertIn(("disable", self.unit.name), self.calls)
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got],
            [("telegram boot", True, False)],
        )

    def test_off_with_no_unit_is_already_off(self):
        got = self.run_cmd(_app(_Screen()), "boot off")
        self.assertEqual(got, [])
        self.assertEqual(self.calls, [])

    def test_bare_boot_says_which_and_changes_nothing(self):
        self.run_cmd(_app(_Screen()), "boot")
        self.assertIn("boot", self.said())
        self.assertFalse(self.unit.exists())
        self.assertEqual(self.calls, [])


class HomeIsSaved(_Home):
    def test_a_folder_is_written_to_the_daemons_file(self):
        folder = self.root / "work"
        folder.mkdir()
        got = self.run_cmd(_app(), f"home {folder}")
        self.assertEqual(tgstore.load()["home"], str(folder))
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].name, "telegram home")
        self.assertEqual(got[0].new, str(folder))

    def test_a_folder_that_is_not_there_is_refused(self):
        got = self.run_cmd(_app(), f"home {self.root / 'nope'}")
        self.assertEqual(got, [])
        self.assertEqual(tgstore.load()["home"], "")

    def test_tilde_is_the_home_folder(self):
        self.run_cmd(_app(), "home ~")
        self.assertEqual(tgstore.load()["home"], str(Path.home()))

    def test_bare_home_says_where(self):
        self.run_cmd(_app(), "home")
        self.assertIn("home", self.said())
        self.assertEqual(tgstore.load()["home"], "")


class WatchSendsWatch(_Home):
    def test_on_and_off_are_sent_on_this_terminals_connection(self):
        app = _app()
        app._tg = _Phone()
        got = self.run_cmd(app, "watch on")
        self.assertEqual(app._tg.sent, [{"t": "watch", "on": True}])
        self.assertEqual(
            [(c.name, c.new) for c in got], [("telegram watch", True)]
        )
        got = self.run_cmd(app, "watch off")
        self.assertEqual(app._tg.sent[-1], {"t": "watch", "on": False})
        self.assertEqual(
            [(c.name, c.new) for c in got], [("telegram watch", False)]
        )

    def test_bare_watch_turns_it_on(self):
        app = _app()
        app._tg = _Phone()
        self.run_cmd(app, "watch")
        self.assertEqual(app._tg.sent, [{"t": "watch", "on": True}])

    def test_with_no_phone_nothing_is_sent(self):
        app = _app()
        got = self.run_cmd(app, "watch on")
        self.assertEqual(got, [])
        self.assertIn("/telegram on", self.said())


class WatchIsGone(_Home):
    def test_the_setting_is_not_a_parameter_any_more(self):
        from yvsai.core import params

        self.assertNotIn("telegram_watch", params.ALL)
        self.assertIn("telegram_rich", params.ALL)
        self.assertIs(params.ALL["telegram_rich"].default, True)

    def test_a_saved_value_migrates_out_with_a_note(self):
        from yvsai.store import settings as store

        f = paths.settings_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"telegram_watch": True}))
        loaded = store.load_settings()
        self.assertNotIn("telegram_watch", loaded)
        notes = " ".join(store.migrations_applied())
        self.assertIn("telegram_watch was removed", notes)
        self.assertIn("/telegram watch", notes)


class RichReachesTheDaemon(_Home):
    def test_set_writes_it_into_the_daemons_file(self):
        from yvsai.commands import config

        self.assertIn("telegram_rich", config._OWNED)
        app = _app()
        with changes.collecting() as got:
            config._OWNED["telegram_rich"](app, False)
        self.assertIs(app.settings["telegram_rich"], False)
        self.assertIs(tgstore.load()["rich"], False)
        self.assertEqual(
            [(c.name, c.old, c.new) for c in got],
            [("telegram_rich", True, False)],
        )
        # The daemon reads it as it starts, which the row says.
        self.assertEqual(got[0].tail, "next daemon start")


class StatusReadsTheDaemon(_Home):
    def test_it_says_what_the_daemon_answers(self):
        st = {
            "t": "status",
            "id": "x",
            "pid": 4242,
            "uptime": 3725.0,
            "telegram": "ok",
            "last_error": "network",
            "conflict": True,
            "topics": 3,
            "topics_on": True,
            "queued": 1,
            "failed": 0,
            "headless": 2,
            "clients": 4,
            "rung": "html",
            "paired": True,
            "bot": "yvsbot",
            "last_poll_age": 2.5,
            "last_poll_ms": 24980,
        }
        with mock.patch(
            "yvsai.core.telegram.launch.status", lambda timeout=2.0: st
        ):
            self.run_cmd(_app(), "status")
        out = self.said()
        for word in (
            "4242",
            "1h 2m",
            "ok",
            "network",
            "409",
            "html",
            "@yvsbot",
        ):
            self.assertIn(word, out)
        self.assertIn("2 headless", out)

    def test_no_daemon_says_off(self):
        with mock.patch(
            "yvsai.core.telegram.launch.status", lambda timeout=2.0: None
        ):
            self.run_cmd(_app(), "status")
        out = self.said()
        self.assertIn("off", out)
        self.assertIn("/telegram on", out)

    def test_nothing_configured_guides(self):
        with mock.patch("yvsai.store.telegram.token", lambda: ("", "nowhere")):
            self.run_cmd(_app(), "status")
        self.assertIn("BotFather", self.said())

    def test_bare_is_status_with_no_dialog(self):
        seen = []
        with mock.patch(
            "yvsai.core.telegram.launch.status",
            lambda timeout=2.0: seen.append(1),
        ):
            self.run_cmd(_app(), "")
        self.assertEqual(seen, [1])


class Registered(unittest.TestCase):
    def test_it_is_a_known_command_with_every_verb(self):
        cmd = {c.name: c for c in commands.all_commands()}["telegram"]
        for verb in ("token", "on", "off", "status", "home", "boot", "watch"):
            self.assertIn(verb, cmd.verbs)

    def test_the_old_pieces_are_gone(self):
        import importlib

        for mod in ("instances", "repl"):
            with self.assertRaises(ImportError):
                importlib.import_module(f"yvsai.core.telegram.{mod}")
        from yvsai.core.telegram import bridge

        self.assertFalse(hasattr(bridge, "Bridge"))
        self.assertTrue(hasattr(bridge, "PollLock"))
        self.assertFalse(hasattr(paths, "telegram_instances_dir"))
        self.assertFalse(hasattr(paths, "telegram_focus_file"))

    def test_an_unknown_verb_is_refused(self):
        out = io.StringIO()
        render.set_sink(out)
        self.addCleanup(render.set_sink, None)
        from yvsai.commands.telegram import cmd_telegram

        cmd_telegram(_app(), "sideways")
        self.assertIn("sideways", out.getvalue())


if __name__ == "__main__":
    unittest.main()
