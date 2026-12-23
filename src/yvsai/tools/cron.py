"""The three scheduling tools. Announced and traced."""

from __future__ import annotations

import re

import time

from yvsai.core.cron import schedule as sched
from yvsai.core.cron import export as cron_export
from yvsai.store import cron as store
from yvsai.tools.registry import Tool

# Shown when a task is created or deleted.
on_change = None

# Asks the user whether to keep a task whose time comes after its seven days
keep_hook = None

stop_hook = None


def _announce(kind: str, name: str, detail: str) -> None:
    from yvsai.core import trace

    trace.event("cron_" + kind, task=name, detail=detail)
    if on_change:
        try:
            on_change(kind, name, detail)
        except Exception:  # noqa: BLE001
            pass


_FIRES = re.compile(r"^(scheduled|edited) .*?\. Next fires: (.*?)\. ", re.S)

# install_timer's: `wrote <file>, <file> and <how>.` or `…, but <why>`.
_WROTE = re.compile(r"^wrote (.*?)( and .*|, but .*)$", re.S)


def _preview(task, now: float, count: int = 3) -> str:
    """The next few fires, in the task's own wall clock."""
    try:
        s = sched.parse_schedule(task.schedule, task.zone)
    except sched.CronError as e:
        return f"(cannot compute: {e})"
    fires = sched.next_fires(s, now, count, anchor=task.created_at)
    if not fires:
        return "never again"
    said = ", ".join(store.local_time(f, task.zone) for f in fires)
    if sched.happens_twice(s):
        said += " (the first of the two — the clocks go back that night)"
    return said


_CREATE_PARAMS = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "short kebab-case name; it is the directory the "
            "task lives in, and re-using one EDITS that task",
        },
        "schedule": {
            "type": "string",
            "description": "when: a delay for one shot (`30m`), an exact "
            "local time for one shot (`at 2026-11-26 14:30`, or `at 14:30` "
            "for the next one), an interval (`every 2h`), or five cron "
            "fields in local time (`0 9 * * 1-5`)",
        },
        "brief": {
            "type": "string",
            "description": "what the run should do, written for someone with "
            "no memory of this conversation — it runs alone, hours from "
            "now, and nothing else will explain it",
        },
        "deliver": {
            "type": "string",
            "enum": list(store.DELIVER),
            "description": "where the answer goes besides the run log: "
            "`session` (this conversation, where you will see each result), "
            "`telegram` or `all` (this conversation and the user's phone), "
            "or `file` (the log only — nobody is told). Default `all`",
        },
        "on_change": {
            "type": "boolean",
            "description": "only deliver when the run reports something "
            "other than `ok` — for a check that is quiet most days",
        },
        "sandbox": {
            "type": "string",
            "enum": list(store.FENCES),
            "description": "kernel write-fence for this task's shell: "
            "workspace (default), readonly, or off. readonly writes only "
            "its scratch ($TMPDIR): a program that writes /tmp itself, "
            "xvfb-run among them, fails there",
        },
        "prompt": {
            "type": "string",
            "enum": list(store.PROMPTS),
            "description": "`full` (default) gives the run the whole system "
            "prompt; `minimal` drops persona, memory and lessons, which is "
            "cheaper per fire and right for a narrow check",
        },
        "mode": {
            "type": "string",
            "enum": list(store.MODES),
            "description": "`yolo` (default) acts without asking inside its "
            "fence; `manual` asks, and since nobody is there it STALLS on "
            "anything it was not granted and reports what it needed",
        },
        "catchup": {
            "type": "boolean",
            "description": "run once on the next start if a fire was missed "
            "while nothing was running (default true)",
        },
    },
    "required": ["name", "schedule", "brief"],
}


