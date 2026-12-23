"""Skins, each at four times of day."""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, fields
from importlib import resources
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Theme:
    name: str
    blurb: str = ""
    # Which of the four times of day this is the skin at.
    light: str = "night"
    # identity
    icon: str = "▢"
    prompt: str = "›"
    # core palette
    primary: str = "#7FB3D5"
    accent: str = "#B8E3F5"
    border: str = "#2C4A5C"
    text: str = "#E8F4F8"
    muted: str = "#5A7A8C"
    # semantic
    ok: str = "#6ED7B0"
    warn: str = "#E8C547"
    error: str = "#E05C5C"
    label: str = "#7FB3D5"
    # roles
    user: str = "#B8E3F5"
    tool: str = "#5A7A8C"
    tool_prefix: str = "│"
    # Our own vocabulary rather than the borrowed ●/○/└ set.
    tool_glyph: str = "⧫"  # a tool call
    result_glyph: str = "⤷"  # its result
    # The ground the theme is fitted to, painted under everything unless
    # `/skin clear`
    ground: str = "#0A141A"
    rim: str = "#3A5566"
    shade: str = "#060C10"
    # The light along a chrome rule: still at its middle, travelling while
    # a call runs (`ui/motion.py`).
    sheen: str = "#958FAA"
    # Code: the highlighter's six roles, fitted to the ground like the rest
    # (`render.syntax_theme`).
    syn_kw: str = "#9B7EC8"
    syn_str: str = "#5F9E86"
    syn_fn: str = "#B79AE0"
    syn_num: str = "#D9A441"
    syn_type: str = "#C9A227"
    syn_comment: str = "#827E82"
    # status bar
    status_bg: str = "#0D1A22"
    status_good: str = "#6ED7B0"
    status_warn: str = "#E8C547"
    status_critical: str = "#E05C5C"
    # completion menu
    completion_bg: str = "#0D1A22"
    completion_current_bg: str = "#1E3A4A"
    completion_meta_bg: str = "#0A141A"
    completion_meta_current_bg: str = "#1E3A4A"
    # diffs
    diff_added: str = "#6ED7B0"
    diff_removed: str = "#E05C5C"
    # Find in the conversation (`ui/find.py`)
    hit: str = "#4B3B2E"
    hit_now: str = "#816336"
    # A changed line's tint and the stronger one under the words that
    # changed in it (`ui/diffview.py`), each fitted so the code's syntax
    # roles
    add_bg: str = "#16302A"
    del_bg: str = "#341A1D"
    add_word: str = "#1F4A3D"
    del_word: str = "#4D2226"
    # glyphs
    bullet: str = "▪"
    # The headless \r spinner (render.Spinner), for child agents and piped
    # output where no human is watching a rule.
    spinner_frames: str = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    # The turn indicator the interactive user actually sees, on the opening
    # rule. STEADY, not animated: the eye of the sigil, open and watching.
    eye: str = "◉"
    # See-through: what lies under a toast's glass, showing through the
    # empty part of its lines (`ui/toasts.py`).
    ghost: str = "#4C4855"
    marks: dict[str, str] = field(default_factory=dict, hash=False)
    # Fitted to the terminal's own background (`ground auto`,
    # `on_terminal`), so the screen paints no ground under it.
    terminal_ground: bool = False

    def tool_mark(self, state: str) -> str:
        """A shape for a tool call's state, not only a colour."""
        return {
            "running": "◍",
            "ok": self.tool_glyph,
            "failed": "✗",
        }.get(state, self.tool_glyph)

    def temp_mark(self, c: float | None) -> str:
        """A shape for the same bands temp_style colours."""
        if c is None or c < 78:
            # Nothing to say.
            return ""
        return "▴" if c >= 85 else "▵"

    def temp_style(self, c: float | None) -> str:
        """Colour a CPU temperature by how close it is to throttling."""
        if c is None:
            return self.muted
        if c >= 85:
            return self.status_critical
        if c >= 78:
            return self.status_warn
        return self.status_good


TIMES = ("night", "dusk", "dawn", "day")

ORDER = (
    "fool",
    "gaslight",
    "ledger",
    "moon",
    "mist",
    "verdigris",
    "tidepool",
    "glacier",
    "porcelain",
    "heather",
    "hearth",
    "bone",
    "lichen",
    "mulberry",
    "fen",
    "clay",
)

DEFAULT = "fool"

# Every hex field of a Theme, in declaration order. Everything that maps a
# theme colour by name reads this one list.
COLOUR_FIELDS: tuple[str, ...] = tuple(
    f.name
    for f in fields(Theme)
    if isinstance(f.default, str) and f.default.startswith("#")
)

