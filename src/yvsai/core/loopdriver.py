"""The loop's wiring: what drives a turn, checks it and pauses for you."""

from __future__ import annotations

from yvsai.backend import providers as prov
from yvsai.core import trace
from yvsai.core.client import Message
from yvsai.core.harness import ready_to_send
from yvsai.store.db import db
from yvsai.tools.registry import registry
from yvsai.ui import render


def reschedule_loop(app) -> None:
    """Arm the next loop step, at once."""
    lp = app.loop
    # Esc pauses the loop, and this is the only place that can hear it.
    if app._interrupt.is_set():
        if not lp.paused:
            import time as _time

            lp.paused = True
            lp.paused_at = _time.time()
            render.info(
                "loop paused — type anything to carry on, /loop stop to "
                "end it",
                app.t,
            )
        return
    app._schedule(lambda: app._submit("\x00loop"))


def step(app) -> None:
    """One iteration of a running loop, on the worker thread."""
    import time as _time

    from yvsai.core import loop as _loop
    from yvsai.store import goals

    lp = app.loop
    if lp.active:
        install_gate(app)
    if not lp.active or lp.paused or app._interrupt.is_set():
        return
    if not ready_to_send(app.client, app.remote, app.srv.state.running):
        # No endpoint is fatal, not a turn to retry. A couple of misses
        # tolerates a server still coming up; past that, stop and say
        # so.
        lp.fails += 1
        if lp.fails >= 3:
            finish(app, "nothing to send to")
        return

    scope = app._goal_scope()
    # Before the turn, whatever the last one left undecided: a `done` whose
    # check Esc interrupted, a goal handed to you since.
    settle(app, scope)
    if not lp.active or lp.paused or app._interrupt.is_set():
        return

    now = _time.time()
    lp.iterations += 1
    goal = goals.current(scope)
    goal_text = goal.text if goal is not None else lp.want

    if lp.expired(now):
        elapsed = _loop.fmt_duration(int(now - lp.started_at))
        app._remember_turn(Message("user", _loop.wrapup_note(elapsed)))
        try:
            app.reply_to_history()
        except Exception as e:  # noqa: BLE001
            render.error(str(e), app.t)
        finish(app, f"time up ({elapsed})")
        return

    remaining = (
        _loop.fmt_duration(lp.remaining(now))
        if lp.deadline is not None
        else None
    )
    if lp.endless:
        # No finish to declare, ever. So the endless nudge on every
        # turn, never start_note, both of which are about reaching or
        # passing a done.
        note = _loop.endless_note(lp.iterations, lp.want, remaining)
    elif lp.iterations == 1 and not lp.on_goal:
        note = _loop.start_note(
            lp.want, goal.text if goal else "", checked=lp.smart
        )
    elif goal is None:
        note = _loop.goal_needed_note(lp.iterations, lp.want, remaining)
    else:
        note = _loop.advance_note(
            lp.iterations,
            goal_text,
            app.todo.open_items(),
            remaining,
            checked=lp.smart,
        )
    # Only while a phone is attached: a loop turn is the one place the
    # model cannot tell whether the user is reachable
    from yvsai.core.telegram import glue as tgglue

    if tgglue.phone(app) is not None:
        note = f"{note}\n{_loop.reachable_note()}"
    before = len(app.history)
    app._remember_turn(Message("user", note))
    progressed = acted = False
    try:
        app.reply_to_history()
        # Did the model actually answer?
        said = [
            m
            for m in app.history[before + 1 :]
            if getattr(m, "role", "") == "assistant"
        ]
        progressed = any(
            str(getattr(m, "content", "") or "").strip()
            or getattr(m, "tool_calls", None)
            for m in said
        )
        acted = any(getattr(m, "tool_calls", None) for m in said)
    except Exception as e:  # noqa: BLE001
        render.error(str(e), app.t)
    if not lp.active:
        return
    if progressed:
        lp.fails = 0
        # Text is an answer, not work.
        lp.idle = 0 if acted else lp.idle + 1
        dealt = settle(app, scope)
        if lp.smart and not dealt and lp.active and not lp.paused:
            try:
                drift(app, scope)
            except Exception as e:  # noqa: BLE001
                trace.event("loop_supervise_error", err=str(e))
        if (
            not lp.endless
            and lp.active
            and not lp.paused
            and lp.idle >= _loop.IDLE_AFTER
        ):
            pause_for_user(
                app,
                goal_text,
                f"{lp.idle} loop turns in a row did nothing — no tool "
                "call. Type anything to carry on, or /loop stop.",
                nag=False,
            )
    else:
        err = getattr(app, "_last_api_error", None)
        if err is not None and not err.retryable:
            # Unrecoverable: a rejected key, an exhausted quota, a
            # model that does not exist.
            finish(app, f"stopped — {err.headline}")
            return
        lp.fails += 1
        # The breaker gets there first when the failure is an empty
        # completion
        from yvsai.core import apierr as _ae

        if _ae.stop_retrying():
            finish(app, _ae.empty_note())
            return
        if lp.fails >= 3:
            finish(app, "no progress — is the endpoint up?")


