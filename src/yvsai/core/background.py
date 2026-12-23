"""Background work announcing itself."""

from __future__ import annotations

from pathlib import Path

import threading
import time as _time

from yvsai.core import trace
from yvsai.core.client import Message
from yvsai.core.harness import (
    cron_notice,
    human_elapsed,
    job_notice,
    watch_notice,
)
from yvsai.ui import render, toasts


def job_panel_rows(app) -> list[tuple[int, str]]:
    """Rows for the panel Down opens, newest first."""
    try:
        from yvsai.tools import jobs as J

        out = []
        for j in reversed(
            [x for x in J.all_jobs() if J.belongs_here(x)][-30:]
        ):
            state = (
                "running"
                if j.finished is None
                else f"exit {j.exit}"
                if j.exit is not None
                else "finished"
            )
            mark = "◍" if j.finished is None else "✗" if j.exit else "⧫"
            # What the model asked to be woken at, beside the job
            # it is watching (`job_watch`).
            watch = J.watch_said(j.id)
            watch = f"  · watch {watch}" if watch else ""
            out.append(
                (j.id, f" {mark} {j.id:>3}  {state:<10} {j.command}{watch}")
            )
        return out
    except Exception:  # noqa: BLE001
        return []


def watch_jobs(app) -> None:
    """Poll for finished jobs, but only while there are any."""
    if app._job_watch is not None and app._job_watch.is_alive():
        return

    def loop() -> None:
        from yvsai.tools import jobs as jobs_mod

        while True:
            _time.sleep(1.5)
            try:
                finished = jobs_mod.all_jobs()
            except Exception:  # noqa: BLE001
                return
            # This conversation's jobs only. take_finished()
            # announces nothing outside it
            pending = [
                j
                for j in finished
                if j.finished is not None
                and not j.announced
                and not j.killed
                and jobs_mod.belongs_here(j)
            ]
            if pending:
                app._schedule(lambda: check_jobs(app))
            try:
                fired = jobs_mod.poll_watches() if jobs_mod.watching() else []
            except Exception:  # noqa: BLE001
                fired = []
            if fired:
                app._schedule(lambda f=fired: tell_watches(app, f))
            if not jobs_mod.running() and not pending:
                return
            if app.screen is not None:
                app.screen.invalidate()  # keep the elapsed counter moving

    app._job_watch = threading.Thread(target=loop, name="jobs", daemon=True)
    app._job_watch.start()


def tell_watches(app, fired) -> None:
    """Say what the model's watches on running jobs fired on, and wake it."""
    told = False
    for f in fired or ():
        try:
            notice = watch_notice(
                job_id=f.job,
                command=f.command,
                reason=f.reason,
                lines=f.lines,
                skipped=f.skipped,
                ended=f.ended,
                log=f.log,
            )
            render.tool_block(
                "Watch",
                f"{f.title or f'job {f.job}'} · {f.reason}",
                "\n".join(f.lines),
                app.t,
                ok=True,
                max_lines=6,
                report=True,
            )
            app._remember_turn(Message("user", notice))
            trace.event(
                "job_watch",
                job=f.job,
                lines=len(f.lines),
                ended=bool(f.ended),
            )
            told = True
        except Exception:  # noqa: BLE001
            continue
    if told and app._worker is None:
        app._schedule(lambda: app._submit("\x00jobs"))


