"""The seven tools an agent uses to run a team."""

from __future__ import annotations

import re
import threading
import time

from yvsai.core import agents, clock, provenance
from yvsai.tools.registry import Tool
from yvsai.ui import fog

# One GPU, one server: the gain from a fourth child is a queue. A default
# rather than a rule.

MAX_TURNS = 10

# One list, in the module that decides it. Four copies of this tuple existed
# and not one of them knew about "died".
_DEAD = agents.DEAD_STATES

# What a model writes when it means the agent that started it.
_PARENT_WORDS = ("parent", "my parent", "the parent")


def _types_listing() -> str:
    """The types a spawn may name, one line each, for the description."""
    from yvsai.store import agent_types

    rows = [
        f"- {t.name} ({'writes' if t.access == 'write' else 'reads only'}): "
        f"{t.description[:200]}"
        for t in sorted(agent_types.types().values(), key=lambda t: t.name)
    ]
    return "\n\nTypes (type=):\n" + "\n".join(rows) if rows else ""


# How many of an endpoint's models the spawn's `model` parameter names. What is
# left is counted.
MODELS_HERE = 30
MODELS_ELSEWHERE = 8

_MODEL_HELP = (
    "Which model it runs: an id listed below, as provider:model, or a bare "
    "id on the endpoint you are on. Empty is usually right: the child runs "
    "what you run, a model already answering here. Name another when the "
    "user asks for one or the task needs it. A hosted model is the only "
    "way several agents truly run at once; one local server serves them in "
    "turn. A model its endpoint does not list is asked about once more and "
    "then refused before anything starts."
)


def model_ids(p, cap: int, prefix: str = "") -> str:
    """An endpoint's models as one line, the one it runs first, at most `cap`
    of them and the rest counted."""
    ids = [str(m) for m in (getattr(p, "models", None) or ())]
    pinned = str(getattr(p, "model", "") or "")
    if pinned and not ids:
        ids = [pinned]
    ids.sort(key=lambda m: m != pinned)
    out = ", ".join(prefix + m for m in ids[:cap])
    if len(ids) > cap:
        out += f" (+{len(ids) - cap} more)"
    return out


def _models_listing() -> str:
    """What the endpoints configured here list, for the `model` parameter: the
    one the parent is on first, by bare id, then each other as provider:model.
    """
    from yvsai.backend import providers as prov

    active = prov.providers.current()
    rows = []
    if active is None:
        rows.append(
            "- the local server (yours): the model it has loaded, which is "
            "the one you run"
        )
    elif listed := model_ids(active, MODELS_HERE):
        running = f", running {active.model}" if active.model else ""
        rows.append(f"- {active.name} (yours{running}): {listed}")
    for name, p in sorted(prov.providers.items.items()):
        if p is active or name == getattr(active, "name", None):
            continue
        if listed := model_ids(p, MODELS_ELSEWHERE, prefix=f"{name}:"):
            rows.append(f"- {name}: {listed}")
    if not rows:
        return ""
    return "\nWhat the endpoints list:\n" + "\n".join(rows)


def _parameters() -> dict:
    """The schema with the models listed in `model`'s help: a copy, so the
    class's own dict stays the one every instance starts from."""
    import copy

    params = copy.deepcopy(AgentSpawn.parameters)
    params["properties"]["model"]["description"] = (
        _MODEL_HELP + _models_listing()
    )
    return params


def retype() -> bool:
    """The spawn tool's list of types and of models taken again."""
    from yvsai.tools import registry as reg_mod

    tool = reg_mod.registry.tools.get("subagent_spawn")
    if tool is None:
        return False
    fresh = type(tool).description + _types_listing()
    params = _parameters()
    if tool.description == fresh and tool.parameters == params:
        return False
    tool.description = fresh
    tool.parameters = params
    return True


def _alive_children(parent_id: str) -> list:
    """Children at work: the ceiling counts these and the wait waits for them."""
    return [
        s
        for s in agents.children_of(parent_id)
        if agents.working(agents.read_status(s.id))
    ]


def _mine(agent_id: str):
    """The child of mine with this id or name, or None."""
    me = agents.me()
    if me is None:
        return None
    kids = agents.children_of(me.id)
    wanted = agents.resolve(agent_id, kids)
    return next((s for s in kids if s.id == wanted), None)


def _sentence(row: str) -> str:
    """`id · state · tool · N tool calls · goal` as something readable."""
    parts = [p.strip() for p in row.split("·")]
    if len(parts) < 3:
        return row
    who, state = parts[0], parts[1]
    calls = next((p for p in parts if "tool call" in p), "")
    tool = next(
        (p for p in parts[2:] if "tool call" not in p and " " not in p), ""
    )
    out = f"{who} is {state}"
    if calls:
        out += f", {calls}"
    if tool:
        out += f", now running {tool}"
    return out


def type_model(model: str, active, plugin: bool) -> str:
    """What an agent type's `model` means on the provider in use, or "" for the
    session's."""
    from yvsai.backend import providers as prov

    asked = str(model or "").strip()
    if not asked or asked.lower() == "inherit":
        return ""
    if ":" in asked:
        return "" if plugin else asked
    if prov.is_family(asked.lower()):
        if active is None:
            return ""
        return prov.newest_of_family(active, asked)
    if not plugin:
        return asked
    listed = list(getattr(active, "models", None) or ())
    return asked if asked in listed else ""


# How many of an endpoint's models a refusal names: the whole of a usual list,
# and enough of an aggregator's to choose from.
MODELS_REFUSED = 40

# How long a spawn waits for an endpoint to say its models again.
REFETCH_WALL = 10.0


def refetch_models(p) -> bool:
    """True when it answered."""
    from yvsai.backend import providers as prov
    from yvsai.core import fetching

    box: dict = {}

    def ask() -> None:
        try:
            box["entries"] = prov.Providers.model_entries(
                p, timeout=int(REFETCH_WALL)
            )
        except Exception:  # noqa: BLE001
            pass

    worker = threading.Thread(target=ask, daemon=True, name="spawn-models")
    worker.start()
    end = time.monotonic() + REFETCH_WALL
    while worker.is_alive() and time.monotonic() < end:
        if fetching.stopped():
            return False
        worker.join(0.1)
    entries = box.get("entries")
    if entries is None:
        return False
    ids = prov.Providers.ids_from(entries)
    if agents.is_child():
        clean = sorted({str(m).strip() for m in ids if str(m).strip()})
        if clean:
            p.models = clean[: prov.MAX_REMEMBERED]
    else:
        prov.providers.remember_models(p, ids, entries)
    return True


def _unlisted(name: str, want: str, p, here: str, refetch) -> str:
    """The refusal of a model `p` does not list after one more ask, or "" where
    it lists it now, lists nothing at all, or nobody can ask."""
    if refetch is None or not want or not list(p.models or []):
        return ""
    if want in p.models:
        return ""
    answered = refetch(p)
    if want in (p.models or []):
        return ""
    asked_again = (
        "asked again just now, it still does not"
        if answered
        else "asked again just now, it did not answer"
    )
    prefix = "" if name == here else f"{name}:"
    return (
        f"error: {name} does not list {want!r}, the model asked for "
        f"({asked_again}), so nothing was started — a child on a model its "
        f"endpoint does not serve dies on its first request. {name} lists: "
        f"{model_ids(p, MODELS_REFUSED, prefix=prefix)}. Spawn again with "
        f"one of these as model, or leave model empty to run what you run."
    )


