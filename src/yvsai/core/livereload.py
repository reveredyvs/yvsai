"""No watcher and no timer: an idle terminal runs nothing, and the model sees
nothing of a change before the next message anyway. Nothing moved is nothing
reloaded, so the prefix moves only where something really changed, at the one
cold point a typed turn already is.
"""

from __future__ import annotations

import re
import threading

from yvsai import paths
from yvsai.core import trace

_lock = threading.RLock()
_state: dict = {}

# What the row names, in its order.
KINDS = ("plugin", "server", "skill", "agent type", "workflow", "provider")

_CAME_WENT = re.compile(
    r"^(skills|commands|agent types|themes|servers) (added|removed): "
)


def reset() -> None:
    with _lock:
        _state.clear()


def _stat(p) -> tuple:
    try:
        st = p.stat()
        return (p.name, st.st_mtime_ns, st.st_size)
    except OSError:
        return (p.name, None)


def fingerprint() -> dict:
    """Each part's stat-level fingerprint."""
    out: dict = {}
    try:
        out["mcp"] = (_stat(paths.mcp_file()), _stat(paths.mcp_env_file()))
        if (here := paths.project_mcp_file()) is not None:
            out["mcp"] += (_stat(here),)
    except Exception:  # noqa: BLE001
        out["mcp"] = None
    try:
        from yvsai.store.plugins import store

        out["plugins"] = (_stat(store._file()),)
    except Exception:  # noqa: BLE001
        out["plugins"] = None
    try:
        from yvsai.store import skills

        ix = skills.index
        out["skills"] = ix._fingerprint(ix._extras())
    except Exception:  # noqa: BLE001
        out["skills"] = None
    try:
        d = paths.agent_types_dir()
        files = sorted(d.glob("*.md")) if d.is_dir() else []
        out["agent types"] = tuple(_stat(f) for f in files)
        ours = paths.project_agent_types_dir()
        if ours is not None and ours.is_dir():
            got = tuple(_stat(f) for f in sorted(ours.glob("*.md")))
            out["agent types"] += (("project", got),)
    except Exception:  # noqa: BLE001
        out["agent types"] = None
    try:
        from yvsai.core import workflow_sources as ws

        got = []
        for d in (paths.user_workflows_dir(), ws.repo_dir()):
            files = sorted(d.glob("*.js")) if d.is_dir() else []
            got.append((str(d), tuple(_stat(f) for f in files)))
        out["workflows"] = tuple(got)
    except Exception:  # noqa: BLE001
        out["workflows"] = None
    try:
        out["providers"] = (_stat(paths.providers_file()),)
    except Exception:  # noqa: BLE001
        out["providers"] = None
    return out


def names() -> dict[str, set[str]]:
    """What the row names, as this process holds it now."""
    out: dict[str, set[str]] = {k: set() for k in KINDS}
    try:
        from yvsai.store.plugins import store

        out["plugin"] = {
            inst.name for inst, _ in store.active(paths.current_scope())
        }
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.mcp.manager import manager

        out["server"] = set(manager.servers)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.store import skills

        ix = skills.index
        # The user's own, the home's and this project's; a plugin's are
        # its plugin's.
        roots = {ix.root.resolve()}
        if (ours := ix.project_root()) is not None:
            roots.add(ours.resolve())
        out["skill"] = {
            n
            for n, s in ix.skills.items()
            if roots & set(s.path.resolve().parents)
        }
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.store import agent_types

        mine: set[str] = set()
        for d in (paths.agent_types_dir(), paths.project_agent_types_dir()):
            if d is not None and d.is_dir():
                mine |= {f.stem for f in d.glob("*.md")}
        out["agent type"] = {n for n in agent_types.types() if n in mine}
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import workflow_sources as ws

        out["workflow"] = {
            e.name for e in ws.index.entries if e.kind in ("person", "repo")
        }
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.backend import providers as prov

        out["provider"] = set(prov.providers.items)
    except Exception:  # noqa: BLE001
        pass
    return out


def prime(app=None) -> None:  # noqa: ARG001
    """The baseline, taken once a terminal has booted."""
    try:
        from yvsai.store.plugins import loaders

        loaders.seed(paths.current_scope())
    except Exception:  # noqa: BLE001
        pass
    try:
        # The `/` list's workflow names, taken where boot takes the
        # rest and never on a keystroke (`workflow_sources.index`).
        from yvsai.core import workflow_sources as ws

        ws.index.refresh()
    except Exception:  # noqa: BLE001
        pass
    with _lock:
        _state["fp"] = fingerprint()
        _state["names"] = names()


def note(parts=None) -> None:
    """Nothing where nothing was primed."""
    with _lock:
        if not _state:
            return
        fp = fingerprint()
        held = _state.setdefault("fp", {})
        for k in fp if parts is None else parts:
            held[k] = fp.get(k)
        _state["names"] = names()


def note_names() -> None:
    """A door changed what is loaded without re-reading any file."""
    note(parts=())


def _list(items: list[str]) -> str:
    shown = ", ".join(items[:3])
    return shown + (f" +{len(items) - 3}" if len(items) > 3 else "")


def row_text(before: dict, after: dict, restarted=()) -> str:
    """`+1 server notes · −1 plugin caveman · restarted docs`, or empty when
    nothing came, went or started again."""
    parts = []
    for kind in KINDS:
        for sign, got in (
            ("+", sorted(after.get(kind, set()) - before.get(kind, set()))),
            ("−", sorted(before.get(kind, set()) - after.get(kind, set()))),
        ):
            if got:
                noun = kind if len(got) == 1 else kind + "s"
                parts.append(f"{sign}{len(got)} {noun} {_list(got)}")
    if restarted:
        parts.append(f"restarted {_list(sorted(restarted))}")
    return " · ".join(parts)


