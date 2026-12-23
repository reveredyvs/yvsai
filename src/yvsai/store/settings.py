"""Settings persistence, and the session API backed by the database."""

from __future__ import annotations

import json
import re
from typing import Any

from yvsai import paths
from yvsai.core.client import Message
from yvsai.core.params import ALL, defaults
from yvsai.store import config_io
from yvsai.store.db import db


def config_file():
    """Resolved on every call, never frozen at import."""
    return paths.settings_file()


_HEADER = """yvsai settings — edit freely, or use /set from inside the app.
Unknown keys are ignored, so a stale key after an upgrade is harmless.
Keys beginning with an underscore are internal bookkeeping."""


# Yours, and not a sampling or server parameter: saved and restored.
PERSISTED = (
    "_last_model",
    "_system_prompt",
    "_preset",
    "_skin",
    "_output_style",
    "_timestamps",
    "mcp_mode",
    "_superseded",
    # The offload strategy a model's own launch line replaced with `manual`
    # (`backend/modelflags.apply`), so the next model gets it back
    "_offload_before",
)

TRANSIENT = (
    # The words a model's own launch line carries that no parameter names
    # (`backend/modelflags.apply`)
    "_extra_args",
    "_model_id",
    "_extra_body",
    "_hosted",
    "_no_images",
    "_no_audio",
    "_no_video",
    "_tool_choice",
    "_summaries",
    "_facts_for",
    "_no_temperature",
    "_no_reasoning",
    "_efforts",
    "_local_efforts",
    "_mode_body",
    "_mode_headers",
)


SUPERSEDED: dict[str, tuple[Any, Any]] = {
    "max_tokens": (1024, -1),
    "max_agents": (3, 0),
    # The sampling defaults, moved to what the published reasoning recipes
    # converge on.
    "temperature": (0.7, 0.6),
    "top_p": (0.8, 0.95),
    "presence_penalty": (1.5, 0.0),
    "advisor_effort": ("xhigh", "high"),
    "ground": ("paint", "auto"),
    "text_weight": ("heavy", "regular"),
    "sounds": (True, False),
}

# Keys that changed name.
RENAMED: dict[str, str] = {
    "proxy_url": "subscription_url",
    "proxy_command": "subscription_command",
    "_autocompact": "autocompact",
}

# Values a key no longer accepts, mapped to what replaces them
REMAPPED_VALUES: dict[str, dict[str, str]] = {
    "permission_mode": {"auto": "manual"},
}

UNUSABLE_FALLS_TO: dict[str, Any] = {"telemetry": "off"}

REMOVED: dict[str, str] = {
    "agent_soft_limit": "the subagent wrap-up nudge it set was removed",
    # A finished subagent waited this long and exited; it saves and waits
    # for a message now, for as long as the conversation lasts.
    "agent_linger": "a subagent that has reported now waits until it is "
    "messaged, finished or killed",
    "advisor_every": "the advisor is named when calls keep failing or a "
    "turn that changed several files is ending",
    "subagent_every": "subagents are named when a turn has read a lot",
    # The phone daemon keeps watching per conversation, as its topic's own
    # state; a setting for the whole terminal has nothing to set.
    "telegram_watch": "watching is per conversation now: /telegram watch "
    "on or off, or the topic's own Mode page",
}

_migrated: list[str] = []


def migrations_applied() -> list[str]:
    """What the last load_settings() dropped."""
    return list(_migrated)


# Keys the project overlay set at the last load.
_project_keys: set[str] = set()


