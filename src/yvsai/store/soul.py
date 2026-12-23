"""soul.md: who this assistant is."""

from __future__ import annotations

import re
from pathlib import Path

from yvsai import paths

COMMENT = re.compile(r"<!--.*?-->", re.S)
MAX_CHARS = 20_000  # a prompt longer than this is a document

DATA_PACKAGE = "yvsai.data"
DATA_NAME = "soul.md"

FALLBACK = "You are a personal assistant on the user's machine.\n"


def path() -> Path:
    return paths.soul_file()


def strip(text: str) -> str:
    """What actually reaches the model."""
    return COMMENT.sub("", text or "").strip()


def _with_project(base: str) -> str:
    """Append this repo's soul under the global one, if there is one."""
    pf = paths.project_soul_file()
    if pf is None:
        return base
    try:
        extra = strip(pf.read_text(errors="replace"))[:MAX_CHARS]
    except OSError:
        return base
    if not extra:
        return base
    return f"{base}\n\n{extra}" if base else extra


def _read_shipped() -> str:
    try:
        from importlib import resources

        return (resources.files(DATA_PACKAGE) / DATA_NAME).read_text()
    except (ImportError, FileNotFoundError, ModuleNotFoundError, OSError):
        local = Path(__file__).resolve().parent.parent / "data" / DATA_NAME
        return local.read_text()


def default_text() -> str:
    try:
        return _read_shipped()
    except OSError:
        return FALLBACK


def comments(text: str) -> str:
    """The editing instructions, lifted out of a file."""
    return "".join(m.group(0) for m in COMMENT.finditer(text or ""))


class Soul:
    """The file, plus the snapshot the prompt is built from."""

    def __init__(self) -> None:
        self._text: str | None = None
        self.error = ""

    @staticmethod
    def path() -> Path:
        return path()

    # -- reading ----------------------------------------------------------

    def text(self) -> str:
        """The snapshot."""
        if self._text is None:
            self.refresh()
        return self._text or ""

    def refresh(self) -> str:
        """Re-read from disk."""
        p = path()
        self.error = ""
        try:
            raw = p.read_text(errors="replace")
        except FileNotFoundError:
            self._text = _with_project(strip(default_text()))
            return self._text
        except OSError as e:
            # A prompt that vanishes because of a permission error
            # would make the assistant quietly change character.
            # Say so and carry on.
            self.error = f"{p}: {e}"
            self._text = _with_project(strip(default_text()))
            return self._text
        self._text = strip(raw)[:MAX_CHARS]
        if not self._text:
            self.error = f"{p} has no content outside comments"
        self._text = _with_project(self._text)
        return self._text

    def raw(self) -> str:
        try:
            return path().read_text(errors="replace")
        except OSError:
            return default_text()

    # -- writing ----------------------------------------------------------

    def ensure(self, migrate: str = "") -> Path:
        """Create the file if it is missing."""
        p = path()
        if p.exists():
            return p
        p.parent.mkdir(parents=True, exist_ok=True)
        body = (migrate or "").strip()
        p.write_text(
            comments(default_text()) + "\n\n" + body + "\n"
            if body
            else default_text()
        )
        self.refresh()
        return p

    def write(self, body: str) -> Path:
        """Replace the prompt, keeping whatever comments the file had."""
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        existing = self.raw() if p.exists() else default_text()
        keep = comments(existing)
        p.write_text(
            (keep + "\n\n" if keep else "") + (body or "").strip() + "\n"
        )
        self.refresh()
        return p

    def reset(self) -> Path:
        path().parent.mkdir(parents=True, exist_ok=True)
        path().write_text(default_text())
        self.refresh()
        return path()

    # -- reporting --------------------------------------------------------

    def stats(self) -> dict:
        body = self.text()
        raw = self.raw()
        return {
            "path": str(path()),
            "exists": path().exists(),
            "chars": len(body),
            "tokens": (len(body) + 3) // 4,
            "comment_chars": len(raw) - len(body),
            "error": self.error,
        }


store = Soul()