class Tally:
    __slots__ = ("counts", "detail", "rest")

    def __init__(self, counts: str, detail: list[str], rest: list[str]):
        self.counts, self.detail, self.rest = counts, detail, rest


def _noun(kind: str, n: int) -> str:
    # The loaders' kinds are plurals: "agent types", "skills".
    return kind if n != 1 else kind[:-1]


def tally(lines) -> Tally:
    """`reload_all`'s lines read back into one row's words."""
    moved: list[tuple[str, str, list[str]]] = []
    rest: list[str] = []
    for line in lines or ():
        m = _CAME_WENT.match(line)
        if not m:
            rest.append(line)
            continue
        names = [n.strip() for n in line[m.end() :].split(",") if n.strip()]
        moved.append((m.group(1), m.group(2), names))
    both = len({way for _, way, _ in moved}) > 1
    counts, detail = [], []
    for kind, way, got in moved:
        sign = ("+" if way == "added" else "−") if both else ""
        counts.append(f"{sign}{len(got)} {_noun(kind, len(got))}")
        detail.append(f"{kind} {way} ({len(got)})")
        detail.extend(f"  {n}" for n in got)
    return Tally(", ".join(counts), detail, rest)


_EXIT = re.compile(r"\bexit(?: code| status)? (-?\d+)\b")


def server_failed(t, name: str, err: str) -> None:
    """The exit status, where the error names one, is the result column."""
    from yvsai.ui import render

    err = str(err or "")
    hit = _EXIT.search(err)
    render.result_row(
        "Server",
        f"{name} did not start",
        t,
        mark="✗",
        tail=f"exit {hit.group(1)}" if hit else "",
        lines=err.splitlines() or ["(no error text)"],
    )


_DID_NOT_START = re.compile(r"^(?P<name>\S+?):? did not start: ")


def warning_row(t, line: str) -> None:
    from yvsai.ui import render

    line = str(line or "")
    if m := _DID_NOT_START.match(line):
        server_failed(t, m.group("name"), line[m.end() :])
        return
    if m := re.match(r"^(\S+): (.+)", line, re.S):
        # `manager.start_all`'s shape, `name: error`.
        if " " not in m.group(1) and "\n" not in m.group(1):
            server_failed(t, m.group(1), m.group(2))
            return
    head = line.split(": ", 1)[0].split("\n", 1)[0]
    if head.startswith("plugin "):
        head = head[len("plugin ") :]
    render.result_row(
        "Plugin", head, t, mark="⚠", lines=line.splitlines() or [line]
    )


def _reload(app, moved: set) -> tuple[list[str], list[str]]:
    """Reload what the moved parts feed: (warnings, servers restarted)."""
    from yvsai.store.plugins import loaders
    from yvsai.ui import render

    def starting(name: str) -> None:
        render.result_row("Server", f"starting {name}…", app.t, mark="◍")

    warnings: list[str] = []
    restarted: list[str] = []
    if "plugins" in moved:
        # Everything: the plugins' skills, agent types, themes and
        # servers, mcp.json's with them, and the skills list taken
        # again.
        for line in loaders.reload_all(app, starting):
            if not _CAME_WENT.match(line):
                warnings.append(line)
    else:
        if "mcp" in moved:
            failed, restarted = loaders.restart_servers(app, starting)
            warnings += failed
        if "skills" in moved:
            from yvsai.store import skills

            skills.index.refresh(force=True)
            skills.index.refresh_snapshot()
        if "agent types" in moved:
            from yvsai.store import agent_types
            from yvsai.tools import agent

            agent_types.reload()
            agent.retype()
    if "providers" in moved:
        # Added, never moved: the active name, the provider in use and
        # one this terminal removed stay as they are
        # (`Providers.refresh`).
        from yvsai.backend import providers as prov

        prov.providers.refresh()
    if moved & {"plugins", "workflows"}:
        # The `/` list's names: a plugin's workflows come and go with
        # it.
        from yvsai.core import workflow_sources as ws

        ws.index.refresh()
    if moved & {"plugins", "skills"}:
        # The skill nudge's corpus and anything else that holds the
        # list.
        hook = getattr(app, "_skills_installed", None)
        if callable(hook):
            try:
                hook(None)
            except Exception:  # noqa: BLE001
                pass
    return warnings, restarted


@trace.timed("live reload")
def check(app, force: bool = False) -> bool:
    """At a typed message, before its request: whatever moved since the last
    look is reloaded and said in one row."""
    try:
        with _lock:
            if not _state:
                if not force:
                    return False
                prime(app)
            fp = fingerprint()
            held = _state.get("fp", {})
            moved = (
                set(fp) if force else {k for k in fp if fp[k] != held.get(k)}
            )
            if not moved:
                return False
            before = {k: set(v) for k, v in _state.get("names", {}).items()}
        warnings, restarted = _reload(app, moved)
        after = names()
        with _lock:
            _state["fp"] = fingerprint()
            _state["names"] = after
        from yvsai.ui import render

        t = app.t
        text = row_text(before, after, restarted)
        if text or force:
            render.notice_row("Reload", text or "nothing new", t, mark="↻")
        for line in warnings:
            warning_row(t, line)
        return True
    except Exception:  # noqa: BLE001
        return False
