"""Holding space to talk, in the composer."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from prompt_toolkit.application.current import set_app

from tests.test_shell_mode import _Composer, press
from yvsai.ui import voicebar
from yvsai.ui.voicebar import VoiceBar


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeRecorder:
    def __init__(self, on_chunk):
        self.on_chunk = on_chunk
        self.pcm = bytearray()
        self.started = False
        self.cancelled = False
        self.capped = False

    @property
    def seconds(self):
        return len(self.pcm) / 32000

    def start(self):
        self.started = True

    def feed(self, secs):
        chunk = b"\0\0" * int(secs * 16000)
        self.pcm += chunk
        if self.on_chunk:
            self.on_chunk(chunk)

    def stop(self):
        return b"" if self.cancelled else bytes(self.pcm)

    def cancel(self):
        self.cancelled = True


class FakeStream:
    def __init__(self):
        self.fed = 0
        self.closed = False

    def feed(self, pcm):
        self.fed += 1
        return " ".join(f"w{i + 1}" for i in range(self.fed))

    def close(self):
        self.closed = True
        return " ".join(f"w{i + 1}" for i in range(self.fed))


class FakeBackend:
    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.on = True
        self.mode = "edit"
        self.heard = "hello world"
        self.fail = False
        self.streams = False
        self.clicks: list = []
        self.recorders: list = []
        self.asked: list = []

    def ready(self):
        return self.on

    def recorder(self, on_chunk):
        r = FakeRecorder(on_chunk)
        self.recorders.append(r)
        return r

    def stream(self):
        return FakeStream() if self.streams else None

    def wav_path(self):
        return self.tmp / "ptt.wav"

    def transcribe(self, path):
        self.asked.append(Path(path))
        if self.fail:
            raise RuntimeError("the server went away")
        return self.heard

    def send(self):
        return self.mode == "send"

    def click(self, kind):
        self.clicks.append(kind)


class _Voice(_Composer):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.be = FakeBackend(tmp.name)
        self.clock = Clock()
        self.sc.voice = VoiceBar(
            self.sc,
            self.be,
            now=self.clock,
            run=lambda fn: fn(),
            post=lambda fn: fn(),
            later=lambda delay, fn: None,
        )

    def space(self, n=1, gap=0.033):
        for _ in range(n):
            press(self.sc, " ")
            self.clock.t += gap

    def hold(self):
        """A press, the keyboard's repeat delay, then repeats."""
        press(self.sc, " ")
        self.clock.t += 0.5
        self.space(4)

    def tick(self):
        """The timer's call, on a running loop as the screen's is."""

        async def go():
            with set_app(self.sc.app):
                self.sc.voice.tick()
                await asyncio.sleep(0)

        asyncio.run(go())

    def let_go(self):
        self.clock.t += 0.4
        self.tick()

    @property
    def rec(self):
        return self.be.recorders[-1]


class AHoldRecords(_Voice):
    def test_the_mic_and_the_seconds_stand_in_the_composer(self):
        self.hold()
        self.rec.feed(3.2)
        p = self.prompt()
        self.assertIn(voicebar.MIC, p)
        self.assertIn("3s", p)

    def test_the_spaces_the_hold_typed_are_taken_back(self):
        press(self.sc, "abc")
        self.clock.t += 0.3
        self.hold()
        self.assertTrue(self.sc.voice.recording)
        self.assertEqual(self.text, "abc")

    def test_mid_sentence_too(self):
        press(self.sc, "write it to", "left", "left", "left")
        self.clock.t += 0.3
        self.hold()
        self.assertTrue(self.sc.voice.recording)
        self.assertEqual(self.text, "write it to")

    def test_spaces_between_words_stay_spaces(self):
        for w in ("one", "two", "three"):
            press(self.sc, w)
            self.clock.t += 0.2
            self.space(1, gap=0.3)
        self.assertEqual(self.text, "one two three ")
        self.assertEqual(self.be.recorders, [])

    def test_with_voice_off_a_held_space_is_spaces(self):
        self.be.on = False
        self.hold()
        self.assertEqual(self.text, " " * 5)
        self.assertEqual(self.be.recorders, [])

    def test_a_click_at_the_start_and_the_stop(self):
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(self.be.clicks, ["start", "stop"])