def load_settings() -> dict[str, Any]:
    """Defaults, overlaid with home, overlaid with this project's overrides."""
    s = defaults()
    saved = dict(config_io.load(config_file()))
    # Off the home file alone, before the overlay is laid on it: the record
    # is of what this file has been through.
    seen = saved.get("_superseded")
    if not isinstance(seen, dict):
        seen = {}
    proj = paths.project_settings_file()
    _project_keys.clear()
    if proj is not None:
        # Over the top, key by key: a value the project sets wins, a
        # value only home sets survives.
        overlay = config_io.load(proj)
        saved.update(overlay)
        _project_keys.update(k for k in overlay if not k.startswith("_"))
    _migrated.clear()
    for k, v in saved.items():
        if new := RENAMED.get(k):
            if new not in saved:
                _migrated.append(f"{k} is now {new} — your value was kept.")
                k = new
            else:
                continue  # the new spelling is already there and wins
        if k in REMOVED:
            _migrated.append(
                f"{k} was removed — {REMOVED[k]}. Your value is dropped."
            )
            continue
        if k not in ALL and k not in PERSISTED:
            continue
        if remap := REMAPPED_VALUES.get(k):
            if (new_v := remap.get(str(v))) is not None:
                _migrated.append(f"{k}: {v!r} was removed — using {new_v!r}.")
                v = new_v
        if k in ALL:
            # The header says "edit freely", so this has to survive
            # being edited.
            try:
                v = ALL[k].coerce(v)
            except (ValueError, TypeError) as e:
                # A typo is not an instruction.
                if k in UNUSABLE_FALLS_TO:
                    s[k] = UNUSABLE_FALLS_TO[k]
                    _migrated.append(
                        f"{k}: {v!r} is not usable ({e}) — using {s[k]!r}."
                    )
                    continue
                _migrated.append(
                    f"{k}: {v!r} is not usable ({e}) — using the default "
                    f"{ALL[k].default!r}."
                )
                continue
        # After coercion, so "1024" is recognised as the superseded
        # default rather than sailing past as a string.
        was, now = SUPERSEDED.get(k, (object(), None))
        if (
            v == was
            and s.get(k) == now
            and k not in _project_keys
            and not (k in seen and seen[k] == was)
        ):
            _migrated.append(
                f"{k}: {_word(was)} was the old default and was frozen into "
                f"your settings file — using {_word(now)}. `/set {k} "
                f"{_word(was)}` pins it back."
            )
            continue
        s[k] = v
    s["_superseded"] = {k: was for k, (was, _) in SUPERSEDED.items()}
    return s


def _word(v: Any) -> Any:
    """A value as `/set` takes it: a switch is on or off, not True."""
    if isinstance(v, bool):
        return "on" if v else "off"
    return v


def save_settings(settings: dict[str, Any]) -> None:
    """Only what differs from the default."""
    out: dict[str, Any] = {}
    for k, v in settings.items():
        if k in PERSISTED:
            if v is not None:
                out[k] = v
        elif k in ALL and v != ALL[k].default:
            out[k] = v
    # A key the project overlay set goes back to the overlay, so a
    # project's choice stays that project's.
    proj = paths.project_settings_file()
    if proj is not None and _project_keys:
        mine = {k: settings[k] for k in _project_keys if k in settings}
        out = {k: v for k, v in out.items() if k not in _project_keys}
        try:
            config_io.save(proj, mine)
        except OSError:
            pass
    try:
        config_io.save(config_file(), out, _HEADER)
    except OSError:
        pass


# -- sessions --------------------------------------------------------------


def _title_from(messages: list[Message]) -> str:
    """Derive a title from the first thing the PERSON said."""
    for m in messages:
        if m.role == "user" and isinstance(m.content, str):
            if title := title_from_text(m.content):
                return title
    return ""


def save_conversation(
    name: str,
    messages: list[Message],
    settings: dict[str, Any],
    model: str = "",
    *,
    screened: bool,
) -> int:
    """Persist under an explicit name."""
    d = db()
    sid = d.new_session(model, {k: v for k, v in settings.items() if k in ALL})
    if screened:
        d.mark_screened(sid)
    d.set_title(sid, name or _title_from(messages))
    for i, m in enumerate(messages):
        d.add_message(
            sid,
            i,
            m.role,
            m.content,
            m.tool_calls,
            m.tool_call_id,
            m.name,
            created=getattr(m, "at", None),
        )
    return sid


def name_conversation(sid: int, name: str) -> None:
    db().set_title(sid, name, named=True)


def title_of(sid: int) -> str:
    return str(db().get_title(sid) or "")


def autosave(
    messages: list[Message],
    settings: dict[str, Any],
    model: str = "",
    *,
    screened: bool,
) -> str:
    """Save so /new never silently discards work."""
    title = _title_from(messages) or "conversation"
    save_conversation(title, messages, settings, model, screened=screened)
    return title


def when_label(mtime: float) -> str:
    """When a conversation happened, as somebody remembers it."""
    import time as _t

    delta = max(0.0, _t.time() - float(mtime or 0))
    if delta < 90:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 22 * 3600:
        return f"{int(delta // 3600)}h ago"
    if delta < 46 * 3600:
        return "yesterday"
    return _t.strftime("%d %b", _t.localtime(mtime))