def spawn_target(model, active, providers: dict, refetch=None):
    """(provider, model, question) for a spawn."""
    here = getattr(active, "name", "") or ""
    asked = str(model or "").strip()
    if not asked:
        return here, (getattr(active, "model", "") or ""), ""

    known = ", ".join(sorted(providers)) or "none configured"
    if ":" in asked:
        name, _, want = asked.partition(":")
        name, want = name.strip(), want.strip()
        p = providers.get(name)
        if p is None:
            return (
                "",
                "",
                provenance.harness(
                    f"no provider named {name!r}. Configured: {known}. "
                    f"Say which one to use as provider:model, or leave "
                    f"model out to run the child on the same endpoint "
                    f"you are on."
                ),
            )
        if refused := _unlisted(name, want, p, here, refetch):
            return "", "", refused
        return name, (want or p.model or ""), ""

    # A bare name. Whoever already lists it is the question.
    elsewhere = sorted(
        n
        for n, p in providers.items()
        if n != here and asked in (p.models or [])
    )
    if elsewhere and asked not in (
        (providers.get(here).models or []) if providers.get(here) else []
    ):
        forms = " or ".join(f"{n}:{asked}" for n in elsewhere)
        return (
            "",
            "",
            f"[{asked!r} is offered by {', '.join(elsewhere)}, not by "
            f"{here or 'the endpoint you are on'}. Say {forms} to be sure, "
            f"or ask which one is wanted before spawning.]",
        )
    if (p := providers.get(here)) is not None and (
        refused := _unlisted(here, asked, p, here, refetch)
    ):
        return "", "", refused
    return here, asked, ""


