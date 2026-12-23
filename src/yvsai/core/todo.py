"""The list a model keeps for itself, and the reminder that it exists."""

from __future__ import annotations

import json

from typing import Any
from yvsai.core import provenance

# A plan longer than this is not a plan. It is also a lot of tokens echoed back
# on every write, and the echo is what makes the tool useful.
MAX_ITEMS = 20

# Rounds of silence before the list is mentioned again. The same restraint the
# progress nudge needed.
STALE_AFTER = 5

_STATES = ("pending", "doing", "done")
_MARK = {"pending": "▫", "doing": "▸", "done": "▪"}


def roll_up(steps: list[dict]) -> str:
    """A parent's state, derived from its children and never asserted."""
    if not steps:
        return "pending"
    if all(k.get("state") == "done" for k in steps):
        return "done"
    if any(k.get("state") == "doing" for k in steps):
        return "doing"
    return "pending"


class Todo:
    """One list, for one conversation."""

    def __init__(self, home=None) -> None:
        self.items: list[dict[str, str]] = []
        self.written = 0
        self.dropped = 0
        self.rounds_since = 0  # tool rounds since the last write
        # Answers (session uuid, session row id) for the conversation
        # this list belongs to.
        self._home = home

    def write(self, items: Any) -> None:
        out: list[dict[str, str]] = []
        for raw in list(items or [])[: MAX_ITEMS * 2]:
            # A model will pass ["do a thing"] sooner or later, and
            # refusing it teaches nothing that accepting it does
            # not.
            if isinstance(raw, str):
                text, state = raw, "pending"
            elif isinstance(raw, dict):
                text = str(raw.get("text", raw.get("task", ""))).strip()
                state = str(raw.get("state", raw.get("status", "pending")))
            else:
                continue
            if not text:
                continue
            # One level of children, and one only. Two is where a
            # list stops being a list and becomes an outline nobody
            # maintains.
            kids = []
            if isinstance(raw, dict):
                for k in list(raw.get("steps") or raw.get("children") or [])[
                    :MAX_ITEMS
                ]:
                    if isinstance(k, str):
                        kt, ks = k, "pending"
                    elif isinstance(k, dict):
                        kt = str(k.get("text", k.get("task", ""))).strip()
                        ks = str(k.get("state", k.get("status", "pending")))
                    else:
                        continue
                    if kt:
                        kids.append(
                            {
                                "text": kt[:200],
                                "state": ks if ks in _STATES else "pending",
                            }
                        )
            item = {
                "text": text[:200],
                "state": state if state in _STATES else "pending",
            }
            if kids:
                item["steps"] = kids
                # Rolled up, never taken on trust. A parent
                # marked done over an open child is the claim
                # this list exists to make checkable.
                item["state"] = roll_up(kids)
            out.append(item)
            if len(out) >= MAX_ITEMS:
                break
        self.dropped = max(0, len(list(items or [])) - len(out))
        self.items = out
        self.written += 1
        self.rounds_since = 0
        self.save()

    def touch(self) -> int:
        """One more round has passed without the list being written."""
        self.rounds_since += 1
        return self.rounds_since

    def clear(self) -> None:
        self.items = []
        self.rounds_since = 0
        self.save()

    # -- disk ------------------------------------------------------------

    def _file(self):
        """The conversation's list, or None when there is nothing to key it on."""
        try:
            from yvsai import paths

            if self._home is None:
                return paths.session_dir() / "todo.json"
            uuid, sid = self._home()
            if not sid:
                return None
            return paths.session_dir(uuid or None) / f"todo-{sid}.json"
        except Exception:  # noqa: BLE001
            return None

    def _legacy_file(self):
        """The one-file layout, read when the row's own file is absent so a
        conversation saved before the row key is not lost on resume."""
        f = self._file()
        if f is None or self._home is None:
            return None
        return f.parent / "todo.json"

    def save(self) -> None:
        """Written on every change, which is a few times a turn at most."""
        f = self._file()
        if f is None:
            return
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"items": self.items}, indent=2))
        except OSError:
            pass

    def load(self) -> int:
        """Restore this session's list."""
        f = self._file()
        if f is not None and not f.exists():
            f = self._legacy_file()
        if f is None or not f.exists():
            return 0
        try:
            raw = json.loads(f.read_text())
        except (OSError, ValueError):
            return 0
        items = raw.get("items") if isinstance(raw, dict) else raw
        self.write(items or [])
        self.written = 0
        return len(self.items)

    def open_count(self) -> int:
        """Open items, children included."""
        n = 0
        for i in self.items:
            kids = i.get("steps") or []
            if kids:
                n += sum(1 for k in kids if k["state"] != "done")
            elif i["state"] != "done":
                n += 1
        return n

    def open_items(self) -> list[str]:
        out = []
        for i in self.items:
            kids = i.get("steps") or []
            if kids:
                out += [
                    f"{i['text']} \u2014 {k['text']}"
                    for k in kids
                    if k["state"] != "done"
                ]
            elif i["state"] != "done":
                out.append(i["text"])
        return out

    def carry_note(self) -> str:
        """The plan, restated across a compaction."""
        left = self.open_items()
        if not left:
            return ""
        return provenance.system_note(
            f"[System: the conversation above was compacted; your todo came "
            f"through it intact — {len(left)} open, {_carry_lead(left)}. "
            f"Pick up where the list says you were, not where the summary "
            f"reads as though you were.]",
            kind="carry",
        )

    def render(self) -> str:
        """What the tool hands back."""
        if not self.items:
            return "the list is empty"
        # Steps are shown, indented, under the item that owns them.
        lines = []
        total = 0
        for i in self.items:
            lines.append(f"{_MARK[i['state']]} {i['text']}")
            kids = i.get("steps") or []
            for k in kids:
                lines.append(f"  {_MARK[k['state']]} {k['text']}")
            # A parent with steps is not itself a unit of work
            total += len(kids) if kids else 1
        left = self.open_count()
        lines.append(
            f"({left} left of {total})" if left else f"(all {total} done)"
        )
        if self.dropped:
            lines.append(
                f"[{self.dropped} more dropped: the list holds "
                f"{MAX_ITEMS} items. Fold the rest into the steps of an "
                f"item, or track them in a second pass.]"
            )
        return "\n".join(lines)


