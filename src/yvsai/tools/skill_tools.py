"""Skill discovery, loading and installing, exposed to the model."""

from __future__ import annotations

import re

import time
from dataclasses import dataclass, field
from pathlib import Path

from yvsai.store.skills import index
from yvsai.tools.registry import Tool


class SkillList(Tool):
    display = "Skills"
    name = "skill_list"
    read_only = True
    description = (
        "List available skills with their descriptions. The system "
        "prompt already carries this list; call it only if you need "
        "it again."
    )
    parameters = {"type": "object", "properties": {}}
    dangerous = False

    def header(self, args: dict) -> str:
        return ""

    def row(self, args: dict) -> str | None:
        # Never empty: an empty row falls through to `_short_args`.
        return "every skill"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result).strip()
        if text.startswith("No skills"):
            return {
                "kind": "text",
                "summary": "no skills",
                "short": "no skills",
                "items": [],
            }
        rows = [ln for ln in text.splitlines() if ln.startswith("- ")]
        names = [ln[2:].split(":", 1)[0].strip() for ln in rows]
        return {
            "kind": "text",
            "summary": f"{len(names)} skill{'' if len(names) == 1 else 's'}",
            "short": f"{len(names)} skills",
            "items": names,
        }

    def run(self, **kw) -> str:
        index.refresh()
        if not index.skills:
            return (
                "No skills defined. The user can create one with "
                "/skills new <name>."
            )
        return "\n".join(
            f"- {s.name}: {s.description}"
            for s in sorted(index.skills.values(), key=lambda x: x.name)
        )


class SkillLoad(Tool):
    display = "Skill"
    name = "skill_load"
    read_only = True
    description = (
        "Load a skill's full instructions. Call this BEFORE starting "
        "a task the skill covers, then follow what it says."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "the skill's name"},
        },
        "required": ["name"],
    }
    dangerous = False

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))

    def view(self, args: dict, result: str) -> dict | None:
        """In effect, in the repo's own words."""
        text = str(result)
        if text.startswith("error"):
            return None
        size = len(text)
        kb = f"{size / 1024:.1f} kB" if size >= 1024 else f"{size} B"
        first = next(
            (
                ln.strip()
                for ln in text.splitlines()
                if ln.strip() and not ln.startswith("#")
            ),
            "",
        )
        lead = [
            ln.strip()
            for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith(("#", "<", "---"))
        ]
        return {
            "kind": "text",
            "summary": f"in effect · {kb}",
            "short": "in effect",
            "items": [ln[:200] for ln in lead[:6]] if first else [],
        }

    def run(self, name: str = "", **kw) -> str:
        if not name:
            return "error: name is required"
        out = index.view(name)
        if out.startswith("error") and (said := _a_tool(name)):
            return said
        if not out.startswith("error"):
            # A plugin's monitor that waits on this skill starts
            # now (`core/monitors.py`), by the name the index found
            # it under.
            from yvsai.core import monitors

            found = index.find(name)
            monitors.skill_loaded(found.name if found else name)
            from yvsai.core import side_facts

            side_facts.skill(found.name if found else name)
        return out

    def summarize(self, result: str) -> str:
        """What the transcript shows."""
        if result.lstrip().lower().startswith("error"):
            return result  # short, and the one thing worth reading
        lines = result.strip().splitlines()
        return f"loaded · {len(lines)} lines · in effect"