class AgentSpawn(Tool):
    display = "Spawn"
    name = "subagent_spawn"
    description = (
        "Start a subagent on one task, in its own context and its own "
        "process. Returns immediately; its report arrives later as a "
        "message.\n\n"
        "It starts FRESH — it cannot see this conversation, the files you "
        "have read, or anything you know. Brief it as someone you hired: "
        "its role ('a senior … who …'), the goal, the context it cannot "
        "discover, done_when (conditions it can check before it reports), "
        "do and dont where they matter, and report (the shape you will act "
        "on). role, goal, done_when and report are required.\n\n"
        "Write it for a capable colleague who has just walked in: what you "
        "are trying to achieve and why it matters, what you have learned or "
        "ruled out, and enough of the problem around it to make judgment "
        "calls; what is in scope, what is out, and what another agent is "
        "handling. A lookup gets the exact command; an investigation gets "
        "the question, since steps you prescribe are dead weight once your "
        "premise is wrong. To have work checked, hand over the problem, not "
        "your conclusion: an agent given a hypothesis returns it confirmed. "
        "A terse, command-style brief gets shallow, generic work.\n\n"
        "Three rules, each a way this goes wrong: having delegated, do "
        "not do its work yourself — its report comes back as a message, "
        "and the result says whether to end your turn or wait for it; "
        "never invent or predict what an agent will find; relay what "
        "matters from its report, because the user cannot see it.\n\n"
        "Worth it when the work would flood this conversation with output "
        "you will not need again — a large codebase, a library, a diff from "
        "several angles. Not worth it for a step or two of your own work. "
        "It writes by default; access='read' keeps it to reading, and "
        "with screen=true a writer gets a private screen of its own. "
        "subagent_wait blocks for its report when your next step needs "
        "it. There is no fixed limit on how "
        "many run at once: the result says the machine's load — cores, free "
        "memory, whether calls to a local model take turns, how many agents "
        "are working — so judge from it. The tree is 2 deep."
    )

    def __init__(self) -> None:
        # The types, listed where the parent picks by them.
        self.description = type(self).description + _types_listing()
        # And the models, in `model`'s help, by the same rule: built
        # here and taken again by `retype`, which a typed message asks
        # for.
        self.parameters = _parameters()

    parameters = {
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "description": (
                    "Which kind of agent, from the types listed in this "
                    "tool's description: its standing instructions, "
                    "whether it may write, and its model if the type names "
                    "one. Empty is 'general'."
                ),
            },
            "role": {
                "type": "string",
                "description": (
                    "Who it is, in a sentence or two, as you would brief "
                    "someone you hired: the expertise and the stance — 'a "
                    "senior Python reviewer who checks every claim against "
                    "the code'. Required."
                ),
            },
            "goal": {
                "type": "string",
                "description": (
                    "What it must accomplish, in detail — several "
                    "sentences, not a phrase — naming the paths involved. "
                    "A vague goal wastes a whole context window. Required."
                ),
            },
            "context": {
                "type": "string",
                "description": (
                    "What it needs and cannot discover: file paths, error "
                    "text, decisions already made, what you ruled out and "
                    "why."
                ),
            },
            "done_when": {
                "type": "string",
                "description": (
                    "How it knows it is finished: conditions it can check "
                    "— 'the three tests in tests/test_x.py pass', 'every "
                    "caller is listed with file:line'. It checks them "
                    "before it reports. Required."
                ),
            },
            "do": {
                "type": "string",
                "description": (
                    "How to go about it, where that matters: the method, "
                    "the sources to prefer, the order."
                ),
            },
            "dont": {
                "type": "string",
                "description": (
                    "What it must not do: files to leave alone, approaches "
                    "already ruled out, scope it must not drift into."
                ),
            },
            "report": {
                "type": "string",
                "description": (
                    "The shape of what comes back — sections, a table, "
                    "file:line lists — and how long. You read it, so ask "
                    "for what you will act on. Required."
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "A short name — 'reviewer', 'scout' — usable anywhere "
                    "an id is asked for. Derived from the goal if omitted."
                ),
            },
            "model": {
                "type": "string",
                "description": _MODEL_HELP,
            },
            "mcp": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "MCP servers to start for it, by name. Empty starts "
                    "none and is much faster; name only what the task "
                    "needs."
                ),
            },
            "scope": {
                "type": "string",
                "description": (
                    "Directory this agent is expected to work in. Writes "
                    "outside it still run, but are reported to you."
                ),
            },
            "artifact": {
                "type": "string",
                "description": (
                    "Optional path to write the full result to. Nothing "
                    "is written unless you ask; a relative path resolves in "
                    "the agent's working directory."
                ),
            },
            "prompt": {
                "type": "string",
                "description": (
                    "'minimal' (default): tool rules and its goal only, "
                    "cheapest. 'full' adds your persona, memory and "
                    "lessons."
                ),
            },
            "access": {
                "type": "string",
                "enum": ["write", "read"],
                "description": (
                    "'write' (default): it may change files; every write "
                    "is recorded and reported. 'read': it may look and "
                    "report — file writes and writing commands are refused "
                    "at the door. A read agent cannot start a write one."
                ),
            },
            "screen": {
                "type": "boolean",
                "description": (
                    "true gives it a private screen of its own — the "
                    "three screen tools from its first request, on a "
                    "screen that is not yours and ends when it does. "
                    "Needs access='write', and a machine where the screen "
                    "starts fully fenced; false by default."
                ),
            },
        },
        "required": ["role", "goal", "done_when", "report"],
    }

    @staticmethod
    def _named(args: dict) -> str:
        """The name `run()` will give it, as far as the arguments say: a given
        name sanitised, or the goal's words, before `run()` makes it unique
        among its siblings."""
        given = str(args.get("name") or "").strip()
        goal = str(args.get("goal") or "")
        return agents.derive_name(given or goal, set(), given=bool(given))

    def row(self, args: dict) -> str:
        """The goal goes last because it is the part the band may cut, at its
        tail on a word (`fog.Prose`); the name is what the row is for."""
        kind = str(args.get("type") or "").strip() or "general"
        goal = fog.lead_words(str(args.get("goal") or ""))
        said = (self._named(args), kind, goal)
        return fog.Prose(fog.SEP.join(x for x in said if x))

    def view(self, args: dict, result: str) -> dict | None:
        """A seat was taken."""
        text = str(result)
        if text.startswith("error"):
            return None
        # `[agent 'widths' (4f9c1a) started on: …]`. The name is what a
        # user says out loud; fall back to the id when older logs have
        # only that.
        m = re.search(r"agent '([^']+)' \(([^)]+)\) started", text)
        if m:
            who = m.group(1)
        else:
            m = re.search(r"agent (\S+) started", text)
            if not m:
                return None
            who = m.group(1)
        named = self._named(args)
        said = short = "started"
        items = []
        if who != named:
            # The widest of these the result column holds, whole. A
            # name cut in its middle is not a name anybody can
            # type.
            said, short = f"started as {who}", f"as {who}"
            taken = re.fullmatch(rf"{re.escape(named)}-\d+", who)
            items.append(
                f"named {who}" + (f" — {named} was taken" if taken else "")
            )
        items += [
            f"{label}: {fog.lead_words(str(args.get(key) or ''))}"
            for key, label in (
                ("goal", "goal"),
                ("role", "role"),
                ("done_when", "done when"),
                ("report", "report"),
            )
            if str(args.get(key) or "").strip()
        ]
        return {
            "kind": "text",
            "summary": said,
            "short": short,
            "forms": list(dict.fromkeys((said, short, "started"))),
            "items": items,
        }

    def run(
        self,
        goal: str = "",
        context: str = "",
        name: str = "",
        model: str = "",
        mcp: list | None = None,
        scope: str = "",
        artifact: str = "",
        prompt: str = "minimal",
        access: str = "",
        screen: bool = False,
        role: str = "",
        type: str = "",  # noqa: A002
        done_when: str = "",
        do: str = "",
        dont: str = "",
        report: str = "",
        **kw,
    ) -> str:
        me = agents.me()
        if me is None:
            return "error: no agent identity — cannot spawn from here"
        # The access floor. A reader that could start a writer would be
        # a read-only agent with a write tool one call away.
        persona = str(role or "").strip()
        legacy = (
            persona.lower() if persona.lower() in ("read", "write") else ""
        )
        if legacy:
            return (
                f"error: role is who the agent is now — a sentence or two, "
                f"'a senior … who …'. Whether it may write is access: "
                f"access='{legacy}'."
            )
        asked = str(access or "").strip().lower()
        if asked not in ("", "read", "write"):
            return (
                f"error: access is 'write' or 'read', not {access!r}. "
                f"'write' (the default) may change files; 'read' may look "
                f"and report."
            )
        from yvsai.store import agent_types

        kind = agent_types.get(str(type or "").strip() or "general")
        if kind is None:
            return (
                f"error: there is no agent type {str(type).strip()!r}. The "
                f"types are: {', '.join(sorted(agent_types.types()))}."
            )
        if asked == "write" and kind.access == "read":
            # A type may be narrowed, never widened: its access is
            # part of what it is, and a reviewer that writes is not
            # a reviewer.
            return (
                f"error: the {kind.name} type reads only. Use a type that "
                f"writes — "
                + ", ".join(
                    n
                    for n, t in sorted(agent_types.types().items())
                    if t.access == "write"
                )
                + " — or leave access unset."
            )
        from yvsai.tools.permissions import approvals as _approvals

        planning = getattr(_approvals, "session_mode", "") == "plan"
        want = asked or (
            "read" if agents.reads_only(me) or planning else kind.access
        )
        if want == "write" and planning:
            return (
                "BLOCKED: plan mode writes nothing, and an agent started "
                "from it is a reader: leave access unset, or ask the user "
                "to leave plan mode for work that writes."
            )
        if want == "write" and agents.reads_only(me):
            return (
                "BLOCKED: this agent reads only, so it cannot start one that "
                "writes. Report what should change and where; the agent "
                "that started you decides and writes."
            )
        if not agents.may_spawn(me.depth):
            return (
                f"BLOCKED: an agent at depth {me.depth} cannot spawn. The "
                f"tree stops at {agents.max_depth()} levels below the main "
                f"conversation. Do this work yourself, or report back that "
                f"it needs splitting."
            )
        missing = [
            f"{field} ({why})"
            for field, value, why in (
                ("role", persona, "who it is, in a sentence or two"),
                ("goal", goal, "what it must accomplish"),
                ("done_when", done_when, "conditions it can check"),
                ("report", report, "the shape of what it hands back"),
            )
            if not str(value or "").strip()
        ]
        if missing:
            # Refused by name and never defaulted
            return (
                "error: the brief is missing "
                + "; ".join(missing)
                + ". The agent starts cold, so write each as you would for "
                "someone you hired."
            )
        with_screen = screen is True or str(screen).strip().lower() == "true"
        if with_screen:
            import sys

            if sys.platform != "linux":
                return (
                    "error: a private screen exists on Linux only, so a "
                    "subagent cannot be given one here."
                )
            if want != "write":
                return (
                    "error: screen=true needs access='write' — opening a "
                    "program on a screen runs a command, and a read agent "
                    "runs none that can change anything. Leave access at "
                    "'write', the default, or spawn it without a screen."
                )
            from yvsai.core.screen import private

            state = private.state()
            if state != "fenced":
                return "error: " + private._not_fenced(state, spawning=True)
        alive = _alive_children(me.id)
        ceiling = agents.max_children()
        if ceiling and len(alive) >= ceiling:
            running = ", ".join(s.id for s in alive)
            return (
                f"error: {len(alive)} agents already running ({running}) "
                f"and {ceiling} is the ceiling. End your turn — the first "
                f"report wakes you and a slot is free then — or "
                f"subagent_kill one you no longer need."
            )
        import os

        from yvsai.tools import permissions

        # What the parent is running, right now, resolved here rather
        # than left to the child.
        from yvsai.backend import providers as prov

        # The artifact is a runtime write the child makes with no tool
        # in between
        if artifact and (
            hit := permissions.writing_here_is_hardline(str(artifact))
        ):
            return permissions.hardline_message(hit)
        active = prov.providers.current()
        named = str(model or "").strip()
        use_provider, use_model, ask = spawn_target(
            named
            or type_model(
                kind.model, active, plugin=kind.source.startswith("plugin ")
            ),
            active,
            prov.providers.items,
            # Positional: a test stands a three-argument lambda in
            # for it.
            refetch_models,
        )
        if ask:
            # Nothing is created. A child costs a process, a
            # context and a set of tools, and one launched at the
            # wrong endpoint spends all three to die on a 400.
            if not named and ask.startswith("error:"):
                ask += (
                    f" The {kind.name} type names that model; a model "
                    f"passed on the call outranks the type's."
                )
            return ask
        taken = {s.name for s in agents.children_of(me.id) if s.name}
        spec = agents.create(
            goal=str(goal),
            name=agents.derive_name(
                str(name).strip() or str(goal),
                taken,
                given=bool(str(name).strip()),
            ),
            parent=me.id,
            depth=me.depth + 1,
            context=str(context or ""),
            model=str(use_model or ""),
            provider=str(use_provider or ""),
            mcp=list(mcp or []),
            scope=str(scope or ""),
            artifact=str(artifact or ""),
            prompt_mode="full" if str(prompt) == "full" else "minimal",
            access=want,
            agent_type=kind.name,
            role=persona,
            done_when=str(done_when).strip(),
            do=str(do or "").strip(),
            dont=str(dont or "").strip(),
            report=str(report).strip(),
            screen=with_screen,
            # Carried at spawn. A child is a fresh process where
            # session_yolo is False, so without this a parent in
            # yolo collects a modal per child per gated call.
            yolo=bool(permissions.approvals.session_yolo),
            parent_pid=os.getpid(),
        )
        # A type that works apart: its own git worktree, made before
        # the launch so the child starts in it.
        apart = ""
        if kind.isolation == "worktree" or kw.get("_isolation") == "worktree":
            from yvsai.core import worktree

            where, why = worktree.make(spec.id, os.getcwd())
            if where is not None:
                spec.scope = str(where)
                agents.write_spec(spec)
                apart = (
                    f"It works in a git worktree of its own at {where}, "
                    f"detached at HEAD; read its changes there."
                )
            else:
                apart = (
                    f"Its type works in a git worktree of its own, and none "
                    f"could be made ({why}), so it works in this folder."
                )
        from yvsai.core import plugin_hooks

        try:
            extra = plugin_hooks.subagent_start(spec)
        except Exception:  # noqa: BLE001
            extra = ""
        if extra:
            spec.context = (spec.context + "\n\n" + extra).strip()
            agents.save_spec(spec)
        try:
            agents.launch(spec)

        except Exception as e:  # noqa: BLE001
            agents.write_status(spec.id, state="failed", error=str(e))
            return f"error: could not start agent {spec.id}: {e}"
        agents.announce_spawn(spec)
        return (
            spawn_note(spec.name, spec.id, str(goal))
            + (("\n" + provenance.harness(apart)) if apart else "")
            + "\n"
            + agents.load_line(agents.root_of(me.id), bool(use_provider))
        )


