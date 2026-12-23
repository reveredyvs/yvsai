"""Inbound media a multimodal model can use: a photo, a video frame, a voice
transcript.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yvsai.app as app
from yvsai.core.telegram import glue as tgglue


class MediaPending(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev is not None
                else os.environ.pop("YVSAI_HOME", None)
            )
        )

    def _repl(self):
        r = app.Repl()
        r.pending_images = []
        return r

    def test_a_photo_is_added_for_a_multimodal_model(self):
        r = self._repl()
        extra = tgglue.media_pending(r, "/x/a.jpg", "photo")
        self.assertEqual(extra, "")
        self.assertEqual([str(p) for p in r.pending_images], ["/x/a.jpg"])

    def test_a_video_contributes_a_frame_when_one_is_extracted(self):
        r = self._repl()
        self.addCleanup(setattr, tgglue, "video_frame", tgglue.video_frame)
        tgglue.video_frame = lambda p: Path("/x/clip.frame.jpg")
        tgglue.media_pending(r, "/x/clip.mp4", "video")
        self.assertIn("/x/clip.frame.jpg", [str(p) for p in r.pending_images])

    def test_a_video_without_ffmpeg_still_delivers_the_path_only(self):
        r = self._repl()
        self.addCleanup(setattr, tgglue, "video_frame", tgglue.video_frame)
        # no ffmpeg, or the extraction failed
        tgglue.video_frame = lambda p: None
        extra = tgglue.media_pending(r, "/x/clip.mp4", "video")
        self.assertEqual(extra, "")
        self.assertEqual(r.pending_images, [])

    def test_a_voice_note_is_transcribed_when_a_hook_is_wired(self):
        r = self._repl()
        type(r).transcribe_hook = staticmethod(lambda p: "hello there")
        try:
            extra = tgglue.media_pending(r, "/x/v.ogg", "voice")
        finally:
            type(r).transcribe_hook = None
        self.assertIn("hello there", extra)
        self.assertIn("speech recognition", extra)
        self.assertIn("may contain errors", extra)

    def test_a_voice_note_without_a_hook_is_path_only(self):
        r = self._repl()
        with mock.patch(
            "yvsai.core.voice.install.installed", lambda e, lang="en": False
        ):
            extra = tgglue.media_pending(r, "/x/v.ogg", "voice")
        self.assertEqual(extra, "")
        self.assertEqual(r.pending_images, [])

    def test_an_installed_engine_hears_a_voice_note(self):
        r = self._repl()
        r.settings["voice"] = False
        heard = []

        def hear(path, engine, lang="en", long=False, timeout=None):
            heard.append((path, engine))
            return "buy milk"

        with (
            mock.patch(
                "yvsai.core.voice.install.installed",
                lambda e, lang="en": e == "parakeet",
            ),
            mock.patch("yvsai.core.voice.client.transcribe", hear),
            mock.patch.object(tgglue, "say", lambda *a, **k: True),
        ):
            extra = tgglue.media_pending(r, "/x/v.ogg", "voice")
        self.assertEqual(heard, [("/x/v.ogg", "parakeet")])
        self.assertIn("buy milk", extra)

    def test_the_phone_hears_back_what_was_heard(self):
        r = self._repl()
        said = []
        type(r).transcribe_hook = staticmethod(lambda p: "buy milk")
        try:
            with mock.patch.object(
                tgglue,
                "say",
                lambda app, text, kind="message": said.append(text) or True,
            ):
                tgglue.media_pending(r, "/x/v.ogg", "voice")
        finally:
            type(r).transcribe_hook = None
        self.assertEqual(said, ['🎤 "buy milk"'])

    def test_nothing_installed_says_how_to_install(self):
        from yvsai.core import voice

        r = self._repl()
        said = []
        voice._told.clear()
        self.addCleanup(voice._told.clear)
        with (
            mock.patch(
                "yvsai.core.voice.install.installed",
                lambda e, lang="en": False,
            ),
            mock.patch.object(
                tgglue,
                "say",
                lambda app, text, kind="message": said.append(text) or True,
            ),
        ):
            tgglue.media_pending(r, "/x/v.ogg", "voice")
        self.assertEqual(len(said), 1)
        self.assertIn("/voice", said[0])

    def test_a_note_an_installed_engine_could_not_read_says_so(self):
        from yvsai.core import voice
        from yvsai.core.voice import client

        def broke(*a, **k):
            raise client.VoiceError("the speech server did not start")

        r = self._repl()
        said = []
        voice._told.clear()
        self.addCleanup(voice._told.clear)
        with (
            mock.patch(
                "yvsai.core.voice.install.installed", lambda e, lang="en": True
            ),
            mock.patch("yvsai.core.voice.client.transcribe", broke),
            mock.patch.object(
                tgglue,
                "say",
                lambda app, text, kind="message": said.append(text) or True,
            ),
        ):
            extra = tgglue.media_pending(r, "/x/v.ogg", "voice")
        self.assertEqual(extra, "")
        self.assertEqual(len(said), 1)
        self.assertNotIn("installed", said[0])
        self.assertIn("could not", said[0])

    def test_video_frame_returns_none_without_ffmpeg(self):
        import shutil

        orig = shutil.which
        shutil.which = lambda name: None
        try:
            self.assertIsNone(tgglue.video_frame("/x/clip.mp4"))
        finally:
            shutil.which = orig


if __name__ == "__main__":
    unittest.main()
