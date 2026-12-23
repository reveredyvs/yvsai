"""Drive yvsai from your phone."""

from __future__ import annotations

import os
import re
import time

from yvsai import paths
from yvsai.commands import command
from yvsai.core import changes
from yvsai.ui import render


@command(
    "telegram",
    "drive yvsai from your phone through a Telegram bot",
    group="session",
    verbs={
        "token": "give it the bot token from @BotFather, on a hidden prompt",
        "on": "start the phone daemon and attach this terminal to it",
        "off": "stop the phone daemon, for every terminal and session",
        "status": "what the phone daemon says of itself: up, polling, "
        "topics and sessions",
        "home": "the folder a conversation started from the phone works in",
        "boot": "start the phone daemon at login, through a systemd user unit",
        "watch": "mirror this conversation's turns to its topic on the "
        "phone, on or off",
    },
    view=True,
    lists=("status",),
    dialog=True,
    # The daemon, the mirror, the home and the unit; a token, a status, a
    # bare `home` or `boot` and a typo are not changes.
    switch=lambda arg: (
        arg.split()[:1] in (["on"], ["off"], ["watch"])
        or (arg.split()[:1] in (["home"], ["boot"]) and len(arg.split()) > 1)
    ),
)
def cmd_telegram(app, arg: str = "") -> None:
    import yvsai.commands as C

    line = (arg or "").strip()
    if not line and C.open_dialog(app, lambda: _telegram_spec(app)):
        return
    head, _, rest = line.partition(" ")
    verb = head.lower() or "status"
    rest = rest.strip()
    if verb == "token":
        telegram_token(app, rest)
    elif verb == "on":
        telegram_on(app)
    elif verb == "off":
        telegram_off(app)
    elif verb == "status":
        telegram_status(app)
    elif verb == "home":
        # Partitioned, never split: a folder's name may hold spaces.
        telegram_home(app, rest)
    elif verb == "boot":
        telegram_boot(app, rest.lower())
    elif verb == "watch":
        telegram_watch(app, rest.lower())
    else:
        render.error(
            "telegram: token, on, off, status, home, boot or watch — "
            f"not {verb!r}",
            app.t,
        )


def _telegram_spec(app):
    """The phone in words: the daemon, the mirror and the unit as switches, the
    home as a folder, the token and the status as acts, and whether a phone is
    paired beside the title."""
    from yvsai.core.telegram import glue, launch
    from yvsai.store import telegram as tgstore
    from yvsai.ui import dialog as D

    def folder(text: str) -> str:
        path = _folder(text)
        if path is None:
            raise ValueError("not a folder on this machine")
        return path

    try:
        paired = bool(tgstore.load().get("owner_chat_id"))
    except Exception:  # noqa: BLE001
        paired = False
    # With no token the switch says why on its own row and sends nothing
    tokenless = not tgstore.token()[0]
    rows = [
        D.Row(
            "on",
            "Phone",
            D.TOGGLE,
            help="Starts the phone daemon and attaches this terminal; the "
            "first start draws a code to pair your phone with. Off stops "
            "it for every terminal.",
            get=lambda: glue.phone(app) is not None,
            line=lambda v: f"/telegram {'on' if v else 'off'}",
            live=False,
            off="no bot token yet: give it one on the token row"
            if tokenless
            else "",
        ),
        D.Row(
            "watch",
            "Mirror replies",
            D.TOGGLE,
            help="Mirrors this conversation's turns to its topic on the "
            "phone, as they run.",
            get=lambda: bool(_watching(app).get(_conv_key(app), False)),
            default=False,
            line=lambda v: f"/telegram watch {'on' if v else 'off'}",
            live=False,
        ),
        D.Row(
            "boot",
            "At login",
            D.TOGGLE,
            help="Start the phone daemon at every login, through a systemd "
            "user unit; turning it on shows the file first.",
            get=launch.boot_is_on,
            default=False,
            line=lambda v: f"/telegram boot {'on' if v else 'off'}",
            live=False,
        ),
        D.Row(
            "home",
            "Home folder",
            D.TEXT,
            help="The folder a conversation started from the phone works "
            "in. Read as the daemon starts.",
            get=lambda: tgstore.load().get("home") or "",
            check=folder,
            line=lambda v: f"/telegram home {v}",
            live=False,
        ),
        D.Row(
            "token",
            "Set the bot token…",
            D.ACTION,
            help="Takes the token from @BotFather on a hidden prompt; it "
            "is never typed on a line.",
            line=lambda _v: "/telegram token",
            live=False,
            closes=True,
        ),
        D.Row(
            "status",
            "Full status",
            D.ACTION,
            help="What the phone daemon says of itself: whether it is up, "
            "how its polling goes, its topics and sessions.",
            line=lambda _v: "/telegram status",
            live=False,
            closes=True,
        ),
    ]
    return D.Spec(
        "Telegram",
        [("", rows)],
        subtitle="paired" if paired else "not paired yet",
        placeholder="Search phone settings…",
    )