# What a loop says, ending or pausing, when the goal's state is the user's to
# settle.
CLAIMED = "goal claimed — waiting on you: /goal accept, or /goal reopen <why>"
AGREED = "goal met — the checker agreed"
AGREED_CLAIM = (
    "goal met — the checker agreed; a check only you can do is still "
    "open: /goal accept, or /goal reopen <why>"
)
STUCK = (
    "the goal is with you — done was refused twice with nothing changed. "
    "/goal accept takes it as it is, /goal reopen <why> sends it back, "
    "/goal clear drops it."
)
UNRUN = (
    "the checker could not run, so the done was not recorded — type "
    "anything to try again, /loop checker to pick another model, /loop "
    "stop to end"
)


def settle(app, scope: str) -> bool:
    """What the goal's state asks of the loop, after a turn and before the
    next."""
    from yvsai.store import goals

    lp = app.loop
    if lp.seen_done_at is None:
        last = goals.last_done(scope)
        lp.seen_done_at = last.done_at if last else 0.0
    rv = goals.review(scope)
    state = (rv or {}).get("state")
    open_goal = goals.current(scope)
    if not lp.endless and state == "stuck" and open_goal is not None:
        pause_for_user(app, open_goal.text, STUCK)
        return False
    done = goals.last_done(scope)
    if done is None or done.done_at <= lp.seen_done_at:
        return False
    lp.seen_done_at = done.done_at
    agreed, lp.agreed = lp.agreed, ""
    if lp.endless:
        return True
    claimed = state == "claimed" and (rv or {}).get("text") == done.text
    if agreed:
        finish(app, AGREED_CLAIM if claimed else AGREED)
    else:
        finish(app, CLAIMED if claimed else "goal met")
    return True


def install_gate(app) -> None:
    """Put the checker in front of the goal tool's `done` while this loop runs."""
    from yvsai.tools.goal import GoalTool

    GoalTool.done_gate = staticmethod(lambda **kw: gate_done(app, **kw))
    GoalTool.account_wanted = staticmethod(lambda: judged(app))


def judged(app) -> bool:
    """Will a done be judged: a smart loop running?"""
    lp = getattr(app, "loop", None)
    return bool(lp is not None and lp.active and lp.smart)


def begin(app) -> None:
    """What a loop needs before its first step: the checker in front of a done,
    and which `done` is already history."""
    from yvsai.store import goals

    install_gate(app)
    last = goals.last_done(app._goal_scope())
    app.loop.seen_done_at = last.done_at if last else 0.0


def remove_gate() -> None:
    from yvsai.tools.goal import GoalTool

    GoalTool.done_gate = None
    GoalTool.account_wanted = None


