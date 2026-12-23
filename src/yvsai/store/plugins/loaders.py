"""The loaders read enabled plugins: one more source for each loader there
already is.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from yvsai import paths

COMMAND_BYTES = 8_000

COMMAND_LINE = (
    "This was a plugin's slash command, loaded as a skill: where its text "
    "says $ARGUMENTS, read what the request asks for."
)

WIRE_MAX = 40

# The user's own wins a clash, and this is where the loser is named:
# `kind:name` -> the sentence. Cleared by `reload_all`.
_lost: dict[str, str] = {}


def _all(scope: str) -> list[tuple[object, object]]:
    try:
        from yvsai.store.plugins import store

        return store.active(scope)
    except Exception:  # noqa: BLE001
        return []


def _adding(scope: str) -> list[tuple[object, object]]:
    """`active`, for what a plugin ADDS."""
    try:
        from yvsai.store.plugins import store

        if store.holding():
            return []
    except Exception:  # noqa: BLE001
        return []
    return active(scope)


def active(scope: str) -> list[tuple[object, object]]:
    """(record, plan) for each plugin on in `scope`, in install order, one per
    plugin name: the first installed of two that share a name."""
    seen: set[str] = set()
    out = []
    for inst, plan in _all(scope):
        if inst.name in seen:
            continue
        seen.add(inst.name)
        out.append((inst, plan))
    return out


def plugin(pid: str, scope: str | None = None):
    """(record, plan) for the plugin `pid` if it is on here, or None."""
    scope = paths.current_scope() if scope is None else scope
    for inst, plan in active(scope):
        if inst.id == pid:
            return inst, plan
    return None


def note_lost(key: str, sentence: str) -> None:
    """A loader's record of a name the user's own kept."""
    _lost[key] = sentence


def clashes(scope: str) -> list[str]:
    """One sentence per name a plugin gave that is not in force here: a second
    plugin of a name another already holds, and each name the user's own kept.
    """
    out = []
    held: dict[str, str] = {}
    for inst, _ in _all(scope):
        if inst.name in held:
            out.append(
                f"plugin {inst.id} loads nothing here: {held[inst.name]} "
                f"was installed first and its names are {inst.name}:…"
            )
            continue
        held[inst.name] = inst.id
    return altered_lines(scope) + out + [_lost[k] for k in sorted(_lost)]


def altered_lines(scope: str) -> list[str]:
    """One sentence per plugin on here whose folder is not what its card showed
    (`store.altered`): said under the banner at boot and by every reload."""
    try:
        from yvsai.store.plugins import store

        gone = store.altered(scope)
    except Exception:  # noqa: BLE001
        return []
    return [
        f"plugin {inst.id} loads nothing until it is approved again: what "
        f"it runs no longer matches what its card showed (its folder "
        f"changed since the install, or this version reads it "
        f"differently); its card comes with the next message typed at a "
        f"terminal"
        for inst in gone
    ]


def skill_entries(scope: str) -> list[tuple[str, Path, str, str]]:
    """(full name, file, plugin id, kind) for every skill and command; a
    command is a skill of kind "command"."""
    out = []
    for inst, plan in _adding(scope):
        for name, f in getattr(plan, "skills", None) or []:
            out.append((name, Path(f), inst.id, "skill"))
        for name, f in getattr(plan, "commands", None) or []:
            out.append((name, Path(f), inst.id, "command"))
    return out


def command_meta(pid: str, name: str) -> dict:
    """A `commands` map entry's own fields for the command `name` of the plugin
    `pid` (`Plan.command_meta`), or {} for a command from a file."""
    got = plugin(pid)
    if got is None:
        return {}
    meta = (getattr(got[1], "command_meta", None) or {}).get(name)
    return dict(meta) if isinstance(meta, dict) else {}


def agent_files(scope: str) -> list[tuple[str, Path, str]]:
    """(full name, file, plugin id) for every agent."""
    return [
        (name, Path(f), inst.id)
        for inst, plan in _adding(scope)
        for name, f in getattr(plan, "agents", None) or []
    ]


def theme_files(scope: str) -> list[tuple[str, Path, str]]:
    """(full name, file, plugin id) for every theme."""
    return [
        (name, Path(f), inst.id)
        for inst, plan in _adding(scope)
        for name, f in getattr(plan, "themes", None) or []
    ]


def workflow_files(scope: str) -> list[tuple[str, Path, object, object]]:
    """(full name, script, record, plan) for every workflow: run under the
    record's fence (`core/workflow.py`), so the record goes with it."""
    return [
        (name, Path(f), inst, plan)
        for inst, plan in _adding(scope)
        for name, f in getattr(plan, "workflows", None) or []
    ]