class LettingGo(_Voice):
    def test_the_words_land_where_the_cursor_is(self):
        press(self.sc, "say: ")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertFalse(self.sc.voice.recording)
        self.assertEqual(self.text, "say: hello world")
        self.assertEqual(self.sent, [])

    def test_a_space_is_put_between_words(self):
        press(self.sc, "say")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(self.text, "say hello world")

    def test_into_the_middle_of_a_line(self):
        press(self.sc, "a b", "left", "left")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(self.text, "a hello world b")

    def test_send_mode_sends_it(self):
        self.be.mode = "send"
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(self.sent, ["hello world"])

    def test_the_audio_goes_once_it_is_heard(self):
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(len(self.be.asked), 1)
        self.assertFalse(self.be.asked[0].exists())

    def test_two_minutes_end_it_as_a_release_would(self):
        self.hold()
        self.rec.feed(1.0)
        self.rec.capped = True
        self.tick()
        self.assertEqual(self.text, "hello world")

    def test_spaces_type_again_after(self):
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.clock.t += 1.0
        self.space(1)
        self.assertEqual(self.text, "hello world ")

    def test_nothing_heard_writes_nothing(self):
        self.be.heard = "  "
        press(self.sc, "x")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(1.0)
        self.let_go()
        self.assertEqual(self.text, "x")


class Streaming(_Voice):
    def test_the_words_show_after_the_text_while_it_records(self):
        self.be.streams = True
        press(self.sc, "say")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(0.4)
        self.rec.feed(0.4)
        row = self.composer_row()
        self.assertIn("w1 w2", row)
        self.assertLess(row.index(voicebar.MIC), row.index("say"))
        self.assertLess(row.index("say"), row.index("w1"))
        # Drawn, never typed.
        self.assertEqual(self.text, "say")

    def test_the_streams_last_words_are_the_answer(self):
        self.be.streams = True
        self.hold()
        self.rec.feed(0.4)
        self.let_go()
        self.assertEqual(self.text, "w1")
        self.assertEqual(self.be.asked, [])


class WhatWasSpoken(_Voice):
    """The bar remembers what it wrote; the line sent is asked whether it holds
    any of it."""

    def heard(self):
        self.hold()
        self.rec.feed(1.0)
        self.let_go()

    def test_a_line_holding_what_was_heard_was_spoken(self):
        press(self.sc, "please")
        self.clock.t += 0.3
        self.heard()
        self.assertTrue(self.sc.voice.spoken(self.text))

    def test_asked_once(self):
        self.heard()
        line = self.text
        self.assertTrue(self.sc.voice.spoken(line))
        self.assertFalse(self.sc.voice.spoken(line))

    def test_a_typed_line_was_not(self):
        self.heard()
        self.assertFalse(self.sc.voice.spoken("something else entirely"))

    def test_words_typed_over_still_count(self):
        """A misheard word fixed by hand is still a spoken message."""
        self.be.heard = "send the report to anna"
        self.heard()
        self.assertTrue(self.sc.voice.spoken("send the report to Hannah"))

    def test_esc_heard_nothing(self):
        self.hold()
        self.rec.feed(1.0)
        press(self.sc, "escape")
        self.assertFalse(self.sc.voice.spoken(self.text or "say"))


class Esc(_Voice):
    def test_throws_the_recording_away(self):
        press(self.sc, "abc")
        self.clock.t += 0.3
        self.hold()
        self.rec.feed(1.0)
        press(self.sc, "escape")
        self.assertTrue(self.rec.cancelled)
        self.assertFalse(self.sc.voice.recording)
        self.assertEqual(self.text, "abc")
        self.assertEqual(self.prompt(), f" {self.sc.theme.prompt} ")

    def test_stops_no_turn(self):
        self.sc.busy = True
        self.hold()
        press(self.sc, "escape")
        self.assertEqual(self.stopped, [])
        self.assertFalse(self.sc.voice.recording)

    def test_a_release_after_it_writes_nothing(self):
        self.hold()
        self.rec.feed(1.0)
        press(self.sc, "escape")
        self.let_go()
        self.assertEqual(self.text, "")
        self.assertEqual(self.be.asked, [])

    def test_with_no_recording_it_is_the_ordinary_ladder(self):
        self.sc.busy = True
        press(self.sc, "escape")
        self.assertEqual(self.stopped, [1])