# The fields that predate the roles, each derived from the role it always
# meant.
LEGACY = {
    "status_bg": "glass",
    "status_good": "ok",
    "status_warn": "warn",
    "status_critical": "error",
    "completion_bg": "panel",
    "completion_meta_bg": "panel",
    "completion_current_bg": "sel",
    "completion_meta_current_bg": "sel",
    "diff_added": "ok",
    "diff_removed": "error",
    "tool": "muted",
}


def _read(skin: str) -> dict:
    return json.loads(
        (resources.files("yvsai.data") / "themes" / f"{skin}.json").read_text(
            encoding="utf-8"
        )
    )


def make(
    skin: str,
    blurb: str,
    glyphs: dict,
    light: str,
    roles: dict,
    marks: dict | None = None,
    terminal_ground: bool = False,
) -> Theme:
    """A Theme from a skin's glyphs and one time's roles."""
    known = set(COLOUR_FIELDS)
    colours = {k: v for k, v in roles.items() if k in known}
    for name, role in LEGACY.items():
        if role in roles:
            colours[name] = roles[role]
    return Theme(
        name=skin,
        blurb=blurb,
        light=light,
        marks=dict(marks or {}),
        terminal_ground=terminal_ground,
        **glyphs,
        **colours,
    )


_PAYLOADS: dict[str, dict] = {skin: _read(skin) for skin in ORDER}

# The roles a time of day carries, read off the default skin's night: the keys
# a theme file may set.
ROLES: tuple[str, ...] = tuple(sorted(_PAYLOADS[DEFAULT]["times"]["night"]))

_THEMES: dict[tuple[str, str], Theme] = {
    (skin, time): make(skin, p["blurb"], p["glyphs"], time, p["times"][time])
    for skin, p in _PAYLOADS.items()
    for time in TIMES
}

# Each skin at night, keyed by name
SKINS: dict[str, Theme] = {skin: _THEMES[(skin, "night")] for skin in ORDER}


def roles_of(skin: str, light: str) -> dict[str, str]:
    return dict(_PAYLOADS[skin]["times"][light])


# ── themes the user wrote ─────────────────────────────────────────────
# `~/.yvsai/themes/<name>.json`, in one of two shapes.

_USER: dict[str, Theme] = {}
_USER_RECIPES: dict[str, Recipe] = {}
_USER_TIMES: dict[tuple[str, str], Theme] = {}
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
# What makes a file the fitted shape, and the four glyph slots it may set.
_FITTED_KEYS = ("seeds", "glyphs", "marks")
GLYPHS = ("icon", "prompt", "bullet", "tool_prefix")


class UserThemes(dict):
    """`load_user`'s answer: name → the theme as worn when no time is named,
    and `times`, (name, time) → a fitted theme at each time."""

    def __init__(self) -> None:
        super().__init__()
        self.times: dict[tuple[str, str], Theme] = {}
        # name → what a fitted file is fitted from, so it can be fitted
        # again on the terminal's own background (`on_terminal`).
        self.recipes: dict[str, Recipe] = {}


@dataclass(frozen=True)
class Recipe:
    base: str
    seeds: tuple | None
    shared: tuple | None
    blurb: str
    glyphs: tuple
    marks: tuple = ()


def _refusal(colours: dict[str, str]) -> str | None:
    """Why a theme's colours cannot be in force, or None."""
    from yvsai.ui import colourmath as cm

    g, glass = colours["ground"], colours["glass"]
    if cm.contrast(colours["text"], g) < 4.5:
        return "its text is under 4.5:1 on its ground"
    if cm.contrast(colours["muted"], g) < 3.0:
        return "its muted text is under 3:1 on its ground"
    # The approval card is glass, and what is on it is what a user is being
    # asked to approve
    if cm.contrast(colours["text"], glass) < 4.5:
        return "its text is under 4.5:1 on the approval card"
    for role in ("warn", "error", "primary"):
        if cm.contrast(colours[role], glass) < 3.0:
            return f"its {role} is under 3:1 on the approval card"
    return None


def _shown(value) -> str:
    """`value` as a sentence may quote it: a glyph that draws as itself,
    anything else as Python spells it, cut short."""
    if isinstance(value, str) and len(value) == 1 and value.isprintable():
        if not value.isspace():
            return value
    return repr(value)[:24]