def gate_done(
    app, goal, evidence: str, checks: list[str], account: dict | None = None
):
    """The checker in front of a smart loop's `done`."""
    from yvsai.core import loop as _loop
    from yvsai.store import goals

    lp = getattr(app, "loop", None)
    if not judged(app):
        return None
    scope = app._goal_scope()
    label = checker_label(app)
    # The goal call's own row says the checker is reading, for as long as
    # it reads.
    render.hold_live("checker reading")
    try:
        said, left_out = person_words(app)
        on_disk = _on_disk(app, goal)
        verdict = check(
            app,
            _loop.judge_system(),
            _loop.judge_prompt(
                said,
                lp.want,
                goal.text,
                getattr(goal, "by", "model"),
                _loop.goal_history(goal.was, goals.done_texts(scope)),
                app.todo.render(),
                evidence,
                dict(account or {}),
                checks=checks,
                written=on_disk,
                left_out=left_out,
                scratch=_scratch(),
            ),
            must_read=on_disk,
        )
    finally:
        render.hold_live("")
    trace.event(
        "loop_check",
        verdict=(verdict or "")[:300],
        ran=bool(verdict),
        reads=lp.reads,
        runs=lp.runs,
        on_disk=len(on_disk),
    )
    if not verdict:
        if app._interrupt.is_set():
            return False, (
                "error: not done — stopped before the loop's checker "
                "answered, so nothing was recorded."
            )
        why = (lp.unrun or "").strip()
        finding(
            app,
            f"Checker ({label}) · could not run"
            + (f": {why}" if why else "")
            + " — the done is not recorded",
            "gap",
        )
        pause_for_user(app, goal.text, UNRUN)
        return False, (
            "error: not done — the loop's checker could not run"
            + (" (why is below)" if why else "")
            + ". Nothing agreed to the done and nothing was recorded; the "
            "loop is paused for the user. Tell the user this plainly and "
            "first, before anything about the work: the checker could not "
            "run, why, and that /loop checker picks the model it runs on. "
            "Then say what is ready for them to look at."
            + (f"\n{_theirs(why)}" if why else "")
        )
    lp.last_verdict = verdict
    # What it opened, as this program counted it
    read = f"read {lp.reads} file{'' if lp.reads == 1 else 's'}"
    if lp.runs:
        read += f", ran {lp.runs} command{'' if lp.runs == 1 else 's'}"
    if _loop.verdict_is_met(verdict):
        lp.bounces = 0
        lp.agreed = verdict
        finding(
            app,
            f"Checker ({label}) · {read} · {verdict} — agreed, recorded",
            "ok",
        )
        return True, (
            f"The loop's checker {read} of the work before this was recorded "
            f"and agreed. Its verdict:\n{_theirs(verdict)}"
        )
    lp.bounces += 1
    lp.last_gap = verdict
    finding(
        app, f"Checker ({label}) · {read} · {verdict} — not recorded", "gap"
    )
    out = (
        f"error: not done — the loop's checker {read} of the work and "
        "disagreed; its verdict is below. Nothing was recorded and the goal "
        "is still open. Close that gap, then mark it done again with "
        f"evidence that shows it and your account brought up to date.\n"
        f"{_theirs(verdict)}"
    )
    if lp.bounces >= int(app.settings.get("loop_escalate_after", 3)):
        escalate(app, goal.text, verdict)
        out += (
            f"\nIt has disagreed {lp.bounces} times in a row, so the loop is "
            "paused for the user: tell them what it found and where you read "
            "the work differently."
        )
    return False, out


def pause_for_user(app, goal_text: str, why: str, nag: bool = True) -> None:
    """Pause for something only you can answer, and say what."""
    import time as _time

    lp = app.loop
    now = _time.time()
    lp.paused = True
    lp.paused_at = now
    lp.last_notified = now
    lp.pause_resumable = False
    lp.idle = 0
    finding(app, f"paused — {why}", "stop")
    trace.event("loop_pause", why=why)
    from yvsai.core.telegram import glue as tgglue

    tgglue.notify_escalation(app, goal_text, why)
    if nag:
        arm_pause_watcher(app, goal_text, why)


def finish(app, why: str) -> None:
    """Stop the loop and put the permission mode back."""
    lp = getattr(app, "loop", None)
    if lp is None or not lp.active:
        return
    n = lp.iterations
    restore = lp.yolo and lp.prev_mode and lp.prev_mode != "yolo"
    prev_mode = lp.prev_mode
    cancel_pause_watcher(app)  # nor the pause re-nag
    remove_gate()  # nor the checker in front of a done
    lp.clear()
    if restore:
        try:
            from yvsai.commands.tools import apply_mode

            apply_mode(app, prev_mode, save=False)
        except Exception:  # noqa: BLE001
            pass
    trace.event("loop_end", why=why, turns=n)
    render.info(f"loop ended — {why} ({n} turn(s))", app.t)


def checker_client(app):
    """(client, remote, model) for the loop checker."""
    return app._reviewer_client(
        str(app.settings.get("loop_checker", "") or "").strip()
    )


def checker_label(app) -> str:
    """A short model name for the checker line."""
    want = str(app.settings.get("loop_checker", "") or "").strip()
    if want:
        return want.split(":")[-1]  # the id after provider:
    m = getattr(app.remote, "model", "") or ""
    return (m.split("/")[-1] if m else "worker") or "worker"


