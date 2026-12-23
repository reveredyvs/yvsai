"""`/init`: write this repo an AGENTS.md."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.core import projectdoc
from yvsai.ui import render


@command(
    "init",
    "write this repo an AGENTS.md · --force revises an existing one",
    group="session",
    verbs={
        "write": "write this repo an AGENTS.md, where it has none",
        "force": "revise the instructions file it has, keeping what its "
        "author wrote",
    },
    verb_aliases={"force": ("--force", "-f")},
    dialog=True,
)
def cmd_init(app, arg: str = "") -> None:
    """`write` is the bare form for the dialog's row, since a row sending
    `/init` would open the dialog again."""
    t, R = app.t, render
    flag = (arg or "").strip()
    here = projectdoc.find()
    if not flag:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _init_spec(here)):
            return
    elif flag not in ("write", "force", "--force", "-f"):
        # `startswith("force")` made `/init forceps` forced and
        # swallowed every other word in silence.
        R.error(f"unknown: /init {flag} — the only flag is --force", t)
        return
    forced = flag not in ("", "write")

    if here is not None and not forced:
        R.warn(projectdoc.init_refusal(here), t)
        return

    target = projectdoc.init_target()
    if here is not None:
        brief = projectdoc.revise_brief(here)
        R.info(f"revising {here.name}", t)
    else:
        brief = projectdoc.init_brief(target)
        R.result_row("Init", str(target), t, path=True, tail="writing")

    app._project_doc_pending = True
    app._submit(brief, echo=False)


def _init_spec(here):
    """Bare `/init`: whether the repo has an instructions file of any name,
    then Write one (`/init write`) and Revise it (`/init --force`), the one
    that does not fit off with its reason, and Back."""
    from yvsai.commands.session import root_back_row
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    target = projectdoc.init_target()
    folder = W.home(target.parent if here is None else here.parent)
    fact = (
        "none: no instructions file"
        if here is None
        else projectdoc.display(here)
    )
    rows = [
        D.Row(
            "write",
            "Write one",
            D.ACTION,
            help=f"The model surveys the repo and writes {target.name} "
            "with write_file, behind the approval every write carries.",
            tail=f"writes {target.name}",
            line=lambda _v: "/init write",
            off=(
                f"{projectdoc.display(here)} is here already; revise it "
                "instead"
                if here is not None
                else ""
            ),
            closes=True,
            live=False,
        ),
        D.Row(
            "revise",
            "Revise it",
            D.ACTION,
            help="The model brings the file up to date and leaves alone "
            "what it need not change: it is its author's account.",
            tail="keeps what its author wrote",
            line=lambda _v: "/init --force",
            off="there is no file here to revise" if here is None else "",
            closes=True,
            live=False,
        ),
        root_back_row("nothing is written"),
    ]
    return D.Spec(
        "Init",
        [("", rows)],
        start="revise" if here is not None else "write",
        facts=[("Here", fact), ("Folder", folder)],
        text="A repo's instructions for agents: its commands, conventions "
        "and traps, read whole into every request.",
    )
