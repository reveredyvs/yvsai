"""`transcribe`: the model reads the speech in a file on this machine."""

from __future__ import annotations

import wave
from pathlib import Path

from yvsai.tools import rows
from yvsai.tools.registry import Tool

# Past this a recording is cut at its pauses before it is heard
LONG_S = 30.0

READING = (
    "(transcribed by speech recognition — it may contain errors, "
    "especially names and numbers)"
)


def _seconds(p: Path) -> float | None:
    """How long a WAV is; None for anything else, which is then read as long."""
    try:
        with wave.open(str(p)) as w:
            rate = w.getframerate()
            return w.getnframes() / rate if rate else None
    except (wave.Error, EOFError, OSError):
        return None


def _pick(setting) -> tuple[str, str] | None:
    """The engine and language a file is heard in: the chosen ones where
    installed, else Parakeet, which needs no language, else Moonshine in
    whichever language is here."""
    from yvsai.core.voice import engines, install

    engine = str(setting("voice_engine", "parakeet") or "parakeet")
    lang = str(setting("voice_language", "en") or "en")
    tried = [(engine, lang), ("parakeet", "en")]
    moon = engines.get("moonshine")
    if moon is not None:
        tried.append(("moonshine", lang))
        tried += [("moonshine", code) for code in moon.languages]
    seen = set()
    for e, lg in tried:
        if (e, lg) in seen or engines.get(e) is None:
            continue
        seen.add((e, lg))
        try:
            if install.installed(e, lg):
                return e, lg
        except Exception:  # noqa: BLE001
            continue
    return None


class TranscribeTool(Tool):
    display = "Hear"
    name = "transcribe"
    dangerous = False
    read_only = True
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "the audio or video file on this machine",
            },
        },
        "required": ["path"],
    }

    def __init__(self, engine: str, lang: str = "en"):
        from yvsai.core.voice import engines

        self.engine = engine
        self.lang = lang
        e = engines.get(engine)
        heard = engines.languages_line(engine, lang)
        if e is not None and e.per_language:
            hears = f"It hears {heard} only."
        else:
            hears = (
                f"It hears {heard}, and works out which by itself; "
                "a recording in another language comes back as nonsense."
            )
        self.description = (
            "Write down the speech in an audio or video file on this "
            "machine: a voice note, a meeting, a lecture, a clip. Any "
            "length; a long recording is cut at its pauses. It runs here, "
            "and nothing is sent anywhere. "
            + hears
            + " The text is the recogniser's reading and may contain "
            "errors, names and numbers most of all."
        )

    def header(self, args: dict) -> str:
        return str(args.get("path") or "")

    def row(self, args: dict) -> str | None:
        return rows.home(args.get("path") or "")

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        if text.startswith("error"):
            return None
        body = text.split("\n\n", 1)[0]
        n = len(body.split())
        said = rows.count(n, "word")
        return {
            "kind": "text",
            "summary": said,
            "short": said,
            "items": body.splitlines()[:6],
        }

    def run(self, path: str = "", **kw) -> str:
        from yvsai.core import fetching
        from yvsai.core.voice import client
        from yvsai.tools.view_media import media_kind

        if not path:
            return "error: name the file to transcribe in `path`"
        p = Path(path).expanduser()
        if not p.is_file():
            return f"error: {path} is not a file on this machine"
        if media_kind(p) not in ("audio", "video"):
            return (
                f"error: {path} is not audio or video by its name; "
                "only a recording can be transcribed"
            )
        secs = _seconds(p)
        long = secs is None or secs > LONG_S
        try:
            text = client.transcribe(p, self.engine, self.lang, long=long)
        except fetching.Stopped:
            return "error: stopped"
        except client.VoiceError as e:
            return f"error: {e}"
        except Exception as e:  # noqa: BLE001
            return f"error: transcription failed: {e}"
        if not text.strip():
            return f"(no speech was heard in {path})"
        return f"{text.strip()}\n\n{READING}"


def voice_tools(setting) -> list:
    """The tool for the engine that will hear, where one is installed."""
    try:
        got = _pick(setting)
    except Exception:  # noqa: BLE001
        got = None
    if got is None:
        return []
    return [TranscribeTool(*got)]
