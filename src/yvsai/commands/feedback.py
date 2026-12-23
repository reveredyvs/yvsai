"""/feedback: a report to yvsai's developer, shown whole before it goes."""

from __future__ import annotations

import re
import threading

from yvsai.commands import command
from yvsai.ui import render

# The approval card's five answers, worded for a report. "this session" keeps
# no grant here: it is the answer that leaves the trace behind.
LABELS = {
    "once": "send",
    "session": "send without the trace",
    "always": "send",
    "always_tool": "send",
    "deny": "don't send",
}
_WHY = (
    "send this report to yvsai's developer — every word above leaves "
    "this machine; it gets a ticket number, and a reply shows in "
    "/feedback status"
)


@command(
    "feedback",
    "sends a report to yvsai's developer after showing you every word of it",
    group="system",
    verbs={
        "status": "lists your reports, what became of each and the "
        "conversation on it",
        "reply": "answers on one of your tickets in your own words: "
        "reply <ticket> <words>",
    },
    free=True,
    dialog=True,
)
def cmd_feedback(app, arg: str = "") -> None:
    said = (arg or "").strip()
    if not said:
        import yvsai.commands as C

        if C.open_dialog(app, _feedback_spec):
            return
    verb, _, rest = said.partition(" ")
    # `status` takes nothing after it, so "/feedback status bar flickers"
    # is a report about the status bar, not a listing.
    if verb.lower() == "status" and not rest.strip():
        _status(app)
        return
    # And `reply` is a verb only before a ticket number, or alone: the
    # "/feedback reply button does nothing" is a report about a button.
    if verb.lower() == "reply":
        number, _, words = rest.strip().partition(" ")
        m = _TICKET.fullmatch(number)
        if m or not number:
            _reply(app, int(m.group(1)) if m else 0, words.strip())
            return
    if not said:
        said = _ask_words(app)
        if not said:
            return
    _send(app, said)


def _as_verb(words: str) -> str:
    """Why these words, sent as `/feedback <words>`, would be read as a verb
    and not as a report or ""."""
    verb, _, rest = words.strip().partition(" ")
    if verb.lower() == "status" and not rest.strip():
        return (
            "Alone, “status” lists your reports. Say what about it, or "
            "use Your reports."
        )
    if verb.lower() == "reply":
        number = rest.strip().partition(" ")[0]
        if not number or _TICKET.fullmatch(number):
            return (
                "That reads as an answer on a ticket. Use Answer on a "
                "ticket, or say more."
            )
    return ""


def _feedback_spec():
    """`/feedback`'s rows: write a report, your reports, answer on one."""
    from yvsai.core import feedback
    from yvsai.core.report import consent
    from yvsai.ui import dialog as D

    try:
        kept = feedback.tickets()
    except Exception:  # noqa: BLE001
        kept = []
    try:
        sends = consent.allowed("feedback", "off")
    except Exception:  # noqa: BLE001
        sends = False

    def report(text: str) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError("Say what happened, and what you expected.")
        if why := _as_verb(body):
            raise ValueError(why)
        return body

    n = len(kept)
    rows = [
        D.Row(
            "report",
            "Write a report",
            D.TEXT,
            help="What happened and what you expected. The whole report is "
            "shown on the next card before anything leaves this machine.",
            line=lambda v: f"/feedback {v}",
            check=report,
            # A field to write in, not a value: no "
            show=lambda _v: "",
            closes=True,
            live=False,
            off="" if sends else "this build sends no feedback",
        ),
        D.Row(
            "status",
            "Your reports",
            D.ACTION,
            help="What became of each report you sent, and the "
            "conversation on it. Asks the server.",
            line=lambda _v: "/feedback status",
            closes=True,
            live=False,
        ),
        D.Row(
            "reply",
            "Answer on a ticket",
            D.ACTION,
            help="Your own words on one of your tickets, sent as you write "
            "them, keys taken out.",
            page=lambda: _tickets_page(kept),
            off="" if kept else "none sent from here yet",
        ),
    ]
    return D.Spec(
        "Feedback",
        [("", rows)],
        about="Reports go to yvsai's developer, each shown to you whole "
        "before it is sent.",
        subtitle=(
            f"{n} report{'' if n == 1 else 's'} sent from here"
            if n
            else "none sent from here yet"
        ),
    )


def _tickets_page(kept: list[dict]):
    """Your tickets, newest first, each a field for your answer on it."""
    from yvsai.ui import dialog as D

    def answer(text: str) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError("Write what to say, or Esc to say nothing.")
        return body

    rows = []
    for r in kept:
        n = int(r["ticket"])
        state = _state(r)
        first = D.one_line(r.get("first") or "") or "a report"
        rows.append(
            D.Row(
                f"ticket:{n}",
                f"#{n}",
                D.TEXT,
                help=f"{first} · {state}" if state else first,
                line=lambda v, n=n: f"/feedback reply {n} {v}",
                check=answer,
                show=lambda _v: "",
                closes=True,
                live=False,
                words=first,
            )
        )
    return D.Page(D.LIST, "Answer on a ticket", tabs=[("", rows)])


