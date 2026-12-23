"""The slate's corners, and the rules they cap."""

from __future__ import annotations

import os
from collections.abc import Mapping

from yvsai.ui.render import visible_len

_CHEVRON = ("◤", "◥", "◣", "◢")
_RAIL_UNICODE, _RAIL_ASCII = "│", "|"
# Deliberately plain.
_ASCII = ("+", "+", "+", "+")

CAPS: tuple[str, str, str, str] = _CHEVRON
# The side of a box, when something wants four edges rather than two. The
# composer uses caps and rules alone.
RAIL: str = _RAIL_UNICODE


# Every mark this program draws, with its ASCII form.
MARKS: dict[str, tuple[str, str]] = {
    # the band
    "running": ("◍", "o"),
    "done": ("⧫", "*"),
    "done_alt": ("◆", "*"),
    "failed": ("✗", "x"),
    "ok": ("✓", "+"),
    "warn": ("⚠", "!"),
    "think": ("✵", "~"),
    "more": ("⋯", "="),
    "result": ("⤷", ">"),
    "long": ("⧗", "T"),
    "opinion": ("⟐", "@"),
    "blocked": ("⊘", "0"),
    # an agent waiting, on the agent board
    "waiting": ("◷", "w"),
    "gutter": ("┆", ":"),
    "set_aside": ("↺", "<"),
    # a step of the feed (`ui/steps.py`): the call in flight under its live
    # row, and an opened step's head
    "step_call": ("↳", ">"),
    "step_open": ("⌄", "v"),
    # chrome
    "prompt": ("❯", ">"),
    "fence": ("⛨", "#"),
    "peers": ("⌾", "&"),
    "rail": ("│", "|"),
    "rule_heavy": ("━", "="),
    "rule": ("─", "-"),
    "box_h": ("═", "="),
    "box_v": ("║", "|"),
    "cap_tl": ("◤", "+"),
    "cap_tr": ("◥", "+"),
    "cap_bl": ("◣", "+"),
    "cap_br": ("◢", "+"),
    "corner_tl": ("┌", "+"),
    "corner_tr": ("┐", "+"),
    "corner_bl": ("└", "+"),
    "corner_br": ("┘", "+"),
    "round_tl": ("╭", "+"),
    "round_tr": ("╮", "+"),
    "round_bl": ("╰", "+"),
    "round_br": ("╯", "+"),
    "dbl_tl": ("╔", "+"),
    "dbl_tr": ("╗", "+"),
    "dbl_bl": ("╚", "+"),
    "dbl_br": ("╝", "+"),
    "tee": ("┬", "+"),
    "stub_l": ("╶", "-"),
    "stub_r": ("╴", "-"),
    # context pressure, five bands of rising density
    "ctx_0": ("⠄", "."),
    "ctx_1": ("⠆", ":"),
    "ctx_2": ("⠖", "="),
    "ctx_3": ("⠶", "#"),
    "ctx_4": ("⠿", "@"),
    # the spinner, one revolution
    "spin_0": ("⠋", "|"),
    "spin_1": ("⠙", "/"),
    "spin_2": ("⠹", "-"),
    "spin_3": ("⠸", "\\"),
    "spin_4": ("⠼", "|"),
    "spin_5": ("⠴", "/"),
    "spin_6": ("⠦", "-"),
    "spin_7": ("⠧", "\\"),
    "spin_8": ("⠇", "|"),
    "spin_9": ("⠏", "/"),
    # temperature and pickers
    "temp_warm": ("△", "^"),
    "temp_hot": ("▲", "A"),
    "temp_up": ("▴", "A"),
    "temp_small": ("▵", "^"),
    "pick": ("▸", ">"),
    "pick_alt": ("▹", ">"),
    "tick": ("▪", "*"),
    "untick": ("▫", "-"),
    # a question card's tab with no answer yet; its answered tab is "ok"
    "unanswered": ("☐", "-"),
    "box_empty": ("▢", "["),
    "box_tall": ("▯", "["),
    "radio_on": ("●", "*"),
    "radio_off": ("○", "o"),
    "eye": ("◉", "@"),
    "bullet": ("•", "*"),
    "small": ("◦", "o"),
    "diamond_small": ("⬦", "o"),
    "diamond_fill": ("⬩", "*"),
    "hex": ("⬢", "O"),
    "star4": ("❖", "*"),
    "star6": ("✷", "*"),
    "star_fill": ("✦", "*"),
    # a settings change on the rail (`ui/setrow.py`)
    "gear": ("⚙", "%"),
    "lozenge": ("◈", "o"),
    "half_r": ("◗", ")"),
    "arc_tl": ("◜", "+"),
    "arc_tr": ("◝", "+"),
    "arc_br": ("◞", "+"),
    "arc_bl": ("◟", "+"),
    "ring": ("◎", "o"),
    "octagon": ("⎔", "O"),
    "benzene": ("⌬", "O"),
    "hash": ("⌗", "#"),
    "house": ("⌂", "^"),
    "swap": ("⇄", "="),
    # the side column and the corner's toasts (`ui/sidebar.py`,
    # `ui/toasts.py`)
    "todo": ("☰", "="),
    "asleep": ("◌", "o"),
    "branch": ("├", "+"),
    "page": ("✎", "/"),
    # the side column's Git row and the compaction line on its Window bar
    "git": ("⎇", "Y"),
    "line_at": ("┊", "|"),
    "clock": ("◷", "@"),
    "copy": ("⧉", "#"),
    "key": ("🔑", "k"),
    # push-to-talk, in the composer while it records (`ui/voicebar.py`)
    "mic": ("🎤", "m"),
    # a workflow run: its section, its strip mark and the count under the
    # composer
    "fanout": ("⇶", ">"),
    "sparkle_a": ("⟢", "*"),
    "sparkle_b": ("⟠", "*"),
    # arrows and quotes
    "up": ("↑", "^"),
    "down": ("↓", "v"),
    "right": ("→", ">"),
    "left": ("←", "<"),
    "enter": ("⏎", "<"),
    "angle_l": ("‹", "<"),
    "angle_r": ("›", ">"),
    "guillemet": ("»", ">"),
    # punctuation the chrome uses between words
    "ellipsis": ("…", "."),
    "dot": ("·", "-"),
    "dash": ("—", "-"),
    "en_dash": ("–", "-"),
    "minus": ("−", "-"),
    # the reload row (`core/livereload.py`)
    "reload": ("↻", "@"),
    "open": ("↗", "/"),
    "times": ("×", "x"),
    "degree": ("°", "o"),
    "sup1": ("¹", "1"),
    # the wordmark and the sigil
    "block": ("█", "#"),
    # a sparkline's levels, low to high (`ui/codeblock.py`); the eighth is
    # the wordmark's full block above
    "spark_1": ("▁", "_"),
    "spark_2": ("▂", "."),
    "spark_3": ("▃", ","),
    "spark_4": ("▄", "-"),
    "spark_5": ("▅", "="),
    "spark_6": ("▆", "+"),
    "spark_7": ("▇", "*"),
    "shade_dark": ("▓", "%"),
    "shade_mid": ("▒", "+"),
    "shade_light": ("░", "."),
    "half_left": ("▐", "|"),
    "eighth": ("▎", "|"),
}

