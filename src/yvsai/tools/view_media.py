"""The view_media tool: the model reads an image, audio clip or video into its
own view.
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path

from yvsai.tools import rows
from yvsai.tools.registry import Tool

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff"}
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".aac"}
_VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v", ".mpeg", ".mpg"}


def media_kind(p: Path) -> str:
    """Image | audio | video | ""."""
    ext = p.suffix.lower()
    if ext in _IMAGE_EXT:
        return "image"
    if ext in _AUDIO_EXT:
        return "audio"
    if ext in _VIDEO_EXT:
        return "video"
    mime = (mimetypes.guess_type(p.name)[0] or "").lower()
    for kind in ("image", "audio", "video"):
        if mime.startswith(kind + "/"):
            return kind
    return ""


class ViewMedia(Tool):
    display = "View"
    name = "view_media"
    # A local file leaving for the API is fetch-class
    dangerous = True
    description = (
        "Read a media file into your own view — an image, audio clip, or "
        "video. Use it for anything read_file refuses as binary. The file is "
        "shown to you on the next step, not to the user (present_file does "
        "that), and must exist on this machine.\n"
        "What reaches you depends on the model: a vision model sees images; "
        "audio and video need a model that takes them, and a video is "
        "otherwise sampled into still frames. You are told if it cannot.\n"
        "If you generate an image to view (a screenshot, a render), write it "
        "under $TMPDIR or the working directory — under a sandbox, /tmp and "
        "the rest of your home are not writable, so a file created there "
        "never lands and reads back as missing."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "absolute path to the media file to read",
            },
        },
        "required": ["path"],
    }

    # Set by the Repl to the capability check + staging + ffmpeg policy.
    # Read off the class, not an instance (same as present_hook /
    # ask_hook).
    media_hook = None

    def header(self, args: dict) -> str:
        """The whole path, and this is the approval key."""
        return str(args.get("path") or "")

    def row(self, args: dict) -> str:
        # The row's own spelling: the home as `~`, middle-elided by the
        # band, so the file's name survives a narrow window.
        return rows.home(args.get("path") or "")

    # The session's sentences for what reached the model
    # (`Session._view_media`), in a word or two each.
    _SEEN = (
        (re.compile(r"^read image "), "seen"),
        (re.compile(r"^read audio "), "heard"),
        (re.compile(r"^read video .* whole "), "seen whole"),
        (re.compile(r"^read (\d+) frames sampled "), "{} frames seen"),
    )

    def view(self, args: dict, result: str) -> dict | None:
        """What reached the model, in a word."""
        text = str(result or "")
        if text.startswith("error:"):
            return None
        for pattern, word in self._SEEN:
            if m := pattern.match(text):
                said = word.format(*m.groups())
                return {"kind": "text", "summary": said, "items": []}
        return {
            "kind": "text",
            "summary": "not seen",
            "items": [text],
        }

    def run(self, **kw) -> str:
        path = str(kw.get("path") or "").strip()
        if not path:
            return "error: path is required — say which media file to read"
        from yvsai.core import backend

        if not backend.is_local():
            # Refused rather than rerouted, and this is the
            # fail-closed answer rather than the finished one. The
            # bytes are read three modules away.
            return (
                "error: reading media is not available in this session — "
                "the file is in your workspace and this cannot reach it "
                "yet. Describe what you need from it, or extract text with "
                "bash."
            )
        p = Path(path).expanduser()
        st = backend.active().stat(str(p))
        if not st.exists:
            # Name the fence when it is the likely reason.
            from yvsai.core import sandbox

            if sandbox.mode in ("workspace", "readonly") and not (
                sandbox.writable(str(p))
            ):
                base = (
                    f"error: no such file: {path} — and it is outside the "
                    f"sandbox's writable roots, so if you just tried to "
                    f"create it there, the fence blocked the write."
                )
                # The remedy has to name a place that is
                # actually writable. Under `readonly` that is
                # the scratch alone, so the working directory
                # is not offered.
                if sandbox.mode == "workspace":
                    return (
                        f"{base} Generate it under $TMPDIR (or the working "
                        f"directory) instead."
                    )
                return (
                    f"{base} The sandbox is readonly: only the session "
                    f"scratch ($TMPDIR) is writable. Generate it under "
                    f"$TMPDIR, or ask the user for /set sandbox workspace if "
                    f"creating it elsewhere is part of the task."
                )
            return f"error: no such file: {path}"
        if not st.is_file:
            return f"error: not a file: {path}"
        kind = media_kind(p)
        if not kind:
            return (
                f"error: {p.name} is not an image, audio or video file — "
                f"read a text file with read_file instead"
            )
        hook = type(self).__dict__.get("media_hook") or self.media_hook
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        if hook is None:
            # No transport can stage a content part
            return (
                f"error: cannot read {kind} here — this session has no way "
                f"to put media in front of the model"
            )
        try:
            return str(hook(str(p), kind))
        except Exception as e:  # noqa: BLE001
            return f"error: could not read {p.name}: {str(e)[:200]}"


MEDIA_TOOLS = [ViewMedia()]
