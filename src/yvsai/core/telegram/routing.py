"""A message from the paired chat goes to the conversation its topic holds: to
the connection that owns it, or to a headless session the daemon starts for it.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import re
import uuid as _uuid

from yvsai import paths
from yvsai.core import telegram as tg
from yvsai.core.telegram import cards, topics, ui

log = logging.getLogger("yvsai.telegram.routing")

GREETING = (
    "paired. Each conversation gets a topic of its own here: write in a "
    "topic to reach its conversation, or here for a new one."
)
TOPICS_OFF = (
    "topics could not be turned on for this bot, so a conversation has "
    "nowhere to go here and nothing was sent on."
)
NOTHING_RUNS = "nothing is running in this conversation."
HELP = (
    "Each conversation has a topic here: write in it to reach the "
    "conversation, or here, outside every topic, to start a new one in "
    "your home folder.\n\n"
    "/repo <path> — here, start a conversation in that folder; in a "
    "topic, move its conversation there. /repo alone lists recent folders "
    "(the ⌂ Repos button).\n"
    "/new [path] — a new conversation, in that folder or this topic's.\n"
    "/stop — stop the running turn. /watch — show every turn of this "
    "topic's conversation here. /status, /model, /mode — its pages; "
    "/model <name> switches. /compact — compact it.\n"
    "/help — this."
)
IN_A_TOPIC = (
    "{cmd} works in a conversation's topic: send it there. Here, outside "
    "every topic, /repo <path> or /new starts one."
)
NOT_A_FOLDER = "{path} is not a folder here."
MOVED = (
    "this conversation works in {folder} from now on. Its next message "
    "starts there, told it moved."
)
MOVING = (
    "this conversation works in {folder} from now on: its session here "
    "finishes, and the next message starts one there, told it moved."
)
SAME_FOLDER = "this conversation already works in {folder}."
HELD_BY_TERMINAL = (
    "a terminal has this conversation open, and it works where that "
    "terminal was started. Close it there, or /new {folder} for a "
    "conversation in that folder."
)
NOT_OPEN = "that conversation is not open any more"
TAP_FAILED = "that button could not be handled"
PICKED_UP = "👀"

# A page button that is a command the session runs, as typed.
_ACTS = {"loopstop": "/loop stop", "bridgeoff": "/telegram off"}
# Pages the daemon draws itself: what they say is its own state.
_OWN_PAGES = ("terminals", "bridge", "mode", "repos")
# The menu (`daemon.COMMANDS`): the words this program reads itself, in the
# main view, and in a topic where it answers before the session does.
_MENU = ("stop", "new", "watch", "status", "model", "mode", "compact")
_MENU += ("help", "repo")
_COMMAND = re.compile(r"/([A-Za-z]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?\Z", re.S)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
# Names the conversation a message outside every topic starts (`_outside`).
_OUTSIDE = _uuid.uuid5(_uuid.NAMESPACE_DNS, "outside.telegram.yvsai")


def handle(d, update: dict) -> None:
    """One update, whatever it is."""
    if isinstance(update.get("callback_query"), dict):
        _callback(d, update["callback_query"])
    elif isinstance(update.get("stopped_message_generation"), dict):
        _stopped(d, update["stopped_message_generation"])
    elif isinstance(update.get("message"), dict):
        _message(d, update["message"])


# -- a message -------------------------------------------------------------


def _message(d, m: dict) -> None:
    chat = int((m.get("chat") or {}).get("id") or 0)
    text = str(m.get("text") or m.get("caption") or "")
    if not d.owner or chat != d.owner:
        _stranger(d, chat, text)
        return
    thread = m.get("message_thread_id") if m.get("is_topic_message") else None
    made = m.get("forum_topic_created")
    if isinstance(made, dict):
        if thread and d.topics.by_thread(int(thread)) is None:
            _person_topic(d, int(thread), str(made.get("name") or ""))
        return
    media = tg.media_of(m)
    if not text and media is None:
        return
    if tg.start_payload(text) == "":
        _greet(d)
        return
    if not d.topics_on:
        d.submit(lambda: d.plain(thread, TOPICS_OFF))
        return
    page = ui.page_for(text) if media is None else None
    cmd = _command(d, text) if media is None else None
    if thread is None:
        if cmd is not None:
            _main_command(d, *cmd)
        elif page is not None:
            _main_page(d, page)
        else:
            _outside(d, m, text, media)
        return
    t = d.topics.by_thread(int(thread))
    if t is None:
        t = _adopt(d, int(thread))
    if media is None and _typed_stop(d, text):
        said = _stop(d, t)
        if said == NOTHING_RUNS:
            d.submit(lambda: d.plain(t.thread, NOTHING_RUNS))
        else:
            _picked_up(d, m, t.thread)
        return
    if text and _typed_answer(d, t, text):
        return
    if cmd is not None and _topic_command(d, t, *cmd):
        return
    if page is not None:
        _page(d, t, page)
        return
    if text and media is None and _waited_for(d, t, text):
        _picked_up(d, m, t.thread)
        return
    note, cron = "", None
    if t.cron_task and not t.uuid:
        t, note, cron = _cron_conversation(d, t)
    _deliver(d, t, m, text, media, note=note, cron=cron)


def _command(d, text: str) -> tuple[str, str] | None:
    """(word, the rest) for a menu command addressed to this bot, else None:
    `/help@other_bot` is another bot's, and a word the menu does not hold is a
    message like any other."""
    got = _COMMAND.match((text or "").strip())
    if got is None:
        return None
    word, bot, rest = got.group(1).lower(), got.group(2), got.group(3)
    if word not in _MENU:
        return None
    if bot is not None and bot.lower() != _bot(d):
        return None
    return word, (rest or "").strip()


def _folder(arg: str, base: str) -> str | None:
    """The folder `arg` names, read from `base` where it is relative and with
    `~` the home folder; None where no folder is there."""
    arg = arg.strip()
    if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "'\"":
        arg = arg[1:-1]
    if not arg or "\x00" in arg:
        return None
    path = os.path.abspath(os.path.join(base, os.path.expanduser(arg)))
    return path if os.path.isdir(path) else None


def _shown(arg: str) -> str:
    """A path as typed, on one line and short enough to say back."""
    arg = " ".join(arg.split())
    return arg if len(arg) <= 120 else arg[:119] + "…"


def _main_command(d, word: str, arg: str) -> None:
    """A menu command outside every topic: this program answers it, and only
    `/new` and `/repo <path>` start anything."""
    if word == "help":
        d.submit(lambda: d.plain(None, HELP))
    elif word == "new" and not arg:
        _new_topic(d, d.home)
    elif word in ("new", "repo") and arg:
        folder = _folder(arg, d.home)
        if folder is None:
            line = NOT_A_FOLDER.format(path=_shown(arg))
            d.submit(lambda: d.plain(None, line))
        else:
            _new_topic(d, folder)
    elif word == "repo":
        _main_page(d, "repos")
    else:
        line = IN_A_TOPIC.format(cmd="/" + word)
        d.submit(lambda: d.plain(None, line))


def _topic_command(d, t, word: str, arg: str) -> bool:
    """A menu command in a topic, where this program answers it; False for one
    the session runs as it is typed (`/compact`, `/model gpt`)."""
    if word == "help":
        d.submit(lambda: d.plain(t.thread, HELP))
    elif word == "watch":
        t = d.topics.update(t.thread, watch=not t.watch)
        line = (
            "watching: every turn of this conversation is shown here."
            if t.watch
            else "not watching: only what is sent to the phone is shown."
        )
        d.submit(lambda: d.header(t))
        d.submit(lambda: d.plain(t.thread, line))
    elif word in ("status", "model", "mode") and not arg:
        _page(d, t, word)
    elif word == "new":
        base = t.folder or d.home
        folder = _folder(arg, base) if arg else base
        if folder is None:
            line = NOT_A_FOLDER.format(path=_shown(arg))
            d.submit(lambda: d.plain(t.thread, line))
        else:
            _new_topic(d, folder)
    elif word == "repo" and not arg:
        _page(d, t, "repos")
    elif word == "repo":
        folder = _folder(arg, t.folder or d.home)
        if folder is None:
            line = NOT_A_FOLDER.format(path=_shown(arg))
            d.submit(lambda: d.plain(t.thread, line))
        else:
            _move(d, t, folder)
    else:
        return False
    return True


def _new_topic(d, folder: str) -> None:
    """A new conversation in `folder`, in a topic made for it now and named
    after the folder (home's is just a new conversation)."""
    uid = _new_uuid()
    name = topics.NEW_NAME if folder == d.home else topics.name_for("", folder)
    d.submit(lambda: d.make_topic(uid, folder=folder, name=name, touched=True))


def _move(d, t, folder: str) -> str:
    """Point the conversation at `folder` and say so in its topic."""
    shown = ui.folder_label(folder, 64)
    running = d.owner_of(t.uuid) is not None
    got = d.move(t.thread, folder)
    if got == "moved":
        line = (MOVING if running else MOVED).format(folder=shown)
        renamed = not t.title
        d.submit(lambda: d._retitle(t.thread, None, renamed))
    elif got == "same":
        line = SAME_FOLDER.format(folder=shown)
    elif got == "terminal":
        line = HELD_BY_TERMINAL.format(folder=shown)
    else:
        return NOT_OPEN
    d.submit(lambda: d.plain(t.thread, line))
    return "moved" if got == "moved" else ""


def _stranger(d, chat: int, text: str) -> None:
    """Another chat: a `/start <secret>` is a pairing attempt, anything else is
    not this program's to answer."""
    secret = tg.start_payload(text)
    if not secret:
        return
    if tg.redeem(secret, chat) != "paired":
        return
    d.paired(chat)
    _greet(d)


def _greet(d) -> None:
    """The greeting, with the keyboard; the keyboard is then the one this
    version sends, so a start does not send it again (`Daemon._tidy`)."""
    d.submit(lambda: d.plain(None, GREETING, reply_markup=ui.nav_keyboard()))
    d.stamp_keyboard()


def _new_uuid() -> str:
    return str(_uuid.uuid4())


def _outside(d, m: dict, text: str, media) -> None:
    """A message in the chat's main view: a new conversation in the home
    folder, in a topic made for it now."""
    uid = _outside_uuid(d, m)

    def make():
        return d.topics.by_uuid(uid) or d.make_topic(
            uid, folder=d.home, name=topics.NEW_NAME, touched=True
        )

    t = d.topics.by_uuid(uid) or d.call(make)
    if t is None:
        d.submit(lambda: d.plain(None, "could not make a topic for that."))
        return
    _deliver(d, t, m, text, media)


def _outside_uuid(d, m: dict) -> str:
    mid = int(m.get("message_id") or 0)
    if not mid:
        return _new_uuid()
    chat = int((m.get("chat") or {}).get("id") or 0)
    bot = (d.bot or {}).get("id")
    return str(_uuid.uuid5(_OUTSIDE, f"{bot}:{chat}:{mid}"))


def _person_topic(d, thread: int, name: str) -> None:
    """A topic the user made: a new conversation, named after it, in the home
    folder."""
    now = d.now()
    d.topics.add(
        topics.Topic(
            thread=thread,
            uuid=_new_uuid(),
            folder=d.home,
            title=name,
            touched=True,
            made=now,
            last=now,
        )
    )
    t = d.topics.by_thread(thread)
    d.submit(lambda: d.header(t))


def _adopt(d, thread: int):
    """A topic the map does not hold (the map was set aside, or a topic from
    before it): a new conversation in the home folder, there."""
    now = d.now()
    d.topics.add(
        topics.Topic(
            thread=thread,
            uuid=_new_uuid(),
            folder=d.home,
            touched=True,
            made=now,
            last=now,
        )
    )
    return d.topics.by_thread(thread)


def _cron_conversation(d, t):
    """The first reply in a scheduled task's topic: a conversation for the
    task, in its folder, told what its last run said."""
    task = t.cron_task
    t = d.topics.update(t.thread, uuid=_new_uuid())
    note = (
        f"this conversation was started from the phone, in the topic of "
        f"the scheduled task {task!r}."
    )
    last = d.cron_last(task)
    cron = {"task": task, "output": last} if last else {"task": task}
    if last:
        note += " Its last run's output is attached as `cron.output`."
    return t, note, cron


def _deliver(
    d, t, m: dict, text: str, media, *, note: str = "", cron=None
) -> None:
    """`phone_message` to the conversation's owner, or to the headless session
    started for it."""
    msg = {
        "t": "phone_message",
        "mid": int(m.get("message_id") or 0),
        "text": text,
        "sent_at": float(m.get("date") or d.now()),
        "thread": t.thread,
    }
    from yvsai.core.telegram.daemon import LATE_S

    if d.now() - msg["sent_at"] > LATE_S:
        msg["late"] = True
    if media is not None:
        got = _download(d, t, m, media)
        if got:
            msg["media"] = [got]
        else:
            msg["media_lost"] = media.get("media_type", "file")
    if note:
        msg["note"] = note
    if cron is not None:
        msg["cron"] = cron
    _moved(d, t, msg)
    _hand(d, t, msg)
    _picked_up(d, m, t.thread)


def _moved(d, t, msg: dict) -> None:
    """A conversation moved since its last message is told so with the next
    one, once (`Daemon.move`)."""
    t = d.topics.by_thread(t.thread) or t
    if t.moved_from and t.folder:
        msg["moved"] = {"from": t.moved_from, "to": t.folder}
        d.topics.update(t.thread, moved_from="")


def _hand(d, t, msg: dict) -> None:
    """Give `msg` to the conversation: its owner, or the headless session
    started for it."""
    d.topics.update(t.thread, touched=True, last=d.now())
    state, titles = d.hand(t, msg)
    if state == "waiting":
        line = waiting(titles)
        d.submit(lambda: d.plain(t.thread, line))


def waiting(titles: list[str]) -> str:
    """`waiting: <title> is running`, for one or several."""
    names = " and ".join(titles) or "another session"
    verb = "is" if len(titles) <= 1 else "are"
    return f"waiting: {names} {verb} running"


def _bot(d) -> str:
    return str(d.bot.get("username") or "").lower()


def _typed_stop(d, text: str) -> bool:
    return text.strip().lower() in ("/stop", "/stop@" + _bot(d))


def _stop(d, t) -> str:
    """Stop the conversation's turn: the header's Stop button and a typed /stop
    both come here (the design's 7.7)."""
    owner = d.owner_of(t.uuid)
    if owner is None:
        return NOTHING_RUNS
    d.send(owner, {"t": "stop"})
    return "stopping"


def _picked_up(d, m: dict, thread) -> None:
    mid = m.get("message_id")

    def job():
        if mid:
            d._api("set_message_reaction", d.owner, mid, PICKED_UP)
        opt = {"message_thread_id": thread} if thread else {}
        d._api("send_chat_action", d.owner, "typing", **opt)

    d.submit(job)


def _download(d, t, m: dict, media: dict) -> dict | None:
    """The message's file, fetched into the conversation's media folder."""
    from yvsai.core.telegram.api import DOWNLOAD_MAX

    if int(media.get("file_size") or 0) > DOWNLOAD_MAX:
        return None
    r = d.api.get_file(str(media.get("file_id") or ""))
    if not r.ok or not isinstance(r.value, dict):
        return None
    remote = str(r.value.get("file_path") or "")
    if not remote:
        return None
    where = paths.telegram_media_dir(t.uuid)
    try:
        where.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    kind = str(media.get("media_type") or "file")
    given = os.path.basename(str(media.get("file_name") or ""))
    ext = os.path.splitext(remote)[1]
    name = _SAFE_NAME.sub("_", given).lstrip(".") or f"{kind}{ext}"
    dest = where / f"{int(m.get('message_id') or 0)}-{name}"
    got = d.api.download_file(remote, dest)
    if not got.ok:
        return None
    return {"path": str(dest), "type": kind}


def _waited_for(d, t, text: str) -> bool:
    got = d.take_wait(t.thread)
    if got is None:
        return False
    c, id_ = got
    d.send(c, {"t": "reply", "id": id_, "text": text})
    return True


def _typed_answer(d, t, text: str) -> bool:
    """A question card whose question is a text one takes the message as its
    answer."""
    found = d.question_on(t.thread)
    if found is None:
        return False
    token, card = found
    st = card.state
    st["ans"][st["idx"]] = ([], text)
    _moved_on(d, token, card)
    return True


def _main_page(d, page: str) -> None:
    """A keyboard page in the chat's main view: Terminals and Bridge are the
    chat's and drawn there; the rest are a conversation's and say where they
    are."""
    if page in ("terminals", "bridge", "repos"):
        text, kb = ui.render(page, d.own_snap(page, None))
        d.submit(lambda: d.page_out(None, text, kb))
        return
    line = f"{page} belongs to a conversation: tap it in that conversation's topic."
    d.submit(lambda: d.plain(None, line))


def _page(d, t, page: str) -> None:
    """A keyboard page: the daemon's own drawn by it, the conversation's asked
    of its owner, or drawn from what was last known with no session running."""
    if page in _OWN_PAGES:
        snap = d.own_snap(page, t.thread)
        text, kb = ui.render(page, snap)
        d.submit(lambda: d.page_out(t.thread, text, kb))
        return
    owner = d.owner_of(t.uuid)
    if owner is not None:
        d.want_page(owner, page, t.thread)
        return
    snap = dict(d.last_snap(t.thread))
    snap.setdefault("model", "")
    text, kb = ui.render(page, snap, saved=True)
    d.submit(lambda: d.page_out(t.thread, text, kb))


# -- the Stop on a draft -----------------------------------------------------


def _stopped(d, stop: dict) -> None:
    """Stop pressed on a turn's live line: the turn's owner stops it."""
    try:
        draft = int(stop.get("draft_id") or 0)
    except (TypeError, ValueError):
        return
    c = d.live_turn(draft)
    if c is not None:
        d.send(c, {"t": "stop"})


# -- a button --------------------------------------------------------------


def _callback(d, q: dict) -> None:
    """A tap."""
    data = str(q.get("data") or "")
    chat = int(((q.get("message") or {}).get("chat") or {}).get("id") or 0)
    said = ""
    if d.owner and chat == d.owner:
        try:
            said = _tap(d, q, data)
        except (ValueError, IndexError, TypeError):
            # Data that does not parse, or a page that moved: a
            # stale card.
            log.debug("a tap that does not place: %r", data[:64])
            said = cards.expired()
        except Exception:  # noqa: BLE001
            log.exception("a tap that failed: %r", data[:64])
            said = TAP_FAILED
    else:
        said = cards.expired()
    cid = str(q.get("id") or "")
    if cid:
        d.submit(lambda: d._api("answer_callback_query", cid, said or ""))


def _thread_of(q: dict):
    m = q.get("message") or {}
    return m.get("message_thread_id") if m.get("is_topic_message") else None


def _tap(d, q: dict, data: str) -> str:
    """The tap's answer text, empty for none."""
    head, _, rest = data.partition(":")
    if head == "a":
        return _approval(d, rest)
    if head == "h":
        return _header(d, rest)
    if head == "t":
        verb, _, uid = rest.partition(":")
        return _open(d, uid) if verb == "open" else cards.expired()
    if head == "act":
        return _act(d, q, rest)
    if head == "r":
        return _repo_tap(d, q, rest)
    return cards.expired()


def _repo_tap(d, q: dict, rest: str) -> str:
    """A folder on the Repos page: in a topic its conversation moves there, in
    the main view a conversation starts there."""
    i, _, key = rest.partition(":")
    thread = _thread_of(q)
    folders = d.repo_folders(d.near(thread))
    if key != ui.repos_key(folders):
        return cards.expired()
    folder = folders[int(i)]
    if not os.path.isdir(folder):
        return cards.expired()
    t = d.topics.by_thread(int(thread)) if thread else None
    if t is None:
        _new_topic(d, folder)
        return ui.folder_label(folder, 48)
    got = _move(d, t, folder)
    return "moved" if got == "moved" else ""


def _approval(d, rest: str) -> str:
    """A tap is handed to the asker and recorded nowhere yet: the session
    decides whether it stands (the terminal may have answered first, Esc vetoes
    a tap) and its `card_close` says what the card becomes."""
    token, _, choice = rest.partition(":")
    if choice not in cards.CHOICES:
        return cards.expired()
    card = d.tap_card(token)
    if card is None:
        return cards.expired()
    d.send(card.client, {"t": "answer", "id": card.id, "choice": choice})
    return ""


def _header(d, rest: str) -> str:
    verb, _, th = rest.partition(":")
    t = d.topics.by_thread(int(th))
    if t is None:
        return cards.expired()
    if verb in ("watch", "unwatch"):
        t = d.topics.update(t.thread, watch=verb == "watch")
        d.submit(lambda: d.header(t))
        return "watching" if verb == "watch" else "not watching"
    if verb == "stop":
        return _stop(d, t)
    if verb == "new":
        uid, folder = _new_uuid(), t.folder or d.home
        d.submit(
            lambda: d.make_topic(
                uid, folder=folder, name=topics.NEW_NAME, touched=True
            )
        )
        return ""
    return cards.expired()


def _open(d, uid: str) -> str:
    """A conversation tapped on the Terminals page: its topic, made where it
    has none, and from now on reachable from the phone."""
    owner = d.owner_of(uid)
    if owner is None and d.topics.by_uuid(uid) is None:
        return NOT_OPEN

    def job():
        t = d.topic_for(uid, owner, touched=True)
        if t is not None and not t.touched:
            d.topics.update(t.thread, touched=True)

    d.submit(job)
    return ""


def _act(d, q: dict, rest: str) -> str:
    verb, _, arg = rest.partition(":")
    if verb in ("ask", "askmv", "askdone"):
        return _ask_tap(d, verb, arg)
    thread = _thread_of(q)
    t = d.topics.by_thread(int(thread)) if thread else None
    if verb == "watch" and t is not None:
        t = d.topics.update(t.thread, watch=arg == "on")
        d.submit(lambda: d.header(t))
        return "watching" if arg == "on" else "not watching"
    line = _ACTS.get(verb)
    if verb == "model":
        i, _, key = arg.partition(":")
        models = d.last_snap(thread).get("used_models") or []
        if key != ui.models_key(models):
            return cards.expired()
        line = f"/model {models[int(i)]}"
    if not line or t is None:
        return cards.expired()
    m = q.get("message") or {}
    _hand(
        d,
        t,
        {
            "t": "phone_message",
            "mid": int(m.get("message_id") or 0),
            "text": line,
            "sent_at": d.now(),
            "thread": t.thread,
        },
    )
    return ""


def _ask_tap(d, verb: str, arg: str) -> str:
    """A question card's buttons, as the terminal's card takes them: an option
    answers its question and moves on, Other turns it into one to write in,
    back and next move, send finishes."""
    from yvsai.core import ask

    parts = arg.split(":")
    token = parts[0]
    card = d.card(token)
    if card is None or card.state is None:
        return cards.expired()
    st = card.state
    if verb == "askdone":
        _finish(d, token)
        return ""
    qi = int(parts[1])
    if not 0 <= qi < len(st["qs"]):
        return cards.expired()
    if verb == "askmv":
        st["idx"] = qi
        _redraw(d, card)
        return ""
    picked = st["qs"][qi].rows()[int(parts[2])]
    if picked.label == ask.OTHER:
        st["ans"][qi] = None
        st["idx"] = qi
        st["qs"][qi] = dataclasses.replace(st["qs"][qi], kind="text")
        _redraw(d, card)
        return "write your answer"
    st["ans"][qi] = ([picked.label], "")
    if qi + 1 < len(st["qs"]):
        st["idx"] = qi + 1
    _moved_on(d, token, card)
    return ""


def _moved_on(d, token: str, card) -> None:
    """After an answer: finished when every question has one, the card drawn
    again otherwise."""
    st = card.state
    if all(st["ans"]):
        _finish(d, token)
        return
    if st["ans"][st["idx"]]:
        nxt = next((i for i, a in enumerate(st["ans"]) if not a), st["idx"])
        st["idx"] = nxt
    _redraw(d, card)


def _redraw(d, card) -> None:
    text, kb = ui.ask_card(card.state)

    def job():
        if card.mid is not None:
            d._api(
                "edit_message_text",
                d.owner,
                card.mid,
                text,
                parse_mode="HTML",
                reply_markup=kb,
            )

    d.submit(job)


def _finish(d, token: str) -> None:
    """The answers go to the session that asked, one per question: the labels
    picked and anything written, or None for one left blank."""
    card = d.take_card(token)
    if card is None:
        return
    choice = [
        {"labels": list(a[0]), "note": a[1]} if a else None
        for a in card.state["ans"]
    ]
    d.send(card.client, {"t": "answer", "id": card.id, "choice": choice})
    at = d.now()
    d.submit(lambda: d.close_card(card, "answered", "phone", at))
