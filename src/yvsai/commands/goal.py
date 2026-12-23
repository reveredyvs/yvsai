"""What this conversation is working towards."""

from __future__ import annotations

import time

from yvsai.commands import command
from yvsai.store import goals
from yvsai.ui import render
from yvsai.ui.palette import Item


def _start(app, note: str) -> None:
    if getattr(app, "screen", None) is None:
        return
    remember = getattr(app, "_remember_turn", None)
    submit = getattr(app, "_submit", None)
    if remember is None or submit is None:
        return
    from yvsai.core.client import Message

    lp = getattr(app, "loop", None)
    if lp is not None and getattr(lp, "active", False):
        # The note still goes in and the loop's next step is the turn
        # that answers it.
        remember(Message("user", note))
        if getattr(lp, "paused", False):
            from yvsai.core import loopdriver

            lp.paused = False
            lp.bounces = 0
            loopdriver.cancel_pause_watcher(app)
            render.info("the loop was paused — it carries on with this", app.t)
        else:
            render.info("the running loop picks it up on its next step", app.t)
        return
    remember(Message("user", note))
    submit("\x00jobs")


def after_resume(app) -> None:
    """A goal set before `/resume` follows you into the conversation."""
    from yvsai.store.goals import pending_scope

    pending = pending_scope(getattr(app, "_session_uuid", ""))
    here = app._goal_scope()
    if here == pending:
        return
    mine = goals.current(pending)
    if mine is None:
        return
    its = goals.current(here)
    if its is None:
        goals.adopt(pending, here)
        render.info(f"your goal comes with you — {mine.text!r}", app.t)
        return
    render.info(
        f"this conversation is working towards {its.text!r} — the goal you "
        f"set before resuming, {mine.text!r}, did not replace it: /goal "
        f"{mine.text} to switch",
        app.t,
    )


def _title_if_untitled(app, aim: str) -> None:
    """A conversation `keep` opens is titled by the kept aim."""
    sid = getattr(app, "_session_id", None)
    if sid is None:
        return
    try:
        from yvsai.store import settings as store
        from yvsai.store.db import db

        if store.title_of(sid):
            return
        if title := store.title_from_text(aim):
            db().set_title(sid, title)
            getattr(app, "_titled", lambda _t: None)(title)
    except Exception:  # noqa: BLE001
        pass