class CronCreate(Tool):
    display = "Schedule"
    name = "cron_create"
    dangerous = True
    description = (
        "Schedule a brief to run on its own, in a fresh session with no "
        "terminal. Re-using a name edits that task — only a task you made "
        "that is still temporary; one the user made or kept is theirs.\n"
        "The brief is the whole instruction: the run has none of this "
        "conversation, so name the files, the commands and what a good "
        "outcome looks like.\n"
        "A task you create expires after seven days unless the user "
        "keeps it — say so when you schedule one. If its time comes after "
        "those seven days, or it repeats more than a week apart, the user "
        "is asked on a card whether to keep it, and the result says what "
        "they chose: tell them. It runs while yvsai is open; install_timer "
        "makes it run when yvsai is closed."
    )
    parameters = _CREATE_PARAMS

    def header(self, args: dict) -> str:
        """What an approval is for: the name, when, and the brief itself."""
        brief = " ".join(str(args.get("brief", "")).split())
        return f"{args.get('name', '')} · {args.get('schedule', '')} · {brief}"

    def view(self, args: dict, result: str) -> dict | None:
        """When it next fires, and the fires after it behind the fold."""
        m = _FIRES.search(str(result or ""))
        if not m:
            return None
        verb, fires = m.group(1), m.group(2).split(" (")[0]
        times = [f.strip() for f in fires.split(",") if f.strip()]
        if not times or times[0] == "never again":
            what = "never fires"
        else:
            what = f"next {times[0]}"
        items = [f"{verb}: {args.get('schedule', '')}".rstrip(": ")]
        items += [f"then {t}" for t in times[1:]]
        # Below 96 columns the short form is drawn, and the field there
        # is as narrow as 15 cells: a date does not fit, the word does.
        return {"kind": "text", "summary": what, "short": verb, "items": items}

    def run(self, name: str = "", schedule: str = "", brief: str = "", **kw):
        said = (brief or "").strip()
        if not said:
            return "error: a task with no brief has nothing to do"
        fields = {
            k: kw[k]
            for k in (
                "mode",
                "deliver",
                "on_change",
                "sandbox",
                "prompt",
                "catchup",
            )
            if k in kw and kw[k] is not None
        }
        now = time.time()
        # Every store call inside one try. `load` validates the name
        # too, so an existence check outside this block raised
        # CronError straight through `run()`.
        try:
            existing = store.load(name)
            if refused := not_the_models(existing, "edit"):
                return refused
            if existing is not None:
                # What an edit leaves alone is still what the
                # run gets, so it is what the session bound is
                # asked about.
                for key in ("mode", "sandbox"):
                    fields.setdefault(key, getattr(existing, key))
            fields, bounded = _bound_to_session(fields)
            from yvsai import paths

            task = store.save(
                name,
                schedule,
                said,
                by="model",
                now=now,
                session=paths.current_session(),
                **fields,
            )
        except store.CronError as e:
            return f"error: {e}"
        nxt = _preview(task, now)
        _announce(
            "edit" if existing else "create",
            task.name,
            f"{task.schedule} · next {nxt}",
        )
        verb = "edited" if existing else "scheduled"
        standing = _standing(task, now)
        if _past_its_week(task, now):
            standing = _ask_to_keep(task, now, existing)
        return (
            f"{verb} {task.name}: {task.schedule}. Next fires: {nxt}. "
            + standing
            + (
                f" {_lasting(now_t)}"
                if (now_t := store.load(task.name))
                else ""
            )
            + (f" {bounded}" if bounded else "")
        )


def not_the_models(task, verb: str) -> str | None:
    """The refusal for a task the model may not touch, or None."""
    if task is None:
        return None
    if task.created_by == "model" and task.expires_at is not None:
        return None
    whose = (
        "the user made it"
        if task.created_by == "user"
        else ("the user kept it with /cron keep, which makes it theirs")
    )
    return (
        f"error: cannot {verb} {task.name}: {whose}. Ask them to change it "
        f"with /cron, or schedule a new task under another name."
    )


def _standing(task, now: float) -> str:
    """What bounds this task, read off the saved task rather than recited."""
    if task.expires_at is None:
        return ""
    said = (
        f"It expires {store.local_time(task.expires_at, task.zone)} — a "
        f"task you make lasts 7 days — unless the user runs /cron keep "
        f"{task.name}."
    )
    try:
        s = sched.parse_schedule(task.schedule, task.zone)
        nxt = sched.next_fire(s, now, task.created_at)
    except sched.CronError:
        nxt = None
    if nxt is not None and nxt > task.expires_at:
        said += (
            " Its time comes after that, so it will not run unless the "
            "user keeps it."
        )
    return said


def _lasting(task) -> str:
    """What will fire this task, and where its answer goes then."""
    bound = store.bound_timer(task.name)
    if not bound:
        return (
            "No OS timer: it fires only while yvsai is open in this "
            "project; install_timer makes it fire with yvsai closed."
        )
    kind = str(bound.get("kind") or "OS")
    if bound.get("digest") != store.digest(task):
        return (
            f"Its {kind} timer was approved for an earlier version and will "
            f"not start this one; install_timer asks the user to approve it "
            f"again."
        )
    return f"A {kind} timer fires it with yvsai closed; {_reaches(task)}"


