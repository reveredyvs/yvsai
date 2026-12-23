"""Agent types: the standing instructions a subagent starts with."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from yvsai import paths

# A type's body rides in every brief of that type.
BODY_MAX = 12_000

_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")
# A plugin's type, `<plugin>:<agent>`
_PLUGIN_NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,63}:[A-Za-z0-9][\w.-]{0,63}")
_ACCESS = ("read", "write")


@dataclass(frozen=True)
class AgentType:
    name: str
    description: str
    access: str
    body: str
    model: str = ""
    effort: str = ""
    deny: tuple[str, ...] = ()
    # "built-in", the path of the user's file, or "plugin <id>".
    source: str = "built-in"
    # "project" for a file of this project's own folder, "everywhere" for
    # every other: the built-ins, the user's folder and a plugin's.
    scope: str = "everywhere"
    # A plugin agent's `tools`, as the tools here: every tool not in it is
    # withheld, at the registry (`registry.allowed`). None allows all.
    allow: tuple[str, ...] | None = None
    max_turns: int = 0
    # `skills`: loaded into the child ahead of its first request.
    skills: tuple[str, ...] = ()
    # `background`: the parent's `subagent_wait` does not hold for it.
    background: bool = False
    # `isolation: worktree`: the child works in a git worktree of its own.
    isolation: str = ""
    # `memory`: which store the child reads, `user`, `project` or `local`.
    memory: str = ""
    color: str = ""
    # `autoCompactWindow`: the token count the child compacts at.
    compact_window: int = 0


_cache: dict[tuple, tuple[dict[str, AgentType], list[str]]] = {}


def _efforts() -> tuple[str, ...]:
    from yvsai.core.params import ALL

    think = ALL.get("think")
    return tuple(think.choices or ()) if think else ()


def _access_of_tools(fm: dict) -> str:
    if "tools" not in fm:
        return "write"
    from yvsai.store.plugins.loaders import _WRITES
    from yvsai.store.plugins.runs import listed

    return "write" if _WRITES & set(listed(fm["tools"])) else "read"


def _parse(
    stem: str, text: str, source: str, scope: str = "everywhere"
) -> AgentType | str:
    """The type a file holds, or why it is not one."""
    from yvsai.store.skills import _split

    fm, body = _split(text)
    name = str(fm.get("name") or "").strip()
    if not _NAME.fullmatch(stem):
        return "its name must be lowercase letters, digits and dashes"
    if name != stem:
        return f"its name is {name!r}, and must be its file's, {stem!r}"
    description = " ".join(str(fm.get("description") or "").split())
    if not description:
        return "it has no description, which is what a spawn picks it by"
    access = str(fm.get("access") or "").strip().lower()
    if "access" not in fm or not access:
        access = _access_of_tools(fm)
    if access not in _ACCESS:
        return f"its access is {access!r}, and must be 'read' or 'write'"
    effort = str(fm.get("effort") or "").strip().lower()
    if effort and effort not in _efforts():
        return f"its effort {effort!r} is not one of {', '.join(_efforts())}"
    body = body.strip()
    if not body:
        return "it has no body, which is what the agent is told it is"
    if len(body) > BODY_MAX:
        return f"its body is {len(body):,} characters, over {BODY_MAX:,}"
    deny = fm.get("deny") or ()
    if isinstance(deny, str):
        deny = [d for d in re.split(r"[,\s]+", deny) if d]
    return AgentType(
        name=name,
        description=description,
        access=access,
        body=body,
        model=str(fm.get("model") or "").strip(),
        effort=effort,
        deny=tuple(str(d).strip() for d in deny if str(d).strip()),
        source=source,
        scope=scope,
    )


def _load() -> tuple[dict[str, AgentType], list[str]]:
    found: dict[str, AgentType] = {}
    problems: list[str] = []
    shipped = resources.files("yvsai") / "data" / "agents"
    for entry in sorted(shipped.iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".md"):
            continue
        got = _parse(entry.name[:-3], entry.read_text(), "built-in")
        if isinstance(got, AgentType):
            found[got.name] = got
    _read_folder(paths.agent_types_dir(), "everywhere", found, problems)
    ours = paths.project_agent_types_dir()
    if ours is not None:
        _read_folder(ours, "project", found, problems)
    try:
        from yvsai.store.plugins import loaders

        plugged = loaders.agent_files(paths.current_scope())
    except Exception:  # noqa: BLE001
        plugged = []
    for name, f, pid in plugged:
        got = loaders.agent_type(name, f, pid)
        if isinstance(got, str):
            problems.append(f"agent type {name} ({pid}): {got}; skipped")
            continue
        found.setdefault(got.name, got)
    return found, problems


def _read_folder(
    folder: Path, scope: str, found: dict, problems: list[str]
) -> None:
    """Every type file in `folder`, over a type of the same name already in
    `found`; one that is not a type is named in `problems` and leaves what was
    there."""
    try:
        files = sorted(folder.glob("*.md"))
    except OSError:
        files = []
    for f in files:
        shown = str(f).replace(str(Path.home()), "~")
        try:
            if not f.is_file():
                continue
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            problems.append(f"agent type {shown}: unreadable ({e}); skipped")
            continue
        got = _parse(f.stem, text, str(f), scope)
        if isinstance(got, str):
            problems.append(f"agent type {shown}: {got}; skipped")
            continue
        found[got.name] = got


def _loaded() -> tuple[dict[str, AgentType], list[str]]:
    # Keyed on the folder, so a test that moves the home is not handed the
    # last home's types, and on the project, whose plugins are its own.
    key = (str(paths.agent_types_dir()), paths.current_scope())
    if key not in _cache:
        _cache[key] = _load()
    return _cache[key]


def types() -> dict[str, AgentType]:
    """Every type by name: the built-ins, then the user's over them."""
    return dict(_loaded()[0])


