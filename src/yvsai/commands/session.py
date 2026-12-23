"""Session commands."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.core import imaging
from yvsai.ui import render
from pathlib import Path
from yvsai.backend import providers as prov
from yvsai.core import compaction as comp
from yvsai.core import loopdriver
from yvsai.core import fitting
from yvsai.core import snapshots
from yvsai.mcp.manager import manager as mcp_manager
from yvsai.store import skills
from yvsai.store import settings as store
from yvsai.store.db import db
from yvsai.tools.registry import registry


def reset_for_new(app) -> bool:
    """Everything that belonged to the conversation just ended."""
    from yvsai.core import plugin_hooks

    plugin_hooks.session_end(app, "clear")
    from yvsai.core import side_facts

    side_facts.reset()
    _leave_workflows(app)
    # The agents belonged to it too.
    try:
        from yvsai.core import agents as _ag

        if (me := _ag.me()) is not None:
            _ag.kill_children(me.id)
            _ag.take_inbox(me.id)
            from yvsai.core import worktree

            app._worktrees_left = worktree.untold(me.id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.tools import jobs as _jobs

        _jobs.kill_session(app._session_id)
    except Exception:  # noqa: BLE001
        pass
    if getattr(app, "todo", None) is not None:
        app.todo.clear()  # the plan belonged to the conversation too
    if getattr(app, "_nudge_run", None) is not None:
        app._nudge_run.clear()
        app._nudge_fired.clear()
    if getattr(app, "_nudge_held", None):
        app._nudge_held = ""
    if getattr(app, "_tools_suggested", None) is not None:
        app._tools_suggested.clear()
    if getattr(app, "_signin_told", None) is not None:
        app._signin_told.clear()
    from yvsai.core.security import deliver

    deliver.reset(app)
    # The loop belonged to it too. Ends it and puts any scoped yolo back.
    if getattr(app, "loop", None) is not None and app.loop.active:
        loopdriver.finish(app, "new conversation")
    # A cold point: re-freeze the memory snapshot so a fact learned in the
    # conversation just cleared reaches the fresh prompt.
    if getattr(app, "pages_mem", None) is not None:
        app.pages_mem.refresh_snapshot()
    from yvsai.core import projectdoc

    projectdoc.refresh()
    # And the workflows switch's ultrawork line, frozen between cold
    # points: the next prompt takes the switch as it stands.
    app._workflows_frozen = None
    app._workflows_told = None
    from yvsai.mcp.manager import manager as _mcp
    from yvsai.tools.registry import registry as _reg

    if _reg.settle():
        _mcp.invalidate()
    # And the output style, for the same reason: a file edited since the
    # pick reaches the prompt here and at no turn in between.
    from yvsai.store import output_styles

    output_styles.refresh(getattr(app, "settings", None))
    try:
        from yvsai.store.plugins import update as _plugin_update

        _plugin_update.reload_if_owed(app)
    except Exception:  # noqa: BLE001
        pass
    from yvsai.store import skills as _skills

    _skills.index.refresh_snapshot()
    app._screen_aside = None
    try:
        from yvsai.core.screen import private as _screen

        stopped = _screen.stop_current()
    except Exception:  # noqa: BLE001
        stopped = False
    try:
        from yvsai.core.screen import private as _screen

        app._screen_aside = _screen.set_aside()
    except Exception as e:  # noqa: BLE001
        app._screen_aside = _aside_unknown(e)
    app.history.clear()
    app.transcript.clear()
    app._session_id = None
    # A fresh conversation has looked at no screen. The one just left keeps
    # its mark on its own row, and on the autosave of it.
    app._screened = False
    app._screened_on_row = False
    from yvsai.core.screen import consent

    consent.reset()
    from yvsai.tools.feedback_tool import forget_prepared

    forget_prepared()
    from yvsai.tools import skin_tool

    skin_tool.forget_prepared()
    app._ctx_warned = False
    # A new conversation deserves a new name.
    app._titles_written = 0
    getattr(app, "_titled", lambda _t: None)("")
    app._last_prompt_tokens = 0
    app._measured_at = 0
    app._last_tool = ""
    app._last_tool_view = ""
    if getattr(app, "screen", None) is not None:
        app.screen.invalidate()
    # And a plugin's SessionStart for the one beginning, its context owed
    # to the first turn of it
    app._plugin_owed = []
    plugin_hooks.session_start(app, "clear")
    return stopped


def _leave_workflows(app) -> None:
    """The workflow runs of the conversation being left: stopped where running,
    the list cleared (`workflow_runs.leave`), and nothing owed about them to
    the next one."""
    app._workflows_back = []
    try:
        from yvsai.core import workflow_runs

        workflow_runs.leave()
    except Exception:  # noqa: BLE001
        pass


def _bring_back_workflows(app, sid) -> None:
    """The runs of the conversation just resumed, back in the list as ended
    ones (`workflow_runs.restore`)."""
    try:
        from yvsai.core import workflow_runs

        back = workflow_runs.restore(sid)
    except Exception:  # noqa: BLE001
        back = []
    app._workflows_back = list(back)
    if not back:
        return
    named = ", ".join(
        f"{r.id} {workflow_runs.plain(r.name)}".strip() for r in back[:4]
    )
    more = f" and {len(back) - 4} more" if len(back) > 4 else ""
    render.info(
        f"{'a workflow run' if len(back) == 1 else 'workflow runs'} of this "
        f"conversation did not finish: {named}{more} — /workflows resumes "
        f"{'it' if len(back) == 1 else 'one'}",
        app.t,
    )


def _aside_unknown(e: Exception) -> str:
    """What is said when moving the screen's pictures raised something
    `set_aside()` does not answer itself: not known to have moved, so said as
    still in reach rather than as gone."""
    return (
        "could not move the private screen's pictures and logs from the "
        f"conversation just left ({type(e).__name__}): they may still be "
        "where the next conversation can read them"
    )


def say_screen_left(app, stopped: bool) -> None:
    from yvsai.core.screen import private as _screen

    if stopped:
        render.info(_screen.ENDED_WITH_CONVERSATION, app.t)
    aside = getattr(app, "_screen_aside", None)
    if aside:
        render.info(aside, app.t)
    for line in getattr(app, "_worktrees_left", None) or []:
        render.info(line, app.t)
    app._worktrees_left = []


@command(
    "new",
    "clear the conversation and start a fresh one in this folder",
    group="session",
)
def cmd_new(app, arg: str = ""):
    t, R = app.t, render
    name = ""
    sid = getattr(app, "_session_id", None)
    kept = store.title_of(sid) if sid is not None else ""
    if app.history and kept:
        name = kept
    elif app.history:
        name = store.autosave(
            app.history,
            app.settings,
            app.model.name if app.model else "",
            screened=getattr(app, "_screened", False),
        )
    stopped = reset_for_new(app)
    # The banner, not a line of text: /new empties the terminal, and a new
    # conversation differs from a new session in nothing else
    paint = getattr(app, "paint_banner", None)
    if paint is not None:
        paint()
    # The user's programs just closed, and the screen's pictures moved;
    # they should not have to guess why or where.
    say_screen_left(app, stopped)
    if name:
        # After the clear, not before.
        R.ok(f"saved as {name}", t)


def _rewind_points(app) -> list[Item]:
    """Everything you said this session, newest last."""
    from yvsai.core import rewind

    out = []
    for pt in rewind.points(getattr(app, "history", []) or []):
        out.append(Item(str(pt.n), label=pt.label(), hint="rewind to here"))
    return out


def _when(at) -> str:
    """A prompt's time as the picker shows it: the clock today, the day before
    that."""
    if not at:
        return ""
    import time

    try:
        then = time.localtime(float(at))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    if then[:3] == time.localtime()[:3]:
        return time.strftime("%H:%M", then)
    return time.strftime("%d %b", then)


def _sent_at(app, history: list) -> dict[int, float]:
    """When each message the user sent was sent, by history index."""
    out: dict[int, float] = {}
    users = [i for i, m in enumerate(history) if m.role == "user"]
    for i in users:
        if getattr(history[i], "at", None):
            out[i] = history[i].at
    sid = getattr(app, "_session_id", None)
    if sid is None or len(out) == len(users):
        return out
    try:
        rows = [r for r in db().load_messages(int(sid)) if r["role"] == "user"]
    except Exception:  # noqa: BLE001
        return out
    j = 0
    for i in users:
        # Looked for ahead and not committed to: a message with no row
        # of its own must not carry the walk past every row after it.
        k = next(
            (
                k
                for k in range(j, len(rows))
                if rows[k]["content"] == history[i].content
            ),
            None,
        )
        if k is None:
            continue
        if i not in out and rows[k].get("created"):
            out[i] = rows[k]["created"]
            try:
                history[i].at = out[i]
            except AttributeError:
                pass
        j = k + 1
    return out


def rewind_rows(app) -> list[dict]:
    """The prompts Esc Esc offers to rewind to, oldest first."""
    from yvsai.core import rewind

    history = getattr(app, "history", []) or []
    pts = rewind.points(history)
    sid = getattr(app, "_session_id", None)
    if rewind.compacted(history):
        files = dict.fromkeys((pt.n for pt in pts), None)
    elif sid is None:
        files = dict.fromkeys((pt.n for pt in pts), 0)
    else:
        files = snapshots.written_since(sid, [pt.n for pt in pts])
    sent = _sent_at(app, history)
    return [
        {
            "n": pt.n,
            "when": _when(sent.get(pt.index)),
            "text": pt.text,
            "files": files.get(pt.n, 0),
        }
        for pt in pts
    ]


@command(
    "rewind",
    "go back to your Nth message, dropping everything after — /rewind N [msg | code | both]",
    group="session",
    choices=_rewind_points,
    free=True,
    view=True,
    redraws=True,
    dialog=True,
)
def cmd_rewind(app, arg: str = ""):
    """Take the conversation, the files it wrote, or both, back to a message."""
    t, R = app.t, render
    from yvsai.core import rewind

    pts = rewind.points(app.history)
    n, want = rewind.parse_arg(arg)
    if not n:
        if not pts:
            R.info("nothing to rewind to yet", t)
            return
        import yvsai.commands as C

        if not arg.strip():
            from yvsai.ui import rewind_pick

            if C.open_dialog(app, lambda: rewind_pick.spec(rewind_rows(app))):
                return
        lines = [f"  {pt.label()}" for pt in pts]
        lines += [
            "",
            "  /rewind N goes back to just before that message",
            "  add 'code', 'msg' or 'both' to skip the question",
        ]
        # No pick. Rewinding drops every message after the one chosen
        # and can rewrite files with it.
        C.show_panel(app, "rewind points", lines)
        return
    if want == "?":
        R.error("usage: /rewind N [msg | code | both]", t)
        return
    kept, text = rewind.cut(app.history, n)
    if not text:
        R.error(f"no message {n} — there are {len(pts)}", t)
        return

    sid = app._session_id
    # After a compaction the journal names prompts by numbers the history
    # no longer has, so a restore would reach the wrong state.
    compacted = rewind.compacted(app.history)
    has_files = bool(
        sid is not None and not compacted and snapshots.has_changes(sid, n)
    )
    if not want:
        want = _ask_rewind(app, n, has_files)
        if not want:
            R.info("left as it is — nothing was changed", t)
            return
    do_talk, do_files = rewind.plan_for(want)
    # Said after the redraw below, which clears the transcript.
    refused = (
        "files are not put back after a compaction — the snapshots are "
        "numbered by the prompts as they were, and this conversation has "
        "been renumbered since"
        if do_files and compacted
        else ""
    )
    if do_files and not has_files:
        do_files = False
    if not (do_talk or do_files):
        if refused:
            R.warn(refused, t)
        R.info("left as it is — nothing was changed", t)
        return

    # The database first, then the files.
    if do_talk and sid is not None:
        try:
            # reason="rewind", so the screen stops showing the
            # branch you just discarded. A compaction's rows stay
            # scrollable; these never happened.
            db().rewrite_history(sid, kept, reason="rewind")
        except Exception as e:  # noqa: BLE001
            R.error(f"could not rewrite history: {e}", t)
            return

    if do_files and sid is not None:
        r = snapshots.restore(sid, n)
        bits = []
        if r.restored:
            bits.append(f"{r.restored} restored")
        if r.deleted:
            bits.append(f"{r.deleted} created since then, removed")
        R.ok("files: " + (", ".join(bits) or "nothing to put back"), t)
        if r.skipped:
            R.warn(
                f"{r.skipped} file(s) skipped — a symlink, a hard link, or "
                f"too large to have been kept",
                t,
            )
        R.info("changes made by bash are not tracked and stay as they are", t)

    if not do_talk:
        return
    dropped = len(app.history) - len(kept)
    app.history = kept
    # Everything derived from the conversation that just changed length.
    app._pct_cache = None
    app._ctx_cache = None
    app._ctx_warned = False
    app._last_prompt_tokens = 0
    app._measured_at = 0
    app._last_tool = ""
    app._last_tool_view = ""
    app.transcript.clear()
    app._replay(kept)
    R.ok(f"rewound to message {n} — {dropped} messages dropped", t)
    if refused:
        R.warn(refused, t)
    # The prompt comes back so it can be re-sent or edited. Losing what you
    # typed in order to return to before you typed it is a strange bargain.
    if getattr(app, "screen", None) is not None:
        app.screen.restore_input(rewind.spoken(text))
        app.screen.invalidate()


def _ask_rewind(app, n: int, has_files: bool) -> str:
    """ "" when nobody chose one."""
    from yvsai.core import rewind
    from yvsai.core.ask import Question

    if app.screen is None:
        return rewind.BOTH if has_files else rewind.TALK
    opts = rewind.choices(has_files)
    if len(opts) == 1:
        return opts[0].label
    try:
        answers = app.screen.ask_question(
            [
                Question(
                    question=f"Rewind to message {n} — what should go back?",
                    options=opts,
                    header="Rewind",
                )
            ]
        )
    except Exception:  # noqa: BLE001
        return ""
    chosen, _note = answers[0] if answers else ([], "")
    return chosen[0] if chosen else ""


@command(
    "save",
    "name this conversation so /resume can find it",
    group="session",
    prompt="a name for this conversation",
    dialog=True,
)
def cmd_save(app, arg: str = ""):
    t, R = app.t, render
    if not arg:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _save_spec(app)):
            return True
        R.error("usage: /save <name>", t)
        return True
    sid = getattr(app, "_session_id", None)
    if sid is not None:
        # The conversation is already a row. Naming that row is what
        # "save" means; copying it left two of one conversation in
        # /resume, the named one frozen.
        store.name_conversation(sid, arg)
        # A name you chose is final: the automatic titling must not
        # overwrite it, today or after a /resume
        app._titles_written = store.PINNED
        getattr(app, "_titled", lambda _t: None)(arg)
        R.ok(f'named "{arg}" — /resume {arg} reopens it', t)
        return True
    sid = store.save_conversation(
        arg,
        app.history,
        app.settings,
        app.model.name if app.model else "",
        screened=getattr(app, "_screened", False),
    )
    R.ok(f'saved as session {sid} — "/resume {arg}" reopens it', t)


@command(
    "rename",
    "have the model name this conversation now, from where it has got to",
    group="session",
)
def cmd_rename(app, arg: str = ""):
    """A name the user gave goes back to being automatic."""
    t, R = app.t, render
    if getattr(app, "_session_id", None) is None:
        R.error("nothing to name yet — say something first", t)
        return True
    if arg.strip():
        R.error("/rename takes no name — /save <name> gives your own", t)
        return True
    title = app.maybe_title(force=True)
    if title:
        R.result_row("Rename", title, t)
    else:
        R.error("the model gave no name — the title is unchanged", t)
    return True


def _save_spec(app):
    """The name field, holding the conversation's title as it opens."""
    from yvsai.ui import dialog as D

    sid = getattr(app, "_session_id", None)
    title = D.one_line(store.title_of(sid)) if sid is not None else ""
    return D.field_spec(
        "Name this conversation",
        "/resume finds it by this name, and the titler leaves it alone.",
        D.Field(
            "Name",
            line=lambda s: f"/save {s.strip()}",
            placeholder="A name you will know it by…",
            initial=title,
        ),
    )


