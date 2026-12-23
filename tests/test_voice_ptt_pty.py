"""Holding space to talk, on the real binary under a pty."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

from tests.pty_screen import Driver

_RECORDER = """#!{py}
import sys, time
while True:
    sys.stdout.buffer.write(b"\\x01\\x00" * 1600)
    sys.stdout.buffer.flush()
    time.sleep(0.1)
"""


def _installed(home: Path) -> None:
    voice = home / "voice"
    env = voice / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "python").symlink_to(sys.executable)
    (env / ".yvsai-voice.json").write_text(
        json.dumps({"packages": ["moonshine-voice==0.1.6"]})
    )
    models = voice / "models" / "moonshine"
    models.mkdir(parents=True)
    (models / ".ready-en").write_text("")


class HoldingSpace(unittest.TestCase):
    def test_the_mic_then_the_words(self):
        d = Driver(
            cols=80,
            rows=24,
            env={
                "YVSAI_VOICE_FAKE": "1",
                "SSH_CONNECTION": None,
                "SSH_TTY": None,
            },
        )
        home = Path(d.home)
        Path(home, "settings.json").write_text(
            json.dumps(
                {
                    "voice": True,
                    "voice_engine": "moonshine",
                    "voice_language": "en",
                }
            )
        )
        _installed(home)
        rec = d._bin / "pw-record"
        rec.write_text(_RECORDER.format(py=sys.executable))
        rec.chmod(0o755)
        with d:
            os.write(d.fd, b"say")
            d._pump(0.4)
            os.write(d.fd, b" ")
            d._pump(0.5)
            end = time.monotonic() + 1.6
            while time.monotonic() < end:
                os.write(d.fd, b" ")
                d._pump(0.033)
            held = d.snap()
            d._pump_until(b"w1", 15.0)
            d._pump(0.5)
            after = d.snap()
        row = next(r for r in held if "🎤" in r or "say" in r)
        self.assertIn("🎤", row, "\n".join(held))
        self.assertRegex(row, r"[1-9]s")
        line = next(r for r in after if "say" in r)
        self.assertIn("say w1", line, "\n".join(after))
        self.assertNotIn("🎤", "".join(after))


if __name__ == "__main__":
    unittest.main()