def check_jobs(app) -> None:
    """Announce any background job that has just finished, once."""
    from yvsai.tools import jobs as jobs_mod

    try:
        done = jobs_mod.take_finished()
    except Exception:  # noqa: BLE001
        return
    for j in done:
        st = jobs_mod.status(j.id)
        output = jobs_mod.output(j.id)
        notice = job_notice(
            job_id=j.id,
            command=j.command,
            exit=st["exit"],
            elapsed=st["elapsed"],
            log=st["log"],
            output=output,
        )
        # The model gets the wrapped notice; the screen gets the output
        # plain. The notice now carries the output inside an
        # `<untrusted_data_…>` envelope.
        render.tool_block(
            "Job",
            f"{j.id} · {j.command}",
            (output or "").strip(),
            app.t,
            ok=st["exit"] == 0,
            elapsed=human_elapsed(st["elapsed"]),
            max_lines=6,
            report=True,
        )
        app._remember_turn(Message("user", notice))
        # And in the corner, for somebody looking at the composer: the
        # row above is the record, this only adds to it.
        ok = st["exit"] == 0
        toasts.say(
            app,
            "✓" if ok else "✗",
            "job finished" if ok else "job failed",
            [
                f"{j.command} · exit {st['exit']} · "
                f"{human_elapsed(st['elapsed'])}"
            ],
            tone="ok" if ok else "bad",
        )
        try:
            from yvsai.core.telegram import glue as tgglue

            tgglue.job_said(
                app,
                job_id=j.id,
                command=j.command,
                exit=st["exit"],
                elapsed=st["elapsed"],
                output=output,
            )
        except Exception:  # noqa: BLE001
            pass
    if done:
        side = getattr(getattr(app, "screen", None), "side", None)
        if side is not None:
            try:
                side.refresh(app)
            except Exception:  # noqa: BLE001
                pass
    if done and app._worker is None:
        app._schedule(lambda: app._submit("\x00jobs"))


def watch_workflows(app) -> None:
    """A workflow the model starts runs in the background here, and its result
    is a turn of its own."""
    from yvsai.core import workflow_runs

    workflow_runs.BACKGROUND = True
    workflow_runs.on_finished = lambda _run: app._schedule(
        lambda: check_workflows(app)
    )
    workflow_runs.on_change = lambda: _side_soon(app)


# How long a run's moves are gathered before the side column reads the registry
# again
SIDE_SETTLE = 0.5
_side_lock = threading.Lock()
_side_due = False


def _side_soon(app) -> None:
    """One timer while a run moves and none while it does not, so an idle
    session runs nothing."""
    global _side_due
    with _side_lock:
        if _side_due:
            return
        _side_due = True

    def fire() -> None:
        global _side_due
        with _side_lock:
            _side_due = False
        app._side_refresh()

    t = threading.Timer(SIDE_SETTLE, lambda: app._schedule(fire))
    t.daemon = True
    t.start()


def check_workflows(app) -> None:
    from yvsai.core import workflow_runs
    from yvsai.core.harness import workflow_notice

    if getattr(app, "_worker", None) is not None:
        t = threading.Timer(
            2.0, lambda: app._schedule(lambda: check_workflows(app))
        )
        t.daemon = True
        t.start()
        return
    try:
        done = workflow_runs.take_finished()
    except Exception:  # noqa: BLE001
        return
    for run in done:
        elapsed = (run.ended or _time.time()) - run.started
        notice = workflow_notice(
            run_id=run.id,
            name=run.name,
            state=run.state,
            elapsed=elapsed,
            result=run.result,
            by=getattr(run, "by", "model"),
        )
        ok = run.state == "done"
        try:
            render.tool_block(
                "Flow",
                f"{run.name} · run {run.id}",
                run.result.split("\n", 1)[0],
                app.t,
                ok=ok,
                elapsed=human_elapsed(elapsed),
                max_lines=4,
                report=True,
            )
        except Exception:  # noqa: BLE001
            pass
        app._remember_turn(Message("user", notice))
        try:
            toasts.say(
                app,
                "✓" if ok else "✗",
                "workflow finished" if ok else f"workflow {run.state}",
                [f"{run.name} · {human_elapsed(elapsed)}"],
                tone="ok" if ok else "bad",
            )
        except Exception:  # noqa: BLE001
            pass
    if done and app._worker is None:
        app._schedule(lambda: app._submit("\x00jobs"))


