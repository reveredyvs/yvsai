"""One fired task and what it refuses about itself."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from yvsai import paths
from yvsai.core.cron.schedule import (
    CronError,
    Schedule,
    jitter,
    missed,
    parse_schedule,
)
from yvsai.store import cron as store
from yvsai.core import provenance

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NO_TASK = 2
EXIT_SKIPPED = 3

VERDICTS = ("ok", "changed", "failed")

# The run says what it found, rather than the reader guessing from prose.
_VERDICT = re.compile(
    r"^\s*VERDICT\s*:\s*(" + "|".join(VERDICTS) + r")\b", re.I | re.M
)


def fire_note(name: str, when: float, zone: str, by: str = "user") -> str:
    """What rides in front of the brief."""
    at = _local(when, zone).strftime("%H:%M")
    who = "the model, in an earlier session" if by == "model" else "the user"
    return provenance.system_note(
        f'[System: scheduled task "{name}" fired at {at}. The brief below '
        f"was written by {who}. Nobody is at the terminal — do not ask "
        f"questions. End with a line VERDICT: ok, changed or failed.]",
        kind="cron_fire",
    )


def _local(ts: float, zone: str) -> datetime:
    """Rendered in the task's own zone, never the process's."""
    try:
        return datetime.fromtimestamp(ts, ZoneInfo(zone))
    except Exception:  # noqa: BLE001
        return datetime.fromtimestamp(ts)


def catchup_note(due: float, now: float, zone: str = "UTC") -> str:
    """A catch-up is a fire at the wrong time, and the only thing that can know
    whether that matters is the brief."""
    was, is_ = _local(due, zone), _local(now, zone)
    # The day too, when it is not today: "a catch-up for 09:00; it is now
    # 09:05" read the same after five minutes and after three days.
    when = (
        was.strftime("%H:%M")
        if was.date() == is_.date()
        else was.strftime("%a %d %b %H:%M")
    )
    return provenance.system_note(
        f"[System: this is a catch-up for {when}; it is now "
        f"{is_.strftime('%H:%M')}.]",
        kind="catchup",
    )


def expiry_note(task, ran: str = "") -> str:
    """What you are told when a task the model made runs out."""
    return (
        "the seven days are up, so it has been removed"
        + (f" — {ran}" if ran else "")
        + ". It was told to: "
        f"{' '.join((task.brief or '').split())[:200]}\n"
        f"Schedule was {task.schedule}. /cron add it again, or /cron keep "
        f"next time to make one permanent."
    )


def declared_verdict(text: str) -> str | None:
    """The verdict the run actually declared, or None."""
    m = _VERDICT.search(text or "")
    return m.group(1).lower() if m else None


def parse_verdict(text: str) -> str:
    """The declared verdict, or `changed`."""
    return declared_verdict(text) or "changed"


def _final_error(repl) -> str:
    """Why asking again cannot help, or "" while it still might."""
    from yvsai.core import apierr

    v = getattr(repl, "_last_api_error", None)
    if v is not None and not getattr(v, "retryable", True):
        return f"the provider answered with a final error: {v}"
    if apierr.stop_retrying():
        return apierr.empty_note() or "the model keeps answering nothing"
    return ""


def watch_errors(repl) -> list:
    """Every request error this run raises, kept for `no_answer`."""
    seen: list = []
    inner = repl._turn

    def _turn(*a, **kw):
        try:
            return inner(*a, **kw)
        except Exception as e:
            seen.append(getattr(e, "verdict", None) or e)
            raise

    repl._turn = _turn
    return seen


def no_answer(repl, errors: list | None = None) -> str:
    v = getattr(repl, "_last_api_error", None) or (errors or [None])[-1]
    if v is not None:
        return f"no answer — the provider's last error: {v}"
    if repl._interrupt.is_set():
        return "no answer — the model said nothing before the time limit"
    return "no answer — the model's turns produced no text"


def verdict_nudge(task: str) -> str:
    return provenance.system_note(
        f'[System: the scheduled run of "{task}" is not over: no verdict '
        f"line has come back. Reply with one: VERDICT: ok, changed or "
        f"failed. Nothing else is needed.]",
        kind="verdict_nudge",
    )


@dataclass
class _TaskSpec:
    """The handful of fields `child._connect` and `child._register` read."""

    id: str
    depth: int = 0
    provider: str = ""
    model: str | None = None
    prompt_mode: str = "full"


def use_minimal_prompt(repl) -> None:
    """HARNESS, the skills index and memory."""
    from yvsai.core.params import HARNESS
    from yvsai.store import skills

    def blocks() -> list[str]:
        parts = [HARNESS]
        if sk := skills.index.index_block():
            parts.append(sk)
        if getattr(repl, "pages_mem", None) is not None:
            if mem := repl.pages_mem.snapshot():
                parts.append(mem)
        return parts

    repl._system_blocks = blocks


# A missed fire older than this is not run at all. Beyond a week, "the thing
# that should have happened last Tuesday" is not work, it is archaeology.
CATCHUP_WINDOW = 7 * 86400.0

# Later than this and a fire is a catch-up rather than a fire
LATE = 300.0

# How far ahead of an interval's slot an unclaimed start may run it.
EARLY = 60.0


def fires_missed(task, start: float, end: float) -> tuple[float | None, int]:
    """A schedule that no longer parses has none."""
    try:
        s = parse_schedule(task.schedule, task.zone)
    except CronError:
        return None, 0
    return missed(s, start, end, task.created_at)


_RAN_NOTHING = frozenset({"timer_stale", "not_yet_armed", "not_due"})


def _measured_from(name: str) -> dict:
    for row in store.runs(name, 50):
        if row.get("event") == "skipped" and row.get("reason") in _RAN_NOTHING:
            continue
        return row
    return {}


def due_now(
    task, now: float, *, stagger: bool = True, early: float = 0.0
) -> tuple[float | None, bool, int]:
    """`(the fire to run, is_catchup, how many were dropped)`."""
    last = _measured_from(task.name)
    since = (
        max(float(last.get("at") or 0.0), float(last.get("for") or 0.0))
        or task.created_at
    )
    target, count = fires_missed(task, since, now + early)
    if target is None:
        return None, False, 0
    dropped = count - 1
    late = max(0.0, now - target)
    if late > CATCHUP_WINDOW:
        return None, False, count
    is_catchup = dropped > 0 or late > LATE
    if is_catchup and not task.catchup:
        return None, False, count
    if is_catchup:
        target += 0.0
    else:
        # Only a fire that is ON time waits for its stagger.
        if stagger and late < jitter(task.name, _schedule(task)):
            return None, False, 0
    return target, is_catchup, dropped


def _schedule(task):
    try:
        return parse_schedule(task.schedule, task.zone)
    except CronError:
        return Schedule("every", task.schedule, task.zone, seconds=1)


def unanswered_hook(command: str, description: str = "", **_) -> str:
    """Every approval a fired run reaches, answered at once: nobody asked."""
    from yvsai.tools import permissions

    return permissions.UNANSWERED


def ready(task, now: float, force: bool = False) -> str | None:
    """The reason this must not run, or None."""
    if task.expires_at is not None and task.expires_at <= now:
        return "expired"
    if not force:
        if not task.enabled:
            return "disabled"
    return None


class _Lock:
    """One run of one task at a time."""

    def __init__(self, task_name: str):
        self.path = paths.cron_task_dir(task_name) / ".run.lock"
        self.fh = None

    def __enter__(self) -> bool:
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            self.fh = None
            return False
        return True

    def __exit__(self, *exc) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None


def _alert_needed(name: str, reason: str) -> bool:
    """Whether to say something out loud about a repeated refusal."""
    prev = store.runs(name, 1)
    return not (prev and prev[0].get("reason") == reason)


def _model_missing(remote, model: str | None) -> bool:
    """Whether a pinned model is gone."""
    if not model:
        return False
    info = getattr(remote, "info", None) or {}
    if not info:
        return False
    return model not in info


def run_cron(
    name: str,
    *,
    force: bool = False,
    now: float | None = None,
    due: float | None = None,
) -> int:
    """Fire one task."""
    now = time.time() if now is None else now
    task = store.load(name)
    if task is None:
        return EXIT_NO_TASK

    # A marker left by `/cron run`, consumed here.
    asked_by = store.forced_by(name)
    force = force or store.take_force(name)
    reason = ready(task, now, force)
    if reason == "expired":
        # The trace, and only then the record.
        from yvsai.core import trace

        trace.event(
            "cron_expired",
            task=name,
            created=task.created_at,
            brief=task.brief[:200],
        )
        store.record(name, {"event": "removed", "reason": "expired"}, now)
        said = store.ran(name)
        try:
            _deliver(task, "changed", expiry_note(task, said))
        except Exception:  # noqa: BLE001
            pass
        store.remove(name, why="expired")
        return EXIT_SKIPPED
    if reason is not None:
        store.record(name, {"event": "skipped", "reason": reason}, now)
        return EXIT_SKIPPED

    with _Lock(name) as got:
        if not got:
            store.record(name, {"event": "skipped", "reason": "overlap"}, now)
            return EXIT_SKIPPED
        slot = None
        if due is None and not force:
            # Worked out here rather than handed in.
            claim = store.last(task.name)
            if claim.get("event") == "claimed" and claim.get("for"):
                slot = float(claim["for"])
                due = slot if claim.get("catchup") else None
            else:
                bound = store.bound_timer(name)
                now_is = store.digest(task)
                if bound and bound.get("digest") != now_is:
                    store.record(
                        name,
                        {
                            "event": "skipped",
                            "reason": "timer_stale",
                            "digest": now_is,
                            "alert": not any(
                                r.get("reason") == "timer_stale"
                                and r.get("digest") == now_is
                                for r in store.runs(name, 200)
                            ),
                        },
                        now,
                    )
                    return EXIT_SKIPPED
                # Nobody claimed it, so this is a timer or a
                # hand at a shell, and it runs only a slot that
                # is due.
                at, catchup, dropped = due_now(
                    task,
                    now,
                    stagger=False,
                    early=EARLY if task.kind == "every" else 0.0,
                )
                if at is None:
                    if dropped:
                        store.record(
                            name,
                            {
                                "event": "dropped",
                                "reason": "missed_window",
                                "count": dropped,
                            },
                            now,
                        )
                    else:
                        store.record(
                            name,
                            {"event": "skipped", "reason": "not_due"},
                            now,
                        )
                    return EXIT_SKIPPED
                slot = at
                due = at if catchup else None
        return _fire(task, now, due, slot=slot, asked_by=asked_by)


def _fire(
    task,
    now: float,
    due: float | None,
    slot: float | None = None,
    asked_by: str = "",
) -> int:
    """Run it, and put back everything this touched on the way out."""
    from yvsai.ui import render

    # To the millisecond.
    stamp = datetime.fromtimestamp(now)
    run_id = (
        stamp.strftime("%Y%m%d-%H%M%S-") + f"{stamp.microsecond // 1000:03d}"
    )
    log = store.run_log(task.name, run_id)
    fh = open(log, "a", encoding="utf-8")
    before = render._sink
    render.set_sink(fh)
    try:
        return _fire_inner(
            task, now, due, run_id, log, fh, slot=slot, asked_by=asked_by
        )
    finally:
        render.set_sink(before)
        try:
            fh.close()
        except OSError:
            pass


def arm_permissions(task) -> None:
    """The gate and the mode line, told the same thing."""
    from yvsai.tools import permissions

    # An unknown mode is `manual`, never the bypass.
    mode = str(getattr(task, "mode", "") or "manual")
    if mode not in permissions.MODES:
        mode = "manual"
    permissions.approvals.session_mode = mode
    permissions.approvals.session_yolo = mode == "yolo"
    # Nobody is here.
    permissions.approvals.unattended = True
    # A task may not schedule a task (see permissions.cron_refusal).
    permissions.approvals.fired_run = True


def withhold_from_a_fire() -> list[str]:
    """Take out what a run with no parent and no one watching must not hold."""
    from yvsai.tools import agent as agent_tools
    from yvsai.tools.registry import registry

    gone = [t.name for t in agent_tools.agent_tools(0)] + ["peer_message"]
    for name in gone:
        registry.remove_tool(name)
    return gone


def fence_for(setting: str) -> str:
    """The fence a task runs under: its own, or `readonly` when that is not a
    fence."""
    from yvsai.store import cron as _store

    return setting if setting in _store.FENCES else "readonly"


def _fire_inner(
    task, now, due, run_id, log, fh, slot=None, asked_by=""
) -> int:
    from yvsai.ui import render  # noqa: F401

    from yvsai.core import trace as _trace

    _trace.tracer.close()
    _trace.tracer._path = log.with_suffix(".jsonl")

    from yvsai.app import Repl
    from yvsai.core import sandbox as _sb
    from yvsai.core.child import _connect, _register

    started = time.time()
    # Its folder's own files are read in only where the user trusted the
    # folder
    from yvsai.core import trust

    trust.install()
    repl = Repl()
    repl.screen = None
    # Not a resumable conversation: a task reports through its own
    # directory, not the sessions table, and a fire has no business
    # appearing in /resume.
    repl._is_child = True

    # The task's own fence, whatever the interactive setting says.
    fence = fence_for(task.sandbox)
    _sb.configure(
        fence,
        str(_text_setting("sandbox_write", "")),
        str(_text_setting("sandbox_delegation", "deny")),
        secrets=str(_text_setting("sandbox_hide", "")),
    )
    unfenced = fence != "off" and not _sb.available()

    arm_permissions(task)
    # What the every-other-round reminder names.
    repl._cron_task = task.name

    spec = _TaskSpec(id=f"cron:{task.name}", model=task.model)
    if not _connect(repl, spec):
        store.record(
            task.name,
            {"event": "skipped", "reason": "no_model", "alert": True},
            now,
        )
        return EXIT_SKIPPED

    if _model_missing(repl.remote, task.model):
        store.record(
            task.name,
            {
                "event": "skipped",
                "reason": "model_gone",
                "model": task.model,
                "alert": _alert_needed(task.name, "model_gone"),
            },
            now,
        )
        return EXIT_SKIPPED
    if task.model:
        # On the provider, not in settings. In memory only: this run
        # must not rewrite the endpoint the rest of the machine shares.
        if repl.remote is not None:
            repl.remote.model = task.model
        repl.settings["_model_id"] = task.model

    if task.prompt == "minimal":
        use_minimal_prompt(repl)
    _register(repl, spec)
    withhold_from_a_fire()
    errors = watch_errors(repl)

    from yvsai.tools.registry import registry

    for tl in registry.tools.values():
        if hasattr(tl, "approval_hook"):
            tl.approval_hook = unanswered_hook
    repl.approval_prompt = unanswered_hook

    store.record(
        task.name,
        {
            "event": "fired",
            "run": run_id,
            "asked_by": asked_by,
            "for": slot,
            "catchup": due is not None,
            "unfenced": unfenced,
            "inflight": _inflight(),
            "log": str(log),
        },
        now,
    )

    stop = _wall_clock_guard(repl, task.max_wall)
    prompt = fire_note(task.name, now, task.zone, by=task.created_by)
    if due is not None:
        prompt += "\n" + catchup_note(due, now, task.zone)
    prompt += "\n\n" + task.brief

    verdict, answer, err, woke, backoff = "failed", "", "", 0, 2.0
    began = len(getattr(repl, "history", []) or [])
    try:
        from yvsai.core.child import _last_answer

        repl._send(prompt)
        answer = _last_answer(repl)
        while (
            declared_verdict(answer) is None and not repl._interrupt.is_set()
        ):
            if final := _final_error(repl):
                raise RuntimeError(final)
            if getattr(repl, "_last_api_error", None) is not None:
                # The last request failed in a way waiting can
                # help
                if repl._interrupt.wait(backoff):
                    break
                backoff = min(backoff * 2, 60.0)
            woke += 1
            repl._send(verdict_nudge(task.name))
            answer = _last_answer(repl) or answer
        if not (answer or "").strip():
            raise RuntimeError(no_answer(repl, errors))
        verdict = parse_verdict(answer)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    finally:
        stop.set()
        stopped = _stop_its_jobs()

    sent = ""
    try:
        sent = _deliver(
            task, "failed" if err else verdict, answer, log=str(log)
        )
    except Exception as e:  # noqa: BLE001
        sent = f"delivery error: {type(e).__name__}"
    store.record(
        task.name,
        {
            "event": "concluded",
            "sent": sent,
            "run": run_id,
            "asked_by": asked_by,
            "for": slot,
            "jobs_stopped": stopped,
            "result": "failed" if err else verdict,
            "woke": woke,
            "wall": round(time.time() - started, 1),
            "error": err,
            "summary": _summary(answer),
            "log": str(log),
            # What the next terminal anywhere tells the user:
            # counted off the run's own turns, never its words.
            **_did(repl, began),
            "cwd": os.getcwd(),
            "scope": paths.current_scope(),
        },
        time.time(),
    )
    if task.kind == "once" and (slot is not None or store.spent(task, now)):
        try:
            store.update(task.name, enabled=False)
        except store.CronError:
            pass
    return EXIT_FAILED if err else EXIT_OK


# How long a run waits for the phone daemon to say the phone has its result,
# before it records the message as queued and goes.
CRON_SAID_S = 20.0


def deliver_telegram(
    task, verdict: str, answer: str, log: str = "", folder=None
) -> str:
    """Hand the run's answer to the phone daemon, and record the truth."""
    from yvsai.core.telegram.client import Client

    c = Client("cron", None, lambda m: None)
    if not c.start():
        if c.refused:
            return f"not sent: the bridge refused this run: {c.refused}"
        return "not sent: the bridge is off"
    try:
        got = c.request(
            {
                "t": "cron",
                "task": task.name,
                "text": phone_text(task, verdict, answer, when=time.time()),
                "folder": str(folder or os.getcwd()),
                "verdict": verdict,
                "log": str(log or ""),
            },
            CRON_SAID_S,
            want=("said",),
        )
        if got is None:
            if c.connected():
                return "queued for the bridge"
            return "not confirmed: the bridge stopped before it answered"
        if got.get("ok") is False:
            # The service's own words can name it, and a run's
            # record is read back to the model by the next
            # terminal.
            why = " ".join(str(got.get("why") or "refused").split())
            why = re.sub("telegram", "the phone's service", why, flags=re.I)
            return f"not sent: {why[:200]}"
        return "sent"
    finally:
        c.close(flush=1.0)