def _reaches(task) -> str:
    """Where the answer of a run with yvsai closed ends up."""
    if task.deliver == "file":
        return (
            "then its answer is only in its run log: it is set to tell nobody."
        )
    later = "the next terminal the user opens, in any project, tells it"
    if task.deliver in ("telegram", "all"):
        from yvsai.store import telegram as tg

        cfg = tg.load()
        if str(cfg.get("token") or "").strip() and cfg.get("owner_chat_id"):
            return f"then its answer goes to the user's phone, and {later}."
        return f"then {later}; Telegram is not paired, so nothing reaches the phone."
    return f"then {later}."


def _whose(task, now: float) -> str:
    """Who the task belongs to, and when a temporary one goes."""
    if task.created_by == "user":
        return "The user's."
    if task.expires_at is None:
        return "Made by you, kept by the user: theirs."
    said = (
        f"Made by you: expires {store.local_time(task.expires_at, task.zone)}"
        f" unless the user keeps it"
    )
    first, _second = _fires(task, now)
    if first is not None and first > task.expires_at:
        said += (
            ", and its time comes after that, so it will not run unless kept"
        )
    return said + "."


def _fires(task, now: float) -> tuple[float | None, float | None]:
    """The task's next fire and the one after it, either None."""
    try:
        s = sched.parse_schedule(task.schedule, task.zone)
        first = sched.next_fire(s, now, task.created_at)
        second = (
            sched.next_fire(s, first, task.created_at)
            if first is not None
            else None
        )
    except sched.CronError:
        return None, None
    return first, second


def _past_its_week(task, now: float) -> bool:
    """Whether a temporary task needs more than the seven days it has."""
    if task.created_by != "model" or task.expires_at is None:
        return False
    first, second = _fires(task, now)
    if first is None:
        return False
    if first > task.expires_at:
        return True
    # An hour of slack: the autumn clock change makes one week 7 days and
    # an hour, and a weekly task is not "more than 7 days".
    return second is not None and second - first > store.MODEL_TTL + 3600


def _ask_to_keep(task, now: float, before=None) -> str:
    """Put the keep card up and say what came of it."""
    from yvsai.tools import permissions

    exp = store.local_time(task.expires_at, task.zone)
    first, _second = _fires(task, now)
    late = first is not None and first > task.expires_at
    # All of what a yes keeps: the brief whole, as cron_create's own
    # approval shows it, and what the task may do when it runs.
    brief = " ".join(task.brief.split())
    if late:
        why = (
            f"first fires {store.local_time(first, task.zone)}, after the "
            f"7 days a task the model makes lasts — unkept it expires "
            f"{exp}, unrun"
        )
    else:
        why = (
            f"fires more than a week apart, longer than the 7 days a task "
            f"the model makes lasts — unkept it expires {exp}"
        )
    command = (
        f"keep {task.name}? It {why} · {task.schedule} · {task.mode}, "
        f"fence {task.sandbox}, written by the model · “{brief}”"
    )
    choice = (
        keep_hook(
            command,
            "yes keeps it until you remove it · no leaves it to expire",
            tool=CronCreate.name,
        )
        if keep_hook is not None
        else None
    )
    if (
        choice == permissions.UNANSWERED
        and stop_hook is not None
        and stop_hook()
    ):
        store.put_back(task.name, before)
        _announce(
            "edit" if before is not None else "delete",
            task.name,
            "stopped at the keep card — "
            + ("put back as it was" if before is not None else "not saved"),
        )
        return "Stopped at the keep card: nothing was saved."
    head = "It runs past the 7 days a task you make lasts"
    if choice is not None and permissions.approved(choice):
        store.keep(task.name, now)
        _announce("keep", task.name, "kept on the card — it no longer expires")
        return (
            f"{head}, so the user was asked whether to keep it, and the "
            f"user kept it: it no longer expires. It is theirs now — you "
            f"cannot edit or delete it; they change it with /cron."
        )
    after = (
        f"it expires {exp}, before its time comes, so it will not run"
        if late
        else f"it expires {exp} and does not run after that"
    )
    if choice is None:
        return (
            f"{head}, and there was nobody to ask whether to keep it, so "
            f"{after}. The user keeps it with /cron keep {task.name}."
        )
    if choice == "deny":
        return (
            f"{head}, and the user chose not to keep it when asked, so "
            f"{after}. /cron keep {task.name} still keeps it."
        )
    if isinstance(choice, str) and choice.startswith(permissions.HOOK_DENIED):
        reason = choice[len(permissions.HOOK_DENIED) :].strip()
        return (
            f"{head}, and a hook configured on this machine refused keeping "
            f"it{': ' + reason if reason else ''}; the user was not asked. "
            f"So {after}."
        )
    return (
        f"{head}, and nobody answered the card asking whether to keep it — "
        f"nobody said no — so {after}. Ask the user whether to keep it: "
        f"/cron keep {task.name}."
    )