def _glyph_problem(g) -> str | None:
    """Why `g` cannot stand in a skin's glyph slot, or None."""
    from yvsai.ui import caps

    why = caps.glyph_problem(g)
    if why:
        return f"{_shown(g)} {why}"
    if g in "[]\\":
        return f"{g} is markup, which the receipt would read as a tag"
    return None


@functools.lru_cache(maxsize=32)
def _fitted(base: str, seeds: tuple, shared: tuple) -> dict[str, dict]:
    """The four times of a recipe, fitted once a process."""
    from yvsai.ui import themefit

    s, sh = dict(seeds), dict(shared)
    return {
        time: themefit.palette(base, time, seeds=s, shared=sh)
        for time in TIMES
    }


def _fit_problem(data: dict, base: str) -> str | None:
    """What in a fitted-shape file cannot be in force, before any fit."""
    from yvsai.ui import themefit

    for key in ("colors", "light"):
        if key in data:
            return (
                f"{key} belongs to a theme of one time, and a file with "
                "seeds, glyphs or marks is fitted at all four"
            )
    seeds = data.get("seeds", {})
    if not isinstance(seeds, dict):
        return "seeds is not an object"
    for role, value in seeds.items():
        if role not in themefit.SEEDS:
            return f"{_shown(role)} is not one of the ten seeds"
        if not isinstance(value, str) or not _HEX.match(value):
            return f"seed {role} is {_shown(value)}, which is not #RRGGBB"
    shared = data.get("shared", {})
    if not isinstance(shared, dict):
        return "shared is not an object"
    for role, wears in shared.items():
        if role not in themefit.MEANINGS:
            return f"shared {_shown(role)} is not a role that can be shared"
        if wears not in themefit.MEANINGS:
            return f"shared {role} is {_shown(wears)}, which is not a role"
    glyphs = data.get("glyphs", {})
    if not isinstance(glyphs, dict):
        return "glyphs is not an object"
    own = _PAYLOADS[base]["glyphs"]
    for slot, g in glyphs.items():
        if slot not in GLYPHS:
            return f"{_shown(slot)} is not one of the four glyphs"
        why = None if g == own.get(slot) else _glyph_problem(g)
        if why is not None:
            return f"glyph {slot}: {why}"
    marks = data.get("marks", {})
    if not isinstance(marks, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in marks.items()
    ):
        return "marks is not an object of names to glyphs"
    return None


def _merged(data: dict, base: str) -> tuple[tuple, tuple]:
    """A fitted file's ten seeds and its sharing, merged with its base, as the
    sorted pairs `_fitted` and `on_terminal` key on."""
    from yvsai.ui import themefit

    given = {k: v.upper() for k, v in data.get("seeds", {}).items()}
    seeds = {k: themefit.SKINS[base][k] for k in themefit.SEEDS}
    seeds.update(given)
    if "shared" in data:
        shared = dict(data["shared"])
    else:
        # The base's sharing, less any role the file seeds a colour of
        # its own for
        own = themefit.SKINS[base]
        shared = {
            k: v
            for k, v in themefit.SHARED.get(base, {}).items()
            if given.get(k, own[k]).upper() == own[k].upper()
        }
    return tuple(sorted(seeds.items())), tuple(sorted(shared.items()))


def from_seeds(
    name: str, data: dict, whose: str = "yours"
) -> tuple[dict[str, Theme], str | None, str]:
    """A file of the fitted shape, as a theme at each time: `(time → Theme, why
    it cannot be in force or None, the base)`."""
    from yvsai.ui import themefit

    base = str(data.get("base", DEFAULT))
    why = None
    if base not in _PAYLOADS or base not in themefit.SKINS:
        why = f"there is no skin called {_shown(base)}"
        base = DEFAULT
    blurb = str(data.get("blurb", f"{whose}, on {base}"))[:45]
    why = why or _fit_problem(data, base)
    fitted = None
    if why is None:
        seeds, shared = _merged(data, base)
        try:
            fitted = _fitted(base, seeds, shared)
        except Exception as e:  # noqa: BLE001
            why = f"its seeds could not be fitted ({type(e).__name__})"
    if fitted is not None:
        for time in TIMES:
            refused = _refusal(fitted[time]) or themefit.meanings_apart(
                fitted[time]
            )
            if refused is not None:
                why = f"at {time} {refused}"
                break
    if why is not None:
        glyphs = _PAYLOADS[base]["glyphs"]
        return (
            {
                t: make(name, blurb, glyphs, t, roles_of(base, t))
                for t in TIMES
            },
            why,
            base,
        )
    glyphs = {**_PAYLOADS[base]["glyphs"], **data.get("glyphs", {})}
    marks = data.get("marks", {})
    return (
        {t: make(name, blurb, glyphs, t, fitted[t], marks) for t in TIMES},
        None,
        base,
    )


