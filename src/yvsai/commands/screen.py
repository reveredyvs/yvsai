"""`/screen`: which of three states the private screen is in, the switch that
lets the two that are not fenced run, the switch that opens a view-only window
on it (`watch`), and `install`.
"""

from __future__ import annotations

import shutil

from yvsai import commands
from yvsai.commands import command
from yvsai.ui import render
from yvsai.ui.palette import Item


@command(
    "screen",
    "a private screen the agent can look at and act on",
    group="tools",
    choices=lambda app: [
        Item(
            "private",
            hint="switch the private screen on or off",
            choices=lambda _app: [
                Item(
                    "on",
                    label="private · on",
                    hint="agree to the screen's state, asking where it is "
                    "not fenced",
                ),
                Item(
                    "off",
                    label="private · off",
                    hint="stop the screen and forget the agreement",
                ),
            ],
        ),
        Item(
            "watch",
            hint="open a view-only window showing the private screen",
            choices=lambda _app: [
                Item(
                    "on",
                    label="watch · on",
                    hint="show the screen in a window you can only look at",
                ),
                Item(
                    "off",
                    label="watch · off",
                    hint="close that window and stop opening it",
                ),
            ],
        ),
        Item(
            "install",
            hint="fetch an X server for a machine that has none, with no "
            "administrator's rights",
        ),
    ],
    verbs={
        "private": "switch the private screen on or off, asking first "
        "where it is not fenced",
        "watch": "open a view-only window that shows the private screen "
        "on your own display, or close it with off",
        "install": "fetch the X server a private screen runs on, for a "
        "machine that has none and nobody to install one",
        "status": "the screen's state in full: its fence and what it can "
        "reach, what is on it, who agreed, and the watch window",
    },
    # A download that lands on disk and is then run: asked on the approval
    # card, as `/server install` is.
    confirm=("install",),
    view=True,
    live=True,
    lists=("status",),
    dialog=True,
)
def cmd_screen(app, arg: str = "") -> None:
    said = (arg or "").split()
    if not said and commands.open_dialog(app, lambda: _screen_spec(app)):
        return
    if not said or said[0].lower() == "status":
        _view(app)
        return
    # The dispatcher has resolved the verb: `private`, `watch` or
    # `install`.
    how = said[1].lower() if len(said) > 1 else ""
    if said[0].lower() == "watch":
        _watch(app, how if len(said) <= 2 else "?")
        return
    if said[0].lower() == "install":
        _install(app, said[1:])
        return
    if how == "on" and len(said) == 2:
        _private_on(app)
    elif how == "off" and len(said) == 2:
        _private_off(app)
    else:
        render.error("/screen private takes on or off", app.t)


# Helpers below the handler, never between it and its decorator: a function
# there is what `@command` would register.


def _screen_spec(app):
    """The screen in words: a row that says the state and opens its page, the
    watch window's switch, the whole view and the install."""
    from yvsai.core.screen import consent, watch
    from yvsai.ui import dialog as D

    try:
        state, running = consent.judged()
    except Exception:  # noqa: BLE001
        state, running = "", False
    s = _current()
    word = _WORD.get(state, "starting")

    def watching() -> bool:
        try:
            return bool(watch.wanted())
        except Exception:  # noqa: BLE001
            return False

    rows = [
        D.Row(
            "private",
            "Screen",
            D.TEXT,
            help=_said(_state_line(state)),
            get=lambda: _now(s, running, short=True),
            show=lambda v: v,
            page=lambda: _screen_page(app, state, running, s),
        ),
        D.Row(
            "watch",
            "Watch window",
            D.TOGGLE,
            help="A view-only window on your own display that shows the "
            "private screen while the model works on it.",
            get=watching,
            line=lambda v: f"/screen watch {'on' if v else 'off'}",
        ),
        D.Row(
            "status",
            "Full status",
            D.ACTION,
            help="Every row of it: the fence and what it reaches, what is "
            "on the screen, who agreed and the watch window.",
            line=lambda _v: "/screen status",
            closes=True,
        ),
        D.Row(
            "install",
            "Install an X server…",
            D.ACTION,
            help="Fetches the X server a private screen runs on, for a "
            "machine that has none; asks first.",
            off=_install_off(),
            line=lambda _v: "/screen install",
            closes=True,
        ),
    ]
    return D.Spec(
        "Private screen",
        [("", rows)],
        subtitle=word,
        placeholder="Search screen settings…",
    )


