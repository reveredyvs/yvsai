"""`/telemetry`: what this home sends its developer, and the switch."""

from __future__ import annotations

import json
import os
import time

from yvsai.commands import command
from yvsai.core import changes, telemetry
from yvsai.core.report import consent, ident, send
from yvsai.ui import render

# The verbs that set the level, and what each sets.
LEVEL_VERBS = {"on": "all", "failures": "failures", "off": "off"}

EXAMPLE = (
    "usage 2026-11-28  commands /model ok 2 · tools read_file ok 41, "
    "bash ok 12 fail 1 · providers openrouter 9 · models custom 9"
)
NEVER = "never a prompt, an answer, a file name, a path, an argument or a key"

NOTICE_QUESTION = (
    "What may yvsai send its developer, under a random id? Never a "
    "prompt, answer, file name or path. /telemetry sent shows each copy; "
    "/telemetry off stops it."
)
NOTICE_LINES = (
    "What yvsai sends its developer, under a random id not tied to you:",
    f"· once a day, a count of what was used — {EXAMPLE}",
    "· when yvsai fails — a crash, a turn that ended with nothing, a "
    "provider error that may be its own — the error's class, where in "
    "yvsai's own code, and the provider and model named as above; once a "
    "day it asks whether one it sent is fixed",
    "· and once a day, what is installed: plugins, MCP servers and "
    "skills by name where they are public or ship with yvsai (a count "
    "otherwise), and which settings you changed",
    f"· {NEVER}",
    "· /telemetry sent shows every copy; /telemetry off, DO_NOT_TRACK=1 "
    "or YVSAI_TELEMETRY=off stops it",
)


def wanted(level: str = "all", env=None) -> bool:
    """Whether a start puts the notice up: once per home, where something could
    be sent at all."""
    env = os.environ if env is None else env
    if env.get("YVSAI_NO_NOTICE"):
        return False
    if consent.shown() or not send.endpoint() or consent.off_by_env():
        return False
    return level != "off"


def set_level(app, val) -> None:
    """The setting's one owner (`config._OWNED`): `/set telemetry` and
    `/telemetry on|failures|off` both arrive here."""
    from yvsai.store import settings as store

    val = str(val)
    if val not in consent.LEVELS:
        render.error(f"telemetry is one of {', '.join(consent.LEVELS)}", app.t)
        return
    stored = str(app.settings.get("telemetry", "all"))
    old = telemetry.level() or stored
    telemetry.write_level(val)
    telemetry.refresh()
    if changes._same(old, val) and changes._same(stored, val):
        changes.changed(app, "telemetry", old, val)
        return
    app.settings["telemetry"] = val
    store.save_settings(app.settings)
    if val != "all":
        telemetry.drop_counts()
    changes.changed(
        app,
        "telemetry",
        stored if changes._same(old, val) else old,
        val,
        tail={
            "all": "counts and failures",
            "failures": "failures only",
            "off": "nothing is sent",
        }[val],
    )


def _status_lines(app) -> list[str]:
    s = telemetry.status()
    level = str(s["level"] or app.settings.get("telemetry", "all"))
    if s["off_by_env"]:
        level += "  (DO_NOT_TRACK or YVSAI_TELEMETRY: nothing is sent)"
    if not send.endpoint():
        level += "  (reports are switched off in this process)"
    today = s["today"]
    counts = (
        " · ".join(f"{g} {n}" for g, n in sorted(today.items()) if n)
        or "none yet"
    )
    last = s["last_batch"]
    last = (
        time.strftime("%Y-%m-%d %H:%M", time.localtime(last))
        if isinstance(last, (int, float))
        else "never"
    )
    return [
        f"level        {level}",
        f"notice       {'shown' if s['shown'] else 'not shown yet'}",
        f"id           {s['id']}…  (random; /telemetry forget makes a new one)",
        f"today        {counts}",
        f"last batch   {last}",
        f"failures     {s['failures_today']} sent today",
        "",
        f"a day reads  {EXAMPLE}",
        f"and it is    {NEVER}",
        "",
        "/telemetry sent shows every copy · on | failures | off",
    ]


def _copies() -> list:
    from yvsai import paths

    d = paths.telemetry_dir() / "sent"
    try:
        files = [f for f in d.iterdir() if f.suffix == ".json"]
    except OSError:
        return []
    return sorted(files, key=lambda f: f.name, reverse=True)


def _copy_row(f) -> str:
    stamp, _, kind = f.stem.partition("-")
    try:
        when = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(int(stamp) / 1e9)
        )
    except ValueError:
        when = "?"
    try:
        size = f.stat().st_size
    except OSError:
        size = 0
    return f"{when}  {kind:<9} {size:>6,} bytes"


def _show_copy(app, f) -> None:
    import yvsai.commands as C

    try:
        body = json.loads(f.read_text(encoding="utf-8"))
        text = json.dumps(body, indent=2, ensure_ascii=False)
    except (OSError, ValueError) as e:
        render.error(f"could not read that copy: {type(e).__name__}", app.t)
        return
    C.show_panel(app, f"telemetry · {_copy_row(f)}", text.splitlines())


