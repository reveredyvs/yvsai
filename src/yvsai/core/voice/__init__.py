"""Voice notes and audio from the phone, made text where something can."""

from __future__ import annotations

import threading
from pathlib import Path

_told = threading.Event()

UNREAD = (
    "Voice notes are not read here: no speech engine is installed. Yours "
    "is saved and its path is in the message, so the model can act on the "
    "file but not on what you said. On the terminal, /voice install adds "
    "one."
)

FAILED = (
    "Your voice note could not be transcribed here, so the model has its "
    "path and not your words. Send it again, or type it."
)

LABEL = "[voice note, transcribed by speech recognition — may contain errors]"


def _setting(app):
    table = getattr(app, "settings", None) or {}
    return lambda name, default: table.get(name, default)


def _engine_heard(app, path: str) -> str | None:
    """The installed engine's reading of `path`, or None."""
    from yvsai.core.voice import client
    from yvsai.tools.voice_tool import LONG_S, _pick, _seconds

    got = _pick(_setting(app))
    if got is None:
        return None
    secs = _seconds(Path(path))
    return client.transcribe(
        path, got[0], got[1], long=secs is None or secs > LONG_S
    )


def transcribe(app, path: str) -> str | None:
    """Voice or audio to text, or None where nothing here can hear it."""
    hook = type(app).__dict__.get("transcribe_hook")
    if hook is None:
        hook = getattr(app, "transcribe_hook", None)
    if isinstance(hook, staticmethod):
        hook = hook.__func__
    if hook is None:
        hook = lambda p: _engine_heard(app, p)  # noqa: E731
    try:
        said = hook(path)
    except Exception:  # noqa: BLE001
        return None
    return (str(said).strip() or None) if said else None


def say_heard(app, said: str) -> None:
    """Show the phone what was heard, at once and waiting for nothing."""
    try:
        from yvsai.core.telegram import glue

        glue.say(app, f'🎤 "{said}"', kind="notice")
    except Exception:  # noqa: BLE001
        pass


def say_unread(app) -> None:
    from yvsai.tools.voice_tool import _pick

    try:
        engine = _pick(_setting(app))
    except Exception:  # noqa: BLE001
        engine = None
    if engine is None:
        if _told.is_set():
            return
        _told.set()
    try:
        from yvsai.core.telegram import glue

        glue.say(app, UNREAD if engine is None else FAILED, kind="notice")
    except Exception:  # noqa: BLE001
        pass
