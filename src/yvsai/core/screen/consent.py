"""Whether the screen tools may be used at all, asked before each one runs."""

from __future__ import annotations

from yvsai.core.screen import private

_NEEDS_CARD = (
    "BLOCKED: the private screen is not fully fenced on this machine. Ask "
    "the user to type /screen private on — they are shown what that means "
    "and say yes or no."
)
_NEEDS_SHARE = (
    "BLOCKED: this screen is not fenced, so what is on it could be the "
    "user's own files, and it would go to a hosted model. Ask the user to "
    "type /screen private on."
)
# The two states whose card says what a program on the screen can reach: every
# state but `fenced`, now that the setting makes none of its own.
_CARDED = ("unsealed", "no_namespace")


# What the user agreed to THIS session, per process and never written anywhere:
# a restart asks again.
carded: str = ""
shared: bool = False
fence_told: int = 0


def reset() -> None:
    """Forget both agreements, and what the model was told, as a new process
    would."""
    global carded, shared, fence_told
    carded = ""
    shared = False
    fence_told = 0


def protected() -> bool:
    """Whether a look at the screen must mark the conversation: anything but
    fully fenced."""
    return not private.fully_fenced()


def may_send(marked: bool, hosted: bool) -> bool:
    """Whether a conversation may go to its model: always, unless it is marked,
    the model is hosted, and nobody agreed to share."""
    return not (marked and hosted and not shared)


def refusal(hosted: bool) -> str | None:
    """The sentence that refuses a screen tool here, or None to let it run."""
    s = judged()[0]
    if private.fenced_only() and s and s != "fenced":
        return "BLOCKED: " + private._not_fenced(s)
    if s in _CARDED and carded != s:
        return _NEEDS_CARD
    if protected() and hosted and not shared:
        return _NEEDS_SHARE
    return None


def judged() -> tuple[str, bool]:
    """(the state that is judged, whether it is a running screen's)."""
    s = private.current()
    if s.alive or s.ending:
        return s.state, True
    return private.state(), False


def _judged() -> str:
    """`judged()`'s state alone, for the callers that ask only that."""
    return judged()[0]
