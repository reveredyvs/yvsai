"""The fitter: seed colours in, every role at four times of day out."""

from __future__ import annotations

from yvsai.ui import colourmath as cm
from yvsai.ui import termbg

SKINS = {
    "fool": dict(
        blurb="spirit-light over soot · the divination",
        glyphs=dict(icon="✷", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#C9A227",
        accent="#9B7EC8",
        label="#B79AE0",
        text="#DCD6C8",
        user="#EFE8FF",
        ok="#5F9E86",
        warn="#D9A441",
        error="#B33A3A",
        border="#453E5C",
        ground="#12101C",
    ),
    "gaslight": dict(
        blurb="one lamp, one hue — brass on soot",
        glyphs=dict(icon="⬦", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#E29E48",
        accent="#C9A227",
        label="#E29E48",
        text="#DCD6C8",
        user="#F7ECD4",
        ok="#5F9E86",
        warn="#E29E48",
        error="#B33A3A",
        border="#4A3F2A",
        ground="#14110C",
    ),
    "ledger": dict(
        blurb="iron gall on aged paper, after dark",
        glyphs=dict(icon="❖", prompt="›", bullet="⬩", tool_prefix="┆"),
        primary="#D8B45E",
        accent="#B8894A",
        label="#D8B45E",
        text="#E3D9C4",
        user="#F4E8D2",
        ok="#7E9B5E",
        warn="#D8B45E",
        error="#A8452F",
        border="#54452F",
        ground="#1D1710",
    ),
    "moon": dict(
        blurb="crimson moon over an indigo Backlund",
        glyphs=dict(icon="◗", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#D8A0AC",
        accent="#8FA8D8",
        label="#8FA8D8",
        text="#D5D8E6",
        user="#E8EEFC",
        ok="#63A08C",
        warn="#D9A441",
        error="#C4566B",
        border="#3B3F63",
        ground="#111427",
    ),
    "mist": dict(
        blurb="hue only where it means something",
        glyphs=dict(icon="▯", prompt="›", bullet="▪", tool_prefix="┆"),
        primary="#CFCFD8",
        accent="#A8A8C0",
        label="#A8A8C0",
        text="#D8D8DC",
        user="#EFEFF4",
        ok="#6E9E86",
        warn="#C8A24E",
        error="#B8555A",
        border="#3E3E46",
        ground="#18181C",
    ),
    "verdigris": dict(
        blurb="oxidised brass on deep teal",
        glyphs=dict(icon="⬢", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#7FD4B4",
        accent="#C9A227",
        label="#C9A227",
        text="#D6DED8",
        user="#E6F4EC",
        ok="#67B49C",
        warn="#D9A441",
        error="#C05A4A",
        border="#2F5049",
        ground="#0E1A17",
    ),
    "tidepool": dict(
        blurb="cold clear water over wet slate",
        # The research's ∿ is not in DejaVu Sans Mono, the fallback a
        # Linux terminal reaches for; three swells are.
        glyphs=dict(icon="≋", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#6CC3D4",
        accent="#CCAC83",
        label="#CCAC83",
        text="#D4DEE2",
        user="#E8F4F8",
        ok="#7FD0A0",
        warn="#D9A864",
        error="#C0504E",
        border="#2C4A55",
        ground="#0E1A20",
    ),
    "glacier": dict(
        blurb="pale ice, no loud colour at all",
        glyphs=dict(icon="✧", prompt="›", bullet="▪", tool_prefix="┆"),
        primary="#98BCE0",
        accent="#B0AEDC",
        label="#98BCE0",
        text="#D9DEE3",
        user="#EDF2F6",
        ok="#7FCBA8",
        warn="#C9A76A",
        error="#BE5A58",
        border="#363F48",
        ground="#13181D",
    ),
    "porcelain": dict(
        blurb="cobalt glaze on a cool white ware",
        glyphs=dict(icon="◍", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#929EF6",
        accent="#D2A58E",
        label="#D2A58E",
        text="#D6DAE6",
        user="#EAEEFA",
        ok="#7FCDB0",
        warn="#D6A95F",
        error="#C0506A",
        border="#34406A",
        ground="#10131F",
    ),
    "heather": dict(
        blurb="moorland lavender in low light",
        glyphs=dict(icon="✢", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#BE9FE2",
        accent="#D8A8B6",
        label="#D8A8B6",
        text="#DAD6E4",
        user="#F0EAFA",
        ok="#7FCBA8",
        warn="#D3A862",
        error="#C2506A",
        border="#41395E",
        ground="#16121F",
    ),
    "hearth": dict(
        blurb="banked coals, the blue taken out",
        glyphs=dict(icon="◒", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#EBA586",
        accent="#D4B05A",
        label="#D4B05A",
        text="#E2D3C2",
        user="#F6EADB",
        ok="#62C2A6",
        warn="#D4B05A",
        error="#B8405A",
        border="#4D3A2E",
        ground="#1A1210",
    ),
    "bone": dict(
        blurb="bleached ivory, soft as lamp-smoke",
        glyphs=dict(icon="▫", prompt="›", bullet="▪", tool_prefix="┆"),
        primary="#C2B08F",
        accent="#B7B2BE",
        label="#C2B08F",
        text="#DCD6CA",
        user="#F1ECE0",
        ok="#7DB08A",
        warn="#C7A663",
        error="#B9604F",
        border="#443F36",
        ground="#1A1816",
    ),
    "lichen": dict(
        blurb="pale green growth on dark stone",
        glyphs=dict(icon="❋", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#C6D58A",
        accent="#D4A98A",
        label="#D4A98A",
        text="#D8DCCB",
        # The research's #EEF2E0 with a quarter of its chroma off.
        user="#EEF1E4",
        ok="#70C0A4",
        warn="#D2A95E",
        error="#C25A52",
        border="#3A4530",
        ground="#12150F",
    ),
    "mulberry": dict(
        blurb="stained fingers, ink-dark fruit",
        glyphs=dict(icon="❂", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#D08DC6",
        accent="#D8B48C",
        label="#D8B48C",
        text="#E0D4DC",
        user="#F7E8F2",
        ok="#7BCBA6",
        warn="#D4A862",
        error="#C05050",
        border="#4C3248",
        ground="#1A1118",
    ),
    "fen": dict(
        blurb="reed-water and slate, nothing bright",
        glyphs=dict(icon="≃", prompt="›", bullet="▪", tool_prefix="┆"),
        primary="#4FA6A6",
        accent="#C49A9A",
        label="#C49A9A",
        text="#D3DDDA",
        user="#E6F2EF",
        ok="#8FC77E",
        warn="#C49A9A",
        error="#C0584F",
        border="#2E4745",
        ground="#0F1914",
    ),
    "clay": dict(
        blurb="dusty rose-brown, kiln-warm and quiet",
        glyphs=dict(icon="◖", prompt="❯", bullet="⧫", tool_prefix="┆"),
        primary="#A8695F",
        # The research's #B5BE7C, darker by 0.03 L
        accent="#ACB473",
        label="#ACB473",
        text="#DDD2CC",
        user="#F3E6E0",
        ok="#5CC4C0",
        warn="#ACB473",
        error="#C83A66",
        border="#523440",
        ground="#1C1015",
    ),
}

# Ground lightness per time of day, and how much of the skin's own chroma the
# ground keeps: a light ground carries less, paper rather than paint.
TIMES = {
    "night": dict(L=0.17, keep=1.0, dark=True),
    "dusk": dict(L=0.31, keep=0.9, dark=True),
    "dawn": dict(L=0.86, keep=0.55, dark=False),
    "day": dict(L=0.965, keep=0.35, dark=False),
}

# The paper skin's light times are its own material: aged paper, not a white
# with a little of its hue in it.
GROUND_OVERRIDE = {("ledger", "day"): "#EDE2C6", ("ledger", "dawn"): "#D9CBA8"}

# How much of its own chroma a skin's ground keeps by daylight, where it is not
# 1.
LIGHT_KEEP = {"gaslight": 0.2}


def time_of(ground: str) -> str:
    """The time of day a ground this light is: `termbg.light_for`'s rule, the
    one `light auto` reads a terminal's background with, so a fit on that
    background and the time it is called agree."""
    rgb = tuple(round(c * 255) for c in cm.hex_rgb(ground))
    return termbg.light_for(rgb)


STANDOFF = {"panel": 1.09, "raised": 1.22, "glass": 1.33}
GLASS_FLOOR = 1.25


def _lift_to(g: str, lift: float, ratio: float, tint=None) -> float:
    """The smallest lift of at least `lift` at which a step off the dark ground
    `g` stands `ratio` off it, in steps of 0.0025 L."""
    Lg, Cg, Hg = cm.to_oklch(g)
    while Lg + lift < 1.0:
        step = cm.from_oklch(Lg + lift, Cg, Hg)
        if tint is not None:
            step = tint(step)
        if cm.contrast(step, g) >= ratio:
            break
        lift += 0.0025
    return lift


def ground_for(skin: str, time: str, seed: str | None = None) -> str:
    """`skin`'s ground at `time`, from `seed` where a theme file gave a ground
    of its own."""
    own = SKINS[skin]["ground"]
    seed = seed or own
    mine = seed.upper() == own.upper()
    if mine and (skin, time) in GROUND_OVERRIDE:
        return GROUND_OVERRIDE[(skin, time)]
    _, C, H = cm.to_oklch(seed)
    m = TIMES[time]
    light = LIGHT_KEEP.get(skin, 1.0) if mine else 1.0
    keep = m["keep"] * (1.0 if m["dark"] else 1.6 * light)
    return cm.from_oklch(m["L"], C * keep, H)


BANDS = {
    "text": (75, 85),
    "user": (None, 90),
    "role": (50, 70),
    "muted": (45, None),
}

DARK_FLOORS = {"text": 80}


def band(role: str, dark: bool) -> tuple:
    """`role`'s band at this time of day: `BANDS`, with its after-dark floor
    where it has one."""
    lo, hi = BANDS[role]
    floor = DARK_FLOORS.get(role)
    if dark and floor is not None:
        lo = floor if lo is None else max(lo, floor)
    return lo, hi


# Coloured text after dark keeps its OKLCH chroma under a line through
# (lightness, chroma)
CHROMA = ((0.80, 0.13), (0.95, 0.09))

# The ten colours a skin is made of. Every other role is derived from these and
# the ground, so these are what a theme file may give.
SEEDS = (
    "primary",
    "accent",
    "label",
    "text",
    "user",
    "ok",
    "warn",
    "error",
    "border",
    "ground",
)

# The six that carry a meaning in prose, each fitted on its own and then drawn
# as itself or as another of the six (`SHARED`).
MEANINGS = ("primary", "accent", "label", "ok", "warn", "error")

SHARED = {
    "fool": {"warn": "primary", "label": "accent"},
    "gaslight": {"accent": "primary", "label": "primary", "warn": "primary"},
    "ledger": {"primary": "accent", "label": "accent", "warn": "accent"},
    "verdigris": {"warn": "accent", "label": "accent", "ok": "primary"},
    "tidepool": {"label": "accent", "warn": "accent"},
    "glacier": {"accent": "primary", "label": "primary"},
    "porcelain": {"label": "accent", "warn": "accent"},
    "heather": {"label": "accent", "warn": "accent"},
    "hearth": {"label": "accent", "warn": "accent"},
    "bone": {"accent": "primary", "label": "primary", "warn": "primary"},
    "lichen": {"label": "accent", "warn": "accent"},
    "mulberry": {"label": "accent", "warn": "accent"},
    "fen": {"label": "accent", "warn": "accent"},
    "clay": {"label": "accent", "warn": "accent"},
}

# How far the dusk glass may come down toward its ground so that the body text
# keeps 7:1 on it from under its ceiling.
MIN_LIFT = 0.03


def chroma_cap(L: float) -> float:
    (l0, c0), (l1, c1) = CHROMA
    if L <= l0:
        return c0
    if L >= l1:
        return c1
    return c0 + (c1 - c0) * (L - l0) / (l1 - l0)


def placed(seed: str, ground: str, floors, band, dark: bool, cap=False):
    """`seed` at the lightness nearest its own where every `(surface, ratio)`
    floor, the band's APCA floor and its ceiling all hold; hue kept, chroma
    capped by `chroma_cap` when `cap`."""
    lo, hi = band
    if not dark:
        hi = None
    L0, C0, H = cm.to_oklch(seed)
    Lg = cm.lightness(ground)

    def at(L: float) -> str:
        return cm.from_oklch(L, min(C0, chroma_cap(L)) if cap else C0, H)

    def legible(h: str) -> bool:
        if any(cm.contrast(h, s) < r for s, r in floors):
            return False
        return lo is None or abs(cm.apca(h, ground)) >= lo

    def pick(grid: list[float]) -> float | None:
        held = [L for L in grid if (L >= Lg) == dark and legible(at(L))]
        if not held:
            return None
        good = [
            L for L in held if hi is None or abs(cm.apca(at(L), ground)) <= hi
        ]
        if good:
            return min(good, key=lambda L: (abs(L - L0), L))
        return min(held) if dark else max(held)

    # A coarse pass over the whole axis and a fine one round its answer
    rough = pick([i / 400 for i in range(401)])
    if rough is None:
        return at(1.0 if dark else 0.0)
    fine = [rough + (i - 100) / 40000 for i in range(201)]
    best = pick([L for L in fine if 0.0 <= L <= 1.0])
    return at(rough if best is None else best)


def palette(
    skin: str,
    time: str,
    seeds: dict[str, str] | None = None,
    shared: dict[str, str] | None = None,
    ground: str | None = None,
) -> dict[str, str]:
    """Every role for one skin at one time of day."""
    exact = ground is not None
    if exact:
        time = time_of(ground)
    s, m = (SKINS[skin] if seeds is None else seeds), TIMES[time]
    dark = m["dark"]
    g = ground.upper() if exact else ground_for(skin, time, s["ground"])
    Lg, Cg, Hg = cm.to_oklch(g)
    lift = 0.045 if dark else -0.04
    lifts = (lift, 2 * lift)
    if exact and dark:
        lifts = (
            _lift_to(g, lift, STANDOFF["panel"]),
            _lift_to(g, 2 * lift, STANDOFF["raised"]),
        )
    panel = cm.from_oklch(Lg + lifts[0], Cg, Hg)
    p = {
        "ground": g,
        "panel": panel,
        "raised": cm.from_oklch(Lg + lifts[1], Cg, Hg),
    }
    # The glass is a tenth of the accent over a step off the ground, and
    # every role is fitted against it as well as the ground.
    accent0 = cm.fit(s["accent"], g, 4.5, dark)
    if dark:
        text0, user0 = s["text"], s["user"]
    else:
        _, Ct, Ht = cm.to_oklch(s["text"])
        text0 = cm.from_oklch(0.30, max(Ct, 0.02), Ht)
        _, Cu, Hu = cm.to_oklch(s["user"])
        user0 = cm.from_oklch(0.22, max(Cu, 0.03), Hu)
    if dark:
        # The text first and the glass from it.
        floors = [(g, 9.0), (panel, 7.0)]
        text = placed(text0, g, floors, band("text", dark), dark)
        lift, lowest = 0.075, MIN_LIFT
        if exact:

            def tinted(step: str) -> str:
                return cm.mix(accent0, step, 0.10)

            lift = _lift_to(g, lift, STANDOFF["glass"], tinted)
            lowest = _lift_to(g, MIN_LIFT, GLASS_FLOOR, tinted)
        while True:
            glass = cm.mix(accent0, cm.from_oklch(Lg + lift, Cg, Hg), 0.10)
            if cm.contrast(text, glass) >= 7.0 or lift <= lowest:
                break
            lift -= 0.0025
    else:
        glass = cm.mix(accent0, cm.mix("#FFFFFF", g, 0.62), 0.05)
        text = text0
    p["glass"] = glass
    text = placed(
        text,
        g,
        [(g, 9.0), (glass, 7.0), (panel, 7.0)],
        band("text", dark),
        dark,
    )
    p["text"] = text
    p["user"] = placed(
        user0, g, [(g, 11.0 if dark else 12.0)], BANDS["user"], dark
    )
    shared = SHARED.get(skin, {}) if shared is None else shared
    own: dict[str, str] = {}
    for role in MEANINGS:
        # The primary is the ground of the highlighted answer on a
        # card, with the glass colour drawn on it, so it takes the
        # card's floor
        wearers = {role} | {r for r, o in shared.items() if o == role}
        on_glass = 4.5 if "primary" in wearers else 4.0
        own[role] = placed(
            s[role],
            g,
            [(g, 4.5), (glass, on_glass)],
            BANDS["role"],
            dark,
            cap=dark,
        )
    for role in own:
        p[role] = own[shared.get(role, role)]
    p["muted"] = placed(
        cm.mix(text, g, 0.45),
        g,
        [(g, 4.0), (glass, 3.5), (panel, 3.5)],
        BANDS["muted"],
        dark,
    )
    # The frame keeps the skin's own hue at the lightness a fifth of the
    # text over the ground has.
    Lb = cm.lightness(cm.mix(text, g, 0.22 if dark else 0.28))
    _, Cb, Hb = cm.to_oklch(s["border"])
    p["border"] = cm.from_oklch(Lb, Cb * m["keep"], Hb)
    p["fog"] = cm.mix(text, g, 0.12 if dark else 0.16)
    p["hit"] = cm.mix(p["warn"], g, 0.34)
    # The hit the find bar is on: the same warm tint, twice as strong, and
    # moved until the `user` text drawn on it reads
    p["hit_now"] = cm.fit(cm.mix(p["warn"], g, 0.62), p["user"], 4.5, not dark)
    share = 0.30
    while share > 0.12:
        sel = cm.mix(p["accent"], g, share)
        if cm.contrast(p["accent"], sel) >= 3.0:
            break
        share -= 0.02
    p["sel"] = sel
    # The rest of the glass: a lighter rim on its top edge, a shade under
    # it, the colour of text seen through it, and the sheen a rule carries.
    if dark:
        p["rim"] = cm.mix(p["user"], glass, 0.42)
        p["shade"] = cm.mix("#000000", glass, 0.40)
        p["ghost"] = cm.mix(text, glass, 0.21)
        p["sheen"] = cm.mix(p["user"], p["border"], 0.55)
    else:
        p["rim"] = cm.mix("#FFFFFF", glass, 0.9)
        p["shade"] = cm.mix(text, glass, 0.30)
        p["ghost"] = cm.mix(text, glass, 0.19)
        p["sheen"] = cm.mix(p["accent"], p["border"], 0.55)
    p["syn_kw"] = own["accent"]
    p["syn_str"] = own["ok"]
    p["syn_fn"] = own["label"] if s["label"] != s["accent"] else own["primary"]
    p["syn_num"] = own["warn"]
    p["syn_type"] = own["primary"]
    p["syn_comment"] = p["muted"]
    diff_tints(p, g, exact=exact)
    return p


DIFF_SHARE = {"line": 0.22, "word": 0.45}
_SYNTAX = ("syn_kw", "syn_str", "syn_fn", "syn_num", "syn_type")


def diff_tints(p: dict[str, str], g: str, exact: bool = False) -> None:
    """The two tints of each side of a diff."""
    for side, mark in (("add", "ok"), ("del", "error")):
        line = [("text", 7.0), ("muted", 3.0), (mark, 3.5)]
        line += [("syn_comment", 3.0)] + [(r, 3.5) for r in _SYNTAX]
        word = [("text", 5.0)] + [(r, 3.0) for r in _SYNTAX]
        p[f"{side}_bg"] = thinned(p, mark, g, DIFF_SHARE["line"], line)
        if exact:
            p[f"{side}_bg"] = thickened(
                p, mark, g, DIFF_SHARE["line"], line, p[f"{side}_bg"], g
            )
        p[f"{side}_word"] = thinned(p, mark, g, DIFF_SHARE["word"], word)
        if exact:
            p[f"{side}_word"] = thickened(
                p,
                mark,
                g,
                DIFF_SHARE["word"],
                word,
                p[f"{side}_word"],
                p[f"{side}_bg"],
            )


def thickened(p, role, g, share, floors, tint, off, ratio=1.1) -> str:
    """`tint` where it already stands `ratio` off `off`."""
    if cm.contrast(tint, off) >= ratio:
        return tint
    while share < 0.6:
        share += 0.01
        t = cm.mix(p[role], g, share)
        if cm.contrast(t, off) >= ratio and all(
            cm.contrast(p[fg], t) >= r for fg, r in floors
        ):
            return t
    return tint


def thinned(p, role: str, g: str, share: float, floors) -> str:
    """`role` over the ground at `share`, thinned a step at a time until every
    `(fg, ratio)` in `floors` clears on it."""
    tint = cm.mix(p[role], g, share)
    while share > 0.06:
        tint = cm.mix(p[role], g, share)
        if all(cm.contrast(p[fg], tint) >= r for fg, r in floors):
            break
        share -= 0.01
    return tint


# Every pair the screen draws one on another, with the ratio it must hold:
# `(foreground, background, ratio)`.
_SYN = ("syn_kw", "syn_str", "syn_fn", "syn_num", "syn_type")
FLOORS = (
    ("text", "ground", 9.0),
    *((r, "ground", 4.5) for r in MEANINGS),
    ("muted", "ground", 4.0),
    *(
        ("text", t, 4.5)
        for t in ("hit", "sel", "add_word", "del_word", "add_bg", "del_bg")
    ),
    ("user", "hit_now", 4.5),
    ("hit_now", "hit", 1.25),
    *(
        pair
        for line, word, mark in (
            ("add_bg", "add_word", "ok"),
            ("del_bg", "del_word", "error"),
        )
        for pair in (
            ("text", line, 7.0),
            ("muted", line, 3.0),
            (mark, line, 3.5),
            ("syn_comment", line, 3.0),
            *((r, line, 3.5) for r in _SYN),
            ("text", word, 5.0),
            *((r, word, 3.0) for r in _SYN),
            (line, "ground", 1.1),
            (word, line, 1.1),
        )
    ),
    ("text", "glass", 7.0),
    *((r, "glass", 4.0) for r in ("primary", "accent", "ok", "warn", "error")),
    ("muted", "glass", 3.5),
    ("glass", "primary", 4.5),
    ("accent", "sel", 3.0),
    ("text", "panel", 7.0),
    ("muted", "panel", 3.5),
)


# Four meanings a user reads a decision off that no fit may draw in one colour.
APART = (
    ("ok", "error"),
    ("warn", "error"),
    ("primary", "error"),
    ("ok", "warn"),
)
APART_DE = 0.06


def meanings_apart(p: dict[str, str]) -> str | None:
    for a, b in APART:
        if cm.distance(p[a], p[b]) < APART_DE:
            return f"its {a} and {b} are one colour"
    return None


def shortfall(p: dict[str, str], time: str) -> str | None:
    """What `p` at `time` does not hold, or None: every floor in `FLOORS`, the
    user's line, the comfort bands and the chroma envelope after dark, the
    polarity the time names, and the card's stand-off."""
    dark = TIMES[time]["dark"]
    try:
        for fg, bg, ratio in FLOORS:
            if cm.contrast(p[fg], p[bg]) < ratio:
                return f"{fg} on {bg} is under {ratio}:1"
        if cm.contrast(p["user"], p["ground"]) < (11.0 if dark else 12.0):
            return "the person's line is under its floor on the ground"
        lum = cm.luminance(p["ground"])
        if (dark and lum >= 0.25) or (not dark and lum <= 0.5):
            return f"the ground is not {time}'s polarity"
        if not dark and cm.luminance(p["muted"]) <= cm.luminance(p["text"]):
            return "muted is not lighter than the text on paper"
        bands = [("text", band("text", dark)), ("muted", BANDS["muted"])]
        bands += [("user", BANDS["user"])]
        bands += [(r, BANDS["role"]) for r in MEANINGS]
        for role, (lo, hi) in bands:
            lc = abs(cm.apca(p[role], p["ground"]))
            if lo is not None and lc < lo:
                return f"{role} is under Lc {lo}"
            if dark and hi is not None and lc > hi:
                return f"{role} is over Lc {hi}"
        if dark:
            for role in MEANINGS:
                L, C, _ = cm.to_oklch(p[role])
                if C > max(chroma_cap(L), CHROMA[1][1]) + 0.004:
                    return f"{role} is past the chroma envelope"
            if cm.contrast(p["glass"], p["ground"]) < GLASS_FLOOR:
                return "the card does not stand off its ground"
        merged = meanings_apart(p)
        if merged is not None:
            return merged
    except (KeyError, TypeError, ValueError) as e:
        return f"it is not a palette ({type(e).__name__})"
    return None


def build() -> dict[str, dict]:
    """Skin → the payload written to `<skin>.json`."""
    out = {}
    for skin, s in SKINS.items():
        out[skin] = {
            "skin": skin,
            "blurb": s["blurb"],
            "glyphs": dict(s["glyphs"]),
            "times": {time: palette(skin, time) for time in TIMES},
        }
    return out