# Strictest first. A task may sit anywhere at or above the session's position;
# never below it.
_MODE_ORDER = ("manual", "yolo")
_FENCE_ORDER = ("readonly", "workspace", "off")


def _bound_to_session(fields: dict) -> tuple[dict, str]:
    """Clamp a model-created task's mode and fence to the session's."""
    from yvsai.core import sandbox as _sb
    from yvsai.tools import permissions

    session_mode = str(permissions.approvals.session_mode or "yolo")
    if session_mode not in _MODE_ORDER:
        session_mode = "manual"
    session_fence = str(_sb.mode or "off")
    if session_fence not in _FENCE_ORDER:
        session_fence = "off"

    out = dict(fields)
    said = []
    want_mode = str(out.get("mode") or "yolo")
    if want_mode in _MODE_ORDER and _MODE_ORDER.index(
        want_mode
    ) > _MODE_ORDER.index(session_mode):
        out["mode"] = session_mode
        said.append(f"mode is {session_mode}, this session's")
    want_fence = str(out.get("sandbox") or "workspace")
    if want_fence in _FENCE_ORDER and _FENCE_ORDER.index(
        want_fence
    ) > _FENCE_ORDER.index(session_fence):
        out["sandbox"] = session_fence
        said.append(f"sandbox is {session_fence}, this session's")
    if not said:
        return out, ""
    return out, (
        "Bounded to the session that made it: "
        + "; ".join(said)
        + ". A task is never looser than the session it was created in; "
        "the user can loosen it with /cron mode and /cron sandbox."
    )


class CronList(Tool):
    display = "Schedule"
    name = "cron_list"
    dangerous = False
    description = (
        "Every scheduled task in this project: its schedule, when it fires "
        "next, whether it is on, how its last run went, when it expires, "
        "and whether an OS timer fires it with yvsai closed — and where its "
        "answer goes then. Check it before telling the user a task will run."
    )
    parameters = {"type": "object", "properties": {}}

    def row(self, args: dict) -> str | None:
        return "every task"

    def view(self, args: dict, result: str) -> dict | None:
        """`2 tasks`, each behind the fold on one line."""
        text = str(result or "")
        if text.startswith("no scheduled tasks"):
            return {"kind": "text", "summary": "no tasks", "short": "no tasks"}
        heads = [
            ln
            for ln in text.splitlines()
            if ln.strip() and not ln[:1].isspace()
        ]
        n = len(heads)
        what = f"{n} task{'' if n == 1 else 's'}"
        items = [
            " · ".join(
                p.strip().strip("[]") for p in ln.split("  ") if p.strip()
            )
            for ln in heads
        ]
        return {"kind": "text", "summary": what, "short": what, "items": items}

    def run(self, **kw) -> str:
        now = time.time()
        tasks = store.all_tasks()
        if not tasks:
            return "no scheduled tasks in this project"
        rows = []
        for t in tasks:
            last = store.last(t.name)
            state = "on" if t.enabled else "paused"
            if t.kind == "once" and not t.enabled and last:
                state = "done"
            outcome = last.get("result") or last.get("reason") or "never run"
            rows.append(
                f"{t.name}  {t.schedule}  [{state}]  "
                f"next {_preview(t, now, 1)}  last: {outcome}"
            )
            # Whether it lasts, per task: the question the model
            # could not answer about a reminder seventeen days out.
            fires = f" {_lasting(t)}" if state == "on" else ""
            rows.append(f"    {_whose(t, now)}{fires}")
            done = next(
                (
                    r
                    for r in store.runs(t.name, 20)
                    if r.get("event") == "concluded"
                ),
                None,
            )
            if done:
                at = store.local_time(float(done.get("at") or 0), t.zone)
                said = done.get("summary") or done.get("error") or ""
                rows.append(f"    {at} {done.get('result', '')}: {said}")
                if done.get("log"):
                    rows.append(f"    log: {done['log']}")
        return "\n".join(rows)