def telegram_token(app, arg: str = "") -> None:
    """Take the bot token, hidden, and put it in the keyring."""
    t, R = app.t, render
    from yvsai.backend.providers import secrets
    from yvsai.store import telegram as tgstore

    if arg.strip():
        R.error(
            "telegram: the token is not typed on the line — it would be "
            "in your scrollback and your shell history. Run /telegram "
            "token with nothing after it and paste it into the prompt.",
            t,
        )
        return

    where = secrets.backend()
    if not where.startswith("keyring"):
        R.error(
            "telegram: no keyring on this machine, and a bot token is "
            "not going into a plaintext file. /deps install sets one "
            f"up. Without one, set {tgstore.TOKEN_ENV} in the "
            "environment instead.",
            t,
        )
        return

    tok = app.ask_secret("  bot token> ", "telegram bot token")
    if tok is None:
        # Could not ask: no UI.
        R.error(
            f"telegram: no way to ask here. Set {tgstore.TOKEN_ENV} in "
            "the environment instead.",
            t,
        )
        return
    from yvsai.ui.screen import CANCELLED

    tok = "" if tok is CANCELLED else tok.strip()
    if not tok:
        R.info("telegram: nothing entered, nothing stored", t)
        return

    landed = secrets.set("telegram", tok)
    R.ok(f"telegram: token stored in {landed}", t)
    R.info("next: /telegram on, then message your bot to pair it", t)


def _setup_steps(app, heading: bool = True) -> None:
    """The four things, for somebody who has just installed this."""
    t, R = app.t, render

    if heading:
        R.info("telegram is not set up yet:", t)
    R.info("  1  open @BotFather on Telegram, /newbot, copy the token", t)
    R.info("  2  /telegram token   — paste it here, hidden", t)
    R.info("  3  /telegram on      — starts the bridge", t)
    R.info("  4  message your bot  — pairs it to your chat", t)


# -- small pieces -------------------------------------------------------


def _clean(value) -> str:
    """A value the daemon sent, as one printable line."""
    text = "" if value is None else str(value)
    return "".join(
        " " if (ord(c) < 32 or 127 <= ord(c) < 160) else c for c in text
    ).strip()[:300]


def _log_hint() -> str:
    return f"its log is {paths.telegram_daemon_log()}"


def _store_set(**values) -> None:
    """Writes `values` into telegram.json, read fresh: the daemon writes the
    same file when a phone pairs, and a copy loaded before that and saved after
    would take the pairing back."""
    from yvsai.store import telegram as tgstore

    cfg = tgstore.load()
    if all(cfg.get(k) == v for k, v in values.items()):
        return
    cfg.update(values)
    tgstore.save(cfg)


def _folder(text: str) -> str | None:
    """`text` as an absolute folder that exists, or None."""
    text = (text or "").strip()
    if not text or any(ord(c) < 32 for c in text):
        return None
    path = os.path.abspath(os.path.expanduser(text))
    return path if os.path.isdir(path) else None


def _span(secs) -> str:
    """`3725` → `1h 2m`: how long the daemon has run, in the words a status row
    has room for."""
    try:
        s = max(0, int(float(secs)))
    except (TypeError, ValueError):
        return "?"
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


# A pairing link the daemon sent, as the QR may encode it
_LINK = re.compile(r"https://t\.me/[A-Za-z0-9_]{1,64}\?start=([A-Za-z0-9_-]+)")


# -- on and off ----------------------------------------------------------


def telegram_on(app) -> None:
    """Starts the phone daemon where none answers, and attaches this terminal
    to it."""
    t, R = app.t, render
    from yvsai.core.telegram import glue, launch
    from yvsai.store import telegram as tgstore

    token, _src = tgstore.token()
    if not token:
        tgstore.ensure_file()
        R.error("telegram: no bot token yet — /telegram token takes it", t)
        if not getattr(app, "_tg_steps_said", False):
            app._tg_steps_said = True
            _setup_steps(app, heading=False)
        return
    cfg = tgstore.load()
    for n in tgstore.notes():
        R.warn(f"telegram config: {n}", t)
    values = {"rich": bool(app.settings.get("telegram_rich", True))}
    if not str(cfg.get("home") or "").strip():
        values["home"] = os.getcwd()
    _store_set(**values)
    paired = bool(cfg.get("owner_chat_id"))

    up = launch.running()
    p = glue.phone(app)
    if up and p is not None:
        R.info("telegram: already on", t)
        if not paired:
            _pair(app, p)
        return
    if not up and not launch.ensure_running():
        R.error(
            f"telegram: the phone daemon did not start — {_log_hint()}",
            t,
        )
        return
    p = glue.attach(app)
    if p is None:
        R.error(
            "telegram: the phone daemon is up, but this terminal could "
            f"not attach to it — {_log_hint()}",
            t,
        )
        return
    if not paired:
        _pair(app, p)
    state = "paired" if paired else "waiting to pair"
    changes.changed(
        app,
        "telegram",
        False,
        True,
        tail=state,
        meaning=f"the user's phone can reach this conversation ({state})",
    )


