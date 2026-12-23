"""What this conversation is for, kept where compaction cannot lose it."""

from __future__ import annotations

import os

import json
import time
from dataclasses import asdict, dataclass, field

from yvsai import paths

# How long one field may be. It is in the prefix of every request, so a bound
# is right.
MAX_TEXT = 1200
MAX_EVIDENCE = 4000

# What each field is called where a user or the model reads about it.
_FIELD_NAMES = {"text": "aim", "evidence": "evidence", "rules": "rule"}

KEEP_DONE = 10


@dataclass
class Goal:
    text: str
    by: str = "user"  # "user" or "model"
    at: float = 0.0
    was: str = ""  # what this replaced, for /goal undo
    evidence: str = ""  # only on a finished one
    done_at: float = 0.0
    project: str = ""
    # -- the plan ---------------------------------------------------------
    route: str = ""  # what will be done, in order
    rules: list[str] = field(default_factory=list)  # bounds that hold
    rules_by: list[str] = field(default_factory=list)  # "user" | "model"
    proof: str = ""  # what would show this is finished
    risks: str = ""  # what would make it go wrong
    checks: str = ""  # the commands that establish `proof`

    def to_dict(self) -> dict:
        return asdict(self)


_cache: dict[str, dict] = {}

_problem = ""


def _file():
    return paths.goals_file()


def _read() -> tuple[dict, bool]:
    """The file's rows, and whether it could be read."""
    try:
        text = _file().read_text()
    except FileNotFoundError:
        return {}, True
    except OSError:
        return {}, False
    try:
        raw = json.loads(text)
    except ValueError:
        return {}, False
    return (raw, True) if isinstance(raw, dict) else ({}, False)


def _set_aside() -> None:
    """Keep an unreadable file's bytes under a name of their own, so the save
    that follows writes over nothing."""
    global _problem
    path = _file()
    aside = path.with_name(
        f"{path.name}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    )
    try:
        path.rename(aside)
    except OSError:
        return
    _problem = (
        f"the goals file could not be read, so it was kept as {aside} and "
        f"a new one started — the goals in it are in that file"
    )


def take_problem() -> str:
    global _problem
    said, _problem = _problem, ""
    return said


def _load() -> dict:
    if _cache:
        return _cache
    raw, _ok = _read()
    _cache.update(raw)
    return _cache


def _save(*scopes: str) -> None:
    """Write these scopes' rows into a fresh read of the file."""
    raw, ok = _read()
    if not ok:
        _set_aside()
    fresh = dict(raw)
    mine = {str(sc) for sc in scopes}
    for key in mine:
        fresh[key] = _cache.get(key, {"open": None, "done": []})
    for k, v in fresh.items():
        if k not in mine:
            _cache[k] = v
    # Through a temp file and a rename, so a reader never sees half a file
    # and a crash mid-write leaves the old one whole.
    path = _file()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(fresh, indent=2))
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def _rows(scope: str) -> dict:
    return _load().setdefault(str(scope), {"open": None, "done": []})


def session_scope(session_id) -> str:
    """A goal key that follows the session, not the project."""
    return f"session/{session_id or 'new'}"


def pending_scope(session_uuid) -> str:
    """The key a TERMINAL's goal lives under before its row exists."""
    return f"pending/{session_uuid or os.getpid()}"


def agent_scope(agent_id) -> str:
    """The key a CHILD's goal lives under: its own agent id, never a row."""
    return f"agent/{agent_id or 'anon'}"


def current(scope: str) -> Goal | None:
    row = _rows(scope).get("open")
    return Goal(**row) if isinstance(row, dict) else None


def done_texts(scope: str, n: int = 4) -> list[str]:
    """The texts of the last n finished goals, oldest first."""
    done = _rows(scope).get("done") or []
    return [str(g.get("text", "")) for g in done[-n:] if g.get("text")]


def last_done(scope: str) -> Goal | None:
    done = _rows(scope).get("done") or []
    return Goal(**done[-1]) if done else None


def overlong(**fields) -> str:
    """A sentence refusing the first field past its limit, or ""."""
    for name, val in fields.items():
        cap = MAX_EVIDENCE if name == "evidence" else MAX_TEXT
        vals = val if isinstance(val, (list, tuple)) else [val]
        for v in vals:
            n = len(str(v or "").strip())
            if n > cap:
                what = _FIELD_NAMES.get(name, name)
                return (
                    f"the {what} is {n:,} characters and the limit is "
                    f"{cap:,} — say it shorter. Nothing was saved."
                )
    return ""