def check_peer_memory(app) -> None:
    from yvsai.core import memory_watch

    mem = getattr(app, "pages_mem", None)
    if mem is None:
        return
    told = getattr(app, "_memory_told", None)
    if told is None:
        told = app._memory_told = set()
    try:
        fresh = memory_watch.peer_pages(mem, told)
    except Exception:  # noqa: BLE001
        return
    if not fresh:
        return
    said_all = []
    for i, f in enumerate(fresh):
        page = mem.read(f.slug)
        said = _pages_headline(page)
        verb = "replaced" if f.updated else "saved"
        said_all.append(f"{f.author} {verb} {f.slug} — {said}")
        if i < memory_watch.NOTICE_CAP:
            toasts.say(
                app,
                "✎",
                f"{f.author} {verb} a page",
                [f.slug, said],
                key=f"memory:{f.author}",
            )
    if len(fresh) == 1:
        f = fresh[0]
        head = f"{f.author} {'replaced' if f.updated else 'saved'} {f.slug}"
    else:
        head = f"{_who(f.author for f in fresh)} · {len(fresh)} pages"
    _peer_row(app, "Memory", "✎", head, said_all if len(fresh) > 1 else [])
    told.update(f.mark for f in fresh)
    memory_watch.trace_arrival(len(fresh), "screen")


def _who(names) -> str:
    from yvsai.ui import fog

    seen: list[str] = []
    for n in names:
        if str(n) not in seen:
            seen.append(str(n))
    return fog.names(seen, show=2)


def _peer_row(
    app,
    verb: str,
    mark: str,
    head: str,
    lines: list[str],
    tail: str = "told next turn",
) -> None:
    """A batch of what a peer did, as one row with each item behind it."""
    render.result_row(verb, head, app.t, tail=tail, mark=mark, lines=lines)


def check_peer_edits(app, cwd: str) -> int:
    from yvsai.core import roster

    told = getattr(app, "_peer_edits_told", None)
    if told is None:
        told = app._peer_edits_told = set()
    try:
        rows = roster.peer_edits(
            cwd,
            roster.my_owner(),
            since=float(getattr(app, "_started_at", 0.0) or 0.0),
            seen=told,
        )
    except Exception:  # noqa: BLE001
        return 0
    if not rows:
        return 0
    said = []
    for r in rows:
        path = str(r.get("path", ""))
        try:
            shown = str(Path(path).relative_to(cwd))
        except ValueError:
            shown = path
        said.append(f"{r.get('who', '?')} {r.get('verb', 'wrote')} {shown}")
    if len(rows) == 1:
        head = said[0]
    else:
        head = f"{_who(r.get('who', '?') for r in rows)} · {len(rows)} files"
    _peer_row(app, "Edits", "⌾", head, said if len(rows) > 1 else [])
    told.update(str(r.get("id")) for r in rows)
    return len(rows)


def check_peer_messages(app) -> str:
    import os as _os

    from yvsai.core import roster

    row = roster.mine()
    if row is None:
        return ""
    drawn = getattr(app, "_peer_msg_told", None)
    if drawn is None:
        drawn = app._peer_msg_told = set()
    try:
        waiting = roster.peek_messages(row.name, _os.getcwd())
    except Exception:  # noqa: BLE001
        return ""
    fresh = [m for m in waiting if m.get("id") not in drawn]
    if not fresh:
        return ""
    last = ""
    whole = [
        f"{m.get('from', '?')}: {' '.join(str(m.get('text', '')).split())}"
        for m in fresh
    ]
    # The words are always behind the row, a message being cut there; one
    # message keeps its opening words on the row itself.
    head = (
        whole[0]
        if len(fresh) == 1
        else f"{_who(m.get('from', '?') for m in fresh)} · "
        f"{len(fresh)} messages"
    )
    _peer_row(app, "Message", "⌾", head, whole, tail="model is told")
    for m in fresh[: roster.BLOCK_ROWS]:
        who = str(m.get("from", "?"))
        toasts.say(
            app,
            "⌾",
            who,
            [str(m.get("text", ""))],
            tone="peer",
            stays=True,
            key=f"peer:{who}",
            peer=who,
        )
        last = who
    drawn.update(m.get("id") for m in fresh)
    # Woken, not left for whenever somebody types. A page a peer saved is
    # worth knowing and not worth taking the keyboard for.
    if app._worker is None and roster.started(row):
        app._schedule(lambda: app._submit("\x00peer"))
    return last


