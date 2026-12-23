"""`/trust`: whether this folder's own files are read into the prompt."""

from __future__ import annotations

import os
from pathlib import Path

from yvsai.commands import command
from yvsai.core import changes, trust
from yvsai.ui import render

LATER = "next /new or start"
NOW = "in force now"
# The most of a path the card and the page name on their top rule.
PATH_CELLS = 32

# What trusting reads in, short enough for the description's two rows at 80
# columns, where the real screen cut the first wording.
WHAT = (
    "its instructions files are read in as the project's rules, its "
    ".yvsai/workflows and plugin suggestions offered"
)


def _shown(p) -> str:
    """A path as a user reads it, the home as `~`."""
    home = os.path.realpath(os.path.expanduser("~"))
    s = str(p)
    if s == home:
        return "~"
    if s.startswith(home + os.sep):
        return "~" + s[len(home) :]
    return s


def _short(p, cells: int = PATH_CELLS) -> str:
    """`_shown(p)` cut from the left at a folder boundary where it is longer
    than `cells`, the last folders being the ones that say which."""
    s = _shown(p)
    if len(s) <= cells:
        return s
    tail = s[-(cells - 1) :]
    cut = tail.find(os.sep)
    if 0 <= cut < len(tail) - 1:
        tail = tail[cut:]
    return "…" + tail


def _here() -> str:
    """The folder the answer is about: this terminal's, as the gate holds it,
    or the working folder where no gate was installed."""
    return trust.folder() or os.path.realpath(os.getcwd())


def _above(folder: str) -> str:
    """The folder above `folder` that trusts it, or ""."""
    by = trust.covered_by(folder)
    return by if by and by != folder else ""


def _file_here():
    """What trusting this folder would read in, as the project file is found or
    None."""
    try:
        from yvsai.core import projectdoc

        return projectdoc.compose(Path(_here()), expand=False)
    except Exception:  # noqa: BLE001
        return None


def _unsent(app) -> bool:
    """Nothing of this process's prefix has gone out yet: the cache head is the
    first request's front, kept once one is built."""
    return getattr(app, "_cache_head", None) is None


def _at_once(app) -> bool:
    """Whether a change made now is in force at the first message rather than
    the next cold point: the gate is asking and nothing was sent."""
    return trust.asking() and _unsent(app)


def _when(app) -> str:
    return "from the first message" if _at_once(app) else f"from the {LATER}"


def wanted() -> bool:
    """Whether a terminal puts the card up: it asks, and its folder's own files
    are being withheld."""
    return trust.asking() and trust.withheld()


@command(
    "trust",
    "whether this folder's own instructions and workflows are read in",
    group="wards",
    verbs={
        "on": "trust this folder: read its instructions file into the "
        "prompt and offer its workflows",
        "off": "stop trusting this folder: keep its own files out of "
        "the prompt",
    },
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: arg.split()[:1] in (["on"], ["off"]),
)
def cmd_trust(app, arg: str = "") -> None:
    import yvsai.commands as C

    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: trust_spec(app)):
        return
    verb = said.split()[0].lower() if said else ""
    if verb in ("on", "off"):
        _set(app, verb == "on")
        return
    for line in status_lines():
        render.info(line, changes._theme(app))


def status_lines() -> list[str]:
    """The page in lines, for a process with no screen to put it on."""
    here = _here()
    above = _above(here)
    if trust.trusted(here):
        state = f"trusted through {_shown(above)}" if above else "trusted"
        how = (
            f"/trust off in {_shown(above)} stops it"
            if above
            else "/trust off stops it"
        )
    else:
        state, how = "not trusted", "/trust on trusts it"
    lines = [f"{_shown(here)}: {state}", f"  trusted, {WHAT}", f"  {how}"]
    if not trust.asking():
        lines.append("  this terminal reads every folder: YVSAI_NO_TRUST")
    return lines


def _set(app, want: bool) -> None:
    t = changes._theme(app)
    here = _here()
    was = trust.trusted(here)
    if want:
        trust.trust(here)
    else:
        above = _above(here)
        if above:
            # One row, the folder above on it and the sentence
            # behind it.
            render.result_row(
                "Trust",
                str(above),
                t,
                mark="⚠",
                path=True,
                tail="trusted above",
                lines=[
                    f"{_shown(here)} is trusted through {_shown(above)}; "
                    f"/trust off there stops it for every folder under it"
                ],
            )
            return
        trust.untrust(here)
    now = trust.trusted(here)
    tail = LATER
    when = _when(app)
    if now != was and _at_once(app):
        # Nothing sent yet: the answer is retaken with the prefix's
        # other frozen parts, and the first request carries it.
        from yvsai.core import projectdoc

        projectdoc.refresh()
        tail = NOW
    meaning = (
        f"this folder's own files are read in {when}: {WHAT}"
        if now
        else f"this folder's own files are kept out of the prompt {when}"
    )
    changes.changed(app, "trust", was, now, tail=tail, meaning=meaning)


