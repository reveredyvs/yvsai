"""Render every harness injection with real arguments, and measure it."""

import json
import os
import pathlib
import sys
import tempfile


def _pl_root():
    """Src/, found from this file rather than from the shell's cwd."""
    return pathlib.Path(__file__).resolve().parents[1] / "src"


os.environ["YVSAI_HOME"] = tempfile.mkdtemp(prefix="inv-")
sys.path.insert(0, str(_pl_root()))

from yvsai.core import loop, todo as T, ask as askmod, overflow
from yvsai.core import provenance, client, params, child
from yvsai.core import compaction, roster
from yvsai.core import recovery as _rec
from yvsai.core import sandbox as sandboxmod
from yvsai.store import goals
from yvsai.tools import permissions, goal as goaltool
from yvsai.core.compaction import est_tokens
import yvsai.app as A  # noqa: F401
from yvsai.core import harness as H

ROWS = []


def add(cadence, site, name, text):
    text = text or ""
    ROWS.append(
        dict(
            cadence=cadence,
            site=site,
            name=name,
            text=text,
            chars=len(text),
            tok=est_tokens(text),
        )
    )


G = "make the transcript stop leaking"

# ---- P0: the cached prefix. Paid once per session (per cold prefill).
add("prefix", "core/params.py", "HARNESS", params.HARNESS)
add("prefix", "core/provenance.py", "SKILLS_HEADER", provenance.SKILLS_HEADER)
add("prefix", "core/provenance.py", "MCP_HEADER", provenance.MCP_HEADER)

# ---- P3: rides EVERY wrapped tool result.
add("every result", "core/provenance.py", "SENTENCE", provenance.SENTENCE)

# ---- P3: rate-limited nudges.
add(
    "every 8 rounds",
    "core/harness.py",
    "progress_note",
    H.progress_note(8, G, every=8),
)
add(
    "once a turn",
    "core/harness.py",
    "set_goal_note",
    H.set_goal_note(8, every=8),
)
add(
    "every 15 rounds",
    "core/harness.py",
    "learning_note",
    H.learning_note(15, every=15),
)
add(
    "every 12 rounds",
    "store/goals.py",
    "open_goal_note",
    goals.open_goal_note(G, "a passing test", "2 checks"),
)
td = T.Todo()
td.write(
    [
        {"text": "read the render path", "state": "doing"},
        {"text": "write the failing test", "state": "pending"},
        {"text": "fix it", "state": "pending"},
        {"text": "run the suite", "state": "pending"},
    ]
)
add("5 rounds stale", "core/todo.py", "todo_note", T.todo_note(td, 5))
import ast as _ast, pathlib as _pl


def _lit(path, opener):
    """The literal as it is in the file, via AST."""
    tree = _ast.parse(_pl.Path(path).read_text())
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Constant) and isinstance(node.value, str):
            t = node.value
        elif isinstance(node, _ast.JoinedStr):
            t = "".join(
                v.value for v in node.values if isinstance(v, _ast.Constant)
            )
        else:
            continue
        if t.lstrip().startswith(opener):
            return t.strip()
    raise SystemExit("no literal starting " + opener)


add(
    "on recall",
    "core/memory_inject.py",
    "memory block",
    _lit(
        _pl_root() / "yvsai/core/memory_inject.py",
        "memory from your own",
    ),
)

# ---- loop mode: per loop turn.
add("loop start", "core/loop.py", "start_note", loop.start_note("ship it"))
add(
    "smart loop start",
    "core/loop.py",
    "start_note",
    loop.start_note("ship it", checked=True),
)
add(
    "every loop turn",
    "core/loop.py",
    "advance_note",
    loop.advance_note(3, G, ["write the failing test"], "20m left"),
)
add(
    "every smart loop turn",
    "core/loop.py",
    "advance_note",
    loop.advance_note(
        3, G, ["write the failing test"], "20m left", checked=True
    ),
)
add(
    "every loop turn (tg)",
    "core/loop.py",
    "reachable_note",
    loop.reachable_note(),
)
add(
    "loop drift",
    "core/loop.py",
    "drift_note",
    loop.drift_note(G, "you are editing docs"),
)
add(
    "loop unanswered",
    "core/loop.py",
    "resume_note",
    loop.resume_note(G, "no tests", 30),
)
add("loop time up", "core/loop.py", "wrapup_note", loop.wrapup_note("1h 5m"))
add(
    "reply reads done",
    "store/goals.py",
    "finished_note",
    goals.finished_note(G, "a passing test", "2 checks"),
)

