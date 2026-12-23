"""`mcp_install`: the model's way to add an MCP server, and it always asks."""

from __future__ import annotations

import re

import shlex
import time

from yvsai.tools.registry import Tool

_PREPARED: dict[tuple, tuple[float, object]] = {}
_PREP_TTL = 600.0
_PREP_KEEP = 8


def forget_prepared() -> None:
    _PREPARED.clear()


def _key(args: dict) -> tuple:
    return (
        str(args.get("source") or "").strip(),
        str(args.get("name") or "").strip(),
    )


SCOPES = ("everywhere", "project")


def scope_of(args: dict) -> str | None:
    """Never part of `_key`: the plan is the same recipe wherever it goes, and
    the card is made from the call."""
    word = str(args.get("scope") or "").strip().lower() or SCOPES[0]
    return word if word in SCOPES else None


class McpInstall(Tool):
    """`dangerous = True` and no `approval_hook`, which routes it to the turn
    loop's gate, and `permissions.attested()` makes that gate ask every time.
    """

    display = "Install MCP server"
    name = "mcp_install"
    dangerous = True
    description = (
        "Add an MCP server, so its tools are offered here — when the user "
        "asks for one. source is its MCP registry name "
        "(io.github.owner/server), npm:<package>, pypi:<package>, "
        "docker:<image:tag>, a github.com link to a published server, or "
        "its https address; name renames it. The program pins the version "
        "and writes the command itself, and ALWAYS asks the user, under "
        "/yolo too: the card shows the command, where it came from and the "
        "keys it needs, which the user types. Never ask for a key "
        "yourself, and never edit mcp.json; that is refused."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "io.github.owner/server, npm:@scope/pkg, "
                "pypi:pkg, docker:ghcr.io/owner/image:1.2.3, "
                "https://github.com/owner/repo, or https://host/mcp",
            },
            "name": {
                "type": "string",
                "description": "what to call it, when not the name its "
                "package gives: letters, digits and dashes",
            },
            "scope": {
                "type": "string",
                "enum": list(SCOPES),
                "description": "everywhere (the default), or project: "
                "only this project starts it — when the user asks for it "
                "here alone",
            },
        },
        "required": ["source"],
    }

    # Installed by the terminal: the masked prompt, answering the text, ""
    # for blank, CANCELLED for Escape, None for nobody there.
    secret_hook = None
    # Set by the session, so the new server's tools reach the registry.
    on_install = None

    def _plan_for(self, args: dict):
        """The plan for this call, read once and kept for the card's life."""
        from yvsai.mcp import recipe

        key = _key(args)
        now = time.monotonic()
        hit = _PREPARED.get(key)
        if hit is not None and now - hit[0] < _PREP_TTL:
            return hit[1]
        source, name = key
        plan = recipe.plan(source, who="model", name=name or None)
        _PREPARED[key] = (now, plan)
        while len(_PREPARED) > _PREP_KEEP:
            _PREPARED.pop(min(_PREPARED, key=lambda k: _PREPARED[k][0]))
        return plan

    def header(self, args: dict) -> str:
        """The band row and the /resume replay's line: read off a plan a card
        already made, never one made here, since this is asked of every stored
        call and planning reaches the registry."""
        source = str(args.get("source") or "")
        hit = _PREPARED.get(_key(args))
        plan = hit[1] if hit is not None else None
        if plan is None or plan.error or not plan.recipes:
            return source
        r = plan.recipes[0]
        what = shlex.join(r.argv()) if r.kind == "stdio" else r.url
        return f"{r.name} → {what}"

    def card(self, args: dict) -> str:
        from yvsai.mcp import install

        plan = self._plan_for(args)
        if plan.error or not plan.recipes:
            return str(args.get("source") or "")
        return install.card(plan.recipes[0], scope=scope_of(args) or "")

    def unready(self, args: dict) -> str:
        from yvsai import paths
        from yvsai.mcp import install
        from yvsai.mcp.manager import manager

        scope = scope_of(args)
        if scope is None:
            return "error: scope is everywhere or project; nothing was asked."
        if scope == "project" and paths.project_mcp_file() is None:
            return (
                "error: no project is open here to install it for; install "
                "it everywhere, or tell the user. Nothing was asked."
            )
        plan = self._plan_for(args)
        if plan.error:
            return f"error: {plan.error}"
        r = plan.recipes[0]
        if why := install.launcher_missing(r):
            return (
                f"error: {r.name} cannot start on this machine: {why}. "
                f"Tell the user what to install; nothing was asked."
            )
        if install.taken(r.name, manager):
            return (
                f"error: a server named {r.name} is already set up; call "
                f"again with another name, or tell the user it is there"
            )
        return ""

    def state_of(self, args: dict) -> str:
        """What a refusal depends on beyond its arguments: which servers are
        set up."""
        from yvsai.mcp import config as mcp_config

        servers, _ = mcp_config.load()
        return ",".join(sorted(servers))

    def view(self, args: dict, result: str) -> dict | None:
        """`installed · 2 tools`, or what stopped it, with the rest of the
        receipt behind the fold."""
        text = str(result or "")
        if text.startswith("error"):
            return None
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            return None
        head = lines[0]
        if m := re.search(r" installed · .* · (\d+) tools\.$", head):
            n = int(m.group(1))
            what = f"installed · {n} tool{'' if n == 1 else 's'}"
            short = "installed"
            items = lines[1:]
        elif " not installed: " in head:
            what = short = "not installed"
            items = [head.split(" not installed: ", 1)[1]]
        elif ": it signs in, and is saved" in head:
            what, short = "saved, needs sign-in", "needs sign-in"
            items = []
        else:
            return None
        return {
            "kind": "text",
            "summary": what,
            "short": short,
            "items": items,
        }

    def run(
        self, source: str = "", name: str = "", scope: str = "", **kw
    ) -> str:
        from yvsai.core import trace
        from yvsai.mcp import install
        from yvsai.mcp.manager import manager
        from yvsai.ui.screen import CANCELLED

        where = scope_of({"scope": scope})
        if where is None:
            return "error: scope is everywhere or project."
        key = _key({"source": source, "name": name})
        hit = _PREPARED.pop(key, None)
        if hit is None or time.monotonic() - hit[0] >= _PREP_TTL:
            return (
                "error: nothing was shown for this install — call "
                "mcp_install again, so the card shows what it runs."
            )
        plan = hit[1]
        if plan.error:
            return f"error: {plan.error}"
        r = plan.recipes[0]
        given: dict[str, str] = {}
        skipped: list[str] = []
        hook = McpInstall.secret_hook
        for n in r.needs:
            if n.name in r.preset:
                continue
            label = f"{n.name} for {r.name}"
            label += " (secret)" if n.secret else ""
            label += "" if n.required else " — Enter skips"
            if n.description:
                label += f": {n.description[:80]}"
            answer = hook(label) if hook is not None else None
            if answer is CANCELLED:
                return (
                    f"{r.name} not installed: the user pressed Escape "
                    f"when asked for {n.name}."
                )
            if not answer:
                if n.required:
                    who = (
                        "nobody is here to type it"
                        if answer is None
                        else ("the user gave none")
                    )
                    return (
                        f"{r.name} not installed: it needs {n.name}, and "
                        f"{who}. The user can install it with /mcp install "
                        f"{source}."
                    )
                skipped.append(n.name)
                continue
            given[n.name] = str(answer)

        def token(label: str) -> str:
            answer = hook(label)
            return "" if answer is None or answer is CANCELLED else answer

        got = install.install_asking(
            r,
            given,
            manager,
            token if hook is not None else None,
            scope=where,
        )
        trace.event(
            "mcp_install",
            source=source,
            server=r.name,
            ok=got.ok,
            given=sorted(given),
            skipped=skipped,
            refused=got.refused,
            **({"scope": where} if where == "project" else {}),
        )
        if not got.ok:
            if got.refused and hook is None:
                return (
                    f"error: {got.message}, and nobody is here to type one. "
                    f"The user can install it with /mcp install {source}, "
                    f"which asks for a token."
                )
            return f"error: {got.message}"
        if got.sign_in:
            # Its own card: a sign-in keeps standing access, and a
            # yes to installing a server is not a yes to that.
            return (
                f"{got.message}: it signs in, and is saved as one that "
                f'does. Call mcp_login(server="{r.name}"), which asks the '
                f"user first, or tell them to type /mcp login {r.name}."
            )
        if McpInstall.on_install:
            try:
                McpInstall.on_install(r.name)
            except Exception:  # noqa: BLE001
                pass
        lines = [got.message + "."]
        if where == "project":
            lines.append(
                "It is installed only in this project: no other project "
                "starts it."
            )
        if given:
            lines.append(
                "The user typed "
                + ", ".join(given)
                + "; it is in the keyring and mcp.json holds a reference."
            )
        if skipped:
            lines.append(
                f"Not given: {', '.join(skipped)}. If a call needs one, the "
                f"user sets it with /mcp token {r.name} <VAR>."
            )
        server = manager.servers.get(r.name)
        names = [t.name for t in (server.tools if server else [])]
        if names:
            more = f", and {len(names) - 12} more" if len(names) > 12 else ""
            lines.append("Its tools: " + ", ".join(names[:12]) + more + ".")
        return "\n".join(lines)


