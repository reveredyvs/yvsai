"""The phone's cards: an approval, the record it becomes, a topic's header, and
the keyboard builders every page shares.
"""

from __future__ import annotations

import re
import time

from yvsai.core.telegram import format

# -- glyphs. One per state, so a card is scannable at a glance and never leans
# on colour (Telegram gives us none). ---------------------------------.
BOT = "🤖"
WORKING = "◐"
DONE = "✅"
FAIL = "✗"
STOP = "■"
BACK = "↩"

# The answers an approval card may offer, in the order it offers them, and what
# each button says.
CHOICES = ("once", "session", "deny")
_LABEL = {"once": "✓ Once", "session": "This session", "deny": "✗ Deny"}

_DONE = {
    "once": "✓ Allowed once",
    "session": "✓ Allowed for this session",
    "always": "✓ Allowed always",
    "deny": "✗ Denied",
}
_BY = {"phone": " · by you, from the phone", "terminal": " at the terminal"}

EXPIRED = "this card has expired"


def esc(s) -> str:
    """HTML-escape text for parse_mode=HTML."""
    return (
        str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


_MARKUP = re.compile(r"([\\`*_\[\]()<>#+\-.!|~$&={}^])")
_CONTROL = re.compile(
    "[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]"
)


def literal(text) -> str:
    """`text` on one line, drawn as written by rich Markdown: a control
    character out, every markup character escaped."""
    flat = " ".join(_CONTROL.sub("", s) for s in str(text or "").split())
    return _MARKUP.sub(r"\\\1", flat)


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


# -- keyboards --------------------------------------------------------------

_CB_MAX = 64  # Bot API hard limit on callback_data, in bytes.


def cb(*parts) -> str:
    """A callback token, colon-joined and length-checked."""
    s = ":".join(str(p) for p in parts)
    if len(s.encode()) > _CB_MAX:
        raise ValueError(f"callback data over {_CB_MAX} bytes: {s!r}")
    return s


def inline(rows) -> dict:
    """An inline keyboard from rows of (label, callback_data)."""
    keyboard = []
    for row in rows:
        keyboard.append(
            [
                {"text": str(label), "callback_data": cb(data)}
                for label, data in row
            ]
        )
    return {"inline_keyboard": keyboard}


def reply_keyboard(rows) -> dict:
    """The persistent nav bar under the composer."""
    return {
        "keyboard": [[{"text": str(b)} for b in row] for row in rows],
        "resize_keyboard": True,
        "is_persistent": True,
    }


# -- cards ------------------------------------------------------------------


def approval(
    command: str,
    description: str,
    asker: str,
    buttons,
    token: str,
    *,
    at: float | None = None,
) -> tuple[str, dict]:
    """An approval card: what is asked (the description's first line in bold,
    its other lines under it), the command in a fence it cannot close, who
    asked and when, and one button per answer offered."""
    unknown = [b for b in buttons if b not in CHOICES]
    if unknown:
        raise ValueError(f"an approval card offers no {unknown[0]!r}")
    lines = (description or "").splitlines() or [""]
    head = f"**{literal(lines[0])}**" if lines[0].strip() else ""
    rest = "  \n".join(literal(ln) for ln in lines[1:] if ln.strip())
    parts = [p for p in (head, rest) if p]
    parts.append(format.untrusted(command))
    when = _clock(time.time() if at is None else at)
    parts.append(f"asked by {literal(asker)} · {when}")
    keyboard = inline(
        [[(_LABEL[b], cb("a", token, b)) for b in CHOICES if b in buttons]]
    )
    return "\n\n".join(parts), keyboard


def record(choice: str, by: str, at: float) -> str:
    """What an answered card becomes: who answered it, how, and when."""
    said = _DONE.get(choice)
    if said is None:
        return f"Not answered · {_clock(at)}"
    return f"{said}{_BY.get(by, '')} · {_clock(at)}"


def expired() -> str:
    return EXPIRED


def fits(markdown: str) -> bool:
    """Whether the card goes in one rich message."""
    return format.units(markdown) <= format.RICH_MAX


def header(topic, model: str, mode: str, running: bool) -> tuple[str, dict]:
    """A topic's pinned first message: the conversation, where it works, on
    what, and whether a turn runs; Watch or Unwatch, Stop while a turn runs,
    and New, a conversation of its own in the same folder."""
    name = topic.title or topic.folder or "new conversation"
    state = "running" if running else "idle"
    lines = [
        f"**{literal(name)}**",
        f"{literal(topic.folder) or '—'} · {literal(model) or '—'} · "
        f"{literal(mode) or '—'} · {state}",
    ]
    t = topic.thread
    row = [
        ("Unwatch", cb("h", "unwatch", t))
        if topic.watch
        else ("Watch", cb("h", "watch", t))
    ]
    if running:
        row.append(("Stop", cb("h", "stop", t)))
    row.append(("New", cb("h", "new", t)))
    return "\n\n".join(lines), inline([row])
