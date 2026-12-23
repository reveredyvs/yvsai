"""One conversation, two processes typing into it."""

from __future__ import annotations

from pathlib import Path

from yvsai import paths


def pointer_file() -> Path:
    """Resolved per call, never frozen at import."""
    return paths.session_marker()


def set_current(session_id: int | None) -> None:
    """Record which conversation is open, or that none is."""
    try:
        from yvsai.core import agents

        if agents.is_child():
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        path = pointer_file()
        if session_id is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{int(session_id)}\n")
    except (OSError, TypeError, ValueError):
        pass


def current() -> int | None:
    """The open conversation, or None."""
    try:
        return int(pointer_file().read_text().strip())
    except (OSError, ValueError):
        return None


class Withheld(list):
    """The empty list `_messages` hands back for a conversation it would not
    load."""


def _withhold(repl, session_id: int, marked, joining: bool = False) -> bool:
    """Whether a conversation must not be loaded into `repl`, saying why when
    it must not: marked, `repl` hosted, and nobody agreed."""
    if repl is None or getattr(repl, "remote", None) is None:
        return False
    from yvsai.core.screen import consent

    if not joining and consent.shared:
        return False
    if callable(marked):
        marked = marked()
    if not marked:
        return False
    from yvsai.ui import render

    render.warn(
        f"not loaded — conversation #{session_id} holds text that may have "
        "come from an unfenced screen, and this process sends to a hosted "
        "model nobody agreed to send it to",
        getattr(repl, "t", None),
    )
    return True


def _row_marked(session_id: int) -> bool:
    """The row's mark; a row that cannot be read is taken as marked."""
    from yvsai.store.db import db

    try:
        return db().screened(int(session_id))
    except Exception:  # noqa: BLE001
        return True


def _messages(session_id: int, repl=None, joining: bool = False) -> list:
    """The conversation's rows, as messages."""
    from yvsai.core.client import Message
    from yvsai.store.db import db

    if _withhold(
        repl, session_id, lambda: _row_marked(session_id), joining=joining
    ):
        return Withheld()

    out = []
    for row in db().load_messages(session_id):
        out.append(
            Message(
                row.get("role") or "user",
                row.get("content"),
                tool_calls=row.get("tool_calls"),
                tool_call_id=row.get("tool_call_id"),
                name=row.get("name"),
                reasoning=row.get("reasoning"),
            )
        )
    return out


def sync(repl) -> int:
    """Reload history if the other process moved it."""
    sid = getattr(repl, "_session_id", None)
    if sid is None:
        return 0
    try:
        from yvsai.store.db import db

        seq = db().next_seq(int(sid))
    except Exception:  # noqa: BLE001
        return 0
    mark = getattr(repl, "_synced_seq", None)
    if mark is None:
        repl._synced_seq = seq
        return 0
    if seq == mark:
        return 0
    try:
        rows = _messages(int(sid))
    except Exception:  # noqa: BLE001
        return 0
    before = len(getattr(repl, "history", []) or [])
    # The other process may have looked at an unprotected screen in this
    # same conversation and marked its row.
    try:
        marked = db().screened(int(sid))
        if marked:
            repl._screened_on_row = True
    except Exception:  # noqa: BLE001
        marked = True
    repl._screened = getattr(repl, "_screened", False) or marked
    # Withheld: marked, and this process is hosted with no agreement. The
    # rows just read are dropped, never put in the history.
    if _withhold(repl, int(sid), marked):
        return 0
    repl.history = rows
    repl._synced_seq = seq
    # Our own appends move the watermark too, so this is a difference and
    # not a count of rows: a turn we wrote ourselves reports zero.
    return max(0, len(rows) - before)


def attach(repl) -> bool:
    """Open whatever conversation is current."""
    sid = current()
    if sid is None:
        return False
    joining = sid != getattr(repl, "_session_id", None)
    try:
        rows = _messages(int(sid), repl, joining=joining)
    except Exception:  # noqa: BLE001
        return False
    if isinstance(rows, Withheld):
        return False
    if joining:
        # A different conversation is live in this process now, so an
        # agreement given about the last one ends here, as at /resume.
        from yvsai.core.screen import consent

        consent.reset()
        from yvsai.tools.feedback_tool import forget_prepared

        forget_prepared()
        from yvsai.tools import skin_tool

        skin_tool.forget_prepared()
    repl._session_id = sid
    repl.history = rows
    from yvsai.store.db import db

    try:
        on_row = db().screened(int(sid))
        repl._screened = on_row or (
            not joining and getattr(repl, "_screened", False)
        )
    except Exception:  # noqa: BLE001
        on_row = False
        repl._screened = True
    repl._screened_on_row = on_row
    try:
        repl._synced_seq = db().next_seq(int(sid))
    except Exception:  # noqa: BLE001
        repl._synced_seq = None
    return True