def finding(app, text: str, tone: str = "note") -> None:
    """Render a checker/verifier finding and persist it."""
    render.loop_check(text, app.t, tone)
    try:
        if app._session_id is not None:
            db().add_loop_finding(
                app._session_id, len(app.history), text, tone
            )
    except Exception:  # noqa: BLE001
        pass


_FRESH = "it would hand the checker the worker's own turns"
_AS_WORKER = "it speaks or acts for this conversation, and the checker's say is its verdict"
_KEEP = "memory is the worker's to keep"
_PLAN = "the plan is the worker's"
WITHHELD = {
    "goal": "a done from inside the check would call the checker again",
    "todo": "the task list is the worker's",
    "memory_write": _KEEP,
    "memory_pin": _KEEP,
    "memory_forget": _KEEP,
    "memory_feedback": _KEEP,
    "suggest_memory": _KEEP,
    "tool_search": "loading a tool would change the worker's tools mid-turn",
    # Fresh eyes: the case is all it is given, and these are the worker's
    # turns by another door
    "session_search": _FRESH,
    "advisor": _FRESH,
    "scratch_read": _FRESH,
    "scratch_write": "the scratchpad is the worker's notes",
    "scratch_clear": "the scratchpad is the worker's notes",
    # Outward, as this conversation: to the user, to a peer, to the phone,
    # to the clock, to the job list, to the sudo queue.
    "ask_user": _AS_WORKER,
    "present_file": _AS_WORKER,
    "remote_message_user": _AS_WORKER,
    "peer_message": _AS_WORKER,
    "sudo_request": _AS_WORKER,
    "job_kill": "the jobs are the worker's",
    # A watch wakes a turn, and the checker has none to be woken in.
    "job_watch": "the jobs are the worker's",
    "cron_create": "a schedule is not a check",
    "cron_delete": "a schedule is not a check",
    "install_timer": "a schedule is not a check",
    "skill_draft": "a check proposes nothing",
    "agent_type_draft": "a check proposes nothing",
    # The attested tier: each puts a card the user answers, and a check
    # installs nothing and keeps no standing access for anybody.
    "skill_install": "a check installs nothing",
    "mcp_install": "a check installs nothing",
    "mcp_login": "a check signs in nowhere",
    "plugin_install": "a check installs nothing",
    "plan_write": _PLAN,
    "spec_write": _PLAN,
    "ask_for_approval": _PLAN,
    # A finding is the user's record; a check reads it and closes none.
    "security_dismiss": "a check closes no finding",
    # The install's health is not the work's; a check judges the work.
    "doctor": "a check judges the work, not the install",
    # A report leaves the machine on the user's card; a check sends nothing
    # anywhere, and nobody is at a check's card to read it.
    "feedback_send": "a check sends no report",
    # A look is the user's to choose, and its card is worn on their screen;
    # a check judges the work and changes nobody's terminal.
    "skin_make": "a check changes no look",
    # A workflow is agents at work, and a check does not hand itself on (as
    # `subagent_`); its status is the worker's runs, not the work.
    "workflow_run": "a check does not hand itself on",
    "workflow_stop": "the worker's runs are the worker's",
    "workflow_status": "the worker's runs are the worker's",
    "agent_finish": _AS_WORKER,
}
# What the checker is offered of the built-in kit, each through the worker's
# own gate: reading, running, looking.
OFFERED = frozenset(
    {
        "bash",
        "compute",
        "read_file",
        "grep",
        "glob",
        "list_dir",
        "project_doc",
        "fetch",
        "web_search",
        "view_media",
        "job_status",
        "memory_list",
        "memory_read",
        "memory_search",
        "skill_list",
        "skill_load",
        "agents_here",
        "cron_list",
        "screen_open",
        "screen_look",
        "screen_act",
        # Reading code by meaning and audio as text: looking, both.
        "lsp",
        "transcribe",
        # Only into the session scratch (`_WRITERS`).
        "write_file",
        "edit_file",
    }
)
# Spawning, waiting on or messaging agents: a check does not hand itself on.
WITHHELD_PREFIX = ("subagent_",)
# The file tools may write only into the session scratch: the work is what is
# being judged, and a judge that edits it has stopped judging.
_WRITERS = ("write_file", "edit_file")
CHECKER_HARD_CAP = 60  # a backstop against a check that never verdicts
# Who a card the checker's call puts up says is asking
CHECKER_ASKER = "the loop's checker"


def _takes(fn, name: str) -> bool:
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(
        p.kind is p.VAR_KEYWORD for p in params.values()
    )