def _sent(app, rest: str) -> None:
    import yvsai.commands as C

    files = _copies()
    if not files:
        render.info("nothing has been sent from this home", app.t)
        return
    if rest.strip():
        try:
            n = int(rest.strip())
        except ValueError:
            render.error("/telemetry sent takes a number from the list", app.t)
            return
        if not 1 <= n <= len(files):
            render.error(f"there are {len(files)} copies", app.t)
            return
        _show_copy(app, files[n - 1])
        return
    rows = [f"{i:>3}  {_copy_row(f)}" for i, f in enumerate(files, 1)]
    screen = getattr(app, "screen", None)
    if screen is None:
        C.show_panel(app, "telemetry · sent", rows)
        return
    screen.show_aside(
        "telemetry · sent, newest first",
        "\n".join(rows),
        rows=C.PANEL_ROWS,
        wrap=False,
        pick=lambda i: C.submit(
            app,
            f"/telemetry sent {i + 1}",
            lambda: _show_copy(app, files[i]),
        ),
    )


def _forget(app) -> None:
    """Delete what this id sent, then take a new id."""
    got = send.post("forget", {}, "off")
    if not isinstance(got, dict) or not isinstance(got.get("deleted"), int):
        why = got.get("error") if isinstance(got, dict) else ""
        render.error(
            "the server did not confirm the deletion"
            + (f" ({why})" if isinstance(why, str) and why else "")
            + " — nothing changed here; /telemetry forget asks again",
            app.t,
        )
        return
    n = got["deleted"]
    ident.reset()
    telemetry.clear_local()
    render.ok(
        f"deleted {n} row{'' if n == 1 else 's'} this home sent, and the "
        "copies kept here; replies to its feedback can no longer be read; "
        "a new random id from now on",
        app.t,
    )


TYPED_OFF = (
    "You typed an answer, so telemetry is off. /telemetry on or "
    "/telemetry failures sets it."
)


def notice_question():
    """The notice's card, built in one place so the test that draws it on a
    real screen draws this one."""
    from yvsai.core.ask import Option, Question

    return Question(
        question=NOTICE_QUESTION,
        options=[
            Option("Keep it on", "daily counts, what is installed, failures"),
            Option("Failures only", "only when yvsai itself fails"),
            Option("Turn it off", "nothing is sent"),
        ],
        header="Telemetry",
    )


def notice(app) -> None:
    """What is sent, printed above the card, and the card."""

    screen = getattr(app, "screen", None)
    if screen is None:
        return
    con = render.console()
    for ln in NOTICE_LINES:
        con.print(f"  [{app.t.muted}]{render.esc(ln)}[/]")
    try:
        answers = screen.ask_question(notice_question())
    except Exception:  # noqa: BLE001
        return
    labels, typed = (answers or [([], "")])[0]
    pick = next((str(x) for x in labels or [] if str(x).strip()), "")
    level = {
        "Keep it on": "all",
        "Failures only": "failures",
        "Turn it off": "off",
    }.get(pick)
    if str(typed or "").strip():
        level = "off"
        con.print(f"  [{app.t.muted}]{render.esc(TYPED_OFF)}[/]")
    stored = app.settings.get("telemetry", "all")
    current = telemetry.level() or stored
    if level is not None and (level != current or level != stored):
        set_level(app, level)
    consent.mark_shown()
    telemetry.refresh()


# The three levels as a user says them, in the order the rows list them, and
# the verb each one's typed line uses.
LEVEL_ROWS = (
    ("on", "all", "Counts and failures"),
    ("failures", "failures", "Failures only"),
    ("off", "off", "Nothing"),
)
LEVEL_SAYS = {
    "all": (
        "Once a day, a count of what was used and what is installed; and "
        "when yvsai fails, where in its own code."
    ),
    "failures": "Only when yvsai itself fails: the error's class and where.",
    "off": "Nothing is sent, and the counts not yet sent are deleted.",
}
LEVEL_WORDS = {val: words for _verb, val, words in LEVEL_ROWS}


def _level_now(app) -> str:
    """The level in force: the process's, lowered by the home's level file
    (`telemetry.level`, a stat), else the setting."""
    return str(telemetry.level() or app.settings.get("telemetry", "all"))