# ---- the two that name no moment: availability, not advice.
add(
    "on 3 failures",
    "core/harness.py",
    "advisor_note",
    H.advisor_note(3, False),
)
add(
    "on 3 files changed",
    "core/harness.py",
    "advisor_end_note",
    H.advisor_end_note(3, False),
)
add(
    "on 15 reads",
    "core/harness.py",
    "subagent_note",
    H.subagent_note(15, False, True),
)
add(
    "on an unread edit",
    "core/harness.py",
    "orient_note",
    H.orient_note(["edit_file"]),
)

# ---- the sandbox denial, which exists only while the fence is on.
sandboxmod.configure("workspace", "~/.cache")
add(
    "on a blocked write",
    "core/recovery.py",
    "sandbox_hint",
    _rec.sandbox_hint("Permission denied"),
)
sandboxmod.configure("off", "")

# ---- ask. Rides the user's own message, so it costs no round of its own.
add(
    "asked to be asked",
    "core/ask.py",
    "ask_note",
    askmod.ask_note(),
)

# ---- one-shot outcomes. Rare, and each encodes a bug.
for n in (
    "DENIAL_MESSAGE",
    "STOP_MESSAGE",
    "UNANSWERED_MESSAGE",
    "AWAY_MESSAGE",
    "REPEAT_MESSAGE",
    "SAME_RESULT_MESSAGE",
):
    add("on that outcome", "tools/permissions.py", n, getattr(permissions, n))
add(
    "on that outcome",
    "tools/permissions.py",
    "same_result_note",
    permissions.same_result_note(2),
)
add(
    "no reply at all",
    "core/harness.py",
    "thought_only_note",
    H.thought_only_note(),
)
add(
    "no reply at all",
    "core/harness.py",
    "cut_empty_note",
    H.cut_empty_note(32000, 4784, -1, counted=True),
)
add("goal tool misuse", "tools/goal.py", "CANNOT_CLEAR", goaltool.CANNOT_CLEAR)

# ---- ambient / events. Whole, not `.split("\n")[0]`.
add(
    "on !cmd (wake)",
    "core/harness.py",
    "shell_note wake",
    H.shell_note("ls", "", "out", True),
)
add(
    "on !cmd",
    "core/harness.py",
    "shell_note quiet",
    H.shell_note("ls", "", "out", False),
)
add(
    "mid-turn message",
    "core/harness.py",
    "interject_note",
    H.interject_note("x"),
)
add(
    "telegram message",
    "core/harness.py",
    "telegram_note",
    H.telegram_note("x"),
)
add(
    "job finishes",
    "core/harness.py",
    "job_notice",
    H.job_notice(
        job_id=1,
        command="make test",
        exit=0,
        elapsed=61.0,
        log="/l",
        output="",
    ),
)
add(
    "slash command",
    "core/harness.py",
    "command_note",
    H.command_note("/model"),
)
add("after /rewind", "core/harness.py", "earlier_note", H.earlier_note(964))
add(
    "result too big",
    "core/overflow.py",
    "spill_note",
    overflow.spill_note("/x/y.txt", 12345),
)

# ---- wire repair.
for n in ("PAIR_FILLER", "IMAGE_OMITTED", "AUDIO_OMITTED", "VIDEO_OMITTED"):
    add("history repair", "core/client.py", n, getattr(client, n))

# ---- compaction.
add(
    "after compaction",
    "core/compaction.py",
    "SUMMARY_PREAMBLE",
    compaction.SUMMARY_PREAMBLE,
)
add(
    "after compaction",
    "core/compaction.py",
    "SUMMARY_END",
    compaction.SUMMARY_END,
)
add(
    "after compaction",
    "core/harness.py",
    "reorient_note",
    H.reorient_note(
        folded=40,
        cwd="/x/repo",
        branch="main",
        status=["M src/a.py", "?? notes.md"],
        dropped=["/x/repo/src/a.py", "/x/repo/src/b.py"],
        session_id=12,
        advisor=True,
    ),
)

# ---- the private screen.
from yvsai.core import session as _S  # noqa: E402

