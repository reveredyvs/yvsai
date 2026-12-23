"""A skin fitted to the terminal's own background, kept between starts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import time

from yvsai.ui import colourmath, termbg, themefit

# What a fit reads, digested into FIT_SOURCES. A change to any of them moves
# the pin's test, and the new digest moves every key.
SOURCES = (themefit, colourmath, termbg)
FIT_SOURCES = (
    "5f62b6f7e86f7d20d9b8e82fa3e32edc0c3a9be8b1584c5eb620e2a3326067ff"
)

FORMAT = 1
MAX_ENTRIES = 64
# About 900 bytes an entry, so sixty-four are 60 KB: anything past this is not
# a file this program wrote.
MAX_BYTES = 1 << 20
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def key(base: str, seeds, shared, ground: str) -> str:
    from yvsai import __version__

    raw = json.dumps(
        [
            FORMAT,
            FIT_SOURCES,
            __version__,
            base,
            sorted((seeds or {}).items()) if seeds is not None else None,
            sorted((shared or {}).items()) if shared is not None else None,
            ground.upper(),
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _folder(make: bool):
    """The cache's folder where it is a real folder of this user's else None;
    made first if `make` and there is none."""
    from yvsai import paths

    folder = paths.theme_fit_file().parent
    try:
        st = os.lstat(folder)
    except FileNotFoundError:
        if not make:
            return None
        try:
            os.makedirs(folder, exist_ok=True)
            st = os.lstat(folder)
        except OSError:
            return None
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return None
    return folder


def _read() -> dict:
    from yvsai import paths

    folder = _folder(make=False)
    if folder is None:
        return {}
    try:
        fd = os.open(
            folder / paths.theme_fit_file().name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}
            raw = fh.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return {}
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return {}
    return entries if isinstance(entries, dict) else {}


def _at(entry) -> float:
    """When `entry` was written, or 0 where it does not say as a number."""
    at = entry.get("at") if isinstance(entry, dict) else None
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return float(at) if at == at else 0.0
    return 0.0


def _write(entries: dict) -> None:
    try:
        _put(entries)
    except Exception:  # noqa: BLE001
        pass


def _put(entries: dict) -> None:
    from yvsai import paths

    if len(entries) > MAX_ENTRIES:
        newest = sorted(entries, key=lambda k: _at(entries[k]))
        entries = {k: entries[k] for k in newest[-MAX_ENTRIES:]}
    # A home that cannot be written, or a folder that is not ours, fits
    # again next time: the cache is a saving, never a condition of the
    # look.
    folder = _folder(make=True)
    if folder is None:
        return
    name = paths.theme_fit_file().name
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{name}.")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"format": FORMAT, "entries": entries}))
        os.replace(tmp, folder / name)
    except OSError:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _believed(entry, base: str, ground: str, time_: str):
    """The (roles, why) an entry stands for, or None where it is not one this
    program would have written."""
    from yvsai.ui import theme

    if not isinstance(entry, dict):
        return None
    why = entry.get("refused")
    if isinstance(why, str) and why:
        return None, why
    roles = entry.get("roles")
    if not isinstance(roles, dict) or not all(
        isinstance(v, str) and _HEX.match(v) for v in roles.values()
    ):
        return None
    # The roles a fit of `base` has: a missing one would be worn as its
    # field's default, a colour fitted to another ground.
    if set(roles) != set(theme.roles_of(base, time_)):
        return None
    if str(roles.get("ground", "")).upper() != ground.upper():
        return None
    if theme._refusal(roles) is not None:
        return None
    if themefit.shortfall(roles, time_) is not None:
        return None
    return dict(roles), None


def fit(
    base: str, ground: str, seeds=None, shared=None
) -> tuple[dict | None, str | None]:
    """`(roles, None)` for `base` fitted to `ground`, or `(None, why)` where
    the fit does not hold every floor and band there."""
    ground = ground.upper()
    time_ = themefit.time_of(ground)
    k = key(base, seeds, shared, ground)
    entries = _read()
    try:
        got = _believed(entries.get(k), base, ground, time_)
    except Exception:  # noqa: BLE001
        got = None
    if got is not None:
        return got
    roles = themefit.palette(base, time_, seeds, shared, ground=ground)
    why = themefit.shortfall(roles, time_)
    entries[k] = (
        {"roles": roles, "at": time.time()}
        if why is None
        else {"refused": why, "at": time.time()}
    )
    _write(entries)
    return (roles, None) if why is None else (None, why)
