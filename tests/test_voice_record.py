"""Recording from the microphone, for push-to-talk."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path

from yvsai.core.voice import record as R

# Writes 0.1 s of silence every 0.1 s, as a recorder at 16 kHz mono s16 would,
# until it is stopped.
_FAKE = (
    "import sys, time\n"
    "while True:\n"
    "    sys.stdout.buffer.write(b'\\x01\\x00' * 1600)\n"
    "    sys.stdout.buffer.flush()\n"
    "    time.sleep(0.1)\n"
)


def _fake(test):
    test.addCleanup(setattr, R, "recorder_argv", R.recorder_argv)
    R.recorder_argv = lambda mic="": [sys.executable, "-c", _FAKE]


class TheRecorder(unittest.TestCase):
    def test_chunks_arrive_as_they_are_recorded(self):
        _fake(self)
        got: list = []
        r = R.Recorder(on_chunk=got.append)
        r.start()
        time.sleep(0.5)
        pcm = r.stop()
        self.assertGreater(len(got), 1)
        self.assertEqual(b"".join(got), pcm)
        self.assertEqual(len(pcm) % 2, 0)
        self.assertGreater(r.seconds, 0.2)

    def test_it_stops_itself_at_the_cap(self):
        _fake(self)
        r = R.Recorder(cap=0.3)
        r.start()
        time.sleep(1.0)
        self.assertTrue(r.capped)
        pcm = r.stop()
        self.assertLessEqual(len(pcm), int(0.3 * R.BYTES_PER_SECOND))

    def test_a_cancel_keeps_nothing(self):
        _fake(self)
        r = R.Recorder()
        r.start()
        time.sleep(0.2)
        r.cancel()
        self.assertEqual(r.stop(), b"")

    def test_two_minutes_is_the_default_cap(self):
        self.assertEqual(R.Recorder().cap, 120)

    def test_a_recorder_that_will_not_start_is_said(self):
        self.addCleanup(setattr, R, "recorder_argv", R.recorder_argv)
        R.recorder_argv = lambda mic="": ["/nonexistent/pw-record"]
        with self.assertRaises(R.RecordError):
            R.Recorder().start()


class TheWav(unittest.TestCase):
    def test_is_16k_mono_s16(self):
        d = tempfile.mkdtemp()
        p = Path(d) / "x.wav"
        R.write_wav(b"\0\0" * 16000, p)
        with wave.open(str(p)) as w:
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getnframes(), 16000)


class WhichRecorder(unittest.TestCase):
    def test_pipewire_first_with_the_microphone_named(self):
        argv = R.recorder_argv(
            "alsa_input.usb", which=lambda n: f"/usr/bin/{n}"
        )
        self.assertEqual(Path(argv[0]).name, "pw-record")
        self.assertIn("16000", argv)
        self.assertEqual(argv[argv.index("--target") + 1], "alsa_input.usb")
        self.assertEqual(argv[-1], "-")

    def test_the_systems_default_names_none(self):
        argv = R.recorder_argv("", which=lambda n: f"/usr/bin/{n}")
        self.assertNotIn("--target", argv)

    def test_arecord_where_there_is_no_pipewire(self):
        argv = R.recorder_argv(
            "", which=lambda n: "/usr/bin/arecord" if n == "arecord" else None
        )
        self.assertEqual(Path(argv[0]).name, "arecord")
        self.assertIn("S16_LE", argv)

    def test_none_where_there_is_neither(self):
        self.assertIsNone(R.recorder_argv("", which=lambda n: None))


class WhyNot(unittest.TestCase):
    def _env(self, **kv):
        for k, v in kv.items():
            old = os.environ.get(k)
            self.addCleanup(
                lambda k=k, old=old: (
                    os.environ.__setitem__(k, old)
                    if old is not None
                    else os.environ.pop(k, None)
                )
            )
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_over_ssh_the_microphone_is_the_other_machines(self):
        self._env(SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22")
        said = R.why_not(which=lambda n: f"/usr/bin/{n}")
        self.assertIn("ssh", said)

    def test_no_recorder_is_said_with_what_to_install(self):
        self._env(SSH_CONNECTION=None, SSH_TTY=None)
        said = R.why_not(which=lambda n: None, container=False)
        self.assertIn("pw-record", said)

    def test_in_a_container_it_is_said(self):
        self._env(SSH_CONNECTION=None, SSH_TTY=None)
        said = R.why_not(which=lambda n: f"/usr/bin/{n}", container=True)
        self.assertIn("container", said)

    def test_where_it_can_record_nothing_is_said(self):
        self._env(SSH_CONNECTION=None, SSH_TTY=None)
        self.assertIsNone(
            R.why_not(which=lambda n: f"/usr/bin/{n}", container=False)
        )


class TheMicrophones(unittest.TestCase):
    def test_read_off_pipewire_sources_alone(self):
        dump = [
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {
                        "media.class": "Audio/Source",
                        "node.name": "alsa_input.pci",
                        "node.description": "Built-in Audio",
                    }
                },
            },
            {
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {
                        "media.class": "Audio/Sink",
                        "node.name": "alsa_output.pci",
                        "node.description": "Speakers",
                    }
                },
            },
        ]
        got = R.devices(dump=lambda: json.dumps(dump))
        self.assertEqual(got, [("alsa_input.pci", "Built-in Audio")])

    def test_nothing_where_pipewire_does_not_answer(self):
        self.assertEqual(R.devices(dump=lambda: None), [])
        self.assertEqual(R.devices(dump=lambda: "not json"), [])


if __name__ == "__main__":
    unittest.main()
