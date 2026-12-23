"""The soft clicks at the start and the end of a held space."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import wave

from yvsai.core.voice import click


class _Home(unittest.TestCase):
    def setUp(self):
        old = os.environ.get("YVSAI_HOME")
        d = tempfile.mkdtemp(prefix="vk-")
        os.environ["YVSAI_HOME"] = d
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
        self.addCleanup(shutil.rmtree, d, True)


class TheClick(_Home):
    def test_is_a_short_mono_wav(self):
        p = click.path("start")
        with wave.open(str(p)) as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertLess(w.getnframes() / w.getframerate(), 0.1)

    def test_start_and_stop_sound_different(self):
        self.assertNotEqual(
            click.path("start").read_bytes(), click.path("stop").read_bytes()
        )

    def test_is_made_once(self):
        p = click.path("stop")
        t = p.stat().st_mtime_ns
        self.assertEqual(click.path("stop").stat().st_mtime_ns, t)

    def test_is_played_whatever_the_sounds_setting(self):
        played = []
        click.play("start", player=played.append)
        self.assertEqual(played, [click.path("start")])

    def test_an_unknown_kind_plays_nothing(self):
        played = []
        click.play("boom", player=played.append)
        self.assertEqual(played, [])


if __name__ == "__main__":
    unittest.main()