# The harness's own voice.
_BRACKETED = __import__("re").compile(r"^\s*\[[^\]]*\]\s*")

# The notes that carry output beneath them. Matched on the opener alone,
# because what follows is the program's, not yours.
_HARNESS_OPENER = __import__("re").compile(
    r"^\s*<system_note_[0-9a-fA-F]+\b"
    r"|^\s*\[System:"
    # The intermediate [harness: …] wording, on 4653 messages on disk.
    r"|^\s*\[harness:"
    # And the shapes that predate the unified wording, so an old session is
    # not titled after a command note.
    r"|^\s*\[(?:I ran (?:the command|this)|the user ran|report from"
    r"|message from|background job|sent by the user during)",
    __import__("re").I,
)

TITLE_LEN = 60

# The marks this program prints in front of its own lines.
_OWN_VOICE = "✓⚠✗◆◍◇⤷❯›»▸·→⬦▰▯✳✷❖"


def title_from_text(text: str) -> str:
    """A title from a message, or "" when there is nothing worth using."""
    from yvsai.core import provenance

    if "<user_message_" in str(text or ""):
        from yvsai.core.memory_inject import person_said

        if words := person_said(str(text)):
            text = words
    said = provenance.strip(str(text or "").strip()).strip()
    if _HARNESS_OPENER.match(said):
        return ""
    while True:
        stripped = _BRACKETED.sub("", said)
        if stripped == said:
            break
        said = stripped.strip()
    said = " ".join(said.split())
    if not said:
        return ""
    if len(said) <= TITLE_LEN:
        return said
    cut = said[:TITLE_LEN].rsplit(" ", 1)[0].rstrip()
    return cut or said[:TITLE_LEN].rstrip()


# When a conversation has earned a written title, and when it has become a
# different conversation. Two, and then it stops.
TITLE_AT = (6, 30)


# Past TITLE_AT a title is due again every this many messages.
TITLE_EVERY = 24

# `_titles_written` for a conversation a PERSON named: never due. A count
# cannot say this any more now that no count means "done".
PINNED = -1


def title_due(messages: int, written: int) -> bool:
    """Is a written title due now?"""
    if written == PINNED or written < 0:
        return False
    if written < len(TITLE_AT):
        return messages >= TITLE_AT[written]
    past = written - len(TITLE_AT) + 1
    return messages >= TITLE_AT[-1] + TITLE_EVERY * past


def titles_written_on_resume(named: bool) -> int:
    """What `_titles_written` a reopened conversation starts at: pinned if a
    user named it, else past the first two."""
    return PINNED if named else len(TITLE_AT)


# What a small model says when it means well. "Sure!
_PREAMBLE = __import__("re").compile(
    r"^\s*(?:sure[!,.]?\s*)?(?:here(?:'s| is)[^:]{0,30}:)\s*",
    __import__("re").I,
)
_REFUSAL = __import__("re").compile(
    r"^\s*(?:i (?:cannot|can't|am unable)|sorry\b)", __import__("re").I
)

# Longer than this is not a title, it is an answer to a different question.
MAX_WRITTEN = 70


def clean_written_title(raw: str) -> str:
    said = " ".join(str(raw or "").split())
    said = _PREAMBLE.sub("", said).strip()
    if not said or _REFUSAL.match(said) or _HARNESS_OPENER.match(said):
        return ""
    said = said.strip("\"'`").rstrip(".").strip()
    if not said or len(said) > MAX_WRITTEN:
        return ""
    return said


def resumable(saved: dict) -> dict:
    """The settings a reopened conversation should bring with it."""
    from yvsai.core.params import SERVER_PARAMS

    launch = {p.name for p in SERVER_PARAMS}
    return {
        k: v
        for k, v in (saved or {}).items()
        if k in ALL and k not in launch and not k.startswith("_")
    }


# How many past conversations any surface offers.
LISTING_LIMIT = 30


def listing_title(raw: str, sid: int) -> str:
    """What to show for a session in a list."""
    said = " ".join(str(raw or "").strip().split("\n")[0].split())
    if not said:
        return f"session {sid}"
    if said[0] in _OWN_VOICE or _HARNESS_OPENER.match(said):
        return f"session {sid}"
    return said


