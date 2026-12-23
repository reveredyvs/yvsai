"""`/doctor`: what is missing or broken here, and the fix for each."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui import render

# The row the model's route is picked on.
HAND_OFF = "hand the rest to the model"

ASK = (
    "The yvsai doctor's report on this install is attached. Fix what you "
    "can with your own tools, then tell me what is left: what needs me (a "
    "key, a sign-in, a package only I can install) and what needs an "
    "update to yvsai. Say what you changed."
)


def _found():
    from yvsai.core import doctor

    return doctor.run(quick=False, network=True)


def _rows(found, verbose: bool):
    """(rows, acts): the panel's lines and, for each, what Enter does on it."""
    from yvsai.core import doctor

    rows: list[str] = []
    acts: list = []
    for area in doctor.AREAS:
        mine = [f for f in found if f.area == area]
        if not mine:
            continue
        rows.append(area)
        acts.append(None)
        for f in mine:
            mark = doctor.mark(f.level, render_ascii())
            line = f"  {mark} {f.text}"
            act = None
            if f.level != "ok" and f.fix:
                line += f"  → {f.fix}"
                if f.runnable:
                    act = f.fix
            rows.append(line)
            acts.append(act)
            if verbose and f.detail:
                for d in f.detail.splitlines():
                    rows.append(f"      {d}")
                    acts.append(None)
    rows += ["", doctor.summary(found)]
    acts += [None, None]
    fails, warns = doctor.counts(found)
    if fails or warns:
        rows.append(f"  » {HAND_OFF}")
        acts.append(HAND_OFF)
    rows += [
        "",
        "  Enter on a row runs its fix · /doctor save writes a report",
    ]
    acts += [None, None]
    return rows, acts


def render_ascii() -> bool:
    try:
        from yvsai.ui import caps

        return bool(caps.ASCII_ON)
    except Exception:  # noqa: BLE001
        return False


def hand_off_line(found, app=None) -> str:
    """The turn the model's route sends: the ask, through the `yvsai` skill
    where the index has it, so the model reads the program's own manual first.
    """
    from yvsai.core import doctor

    text = ASK
    try:
        from yvsai.store import skills

        if skills.index.typed("yvsai"):
            text = f"/yvsai {text}"
    except Exception:  # noqa: BLE001
        pass
    attach = getattr(app, "_attach", None)
    if callable(attach):
        attach(text, "doctor", doctor.report(found, verbose=False))
    return text


def _run_line(app, line: str) -> None:
    import yvsai.commands as C

    def direct():
        cmd = getattr(app, "cmd", None)
        if callable(cmd) and line.startswith("/"):
            cmd(line)

    C.submit(app, line, direct)


# A finding's level and who fixes it, in the words its page says them.
_FOUND = {"ok": "fine", "warn": "a warning", "fail": "a problem"}
_WHO = {
    "program": (
        "This program: Run the fix runs it, as the line you would type."
    ),
    "model": "The model, with its own tools: hand it the rest.",
    "update": (
        "An update to yvsai: it is the program's own fault. Save the report "
        "to send it."
    ),
    "none": "You, by hand: the fix is a line to type or a thing to install.",
}