def _ask_words(app) -> str:
    t = app.t
    screen = getattr(app, "screen", None)
    ask = getattr(screen, "ask_question", None)
    if not callable(ask):
        render.info(
            "usage: /feedback <what happened> · /feedback status · "
            "/feedback reply <ticket> <what to say>",
            t,
        )
        return ""
    from yvsai.core.ask import Question

    try:
        answers = ask(
            Question(
                question="What happened, and what did you expect? The "
                "whole report is shown before anything is sent.",
                kind="text",
                header="feedback",
            )
        )
    except Exception:  # noqa: BLE001
        answers = None
    _, typed = (answers or [([], "")])[0]
    typed = str(typed or "").strip()
    if not typed:
        render.info("not sent — nothing was written", t)
    return typed


def _send(app, words: str) -> None:
    t = app.t
    from yvsai.core import feedback, trace
    from yvsai.core.report import consent
    from yvsai.tools import permissions

    if not consent.allowed("feedback", "off"):
        # A yes to a card whose send can only fail is a yes to nothing.
        render.info("not sent — this build sends no feedback", t)
        return
    screen = getattr(app, "screen", None)
    if screen is None:
        render.info(
            "not sent — no screen to show the report on; run /feedback "
            "in a terminal",
            t,
        )
        return
    try:
        report = feedback.compose(words, source="person", app=app)
    except ValueError as e:
        render.error(f"not sent — {e}", t)
        return
    why = _WHY
    before = feedback.already_sent(report)
    if before:
        why = (
            f"these words were sent as ticket #{before} from here; the "
            f"server keeps that ticket — {_WHY}"
        )
    choice = screen.ask_approval(report.text(), why, labels=dict(LABELS))
    if not permissions.approved(choice):
        render.info("not sent", t)
        return
    if choice == "session":
        report = report.without_trace()
    ticket, why_not = feedback.send_report(report)
    trace.event(
        "feedback_send",
        source="person",
        ok=ticket is not None,
        ticket=ticket.number if ticket else 0,
        duplicate=bool(ticket and ticket.duplicate),
        trace_="trace" in report.attachments,
    )
    if ticket is None:
        render.error(f"not sent — {why_not}", t)
        return
    render.ok(
        f"{feedback.said(ticket)} · /feedback status shows a reply when "
        "there is one",
        t,
    )


_TICKET = re.compile(r"#?([0-9]{1,18})")
_RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_REPLY_USAGE = (
    "usage: /feedback reply <ticket> <what to say> · /feedback status "
    "lists your tickets"
)


def _reply(app, number: int, words: str) -> None:
    """The user's words on ticket `number`, through `feedback.say`."""
    t = app.t
    from yvsai.core import feedback, trace
    from yvsai.core.report import consent

    if not number or not words:
        render.info(_REPLY_USAGE, t)
        return
    if not consent.allowed("say", "off"):
        render.info("not sent — this build sends no feedback", t)
        return
    ok, why = feedback.say(number, words)
    trace.event("feedback_say", ok=ok, ticket=number)
    if not ok:
        render.error(f"not sent — {why}", t)
        return
    render.ok(
        f"answered on ticket #{number} · /feedback status shows the thread",
        t,
    )


def _fixed(fixed_in) -> str:
    """How a fix is said: its version, `/update` named only where that is newer
    than this copy, and that this copy has it where it is not."""
    from yvsai import __version__
    from yvsai.core import update

    if not fixed_in:
        return "fixed"
    if update.newer(fixed_in, __version__):
        return f"fixed in {fixed_in} · /update"
    if _RELEASE.fullmatch(__version__):
        return f"fixed in {fixed_in} · this copy has it"
    return f"fixed in {fixed_in}"


def _state(r: dict) -> str:
    """A ticket's status in this program's words, or "" for open, which every
    ticket is until somebody says otherwise."""
    st = r.get("status")
    if st == "fixed":
        return _fixed(r.get("fixed_in"))
    if st == "need-info":
        return (
            "needs more from you — /feedback reply "
            f"{r['ticket']} <what to say>"
        )
    if st == "wont-fix":
        return "will not be fixed"
    return ""


def row_text(news: dict) -> str:
    """The rail row for what is untold (`feedback.tell`)."""
    n = news["ticket"]
    if news.get("kind") == "fixed":
        return f"ticket #{n} is {_fixed(news.get('fixed_in'))}"
    return f"ticket #{n}: a new answer · /feedback status"