class SkillDraft(Tool):
    """Propose a skill."""

    display = "Draft"
    name = "skill_draft"
    dangerous = False  # it cannot take effect, so there is nothing to gate
    description = (
        "Propose a reusable procedure as a skill, for the user to review. Use "
        "it when you have worked out how to do something here that will come "
        "up again — the steps, the paths, the flags that mattered.\n"
        "It is NOT active afterwards: the user has to accept it. Say you "
        "drafted it and carry on; do not draft the same thing twice."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "short slug, lowercase and hyphens",
            },
            "description": {
                "type": "string",
                "description": "when to use it, in one line — this "
                "is what you will see in future "
                "sessions",
            },
            "body": {
                "type": "string",
                "description": "the procedure itself, numbered steps",
            },
            "files": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "other files of the skill, path → text, "
                "beside SKILL.md: a helper script the steps run, a "
                "reference they read. The user sees each before accepting",
            },
            "scope": {
                "type": "string",
                "enum": ["everywhere", "project"],
                "description": "where you propose it go: everywhere (the "
                "default), every project; project, only the project you "
                "are working in. The user decides when accepting",
            },
        },
        "required": ["name", "description", "body"],
    }

    # Set by the REPL so a draft is visible, like a memory write.
    on_draft = None

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))

    def row(self, args: dict) -> str | None:
        from yvsai.ui import fog

        name = " ".join(str(args.get("name") or "").split())
        about = " ".join(str(args.get("description") or "").split())
        return fog.Prose(
            " · ".join(x for x in (name, about) if x) or "a skill"
        )

    def view(self, args: dict, result: str) -> dict | None:
        """Drafted, and not live."""
        text = str(result)
        if text.startswith("error"):
            return None
        name = " ".join(str(args.get("name") or "").split())
        return {
            "kind": "text",
            "summary": "drafted, not live",
            "short": "not live",
            "items": [f"/skills accept {name} makes it live"]
            if name
            else ["/skills accept makes it live"],
        }

    def run(
        self,
        name: str = "",
        description: str = "",
        body: str = "",
        files: dict | None = None,
        scope: str = "",
        **kw,
    ) -> str:
        if not (name and description and body):
            return "error: name, description and body are all required"
        from yvsai.core import trace

        scope = str(scope or "everywhere").strip()
        try:
            path = index.draft(
                name, description, body, files=files, scope=scope
            )
        except (ValueError, FileExistsError, OSError) as e:
            return f"error: {e}"
        trace.event(
            "skill_draft",
            name=name,
            description=description,
            files=sorted(files or {}),
            scope=scope,
        )
        if SkillDraft.on_draft:
            try:
                SkillDraft.on_draft(name, description, path)
            except Exception:  # noqa: BLE001
                pass
        beside = f" with {', '.join(sorted(files))}" if files else ""
        only = (
            " Proposed for this project only; the user decides where it "
            "goes when accepting."
            if scope == "project"
            else ""
        )
        return (
            f"[Drafted {name!r} at {path}{beside}. Not active until the user "
            f"runs /skills accept {name}.{only}]"
        )


def _a_tool(name: str) -> str:
    """The answer for a skill_load of a TOOL's name."""
    from yvsai.tools.registry import registry

    if name in registry.tools:
        return f"error: {name} is a tool, not a skill — call it directly."
    if name in registry.parked:
        return (
            f"error: {name} is a tool, not a skill — tool_search loads it, "
            f"then call it directly."
        )
    return ""


_PREPARED: dict[tuple, tuple[float, _Plan]] = {}
_PREP_TTL = 600.0
_PREP_KEEP = 8


@dataclass
class _Plan:
    label: str = ""
    candidates: list = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    error: str = ""
    # Where it goes: "everywhere" or "project", and that scope's folder.
    scope: str = "everywhere"
    root: Path | None = None
    # A home skill a project's copy will be used in front of, by name.
    over: dict = field(default_factory=dict)


def forget_prepared() -> None:
    _PREPARED.clear()


def _key(args: dict) -> tuple:
    """The call a plan was made for."""
    return (
        str(args.get("source") or "").strip(),
        str(args.get("skill") or "").strip(),
        bool(args.get("replace")),
        str(args.get("scope") or "everywhere").strip(),
    )


def _prepared(args: dict) -> _Plan:
    """The plan for this call, read once and kept for the card's life."""
    key = _key(args)
    now = time.monotonic()
    hit = _PREPARED.get(key)
    if hit is not None and now - hit[0] < _PREP_TTL:
        return hit[1]
    plan = _plan(*key)
    _PREPARED[key] = (now, plan)
    while len(_PREPARED) > _PREP_KEEP:
        _PREPARED.pop(min(_PREPARED, key=lambda k: _PREPARED[k][0]))
    return plan