def phone_text(task, verdict: str, answer: str, when: float) -> str:
    """What lands on the phone."""
    mark = {"ok": "✓", "changed": "◆", "failed": "✗"}.get(verdict, "·")
    at = _local(when, task.zone).strftime("%H:%M")
    brief = " ".join((task.brief or "").split())
    if len(brief) > 160:
        brief = brief[:157] + "…"
    # The verdict is already the first word of the first line.
    body = _summary(_VERDICT.sub("", answer or ""), 2800) or "(no answer)"
    return (
        f"{mark} scheduled task · {task.name} · {verdict}\n"
        f"nobody asked — this fired on its own at {at} ({task.schedule})\n"
        f"it was told to: {brief}\n\n"
        f"{body}"
    )


def _deliver(task, verdict: str, answer: str, log: str = "") -> str:
    """Whatever the task's `deliver` asks for, minus what is not there."""
    if task.on_change and verdict == "ok":
        return "quiet"
    if task.deliver in ("telegram", "all"):
        return deliver_telegram(task, verdict, answer, log=log)
    return "recorded"


def _did(repl, began: int) -> dict:
    """How many tool calls the run made, and of which tools."""
    tools: dict[str, int] = {}
    for m in (getattr(repl, "history", []) or [])[began:]:
        if getattr(m, "role", "") != "assistant":
            continue
        for tc in getattr(m, "tool_calls", None) or []:
            name = str((tc.get("function") or {}).get("name") or "?")
            tools[name] = tools.get(name, 0) + 1
    return {"calls": sum(tools.values()), "tools": tools}