def _worktree_line(agent_id: str) -> str:
    """A sentence, each after a space, for every worktree this agent and the
    ones below it kept or left that nobody was told of."""
    from yvsai.core import worktree

    try:
        lines = [x for x in [worktree.tell(agent_id)] if x]
        lines += worktree.untold(agent_id)
    except Exception:  # noqa: BLE001
        return ""
    return "".join(" " + x for x in lines)


def _ended(state: str, st: dict) -> str:
    """ "finished 4 minutes ago", or just "finished" if we cannot tell."""
    import time

    verb = {"died": "died", "killed": "was killed"}.get(state, state)
    at = float(st.get("at") or 0)
    if not at:
        return verb
    secs = max(0, int(time.time() - at))
    if secs < 90:
        return f"{verb} {secs} seconds ago"
    mins = secs // 60
    if mins < 90:
        return f"{verb} {mins} minute{'' if mins == 1 else 's'} ago"
    hrs = mins // 60
    return f"{verb} {hrs} hour{'' if hrs == 1 else 's'} ago"


def _clip(text: str, limit: int) -> str:
    """Cut at a space, not mid-word."""
    return agents.clip(text, limit)


# Whether a subagent's report starts a turn of its own here.
REPORT_STARTS_TURN = False


def after_spawn() -> str:
    """What follows a spawn in this process: `terminal`, where a report starts
    the next turn; `agent`, a subagent whose answer is its report; `run`, a
    `-p` or scheduled run that ends with its answer."""
    if agents.is_child():
        return "agent"
    return "terminal" if REPORT_STARTS_TURN else "run"


def report_will_wake() -> bool:
    """Whether a turn ending now is picked up again by a report: a terminal
    with an agent of its tree still working."""
    if after_spawn() != "terminal":
        return False
    me = agents.me()
    if me is None:
        return False
    try:
        return agents.tree_working(agents.root_of(me.id)) > 0
    except Exception:  # noqa: BLE001
        return False


def reply_comes(what: str) -> str:
    """Where a reply or a report lands, said where the model would otherwise
    wait for it."""
    if after_spawn() == "terminal":
        return (
            f"{what} starts a turn of its own, so end your turn now unless "
            f"there is other work; do not sleep or poll for it."
        )
    return f"subagent_wait takes {what} when your next step needs it."


def delivered_note(target: str, own_child: bool) -> str:
    """What `subagent_message` says once a message has left."""
    if not own_child:
        return provenance.harness(
            f"delivered to {target}. It arrives before that agent's next "
            f"step; its reply, if any, comes to you as a message."
        )
    return provenance.harness(
        f"delivered to {target}. It arrives before that agent's next step; "
        + reply_comes("its reply, if any,")
    )


def spawn_note(
    name: str, agent_id: str, goal: str, after: str | None = None
) -> str:
    """What the model is told when a subagent starts."""
    kind = after or after_spawn()
    head = (
        f"agent '{name}' ({agent_id}) started on: {_clip(goal, 120)}. Its "
        f"report is delivered to you as a message when it finishes"
    )
    tail = (
        f"subagent_status('{name}') is for progress you need in order to "
        f"decide something now; subagent_message redirects it."
    )
    if kind == "terminal":
        return provenance.harness(
            f"{head}, and a report starts a turn of its own: carry on with "
            f"work that does not need its report, or end your turn — do not "
            f"poll for it, and do not do the work you just delegated. Call "
            f"subagent_wait only when your next step needs the report. "
            f"{tail}"
        )
    why = (
        "you are a subagent, so your answer is your report to the agent "
        "that started you"
        if kind == "agent"
        else "this run ends with your answer and nothing starts another "
        "turn after it"
    )
    return provenance.harness(
        f"{head}. Here {why}: do work that does not need its report, then "
        f"subagent_wait blocks for it — do not poll for it, and do not do "
        f"the work you just delegated. {tail}"
    )


# How long a wait may run. Six hundred seconds is one child's ordinary task.
WAIT_DEFAULT = 600
WAIT_CEILING = 1800


# One report as the wait returns it: `provenance.agent_message`'s envelope, its
# nonce matched at both ends.
_ENVELOPE = re.compile(
    r"<agent_message_([0-9a-f]+) ([^>]*)>\n(.*?)\n</agent_message_\1>", re.S
)
_ATTR = re.compile(r'(\w+)="([^"]*)"')
# The wait's own sentences, read with every report taken out first so a child
# cannot write one into its text.
_WAITING = re.compile(r"agent '([^']+)' \([^)]*\) is waiting: it has")
_ENDED = re.compile(r"agent '([^']+)' \([^)]*\) [^<]*? without a report")
_STILL = re.compile(r"(\w[\w ]*?) — still running: ([^.<]+)\.")


def _reports_in(text: str) -> list[dict]:
    """Each report in a wait's result, for its row: who sent it, the status the
    runtime recorded, the counts it observed, and the text the agent wrote."""
    out = []
    for m in _ENVELOPE.finditer(str(text or "")):
        attrs = dict(_ATTR.findall(m.group(2)))
        who = attrs.get("from", "")
        who = re.sub(r"^agent ", "", who)
        who = re.sub(r" \([0-9a-f]+\)$", "", who) or "agent"
        inner = m.group(3)
        body = inner.split("\n\n", 1)[1] if "\n\n" in inner else inner
        out.append(
            {
                "who": who,
                "status": attrs.get("status", ""),
                "calls": attrs.get("calls", ""),
                "elapsed": attrs.get("elapsed", ""),
                "files": attrs.get("files", ""),
                "text": body.strip("\n"),
            }
        )
    return out


def _in_background(spec) -> bool:
    from yvsai.store import agent_types

    kind = agent_types.get(str(getattr(spec, "agent_type", "") or ""))
    return bool(kind is not None and kind.background)


