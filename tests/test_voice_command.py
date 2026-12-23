"""`/voice`: turning speech to text on and off, and installing it."""

from __future__ import annotations

import unittest
from types import SimpleNamespace as NS
from unittest import mock

from yvsai import commands
from yvsai.commands import voice as vcmd
from yvsai.core import changes
from yvsai.core.voice import install
from yvsai.ui import theme

commands.load()
T = theme.get("fool", "night")


def _app(**settings):
    return NS(
        t=T,
        screen=None,
        settings=dict(settings),
        _commands_by_meaning=lambda typed: [],
    )


class _Home(unittest.TestCase):
    def setUp(self):
        for target, value in (
            ("yvsai.store.settings.save_settings", lambda *_a, **_k: None),
            ("yvsai.core.voice.record.why_not", lambda *a, **k: None),
        ):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        self.installed = False
        self.ran: list = []
        self.yes = True
        self.asked: list = []
        for target, value in (
            (
                "yvsai.core.voice.install.installed",
                lambda engine, lang="en": self.installed,
            ),
            (
                "yvsai.core.voice.install.missing",
                lambda engine, lang="en", **k: (
                    []
                    if self.installed
                    else [
                        install.Need("environment", 180),
                        install.Need("model", 650),
                    ]
                ),
            ),
            (
                "yvsai.core.voice.install.install",
                self._install,
            ),
            ("yvsai.commands.confirmed", self._confirmed),
        ):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def _install(self, engine, lang="en", on_progress=None, **k):
        self.ran.append((getattr(engine, "name", engine), lang))
        if on_progress:
            on_progress("model", 1, 2)
        self.installed = True

    def _confirmed(self, app, what, why):
        self.asked.append((what, why))
        return self.yes

    def run_cmd(self, app, line):
        from yvsai.app import Repl

        with changes.collecting() as got:
            Repl.cmd(app, line)
        return got


class TheCommand(_Home):
    def test_is_registered_with_its_verbs(self):
        c = commands.get("voice")
        self.assertIsNotNone(c)
        for v in ("on", "off", "install", "engine", "language", "send"):
            self.assertIn(v, c.verbs)
        self.assertIn("mic", c.verbs)
        self.assertIn("status", c.verbs)

    def test_off_by_default(self):
        from yvsai.core.params import ALL

        self.assertIs(ALL["voice"].default, False)


class OnAndOff(_Home):
    def test_on_with_an_engine_installed_turns_it_on(self):
        self.installed = True
        app = _app()
        got = self.run_cmd(app, "/voice on")
        self.assertIs(app.settings["voice"], True)
        self.assertEqual([c.name for c in got], ["voice"])
        self.assertEqual(self.asked, [])

    def test_on_with_nothing_installed_installs_it_first(self):
        app = _app()
        self.run_cmd(app, "/voice on")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.ran, [("parakeet", "en")])
        self.assertIs(app.settings["voice"], True)

    def test_on_with_the_install_refused_stays_off(self):
        self.yes = False
        app = _app()
        self.run_cmd(app, "/voice on")
        self.assertEqual(self.ran, [])
        self.assertFalse(app.settings.get("voice", False))

    def test_on_where_nothing_can_record_says_why(self):
        self.installed = True
        app = _app()
        with (
            mock.patch(
                "yvsai.core.voice.record.why_not",
                lambda *a, **k: "reached over ssh",
            ),
            mock.patch("yvsai.ui.render.error") as err,
        ):
            self.run_cmd(app, "/voice on")
        self.assertFalse(app.settings.get("voice", False))
        self.assertIn("ssh", " ".join(str(a) for a in err.call_args[0]))

    def test_off_lets_the_server_go(self):
        app = _app(voice=True)
        with mock.patch("yvsai.core.voice.client.release") as rel:
            self.run_cmd(app, "/voice off")
        self.assertIs(app.settings["voice"], False)
        rel.assert_called_once()