def _saved(_app) -> list[Item]:
    """Saved conversations, newest first."""
    from yvsai.store import settings as _store

    out = []
    for row in _store.sessions():
        # "2m ago" rather than "21 Aug 19:42".
        out.append(
            Item(
                f"#{row['id']}",
                label=row["title"],
                hint=f"{row['n']} msgs · {_store.when_label(row['updated'])}",
            )
        )
    return out


def _resume_spec(app):
    """Enter resumes one; → opens its page."""
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    here = getattr(app, "_session_id", None)
    rows = []
    for r in store.sessions():
        sid = r["id"]
        title = D.one_line(r["title"]) or f"#{sid}"
        meta = " · ".join(
            x
            for x in (
                store.when_label(r["updated"]),
                W.count(r["n"], "message"),
                D.one_line(r.get("model") or ""),
            )
            if x
        )
        is_here = sid == here
        rows.append(
            D.Row(
                f"#{sid}",
                title,
                D.PICK,
                get=lambda is_here=is_here: is_here,
                line=None
                if is_here
                else (lambda _v, sid=sid: f"/resume #{sid}"),
                page=lambda sid=sid, title=title, meta=meta, is_here=is_here: (
                    _conversation_page(app, sid, title, meta, is_here)
                ),
                meta=meta,
                words=meta,
                tail="open now" if is_here else "",
                closes=True,
                live=False,
            )
        )
    return D.Spec(
        "Conversations",
        [("", rows)],
        subtitle=W.count(len(rows), "conversation"),
        placeholder="Search conversations…",
        about="The one you leave is saved before the one you pick opens."
        if rows
        else "A conversation is saved as it goes, and the ones from this "
        "folder are listed here.",
    )