@command(
    "goal",
    "what the conversation is working towards",
    group="session",
    choices=lambda _app: [
        Item("show", hint="the current goal, and the last one finished"),
        Item(
            "set",
            hint="what you are working towards — the model starts on it",
            prompt="the goal",
        ),
        Item("clear", hint="remove it — the only thing that can"),
        Item("undo", hint="put back what the last change replaced"),
        Item("route", hint="what you will do, in order", prompt="the route"),
        Item("proof", hint="what would show it finished", prompt="the test"),
        Item(
            "checks",
            hint="what settles it — run:, file:, url:, review:, you:",
            prompt="the check",
        ),
        Item("risks", hint="what would make it go wrong", prompt="the risk"),
        Item("rule", hint="a bound that holds throughout", prompt="the rule"),
        Item(
            "keep",
            hint="carry over the goal offered at start — the model starts on it",
        ),
        Item("drop", hint="decline it and start clean"),
        Item(
            "accept",
            hint="the model claimed it done and you agree — it stays closed",
        ),
        Item(
            "reopen",
            hint="send a claimed or stuck goal back to the model",
            prompt="why (optional)",
        ),
    ],
    verbs={
        "show": "the goal, and the last one finished",
        "set": "what the conversation is working towards; the model "
        "starts on it",
        "route": "what you will do, in order",
        "proof": "what would show it finished",
        "checks": "what settles the goal, checked when it is called done: "
        "run:, file:, absent:, lines:, url:, review:, you:",
        "risks": "what would make it go wrong",
        "rule": "a bound that holds throughout",
        "undo": "put back what the last change replaced",
        "clear": "remove it — nothing brings it back",
        "keep": "carry over the goal offered at start; the model starts on it",
        "drop": "decline the goal the last session offered to carry over",
        "accept": "agree that a goal the model claimed done is done, or "
        "close a stuck one as it is",
        "reopen": "send a claimed or stuck goal back to the model, with "
        "your reason; the model starts on it",
    },
    free=True,
    confirm=["clear"],
    view=True,
    lists=("show",),
    dialog=True,
)
def cmd_goal(app, arg: str = "") -> None:
    t, R = app.t, render
    # The conversation's key
    scope = app._goal_scope()
    said = (arg or "").strip()
    verb = said.split(" ", 1)[0].lower() if said else ""
    if problem := goals.take_problem():
        R.warn(problem, t)
    if not said:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _goal_spec(app, scope)):
            return

    # The offer made at start. A goal follows the CONVERSATION, so a new
    # session has none.
    if verb in ("keep", "drop"):
        offer = getattr(app, "_goal_offer", None)
        if not offer:
            R.info("nothing was offered — /goal <text> to set one", t)
            return
        app._goal_offer = None
        if verb == "drop":
            # Marked, so it stays dropped: the drop forgot the
            # offer in memory and nothing else, and the next start
            # offered it again.
            goals.decline(offer[1])
            R.ok(
                "starting clean — it stays with its conversation and is not "
                "offered here again",
                t,
            )
            return
        got = goals.adopt(offer[0], scope)
        if got is None:
            R.info("that goal is no longer open", t)
        else:
            R.ok(f"carried over — {got.text!r}", t)
            _start(app, goals.goal_kept_note(got))
            _title_if_untitled(app, got.text)
        return

    if verb in ("accept", "reopen"):
        rv = goals.review(scope)
        if rv is None:
            R.info(
                "nothing is waiting on you — these answer a goal the model "
                "claimed done, or one that got stuck",
                t,
            )
            return
        if verb == "accept":
            got = goals.accept(scope)
            if got is None:
                R.warn("could not close it — /goal shows where it stands", t)
            else:
                R.ok(f"accepted — {got.text!r} stays finished", t)
                # A loop on it is finished with it too: the
                # goal is done on your word, and a smart loop's
                # checker re-opening what you accepted would
                # overrule you.
                lp = getattr(app, "loop", None)
                if lp is not None and lp.active:
                    from yvsai.core import loopdriver

                    if lp.endless:
                        lp.paused = False
                        loopdriver.cancel_pause_watcher(app)
                    else:
                        loopdriver.finish(app, "you accepted the goal")
            return
        why = said[len(verb) :].strip()
        back = goals.reopen(scope)
        if back is None:
            R.warn("could not reopen it — /goal shows where it stands", t)
            return
        R.ok(f"reopened — {back.text!r} is open again", t)
        _start(app, goals.goal_reopened_note(back, why))
        return

    if verb == "clear":
        gone = goals.clear(scope)
        if gone is None:
            R.info("no goal was set", t)
        else:
            R.ok(f"goal cleared — was {gone.text!r}", t)
        return

    if verb == "undo":
        back = goals.undo(scope)
        if back is None:
            R.info("nothing to undo — this goal replaced nothing", t)
        else:
            R.ok(f"goal is back to {back.text!r}", t)
        return

    # /goal route <text>, /goal proof <text>, and so on.
    if verb in ("route", "proof", "risks", "checks", "rule"):
        body = said[len(verb) :].strip()
        if not body:
            R.info(f"/goal {verb} <text>", t)
            return
        if goals.current(scope) is None:
            R.warn("set a goal first — /goal <what you are after>", t)
            return
        if why := goals.overlong(
            **{"rules" if verb == "rule" else verb: body}
        ):
            R.warn(why, t)
            return
        if verb == "checks":
            from yvsai.store import checklist

            body, tidied = checklist.read(body)
            if bad := checklist.problems(body):
                R.warn("; ".join(bad), t)
                return
            for note in tidied:
                R.info(note, t)
        if verb == "rule":
            goals.set_plan(scope, rules=[body], by="user")
        else:
            goals.set_plan(scope, **{verb: body})
        _said(R, f"{verb}: {body}", body, t)
        return

    if verb == "set":
        said = said[3:].strip()
    elif verb == "show":
        said = ""

    if said:
        if why := goals.overlong(text=said):
            R.warn(why, t)
            return
        gone = goals.dropped(goals.current(scope))
        goals.set_goal(scope, said, by="user")
        _said(R, f"goal set — {said}", said, t)
        if gone:
            R.info(
                f"the old {goals.said_as_list(gone)} went with the old aim "
                f"— /goal undo puts them back",
                t,
            )
        _start(app, goals.goal_set_note(said))
        return

    here = goals.current(scope)
    if here is None:
        R.info("no goal set — /goal <what you are working towards>", t)
    else:
        age = goals.age_label(here)
        when = f", set {age} ago" if age else ""
        R.info(f"aim: {here.text}{when} (by {here.by})", t)
        # The rest of the plan, and only the parts that exist.
        for label, val in (
            ("route", here.route),
            ("risks", here.risks),
            ("proof", here.proof),
        ):
            if val:
                R.info(f"  {label}:  {val}", t)
        for ln in goals.checks_listed(here.checks):
            R.info(f"  check:  {ln}", t)
        for i, rule in enumerate(here.rules or []):
            who = here.rules_by[i] if i < len(here.rules_by or []) else "model"
            R.info(
                f"  rule:   {rule}  ({'you' if who == 'user' else 'model'})", t
            )
        if here.was:
            R.info(f"  replaced: {here.was}   /goal undo", t)
    if was := goals.checks_changed(scope):
        R.warn(
            f"the checks were changed after the work started — they were: "
            f"{was['checks']!r}",
            t,
        )
    if rv := goals.review(scope):
        state = rv["state"]
        head = {
            "claimed": f"claimed done, waiting on you — {rv.get('text', '')!r}",
            "stuck": "stuck — done was refused twice with nothing changed",
            "verifying": "verifying — a check is still running as a job",
        }.get(state, state)
        R.warn(head, t)
        for ln in rv.get("lines") or []:
            R.info(f"    {ln}", t)
        for f in rv.get("flags") or []:
            R.info(f"    flagged: {f}", t)
        if state in ("claimed", "stuck"):
            R.info("  /goal accept · /goal reopen <why>", t)
    if last := goals.last_done(scope):
        done = time.strftime("%Y-%m-%d", time.localtime(last.done_at))
        R.info(f"  last done {done}: {last.text}", t)
        R.info(f"    evidence: {last.evidence}", t)