# The sigil is braille art and a table entry per cell would be a table nobody
# reads.
_RAMP = " .:-=+*#%@"
_BRAILLE = {
    cp: _RAMP[min(bin(cp - 0x2800).count("1"), len(_RAMP) - 1)]
    for cp in range(0x2800, 0x2900)
}
_TABLE = str.maketrans({**_BRAILLE, **{u: a for u, a in MARKS.values()}})

ASCII_ON = False


_LINES = (0x2500, 0x257F)  # Box Drawing
_CELLS = (0x2580, 0x259F)  # Block Elements
_DOTS = (0x2800, 0x28FF)  # Braille Patterns
# Typography, not icons: an em dash, a middle dot, an arrow, a times sign or a
# degree sign is in every answer and formula the door draws
_WRITING = frozenset(
    "bullet up down right left open angle_l angle_r guillemet ellipsis "
    "dot dash en_dash minus times degree sup1".split()
)


def _fixed_why(name: str, glyph: str) -> str | None:
    """The one word `/skin icons` gives a mark no map may change, or None for a
    mark that may be changed."""
    from rich.cells import cell_len

    cp = ord(glyph)
    if _LINES[0] <= cp <= _LINES[1]:
        return "lines"
    if _CELLS[0] <= cp <= _CELLS[1]:
        return "cells"
    if _DOTS[0] <= cp <= _DOTS[1]:
        return "dots"
    if name == "temp_hot":
        return "arrowhead"
    if name in _WRITING:
        return "writing"
    if cell_len(glyph) != 1:
        return "wide"
    return None