def _conversation_page(app, sid: int, title: str, meta: str, is_here: bool):
    from types import SimpleNamespace as NS

    from yvsai import paths
    from yvsai.core import provenance, rewind
    from yvsai.ui import dialog as D

    try:
        msgs = db().load_messages(sid, include_superseded=True)
    except Exception:  # noqa: BLE001
        msgs = []
    said = rewind.points(
        [NS(role=m.get("role"), content=m.get("content")) for m in msgs]
    )
    reply = ""
    for m in reversed(msgs):
        if m.get("role") != "assistant":
            continue
        text = provenance.parts_text(m.get("content"))
        if D.one_line(text):
            reply = text
            break
    try:
        uuid = db().session_uuid(sid)
    except Exception:  # noqa: BLE001
        uuid = ""
    # Never `find_session_dir("")`, which answers with THIS process's
    # session folder for an empty uuid.
    folder = paths.find_session_dir(uuid) if uuid else None
    facts = [
        ("First message", said[0].text if said else "—"),
        ("Last message", said[-1].text if len(said) > 1 else "—"),
        ("Last reply", reply or "—"),
        (
            "Folder",
            render.elide(_tilde(folder), 60) if folder else "none on disk",
        ),
    ]
    rows = [
        D.Row(
            "resume",
            "Resume",
            D.ACTION,
            help="Open it here; the conversation you leave is saved first.",
            line=lambda _v: f"/resume #{sid}",
            off="This is the conversation you are in" if is_here else "",
            closes=True,
            live=False,
        ),
        D.Row(
            "rename",
            "Rename",
            D.TEXT,
            help="A name /resume finds it by, which the titler leaves alone.",
            get=lambda: title,
            show=lambda _v: "",
            check=_a_name,
            line=lambda v: f"/save {v}",
            off=""
            if is_here
            else "Only the open conversation is named — resume it first",
            closes=True,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL, title, subtitle=meta, facts=facts, tabs=[("", rows)]
    )


def _a_name(text: str) -> str:
    """A name somebody typed, as `/save` will take it: one line, and not
    nothing."""
    from yvsai.ui import dialog as D

    name = D.one_line(text)
    if not name:
        raise ValueError("Type a name.")
    return name


def _tilde(path) -> str:
    from yvsai.tools import rows as W

    return W.home(path)


# /load is retired.


@command(
    "export",
    "write this conversation to a file and open it — /export [N]",
    group="session",
    choices=lambda _app: [
        Item("all", hint="the whole conversation"),
        Item("20", hint="the last 20 messages"),
        Item("50", hint="the last 50 messages"),
    ],
    verbs={"all": "every message of the conversation, tool results included"},
    free=True,
    dialog=True,
)
def cmd_export(app, arg: str = ""):
    """Out of the terminal and into something you can read and paste."""
    t, R = app.t, render
    from yvsai.store.export import write_export

    if not app.history:
        R.info("nothing to export yet", t)
        return
    want = arg.strip().lower()
    if not want:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _export_spec(app)):
            return
    limit = 0
    if want and want != "all":
        try:
            limit = max(1, int(want))
        except ValueError:
            R.error("usage: /export [how many messages | all]", t)
            return
    title = ""
    for m in app.history:
        if m.role == "user" and isinstance(m.content, str):
            title = m.content.strip().splitlines()[0][:70]
            break
    try:
        path = write_export(app.history, title or "conversation", limit)
    except OSError as e:
        R.error(f"could not write it: {e}", t)
        return
    n = limit or len(app.history)
    R.ok(f"exported {n} message(s) → {path}", t)
    # Handed to the desktop, not just named. A path in a terminal you
    # cannot drag-select is the same dead end one step removed.
    if not (app.screen and app.screen.open_link(str(path))):
        R.info("could not open it — the path is above", t)