def dropped(prev: Goal | None) -> list[str]:
    """What a new aim over `prev` leaves behind, by name, in plan order: the
    frame written for the old aim and the model's rules."""
    if prev is None:
        return []
    out = [
        name
        for name, val in (
            ("route", prev.route),
            ("proof", prev.proof),
            ("checks", prev.checks),
            ("risks", prev.risks),
        )
        if val
    ]
    whom = list(prev.rules_by) + ["user"] * (
        len(prev.rules) - len(prev.rules_by)
    )
    if any(w != "user" for w in whom[: len(prev.rules)]):
        out.append("the model's rules")
    return out


def said_as_list(names: list[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _refuse_overlong(**fields) -> None:
    if why := overlong(**fields):
        raise ValueError(why)


def set_goal(scope: str, text: str, by: str = "user") -> Goal | None:
    text = str(text or "").strip()
    if not text:
        return None
    _refuse_overlong(text=text)
    prev = current(scope)
    from yvsai import paths

    goal = Goal(
        text=text,
        by=by,
        at=time.time(),
        was=prev.text if prev else "",
        project=paths.current_scope(),
    )
    # A new aim keeps the user's RULES and nothing else. Rules are bounds
    # and losing one silently is the decay this record exists to stop.
    if prev is not None:
        whom = list(prev.rules_by) + ["user"] * (
            len(prev.rules) - len(prev.rules_by)
        )
        kept = [
            (r, w)
            for r, w in zip(prev.rules, whom, strict=False)
            if w == "user"
        ]
        goal.rules = [r for r, _ in kept]
        goal.rules_by = [w for _, w in kept]
    row = _rows(scope)
    # Beside `open`, never inside it: every older yvsai reading this file
    # builds `Goal(**row["open"])`, and a key it does not know raises.
    row["prev"] = prev.to_dict() if prev is not None else None
    row["open"] = goal.to_dict()
    _forget_marks(row)
    _save(scope)
    return goal


# Beside `open` and `done` in a row, for the reason `prev` is: an older build
# builds `Goal(**…)` from those two and raises on a key it does not know.
_MARKS = ("review", "refusals", "checks_was")


def _forget_marks(row: dict) -> None:
    for k in _MARKS:
        row.pop(k, None)


def carry_over(
    exclude_scope: str, project: str = ""
) -> tuple[str, Goal] | None:
    """The newest open goal from another session in this project."""
    from yvsai import paths

    want = project or paths.current_scope()
    try:
        mark = float(
            (_load().get(_declined_key(want)) or {}).get("before") or 0
        )
    except (TypeError, ValueError, AttributeError):
        mark = 0.0
    # A `yvsai -p` run's goal is its own: a one-line prompt from a git hook
    # is not what the next terminal here is for.
    try:
        from yvsai.store.db import db

        printed = {session_scope(i) for i in db().print_sessions()}
    except Exception:  # noqa: BLE001
        printed = set()
    best: tuple[str, Goal] | None = None
    for key, row in _load().items():
        if key == exclude_scope or key.startswith("declined/"):
            continue
        if key in printed:
            continue
        if key.startswith("agent/") or key == "session/new":
            continue
        open_ = row.get("open")
        if not isinstance(open_, dict) or not open_.get("text"):
            continue
        g = Goal(**open_)
        if not g.project or g.project != want:
            continue
        if mark and g.at <= mark:
            continue
        if best is None or g.at > best[1].at:
            best = (key, g)
    return best


def _declined_key(project: str) -> str:
    return f"declined/{project}"


def decline(goal: Goal, project: str = "") -> None:
    """`/goal drop`: nothing as old as this goal is offered here again."""
    from yvsai import paths

    key = _declined_key(project or goal.project or paths.current_scope())
    row = _load().setdefault(key, {"open": None, "done": []})
    try:
        before = float(row.get("before") or 0)
    except (TypeError, ValueError):
        before = 0.0
    row["before"] = max(before, float(goal.at or 0))
    _save(key)


def adopt(from_scope: str, to_scope: str) -> Goal | None:
    """Move an open goal to this conversation, leaving nothing behind."""
    row = _rows(from_scope)
    open_ = row.get("open")
    if not isinstance(open_, dict) or not open_.get("text"):
        return None
    _rows(to_scope)["open"] = open_
    row["open"] = None
    _save(from_scope, to_scope)
    return Goal(**open_)


def set_plan(
    scope: str,
    *,
    route: str = "",
    proof: str = "",
    risks: str = "",
    checks: str = "",
    rules: list[str] | None = None,
    by: str = "user",
) -> Goal | None:
    """Fill in the plan around an aim."""
    row = _rows(scope).get("open")
    if not isinstance(row, dict) or not row.get("text"):
        return None
    _refuse_overlong(
        route=route, proof=proof, risks=risks, checks=checks, rules=rules or []
    )
    old = str(row.get("checks") or "").strip()
    new = str(checks or "").strip()
    whole = _rows(scope)
    if (
        by == "model"
        and old
        and new
        and new != old
        and "checks_was" not in whole
    ):
        whole["checks_was"] = {"checks": old, "at": time.time()}
    for k, v in (
        ("route", route),
        ("proof", proof),
        ("risks", risks),
        ("checks", checks),
    ):
        if str(v or "").strip():
            row[k] = str(v).strip()
    if rules:
        have = list(row.get("rules") or [])
        whom = list(row.get("rules_by") or [])
        whom += ["user"] * (len(have) - len(whom))
        for r in rules:
            r = str(r).strip()
            if not r:
                continue
            if r in have:
                continue
            have.append(r)
            whom.append(by)
        row["rules"], row["rules_by"] = have, whom
    _save(scope)
    return Goal(**row)


def undo(scope: str) -> Goal | None:
    """Put back what the last change replaced."""
    goal = current(scope)
    if goal is None or not goal.was:
        return None
    row = _rows(scope)
    prev = row.get("prev")
    if isinstance(prev, dict) and prev.get("text") == goal.was:
        back = dict(prev)
        back["was"] = goal.text
        row["prev"] = goal.to_dict()
        row["open"] = back
        _forget_marks(row)
        _save(scope)
        return Goal(**back)
    return set_goal(scope, goal.was, by="user")


def clear(scope: str) -> Goal | None:
    """Remove it."""
    goal = current(scope)
    row = _rows(scope)
    row["open"] = None
    _forget_marks(row)
    _save(scope)
    return goal


def mark_done(scope: str, evidence: str) -> str | None:
    """Finish it, or a sentence saying why not."""
    evidence = str(evidence or "").strip()
    if why := overlong(evidence=evidence):
        return f"error: {why}"
    if not evidence:
        return (
            "error: done needs evidence — what shows the work is finished? "
            "Tests that ran, output you checked, or the user saying so. If "
            "you cannot name it, it is not done."
        )
    goal = current(scope)
    if goal is None:
        return "error: no goal is set, so there is nothing to finish"
    # Whether the work IS finished is not asked here any more.
    goal.evidence = evidence
    goal.done_at = time.time()
    row = _rows(scope)
    row["done"] = [*(row.get("done") or []), goal.to_dict()][-KEEP_DONE:]
    row["open"] = None
    row.pop("refusals", None)
    row.pop("review", None)
    _save(scope)
    return None


# Refusals in a row, with no change to the work between, before the goal goes
# to the user rather than back to the model.
STUCK_AFTER = 2


def review(scope: str) -> dict | None:
    rv = _rows(scope).get("review")
    return rv if isinstance(rv, dict) and rv.get("state") else None


def checks_changed(scope: str) -> dict | None:
    was = _rows(scope).get("checks_was")
    return was if isinstance(was, dict) and was.get("checks") else None


def refusals(scope: str) -> tuple[int, float]:
    r = _rows(scope).get("refusals")
    if not isinstance(r, dict):
        return 0, 0.0
    return int(r.get("n") or 0), float(r.get("at") or 0.0)


def verified(scope: str, evidence: str) -> str | None:
    return mark_done(scope, evidence)


def claim(
    scope: str, evidence: str, lines: list[str], flags: list[str]
) -> str | None:
    """Finished as far as the harness can tell, with something only the user
    can settle."""
    text = current(scope).text if current(scope) else ""
    if why := mark_done(scope, evidence):
        return why
    _rows(scope)["review"] = {
        "state": "claimed",
        "text": text,
        "at": time.time(),
        "lines": list(lines),
        "flags": list(flags),
    }
    _save(scope)
    return None


def note_verifying(scope: str, lines: list[str]) -> None:
    goal = current(scope)
    if goal is None:
        return
    _rows(scope)["review"] = {
        "state": "verifying",
        "text": goal.text,
        "at": time.time(),
        "lines": list(lines),
    }
    _save(scope)


def note_refusal(scope: str, changed: bool, lines: list[str]) -> int:
    """Count a refusal and say how many in a row."""
    goal = current(scope)
    if goal is None:
        return 0
    n, _ = refusals(scope)
    n = 1 if changed or n == 0 else n + 1
    row = _rows(scope)
    row["refusals"] = {"n": n, "at": time.time()}
    if n >= STUCK_AFTER:
        row["review"] = {
            "state": "stuck",
            "text": goal.text,
            "at": time.time(),
            "lines": list(lines),
        }
    elif (row.get("review") or {}).get("state") == "verifying":
        row.pop("review", None)
    _save(scope)
    return n


def accept(scope: str) -> Goal | None:
    """The user's yes."""
    rv = review(scope)
    if rv is None:
        return None
    row = _rows(scope)
    if rv["state"] != "claimed":
        said = "; ".join(rv.get("lines") or [])[:600]
        why = mark_done(
            scope,
            "accepted by the user with /goal accept"
            + (f", over: {said}" if said else ""),
        )
        if why:
            return None
    row.pop("review", None)
    _save(scope)
    return last_done(scope)


def reopen(scope: str) -> Goal | None:
    """The user's no."""
    rv = review(scope)
    if rv is None:
        return None
    row = _rows(scope)
    if rv["state"] == "claimed":
        done = list(row.get("done") or [])
        if not done or done[-1].get("text") != rv.get("text"):
            return None
        back = dict(done.pop())
        back["evidence"], back["done_at"] = "", 0.0
        row["done"] = done
        row["open"] = back
    row.pop("review", None)
    row.pop("refusals", None)
    _save(scope)
    return current(scope)


def age_label(goal: Goal | None) -> str:
    """How old it is, or "" while it is still today."""
    if goal is None or not goal.at:
        return ""
    days = int((time.time() - goal.at) // 86400)
    if days < 1:
        return ""
    return f"{days} day" + ("" if days == 1 else "s")


def block(scope: str) -> str:
    """The prefix block, or "" when there is nothing to say."""
    goal = current(scope)
    rv = review(scope)
    if goal is None:
        if rv is None or rv["state"] != "claimed":
            return ""
        # Finished as far as anything here can tell and waiting on the
        # user.
        from yvsai.store import checklist

        last = last_done(scope)
        owed = [
            f"- {i.line()}"
            for i in checklist.parse(last.checks if last else "")
            if not i.harness
        ]
        out = [
            "## The plan\n\nThe last goal is CLAIMED done and waits for the "
            f"user's check: {rv.get('text', '')!r}."
        ]
        if owed:
            out.append("Waiting on:\n" + "\n".join(f"  {ln}" for ln in owed))
        out.append(
            "Do not report it as verified and do not start on it again. "
            "The user accepts it with /goal accept or sends it back with "
            "/goal reopen; until then, say what they need to check."
        )
        return "\n\n".join(out)
    age = age_label(goal)
    when = f" (set {age} ago)" if age else ""
    out = [f"## The plan\n\nWhat this conversation is working towards{when}:"]
    out.append(f"AIM: {goal.text}")
    if goal.route:
        out.append(f"ROUTE: {goal.route}")
    if goal.rules:
        # Marked by author.
        lines = []
        for i, r in enumerate(goal.rules):
            who = goal.rules_by[i] if i < len(goal.rules_by) else "model"
            lines.append(
                f"  - {r}  ({'the user' if who == 'user' else 'you'})"
            )
        out.append("RULES:\n" + "\n".join(lines))
    if goal.risks:
        out.append(f"RISKS: {goal.risks}")
    if goal.proof:
        out.append(f"PROOF (what finished looks like): {goal.proof}")
    if goal.checks:
        out.append(
            "CHECKS — settled when you mark it done:\n"
            + "\n".join(f"  - {ln}" for ln in checks_listed(goal.checks))
        )
    if rv is not None and rv["state"] == "stuck":
        out.append(
            "STUCK: `done` was refused twice with nothing changed between, "
            "so this goal is with the user now. Tell them what is failing; "
            "do not mark it done again."
        )
    elif rv is not None and rv["state"] == "verifying":
        out.append(
            "VERIFYING: a check is still running as a job. When its notice "
            "arrives, mark it done again and it is read off the record."
        )
    if goal.by == "user" and not (goal.route and goal.proof and goal.checks):
        # A goal the user set is an aim with nothing around it
        out.append(
            "This aim has no route, proof and checks yet. Work out what is "
            "being asked, then record them with the goal tool's fields — "
            "without `goal`, which would make the user's aim yours."
        )
    out.append(
        "It is not finished. Do not report it as done, and do not clear "
        "it — only the user removes a goal.\n"
        "Before you change this plan, work out what is actually being "
        "asked and what would show it done; a plan written to look busy "
        "is worse than none. Marking it done runs the harness's checks "
        "itself — reads the files, runs the commands — and leaves "
        "`review:` and `you:` lines to the user; a check that fails sends "
        "it back to you with what was seen."
    )
    return "\n\n".join(out)


def checks_listed(checks: str) -> list[str]:
    """Each line of a checklist with who settles it."""
    from yvsai.store import checklist

    return [
        f"{i.line()}  ({checklist.who(i.kind)})"
        for i in checklist.parse(checks)
    ]


def _checks_said(checks: str) -> str:
    """A checklist as one clause, for a note."""
    from yvsai.store import checklist

    return "; ".join(i.line() for i in checklist.parse(checks))


def _stuck(goal_text: str) -> bool:
    """Is an open goal with this aim stuck with the user?"""
    for row in _load().values():
        if not isinstance(row, dict):
            continue
        g, rv = row.get("open"), row.get("review")
        if (
            isinstance(g, dict)
            and g.get("text") == goal_text
            and isinstance(rv, dict)
            and rv.get("state") == "stuck"
        ):
            return True
    return False


# --------------------------------------------------------------------------
# What the harness says about a goal

import re  # noqa: E402
from yvsai.core import provenance


_FINISHED = re.compile(
    r"\b(?:all done|that'?s (?:it|everything)|we'?re done|"
    r"(?:it is|it'?s|now) (?:done|complete|finished)|"
    r"^(?:done|complete|finished)\b)",
    re.I | re.M,
)


def claims_finished(text: str) -> bool:
    """Did the reply say the work is over?"""
    return bool(_FINISHED.search(str(text or "")))


def goal_set_note(aim: str) -> str:
    """The turn `/goal <aim>` starts: what happened, over the aim in the user's
    own envelope the shape a phone message has."""
    return provenance.system_note(
        "[System: the user just set this conversation's goal with /goal; it "
        "is in the plan block. Start on it now.]\n",
        kind="goal_set",
    ) + provenance.user_message(str(aim or ""))


def goal_kept_note(goal: Goal) -> str:
    """The turn `/goal keep` starts."""
    who = "you" if goal.by == "model" else "the user"
    age = age_label(goal)
    when = f", {age} ago" if age else ""
    return provenance.system_note(
        f"[System: the user carried over a goal from an earlier "
        f"conversation here with /goal keep — set by {who}{when}: "
        f"{goal.text!r}. It is in the plan block. What that conversation "
        f"did is not in this one: check what already exists before you "
        f"start, then carry it on.]",
        kind="goal_kept",
    )


def goal_reopened_note(goal: Goal, why: str = "") -> str:
    """The turn `/goal reopen` starts."""
    head = provenance.system_note(
        f"[System: the user reopened the goal with /goal reopen — "
        f"{goal.text!r} is not finished. It is in the plan block again. "
        f"{'Their reason is below. ' if why else ''}Work out what is "
        f"missing before you start, and mark it done again only when the "
        f"checks would pass.]",
        kind="goal_reopened",
    )
    return head + (provenance.user_message(why) if why else "")


def open_goal_note(goal_text: str, proof: str = "", checks: str = "") -> str:
    """Ridden on a tool result every `goal_every` rounds, partway through a
    turn, while the goal is open."""
    if not goal_text:
        return ""
    if _stuck(goal_text):
        # Refused twice with nothing changed: the user has it. Asking
        # for `done` again here is asking for a third refusal.
        return provenance.system_note(
            f"[System: the goal {goal_text!r} is with the user — done was "
            f"refused twice with nothing changed between. If you have not "
            f"told them what is failing, do; otherwise carry on with what "
            f"they asked.]",
            kind="open_goal",
        )
    want = (
        f" Finished when: {proof}."
        if proof
        else " Not finished until you can say what proves it."
    )
    run = f" Marking it done checks: {_checks_said(checks)}." if checks else ""
    return provenance.system_note(
        f"[System: the goal is still open: {goal_text!r}.{want}{run} If "
        f"the work so far has finished it, mark it done and name the "
        f"evidence; if not, say where it stands and carry on. Signing off "
        f"leaves it open either way.]",
        kind="open_goal",
    )


def finished_note(goal_text: str, proof: str = "", checks: str = "") -> str:
    """Ridden on a reply that claims the work is over."""
    if not goal_text:
        return ""
    against = f" You said: done when {proof}. True now?" if proof else ""
    run = (
        f" Marking it done runs its checks itself: {_checks_said(checks)}."
        if checks
        else ""
    )
    return provenance.system_note(
        f"[System: that reads as finished, and the goal is still open — "
        f"{goal_text!r}.{against}{run} If it is genuinely done, mark it done "
        f"with the evidence: tests that ran, output you checked, or the user "
        f"saying so. If one part finished, say which; the goal stays open. "
        f"You may not clear it — only the user removes a goal.]",
        kind="finished",
    )
