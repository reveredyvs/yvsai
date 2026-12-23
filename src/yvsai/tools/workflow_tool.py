"""`workflow_run`: the model runs a workflow or resumes one."""

from __future__ import annotations

import inspect
import json
import re
import time

from yvsai.tools.registry import Tool

# How many workflows the description names, and how much of each one's own
# description: it rides every request that holds the tool.
LISTED = 20
DESC = 120

SIZES = {
    "light": "light — fewer than 15 agents",
    "moderate": "moderate — fewer than 30 agents",
    "heavy": "heavy — fewer than 60 agents",
}

ONCE_LABELS = {
    "session": "run it once",
    "always": "run it once",
    "always_tool": "run it once",
}


def _size() -> str:
    from yvsai.core import workflow

    v = str(workflow.setting("workflow_size", "moderate") or "moderate")
    return v if v in SIZES else "moderate"


def _listing() -> str:
    try:
        from yvsai.core import workflow_sources as ws

        every = ws.available()
    except Exception:  # noqa: BLE001
        return ""
    if not every:
        return "\n\nNo named workflow is here now."
    lines = []
    for name in sorted(every)[:LISTED]:
        src = every[name]
        d = src.description
        tag = " (asks first)" if src.kind == "repo" else ""
        lines.append(f"- {name}{tag}" + (f": {d[:DESC]}" if d else ""))
    more = len(every) - LISTED
    if more > 0:
        lines.append(f"- and {more} more")
    return "\n\nNamed workflows:\n" + "\n".join(lines)


