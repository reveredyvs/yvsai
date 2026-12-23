"""The plan, as a tool."""

from __future__ import annotations

from yvsai.core.todo import _MARK, MAX_ITEMS, Todo, plan_moved
from yvsai.tools.registry import Tool


def _left(items: list[dict]) -> str:
    """`3 of 4 left`, or `all 4 done`."""
    left = [i for i in items if i.get("state") != "done"]
    if not left:
        return f"all {len(items)} done"
    return f"{len(left)} of {len(items)} left"


def _listed(items: list[dict]) -> list[str]:
    """The list as the strip above the composer draws it, steps under their
    item."""
    out = []
    for i in items:
        out.append(f"{_MARK.get(i.get('state'), '▫')} {i.get('text', '')}")
        for k in i.get("steps") or []:
            out.append(
                f"  {_MARK.get(k.get('state'), '▫')} {k.get('text', '')}"
            )
    return out


class TodoTool(Tool):
    display = "Todo"
    name = "todo"
    description = (
        "Keep a short plan for the task you are on. Send the WHOLE list "
        "every time — it replaces the previous one, so this is how you add, "
        "reorder, reword and complete items alike.\n\n"
        "Write it at the start of any task that changes something and "
        "takes three or more tool calls, before the first change, or once "
        "reading runs past eight calls, and keep it current: one item doing, "
        "each marked done once you have seen its result, the list rewritten "
        "when the plan changes. Reading that ends sooner needs none.\n\n"
        "The list is returned to you each time you write it, and it is shown "
        "to the user, so it is also how they see what you intend to do "
        "before you do it. Call it with no arguments to read the list back "
        "without changing anything."
    )
    parameters = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "what the step is",
                        },
                        "state": {
                            "type": "string",
                            "description": (
                                "pending, doing, or done. Exactly one item "
                                "should be 'doing' at a time. On an item "
                                "with steps it is ignored: a parent's "
                                "state follows its steps and cannot be "
                                "set past them."
                            ),
                        },
                        "steps": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "text": {"type": "string"},
                                    "state": {"type": "string"},
                                },
                            },
                            "description": (
                                "Sub-steps of this item, one level deep. "
                                "Use them when a task has parts worth "
                                "tracking separately; leave them out when "
                                "it does not. Deeper nesting is flattened."
                            ),
                        },
                    },
                },
                "description": (
                    f"The complete list, in order, at most {MAX_ITEMS} "
                    f"items, each optionally with `steps`. Send an empty "
                    f"array to clear it."
                ),
            },
        },
        # Deliberately not required.
        "required": [],
    }

    def __init__(self, todo: Todo) -> None:
        self._todo = todo
        self._before: list[dict] = []

    def row(self, args: dict) -> str | None:
        """The step being worked on, from the list the call sends."""
        from yvsai.ui import fog

        items = args.get("items")
        if not isinstance(items, list):
            return "the list"
        if not items:
            return "clear the list"
        rows = [
            (str(i.get("text") or ""), str(i.get("state") or ""))
            if isinstance(i, dict)
            else (str(i), "")
            for i in items
        ]
        rows = [(" ".join(t.split()), st) for t, st in rows if t.strip()]
        if not rows:
            return "the list"
        doing = next((t for t, st in rows if st == "doing"), None)
        left = next((t for t, st in rows if st != "done"), None)
        return fog.Prose(doing or left or rows[-1][0])

    def view(self, args: dict, result: str) -> dict | None:
        """How much is left, and the list behind the fold."""
        text = str(result)
        if text.startswith("error:"):
            return None
        after = self._todo.items
        if args.get("items") is None:
            what = _left(after) if after else "empty"
        elif not after:
            what = "cleared" if self._before else ""
        elif not plan_moved(self._before, after):
            what = ""
        else:
            what = _left(after)
        return {
            "kind": "text",
            "summary": what,
            "short": what,
            "items": _listed(after),
        }

    def run(self, items=None, **kw) -> str:
        self._before = [dict(i) for i in self._todo.items]
        if items is None:
            # Reading rather than writing.
            return self._todo.render()
        if not isinstance(items, list):
            return (
                "error: items must be an array of {text, state} objects — "
                "the whole list, not one item"
            )
        self._todo.write(items)
        refused = self._hooked()
        return self._todo.render() + refused

    def _hooked(self) -> str:
        from yvsai.core import plugin_hooks

        created, completed = plugin_hooks.tasks(self._before, self._todo.items)
        if not created and not completed:
            return ""
        items = [dict(i) for i in self._todo.items]
        drop, reopen, said = set(), {}, []
        for event, rows in (
            ("TaskCreated", created),
            ("TaskCompleted", completed),
        ):
            for n, item in rows:
                if n in drop:
                    continue
                out = plugin_hooks.task_event(event, n, item)
                if not (out.refuse or out.stop):
                    continue
                why = plugin_hooks._line(out.refuse or out.stop, 300)
                if event == "TaskCreated":
                    drop.add(n)
                    said.append(f'"{item.get("text", "")}" was not added')
                else:
                    reopen[n] = item
                    said.append(f'"{item.get("text", "")}" stays open')
                said[-1] += f" (plugin {out.by}: {why})"
        if not drop and not reopen:
            return ""
        for n, item in reopen.items():
            before = next(
                (
                    b
                    for b in self._before
                    if " ".join(str(b.get("text", "")).split())
                    == " ".join(str(item.get("text", "")).split())
                ),
                None,
            )
            items[n] = {
                **items[n],
                "state": (before or {}).get("state", "doing")
                if (before or {}).get("state") != "done"
                else "doing",
            }
        kept = [i for n, i in enumerate(items) if n not in drop]
        self._todo.write(kept)
        return (
            "\n\nA hook of a plugin the user installed changed this: "
            + "; ".join(said)
            + "."
        )
