"""The map is the daemon's alone to write."""

from __future__ import annotations

import dataclasses
import fcntl
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from yvsai.core.telegram.format import units
from yvsai.core.telegram.queue import read_private, write_private

NAME_MAX = 128
NEW_NAME = "new conversation"
FORMAT = 1


@dataclass
class Topic:
    """One topic: its thread id in the bot's private chat, and the conversation
    it carries."""

    thread: int
    uuid: str = ""
    row: int | None = None
    scope: str = ""
    folder: str = ""
    title: str = ""
    watch: bool = False
    touched: bool = False
    header_mid: int | None = None
    cron_task: str = ""
    made: float = 0.0
    last: float = 0.0
    moved_from: str = ""


_FIELDS = {f.name for f in dataclasses.fields(Topic)}


def _topic(entry: dict) -> Topic | None:
    """A Topic from one stored entry, or None where it has no thread."""
    if not isinstance(entry, dict):
        return None
    known = {k: v for k, v in entry.items() if k in _FIELDS}
    try:
        known["thread"] = int(known["thread"])
        return Topic(**known)
    except (KeyError, TypeError, ValueError):
        return None


class Map:
    """The topic map at `path`, loaded once and written whole at every change."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._topics: dict[int, Topic] = {}
        self._load()

    def _load(self) -> None:
        raw = read_private(self.path)
        if raw is None:
            return
        try:
            doc = json.loads(raw)
            entries = doc["topics"]
            if not isinstance(entries, list):
                raise ValueError("topics is not a list")
        except (ValueError, KeyError, TypeError):
            aside = self.path.with_name(
                f"{self.path.name}.bad-{int(time.time())}"
            )
            os.replace(self.path, aside)
            return
        for entry in entries:
            t = _topic(entry)
            if t is not None:
                self._topics[t.thread] = t

    def _save(self) -> None:
        doc = {
            "version": FORMAT,
            "topics": [dataclasses.asdict(t) for t in self._sorted()],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(f".{self.path.name}.lock")
        fd = os.open(
            lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            write_private(self.path, json.dumps(doc, indent=1).encode())
        finally:
            os.close(fd)

    def _sorted(self) -> list[Topic]:
        return sorted(self._topics.values(), key=lambda t: (t.made, t.thread))

    def _find(self, **match) -> Topic | None:
        with self._lock:
            for t in self._sorted():
                if all(getattr(t, k) == v for k, v in match.items()):
                    return dataclasses.replace(t)
        return None

    def by_thread(self, thread: int) -> Topic | None:
        with self._lock:
            t = self._topics.get(int(thread))
            return dataclasses.replace(t) if t else None

    def by_uuid(self, uuid: str) -> Topic | None:
        return self._find(uuid=uuid) if uuid else None

    def by_cron(self, task: str) -> Topic | None:
        return self._find(cron_task=task) if task else None

    def all(self) -> list[Topic]:
        with self._lock:
            return [dataclasses.replace(t) for t in self._sorted()]

    def add(self, topic: Topic) -> None:
        with self._lock:
            self._topics[topic.thread] = dataclasses.replace(topic)
            self._save()

    def update(self, thread: int, **fields) -> Topic | None:
        """Change `fields` of the topic at `thread`; the topic as it now is, or
        None where there is no such topic."""
        unknown = set(fields) - _FIELDS
        if unknown:
            raise TypeError(
                f"no such topic field: {', '.join(sorted(unknown))}"
            )
        with self._lock:
            t = self._topics.get(int(thread))
            if t is None:
                return None
            t = dataclasses.replace(t, **fields)
            self._topics[t.thread] = t
            self._save()
            return dataclasses.replace(t)

    def drop(self, thread: int) -> None:
        with self._lock:
            if self._topics.pop(int(thread), None) is not None:
                self._save()


_CONTROLS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]"
)


def name_for(title: str, folder: str) -> str:
    """A topic's name: the conversation's title on one line, else the folder it
    works in, else `NEW_NAME`; cut to Telegram's 128 units with an ellipsis."""
    name = " ".join(_CONTROLS.sub("", s) for s in (title or "").split())
    if not name:
        name = os.path.basename((folder or "").strip().rstrip("/"))
        name = " ".join(_CONTROLS.sub("", s) for s in name.split())
    if not name:
        return NEW_NAME
    if units(name) <= NAME_MAX:
        return name
    name = name[:NAME_MAX]
    while units(name) > NAME_MAX - 1:
        name = name[:-1]
    return name.rstrip() + "…"


def link(bot_username: str, thread: int) -> str:
    """The address that opens topic `thread` in the bot's chat."""
    return f"https://t.me/{bot_username.lstrip('@')}/{int(thread)}"