def problems() -> list[str]:
    """One line for each file that is not a type, naming it."""
    return list(_loaded()[1])


def get(name: str) -> AgentType | None:
    """A type by its name, or None."""
    name = str(name or "").strip()
    if not (_NAME.fullmatch(name) or _PLUGIN_NAME.fullmatch(name)):
        return None
    return _loaded()[0].get(name)


def reload() -> None:
    """Read the folders again at the next ask."""
    _cache.clear()


def folder_for(scope: str = "everywhere") -> Path:
    """The folder a type made for `scope` is written to: the user's (`agents/`
    in the home), or this project's own."""
    if scope == "everywhere":
        return paths.agent_types_dir()
    if scope != "project":
        raise ValueError(f"{scope!r} is not a scope — everywhere or project")
    got = paths.project_agent_types_dir()
    if got is None:
        raise ValueError(
            "there is no project here to make it for — this folder has no "
            "project of its own, so make it everywhere"
        )
    return got


def create(
    name: str,
    description: str,
    access: str,
    body: str,
    *,
    model: str = "",
    effort: str = "",
    scope: str = "everywhere",
) -> Path:
    """Write a new type into `scope`'s folder and read it back: the function a
    user's door for a new agent type calls, the scope step in front of it."""
    import os

    folder = folder_for(scope)
    name = str(name or "").strip()
    if not _NAME.fullmatch(name):
        raise ValueError(
            f"{name!r} is not a type name — lowercase letters, digits and "
            f"dashes, starting with a letter"
        )
    lines = [
        "---",
        f"name: {name}",
        f"description: {' '.join(str(description or '').split())}",
        f"access: {' '.join(str(access or '').split())}",
    ]
    if model := " ".join(str(model or "").split()):
        lines.append(f"model: {model}")
    if effort := " ".join(str(effort or "").split()):
        lines.append(f"effort: {effort}")
    text = "\n".join(lines) + "\n---\n\n" + str(body or "").strip() + "\n"
    target = folder / f"{name}.md"
    got = _parse(name, text, str(target), scope)
    if isinstance(got, str):
        raise ValueError(got)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise FileExistsError(
            f"an agent type named {name} is already at {target}"
        ) from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    reload()
    return target


# -- drafts -----------------------------------------------------------------


def drafts_dir() -> Path:
    return paths.agent_types_dir() / ".drafts"


def drafts() -> list[str]:
    """The names drafted and not yet accepted."""
    try:
        return sorted(f.stem for f in drafts_dir().glob("*.md"))
    except OSError:
        return []


def draft(
    name: str,
    description: str,
    access: str,
    body: str,
    *,
    model: str = "",
    effort: str = "",
) -> Path:
    """Write a draft, read as a type first so a bad one is refused with its
    reason."""
    import os

    name = str(name or "").strip()
    if not _NAME.fullmatch(name):
        raise ValueError(
            f"{name!r} is not a type name — lowercase letters, digits and "
            f"dashes, starting with a letter"
        )
    lines = [
        "---",
        f"name: {name}",
        f"description: {' '.join(str(description or '').split())}",
        f"access: {' '.join(str(access or '').split())}",
    ]
    if model := " ".join(str(model or "").split()):
        lines.append(f"model: {model}")
    if effort := " ".join(str(effort or "").split()):
        lines.append(f"effort: {effort}")
    text = "\n".join(lines) + "\n---\n\n" + str(body or "").strip() + "\n"
    target = drafts_dir() / f"{name}.md"
    got = _parse(name, text, str(target))
    if isinstance(got, str):
        raise ValueError(got)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{name}.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)
    return target


def accept_draft(name: str, scope: str = "everywhere") -> Path:
    """Make a draft a type in `scope`'s folder (through `create`, which never
    writes over a type) and drop the draft."""
    name = str(name or "").strip()
    f = drafts_dir() / f"{name}.md"
    if not _NAME.fullmatch(name) or not f.is_file():
        have = ", ".join(drafts()) or "none"
        raise ValueError(f"no draft named {name!r} — drafts: {have}")
    got = _parse(name, f.read_text(encoding="utf-8"), str(f))
    if isinstance(got, str):
        raise ValueError(got)
    path = create(
        got.name,
        got.description,
        got.access,
        got.body,
        model=got.model,
        effort=got.effort,
        scope=scope,
    )
    f.unlink(missing_ok=True)
    return path
