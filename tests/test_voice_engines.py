"""The speech engines yvsai can install, and where they live."""

from __future__ import annotations

import unittest

from yvsai import paths
from yvsai.core.voice import engines

PARAKEET = (
    "bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv "
    "ru uk"
).split()
MOONSHINE = "ar es de en ja ko vi uk zh tl".split()


class TheCatalog(unittest.TestCase):
    def test_parakeet_hears_the_25_european_languages(self):
        e = engines.get("parakeet")
        self.assertEqual(sorted(e.languages), sorted(PARAKEET))
        self.assertFalse(e.streams)
        self.assertFalse(e.per_language)

    def test_moonshine_is_one_model_a_language_and_streams(self):
        e = engines.get("moonshine")
        self.assertEqual(sorted(e.languages), sorted(MOONSHINE))
        self.assertTrue(e.streams)
        self.assertTrue(e.per_language)

    def test_parakeet_is_the_default(self):
        self.assertEqual(engines.DEFAULT, "parakeet")
        self.assertEqual(list(engines.ENGINES)[0], "parakeet")

    def test_an_unknown_engine_is_none(self):
        self.assertIsNone(engines.get("whisper"))

    def test_every_pinned_file_has_a_hash_a_size_and_an_https_url(self):
        for e in engines.ENGINES.values():
            for f in e.files:
                with self.subTest(engine=e.name, file=f.name):
                    self.assertRegex(f.sha256, r"^[0-9a-f]{64}$")
                    self.assertGreater(f.size, 0)
                    self.assertTrue(f.url.startswith("https://"))
                    # Pinned to a commit, never a branch
                    # that moves.
                    self.assertRegex(f.url, r"/resolve/[0-9a-f]{40}/")

    def test_the_parakeet_model_is_its_four_files_and_the_vad(self):
        names = {f.name for f in engines.get("parakeet").files}
        self.assertEqual(
            names,
            {
                "parakeet/encoder-model.int8.onnx",
                "parakeet/decoder_joint-model.int8.onnx",
                "parakeet/vocab.txt",
                "parakeet/config.json",
                "silero/silero_vad.onnx",
                "silero/config.json",
            },
        )

    def test_packages_are_pinned_to_one_version(self):
        for e in engines.ENGINES.values():
            for pkg in e.packages:
                with self.subTest(pkg=pkg):
                    self.assertRegex(pkg, r"^[a-z0-9_.\-\[\]]+==[0-9.]+$")

    def test_moonshine_says_which_languages_are_not_free_to_use(self):
        e = engines.get("moonshine")
        self.assertFalse(e.restricted("en"))
        self.assertTrue(e.restricted("ar"))
        self.assertIsNone(engines.get("parakeet").restricted("en") or None)


class TheLanguageLine(unittest.TestCase):
    def test_names_every_language_in_words(self):
        line = engines.languages_line("parakeet")
        for word in ("English", "French", "Ukrainian", "Maltese"):
            self.assertIn(word, line)
        self.assertEqual(line.count(","), 24)

    def test_a_per_language_engine_names_the_one_installed(self):
        line = engines.languages_line("moonshine", "ja")
        self.assertIn("Japanese", line)
        self.assertNotIn("Arabic", line)

    def test_names_no_vendor(self):
        line = engines.languages_line("parakeet").lower()
        for vendor in ("nvidia", "parakeet", "moonshine", "onnx"):
            self.assertNotIn(vendor, line)


class WhereItLives(unittest.TestCase):
    def test_under_the_home_and_protected(self):
        from yvsai.tools.permissions import protected_dirs

        v = paths.voice_dir()
        self.assertEqual(v.parent, paths.home())
        self.assertIn(str(v), protected_dirs())
        self.assertIn(str(v), {str(p) for _, p in paths.describe()})
        self.assertEqual(paths.voice_env_dir().parent, v)
        self.assertEqual(paths.voice_models_dir().parent, v)

    def test_a_write_there_names_the_command_that_installs_it(self):
        # The generic protected-folder sentence names cron_create and
        # memory_write, neither of which writes a speech environment.
        from yvsai.tools import permissions as P

        target = paths.voice_env_dir() / "lib" / "sitecustomize.py"
        v = P.approvals.check(f"cp x {target}")
        self.assertFalse(v.allowed)
        self.assertIn("/voice install", v.reason)
        self.assertNotIn("cron_create", v.reason)
        said = P.writing_here_is_hardline(str(target))
        self.assertIn("/voice install", said)

    def test_under_a_deep_home_the_socket_still_fits(self):
        import os

        old = os.environ.get("YVSAI_HOME")
        self.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
        deep = "/tmp/" + "d" * 120
        os.environ["YVSAI_HOME"] = deep
        run = paths.voice_run_dir()
        self.assertLess(len(os.fsencode(str(run / "voice.sock"))), 100)
        self.assertFalse(str(run).startswith(deep))
        # One home, one server: the same home asks the same place, and
        # another home another.
        self.assertEqual(paths.voice_run_dir(), run)
        os.environ["YVSAI_HOME"] = deep + "x"
        self.assertNotEqual(paths.voice_run_dir(), run)

    def test_the_socket_lives_under_the_cache(self):
        run = paths.voice_run_dir()
        self.assertEqual(run.parent, paths.cache_dir())
        # A unix socket path must fit sun_path's 108 bytes.
        self.assertLess(len(str(run / "voice.sock")), 100)


class TheOldDoorStays(unittest.TestCase):
    def test_transcribe_and_say_unread_are_still_there(self):
        from yvsai.core import voice

        self.assertTrue(callable(voice.transcribe))
        self.assertTrue(callable(voice.say_unread))


if __name__ == "__main__":
    unittest.main()