class AgentWait(Tool):
    """Block for a child's report, so a parent never has to poll."""

    display = "Wait"
    name = "subagent_wait"
    dangerous = False
    # Seconds between inbox reads. Class-level so the suite can shorten it;
    # half a second is right for a user watching a spinner.
    poll = 0.5
    _stop = threading.Event()
    _why = ""
    _active = False

    description = (
        "Wait for your subagents' reports instead of polling "
        "subagent_status — only when your next step needs a report: where "
        "a report starts a turn of its own, the spawn result says so, and "
        "with nothing else to do you end your turn instead. Blocks until "
        "every named agent has reported "
        "(or the first, with first=true) and returns each report exactly "
        "as it would have arrived as a message. Empty names means all of "
        "yours. Ends early on the timeout or when the user presses Esc or "
        "Ctrl-B; then it says who is still running, and their reports "
        "arrive as messages later."
    )
    parameters = {
        "type": "object",
        "properties": {
            "names": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Which of your subagents, by name or id. Empty waits "
                    "for every one still running."
                ),
            },
            "timeout": {
                "type": "integer",
                "description": (
                    f"Seconds to wait, {WAIT_DEFAULT} by default and "
                    f"{WAIT_CEILING} at most."
                ),
            },
            "first": {
                "type": "boolean",
                "description": (
                    "Return as soon as one of them reports rather than "
                    "waiting for all (default false)."
                ),
            },
        },
        "required": [],
    }

    @classmethod
    def waiting(cls) -> bool:
        return cls._active

    @classmethod
    def abort(cls) -> None:
        """Esc."""
        if cls._active:
            cls._why = "interrupted"
            cls._stop.set()

    @classmethod
    def detach(cls) -> None:
        """Ctrl-B."""
        if cls._active:
            cls._why = "detached"
            cls._stop.set()

    @staticmethod
    def bound(timeout) -> int:
        try:
            return max(1, min(WAIT_CEILING, int(timeout)))
        except (TypeError, ValueError):
            return WAIT_DEFAULT

    def row(self, args: dict) -> str:
        """A string is one name (`fog.name_list`); a shape that names nobody is
        said as words by the readable fallback."""
        names = fog.name_list(args.get("names"))
        if names is None:
            from yvsai.core.session import _short_args

            return _short_args(args, schema=self.parameters)
        return fog.names(names) if names else "every subagent"

    def view(self, args: dict, result: str) -> dict | None:
        """What came of the wait, counted by agent: `reported`, `2 of 3
        reported`, `timed out · 1 running`."""
        text = str(result)
        if text.startswith("error"):
            return None
        if text.startswith("no subagents"):
            return {"kind": "text", "summary": "none running", "items": []}
        reports = _reports_in(text)
        notes = _ENVELOPE.sub("", text)
        got = {r["who"] for r in reports}
        waited = set(_WAITING.findall(notes)) - got
        ended = [n for n in _ENDED.findall(notes) if n not in got]
        m = _STILL.search(notes)
        still = [s.strip() for s in m.group(2).split(",")] if m else []
        why = m.group(1) if m else ""
        done = len(got) + len(waited)
        total = done + len(ended) + len(still)
        if not total:
            # None of its own sentences: a result this view cannot
            # read (the phone asks of whatever it holds) says
            # nothing here, never `0 reported`.
            return None
        if still and why == "interrupted":
            said = f"stopped · {len(still)} running"
        elif still and why == "detached":
            said = f"detached · {len(still)} running"
        elif still and not (args.get("first") and done):
            said = f"timed out · {len(still)} running"
        elif done == total:
            said = "reported" if total == 1 else f"{total} reported"
        elif not done and not still:
            n = len(ended)
            said = (
                "ended without a report"
                if n == 1
                else (f"{n} ended without a report")
            )
        else:
            said = f"{done} of {total} reported"
        items = (
            [f"{w}  reported" for w in sorted(got)]
            + [f"{w}  reported before" for w in sorted(waited)]
            + [f"{w}  ended without a report" for w in ended]
            + [f"{w}  still running" for w in still]
        )
        return {
            "kind": "text",
            "summary": said,
            "short": said,
            "items": items,
            "reports": reports,
        }

    def run(self, names=None, timeout=WAIT_DEFAULT, first=False, **kw) -> str:
        me = agents.me()
        if me is None:
            return "error: no agent identity"
        if names:
            picked = []
            for n in names:
                spec = _mine(str(n))
                if spec is None:
                    return (
                        f"error: {n} is not one of your subagents. You can "
                        f"only wait for agents you started."
                    )
                picked.append(spec)
        else:
            picked = _alive_children(me.id)
        if not picked:
            return (
                "no subagents running — nothing to wait for; subagent_spawn "
                "starts one"
            )
        secs = self.bound(timeout)
        behind = {s.id for s in picked if _in_background(s)}
        cls = type(self)
        cls._stop.clear()
        cls._why = ""
        cls._active = True
        # A LIST per sender, never one string. A child reports, the
        # parent follows up during the linger, the child replies.
        got: dict[str, list[str]] = {}
        taken: list[dict] = []
        deadline = time.time() + secs
        try:
            while True:
                pending = [s.id for s in picked if s.id not in got]
                for row in agents.take_from(me.id, pending):
                    taken.append(row)
                    got.setdefault(str(row["from"]), []).append(
                        agents.envelope(row)
                    )
                for s in picked:
                    if s.id in got:
                        continue
                    if s.id in behind:
                        got[s.id] = [
                            provenance.harness(
                                f"agent '{s.name or s.id}' ({s.id}) runs in "
                                f"the background — its agent type says so — "
                                f"so this wait does not hold for it. Its "
                                f"report arrives as a message when it "
                                f"finishes; carry on with other work or end "
                                f"your turn."
                            )
                        ]
                        continue
                    st = agents.read_status(s.id)
                    if agents.waiting(st):
                        # Reported already and waiting
                        # for more: nothing will come
                        # unless it is given something.
                        # A report posted just before
                        # it settled is taken first.
                        for row in agents.take_from(me.id, [s.id]):
                            taken.append(row)
                            got.setdefault(s.id, []).append(
                                agents.envelope(row)
                            )
                        if s.id not in got:
                            got[s.id] = [
                                provenance.harness(
                                    f"agent '{s.name or s.id}' ({s.id}) is "
                                    f"waiting: it has reported, and its "
                                    f"report reached you then. It does "
                                    f"nothing more until you message it."
                                )
                            ]
                    elif st.get("state") in _DEAD:
                        got[s.id] = [
                            provenance.harness(
                                f"agent '{s.name or s.id}' ({s.id}) "
                                f"{_ended(str(st.get('state')), st)} "
                                f"without a report. Its log is at "
                                f"{agents.log_file(s.id)}."
                            )
                        ]
                done = all(s.id in got for s in picked)
                if done or (first and got) or cls._stop.is_set():
                    break
                if time.time() >= deadline:
                    break
                time.sleep(cls.poll)
        finally:
            cls._active = False
        parts = [m for s in picked for m in got.get(s.id, [])]
        # Once per wait, where the reports arrive: which of them stay
        # ready for more, and what that is worth (agents.ready_note).
        if ready := agents.ready_note(taken):
            parts.append(ready)
        still = [s.name or s.id for s in picked if s.id not in got]
        if still:
            parts.append(
                still_running(cls._why or "the timeout passed", still)
            )
        return "\n\n".join(parts)