def _goal_spec(app, scope: str):
    """`/goal`'s rows: the aim and its plan, what settles it, and what can be
    done with it now."""
    from yvsai.store import checklist
    from yvsai.ui import dialog as D

    here = goals.current(scope)
    rv = goals.review(scope)
    offer = getattr(app, "_goal_offer", None)
    shown = {
        "text": here.text if here else "",
        "route": here.route if here else "",
        "proof": here.proof if here else "",
        "risks": here.risks if here else "",
    }

    def written(field: str, what: str):
        def check(text: str) -> str:
            body = (text or "").strip()
            if not body:
                raise ValueError(what)
            if why := goals.overlong(**{field: body}):
                raise ValueError(why)
            return body

        return check

    def plan_line(key: str):
        def line(v) -> str:
            shown[key] = str(v)
            return f"/goal {key} {v}"

        return line

    rows = [
        D.Row(
            "aim",
            "Aim",
            D.TEXT,
            help="What this conversation is working towards. A new aim "
            "starts the model on it.",
            get=lambda: shown["text"],
            line=lambda v: f"/goal set {v}",
            check=written("text", "Say what you are working towards."),
            closes=True,
            live=False,
        )
    ]
    if here is not None:
        for key, label, said in (
            ("route", "Route", "What will be done, in order."),
            ("proof", "Proof", "What would show it is finished."),
            ("risks", "Risks", "What would make it go wrong."),
        ):
            rows.append(
                D.Row(
                    key,
                    label,
                    D.TEXT,
                    help=said,
                    get=lambda k=key: shown[k],
                    line=plan_line(key),
                    check=written(
                        key,
                        f"Write the {label.lower()}, or Esc to leave it "
                        "as it is.",
                    ),
                    live=False,
                )
            )
        n = len(checklist.parse(here.checks))
        rows.append(
            D.Row(
                "checks",
                "Checks",
                D.ACTION,
                help=(
                    (
                        "1 check settles it"
                        if n == 1
                        else f"{n} checks settle it"
                    )
                    + " when it is called done."
                    if n
                    else "Nothing settles it yet when it is called done."
                ),
                page=lambda: _checks_page(scope, here),
            )
        )
        k = len(here.rules or [])
        rows.append(
            D.Row(
                "rules",
                "Rules",
                D.ACTION,
                help=(
                    (
                        "1 bound that holds"
                        if k == 1
                        else f"{k} bounds that hold"
                    )
                    + " throughout."
                    if k
                    else "No bounds set that hold throughout."
                ),
                page=lambda: _rules_page(here),
            )
        )
    if rv is not None and rv.get("state") in ("claimed", "stuck"):
        claimed = rv["state"] == "claimed"
        rows += [
            D.Row(
                "accept",
                "Accept it as done",
                D.ACTION,
                help=(
                    "The model called it done and you agree: it stays closed."
                    if claimed
                    else "Close it as it is, on your word."
                ),
                line=lambda _v: "/goal accept",
                closes=True,
                live=False,
            ),
            D.Row(
                "reopen",
                "Send it back",
                D.TEXT,
                help="Back to the model, with why if you write it; the "
                "model starts on it.",
                line=lambda v: f"/goal reopen {v}".rstrip(),
                check=lambda text: (text or "").strip(),
                # A field to write in, not a value: no "
                show=lambda _v: "",
                closes=True,
                live=False,
            ),
        ]
    if offer:
        offered = D.one_line(getattr(offer[1], "text", ""))
        rows += [
            D.Row(
                "keep",
                "Carry it over",
                D.ACTION,
                help=f"Carry over “{offered}” from the last conversation; "
                "the model starts on it.",
                line=lambda _v: "/goal keep",
                closes=True,
                live=False,
            ),
            D.Row(
                "drop",
                "Start clean",
                D.ACTION,
                help="Decline it: it stays with its conversation and is not "
                "offered here again.",
                line=lambda _v: "/goal drop",
                closes=True,
                live=False,
            ),
        ]
    if here is not None and here.was:
        rows.append(
            D.Row(
                "undo",
                "Undo the last change",
                D.ACTION,
                help=f"Put back what it replaced: {D.one_line(here.was)}",
                line=lambda _v: "/goal undo",
                closes=True,
                live=False,
            )
        )
    rows.append(
        D.Row(
            "show",
            "Where it stands",
            D.ACTION,
            help="The whole goal in a panel, with what waits on you and the "
            "last one finished.",
            line=lambda _v: "/goal show",
            closes=True,
        )
    )
    if here is not None:
        rows.append(
            D.Row(
                "clear",
                "Clear the goal…",
                D.ACTION,
                help="Remove it; nothing brings it back. Asked first.",
                line=lambda _v: "/goal clear",
                closes=True,
                live=False,
            )
        )
    return D.Spec(
        "Goal",
        [("", rows)],
        about="What this conversation is working towards, and what "
        "settles it.",
        subtitle=_goal_subtitle(here, rv),
    )


