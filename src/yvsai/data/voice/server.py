"""The voice server: speech recognition for every yvsai on this machine."""

from __future__ import annotations

import argparse
import array
import base64
import itertools
import json
import os
import secrets
import socket
import sys
import threading
import time
import wave

RATE = 16000


def _alive(sock_path: str) -> bool:
    """Whether something already answers on the socket."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(1)
    try:
        s.connect(sock_path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class _Server:
    def __init__(self, factory, key: str):
        self.factory = factory
        self.key = key
        self.engines: dict = {}
        self.streams: dict = {}
        self.ids = itertools.count(1)
        self.work = threading.Lock()
        self.count_lock = threading.Lock()
        self.clients = 0
        self.seen = False
        self.idle_since = time.monotonic()

    def engine(self, name: str, lang: str):
        key = (name, lang)
        if key not in self.engines:
            self.engines[key] = self.factory(name, lang)
        return self.engines[key]

    def handle(self, req: dict) -> dict:
        op = req.get("op")
        name = str(req.get("engine") or "")
        lang = str(req.get("lang") or "en")
        if op == "ping":
            return {"ok": True}
        with self.work:
            if op == "transcribe":
                eng = self.engine(name, lang)
                text = eng.transcribe(
                    str(req.get("path") or ""), bool(req.get("long"))
                )
                return {"ok": True, "text": text}
            if op == "stream_open":
                sid = next(self.ids)
                self.streams[sid] = self.engine(name, lang).stream()
                return {"ok": True, "id": sid}
            if op in ("stream_feed", "stream_close"):
                st = self.streams.get(req.get("id"))
                if st is None:
                    return {"ok": False, "error": "no such stream"}
                if op == "stream_feed":
                    pcm = base64.b64decode(str(req.get("pcm") or ""))
                    return {"ok": True, "text": st.feed(pcm)}
                del self.streams[req.get("id")]
                return {"ok": True, "text": st.close()}
        return {"ok": False, "error": f"unknown op {op!r}"}

    def client(self, conn: socket.socket) -> None:
        opened: list = []
        try:
            f = conn.makefile("rwb")
            first = f.readline()
            try:
                hello = json.loads(first)
            except (ValueError, TypeError):
                return
            if not isinstance(hello, dict) or not secrets.compare_digest(
                str(hello.get("key", "")), self.key
            ):
                return
            self._write(f, {"ok": True})
            for line in f:
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict):
                        raise ValueError("not an object")
                    got = self.handle(req)
                    if req.get("op") == "stream_open" and got.get("ok"):
                        opened.append(got["id"])
                except Exception as e:  # noqa: BLE001
                    got = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                self._write(f, got)
        except OSError:
            pass
        finally:
            # A stream its client left open is dropped with the
            # client.
            with self.work:
                for sid in opened:
                    self.streams.pop(sid, None)
            try:
                conn.close()
            except OSError:
                pass
            with self.count_lock:
                self.clients -= 1
                if self.clients == 0:
                    self.idle_since = time.monotonic()

    @staticmethod
    def _write(f, obj: dict) -> None:
        f.write((json.dumps(obj) + "\n").encode())
        f.flush()


def serve(
    sock_path: str,
    key_path: str,
    factory,
    *,
    grace: float = 2.0,
    first_wait: float = 30.0,
) -> None:
    """Listen on `sock_path` until no client is left; `factory(engine, lang)`
    makes an engine with `transcribe(path, long)` and, where it streams,
    `stream()`."""
    if _alive(sock_path):
        raise SystemExit(0)
    _unlink(sock_path)
    key = secrets.token_hex(32)
    old = os.umask(0o077)
    try:
        fd = os.open(
            key_path + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
        )
        with os.fdopen(fd, "w") as kf:
            kf.write(key + "\n")
        os.replace(key_path + ".part", key_path)
        lsock = socket.socket(socket.AF_UNIX)
        lsock.bind(sock_path)
    finally:
        os.umask(old)
    lsock.listen(16)
    lsock.settimeout(0.1)
    srv = _Server(factory, key)
    started = time.monotonic()
    try:
        while True:
            try:
                conn, _ = lsock.accept()
            except TimeoutError:
                now = time.monotonic()
                with srv.count_lock:
                    clients, seen, since = (
                        srv.clients,
                        srv.seen,
                        srv.idle_since,
                    )
                if clients == 0:
                    if not seen and now - started > first_wait:
                        return
                    if seen and now - since > grace:
                        return
                continue
            conn.settimeout(None)
            with srv.count_lock:
                srv.clients += 1
                srv.seen = True
            threading.Thread(
                target=srv.client, args=(conn,), daemon=True
            ).start()
    finally:
        lsock.close()
        _unlink(sock_path)
        _unlink(key_path)


# The engines. Imported only here, inside the voice environment.


def _read_wav(path: str) -> list:
    with wave.open(path) as w:
        if w.getframerate() != RATE or w.getnchannels() != 1:
            raise ValueError("expected 16 kHz mono audio")
        a = array.array("h", w.readframes(w.getnframes()))
    return [x / 32768 for x in a]


def _floats(pcm: bytes) -> list:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    return [x / 32768 for x in a]


class Parakeet:
    def __init__(self, models: str):
        import onnx_asr

        cpu = ["CPUExecutionProvider"]
        self.model = onnx_asr.load_model(
            "nemo-parakeet-tdt-0.6b-v3",
            os.path.join(models, "parakeet"),
            quantization="int8",
            providers=cpu,
        )
        self.vad = onnx_asr.load_vad(
            "silero", os.path.join(models, "silero"), providers=cpu
        )

    def transcribe(self, path: str, long: bool = False) -> str:
        if not long:
            return str(self.model.recognize(path)).strip()
        parts = self.model.with_vad(self.vad).recognize(path)
        return " ".join(p.text.strip() for p in parts if p.text.strip())

    def stream(self):
        raise ValueError("this engine does not stream")


class _MoonStream:
    def __init__(self, transcriber):
        self.s = transcriber.create_stream()
        self.s.start()

    def _text(self) -> str:
        t = self.s.update_transcription()
        return " ".join(ln.text.strip() for ln in t.lines if ln.text.strip())

    def feed(self, pcm: bytes) -> str:
        self.s.add_audio(_floats(pcm), RATE)
        return self._text()

    def close(self) -> str:
        text = self._text()
        try:
            self.s.stop()
            self.s.close()
        except Exception:  # noqa: BLE001
            pass
        return text


class Moonshine:
    def __init__(self, models: str, lang: str):
        from pathlib import Path

        from moonshine_voice import ModelArch, Transcriber
        from moonshine_voice import get_model_for_language

        path, arch = get_model_for_language(
            lang,
            ModelArch.MEDIUM_STREAMING,
            cache_root=Path(models) / "moonshine",
        )
        self.tr = Transcriber(path, arch)

    def transcribe(self, path: str, long: bool = False) -> str:
        got = self.tr.transcribe_without_streaming(_read_wav(path), RATE)
        return " ".join(ln.text.strip() for ln in got.lines if ln.text.strip())

    def stream(self):
        return _MoonStream(self.tr)


class Fake:
    """For the client's tests (`YVSAI_VOICE_FAKE`): no model, the same
    protocol."""

    def __init__(self, engine: str, lang: str):
        self.engine, self.lang = engine, lang

    def transcribe(self, path: str, long: bool = False) -> str:
        time.sleep(float(os.environ.get("YVSAI_VOICE_FAKE_DELAY") or 0))
        with wave.open(path) as w:
            secs = w.getnframes() / (w.getframerate() or RATE)
        return f"heard {secs:.1f}s{' long' if long else ''}"

    def stream(self):
        return _FakeStream()


class _FakeStream:
    def __init__(self):
        self.words: list = []

    def feed(self, pcm: bytes) -> str:
        self.words.append(f"w{len(self.words) + 1}")
        return " ".join(self.words)

    def close(self) -> str:
        return " ".join(self.words)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--socket", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--models", required=True)
    p.add_argument("--grace", type=float, default=2.0)
    a = p.parse_args(argv)

    def factory(engine: str, lang: str):
        if os.environ.get("YVSAI_VOICE_FAKE"):
            return Fake(engine, lang)
        if engine == "moonshine":
            return Moonshine(a.models, lang)
        if engine == "parakeet":
            return Parakeet(a.models)
        raise ValueError(f"unknown engine {engine!r}")

    serve(a.socket, a.key, factory, grace=a.grace)


if __name__ == "__main__":
    main(sys.argv[1:])