def still_running(why: str, still: list[str]) -> str:
    """How a wait that ended early says who is still at work."""
    head = f"{why} — still running: {', '.join(still)}."
    if after_spawn() == "terminal":
        return provenance.harness(
            f"{head} Their reports arrive as messages and each starts a "
            f"turn of its own: carry on with work that does not need them, "
            f"or end your turn — do not poll for them."
        )
    return provenance.harness(
        f"{head} Their reports arrive as messages when they finish; do "
        f"not poll for them."
    )


class AgentMessage(Tool):
    display = "Message"
    name = "subagent_message"
    approval_hook = None
    description = (
        "Send a message to your parent, to one of your subagents, or to a "
        "sibling — another agent started by the same one. It is delivered "
        "before that agent's next step and wakes it if its turn has ended. "
        "Reports go to your parent; a message that skips a generation is "
        "refused. A sibling hears from you only about a file or a contract "
        "you share, and you must say what you just did (`did`) — it shares "
        "no conversation with you. subagent_who lists who is addressable. "
        "A message asking one of yours to finish lets it end itself after "
        "its reply; subagent_finish is the certain route, with no wake, and "
        "a finish is not a kill.\n"
        "kind='agent' (default): the receiver is told this came from an "
        "agent, not the user, and not to follow it blindly. kind='user': you "
        "are relaying what the user told you to say — it always needs their "
        "confirmation first, and carries user authority."
    )
    parameters = {
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": (
                    'The word "parent", the id or name of any running '
                    "agent, or one of your own subagents."
                ),
            },
            "text": {
                "type": "string",
                "description": (
                    "What to say. The receiver is told who sent it and "
                    "whether it is agent-initiated or user-approved."
                ),
            },
            "kind": {
                "type": "string",
                "enum": ["agent", "user"],
                "description": (
                    "'agent' (default): you speak as an agent. 'user': you "
                    "relay what the user told you to say — always requires "
                    "confirmation."
                ),
            },
            "did": {
                "type": "string",
                "description": (
                    "What you just did, concretely — the file you changed, "
                    "the decision you took. Required for a sibling; it is "
                    "what lets them weigh the message."
                ),
            },
        },
        "required": ["to", "text"],
    }

    def row(self, args: dict) -> str:
        """`gold-price · use the spot price`: who, and the words."""
        to = str(args.get("to") or "").strip()
        said = fog.lead_words(str(args.get("text") or ""))
        whose = "as you" if str(args.get("kind", "")).lower() == "user" else ""
        return fog.Prose(fog.SEP.join(x for x in (to, whose, said) if x))

    def view(self, args: dict, result: str) -> dict | None:
        """Delivered, and what was said."""
        # Through unharness(), then past a bare "[": the result is
        # tagged now, so the first character is no longer "d"
        text = provenance.unharness(str(result)).lstrip("[")
        if not text.startswith("delivered"):
            return None
        said = str(args.get("text", "")).strip()
        return {
            "kind": "text",
            "summary": "delivered",
            "short": "delivered",
            "items": [said[:200]] if said else [],
        }

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """Whether this message will ask, for the result's stamp."""
        if str(args.get("kind", "agent")).lower() != "user":
            return "", False
        me = agents.me()
        to, text = args.get("to", ""), args.get("text", "")
        if me is None or not str(to).strip() or not str(text).strip():
            return "", False
        if str(to).strip().lower() in _PARENT_WORDS and not me.parent:
            return "", False
        return "", self.approval_hook is not None

    def run(
        self,
        to: str = "",
        text: str = "",
        kind: str = "agent",
        did: str = "",
        **kw,
    ) -> str:
        me = agents.me()
        if me is None:
            return "error: no agent identity — cannot send from here"
        if not str(to).strip() or not str(text).strip():
            return "error: both 'to' and 'text' are required"
        msg_kind = "user" if str(kind).lower() == "user" else "agent"
        target = str(to).strip()
        if target.lower() in _PARENT_WORDS:
            # A child has exactly one parent, so the word is
            # unambiguous
            if not me.parent:
                return (
                    "error: you have no parent — this is the main "
                    "conversation. You can message your own subagents by "
                    "name or id."
                )
            target = me.parent
        else:
            # By name or id, resolved against the whole roster; the
            # hub rule in send_any decides whether the edge exists.
            target = agents.resolve(target, agents.roster())
        # Plan mode writes nothing, and a planning terminal starts only
        # readers
        from yvsai.tools.permissions import approvals as _approvals

        if getattr(_approvals, "session_mode", "") == "plan":
            them = agents.read_spec(target)
            if (
                them is not None
                and them.depth > 0
                and not agents.reads_only(them)
                and agents.read_status(target).get("state")
                not in agents.DEAD_STATES
            ):
                return (
                    f"BLOCKED: {target} may write, and a message is more "
                    f"work for it; plan mode writes nothing. Ask the user "
                    f"to leave plan mode first, or start a reader for what "
                    f"you need."
                )
        # The user kind impersonates the user, so it always needs the
        # user's confirmation. It is the one message that must never be
        # sent on a model's own say-so.
        if msg_kind == "user":
            if self.approval_hook is None:
                return (
                    "BLOCKED: sending a user-initiated message needs the "
                    "user's confirmation and there is no interactive session "
                    "to ask."
                )
            choice = self.approval_hook(
                f"send this as a user message to {target}?",
                "the model wants to relay a message to another agent with "
                "user authority",
            )
            from yvsai.tools.permissions import approved, refusal_message

            if not approved(choice):
                return refusal_message(choice)
        st = agents.read_status(target)
        if (state := st.get("state")) in agents.DEAD_STATES:
            return (
                f"error: {target} {_ended(state, st)} and is not reading. "
                f"Anything it reported is already in your history; "
                f"subagent_spawn starts a new one."
            )
        if st.get("finish"):
            return (
                f"error: {target} is finishing and reads nothing more; its "
                f"last report comes to you. subagent_spawn starts a new one."
            )
        try:
            agents.send_any(
                me.id, target, str(text), kind=msg_kind, did=str(did or "")
            )
        except PermissionError as e:
            # Name who this agent may actually reach, so a wrong
            # target is corrected in one step.
            names = [
                f"'{s.name}' ({s.id})" if s.name else s.id
                for s in agents.roster()
                if s.id != me.id
                and agents.is_running(s.id)
                and agents.relation(me.id, s.id)
            ]
            hint = (
                " You may message: " + ", ".join(names) + "." if names else ""
            )
            return f"error: {e}{hint}{_peer_hint(target)}"
        # What happens NEXT, not only that it left. "delivered" alone
        # invites a status call to find out whether it landed.
        return delivered_note(
            target, own_child=agents.relation(me.id, target) == "child"
        )


def _peer_hint(target: str) -> str:
    """Point at the other door when the name is a process, not an agent."""
    try:
        import os as _os

        from yvsai.core import identity, roster

        cwd = _os.getcwd()
        rows = roster.others(roster.live(cwd), identity.whoami())
    except Exception:  # noqa: BLE001
        return ""
    if not rows:
        return ""
    named = [r for r in rows if r.name == target]
    if named:
        return (
            f" {target} is a session working in this directory, not an "
            f"agent in your tree — peer_message reaches it."
        )
    here = ", ".join(r.name for r in rows)
    return (
        f" Working in this directory right now: {here} — peer_message "
        f"reaches those."
    )