def trust_spec(app):
    """The bare form's page: the folder, whether it is trusted, and the move
    that changes it."""
    from yvsai.ui import dialog as D

    here = _here()
    on = trust.trusted(here)
    above = _above(here)
    when = _when(app)
    rows = [
        D.Row(
            "trust",
            "Trust this folder",
            D.PICK,
            help=f"{WHAT[0].upper()}{WHAT[1:]}, {when}.",
            line=lambda _v: "/trust on",
            closes=True,
            off="already trusted" if on else "",
            # A pick row with no tail draws its description beside
            # it, cut, over the same words drawn whole under the
            # list.
            tail="read its files in",
        ),
        D.Row(
            "untrust",
            "Stop trusting",
            D.PICK,
            help=f"Its own files are kept out of the prompt {when}; the "
            "model can still open them as it works.",
            line=lambda _v: "/trust off",
            closes=True,
            tail="keep them out",
            off=(
                f"trusted through {_shown(above)}: /trust off there"
                if above
                else ("" if on else "not trusted")
            ),
        ),
    ]
    state = "trusted" if on else "not trusted"
    return D.Spec(
        "Trust",
        [("", rows)],
        start="untrust" if on and not above else "trust",
        subtitle=f"{_short(here)} · {state}",
    )


def card_spec(app, on_close):
    """The card at a terminal's start in a folder nobody trusted."""
    from yvsai.ui import dialog as D

    here = _here()
    doc = _file_here()
    first = None
    if doc is not None:
        first = (
            doc.main or doc.local or (doc.rules[0][0] if doc.rules else None)
        )
    # The file by its path where it is not this folder's own: trusting a
    # folder inside a repository reads the repository's file.
    if doc is None or first is None:
        what = "Its instructions file, once it has one,"
    elif str(doc.root) == here:
        what = f"Its {doc.label}"
    else:
        what = _short(first)
    rows = [
        D.Row(
            "yes",
            "Yes, trust this folder",
            D.PICK,
            help=f"{what} is read in as the project's rules, and its "
            ".yvsai/workflows and plugin suggestions are offered.",
            line=lambda _v: "/trust on",
            closes=True,
            tail="read its files in",
        ),
        D.Row(
            "no",
            "No, not now",
            D.PICK,
            help="Nothing of it is read into the prompt; the model can "
            "still open its files as it works. Asked again at the next "
            "start here.",
            line=lambda _v: "",
            closes=True,
            tail="ask again next start",
        ),
    ]
    return D.Spec(
        "Do you trust the files in this folder?",
        [("", rows)],
        on_close=on_close,
        subtitle=_short(here),
    )


# --------------------------------------------------------------------------
# the project_doc tool

# The terminal the gate answers to, for the tool a change adds: its `gate_tool`
# is what every tool registered after boot goes through.
_app = None


def sync_tool(app=None) -> bool:
    """`project_doc` offered only while the prefix carries the file."""
    from yvsai.core import projectdoc
    from yvsai.tools.registry import registry

    name = "project_doc"
    if trust.withheld() or not projectdoc.exists():
        registry.tools.pop(name, None)
        registry.parked.pop(name, None)
        registry.unparked.discard(name)
        return False
    if name in registry.tools or name in registry.parked:
        return True
    from yvsai.tools.project_doc import ProjectDoc

    tool = ProjectDoc()
    registry.add_tool(tool)
    gate = getattr(app if app is not None else _app, "gate_tool", None)
    if callable(gate):
        try:
            gate(tool)
        except Exception:  # noqa: BLE001
            pass
    return True


def wire(app) -> None:
    """Keep the tool beside the answer for this terminal: told by the gate
    whenever a cold point moves it (`trust.on_change`)."""
    global _app
    _app = app
    trust.on_change = lambda _now: sync_tool(app)


def ask(app, after) -> None:
    import yvsai.commands as C

    told: list[int] = []

    def closed() -> None:
        if told:
            return
        told.append(1)
        _then(app, after)

    if not C.open_dialog(app, lambda: card_spec(app, closed)):
        after()


def _then(app, after) -> None:
    """Run `after` once no worker runs, and what it queued for a pre-run walk
    that is long over: the card closes on a key, after the walk."""
    w = getattr(app, "_worker", None)
    if w is not None and w.is_alive():

        def wait() -> None:
            w.join()
            app._schedule(lambda: _then(app, after))

        import threading

        threading.Thread(target=wait, daemon=True, name="trust-card").start()
        return
    q = app.screen.app.pre_run_callables
    n = len(q)
    after()
    new = q[n:]
    del q[n:]
    for fn in new:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass
