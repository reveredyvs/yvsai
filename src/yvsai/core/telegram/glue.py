"""The terminal's side of the phone daemon, as functions over the app."""

from __future__ import annotations

import functools
import os
import re
import secrets
import threading
import time
from pathlib import Path

from yvsai import paths
from yvsai.core import trace
from yvsai.core.telegram.client import Client

_PHOTO = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
_VIDEO = (".mp4", ".mov", ".webm", ".mkv")
_AUDIO = (".mp3", ".m4a", ".wav", ".flac")
_VOICE = (".ogg", ".oga", ".opus")

_MEDIA_WORDS = {
    "photo": "photo",
    "voice": "voice note",
    "video": "video",
    "audio": "audio",
    "video_note": "video note",
    "document": "file",
}

COMMAND_CHARS = 4000


class Phone:
    """One terminal's attachment to the daemon: the client, the turn the daemon
    is being told about, and what has been said on screen once."""

    def __init__(self, app, client: Client) -> None:
        self.app = app
        self.client = client
        self.conv: dict | None = client.conv
        self.turn = 0
        self.live = False
        self.from_phone = False
        self.t0 = 0.0
        self.said: set[str] = set()
        self.tool_off = False
        self.cards: dict[str, _Card] = {}
        self.waits: dict[str, _Wait] = {}
        self.lock = threading.Lock()

    def send(self, msg: dict) -> bool:
        try:
            return self.client.send(msg)
        except Exception:  # noqa: BLE001
            return False


def phone(app) -> Phone | None:
    return getattr(app, "_tg", None)


def attached(app) -> bool:
    """This terminal holds a live connection to the daemon, not merely an
    attachment that is looking for it again: what the status line's phone mark
    and `/edits` say."""
    p = phone(app)
    if p is None:
        return False
    try:
        return bool(p.client.connected())
    except Exception:  # noqa: BLE001
        return False


# -- the screen --------------------------------------------------------


def _screen(app, text: str, warn: bool = False) -> None:
    """One line on the terminal, on its UI thread."""
    from yvsai.ui import render

    def put() -> None:
        try:
            (render.warn if warn else render.info)(text, app.t)
        except Exception:  # noqa: BLE001
            pass

    try:
        app._schedule(put)
    except Exception:  # noqa: BLE001
        pass


def _once(app, key: str, text: str, warn: bool = False) -> None:
    p = phone(app)
    if p is not None:
        if key in p.said:
            return
        p.said.add(key)
    _screen(app, text, warn)


# -- the conversation --------------------------------------------------


def conv_of(app) -> dict:
    """The conversation this session holds, as the daemon keys it."""
    sid = getattr(app, "_session_id", None)
    uuid = ""
    title = ""
    if sid:
        try:
            from yvsai.store.db import db

            uuid = db().session_uuid(sid)
            title = db().get_title(sid) or ""
        except Exception:  # noqa: BLE001
            pass
    if not uuid:
        uuid = getattr(app, "_session_uuid", "") or paths.current_session()
    try:
        scope = paths.current_scope()
    except Exception:  # noqa: BLE001
        scope = ""
    return {
        "id": sid,
        "uuid": uuid,
        "folder": os.getcwd(),
        "title": title,
        "scope": scope,
        "model": _model_of(app),
        "mode": _mode_of(),
    }


def _model_of(app) -> str:
    """The model in force as the status line names it, for the topic's header;
    empty where the app has none to name."""
    if not hasattr(app, "remote") and not hasattr(app, "model"):
        return ""
    try:
        from yvsai.ui import status

        return status.model_name(app)
    except Exception:  # noqa: BLE001
        return ""


def _mode_of() -> str:
    """The approval mode, for the topic's header."""
    try:
        from yvsai.tools import permissions as perm

        return str(perm.approvals.session_mode or "")
    except Exception:  # noqa: BLE001
        return ""


def sync_conv(app, title: str | None = None) -> None:
    """Tell the daemon the conversation changed: a title, a `/new`, a
    `/resume`."""
    p = phone(app)
    if p is None:
        return
    now = conv_of(app)
    if title is not None:
        now["title"] = title
    was = p.conv or {}
    if now == was:
        return
    moved = now["uuid"] != was.get("uuid") or (
        was.get("id") is not None and now["id"] != was.get("id")
    )
    p.conv = now
    p.send({"t": "conv", "conv": now})
    if moved:
        p.send({"t": "release"})
        p.send({"t": "claim", "conv": now})


# -- attaching ---------------------------------------------------------


def attach(app, role: str = "terminal", token: str | None = None):
    """Connects to the daemon and claims this conversation."""
    cur = phone(app)
    if cur is not None:
        return cur
    # No probe first: `Client.start` is the probe.
    conv = conv_of(app)
    box: dict = {}

    def keep() -> bool:
        return box.get("p") is not None and phone(app) is box["p"]

    # A headless session is the daemon's: when the daemon goes it ends
    # rather than looking for it again
    c = Client(
        role,
        conv,
        lambda msg: on_message(app, msg, box.get("p")),
        token,
        keep=None if role == "headless" else keep,
    )
    p = Phone(app, c)
    box["p"] = p
    # Before the start, so a message that arrives with the welcome finds
    # the phone it is for.
    app._tg = p
    if not c.start():
        app._tg = None
        if c.refused:
            _screen(
                app, f"the phone bridge refused this terminal: {c.refused}"
            )
        return None
    p.send({"t": "claim", "conv": conv})
    _offer(app)
    return p


def attach_soon(app) -> None:
    """`attach` off the UI thread, at boot: a socket that answers slowly must
    not hold the first frame."""

    def go() -> None:
        try:
            attach(app)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=go, name="telegram-attach", daemon=True).start()


def detach(app) -> None:
    """Lets the conversation go and closes the connection."""
    p = phone(app)
    if p is None:
        return
    app._tg = None
    p.send({"t": "release"})
    try:
        p.client.close(flush=1.0)
    except Exception:  # noqa: BLE001
        pass


def bridge_off(app) -> None:
    """The daemon is stopping: let it go, and take the phone's tool away at the
    next cold point, never mid-turn."""
    p = phone(app)
    busy = p is not None and p.live
    detach(app)
    app._tg_tool_on = False
    if busy:
        app._tg_tool_off = True
    else:
        drop_tool()
    _screen(app, "the phone bridge stopped")


# -- the phone's tool ----------------------------------------------------

TOOL = "remote_message_user"
# The present hook this module put on `PresentFile`, so letting the phone go
# takes that one and never another transport's (the web runtime's).
_present_ours = None


def _offer(app) -> None:
    """Offer the phone's tool, at a cold point."""
    w = getattr(app, "_worker", None)
    if (
        w is not None
        and w is not threading.current_thread()
        and getattr(w, "is_alive", lambda: False)()
    ):
        app._tg_tool_on = True
        app._tg_tool_off = False
        return
    add_tool(app)


def _pending_tool(app) -> None:
    """Apply what `_offer` and `bridge_off` deferred, at a cold point."""
    if getattr(app, "_tg_tool_off", False):
        app._tg_tool_off = False
        drop_tool()
    if getattr(app, "_tg_tool_on", False):
        app._tg_tool_on = False
        if phone(app) is not None:
            add_tool(app)


def add_tool(app) -> None:
    """`remote_message_user` registered and HELD with its hook bound to this
    app, and `present_file`'s hook sending to the phone."""
    global _present_ours
    try:
        from yvsai.tools.present import PresentFile
        from yvsai.tools.registry import registry
        from yvsai.tools.remote_message import RemoteMessage

        RemoteMessage.remote_message_hook = functools.partial(
            remote_message, app
        )
        cur = PresentFile.present_hook
        if cur is None or cur is _present_ours:
            _present_ours = functools.partial(present, app)
            PresentFile.present_hook = _present_ours
        registry.held.add(TOOL)
        registry.parked.pop(TOOL, None)
        if TOOL not in registry.tools:
            registry.add_tool(RemoteMessage())
    except Exception:  # noqa: BLE001
        pass


def drop_tool() -> None:
    """The tool and both hooks taken away: the phone is gone."""
    global _present_ours
    try:
        from yvsai.tools.present import PresentFile
        from yvsai.tools.registry import registry
        from yvsai.tools.remote_message import RemoteMessage

        registry.remove_tool(TOOL)
        registry.parked.pop(TOOL, None)
        registry.held.discard(TOOL)
        RemoteMessage.remote_message_hook = None
        if _present_ours is not None and (
            PresentFile.present_hook is _present_ours
        ):
            PresentFile.present_hook = None
        _present_ours = None
    except Exception:  # noqa: BLE001
        pass


# -- what the daemon says -----------------------------------------------


def on_message(app, msg: dict, src: Phone | None = None) -> None:
    """Every message the daemon sends this terminal, on the client's reader
    thread."""
    verb = msg.get("t")
    p = phone(app)
    ending = getattr(app, "_phone_ending", None)
    if callable(ending) and verb in ("yield", "bridge_off", "lost", "gone"):
        try:
            ending(verb)
        except Exception:  # noqa: BLE001
            pass
    if verb == "phone_message":
        _phone_message(app, msg, src or p)
    elif verb == "stop":
        app._schedule(app._on_interrupt)
        # A decision up on either surface is cleared by the stop key,
        # and the phone's stop is that key
        for card in _cards_of(src or p):
            card(msg)
        for w in _waits_of(src or p):
            w(msg)
    elif verb == "welcome":
        # A connection found again: a later loss is news again.
        if p is not None:
            p.said.discard("lost")
    elif verb == "yield":
        _once(
            app, "yield", "another session has this conversation's phone now"
        )
    elif verb == "lease":
        if msg.get("waiting"):
            _once(
                app,
                "waiting",
                "waiting for the phone session to finish its turn",
            )
        elif msg.get("ok") is False:
            _once(
                app,
                "lease",
                "another terminal has this conversation on the phone; "
                "it stays there",
            )
    elif verb == "bridge_off":
        app._schedule(lambda: bridge_off(app))
    elif verb == "want_page" and p is not None:
        p.send({"t": "page", "name": msg.get("name"), "snap": snapshot(app)})
    elif verb == "paired":
        _screen(app, "paired with your phone")
    elif verb == "lost":
        for w in _waits_of(src or p):
            w(msg)
        _once(app, "lost", "the phone bridge stopped; looking for it again")
    elif verb == "gone":
        for w in _waits_of(src or p):
            w(msg)
        _once(
            app,
            "gone",
            "the phone bridge is not running and would not start; "
            "/telegram on starts it",
            warn=True,
        )
    elif verb in ("answer", "said", "reply"):
        holder = src or p
        rid = str(msg.get("id"))
        card = wait = None
        if holder is not None:
            with holder.lock:
                card = holder.cards.get(rid)
                wait = holder.waits.get(rid)
        if card is not None:
            card(msg)
        elif wait is not None:
            wait(msg)
        elif verb == "reply":
            # A reply that crossed the wait's end (`say_close`) on
            # the way. Nobody waits for it: it is what it is, a
            # message from their phone.
            _phone_message(
                app,
                {
                    "mid": None,
                    "text": msg.get("text"),
                    "sent_at": msg.get("at"),
                },
            )


def _media(item) -> tuple[str, str] | None:
    if isinstance(item, str):
        path, kind = item, ""
    elif isinstance(item, dict):
        path = str(item.get("path") or "")
        kind = str(item.get("type") or item.get("kind") or "")
    else:
        return None
    if not path:
        return None
    if not kind:
        ext = os.path.splitext(path)[1].lower()
        kind = (
            "photo"
            if ext in _PHOTO
            else "video"
            if ext in _VIDEO
            else "voice"
            if ext in _VOICE
            else "audio"
            if ext in _AUDIO
            else "document"
        )
    return path, kind


def body_of(msg: dict) -> str:
    """The path always: the model can act on the file whether or not it can see
    it."""
    text = str(msg.get("text") or "").strip()
    for item in msg.get("media") or ():
        got = _media(item)
        if got is None:
            continue
        path, kind = got
        what = _MEDIA_WORDS.get(kind, kind or "file")
        note = f"[sent a {what} — saved at {path}]"
        text = f"{text}\n{note}" if text else note
    lost = msg.get("media_lost")
    if lost:
        kind = str(lost) if isinstance(lost, str) else ""
        what = _MEDIA_WORDS.get(kind, "file")
        note = f"[sent a {what}, which could not be downloaded]"
        text = f"{text}\n{note}" if text else note
    return text


def _taken(holder: Phone | None, update) -> None:
    """Tell the daemon this session has the message: until then it keeps the
    queue entry, and gives the message to the conversation's next owner if this
    connection closes first."""
    if holder is not None and isinstance(update, int):
        holder.send({"t": "took", "update": update})


def _phone_message(app, msg: dict, holder: Phone | None = None) -> None:
    """A message from the phone, made a turn on the UI thread."""
    update = msg.get("update")
    body = body_of(msg)
    if not body:
        _taken(holder, update)
        return
    keep = getattr(app, "_phone_keep", None)
    if callable(keep):
        keep(body, update)
    else:
        _taken(holder, update)
    media = [m for m in (_media(i) for i in msg.get("media") or ()) if m]
    meta = {
        "mid": msg.get("mid"),
        "sent_at": msg.get("sent_at"),
        "late": bool(msg.get("late")),
        "media": media,
    }
    # A reply under a scheduled task's result: the task and its last output
    # ride the note the turn is built with (`telegram_note`).
    cron = msg.get("cron")
    if isinstance(cron, dict) and isinstance(cron.get("task"), str):
        out = cron.get("output")
        meta["cron"] = {
            "task": cron["task"],
            "output": out if isinstance(out, str) else "",
        }
    moved = msg.get("moved")
    if (
        isinstance(moved, dict)
        and isinstance(moved.get("from"), str)
        and isinstance(moved.get("to"), str)
    ):
        meta["moved"] = {"from": moved["from"], "to": moved["to"]}
    metas = getattr(app, "_phone_meta", None)
    if metas is None:
        metas = app._phone_meta = {}
    metas[body] = meta
    app._schedule(lambda: app._submit(body, telegram=True))


def take_meta(app, text: str) -> dict | None:
    """A picture rides the turn the line becomes, never the turn running when
    it arrived."""
    metas = getattr(app, "_phone_meta", None) or {}
    meta = metas.pop(text, None)
    if meta is None:
        return None
    extra = []
    for path, kind in meta.get("media") or ():
        said = media_pending(app, path, kind)
        if said:
            extra.append(said)
    meta["extra"] = "\n".join(extra)
    return meta


def media_pending(app, path: str, kind: str) -> str:
    """Give a model that can see what it can see of a file, and return any text
    to add."""
    if not path:
        return ""
    if kind == "photo":
        app.pending_images.append(Path(path))
    elif kind in ("video", "video_note"):
        frame = video_frame(path)
        if frame is not None:
            app.pending_images.append(frame)
    elif kind in ("voice", "audio"):
        from yvsai.core import voice

        said = voice.transcribe(app, path)
        if said:
            voice.say_heard(app, said)
            return f"{voice.LABEL} {said}"
        voice.say_unread(app)
    return ""


