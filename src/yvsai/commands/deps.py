"""`/deps`: what this machine is missing, and installing it."""

from __future__ import annotations

from yvsai.commands import Item, command
from yvsai.core import deps as D
from yvsai.tools import sudo
from yvsai.ui import render


# How each kind of helper arrives, in the words a row says it.
_HOW = {
    D.APT: "a system package",
    D.PIP: "a Python package",
    D.NPM: "a node package",
    D.SYS: "by hand",
}
_HOW_LONG = {
    D.APT: (
        "A system package: /deps install queues one sudo line for all of "
        "them, which you read and run through /sudo. Nothing privileged "
        "runs from here."
    ),
    D.PIP: (
        "A Python package: /deps install puts it in its own environment, "
        "with no privilege."
    ),
    D.NPM: "A node package: fetched on demand when it is first used.",
    D.SYS: "Neither installs it: a setting or a service, to fix by hand.",
}


def _sentence(text: str) -> str:
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".!?" else text + "."


def _install_row():
    from yvsai.ui import dialog as Dlg

    return Dlg.Row(
        "install",
        "Install what is missing",
        Dlg.ACTION,
        help=(
            "Installs the Python packages into their own environment and "
            "queues one sudo line for the system ones, for you to run "
            "through /sudo."
        ),
        line=lambda _v: "/deps install",
        closes=True,
    )


def _need_page(n):
    from yvsai.ui import dialog as Dlg

    facts = [("For", n.why)]
    if n.packages:
        facts.append(("Installs", " ".join(n.packages)))
    facts.append(("Arrives as", _HOW.get(n.kind, n.kind)))
    rows = [Dlg.back_row()]
    if n.kind in (D.APT, D.PIP):
        rows.insert(0, _install_row())
    return Dlg.Page(
        Dlg.DETAIL,
        n.key,
        facts=facts,
        about=f"By hand: {n.note}" if n.note else _HOW_LONG.get(n.kind, ""),
        tabs=[("", rows)],
    )


def _spec(gone):
    """Bare `/deps`: each missing helper, what it is for, and how it arrives;
    Enter opens its page."""
    from yvsai.ui import dialog as Dlg

    rows = [
        Dlg.Row(
            n.key,
            n.key,
            Dlg.ACTION,
            help=_sentence(n.why),
            tail=_HOW.get(n.kind, ""),
            words=f"{n.why} {' '.join(n.packages)}",
            page=lambda n=n: _need_page(n),
        )
        for n in gone
    ]
    if any(n.kind in (D.APT, D.PIP) for n in gone):
        rows.append(_install_row())
    k = len(gone)
    return Dlg.Spec(
        "Missing helpers",
        [("", rows)],
        subtitle=f"{k} missing",
        placeholder="Search helpers…",
    )


@command(
    "deps",
    "what this machine is missing for the app and its tools · install",
    group="system",
    verbs={
        "install": "install the optional dependencies that are missing "
        "here, or the one named",
    },
    view=True,
    lists=("install",),
    choices=lambda _app: [
        Item("", label="/deps", hint="what is missing"),
        Item("install", hint="install what is missing"),
    ],
    live=True,
    dialog=True,
)
def cmd_deps(app, arg: str = "") -> None:
    t, R = app.t, render
    words = (arg or "").strip().lower().split()
    verb = words[0] if words else ""
    gone = D.missing()

    # `/deps install <name>`, one helper: the setup's helpers step sends it
    # for the row it is on, so a yes there installs that one alone.
    if verb == "install" and len(words) > 1:
        name = words[1]
        one = [n for n in gone if n.key.lower() == name]
        if not one:
            R.info(f"{name} is not missing — nothing to install", t)
            return
        gone = one
    elif words:
        verb = " ".join(words)

    if not gone:
        R.ok("nothing missing — every helper this program uses is here", t)
        return

    if verb != "install":
        import yvsai.commands as C

        if not verb and C.open_dialog(app, lambda: _spec(gone)):
            return
        # A table, because the reason matters more than the name: the
        # decision is whether you want the feature, not whether you
        # recognise the package.
        lines = []
        for n in gone:
            lines.append(f"  {n.key:<14} {n.why}")
        p = D.plan(gone)
        lines.append("")
        if p.apt:
            lines.append(f"  system:  sudo {p.apt}")
        if p.pip:
            lines.append(f"  python:  {len(p.pip)} packages, no root")
        if p.npm:
            lines.append(f"  node:    {' '.join(p.npm)}, fetched on demand")
        for m in p.manual:
            lines.append(f"  by hand: {m}")
        lines += ["", "  /deps install does the first two"]
        C.show_panel(app, "missing", lines, rows=min(20, len(lines)))
        return

    p = D.plan(gone)
    # The half that needs nobody's permission, first, so a box that only
    # wanted the Python packages is finished without a password prompt.
    if p.pip:
        R.info(f"installing {len(p.pip)} python packages…", t)
        for cmd in D.venv_commands(p.pip):
            app.shell(cmd, wake=False)
    if p.npm:
        R.info("node packages are fetched on demand — nothing to do", t)
    if p.apt:
        sudo.request(p.apt, "install the helpers /deps found missing")
        R.warn("one privileged command is queued — /sudo to read it", t)
        R.info("/sudo run 1 runs it", t)
    for m in p.manual:
        R.info(f"by hand: {m}", t)
