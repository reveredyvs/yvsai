"""Learning commands."""

from __future__ import annotations


from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.store import lessons
from yvsai.store.db import db
from yvsai.store import settings as store
from yvsai.core import changes, identity
from yvsai.ui import render

_STATUS_ORDER = ("active", "awaiting", "pending", "quarantined")


@command(
    "auto-learn",
    "whether the agent learns from working with you",
    group="learning",
    aliases=("autolearn",),
    verbs={
        "on": "learn from failed commands and use what was learned",
        "ask": "learn, but pinning needs your yes",
        "off": "learn nothing from failures for the rest of the session",
    },
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: bool(arg.strip()),
)
def cmd_auto_learn(app, arg: str = "") -> None:
    t, R = app.t, render
    import yvsai.commands as C

    want = arg.strip().lower()
    if not want and C.open_dialog(app, _learn_spec):
        return
    if not want:
        R.console().print(
            f"  auto-learn is [{t.accent}]{lessons.store.mode}[/]"
        )
        R.console().print(
            f"  [{t.muted}]on   learn and use it, no interruptions[/]\n"
            f"  [{t.muted}]ask  learn, but pinning to the prompt needs your yes[/]\n"
            f"  [{t.muted}]off  learn nothing[/]\n"
            f"  [{t.muted}]you always see a line when something is learned[/]"
        )
        return
    if want not in lessons.MODES:
        R.error(f"auto-learn: expected one of {', '.join(lessons.MODES)}", t)
        return
    was = lessons.store.mode
    if was == want:
        changes.changed(app, "auto-learn", was, want)
        return
    lessons.store.mode = want
    app.settings["auto_learn"] = want
    store.save_settings(app.settings)
    changes.changed(
        app,
        "auto-learn",
        was,
        want,
        tail="lessons kept" if want == "off" else "",
        meaning=(
            "nothing new is recorded; what was already learned still "
            "applies — /lessons clear removes it"
            if want == "off"
            else app_verb(want)
        ),
    )


def app_verb(mode: str) -> str:
    import yvsai.commands as C

    return C.get("auto-learn").verbs.get(mode, "")


# What each mode is called and what it does, in the few words the description
# column holds.
_LEARN_LABELS = {"on": "On", "ask": "Ask first", "off": "Off"}
_LEARN_SAYS = {
    "on": "learns and uses it",
    "ask": "pinning asks you",
    "off": "learns nothing new",
}


def _learn_spec():
    """The three modes as rows in words, the one in force ticked."""
    from yvsai.commands.tools import said
    from yvsai.ui import dialog as D

    import yvsai.commands as C

    verbs = C.get("auto-learn").verbs
    seen = " You always see a line when something is learned."
    rows = [
        D.Row(
            m,
            _LEARN_LABELS.get(m, m.capitalize()),
            D.PICK,
            help=said(verbs[m]) + (seen if m != "off" else ""),
            tail=_LEARN_SAYS.get(m, ""),
            get=lambda m=m: lessons.store.mode == m,
            line=lambda _v, m=m: (
                "" if lessons.store.mode == m else f"/auto-learn {m}"
            ),
            closes=True,
        )
        for m in lessons.MODES
    ]
    now = lessons.store.mode
    return D.Spec(
        "Auto-learn",
        [("modes", rows)],
        start=now,
        subtitle=f"now {_LEARN_LABELS.get(now, now)}",
        placeholder="Search modes…",
        about="You always see a line when something is learned.",
    )


# Status as a shape.
LESSON_MARKS = {
    "active": "⧫",
    "awaiting": "⚠",
    "pending": "◍",
    "quarantined": "✗",
}


