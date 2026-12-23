"""A theme file of seeds, written by one of the two doors that may."""

from __future__ import annotations

import json
import os
import secrets
import stat
from pathlib import Path

from yvsai.ui import theme

# Words `/skin` reads as something other than a theme's name. A theme called
# `dawn` or `icons` could never be worn by typing its name.
RESERVED = frozenset(
    (
        *theme.TIMES,
        "auto",
        "from",
        "new",
        "paint",
        "clear",
        "reload",
        "icons",
    )
)


def path_of(name: str) -> Path:
    """Where the theme called `name` is written, as `paths` spells it."""
    from yvsai import paths

    return paths.themes_dir() / f"{name}.json"


def name_problem(name, replace: bool = False) -> str | None:
    """Why `name` cannot be written as a theme, or None."""
    from yvsai.ui import caps

    if not isinstance(name, str) or not theme._NAME.match(name):
        return (
            f"name {caps.shown(name)} is not a plain lowercase name: a "
            "letter or a digit, then up to 31 letters, digits, - or _"
        )
    if name in theme.SKINS:
        return (
            f"{name} is a shipped skin, and a shipped skin is never replaced"
        )
    if name in RESERVED:
        return (
            f"{name} is a word /skin reads as a time or a verb, so a theme "
            "of that name could never be worn by typing it"
        )
    path = path_of(name)
    there = os.path.lexists(path)
    if name in theme.user_names() and not there:
        return (
            f"{name} is the name another file in {path.parent} gives "
            "itself, so a second would load as whichever is read last"
        )
    if there and not replace:
        return f"{name} is your theme already, at {path}"
    return None


def copy_of(base: str) -> dict:
    """What `/skin new` writes: `base`'s blurb, its ten seeds, its four glyphs
    and an empty icon map."""
    from yvsai.ui import themefit

    own = themefit.SKINS[base]
    return {
        "blurb": own["blurb"],
        "base": base,
        "seeds": {k: own[k] for k in themefit.SEEDS},
        "glyphs": dict(own["glyphs"]),
        "marks": {},
    }


def text_of(data: dict) -> str:
    """The file's bytes as text: indented, glyphs as themselves rather than
    escaped, so the card shows what a user would read in an editor."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def write(name: str, text: str) -> Path:
    """Put `text` at `name`'s file, 0644, never through a link; the folder is
    made where there is none."""
    path = path_of(name)
    folder = path.parent
    try:
        st = os.lstat(folder)
    except FileNotFoundError:
        os.makedirs(folder.parent, exist_ok=True)
        os.mkdir(folder, 0o755)
        st = os.lstat(folder)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(
            f"{folder} is not a folder of this user's, so no theme is "
            "written into it"
        )
    tmp = folder / f".{path.name}.{secrets.token_hex(8)}"
    fd = os.open(
        tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644
    )
    try:
        try:
            # The umask can only have taken bits away.
            os.fchmod(fd, 0o644)
            view = memoryview(text.encode("utf-8"))
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return path
