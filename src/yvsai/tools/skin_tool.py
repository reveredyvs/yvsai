"""`skin_make`: the model's way to make a look, and it always asks."""

from __future__ import annotations

import json
import os
import time
import unicodedata

from yvsai.tools.registry import Tool

_PREPARED: dict[str, tuple[float, object, bool]] = {}
_PREP_TTL = 600.0
_PREP_KEEP = 8

_FIELDS = ("name", "blurb", "base", "seeds", "shared", "glyphs", "marks")
# `theme.make` cuts a blurb here; past it the file would say one thing and the
# picker another.
BLURB_MAX = 45


def forget_prepared() -> None:
    """Forget every prepared theme: a card shown in one conversation is never
    what a call in the next writes."""
    _PREPARED.clear()


def _key(args: dict) -> str:
    a = args or {}
    key = {k: a.get(k) for k in _FIELDS}
    key["replace"] = a.get("replace") is True
    return json.dumps(key, sort_keys=True, ensure_ascii=False, default=repr)


def _blurb_problem(blurb) -> str | None:
    """Why `blurb` cannot be a theme's line, or None."""
    from yvsai.ui import caps

    if not isinstance(blurb, str):
        return f"blurb is {caps.shown(blurb)}, not text"
    if not blurb.strip():
        return "blurb is empty"
    if len(blurb) > BLURB_MAX:
        return (
            f"blurb is {len(blurb)} characters; a blurb is {BLURB_MAX} at "
            "most, or the picker would show less than the file says"
        )
    for c in blurb:
        if c in "[]\\":
            return f"blurb holds {c}, which the receipt would read as markup"
        cat = unicodedata.category(c)
        if c != " " and (not c.isprintable() or cat[0] in "CZ"):
            return (
                f"blurb holds {caps.shown(c)}, which draws as nothing or "
                "moves the line it sits on"
            )
    return None


class _Plan:
    """One prepared theme: what is written, where, and what is worn."""

    def __init__(self, name, data, text, path, replaces, times):
        self.name = name
        self.data = data
        self.text = text
        self.path = path
        self.replaces = replaces
        self.times = times


