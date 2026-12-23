"""The queue of privileged commands the model has asked for."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.tools import sudo
from yvsai.ui import render


@command(
    "sudo",
    "privileged commands the model asked for",
    group="wards",
    choices=lambda _app: [
        # "list" rather than an empty value: an empty one is how a
        # free-text command marks itself
        Item("list", hint="what is queued"),
        Item(
            "run", hint="execute one, with a password prompt", prompt="number"
        ),
        Item("drop", hint="discard one", prompt="number"),
    ],
    verbs={
        "run": "run one, with a graphical password prompt",
        "drop": "discard a queued request unrun",
    },
    free=True,
    view=True,
    dialog=True,
)
def cmd_sudo(app, arg: str = "") -> None:
    t, R = app.t, render
    verb, _, rest = (arg or "").partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()

    if verb in ("run", "drop"):
        try:
            n = int(rest)
        except ValueError:
            R.error(f"usage: /sudo {verb} <number>", t)
            return
        try:
            item = sudo.take(n)
        except IndexError as e:
            R.error(str(e), t)
            return
        if verb == "drop":
            R.ok(f"dropped: {item.command}", t)
            return
        # Through the same path a typed !command takes: graphical
        # prompt, and -k first so the credential lasts exactly this one
        # command.
        R.info(item.as_shell(), t)
        app.shell(item.as_shell()[1:], wake=True)
        return

    if not sudo.pending:
        R.info("nothing queued — the model asks with sudo_request", t)
        return
    import yvsai.commands as C

    if not verb and C.open_dialog(app, _sudo_spec):
        return

    lines = []
    for i, item in enumerate(sudo.pending, 1):
        lines.append(f"  {i}  {item.as_shell()}")
        lines.append(f"      {item.why}")
    lines += ["", "  /sudo run <n> runs it · /sudo drop <n> discards it"]
    C.show_panel(app, "sudo queue", lines)


def _typed(item) -> str:
    """The request as a user would read it in a list: the command, with the `!`
    that only says which door runs it left for the page."""
    shell = item.as_shell()
    return shell[1:] if shell.startswith("!") else shell


def _sudo_spec():
    """The queue, one row a request, and a page behind each: the command as it
    would run and why the model asked, then Run…, Drop and Back."""
    from yvsai.ui import dialog as D

    def page(i: int, item) -> D.Page:
        return D.Page(
            D.DETAIL,
            _typed(item),
            facts=[("Asked because", item.why)],
            about=(
                "It runs through the ! shell with -k, so the password "
                "lasts this one command, asked for in a window of its own."
            ),
            code=[item.as_shell()],
            tabs=[
                (
                    "",
                    [
                        D.Row(
                            "run",
                            "Run…",
                            D.ACTION,
                            help="Runs it now; your password is asked for "
                            "in a window of its own.",
                            tail="asks for your password",
                            line=lambda _v, i=i: f"/sudo run {i}",
                            closes=True,
                            live=False,
                        ),
                        D.Row(
                            "drop",
                            "Drop",
                            D.ACTION,
                            help="Discards the request unrun; the model can "
                            "ask again.",
                            tail="discards it unrun",
                            line=lambda _v, i=i: f"/sudo drop {i}",
                            closes=True,
                            live=False,
                        ),
                        D.back_row(),
                    ],
                )
            ],
        )

    rows = [
        D.Row(
            str(i),
            _typed(item),
            D.ACTION,
            help="Opens the request: the command whole, why it was asked "
            "for, and Run or Drop.",
            tail=item.why,
            page=lambda i=i, item=item: page(i, item),
            words=item.why,
        )
        for i, item in enumerate(sudo.pending, 1)
    ]
    n = len(rows)
    return D.Spec(
        "Sudo requests",
        [("requests", rows)],
        subtitle=f"{n} waiting",
        placeholder="Search requests…",
        about="Privileged commands the model asked for with sudo_request.",
    )
