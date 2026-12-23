"""A memory store shaped like a real one, for tests that need more than three
pages.
"""

from __future__ import annotations

import json
from pathlib import Path

SHAPE = Path(__file__).parent / "fixtures" / "store_shape.json"

# The pinned `who` page.
PROFILE = (
    "The user's name is Sam. Based in Norway, so use Europe/Oslo for "
    "today, scheduling and cron times.\n\n"
    "The machine runs a few projects at once: a small web shop, a set of "
    "scripts that build reports, and a home server. There are more to "
    "learn about over time, and access is opened up a step at a time, so "
    "read and inspect widely, and be careful and reversible with anything "
    "destructive until the scope on a project is explicit.\n\n"
    "The notes folder is the working folder for documents: meeting notes, "
    "drafts and the shopping list. Nothing in it is code.\n\n"
    "Messaging is on for reaching the user when away from the terminal "
    "and for delivering scheduled task output.\n\n"
    "Still missing: email, calendar, contacts and cloud storage. None is "
    "connected yet, so ask before wiring anything that carries a "
    "credential."
)


def rows() -> list[dict]:
    return json.loads(SHAPE.read_text())


def fill(mem, profile: bool = True) -> int:
    """Write the shaped store into `mem`."""
    n = 0
    for r in rows():
        body = f"{r['head']}\n\n(body scrubbed for the fixture)"
        mem.write(r["kind"], r["tier"], body, name=r["slug"], author="peer")
        n += 1
    if profile:
        mem.write("who", "durable", PROFILE, name="user-profile", pinned=True)
        n += 1
    return n