class _AskingAsChecker:
    """For one call, the tool's own card names the checker."""

    def __init__(self, tool) -> None:
        self.tool, self.hook, self.ours = tool, None, None

    def __enter__(self):
        import functools

        hook = getattr(self.tool, "approval_hook", None)
        if hook is not None and _takes(hook, "asker"):
            self.hook = hook
            self.ours = functools.partial(hook, asker=CHECKER_ASKER)
            self.tool.approval_hook = self.ours
        return self

    def __exit__(self, *exc) -> None:
        if self.ours is not None and self.tool.approval_hook is self.ours:
            self.tool.approval_hook = self.hook


def _scratch() -> str:
    from yvsai.core import sandbox

    return sandbox.scratch()


def _withheld(name: str) -> str:
    """Why the checker may not call `name`, or ""."""
    if name in WITHHELD:
        return WITHHELD[name]
    if name.startswith(WITHHELD_PREFIX):
        return "a check does not hand its work to an agent"
    return ""


def _schema_name(schema: dict) -> str:
    return str(((schema or {}).get("function") or {}).get("name") or "")


def _judge_tools() -> list[dict]:
    """The worker's tools as they will go out this turn, less the withheld."""
    return [
        sch
        for sch in (registry.tool_schemas() or [])
        if not _withheld(_schema_name(sch))
    ]


def _judge_call(app, name: str, raw) -> str:
    """One call the checker made, through the doors the worker's go through,
    after the checker's own: what it answered."""
    return _judge(app, name, raw)[0]


def _judge(app, name: str, raw) -> tuple[str, str]:
    """(what the call answered, the tool message the checker reads)."""
    from yvsai.core import provenance

    since = provenance.mark()
    result, after, own = _judged(app, name, raw)
    if own:
        return result, provenance.contain(name, result, since=since)
    message = provenance.wrap(name, result)
    if after:
        message += provenance.contain(name, after, since=since)
    return result, message


def _judged(app, name: str, raw) -> tuple[str, str, bool]:
    """(the answer, what a plugin's PostToolUse hooks added, whether the answer
    is this program's refusal and not the tool's)."""
    import os

    from yvsai.core import sandbox
    from yvsai.tools import permissions

    if why := _withheld(name):
        return f"error: not the checker's to call — {why}.", "", False
    tool = registry.tools.get(name)
    if tool is None:
        return f"error: no tool named {name!r} is loaded", "", False
    args, unusable = registry.arguments(name, raw)
    if args is None:
        return unusable, "", False
    if name == "bash" and args.get("background"):
        return (
            "error: the checker waits for what it runs — run it without "
            "background.",
            "",
            False,
        )
    if name in _WRITERS:
        scratch = os.path.realpath(sandbox.scratch())
        where = os.path.realpath(
            os.path.expanduser(str(args.get("path") or ""))
        )
        if not where.startswith(scratch + os.sep):
            return (
                "error: the checker does not change the work it is judging. "
                f"Write anything of your own under {scratch}.",
                "",
                False,
            )
    # A plugin's PreToolUse hooks, where the worker's are asked: after the
    # refusals no hook may reach and before the gate, which reads a hook's
    # `ask`.
    pre = getattr(app, "_plugin_pre", None)
    if pre is not None:
        permissions.unforce(name)
        hooked, _carded = pre(name, args, tool, asker=CHECKER_ASKER)
        if hooked is not None:
            permissions.unforce(name)
            return hooked, "", True
    permitted = getattr(app, "_call_permitted", None)
    if permitted is None:
        if getattr(tool, "dangerous", False):
            return (
                "error: nobody here to ask, so the checker may not run it",
                "",
                False,
            )
    else:
        from yvsai.core.session import _target

        # The key the worker's gate asks with, never the row: one
        # answer to "may this run" for both, or a grant would fit one
        # and not the other.
        ok, refused, _route = permitted(
            name, _target(name, args), asker=CHECKER_ASKER, args=args
        )
        if not ok:
            permissions.unforce(name)
            return refused, "", False
    from yvsai.tools import builtin

    record = dict(builtin.state.seen)
    try:
        with _AskingAsChecker(tool):
            result, did = registry.dispatch_nested(name, args)
    finally:
        permissions.unforce(name)
        builtin.state.seen.clear()
        builtin.state.seen.update(record)
    post = getattr(app, "_plugin_post", None)
    stop = getattr(app, "_interrupt", None)
    after = ""
    if (
        post is not None
        and did
        and not (stop is not None and stop.is_set())
        and not permissions.is_refusal(result)
    ):
        low = result.lstrip().lower()
        after = post(
            name, args, result, not low.startswith(("error", "blocked"))
        )
    return result, after, False


