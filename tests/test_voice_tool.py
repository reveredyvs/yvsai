"""`transcribe`: the model reads the speech in a file on this machine."""

from __future__ import annotations

import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from yvsai.core import provenance
from yvsai.tools import voice_tool as vt


def _wav(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


def _setting(table):
    return lambda name, default: table.get(name, default)


class _Dir(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="vtool-"))
        self.asked: list = []

        def hear(path, engine, lang="en", long=False, timeout=None):
            self.asked.append((Path(path).name, engine, lang, long))
            return "hello there"

        p = mock.patch("yvsai.core.voice.client.transcribe", hear)
        p.start()
        self.addCleanup(p.stop)

    def tool(self, engine="parakeet", lang="en"):
        return vt.TranscribeTool(engine, lang)


class WhenItIsOffered(unittest.TestCase):
    def test_nothing_installed_offers_nothing(self):
        with mock.patch(
            "yvsai.core.voice.install.installed", lambda e, lang="en": False
        ):
            self.assertEqual(vt.voice_tools(_setting({})), [])

    def test_the_chosen_engine_when_it_is_installed(self):
        with mock.patch(
            "yvsai.core.voice.install.installed", lambda e, lang="en": True
        ):
            got = vt.voice_tools(
                _setting({"voice_engine": "moonshine", "voice_language": "ja"})
            )
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0].engine, got[0].lang), ("moonshine", "ja"))

    def test_offered_with_voice_off_where_an_engine_is_installed(self):
        """Voice off is space being a space; an installed engine still hears
        the model's files, as it hears the phone's notes."""
        with mock.patch(
            "yvsai.core.voice.install.installed",
            lambda e, lang="en": e == "parakeet",
        ):
            got = vt.voice_tools(
                _setting({"voice": False, "voice_engine": "moonshine"})
            )
        self.assertEqual([t.engine for t in got], ["parakeet"])

    def test_parked_and_read_only(self):
        from yvsai.tools.registry import KIT_CORE

        t = vt.TranscribeTool("parakeet", "en")
        self.assertNotIn(t.name, KIT_CORE)
        self.assertTrue(t.read_only)
        self.assertFalse(t.dangerous)


class TheDescription(unittest.TestCase):
    def test_names_every_language_parakeet_hears(self):
        d = vt.TranscribeTool("parakeet", "en").description
        for lang in ("German", "French", "Ukrainian", "English"):
            self.assertIn(lang, d)

    def test_a_moonshine_install_names_its_one_language(self):
        d = vt.TranscribeTool("moonshine", "ja").description
        self.assertIn("Japanese", d)
        self.assertNotIn("German", d)

    def test_no_engine_or_vendor_name(self):
        for engine, lang in (("parakeet", "en"), ("moonshine", "ko")):
            d = vt.TranscribeTool(engine, lang).description.lower()
            for name in ("parakeet", "moonshine", "nvidia", "useful"):
                self.assertNotIn(name, d)

    def test_takes_a_path(self):
        """The door's read fence reads an argument called `path`."""
        t = vt.TranscribeTool("parakeet", "en")
        self.assertIn("path", t.parameters["properties"])
        self.assertEqual(t.parameters["required"], ["path"])


class Running(_Dir):
    def test_a_short_clip_is_heard_whole(self):
        f = _wav(self.d / "note.wav", 4)
        got = self.tool().run(path=str(f))
        self.assertIn("hello there", got)
        self.assertEqual(self.asked, [("note.wav", "parakeet", "en", False)])

    def test_past_half_a_minute_is_cut_at_its_pauses(self):
        f = _wav(self.d / "talk.wav", 31)
        self.tool().run(path=str(f))
        self.assertTrue(self.asked[0][3])

    def test_a_file_it_cannot_measure_is_read_as_long(self):
        f = self.d / "memo.ogg"
        f.write_bytes(b"OggS" + b"\x00" * 64)
        self.tool().run(path=str(f))
        self.assertTrue(self.asked[0][3])

    def test_the_installed_language(self):
        f = _wav(self.d / "k.wav", 2)
        self.tool("moonshine", "ko").run(path=str(f))
        self.assertEqual(self.asked[0][1:3], ("moonshine", "ko"))

    def test_a_missing_file_is_an_error(self):
        got = self.tool().run(path=str(self.d / "gone.wav"))
        self.assertTrue(got.startswith("error:"), got)
        self.assertEqual(self.asked, [])

    def test_a_file_that_is_not_audio_is_refused(self):
        f = self.d / "notes.txt"
        f.write_text("not speech")
        got = self.tool().run(path=str(f))
        self.assertTrue(got.startswith("error:"), got)
        self.assertEqual(self.asked, [])

    def test_a_video_is_heard(self):
        f = self.d / "clip.mp4"
        f.write_bytes(b"\x00" * 64)
        got = self.tool().run(path=str(f))
        self.assertIn("hello there", got)

    def test_says_it_is_a_reading(self):
        f = _wav(self.d / "note.wav", 2)
        got = self.tool().run(path=str(f))
        self.assertIn("may contain errors", got)

    def test_silence_says_so(self):
        f = _wav(self.d / "quiet.wav", 2)
        with mock.patch(
            "yvsai.core.voice.client.transcribe", lambda *a, **k: ""
        ):
            got = self.tool().run(path=str(f))
        self.assertIn("no speech", got)

    def test_a_failure_is_an_error_line(self):
        from yvsai.core.voice import client

        def broke(*a, **k):
            raise client.VoiceError("the speech server did not start")

        f = _wav(self.d / "note.wav", 2)
        with mock.patch("yvsai.core.voice.client.transcribe", broke):
            got = self.tool().run(path=str(f))
        self.assertTrue(got.startswith("error:"), got)
        self.assertIn("did not start", got)

    def test_the_answer_is_data(self):
        """What the recogniser heard is somebody's speech, not this program's
        words, so the loop wraps it like a fetched page."""
        self.assertNotIn("transcribe", provenance.NOT_DATA)


class TheRow(_Dir):
    def test_row_names_the_file_with_home_as_tilde(self):
        home = str(Path.home())
        row = self.tool().row({"path": f"{home}/rec/note.wav"})
        self.assertEqual(row, "~/rec/note.wav")

    def test_view_counts_the_words(self):
        v = self.tool().view({"path": "x.wav"}, "hello there friend")
        self.assertIn("3 words", v["summary"])


class Registered(unittest.TestCase):
    def test_a_terminal_and_a_child_register_it(self):
        import inspect

        from yvsai import app
        from yvsai.core import child

        for mod in (app, child):
            with self.subTest(mod=mod.__name__):
                self.assertIn("voice_tools(", inspect.getsource(mod))


if __name__ == "__main__":
    unittest.main()
