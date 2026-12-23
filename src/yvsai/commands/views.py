"""Views over state the model could see and the user could not."""

from __future__ import annotations

import os

from yvsai.commands import command
from yvsai.ui import render


@command(
    "peers",
    "who else is working in this directory, and on what",
    group="agents",
    view=True,
    live=True,
    dialog=True,
)
def cmd_peers(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.core import roster

    import yvsai.commands as C

    rows = roster.live(os.getcwd())
    others = [r for r in rows if not roster.is_mine(r)]
    if not others:
        R.info(f"nobody else here — {os.getcwd()}", t)
        return
    if C.open_dialog(app, lambda: _peers_spec(rows)):
        return
    R.console().print(
        f"  [{t.muted}]{len(others)} other(s) in {os.getcwd()}[/]"
    )
    for r in others:
        what = " · ".join(x for x in (r.title, r.goal) if x)
        kind = "" if r.kind == "terminal" else f" ({r.kind})"
        R.console().print(
            f"  [{t.accent}]{R.esc(r.name)}[/]{kind}  [{t.muted}]pid {r.pid}[/]"
            + (f"  {R.esc(what)}" if what else "")
        )
    R.console().print(
        f"  [{t.muted}]peer_message is how the model reaches one; "
        f"they see the same directory[/]"
    )


@command(
    "scratch",
    "the model's scratch pad, the working notes it keeps for itself",
    group="memory",
    view=True,
    live=True,
)
def cmd_scratch(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.tools import scratch

    text = scratch._read()
    if not text.strip():
        R.info(
            "scratch pad is empty — the model writes it with scratch_write", t
        )
        return
    for ln in text.splitlines():
        R.console().print(f"  [{t.text}]{R.esc(ln)}[/]")


def _peers_spec(rows):
    """The terminals in this folder, this one first, then the others as the
    roster lists them, oldest first."""
    from yvsai.core import roster
    from yvsai.ui import dialog as D

    mine = [r for r in rows if roster.is_mine(r)]
    order = mine + [r for r in rows if not roster.is_mine(r)]
    out = []
    for r in order:
        me = roster.is_mine(r)
        out.append(
            D.Row(
                r.name,
                D.one_line(r.name),
                D.PICK,
                get=lambda me=me: me,
                page=lambda r=r, me=me: _peer_page(r, me),
                meta=_peer_meta(r),
                tail="this terminal" if me else _peer_kind(r),
                words=D.one_line(r.doing),
            )
        )
    return D.Spec(
        "Terminals here",
        [("", out)],
        subtitle=f"{len(out)} here",
        placeholder="Search terminals…",
        about="The model reaches one with peer_message; they share this "
        "folder.",
    )


def _peer_kind(r) -> str:
    from yvsai.ui import dialog as D

    if r.kind == "terminal":
        return "terminal"
    if r.parent:
        return f"{D.one_line(r.kind)} of {D.one_line(r.parent)}"
    return D.one_line(r.kind)


def _peer_meta(r) -> str:
    from yvsai.core import roster

    parts = []
    if r.started:
        parts.append(
            f"since {roster.stamp(r.started)} ({roster.ago(r.started)})"
        )
    state = roster.state(r)
    if state:
        parts.append(state)
    if r.doing:
        parts.append(r.doing)
    return " · ".join(parts)


def _peer_page(r, me: bool):
    """A roster row's facts, and Back: the process, when it started, what it is
    doing, its goal and title, the last file it wrote here and the folder it is
    working in."""
    from yvsai.core import roster
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    facts = [("Kind", "this terminal" if me else _peer_kind(r))]
    if r.pid:
        facts.append(("Process", str(r.pid)))
    if r.started:
        facts.append(
            ("Since", f"{roster.stamp(r.started)} ({roster.ago(r.started)})")
        )
    facts.append(("State", roster.state(r) or "has not said"))
    facts.append(("Goal", r.goal or "—"))
    facts.append(("Title", r.title or "—"))
    try:
        edit = roster.last_edit(r.cwd or os.getcwd(), r)
    except Exception:  # noqa: BLE001
        edit = None
    if edit:
        when = (
            roster.stamp(float(edit.get("at") or 0)) if edit.get("at") else ""
        )
        facts.append(
            (
                "Last edit",
                " · ".join(x for x in (str(edit.get("path", "")), when) if x),
            )
        )
    if r.cwd:
        facts.append(("Folder", render.elide(W.home(r.cwd), 60)))
    return D.Page(
        D.DETAIL,
        D.one_line(r.name),
        facts=facts,
        about="Nothing is sent from here: the model reaches it with "
        "peer_message, which says what was done beside what is asked.",
        tabs=[("", [D.back_row()])],
    )