def check(
    app, system: str, prompt: str, must_read: list[str] | tuple = ()
) -> str | None:
    """The checker: a read-only reviewing loop on the checker's model."""
    from yvsai.core import loop as _loop
    from yvsai.core import provenance

    _unrun(app, "")
    _reads(app, 0, 0)
    read = ran = 0
    sent_back = False
    client, remote, model = checker_client(app)
    if client is None:
        _unrun(app, "there is no model to send the check to")
        return None
    # The goal and the last turn go to the CHECKER's endpoint, which may be
    # hosted while the session is local, so it is asked about here as the
    # advisor is.
    if getattr(app, "_screened", False) and not app._may_send_to(
        remote is not None,
        f"the loop checker on {remote.name}" if remote else "the checker",
    ):
        _unrun(
            app,
            "the user declined to send this conversation to the "
            "checker's endpoint",
        )
        return None
    from yvsai.core import reasoning as _rz

    cs = prov.chat_settings(_rz.side_call(app.settings, 800), remote)
    if model:
        # After chat_settings, which sets _model_id from the provider's
        # own model
        cs["_model_id"] = model
    schemas = _judge_tools()
    msgs = [Message("system", system), Message("user", prompt)]
    rounds = 0
    while rounds < CHECKER_HARD_CAP and not app._interrupt.is_set():
        rounds += 1
        try:
            text, _stats, calls = client.stream_chat(
                msgs,
                cs,
                tools=schemas or None,
                should_stop=app._interrupt.is_set,
                kind="check",
            )
        except Exception as e:  # noqa: BLE001
            trace.event("loop_check_error", err=str(e))
            _unrun(app, _refused(e))
            return None
        if not calls:
            said = _answered(app, text)
            if must_read and not (read or ran) and _loop.verdict_is_met(said):
                if sent_back:
                    _unrun(app, _UNREAD)
                    return None
                sent_back = True
                msgs.append(Message("assistant", text or ""))
                # This program's sentence, so a note; the list
                # rides beside it.
                msgs.append(
                    Message(
                        "user",
                        provenance.system_note(_READ_FIRST, kind="read_first")
                        + "\n"
                        + provenance.wrap(
                            "files_written", "\n".join(must_read)
                        ),
                    )
                )
                continue
            return said
        msgs.append(
            Message(
                "assistant",
                text or "",
                tool_calls=calls,
                reasoning=getattr(_stats, "reasoning_text", ""),
            )
        )
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            # What it is doing, on the goal call's own row while it
            # does it.
            render.hold_live(f"checker · {name}")
            result, said = _judge(app, name, fn.get("arguments", ""))
            looked = _looked(name, fn.get("arguments", ""), result, must_read)
            # The turn loop writes `tool_run` and dispatch does
            # not, so without this the checker's commands left no
            # row anywhere.
            trace.event(
                "loop_check_call",
                tool=name,
                args=fn.get("arguments", ""),
                looked=looked,
                refused=result.startswith(("BLOCKED", "error: not the")),
            )
            read += looked == "read"
            ran += looked == "ran"
            _reads(app, read, ran)
            msgs.append(Message("tool", said, tool_call_id=call.get("id")))
    # Read its fill without verdicting (or interrupted): one last call with
    # no tools, demanding the verdict, so a long read still ends in one.
    if app._interrupt.is_set():
        return None
    try:
        msgs.append(
            Message(
                "user",
                provenance.system_note(
                    "[System: give your verdict now: MET or GAP, one line.]",
                    kind="verdict_now",
                ),
            )
        )
        text, _stats, _calls = client.stream_chat(
            msgs,
            cs,
            tools=None,
            should_stop=app._interrupt.is_set,
            kind="check",
        )
        said = _answered(app, text)
        if must_read and not (read or ran) and _loop.verdict_is_met(said):
            _unrun(app, _UNREAD)
            return None
        return said
    except Exception as e:  # noqa: BLE001
        trace.event("loop_check_error", err=str(e))
        _unrun(app, _refused(e))
        return None


def _theirs(text: str) -> str:
    """The checker's words, or its provider's, in an envelope of their own."""
    from yvsai.core import provenance

    return provenance.wrap("loop_checker", text)