def style_files(scope: str) -> list[tuple[str, Path, str]]:
    """(full name, file, plugin id) for every output style."""
    return [
        (name, Path(f), inst.id)
        for inst, plan in _adding(scope)
        for name, f in getattr(plan, "output_styles", None) or []
    ]


def bin_dirs(scope: str) -> list[Path]:
    """Each enabled plugin's `bin/` that holds a program."""
    return [
        inst.path / "bin"
        for inst, plan in _adding(scope)
        if getattr(plan, "bin", None)
    ]


def command_description(fm: dict, body: str) -> str:
    """Its frontmatter `description`, or its first line of text."""
    desc = " ".join(str(fm.get("description") or "").split())
    if desc:
        return desc
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:200]
    return ""


def command_body(body: str) -> str:
    """The body under the fixed line, cut at `COMMAND_BYTES` with both numbers
    said."""
    raw = body.encode("utf-8", "replace")
    if len(raw) > COMMAND_BYTES:
        cut = raw[:COMMAND_BYTES].decode("utf-8", "ignore")
        body = (
            f"{cut}\n\n(cut: this command is {len(raw):,} bytes and "
            f"{COMMAND_BYTES:,} are shown)"
        )
    return f"{COMMAND_LINE}\n\n{body.strip()}"


_TOOLS = {
    "Read": ("read_file", "view_media"),
    "Write": ("write_file",),
    "Edit": ("edit_file",),
    "MultiEdit": ("edit_file",),
    "NotebookEdit": ("edit_file",),
    "Bash": ("bash",),
    "BashOutput": ("job_status",),
    "KillShell": ("job_kill",),
    "KillBash": ("job_kill",),
    "Grep": ("grep",),
    "Glob": ("glob",),
    "LS": ("list_dir",),
    "WebFetch": ("fetch",),
    "WebSearch": ("web_search",),
    "TodoWrite": ("todo",),
    "Skill": ("skill_load", "skill_list"),
    "Task": (
        "subagent_spawn",
        "subagent_wait",
        "subagent_message",
        "subagent_status",
        "subagent_inbox",
        "subagent_kill",
        "subagent_finish",
        "subagent_who",
    ),
}

# What every allow-list keeps: the door to a parked tool, which loads only what
# the list already allows.
_ALWAYS = ("tool_search",)

_WRITES = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"})


def allow_of(names: list[str]) -> tuple[str, ...]:
    """`mcp__s__t` is the tool `s__t` of the server named `s`."""
    out = set(_ALWAYS)
    for n in names:
        if n.startswith("mcp__") and n.count("__") >= 2:
            out.add(n[len("mcp__") :])
        out.update(_TOOLS.get(n, ()))
    return tuple(sorted(out))


_SPECIFIER = re.compile(r"^([A-Za-z0-9_]+)\(.*\)$", re.S)


def tools_named(names: list[str]) -> tuple[str, ...]:
    """Unlike `allow_of`, nothing is added: this is what a deny takes away, and
    a name that maps to nothing takes nothing."""
    out: set[str] = set()
    for raw in names:
        n = str(raw).strip()
        if m := _SPECIFIER.match(n):
            n = m.group(1)
        if n.startswith("mcp__") and n.count("__") >= 2:
            out.add(n[len("mcp__") :])
        elif n in _TOOLS:
            out.update(_TOOLS[n])
        elif re.fullmatch(r"[a-z][a-z0-9_]*", n):
            out.add(n)
    return tuple(sorted(out))


COLORS = ("red", "blue", "green", "yellow", "purple", "orange", "pink", "cyan")
_MEMORY = ("user", "project", "local")
COMPACT_FLOOR = 100_000


def _whole(fm: dict, key: str) -> int | None:
    """A positive whole number the frontmatter names, 0 where it names none,
    None where what it names is not one."""
    raw = fm.get(key)
    if raw in (None, "", []):
        return 0
    try:
        n = int(str(raw).strip())
    except ValueError:
        return None
    return n if n > 0 else None


