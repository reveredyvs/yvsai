"""`plugin_install`: the model's way to install a plugin, and it always asks."""

from __future__ import annotations

import time

from yvsai.tools.mcp_tools import SCOPES, scope_of
from yvsai.tools.registry import Tool

_PREPARED: dict[str, tuple[float, object]] = {}
_PREP_TTL = 600.0
_PREP_KEEP = 8


def _drop(entry) -> None:
    from yvsai.store.plugins import install

    got = entry[1] if entry else None
    if isinstance(got, install.Prepared):
        install.discard(got)


def forget_prepared() -> None:
    while _PREPARED:
        _drop(_PREPARED.pop(next(iter(_PREPARED))))


def _key(args: dict) -> str:
    return str((args or {}).get("source") or "").strip()


class PluginInstall(Tool):
    """`dangerous = True` and no `approval_hook`, which routes it to the turn
    loop's gate, and `permissions.attested()` makes that gate ask every time.
    """

    display = "Install plugin"
    name = "plugin_install"
    dangerous = True
    description = (
        "Install a plugin — skills, agent types, hooks and MCP servers that "
        "come as one — when the user asks for one or a page you fetched is "
        "one. source is a GitHub owner/repo, owner/repo@ref or "
        "owner/repo/path, or name@marketplace for a marketplace the user "
        "has. It ALWAYS asks the user, under /yolo too: the card names "
        "every command it runs. Its programs run fenced. Never copy a "
        "plugin into place by hand; that is refused."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "owner/repo, owner/repo@v1.2.0, "
                "owner/repo/plugins/name, a github.com link, or "
                "name@marketplace",
            },
            "scope": {
                "type": "string",
                "enum": list(SCOPES),
                "description": "everywhere (the default), or project: on "
                "in this project alone — when the user asks for it here "
                "alone",
            },
        },
        "required": ["source"],
    }

    # The session, set at its start, so an install reaches the loaders
    # (`install.reload`). None in a process that set none.
    app = None

    def _prepared(self, args: dict):
        """The Prepared for this source, or the refusal's sentence; read once
        and kept for the card's life."""
        from yvsai.store.plugins import install

        key = _key(args)
        now = time.monotonic()
        hit = _PREPARED.get(key)
        if hit is not None and now - hit[0] < _PREP_TTL:
            return hit[1]
        if hit is not None:
            _drop(_PREPARED.pop(key))
        if not key:
            got: object = (
                "error: source is required — owner/repo, owner/repo@ref, "
                "owner/repo/path or name@marketplace."
            )
        else:
            try:
                got = install.prepare(key, who="model")
            except ValueError as e:
                # This program's answer: the refusal by kind
                # and count, never the plugin's own words
                # (`install.Refused`).
                got = f"error: {install.told(e, key)}"
                from yvsai.core.doctor import extensions

                extensions.record_install(key, e)
        _PREPARED[key] = (now, got)
        while len(_PREPARED) > _PREP_KEEP:
            oldest = min(_PREPARED, key=lambda k: _PREPARED[k][0])
            _drop(_PREPARED.pop(oldest))
        return got

    def header(self, args: dict) -> str:
        """The band row and the /resume replay's line: read off a plan a card
        already made, never one made here, since this is asked of every stored
        call and preparing downloads the plugin."""
        hit = _PREPARED.get(_key(args))
        got = hit[1] if hit is not None else None
        if got is None or isinstance(got, str):
            return _key(args)
        plan = got.plan
        return f"{plan.name} {plan.version}".strip()

    def card(self, args: dict) -> str:
        from yvsai.store.plugins import card

        got = self._prepared(args)
        if isinstance(got, str):
            return _key(args)
        text = card.card(got, True, card.cost(got.plan))
        if scope_of(args) == "project":
            from yvsai import paths

            here = paths.scope_label() or "this one"
            text += (
                f"\nonly in this project, {here}: no other project loads it, "
                f"nor what it brings"
            )
        return text

    def unready(self, args: dict) -> str:
        from yvsai.core import agents

        if agents.is_child():
            return (
                "error: a subagent has nobody there to ask, and installing "
                "a plugin always asks — report it, so the user can type "
                f"/plugin install {_key(args) or '<source>'}."
            )
        # Ahead of the download, which a refusal here would waste.
        from yvsai import paths

        scope = scope_of(args)
        if scope is None:
            return "error: scope is everywhere or project; nothing was asked."
        if scope == "project" and paths.current_scope() == "global":
            return (
                "error: no project is open here to install it for; install "
                "it everywhere, or tell the user. Nothing was asked."
            )
        got = self._prepared(args)
        return got if isinstance(got, str) else ""

    def state_of(self, args: dict) -> str:
        """What a refusal depends on beyond its arguments: what is installed,
        and whether a fence can be built."""
        from yvsai.store.plugins import install, store

        return (
            ",".join(sorted(store.load()))
            + f"|fence={'yes' if install._can_fence() else 'no'}"
        )

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        return {
            "kind": "text",
            "summary": text.splitlines()[0][:200] if text else "",
        }

    def run(self, source: str = "", scope: str = "", **kw) -> str:
        from yvsai.core import trace
        from yvsai.store.plugins import install

        key = _key({"source": source})
        hit = _PREPARED.pop(key, None)
        if hit is None or time.monotonic() - hit[0] >= _PREP_TTL:
            _drop(hit)
            return (
                "error: nothing was shown for this install — call "
                "plugin_install again, so the card shows what it runs."
            )
        where = scope_of({"scope": scope})
        if where is None:
            _drop(hit)
            return "error: scope is everywhere or project."
        got = hit[1]
        if isinstance(got, str):
            return got
        plan = got.plan
        try:
            inst = install.commit(got, fenced=True, config={}, scope=where)
        except (ValueError, OSError) as e:
            trace.event("plugin_install", source=key, ok=False)
            return f"error: {plan.name} was not installed: {e}"
        # The card named what it brings and that npm runs; this is that
        # yes.
        brought = [f"{d.market}/{d.plan.name}" for d in install.flat_deps(got)]
        node_said = install.after_commit(got, inst)
        changed = install.reload(PluginInstall.app)
        from yvsai.core.doctor import extensions

        extensions.record_install(key, None)
        trace.event(
            "plugin_install",
            source=key,
            ok=True,
            id=inst.id,
            version=inst.version,
            runs=inst.runs,
            **({"scope": where} if where == "project" else {}),
        )
        lines = [
            f"installed {inst.id} {inst.version}".rstrip()
            + f" from {got.pinned.label}, fenced."
        ]
        if where == "project":
            lines.append(
                "It is installed only in this project: no other project "
                "loads it, nor what it brings."
            )
        if brought:
            lines.append("Installed with it: " + ", ".join(brought) + ".")
        if not inst.enabled:
            lines.append(
                f"It is installed switched off, as its manifest says; the "
                f"user switches it on with /plugin on {inst.name}."
            )
        lines += [s + "." for s in node_said]
        parts = []
        if plan.skills or plan.commands:
            parts.append(
                "skills "
                + ", ".join(n for n, _ in [*plan.skills, *plan.commands])
            )
        if plan.agents:
            parts.append("agent types " + ", ".join(n for n, _ in plan.agents))
        if plan.servers:
            parts.append("MCP servers " + ", ".join(sorted(plan.servers)))
        if plan.hooks:
            parts.append(f"{len(plan.hooks)} hook(s)")
        if parts:
            lines.append("It adds " + "; ".join(parts) + ".")
        lines.append(
            "They reach the lists in your prompt at the next new "
            "conversation or compaction; what a hook says arrives marked "
            "as the plugin's."
        )
        if plan.user_config:
            lines.append(
                f"It asks for {', '.join(plan.user_config)}: the user sets "
                f"them with /plugin config {inst.name}."
            )
        if changed:
            lines.append("; ".join(str(c) for c in changed[:6]))
        return "\n".join(lines)


PLUGIN_TOOLS = [PluginInstall()]