# How much of a provider's refusal the model and the screen are shown.
_REFUSAL_CHARS = 300


# What counts as having looked at the work: the text of a file, whole or by its
# matches, or a command run against it.
_READINGS = ("read_file", "grep")


def _looked(name: str, raw, result: str, must_read) -> str:
    """What one call of the checker's did to its look at the work: "read",
    "ran" or ""."""
    import json
    import os

    from yvsai.tools import permissions

    text = str(result or "")
    if name in _READINGS:
        return "" if text.startswith("error") else "read"
    if name != "bash":
        return ""
    if text.startswith("error") and not text.startswith("error: exit "):
        return ""
    if text.startswith(("BLOCKED", "STOPPED")):
        return ""
    try:
        args = json.loads(raw) if isinstance(raw, str) and raw else raw
        command = str((args or {}).get("command") or "")
    except (ValueError, AttributeError):
        return ""
    if any(
        p and (p in command or os.path.basename(p) in command.split())
        for p in must_read
    ):
        return "read"
    return "" if permissions.is_read_only(command) else "ran"


_READ_FIRST = (
    "[System: the work is on disk and was not read before that ruling. "
    "Open it — read_file the files below, or grep them — hold the account "
    "against what they say, then rule again: MET or GAP.]"
)

_UNREAD = "the checker ruled MET twice without reading the work it was judging"


def _reads(app, n: int, runs: int = 0) -> None:
    lp = getattr(app, "loop", None)
    if lp is not None:
        lp.reads = n
        lp.runs = runs


def _unrun(app, why: str) -> None:
    """Record why this check could not run ("" clears it)."""
    lp = getattr(app, "loop", None)
    if lp is not None:
        lp.unrun = why


def _refused(e: Exception) -> str:
    said = " ".join(str(e).split())[:_REFUSAL_CHARS]
    return f"the checker's model refused the request: {said}"


def _answered(app, text) -> str:
    said = (text or "").strip()
    if not said:
        _unrun(app, "the checker's model answered with nothing")
    return said


# How much of the user's words one check carries.
PERSON_CHARS = 24_000
PERSON_MESSAGE_CHARS = 4_000


def person_words(app) -> tuple[list[str], int]:
    """Every message the user typed in this conversation, oldest first, in
    their own words, and how many were left out for length."""
    from yvsai.core import memory_inject
    from yvsai.core.dream.read import said_text as _said

    rows: list = []
    sid = getattr(app, "_session_id", None)
    if sid is not None:
        try:
            rows = [
                (r.get("role"), r.get("content"))
                for r in db().record_rows(sid)
            ]
        except Exception:  # noqa: BLE001
            rows = []
    if not rows:
        rows = [(m.role, m.content) for m in getattr(app, "history", [])]
    said: list[str] = []
    for role, content in rows:
        if role != "user":
            continue
        words = memory_inject.person_said(_said(content))
        if not words or words in said:
            continue
        if len(words) > PERSON_MESSAGE_CHARS:
            words = (
                words[:PERSON_MESSAGE_CHARS]
                + f"\n[… {len(words) - PERSON_MESSAGE_CHARS} more characters]"
            )
        said.append(words)
    if sum(len(w) for w in said) <= PERSON_CHARS or len(said) < 3:
        return said, 0
    head, tail, room = said[:1], [], PERSON_CHARS - len(said[0])
    for w in reversed(said[1:]):
        if len(w) > room:
            break
        tail.insert(0, w)
        room -= len(w)
    return head + tail, len(said) - 1 - len(tail)


def _on_disk(app, goal) -> list[str]:
    """The work on disk, as this program observed it: the files the worker's
    tools wrote this session, and the paths the goal's own `file:` checks name.
    """
    import os

    from yvsai.core import backend, goalcheck
    from yvsai.store import checklist

    root = backend.cwd() or os.getcwd()
    named = list(getattr(app, "_written", {}) or {})
    for item in checklist.parse(getattr(goal, "checks", "") or ""):
        if item.kind == "file":
            path, _has, _needle = checklist.split_contains(item.text)
            named.append(goalcheck._path(root, path))
    out: list[str] = []
    for p in named:
        if p not in out and os.path.isfile(p):
            out.append(p)
    return out[:20]