def _said(path: Path, base: str, light: str | None, why: str) -> str:
    at = f" at {light}" if light else ""
    return f"theme {path.name}: {why} — using {base}{at} as it is"


def load_user(
    folder: Path, extra: list | None = None
) -> tuple[UserThemes, list[str]]:
    """Every theme file in `folder`, and one sentence for each that is not in
    force as written."""
    themes = UserThemes()
    problems: list[str] = []
    try:
        files = sorted(Path(folder).glob("*.json"))
    except OSError:
        files = []
    for path in files:
        _read_one(path, themes, problems)
    if extra is None:
        try:
            from yvsai import paths
            from yvsai.store.plugins import loaders

            extra = loaders.theme_files(paths.current_scope())
        except Exception:  # noqa: BLE001
            extra = []
    for name, path, pid in extra:
        if name not in themes:
            _read_one(Path(path), themes, problems, fixed=name, pid=pid)
    return themes, problems


def _read_one(
    path: Path,
    themes: UserThemes,
    problems: list[str],
    fixed: str | None = None,
    pid: str = "",
) -> None:
    """One theme file into `themes`, and a sentence into `problems` where it is
    not in force as written."""

    def said(path: Path, base: str, light: str | None, why: str) -> str:
        if not fixed:
            return _said(path, base, light, why)
        at = f" at {light}" if light else ""
        return (
            f"plugin theme {fixed} ({pid}): {why} — using {base}{at} as it is"
        )

    name, base, light = fixed or path.stem, DEFAULT, "night"

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        if fixed or (_NAME.match(name) and name not in SKINS):
            problems.append(
                said(
                    path,
                    base,
                    light,
                    f"is not JSON that reads ({type(e).__name__})",
                )
            )
            themes[name] = make(
                name,
                "",
                _PAYLOADS[base]["glyphs"],
                light,
                roles_of(base, light),
            )
        else:
            problems.append(
                said(
                    path,
                    base,
                    light,
                    "is not JSON that reads, and its name is not one",
                )
            )
        return
    name = fixed or str(data.get("name", name))
    if not fixed and not _NAME.match(name):
        problems.append(
            said(
                path,
                base,
                light,
                f"its name {name!r} is not a plain lowercase name",
            )
        )
        return
    if not fixed and name in SKINS:
        problems.append(
            said(
                path,
                base,
                light,
                f"{name} is a shipped skin and is not replaced",
            )
        )
        return
    whose = f"{pid}'s" if fixed else "yours"
    if any(key in data for key in _FITTED_KEYS):
        times, why, base = from_seeds(name, data, whose)
        if why is not None:
            problems.append(said(path, base, None, why))
        themes[name] = times["night"]
        themes.times.update({(name, t): th for t, th in times.items()})
        if why is None:
            themes.recipes[name] = recipe_of(data, base, times["night"])
        return
    base = str(data.get("base", DEFAULT))
    light = str(data.get("light", "night"))
    why = None
    if base not in _PAYLOADS:
        why = f"there is no skin called {base!r}"
        base = DEFAULT
    if light not in TIMES:
        why = why or f"{light!r} is not a time of day"
        light = "night"
    roles = roles_of(base, light)
    colours = data.get("colors", {})
    if why is None and not isinstance(colours, dict):
        why = "colors is not an object"
    if why is None:
        for role, value in colours.items():
            if role not in ROLES:
                why = f"{role!r} is not a role a theme has"
                break
            if not isinstance(value, str) or not _HEX.match(value):
                why = f"{role} is {value!r}, which is not #RRGGBB"
                break
    if why is None:
        mixed = {**roles, **{k: v.upper() for k, v in colours.items()}}
        from yvsai.ui import themefit

        why = _refusal(mixed) or themefit.meanings_apart(mixed)
        if why is None:
            roles = mixed
    if why is not None:
        problems.append(said(path, base, light, why))
    blurb = str(data.get("blurb", f"{whose}, on {base} at {light}"))[:45]
    themes[name] = make(name, blurb, _PAYLOADS[base]["glyphs"], light, roles)


def set_user(themes: dict[str, Theme]) -> None:
    """Put `load_user`'s answer in force."""
    global _USER, _USER_TIMES, _USER_RECIPES
    _USER = dict(themes)
    _USER_TIMES = {
        key: th
        for key, th in getattr(themes, "times", {}).items()
        if key[0] in _USER
    }
    _USER_RECIPES = {
        name: r
        for name, r in getattr(themes, "recipes", {}).items()
        if name in _USER
    }


