"""A model's own launch line: pasted once, kept, and used at every load."""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any

from yvsai import paths
from yvsai.core.params import ALL, SERVER

# Flags a pasted line may not carry, by every spelling.
OWNED = frozenset(
    {
        "--port",
        "--host",
        "--api-key",
        "--api-key-file",
        "--alias",
        "-a",
        "--ssl-key-file",
        "--ssl-cert-file",
        "--path",
        "--api-prefix",
    }
)

# Always sent by `build_argv`, so keeping it would send it twice.
DROPPED = frozenset({"--jinja"})

# Whose line it is, never a setting.
_MODEL = frozenset({"-m", "--model"})

# llama-server's long spellings of the flags `core/params` declares by their
# short one. Read off `llama-server --help` (v1.1.1).
_LONG = {
    "--ctx-size": "-c",
    "--gpu-layers": "-ngl",
    "--n-gpu-layers": "-ngl",
    "--n-cpu-moe": "-ncmoe",
    "--cpu-moe": "-ncmoe",
    "--threads": "-t",
    "--parallel": "-np",
    "--flash-attn": "-fa",
    "--cache-type-k": "-ctk",
    "--cache-type-v": "-ctv",
    "--no-kv-offload": "-nkvo",
    "--ubatch-size": "-ub",
    "--batch-size": "-b",
    "--model-draft": "-md",
}

# A switch that may stand with no value, and what it then means.
_BARE = {"flash_attn": "on"}

# How long a line and one word of it may be, and how many extra words a launch
# carries: a paste, not a file.
LINE_CHARS = 4_000
WORD_CHARS = 1_000
EXTRA_MAX = 64

_NUMBER = re.compile(r"^-\d")


class Refused(ValueError):
    """A line that cannot be kept, with the sentence that says why."""


@dataclass
class Flags:
    settings: dict[str, Any] = field(default_factory=dict)
    extra: list[str] = field(default_factory=list)
    model: str = ""  # the `-m` path, home spelled out, or ""
    line: str = ""


def _by_flag() -> dict[str, Any]:
    """Every flag this program has a parameter for, by its spelling."""
    out = {}
    for p in ALL.values():
        if p.kind == SERVER and p.flag and p.flag not in OWNED:
            out[p.flag] = p
    for long, short in _LONG.items():
        if short in out:
            out[long] = out[short]
    return out


def _is_flag(word: str) -> bool:
    return word.startswith("-") and not _NUMBER.match(word)


def _words(line: str) -> list[str]:
    text = str(line or "")
    if len(text) > LINE_CHARS:
        raise Refused(
            f"that is {len(text):,} characters; a launch line is at most "
            f"{LINE_CHARS:,}"
        )
    # A backslash at a line's end is the shell's "and on the next line".
    text = re.sub(r"\\[ \t]*\r?\n", " ", text).replace("\n", " ")
    try:
        words = shlex.split(text)
    except ValueError:
        raise Refused(
            "a quote in that line is never closed, so it cannot be read"
        ) from None
    for w in words:
        if len(w) > WORD_CHARS or not w.isprintable():
            raise Refused(
                "a word in that line is not printable text, or is too "
                "long to be a flag"
            )
    if words and not words[0].startswith("-"):
        if os.path.basename(words[0]).startswith("llama-server"):
            words = words[1:]
    return words


def parse(line: str) -> Flags:
    """Read a pasted `llama-server` line."""
    known = _by_flag()
    words = _words(line)
    out = Flags()
    kept: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if not _is_flag(w):
            raise Refused(
                f"`{w[:60]}` is not a flag — every word of a launch line "
                f"is a flag or the value after one"
            )
        if w in OWNED:
            raise Refused(
                f"{w} is not yours to set here: this program picks the "
                f"address, the key and the name its own client uses, and "
                f"a server started on another could not be reached"
            )
        value = None
        if i < len(words) and not _is_flag(words[i]):
            value = words[i]
        if w in _MODEL:
            if value is None:
                raise Refused(f"{w} needs the model's path after it")
            i += 1
            out.model = os.path.abspath(os.path.expanduser(value))
            continue
        if w in DROPPED:
            continue
        p = known.get(w)
        if p is None:
            out.extra.append(w)
            kept.append(w)
            while i < len(words) and not _is_flag(words[i]):
                out.extra.append(words[i])
                kept.append(shlex.quote(words[i]))
                i += 1
            if len(out.extra) > EXTRA_MAX:
                raise Refused(
                    f"more than {EXTRA_MAX} words this program has no "
                    f"setting for"
                )
            continue
        if p.type is bool:
            out.settings[p.name] = True
            kept.append(w)
            continue
        if value is None:
            if p.name in _BARE:
                out.settings[p.name] = _BARE[p.name]
                kept.append(w)
                continue
            raise Refused(f"{w} needs a value after it")
        i += 1
        try:
            out.settings[p.name] = p.coerce(value)
        except Exception as e:  # noqa: BLE001
            raise Refused(f"{w}: {e}") from None
        kept += [w, shlex.quote(value)]
    if not out.settings and not out.extra:
        raise Refused(
            "there is no flag in that to keep — paste the llama-server "
            "line, e.g. -ngl 99 -ncmoe 37 -c 8192 -t 8"
        )
    out.line = " ".join(kept)
    return out


def _read() -> dict:
    try:
        f = paths.model_flags_file()
        if not f.is_file() or f.stat().st_size > 1_000_000:
            return {}
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    f = paths.model_flags_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, f)


def get(name: str) -> Flags | None:
    """The line kept for this model, read through `parse` again, or None."""
    row = _read().get(str(name))
    if not isinstance(row, dict) or not isinstance(row.get("line"), str):
        return None
    try:
        return parse(row["line"])
    except Refused:
        return None


def save(name: str, line: str) -> Flags:
    """Keep `line` for the model `name`."""
    got = parse(line)
    data = _read()
    # The settings and the extra words are written beside the line for
    # whoever opens the file; `get` reads the line.
    data[str(name)] = {
        "line": got.line,
        "settings": got.settings,
        "extra": got.extra,
    }
    _write(data)
    return got


def clear(name: str) -> bool:
    data = _read()
    if str(name) not in data:
        return False
    del data[str(name)]
    _write(data)
    return True


# The settings that place layers by hand, sent only under `manual`.
_PLACES = ("n_gpu_layers", "n_cpu_moe")


def apply(settings: dict, name: str) -> bool:
    """Lay the model's kept line over `settings`."""
    got = get(name)
    if got is None:
        settings.pop("_extra_args", None)
        if "_offload_before" in settings:
            settings["offload_strategy"] = settings.pop("_offload_before")
        return False
    settings.update(got.settings)
    if got.extra:
        settings["_extra_args"] = list(got.extra)
    else:
        settings.pop("_extra_args", None)
    if any(k in got.settings for k in _PLACES):
        now = str(settings.get("offload_strategy", "adaptive"))
        if now != "manual":
            settings.setdefault("_offload_before", now)
            settings["offload_strategy"] = "manual"
    return True


def extra_args(settings: dict, refused=()) -> list[str]:
    """The extra words for a launch, held again where they are used:
    `_extra_args` rides the settings, which a file holds."""
    raw = settings.get("_extra_args")
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    skip = False
    for w in raw[:EXTRA_MAX]:
        if not isinstance(w, str) or not w.isprintable():
            skip = True
            continue
        if _is_flag(w):
            skip = w in OWNED or w in refused or w in _MODEL
            if skip:
                continue
        elif skip:
            continue
        out.append(w)
    return out
