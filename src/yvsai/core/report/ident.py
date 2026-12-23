"""The install's random id."""

from __future__ import annotations

import os
import re
import secrets

from yvsai import paths

_OK = re.compile(r"[0-9a-f]{32}")


def _file():
    return paths.telemetry_dir() / "id"


def _read() -> str | None:
    try:
        v = _file().read_text().strip()
    except OSError:
        return None
    return v if _OK.fullmatch(v) else None


def _write(v: str, *, first: bool) -> str:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(f.parent, 0o700)
    if first:
        try:
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            got = _read()
            if got:
                return got
        else:
            with os.fdopen(fd, "w") as fh:
                fh.write(v + "\n")
            return v
    tmp = f.with_name(f".id.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(v + "\n")
    os.replace(tmp, f)
    return v


def install_id() -> str:
    got = _read()
    if got:
        return got
    # A file that is there and is not an id is replaced, not trusted.
    return _write(secrets.token_hex(16), first=not _file().exists())


def reset() -> str:
    return _write(secrets.token_hex(16), first=False)