@command(
    "lessons",
    "what the agent has learned from commands that broke, and its status",
    group="learning",
    panel=True,
    choices=lambda _app: [
        Item("approve", hint="promote one", prompt="lesson id"),
        Item("forget", hint="drop one", prompt="lesson id"),
        Item("clear", hint="forget all of them"),
    ],
    verbs={
        "approve": "pin one learned lesson into the prompt for every request",
        "forget": "delete one lesson so it is neither used nor pinned",
        "clear": "drop every lesson the agent has learned so far",
    },
    verb_aliases={"approve": ("pin",), "forget": ("delete", "rm")},
    confirm=["clear"],
    view=True,
    live=True,
    dialog=True,
)
def cmd_lessons(app, arg: str = "") -> None:
    t, R = app.t, render
    verb, _, rest = arg.partition(" ")
    verb, rest = verb.strip().lower(), rest.strip()
    d = db()

    if verb in ("approve", "pin"):
        if not rest.isdigit():
            R.error("usage: /lessons approve <id>", t)
            return
        n = d.lesson_set_status(int(rest), "active")
        lessons.store.refresh_pinned(app._scope)
        if not n:
            R.error("no such lesson", t)
            return
        R.ok(f"pinned lesson {rest} — in the prompt from the next turn", t)
        return

    if verb in ("forget", "delete", "rm"):
        if not rest.isdigit():
            R.error("usage: /lessons forget <id>", t)
            return
        n = d.lesson_delete(int(rest))
        lessons.store.refresh_pinned(app._scope)
        R.ok(f"forgot lesson {rest}", t) if n else R.error("no such lesson", t)
        return

    if verb == "clear":
        n = d.forget_lessons()
        lessons.store.refresh_pinned(app._scope)
        R.ok(f"cleared {n} lesson(s)", t)
        return

    rows = d.lessons(limit=200)
    if not rows:
        R.info(f"nothing learned yet (auto-learn is {lessons.store.mode})", t)
        return

    import yvsai.commands as C

    if not verb and C.open_dialog(app, lambda: _lessons_spec(d, rows)):
        return

    by_status: dict = {}
    for r in rows:
        by_status.setdefault(r["status"], []).append(r)

    lines: list[str] = []
    for status in _STATUS_ORDER:
        group = by_status.get(status)
        if not group:
            continue
        note = {
            "active": "in use",
            "awaiting": "needs your yes — /lessons approve <id>",
            "pending": "seen once; needs a second session",
            "quarantined": "was wrong twice, no longer used",
        }[status]
        if lines:
            lines.append("")
        lines.append(f"  {LESSON_MARKS[status]} {status} — {note}")
        for r in group:
            scope = f" @{r['scope'].split('/')[-1]}" if r["scope"] else ""
            body = r["lesson"][: R.width() - 40]
            lines.append(f"    {r['id']:>3} {r['kind']:<10}{body}{scope}")
            if r["evidence"]:
                lines.append(
                    f"        {r['evidence']} · {r['confirms']} confirm(s), "
                    f"{r['regress']} regression(s)"
                )

    st = lessons.store.stats()
    h = d.lesson_health()
    lines += [
        "",
        f"  {st['total']} total · auto-learn {lessons.store.mode} · "
        f"scope {app._scope}",
    ]
    # The number that says whether this is helping. A hint followed by the
    # same failure again is worse than no hint: the model spent a turn on
    # it.
    if h["backfired"]:
        lines.append(
            f"  {'✗' if h['backfire_pct'] > 20 else '⚠'} "
            f"{h['backfired']} of {h['total']} backfired "
            f"({h['backfire_pct']}%) — a hint fired and the same failure "
            f"repeated"
        )
        if h["backfire_pct"] > 20:
            lines.append(
                "    that is high enough to be doing harm; "
                "/lessons clear resets it"
            )
    elif h["total"]:
        lines.append("  ⧫ nothing has backfired")
    C.show_panel(app, "lessons", lines)


# What each status means, as the sentence under a lesson's row and the fact on
# its page.
_STATUS_SAYS = {
    "active": "In use where it applies.",
    "awaiting": "Needs your yes: Approve pins it into the prompt.",
    "pending": "Seen once; it needs a second session to be used.",
    "quarantined": "It was wrong twice, so it is no longer used.",
}


