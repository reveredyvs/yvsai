"""How yvsai reaches the speech server."""

from __future__ import annotations

import base64
import fcntl
import json
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import wave
from importlib import resources
from pathlib import Path

from yvsai import paths
from yvsai.core import fetching
from yvsai.core.voice import engines

GRACE = 2.0
START_WAIT = 60.0


class VoiceError(Exception):
    """Said as it is: what failed, and where there is one, what to type."""


def _python() -> str:
    from yvsai.core.voice import install

    return str(install.env_python())


def _server_script() -> str:
    return str(resources.files("yvsai.data").joinpath("voice/server.py"))


def _run_dir() -> Path:
    """Made 0700, and refused where something else stands in its place: under a
    deep home it is a name in /tmp, which another user of the machine could
    make first, or make a link to their own folder."""
    d = paths.voice_run_dir()
    d.parent.mkdir(parents=True, exist_ok=True)
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(d)
    if (
        not stat.S_ISDIR(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
    ):
        raise VoiceError(
            f"{d} is not a folder of this user's alone, so the speech "
            "server is not started there"
        )
    return d


def _sock_path() -> Path:
    return _run_dir() / "voice.sock"


def _key_path() -> Path:
    return _run_dir() / "voice.key"


_stopping = threading.Event()
_live: set = set()
_live_lock = threading.Lock()


def abort() -> None:
    """Esc: end every request in flight, from another thread."""
    _stopping.set()
    with _live_lock:
        socks = list(_live)
    for s in socks:
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    proc = _ffmpeg.get("proc")
    if proc is not None and proc.poll() is None:
        proc.kill()


def resume() -> None:
    _stopping.clear()


class _Conn:
    """One connection, past its hello."""

    def __init__(self, timeout: float | None = None):
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(5)
        try:
            s.connect(str(_sock_path()))
            key = _key_path().read_text().strip()
        except OSError as e:
            s.close()
            raise ConnectionError(str(e)) from e
        self.sock = s
        self.f = s.makefile("rwb")
        got = self._say({"op": "hello", "key": key})
        if not got.get("ok"):
            self.close()
            raise ConnectionError("the speech server refused this client")
        s.settimeout(timeout)

    def _say(self, obj: dict) -> dict:
        self.f.write((json.dumps(obj) + "\n").encode())
        self.f.flush()
        line = self.f.readline()
        if not line:
            raise ConnectionError("the speech server stopped")
        return json.loads(line)

    def ask(self, obj: dict) -> dict:
        with _live_lock:
            _live.add(self.sock)
        try:
            got = self._say(obj)
        except (OSError, ValueError) as e:
            if _stopping.is_set():
                raise fetching.Stopped("stopped") from e
            raise VoiceError(
                "the speech server stopped; it starts again at the next use"
            ) from e
        finally:
            with _live_lock:
                _live.discard(self.sock)
        if _stopping.is_set():
            raise fetching.Stopped("stopped")
        if not got.get("ok"):
            raise VoiceError(
                f"transcription failed: {got.get('error') or 'no reason given'}"
            )
        return got

    def alive(self) -> bool:
        try:
            return (
                self.sock.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) != b""
            )
        except BlockingIOError:
            return True
        except OSError:
            return False

    def close(self) -> None:
        for c in (self.f, self.sock):
            try:
                c.close()
            except OSError:
                pass


def _answers() -> bool:
    try:
        _Conn().close()
        return True
    except (ConnectionError, OSError, ValueError):
        return False


def _reap(p: subprocess.Popen) -> None:
    threading.Thread(target=p.wait, daemon=True).start()