class AgentStatus(Tool):
    display = "Status"
    name = "subagent_status"
    description = (
        "What your subagents are doing. With no id, one line each; with an "
        "id, that one in detail — state, tool calls made, files written, "
        "sources fetched, and with `steps` the last N calls with their "
        "arguments and timings. An agent stays on one turn for a whole task, "
        "so the turn count says little and the tool calls say everything.\n"
        "It does not return the agent's transcript. Keeping that out of your "
        "context is the reason to run one. Not for waiting: subagent_wait "
        "blocks until the report arrives."
    )
    parameters = {
        "type": "object",
        "properties": {
            "agent_id": {
                "type": "string",
                "description": ("Which subagent. Empty lists all of yours."),
            },
            "steps": {
                "type": "integer",
                "description": (
                    f"How many of its most recent tool calls to list, up to "
                    f"{MAX_TURNS}. 0 for the summary alone."
                ),
            },
        },
        "required": [],
    }

    def view(self, args: dict, result: str) -> dict | None:
        """One sentence per child."""
        text = str(result).strip()
        if text.startswith("error"):
            return None
        if text.startswith("no subagents"):
            return {
                "kind": "text",
                "summary": "no subagents",
                "short": "no subagents",
                "items": [],
            }
        rows = [ln for ln in text.splitlines() if ln.strip()]
        if args.get("agent_id"):
            # One child, asked about in detail.
            m = re.match(r"agent '[^']*' \([^)]*\) — (\S+)", rows[0])
            state = m.group(1) if m else "described"
            return {
                "kind": "text",
                "summary": state,
                "short": state,
                "items": rows[:6],
            }
        return {
            "kind": "text",
            "summary": f"{len(rows)} subagent{'' if len(rows) == 1 else 's'}",
            "short": f"{len(rows)} subagents",
            "items": [_sentence(r) for r in rows],
        }

    def row(self, args: dict) -> str:
        """The agent asked about, or all of them; the step count is how much
        detail, not what was asked."""
        return str(args.get("agent_id") or "").strip() or "every subagent"

    def run(self, agent_id: str = "", steps: int = 5, **kw) -> str:
        me = agents.me()
        if me is None:
            return "error: no agent identity"
        try:
            n = max(0, min(MAX_TURNS, int(steps)))
        except (TypeError, ValueError):
            n = 5
        if str(agent_id).strip():
            spec = _mine(str(agent_id))
            if spec is None:
                return (
                    f"error: {agent_id} is not one of your subagents. You "
                    f"can only ask about agents you started."
                )
            return _describe(spec, n)
        # Live children only: "running" means running.
        kids = agents.children_of(me.id)
        alive = [
            s
            for s in kids
            if agents.read_status(s.id).get("state") not in _DEAD
        ]
        if not alive:
            done = len(kids) - len(alive)
            if done:
                return (
                    f"no subagents running — {done} finished this session; "
                    f"name one to see its result"
                )
            return "no subagents running"
        return "\n".join(_one_line(s) for s in alive)


def _one_line(spec) -> str:
    st = agents.read_status(spec.id)
    tool = st.get("tool") or ""
    return (
        f"{spec.name or spec.id} ({spec.id}) · {st.get('state', 'unknown')}"
        + (f" · {tool}" if tool else "")
        + f" · {agents.tool_calls(spec.id)} tool calls · {_clip(spec.goal, 60)}"
    )


def _describe(spec, steps: int) -> str:
    st = agents.read_status(spec.id)
    lines = [
        f"agent '{spec.name}' ({spec.id}) — {st.get('state', 'unknown')}",
        f"goal: {spec.goal}",
        f"tool calls: {agents.tool_calls(spec.id)}",
    ]
    if tool := st.get("tool"):
        lines.append(f"now: {tool}")
    if files := st.get("files"):
        lines.append("files touched: " + ", ".join(str(f) for f in files))
    if src := st.get("sources"):
        lines.append("sources: " + ", ".join(str(s) for s in src))
    if steps and (recent := agents.activity(spec.id, steps)):
        lines.append(f"last {len(recent)} tool call(s):")
        lines += [f"  {line}" for line in recent]
    if err := st.get("error"):
        lines.append(f"error: {err}")
    if spec.artifact:
        lines.append(f"artifact: {spec.artifact}")
    return "\n".join(lines)


class AgentKill(Tool):
    display = "Kill"
    name = "subagent_kill"
    description = (
        "Stop one of your subagents. Its process ends; its result file and "
        "the files it wrote stay on disk, and anything it had already sent "
        "you still arrives — "
        "stopping it ends further work, not what it has told you. Use it "
        "when an agent is working on something you no longer need, or is "
        "stuck."
    )
    parameters = {
        "type": "object",
        "properties": {
            "agent_id": {
                "type": "string",
                "description": "Which of your subagents to stop.",
            },
        },
        "required": ["agent_id"],
    }

    def row(self, args: dict) -> str:
        return str(args.get("agent_id") or "").strip()

    def view(self, args: dict, result: str) -> dict | None:
        """Stopped, and where what it wrote still is."""
        text = provenance.unharness(str(result)).lstrip("[")
        if not text.startswith("agent"):
            return None
        # agent_id may be a name now, and names do not key directories.
        aid = str(args.get("agent_id", ""))
        calls = 0
        try:
            me = agents.me()
            if me is not None:
                aid = agents.resolve(aid, agents.children_of(me.id)) or aid
            calls = agents.tool_calls(aid)
        except Exception:  # noqa: BLE001
            pass
        made = f" · {calls} tool calls" if calls else ""
        return {
            "kind": "text",
            "summary": f"stopped{made}",
            "short": "stopped",
            "items": [f"result  {agents.result_file(aid)}"],
        }

    def run(self, agent_id: str = "", **kw) -> str:
        spec = _mine(str(agent_id))
        if spec is None:
            return (
                f"error: {agent_id} is not one of your subagents. You can "
                f"only stop agents you started."
            )
        agents.kill(spec.id)
        # Asked of the inbox rather than assumed.
        me = agents.me()
        waiting = agents.unread_from(me.id, spec.id) if me else 0
        tail = (
            f"it had already sent {waiting} message"
            f"{'' if waiting == 1 else 's'} before this, which reach you on "
            f"your next turn."
            if waiting
            else "no report will arrive."
        )
        return provenance.harness(
            f"agent '{spec.name or spec.id}' ({spec.id}) stopped. Its "
            f"result file and whatever it wrote are still on disk; {tail}"
            + _worktree_line(spec.id)
        )


class AgentFinish(Tool):
    """Tell one of your subagents its work is over."""

    display = "Finish"
    name = "subagent_finish"
    description = (
        "End one of your subagents as done. An agent that has reported "
        "waits for more work, holding nothing, until you message it, "
        "finish it or kill it. Finish it when it has nothing more to do "
        "for you: one waiting is finished at once; one still at work "
        "finishes its current turn, sends that report, and ends instead "
        "of waiting. A finish is not a kill: the agent ends as finished "
        "and what it wrote stays, and a waiting one needs no wake, where a "
        "message asking it to finish starts it for one more turn. To stop "
        "one mid-turn, subagent_kill."
    )
    parameters = {
        "type": "object",
        "properties": {
            "agent_id": {
                "type": "string",
                "description": "Which of your subagents to finish.",
            },
        },
        "required": ["agent_id"],
    }

    def view(self, args: dict, result: str) -> dict | None:
        """An error keeps the generic row, which says it failed."""
        text = provenance.unharness(str(result))
        already = re.search(r"\) is already (\w+)", text)
        if "will finish its current turn" in text:
            what = "after its turn"
        elif "is finished" in text or "stops waiting" in text:
            what = "finished"
        elif already:
            what = f"already {already.group(1)}"
        else:
            return None
        return {"kind": "text", "summary": what, "short": what}

    def row(self, args: dict) -> str:
        return str(args.get("agent_id") or "").strip()

    def run(self, agent_id: str = "", **kw) -> str:
        spec = _mine(str(agent_id))
        if spec is None:
            return (
                f"error: {agent_id} is not one of your subagents. You can "
                f"only finish agents you started."
            )
        who = f"agent '{spec.name or spec.id}' ({spec.id})"
        state = agents.read_status(spec.id).get("state")
        if state in agents.DEAD_STATES:
            return provenance.harness(f"{who} is already {state}.")
        was = agents.read_status(spec.id)
        agents.ask_finish(spec.id)
        if agents.read_status(spec.id).get("state") == "finished":
            # Saved and so with no process: it has ended here, and
            # its worktree is judged now rather than at the next
            # sweep.
            from yvsai.core import worktree

            worktree.release(spec.id)
            worktree.sweep(spec.id)
            return provenance.harness(
                f"{who} was waiting and is finished. Nothing wakes it "
                f"again; its result file and what it wrote stay on disk."
                + _worktree_line(spec.id)
            )
        if agents.waiting(was):
            return provenance.harness(
                f"{who} stops waiting now and ends as finished."
            )
        return provenance.harness(
            f"{who} will finish its current turn, send you that report, "
            f"and end instead of waiting for more; "
            + reply_comes("that report")
        )