def _plan(
    source: str, skill: str, replace: bool, scope: str = "everywhere"
) -> _Plan:
    from yvsai.store import skill_install as si

    if not source:
        return _Plan(error="error: source is required — " + si._USAGE)
    try:
        # Before anything is read: a scope that is not one, or a
        # project install where there is no project, refuses with no
        # download.
        root = index.root_for(scope)
    except ValueError as e:
        return _Plan(error=f"error: {e}.")
    try:
        src = si.resolve(source)
    except ValueError as e:
        return _Plan(error=f"error: {e}")
    if src.kind == "url":
        # Read before the card is answered, because the card is the
        # file list. GitHub only; an archive elsewhere is the user's.
        return _Plan(
            error=f"error: {src.label} is not on GitHub, and this tool "
            f"fetches from GitHub only — the user can install it with "
            f"/skills install {src.label}."
        )
    if src.kind in ("folder", "archive"):
        # Read in-process here, ahead of the dispatch door that asks
        # the fence about the argument
        from yvsai.tools import permissions as _perm

        args = {"source": src.path}
        if hit := _perm.tool_hardline("skill_install", args):
            return _Plan(error=_perm.hardline_message(hit))
        if refusal := _perm.sandbox_refusal("skill_install", args):
            return _Plan(error=refusal)
    try:
        entries = si.read(src, on_hop=si.public_hop)
    except PermissionError as e:
        return _Plan(
            error=f"error: {e} is not a public address, and this tool "
            f"fetches from a public host only."
        )
    except Exception as e:  # noqa: BLE001
        return _Plan(error=f"error: could not read {src.label}: {e}")
    found = si.find_skills(entries, src.want)
    if not found:
        where = f" under {src.want}" if src.want else ""
        return _Plan(error=f"error: no SKILL.md in {src.label}{where}.")
    names = ", ".join(c.name for c in found)
    if skill and skill != "all":
        chosen = [c for c in found if skill in (c.name, c.slug)]
        if not chosen:
            return _Plan(
                error=f"error: {src.label} holds no skill named {skill!r} "
                f"— it holds: {names}."
            )
    elif skill == "all" or len(found) == 1:
        chosen = found
    else:
        return _Plan(
            error=f"error: {src.label} holds {len(found)} skills: {names}. "
            f'Call again with skill=<name> for one, or skill="all".'
        )
    plan = _Plan(label=src.label, scope=scope, root=root)
    for c in chosen:
        dest = root / c.slug
        held = index.find(c.name)
        if why := si.refusal(c, root, held, scope=scope):
            return _Plan(error=f"error: {why}.")
        if (
            held is not None
            and scope == "project"
            and getattr(held, "scope", "everywhere") != "project"
            and not held.plugin
        ):
            plan.over[c.name] = held.path.parent
        if dest.exists():
            if not replace:
                if skill == "all":
                    plan.skipped.append(c.name)
                    continue
                return _Plan(
                    error=f"error: {c.slug} is already installed at {dest}. "
                    f"Call again with replace=true to replace it — the "
                    f"installed copy is kept under "
                    f"{root / si.ARCHIVE_DIR}/."
                )
            plan.replaced.append(c.name)
        plan.candidates.append(c)
    if not plan.candidates:
        return _Plan(error=f"error: every skill in {src.label} is installed.")
    return plan