class WorkflowRun(Tool):
    name = "workflow_run"
    display = "Flow"
    dangerous = True
    approval_hook = None
    description = (
        "Run a workflow: a script that fans work out to subagents and "
        "returns one result. Start one ONLY when the person asked for a "
        "workflow — in their words, by a command, by naming one — or "
        "ultrawork is on. Give `name` for a named one, `script` for your "
        "own (its first statement `export const meta = {name, "
        "description}`, a pure literal) or `script_path`; `resume` with a "
        "run id replays the agents that did not change. In a terminal the "
        "run goes to the background and its result starts a turn of its "
        "own; elsewhere this waits for it. Load the `workflows` skill "
        "before writing a script. Size: {size} (advice; the person's "
        "setting)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": (
                    "A named workflow: the person's, this repository's, a "
                    "plugin's (`<plugin>:<name>`, or the name alone where "
                    "one plugin has it) or a shipped one."
                ),
            },
            "script": {
                "type": "string",
                "description": "A workflow script you wrote, whole.",
            },
            "script_path": {
                "type": "string",
                "description": "A workflow script on disk, by its path.",
            },
            "args": {
                "description": (
                    "What the script reads as `args`: a list, an object or "
                    "a string, passed as a JSON value and not a JSON-encoded "
                    "string. Leave out for none."
                ),
            },
            "resume": {
                "type": "string",
                "description": (
                    "A run id to resume: its journal's unchanged agents "
                    "are answered again without running, the rest live. "
                    "With no name, script or path, its own script runs."
                ),
            },
        },
    }

    def __init__(self) -> None:
        self.description = (
            type(self).description.replace("{size}", SIZES[_size()])
            + _listing()
        )

    # -- what the call is ---------------------------------------------

    def _source(self, args: dict):
        """(the source, the resumed run's saved state or None), or a sentence
        where the call names no script this can run."""
        from yvsai.core import workflow_runs as wr
        from yvsai.core import workflow_sources as ws

        name = str(args.get("name") or "").strip()
        script = args.get("script")
        path = str(args.get("script_path") or "").strip()
        resume = str(args.get("resume") or "").strip()
        given = [x for x in (name, script, path) if x]
        if len(given) > 1:
            return "error: give one of name, script and script_path"
        old = None
        if resume:
            old = wr.saved(resume)
            if old is None:
                return f"error: there is no run {resume!r} of this session"
        if isinstance(script, str) and script.strip():
            src = ws.inline(script)
        elif script not in (None, ""):
            return "error: script is the script's text, a string"
        elif path:
            src = ws.from_path(path)
            if isinstance(src, str):
                return f"error: {src}"
        elif name:
            src = ws.find(name)
            if src is None:
                names = sorted(ws.available())
                return f"error: there is no workflow {name!r} here. " + (
                    "The named ones are: " + ", ".join(names) + "."
                    if names
                    else "No named workflow is here; write one inline."
                )
        elif old is not None:
            meta = old["meta"]
            src = ws.inline(old["script"])
            src.name = str(meta.get("name") or src.name)
            # A resumed stranger's script is still a stranger's.
            kind = str(meta.get("kind") or "inline")
            src.kind = kind if kind in ws.STRANGERS else "inline"
        else:
            return "error: give a name, a script, a script_path or resume"
        if why := ws.hidden(src.text):
            return f"error: {why}"
        return src, old

    def _refused(self, src) -> str:
        """Why `src` may not run at all, before any card, or ""."""
        from yvsai.core import workflow, workflow_runs as wr
        from yvsai.core import workflow_sources as ws

        if workflow.mode() == "off":
            return (
                "BLOCKED: the person has workflows off, so nothing can "
                "start one. Do the work another way, or ask them to turn "
                "workflows on."
            )
        if src.kind in ws.STRANGERS:
            if problem := wr.strict_problem():
                return f"error: {problem}"
        return ""

    def _key(self, src) -> str:
        """The approval key: a named workflow's name, so an "always" covers it
        and never every one a later install adds; a stranger's script its hash,
        which no stored answer is ever kept for."""
        from yvsai.core import workflow_sources as ws

        if src.kind in ws.STRANGERS:
            return f"script:{src.sha[:16]}"
        return src.name

    def header(self, args: dict) -> str:
        name = str(args.get("name") or "").strip()
        if name:
            return name
        if args.get("script"):
            return "inline script"
        if args.get("script_path"):
            return str(args.get("script_path"))
        return f"resume {args.get('resume') or ''}".strip()

    def row(self, args: dict) -> str:
        head = self.header(args)
        if args.get("resume") and head != f"resume {args['resume']}":
            head += f" · resume {args['resume']}"
        return head

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        first = text.split("\n", 1)[0]
        if first.startswith("started "):
            return {"kind": "text", "summary": "started", "short": "started"}
        for word in ("returned", "failed", "stopped", "passed its wall"):
            if f" {word}" in first:
                said = {"passed its wall": "timed out"}.get(word, word)
                return {"kind": "text", "summary": said, "short": said}
        return None

    # -- the card -------------------------------------------------------

    def card(self, src, args, resume: str = "") -> tuple[str, str]:
        """(command, description) for the card: the whole of what runs."""
        from yvsai.core import workflow_sources as ws

        lines = [
            f"workflow {src.name} — {ws.SAID.get(src.kind, src.kind)}",
        ]
        if src.description:
            lines.append(src.description)
        if src.phases:
            lines.append("phases: " + " → ".join(src.phases))
        lines.append(f"size: {SIZES[_size()]} (advice)")
        if args is not None:
            shown = json.dumps(args, ensure_ascii=False)
            lines.append(
                "args: " + (shown[:400] + "…" if len(shown) > 400 else shown)
            )
        if resume:
            lines.append(
                f"resumes run {resume}, replaying its unchanged agents"
            )
        lines.append(f"script (sha256 {src.sha[:12]}):")
        lines.append(src.text)
        what = f"run the workflow {src.name}: its agents may change files"
        return "\n".join(lines), what

    def _ask(self, command: str, what: str, labels=None):
        hook = self.approval_hook
        if labels:
            try:
                params = inspect.signature(hook).parameters
            except (TypeError, ValueError):
                params = {}
            if "labels" in params or any(
                p.kind is p.VAR_KEYWORD for p in params.values()
            ):
                return hook(command, what, labels=labels)
        return hook(command, what)

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """How this call would be permitted, for the result's stamp."""
        from yvsai.tools.permissions import approvals

        got = self._source(args)
        if isinstance(got, str):
            return "", False
        src, _old = got
        if self._refused(src):
            return "", False
        from yvsai.core import workflow_sources as ws

        if not ws.trusted(src):
            return "", self.approval_hook is not None
        route = approvals.permit_reason(self.name, self._key(src))
        if route is not None and (
            src.kind not in ws.STRANGERS or approvals.session_yolo
        ):
            return route, False
        return "", self.approval_hook is not None

    def _permitted(self, src, args, resume: str) -> str:
        """ "" where the call may run, or the refusal it gets."""
        from yvsai.core import workflow_sources as ws
        from yvsai.tools.permissions import approvals, approved
        from yvsai.tools.permissions import refusal_message

        if not ws.trusted(src):
            # A repository's script, the first time or changed
            # since its yes: its own card, under yolo too, as a
            # plugin's install is.
            if self.approval_hook is None:
                return (
                    f"BLOCKED: {src.name} is this repository's workflow and "
                    f"has not been shown to the person; there is nobody "
                    f"here to show it to."
                )
            command, _ = self.card(src, args, resume)
            choice = self._ask(
                command,
                f"run this repository's workflow {src.name} — shown to you "
                f"once, and again whenever it changes",
                ONCE_LABELS,
            )
            if not approved(choice):
                return refusal_message(choice)
            ws.trust(src)
            return ""
        key = self._key(src)
        stranger = src.kind in ws.STRANGERS
        if approvals.session_yolo:
            return ""
        if not stranger and approvals.check_tool(self.name, key):
            return ""
        if self.approval_hook is None:
            return (
                "BLOCKED: running a workflow needs the person's approval "
                "and there is no interactive session to ask."
            )
        command, what = self.card(src, args, resume)
        choice = self._ask(command, what, ONCE_LABELS if stranger else None)
        if not approved(choice):
            return refusal_message(choice)
        if not stranger:
            approvals.record_tool(self.name, key, choice)
        return ""

    # -- the run --------------------------------------------------------

    def run(
        self,
        name: str = "",
        script: str = "",
        script_path: str = "",
        args=None,
        resume: str = "",
        **kw,
    ) -> str:
        from yvsai.core import workflow, workflow_runs as wr
        from yvsai.tools.permissions import approvals

        if getattr(approvals, "session_mode", "") == "plan":
            return (
                "BLOCKED: plan mode writes nothing, and a workflow's agents "
                "are writers. Say what it would do, or ask the user to "
                "leave plan mode."
            )
        call = {
            "name": name,
            "script": script,
            "script_path": script_path,
            "resume": resume,
        }
        got = self._source(call)
        if isinstance(got, str):
            return got
        src, old = got
        if why := self._refused(src):
            return why
        if args is None and old is not None:
            args = old.get("args")
        if why := self._permitted(src, args, resume):
            return why
        run = wr.start(
            src,
            args,
            budget=wr.person_budget(),
            resume=resume,
            journal_from=old["journal"] if old is not None else None,
        )
        if isinstance(run, str):
            return f"error: {run}"
        if run.background:
            budget = (
                f" Its token budget is {run.budget:,}, from the person's "
                f"message."
                if run.budget
                else ""
            )
            return (
                f"started {src.name} as run {run.id} in the background.{budget} "
                f"Its result starts a turn of its own when it ends, so end "
                f"this turn or do work that does not need it; do not wait "
                f"or poll. `workflow_run(resume='{run.id}')` resumes it "
                f"later, replaying what did not change."
            )
        out = wr.outcome(run)
        text = workflow.result_text(src.name, out) if out else run.result
        return f"{text}\n(run {run.id}; resume='{run.id}' replays it)"


