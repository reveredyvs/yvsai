"""Reading and writing the human-editable config files."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from yvsai.paths import FILE_MODE

try:
    import tomllib  # 3.11+
except ModuleNotFoundError:  # pragma: no cover
    # The 3.10 floor has no tomllib. tomli is the same reader under the old
    # name, pinned as a dependency for <3.11
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

# Where the header comment goes, now that the format has nowhere to put one.
README_KEY = "_readme"


def dumps(data: dict[str, Any], header: str = "") -> str:
    out: dict[str, Any] = {}
    if header:
        out[README_KEY] = " ".join(header.strip().split())
    out.update({k: v for k, v in data.items() if v is not None})
    # ensure_ascii=False so a prompt with an em dash in it stays readable
    # in the file rather than becoming
    return json.dumps(out, indent=2, ensure_ascii=False) + "\n"


def legacy_path(path: Path) -> Path:
    """The TOML this file replaced."""
    return path.with_suffix(".toml")


def load(path: Path) -> dict[str, Any]:
    """Read JSON, or the legacy TOML sibling."""
    for reader, p in (
        (json.loads, path),
        (_read_toml, legacy_path(path)),
    ):
        if p == path or p.exists():
            try:
                d = reader(p.read_text())
            except Exception:  # noqa: BLE001
                continue
            if isinstance(d, dict):
                d.pop(README_KEY, None)
                return d
    return {}


def _read_toml(text: str) -> dict[str, Any]:
    if tomllib is None:  # pragma: no cover
        raise ValueError("no toml reader")
    return tomllib.loads(text)


def save(
    path: Path,
    data: dict[str, Any],
    header: str = "",
    mode: int = FILE_MODE,
) -> None:
    """Atomic write: a crash mid-save must not truncate your settings."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), mode)
        f.write(dumps(data, header))
    # replace() carries the temporary file's mode with it, so a file left
    # loose by an older version is tightened by the next save either way.
    tmp.replace(path)
    # The TOML has now been superseded by a complete JSON file. Leaving
    # both means the next reader has to guess which one is current.
    legacy = legacy_path(path)
    if legacy != path and legacy.exists():
        legacy.unlink(missing_ok=True)