def ensure(timeout: float = START_WAIT) -> None:
    """A server answers when this returns; one is started if none did."""
    if _answers():
        _renew()
        return
    py = _python()
    if not os.path.exists(py):
        raise VoiceError(
            "speech recognition is not installed; type /voice install"
        )
    run = _run_dir()
    with open(run / "start.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not _answers():
            _start(py, run, timeout)
    _renew()


def _start(py: str, run: Path, timeout: float) -> None:
    log = open(run / "server.log", "ab")
    try:
        p = subprocess.Popen(
            [
                py,
                "-I",
                _server_script(),
                "--socket",
                str(_sock_path()),
                "--key",
                str(_key_path()),
                "--models",
                str(paths.voice_models_dir()),
                "--grace",
                str(GRACE),
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        log.close()
    _reap(p)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _stopping.is_set():
            raise fetching.Stopped("stopped")
        if _answers():
            return
        if p.poll() is not None and not _answers():
            break
        time.sleep(0.05)
    tail = _log_tail(run / "server.log")
    raise VoiceError(
        "the speech server did not start" + (f": {tail}" if tail else "")
    )


def _log_tail(p: Path) -> str:
    try:
        lines = [x for x in p.read_text(errors="replace").splitlines() if x]
    except OSError:
        return ""
    return lines[-1][:300] if lines else ""


# The lease.

_lease: dict = {}
_lease_lock = threading.Lock()


def lease() -> None:
    """Hold the server for as long as voice is on in this process."""
    with _lease_lock:
        _lease["want"] = True
    ensure()


def release() -> None:
    with _lease_lock:
        _lease["want"] = False
        c = _lease.pop("conn", None)
    if c is not None:
        c.close()


def _renew() -> None:
    with _lease_lock:
        if not _lease.get("want"):
            return
        c = _lease.get("conn")
        if c is not None and c.alive():
            return
        if c is not None:
            c.close()
        try:
            _lease["conn"] = _Conn()
        except (ConnectionError, OSError, ValueError):
            _lease.pop("conn", None)


# Audio in.

_ffmpeg: dict = {}


def _is_ready_wav(p: Path) -> bool:
    try:
        with wave.open(str(p)) as w:
            return (
                w.getframerate() == 16000
                and w.getnchannels() == 1
                and w.getsampwidth() == 2
            )
    except (wave.Error, EOFError, OSError):
        return False


def to_wav(src: Path) -> Path:
    """`src` as a 16 kHz mono WAV in the run folder; the caller removes it."""
    ff = shutil.which("ffmpeg")
    if ff is None:
        raise VoiceError(
            f"reading {src.suffix or 'this'} audio needs ffmpeg, which is "
            "not installed"
        )
    fd, out = tempfile.mkstemp(suffix=".wav", dir=_run_dir())
    os.close(fd)
    p = subprocess.Popen(
        [ff, "-nostdin", "-loglevel", "error", "-y", "-i", str(src)]
        + ["-ar", "16000", "-ac", "1", "-sample_fmt", "s16", "-f", "wav"]
        + [out],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    _ffmpeg["proc"] = p
    try:
        _, err = p.communicate()
    finally:
        _ffmpeg.pop("proc", None)
    if _stopping.is_set():
        os.unlink(out)
        raise fetching.Stopped("stopped")
    if p.returncode != 0:
        os.unlink(out)
        said = err.decode(errors="replace").strip().splitlines()
        raise VoiceError(
            "this audio could not be read"
            + (f": {said[-1][:200]}" if said else "")
        )
    return Path(out)


def _lang_for(engine: str, lang: str) -> str:
    e = engines.get(engine)
    if e is not None and not e.per_language:
        return "en"  # one model hears every language: one load
    return lang or "en"


def transcribe(
    path, engine: str, lang: str = "en", long: bool = False, timeout=None
) -> str:
    """The words in the audio file at `path`."""
    src = Path(path)
    if not src.is_file():
        raise VoiceError(f"{src} is not a file")
    made = None if _is_ready_wav(src) else to_wav(src)
    try:
        ensure()
        c = _Conn(timeout=timeout)
        try:
            got = c.ask(
                {
                    "op": "transcribe",
                    "path": str((made or src).resolve()),
                    "engine": engine,
                    "lang": _lang_for(engine, lang),
                    "long": bool(long),
                }
            )
        finally:
            c.close()
        return str(got.get("text") or "").strip()
    except (ConnectionError, OSError) as e:
        if isinstance(e, fetching.Stopped):
            raise
        raise VoiceError(f"transcription failed: {e}") from e
    finally:
        if made is not None:
            made.unlink(missing_ok=True)


class Stream:
    """Words as they form, for an engine that streams: `feed()` raw 16 kHz mono
    s16 audio as it is recorded and read back the text so far, `close()` for
    the last of it."""

    def __init__(self, engine: str, lang: str = "en"):
        ensure()
        try:
            self.c = _Conn(timeout=30)
        except (ConnectionError, OSError) as e:
            raise VoiceError(f"transcription failed: {e}") from e
        got = self.c.ask(
            {
                "op": "stream_open",
                "engine": engine,
                "lang": _lang_for(engine, lang),
            }
        )
        self.id = got["id"]

    def feed(self, pcm: bytes) -> str:
        got = self.c.ask(
            {
                "op": "stream_feed",
                "id": self.id,
                "pcm": base64.b64encode(pcm).decode(),
            }
        )
        return str(got.get("text") or "")

    def close(self) -> str:
        try:
            got = self.c.ask({"op": "stream_close", "id": self.id})
            return str(got.get("text") or "").strip()
        finally:
            self.c.close()