def _said(line: str) -> str:
    """A view's row as a sentence: capitalised, with its stop."""
    line = line.strip()
    if not line:
        return ""
    line = line[0].upper() + line[1:]
    return line if line.endswith(".") else line + "."


def _current():
    from yvsai.core.screen import private

    try:
        return private.current()
    except Exception:  # noqa: BLE001
        return None


def _now(s, running: bool, short: bool = False) -> str:
    """Where the screen is, in the view's words: the display it runs on,
    stopping, or not running."""
    if running and s is not None and getattr(s, "alive", False):
        where = "" if short else "display "
        return f"running on {where}:{s.number}"
    if running:
        return "stopping"
    return "not running"


def _owed(app, state: str, running: bool) -> tuple:
    """What `/screen private on` would ask: the fence card's text, or None
    where it asks none, and whether the opt-in to send what the screen shows to
    a hosted model is owed."""
    from yvsai.core.screen import consent

    card = _card_text(state, running) if consent.carded != state else None
    remote = getattr(app, "remote", None)
    share = consent.protected() and remote is not None and not consent.shared
    return card, share


def _nothing_owed(state: str) -> str:
    """Why there is nothing to agree to, as `/screen private on` says it when
    it asks nothing."""
    from yvsai.core.screen import consent

    if state == "fenced":
        return "fenced — nothing to agree to"
    if consent.carded == state or consent.shared:
        return "already agreed for this session"
    return "nothing to agree to on a model that runs here"