class Install(_Home):
    def test_asks_with_the_sizes_and_runs_once_on_a_yes(self):
        app = _app()
        self.run_cmd(app, "/voice install")
        self.assertEqual(len(self.asked), 1)
        what, why = self.asked[0]
        self.assertIn("830 MB", what + why)
        self.assertEqual(self.ran, [("parakeet", "en")])

    def test_a_no_installs_nothing(self):
        self.yes = False
        self.run_cmd(_app(), "/voice install")
        self.assertEqual(self.ran, [])

    def test_nothing_missing_asks_nothing(self):
        self.installed = True
        self.run_cmd(_app(), "/voice install")
        self.assertEqual(self.asked, [])
        self.assertEqual(self.ran, [])

    def test_the_chosen_engine_and_language(self):
        app = _app(voice_engine="moonshine", voice_language="ja")
        self.run_cmd(app, "/voice install")
        self.assertEqual(self.ran, [("moonshine", "ja")])

    def test_a_stop_installs_nothing_and_says_so(self):
        from yvsai.core import fetching

        def stopped(*a, **k):
            raise fetching.Stopped("stopped")

        with mock.patch("yvsai.core.voice.install.install", stopped):
            self.run_cmd(_app(), "/voice install")
        self.assertFalse(self.installed)


class Settings(_Home):
    def test_engine(self):
        app = _app()
        got = self.run_cmd(app, "/voice engine moonshine")
        self.assertEqual(app.settings["voice_engine"], "moonshine")
        self.assertEqual([c.name for c in got], ["voice_engine"])

    def test_an_unknown_engine_is_refused(self):
        app = _app()
        self.run_cmd(app, "/voice engine whisper")
        self.assertNotIn("voice_engine", app.settings)

    def test_language(self):
        app = _app()
        self.run_cmd(app, "/voice language ko")
        self.assertEqual(app.settings["voice_language"], "ko")

    def test_a_language_moonshine_lacks_is_refused(self):
        app = _app()
        self.run_cmd(app, "/voice language fr")
        self.assertNotIn("voice_language", app.settings)

    def test_send(self):
        app = _app()
        self.run_cmd(app, "/voice send send")
        self.assertEqual(app.settings["voice_send"], "send")

    def test_mic_and_back_to_the_default(self):
        app = _app()
        self.run_cmd(app, "/voice mic alsa_input.usb")
        self.assertEqual(app.settings["voice_mic"], "alsa_input.usb")
        self.run_cmd(app, "/voice mic default")
        self.assertEqual(app.settings["voice_mic"], "")


class TheDialog(_Home):
    def spec(self, **settings):
        with mock.patch(
            "yvsai.core.voice.record.devices",
            lambda *a, **k: [("alsa_input.pci", "Built-in Audio")],
        ):
            return vcmd._voice_spec(_app(**settings))

    def rows(self, spec):
        return [r for _tab, rows in spec.tabs for r in rows]

    def test_the_named_rows(self):
        keys = [r.key for r in self.rows(self.spec())]
        for k in ("voice", "engine", "language", "install", "send", "mic"):
            self.assertIn(k, keys)

    def test_every_row_composes_a_registered_line(self):
        c = commands.get("voice")
        for r in self.rows(self.spec()):
            value = r.get() if r.get else None
            line = r.line(value) if r.line else None
            if not line:
                continue
            with self.subTest(row=r.key, line=line):
                self.assertTrue(line.startswith("/voice"))
                words = line.split()
                if len(words) > 1:
                    self.assertIn(words[1], c.verbs)

    def test_each_engine_says_its_languages(self):
        eng = next(r for r in self.rows(self.spec()) if r.key == "engine")
        shown = " ".join(eng.show(v) for v in eng.values)
        self.assertIn("German", shown)
        self.assertIn("Japanese", shown)

    def test_the_microphones_found_are_offered(self):
        mic = next(r for r in self.rows(self.spec()) if r.key == "mic")
        self.assertIn("alsa_input.pci", mic.values)
        self.assertIn("default", mic.values)


if __name__ == "__main__":
    unittest.main()
