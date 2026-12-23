"""Recording from the microphone, for push-to-talk."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import wave
from pathlib import Path

RATE = 16000
BYTES_PER_SECOND = RATE * 2
CHUNK = BYTES_PER_SECOND // 10
CAP = 120


class RecordError(Exception):
    """Said as it is: why nothing can be recorded."""


def recorder_argv(mic: str = "", which=shutil.which) -> list | None:
    """The command that records raw 16 kHz mono s16 to stdout, from `mic` (a
    PipeWire node name, or an ALSA device under arecord), or the system's
    default where it is empty."""
    pw = which("pw-record")
    if pw:
        argv = [pw, "--raw", "--rate", str(RATE), "--channels", "1"]
        argv += ["--format", "s16"]
        if mic:
            argv += ["--target", mic]
        return argv + ["-"]
    ar = which("arecord")
    if ar:
        argv = [ar, "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE)]
        argv += ["-c", "1"]
        if mic:
            argv += ["-D", mic]
        return argv + ["-"]
    return None


def _in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists(
        "/run/.containerenv"
    )


def why_not(which=shutil.which, container: bool | None = None) -> str | None:
    """Why push-to-talk cannot record here, in a sentence, or None."""
    if not sys.platform.startswith("linux"):
        return "voice input records on Linux only"
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return (
            "this terminal is reached over ssh, so the microphone is the "
            "other machine's and cannot be recorded from here"
        )
    if container if container is not None else _in_container():
        return (
            "yvsai is running in a container, which has no microphone of "
            "its own"
        )
    if recorder_argv("", which) is None:
        return (
            "no recorder is installed: voice input needs pw-record "
            "(PipeWire) or arecord (ALSA)"
        )
    return None


def _pw_dump() -> str | None:
    pw = shutil.which("pw-dump")
    if not pw:
        return None
    try:
        return subprocess.run(
            [pw],
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def devices(dump=_pw_dump) -> list[tuple[str, str]]:
    """The microphones PipeWire knows, as (name, description): the name is what
    `--target` takes, the description what /voice shows."""
    raw = dump()
    if not raw:
        return []
    try:
        objs = json.loads(raw)
    except ValueError:
        return []
    out = []
    for o in objs if isinstance(objs, list) else []:
        props = ((o or {}).get("info") or {}).get("props") or {}
        if props.get("media.class") != "Audio/Source":
            continue
        name = str(props.get("node.name") or "")
        if name:
            desc = str(props.get("node.description") or name)
            out.append((name, desc))
    return out


def write_wav(pcm: bytes, path) -> Path:
    p = Path(path)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return p


class Recorder:
    """One recording: `start()`, then `stop()` for the audio, or `cancel()` to
    keep none of it."""

    def __init__(self, on_chunk=None, cap: float = CAP, mic: str = ""):
        self.on_chunk = on_chunk
        self.cap = cap
        self.mic = mic
        self.capped = False
        self._buf = bytearray()
        self._proc = None
        self._thread = None
        self._cancelled = False
        self._lock = threading.Lock()

    @property
    def seconds(self) -> float:
        with self._lock:
            return len(self._buf) / BYTES_PER_SECOND

    def start(self) -> None:
        argv = recorder_argv(self.mic)
        if argv is None:
            raise RecordError(why_not() or "no recorder is installed")
        try:
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as e:
            raise RecordError(f"the recorder would not start: {e}") from e
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        p = self._proc
        assert p is not None and p.stdout is not None
        limit = int(self.cap * BYTES_PER_SECOND)
        limit -= limit % 2
        while True:
            try:
                chunk = os.read(p.stdout.fileno(), CHUNK)
            except OSError:
                return
            if not chunk:
                return
            with self._lock:
                room = limit - len(self._buf)
                if room <= 0:
                    self.capped = True
                    chunk = b""
                else:
                    chunk = chunk[:room]
                    self._buf += chunk
                    if len(self._buf) >= limit:
                        self.capped = True
            if chunk and self.on_chunk is not None:
                try:
                    self.on_chunk(chunk)
                except Exception:  # noqa: BLE001
                    pass
            if self.capped:
                self._end()
                return

    def _end(self) -> None:
        p = self._proc
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(1)
            except subprocess.TimeoutExpired:
                p.kill()

    def stop(self) -> bytes:
        """End the recording and hand back what it holds (nothing after a
        cancel), a whole number of samples."""
        self._end()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2)
        with self._lock:
            if self._cancelled:
                return b""
            data = bytes(self._buf)
        return data[: len(data) - len(data) % 2]

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            self._buf.clear()
        self._end()
