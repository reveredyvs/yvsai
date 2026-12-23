"""The advisor: a reviewer the model can consult on its own work."""

from __future__ import annotations

from yvsai.core import provenance

FOCUS_LEAD = (
    "What the agent wants you to look at, in its own words. It is the "
    "agent speaking, not the user."
)

# How each mode judges.
_CRITIC_JUDGE = (
    "Assume it is flawed and find the flaws: the wrong assumptions, the "
    "unhandled cases, the claims made without proof, the simpler thing it "
    "missed. Do not be reassuring — a critique that finds nothing is one "
    "that did not look. Say plainly what is wrong and what to fix, most "
    "important first."
)
_ADVISE_JUDGE = (
    "Read it, then advise: what to do next, the approach you would take, "
    "the risks it has not accounted for, and what to check before it "
    "commits. Be concrete and specific — name the step, the file, the "
    "command."
)


# Read in place, everything above the ask is the agent's own request. Said
# first, or a reviewer on the same model carries on the task.
_ABOVE = (
    "Everything above is the agent's own request as it was sent: its "
    "standing instructions, the user's requests, its replies and the "
    "tools it ran. Those instructions were written for the agent, not for "
    "you. You are not the agent and you are not the user: do not carry on "
    "its task"
)
_NO_TOOL = ", and call no tool — answer as plain text."
_THINK_ONLY = (
    ". Your one tool is sequential-thinking: use it to work the problem "
    "through, and reason in your own words between calls. Call no other. "
    "When you are ready, answer as plain text — that plain answer is what "
    "the agent receives."
)


def advisor_turn(mode: str, focus: str = "", has_think: bool = False) -> str:
    """The ask of a consult sent as the turn's own request, role included."""
    what = provenance.defang((focus or "").strip())
    on = " on what it says below" if what else ""
    tools = _THINK_ONLY if has_think else _NO_TOOL
    if mode == "critic":
        text = (
            "[System: This is a side consultation — your answer is shown to "
            "the agent as a critique and is not itself a turn in the "
            "conversation. You are a strict, independent critic of the AI "
            "agent whose conversation is above, asked to critique its plan "
            f"or its result{on} before it commits to it. {_ABOVE} or "
            f"defend its choices{tools}\n\n{_CRITIC_JUDGE} Give your "
            "critique now.]"
        )
    else:
        text = (
            "[System: This is a side consultation — your answer is shown to "
            "the agent as advice and is not itself a turn in the "
            "conversation. You are a senior advisor to the AI agent whose "
            f"conversation is above, asked for your advice{on}. "
            f"{_ABOVE}{tools}\n\n{_ADVISE_JUDGE} Answer directly; do not "
            "restate the task back. Give your guidance now.]"
        )
    note = provenance.system_note(text, kind="advisor_ask")
    if not what:
        return note
    return (
        note
        + "\n"
        + provenance.agent_message(
            what, source="agent", kind="focus", lead=FOCUS_LEAD
        )
    )


def advisor_cut(messages: list, keep_tokens: int) -> tuple[list, int]:
    """`messages` fitted to `keep_tokens`, and how many were left out."""
    from yvsai.core.compaction import msg_tokens

    if len(messages) < 3:
        return list(messages), 0
    head = [messages[0]] if messages[0].role == "system" else []
    ask = messages[-1]
    middle = messages[len(head) : -1]
    units: list[list] = []
    for m in middle:
        if m.role == "tool" and units:
            units[-1].append(m)
        else:
            units.append([m])
    room = keep_tokens - sum(msg_tokens(m) for m in head) - msg_tokens(ask)
    room -= 60  # the note
    kept: list[list] = []
    for unit in reversed(units):
        cost = sum(msg_tokens(m) for m in unit)
        if kept and cost > room:
            break
        kept.insert(0, unit)
        room -= cost
    dropped = sum(len(u) for u in units[: len(units) - len(kept)])
    if not dropped:
        return list(messages), 0
    from yvsai.core.client import Message

    note = Message(
        "user",
        provenance.system_note(
            f"[System: {dropped} earlier messages of this conversation "
            "were left out to fit the advisor's window; what follows is "
            "the most recent part of it.]",
            kind="advisor_cut",
        ),
    )
    return head + [note] + [m for u in kept for m in u] + [ask], dropped