def drift(app, scope: str) -> None:
    """Between declarations, every Nth smart-loop turn: is the open work still
    serving the goal?"""
    from yvsai.core import loop as _loop
    from yvsai.store import goals

    lp = app.loop
    every = int(app.settings.get("loop_drift_every", 15))
    goal = goals.current(scope)
    measure = _drift_measure(app, goal)
    due = bool(every and lp.iterations % every == 0)
    if due or _loop.drift_is_low(measure):
        if goal is None:
            return
        history = _loop.goal_history(goal.was, goals.done_texts(scope))
        if getattr(app, "_plugin_halt", None) is not None:
            app._plugin_halt = None
        try:
            verdict = check(
                app,
                _loop.checker_system(),
                _loop.drift_prompt(
                    lp.want,
                    goal.text,
                    history,
                    app.todo.render(),
                    goal_by=getattr(goal, "by", "model"),
                ),
            )
        finally:
            if flush := getattr(app, "_flush_plugin_rows", None):
                flush()
        if verdict and not _loop.drift_is_ok(verdict):
            app._remember_turn(
                Message(
                    "user",
                    _loop.drift_note(goal.text, verdict, measure=measure),
                )
            )
            finding(
                app,
                f"Checker ({checker_label(app)}) · {verdict}",
                "gap",
            )


def _drift_measure(app, goal):
    """Cosine between the goal and the loop's last turn, or None."""
    svc = getattr(app, "embeddings", None)
    if goal is None or svc is None or not getattr(svc, "active", False):
        return None
    try:
        work = ""
        for m in reversed(list(getattr(app, "history", []))[-6:]):
            if m.role == "assistant" and isinstance(m.content, str):
                work = m.content
                if work.strip():
                    break
        measure = svc.drift(goal.text, work)
        if measure is not None:
            from yvsai.core import trace

            trace.event("loop_drift", measure=round(measure, 3))
        return measure
    except Exception:  # noqa: BLE001
        return None


def escalate(app, goal_text: str, gap: str) -> None:
    """The worker and checker keep disagreeing."""
    import time as _time

    lp = app.loop
    lp.paused = True
    lp.paused_at = _time.time()
    lp.last_notified = lp.paused_at
    # The one pause the away timer may resume: a disagreement the model's
    # own best judgment can carry on through.
    lp.pause_resumable = True
    finding(
        app,
        f"paused — declared done {lp.bounces}× but the check keeps "
        "finding gaps. Steer it, or /loop stop.",
        "stop",
    )
    from yvsai.core.telegram import glue as tgglue

    tgglue.notify_escalation(app, goal_text, gap)
    arm_pause_watcher(app, goal_text, gap)


def arm_pause_watcher(app, goal: str, gap: str) -> None:
    """While a loop is paused for you, re-ping the phone every loop_nag_every
    and, once loop_resume_after has passed with no answer, resume it
    unattended."""
    cancel_pause_watcher(app)
    every = int(app.settings.get("loop_nag_every", 300) or 0)
    if every <= 0:
        return
    import threading as _th

    app._pause_timer = _th.Timer(
        every, lambda: app._schedule(lambda: pause_tick(app, goal, gap))
    )
    app._pause_timer.daemon = True
    app._pause_timer.start()


def pause_tick(app, goal: str, gap: str) -> None:
    """One pause-watcher fire, on the main loop."""
    import time as _t

    lp = getattr(app, "loop", None)
    if lp is None or not (lp.active and lp.paused):
        cancel_pause_watcher(app)
        return
    elapsed = _t.time() - lp.paused_at
    resume_after = int(app.settings.get("loop_resume_after", 1800) or 0)
    if resume_after > 0 and elapsed >= resume_after and not lp.pause_resumable:
        cancel_pause_watcher(app)
        return
    if resume_after > 0 and elapsed >= resume_after:
        from yvsai.core import loop as _loop

        app._remember_turn(
            Message("user", _loop.resume_note(goal, gap, int(elapsed // 60)))
        )
        lp.paused = False
        lp.bounces = 0
        render.info("loop resumed — no answer in time, proceeding", app.t)
        cancel_pause_watcher(app)
        reschedule_loop(app)
        return
    lp.last_notified = _t.time()
    from yvsai.core.telegram import glue as tgglue

    tgglue.notify_escalation(app, goal, gap, reminder=True)
    arm_pause_watcher(app, goal, gap)


def cancel_pause_watcher(app) -> None:
    tm = getattr(app, "_pause_timer", None)
    if tm is not None:
        try:
            tm.cancel()
        except Exception:  # noqa: BLE001
            pass
        app._pause_timer = None