def _when(stamp) -> str:
    if not isinstance(stamp, (int, float)):
        return "never"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _status_page(s: dict, level: str):
    """What this home has counted and sent: the level, the notice, the random
    id, today's counts, the last batch and today's failures, then what a day
    reads and what it never holds."""
    from yvsai.ui import dialog as Dlg

    today = (
        " · ".join(f"{g} {n}" for g, n in sorted(s["today"].items()) if n)
        or "none yet"
    )
    facts = [("Sends", LEVEL_WORDS.get(level, level))]
    if s.get("off_by_env"):
        facts.append(("Here", "nothing: DO_NOT_TRACK or YVSAI_TELEMETRY"))
    if not send.endpoint():
        facts.append(("Here", "nothing: reports are off in this process"))
    facts += [
        ("Notice", "shown" if s["shown"] else "not shown yet"),
        ("Random id", f"{s['id']}…"),
        ("Counted today", today),
        ("Last batch", _when(s["last_batch"])),
        ("Failures today", str(s["failures_today"])),
    ]
    return Dlg.Page(
        Dlg.DETAIL,
        "What was counted",
        facts=facts,
        about=f"It is {NEVER}. A day reads:",
        code=[EXAMPLE],
        tabs=[("", [Dlg.back_row()])],
    )


def _copies_page(files: list):
    """Every copy the send door kept, newest first; Enter opens one as the
    typed `/telemetry sent N` does, in its panel."""
    from yvsai.ui import dialog as Dlg

    rows = []
    for i, f in enumerate(files, 1):
        when, _, rest = _copy_row(f).partition("  ")
        rows.append(
            Dlg.Row(
                f"copy{i}",
                when,
                Dlg.ACTION,
                help="Opens this copy as it was sent.",
                tail=" ".join(rest.split()),
                line=lambda _v, i=i: f"/telemetry sent {i}",
                closes=True,
            )
        )
    rows.append(Dlg.back_row())
    return Dlg.Page(
        Dlg.LIST,
        "Copies sent",
        subtitle="newest first",
        tabs=[("", rows)],
    )


def _spec(app):
    """Bare `/telemetry`: what is sent, as three choices with a check on the
    one in force then what was counted, the copies sent, the notice and
    forgetting."""
    from yvsai.ui import dialog as Dlg

    s = telemetry.status()
    level = str(s["level"] or app.settings.get("telemetry", "all"))
    rows = [
        Dlg.Row(
            verb,
            label,
            Dlg.PICK,
            help=LEVEL_SAYS[val],
            get=lambda val=val: _level_now(app) == val,
            line=lambda _v, verb=verb: f"/telemetry {verb}",
            group="What is sent",
        )
        for verb, val, label in LEVEL_ROWS
    ]
    files = _copies()
    n = len(files)
    rows += [
        Dlg.Row(
            "status",
            "What was counted",
            Dlg.ACTION,
            help="Today's counts, the last batch, the random id.",
            page=lambda: _status_page(telemetry.status(), _level_now(app)),
            group="This home",
        ),
        Dlg.Row(
            "sent",
            "Copies sent",
            Dlg.ACTION,
            help="Every copy sent from this home, newest first.",
            tail=f"{n} cop{'y' if n == 1 else 'ies'}",
            page=lambda: _copies_page(files),
            off="" if files else "nothing has been sent from this home",
            group="This home",
        ),
        Dlg.Row(
            "notice",
            "Show the first start's notice",
            Dlg.ACTION,
            help="The card a first start puts up, with its three answers.",
            line=lambda _v: "/telemetry notice",
            closes=True,
            group="This home",
        ),
        Dlg.Row(
            "forget",
            "Forget everything sent",
            Dlg.ACTION,
            help=(
                "Asks the server to delete every row this home sent, "
                "feedback included, so replies to it can no longer be "
                "read; asked on a card first."
            ),
            line=lambda _v: "/telemetry forget",
            closes=True,
            group="This home",
        ),
    ]
    now = LEVEL_WORDS.get(level, level)
    return Dlg.Spec(
        "Telemetry",
        [("", rows)],
        start=next((k for k, v, _w in LEVEL_ROWS if v == level), "on"),
        subtitle=f"sending {now.lower()}",
        placeholder="Search telemetry…",
    )


@command(
    "telemetry",
    "what yvsai sends its developer — a daily count and its own failures, "
    "under a random id — and the switch",
    group="config",
    verbs={
        "on": "sends the daily count and the failure reports",
        "failures": "sends only the reports of yvsai's own failures",
        "off": "stops every report and deletes the counts not yet sent",
        "sent": "lists every copy sent from this home, and opens one",
        "forget": "asks the server to delete everything this home sent, "
        "feedback included, so replies to it can no longer be read",
        "notice": "shows the first start's card again",
    },
    confirm=("forget",),
    view=True,
    live=("on", "failures", "off", "sent"),
    lists=("sent",),
    switch=lambda arg: arg.strip() in LEVEL_VERBS,
    dialog=True,
)
def cmd_telemetry(app, arg: str = "") -> None:
    import yvsai.commands as C

    verb, _, rest = arg.strip().partition(" ")
    if not verb:
        if C.open_dialog(app, lambda: _spec(app)):
            return
        C.show_panel(app, "telemetry", _status_lines(app))
    elif verb in LEVEL_VERBS:
        set_level(app, LEVEL_VERBS[verb])
    elif verb == "sent":
        _sent(app, rest)
    elif verb == "forget":
        _forget(app)
    elif verb == "notice":
        notice(app)
