"""Reading media from a path into the model's own view."""

from __future__ import annotations

import base64
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from yvsai.backend.providers import Provider, chat_settings
from yvsai.core.client import (
    Message,
    audio_part,
    image_part,
    strip_images,
    strip_media,
    video_part,
)
from yvsai.tools.view_media import ViewMedia, media_kind


def prov(**info):
    p = Provider(name="p", base_url="http://x/v1", model="m")
    p.info = dict(info)
    return p


class WhatKindOfFile(unittest.TestCase):
    def test_images_audio_video_are_told_apart(self):
        self.assertEqual(media_kind(Path("a.png")), "image")
        self.assertEqual(media_kind(Path("a.JPG")), "image")
        self.assertEqual(media_kind(Path("a.mp3")), "audio")
        self.assertEqual(media_kind(Path("a.m4a")), "audio")
        self.assertEqual(media_kind(Path("a.mp4")), "video")
        self.assertEqual(media_kind(Path("a.mkv")), "video")

    def test_a_text_or_unknown_file_is_no_kind(self):
        self.assertEqual(media_kind(Path("a.txt")), "")
        self.assertEqual(media_kind(Path("a.py")), "")


class TheContentParts(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def _file(self, name, data=b"\x00\x01\x02"):
        p = self.d / name
        p.write_bytes(data)
        return p

    def test_image_part_is_a_data_url(self):
        part = image_part(self._file("x.png"))
        self.assertEqual(part["type"], "image_url")
        self.assertTrue(part["image_url"]["url"].startswith("data:image/png"))

    def test_audio_part_names_its_format_not_its_mime(self):
        part = audio_part(self._file("x.m4a"))
        self.assertEqual(part["type"], "input_audio")
        self.assertEqual(part["input_audio"]["format"], "mp4")  # m4a -> mp4
        raw = base64.b64decode(part["input_audio"]["data"])
        self.assertEqual(raw, b"\x00\x01\x02")

    def test_video_part_is_a_data_url(self):
        part = video_part(self._file("x.mp4"))
        self.assertEqual(part["type"], "video_url")
        self.assertTrue(part["video_url"]["url"].startswith("data:video/mp4"))


class StrippingWhatAModelCannotTake(unittest.TestCase):
    def _msg(self, *types):
        parts = [{"type": t} for t in types]
        parts.insert(0, {"type": "text", "text": "look"})
        return Message("user", parts)

    def test_strip_images_still_drops_only_pictures(self):
        out, n = strip_images([self._msg("image_url", "input_audio")])
        self.assertEqual(n, 1)
        kinds = [p.get("type") for p in out[0].content]
        self.assertIn("input_audio", kinds)  # audio untouched
        self.assertNotIn("image_url", kinds)

    def test_strip_media_drops_the_named_types_and_marks_them(self):
        msg = self._msg("image_url", "input_audio", "video_url")
        out, n = strip_media([msg], {"input_audio", "video_url"})
        self.assertEqual(n, 2)
        kinds = [p.get("type") for p in out[0].content]
        self.assertIn("image_url", kinds)  # not in the drop set
        self.assertNotIn("input_audio", kinds)
        self.assertNotIn("video_url", kinds)
        text = " ".join(
            p.get("text", "") for p in out[0].content if p["type"] == "text"
        )
        self.assertIn("audio omitted", text)
        self.assertIn("video omitted", text)

    def test_an_empty_drop_set_changes_nothing(self):
        msgs = [self._msg("image_url")]
        out, n = strip_media(msgs, set())
        self.assertEqual(n, 0)
        self.assertIs(out, msgs)


class WhichModalitiesAModelAffirms(unittest.TestCase):
    def test_hears_and_watches_are_three_valued_like_sees(self):
        yes = prov(m={"audio": True, "video": True})
        self.assertIs(yes.hears(), True)
        self.assertIs(yes.watches(), True)
        no = prov(m={"audio": False, "video": False})
        self.assertIs(no.hears(), False)
        self.assertIs(no.watches(), False)
        unknown = prov(m={})
        self.assertIsNone(unknown.hears())
        self.assertIsNone(unknown.watches())

    def test_declare_sets_and_clears_them(self):
        p = prov()
        p.declare_audio("m", True)
        self.assertIs(p.hears("m"), True)
        p.declare_video("m", True)
        self.assertIs(p.watches("m"), True)
        p.declare_audio("m", None)  # back to not-stated
        self.assertIsNone(p.hears("m"))


class ChatSettingsStripsUnlessAffirmed(unittest.TestCase):
    def test_audio_and_video_are_dropped_unless_the_model_says_yes(self):
        # Nothing stated: strip both (rare modalities, "not stated" ==
        # no).
        out = chat_settings({}, prov(m={}))
        self.assertTrue(out.get("_no_audio"))
        self.assertTrue(out.get("_no_video"))

    def test_an_affirmed_model_keeps_them(self):
        out = chat_settings({}, prov(m={"audio": True, "video": True}))
        self.assertFalse(out.get("_no_audio"))
        self.assertFalse(out.get("_no_video"))

    def test_images_ride_optimistically_on_not_stated(self):
        # Vision is the other rule: only a stated False strips it.
        self.assertFalse(chat_settings({}, prov(m={})).get("_no_images"))
        self.assertTrue(
            chat_settings({}, prov(m={"vision": False})).get("_no_images")
        )


class TheToolFindsTheFileAndNamesItsKind(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.tool = ViewMedia()
        self.staged: list[tuple[str, str]] = []
        ViewMedia.media_hook = lambda path, kind: (
            self.staged.append((path, kind)) or f"read {kind}"
        )
        self.addCleanup(setattr, ViewMedia, "media_hook", None)

    def _file(self, name):
        p = self.d / name
        p.write_bytes(b"\x00\x01")
        return p

    def test_a_missing_path_is_refused_before_the_hook(self):
        out = self.tool.run(path=str(self.d / "nope.png"))
        self.assertIn("no such file", out)
        self.assertEqual(self.staged, [])

    def test_a_non_media_file_is_pointed_at_read_file(self):
        out = self.tool.run(path=str(self._file("notes.txt")))
        self.assertIn("read_file", out)
        self.assertEqual(self.staged, [])

    def test_a_real_image_reaches_the_hook_with_its_kind(self):
        p = self._file("shot.png")
        out = self.tool.run(path=str(p))
        self.assertEqual(out, "read image")
        self.assertEqual(self.staged, [(str(p), "image")])

    def test_a_video_reaches_the_hook_as_video(self):
        p = self._file("clip.mp4")
        self.tool.run(path=str(p))
        self.assertEqual(self.staged[-1], (str(p), "video"))

    def test_without_a_hook_it_says_so_rather_than_lying(self):
        ViewMedia.media_hook = None
        out = self.tool.run(path=str(self._file("shot.png")))
        self.assertIn("no way to put media", out)


class TheSandboxIsNamedWhenItCouldBeWhy(unittest.TestCase):
    """A picture the model just tried to create outside the sandbox's writable
    roots never lands: the write is denied, and quietly. view_media then said
    only "no such file", naming nothing."""

    def setUp(self):
        from yvsai.core import sandbox

        sandbox.configure("workspace")
        self.addCleanup(sandbox.configure, "off")
        self.tool = ViewMedia()
        ViewMedia.media_hook = lambda p, k: "read"
        self.addCleanup(setattr, ViewMedia, "media_hook", None)

    def test_a_missing_file_outside_the_roots_names_the_fence(self):
        out = self.tool.run(path="/tmp/nope-xyz-fence/shot.png")
        self.assertIn("no such file", out.lower())
        self.assertIn("sandbox", out.lower())
        self.assertIn("TMPDIR", out)

    def test_with_the_fence_off_a_missing_file_is_just_missing(self):
        from yvsai.core import sandbox

        sandbox.configure("off")
        out = self.tool.run(path="/tmp/nope-xyz-fence/shot.png")
        self.assertIn("no such file", out.lower())
        self.assertNotIn("sandbox", out.lower())

    def test_under_readonly_it_names_only_the_scratch(self):
        """Under `readonly` the working directory is not writable, so "$TMPDIR
        or the working directory" is advice that half cannot work."""
        from yvsai.core import sandbox

        sandbox.configure("readonly")
        out = self.tool.run(path="/tmp/nope-xyz-fence/shot.png")
        self.assertIn("no such file", out.lower())
        self.assertIn("sandbox", out.lower())
        self.assertIn("TMPDIR", out)
        self.assertNotIn("working directory", out.lower())

    def test_the_description_steers_generated_media_to_tmpdir(self):
        """Proactive, not only reactive: the tool text in every request says
        where a screenshot should be written so the fence is never hit in the
        first place."""
        self.assertIn("TMPDIR", ViewMedia.description)


if __name__ == "__main__":
    unittest.main()


class ThePolicyPerModality(unittest.TestCase):
    """_view_media's decisions, bound to a stub with just the state it reads:
    the active provider, the staging queue, the settings."""

    def setUp(self):
        from yvsai.app import Repl

        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

        class _Stub:
            image_refusal = Repl.image_refusal
            _view_media = Repl._view_media
            _video_frames = Repl._video_frames

            def __init__(self, remote):
                self.remote = remote
                self.pending_media: list = []
                self.settings: dict = {}

        self._Stub = _Stub

    def _file(self, name):
        p = self.d / name
        p.write_bytes(b"\x00\x01\x02")
        return p

    def test_an_image_on_a_vision_model_is_staged(self):
        r = self._Stub(prov(m={"vision": True}))
        out = r._view_media(str(self._file("shot.png")), "image")
        self.assertIn("in front of you", out)
        self.assertEqual(r.pending_media[0]["type"], "image_url")

    def test_an_image_on_a_blind_model_is_refused_with_the_reason(self):
        r = self._Stub(prov(m={"vision": False}))
        out = r._view_media(str(self._file("shot.png")), "image")
        self.assertEqual(r.pending_media, [])
        self.assertIn("cannot show you", out)

    def test_audio_needs_an_affirmed_model(self):
        r = self._Stub(prov(m={}))  # not stated -> no
        out = r._view_media(str(self._file("clip.mp3")), "audio")
        self.assertEqual(r.pending_media, [])
        self.assertIn("no audio input", out)

    def test_audio_on_an_ears_model_is_staged(self):
        r = self._Stub(prov(m={"audio": True}))
        out = r._view_media(str(self._file("clip.mp3")), "audio")
        self.assertEqual(r.pending_media[0]["type"], "input_audio")
        self.assertIn("hear it", out)

    def test_a_video_native_model_gets_the_clip_whole(self):
        r = self._Stub(prov(m={"video": True}))
        out = r._view_media(str(self._file("clip.mp4")), "video")
        self.assertEqual(r.pending_media[0]["type"], "video_url")
        self.assertIn("whole", out)

    def test_a_model_with_neither_video_nor_vision_is_refused(self):
        r = self._Stub(prov(m={"vision": False}))  # and no video
        out = r._view_media(str(self._file("clip.mp4")), "video")
        self.assertEqual(r.pending_media, [])
        self.assertIn("neither video nor images", out)

    def test_a_vision_model_samples_frames_from_a_non_native_video(self):
        # Force the ffmpeg step to a known result so the test does not
        # need ffmpeg
        r = self._Stub(prov(m={"vision": True}))  # sees, does not watch
        frames = [self._file("f1.jpg"), self._file("f2.jpg")]
        r._video_frames = lambda p, n=6: frames
        out = r._view_media(str(self._file("clip.mp4")), "video")
        self.assertEqual(len(r.pending_media), 2)
        self.assertTrue(all(p["type"] == "image_url" for p in r.pending_media))
        self.assertIn("frames sampled", out)

    def test_no_ffmpeg_says_how_to_do_it_by_hand(self):
        r = self._Stub(prov(m={"vision": True}))
        r._video_frames = lambda p, n=6: []  # ffmpeg absent
        out = r._view_media(str(self._file("clip.mp4")), "video")
        self.assertEqual(r.pending_media, [])
        self.assertIn("ffmpeg", out)
