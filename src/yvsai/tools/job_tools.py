"""Checking on, and stopping, a background job."""

from __future__ import annotations

from yvsai.tools import jobs
from yvsai.core import provenance
from yvsai.tools.registry import Tool


def _fmt(st: dict) -> str:
    from yvsai.core.harness import human_elapsed

    tail = f", exit {st['exit']}" if st["exit"] is not None else ""
    return (
        f"job {st['id']} · {st['state']} after "
        f"{human_elapsed(st['elapsed'])}{tail} · {st['command']}"
    )


def _lead_with_command(row: str) -> str:
    """`job 4 · running after 3m12s · make check` the other way round."""
    parts = [p.strip() for p in row.split("·")]
    if len(parts) < 3:
        return row
    num = parts[0].replace("job ", "").strip()
    state = " · ".join(parts[1:-1]).replace("after ", "")
    return f"{num} · {parts[-1]} · {state}"


class JobStatus(Tool):
    display = "Jobs"
    name = "job_status"
    read_only = True
    dangerous = False
    description = (
        "Check background jobs: what is running, for how long, and what they "
        "have written since you last looked. With no id, lists them all. "
        "Asking about one always shows a line of its output, because elapsed "
        "time alone cannot tell a slow build from a hung one. You are told "
        "automatically when a job finishes, so use this to watch progress "
        "rather than to wait."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {
                "type": "integer",
                "description": "a job number, or omit for all of them",
            },
            "output": {
                "type": "boolean",
                "description": "also return what it has written since "
                "your last check",
            },
        },
    }

    def header(self, args: dict) -> str:
        return str(args.get("id", "all"))

    def row(self, args: dict) -> str | None:
        jid = str(args.get("id") if args.get("id") is not None else "").strip()
        return f"job {jid}" if jid else "every job"

    def view(self, args: dict, result: str) -> dict | None:
        """How many, and each one led by what it is."""
        text = str(result).strip()
        if text.startswith("error"):
            return None
        if text.startswith("no background jobs"):
            return {
                "kind": "text",
                "summary": "no background jobs",
                "short": "no jobs",
                "items": [],
            }
        rows = [ln for ln in text.splitlines() if ln.strip()]
        jobs_ = [r for r in rows if r.startswith("job ")]
        if args.get("id") is not None and len(jobs_) == 1:
            parts = [p.strip() for p in jobs_[0].split("·")]
            state = " · ".join(parts[1:-1]).replace(" after ", " ")
            if state:
                return {
                    "kind": "text",
                    "summary": state,
                    "short": state.split(",")[0],
                    "items": [_lead_with_command(r) for r in rows],
                }
        return {
            "kind": "text",
            "summary": f"{len(jobs_)} job{'' if len(jobs_) == 1 else 's'}",
            "short": f"{len(jobs_)} jobs",
            "items": [_lead_with_command(r) for r in rows],
        }

    def run(self, id: int | None = None, output: bool = False, **kw) -> str:
        if id is None:
            # This conversation's, the same scoping the announce
            # path and the /jobs listing already use.
            mine = [j for j in jobs.all_jobs() if jobs.belongs_here(j)]
            if not mine:
                return "no background jobs"
            return "\n".join(_fmt(jobs.status(j.id)) for j in mine)
        try:
            line = _fmt(jobs.status(int(id)))
        except (KeyError, ValueError) as e:
            return f"error: {e}"
        if not output:
            # A line of what it has written, always.
            jid = int(id)
            seen = jobs.get(jid).read_to
            extra = jobs.last_line(jid) if seen else jobs.first_line(jid)
            return f"{line}\n  {extra}" if extra else line
        new = jobs.output(int(id))
        return f"{line}\n{new}" if new.strip() else f"{line}\n(nothing new)"


class JobKill(Tool):
    display = "Kill"
    name = "job_kill"
    dangerous = False  # stopping something you started is not an escalation
    description = (
        "Stop a background job. Kills the whole process group, so a pipeline "
        "goes with it. Use it when a job cannot succeed rather than leaving "
        "it running."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "the job number"},
        },
        "required": ["id"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("id", ""))

    def row(self, args: dict) -> str | None:
        jid = str(args.get("id") if args.get("id") is not None else "").strip()
        return f"job {jid}" if jid else "a job"

    def view(self, args: dict, result: str) -> dict | None:
        """Stopped, or already gone."""
        text = str(result).strip()
        if text.startswith("error"):
            return None
        already = "was already" in text
        state = text.split("was already")[-1].strip(" ]") if already else ""
        items = []
        try:
            st = jobs.status(int(args.get("id", 0)))
            items = [str(st["command"])[:200], f"log  {st['log']}"]
        except Exception:  # noqa: BLE001
            pass
        return {
            "kind": "text",
            "summary": f"already {state}" if already else "stopped",
            "short": f"already {state}" if already else "stopped",
            "items": items,
        }

    def run(self, id: int = 0, **kw) -> str:
        try:
            st = jobs.status(int(id))
            if st["state"] != "running":
                return provenance.harness(
                    f"job {id} was already {st['state']}"
                )
            jobs.kill(int(id))
        except (KeyError, ValueError) as e:
            return f"error: {e}"
        return provenance.harness(
            f"job {id} stopped. Its log stays on disk and is still readable."
        )


