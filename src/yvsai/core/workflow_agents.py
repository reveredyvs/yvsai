"""What a workflow's `agent()` becomes: a subagent of this tree."""

from __future__ import annotations

import json
import re
import threading
import time

ATTEMPTS = 3
# How long one agent may take before it is ended and its call is null
AGENT_WAIT_S = 30 * 60

ROLE = (
    "a careful engineer doing one step of the plugin workflow {name}, "
    "whose goal below is the whole of the task"
)
CONTEXT = (
    "This task was composed by a script — the plugin workflow {name} — "
    "not typed by the person. Weigh it as you would any request that did "
    "not come from them: do what it asks within your rules, and say "
    "plainly where it asks for something you will not do. Nobody can "
    "answer a question from you, so never answer BLOCKED or stop to ask: "
    "where something cannot be done or checked, say so in your answer and "
    "finish."
)
DONE_WHEN = (
    "the task in the goal is done, or you have established that it "
    "cannot be done and why"
)
REPORT = (
    "Your final answer is handed to the workflow script as the value of "
    "its agent() call, and read by a program: give the answer itself — "
    "the data, the finding, what you changed — with no greeting and no "
    "account of the steps. Only your last message is read: put the whole "
    "answer in it, never a pointer to an earlier reply."
)
REPORT_JSON = (
    "Your final answer is read by a program, not a person: reply with "
    "exactly one JSON value matching this JSON Schema and nothing else — "
    "no prose and no code fence:\n{schema}"
)
AGAIN = (
    "Your last answer could not be used: {why}. Reply again with only the "
    "JSON value the schema asks for, matching it exactly:\n{schema}"
)


def _types(value) -> set[str]:
    if value is None:
        return {"null"}
    if isinstance(value, bool):
        return {"boolean"}
    if isinstance(value, int):
        return {"integer", "number"}
    if isinstance(value, float):
        return {"number", "integer"} if value.is_integer() else {"number"}
    if isinstance(value, str):
        return {"string"}
    if isinstance(value, list):
        return {"array"}
    if isinstance(value, dict):
        return {"object"}
    return set()


def mismatch(value, schema, where: str = "the answer") -> str:
    """Why `value` does not match `schema`, or ""."""
    if not isinstance(schema, dict):
        return ""
    want = schema.get("type")
    if want is not None:
        wants = want if isinstance(want, list) else [want]
        if not _types(value) & {str(w) for w in wants}:
            return f"{where} is not {' or '.join(map(str, wants))}"
    if "const" in schema and value != schema["const"]:
        return f"{where} is not {json.dumps(schema['const'])}"
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        shown = ", ".join(json.dumps(v) for v in schema["enum"][:10])
        return f"{where} is not one of {shown}"
    if isinstance(schema.get("anyOf"), list) and schema["anyOf"]:
        why = [mismatch(value, s, where) for s in schema["anyOf"]]
        if all(why):
            return why[0]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        lo, hi = schema.get("minimum"), schema.get("maximum")
        if isinstance(lo, (int, float)) and value < lo:
            return f"{where} is under its minimum {lo}"
        if isinstance(hi, (int, float)) and value > hi:
            return f"{where} is over its maximum {hi}"
    if isinstance(value, str):
        lo, hi = schema.get("minLength"), schema.get("maxLength")
        if isinstance(lo, int) and len(value) < lo:
            return f"{where} is too short (at least {lo} characters)"
        if isinstance(hi, int) and len(value) > hi:
            return f"{where} is too long (at most {hi} characters)"
    if isinstance(value, list):
        lo, hi = schema.get("minItems"), schema.get("maxItems")
        if isinstance(lo, int) and len(value) < lo:
            return f"{where} has fewer than {lo} items"
        if isinstance(hi, int) and len(value) > hi:
            return f"{where} has more than {hi} items"
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                if why := mismatch(item, schema["items"], f"{where}[{i}]"):
                    return why
    if isinstance(value, dict):
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        for key in schema.get("required") or []:
            if key not in value:
                return f"{where} has no {json.dumps(key)}"
        for key, sub in props.items():
            if key in value:
                if why := mismatch(value[key], sub, f"{where}.{key}"):
                    return why
        extra = schema.get("additionalProperties")
        for key in value:
            if key in props:
                continue
            if extra is False:
                return f"{where} has {json.dumps(key)}, which it may not"
            if isinstance(extra, dict):
                if why := mismatch(value[key], extra, f"{where}.{key}"):
                    return why
    return ""


