"""`/update`: `yvsai update` from inside the app."""

from __future__ import annotations

import threading
import time

from yvsai.commands import command
from yvsai.ui import render

# The `updates` setting's values as a user says them.
CHECK_WORDS = {
    "auto": "installs by itself",
    "notify": "says, installs nothing",
    "off": "never asks",
}


def _ago(at) -> str:
    try:
        s = max(0, time.time() - float(at))
    except (TypeError, ValueError):
        return "never"
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86_400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86_400)} days ago"


def _spec(app):
    """The page, from memory and one read of the state file."""
    from yvsai import __version__, paths
    from yvsai.core import update
    from yvsai.ui import dialog as Dlg

    state = update._load(paths.update_file())
    waiting = state.get("installed")
    waiting = str(waiting) if update.newer(waiting, __version__) else ""
    failed = state.get("failed")
    failed = (
        str(failed.get("version") or "") if isinstance(failed, dict) else ""
    )
    install_said = (
        "Installs the newest from npm in the background, and says to "
        "restart when it is done. Where npm's folder needs sudo it names "
        "the command instead; nothing here asks for a password."
    )
    rows = [
        Dlg.Row(
            "check",
            "Check now",
            Dlg.ACTION,
            help="Asks npm's registry whether a newer yvsai is out, and "
            "installs nothing.",
            tail=f"last looked {_ago(state.get('checked_at'))}",
            line=lambda _v: "/update check",
            closes=True,
            live=False,
        ),
        Dlg.Row(
            "install",
            "Install the newest",
            Dlg.ACTION,
            help=install_said,
            tail=(
                f"{waiting} waits for a restart"
                if waiting
                else f"{failed} failed last time"
                if failed
                else ""
            ),
            line=lambda _v: "/update install",
            closes=True,
            live=False,
        ),
        Dlg.Row(
            "updates",
            "Every ten minutes",
            Dlg.CHOICE,
            help=(
                "How the check a terminal runs every ten minutes answers: "
                "auto installs a newer yvsai and says to restart, notify "
                "only says it is out, off never asks the registry."
            ),
            get=lambda: str(app.settings.get("updates", "auto")),
            default="auto",
            values=tuple(CHECK_WORDS),
            show=lambda v: CHECK_WORDS.get(str(v), str(v)),
            line=lambda v: f"/set updates {v}",
        ),
    ]
    sub = f"this is {__version__}"
    if waiting:
        sub += f" · {waiting} installed, restart to use it"
    return Dlg.Spec(
        "Update",
        [("", rows)],
        subtitle=sub,
        placeholder="Search updates…",
    )


def _install(app, looked) -> None:
    from yvsai import __version__
    from yvsai.core import update

    t = getattr(app, "t", None)
    render.notice_row(
        "Update",
        f"{__version__} → {looked.version} · installing in the background,"
        " said here when npm is done",
        t,
        mark="⬆",
    )

    def work() -> None:
        try:
            out = update.run("auto", __version__, force=True)
        except Exception:  # noqa: BLE001
            out = update.Outcome("failed", looked.version, looked.command)
        app._tell_update(out, asked=True)

    threading.Thread(target=work, daemon=True, name="update-now").start()


@command(
    "update",
    "install a newer yvsai from npm now, or say this one is the newest",
    group="system",
    verbs={
        "check": "say whether a newer yvsai is out, and install nothing",
        "install": "install the newest from npm now, in the background",
    },
    dialog=True,
)
def cmd_update(app, arg: str = "") -> None:
    import yvsai.commands as C
    from yvsai import __version__
    from yvsai.core import update

    t = getattr(app, "t", None)
    verb = (arg or "").strip().lower()
    if not verb and C.open_dialog(app, lambda: _spec(app)):
        return
    looked = update.run("notify", __version__, force=True)
    installable = looked.kind == "available" and not looked.command.startswith(
        "sudo "
    )
    if verb == "check" or not installable:
        render.notice_row(
            "Update", update.row(looked, __version__), t, mark="⬆"
        )
        return
    _install(app, looked)
