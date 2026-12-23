"""The present_file tool: the model presents a file path to the user."""

from __future__ import annotations

from pathlib import Path

from yvsai.core import imaging
from yvsai.tools import rows
from yvsai.tools.registry import Tool

# How much of the file to read to find its dimensions. The header is the first
# few bytes for a PNG and a GIF.
_PROBE = 512 * 1024


class PresentFile(Tool):
    display = "Present"
    name = "present_file"
    # Gated, on the reasoning view_media already carries: a local file
    # leaving the machine is fetch-class.
    dangerous = True
    description = (
        "Present a file to the user — an image, a document, a screenshot. In "
        "the terminal the path is shown; on their phone the file is sent, so "
        "this asks first. It must exist on this machine. Use it when they "
        "asked to see something you produced, rather than describing it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "absolute path to the file to present",
            },
        },
        "required": ["path"],
    }

    # Set by the phone's glue (`glue.add_tool`) to hand the presented path
    # to the daemon, and by the web runtime for its own.
    present_hook = None

    def header(self, args: dict) -> str:
        """The whole path, and this is the approval key."""
        return str(args.get("path") or "")

    def row(self, args: dict) -> str:
        # The row's own spelling: the home as `~`, middle-elided by the
        # band, so the file's name survives a narrow window.
        return rows.home(args.get("path") or "")

    def view(self, args: dict, result: str) -> dict | None:
        """What the file IS, for the row and the fold behind it."""
        if not result or result.startswith("error:"):
            return None
        p = Path(str(args.get("path") or "")).expanduser()
        try:
            size = p.stat().st_size
        except OSError:
            return None
        try:
            with p.open("rb") as fh:
                head = fh.read(_PROBE)
        except OSError:
            head = b""
        return {
            "kind": "file",
            "path": str(p),
            "label": p.suffix.lstrip(".").upper() or "file",
            "size": size,
            # Off the header, never by decoding: the compiled build
            # has no image library
            "dims": imaging.dimensions(head),
            # Presenting is handing the user something to look at,
            # so a picture is drawn open under the row
            # (`ui/picture.py`); a screen look's waits folded.
            "picture": "open",
        }

    def run(self, **kw) -> str:
        path = str(kw.get("path") or "").strip()
        p = Path(path).expanduser()
        if not p.exists():
            return f"error: no such file: {path}"
        if not p.is_file():
            return f"error: not a file: {path}"
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        # The transport's hook sends the file, never waited on. Read
        # off the class so a plain function is not bound as a method.
        hook = type(self).__dict__.get("present_hook") or self.present_hook
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        if hook is not None:
            try:
                hook(str(p))
            except Exception:  # noqa: BLE001
                pass
        return f"presented {p} ({size:,} bytes)"