class SkillInstall(Tool):
    """The model's install, and the second member of the attested tier."""

    display = "Install skill"
    name = "skill_install"
    dangerous = True
    description = (
        "Install a skill from a GitHub repository, a folder on this machine "
        "or a .skill/.zip file, so skill_load can load it — when the user "
        "points you at one, or a page you fetched is one. The whole folder "
        "comes, scripts and the skills inside a bundle included. It ALWAYS "
        "asks the user, under /yolo too: the card names every file, the "
        "scripts and any tools it asks for, which are never granted. Never "
        "copy a skill into the skills folder by hand; that is refused."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "owner/repo, owner/repo/path/to/skill, "
                "owner/repo@ref, a github.com URL (tree/ and blob/ links "
                "work), a folder path, or a .skill/.zip/.tar.gz file",
            },
            "skill": {
                "type": "string",
                "description": "which skill, when the source holds several; "
                '"all" for every one',
            },
            "replace": {
                "type": "boolean",
                "description": "replace an installed skill of the same "
                "name; its copy is kept under .archive/",
            },
            "scope": {
                "type": "string",
                "enum": ["everywhere", "project"],
                "description": "who can load it: everywhere (the default), "
                "every project; project, only the project you are working "
                "in, where it is used over one of the same name installed "
                "everywhere",
            },
        },
        "required": ["source"],
    }

    # Set by the session, so a new skill reaches what it holds of the list.
    on_install = None

    def header(self, args: dict) -> str:
        """The band row's line, and the /resume replay's: read off a plan a
        card already made, never one made here."""
        source = str(args.get("source") or "")
        hit = _PREPARED.get(_key(args))
        plan = hit[1] if hit is not None else None
        if plan is None or plan.error or not plan.candidates:
            return source
        files = sum(len(c.payload) for c in plan.candidates)
        names = ", ".join(c.name for c in plan.candidates)
        return f"{names} · {files} file{'' if files == 1 else 's'}"

    def card(self, args: dict) -> str:
        """Asked by the gate alone (`Session._gate_call`), after `unready`."""
        plan = _prepared(args)
        if plan.error or not plan.candidates:
            return str(args.get("source") or "")
        root = plan.root or index.root
        from yvsai.store import skill_install as si

        parts = [
            si.card_line(
                c,
                root / c.slug,
                c.name in plan.replaced,
                over=plan.over.get(c.name),
            )
            for c in plan.candidates
        ]
        if plan.skipped:
            parts.append("already installed, left: " + ", ".join(plan.skipped))
        return (
            f"from {plan.label}\n{si.scope_line(plan.scope)}\n"
            + "\n\n".join(parts)
        )

    def unready(self, args: dict) -> str:
        return _prepared(args).error

    def state_of(self, args: dict) -> str:
        """What a failed call depends on beyond its arguments: what is
        installed."""
        index.refresh()
        return ",".join(index.names())

    def view(self, args: dict, result: str) -> dict | None:
        """`installed docx`, and what went where behind the fold."""
        text = str(result or "")
        if text.startswith("error"):
            return None
        lines = text.splitlines()
        done = [m.group(1) for ln in lines if (m := _INSTALLED.match(ln))]
        failed = any(ln.startswith("not installed:") for ln in lines)
        if not done:
            return None
        if len(done) == 1 and len(done[0]) <= 14:
            what = f"installed {done[0]}"
        else:
            what = (
                f"installed {len(done)} skill{'' if len(done) == 1 else 's'}"
            )
        if failed:
            what = f"{len(done)} installed, some not"
        items = [
            ln
            for ln in lines
            if _INSTALLED.match(ln) or ln.startswith("not installed:")
        ]
        return {
            "kind": "text",
            "summary": what,
            "short": "installed",
            "items": items,
        }

    def run(
        self,
        source: str = "",
        skill: str = "",
        replace: bool = False,
        scope: str = "",
        **kw,
    ) -> str:
        from yvsai.core import trace
        from yvsai.store import skill_install as si

        key = _key(
            {
                "source": source,
                "skill": skill,
                "replace": replace,
                "scope": scope,
            }
        )
        hit = _PREPARED.pop(key, None)
        if hit is None or time.monotonic() - hit[0] >= _PREP_TTL:
            return (
                "error: nothing was shown for this install — call "
                "skill_install again, so the card shows what it installs."
            )
        plan = hit[1]
        if plan.error:
            return plan.error
        root = plan.root or index.root
        done, failed = [], []
        for c in plan.candidates:
            try:
                si.install(c, root, replace=bool(replace))
                done.append(c)
            except (FileExistsError, ValueError, OSError) as e:
                failed.append(f"{c.name}: {e}")
        index.refresh(force=True)
        # An install somebody approved is an explicit edit, a point the
        # prefix may move at; the next turn carries it.
        index.refresh_snapshot()
        trace.event(
            "skill_install",
            source=plan.label,
            installed=[c.name for c in done],
            failed=failed,
            scope=plan.scope,
        )
        if done and SkillInstall.on_install:
            try:
                SkillInstall.on_install(done)
            except Exception:  # noqa: BLE001
                pass
        lines = []
        for c in done:
            sc = f"; scripts: {', '.join(c.scripts)}" if c.scripts else ""
            only = ", for this project only" if plan.scope == "project" else ""
            lines.append(
                f"installed {c.name} at {root / c.slug} "
                f"({len(c.payload)} files{sc}{only})."
            )
        if done:
            first = done[0].name
            lines.append(
                f'skill_load("{first}") loads it now; the Skills list in '
                f"your prompt shows it from the next turn."
            )
            if any(c.requested_tools for c in done):
                lines.append(
                    "The tools its allowed-tools lists run without a card "
                    "in a turn it is loaded in, under the limits yolo has; "
                    "anything else it runs goes through the gate as any "
                    "command does."
                )
        if failed:
            lines.append("not installed: " + "; ".join(failed))
            if not done:
                lines[-1] = "error: " + lines[-1]
        return "\n".join(lines)


# skill_install's receipt, one line per skill: `installed <name> at …`.
_INSTALLED = re.compile(r"^installed (\S+) at ")


SKILL_TOOLS = [SkillList(), SkillLoad(), SkillDraft(), SkillInstall()]
