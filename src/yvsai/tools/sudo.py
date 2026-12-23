"""Running something as root, from a program that has no terminal."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass

from yvsai import paths

ASKPASS_NAME = "askpass.sh"

# zenity is a GTK dialog and this is a GNOME session, so it looks like the rest
# of the desktop. --password gives a masked entry
_ASKPASS = """#!/bin/sh
# Written by yvsai. sudo runs this to ask for a password when there is no
# terminal to type into. It prints what you type and keeps nothing.
exec zenity --password --title="yvsai — sudo" \\
    --text="$1" 2>/dev/null
"""


def askpass_path() -> str:
    """Path to the helper, written on first use."""
    d = paths.cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / ASKPASS_NAME
    if not p.exists() or p.read_text() != _ASKPASS:
        p.write_text(_ASKPASS)
    p.chmod(stat.S_IRWXU)  # 0700: sudo executes this
    return str(p)


def is_sudo(argv: list[str]) -> bool:
    return bool(argv) and os.path.basename(argv[0]) == "sudo"


def rewrite(argv: list[str]) -> tuple[list[str], dict[str, str]]:
    """(argv, extra env) so a sudo command prompts graphically, once."""
    if not is_sudo(argv) or len(argv) < 2:
        return argv, {}
    rest = argv[1:]
    flags = []
    if "-k" not in rest:
        flags.append("-k")
    if "-A" not in rest and "--askpass" not in rest:
        flags.append("-A")
    return ["sudo", *flags, *rest], {"SUDO_ASKPASS": askpass_path()}


def rewrite_line(cmdline: str) -> tuple[str, dict[str, str]]:
    """The same rewrite, on a command *line* rather than an argv."""
    m = re.match(r"\s*sudo(?=\s|$)", cmdline)
    if m is None:
        return cmdline, {}
    rest = cmdline[m.end() :]
    flags = []
    if not re.search(r"(?<!\S)-k(?!\S)", rest):
        flags.append("-k")
    if not re.search(r"(?<!\S)(-A|--askpass)(?!\S)", rest):
        flags.append("-A")
    head = "sudo" + ("".join(f" {f}" for f in flags))
    return head + rest, {"SUDO_ASKPASS": askpass_path()}


@dataclass
class Request:
    """A privileged command the model wants run, and why."""

    command: str
    why: str

    def as_shell(self) -> str:
        """What you would type."""
        cmd = self.command.strip()
        if not is_sudo(cmd.split()):
            cmd = f"sudo {cmd}"
        return f"!{cmd}"


# Queued, never run. Cleared when one is taken, and it does not survive a
# restart.
pending: list[Request] = []


def request(command: str, why: str) -> Request:
    """Queue a privileged command for the user."""
    command = (command or "").strip()
    why = (why or "").strip()
    if not command:
        raise ValueError("a command is required")
    if not why:
        raise ValueError(
            "say why it needs root — that is what is being judged"
        )
    for existing in pending:
        if existing.command == command:
            return existing
    r = Request(command, why)
    pending.append(r)
    return r


def take(n: int) -> Request:
    """Remove and return the nth queued request, counting from 1."""
    if n < 1 or n > len(pending):
        raise IndexError(f"no pending sudo command {n}")
    return pending.pop(n - 1)