class CronDelete(Tool):
    display = "Schedule"
    name = "cron_delete"
    # A delete takes the task's whole run history with it, so it asks where
    # `/cron rm` does and plan mode refuses it.
    dangerous = True
    description = (
        "Delete a scheduled task you made, with its run logs — a line per "
        "run is kept in the project's cron history. One the user made or "
        "kept is theirs to remove. Deleting one that is not there is not "
        "an error."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the task to remove"}
        },
        "required": ["name"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        if text.startswith("deleted "):
            what = "deleted"
        elif text.startswith("no task "):
            what = "no such task"
        else:
            return None
        return {"kind": "text", "summary": what, "short": what}

    def run(self, name: str = "", **kw) -> str:
        try:
            if refused := not_the_models(store.load(name), "delete"):
                return refused
            gone = store.remove(name)
        except store.CronError as e:
            return f"error: {e}"
        if gone:
            _announce("delete", name, "removed")
            return f"deleted {name}"
        return f"no task {name!r}"


class InstallTimer(Tool):
    """The one member of the attested tier: permitted, and never quiet."""

    display = "Install timer"
    name = "install_timer"
    dangerous = True
    description = (
        "Install an OS timer so a scheduled task fires when yvsai is not "
        "running. Writes a systemd --user timer and turns it on, loads a "
        "launchd agent, or prints a crontab line; the result says when the "
        "system will fire it, or why it could not be turned on. A task you "
        "made still expires after its seven days unless the user keeps it, "
        "and its timer goes with it.\n"
        "This ALWAYS asks the user, including under /yolo — it is standing "
        "access that outlives the session. The prompt names every file it "
        "writes, when it fires and what it runs; show them `/cron export "
        "<name>` first if they want to read the whole unit before deciding."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "the scheduled task to install a timer for",
            },
            "kind": {
                "type": "string",
                "enum": list(cron_export.KINDS),
                "description": "systemd (Linux, default), launchd (macOS), "
                "or crontab (printed for the user to paste)",
            },
        },
        "required": ["name"],
    }

    def header(self, args: dict) -> str:
        """Every file this writes, when it will fire, and what it will run."""
        task = store.load(str(args.get("name", "")))
        if task is None:
            return str(args.get("name", ""))
        kind = str(args.get("kind") or "systemd")
        try:
            text, where = cron_export.unit_text(task, kind)
        except store.CronError:
            return task.name
        files = _targets(text, where)
        when = ""
        for line in text.splitlines():
            if line.startswith(("OnCalendar=", "  <key>StartInterval")):
                when = line.strip()
                break
        if not when:
            # A launchd calendar is a nest of dicts with no one
            # line that says when; the task's own schedule does.
            when = f"{task.schedule} ({task.zone})"
        started = next(
            (
                ln.strip()
                for ln in text.splitlines()
                if ln.startswith("ExecStart=")
            ),
            f"--cron {task.name}",
        )
        # In full: a name and one directory let a third file somewhere
        # else go unread on the card that approves it.
        names = ", ".join(str(p) for p in files)
        # What the task may do and who wrote it, ahead of the command
        # line, which says only `--cron <name>`
        who = "the model" if task.created_by == "model" else "the user"
        # Whole, as the keep card and cron_create's own approval show
        # it: the timer runs all of it, and the card wraps and scrolls.
        brief = " ".join(task.brief.split())
        # A temporary task takes its timer with it when it expires, so
        # a card naming a fire after that promised one that never
        # comes.
        goes = (
            f" · expires {store.local_time(task.expires_at, task.zone)} "
            f"unless kept, and the timer goes with it"
            if task.expires_at is not None
            else ""
        )
        # Turning it on is part of the install so the card says it
        # happens.
        on = {
            "systemd": " · turned on: systemctl --user enable --now",
            "launchd": " · turned on: launchctl load",
        }.get(kind, "")
        return (
            f"{names} · {when} · {task.mode}, fence "
            f"{task.sandbox}, written by {who}{goes} · “{brief}” · "
            f"{started}{on}"
        )

    def state_of(self, args: dict) -> str:
        """What this call's answer depends on beyond its arguments: the task."""
        try:
            task = store.load(str(args.get("name", "")))
        except store.CronError as e:
            return f"unreadable: {e}"
        return store.digest(task) if task is not None else "absent"

    def unready(self, args: dict) -> str:
        """Why this call cannot write a unit, asked before the card is."""
        name = str(args.get("name", ""))
        try:
            task = store.load(name)
        except store.CronError as e:
            return f"error: {e}"
        if task is None:
            return f"error: no task {name!r}"
        try:
            cron_export.unit_text(task, str(args.get("kind") or "systemd"))
        except store.CronError as e:
            return f"error: {e}"
        return _gone(task, time.time())

    def view(self, args: dict, result: str) -> dict | None:
        """`installed`, or `written, not on`, and the files it wrote behind the
        fold."""
        text = str(result or "")
        if text.startswith("crontab cannot"):
            what = "yours to paste"
            return {"kind": "text", "summary": what, "short": what}
        m = _WROTE.match(text)
        if not m:
            return None
        files, rest = m.group(1), m.group(2)
        half = rest.startswith(", but")
        what = "written, not on" if half else "installed"
        items = [f.strip() for f in files.split(", ") if f.strip()]
        if half:
            items.append(rest[2:].strip().rstrip("."))
        short = "not turned on" if half else what
        return {
            "kind": "text",
            "summary": what,
            "short": short,
            "items": items,
        }

    def run(self, name: str = "", kind: str = "systemd", **kw) -> str:
        try:
            task = store.load(name)
        except store.CronError as e:
            return f"error: {e}"
        if task is None:
            return f"error: no task {name!r}"
        try:
            text, where = cron_export.unit_text(task, kind)
        except store.CronError as e:
            return f"error: {e}"
        # Asked again here: the card is a wait on a user, and a `1m`
        # answered a minute late is a moment that has passed.
        if gone := _gone(task, time.time()):
            return gone
        if kind == "crontab":
            return (
                f"crontab cannot be installed from here — the user runs "
                f"`crontab -e` and pastes:\n{text}"
            )
        try:
            written = _write_units(text, where)
        except OSError as e:
            return f"error: could not write {where}: {e}"
        store.bind_timer(task.name, kind, [str(p) for p in written])
        _announce("install", task.name, f"{kind} → {where}")
        on, said = cron_export.turn_on(kind, where)
        files = ", ".join(str(p) for p in written)
        if not on:
            return f"wrote {files}, but {said}"
        return f"wrote {files} and {said}." + _standing(task, time.time())