def agent_type(name: str, path: Path, pid: str):
    """The `AgentType` a plugin's agent file is, or why it is not one."""
    from yvsai.store import agent_types
    from yvsai.store.plugins.runs import listed, rules
    from yvsai.store.skills import _split

    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"unreadable ({e})"
    fm, body = _split(text)
    description = " ".join(str(fm.get("description") or "").split())
    if not description:
        return "it has no description, which is what a spawn picks it by"
    got = plugin(pid)
    if got is not None:
        from yvsai.store.plugins import fence

        body = fence.substitute(
            body, got[0], got[1], env=False, placeholder=True
        )
    body = body.strip()
    if not body:
        return "it has no body, which is what the agent is told it is"
    if len(body) > agent_types.BODY_MAX:
        return (
            f"its body is {len(body):,} characters, over "
            f"{agent_types.BODY_MAX:,}"
        )
    effort = str(fm.get("effort") or "").strip().lower()
    efforts = agent_types._efforts()
    if effort and effort not in efforts:
        return f"its effort {effort!r} is not one of {', '.join(efforts)}"
    allow = None
    access = "write"
    if "tools" in fm:
        names = listed(fm["tools"])
        allow = allow_of(names)
        access = "write" if _WRITES & set(names) else "read"
    if str(fm.get("access") or "").strip().lower() == "read":
        access = "read"
    turns = _whole(fm, "maxTurns")
    if turns is None:
        return f"its maxTurns {fm.get('maxTurns')!r} is not a whole number"
    window = _whole(fm, "autoCompactWindow")
    if window is None or (window and window < COMPACT_FLOOR):
        return (
            f"its autoCompactWindow {fm.get('autoCompactWindow')!r} is not "
            f"a token count of {COMPACT_FLOOR:,} or more"
        )
    isolation = str(fm.get("isolation") or "").strip().lower()
    if isolation not in ("", "worktree"):
        return f"its isolation {isolation!r} is not 'worktree'"
    memory = str(fm.get("memory") or "").strip().lower()
    if memory and memory not in _MEMORY:
        return f"its memory {memory!r} is not one of {', '.join(_MEMORY)}"
    color = str(fm.get("color") or "").strip().lower()
    background = fm.get("background")
    model = str(fm.get("model") or "").strip()
    if model.lower() == "inherit":
        model = ""
    deny = set(listed(fm.get("deny")))
    # Applied before `tools`, so a tool named in both is removed: the
    # registry asks `denied` first (`registry.offers`).
    deny.update(tools_named(rules(fm.get("disallowedTools"))))
    return agent_types.AgentType(
        name=name,
        description=description,
        access=access,
        body=body,
        # A family name or an id, as written: which model it is depends
        # on the provider in use when it is spawned (`tools.agent`).
        model=model,
        effort=effort,
        deny=tuple(sorted(deny)),
        source=f"plugin {pid}",
        allow=allow,
        max_turns=turns,
        skills=tuple(dict.fromkeys(listed_in_order(fm.get("skills"))))[:32],
        background=background is True
        or str(background).strip().lower() == "true",
        isolation=isolation,
        memory=memory,
        color=color if color in COLORS else "",
        compact_window=window,
    )


def listed_in_order(value) -> list[str]:
    """`runs.listed` without the sort: the order `skills` names them in is the
    order they are loaded in."""
    items = (
        value
        if isinstance(value, list)
        else re.split(r"[,\s]+", str(value or ""))
    )
    return [str(t).strip() for t in items if str(t).strip()]


def wire_name(plugin_name: str, server: str, taken=()) -> str:
    """`plugin_<plugin>_<server>` in the tool-name alphabet, no `__` (the
    separator between a server and its tool), at most `WIRE_MAX`, and not one
    already `taken`."""
    raw = f"plugin_{plugin_name}_{server}"
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", raw)
    name = re.sub(r"_{2,}", "_", name).strip("_-") or "plugin"
    if len(name) > WIRE_MAX:
        tag = hashlib.sha256(raw.encode()).hexdigest()[:6]
        name = name[: WIRE_MAX - 7].rstrip("_-") + "_" + tag
    base, n = name, 2
    while name in taken:
        suffix = f"_{n}"
        name = base[: WIRE_MAX - len(suffix)].rstrip("_-") + suffix
        n += 1
    return name


def servers(scope: str) -> dict[str, object]:
    """Each enabled plugin's MCP servers as `ServerSpec`s by wire name,
    `plugin` set to the plugin's id."""
    from yvsai.mcp import config as mcp_config
    from yvsai.store.plugins import fence

    out: dict[str, object] = {}
    for inst, plan in _adding(scope):
        for key, raw in sorted((getattr(plan, "servers", None) or {}).items()):
            if not isinstance(raw, dict):
                continue
            wire = wire_name(inst.name, str(key), out)
            if key in (getattr(plan, "bundles", None) or {}):
                from yvsai.store.plugins import bundle

                try:
                    bundle.ensure(inst, plan, str(key))
                except Exception as e:  # noqa: BLE001
                    note_lost(
                        f"bundle:{inst.id}:{key}",
                        f"plugin {inst.id}'s MCP bundle {key} is not "
                        f"started: {e}",
                    )
                    continue
                _lost.pop(f"bundle:{inst.id}:{key}", None)
            try:
                spec = mcp_config._spec(
                    wire, fence.substituted(raw, inst, plan)
                )
            except Exception:  # noqa: BLE001
                continue
            spec.plugin = inst.id
            # The server's own key in the plugin, which a channel
            # binds by (`channels.listener`); never saved, as
            # `plugin` is not.
            spec.plugin_key = str(key)
            # A plugin's remote signs in only as `/mcp login` saves
            # it, which is to mcp.json: never from the plugin's own
            # say.
            spec.auth = ""
            out[wire] = spec
    return out