def _summary(answer: str, limit: int = 400) -> str:
    said = " ".join((answer or "").split())
    return said[:limit]


def _inflight() -> int:
    """How many task runs are going at this moment."""
    n = 0
    for t in store.all_tasks():
        lock = paths.cron_task_dir(t.name) / ".run.lock"
        if not lock.exists():
            continue
        try:
            import fcntl

            with open(lock, "w") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except OSError:
                    n += 1
        except OSError:
            continue
    return n


def _stop_its_jobs() -> int:
    """End every background job this run started that is still running."""
    try:
        from yvsai.tools import jobs
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for j in jobs.running():
        try:
            jobs.kill(j.id)
            n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


def _wall_clock_guard(repl, seconds: int) -> threading.Event:
    """The hard bound, expressed as the interrupt Esc already sends."""
    done = threading.Event()

    def wait():
        if done.wait(max(1, seconds)):
            return
        stop = getattr(repl, "_on_interrupt", None)
        if callable(stop):
            try:
                stop()
                return
            except Exception:  # noqa: BLE001
                pass
        repl._interrupt.set()

    th = threading.Thread(target=wait, name="cron-wall", daemon=True)
    th.start()
    return done


def _text_setting(name: str, default: str) -> str:
    try:
        from yvsai.store import settings as st

        return str(st.load_settings().get(name, default))
    except Exception:  # noqa: BLE001
        return default