def _pair(app, p) -> None:
    """Asks the daemon for a pairing code and draws it in a panel."""
    t, R = app.t, render
    ans = None
    try:
        ans = p.client.request({"t": "pairing"}, 5.0, want=("pairing",))
    except Exception:  # noqa: BLE001
        ans = None
    if not isinstance(ans, dict):
        R.error(
            "telegram: the phone daemon gave no pairing code — "
            "/telegram on again, or /telegram status",
            t,
        )
        return
    link = str(ans.get("link") or "")
    m = _LINK.fullmatch(link)
    if m is None:
        why = _clean(ans.get("why")) or "it sent no usable link"
        R.error(f"telegram: no pairing code — {why}", t)
        return
    secret = m.group(1)
    lines = ["point your phone camera here:", ""]
    try:
        from yvsai.core.telegram import qr_lines

        lines += [*qr_lines(link), ""]
    except Exception:  # noqa: BLE001
        pass
    lines += [link, "", f"or send by hand:  /start {secret}"]
    try:
        left = float(ans.get("expires") or 0) - time.time()
    except (TypeError, ValueError):
        left = 0
    if left > 0:
        lines.append(f"the code works for {max(1, round(left / 60))} minutes")
    from yvsai.commands import show_panel

    show_panel(app, "telegram · scan to pair", lines, rows=len(lines))
    R.info("telegram: pairing code is in the panel — Esc closes it", t)


def telegram_off(app) -> None:
    """Stops the phone daemon, for every terminal and headless session."""
    t, R = app.t, render
    from yvsai.core.telegram import glue, launch

    up = launch.running()
    if not up and glue.phone(app) is None:
        R.info("telegram: already off", t)
        return
    if glue.phone(app) is not None:
        glue.detach(app)
    # The tool goes with the phone. A command runs on the worker between
    # turns, which is a cold point.
    glue.drop_tool()
    if up and not launch.stop():
        R.error(
            f"telegram: the phone daemon did not stop — {_log_hint()}",
            t,
        )
        return
    hint = ""
    if launch.boot_is_on():
        hint = "it starts again at login: /telegram boot off stops that"
    changes.changed(app, "telegram", True, False, hint=hint)


# -- home, boot, watch ---------------------------------------------------


def telegram_home(app, rest: str) -> None:
    """The folder a conversation started from the phone works in."""
    t, R = app.t, render
    from yvsai.core.telegram import launch
    from yvsai.store import telegram as tgstore

    cur = str(tgstore.load().get("home") or "")
    if not rest:
        R.info(
            f"telegram: a conversation started from the phone works in "
            f"{cur or 'the folder /telegram on is first run in'}. "
            "/telegram home <folder> changes it.",
            t,
        )
        return
    path = _folder(rest)
    if path is None:
        R.error(f"telegram: home — no folder at {rest!r}", t)
        return
    if path == cur:
        changes.changed(app, "telegram home", cur, path)
        return
    _store_set(home=path)
    tail = "next daemon start" if launch.running() else ""
    changes.changed(
        app,
        "telegram home",
        cur,
        path,
        tail=tail,
        meaning="the folder a conversation started from the user's phone "
        "works in",
    )


def telegram_boot(app, state: str) -> None:
    """The systemd user unit that starts the daemon at login."""
    t, R = app.t, render
    import yvsai.commands as C
    from yvsai.core.telegram import launch

    unit = paths.telegram_unit_file()
    on = launch.boot_is_on()
    if state not in ("on", "off"):
        R.info(
            f"telegram: boot is {'on' if on else 'off'} — /telegram boot "
            "on starts the phone daemon at login, /telegram boot off stops "
            "that",
            t,
        )
        return
    if state == "off":
        if not on:
            R.info("telegram: boot is already off", t)
            return
        done, said = launch.boot_off()
        if not done:
            R.error(f"telegram: boot — {said}", t)
            return
        changes.changed(app, "telegram boot", True, False, tail=said)
        return
    try:
        text = launch.unit_text()
    except launch.UnitError as e:
        R.error(f"telegram: boot — {e}", t)
        return
    if not C.confirmed(
        app,
        f"{unit}\n\n{text}",
        "writes this systemd user unit and enables it, so the phone "
        "daemon starts at every login",
    ):
        return
    done, said = launch.boot_on(text)
    if not done:
        R.error(f"telegram: boot — {said}", t)
        return
    changes.changed(app, "telegram boot", on, True, tail=said)


