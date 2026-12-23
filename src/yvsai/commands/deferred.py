"""The questions nobody was there to answer."""

from __future__ import annotations

import time

from yvsai.commands import command
from yvsai.tools.permissions import approvals
from yvsai.ui import render


def _stamp(when: float) -> str:
    return time.strftime("%H:%M", time.localtime(when))


def _call_page(when: float, cmd: str, why: str):
    from yvsai.ui import dialog as D

    facts = [("Asked at", _stamp(when))]
    if why:
        facts.append(("Why", why))
    return D.Page(
        D.DETAIL,
        "A call nobody answered",
        facts=facts,
        about=(
            "It did not run, and it was not refused: nobody was here to "
            "answer. Ask for it again with somebody here."
        ),
        code=str(cmd).splitlines() or [""],
        tabs=[("", [D.back_row()])],
    )


def _spec():
    """A list to read, never a queue to act from."""
    from yvsai.ui import dialog as D

    entries = list(approvals.deferred)
    rows = []
    for i, (when, cmd, why) in enumerate(entries, 1):
        rows.append(
            D.Row(
                f"d{i}",
                D.one_line(cmd),
                D.ACTION,
                help=(why[:1].upper() + why[1:])
                if why
                else "No reason given.",
                tail=_stamp(when),
                words=why,
                page=lambda e=(when, cmd, why): _call_page(*e),
            )
        )
    rows.append(
        D.Row(
            "clear",
            "Forget the record",
            D.ACTION,
            help=(
                "Drops this list. None of these ran and none was refused; "
                "forgetting them changes nothing else."
            ),
            line=lambda _v: "/deferred clear",
            closes=True,
        )
    )
    n = len(entries)
    return D.Spec(
        "Deferred",
        [("", rows)],
        subtitle=f"{n} call{'' if n == 1 else 's'} nobody answered",
        placeholder="Search deferred calls…",
    )


@command(
    "deferred",
    "approval questions nobody was there to answer",
    group="tools",
    verbs={
        "clear": "discard the record of tools the model reached for and lacked"
    },
    view=True,
    live=True,
    dialog=True,
)
def cmd_deferred(app, arg: str = "") -> None:
    t, R = app.t, render
    verb = (arg or "").strip().lower()

    if verb == "clear":
        n = len(approvals.deferred)
        approvals.deferred.clear()
        approvals.take_deferred_news()
        R.ok(f"cleared {n}", t)
        return

    if not approvals.deferred:
        R.info(
            "nothing deferred — every gated call was either approved or "
            "asked while somebody was here",
            t,
        )
        return

    import yvsai.commands as C

    if C.open_dialog(app, _spec):
        return
    lines = []
    for when, cmd, why in approvals.deferred:
        stamp = time.strftime("%H:%M", time.localtime(when))
        lines.append(f"  {stamp}  {cmd}")
        if why:
            lines.append(f"          {why}")
    lines += [
        "",
        "  none of these ran, and none was refused — UNANSWERED is not a",
        "  denial. Ask again with somebody here · /deferred clear forgets",
    ]
    C.show_panel(app, "deferred", lines)
