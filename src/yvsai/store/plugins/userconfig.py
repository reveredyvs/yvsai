"""A plugin's `userConfig`: what each declaration allows, and checking a value
against it before it is kept.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

TYPES = ("string", "number", "boolean", "directory", "file")
OPTION_MAX = 64
_TRUE = ("true", "on", "yes", "1")
_FALSE = ("false", "off", "no", "0")


def kind(spec: dict) -> str:
    t = spec.get("type") if isinstance(spec, dict) else None
    return t if isinstance(t, str) and t in TYPES else "string"


def problems(key: str, spec: dict) -> list[str]:
    """Why the declaration of `key` cannot be in force, a sentence each, for
    the manifest reader."""
    out: list[str] = []
    t = spec.get("type")
    if t is not None and t not in TYPES:
        out.append(f"userConfig {key}'s type is not one of {', '.join(TYPES)}")
        return out
    opts = spec.get("options")
    if opts is not None:
        ok = isinstance(opts, list) and all(
            isinstance(o, str)
            and 1 <= len(o) <= OPTION_MAX
            and o.isprintable()
            for o in opts
        )
        if not ok or not opts:
            out.append(
                f"userConfig {key}'s options must be labels of 1 to "
                f"{OPTION_MAX} characters"
            )
        elif kind(spec) != "string" or spec.get("sensitive"):
            out.append(
                f"userConfig {key}'s options are for a string that is not "
                "sensitive"
            )
    for bound in ("min", "max"):
        v = spec.get(bound)
        if v is not None and (
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
        ):
            out.append(f"userConfig {key}'s {bound} is not a number")
    if out:
        return out
    if "default" in spec:
        d = spec["default"]
        try:
            if isinstance(d, list):
                if not spec.get("multiple"):
                    raise ValueError("a list for a field that takes one value")
                coerce(spec, ", ".join(str(x) for x in d))
            else:
                coerce(dict(spec, required=False), _text(d), exists=False)
        except ValueError as e:
            out.append(f"userConfig {key}'s default: {e}")
    return out


def _text(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


def coerce(spec: dict, raw: str, exists: bool = True):
    """Blank is unset, "": refused where `required`."""
    raw = str(raw if raw is not None else "")
    if not raw.isprintable():
        raise ValueError("it holds a control character")
    text = raw.strip()
    if not text:
        if spec.get("required"):
            raise ValueError("it is required, and blank is not a value")
        return ""
    t = kind(spec)
    if t == "string" and spec.get("multiple"):
        items = [x.strip() for x in text.split(",") if x.strip()]
        for x in items:
            _in_options(spec, x)
        return items
    if t == "string":
        _in_options(spec, text)
        return text
    if t == "number":
        try:
            n = float(text)
        except ValueError:
            raise ValueError(f"{text!r} is not a number") from None
        if not math.isfinite(n):
            raise ValueError(f"{text!r} is not a number")
        lo, hi = spec.get("min"), spec.get("max")
        if isinstance(lo, (int, float)) and n < lo:
            raise ValueError(f"{text} is under its least, {lo}")
        if isinstance(hi, (int, float)) and n > hi:
            raise ValueError(f"{text} is over its most, {hi}")
        return text
    if t == "boolean":
        low = text.lower()
        if low in _TRUE:
            return "true"
        if low in _FALSE:
            return "false"
        raise ValueError(f"{text!r} is not on or off")
    p = Path(os.path.expanduser(text))
    if exists:
        p = p.resolve()
        if t == "directory" and not p.is_dir():
            raise ValueError(f"{text} is not a folder here")
        if t == "file" and not p.is_file():
            raise ValueError(f"{text} is not a file here")
    return str(p)


def _in_options(spec: dict, value: str) -> None:
    opts = spec.get("options")
    if isinstance(opts, list) and opts and value not in opts:
        raise ValueError(
            f"{value!r} is not one of {', '.join(str(o) for o in opts)}"
        )


def default(spec: dict) -> str:
    """Its `default` as the text a plugin reads, or "" for none."""
    if not isinstance(spec, dict) or "default" not in spec:
        return ""
    if spec.get("sensitive"):
        return ""
    d = spec["default"]
    if isinstance(d, list):
        return ", ".join(str(x) for x in d)
    return _text(d)