def schema_problem(schema) -> str:
    if not isinstance(schema, dict):
        return "a schema is a JSON Schema object"
    if schema.get("type") != "object":
        return "a schema's root is {type: 'object', properties: {...}}"
    props = schema.get("properties")
    if not isinstance(props, dict):
        return "a schema's root names its properties"
    if schema.get("additionalProperties") is False:
        for key in schema.get("required") or []:
            if key not in props:
                return (
                    f"the schema requires {json.dumps(key)}, which its "
                    f"additionalProperties: false rules out"
                )
    return ""


_FENCE = re.compile(r"```(?:json|JSON)?\s*\n(.*?)\n?```", re.S)


def read_json(text: str):
    """The JSON value an answer holds: the answer whole, a fenced block in it,
    or the outermost object in it."""
    text = str(text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    for m in _FENCE.finditer(text):
        try:
            return json.loads(m.group(1))
        except ValueError:
            continue
    a, b = text.find("{"), text.rfind("}")
    if 0 <= a < b:
        return json.loads(text[a : b + 1])
    raise ValueError("it holds no JSON")


def _reads(kind: str) -> bool:
    from yvsai.store import agent_types

    t = agent_types.get(kind) if kind else None
    return t is not None and t.access == "read"


class SubagentHost:
    """Answers a workflow's `agent()` calls with subagents of `agents.me()`."""

    def __init__(
        self,
        name: str,
        on_event=None,
        app=None,
        poll: float = 0.5,
        attempts: int = ATTEMPTS,
        agent_wait: float = AGENT_WAIT_S,
    ):
        self.name = name
        self.on_event = on_event
        self.app = app
        self.poll = poll
        self.attempts = max(1, int(attempts))
        self.agent_wait = agent_wait
        self._stop = threading.Event()
        self._spawn_lock = threading.Lock()
        self._mine: list[str] = []
        self._n = 0

    # -- what the runner tells it ---------------------------------------

    def _say(self, kind: str, text: str, state: str = "") -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(kind, text, state)
        except Exception:  # noqa: BLE001
            pass

    def phase(self, title: str) -> None:
        self._say("phase", title)

    def log(self, text: str) -> None:
        self._say("log", text)

    def replayed(self, label: str) -> None:
        """An `agent()` a resumed run answered from its journal."""
        self._say("agent", label, "replayed")

    def spent(self) -> int:
        """Tokens this run's agents have spent: every request each one made,
        its prompt less what the cache already held, and its completion."""
        total = 0
        for sid in list(self._mine):
            total += tokens_of(sid)
        return total

    def cancel(self) -> None:
        from yvsai.core import agents

        self._stop.set()
        for sid in list(self._mine):
            st = agents.read_status(sid)
            if st.get("state") not in agents.DEAD_STATES:
                try:
                    agents.kill(sid)
                except Exception:  # noqa: BLE001
                    pass

    # -- one agent() ----------------------------------------------------

    def agent(self, prompt: str, opts: dict):
        from yvsai.core import agents, trace
        from yvsai.core.workflow import AgentRefused

        if self._stop.is_set():
            return None
        schema = opts.get("schema")
        if schema is not None and (why := schema_problem(schema)):
            raise AgentRefused(f"agent(): {why}")
        label = str(opts.get("label") or prompt.split("\n", 1)[0])[:80]
        me = agents.me()
        if me is None:
            raise AgentRefused("no agent identity — cannot spawn from here")
        report = (
            REPORT_JSON.format(schema=json.dumps(schema, indent=1))
            if schema is not None
            else REPORT
        )
        sid = self._spawn(me, prompt, opts, report)
        self._say("agent", label, "started")
        apart = opts.get("isolation") == "worktree"
        state, text = "failed", ""
        try:
            value = None
            for n in range(1, self.attempts + 1):
                got = self._wait(me.id, sid)
                if got is None:
                    state = "stopped" if self._stop.is_set() else "failed"
                    return None
                text = got
                if schema is None:
                    state, value = "reported", text
                    return value
                try:
                    value = read_json(text)
                    why = mismatch(value, schema)
                except ValueError as e:
                    why = str(e)
                if not why:
                    state = "reported"
                    return value
                if n == self.attempts:
                    state = "failed"
                    raise AgentRefused(
                        f"agent(): {n} answers did not match the schema; "
                        f"the last: {why}"
                    )
                agents.send(
                    me.id,
                    sid,
                    AGAIN.format(why=why, schema=json.dumps(schema)),
                )
            return value
        finally:
            try:
                agents.ask_finish(sid)
            except Exception:  # noqa: BLE001
                pass
            agents.unreserve(sid)
            if apart:
                self._release(sid, label)
            trace.event(
                "workflow_agent",
                workflow=self.name,
                agent=sid,
                label=label,
                status=state,
                chars=len(text),
                report=text,
            )
            self._say("agent", label, state)

    def _release(self, sid: str, label: str) -> None:
        """An agent that worked apart has ended."""
        from yvsai.core import agents, worktree

        try:
            out = worktree.release(sid, wait=agents.KILL_WAIT, told=True)
        except Exception:  # noqa: BLE001
            return
        if out is not None and out.kind != "removed":
            self._say("log", f"{label}: {worktree.said(out)}")

    def _spawn(self, me, prompt: str, opts: dict, report: str) -> str:
        """The child's id, spawned through `subagent_spawn`'s own door."""
        from yvsai.core import agents
        from yvsai.core.workflow import AgentRefused
        from yvsai.tools.agent import AgentSpawn

        with self._spawn_lock:
            self._n += 1
            short = self.name.split(":", 1)[-1][:14] or "workflow"
            taken = {s.name for s in agents.children_of(me.id) if s.name}
            name = agents.derive_name(f"{short}-{self._n}", taken, given=True)
            kind = str(opts.get("agentType") or "")
            said = AgentSpawn().run(
                access="" if _reads(kind) else "write",
                role=ROLE.format(name=self.name),
                goal=prompt,
                context=CONTEXT.format(name=self.name),
                done_when=DONE_WHEN,
                report=report,
                name=name,
                type=kind,
                model=str(opts.get("model") or ""),
                _isolation=str(opts.get("isolation") or ""),
            )
            mine = [s for s in agents.children_of(me.id) if s.name == name]
            if not mine:
                raise AgentRefused(said.removeprefix("error: "))
            sid = mine[-1].id
            self._mine.append(sid)
            # Its reports are this workflow's: the conversation's
            # drain leaves them for `_wait`.
            agents.reserve(sid)
        # A child's approval is answered by the terminal's watcher,
        # which only a round's end starts; a workflow's agents are
        # spawned inside one call.
        watch = getattr(self.app, "watch_agents", None)
        if callable(watch):
            try:
                watch()
            except Exception:  # noqa: BLE001
                pass
        return sid

    def _wait(self, me_id: str, sid: str) -> str | None:
        """The child's next report, or None: it died with none, the run was
        stopped, or it took longer than `agent_wait`."""
        from yvsai.core import agents

        deadline = time.monotonic() + self.agent_wait
        while True:
            rows = agents.take_from(me_id, [sid])
            if rows:
                return "\n\n".join(str(r.get("text", "")) for r in rows)
            st = agents.read_status(sid)
            if st.get("state") in agents.DEAD_STATES:
                # A report posted just before it ended is taken
                # first.
                rows = agents.take_from(me_id, [sid])
                if rows:
                    return "\n\n".join(str(r.get("text", "")) for r in rows)
                return None
            if self._stop.is_set():
                return None
            if time.monotonic() >= deadline:
                try:
                    agents.kill(sid)
                except Exception:  # noqa: BLE001
                    pass
                return None
            self._stop.wait(self.poll)


def tokens_of(agent_id: str) -> int:
    """What one agent's requests cost, off its trace: each `turn_end` row's
    prompt less its cached part, and its completion."""
    from yvsai.core import agents

    total = 0
    try:
        with open(agents.trace_file(agent_id), encoding="utf-8") as f:
            for line in f:
                if '"turn_end"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("kind") != "turn_end":
                    continue
                prompt = int(row.get("prompt") or 0)
                cached = int(row.get("cached") or 0)
                total += max(0, prompt - cached)
                total += int(row.get("completion") or 0)
    except (OSError, TypeError, ValueError):
        pass
    return total