def session_id_for(ref: str | int) -> int | None:
    """The row an id, a title or a *listing label* refers to."""
    d = db()
    if isinstance(ref, int) or str(ref).isdigit():
        return int(ref)
    needle = str(ref).strip().lower()
    rows = d.recent(200)
    # `#12` is a session, named the one way a listing cannot take back.
    if m := re.fullmatch(r"#\s*(\d+)", needle):
        want = int(m.group(1))
        if any(int(r["id"]) == want for r in rows):
            return want
        return None
    if m := re.fullmatch(r"session\s+(\d+)", needle):
        want = int(m.group(1))
        if any(int(r["id"]) == want for r in rows):
            return want
    for r in rows:
        if (r["title"] or "").lower().startswith(needle):
            return int(r["id"])
    return None


def _here() -> str:
    """The current project's folded scope."""
    from yvsai import paths

    return paths._safe_scope(paths.current_scope())


def list_conversations(
    limit: int = LISTING_LIMIT,
) -> list[tuple[str, float, int]]:
    """(title, updated, message_count), newest first."""
    return [
        (listing_title(r["title"], r["id"]), r["updated"], r["n"])
        for r in db().recent(limit, scope=_here())
    ]


def sessions(limit: int = LISTING_LIMIT) -> list[dict]:
    """Rows with ids, for commands that need to address a session."""
    return [
        {
            "id": r["id"],
            "title": listing_title(r["title"], r["id"]),
            "updated": r["updated"],
            "model": r["model"],
            "n": r["n"],
        }
        for r in db().recent(limit, scope=_here())
    ]


def _to_messages(rows: list[dict]) -> list[Message]:
    return [
        Message(
            role=r["role"],
            content=r["content"],
            tool_calls=r["tool_calls"],
            tool_call_id=r["tool_call_id"],
            name=r["name"],
            reasoning=r.get("reasoning"),
            at=r.get("created") or None,
        )
        for r in rows
    ]


def load_conversation(
    ref: str | int,
) -> tuple[list[Message], dict[str, Any], str]:
    """Load by session id, or by (unique) title prefix."""
    d = db()
    sid = session_id_for(ref)
    if sid is None:
        raise KeyError(f"no session matching {ref!r}")
    rows = d.load_messages(sid)
    if not rows:
        raise KeyError(f"session {sid} has no messages")
    meta = next((r for r in d.recent(200) if r["id"] == sid), None)
    settings = {}
    if meta is not None:
        try:
            settings = json.loads(meta["settings"] or "{}")
        except (json.JSONDecodeError, TypeError):
            settings = {}
    return _to_messages(rows), settings, (meta["model"] if meta else "")


def full_record(session_id: int) -> list[Message]:
    """The whole conversation as it happened, for the screen to redraw."""
    return _to_messages(db().full_record(int(session_id)))


def search(needle: str, limit: int = 20) -> list[dict]:
    return [
        {
            "id": r["id"],
            "title": listing_title(r["title"], r["id"]),
            "updated": r["updated"],
            "model": r["model"],
        }
        for r in db().search(needle, limit)
    ]


def import_legacy_conversations() -> int:
    """Fold the old conversations/*.json into the database, once."""
    staged = paths.cache_dir() / "legacy-conversations"
    if not staged.is_dir():
        return 0
    n = 0
    d = db()
    for f in sorted(staged.glob("*.json")):
        try:
            payload = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        msgs = payload.get("messages", [])
        if not msgs:
            f.unlink(missing_ok=True)
            continue
        sid = d.new_session(
            payload.get("model", ""), payload.get("settings", {})
        )
        first = next(
            (
                m.get("content")
                for m in msgs
                if m.get("role") == "user"
                and isinstance(m.get("content"), str)
            ),
            "",
        )
        d.set_title(sid, re.sub(r"\s+", " ", first).strip()[:80] or f.stem)
        for i, m in enumerate(msgs):
            d.add_message(
                sid,
                i,
                m.get("role", "user"),
                m.get("content", ""),
                m.get("tool_calls"),
                m.get("tool_call_id"),
                m.get("name"),
            )
        f.unlink(missing_ok=True)
        n += 1
    if n:
        try:
            staged.rmdir()
        except OSError:
            pass
    return n
