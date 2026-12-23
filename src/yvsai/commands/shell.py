"""/shell: the user's own shell, in a pane under the conversation."""

from __future__ import annotations

import os

from yvsai.commands import command
from yvsai.ui import render


@command(
    "shell",
    "open a shell of your own under the conversation, in this folder; "
    "/shell again closes it",
    group="tools",
    view=True,
    live=True,
)
def cmd_shell(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.ui import shellpane

    pane = getattr(getattr(app, "screen", None), "shell_pane", None)
    if pane is None:
        # A child, `-p` or the phone: nobody here can type into a
        # shell.
        R.warn("there is no terminal here to open a shell in", t)
        return
    if pane.is_open():
        pane.close()
        return
    if not pane.available():
        R.warn(shellpane.NEEDS_PYTE, t)
        return
    # The session's working folder: a session driving a sandbox points
    # `cwd` inside it, and the user's shell is on this machine.
    cwd = getattr(app, "cwd", None) or os.getcwd()
    if not os.path.isdir(cwd):
        cwd = os.getcwd()
    err = pane.open(cwd)
    if err:
        R.error(err, t)