def _cap(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text[:1].upper() + text[1:] if text[:1].isalpha() else text


def _finding_page(f):
    """One finding: what was found, its fix and who makes it, its detail
    between rules then Run the fix where the fix is a line this program runs,
    and Back."""
    from yvsai.ui import dialog as Dlg

    facts = [("Area", _cap(f.area)), ("Found", _FOUND.get(f.level, f.level))]
    if f.fix:
        facts.append(("Fix", f.fix))
    rows = [Dlg.back_row()]
    if f.level != "ok" and f.fix and f.runnable:
        rows.insert(
            0,
            Dlg.Row(
                "fix",
                "Run the fix",
                Dlg.ACTION,
                help=f"Runs {f.fix} as if you had typed it.",
                line=lambda _v, fix=f.fix: fix,
                closes=True,
            ),
        )
    about = _WHO.get(f.route, "") if f.level != "ok" else "Nothing to do."
    return Dlg.Page(
        Dlg.DETAIL,
        f.text,
        facts=facts,
        about=about,
        code=[ln for ln in (f.detail or "").splitlines() if ln.strip()][:8],
        tabs=[("", rows)],
    )


def _spec(app, found):
    """Bare `/doctor`: the findings under their areas, opening on the first
    problem; Enter opens a finding's page."""
    from yvsai.core import doctor
    from yvsai.ui import dialog as Dlg

    ascii_ = render_ascii()
    rows = []
    start = ""
    for area in doctor.AREAS:
        for i, f in enumerate(x for x in found if x.area == area):
            key = f"{area}.{f.code}.{i}"
            if not start and f.level != "ok":
                start = key
            sentence = ""
            if f.level != "ok":
                sentence = (
                    f"Fix: {f.fix}." if f.fix else "Nothing here fixes it."
                )
            rows.append(
                Dlg.Row(
                    key,
                    f"{doctor.mark(f.level, ascii_)} {f.text}",
                    Dlg.ACTION,
                    help=sentence,
                    tail=f.fix if f.level != "ok" else "",
                    words=f"{f.code} {f.fix}",
                    group=_cap(area),
                    page=lambda f=f: _finding_page(f),
                )
            )
    fails, warns = doctor.counts(found)
    if fails or warns:
        rows.append(
            Dlg.Row(
                "handoff",
                "Hand the rest to the model",
                Dlg.ACTION,
                help=(
                    "Sends the report to the model as a turn: it fixes what "
                    "it can with its own tools and says what is left."
                ),
                line=lambda _v: hand_off_line(found, app),
                closes=True,
                live=False,
                group="The report",
            )
        )
    rows.append(
        Dlg.Row(
            "save",
            "Save the report",
            Dlg.ACTION,
            help=(
                "Writes the report, redacted, to a file under the home's "
                "doctor folder. Nothing is sent."
            ),
            line=lambda _v: "/doctor save",
            closes=True,
            group="The report",
        )
    )
    return Dlg.Spec(
        "Doctor",
        [("", rows)],
        start=start,
        subtitle=doctor.summary(found),
        placeholder="Search findings…",
        about="Enter on a finding opens it: what was found and its fix.",
    )


@command(
    "doctor",
    "check what is missing or broken here, with the fix for each",
    group="system",
    verbs={
        "verbose": "every finding with its detail: paths, versions, log lines",
        "save": "write the report, redacted, to a file you can send",
    },
    verb_aliases={"verbose": ("-v",)},
    view=True,
    live=True,
    dialog=True,
)
def cmd_doctor(app, arg: str = "") -> None:
    from yvsai import paths
    from yvsai.core import doctor

    t = app.t
    verb = (arg or "").strip().lower()
    verbose = verb == "verbose"
    found = _found()
    if verb == "save":
        try:
            path = doctor.save_report(found)
        except OSError as e:
            render.error(f"the report was not saved: {e}", t)
            return
        shown = str(path).replace(str(paths.home()), "~/.yvsai", 1)
        render.ok(f"saved {shown} — {doctor.summary(found)}", t)
        render.info("nothing was sent; the file is yours to attach", t)
        return
    import yvsai.commands as C

    if not verb and C.open_dialog(app, lambda: _spec(app, found)):
        return
    rows, acts = _rows(found, verbose)
    screen = getattr(app, "screen", None)
    if screen is None or not hasattr(screen, "show_aside"):
        for r in rows:
            render.console().print(r, markup=False, highlight=False)
        return

    def pick(i: int) -> None:
        act = acts[i] if 0 <= i < len(acts) else None
        if act is None:
            return
        if act == HAND_OFF:
            _run_line(app, hand_off_line(found, app))
            return
        _run_line(app, act)

    screen.show_aside(
        "doctor",
        "\n".join(rows),
        rows=min(C.PANEL_ROWS + 4, len(rows)),
        wrap=False,
        pick=pick,
    )
