"""The Telegram bridge's configuration: the token, and the one owner."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from yvsai import paths
from yvsai.store import config_io

_HEADER = (
    "yvsai telegram — the bot that lets you drive this from your phone. "
    'Get a token from @BotFather and paste it into "token", then run '
    "/telegram on and scan the QR to pair. owner_chat_id fills itself when "
    "you pair; a bot with no owner answers nobody, which is the point. A "
    "chat id is a Telegram ACCOUNT, not a device."
)

# Follows env_var_for() in backend/providers.py, so there is one spelling rule
# for every secret this program reads.
TOKEN_ENV = "YVSAI_TELEGRAM_API_KEY"

DEFAULTS: dict[str, Any] = {
    "token": "",
    # 0 means unpaired.
    "owner_chat_id": 0,
    # ISO stamp of when the pairing happened, for /telegram status.
    "paired_at": "",
    "poll_seconds": 25,
    # The folder a conversation started from the phone works in.
    "home": "",
    # Rich messages first; off sends HTML first, for an app that shows a
    # rich message as unsupported.
    "rich": True,
}

_notes: list[str] = []


def notes() -> list[str]:
    """What the last load() had to change, surfaced when the bridge starts."""
    return list(_notes)


def config_file() -> Path:
    """Resolved on every call, never frozen at import."""
    return paths.telegram_file()


# -- coercion --------------------------------------------------------------


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{v!r} is not a yes or a no")


def _as_int(v: Any) -> int:
    return int(str(v).strip())


_COERCE = {
    "token": lambda v: str(v or "").strip(),
    "owner_chat_id": _as_int,
    "paired_at": lambda v: str(v or ""),
    "enabled": _as_bool,
    "poll_seconds": lambda v: max(1, min(50, _as_int(v))),
    "home": lambda v: str(v or "").strip(),
    "rich": _as_bool,
}


def load() -> dict[str, Any]:
    """Defaults overlaid with whatever was saved, every value coerced."""
    cfg = dict(DEFAULTS)
    _notes.clear()
    saved = config_io.load(config_file())
    for k, v in saved.items():
        if k not in DEFAULTS:
            continue  # a stale key after an upgrade is harmless
        try:
            cfg[k] = _COERCE[k](v)
        except (TypeError, ValueError) as e:
            cfg[k] = DEFAULTS[k]
            _notes.append(
                f"{k}: not usable ({e}) — using the default {DEFAULTS[k]!r}."
                if k != "token"
                else f"{k}: not usable — ignoring it."
            )
    # The old multi-peer list.
    if not cfg["owner_chat_id"] and saved.get("peers"):
        for p in saved["peers"]:
            if not isinstance(p, dict):
                continue
            scope = str(p.get("scope") or "owner").strip().lower()
            if scope not in ("owner", ""):
                continue
            try:
                cfg["owner_chat_id"] = _as_int(p.get("chat_id"))
            except (TypeError, ValueError):
                continue
            _notes.append(
                f"peers is now a single owner — chat {cfg['owner_chat_id']} "
                f"carried across from the old pairing."
            )
            break
    return cfg


def save(cfg: dict[str, Any]) -> None:
    """Only what differs from the default."""
    out = {k: v for k, v in cfg.items() if k in DEFAULTS and v != DEFAULTS[k]}
    try:
        config_io.save(config_file(), out, _HEADER)
    except OSError:
        pass


def ensure_file() -> Path:
    """Create it, with the readme and every key, if it is not there."""
    path = config_file()
    if not path.exists():
        try:
            config_io.save(path, dict(DEFAULTS), _HEADER)
        except OSError:
            pass
    return path


def token() -> tuple[str, str]:
    if v := os.getenv(TOKEN_ENV):
        return v, TOKEN_ENV
    try:
        from yvsai.backend.providers import secrets as store

        if v := store.get("telegram"):
            return v, store.backend()
    except Exception:  # noqa: BLE001
        pass
    return load()["token"], str(config_file())


def is_owner(cfg: dict[str, Any], chat_id: Any) -> bool:
    """Is this chat the paired owner?"""
    owner = (cfg or {}).get("owner_chat_id") or 0
    if not owner:
        return False
    try:
        return _as_int(chat_id) == owner
    except (TypeError, ValueError):
        return False