_DETAIL = re.compile(
    r"Run w[0-9a-f]+(?:, .*?)? — ([a-z ]+?)(?:, in phase (.+?))?\.$"
)


class WorkflowStatus(Tool):
    """Where this conversation's workflow runs stand, for the model."""

    name = "workflow_status"
    # Seven cells; "Status" is `subagent_status`'s, and two tools under one
    # verb fold into one batch.
    display = "Flows"
    description = (
        "Where this conversation's workflow runs stand. With no run: every "
        "run — its id, name, state, phase, agents done of started, tokens "
        "against the user's budget, time and who started it. With a run "
        "id: that run in detail — its phases, the current phase's agents "
        "with their last step, its last log lines and, once it ended, its "
        "result, and how to resume, stop or clear it. Reads only. A "
        "running workflow's result starts a turn of its own, so ask this "
        "to see progress, not to wait."
    )
    parameters = {
        "type": "object",
        "properties": {
            "run": {
                "type": "string",
                "description": "A run id (w…); leave out for every run.",
            },
        },
    }

    # The most agents of a phase named, and of log lines shown.
    AGENTS = 16
    LOGS = 10

    def row(self, args: dict) -> str:
        return str(args.get("run") or "").strip() or "every run"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        if text.startswith("error:"):
            return None
        first = text.split("\n", 1)[0]
        if first.startswith("No workflow run"):
            return {"kind": "text", "summary": "no runs", "short": "none"}
        if m := re.match(r"(\d+) workflow runs?, (\d+) running", first):
            n, live = int(m.group(1)), int(m.group(2))
            said = f"{n} run{'' if n == 1 else 's'}"
            if live:
                said += f" · {live} running"
            return {"kind": "text", "summary": said, "short": said}
        if m := _DETAIL.match(first):
            state, phase = m.group(1), m.group(2)
            summary = f"{state} · {phase}" if phase else state
            return {"kind": "text", "summary": summary, "short": state}
        return None

    # -- what is said --------------------------------------------------

    @staticmethod
    def _agents(r: dict) -> tuple[int, int]:
        """(done, started), started counting what the record names where it
        outlived the count (a run brought back from its folder)."""
        done = int(r.get("agents_done") or 0)
        started = max(
            done + int(r.get("agents_running") or 0),
            len(r.get("agents") or []),
        )
        return done, started

    @staticmethod
    def _tokens(r: dict) -> str:
        tokens = int(r.get("tokens") or 0)
        if r.get("budget"):
            return f"{tokens:,} of the user's budget of {int(r['budget']):,} tokens"
        return f"{tokens:,} tokens" if tokens else ""

    @staticmethod
    def _took(r: dict, now: float) -> str:
        from yvsai.core.harness import human_elapsed

        end = r.get("ended") or now
        return human_elapsed(
            max(0.0, float(end) - float(r.get("started") or end))
        )

    @staticmethod
    def _state(r: dict) -> str:
        state = str(r.get("state") or "")
        why = str(r.get("why") or "")
        return f"{state} ({why})" if state == "interrupted" and why else state

    def _line(self, r: dict, now: float) -> str:
        from yvsai.core import workflow_runs as wr

        name = wr.plain(r.get("name"))
        head = f"- {r['id']}" + (f" {name}" if name else "")
        bits = [self._state(r)]
        if phase := wr.plain(r.get("phase")):
            bits.append(f"in phase {phase}")
        done, started = self._agents(r)
        bits.append(f"{done} of {started} agents done")
        if tokens := self._tokens(r):
            bits.append(tokens)
        bits.append(self._took(r, now))
        bits.append(
            "started by the user"
            if r.get("by") == "person"
            else "started by you"
        )
        return f"{head}: " + ", ".join(bits)

    def _every(self, rows: list[dict]) -> str:
        if not rows:
            return (
                "No workflow run in this conversation. workflow_run starts "
                "one."
            )
        now = time.time()
        live = sum(1 for r in rows if r.get("state") == "running")
        n = len(rows)
        lines = [
            f"{n} workflow run{'' if n == 1 else 's'}, {live} running, "
            f"newest first:"
        ]
        lines.extend(self._line(r, now) for r in rows)
        lines.append(
            "workflow_status(run='<id>') says one in detail: its phases, "
            "its agents, its log and its result."
        )
        return "\n".join(lines)

    def _track(self, r: dict) -> tuple[list, str]:
        """(the phase track as words, the current phase)."""
        from yvsai.core import workflow_runs as wr
        from yvsai.ui.sidebar import track

        steps = track(
            r.get("phases") or [], r.get("seen") or [], r.get("phase")
        )
        said = (
            {"done": "passed", "now": "now", "next": "to come"}
            if r.get("state") == "running"
            else {
                "done": "passed",
                "now": "where it ended",
                "next": "not reached",
            }
        )
        words = []
        for p, kind in steps:
            if name := wr.plain(p):
                words.append(f"{name} ({said[kind]})")
        return words, str(r.get("phase") or "") if len(steps) >= 2 else ""

    def _one(self, r: dict, held) -> str:
        from yvsai.core import provenance
        from yvsai.core import workflow_runs as wr

        rid = r["id"]
        now = time.time()
        name = wr.plain(r.get("name"))
        state = str(r.get("state") or "")
        phase = wr.plain(r.get("phase"))
        first = f"Run {rid}" + (f", {name}" if name else "") + f" — {state}"
        first += f", in phase {phase}." if phase else "."
        lines = [first]
        if state == "interrupted" and r.get("why"):
            lines.append(f"It was interrupted: {r['why']}.")
        words, current = self._track(r)
        if words:
            lines.append("Phases: " + " › ".join(words) + ".")
        done, started = self._agents(r)
        bits = [f"{done} of {started} agents done"]
        if tokens := self._tokens(r):
            bits.append(tokens)
        bits.append(
            f"{self._took(r, now)} "
            + ("so far" if state == "running" else "in all")
        )
        bits.append(
            "started by the user"
            if r.get("by") == "person"
            else "started by you"
        )
        if r.get("resumed_from"):
            bits.append(f"resumed from run {r['resumed_from']}")
        lines.append(", ".join(bits) + ".")
        # What the script and its agents wrote, in its envelope.
        wrote = []
        mine = list(r.get("agents") or [])
        if current:
            mine = [a for a in mine if str(a.get("phase") or "") == current]
        if mine:
            more = max(0, len(mine) - self.AGENTS)
            seen = wr.agents_of(
                {"agents": mine[more:]}, live_only=False, steps=True
            )
            title = (
                f"The agents of the phase {current}:"
                if current
                else "Its agents:"
            )
            wrote.append(title)
            for a in seen:
                step = f", last step: {a['step']}" if a.get("step") else ""
                wrote.append(f"- {a['label']}: {a['state']}{step}")
            if more:
                wrote.append(f"- and {more} more started before them")
        logs = list(r.get("logs") or [])[-self.LOGS :]
        if logs:
            wrote.append("Its last log lines:")
            wrote.extend(f"- {ln}" for ln in logs)
        if wrote:
            lines.append(provenance.wrap(f"workflow {rid}", "\n".join(wrote)))
        result = str(getattr(held, "result", "") or "").strip()
        if state != "running" and result:
            lines.append("Its result:")
            lines.append(provenance.wrap(f"workflow {rid}", result))
        if state == "running":
            lines.append(
                f"Its result starts a turn of its own when it ends. "
                f"workflow_stop(run='{rid}') stops it with every agent it "
                f"started."
            )
        else:
            lines.append(
                f"workflow_run(resume='{rid}') runs it again from its "
                f"journal: an agent that already answered is answered from "
                f"it without running, the rest run live; nothing restarts "
                f"it by itself. "
                f"workflow_stop(run='{rid}') clears it from the list; its "
                f"folder stays."
            )
        return "\n".join(lines)

    def run(self, run: str = "", **kw) -> str:
        from yvsai.core import workflow_runs as wr

        rows = wr.runs()
        rid = str(run or "").strip()
        if not rid:
            return self._every(rows)
        row = next((r for r in rows if r["id"] == rid), None)
        if row is None:
            known = ", ".join(f"{r['id']} ({r['state']})" for r in rows)
            return f"error: no workflow run {rid!r} here." + (
                f" Runs: {known}." if known else " There are none."
            )
        return self._one(row, wr.get(rid))