class AFailure(_Voice):
    def setUp(self):
        super().setUp()
        self.be.fail = True
        self.hold()
        self.rec.feed(1.0)
        self.let_go()

    def test_is_said_in_the_composer(self):
        self.assertIn(voicebar.FAILED, self.prompt())
        self.assertIn("↑ Enter to retry", voicebar.FAILED)

    def test_keeps_the_audio(self):
        self.assertTrue(self.be.wav_path().exists())

    def test_enter_tries_again(self):
        self.be.fail = False
        press(self.sc, "enter")
        self.assertEqual(self.text, "hello world")
        self.assertEqual(self.sent, [])
        self.assertFalse(self.be.wav_path().exists())
        self.assertNotIn(voicebar.FAILED, self.prompt())

    def test_up_tries_again(self):
        self.be.fail = False
        press(self.sc, "up")
        self.assertEqual(self.text, "hello world")

    def test_the_next_recording_drops_it(self):
        self.be.fail = False
        self.clock.t += 1.0
        self.hold()
        self.assertNotIn(voicebar.FAILED, self.prompt())
        self.assertFalse(self.be.wav_path().exists())

    def test_typing_hides_it_and_enter_then_sends_the_text(self):
        press(self.sc, "hi", "enter")
        self.assertEqual(self.sent, ["hi"])


class Cards(_Voice):
    def test_a_space_under_an_approval_is_not_taken(self):
        self.sc._appr = {"label": "x", "cmd": "ls"}
        self.hold()
        self.assertEqual(self.be.recorders, [])


class TheLiveBackend(unittest.TestCase):
    """What the terminal hands the bar: the settings as they stand, the
    install, and whether this machine can record at all."""

    def be(self, **settings):
        table = {"voice": True, **settings}
        b = voicebar.LiveBackend(
            lambda name, default: table.get(name, default)
        )
        b._why_not = lambda: None
        b._installed = lambda engine, lang: True
        return b

    def test_ready_when_on_installed_and_recordable(self):
        self.assertTrue(self.be().ready())

    def test_off_is_not_ready(self):
        self.assertFalse(self.be(voice=False).ready())

    def test_not_installed_is_not_ready(self):
        b = self.be()
        b._installed = lambda engine, lang: False
        self.assertFalse(b.ready())

    def test_nowhere_to_record_is_not_ready(self):
        b = self.be()
        b._why_not = lambda: "over ssh"
        self.assertFalse(b.ready())

    def test_a_hold_after_esc_can_be_heard(self):
        """Esc stops every request to the speech server until the next typed
        line."""
        from yvsai.core.voice import client

        client.abort()
        self.addCleanup(client.resume)
        with mock.patch("yvsai.core.voice.record.Recorder"):
            self.be().recorder(lambda chunk: None)
        self.assertFalse(client._stopping.is_set())

    def test_release_sends_only_in_send_mode(self):
        self.assertFalse(self.be().send())
        self.assertTrue(self.be(voice_send="send").send())

    def test_parakeet_does_not_stream(self):
        self.assertIsNone(self.be(voice_engine="parakeet").stream())

    def test_moonshine_streams_in_its_language(self):
        made = []
        b = self.be(voice_engine="moonshine", voice_language="ja")
        b._stream = lambda engine, lang: made.append((engine, lang)) or 1
        self.assertEqual(b.stream(), 1)
        self.assertEqual(made, [("moonshine", "ja")])

    def test_the_microphone_chosen_is_the_one_recorded(self):
        b = self.be(voice_mic="alsa_input.usb")
        self.assertEqual(b.recorder(None).mic, "alsa_input.usb")


if __name__ == "__main__":
    unittest.main()