def _carry_lead(left: list[str]) -> str:
    """The open items, the first few, longest list first."""
    shown = "; ".join(left[:4])
    more = f" (+{len(left) - 4} more)" if len(left) > 4 else ""
    return shown + more


def todo_note(
    todo: Todo,
    rounds_since: int,
    stale_after: int = STALE_AFTER,
    mismatch=None,
) -> str:
    """A reminder to ride on a tool result, or nothing."""
    # 0 is off, not "every round". The cadence is a setting because the
    # right value is a fact about the model rather than about the program.
    if not stale_after or not todo:
        return ""
    # With a MEASURE the note ALSO fires when the recent work matches no
    # open item, from the second round.
    due = rounds_since >= stale_after and not rounds_since % stale_after
    if not due and not (mismatch and rounds_since >= 2):
        return ""
    left = todo.open_items()
    if not left:
        return ""
    # Lead with the item in progress. The note only shows the first few,
    # and in plain list order a `doing` item past the third vanished behind
    # "(+N more)".
    doing = next((x for x in left if x in _doing_texts(todo)), None)
    ordered = [doing] + [t for t in left if t != doing] if doing else left
    shown = "; ".join(ordered[:3])
    more = f" (+{len(ordered) - 3} more)" if len(ordered) > 3 else ""
    lead = "on" if doing else "still open"
    # Show the list, then give the model the two moves it actually has
    # rather than just naming what is left.
    return provenance.system_note(
        f"\n[System: your todo — {len(left)} open, {lead}: {shown}{more}. "
        f"Mark an item done when its result is one you have seen, not one "
        f"you expect; a parent follows its steps and cannot go past them. "
        f"Otherwise carry on with it, and update the list if it changed.]",
        kind="todo",
    )


def _doing_texts(todo) -> set[str]:
    """Every in-progress item, spelled the way open_items() spells it."""
    out = set()
    for i in todo.items:
        kids = i.get("steps") or []
        if kids:
            out |= {
                f"{i['text']} \u2014 {k['text']}"
                for k in kids
                if k.get("state") == "doing"
            }
        elif i.get("state") == "doing":
            out.add(i["text"])
    return out


def plan_moved(before: list[dict], after: list[dict]) -> str:
    """One line for the transcript, or "" when nothing moved."""
    if before == after:
        return ""
    left = [i for i in after if i.get("state") != "done"]
    if after and not left:
        return f"all {len(after)} done"
    doing = next((i for i in after if i.get("state") == "doing"), None)
    nxt = doing or (left[0] if left else None)
    if nxt is None:
        return ""
    return f"now: {nxt['text']} · {len(left)} left of {len(after)}"