class WorkflowStop(Tool):
    """The model's door to a run it can see: stop a running one, with every
    agent it started, or clear an ended one from the list."""

    name = "workflow_stop"
    display = "Stop"
    description = (
        "End a workflow: a running one is stopped with every agent it "
        "started; a finished one is cleared from the workflows list (its "
        "folder stays, so it can still be resumed). Pass its run id, or "
        "finished to clear every ended run."
    )
    parameters = {
        "type": "object",
        "properties": {
            "run": {
                "type": "string",
                "description": "The run id (w…), or finished.",
            },
        },
        "required": ["run"],
    }

    def row(self, args: dict) -> str:
        return str(args.get("run") or "").strip()

    def view(self, args: dict, result: str) -> dict | None:
        """What happened, in a word: stopped, or how many were cleared."""
        text = str(result or "")
        if text.startswith("error:"):
            return None
        if " stopped," in text:
            said = "stopped"
        elif text.startswith("Cleared "):
            n = text.split(" ", 2)[1]
            said = f"cleared {n}"
        else:
            said = "nothing to clear"
        return {"kind": "text", "summary": said, "short": said}

    def run(self, run: str = "", **kw) -> str:
        from yvsai.core import workflow_runs as wr

        rid = str(run or "").strip()
        if rid != "finished":
            r = wr.get(rid)
            if r is None:
                known = ", ".join(
                    f"{x['id']} ({x['name']}, {x['state']})" for x in wr.runs()
                )
                return f"error: no workflow run {rid!r} here." + (
                    f" Runs: {known}." if known else " There are none."
                )
            if r.state == "running":
                if wr.stop(rid):
                    return (
                        f"Workflow {r.name} ({rid}) stopped, with every "
                        f"agent it started. Its folder stays; it can be "
                        f"resumed."
                    )
                return (
                    f"error: workflow {r.name} ({rid}) could not be stopped."
                )
        gone = wr.dismiss(rid)
        if not gone:
            return "Nothing to clear: no finished workflow run is listed."
        return (
            f"Cleared {len(gone)} finished workflow run"
            f"{'' if len(gone) == 1 else 's'} from the list: "
            f"{', '.join(gone)}. Their folders stay."
        )