def _conv_key(app) -> str:
    from yvsai.core.telegram import glue

    try:
        return str(glue.conv_of(app).get("uuid") or "")
    except Exception:  # noqa: BLE001
        return ""


def _watching(app) -> dict:
    """What this terminal last set watching to, per conversation."""
    box = getattr(app, "_tg_watch", None)
    if not isinstance(box, dict):
        box = {}
        try:
            app._tg_watch = box
        except Exception:  # noqa: BLE001
            pass
    return box


def telegram_watch(app, state: str) -> None:
    """Mirrors this conversation's turns to its topic, or stops."""
    t, R = app.t, render
    from yvsai.core.telegram import glue

    p = glue.phone(app)
    if p is None:
        R.info(
            "telegram: this terminal is not attached to the phone daemon "
            "— /telegram on first",
            t,
        )
        return
    want = state != "off"
    if not p.send({"t": "watch", "on": want}):
        R.error(
            "telegram: watch was not sent — the phone daemon did not take "
            "it; /telegram status says why",
            t,
        )
        return
    box = _watching(app)
    key = _conv_key(app)
    old = bool(box.get(key, False))
    box[key] = want
    changes.changed(
        app,
        "telegram watch",
        old,
        want,
        meaning="this conversation's turns are mirrored to the user's "
        "phone as they run"
        if want
        else "",
    )


# -- status --------------------------------------------------------------


def telegram_status(app) -> None:
    """What the daemon says of itself, then what this terminal knows."""
    t, R = app.t, render
    from yvsai.core.telegram import glue, launch
    from yvsai.store import telegram as tgstore

    token, _src = tgstore.token()
    if not token:
        # Nothing configured: the four steps, not a row saying MISSING
        # beside rows that cannot mean anything yet.
        _setup_steps(app)
        return
    for n in tgstore.notes():
        R.warn(f"telegram config: {n}", t)
    cfg = tgstore.load()
    st = launch.status()
    rows: list[tuple[str, str]] = []
    if not isinstance(st, dict):
        rows.append(("daemon", "off — /telegram on starts it"))
    else:
        rows.append(
            (
                "daemon",
                f"on · pid {_clean(st.get('pid'))} · up "
                f"{_span(st.get('uptime'))}",
            )
        )
        state = _clean(st.get("telegram")) or "?"
        bot = _clean(st.get("bot"))
        rows.append(("telegram", state + (f" · @{bot}" if bot else "")))
        if "last_poll_age" in st:
            ms = st.get("last_poll_ms")
            took = f", the call took {_clean(ms)} ms" if ms is not None else ""
            rows.append(
                ("polled", f"{_span(st.get('last_poll_age'))} ago{took}")
            )
        if st.get("last_error"):
            rows.append(("last error", _clean(st.get("last_error"))))
        if st.get("conflict"):
            rows.append(
                (
                    "conflict",
                    "another program polls this bot (409) — backed off",
                )
            )
        rows.append(
            (
                "paired",
                "yes"
                if st.get("paired")
                else "no — /telegram on draws a code",
            )
        )
        topics = f"{_clean(st.get('topics')) or 0}"
        if st.get("topics_on") is False:
            topics += " · topic mode is off, so nothing reaches a session"
        rows.append(("topics", topics))
        rows.append(
            (
                "queue",
                f"{_clean(st.get('queued')) or 0} waiting · "
                f"{_clean(st.get('failed')) or 0} failed",
            )
        )
        rows.append(
            (
                "sessions",
                f"{_clean(st.get('headless')) or 0} headless · "
                f"{_clean(st.get('clients')) or 0} connected",
            )
        )
        if st.get("rung"):
            rows.append(("format", _clean(st.get("rung"))))
    rows.append(("home", str(cfg.get("home") or "not chosen yet")))
    rows.append(("boot", "on" if launch.boot_is_on() else "off"))
    rows.append(
        (
            "here",
            "attached" if glue.phone(app) is not None else "not attached",
        )
    )
    R.info("telegram", t)
    for k, v in rows:
        R.info(f"  {k:<11}{v}", t)