class JobWatch(Tool):
    """Wake on a moment of a running job: a line, the clock, or silence."""

    display = "Watch"
    name = "job_watch"
    dangerous = False
    description = (
        "Be woken at a moment of a running background job instead of "
        "polling it: until='text' wakes you once when a line holds the "
        "text (a server saying it is ready), each='text' on every such "
        "line (errors in a log), every=N each N seconds if anything new "
        "was written, quiet=N once if it prints nothing for N seconds (a "
        "hang). One of until, each and every; quiet may go beside any. "
        "The text is plain, not a pattern, with | between alternatives "
        "and case ignored. A wake carries at most "
        f"{jobs.WATCH_LINES} lines, a watch lasts until the job ends, "
        "and a new one replaces the old. Give it a title of a few words, which the "
        "user sees. Set it, then end your turn."
    )
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "description": "the job number"},
            "title": {
                "type": "string",
                "description": "a few words naming what you are waiting "
                "for, shown to the user beside the job in place of its "
                "command line — 'Dev server ready', 'Benchmark "
                "results'. Required to set a watch",
            },
            "until": {
                "type": "string",
                "description": "wake once when a line holds this text, "
                "then stop watching; a|b for either. Lines already "
                "written count",
            },
            "each": {
                "type": "string",
                "description": "wake on every new line holding this "
                "text, a burst as one wake; a|b for either",
            },
            "every": {
                "type": "integer",
                "description": "wake each this many seconds, only when "
                f"new lines were written; at least {jobs.WATCH_EVERY_MIN}",
            },
            "quiet": {
                "type": "integer",
                "description": "wake once when the job has written "
                "nothing for this many seconds and is still running; at "
                f"least {jobs.WATCH_EVERY_MIN}",
            },
            "off": {
                "type": "boolean",
                "description": "stop watching; the job keeps running",
            },
        },
        "required": ["id"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("id", ""))

    def row(self, args: dict) -> str | None:
        jid = str(args.get("id") if args.get("id") is not None else "").strip()
        return f"job {jid}" if jid else "a job"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result).strip()
        if text.startswith("error"):
            return None
        try:
            said = jobs.watch_said(int(args.get("id", 0)))
        except (TypeError, ValueError):
            said = ""
        word = said or "off"
        return {"kind": "text", "summary": word, "short": word, "items": []}

    def run(
        self,
        id: int = 0,
        until: str = "",
        each: str = "",
        every: int = 0,
        quiet: int = 0,
        off: bool = False,
        title: str = "",
        **kw,
    ) -> str:
        try:
            jid = int(id)
        except (TypeError, ValueError):
            return "error: id is a job number"
        if off:
            had = jobs.drop_watch(jid)
            return provenance.harness(
                f"the watch on job {jid} is off; the job keeps running"
                if had
                else f"job {jid} had no watch, so nothing is off"
            )
        if not jobs.CAN_WAKE:
            # A child, `-p` and a scheduled run have no idle moment
            # to be woken in, and a watch that can never fire is a
            # promise.
            return (
                "error: nothing can wake you here — this run has no "
                f"terminal that waits. job_status({jid}) reads the job's "
                "output when you need it."
            )
        if not jobs.tidy_title(title):
            # Asked for here and not left to the schema's
            # `required`, which would ask it of `off` too.
            return (
                "error: give the watch a title — a few words naming what "
                "you are waiting for ('Dev server ready'). The user sees "
                "it beside the job, in place of the command line."
            )
        try:
            jobs.set_watch(
                jid,
                until=until,
                each=each,
                every=every,
                quiet=quiet,
                title=title,
            )
        except KeyError:
            return f"error: no job {jid} in this conversation"
        except ValueError as e:
            return f"error: {e}"
        return provenance.harness(
            f"watching job {jid}: {jobs.watch_said(jid)}. You are woken "
            f"when that happens and when the job ends, so do not poll — "
            f"end your turn once nothing else is left to do."
        )


JOB_TOOLS = [JobStatus(), JobKill(), JobWatch()]