add(
    "prefix, screen loaded",
    "core/params.py",
    "SCREEN_RULES",
    params.SCREEN_RULES,
)
add(
    "prefix, screen loaded",
    "core/session.py",
    "_screen_line",
    _S._SCREEN_LINES["fenced"],
)
add(
    "GUI command, no display",
    "core/harness.py",
    "no_display_note",
    H.no_display_note(loaded=False, ready=True),
)
add(
    "picture of the screen",
    "core/harness.py",
    "screen_picture_note",
    H.screen_picture_note("14:03:50"),
)
_reo = H.reorient_note(folded=40, cwd="/x/repo", screen="fenced")
add(
    "after compaction, screen up",
    "core/harness.py",
    "reorient_note",
    _reo[_reo.index("- a private screen") :].split("\n")[0].split("</")[0],
)
add(
    "once per peer terminal",
    "core/roster.py",
    "collision_note",
    roster.collision_note(
        roster.Row(name="bravo-vega", started=1.0, goal="fix the theme"),
        roster.Row(name="alpha-polaris", started=2.0),
        "/x/repo",
    ),
)

# ---- agents.
add(
    "child, no plan",
    "core/child.py",
    "PLAN_FIRST_MESSAGE",
    child.PLAN_FIRST_MESSAGE,
)
add(
    "child self-review",
    "core/child.py",
    "_review_ask head",
    "[System: judging your own work against the goal — ",
)
add(
    "child sent back",
    "core/child.py",
    "_pushback",
    child._pushback(["the todo has open items"]),
)
add(
    "write conflict",
    "core/agents.py",
    "note_write",
    _lit(_pl_root() / "yvsai/core/agents.py", "another agent, "),
)
add(
    "sibling wrote",
    "core/agents.py",
    "stale read (sibling)",
    _lit(_pl_root() / "yvsai/core/agents.py", "sibling agent "),
)
add(
    "every result",
    "core/provenance.py",
    "full envelope",
    provenance.wrap("fetch", ""),
)

# How many times each cadence fires in a modelled session: 60 tool rounds, 45
# of them wrapped, 20 loop turns, 4 memory recalls. A working afternoon.
PER_SESSION = {
    "every result": 45,
    "prefix": 1,
    "every 8 rounds": 7,
    "once a turn": 1,
    "every 12 rounds": 5,
    "every 15 rounds": 4,
    "5 rounds stale": 8,
    "on recall": 4,
    "every loop turn": 20,
    "every loop turn (tg)": 20,
    "on 3 failures": 1,
    "on 3 files changed": 1,
    "on 15 reads": 1,
    "on an unread edit": 1,
    # Paid only by a session whose tools array carries a screen tool.
    "prefix, screen loaded": 0,
}


def _payload(text):
    """What sits under a note's container, or None if it is not a note."""
    t = text.lstrip()
    m = provenance.NOTE_OPEN.match(t)
    if m is None:
        return None
    close = f"</{provenance.NOTE_TAG}_{m.group(1)}>"
    k = t.find(close, m.end())
    if k < 0:
        return ""
    return t[k + len(close) :].strip()


_NOTES = [(r, _payload(r["text"])) for r in ROWS]
_LONG = [r for r, p in _NOTES if p]
_SHORT = [r for r, p in _NOTES if p == ""]
PER_SESSION["every long note"] = sum(
    PER_SESSION.get(r["cadence"], 1) for r in _LONG
)
PER_SESSION["every short note"] = sum(
    PER_SESSION.get(r["cadence"], 1) for r in _SHORT
)
add("every long note", "core/provenance.py", "INTERNAL", provenance.INTERNAL)
add(
    "every short note",
    "core/provenance.py",
    "INTERNAL_BRIEF",
    provenance.INTERNAL_BRIEF,
)

if len(sys.argv) > 1:
    json.dump(ROWS, open(sys.argv[1], "w"), indent=1)

ROWS.sort(key=lambda r: -r["tok"] * PER_SESSION.get(r["cadence"], 1))
print(f"{'session':>7} {'tok':>4} {'x':>3}  {'cadence':<21} injection")
for r in ROWS:
    n = PER_SESSION.get(r["cadence"], 1)
    print(
        f"{r['tok'] * n:>7} {r['tok']:>4} {n:>3}  "
        f"{r['cadence']:<21} {r['name']}"
    )
print(
    f"\n{len(ROWS)} injections · {sum(r['tok'] for r in ROWS)} est_tokens "
    f"summed once · {sum(r['tok'] * PER_SESSION.get(r['cadence'], 1) for r in ROWS)}"
    f" in the modelled session"
)