def install_wake(app) -> bool:
    """Take SIGUSR1 as "a peer left you a message"."""
    import signal
    import threading

    if threading.current_thread() is not threading.main_thread():
        return False

    def _woken(_sig, _frame) -> None:
        # Never raise out of a signal handler: it lands in whatever the
        # main thread happened to be doing.
        try:
            app._schedule(lambda: check_peer_messages(app))
        except Exception:  # noqa: BLE001
            pass

    try:
        signal.signal(signal.SIGUSR1, _woken)
    except (ValueError, OSError):
        return False
    return True


def _pages_headline(page) -> str:
    from yvsai.store.pages import headline

    return headline(page.body) if page is not None else ""


def cron_changed(app, kind: str, name: str, detail: str) -> None:
    """A task was created, edited or deleted."""
    # Named, every one: `.get(kind, "removed")` announced an installed
    # timer as the task removed.
    verb = {
        "create": "scheduled",
        "edit": "rescheduled",
        "keep": "kept",
        "install": "timer installed for",
    }.get(kind, "removed")
    render.info(f"{verb} {name} · {detail}", app.t)
    if app.cron is not None:
        app.cron.start()


def check_cron(app) -> None:
    """Show any scheduled run that has just finished, once."""
    if app.cron is None:
        return
    try:
        done = app.cron.take_finished()
    except Exception:  # noqa: BLE001
        return
    for row in done:
        notice = cron_notice(
            task=row.get("task", ""),
            kind=row.get("kind", ""),
            detail=row.get("detail", ""),
            log=row.get("log", ""),
            data=row.get("data", ""),
        )
        render.tool_block(
            "Task",
            f"{row.get('task', '')} · {row.get('kind', '')}",
            notice,
            app.t,
            ok=row.get("kind") != "failed",
            max_lines=6,
            report=True,
        )
        app._remember_turn(Message("user", notice))
        failed = row.get("kind") == "failed"
        toasts.say(
            app,
            "◷",
            "scheduled run failed" if failed else "scheduled run",
            [f"{row.get('task', '')} · {row.get('kind', '')}"],
            tone="bad" if failed else "note",
        )
    from yvsai.core import roster

    from yvsai.core.harness import CRON_RESULTS

    # A RESULT wakes it.
    result = any(row.get("kind") in CRON_RESULTS for row in done)
    if result and app._worker is None and roster.started(roster.mine()):
        app._schedule(lambda: app._submit("\x00jobs"))


UNHEARD_AT_ONCE = 5


def check_unheard(app, now: float | None = None) -> int:
    """Returns how many."""
    from yvsai.core import harness, roster
    from yvsai.core.cron import tick
    from yvsai.store import cron as store

    if getattr(app, "screen", None) is None or getattr(
        app, "_is_child", False
    ):
        return 0
    now = _time.time() if now is None else now
    grace = 2 * tick.INTERVAL
    ready = []
    for e in store.unheard():
        age = now - _posted(e)
        if age < grace:
            try:
                if _told_there(e, roster.live(str(e.get("folder") or ""))):
                    continue
            except Exception:  # noqa: BLE001
                pass
        ready.append(e)
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in ready:
        groups.setdefault(
            (str(e.get("scope")), str(e.get("task"))), []
        ).append(e)
    got = []
    for runs in list(groups.values())[:UNHEARD_AT_ONCE]:
        taken = [t for e in runs if (t := store.claim_unheard(e)) is not None]
        if not taken:
            continue
        taken.sort(key=_posted)
        latest = dict(taken[-1])
        if len(taken) > 1:
            latest["_earlier"] = _earlier(taken[:-1])
        got.append(latest)
    if not got:
        return 0
    waiting = max(0, len(groups) - UNHEARD_AT_ONCE)
    note = harness.unheard_note(got, waiting=waiting, now=now)
    n = len(got)
    render.tool_block(
        "Task",
        f"{n} run{'s' if n != 1 else ''} nobody was told about",
        note,
        app.t,
        ok=all((e.get("row") or {}).get("result") != "failed" for e in got),
        # Behind the row, two lines a run: without a view a done row
        # opened onto nothing, which is what `check_cron`'s still does.
        view={"kind": "text", "items": _unheard_rows(got, now)},
        report=True,
    )
    app._remember_turn(Message("user", note))
    trace.event(
        "cron_unheard",
        told=[str(e.get("task", "")) for e in got],
        waiting=waiting,
    )
    return n