def _lessons_spec(d, rows):
    """What was learned, a tab a status, and a page per lesson: what it says,
    what sets it off, its record, then Approve (where it is not already in
    use), Forget… and Back."""
    from yvsai.ui import dialog as D

    def page(r) -> D.Page:
        lid = r["id"]
        status = str(r["status"])
        acts = []
        if status != "active":
            acts.append(
                D.Row(
                    "approve",
                    "Approve",
                    D.ACTION,
                    help="Pins it into the prompt for every request, from "
                    "the next turn.",
                    tail="pins it into the prompt",
                    line=lambda _v, lid=lid: f"/lessons approve {lid}",
                    closes=True,
                )
            )
        acts.append(
            D.Row(
                "forget",
                "Forget…",
                D.ACTION,
                help="Deletes it, so it is neither used nor pinned. You are "
                "asked first.",
                tail="deletes it",
                line=lambda _v, lid=lid: f"/lessons forget {lid}",
                confirm=lambda _o, _n, lid=lid: (
                    f"Forget lesson {lid}? It is deleted: neither used nor "
                    "pinned, and learned again only from new failures."
                ),
                closes=True,
            )
        )
        facts = [
            ("Status", _STATUS_SAYS.get(status, status)),
            ("Kind", str(r["kind"] or "")),
            ("Scope", str(r["scope"] or "") or "every project"),
            (
                "Record",
                f"{r['confirms']} confirm(s), {r['regress']} regression(s)",
            ),
        ]
        if r["evidence"]:
            facts.append(("Seen", str(r["evidence"])))
        return D.Page(
            D.DETAIL,
            f"Lesson {lid}",
            facts=facts,
            about=str(r["lesson"] or ""),
            code=str(r["trigger"] or "").splitlines()[:6],
            tabs=[("", [*acts, D.back_row()])],
        )

    by_status: dict = {}
    for r in rows:
        by_status.setdefault(r["status"], []).append(r)
    tabs = []
    for status in (
        *_STATUS_ORDER,
        *sorted(set(by_status) - set(_STATUS_ORDER)),
    ):
        group = by_status.get(status)
        if not group:
            continue
        tabs.append(
            (
                str(status).capitalize(),
                [
                    D.Row(
                        str(r["id"]),
                        D.one_line(r["lesson"]) or f"lesson {r['id']}",
                        D.ACTION,
                        help=_STATUS_SAYS.get(str(status), ""),
                        tail=D.one_line(r["kind"] or ""),
                        page=lambda r=r: page(r),
                        words=D.one_line(r["trigger"] or ""),
                    )
                    for r in group
                ],
            )
        )
    if tabs:
        tabs[0][1].append(
            D.Row(
                "clear",
                "Forget every lesson",
                D.ACTION,
                help="Deletes every lesson in every status, so none is "
                "used or pinned. You are asked first.",
                tail="deletes them all",
                line=lambda _v: "/lessons clear",
                closes=True,
                words="clear all every reset",
                group="Every lesson",
            )
        )
    sub = f"{len(rows)} learned"
    try:
        h = d.lesson_health()
        if h.get("backfired"):
            sub += f" · {h['backfired']} backfired"
    except Exception:  # noqa: BLE001
        pass
    return D.Spec(
        "Lessons",
        tabs,
        subtitle=sub,
        placeholder="Search lessons…",
        about="What the agent learned from commands that broke.",
    )


@command(
    "remember",
    "/remember <text> — record something about you or this project",
    group="learning",
    prompt="something to record about you or this project",
    dialog=True,
)
def cmd_remember(app, arg: str = "") -> None:
    t, R = app.t, render
    import yvsai.commands as C

    if not arg.strip() and C.open_dialog(app, _remember_spec):
        return
    if not arg.strip():
        R.error("usage: /remember <text>", t)
        R.info("e.g. /remember I run tests with .venv/bin/python", t)
        return
    # Explicit, so it is trusted immediately. Falls back to the lessons
    # store only when the pages memory is unavailable.
    mem = getattr(app, "pages_mem", None)
    if mem is not None:
        r = mem.write("rule", "durable", arg.strip(), author=identity.whoami())
        mem.refresh_snapshot()
        R.ok(f"remembered as {r.slug}", t)
        return
    res = lessons.store.remember(arg.strip(), scope=app._scope)
    if res is None:
        R.error("nothing recorded", t)
        return
    R.ok("remembered", t)


def _remember_spec():
    """Bare `/remember` where somebody can type: the words are the point, so it
    is a field, and Enter sends `/remember <words>`."""
    from yvsai.ui import dialog as D

    return D.field_spec(
        "Remember",
        "Records something about you or this project as a memory page, "
        "in your own words. It is trusted at once.",
        D.Field(
            "What to remember",
            line=lambda text: f"/remember {text.strip()}",
            placeholder="e.g. I run tests with .venv/bin/python",
        ),
    )
