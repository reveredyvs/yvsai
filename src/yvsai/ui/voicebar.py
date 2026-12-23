"""Push-to-talk in the composer: hold space, speak, let go."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from yvsai.ui import caps
from yvsai.ui.ptt import Hold

MIC = caps.MARKS["mic"][0]
FAILED = "transcription failed — ↑ Enter to retry"
TICK = 0.05
# Fed to a streaming engine a third of a second at a time
FEED_BYTES = 32000 // 3
# The live words shown beside the seconds, from their end.
LIVE_CHARS = 48
# Recordings remembered for `spoken`, newest last: one deleted from the
# composer is forgotten after this many more.
HEARD_KEPT = 8


def _words(text: str) -> list[str]:
    return [w.strip(".,!?;:\"'()").lower() for w in str(text).split()]


def _thread(fn) -> None:
    threading.Thread(target=fn, daemon=True, name="voice").start()


class VoiceBar:
    def __init__(
        self,
        screen,
        backend,
        *,
        now=time.monotonic,
        run=_thread,
        post=None,
        later=None,
    ):
        self.screen = screen
        self.backend = backend
        self.now = now
        self.run = run
        self.post = post or (lambda fn: fn())
        self.later = later or (lambda delay, fn: None)
        self.hold = Hold(now=now)
        self.state = "idle"  # idle | recording | working
        self.failed: Path | None = None
        self.live = ""
        self._rec = None
        self._stream = None
        self._pending = bytearray()
        self._after = None
        self._gen = 0
        self._heard: list[list[str]] = []
        self._heard_lock = threading.Lock()

    # -- what the screen asks ------------------------------------------

    @property
    def recording(self) -> bool:
        return self.state == "recording"

    @property
    def active(self) -> bool:
        """Recording or hearing: what Esc throws away."""
        return self.state in ("recording", "working")

    def live_text(self) -> str:
        """What a streaming engine has heard so far, drawn after the composer's
        text while the key is held: the last `LIVE_CHARS`, cut at a word."""
        if self.state != "recording" or not self.live:
            return ""
        words = self.live[-LIVE_CHARS:]
        if len(self.live) > LIVE_CHARS:
            words = "…" + words.split(" ", 1)[-1]
        return " " + words

    def listening(self) -> bool:
        """Whether a space is the bar's to read: voice is on and can record
        here, or a hold is already under way."""
        if self.active:
            return True
        try:
            return bool(self.backend.ready())
        except Exception:  # noqa: BLE001
            return False

    def fragments(self, empty: bool) -> list | None:
        """The composer's prompt while something is said, or None for the
        resting one."""
        if self.state == "recording":
            secs = int(self._seconds())
            return [
                ("class:status.warn", f" {MIC} "),
                ("class:status.val", f"{secs}s "),
            ]
        if self.state == "working":
            return [
                ("class:status.warn", f" {MIC} "),
                ("class:status.sep", "… "),
            ]
        if self.failed is not None and empty:
            return [("class:status.warn", f" {MIC} {FAILED} ")]
        return None

    # -- keys -----------------------------------------------------------

    def space(self, buffer) -> None:
        """A space typed into the composer while voice can record."""
        if (buffer.text, buffer.cursor_position) != self._after:
            self.hold.other()
        got = self.hold.space()
        if got == "type":
            buffer.insert_text(" ")
        elif got == "start":
            self._take_back(buffer, self.hold.typed_back)
            self.start()
        self._after = (buffer.text, buffer.cursor_position)

    @staticmethod
    def _take_back(buffer, n: int) -> None:
        before = buffer.document.text_before_cursor
        k = 0
        while k < n and k < len(before) and before[-1 - k] == " ":
            k += 1
        if k:
            buffer.delete_before_cursor(k)

    def tick(self) -> None:
        """The timer's call while recording: the seconds move, and a key let go
        or the cap reached ends it."""
        if self.state != "recording":
            return
        rec = self._rec
        if self.hold.check() or (rec is not None and rec.capped):
            self.stop()
            return
        self._redraw()
        self.later(TICK, self.tick)

    # -- a recording ----------------------------------------------------

    def start(self) -> None:
        self._drop_failed()
        self._gen += 1
        self.live = ""
        self._pending = bytearray()
        self._stream = None
        try:
            self._stream = self.backend.stream()
        except Exception:  # noqa: BLE001
            self._stream = None
        gen = self._gen
        rec = self.backend.recorder(lambda c: self._chunk(gen, c))
        try:
            rec.start()
        except Exception:  # noqa: BLE001
            self.hold.reset()
            self._redraw()
            return
        self._rec = rec
        self.state = "recording"
        self._click("start")
        self._redraw()
        self.later(TICK, self.tick)

    def _chunk(self, gen: int, pcm: bytes) -> None:
        """On the recorder's thread: a streaming engine is fed as the audio
        comes, and its words shown."""
        if gen != self._gen or self._stream is None:
            return
        self._pending += pcm
        if len(self._pending) < FEED_BYTES:
            return
        blob, self._pending = bytes(self._pending), bytearray()
        try:
            said = self._stream.feed(blob)
        except Exception:  # noqa: BLE001
            self._stream = None
            return
        if gen == self._gen:
            self.live = str(said or "").strip()
            self.post(self._redraw)

    def stop(self) -> None:
        """Let go: the audio is heard on a thread of its own."""
        if self.state != "recording":
            return
        self.state = "working"
        self.hold.reset()
        self._click("stop")
        rec, stream, gen = self._rec, self._stream, self._gen
        self._rec = None
        self._redraw()
        self.run(lambda: self._hear(rec, stream, gen))

    def cancel(self) -> None:
        """Esc: nothing is kept and nothing is written."""
        self._gen += 1
        rec, stream = self._rec, self._stream
        self._rec = self._stream = None
        self.state = "idle"
        self.live = ""
        self.hold.reset()
        if rec is not None:
            try:
                rec.cancel()
            except Exception:  # noqa: BLE001
                pass
        if stream is not None:
            self.run(lambda: _quietly(stream.close))
        self._redraw()

    def retry(self) -> bool:
        """↑ or Enter on an empty composer after a failure."""
        path = self.failed
        if path is None or self.active:
            return False
        self.failed = None
        self._gen += 1
        gen = self._gen
        self.state = "working"
        self._redraw()
        self.run(lambda: self._hear_file(path, gen))
        return True

    # -- on the worker --------------------------------------------------

    def _hear(self, rec, stream, gen) -> None:
        try:
            pcm = rec.stop() if rec is not None else b""
        except Exception:  # noqa: BLE001
            pcm = b""
        if gen != self._gen:
            return
        if not pcm:
            self.post(lambda: self._done(gen, ""))
            return
        from yvsai.core.voice.record import write_wav

        path = Path(self.backend.wav_path())
        try:
            write_wav(pcm, path)
        except OSError:
            self.post(lambda: self._done(gen, ""))
            return
        if stream is not None:
            try:
                if self._pending:
                    stream.feed(bytes(self._pending))
                    self._pending = bytearray()
                text = stream.close()
            except Exception:  # noqa: BLE001
                text = None
            if text is not None:
                _remove(path)
                self.post(lambda: self._done(gen, text))
                return
        self._hear_file(path, gen)

    def _hear_file(self, path: Path, gen: int) -> None:
        try:
            text = self.backend.transcribe(path)
        except Exception:  # noqa: BLE001
            self.post(lambda: self._fail(gen, path))
            return
        _remove(path)
        self.post(lambda: self._done(gen, text))

    # -- back on the screen ---------------------------------------------

    def _done(self, gen: int, text) -> None:
        if gen != self._gen:
            return
        self.state = "idle"
        self.live = ""
        words = " ".join(str(text or "").split())
        if words:
            self._write(words)
        self._redraw()

    def _fail(self, gen: int, path: Path) -> None:
        if gen != self._gen:
            _remove(path)
            return
        self.state = "idle"
        self.live = ""
        self.failed = path
        self._redraw()

    def spoken(self, line: str) -> bool:
        """Whether `line` holds words this bar heard: the model is told a
        message it reads was spoken."""
        said = set(_words(line))
        if not said:
            return False
        hit = False
        with self._heard_lock:
            kept = []
            for piece in self._heard:
                same = sum(1 for w in piece if w in said)
                if piece and same * 2 >= len(piece):
                    hit = True
                else:
                    kept.append(piece)
            self._heard = kept
        return hit

    def _write(self, words: str) -> None:
        with self._heard_lock:
            self._heard = [*self._heard[-(HEARD_KEPT - 1) :], _words(words)]
        b = self.screen.input.buffer
        before = b.document.text_before_cursor
        after = b.document.text_after_cursor
        if before and not before[-1].isspace():
            words = " " + words
        if after and not after[0].isspace():
            words = words + " "
        b.insert_text(words)
        self._after = (b.text, b.cursor_position)
        send = False
        try:
            send = bool(self.backend.send())
        except Exception:  # noqa: BLE001
            send = False
        if send:
            self.screen._submit_text(b)

    # -- the rest -------------------------------------------------------

    def _seconds(self) -> float:
        rec = self._rec
        try:
            return float(rec.seconds) if rec is not None else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    def _drop_failed(self) -> None:
        if self.failed is not None:
            _remove(self.failed)
            self.failed = None

    def _click(self, kind: str) -> None:
        try:
            self.backend.click(kind)
        except Exception:  # noqa: BLE001
            pass

    def _redraw(self) -> None:
        try:
            self.screen.invalidate()
        except Exception:  # noqa: BLE001
            pass


def _quietly(fn) -> None:
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


def _remove(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class LiveBackend:
    """The bar's backend in a terminal: the settings as they stand
    (`setting(name, default)`, the Repl's live reader), the install, the
    recorder and the speech server's client."""

    INSTALLED_FOR = 5.0

    def __init__(self, setting):
        self.setting = setting
        self._why: list = []
        self._seen: dict = {}
        self._leased = False

    def _engine(self) -> tuple[str, str]:
        engine = str(self.setting("voice_engine", "parakeet") or "parakeet")
        lang = str(self.setting("voice_language", "en") or "en")
        return engine, lang

    def _why_not(self):
        if not self._why:
            from yvsai.core.voice import record

            self._why.append(record.why_not())
        return self._why[0]

    def _installed(self, engine: str, lang: str) -> bool:
        key = (engine, lang)
        now = time.monotonic()
        hit = self._seen.get(key)
        if hit is not None and now - hit[0] < self.INSTALLED_FOR:
            return hit[1]
        try:
            from yvsai.core.voice import install

            ok = bool(install.installed(engine, lang))
        except Exception:  # noqa: BLE001
            ok = False
        self._seen[key] = (now, ok)
        return ok

    def ready(self) -> bool:
        if not self.setting("voice", False):
            return False
        if self._why_not() is not None:
            return False
        return self._installed(*self._engine())

    def recorder(self, on_chunk):
        from yvsai.core.voice import client
        from yvsai.core.voice.record import Recorder

        # Esc stops every request to the speech server until the next
        # typed line (`Repl._submit`)
        client.resume()
        mic = str(self.setting("voice_mic", "") or "")
        return Recorder(on_chunk=on_chunk, mic=mic)

    def _stream(self, engine: str, lang: str):
        from yvsai.core.voice import client

        return client.Stream(engine, lang)

    def stream(self):
        from yvsai.core.voice import engines

        engine, lang = self._engine()
        try:
            streams = engines.get(engine).streams
        except Exception:  # noqa: BLE001
            return None
        if not streams:
            return None
        s = self._stream(engine, lang)
        self._lease()
        return s

    def wav_path(self) -> Path:
        from yvsai.core.voice import client

        return client._run_dir() / "ptt.wav"

    def transcribe(self, path) -> str:
        from yvsai.core.voice import client

        engine, lang = self._engine()
        text = client.transcribe(Path(path), engine, lang)
        self._lease()
        return text

    def _lease(self) -> None:
        """Loaded on first use and then kept: the lease is taken once the
        server has answered, and held while voice is on."""
        if self._leased:
            return
        self._leased = True
        from yvsai.core.voice import client

        _thread(lambda: _quietly(client.lease))

    def send(self) -> bool:
        return str(self.setting("voice_send", "edit")) == "send"

    def click(self, kind: str) -> None:
        from yvsai.core.voice import click

        click.play(kind)