FIXED: dict[str, str] = {
    n: why for n, (u, _a) in MARKS.items() if (why := _fixed_why(n, u))
}
# What a refusal of each says.
FIXED_SAID = {
    "lines": "draws tables, code frames and flowcharts as well",
    "cells": "is a picture's cell, a bar or the wordmark as well",
    "dots": "is a dot of the sigil as well",
    "arrowhead": "is a flowchart's arrowhead as well",
    "writing": "is in the prose and formulas the screen draws as well",
    "wide": (
        "is two cells wide, and a one-cell glyph there would move every "
        "cell after it"
    ),
}
# The names a map may use, with their defaults.
ICONS: dict[str, str] = {
    n: u for n, (u, _a) in MARKS.items() if n not in FIXED
}
# Who holds each default glyph.
_HOLDERS: dict[str, list[str]] = {}
_FORMS: dict[str, list[str]] = {}
for _n, (_u, _a) in MARKS.items():
    _HOLDERS.setdefault(_u, []).append(_n)
    _FORMS.setdefault(_a, []).append(_n)
del _n, _u, _a

_MARKS_ON: dict[str, str] = {}
_MARK_TABLE: dict[int, str] | None = None
# What the door applies to every write: the fallback's table while it is on,
# else the map's, else nothing.
_DOOR: dict[int, str] | None = None


def asciify(text: str) -> str:
    """`text` with every mark in its ASCII form, when the fallback is on."""
    if not ASCII_ON:
        return text
    return str(text).translate(_TABLE)


def door(text: str) -> str:
    """`text` as the output door draws it: every mark in its ASCII form under
    the fallback, else in the skin's chosen glyph, else as written."""
    t = _DOOR
    return text if t is None else str(text).translate(t)


class MarkOutput:
    """A prompt_toolkit Output that translates on the way out."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def write(self, data: str) -> None:
        t = _DOOR
        self._inner.write(data if t is None else data.translate(t))

    def write_raw(self, data: str) -> None:
        t = _DOOR
        self._inner.write_raw(data if t is None else data.translate(t))


def mark_output(inner):
    """The screen's output door around `inner`."""
    return MarkOutput(inner)


def _install() -> None:
    global _DOOR
    _DOOR = _TABLE if ASCII_ON else _MARK_TABLE
    # rich's side of the boundary. Imported here: render is what caps
    # imports visible_len from, and a module-level import back would close
    # the cycle.
    from yvsai.ui import render

    render.set_translate(
        asciify if ASCII_ON else None,
        leaving=door if _DOOR is not None else None,
    )


def set_ascii(on: bool) -> None:
    """Swap the whole set."""
    global CAPS, RAIL, ASCII_ON
    CAPS = _ASCII if on else _CHEVRON
    RAIL = _RAIL_ASCII if on else _RAIL_UNICODE
    ASCII_ON = bool(on)
    _install()


def shown(value, cut: int = 24) -> str:
    """`value` as a refusal may name it: every character a terminal would act
    on or draw as nothing given as `U+XXXX`, and cut."""
    import unicodedata

    if not isinstance(value, str):
        return f"a {type(value).__name__}"
    out = []
    for c in value[:cut]:
        if c == " " or (
            c.isprintable() and unicodedata.category(c)[0] not in "CZM"
        ):
            out.append(c)
        else:
            out.append(f"U+{ord(c):04X}")
    more = "…" if len(value) > cut else ""
    return "".join(out) + more


def glyph_problem(g) -> str | None:
    """Why `g` cannot stand for a mark, or None where it can."""
    import unicodedata

    if not isinstance(g, str):
        return "is not text"
    if not g:
        return "is empty"
    if len(g) != 1:
        return f"is {len(g)} characters; a mark is one"
    cat = unicodedata.category(g)
    if cat in ("Cc", "Cf"):
        return "is a control or format character"
    if g.isspace() or cat.startswith("Z"):
        return "is a space"
    if not g.isprintable():
        return "is not printable"
    from prompt_toolkit.utils import get_cwidth
    from rich.cells import cell_len

    rich_w, ptk_w = cell_len(g), get_cwidth(g)
    if rich_w != 1 or ptk_w != 1:
        w = rich_w if rich_w != 1 else ptk_w
        return f"is {w} cells wide; a mark is one"
    if unicodedata.east_asian_width(g) == "A":
        return (
            "is ambiguous width: one cell on most terminals and two on "
            "one set for East Asian text"
        )
    return None