def user_names() -> list[str]:
    return list(_USER)


def fitted(name: str) -> bool:
    """Picking one at a time saves the time; a theme of one time has only its
    own."""
    if name in _USER:
        return (name, "night") in _USER_TIMES
    return name in SKINS


def user_themes() -> list[Theme]:
    out = []
    for name, th in _USER.items():
        if fitted(name):
            out += [_USER_TIMES[(name, t)] for t in TIMES]
        else:
            out.append(th)
    return out


def recipe(name: str) -> Recipe | None:
    """What `name` is fitted from, or None: a theme of one time, a file whose
    fit was refused and a name that is no theme have none."""
    if name in _USER:
        return _USER_RECIPES.get(name)
    if name in SKINS:
        p = _PAYLOADS[name]
        return Recipe(name, None, None, p["blurb"], tuple(p["glyphs"].items()))
    return None


def recipe_of(data: dict, base: str, night: Theme) -> Recipe:
    """What a file of seeds is fitted from, beside the theme `from_seeds` made
    of it: the loader's, and `skin_make`'s for a look not yet written, so the
    card's preview is fitted as the file will be."""
    seeds, shared = _merged(data, base)
    return Recipe(
        base,
        seeds,
        shared,
        night.blurb,
        tuple((g, getattr(night, g)) for g in GLYPHS),
        tuple(sorted(night.marks.items())),
    )


def on_terminal(name: str, ground: str) -> tuple[Theme | None, str | None]:
    """`name` fitted to the terminal's own background `ground`, at that
    colour's time of day."""
    r = recipe(name)
    if r is None:
        if name in _USER:
            return None, "a theme of one time has no seeds to fit"
        return None, "no theme has that name"
    return fit_recipe(name, r, ground)


def fit_recipe(
    name: str, r: Recipe, ground: str
) -> tuple[Theme | None, str | None]:
    """`r` fitted under `name` to the terminal's `ground`, as `on_terminal`
    fits a theme it finds by name."""
    from yvsai.ui import termfit

    seeds = None if r.seeds is None else dict(r.seeds)
    shared = None if r.shared is None else dict(r.shared)
    roles, why = termfit.fit(r.base, ground, seeds, shared)
    if roles is None:
        return None, why
    from yvsai.ui import themefit

    th = make(
        name,
        r.blurb,
        dict(r.glyphs),
        themefit.time_of(ground),
        roles,
        dict(r.marks),
        terminal_ground=True,
    )
    return th, None


def get(name: str, light: str = "night") -> Theme:
    """A skin at a time of day, or a theme the user wrote; an unknown name or
    time falls back to the default skin at night rather than raising, since
    this is read at boot."""
    th = _USER_TIMES.get((name, light))
    if th is not None:
        return th
    if name in _USER:
        return _USER[name]
    th = _THEMES.get((name, light))
    if th is None:
        th = _THEMES.get((name, "night")) or _THEMES[(DEFAULT, "night")]
    return th


def all_themes() -> list[Theme]:
    return [_THEMES[(skin, time)] for skin in ORDER for time in TIMES]


def names() -> Iterator[str]:
    return iter(SKINS)


def prompt_toolkit_style(t: Theme) -> dict[str, str]:
    """Skin → prompt_toolkit style dict."""
    return {
        "prompt": f"{t.accent} bold",
        "completion-menu": f"bg:{t.completion_bg} {t.text}",
        "completion-menu.completion": f"bg:{t.completion_bg} {t.text}",
        "completion-menu.completion.current": f"bg:{t.completion_current_bg} {t.accent} bold",
        "completion-menu.meta.completion": f"bg:{t.completion_meta_bg} {t.muted}",
        "completion-menu.meta.completion.current": f"bg:{t.completion_meta_current_bg} {t.label}",
        "auto-suggestion": t.muted,
        # The plan strip above the composer.
        "plan": t.text,
        "plan.mark": f"{t.accent} bold",
        "plan.dim": t.muted,
    }


# Context pressure as a shape.
_CTX_MARKS = "⠄⠆⠖⠶⠿"


def ctx_mark(pct: int) -> str:
    """Monotonic by construction: a fuller window must never read as emptier
    than a less full one."""
    p = max(0, min(100, int(pct)))
    return _CTX_MARKS[min(len(_CTX_MARKS) - 1, p * len(_CTX_MARKS) // 100)]