_SIGNING: dict[str, tuple[float, object]] = {}


class McpLogin(Tool):
    """`mcp_login`: start signing the user in to a remote that needs it."""

    display = "Sign in to MCP server"
    name = "mcp_login"
    dangerous = True
    description = (
        "Start signing the user in to a remote MCP server that needs it — "
        "when a note or a call result says so. The user signs in in their "
        "browser; you never see or handle the credentials. It ALWAYS asks "
        "the user first, under /yolo too."
    )
    parameters = {
        "type": "object",
        "properties": {
            "server": {
                "type": "string",
                "description": "the server's name, as the note or the call "
                "result gave it",
            },
        },
        "required": ["server"],
    }

    browser_hook = None
    paste_hook = None
    client_hook = None
    # Set by the session, so the signed-in server's tools reach the model.
    on_login = None

    def _plan_for(self, args: dict):
        """The plan for this server, read once and kept for the card's life; an
        Exception is kept too, as the refusal it is."""
        from yvsai.mcp import login, oauth
        from yvsai.mcp.manager import manager

        name = str(args.get("server") or "").strip()
        now = time.monotonic()
        hit = _SIGNING.get(name)
        if hit is not None and now - hit[0] < _PREP_TTL:
            return hit[1]
        try:
            plan = login.plan(manager, name)
        except oauth.SignInError as e:
            plan = e
        _SIGNING[name] = (now, plan)
        while len(_SIGNING) > _PREP_KEEP:
            _SIGNING.pop(min(_SIGNING, key=lambda k: _SIGNING[k][0]))
        return plan

    def header(self, args: dict) -> str:
        name = str(args.get("server") or "")
        hit = _SIGNING.get(name)
        plan = hit[1] if hit is not None else None
        if plan is None or isinstance(plan, Exception):
            return name
        return f"{name} at {plan.signs_in_at}"

    def card(self, args: dict) -> str:
        from yvsai.mcp import login

        plan = self._plan_for(args)
        if isinstance(plan, Exception):
            return str(args.get("server") or "")
        return "\n".join(login.card(plan))

    def unready(self, args: dict) -> str:
        name = str(args.get("server") or "").strip()
        if McpLogin.browser_hook is None:
            return (
                f"error: {name or 'that server'} needs signing in, and a "
                f"subagent cannot start that: report it, so the user can "
                f"type /mcp login {name or '<name>'}."
            )
        plan = self._plan_for(args)
        if isinstance(plan, Exception):
            return f"error: {plan}. Nothing was asked."
        return ""

    def state_of(self, args: dict) -> str:
        """What a failure depends on beyond its arguments: whether the server
        is signed in at its address now, so a sign-in the user made with /mcp
        login meanwhile is a different call."""
        from yvsai.mcp import oauth
        from yvsai.mcp.manager import manager

        name = str(args.get("server") or "").strip()
        server = manager.servers.get(name)
        if server is None:
            return "absent"
        spec = server.spec
        signed = oauth.Bearer(name, spec.url).grant() is not None
        return f"{spec.url}|{spec.auth}|{'in' if signed else 'out'}"

    def view(self, args: dict, result: str) -> dict | None:
        """`signed in · 3 tools`, or `not signed in`."""
        text = str(result or "")
        if text.startswith("error"):
            return None
        if text.startswith("Not signed in"):
            what = "not signed in"
            return {"kind": "text", "summary": what, "short": what}
        if not text.startswith("Signed in to"):
            return None
        names, n = [], 0
        if " Its tools: " in text:
            listed = text.split(" Its tools: ", 1)[1].rstrip(".")
            listed, _, more = listed.partition(", and ")
            names = [x.strip() for x in listed.split(",") if x.strip()]
            n = len(names) + (
                int(more.split()[0]) if more[:1].isdigit() else 0
            )
        what = (
            f"signed in · {n} tool{'' if n == 1 else 's'}"
            if n
            else "signed in"
        )
        items = [", ".join(names)] if names else []
        return {
            "kind": "text",
            "summary": what,
            "short": "signed in",
            "items": items,
        }

    def run(self, server: str = "", **kw) -> str:
        from yvsai.core import trace
        from yvsai.mcp import login, oauth
        from yvsai.mcp.manager import manager

        name = str(server or "").strip()
        hit = _SIGNING.pop(name, None)
        if hit is None or time.monotonic() - hit[0] >= _PREP_TTL:
            return (
                "error: nothing was shown for this sign-in — call "
                "mcp_login again, so the card shows where it goes."
            )
        plan = hit[1]
        if isinstance(plan, Exception):
            return f"error: {plan}"
        if McpLogin.browser_hook is None:
            return f"error: nobody is here to sign in; the user can type /mcp login {name}."
        try:
            err = login.run(
                manager,
                plan,
                open_browser=McpLogin.browser_hook,
                paste=McpLogin.paste_hook,
                ask_client=McpLogin.client_hook,
                timeout=oauth.WAIT_S,
            )
        except oauth.SignInError as e:
            trace.event("mcp_login", server=name, ok=False, why=str(e)[:200])
            text = str(e)
            if text.startswith(("nobody finished", "stopped")) or (
                "no address came back" in text
            ):
                return (
                    f"Not signed in to {name}: {text}. Nothing changed; "
                    f"ask the user whether to try again."
                )
            return f"error: not signed in to {name}: {text}"
        trace.event("mcp_login", server=name, ok=not err)
        if McpLogin.on_login:
            try:
                McpLogin.on_login(name)
            except Exception:  # noqa: BLE001
                pass
        if err:
            return f"error: signed in to {name}, and it did not start: {err}"
        srv = manager.servers.get(name)
        names = [t.name for t in (srv.tools if srv else [])]
        more = f", and {len(names) - 12} more" if len(names) > 12 else ""
        tools = (
            " Its tools: " + ", ".join(names[:12]) + more + "."
            if names
            else ""
        )
        return (
            f"Signed in to {name}; the token is in the keyring and is "
            f"renewed by itself.{tools}"
        )


MCP_TOOLS = [McpInstall(), McpLogin()]
