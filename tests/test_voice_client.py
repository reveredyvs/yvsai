"""The voice client: how every part of yvsai reaches the speech server."""

from __future__ import annotations

import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

from yvsai import paths
from yvsai.core import fetching
from yvsai.core.voice import client as C


def _wav(path, secs=1.0, rate=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack("<h", 0) * int(secs * rate))
    return Path(path)


def _servers() -> list:
    sock = str(paths.voice_run_dir() / "voice.sock")
    out = subprocess.run(
        ["pgrep", "-f", sock], capture_output=True, text=True
    ).stdout.split()
    return [int(p) for p in out]


class Rig:
    def __init__(self, test, delay=None):
        old = os.environ.get("YVSAI_HOME")
        d = tempfile.mkdtemp(prefix="vc-", dir="/tmp")
        os.environ["YVSAI_HOME"] = d
        test.addCleanup(os.environ.__setitem__, "YVSAI_HOME", old or "")
        test.addCleanup(shutil.rmtree, d, True)
        self.dir = Path(d)
        for k, v in (
            ("YVSAI_VOICE_FAKE", "1"),
            ("YVSAI_VOICE_FAKE_DELAY", delay or ""),
        ):
            prev = os.environ.get(k)
            os.environ[k] = v
            test.addCleanup(os.environ.__setitem__, k, prev or "")
        test.addCleanup(setattr, C, "_python", C._python)
        C._python = lambda: sys.executable
        test.addCleanup(setattr, C, "GRACE", C.GRACE)
        C.GRACE = 0.3
        test.addCleanup(self.end)
        C.resume()

    def end(self):
        C.release()
        for pid in _servers():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def wav(self, name="a.wav", secs=1.0):
        return _wav(self.dir / name, secs)


class Transcribing(unittest.TestCase):
    def test_a_wav_comes_back_as_text(self):
        r = Rig(self)
        self.assertEqual(C.transcribe(r.wav(), "parakeet"), "heard 1.0s")

    def test_long_is_passed_on(self):
        r = Rig(self)
        got = C.transcribe(r.wav(), "parakeet", long=True)
        self.assertEqual(got, "heard 1.0s long")

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_any_audio_is_made_16k_mono_first(self):
        r = Rig(self)
        src = _wav(r.dir / "hi.wav", 2.0, rate=44100)
        ogg = r.dir / "note.oga"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), str(ogg)],
            check=True,
        )
        self.assertEqual(C.transcribe(ogg, "parakeet"), "heard 2.0s")
        # The made copy does not stay behind.
        left = list(paths.voice_run_dir().glob("*.wav"))
        self.assertEqual(left, [])

    def test_a_file_that_is_not_there_is_said(self):
        Rig(self)
        with self.assertRaises(C.VoiceError):
            C.transcribe(Path("/nonexistent/x.wav"), "parakeet")

    def test_with_no_environment_it_names_the_install(self):
        r = Rig(self)
        C._python = lambda: str(r.dir / "voice" / "env" / "bin" / "python")
        with self.assertRaises(C.VoiceError) as e:
            C.transcribe(r.wav(), "parakeet")
        self.assertIn("/voice install", str(e.exception))


class TheRunFolder(unittest.TestCase):
    def test_a_link_in_its_place_is_refused(self):
        r = Rig(self)
        run = paths.voice_run_dir()
        run.parent.mkdir(parents=True, exist_ok=True)
        elsewhere = r.dir / "elsewhere"
        elsewhere.mkdir()
        run.symlink_to(elsewhere)
        with self.assertRaises(C.VoiceError):
            C.transcribe(r.wav(), "parakeet")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_it_is_the_owners_alone(self):
        r = Rig(self)
        C.transcribe(r.wav(), "parakeet")
        self.assertEqual(paths.voice_run_dir().stat().st_mode & 0o077, 0)


class OneServer(unittest.TestCase):
    def test_many_at_once_start_one(self):
        r = Rig(self)
        got: list = []
        # Written once: five threads writing one file read it half made.
        wav = r.wav()
        ts = [
            threading.Thread(
                target=lambda: got.append(C.transcribe(wav, "parakeet"))
            )
            for _ in range(5)
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(got, ["heard 1.0s"] * 5)
        self.assertEqual(len(_servers()), 1)

    def test_a_server_that_died_is_started_again(self):
        r = Rig(self)
        C.transcribe(r.wav(), "parakeet")
        C.lease()
        for pid in _servers():
            os.kill(pid, signal.SIGKILL)
        time.sleep(0.2)
        self.assertEqual(C.transcribe(r.wav(), "parakeet"), "heard 1.0s")
        self.assertEqual(len(_servers()), 1)


class TheLease(unittest.TestCase):
    def test_held_it_keeps_the_server(self):
        r = Rig(self)
        C.lease()
        C.transcribe(r.wav(), "parakeet")
        time.sleep(1.0)
        self.assertEqual(len(_servers()), 1)

    def test_let_go_the_server_goes(self):
        r = Rig(self)
        C.lease()
        C.transcribe(r.wav(), "parakeet")
        C.release()
        deadline = time.monotonic() + 5
        while _servers() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(_servers(), [])

    def test_a_lease_on_a_dead_server_is_taken_again(self):
        r = Rig(self)
        C.lease()
        for pid in _servers():
            os.kill(pid, signal.SIGKILL)
        time.sleep(0.2)
        C.transcribe(r.wav(), "parakeet")
        time.sleep(1.0)
        # The renewed lease keeps the new one past its grace.
        self.assertEqual(len(_servers()), 1)


class Streaming(unittest.TestCase):
    def test_words_arrive_as_it_is_fed(self):
        Rig(self)
        s = C.Stream("moonshine", "en")
        self.assertEqual(s.feed(b"\0" * 3200), "w1")
        self.assertEqual(s.feed(b"\0" * 3200), "w1 w2")
        self.assertEqual(s.close(), "w1 w2")


class Esc(unittest.TestCase):
    def test_a_stop_ends_a_transcription_in_flight(self):
        r = Rig(self, delay="5")
        wav = r.wav()
        C.ensure()
        threading.Timer(0.3, C.abort).start()
        t = time.monotonic()
        with self.assertRaises(fetching.Stopped):
            C.transcribe(wav, "parakeet")
        self.assertLess(time.monotonic() - t, 3)


if __name__ == "__main__":
    unittest.main()