class SkinMake(Tool):
    """`dangerous = True` and no `approval_hook`: the turn loop's gate asks,
    and `permissions.attested()` makes it ask every time."""

    display = "Skin"
    name = "skin_make"
    dangerous = True
    description = (
        "Make a colour theme for this terminal when the user asks for a "
        "new look, and wear it. Give seed colours, never contrast: the "
        "program fits them to its eye-comfort rules at all four times of "
        "day. It ALWAYS asks, under /yolo too, with the look worn while "
        "the card is up; a no puts back the old one. A shipped skin's "
        "name is refused."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "lowercase letters, digits, - and _",
            },
            "blurb": {
                "type": "string",
                "description": f"one line, {BLURB_MAX} characters at most",
            },
            "base": {
                "type": "string",
                "description": "the shipped skin unset seeds come from; "
                "default fool",
            },
            "seeds": {
                "type": "object",
                "description": "#RRGGBB for any of primary, accent, label, "
                "text, user, ok, warn, error, border, ground",
            },
            "shared": {
                "type": "object",
                "description": "a role drawn in another's colour: "
                '{"warn": "accent"}',
            },
            "glyphs": {
                "type": "object",
                "description": "one character each: icon, prompt, bullet, "
                "tool_prefix",
            },
            "marks": {
                "type": "object",
                "description": "mark name to glyph; /skin icons lists them",
            },
            "replace": {
                "type": "boolean",
                "description": "write over the user's own theme of this name",
            },
        },
        "required": ["name"],
    }

    # The session, set at its start: the look is worn on its screen, and a
    # refusal tells a `-p` run or a scheduled run from a terminal.
    app = None

    def header(self, args: dict) -> str:
        """The approval key: the name."""
        return str((args or {}).get("name") or "")

    def row(self, args: dict):
        a = args or {}
        name = str(a.get("name") or "")
        base = a.get("base")
        return (
            f"{name} · on {base}" if isinstance(base, str) and base else name
        )

    def state_of(self, args: dict) -> str:
        """What a refused call depends on beyond its arguments: the themes
        there are."""
        from yvsai.ui import theme, themefile

        name = str((args or {}).get("name") or "")
        there = bool(name) and os.path.lexists(themefile.path_of(name))
        return f"{','.join(sorted(theme.user_names()))}|{there}"

    def _nobody(self) -> str:
        from yvsai.core import agents

        if agents.is_child():
            return (
                "error: a subagent has nobody there to see a new look, and "
                "skin_make always asks with the look worn — put the look "
                "you would make in your report, so the user can ask for it."
            )
        app = SkinMake.app
        if (
            app is None
            or getattr(app, "_print_run", False)
            or getattr(app, "_cron_task", "")
            or getattr(app, "screen", None) is None
        ):
            return (
                "error: nobody is at a terminal to see a new look while its "
                "card is up, and skin_make always asks with the look worn "
                "— tell the user they can type /skin new <name> there."
            )
        return ""

    def _prepare(self, args: dict):
        """The `_Plan` for these arguments, or the refusal's sentence."""
        from yvsai.ui import caps, theme, themefile

        a = args or {}
        name = a.get("name")
        replace = a.get("replace", False)
        if not isinstance(replace, bool):
            return "error: replace is true or false; nothing was written."
        why = themefile.name_problem(name, replace=replace)
        if why is not None:
            # Taken, and only taken, is answered by replacing.
            more = (
                ""
                if replace or themefile.name_problem(name, replace=True)
                else " — pass replace=true to write over it"
            )
            return f"error: {why}{more}; nothing was written."
        data: dict = {}
        if a.get("blurb") is not None:
            if (why := _blurb_problem(a["blurb"])) is not None:
                return f"error: {why}; nothing was written."
            data["blurb"] = a["blurb"]
        base = a.get("base")
        data["base"] = base if base is not None else theme.DEFAULT
        seeds = a.get("seeds")
        if isinstance(seeds, dict):
            seeds = {
                k: v.upper() if isinstance(v, str) else v
                for k, v in seeds.items()
            }
        data["seeds"] = {} if seeds is None else seeds
        for field in ("shared", "glyphs", "marks"):
            if a.get(field) is not None:
                data[field] = a[field]
        times, why, _base = theme.from_seeds(name, data)
        if why is not None:
            return f"error: {why}; nothing was written."
        said = caps.check_marks(data.get("marks") or {})
        if said:
            return f"error: marks: {'; '.join(said)}; nothing was written."
        path = themefile.path_of(name)
        return _Plan(
            name,
            data,
            themefile.text_of(data),
            path,
            os.path.lexists(path),
            times,
        )

    def _prepared(self, args: dict):
        key = _key(args)
        try:
            got: object = self._prepare(args)
        except Exception as e:  # noqa: BLE001
            # raise the gate would turn into a card with nothing on
            # it
            got = (
                f"error: the theme could not be put together: "
                f"{type(e).__name__}; nothing was written."
            )
        _PREPARED[key] = (time.monotonic(), got, False)
        while len(_PREPARED) > _PREP_KEEP:
            oldest = min(_PREPARED, key=lambda k: _PREPARED[k][0])
            _PREPARED.pop(oldest)
        return got

    def unready(self, args: dict) -> str:
        why = self._nobody()
        if why:
            return why
        # Afresh for each call: `_call_permitted` asks this, then the
        # card.
        got = self._prepared(args)
        return got if isinstance(got, str) else ""

    def card(self, args: dict) -> str:
        key = _key(args)
        hit = _PREPARED.get(key)
        got = hit[1] if hit is not None else self._prepared(args)
        # The card goes up now: its yes is timed from here.
        _PREPARED[key] = (time.monotonic(), got, True)
        if isinstance(got, str):
            return got
        where = (
            f"replaces {got.path}, your own theme of that name"
            if got.replaces
            else f"writes {got.path}"
        )
        return (
            f"{where}\n"
            f"{got.name} is on screen now, at {self._time()}; no, or no "
            "answer, puts back the look you had\n\n"
            f"{got.text.rstrip(chr(10))}"
        )

    def _time(self) -> str:
        from yvsai.commands import system

        return system._time_of(SkinMake.app, None)

    def wear_for_card(self, args: dict):
        """Wear the prepared look for as long as the card is up, and hand the
        gate what puts the old one back (`system.preview`)."""
        hit = _PREPARED.get(_key(args))
        app = SkinMake.app
        if hit is None or not isinstance(hit[1], _Plan) or app is None:
            return None
        from yvsai.commands import system
        from yvsai.ui import theme

        plan = hit[1]
        r = theme.recipe_of(plan.data, plan.data["base"], plan.times["night"])
        th = system.theme_for(app, plan.name, recipe=r, times=plan.times)
        return system.preview(app, th)

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        if text.startswith("error"):
            return None
        name = str((args or {}).get("name") or "")
        return {"kind": "text", "summary": f"worn · {name}", "short": "worn"}

    def run(self, name: str = "", replace: bool = False, **kw) -> str:
        from yvsai.commands import system
        from yvsai.core import trace
        from yvsai.store import settings as store
        from yvsai.ui import theme, themefile

        args = {"name": name, "replace": replace, **kw}
        hit = _PREPARED.pop(_key(args), None)
        if hit is None or not hit[2] or time.monotonic() - hit[0] >= _PREP_TTL:
            return (
                "error: nothing was shown for this theme — call skin_make "
                "again, so the card shows the look it writes."
            )
        plan = hit[1]
        if isinstance(plan, str):
            return plan
        if os.path.lexists(plan.path) != plan.replaces:
            return (
                f"error: {plan.path} "
                f"{'was removed' if plan.replaces else 'was written'} while "
                "the card waited; nothing was written — call skin_make "
                "again, so the card says what it does now."
            )
        try:
            themefile.write(plan.name, plan.text)
        except OSError as e:
            trace.event("skin_make", name=plan.name, ok=False)
            return f"error: the theme was not written: {e}."
        app = SkinMake.app
        mine, _problems = theme.load_user(plan.path.parent)
        theme.set_user(mine)
        at = system._time_of(app, None)
        if app is not None:
            app.settings["_skin"] = plan.name
            store.save_settings(app.settings)
            system._wear(app, system.theme_for(app, plan.name), keep=True)
            at = app.theme.light
        trace.event(
            "skin_make", name=plan.name, ok=True, replaced=plan.replaces
        )
        return (
            f"wrote {plan.path}, and {plan.name} is worn now at {at}; "
            f"/skin {plan.name} wears it again, and the user may edit the "
            "file and /skin reload."
        )


SKIN_TOOLS = [SkinMake()]