def _goal_subtitle(here, rv) -> str:
    state = (rv or {}).get("state", "")
    if state == "claimed":
        return "claimed done · waiting on you"
    if state == "stuck":
        return "stuck · waiting on you"
    if here is None:
        return "no goal set"
    who = "you" if here.by == "user" else "the model"
    age = goals.age_label(here)
    said = f"set by {who}" + (f", {age} ago" if age else "")
    if state == "verifying":
        said += " · a check is running"
    return said


def _checks_page(scope: str, here):
    """What settles the goal, each check with who settles it, and the field
    that replaces them: one line, as the typed form takes, and a line no check
    can settle is said in the field."""
    from yvsai.store import checklist
    from yvsai.ui import dialog as D

    items = checklist.parse(here.checks)

    def check(text: str) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError(
                "Write a check — run: make test, say — or Esc to keep these."
            )
        if why := goals.overlong(checks=body):
            raise ValueError(why)
        tidied, _notes = checklist.read(body)
        if bad := checklist.problems(tidied):
            raise ValueError("; ".join(bad))
        # The text as written goes, not the tidied form: the typed
        # command tidies it again and says what it changed.
        return body

    about = "" if items else "No checks yet."
    if goals.checks_changed(scope):
        about = (about + " " if about else "") + (
            "They were changed after the work started; Where it stands "
            "says what they were."
        )
    section = None
    if items:
        section = (
            "What settles it",
            [(i.line(), checklist.who(i.kind), False) for i in items],
        )
    rows = [
        D.Row(
            "checks",
            "Replace the checks",
            D.TEXT,
            help="One check of a kind — run:, file:, absent:, lines:, "
            "url:, review: or you: — in place of these.",
            line=lambda v: f"/goal checks {v}",
            check=check,
            show=lambda _v: "",
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL, "Checks", about=about, section=section, tabs=[("", rows)]
    )


def _rules_page(here):
    """The bounds that hold throughout, each saying whose it is, and the field
    that adds one."""
    from yvsai.ui import dialog as D

    by = list(here.rules_by or [])
    items = [
        (
            rule,
            "yours"
            if (by[i] if i < len(by) else "model") == "user"
            else "the model's",
            False,
        )
        for i, rule in enumerate(here.rules or [])
    ]

    def check(text: str) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError("Write the rule, or Esc to add none.")
        if why := goals.overlong(rules=body):
            raise ValueError(why)
        return body

    rows = [
        D.Row(
            "rule",
            "Add a rule",
            D.TEXT,
            help="A bound that holds throughout the work, kept with the goal.",
            line=lambda v: f"/goal rule {v}",
            check=check,
            show=lambda _v: "",
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        "Rules",
        about="" if items else "No rules yet.",
        section=("Bounds that hold throughout", items) if items else None,
        tabs=[("", rows)],
    )


def _said(R, row: str, whole: str, t) -> None:
    """A goal's words said back on one row, cut on a word, the whole text
    behind it where the row cannot hold it."""
    R.result_row(
        "Goal",
        row,
        t,
        mark="✓",
        lines=[whole] if len(whole) > 60 else [],
    )
