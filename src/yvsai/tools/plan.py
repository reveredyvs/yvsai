"""Spec, then plan, then approval."""

from __future__ import annotations

import re

import hashlib

from yvsai import paths
from yvsai.tools.registry import Tool
from yvsai.core import provenance

# Big enough for a real document across several slices, small enough that a
# model looping on a writer cannot fill a disk.
MAX_DOC = 60_000


def _dir():
    """Where both documents live."""
    try:
        return paths.session_dir()
    except (ValueError, OSError):
        base = paths.cache_dir() / "plan"
        base.mkdir(parents=True, exist_ok=True)
        return base


def spec_path():
    """Never taken from an argument."""
    return _dir() / "spec.md"


def plan_path():
    """The plan."""
    return _dir() / "plan.md"


def _marker():
    return _dir() / "spec.approved"


def read_spec() -> str:
    return _read(spec_path())


def read_plan() -> str:
    return _read(plan_path())


def _read(p) -> str:
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def spec_approved() -> bool:
    mark = _read(_marker()).strip()
    if not mark:
        return False
    _, _, want = mark.partition(" ")
    if not want:
        return True
    return want == _digest(read_spec())


def stage() -> str:
    return "plan" if spec_approved() else "spec"


def reset() -> None:
    """Back to stage one, keeping both documents."""
    try:
        _marker().unlink()
    except OSError:
        pass


def _write(p, body: str, append: bool, what: str) -> str:
    text = str(body or "")
    if not text.strip():
        return "error: nothing to write"
    p.parent.mkdir(parents=True, exist_ok=True)
    cur = _read(p) if append else ""
    if len(cur) + len(text) > MAX_DOC:
        return (
            f"error: the {what} is at {len(cur):,} characters, which is the "
            f"cap. This long is a task that should have been split — call "
            f"ask_for_approval with what you have."
        )
    with open(p, "a" if append else "w") as f:
        if append and cur and not cur.endswith("\n"):
            f.write("\n")
        f.write(text if text.endswith("\n") else text + "\n")
    return f"{what} written, {len(_read(p)):,} characters."


def _doc_header(args: dict) -> str:
    """The document's own title as a sentence."""
    from yvsai.ui import fog

    for ln in str(args.get("text") or "").splitlines():
        if ln.strip():
            return fog.Prose(ln.strip().lstrip("#").strip() or ln.strip())
    return "an empty slice"


_WRITTEN = re.compile(r"\b(spec|plan) written, ([\d,]+) characters")


def _doc_view(args: dict, result: str) -> dict | None:
    """`written · 1,204 chars`, or `appended` for a slice: what the call did,
    in the field."""
    text = str(result or "")
    m = _WRITTEN.search(text)
    if not m:
        return None
    verb = "appended" if args.get("append") else "written"
    return {
        "kind": "text",
        "summary": f"{verb} · {m.group(2)} chars",
        "short": verb,
        "items": [],
    }


def approve() -> None:
    """The user's act, never the model's."""
    _marker().parent.mkdir(parents=True, exist_ok=True)
    _marker().write_text(f"approved {_digest(read_spec())}\n")


_DOC_PARAMS = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "the document, or the next slice of it "
            "(markdown — headings, lists and fenced code all render)",
        },
        "append": {
            "type": "boolean",
            "description": "add to what is there instead of replacing it. "
            "Use this for the second and later slices of a long document",
        },
    },
    "required": ["text"],
}


class SpecWrite(Tool):
    display = "Spec"
    name = "spec_write"
    dangerous = False
    description = (
        "Write the spec: WHAT is wanted and why, before any decision about "
        "how. This is the first of the two documents and the only one you "
        "can write until the user has approved it.\n"
        "Cover what is wanted, what it is for, what is in scope and what is "
        "not, what you are assuming, what surprised you while reading, and "
        "what could go wrong. No file lists and no step numbers — those are "
        "the plan's job, and the shape is not agreed yet.\n"
        "Markdown. Write it in slices with append=true if it is long, then "
        "call ask_for_approval."
    )
    parameters = _DOC_PARAMS

    def row(self, args: dict) -> str | None:
        return _doc_header(args)

    def view(self, args: dict, result: str) -> dict | None:
        return _doc_view(args, result)

    def run(self, text: str = "", append: bool = False, **kw) -> str:
        out = _write(spec_path(), text, append, "spec")
        if out.startswith("error"):
            return out
        return f"{out} /spec shows it. Call ask_for_approval when it is done."


