"""Error recovery: turn a failed tool call into a usable next step."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

# shellkb imports nothing from here, so this is a leaf edge and belongs at
# module scope.
from yvsai.core import shellkb
from yvsai.core import provenance


@dataclass(frozen=True)
class Hint:
    """A rule: when `matches` fires on a failure, `advise` produces the fix."""

    name: str
    matches: Callable[[str, str], bool]  # (command, error) -> bool
    advise: Callable[[str, str], str]  # (command, error) -> hint text


HINTS: list[Hint] = [
    Hint(
        "not-found",
        lambda c, e: "no such program" in e or "not found" in e.lower(),
        lambda cmd, _e: _not_found_hint(cmd),
    ),
    Hint(
        "permission",
        lambda c, e: "permission denied" in e.lower(),
        lambda cmd, _e: (
            "permission denied — this runs as your user, not root. "
            "Ask the user to run it themselves rather than adding sudo."
        ),
    ),
    Hint(
        "is-a-directory",
        lambda c, e: "is a directory" in e.lower(),
        lambda cmd, _e: (
            "that path is a directory — list it instead, e.g. ls -la <path>"
        ),
    ),
    Hint(
        "no-such-file",
        lambda c, e: "no such file or directory" in e.lower(),
        lambda cmd, _e: (
            "that path does not exist — check it with ls on the parent "
            "directory before retrying"
        ),
    ),
    Hint(
        "timeout",
        lambda c, e: "timed out" in e.lower(),
        lambda cmd, _e: (
            "it exceeded the timeout — if this is long-running, say so "
            "rather than retrying the same command"
        ),
    ),
    Hint(
        "invalid-option",
        lambda c, e: bool(
            re.search(r"(invalid|unrecognized) option", e, re.I)
        ),
        lambda cmd, e: _invalid_option_hint(cmd, e),
    ),
]


def _not_found_hint(cmd: str) -> str:
    argv0 = cmd.strip().split()[0] if cmd.strip() else ""
    argv0 = Path(argv0).name
    # shellkb's, not a second copy here.
    near = shellkb.suggest(argv0)
    if near:
        return f"no such program: {argv0} — did you mean: {', '.join(near)}?"
    return (
        f"no such program: {argv0}. It is not installed or not on PATH; "
        f"do not retry, tell the user what is missing."
    )


def _invalid_option_hint(cmd: str, err: str) -> str:
    # GNU writes: "df: invalid option -- '2'"; long opts: "unrecognized
    # option '--foo'"
    m = re.search(
        r"(?:invalid|unrecognized) option\s*--\s*'?([^'\s]+)'?", err, re.I
    ) or re.search(
        r"(?:invalid|unrecognized) option\s*'?(--?[\w-]+)'?", err, re.I
    )
    flag = m.group(1) if m else "that flag"
    if flag and not flag.startswith("-"):
        flag = f"-{flag}"
    argv0 = cmd.strip().split()[0] if cmd.strip() else "the program"
    return (
        f"{argv0} does not accept {flag} — check `{argv0} --help` before "
        f"guessing another flag"
    )


def hint_for(command: str, error: str) -> str | None:
    """First matching hint, or None."""
    for h in HINTS:
        try:
            if h.matches(command, error):
                return h.advise(command, error)
        except Exception:  # noqa: BLE001
            continue
    return None


# What a Landlock denial looks like from the shell.
_DENIED = ("permission denied", "operation not permitted")


def sandbox_hint(error: str, cwd: str | None = None) -> str:
    """The note for a write the fence refused, or "" for anything else."""
    from yvsai.core import sandbox

    if sandbox.mode not in ("workspace", "readonly"):
        return ""
    if not any(x in str(error or "").lower() for x in _DENIED):
        return ""
    if sandbox.mode == "readonly":
        return provenance.system_note(
            "[System: the sandbox refused a write. Writable: only the "
            "session scratch ($TMPDIR) — sandbox is readonly. The command "
            "is not wrong — write under $TMPDIR, or /set sandbox off to let "
            "it write elsewhere.]",
            kind="sandbox_hint",
        )
    # workspace: the kernel says EACCES for a read outside as for a write
    where = sandbox.roots_for(cwd, sandbox.extra_roots)[0]
    return provenance.system_note(
        f"[System: the sandbox refused a read or write outside the "
        f"workspace: {where}, its scratch and the programs. The command "
        f"is not wrong — work there, /set sandbox_read <path> or "
        f"sandbox_write <path>, or /set sandbox off.]",
        kind="sandbox_hint",
    )


def enrich(
    command: str,
    error: str,
    exit_code: int = 0,
    cwd: str | None = None,
    resemble=None,
) -> str:
    """Attach the fix to an error, so the model reads the remedy not the
    symptom alone."""
    # First, and above shellkb, because a sandbox denial LOOKS like every
    # other permission error and is the one nothing else can name.
    if h := sandbox_hint(error, cwd):
        return f"{error}\n\n{h}"
    try:
        if h := shellkb.diagnose(command, error, exit_code):
            return f"{error}\n\nhint: {h}"
    except Exception:  # noqa: BLE001
        pass  # a missing data file must not break a tool
    h = hint_for(command, error)
    if h:
        return f"{error}\n\nhint: {h}"
    if resemble is not None:
        try:
            r = resemble(error)
        except Exception:  # noqa: BLE001
            r = None
        if r:
            return f"{error}\n\n{r}"
    return error