def video_frame(path: str):
    """One frame from a video, a second in to skip a black opening, written
    beside it, where ffmpeg is on PATH; None otherwise."""
    import shutil
    import subprocess

    ff = shutil.which("ffmpeg")
    if not ff:
        return None
    out = Path(path).with_suffix(".frame.jpg")
    try:
        subprocess.run(
            [
                ff,
                "-y",
                "-ss",
                "1",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(out),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out if out.exists() else None


# -- the turn ----------------------------------------------------------


def turn_start(app, from_phone: bool, typed: str | None) -> int:
    """A turn begins."""
    began = len(getattr(app, "history", None) or [])
    _pending_tool(app)
    p = phone(app)
    if p is None:
        return began
    try:
        sync_conv(app)
    except Exception:  # noqa: BLE001
        pass
    p.turn += 1
    p.live = True
    p.from_phone = bool(from_phone)
    p.t0 = time.monotonic()
    msg = {
        "t": "turn",
        "phase": "start",
        "turn": p.turn,
        "from_phone": bool(from_phone),
    }
    if typed:
        msg["typed"] = typed
    p.send(msg)
    return began


def turn_end(app, began: int, from_phone: bool) -> None:
    _pending_tool(app)
    p = phone(app)
    if p is None:
        return
    msgs = list((getattr(app, "history", None) or [])[began:])
    final = final_answer(msgs)
    fallback = fallback_answer(msgs)
    p.live = False
    try:
        sync_conv(app)
    except Exception:  # noqa: BLE001
        pass
    p.send(
        {
            "t": "turn",
            "phase": "end",
            "turn": p.turn,
            "from_phone": bool(from_phone),
            "final": final,
            "fallback": fallback,
            "elapsed": round(max(0.0, time.monotonic() - p.t0), 1),
        }
    )
    if from_phone:
        # How often the model answers the phone by the tool, and how
        # often the program sends its final text for it, read off the
        # trace.
        trace.event("tg_fallback", sent=fallback is not None)


def progress(app, ev: str, **fields) -> None:
    """A step of the turn, for the phone's live line: a call began (its
    `doing`, its tool, its kind), a call landed, a thought began."""
    p = phone(app)
    if p is None or not p.live:
        return
    msg = {"t": "progress", "turn": p.turn, "ev": ev}
    for k, v in fields.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            msg[k] = v
    p.send(msg)


# -- the answer --------------------------------------------------------


def _get(m, field: str):
    if isinstance(m, dict):
        return m.get(field)
    return getattr(m, field, None)


def _name(call) -> str:
    fn = call.get("function") if isinstance(call, dict) else None
    return str((fn or {}).get("name") or "")


def _went(result: str) -> bool:
    """Did a call to the phone reach it?"""
    from yvsai.core import provenance

    try:
        said = provenance.bare(result)
    except Exception:  # noqa: BLE001
        said = result
    head = said.strip().lower()
    return not head.startswith(("error", "not sent", "not confirmed"))


def final_answer(messages) -> str | None:
    """The turn's final text: the last assistant text after its last tool
    round, the halves of a reply cut at the cap joined, stripped; None where
    there is none."""
    from types import SimpleNamespace

    from yvsai.core.printrun import answer_of

    msgs = [
        SimpleNamespace(
            role=_get(m, "role"),
            content=_get(m, "content"),
            tool_calls=_get(m, "tool_calls"),
        )
        for m in messages or ()
    ]
    return answer_of(msgs) or None


def fallback_answer(messages) -> str | None:
    msgs = list(messages or ())
    last = None
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if _get(m, "role") == "assistant" and _get(m, "tool_calls"):
            last = i
            break
    if last is not None:
        ids = {
            str(c.get("id"))
            for c in _get(msgs[last], "tool_calls") or ()
            if isinstance(c, dict) and _name(c) == "remote_message_user"
        }
        for m in msgs[last + 1 :]:
            if _get(m, "role") != "tool":
                continue
            if str(_get(m, "tool_call_id")) in ids:
                body = _get(m, "content")
                if _went(body if isinstance(body, str) else ""):
                    return None
    return final_answer(msgs)


# -- reaching the user -------------------------------------------------


def idle(app) -> float:
    """Seconds since a key was last pressed in this terminal."""
    fn = getattr(app, "_terminal_idle_seconds", None)
    if callable(fn):
        try:
            return float(fn())
        except Exception:  # noqa: BLE001
            pass
    last = getattr(app, "_last_activity", None)
    return max(0.0, time.time() - float(last)) if last else 0.0


def away(app) -> bool:
    """No key for `telegram_away_after` seconds."""
    try:
        after = float(app.settings.get("telegram_away_after", 300) or 0)
    except (TypeError, ValueError, AttributeError):
        after = 300.0
    return bool(after) and idle(app) >= after


def say(app, text: str, kind: str = "message") -> bool:
    """One message to the phone, not waited for."""
    p = phone(app)
    if p is None or not text:
        return False
    return p.send(
        {
            "t": "say",
            "id": secrets.token_hex(6),
            "text": text,
            "kind": kind,
            "away": away(app),
        }
    )


def command_said(app, line: str, body: str) -> None:
    """What a command the phone sent printed, sent back as text."""
    text = (body or "").strip() or f"{line}: done, nothing printed"
    if len(text) > COMMAND_CHARS:
        text = text[: COMMAND_CHARS - 20].rstrip() + "\n…[cut]"
    say(app, text, kind="notice")


# -- the model's message -------------------------------------------------

# How long a message waits for the daemon to say whether the phone has it.
SAID_S = 15.0
# How long `wait` holds a turn for their reply, at most.
REPLY_S = 180.0
# The step between two looks at the stop key while a message waits.
_STEP_S = 0.05

NOT_CONNECTED = "Not sent: the phone bridge is not connected."
NOT_CONFIRMED = (
    "Not confirmed: the phone bridge has not said whether the message "
    "reached their phone."
)
SENT = "Sent to your phone."
STOPPED = "Stopped waiting for their reply."
NO_REPLY = (
    "No reply yet — they have not answered. They may reply later as a new "
    "message; do not wait on it again, carry on."
)


class _Wait:
    """Called on the client's reader thread."""

    def __init__(self) -> None:
        self.id = secrets.token_hex(6)
        self.event = threading.Event()
        self.said: dict | None = None
        self.reply: str | None = None
        self.stopped = False
        self.lost = False

    def __call__(self, msg: dict) -> None:
        verb = msg.get("t")
        if verb == "said":
            if self.said is None:
                self.said = msg
        elif verb == "reply":
            if self.reply is None:
                self.reply = str(msg.get("text") or "")
        elif verb == "stop":
            self.stopped = True
        elif verb in ("lost", "gone"):
            self.lost = True
        else:
            return
        self.event.set()


def _waits_of(p: Phone | None) -> list[_Wait]:
    if p is None:
        return []
    with p.lock:
        return list(p.waits.values())


def _why(why) -> str:
    """The daemon's refusal in this program's words."""
    w = " ".join(str(why or "").split())
    low = w.lower()
    if low == "not reachable":
        return (
            "the user is at the terminal and this conversation has not been "
            "reached from their phone, so what you write stays on the "
            "terminal."
        )
    if low.startswith("cannot reach"):
        return "the phone's service could not be reached."
    if not w:
        return "the phone bridge refused it."
    w = re.sub("telegram", "the phone's service", w, flags=re.IGNORECASE)
    if len(w) > 200:
        w = w[:199].rstrip() + "…"
    return w if w.endswith((".", "…")) else w + "."


def remote_message(app, text: str, wait: bool, limit: float = REPLY_S):
    """remote_message_user's hook: the message to the daemon, and the truth
    about it as the tool's result."""
    p = phone(app)
    if p is None:
        return NOT_CONNECTED
    w = _Wait()
    with p.lock:
        p.waits[w.id] = w
    sent = False
    try:
        sent = p.send(
            {
                "t": "say",
                "id": w.id,
                "text": text,
                "kind": "message",
                "wait": bool(wait),
                "away": away(app),
            }
        )
        if not sent:
            return NOT_CONNECTED
        interrupt = getattr(app, "_interrupt", None)

        def stopped() -> bool:
            return bool(interrupt is not None and interrupt.is_set())

        end = time.monotonic() + SAID_S
        while w.said is None:
            if w.lost or phone(app) is not p:
                return NOT_CONFIRMED
            if w.stopped or stopped():
                return NOT_CONFIRMED if not wait else STOPPED
            left = end - time.monotonic()
            if left <= 0:
                return NOT_CONFIRMED
            w.event.wait(min(_STEP_S, left))
            w.event.clear()
        if w.said.get("ok") is False:
            return "Not sent: " + _why(w.said.get("why"))
        if not wait:
            return SENT
        end = time.monotonic() + max(0.0, float(limit))
        while True:
            if w.reply is not None:
                return f"Their reply: {w.reply}"
            if w.stopped or stopped():
                return STOPPED
            if w.lost or phone(app) is not p:
                return (
                    "Sent to your phone, but the phone bridge stopped before "
                    "they replied."
                )
            left = end - time.monotonic()
            if left <= 0:
                return NO_REPLY
            w.event.wait(min(_STEP_S, left))
            w.event.clear()
    finally:
        with p.lock:
            if p.waits.get(w.id) is w:
                del p.waits[w.id]
        if wait and sent:
            p.send({"t": "say_close", "id": w.id})


def present(app, path: str) -> None:
    """present_file's hook while a phone is attached: the path to the daemon,
    which uploads it if the user can be reached there."""
    p = phone(app)
    if p is None or not path:
        return
    p.send(
        {
            "t": "file",
            "id": secrets.token_hex(6),
            "path": str(path),
            "away": away(app),
        }
    )


# A finished job's output tail on the phone, at most.
JOB_LINES = 20
JOB_CHARS = 1500


def _fence(body: str) -> str:
    """A fence no backtick run in `body` can close."""
    run = longest = 0
    for ch in body:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def job_said(
    app, job_id, command: str, exit, elapsed, output: str = ""
) -> None:
    """A background job finished: one line to the daemon with what ran, how it
    ended and its output's tail, and whether the user is away."""
    p = phone(app)
    if p is None:
        return
    try:
        secs = float(elapsed or 0)
    except (TypeError, ValueError):
        secs = 0.0
    took = f"{secs:.0f}s" if secs < 120 else f"{secs / 60:.0f}m"
    head = f"job {job_id} · {' '.join(str(command or '').split())}"
    head = head if len(head) <= 200 else head[:199] + "…"
    lines = f"{head}\nexit {exit} · {took}"
    tail = (output or "").rstrip("\n").splitlines()[-JOB_LINES:]
    body = "\n".join(tail)
    if len(body) > JOB_CHARS:
        body = "…" + body[-JOB_CHARS:]
    if body.strip():
        fence = _fence(body)
        lines += f"\n{fence}\n{body}\n{fence}"
    say(app, lines, kind="job")


def notify_escalation(app, goal: str, gap: str, reminder: bool = False):
    """A loop paused for the user: the moment a loop that runs while they are
    away needs them."""
    if phone(app) is None:
        return
    what = "Still paused" if reminder else "Loop paused"
    text = f"**{what} — needs you**\n{goal or ''}"
    if gap:
        text += f"\n_{gap}_"
    text += "\nReply here to steer it, or /loop stop."
    say(app, text, kind="notice")


# -- cards ---------------------------------------------------------------

# How long a session with no terminal waits on the phone for an approval: the
# terminal's own card's wall, so the two surfaces give up alike.
CARD_S = 300.0
# How often a phone answer looks for its card on the terminal, how long the
# card must stand before the answer lands on it
POLL_S = 0.02
SETTLE_S = 0.05
AGAIN_S = 1.0
GRACE_S = 0.2
# What a phone answer may type into a question, at most.
NOTE_CHARS = 8000
BUTTONS = ("once", "session", "deny")


def phone_card_kind(command: str, tool: str = ""):
    """What the phone may be shown of an approval, or None for nothing."""
    from yvsai.tools import permissions as perm

    text = str(command or "")
    try:
        if (
            perm.check_hardline(text)
            or perm.touches_protected_path(text)
            or perm.writing_here_is_hardline(text)
        ):
            return None
    except Exception:  # noqa: BLE001
        return None
    if tool in perm.TERMINAL_ONLY:
        return ("line", [])
    try:
        attested = bool(tool) and perm.attested(tool)
    except Exception:  # noqa: BLE001
        attested = True
    if attested:
        return ("approval", ["once", "deny"])
    return ("approval", list(BUTTONS))


class _Card:
    """One card on the phone, and what the daemon has said of it."""

    def __init__(self, kind: str, buttons=(), questions=None) -> None:
        self.id = secrets.token_hex(6)
        self.kind = kind
        self.buttons = tuple(buttons)
        self.questions = list(questions or ())
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.done = threading.Event()
        self.sent = False
        self.choice = None
        self.lost = False
        self.refused = ""
        self.stopped = False
        self.applied = False
        self.landed = None

    def __call__(self, msg: dict) -> None:
        verb = msg.get("t")
        with self.lock:
            if verb == "answer":
                if self.choice is not None:
                    return
                raw = msg.get("choice")
                if raw is None:
                    self.lost = True
                else:
                    got = self._take(raw)
                    if got is None:
                        return
                    self.choice = got
            elif verb == "said":
                if msg.get("ok") is not False:
                    return
                self.refused = str(msg.get("why") or "refused")
            elif verb == "stop":
                self.stopped = True
            else:
                return
        self.event.set()

    def _take(self, raw):
        if self.kind == "approval":
            return (
                raw if isinstance(raw, str) and raw in self.buttons else None
            )
        if not isinstance(raw, list) or len(raw) != len(self.questions):
            return None
        out = []
        for q, a in zip(self.questions, raw, strict=True):
            if isinstance(a, dict):
                labels, note = a.get("labels"), a.get("note")
            elif isinstance(a, (list, tuple)) and len(a) == 2:
                labels, note = a
            else:
                return None
            offered = {o.label for o in getattr(q, "options", ()) or ()}
            picked = [
                x
                for x in (labels or [])
                if isinstance(x, str) and x in offered
            ]
            if not getattr(q, "multi", False):
                picked = picked[:1]
            said = note if isinstance(note, str) else ""
            out.append((picked, said[:NOTE_CHARS]))
        if not any(picked or said for picked, said in out):
            return None
        return out


def _cards_of(p: Phone | None) -> list[_Card]:
    if p is None:
        return []
    with p.lock:
        return list(p.cards.values())


def _open(p: Phone, card: _Card, msg: dict) -> bool:
    """Registers the card and sends it."""
    with p.lock:
        p.cards[card.id] = card
    card.sent = p.send(msg)
    if not card.sent:
        _forget(p, card)
    return card.sent


def _forget(p: Phone, card: _Card) -> None:
    card.done.set()
    card.event.set()
    with p.lock:
        if p.cards.get(card.id) is card:
            del p.cards[card.id]


def _close(p: Phone, card: _Card, choice, by: str) -> None:
    if card.sent:
        p.send({"t": "card_close", "id": card.id, "choice": choice, "by": by})


def _card_msg(app, card: _Card) -> dict:
    return {
        "t": "card",
        "id": card.id,
        "kind": card.kind,
        "away": away(app),
        "idle": round(idle(app), 1),
    }


def _race(card: _Card, held_now, ours, waiting, resolve, stopped) -> None:
    """A phone answer, landed on the terminal's card."""

    def run() -> None:
        while True:
            card.event.wait()
            if card.done.is_set():
                return
            with card.lock:
                card.event.clear()
                if card.stopped:
                    value = stopped
                    break
                if card.choice is not None:
                    value = card.choice
                    break
        _land(card, value, held_now, ours, waiting, resolve)

    threading.Thread(target=run, name="telegram-card", daemon=True).start()


def _land(card: _Card, value, held_now, ours, waiting, resolve) -> None:
    while True:
        while True:
            if card.done.is_set():
                return
            h = held_now()
            if ours(h) and waiting():
                break
            card.done.wait(POLL_S)
        if card.done.wait(SETTLE_S):
            return
        # Moved under the answer: look again rather than guess.
        if held_now() is h and waiting():
            break
    card.applied = True
    card.landed = value
    resolve(value)
    while not card.done.wait(AGAIN_S):
        if held_now() is None and waiting():
            resolve(value)


def _mark(by: str) -> None:
    from yvsai.tools import permissions as perm

    perm.mark_answered("phone" if by == "phone" else "")


def approval_raced(
    app,
    command: str,
    description: str,
    asker: str | None = None,
    *,
    tool: str = "",
    kind=None,
    labels: dict | None = None,
    preview: dict | None = None,
    reason: str = "",
) -> str:
    """The terminal's card and the phone's at once; the first answer wins."""
    from yvsai.tools import permissions as perm

    screen = app.screen
    worded: dict = {}
    if labels:
        worded["labels"] = labels
    if preview:
        worded["preview"] = preview
    if reason:
        worded["reason"] = reason
    p = phone(app)
    if p is None or kind is None:
        return screen.ask_approval(command, description, asker=asker, **worded)
    shape, buttons = kind
    card = _Card("approval", buttons)
    msg = _card_msg(app, card)
    msg["buttons"] = list(buttons)
    if shape == "line":
        msg["line"] = perm.TERMINAL_ONLY.get(tool, "")
    else:
        msg["command"] = command
        msg["description"] = description
        if asker:
            msg["asker"] = asker
    if _open(p, card, msg) and shape != "line":
        pre = getattr(screen, "_appr", None)

        def held_now():
            return getattr(screen, "_appr", None)

        def ours(h) -> bool:
            return (
                isinstance(h, dict)
                and h is not pre
                and h.get("command") == command
                and h.get("asker") == asker
            )

        def waiting() -> bool:
            return not screen._appr_event.is_set()

        _race(
            card,
            held_now,
            ours,
            waiting,
            screen._resolve_approval,
            perm.UNANSWERED,
        )
    try:
        got = screen.ask_approval(command, description, asker=asker, **worded)
    except BaseException:
        _forget(p, card)
        _close(p, card, None, "none")
        raise
    _forget(p, card)
    choice, by = got, "terminal"
    if got == perm.UNANSWERED:
        choice, by = perm.UNANSWERED, "none"
        if (
            card.choice is not None
            and not card.stopped
            and not app._interrupt.wait(GRACE_S)
        ):
            choice, by = card.choice, "phone"
    elif card.applied and got == card.landed:
        by = "phone"
    _close(p, card, None if choice == perm.UNANSWERED else choice, by)
    _mark(by)
    return choice


def approval_alone(
    app,
    command: str,
    description: str,
    asker: str | None = None,
    *,
    tool: str = "",
    kind=None,
) -> str:
    """A session with no terminal: the phone is all there is, for up to
    `CARD_S`."""
    from yvsai.tools import permissions as perm

    p = phone(app)
    if p is None or kind is None:
        return perm.UNANSWERED
    if kind[0] == "line":
        card = _Card("approval", [])
        msg = _card_msg(app, card)
        msg["buttons"] = []
        msg["line"] = (
            perm.TERMINAL_ONLY.get(tool, "this waits for you on the terminal")
            + ", and no terminal has this conversation open, so it was not "
            "done."
        )
        if _open(p, card, msg):
            _forget(p, card)
        return perm.UNANSWERED
    if kind[0] != "approval":
        return perm.UNANSWERED
    card = _Card("approval", kind[1])
    msg = _card_msg(app, card)
    msg["buttons"] = list(kind[1])
    msg["command"] = command
    msg["description"] = description
    if asker:
        msg["asker"] = asker
    if not _open(p, card, msg):
        return perm.UNANSWERED
    _wait_alone(app, p, card, CARD_S)
    choice = card.choice
    if choice is None or card.stopped:
        choice = perm.UNANSWERED
    by = "none" if choice == perm.UNANSWERED else "phone"
    _close(p, card, None if choice == perm.UNANSWERED else choice, by)
    _mark(by)
    return choice


def _wait_alone(app, p: Phone, card: _Card, timeout: float) -> None:
    end = time.monotonic() + max(0.0, float(timeout))
    try:
        while True:
            with card.lock:
                over = (
                    card.choice is not None
                    or card.stopped
                    or card.lost
                    or bool(card.refused)
                )
            if over or app._interrupt.is_set() or phone(app) is not p:
                return
            left = end - time.monotonic()
            if left <= 0:
                return
            card.event.wait(min(0.25, left))
            card.event.clear()
    finally:
        _forget(p, card)


def _question_wire(q) -> dict:
    import dataclasses

    try:
        return dataclasses.asdict(q)
    except TypeError:
        return {"question": str(q)}


def ask_hook(app, qs, timeout):
    questions = qs if isinstance(qs, list) else [qs]
    empty = [([], "") for _ in questions]
    screen = getattr(app, "screen", None)
    p = phone(app)
    if p is None:
        if screen is None:
            return empty
        return screen.ask_question(questions, timeout)
    card = _Card("question", questions=questions)
    msg = _card_msg(app, card)
    msg["questions"] = [_question_wire(q) for q in questions]
    sent = _open(p, card, msg)
    if screen is None:
        if not sent:
            return empty
        _wait_alone(app, p, card, timeout)
        answers = card.choice if not card.stopped else None
        if answers is None:
            _close(p, card, None, "none")
            return empty
        _close(p, card, _answers_wire(answers), "phone")
        return answers
    if sent:
        pre = getattr(screen, "_ask", None)

        def held_now():
            return getattr(screen, "_ask", None)

        def ours(h) -> bool:
            return (
                isinstance(h, list)
                and h is not pre
                and len(h) == len(questions)
                and all(a is b for a, b in zip(h, questions, strict=True))
            )

        def waiting() -> bool:
            return not screen._ask_event.is_set()

        _race(card, held_now, ours, waiting, screen._resolve_ask, list(empty))
    try:
        got = screen.ask_question(questions, timeout)
    except BaseException:
        _forget(p, card)
        _close(p, card, None, "none")
        raise
    _forget(p, card)
    answers, by = got, "terminal"
    if not _answered(got):
        answers, by = got, "none"
        if (
            card.choice is not None
            and not card.stopped
            and not app._interrupt.wait(GRACE_S)
        ):
            answers, by = card.choice, "phone"
    elif card.applied and _same(got, card.landed):
        by = "phone"
    _close(
        p,
        card,
        _answers_wire(answers) if _answered(answers) else None,
        by,
    )
    return answers


def _answered(answers) -> bool:
    try:
        return any(labels or note for labels, note in answers or ())
    except (TypeError, ValueError):
        return False


def _same(a, b) -> bool:
    try:
        return [(list(x), y) for x, y in a] == [(list(x), y) for x, y in b]
    except (TypeError, ValueError):
        return False


def _answers_wire(answers) -> list:
    return [[list(labels), note] for labels, note in answers]


# -- the pages -----------------------------------------------------------


def snapshot(app) -> dict:
    """The app state the bot's pages render from, read defensively off the
    client's reader thread."""
    from yvsai.store import goals

    snap: dict = {
        "model": "—",
        "context_pct": 0,
        "loop": None,
        "jobs": {"running": 0, "total": 0},
        "agents": {"count": 0},
        "mode": "message",
        "conv": None,
    }
    try:
        snap["conv"] = conv_of(app)
    except Exception:  # noqa: BLE001
        pass
    try:
        if app.model:
            snap["model"] = app.model.name.rsplit("/", 1)[-1]
        elif app.remote is not None:
            snap["model"] = str(getattr(app.remote, "model", "") or "hosted")
    except Exception:  # noqa: BLE001
        pass
    try:
        snap["context_pct"] = app.ctx_pct()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap["mode"] = str(app.settings.get("permission_mode") or "")
    except Exception:  # noqa: BLE001
        pass
    try:
        lp = getattr(app, "loop", None)
        if lp is not None and lp.active:
            g = goals.current(app._goal_scope())
            snap["loop"] = {
                "active": True,
                "turn": lp.iterations,
                "goal": (g.text if g else lp.want),
            }
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.tools import jobs as _jobs_mod

        mine = [j for j in _jobs_mod.all_jobs() if _jobs_mod.belongs_here(j)]
        snap["jobs"] = {
            "running": sum(1 for j in mine if j.finished is None),
            "total": len(mine),
        }
        snap["jobs_list"] = [
            {"cmd": j.command, "done": j.finished is not None, "exit": j.exit}
            for j in mine[-12:]
        ]
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import agents as _ag

        me = _ag.me()
        if me is not None:
            kids = _ag.children_of(me.id)
            snap["agents"] = {"count": len(kids)}
            snap["agents_list"] = [
                {
                    "goal": getattr(k, "goal", "") or getattr(k, "want", ""),
                    "state": str(getattr(k, "state", "") or ""),
                }
                for k in kids
            ]
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core.session import _used_models

        snap["used_models"] = _used_models()
    except Exception:  # noqa: BLE001
        pass
    return snap