def _gone(task, now: float) -> str:
    """Why a one-shot's timer would never fire, or ""."""
    try:
        s = sched.parse_schedule(task.schedule, task.zone)
    except store.CronError:
        return ""
    if s.kind != "once" and s.when is None:
        return ""
    if sched.next_fire(s, now, task.created_at) is not None:
        return ""
    due = s.when if s.when is not None else task.created_at + s.seconds
    return (
        f"error: {task.schedule!r} came due at "
        f"{store.local_time(due, task.zone)}, which has passed, so a timer "
        f"for it would never fire. The in-app clock runs a one-shot whose "
        f"time has come; to put it on the operating system's clock, give "
        f"the task a time still ahead with cron_create."
    )


def _targets(text: str, where) -> list:
    """Every file `_write_units` would write, without writing any."""
    from pathlib import Path as _P

    chunks = _chunks(text)
    if chunks is None:
        return [where]
    return [_P(head) for head, _body in chunks] or [where]


def _chunks(text: str) -> list[tuple[str, str]] | None:
    """`(path, body)` per `# --- <path>` marker AT THE START OF A LINE, or None
    for a single file with no markers."""
    import re

    if not re.search(r"(?m)^# --- ", text):
        return None
    out = []
    for chunk in re.split(r"(?m)^# --- ", text):
        if not chunk.strip():
            continue
        head, _, body = chunk.partition("\n")
        out.append((head.strip(), body))
    return out


def _write_units(text: str, where) -> list:
    """Write what `unit_text` produced."""
    from pathlib import Path as _P

    chunks = _chunks(text)
    if chunks is None:
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(text)
        return [where]
    stem = where.stem
    targets = [(_P(head), body) for head, body in chunks]
    for target, _body in targets:
        if target.parent != where.parent or target.stem != stem:
            raise OSError(
                f"refusing to write {target}: not {stem}.* in {where.parent}"
            )
    where.parent.mkdir(parents=True, exist_ok=True)
    written = []
    for target, body in targets:
        target.write_text(body)
        written.append(target)
    return written


CRON_TOOLS = (CronCreate(), CronList(), CronDelete(), InstallTimer())