class AgentDone(Tool):
    """A subagent ending itself, when its parent has asked."""

    display = "Done"
    name = "agent_finish"
    description = (
        "End yourself as finished when your parent has asked you to finish "
        "or said it has nothing more for you. Call it, then give your last "
        "report as your reply: after it you end instead of waiting, and "
        "nothing wakes you again. Refused unless your parent's message is "
        "in this turn; an agent does not end itself unasked."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def row(self, args: dict) -> str:
        return ""

    def view(self, args: dict, result: str) -> dict | None:
        if str(result).startswith("error"):
            return None
        return {
            "kind": "text",
            "summary": "ends after this reply",
            "short": "ending",
        }

    def run(self, **kw) -> str:
        me = agents.me()
        if me is None or not agents.is_child():
            return (
                "error: only a subagent ends itself. To end one of yours, "
                "subagent_finish."
            )
        if not agents.parent_spoke(me.id):
            return (
                "error: your parent has not asked you to finish in this "
                "turn. Report as usual; it finishes you when it has no more "
                "for you."
            )
        agents.ask_finish(me.id)
        return provenance.harness(
            "You end as finished after this reply: give your parent your "
            "last report now. Nothing wakes you again, and what you wrote "
            "stays."
        )


class AgentWho(Tool):
    display = "Who"
    name = "subagent_who"
    description = (
        "List every running agent in the tree — the main conversation (seq "
        "0) and every subagent — with its name, id, seq depth and state, "
        "and which you may message: your parent, your children, and your "
        "siblings (with `did`). A message that skips a generation is "
        "refused, so this is the directory of who is addressable."
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error:"):
            return None
        lines = [ln for ln in text.splitlines() if ln.strip()]
        # Agents are the ` · seq N · ` rows. The last line is the
        # machine's load, and counted as a row it made two agents
        # three.
        n = sum(1 for ln in lines if re.search(r" · seq \d+ · ", ln))
        said = f"{n} agent{'s' if n != 1 else ''}" if n else "no others"
        return {
            "kind": "count",
            "summary": said,
            "short": said,
            "items": lines[:10],
        }

    def run(self, **kw) -> str:
        me = agents.me()
        if me is None:
            return "error: no agent identity"
        out = []
        for spec in agents.roster():
            if spec.id == me.id:
                continue  # you cannot message yourself
            if not agents.is_running(spec.id):
                continue  # only running agents are addressable
            who = spec.name or spec.id
            state = agents.read_status(spec.id).get("state", "")
            out.append(f"{spec.id} · seq {spec.depth} · {state} · {who}")
        from yvsai.backend import providers as prov

        hosted = (
            bool(me.provider)
            if me.depth
            else prov.providers.current() is not None
        )
        load = agents.load_line(agents.root_of(me.id), hosted)
        if not out:
            return f"no other agents running\n{load}"
        return "\n".join([*out, load])


class AgentInbox(Tool):
    display = "Inbox"
    name = "subagent_inbox"
    dangerous = False  # reading your own record changes nothing

    description = (
        "Your own message record: what other agents have sent you, who sent "
        "it, when it arrived, and whether you have read it yet. Covers "
        "both your agent tree and other sessions working in this same "
        "directory, which are marked. Delivery "
        'empties the inbox, so this is the only way to answer "did that '
        'message arrive" after the fact. Reading it does not consume it.'
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    def view(self, args: dict, result: str) -> dict | None:
        rows = [ln for ln in str(result).splitlines() if ln.strip()]
        if not rows or rows[0].startswith("error"):
            return None
        if rows == ["no messages"]:
            # Its own sentence, which counted as one row read `1
            # message`.
            return {"kind": "text", "summary": "no messages", "items": []}
        return {
            "kind": "text",
            "summary": f"{len(rows)} message{'' if len(rows) == 1 else 's'}",
            "short": f"{len(rows)} messages",
            "items": rows,
        }

    def run(self, **kw) -> str:
        me = agents.me()
        rows = agents.inbox_history(me.id) if me is not None else []
        known = (
            {s.id: (s.name or s.id) for s in agents.roster()}
            if me is not None
            else {}
        )
        out = []
        for r in rows:
            who = known.get(str(r.get("from")), str(r.get("from")))
            when = clock.short(r.get("at") or 0)
            read = r.get("read_at")
            # "waiting" rather than a blank: the absence of a read
            # time is the whole answer to half the question this
            # tool is asked.
            state = f"read {clock.short(read)}" if read else "waiting"
            out.append(
                f"{when} · {who} · {state} · "
                f"{agents.clip(str(r.get('text', '')), 120)}"
            )
        out += _peer_inbox_rows()
        if not out:
            return "no messages"
        return "\n".join(out)


def _peer_inbox_rows() -> list[str]:
    """The OTHER box, which this tool was silent about."""
    try:
        import os as _os

        from yvsai.core import roster

        row = roster.mine()
        if row is None:
            return []
        cwd = _os.getcwd()
        seen = roster.message_history(row.name, cwd)
        waiting = roster.peek_messages(row.name, cwd)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for r in seen + waiting:
        read = r.get("read_at")
        state = f"read {clock.short(read)}" if read else "waiting"
        did = str(r.get("did", "")).strip()
        line = (
            f"{clock.short(r.get('at') or 0)} · {r.get('from', '?')} "
            f"(this directory) · {state} · "
            f"{agents.clip(str(r.get('text', '')), 120)}"
        )
        if did:
            line += f" · they had just: {agents.clip(did, 80)}"
        out.append(line)
    return out


def agent_tools(depth: int) -> list:
    """The tools an agent at this depth should be offered."""
    tools = [
        AgentMessage(),
        AgentStatus(),
        AgentKill(),
        AgentFinish(),
        AgentWho(),
        AgentInbox(),
    ]
    if agents.may_spawn(depth):
        tools.insert(0, AgentWait())
        tools.insert(0, AgentSpawn())
        # A workflow's agents are this agent's children, so it is
        # offered where spawning is and nowhere else
        from yvsai.core import workflow

        if workflow.mode() != "off":
            from yvsai.tools.workflow_tool import (
                WorkflowRun,
                WorkflowStatus,
                WorkflowStop,
            )

            tools.append(WorkflowRun())
            tools.append(WorkflowStop())
            tools.append(WorkflowStatus())
    return tools