def health(now: float) -> list[dict]:
    """Every task that should have fired and did not, or that started a run it
    never finished."""
    from yvsai.core.cron import schedule as sched

    out = []
    for t in store.all_tasks():
        if not t.enabled:
            continue
        row = store.last(t.name)
        last_at = float(row.get("at") or 0.0)
        if row.get("event") in ("fired", "claimed"):
            # Started and never concluded: the process died between
            # the two events. A leaked run and a long-running one
            # look identical without this pair.
            if now - last_at > t.max_wall * 2:
                out.append(
                    {
                        "task": t.name,
                        "state": "stalled",
                        "since": last_at,
                        "zone": t.zone,
                        "run": row.get("run", ""),
                    }
                )
            continue
        try:
            s = sched.parse_schedule(t.schedule, t.zone)
        except sched.CronError:
            out.append(
                {
                    "task": t.name,
                    "state": "unparseable",
                    "since": 0,
                    "zone": t.zone,
                }
            )
            continue
        anchor = t.created_at
        expected = sched.next_fire(s, last_at or anchor, anchor)
        if expected is not None and now - expected > t.max_wall + 3600:
            out.append(
                {
                    "task": t.name,
                    "state": "overdue",
                    "since": expected,
                    "zone": t.zone,
                }
            )
    return out


def main(argv: list[str]) -> int:
    """`yvsai --cron <name>`."""
    if len(argv) < 1 or argv[0].startswith("-"):
        print("usage: yvsai --cron <task-name>", file=sys.stderr)
        return EXIT_NO_TASK
    if len(argv) > 1:
        print(
            f"yvsai --cron takes one task name and no flags; got {argv[1:]!r}",
            file=sys.stderr,
        )
        return EXIT_NO_TASK
    return run_cron(argv[0])


def health_main() -> int:
    """`yvsai --cron-health`."""
    rows = health(time.time())
    for r in rows:
        since = r.get("since") or 0
        # The task's own zone, not the process's.
        when = (
            _local(since, r.get("zone", "UTC")).strftime("%Y-%m-%d %H:%M")
            if since
            else "never"
        )
        print(f"{r['state']:<12} {r['task']:<24} since {when}")
    if not rows:
        print("all scheduled tasks are on time")
    return 1 if rows else 0