class PlanWrite(Tool):
    display = "Plan"
    name = "plan_write"
    dangerous = False
    description = (
        "Write the plan: HOW the approved spec gets built. Locked until the "
        "user has approved the spec — call spec_write and ask_for_approval "
        "first.\n"
        "Cover which files change, in what order, and how each step is "
        "checked. Name the files exactly; a plan the user cannot disagree "
        "with in specifics is not a plan.\n"
        "Markdown, slices with append=true, then ask_for_approval again."
    )
    parameters = _DOC_PARAMS

    LOCKED = (
        "BLOCKED: the spec is not approved yet, so there is nothing to plan "
        "against. Write the spec with spec_write — what is wanted and why, "
        "not which files change — then ask_for_approval. A plan for the "
        "wrong thing is worse than no plan, because it reads as progress."
    )

    def row(self, args: dict) -> str | None:
        return _doc_header(args)

    def view(self, args: dict, result: str) -> dict | None:
        return _doc_view(args, result)

    def run(self, text: str = "", append: bool = False, **kw) -> str:
        if not spec_approved():
            return PlanWrite.LOCKED
        out = _write(plan_path(), text, append, "plan")
        if out.startswith("error"):
            return out
        return f"{out} /plan shows it. Call ask_for_approval when it is done."


class AskForApproval(Tool):
    display = "Review"
    name = "ask_for_approval"
    dangerous = False
    description = (
        "Show the user what you have written and ask them to approve it. "
        "Nothing changes when you call it: they read the document and "
        "decide.\n"
        "It knows which document you are on — the spec until they approve "
        "it, the plan after. Approving the spec unlocks plan_write; "
        "approving the plan does NOT start the work, because leaving plan "
        "mode is theirs and never yours.\n"
        "Call it once, then stop and wait. Do not restate the document in "
        "your reply — they are reading it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "description": "one line: what this document says. Shown "
                "beside the prompt, so make it the thing they would want to "
                "check first",
            },
        },
        "required": ["summary"],
    }

    show_hook = None

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        line = " ".join(str(args.get("summary") or "").split())
        return fog.Prose(line or "the document")

    def view(self, args: dict, result: str) -> dict | None:
        """The summary was the whole stop note, so the result column drew
        `<system_not…m_note_0b83>`: the tag of a message written for the model,
        cut in its middle."""
        text = str(result or "")
        if text.startswith("error"):
            return None
        kind = "plan" if "the plan is on screen" in text else "spec"
        return {
            "kind": "text",
            "summary": f"{kind} on screen",
            "short": f"{kind} on screen",
            "items": [],
        }

    def run(self, summary: str = "", **kw) -> str:
        kind = stage()
        body = read_plan() if kind == "plan" else read_spec()
        if not body.strip():
            other = "plan_write" if kind == "plan" else "spec_write"
            return (
                f"error: there is no {kind} yet. Call {other} first — this "
                f"shows the user the {kind}, and it is empty."
            )
        line = str(summary or "").strip() or f"the {kind} is ready"
        if self.show_hook:
            try:
                self.show_hook(kind, body, line)
            except Exception:  # noqa: BLE001
                pass
        return STOP_AND_WAIT[kind]


# The turn ENDS here, and that is the whole fix.
STOP_AND_WAIT = {
    "spec": (
        provenance.system_note(
            "[System: the spec is on screen and the user is reading it. STOP "
            "HERE. Do not ask anything, do not summarise it, do not start "
            "the plan — "
            "end your turn now and say nothing further. They will approve it "
            "or tell you what to change, and you will hear about it on their "
            "next message.]",
            kind="stop_and_wait",
        )
    ),
    "plan": (
        provenance.system_note(
            "[System: the plan is on screen and the user is reading it. STOP "
            "HERE. Do not ask anything and do not summarise it — end your "
            "turn now. "
            "Nothing has run and the mode has not changed: leaving plan mode "
            "is theirs, and the work starts then.]",
            kind="stop_and_wait",
        )
    ),
}


PLAN_TOOLS = [SpecWrite(), PlanWrite(), AskForApproval()]