def set_marks(mapping) -> list[str]:
    """Wear `mapping` in place of the whole custom map, and say one sentence
    for each entry refused."""
    global _MARKS_ON, _MARK_TABLE
    chosen, said = _choose(mapping)
    _MARKS_ON = chosen
    table = {MARKS[n][0]: g for n, g in chosen.items()}
    table = str.maketrans(table) if table else None
    if table != _MARK_TABLE:
        _MARK_TABLE = table
        _install()
    return said


def check_marks(mapping) -> list[str]:
    """What `set_marks` would say of `mapping`, with nothing worn."""
    return _choose(mapping)[1]


def _choose(mapping) -> tuple[dict[str, str], list[str]]:
    """The entries of `mapping` that may be worn, and a sentence for each one
    that may not."""
    import difflib

    said: list[str] = []
    chosen: dict[str, str] = {}  # name -> glyph
    by_glyph: dict[str, str] = {}  # glyph -> the name that chose it
    if not isinstance(mapping, Mapping):
        said.append(
            f"the icon map is {shown(mapping)}, not a table of mark "
            "names to glyphs; every mark keeps its own"
        )
        mapping = {}
    for name, glyph in mapping.items():
        who = shown(name)
        if not isinstance(name, str) or name not in MARKS:
            near = (
                difflib.get_close_matches(name, list(ICONS), n=1)
                if isinstance(name, str)
                else []
            )
            hint = f" — did you mean {near[0]}?" if near else ""
            said.append(f"no mark called {who}{hint}")
            continue
        default = MARKS[name][0]
        if name in FIXED:
            said.append(
                f"{who} cannot be changed: its {default} "
                f"{FIXED_SAID[FIXED[name]]}"
            )
            continue
        if glyph == default:
            continue
        problem = glyph_problem(glyph)
        if problem:
            said.append(f"{who}: {shown(glyph)} {problem}")
            continue
        if glyph in _HOLDERS:
            said.append(
                f"{who}: {glyph} is already the mark for "
                f"{_HOLDERS[glyph][0]}, so the two would read as one"
            )
            continue
        if glyph in _FORMS:
            said.append(
                f"{who}: {glyph} is the ASCII form of {_FORMS[glyph][0]}, "
                "so the two would read as one"
            )
            continue
        mate = next(
            (n for n in _HOLDERS[default] if n != name and n in chosen),
            None,
        )
        if mate is not None and chosen[mate] != glyph:
            said.append(
                f"{who}: {name} and {mate} are one character on screen, "
                f"{default}, and {mate} already chose {chosen[mate]}"
            )
            continue
        if mate is None and glyph in by_glyph:
            said.append(
                f"{who}: {glyph} is already the glyph chosen for "
                f"{by_glyph[glyph]}, so the two would read as one"
            )
            continue
        chosen[name] = glyph
        by_glyph.setdefault(glyph, name)
    return chosen, said


def marks() -> dict[str, str]:
    return dict(_MARKS_ON)


def glyph_now(name: str) -> str:
    uni, asc = MARKS[name]
    if ASCII_ON:
        return asc
    if _MARK_TABLE is not None:
        return uni.translate(_MARK_TABLE)
    return uni


def rule(
    left: str,
    label: str,
    fill: str,
    right: str,
    cols: int,
    extra: str = "",
) -> str:
    """A capped rule of exactly `cols` cells."""
    head = f"{left}{fill} {label} " if label else f"{left}{fill}"
    tail = f" {extra} {fill}{right}" if extra else f"{fill}{right}"
    room = cols - visible_len(head) - visible_len(tail)
    if room < 0:
        # No room for the label. Keep the shape and the count; the
        # label names a thing you can also see, and the caps are what
        # say this is a rule at all.
        head = f"{left}{fill}"
        room = cols - visible_len(head) - visible_len(tail)
    if room < 0:
        # Not even that. Fall back to a bare fill of the right length.
        return (fill * cols)[:cols] if cols > 0 else ""
    return head + fill * room + tail


def detect(env: Mapping[str, str] | None = None) -> bool:
    """Should the ASCII set be used?"""
    e = os.environ if env is None else env
    if "YVSAI_ASCII" in e:
        return True
    if (e.get("TERM") or "").lower() == "dumb":
        return True
    enc = f"{e.get('LC_ALL') or ''}{e.get('LC_CTYPE') or ''}{e.get('LANG') or ''}"
    return bool(enc) and "utf" not in enc.lower()


def probe(env: Mapping[str, str] | None = None) -> None:
    """Set the caps for this environment."""
    set_ascii(detect(env))