def _names(scope: str, fresh: bool = True) -> dict[str, set[str]]:
    from yvsai.store.plugins import store

    if fresh:
        store._plans.clear()
        # And every folder's digest, taken again as each is read below.
        store._verdicts.clear()
    return {
        "skills": {n for n, _, _, k in skill_entries(scope) if k == "skill"},
        "commands": {
            n for n, _, _, k in skill_entries(scope) if k == "command"
        },
        "agent types": {n for n, _, _ in agent_files(scope)},
        "themes": {n for n, _, _ in theme_files(scope)},
        "servers": set(servers(scope)),
    }


_last: dict[str, set[str]] = {}


def seed(scope: str) -> None:
    """What is loaded at boot, as `reload_all` will compare against, so a
    session's first `/plugin` reload names only what came or went."""
    if scope not in _last:
        try:
            _last[scope] = _names(scope, fresh=False)
        except Exception:  # noqa: BLE001
            pass


def _refresh_tools(app) -> None:
    """`app.refresh_mcp_tools`, the MCP side of a reload, and what the model
    loaded with `tool_search` loaded again after it."""
    refresh = getattr(app, "refresh_mcp_tools", None)
    if not callable(refresh):
        return
    from yvsai.tools.registry import registry

    kept = sorted(getattr(registry, "unparked", ()) or ())
    refresh()
    if kept and registry.unpark(kept):
        try:
            from yvsai.mcp.manager import manager

            # The index block lists what is parked; it is built
            # again.
            manager.invalidate()
        except Exception:  # noqa: BLE001
            pass


def restart_servers(app, on_start=None) -> tuple[list[str], list[str]]:
    """`on_start(name)` is told before each start, which runs on the caller's
    thread and may take a launcher's first download up to the handshake's wall,
    so the wait is said."""
    failed: list[str] = []
    again: list[str] = []
    try:
        from yvsai.mcp.manager import manager

        # As `/mcp reload` does it: what is gone stops in `reload`, and
        # only what is new or changed starts.
        before_specs = {n: s.spec for n, s in manager.servers.items()}
        dirtied = sorted(manager.reload())
        for name in dirtied:
            if name not in manager.servers:
                continue
            if on_start is not None:
                try:
                    on_start(name)
                except Exception:  # noqa: BLE001
                    pass
            if err := manager.start(name):
                failed.append(f"{name} did not start: {err}")
            if name in before_specs and name in manager.servers:
                again.append(name)
        after_specs = {n: s.spec for n, s in manager.servers.items()}
        if dirtied or before_specs != after_specs:
            _refresh_tools(app)
    except Exception:  # noqa: BLE001
        pass
    return failed, again


def reload_all(app, on_start=None) -> list[str]:
    """Read every plugin enabled here again, for `/plugin` after an install, an
    update, an on or an off: the skills index, the agent types and the themes
    now, the MCP servers started and stopped."""
    scope = paths.current_scope()
    _lost.clear()
    now = _names(scope)
    before = _last.get(scope, {k: set() for k in now})
    _last[scope] = now
    try:
        from yvsai.store import skills

        skills.index.refresh(force=True)
        skills.index.refresh_snapshot()
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.store import output_styles

        # A plugin's style may have come or gone; the next request
        # reads the snapshot taken here, as it does the skills list's.
        output_styles.refresh(getattr(app, "settings", None))
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.store import agent_types
        from yvsai.tools import agent

        agent_types.reload()
        agent.retype()
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.ui import theme

        mine, _ = theme.load_user(paths.themes_dir())
        theme.set_user(mine)
    except Exception:  # noqa: BLE001
        pass
    failed, _ = restart_servers(app, on_start)
    try:
        from yvsai.core.lsp import servers as lsp

        # The language servers stop and start again at the next file of
        # their kind, from what the plugins declare now
        lsp.reset()
        lsp.sync_tool()

        from yvsai.core import monitors

        # A plugin turned off stops its monitors; one turned on starts
        # its.
        monitors.sync()
    except Exception:  # noqa: BLE001
        pass
    lines = []
    for kind in now:
        came = sorted(now[kind] - before.get(kind, set()))
        went = sorted(before.get(kind, set()) - now[kind])
        if came:
            lines.append(f"{kind} added: {', '.join(came)}")
        if went:
            lines.append(f"{kind} removed: {', '.join(went)}")
    try:
        from yvsai.core import livereload

        livereload.note()
    except Exception:  # noqa: BLE001
        pass
    return lines + failed + clashes(scope)