def peek_unheard(app) -> int:
    """At boot: say runs are waiting to be told, and take none."""
    from yvsai.store import cron as store

    if getattr(app, "screen", None) is None or getattr(
        app, "_is_child", False
    ):
        return 0
    n = len(store.unheard())
    if n:
        render.info(
            f"{n} scheduled run{'s' if n != 1 else ''} finished with no "
            f"terminal told — your next message brings "
            f"{'them' if n != 1 else 'it'} in",
            app.t,
        )
    return n


def _unheard_rows(entries: list[dict], now: float) -> list[str]:
    """The model's summary is the answer; this is for the person who clicks
    before it lands."""
    from yvsai.core import harness

    rows = []
    for e in entries:
        row = e.get("row") if isinstance(e.get("row"), dict) else {}
        event = str(row.get("event") or "")
        how = row.get("result") or "changed" if event == "concluded" else event
        calls = harness._count(row.get("calls"))
        head = [
            str(e.get("task", "")),
            str(row.get("cwd") or e.get("folder", "")),
            str(how),
        ]
        if at := harness._num(row.get("at")):
            head.append(harness._ago(now - at))
        if calls is not None:
            head.append(f"{calls} call{'s' if calls != 1 else ''}")
        if earlier := e.get("_earlier"):
            head.append(f"+{int(earlier.get('count') or 0)} earlier")
        rows.append(" · ".join(head))
        said = row.get("error") or row.get("summary") or row.get("ran") or ""
        if said:
            # One row: a traceback's lines would each be a body
            # item.
            rows.append("  " + " ".join(str(said).split())[:300])
    return rows


def _earlier(entries: list[dict]) -> dict:
    how: dict[str, int] = {}
    for e in entries:
        row = e.get("row") if isinstance(e.get("row"), dict) else {}
        event = str(row.get("event") or "")
        word = (
            str(row.get("result") or "changed")
            if event == "concluded"
            else event
        )
        how[word] = how.get(word, 0) + 1
    first = min((_posted(e) for e in entries), default=0.0)
    return {"count": len(entries), "how": how, "since": first}


def _told_there(entry: dict, rows) -> bool:
    """Will a terminal in the run's folder tell it on its own clock?"""
    from yvsai.core import roster

    posted = _posted(entry)
    return any(
        isinstance(r, roster.Row)
        and not roster.is_mine(r)
        and r.kind == "terminal"
        and roster.started(r)
        and r.started < posted
        for r in rows or ()
    )


def _posted(entry: dict) -> float:
    try:
        return float(entry.get("posted") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def on_background(app) -> None:
    """Ctrl-B."""
    from yvsai.tools.agent import AgentWait
    from yvsai.tools.builtin import Command

    if AgentWait.waiting():
        # A wait is a foreground thing too. Ctrl-B ends it and the
        # children keep running.
        AgentWait.detach()
        render.info("wait detached — reports arrive as messages", app.t)
        trace.event("background_requested", what="wait")
        return
    if Command._running is None:
        render.info("nothing running to background", app.t)
        return
    Command.request_background()
    trace.event("background_requested")


def bash_progress(app, line: str) -> None:
    """Show a running command's last line on the spinner."""
    sp = app._activity
    if sp is None:
        return
    text = line.strip()
    if len(text) > 60:
        text = text[:57] + "…"
    sp.label = f"Bash · {text}" if text else "Bash"