def _a_count(text: str) -> int:
    """A write-in's number of messages: a whole number of one or more, or a
    ValueError saying so, which the field shows under itself."""
    try:
        n = int(str(text).strip())
    except ValueError:
        raise ValueError("a whole number of messages, such as 20") from None
    if n < 1:
        raise ValueError("one message at least")
    return n


def _export_spec(app):
    """Bare `/export`: the whole conversation, or its last messages, each the
    typed line."""
    from yvsai import paths
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    # The messages a user can see: the system message is in the history and
    # in no export anybody reads as the conversation.
    n = sum(1 for m in app.history if getattr(m, "role", "") != "system")
    where = W.home(paths.exports_dir())
    rows = [
        D.Row(
            "all",
            "The whole conversation",
            D.ACTION,
            help=f"Every message, tool calls and their results included, "
            f"written as markdown to {where} and opened.",
            line=lambda _v: "/export all",
            tail="as markdown, opened",
            closes=True,
            live=False,
        ),
        D.Row(
            "last",
            "The last messages",
            D.TEXT,
            help="The newest messages only; type how many.",
            get=lambda: "",
            show=lambda _v: "",
            check=_a_count,
            line=lambda v: f"/export {v}",
            placeholder="How many, such as 20",
            complete=lambda t: [
                (str(k), f"the last {k} messages")
                for k in (20, 50)
                if k < n and str(k).startswith(t.strip())
            ],
            closes=True,
            live=False,
        ),
    ]
    return D.Spec(
        "Export",
        [("", rows)],
        subtitle=W.count(n, "message"),
        about=f"Written as markdown to {where} and opened.",
    )


def _shared_current() -> int | None:
    """The session id another process is attached to, if any."""
    from yvsai.core import shared as _shared

    return _shared.current()


def _dir_size(p: Path) -> int:
    total = 0
    try:
        for f in p.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _human(n: int) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n / 1:.0f}{unit}"
        n /= 1024
    return f"{n:.0f}G"