def _screen_page(app, state: str, running: bool, s):
    """The screen's page: its fence, where it is and who agreed, what it can
    reach, then agreeing and stopping."""
    from yvsai.core.screen import consent, private
    from yvsai.ui import dialog as D

    word = _WORD.get(state, "starting")
    alive = s is not None and bool(getattr(s, "alive", False))
    facts = [("Fence", word), ("Now", _now(s, running))]
    if running and alive:
        facts.append(("On it", _on_it(s)))
    if state in ("unsealed", "no_namespace"):
        if consent.carded == state:
            agreed = "yes, for this session"
        elif consent.carded in _WORD:
            agreed = f"to a {_WORD[consent.carded]} screen's card, not this"
        else:
            agreed = "not yet"
        facts.append(("Agreed", agreed))
    remote = getattr(app, "remote", None)
    if remote is not None:
        where = getattr(remote, "name", "") or "the hosted model"
        if state == "fenced":
            hosted = f"what it shows goes to {where}, as anything read does"
        elif consent.shared:
            hosted = f"agreed to send what it shows to {where}"
        else:
            hosted = f"not agreed to send what it shows to {where}"
        facts.append(("Hosted model", hosted))
    about = [_state_line(state)]
    if state == "fenced":
        about.append(_FENCED_REACH)
    elif state == "unsealed":
        about += private.cause_rows(_causes(state, running))
    if state in ("fenced", "unsealed") and _setting_off():
        about.append(_OFF_ROWS[0])
    card, share = _owed(app, state, running)
    stoppable = alive or bool(getattr(s, "ending", False))
    rows = [
        D.Row(
            "on",
            "Agree for this session…",
            D.ACTION,
            help="Puts up the card for a screen that is not fenced and "
            "keeps your answer for this session; starts nothing.",
            off="" if (card or share) else _nothing_owed(state),
            line=lambda _v: "/screen private on",
            closes=True,
        ),
        D.Row(
            "off",
            "Stop the screen" if stoppable else "Forget the agreement",
            D.ACTION,
            help="Ends the screen and every program on it, and forgets "
            "the agreement, so the next one asks again.",
            off=""
            if (stoppable or consent.carded)
            else "nothing is running and nothing is agreed",
            line=lambda _v: "/screen private off",
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        "Screen",
        subtitle=word,
        about=" ".join(_said(a) for a in about),
        facts=facts,
        tabs=[("", rows)],
    )


def _install_off() -> str:
    """Why the install has nothing to do here, in `_install`'s own words and
    read off the machine, never fetched: a server of its own, no build for it,
    or the build already there."""
    from yvsai.core.screen import bundle, private

    try:
        own = private._system_server()
        if own:
            return f"this machine has an X server of its own ({own})"
        if not bundle.offered():
            return "there is no build for this machine"
        if bundle.installed() is not None:
            return "already installed"
    except Exception:  # noqa: BLE001
        return ""
    return ""


# The state's word, exactly as the view begins its line with it, so the receipt
# of `/screen private on` carries the same word a later task reads it for.
_WORD = {
    "fenced": "fenced",
    "unsealed": "not sealed",
    "no_namespace": "not fenced",
}

_OFF_ROWS = (
    "sandbox is off for the shell; the screen's files are fenced anyway",
    "/set sandbox_read <folder> adds one, for the next screen started",
)


# The second row of the fenced state, what a program on it CAN reach.
_FENCED_REACH = "it can reach this folder, the sandbox's lists and the network"


def _state_line(state: str) -> str:
    from yvsai.core.screen import private

    if state == "fenced":
        # The one thing the fence closes, and the claim `fenced` makes.
        return "fenced — a program on it cannot open your display"
    if state == "unsealed":
        return (
            "not sealed — fenced for files; a program on it could open "
            "your display"
        )
    if state == "no_namespace":
        # Two machines answer `no_namespace`, as the card has two
        # sentences for it. Telling the second to install what it has
        # is a false line.
        if shutil.which("bwrap"):
            return "not fenced — bubblewrap cannot make a namespace here"
        how = private._install_bwrap().replace("`", "")
        return f"not fenced — bubblewrap is not installed ({how})"
    # No state this program can name: `judged()` answers "" in the moment a
    # screen is starting.
    return "starting — its state is not settled yet"


def _view(app) -> None:
    from yvsai.core.screen import consent, private

    state, running = consent.judged()
    lines = [_state_line(state)]
    if state == "fenced":
        lines.append(_FENCED_REACH)
    elif state == "unsealed":
        lines += private.cause_rows(_causes(state, running))
    if state in ("fenced", "unsealed") and _setting_off():
        lines += _OFF_ROWS
    if running:
        today = private.state()
        if today != state:
            if today == "fenced":
                lines.append(
                    "started before this machine could fence it — /screen "
                    "private off, and the next one starts fenced."
                )
            elif state == "fenced":
                lines.append(
                    "started fenced, and still fenced until it stops — "
                    f"the next one starts {_WORD[today]}."
                )
            else:
                lines.append(
                    "keeps the state it started in until it stops — the "
                    f"next one starts {_WORD[today]}."
                )
    s = private.current()
    if running and s.alive:
        lines.append(f"running on display :{s.number}")
        lines.append(_on_it(s))
    elif running:
        lines.append("stopping")
    else:
        lines.append("not running")
    remote = getattr(app, "remote", None)
    where = getattr(remote, "name", "") if remote is not None else ""
    if state in ("unsealed", "no_namespace"):
        if consent.carded == state:
            lines.append("agreed to the card for this session")
        elif consent.carded in _WORD:
            lines.append(
                "agreed to the card for a "
                f"{_WORD[consent.carded]} screen, not "
                "this one — /screen private on asks"
            )
        else:
            lines.append(
                "not agreed to the card yet — /screen private on asks"
            )
    if remote is not None:
        if state == "fenced":
            # A fenced screen sends its text and pictures to a
            # hosted model with no card, by design: it can show
            # only what the fence lets in.
            lines.append(
                "what the model reads from it — text and pictures — goes "
                f"to {where} like anything else it reads"
            )
        elif consent.shared:
            lines.append(
                f"agreed that this conversation may go to {where} after "
                "looking at it"
            )
        else:
            lines.append(
                f"not agreed to send what it shows to {where} — /screen "
                "private on asks"
            )
    lines += _watch_rows()
    lines += _server_rows()
    # Handed to the panel whole, one row a line, so the panel crops each in
    # cells.
    commands.show_panel(app, "screen", lines)


def _setting_off() -> bool:
    """Whether the `sandbox` setting is off, as the shell reads it."""
    from yvsai.core import sandbox

    return sandbox.mode not in ("workspace", "readonly")


def _server_rows() -> list[str]:
    """What the screen runs on, where that is worth a row."""
    from yvsai.core.screen import bundle, private

    srv = private.server()
    rows = [f"missing: {prog} — {how}" for prog, how in private.missing(srv)]
    if srv is None and bundle.offered():
        rows.append(
            "/screen install fetches Xvfb with no administrator's rights"
        )
    if srv and srv[1]:
        rows.append(f"X server: the fetched one ({bundle.STEM})")
    return rows


def _install(app, rest: list[str]) -> None:
    """`/screen install`: the pinned X server, for a machine with none."""
    from yvsai.core.screen import bundle, private

    t = app.t
    if rest:
        render.error("/screen install takes no argument", t)
        return
    own = private._system_server()
    if own:
        render.info(
            f"this machine has an X server of its own ({own}) — nothing "
            "to install",
            t,
        )
        return
    if not bundle.offered():
        render.error(
            "there is no build for this machine: the bundle is for Linux "
            "on x86-64 — install your distribution's Xvfb package",
            t,
        )
        return
    have = bundle.installed()
    if have is not None:
        render.info(f"already installed at {have}", t)
    else:
        mb = round(bundle.PACKAGE_BYTES / 1e6)
        render.info(
            "fetching the X server out of the npm package "
            f"{bundle.PACKAGE_FILE} ({mb} MB)…",
            t,
        )
        try:
            have = bundle.install()
        except bundle.InstallError as e:
            render.error(f"not installed: {e}", t)
            return
        except OSError as e:
            render.error(f"download failed: {e}", t)
            return
        render.ok(f"installed at {have} — a private screen will use it", t)
    for prog, how in private.missing():
        render.warn(private._not_installed(prog, how), t)


def _on_it(s) -> str:
    """How many windows are on the screen."""
    from yvsai.core.screen import x11

    d = s.display
    try:
        n = len(d.windows()) if d is not None else 0
    except (x11.Gone, x11.Missing, RuntimeError, OSError):
        return "its windows could not be read"
    if n == 0:
        return "nothing open on it"
    return f"{n} window{'s' if n != 1 else ''} open on it"


def _answer(choice) -> str:
    from yvsai.tools import permissions

    if permissions.approved(choice):
        return "approved"
    if choice == permissions.UNANSWERED or choice is None:
        return "unanswered"
    return "denied"


def _causes(state: str, running: bool) -> tuple:
    """A screen that carries none, or a stand-in with no such field, names
    none, and the card says only what is true of every unsealed screen."""
    from yvsai.core.screen import private

    if state != "unsealed":
        return ()
    if running:
        return tuple(getattr(private.current(), "causes", ()) or ())
    return private.causes()


def _card_text(state: str, running: bool) -> str | None:
    """The card for `state`, or None where nothing is asked."""
    from yvsai.core.screen import private

    if state not in ("unsealed", "no_namespace"):
        return None
    if state == "unsealed" and running:
        text = private.unsealed_card(_causes(state, running))
    elif not running or private.state() == state:
        text = private.card()
    elif shutil.which("bwrap"):
        text = private._NO_USERNS_CARD
    else:
        text = private._NO_BWRAP_CARD.format(how=private._install_bwrap())
    if text is None:
        return None
    if running:
        return "About the private screen already running: " + text
    return text


def _private_on(app) -> None:
    """Agree to the screen's state for this session: both cards, or neither."""
    from yvsai.core import trace
    from yvsai.core.screen import consent

    t, R = app.t, render
    state, running = consent.judged()
    screen = getattr(app, "screen", None)
    card, share = _owed(app, state, running)
    remote = getattr(app, "remote", None)
    if (card or share) and screen is None:
        trace.event(
            "screen_switch",
            state=state,
            card="fence" if card else "share",
            answer="unanswered",
        )
        R.info("not done — no screen to ask on; run it in a terminal", t)
        return
    if card:
        choice = screen.ask_approval(_wrapped(card, screen), _ASK)
        trace.event(
            "screen_switch", state=state, card="fence", answer=_answer(choice)
        )
        from yvsai.tools import permissions

        if not permissions.approved(choice):
            R.info("not done", t)
            return
        if _changed(state, t):
            return
    if share:
        # `then=` is this door's own consequence. Left to its default
        # the helper says "not sent to <provider>".
        ahead = getattr(app, "_screened", None) is False
        yes = app._share_card(
            remote.name, then=_NOT_AGREED, ahead=ahead, record=False
        )
        trace.event(
            "screen_switch",
            state=state,
            card="share",
            answer="approved" if yes else "not_approved",
        )
        if not yes:
            return
    if (card or share) and _changed(state, t):
        return
    if card:
        consent.carded = state
    if share:
        consent.shared = True
    word = _WORD.get(state, "not fenced")
    # After the word, never between it and the prefix: a later task reads
    # `private screen: <word>` off the receipt.
    which = " (the screen already running)" if running else ""
    if card or share:
        tail = "agreed for this session"
    elif state == "fenced":
        tail = "nothing to agree to"
    elif consent.carded == state or consent.shared:
        tail = "already agreed for this session"
    else:
        tail = "nothing to agree to on a model that runs here"
    R.info(f"private screen: {word} — {tail}{which}", t)


# The card's short line. The card TEXT rides the command slot and this the
# description, the way the share card is put.
_ASK = "run the private screen"


def _wrapped(text: str, screen) -> str:
    """`text` broken at words to the card's inner width, so the slot's hard
    wrap has nothing to break at the width the card is drawn at."""
    import textwrap

    try:
        inner = max(24, int(screen.width())) - 4
    except Exception:  # noqa: BLE001
        return text
    return "\n".join(textwrap.wrap(text, inner)) or text


def _changed(card_state: str, t) -> bool:
    from yvsai.core.screen import consent

    if consent.judged()[0] == card_state:
        return False
    render.info(
        "not done — the screen's state changed while the card was up; "
        "nothing was agreed. /screen private on asks again",
        t,
    )
    return True


# What a refused or unanswered opt-in from `/screen private on` comes to:
# nothing agreed.
_NOT_AGREED = "not done"


def _private_off(app) -> None:
    """Stop the screen and forget its card."""
    from yvsai.core.screen import consent, private

    # Forgotten BEFORE the stop: the command is live
    consent.carded = ""
    s = private.current()
    was = s.alive or s.ending
    s.stop()
    render.info(
        "private screen stopped" if was else "no private screen was running",
        app.t,
    )


def _watch(app, how: str) -> None:
    """`/screen watch`, `watch on`, `watch off`."""
    from yvsai.core.screen import watch

    if how in ("", "on"):
        render.info(watch.on(), app.t)
    elif how == "off":
        render.info(watch.off(), app.t)
    else:
        render.error("/screen watch takes on or off", app.t)


def _watch_rows() -> list[str]:
    """The view's row about watching: none while it is off, since a row that
    says "not watching" is on every view of every session that never asked."""
    from yvsai.core.screen import watch

    if not watch.wanted():
        return []
    if watch.showing():
        where = watch.persons_display() or "your display"
        return [f"watched in a view-only window on {where}"]
    where = watch.persons_display()
    if where is None:
        return []
    why = watch.failed()
    if why:
        row = f"the view-only window did not open — {why}"
        return [row if len(row) <= 70 else row[:69] + "…"]
    return [
        f"watch is on — a view-only window opens on {where} when one starts"
    ]