def _wrapped(text: str, room: int, indent: int) -> list[str]:
    """A word wider than the room is cut where its cells run out."""
    from yvsai.ui.render import visible_len

    width = max(1, room - indent)
    out: list[str] = []
    cur, used = "", 0
    for word in text.split():
        w = visible_len(word)
        while w > width:
            if cur:
                out.append(cur)
                cur, used = "", 0
            piece, cells = "", 0
            for ch in word:
                c = visible_len(ch)
                if piece and cells + c > width:
                    break
                piece, cells = piece + ch, cells + c
            out.append(piece)
            word = word[len(piece) :]
            w = visible_len(word)
        if not word:
            continue
        if cur and used + 1 + w > width:
            out.append(cur)
            cur, used = "", 0
        cur, used = (f"{cur} {word}", used + 1 + w) if cur else (word, w)
    if cur:
        out.append(cur)
    return [" " * indent + ln for ln in out] or [""]


def _said(r: dict, stopped: bool) -> str:
    """One ticket in a line, for a session with no screen: its state in this
    program's words, never a message."""
    if r["unreadable"]:
        return "the server no longer knows it"
    ours = any(m["from"] == "us" for m in r["messages"])
    if r["silent"] and not ours:
        return "not heard — stopped" if stopped else "did not answer"
    words = "has a reply" if ours else "no reply yet"
    state = _state(r)
    return f"{words} · {state}" if state else words


def _status(app) -> None:
    import yvsai.commands as C
    from yvsai.core import feedback, fetching
    from yvsai.core.agentboard import clean

    t = app.t
    # One wall for every ticket, and Esc reaches it: the flag `abort_live`
    # sets, which `_submit` clears for the next line.
    rows = feedback.replies(stop=fetching.stopped)
    stopped = fetching.stopped()
    screen = getattr(app, "screen", None)
    if screen is None:
        # Printed lines are recorded for the model as the user's own
        # message, so a message's text is never one of them.
        if not rows:
            render.info("no reports sent from this install yet", t)
        for r in rows:
            render.info(f"#{r['ticket']} {_said(r, stopped)}", t)
        if any(r["messages"] for r in rows):
            render.info("open /feedback status in a terminal to read it", t)
        return
    try:
        room = max(20, int(screen.width()) - 2 * screen.ASIDE_INSET - 4)
    except Exception:  # noqa: BLE001
        room = 76
    lines: list[str] = []
    for r in rows:
        mark = "● new  " if r["new"] else "       "
        lines.append(
            f"{mark}#{r['ticket']}  {clean(r['sent'])}  {clean(r['first'])}"
        )
        if r["unreadable"]:
            lines.append("         the server no longer knows this ticket")
            lines.append("")
            continue
        state = _state(r)
        if state:
            lines.extend(_wrapped(state, room, 9))
        # Oldest first, each under its side: `yvsai` for ours, `you`
        # for the user's.
        for m in r["messages"]:
            side = "yvsai" if m["from"] == "us" else "you"
            when = clean(m.get("at") or "")
            lines.append(f"         {side}{' · ' + when if when else ''}:")
            for ln in clean(m["body"], one_line=False).splitlines():
                lines.extend(_wrapped(ln, room, 11))
        if r["silent"]:
            lines.append(
                "         not heard — stopped before it answered"
                if stopped
                else "         did not answer in time — /feedback status "
                "asks again"
            )
        elif not r["messages"]:
            lines.append("         no reply yet")
        lines.append("")
    if not lines:
        lines = [
            "No reports sent from this install yet.",
            "",
            "/feedback <what happened> shows you the whole report first.",
        ]
    else:
        lines.append(
            "/feedback reply <ticket> <what to say> answers on one of them."
        )
    screen.show_aside(
        "feedback", "\n".join(lines), rows=C.PANEL_ROWS, wrap=False
    )
    feedback.mark_seen([r["ticket"] for r in rows])


_rows_lock = threading.Lock()


def _queue(app, number: int) -> None:
    with _rows_lock:
        rows = app._feedback_rows
        if number not in rows:
            rows.append(number)


def start_check(app) -> None:
    """The day's ask for every ticket that can still change, on a thread of its
    own."""
    from yvsai.core import feedback
    from yvsai.core.report import consent

    app._feedback_rows = getattr(app, "_feedback_rows", None) or []

    try:
        for n in feedback.untold():
            _queue(app, n["ticket"])
    except Exception:  # noqa: BLE001
        pass
    try:
        if not consent.allowed("thread", "off") or not feedback.due():
            return
    except Exception:  # noqa: BLE001
        return

    def work() -> None:
        try:
            feedback.check_daily()
            for n in feedback.untold():
                _queue(app, n["ticket"])
        except Exception:  # noqa: BLE001
            return

    threading.Thread(target=work, daemon=True, name="feedback-replies").start()


def drain_rows(app) -> None:
    """The waiting rows, each drawn once."""
    from yvsai.core import feedback

    rows = getattr(app, "_feedback_rows", None) or []
    while True:
        with _rows_lock:
            if not rows:
                return
            number = rows.pop(0)
        try:
            news = feedback.tell(number)
        except Exception:  # noqa: BLE001
            news = None
        if news:
            render.notice_row("Feedback", row_text(news), app.t)