@command(
    "sessions",
    "the per-session directories on disk and what each one holds",
    group="session",
    panel=True,
    choices=lambda _a: [
        Item("clean", hint="prune old session dirs — add --days N"),
    ],
    verbs={"clean": "prune the old ones — --days N"},
    confirm=["clean"],
    view=True,
    dialog=True,
)
def cmd_sessions(app, arg: str = ""):
    """List the per-session directories, or prune old ones."""
    from yvsai import paths
    import time as _tm

    t, R = app.t, render
    root = paths.sessions_root()
    parts = arg.split()
    if parts and parts[0] == "clean":
        days = None
        if "--days" in parts:
            try:
                days = float(parts[parts.index("--days") + 1])
            except (ValueError, IndexError):
                R.error("usage: /sessions clean --days N", t)
                return True
        return _sessions_clean(app, days)
    import yvsai.commands as C

    if not parts and C.open_dialog(app, lambda: _sessions_spec(app)):
        return True
    if not root.is_dir():
        R.info("no session directories yet", t)
        return True
    cur = paths.current_session()
    dirs = sorted(
        (d for d in root.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    if not dirs:
        R.info("no session directories yet", t)
        return True
    titles = {row["id"]: row["title"] for row in store.sessions()}
    lines = []
    for d in dirs:
        sid = d.name
        row = db().id_for_uuid(sid)
        title = titles.get(row, "") if row is not None else ""
        when = _tm.strftime("%m-%d %H:%M", _tm.localtime(d.stat().st_mtime))
        # A shape, not a colour: the current one is the row you are
        # looking for and the panel takes plain lines.
        mark = "▸" if sid == cur else " "
        lines.append(
            f" {mark} {sid[:8]}  {when}  "
            f"{render.elide(title or '(untitled)', 28):<28} · "
            f"{_human(_dir_size(d))}"
        )
    C.show_panel(app, "sessions", lines)
    return True


def _session_dirs():
    from yvsai import paths

    root = paths.sessions_root()
    out = []
    try:
        for d in root.iterdir():
            try:
                if d.is_dir():
                    out.append((d, d.stat().st_mtime))
            except OSError:
                continue
    except OSError:
        return []
    out.sort(key=lambda dm: dm[1], reverse=True)
    return out


def _sessions_spec(app):
    """The session folders as a list, newest first, each a page."""
    from functools import partial

    from yvsai import paths
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    cur = paths.current_session()
    known = {r["id"]: r for r in store.sessions()}
    rows = []
    for d, mtime in _session_dirs():
        uid = d.name
        try:
            sid = db().id_for_uuid(uid)
        except Exception:  # noqa: BLE001
            sid = None
        row = known.get(sid) if sid is not None else None
        title = D.one_line(row["title"]) if row else ""
        n = row["n"] if row else 0
        here = uid == cur
        meta = f"{uid[:8]} · {store.when_label(mtime)}"
        rows.append(
            D.Row(
                uid,
                title or "Untitled",
                D.PICK,
                get=lambda here=here: here,
                page=partial(
                    _folder_page, d, sid, n, title or "Untitled", meta, here
                ),
                meta=meta,
                words=meta,
                tail="this conversation" if here else "",
            )
        )
    n = len(rows)
    rows.append(
        D.Row(
            "clean",
            "Clean old folders",
            D.TEXT,
            help="Removes the folders not written for that many days. The "
            "one this terminal is writing, and any a live terminal holds, "
            "are kept.",
            tail="the ones older than a number of days",
            show=lambda _v: "",
            check=_clean_days,
            line=lambda v: f"/sessions clean --days {v}",
            words="remove prune delete days",
            closes=True,
            live=False,
        )
    )
    return D.Spec(
        "Session folders",
        [("", rows)],
        subtitle=W.count(n, "folder"),
        placeholder="Search folders…",
        about="Each conversation's screenshots, checkpoints, artifacts and "
        "logs.",
    )


def _folder_page(d: Path, sid, n: int, title: str, meta: str, here: bool):
    """A session folder's page: where it is, how big, and the conversation it
    belongs to, which Resume opens."""
    from yvsai.tools import rows as W
    from yvsai.ui import dialog as D

    facts = [
        ("Folder", render.elide(_tilde(d), 60)),
        ("Size", _human(_dir_size(d))),
        (
            "Conversation",
            f"#{sid} · {W.count(n, 'message')}"
            if sid is not None
            else "none recorded",
        ),
    ]
    rows = [
        D.Row(
            "resume",
            "Resume",
            D.ACTION,
            help="Open its conversation here; the one you leave is saved "
            "first.",
            line=(lambda _v: f"/resume #{sid}") if sid is not None else None,
            off="This is the conversation you are in"
            if here
            else (
                ""
                if sid is not None
                else "No conversation is recorded for this folder"
            ),
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL, title, subtitle=meta, facts=facts, tabs=[("", rows)]
    )


def _clean_days(text: str) -> str:
    """The age `/sessions clean --days` takes, as it will be sent: a number of
    days over nothing, a whole number written whole."""
    import math

    try:
        n = float(text.strip())
    except ValueError:
        raise ValueError("A number of days, such as 7.") from None
    if not math.isfinite(n) or n <= 0:
        raise ValueError("A number of days, such as 7.")
    return str(int(n)) if n == int(n) else str(n)


def _sessions_clean(app, days: float | None) -> bool:
    from yvsai import paths

    import shutil
    import time as _tm

    t, R = app.t, render
    root = paths.sessions_root()
    if not root.is_dir():
        R.info("nothing to clean", t)
        return True
    keep = {paths.current_session()}
    try:
        cur_id = _shared_current()
        if cur_id is not None:
            keep.add(db().session_uuid(cur_id))
    except Exception:  # noqa: BLE001
        pass
    try:
        import os as _os

        from yvsai.core import roster as _roster

        keep |= {r.uuid for r in _roster.live(_os.getcwd()) if r.uuid}
    except Exception:  # noqa: BLE001
        pass
    now = _tm.time()
    victims = []
    for d in root.iterdir():
        if not d.is_dir() or d.name in keep:
            continue
        age_days = (now - d.stat().st_mtime) / 86400
        if days is None or age_days >= days:
            victims.append((d, age_days))
    if not victims:
        R.info("no session directories to clean", t)
        return True
    if days is None:
        # No threshold given: show what WOULD go rather than wiping on
        # a bare command. Explicit means explicit.
        R.info(
            f"{len(victims)} session dir(s) could be cleaned — "
            f"re-run with --days N (e.g. --days 7) to prune those older.",
            t,
        )
        return True
    removed = 0
    for d, _age in victims:
        try:
            shutil.rmtree(d)
            removed += 1
        except OSError as e:
            R.warn(f"could not remove {d.name[:8]}: {e}", t)
    R.info(f"cleaned {removed} session director(y/ies)", t)
    return True


@command(
    "search",
    "/search <text> — find it across every past session",
    group="session",
    prompt="text to find across every past session",
    dialog=True,
)
def cmd_search(app, arg: str = ""):
    t, R = app.t, render
    if not arg:
        import yvsai.commands as C

        if C.open_dialog(app, _search_spec):
            return True
        R.error("usage: /search <text>", t)
        return True
    hits = store.search(arg)
    if not hits:
        R.info(f"nothing matching {arg!r}", t)
        return True
    import time as _tm

    import yvsai.commands as C

    # The title, not the id.
    lines = [
        f"  {_tm.strftime('%m-%d %H:%M', _tm.localtime(h['updated']))}  "
        f"{h['title']}"
        for h in hits
    ]
    lines += ["", f"  /resume <title> reopens one · {len(hits)} matching"]
    C.show_panel(app, f"search · {arg}", lines)


def _search_spec():
    """The words to look for."""
    from yvsai.ui import dialog as D

    return D.field_spec(
        "Search conversations",
        "Lists every past conversation that holds the words.",
        D.Field(
            "Words",
            line=lambda s: f"/search {s.strip()}",
            placeholder="Text to find…",
        ),
    )


@command(
    "img",
    "/img <path> — attach an image to the next message",
    group="session",
    prompt="path to the image",
    dialog=True,
)
def cmd_img(app, arg: str = ""):
    t, R = app.t, render
    if not (arg or "").strip():
        import yvsai.commands as C

        def spec():
            why = app.image_refusal()
            if why:
                raise _Refused(why)
            return _img_spec()

        try:
            if C.open_dialog(app, spec):
                return
        except _Refused as e:
            R.error(str(e), t)
            return
        R.error("usage: /img <path> [more paths] — globs work", t)
        return
    if why := app.image_refusal():
        R.error(why, t)
        return
    # Several, because a before-and-after is one question rather than two
    paths: list[Path] = []
    missed: list[str] = []
    for word in (arg or "").split():
        p = Path(word).expanduser()
        matched = (
            sorted(p.parent.glob(p.name))
            if any(c in p.name for c in "*?[")
            else [p]
        )
        for m in matched:
            if m.is_file():
                paths.append(m)
            else:
                missed.append(str(m))
    if missed:
        k = len(missed)
        R.result_row(
            "Image",
            missed[0] if k == 1 else f"{k} paths are not files",
            t,
            mark="✗",
            tail="not attached",
            path=k == 1,
            lines=missed if k > 1 else (),
        )
    if not paths:
        return
    app.pending_images.extend(paths)
    n = len(app.pending_images)
    cost = imaging.token_cost(n)
    got = len(paths)
    R.result_row(
        "Image",
        f"{paths[0].name if got == 1 else f'{got} attached'} · {n} image"
        f"{'' if n == 1 else 's'} on your next message",
        t,
        tail=f"~{cost:,} tokens",
        lines=[str(p) for p in paths] if got > 1 else (),
    )


class _Refused(Exception):
    """Why the image field did not open, carried out of its builder."""


def _img_spec():
    """A path field completing folders and pictures."""
    from yvsai.ui import dialog as D

    return D.field_spec(
        "Attach an image",
        "It goes with your next message. Several paths, or a glob, attach "
        "several.",
        D.Field(
            "Path",
            line=lambda s: f"/img {s.strip()}",
            placeholder="Path to an image…",
            complete=_image_paths,
        ),
    )


def _image_paths(text: str) -> list[tuple[str, str]]:
    """Completions for the last path in `text`: the folders and pictures in the
    folder it names, whose names start with what is typed."""
    # By the picture types `view_media` names by their ending, never by a
    # guessed type
    from yvsai.tools.view_media import _IMAGE_EXT
    from yvsai.ui import dialog as D

    before, gap, word = text.rpartition(" ")
    head = before + gap
    if not word:
        return []
    folder, slash, start = word.rpartition("/")
    if slash:
        where, shown = Path(folder or "/").expanduser(), f"{folder}/"
    else:
        where, shown, start = Path("."), "", word
    dirs, pics = [], []
    for name in _listed(where):
        if len(dirs) + len(pics) >= D.COMPLETIONS:
            break
        if not name.startswith(start):
            continue
        if name.startswith(".") and not start.startswith("."):
            continue
        q = where / name
        try:
            if q.is_dir():
                dirs.append((f"{head}{shown}{name}/", "folder"))
            elif q.suffix.lower() in _IMAGE_EXT and q.is_file():
                pics.append((f"{head}{shown}{name}", "image"))
        except OSError:
            continue
    return dirs + pics


_LISTED: dict[str, tuple[int, list[str]]] = {}


def _listed(where: Path) -> list[str]:
    """A folder's names in the order a user reads them, kept for the last
    folder asked until its modification time moves."""
    import os

    try:
        stamp = where.stat().st_mtime_ns
    except OSError:
        return []
    key = str(where)
    kept = _LISTED.get(key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    try:
        names = sorted(os.listdir(where), key=str.lower)
    except OSError:
        return []
    _LISTED.clear()
    _LISTED[key] = (stamp, names)
    return names


def _context_details(app) -> dict[str, str]:
    """The counts behind each bucket."""
    out: dict[str, str] = {}

    tools = registry.tool_schemas() or []
    out["tools"] = f"{len(tools)} callable"

    ix = skills.index
    ix.refresh()
    if ix.skills:
        n_loaded = comp.loaded_skills(app.history)
        out["skills"] = (
            f"{len(ix.skills)} installed · "
            f"{n_loaded} loaded into this conversation"
        )

    st = mcp_manager.stats()
    if st["tools"]:
        where = "behind tool_search" if st["deferring"] else "inline"
        out["mcp"] = (
            f"{st['tools']} tools from {st['connected']}/{st['servers']} "
            f"server(s) · {where}"
            + (f" · {st['loaded']} loaded" if st["loaded"] else "")
        )

    mem = getattr(app, "pages_mem", None)
    if mem is not None:
        n = len(mem.live_slugs())
        if n:
            out["memory"] = f"{n} page(s)"

    return out


@command(
    "context",
    "what is using the context window",
    group="session",
    view=True,
    live=True,
)
def cmd_context(app, arg: str = ""):
    t, R = app.t, render
    b = comp.breakdown(
        details=_context_details(app),
        system_prompt=app._system_text(),
        memory_block=(
            app.pages_mem.snapshot() if app.pages_mem is not None else ""
        ),
        skills_block=skills.index.index_block(),
        mcp_block=mcp_manager.index_block(),
        lessons_block="",
        tools=registry.tool_schemas(),
        history=app.history,
        ctx_limit=app.effective_ctx(),
        measured_used=app._last_prompt_tokens,
    )
    import yvsai.commands as C
    from yvsai.ui import theme as _theme

    width = 22
    lines = []
    for bk in b["buckets"]:
        share = bk.tokens / max(1, b["estimated"])
        bar = "█" * max(1, round(share * width))
        detail = f"  · {bk.detail}" if bk.detail else ""
        lines.append(
            f"  {bk.label:<18} {bar:<{width}} "
            f"{bk.tokens:>7,} tok  {round(share * 100):>3}%{detail}"
        )
    src = "measured" if b["measured"] else "estimated"
    lines += [
        "",
        f"  {_theme.ctx_mark(b['percent'])} {b['used']:,} / "
        f"{b['limit']:,} tokens ({b['percent']}%) · {src}",
    ]
    est = b["estimated"]
    if b["measured"] and est and abs(est - b["used"]) > 0.1 * b["used"]:
        over = round(100 * (est - b["used"]) / max(1, b["used"]))
        way = "over" if over > 0 else "under"
        lines.append(
            f"    rows are shares of {est:,}, this estimator's own "
            f"figure — {abs(over)}% {way} what was charged"
        )
    C.show_panel(app, "context", lines, rows=min(18, len(lines)))


@command(
    "compact",
    "summarise older turns to free context — words after it say what to keep",
    group="session",
    verbs={"now": "compact now, with no words of yours carried into it"},
    free=True,
    dialog=True,
)
def cmd_compact(app, arg: str = ""):
    """`/compact`, and `/compact <what to keep>`."""
    words = arg.strip()
    if not words:
        import yvsai.commands as C

        if C.open_dialog(app, lambda: _compact_spec(app)):
            return
    if words.lower() == "now":
        words = ""
    app.do_compact(manual=True, instructions=words)


def root_back_row(what: str):
    """The Back row of a dialog that opens on a page of words: Enter closes it
    and sends nothing."""
    from yvsai.ui import dialog as D

    return D.Row(
        D.BACK,
        "Back",
        D.PICK,
        help=f"Back to the conversation; {what}.",
        line=lambda _v: "",
        closes=True,
    )


def _a_number(app, name: str, default=0):
    """A reading of the session's own (`ctx_pct`, `effective_ctx`), or
    `default` where it has none or it raised: a page is never worth a failed
    command."""
    fn = getattr(app, name, None)
    try:
        return fn() if callable(fn) else default
    except Exception:  # noqa: BLE001
        return default


def _compact_spec(app):
    """Bare `/compact`: how full the window is and where autocompaction fires,
    then Compact now (`/compact now`), Compact, keeping… (the words after
    `/compact`, typed into a field) and Back."""
    from yvsai.ui import dialog as D

    pct = int(_a_number(app, "ctx_pct"))
    used = int(_a_number(app, "ctx_used"))
    window = int(_a_number(app, "effective_ctx"))
    line = _a_number(
        app,
        "_compact_threshold",
        (getattr(app, "settings", {}) or {}).get("compact_at", 80),
    )
    on = bool(_a_number(app, "_autocompact_on", True))
    full = f"{pct}% full"
    held = f"{used:,} of {window:,} tokens" if window else full
    at = f"{line}%" + ("" if on else " · autocompaction is off")

    def words(text: str) -> str:
        if not text.strip():
            raise ValueError(
                "say what to keep, or go back and choose Compact now"
            )
        return text.strip()

    rows = [
        D.Row(
            "now",
            "Compact now",
            D.ACTION,
            help="Older turns become a summary and the latest stay as they "
            "were; the model answers from the summary afterwards.",
            tail="the latest turns stay",
            line=lambda _v: "/compact now",
            closes=True,
            live=False,
        ),
        D.Row(
            "keeping",
            "Compact, keeping…",
            D.TEXT,
            help="Your words go into the summary's ask: what must survive.",
            get=lambda: "",
            show=lambda _v: "",
            check=words,
            line=lambda v: f"/compact {v}",
            placeholder="What to keep, such as the auth work and its tests",
            closes=True,
            live=False,
        ),
        root_back_row("nothing is compacted"),
    ]
    return D.Spec(
        "Compact",
        [("", rows)],
        subtitle=full,
        facts=[("Window", held), ("Compacts at", at)],
        text="Compacting folds the older turns into a summary to free the "
        "window. /set compact_at moves where it happens by itself.",
    )


@command(
    "resume",
    "past conversations — /resume N reopens one",
    group="session",
    choices=lambda app: [
        Item(it.value, label=f"{i}  {it.label}", hint=it.hint)
        for i, it in enumerate(_saved(app))
    ],
    free=True,
    view=True,
    redraws=True,
    dialog=True,
)
def cmd_resume(app, arg: str = "") -> None:
    t, R = app.t, render
    import yvsai.commands as C

    if not arg and C.open_dialog(app, lambda: _resume_spec(app)):
        return
    rows = store.list_conversations()
    if not arg:
        if not rows:
            R.info("no saved conversations", t)
            return
        # Every row on offer, not the first fifteen: the palette lists
        # the whole set, and a number you can see has to be a number
        # you can type.
        import time as _t

        # Ids fixed as the rows are drawn, so Enter reopens the row you
        # are looking at whatever the listing does next. See _saved.
        ids = [r["id"] for r in store.sessions()]
        hints = [
            f"{n} msg{'' if n == 1 else 's'} · "
            f"{_t.strftime('%d %b %H:%M', _t.localtime(m))}"
            for _, m, n in rows
        ]
        import yvsai.commands as C

        pad = max((len(h) for h in hints), default=0)
        room = max(12, R.width() - 14 - pad)
        lines = [
            f"  {i:>3}  "
            f"{(name if len(name) <= room else name[: room - 1] + '…'):<{room}}"
            f"  {hint:>{pad}}"
            for i, ((name, _m, _n), hint) in enumerate(
                zip(rows, hints, strict=True)
            )
        ]
        if getattr(app, "screen", None) is None:
            for ln in lines:
                R.console().print(R.esc(ln), no_wrap=True)
            return
        # Enter reopens the one you are on. Safe on a keystroke because
        # cmd_resume autosaves the conversation it replaces before
        # touching anything.
        app.screen.show_aside(
            "conversations",
            "\n".join(lines),
            rows=C.PANEL_ROWS,
            wrap=False,
            pick=lambda i: C.submit(
                app,
                f"/resume #{ids[i]}",
                lambda: cmd_resume(app, f"#{ids[i]}"),
            ),
        )
        return
    if arg.isdigit() and int(arg) >= len(rows):
        # It printed the Python text `list index out of range`.
        R.error(f"no conversation {arg} — there are {len(rows)}", t)
        return
    # `#12` is a session; a bare number is still a row, for anyone typing
    # one off the screen.
    if arg.startswith("#") and store.session_id_for(arg) is None:
        R.error(f"no session {arg}", t)
        return
    try:
        name = rows[int(arg)][0] if arg.isdigit() else arg
        msgs, saved, model = store.load_conversation(name)
        sid = store.session_id_for(name)
        # `#12` names the row; it is not what to call it on screen.
        if sid is not None and name.startswith("#"):
            name = next(
                (r["title"] for r in store.sessions() if r["id"] == sid),
                name,
            )
    except Exception as e:  # noqa: BLE001
        R.error(str(e), t)
        return
    # Refused rather than repaired.
    need = comp.messages_tokens(msgs)
    win = app.effective_ctx()
    if win and need > fitting.usable(win):
        R.error(
            f"{name} is about {need:,} tokens and this model holds "
            f"{win:,} — not resumed.",
            t,
        )
        if model:
            R.info(f"it was written on {model}", t)
        cands = fitting.candidates(need, prov.providers.items)[:3]
        for c in cands:
            where = f"holds {c.window:,}" if c.certain else "window unknown"
            R.info(f"  /model {c.ref}   ({where})", t)
        # "switch, then resume" is not advice when there is nowhere to
        # switch to.
        R.info(
            "switch, then /resume again"
            if cands
            else "no configured model holds it — /new, then /resume "
            "and compact when asked",
            t,
        )
        return
    # A marked conversation is about to become the live one in a process
    # whose model is hosted, so the user is asked about IT, before anything
    # changes
    from yvsai.core.screen import consent

    agreed = False
    remote = getattr(app, "remote", None)
    if remote is not None:
        try:
            target_marked = sid is None or db().screened(sid)
        except Exception:  # noqa: BLE001
            target_marked = True
        if target_marked:
            # Asked about the TARGET, by name, and asked without
            # agreeing
            if not app._share_card(
                remote.name,
                name,
                then=f"{name} was not opened; this conversation is still "
                "the open one",
                record=False,
            ):
                return
            agreed = True
    # The loop belonged to the conversation being left, as `/new` already
    # says of it. Past the card, whose no keeps this conversation and its
    # loop.
    if getattr(app, "loop", None) is not None and app.loop.active:
        loopdriver.finish(app, "you opened another conversation")
    if sid is None or sid != getattr(app, "_session_id", None):
        _leave_workflows(app)
    if app.history:
        store.autosave(
            app.history,
            app.settings,
            app.model.name if app.model else "",
            screened=getattr(app, "_screened", False),
        )
    try:
        from yvsai.core.screen import private as _screen

        stopped = _screen.stop_current()
    except Exception:  # noqa: BLE001
        stopped = False
    try:
        from yvsai.core.screen import private as _screen

        app._screen_aside = _screen.set_aside()
    except Exception as e:  # noqa: BLE001
        app._screen_aside = _aside_unknown(e)
    say_screen_left(app, stopped)
    app.history = msgs
    app._pct_cache = None
    from yvsai.mcp.manager import manager as _mcp
    from yvsai.tools.registry import registry as _reg

    if _reg.settle():
        _mcp.invalidate()
    app.settings.update(store.resumable(saved))
    app._ctx_warned = False
    app._ctx_cache = None
    app._last_prompt_tokens = 0
    app._measured_at = 0
    # Continue the conversation you reopened.
    app._session_id = sid
    try:
        on_row = sid is not None and db().screened(sid)
        app._screened = sid is None or on_row
    except Exception:  # noqa: BLE001
        on_row = False
        app._screened = True
    app._screened_on_row = on_row
    consent.reset()
    from yvsai.tools.feedback_tool import forget_prepared

    forget_prepared()
    from yvsai.tools import skin_tool

    skin_tool.forget_prepared()
    if agreed:
        consent.shared = True
    from yvsai.core.security import deliver

    deliver.reset(app)
    # The side column's record of the conversation left as `/new` forgets
    # it in `reset_for_new`.
    from yvsai.core import side_facts

    side_facts.reset()
    app._titles_written = store.titles_written_on_resume(db().is_named(sid))
    # And the window carries it. `getattr` for the same reason as the
    # screen guard below: tests build a Repl without one.
    getattr(app, "_titled", lambda _t: None)(store.title_of(sid))
    todo = getattr(app, "todo", None)
    n_todo = todo.load() if todo is not None else 0
    R.ok(
        f"resumed {name} · {len(msgs)} messages"
        + (f" · was {model}" if model else ""),
        t,
    )
    # Its workflow runs come back with it, as a saved subagent does: in the
    # list, ended, and none started again.
    _bring_back_workflows(app, sid)
    if n_todo:
        open_ = app.todo.open_count()
        R.info(
            f"{n_todo} task{'' if n_todo == 1 else 's'} restored"
            + (f" · {open_} still open" if open_ else " · all done"),
            t,
        )
    # A goal set before the resume belongs to no conversation yet, so it
    # follows you into this one.
    try:
        from yvsai.commands.goal import after_resume

        after_resume(app)
    except Exception:  # noqa: BLE001
        pass
    for line in resume_notes(app, model):
        R.info(line, t)
    # The screen gets the whole record, the model gets what it still has.
    record = msgs
    if sid is not None:
        try:
            record = store.full_record(sid) or msgs
        except Exception:  # noqa: BLE001
            record = msgs
    app._replay(record)
    # A plugin's SessionStart for the conversation taken up again, its
    # context owed to the next turn of it.
    from yvsai.core import plugin_hooks

    plugin_hooks.session_start(app, "resume")


@command(
    "qq",
    "/qq <question> — ask a quick side question without interrupting the "
    "turn; /qq alone shows the last answer again",
    group="session",
    dialog=True,
)
def cmd_qq(app, arg: str = ""):
    """A quick question to the same model, answered from the current
    conversation and then thrown away."""
    if not arg.strip():
        import yvsai.commands as C

        sc = getattr(app, "screen", None)
        up = getattr(getattr(sc, "dialog", None), "is_open", False)
        if not up and C.open_dialog(app, lambda: _qq_spec(app)):
            return
    app._qq(arg)


def _qq_spec(app):
    """The side question's field, and where there is a last answer, a row under
    it that opens it again (the picker design's call 5)."""
    from yvsai.ui import dialog as D

    rows = []
    if getattr(app, "_qq_last", None):
        rows.append(
            D.Row(
                "last",
                "Last answer",
                D.ACTION,
                help="Open the last side answer again.",
                line=lambda _v: "/qq",
                closes=True,
            )
        )
    return D.field_spec(
        "Side question",
        "Asked of the same model beside the turn, from this conversation, "
        "and never part of it.",
        D.Field(
            "Question",
            line=lambda s: f"/qq {s.strip()}",
            placeholder="What do you want to know?",
        ),
        rows,
    )


def resume_notes(app, was: str) -> list[str]:
    """What changed by reopening this here, or nothing."""
    out: list[str] = []
    try:
        here = getattr(getattr(app, "model", None), "name", "")
        if not was or was == here:
            return out
        if win := app.effective_ctx():
            out.append(f"it was written on {was}; this one holds {win:,}")
        if mcp_manager.deferring():
            n = len(mcp_manager.all_tools())
            out.append(
                f"{n} mcp tools are deferred at this window — "
                f"/mcp direct to force them in"
            )
    except Exception:  # noqa: BLE001
        return out
    return out
