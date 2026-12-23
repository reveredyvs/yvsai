"""The Telegram bridge, minus the socket."""

from __future__ import annotations

import secrets as _secrets
import time
from pathlib import Path

from yvsai import paths
from yvsai.store import config_io
from yvsai.store import telegram as store

# Two matrix rows per text line: dark-top/dark-bottom pick the half block.
_HALF = {(0, 0): " ", (1, 0): "▀", (0, 1): "▄", (1, 1): "█"}


def new_secret() -> str:
    """A one-time pairing secret."""
    return _secrets.token_hex(16)


def deep_link(username: str, secret: str) -> str:
    """The `t.me` start link the QR encodes."""
    return f"https://t.me/{username.lstrip('@')}?start={secret}"


def qr_lines(data: str, border: int = 2) -> list[str]:
    """`data` as a QR in terminal rows."""
    import segno

    rows = [
        list(r)
        for r in segno.make(data, error="m").matrix_iter(
            scale=1, border=border
        )
    ]
    if len(rows) % 2:  # a half-block line needs a pair; pad a blank row
        rows.append([0] * len(rows[0]))
    out: list[str] = []
    for y in range(0, len(rows), 2):
        top, bot = rows[y], rows[y + 1]
        out.append("".join(_HALF[(top[x], bot[x])] for x in range(len(top))))
    return out


# -- pairing ---------------------------------------------------------------


def _pending_file() -> Path:
    return paths.telegram_pairing_file()


def pairing_open(now: float | None = None) -> bool:
    """Is a pairing window open."""
    pending = config_io.load(_pending_file())
    if not pending.get("secret"):
        return False
    now = time.time() if now is None else now
    return now < float(pending.get("expires", 0))


def open_pairing(ttl: int = 600) -> str:
    """Start a pairing window: a fresh secret, stashed with an expiry."""
    secret = new_secret()
    path = _pending_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    config_io.save(path, {"secret": secret, "expires": time.time() + ttl})
    return secret


def redeem(secret: str, chat_id: int, now: float | None = None) -> str:
    """Turn a `/start <secret>` into the locked owner."""
    path = _pending_file()
    pending = config_io.load(path)
    stored = pending.get("secret")
    if not stored:
        return "no_pending"
    now = time.time() if now is None else now
    if now >= float(pending.get("expires", 0)):
        path.unlink(missing_ok=True)
        return "expired"
    if not _secrets.compare_digest(str(stored), str(secret)):
        return "mismatch"
    cfg = store.load()
    cfg["owner_chat_id"] = int(chat_id)
    cfg["paired_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    store.save(cfg)
    path.unlink(missing_ok=True)
    return "paired"


# -- routing ---------------------------------------------------------------


# The media a message can carry, in the order we prefer to name it. A photo is
# a list of sizes; everything else is a single object with a file_id.
_MEDIA = ("photo", "video", "voice", "audio", "video_note", "document")


def media_of(m: dict) -> dict | None:
    """The downloadable media in a message, or None."""
    photos = m.get("photo")
    if photos:  # a list of sizes, smallest to largest
        big = photos[-1]
        return {
            "media_type": "photo",
            "file_id": big.get("file_id"),
            # Carried so the bridge can refuse a fetch it knows
            # will fail: the bot API's getFile is capped at 20MB,
            # and a note beats a silent nothing.
            "file_size": big.get("file_size", 0),
        }
    for kind in _MEDIA[1:]:
        obj = m.get(kind)
        if isinstance(obj, dict) and obj.get("file_id"):
            return {
                "media_type": kind,
                "file_id": obj.get("file_id"),
                "file_name": obj.get("file_name", ""),
                "file_size": obj.get("file_size", 0),
            }
    return None


def classify(update: dict) -> dict | None:
    """Normalise a raw Telegram update to the fields the bridge acts on, or
    None for a type v1 does not handle (a sticker, a poll)."""
    if "message" in update:
        m = update["message"]
        media = media_of(m)
        if media:
            return {
                "kind": "media",
                "update_id": update.get("update_id"),
                "chat_id": (m.get("chat") or {}).get("id"),
                "message_id": m.get("message_id"),
                "caption": m.get("caption", "") or "",
                **media,
            }
        text = m.get("text")
        if text is None:
            return None
        return {
            "kind": "message",
            "update_id": update.get("update_id"),
            "chat_id": (m.get("chat") or {}).get("id"),
            "message_id": m.get("message_id"),
            "text": text,
        }
    if "callback_query" in update:
        cq = update["callback_query"]
        msg = cq.get("message") or {}
        return {
            "kind": "callback",
            "update_id": update.get("update_id"),
            "chat_id": (msg.get("chat") or {}).get("id"),
            "message_id": msg.get("message_id"),
            "data": cq.get("data", ""),
            "callback_id": cq.get("id"),
        }
    return None


def start_payload(text: str) -> str | None:
    """The payload of a `/start`, or None if it is not one."""
    if text == "/start":
        return ""
    if text.startswith("/start "):
        return text[len("/start ") :].strip()
    return None


def route(cfg: dict, msg: dict) -> tuple:
    """What an update is allowed to do."""
    text = msg.get("text") or ""
    payload = start_payload(text) if msg.get("kind") == "message" else None
    if payload:
        return ("pair", payload)
    if store.is_owner(cfg, msg.get("chat_id")):
        return ("owner", msg)
    return ("ignore",)
