"""/mcp: connect, inspect and troubleshoot MCP servers."""

from __future__ import annotations

import re
import shlex

from yvsai.commands import command
from yvsai.ui.palette import Item
from yvsai.mcp import config as mcp_config
from yvsai.core import livereload
from yvsai.mcp.manager import manager
from yvsai.ui import render

HOLLOW = "⬨"  # the deferred/off counterpart to the theme's ⧫

USAGE = (
    "/mcp · install <registry name|npm:pkg|pypi:pkg|docker:image:tag|url> "
    "[--name <n>] · add <name> [-e K=V] [--header 'K: V'] <command…|url> · "
    "paste · "
    "rm <name> · on|off <name> [<tool>] · start|stop <name> · tools [name] · "
    "logs [name] · token <name> · login|logout <name> · "
    "mode auto|direct|search · reload · edit"
)


def _panel_tabs(app):
    """The three views, and what Enter does on each row."""
    import yvsai.commands as C

    def act(fn, *a):
        def run():
            fn(*a)
            cmd_mcp(app, "")

        return run

    # The switch is about the SERVERS.
    live = sum(1 for sv in manager.servers.values() if sv.connected)
    total = len(manager.servers)
    lines = [
        f"  ⟲ reload    re-read {mcp_config.config_file().name}",
        f"  ⏻ {live} of {total} server{'' if total == 1 else 's'} "
        f"connected  · enter {'stops' if live else 'starts'} them all",
        "",
    ]
    acts = [
        act(_reload, app),
        act(_stop if live else _start, app, []),
        None,
    ]
    if manager.servers:
        pad = max(len(n) for n in manager.servers) + 2
        for name in sorted(manager.servers):
            sv = manager.servers[name]
            if sv.spec.disabled:
                mark, detail = "◦", "disabled · enter enables"
            elif need := _needs(sv):
                mark, detail = "×", need
            elif sv.connected:
                mark, detail = "●", f"{len(sv.tools)} tools · enter disables"
            else:
                mark, detail = "×", (sv.error or "not started")
            if whose := _whose(sv.spec):
                detail = f"{whose} · {detail}"
            lines.append(f"  {mark} {name:<{pad}}{detail}")
            acts.append(act(_toggle, app, sv.spec.disabled, [name]))
    else:
        lines.append("  no servers — /mcp add <name> <command…>")
        acts.append(None)

    tl, ta = [], []
    for tool in sorted(manager.all_tools(), key=lambda x: x.name):
        tl.append(f"  ● {tool.name}")
        ta.append(act(_toggle, app, False, [tool.server, tool.raw_name]))
    for sv in manager.servers.values():
        for raw in sorted(sv.spec.disabled_tools):
            tl.append(f"  ◦ {sv.name}__{raw}")
            ta.append(act(_toggle, app, True, [sv.name, raw]))
    if not tl:
        tl, ta = ["  no tools — is a server connected?"], [None]

    def fire(table):
        def go(i):
            if 0 <= i < len(table) and table[i]:
                table[i]()

        return go

    return [
        ("servers", lines, fire(acts)),
        ("tools", tl, fire(ta)),
        ("logs", C.capture(_logs, app, [])),
    ]


def _open_dialog(app, spec) -> bool:
    import yvsai.commands as C

    return C.open_dialog(app, spec)


def _mcp_spec(app):
    """The dialog called MCP servers: a Servers tab and a Reach tab (the picker
    design's "The commands")."""
    from yvsai.ui import dialog as D

    mine, theirs = [], []
    for name in sorted(manager.servers):
        sv = manager.servers[name]
        if getattr(sv.spec, "plugin", ""):
            theirs.append(_server_row(sv, group=FROM_PLUGINS))
        else:
            mine.append(_server_row(sv))
    reload_row = D.Row(
        "reload",
        "Reload",
        D.ACTION,
        help=f"Read {mcp_config.config_file().name} again and restart the "
        "servers whose entries changed.",
        line=lambda _v: "/mcp reload",
        closes=True,
        live=False,
    )
    install = _install_row()
    st = manager.stats()
    n = len(manager.servers)
    doors = [reload_row, install, *_more_doors()]
    return D.Spec(
        "MCP servers",
        [
            ("Servers", mine + doors + theirs),
            ("Reach", [_mode_row(st)]),
        ],
        about="The programs the model can call. Off: it is not offered "
        "their tools.",
        subtitle=f"{n} server{'s' * (n != 1)}" if n else "no servers",
        placeholder="Search servers…",
    )


_INSTALL_HELP = (
    "A server by its name in the MCP registry, or npm:package, "
    "pypi:package, docker:image:tag or an https address. What it would "
    "run is shown on a card before anything starts."
)


def _install_row():
    """Install: a write-in that sends `/mcp install <source>`, its card first."""
    from yvsai.commands import plugin as P
    from yvsai.ui import dialog as D

    if not P.project_open():
        return D.Row(
            "install",
            "Install",
            D.TEXT,
            help=_INSTALL_HELP,
            get=lambda: "",
            show=lambda _v: "",
            check=_source,
            line=lambda v: f"/mcp install {str(v).strip()}",
            closes=True,
            live=False,
        )

    def source(scope: str):
        return P.source_field(
            "Install",
            lambda v, s=scope: f"/mcp install {P.scope_flag(s)}{v}",
            _source,
            about=_INSTALL_HELP,
            placeholder="a registry name, npm:pkg, pypi:pkg, docker:image:tag "
            "or https address",
        )

    return D.Row(
        "install",
        "Install",
        D.ACTION,
        help=f"{_INSTALL_HELP} {P.ASKS_WHERE}",
        page=lambda: P.scope_step(then=source),
        live=False,
    )


# The row's sentence, short enough for the description column; the field's own,
# with the flags the typed form takes, over the field.
_ADD_HELP = "Your own: a name, then its command or address."
_ADD_ABOUT = (
    "Its name, then the command that starts it or its https address; "
    "-e KEY=VALUE and --header 'Name: value' go before it. What it would "
    "run is shown on a card first."
)


def _more_doors() -> list:
    """The typed `/mcp add`, `/mcp paste` and `/mcp edit` as rows under
    Install, each its typed line."""
    import dataclasses

    from yvsai.commands import plugin as P
    from yvsai.ui import dialog as D

    add = D.Row(
        "add",
        "Add by command",
        D.TEXT,
        help=_ADD_HELP,
        get=lambda: "",
        show=lambda _v: "",
        check=_add_line,
        line=lambda v: f"/mcp add {str(v).strip()}",
        closes=True,
        live=False,
        words="add command url address own",
        placeholder="name, then its command or https address",
    )
    add = P.scoped_field(
        add,
        "Add by command",
        lambda s, v: f"/mcp add {P.scope_flag(s)}{v}",
        about=_ADD_ABOUT,
        placeholder="name, then its command or https address",
    )
    paste = D.Row(
        "paste",
        "Paste a server",
        D.ACTION,
        help="A JSON entry from a server's documentation, asked for next.",
        line=lambda _v: "/mcp paste",
        closes=True,
        live=False,
        words="paste json entry clipboard",
    )
    paste = P.scoped(paste, lambda s: f"/mcp paste {P.scope_flag(s)}".rstrip())
    if P.project_open():
        paste = dataclasses.replace(paste, help=f"{paste.help} {P.ASKS_WHERE}")
    edit = D.Row(
        "edit",
        "Edit mcp.json",
        D.ACTION,
        help=f"Open {mcp_config.config_file().name} in your editor; read "
        "again when it closes.",
        line=lambda _v: "/mcp edit",
        closes=True,
        live=False,
        words="edit config file editor",
    )
    return [add, paste, edit]


# The heading over the servers a plugin brings.
FROM_PLUGINS = "From plugins"

# Why a row composes no line: a name the typed form cannot carry.
UNNAMEABLE = (
    "its name has a space or a control character, which no typed /mcp "
    "line can name; rename it in mcp.json"
)

# The log lines a server's Logs page holds, newest first
LOG_LINES = 12


def _plain(name: str) -> bool:
    """Whether a typed `/mcp` line can name `name`: one word of printable
    characters."""
    return (
        bool(name)
        and name.isprintable()
        and not any(c.isspace() for c in name)
    )


def _source(text: str) -> str:
    """An install's source as typed, or the sentence the field shows."""
    s = str(text).strip()
    if not s:
        raise ValueError(
            "name a source: a registry name, npm:pkg, pypi:pkg, "
            "docker:image:tag or an https address"
        )
    return s


def _variable(text: str) -> str:
    """The environment variable a token goes in, as `/mcp token` takes it: one
    word, the shape a variable has."""
    s = str(text).strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s):
        raise ValueError(
            "a variable's name: letters, digits and underscores, such as "
            "API_KEY"
        )
    return s


def _where(spec) -> str:
    """What starts a server, or where it is reached."""
    url = getattr(spec, "url", "")
    if url:
        return url
    return " ".join(
        str(a) for a in [spec.command, *getattr(spec, "args", [])] if a
    )


def _launcher(spec) -> str:
    """What tells two servers apart at a glance: the program that starts it
    (`npx`, `uvx`, `docker`), or the host a remote is at."""
    from pathlib import Path
    from urllib.parse import urlsplit

    url = getattr(spec, "url", "")
    if url:
        return urlsplit(url).hostname or url
    return Path(str(spec.command or "")).name


def _offered(sv) -> int:
    off = sv.spec.disabled_tools
    return sum(1 for t in sv.tools if t.raw_name not in off)


def _state(sv) -> str:
    """A server's state in a few words, for its row."""
    if sv.spec.disabled:
        return "switched off"
    need = _needs(sv)
    if need:
        return need.split(" · ")[0]
    if sv.connected:
        n = _offered(sv)
        return f"{n} tool{'s' * (n != 1)}"
    if sv.error:
        return "did not start"
    return "not started"


def _said(sv) -> str:
    """A server's row described in sentences: what starts it and how it stands."""
    from yvsai.ui.dialog import one_line

    spec = sv.spec
    url = getattr(spec, "url", "")
    where = one_line(_where(spec))
    out = [f"Reached at {where}." if url else f"Starts {where}."]
    if spec.disabled:
        out.append("Switched off: the model is not offered its tools.")
    elif need := _needs(sv):
        what, _, how = need.partition(" · ")
        out.append(f"It {what}: {how}." if how else f"It {what}.")
    elif sv.connected:
        n = _offered(sv)
        out.append(f"Connected, offering {n} tool{'s' * (n != 1)}.")
    elif sv.error:
        out.append(f"It did not start: {one_line(sv.error)}")
    else:
        out.append("Not started.")
    plugin = getattr(spec, "plugin", "")
    if plugin:
        out.append(f"It comes with the plugin {one_line(plugin)}.")
    return " ".join(out)


def _server_row(sv, group: str = ""):
    """A server: a switch whose line is the typed `/mcp on|off <name>`,
    composed from the row's key, and whose page is the server's."""
    from yvsai.ui import dialog as D

    name = sv.name
    plain = _plain(name)
    return D.Row(
        name,
        name,
        D.TOGGLE,
        help=_said(sv),
        get=lambda sv=sv: not sv.spec.disabled,
        line=(lambda v, n=name: f"/mcp {'on' if v else 'off'} {n}")
        if plain
        else None,
        off="" if plain else UNNAMEABLE,
        tail=" · ".join(
            b for b in (_launcher(sv.spec), _whose(sv.spec), _state(sv)) if b
        ),
        page=lambda sv=sv: _server_page(sv),
        live=False,
        words=" ".join(
            [getattr(t, "raw_name", "") for t in sv.tools]
            + sorted(sv.spec.disabled_tools)
            + [getattr(sv.spec, "plugin", "")]
        ),
        group=group,
    )


def _whose(spec) -> str:
    return "this project" if getattr(spec, "scope", "") == "project" else ""


def _mode_row(st: dict):
    """How the servers' tools reach the model: `/mcp mode`'s three values, said
    in a sentence with how many there are now."""
    from yvsai.ui import dialog as D

    help = (
        "Auto offers every tool while their descriptions fit and puts the "
        "rest behind a search; direct always offers them all; search makes "
        "the model ask for each one first."
    )
    tools = st.get("tools")
    if isinstance(tools, int):
        loaded = st.get("loaded", tools)
        help += f" Now {tools} tool{'s' * (tools != 1)}, {loaded} loaded."
    return D.Row(
        "mode",
        "How tools are offered",
        D.CHOICE,
        help=help,
        get=lambda: manager.mode,
        default="auto",
        values=("auto", "direct", "search"),
        line=lambda v: f"/mcp mode {v}",
        live=False,
        words="reach mode",
    )


def _signed_in(name: str) -> bool:
    """Whether a sign-in is kept for `name`: one read of the keyring, when its
    page is opened."""
    from yvsai.mcp import oauth

    try:
        return oauth.load_grant(name) is not None
    except Exception:  # noqa: BLE001
        return False


def _status(sv) -> str:
    if sv.spec.disabled:
        return "switched off"
    need = _needs(sv)
    if need:
        return need
    if sv.connected:
        return "connected"
    return "did not start" if sv.error else "not started"


def _tools_fact(sv) -> str:
    """How many tools it offers, and how many are switched off."""
    off = len(sv.spec.disabled_tools)
    if sv.tools:
        known = {t.raw_name for t in sv.tools}
        dark = len(known & set(sv.spec.disabled_tools))
        n = _offered(sv)
        return f"{n} offered" + (f" · {dark} switched off" if dark else "")
    if off:
        return f"{off} switched off; the rest are known once it runs"
    return "none" if sv.connected else "known once it runs"


def _server_page(sv):
    """A server's page: its facts, then what can be done to it, each the typed
    line, ending in Back."""
    from yvsai.ui import dialog as D

    name, spec = sv.name, sv.spec
    plain = _plain(name)
    remote = bool(spec.url)
    signed = remote and _signed_in(name)
    facts = [("Status", _status(sv))]
    facts.append(
        ("Address", spec.url) if remote else ("Command", _where(spec))
    )
    if sv.connected:
        # The client's `version` is the protocol both ends agreed
        protocol = getattr(sv.client, "version", "")
        if protocol:
            facts.append(("Protocol", str(protocol)))
        info = getattr(sv.client, "server_info", None) or {}
        said = " ".join(
            str(info.get(k) or "") for k in ("name", "version")
        ).strip()
        if said:
            facts.append(("Server", said[:80]))
    facts.append(("Tools", _tools_fact(sv)))
    if remote:
        state = sv.auth_state
        facts.append(
            (
                "Sign-in",
                "needs signing in"
                if state == "sign_in"
                else "needs a sign-in that covers more"
                if state == "scope"
                else "signed in"
                if signed
                else "not signed in",
            )
        )
    plugin = getattr(spec, "plugin", "")
    facts.append(
        (
            "From",
            f"the plugin {plugin}"
            if plugin
            else f"this project's {mcp_config.config_file().name}"
            if _whose(spec)
            else mcp_config.config_file().name,
        )
    )

    def act(key, label, kind=D.ACTION, **kw):
        # A row that sends a line cannot name a server no line can
        # carry; one that only opens a page (its tools, its logs) still
        # can.
        if not plain and "line" in kw:
            kw["off"] = UNNAMEABLE
            kw.pop("line")
        return D.Row(key, label, kind, live=False, **kw)

    rows = [
        act(
            "offered",
            "Offered to the model",
            D.TOGGLE,
            help="Off: the model is not offered its tools, and it is "
            "stopped and not started again until it is back on.",
            get=lambda: not sv.spec.disabled,
            line=lambda v: f"/mcp {'on' if v else 'off'} {name}",
        ),
        act(
            "connected",
            "Connected",
            D.TOGGLE,
            help=(
                "Whether it is connected now. Off disconnects it and keeps "
                "its entry; on connects it now."
                if remote
                else "Whether its program is running now. Off stops it and "
                "keeps its entry; on starts it now."
            ),
            get=lambda: sv.connected,
            line=lambda v: f"/mcp {'start' if v else 'stop'} {name}",
            off="switched off: switch it on to start it"
            if spec.disabled
            else "",
        ),
        act(
            "tools",
            "View tools",
            help="What it offers the model, each with what it does and "
            "what it takes.",
            tail=_tools_fact(sv),
            page=lambda: _tools_page(sv),
            off=""
            if (sv.tools or spec.disabled_tools)
            else "its tools are known once it runs",
        ),
        act(
            "logs",
            "Logs",
            help="What it wrote since it started, newest first.",
            page=lambda: _logs_page(sv),
            off=""
            if sv.log()
            else "nothing logged: a server writes here when it complains",
        ),
    ]
    if remote:
        rows.append(
            act(
                "login",
                "Sign in",
                help="Sign in in your browser. The token is kept in the "
                "keyring and renewed by itself.",
                line=lambda _v: f"/mcp login {name}",
                closes=True,
            )
        )
    if signed:
        rows.append(
            act(
                "logout",
                "Sign out",
                help="Forget its sign-in and its tokens; the next call asks "
                "again.",
                line=lambda _v: f"/mcp logout {name}",
                # The page says it is signed in: gone, it would
                # say what is no longer so.
                closes=True,
            )
        )
    if remote:
        rows.append(
            act(
                "token",
                "Set token…",
                help="Put a token for it in the keyring. It is asked for "
                "hidden; mcp.json keeps only a reference to it.",
                line=lambda _v: f"/mcp token {name}",
                closes=True,
            )
        )
    else:
        rows.append(
            act(
                "token",
                "Set token",
                D.TEXT,
                help="The environment variable it reads its token from, "
                "such as API_KEY. The token is asked for next, hidden, and "
                "kept in the keyring.",
                get=lambda: "",
                show=lambda _v: "",
                check=_variable,
                line=lambda v: f"/mcp token {name} {str(v).strip()}",
                closes=True,
            )
        )
    rows.append(
        act(
            "rm",
            "Remove…",
            help="Take it out of mcp.json with its tools and its sign-in. "
            "You are asked first.",
            line=lambda _v: f"/mcp rm {name}",
            closes=True,
            off="it comes with a plugin: /plugin removes it with the plugin"
            if plugin
            else "",
        )
    )
    rows.append(D.back_row())
    return D.Page(
        D.DETAIL,
        name,
        subtitle="MCP server",
        about=sv.error if (sv.error and not sv.connected) else "",
        facts=facts,
        tabs=[("", rows)],
    )


def _tools_page(sv):
    """A server's tools: each a switch whose page says what it does and what it
    takes."""
    from yvsai.ui import dialog as D

    known = {t.raw_name for t in sv.tools}
    rows = [
        _tool_row(sv, t.raw_name, t)
        for t in sorted(sv.tools, key=lambda t: t.raw_name)
    ]
    rows += [
        _tool_row(sv, raw, None)
        for raw in sorted(set(sv.spec.disabled_tools) - known)
    ]
    n = len(rows)
    return D.Page(
        D.LIST,
        "Tools",
        subtitle=f"{n} tool{'s' * (n != 1)}",
        about="What it offers the model; a tool switched off is not offered.",
        tabs=[("", rows)],
    )


def _tool_line(sv, raw: str):
    if not (_plain(sv.name) and _plain(raw)):
        return None
    return lambda v: f"/mcp {'on' if v else 'off'} {sv.name} {raw}"


def _tool_row(sv, raw: str, tool):
    from yvsai.ui import dialog as D

    line = _tool_line(sv, raw)
    return D.Row(
        raw,
        raw,
        D.TOGGLE,
        help=(tool.description or tool.title)
        if tool is not None
        else "Switched off. What it does is read from the server while it "
        "runs.",
        get=lambda: raw not in sv.spec.disabled_tools,
        line=line,
        off="" if line is not None else UNNAMEABLE,
        page=lambda: _tool_page(sv, raw, tool),
        live=False,
        words=getattr(tool, "title", "") or "",
    )


def _parameters(tool) -> list[tuple[str, str, bool]]:
    """A tool's parameters as the page's bullets: a name, its type in words,
    and whether it is required."""
    schema = getattr(tool, "parameters", None) or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return []
    need = schema.get("required") or []
    out = []
    for pname, prop in props.items():
        kind = prop.get("type", "") if isinstance(prop, dict) else ""
        if isinstance(kind, list):
            kind = " or ".join(str(k) for k in kind)
        out.append((str(pname), str(kind or ""), pname in need))
    return out


def _tool_page(sv, raw: str, tool):
    """A tool's page: its names, whether the model is offered it, what it does
    and the parameters it takes."""
    from yvsai.mcp.manager import SEPARATOR
    from yvsai.ui import dialog as D

    full = getattr(tool, "name", "") or f"{sv.name}{SEPARATOR}{raw}"
    facts = []
    title = getattr(tool, "title", "") if tool is not None else ""
    if title:
        facts.append(("Title", title))
    facts.append(("Full name", full))
    if raw in sv.spec.disabled_tools:
        state = "switched off"
    elif full in manager.loaded:
        state = "offered, loaded now"
    else:
        state = "offered, loaded when the model asks for it"
    facts.append(("State", state))
    params = _parameters(tool) if tool is not None else []
    if tool is not None and not params:
        facts.append(("Parameters", "none"))
    line = _tool_line(sv, raw)
    rows = [
        D.Row(
            "offered",
            "Offered to the model",
            D.TOGGLE,
            help="Off: the model is not offered this tool; the server's "
            "other tools stay.",
            get=lambda: raw not in sv.spec.disabled_tools,
            line=line,
            off="" if line is not None else UNNAMEABLE,
            live=False,
        ),
        D.back_row(),
    ]
    return D.Page(
        D.DETAIL,
        raw,
        subtitle="MCP tool",
        about=(tool.description if tool is not None else "")
        or "Switched off. What it does and what it takes are read from "
        "the server while it runs.",
        facts=facts,
        section=("Parameters", params) if params else None,
        tabs=[("", rows)],
    )


def _logs_page(sv):
    """What a server wrote, newest first, between dashed rules."""
    from yvsai.ui import dialog as D

    lines = sv.log()
    shown = list(reversed(lines[-LOG_LINES:]))
    n = len(lines)
    return D.Page(
        D.DETAIL,
        "Logs",
        subtitle=f"{n} line{'s' * (n != 1)}",
        about=f"The newest {len(shown)} of {n}, newest first."
        if n > len(shown)
        else "Newest first.",
        code=[str(ln)[:400] for ln in shown],
        tabs=[("", [D.back_row()])],
    )


@command(
    "mcp",
    "MCP servers: which are running, their tools and their logs",
    group="tools",
    panel=True,
    # list, tools and logs are the panel's three tabs.
    tabs=("list", "tools", "logs"),
    choices=lambda _app: [
        Item("on", hint="enable MCP or one tool"),
        Item("off", hint="disable MCP or one tool"),
        Item(
            "install",
            hint="a server from the MCP registry, a package or an address",
            prompt="registry name, npm:pkg, pypi:pkg or https address",
        ),
        Item("add", hint="a new server", prompt="name and command"),
        Item(
            "login",
            hint="sign in to a remote server, in your browser",
            prompt="server name",
        ),
        Item(
            "logout",
            hint="forget a server's sign-in, its tokens and all",
            prompt="server name",
        ),
        Item("rm", hint="remove one", prompt="server name"),
        Item("mode", hint="how tools are offered", prompt="mode"),
        Item("reload", hint="re-read mcp.json"),
    ],
    verbs={
        "list": "every server, and whether it is on",
        "install": (
            "a server by its registry name, its npm, PyPI or docker "
            "package, or its address, pinned and shown before it runs"
        ),
        "add": "name, then a command or a url",
        "paste": "a JSON server entry from the clipboard",
        "rm": "remove a server and the tools it brought",
        "on": "enable a server, or one tool",
        "off": "stop offering a server, or one of its tools",
        "start": "connect to a server now, without a restart",
        "stop": "disconnect it, keeping the configuration",
        "tools": "what a server offers: every tool it exposes, with its line",
        "logs": "what a server complained about since it was started",
        "token": "put a server's auth token in the keyring",
        "login": (
            "sign in to a remote server in your browser; the token is "
            "kept in the keyring and renewed by itself"
        ),
        "logout": "forget a server's sign-in, so the next call asks again",
        "mode": "how MCP tools reach the model: auto, direct or through search",
        "reload": "re-read mcp.json and restart the servers it names",
        "edit": "open mcp.json in your editor to change the servers",
    },
    verb_aliases={
        "list": ("ls",),
        "rm": ("remove", "del"),
        "on": ("enable",),
        "off": ("disable",),
        "logs": ("log",),
        "reload": ("refresh",),
    },
    confirm=["rm"],
    view=True,
    lists=("list", "tools", "logs", "mode"),
    dialog=True,
    # How tools reach the model, and one tool on or off: values. A whole
    # server on or off starts or stops a process, which can fail, and keeps
    # its receipt.
    switch=lambda arg: _is_switch(arg.split()),
)
def cmd_mcp(app, arg: str = "") -> None:  # noqa: C901
    t, R = app.t, render
    bits = (arg or "").split()
    verb = bits[0].lower() if bits else "list"
    rest = bits[1:]
    raw = (arg or "").strip().split(None, 1)[1] if len(bits) > 1 else ""

    if not bits and _open_dialog(app, lambda: _mcp_spec(app)):
        return
    if verb in ("list", "ls", ""):
        import yvsai.commands as C

        screen = getattr(app, "screen", None)
        if screen is None:
            _list(app)
            return
        screen.show_aside(
            "mcp", "", rows=C.PANEL_ROWS, wrap=False, tabs=_panel_tabs(app)
        )
    elif verb in ("install", "add", "paste"):
        # `--scope project` right after the verb, and nowhere else
        from yvsai.commands.plugin import no_project, read_scope

        try:
            scope, raw = read_scope(raw)
        except ValueError as e:
            R.error(str(e), t)
            return
        if why := no_project(scope):
            R.error(why, t)
            return
        if verb == "install":
            _install_source(app, raw, scope)
        elif verb == "add":
            _add(app, raw, scope)
        else:
            _paste(app, scope=scope)
    elif verb in ("rm", "remove", "del"):
        _remove(app, rest)
    elif verb in ("on", "enable", "off", "disable"):
        _toggle(app, verb in ("on", "enable"), rest)
    elif verb == "start":
        _start(app, rest)
    elif verb == "stop":
        _stop(app, rest)
    elif verb == "tools":
        _tools(app, rest)
    elif verb in ("logs", "log"):
        _logs(app, rest)
    elif verb == "token":
        _token(app, rest)
    elif verb == "login":
        _login(app, rest)
    elif verb == "logout":
        _logout(app, rest)
    elif verb == "mode":
        _mode(app, rest)
    elif verb in ("reload", "refresh"):
        _reload(app)
    elif verb == "edit":
        mcp_config.config_file().parent.mkdir(parents=True, exist_ok=True)
        if not mcp_config.config_file().exists():
            mcp_config.save({})
        app.open_in_editor(str(mcp_config.config_file()))
        app.reload_mcp()
    else:
        R.error(f"unknown: /mcp {verb}", t)
        R.info(USAGE, t)


# --------------------------------------------------------------------------


def _tok(n: int) -> str:
    """Token counts, short."""
    if n < 1000:
        return str(n)
    return f"{n / 1000:.1f}k".replace(".0k", "k")


def _fit(text: str, room: int) -> str:
    """Truncate with an ellipsis rather than letting rich crop mid-word."""
    text = " ".join(str(text).split())
    # The console's width is fixed when it is built and can be narrower
    # than the terminal
    room = max(12, min(room, render.console().width - 6))
    return text if len(text) <= room else text[: room - 1] + "…"


def _row(app, text: str) -> None:
    """One line, never wrapped."""
    render.console().print(text, no_wrap=True, overflow="ignore", crop=True)


def _list(app) -> None:
    t, R = app.t, render
    if manager.config_error:
        R.error(manager.config_error, t)
    if not manager.servers:
        R.info("no MCP servers configured", t)
        R.info("/mcp add <name> <command…>   launch a local server", t)
        R.info("/mcp paste                   paste a block from a README", t)
        _row(app, f"  [{t.muted}]{R.esc(mcp_config.config_file())}[/]")
        return

    # The detail line hangs under the name, so both columns line up.
    pad = max(len(n) for n in manager.servers) + 2
    gutter = " " * (pad + 4)

    for name in sorted(manager.servers):
        s = manager.servers[name]
        if s.spec.disabled:
            mark, colour, detail = "◦", t.muted, "disabled"
        elif need := _needs(s):
            mark, colour, detail = "×", t.error, need
        elif s.connected:
            mark, colour = t.tool_glyph, t.ok
            bits = [f"{len(s.tools)} tools"]
            if s.client:
                bits += [s.client.version, s.spec.kind]
            detail = " · ".join(bits)
        else:
            mark, colour, detail = "×", t.error, (s.error or "not started")
        if whose := _whose(s.spec):
            detail = f"{whose} · {detail}"
        where = s.spec.url or " ".join(s.spec.argv())
        _row(
            app,
            f"  [{colour}]{mark}[/] [{t.accent}]{R.esc(name):<{pad}}[/]"
            f"[{t.muted}]{R.esc(_fit(where, R.width() - pad - 4))}[/]",
        )
        _row(
            app,
            f"{gutter}[{colour if mark == '×' else t.muted}]"
            f"{R.esc(detail)}[/]",
        )

    st = manager.stats()
    if st["tools"]:
        if st["deferring"]:
            summary = (
                f"{st['tools']} tools · {st['loaded']} loaded · "
                f"index {_tok(st['index_tokens'])} · "
                f"schemas {_tok(st['schema_tokens'])} on demand"
            )
        else:
            summary = (
                f"{st['tools']} tools · all loaded · "
                f"{_tok(st['schema_tokens'])} of "
                f"{_tok(st['threshold'])} budget"
            )
        _row(app, f"\n  [{t.muted}]{summary}[/]")
    _row(app, f"  [{t.muted}]{R.esc(mcp_config.config_file())}[/]")


ADD_USAGE = (
    "usage: /mcp add <name> [-e KEY=VALUE]… [--header 'Name: value']… "
    "[--] <command and args…|https://host/mcp>"
)
# What the dialog's field says where the typed form prints its usage line: a
# user in a field wants the shape, not the grammar.
ADD_SHAPE = "a name, then what starts it"


def _install_source(app, raw: str, scope: str = "everywhere") -> None:
    """`/mcp install <source> [--name <n>]`: a registry name, a package or an
    address, read into a pinned recipe and shown before it runs."""
    t, R = app.t, render
    from yvsai.mcp import recipe

    try:
        toks = shlex.split(raw)
    except ValueError as e:
        R.error(f"could not read that: {e}", t)
        return
    name = None
    if "--name" in toks:
        at = toks.index("--name")
        if at + 1 >= len(toks):
            R.error("--name needs a name", t)
            return
        name = toks[at + 1]
        del toks[at : at + 2]
    if len(toks) != 1:
        R.error(
            "usage: /mcp install <registry name|npm:pkg|pypi:pkg|"
            "docker:image:tag|https address> [--name <n>]",
            t,
        )
        R.info("a command of your own is /mcp add <name> <command…>", t)
        return
    plan = recipe.plan(toks[0], name=name)
    if plan.error:
        R.error(plan.error, t)
        return
    _install_recipes(app, plan.recipes, scope=scope)


class _AddRefused(ValueError):
    """Why `/mcp add`'s line cannot be read, in the typed form's words; `also`
    is the line it says under it."""

    def __init__(self, said: str, also: str = "", short: str = ""):
        super().__init__(said)
        self.also = also
        self.short = short or said


def _read_add(raw: str):
    """`/mcp add`'s line read into `(name, env, headers, command)`, or
    `_AddRefused`."""
    from yvsai.mcp import recipe

    try:
        toks = shlex.split(raw)
    except ValueError as e:
        raise _AddRefused(f"could not read that: {e}") from None
    if not toks:
        raise _AddRefused(ADD_USAGE, short=ADD_SHAPE)
    name, rest = toks[0], toks[1:]
    if not recipe.NAME.match(name):
        if "/" in name or "://" in name or name.startswith((".", "~")):
            raise _AddRefused(
                "name first, then what starts it: /mcp add <name> "
                "<command…> — a folder or a link is not a name",
                also="a published server installs by its name: /mcp "
                "install <registry name, npm:pkg, pypi:pkg or https address>",
                short="a folder or a link is not a name",
            )
        raise _AddRefused(
            f"{name!r} cannot name a server: letters, digits and "
            f"single dashes",
            short="a name is letters, digits and single dashes",
        )
    env: dict[str, str] = {}
    headers: dict[str, str] = {}
    while rest and rest[0] in ("-e", "--env", "--header", "-H"):
        flag = rest.pop(0)
        if not rest:
            raise _AddRefused(f"{flag} needs a value")
        value = rest.pop(0)
        if flag in ("-e", "--env"):
            key, eq, val = value.partition("=")
            if not eq or not key.isidentifier():
                raise _AddRefused(
                    f"{flag} takes KEY=VALUE, not {value!r}",
                    short=f"{flag} takes KEY=VALUE",
                )
            env[key] = val
        else:
            key, colon, val = value.partition(":")
            if not colon or not key.strip():
                raise _AddRefused(
                    f"{flag} takes 'Name: value', not {value!r}",
                    short=f"{flag} takes 'Name: value'",
                )
            headers[key.strip()] = val.strip()
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if not rest:
        raise _AddRefused(ADD_USAGE, short=ADD_SHAPE)
    return name, env, headers, rest


def _add_line(text: str) -> str:
    """The field's check: the line as typed, or why it cannot be read."""
    s = str(text).strip()
    try:
        _read_add(s)
    except _AddRefused as e:
        raise ValueError(e.short) from None
    return s


def _add(app, raw: str, scope: str = "everywhere") -> None:
    """`/mcp add <name> [-e K=V]… [--header 'K: V']… [--] <command…|url>`."""
    t, R = app.t, render
    from yvsai.mcp import recipe

    try:
        name, env, headers, rest = _read_add(raw)
    except _AddRefused as e:
        R.error(str(e), t)
        if e.also:
            R.info(e.also, t)
        return
    if len(rest) == 1 and rest[0].lower().startswith(("http://", "https://")):
        plan = recipe.plan(rest[0], name=name)
    else:
        plan = recipe.plan_command(rest, name=name)
    if plan.error:
        R.error(plan.error, t)
        return
    r = plan.recipes[0]
    if r.kind == "stdio":
        if why := mcp_config.launcher_problem(r.command):
            R.error(f"{why}, so nothing would start", t)
            if len(rest) > 1 and (
                "://" in rest[1] or "/" in rest[1] or rest[1].startswith(".")
            ):
                R.info(
                    f"if {name} {rest[0]} is the name, a name is one word: "
                    f"/mcp add {name}-{rest[0]} …",
                    t,
                )
            return
    for slot, where, pairs in (
        (r.env, "env", env),
        (r.headers, "header", headers),
    ):
        for key, val in pairs.items():
            if recipe.kept_secret(key, val):
                r.needs.append(recipe.Need(name=key, secret=True, where=where))
                r.preset[key] = val
            else:
                slot[key] = val
    _install_recipes(app, [r], scope=scope)


def _paste(app, text: str | None = None, scope: str = "everywhere") -> None:
    """Take a JSON block from a server's documentation, verbatim."""
    t, R = app.t, render
    from yvsai.mcp import recipe

    if text is None:
        R.info(
            "paste the JSON block, then a blank line (Ctrl-C to cancel):", t
        )

        def _read() -> list[str]:
            out: list[str] = []
            while True:
                line = input("  ")
                if not line.strip() and out:
                    break
                out.append(line)
            return out

        try:
            # Detached for the same reason the key prompt is:
            # input() writes to the tty under a repaint, and pasted
            # text carries paste markers.
            lines = (
                app.screen.run_detached(_read)
                if getattr(app, "screen", None) is not None
                else _read()
            )
        except (EOFError, KeyboardInterrupt):
            R.info("cancelled", t)
            return
        text = "\n".join(prov_mod.strip_ansi(ln) for ln in (lines or []))
    plan = recipe.plan(text)
    if plan.error:
        R.error(plan.error, t)
        return
    _install_recipes(app, plan.recipes, scope=scope)


from yvsai.backend import providers as prov_mod


def _confirmed(app, what: str, why: str, no: str) -> bool:
    """Only an explicit yes installs; a timeout, a no and no screen at all are
    each a no, said out loud (`commands/skills.py` has the bug this shape was
    written against)."""
    t, R = app.t, render
    from yvsai.tools import permissions

    screen = getattr(app, "screen", None)
    if screen is None:
        R.info(f"{no} — no screen to ask on; run it in a terminal", t)
        return False
    if not permissions.approved(screen.ask_approval(what, why)):
        R.info(no, t)
        return False
    return True


def _ask_needs(app, r, given: dict[str, str]) -> dict[str, str] | None:
    """Ask the user for each value the server needs, after the yes and masked."""
    t, R = app.t, render
    from yvsai.ui.screen import CANCELLED

    for n in r.needs:
        if n.name in given or n.name in r.preset:
            continue
        label = f"{n.name} for {r.name}"
        label += " (secret)" if n.secret else ""
        label += "" if n.required else " — Enter skips"
        if n.description:
            label += f": {n.description[:80]}"
        answer = app.ask_secret(f"  {label}> ", label)
        if answer is CANCELLED:
            R.info(f"{r.name} not installed — cancelled", t)
            return None
        if answer is None and n.required:
            R.error(
                f"no prompt to ask for {n.name}; {r.name} not installed", t
            )
            return None
        if not answer:
            if n.required:
                R.error(f"{n.name} is required; {r.name} not installed", t)
                return None
            continue
        given[n.name] = str(answer)
    return given


def _install_recipes(
    app,
    recipes,
    given: dict[str, str] | None = None,
    scope: str = "everywhere",
) -> None:
    """One card per server, its values asked after the yes, and the install
    through `mcp/install.py`: downloaded, started, then saved."""
    t, R = app.t, render
    from yvsai.mcp import install as mcp_install

    for r in recipes:
        if why := mcp_install.launcher_missing(r):
            R.error(f"{r.name} cannot start on this machine: {why}", t)
            continue
        if mcp_install.taken(r.name, manager):
            R.error(
                f"a server named {r.name} is already set up — /mcp rm "
                f"{r.name} first, or give this one another name",
                t,
            )
            continue
        if not _confirmed(
            app,
            mcp_install.card(r, scope=scope),
            "install an MCP server, started at every start",
            no=f"{r.name} not installed",
        ):
            continue
        answers = _ask_needs(app, r, dict(given or {}))
        if answers is None:
            continue

        def token(label: str, name: str = r.name) -> str:
            from yvsai.ui.screen import CANCELLED

            R.info(f"{name} refused the connection without a token", t)
            answer = app.ask_secret(f"  {label}> ", label)
            return "" if answer is None or answer is CANCELLED else answer

        got = mcp_install.install_asking(
            r, answers, manager, token, scope=scope
        )
        if got.ok:
            R.ok(got.message, t)
        else:
            _install_failed(t, r.name, got.message)
        if got.sign_in:
            # Typed by the user, so signed in here and now; a
            # sign-in nobody finishes leaves it saved, and says the
            # command.
            _login(app, [r.name])
            if not manager.servers[r.name].connected:
                R.info(f"/mcp login {r.name} signs in later", t)
    app.refresh_mcp_tools()


def _install_failed(t, name: str, message: str) -> None:
    """A failed download carried up to 600 characters of npm's or docker's
    output, and a start that failed the server's stderr, both on the feed
    whole."""
    message = str(message or "")
    first = message.split("\n", 1)[0]
    if " did not start: " in first:
        livereload.server_failed(t, name, message.split(": ", 1)[1])
        return
    if first.startswith(f"{name}: the download failed"):
        head = f"{name}: the download failed"
    elif len(message) > 60 or "\n" in message:
        head = first.split(": ", 1)[0]
    else:
        render.result_row("Server", message, t, mark="✗")
        return
    render.result_row("Server", head, t, mark="✗", lines=message.splitlines())


def _needs(server) -> str:
    """What a refusal left `server` needing, with the command that gives it, or
    ""."""
    name = server.name
    state = getattr(server, "auth_state", "")
    if state == "sign_in":
        return f"needs signing in · /mcp login {name}"
    if state == "scope":
        return f"needs a sign-in that covers more · /mcp login {name}"
    if state == "token" and not server.connected:
        return f"refused its token · /mcp token {name}"
    return ""


def _save(app, *names: str) -> bool:
    """Write what changed, merged over the file as it is now; a file that does
    not parse is said, and left as it is."""
    try:
        manager.save(*names)
    except ValueError as e:
        render.error(str(e), app.t)
        return False
    return True


def _remove(app, rest: list[str]) -> None:
    t, R = app.t, render
    if not rest:
        R.error("usage: /mcp rm <name>", t)
        return
    name = rest[0]
    if name not in manager.servers:
        R.error(f"no server named {name!r}", t)
        return
    manager.stop(name)
    manager.servers.pop(name, None)
    _save(app, name)
    from yvsai.mcp import oauth

    if oauth.load_grant(name) is not None:
        oauth.forget(name)
    app.refresh_mcp_tools()
    R.ok(f"{name} removed", t)


def _is_switch(w: list[str]) -> bool:
    if w[:1] == ["mode"]:
        return len(w) == 2
    return (
        bool(w) and w[0] in ("on", "off", "enable", "disable") and len(w) == 3
    )


def _toggle(app, on: bool, rest: list[str]) -> None:
    t, R = app.t, render
    if not rest:
        R.error(f"usage: /mcp {'on' if on else 'off'} <name>", t)
        R.info(
            f"or:    /mcp {'on' if on else 'off'} <name> <tool>",
            t,
        )
        return
    name = rest[0]
    server = manager.servers.get(name)
    if server is None:
        R.error(f"no server named {name!r}", t)
        return
    # Two args → per-tool toggle; one arg → whole-server toggle.
    if len(rest) >= 2:
        tool = rest[1]
        was = tool not in server.spec.disabled_tools
        ok = (
            manager.disable_tool(name, tool)
            if not on
            else manager.enable_tool(name, tool)
        )
        if not ok:
            R.error(f"{name} has no tool named {tool!r}", t)
            return
        from yvsai.core import changes

        changes.changed(app, f"{name}/{tool}", was, on)
        app.refresh_mcp_tools()
        return
    server.spec.disabled = not on
    if not _save(app, name):
        return
    if on:
        err = manager.start(name)
        R.error(f"{name}: {err}", t) if err else R.ok(
            f"{name} on · {len(server.tools)} tools", t
        )
    else:
        manager.stop(name)
        R.ok(f"{name} off", t)
    app.refresh_mcp_tools()


def _reload(app) -> None:
    """Re-read mcp.json and restart only what changed."""
    t, R = app.t, render
    before = set(manager.servers)
    dirtied = manager.reload()
    after = set(manager.servers)
    added = sorted(after - before)
    removed = sorted(before - after)
    kept = sorted(after & before)
    to_start = sorted(n for n in set(dirtied) if n in after)
    relaunched = [n for n in to_start if n in before]
    failed = [(n, err) for n in to_start if (err := manager.start(n))]
    from yvsai.ui import fog

    fold = [
        f"{what}: {fog.names(got, 50)}"
        for what, got in (
            ("added", added),
            ("removed", removed),
            ("relaunched", relaunched),
        )
        if got
    ]
    R.result_row(
        "Reload",
        f"{len(kept)} unchanged · {len(added)} added · "
        f"{len(removed)} removed · {len(relaunched)} relaunched",
        t,
        mark="↻",
        lines=fold,
    )
    for name, err in failed:
        livereload.server_failed(t, name, err)
    app.refresh_mcp_tools()


def _start(app, rest: list[str]) -> None:
    t, R = app.t, render
    names = rest or [
        n for n, s in manager.servers.items() if not s.spec.disabled
    ]
    started, failed, tools = [], [], 0
    for name in names:
        err = manager.start(name)
        if err:
            failed.append((name, err))
        else:
            n = len(manager.servers[name].tools)
            tools += n
            started.append(f"{name} · {n} tool{'s' * (n != 1)}")
    if started or not failed:
        R.result_row(
            "Start",
            f"{len(started)} started · {tools} tools"
            + (f" · {len(failed)} did not start" if failed else ""),
            t,
            mark="⧫",
            lines=started,
        )
    for name, err in failed:
        livereload.server_failed(t, name, err)
    app.refresh_mcp_tools()


def _stop(app, rest: list[str]) -> None:
    t, R = app.t, render
    names = rest or list(manager.servers)
    for name in names:
        manager.stop(name)
    from yvsai.ui import fog

    R.result_row(
        "Stop",
        f"{len(names)} stopped · {fog.names(names, 3)}",
        t,
        mark="⧫",
        lines=names if len(names) > 3 else (),
    )
    app.refresh_mcp_tools()


def _tools(app, rest: list[str]) -> None:
    from yvsai.mcp.manager import MCPTool

    t, R = app.t, render
    all_tools = manager.all_tools()
    enabled = (
        [x for x in all_tools if x.server == rest[0]]
        if rest
        else list(all_tools)
    )
    # Also surface disabled tools for the same server, so the user can see
    # what is hidden and re-enable it. Server-level filtering applies here
    # too.
    disabled: list = []
    for s in manager.servers.values():
        if rest and s.name != rest[0]:
            continue
        disabled.extend(
            MCPTool(s.name, {"name": n}, manager)
            for n in s.spec.disabled_tools
        )
    if not enabled and not disabled:
        R.info("no tools — is the server connected? /mcp", t)
        return
    # One iterable, not two.
    widths = [len(x.name) for x in enabled]
    widths += [len(f"{x.server}__{x.raw_name}") for x in disabled]
    pad = max(widths, default=8) + 2
    for tool in sorted(enabled, key=lambda x: x.name):
        loaded = tool.name in manager.loaded
        mark = (
            f"[{t.ok}]{t.tool_glyph}[/]"
            if loaded
            else f"[{t.muted}]{HOLLOW}[/]"
        )
        _row(
            app,
            f"  {mark} [{t.accent}]{R.esc(tool.name):<{pad}}[/]"
            f"[{t.muted}]"
            f"{R.esc(_fit(tool.description, R.width() - pad - 4))}[/]",
        )
    for fake in sorted(disabled, key=lambda x: x.name):
        full = f"{fake.server}__{fake.raw_name}"
        _row(
            app,
            f"  [{t.muted}]×[/] [{t.muted}]{R.esc(full):<{pad}}[/]"
            f"[{t.muted}](disabled — /mcp on {fake.server} {fake.raw_name})[/]",
        )
    n = sum(1 for x in enabled if x.name in manager.loaded)
    _row(
        app,
        f"\n  [{t.muted}][{t.ok}]{t.tool_glyph}[/] loaded ({n})  "
        f"{HOLLOW} deferred ({len(enabled) - n})  "
        f"× disabled ({len(disabled)}) — /mcp on <server> <tool> re-enables[/]",
    )
    for s in manager.servers.values():
        for why in s.client.rejected if s.client else []:
            R.warn(f"{s.name}: {why}", t)


def _logs(app, rest: list[str]) -> None:
    t, R = app.t, render
    names = rest or list(manager.servers)
    printed = False
    for name in names:
        server = manager.servers.get(name)
        if server is None:
            continue
        lines = server.log()
        if not lines:
            continue
        printed = True
        R.console().print(f"\n  [{t.accent}]{R.esc(name)}[/]")
        for line in lines[-40:]:
            _row(app, f"  [{t.muted}]{R.esc(line[:200])}[/]")
    if not printed:
        R.info("nothing logged — servers write here when they complain", t)


def _token(app, rest: list[str]) -> None:
    """Store a secret and point the config at it by reference."""
    t, R = app.t, render
    if not rest:
        R.error("usage: /mcp token <name> [env-var]", t)
        R.info(
            "stores a secret in the keyring; mcp.json only gets a "
            "reference to it",
            t,
        )
        return
    from yvsai.backend import providers as prov

    name = rest[0]
    server = manager.servers.get(name)
    if server is None:
        R.error(f"no server named {name!r}", t)
        return
    # Same route as a provider key: the full-screen UI owns the terminal,
    # and a token pasted into it arrives wrapped in bracketed-paste
    # markers.
    secret = app.ask_secret(f"  token for {name}> ", f"token for {name}")
    if secret is None:
        R.warn("no prompt available for the token", t)
        return
    if not secret:
        R.info("cancelled — token unchanged", t)
        return
    var = rest[1] if len(rest) > 1 else ""
    key = mcp_config.secret_name(
        name, getattr(server.spec, "scope", "") or "everywhere", var
    )
    where = prov.secrets.set(key, secret)
    ref = "${secret:" + key + "}"
    if var:
        server.spec.env[var] = ref
        _hand_to_container(server.spec, var)
    elif server.spec.kind == "http":
        server.spec.token = ref
    else:
        R.error(
            f"which environment variable should hold it? "
            f"/mcp token {name} <ENV_VAR>",
            t,
        )
        return
    if not _save(app, name):
        return
    R.ok(f"stored in {where}; mcp.json references it as {ref}", t)
    err = manager.start(name)
    R.error(f"{name}: {err}", t) if err else R.ok(f"{name} reconnected", t)
    app.refresh_mcp_tools()


def _login(app, rest: list[str]) -> None:
    """Sign a remote in, in the user's browser (`mcp/login.py`)."""
    t, R = app.t, render
    if not rest:
        R.error("usage: /mcp login <name>", t)
        return
    from yvsai.mcp import login, oauth

    name = rest[0]
    try:
        p = login.plan(manager, name)
    except oauth.SignInError as e:
        R.error(f"{name}: {e}" if name in manager.servers else str(e), t)
        return
    _plan_rows(app, p)
    try:
        err = login.run(
            manager,
            p,
            open_browser=lambda link: _open_browser(app, link),
            paste=_paste_prompt(app),
            ask_client=lambda issuer, redirect: _ask_client(
                app, issuer, redirect
            ),
        )
    except oauth.SignInError as e:
        R.error(f"{name}: not signed in — {e}", t)
        return
    app.refresh_mcp_tools()
    server = manager.servers[name]
    if err:
        R.warn(f"signed in to {name}, and it did not start: {err}", t)
    elif server.spec.disabled:
        R.notice_row(
            "Server",
            f"{name} · signed in, and switched off",
            t,
            tail=f"/mcp on {name}",
            mark="⧫",
        )
    else:
        n = len(server.tools)
        R.notice_row(
            "Server",
            f"{name} · signed in until /mcp logout",
            t,
            tail=f"{n} tool{'s' * (n != 1)}",
            mark="⧫",
        )


def _plan_rows(app, p) -> None:
    """What a typed sign-in is about to do, a rail row a fact, as
    `/subscription` draws its own."""
    from urllib.parse import urlsplit

    from yvsai.mcp import login

    t, R = app.t, render
    R.notice_row("Sign in", f"{p.name} at {p.signs_in_at}", t, mark="◍")
    if p.client == "register":
        issuer = urlsplit(p.found.issuer).hostname or p.found.issuer
        R.notice_row("Client", f"registers at {issuer}", t)
    if p.scopes:
        names = login.scope_names(p.scopes)
        n = len(p.scopes)
        R.folded_row(
            "Scopes",
            ", ".join(names),
            list(p.scopes),
            t,
            tail=f"{n} scope{'s' * (n != 1)} ⋯",
        )


def _open_browser(app, link: str) -> bool:
    """The sign-in page, opened where a browser is here and named by its host;
    the link printed whole only where it has to be copied to another machine.
    """
    from urllib.parse import urlsplit

    from yvsai.mcp import oauth

    t, R = app.t, render
    host = urlsplit(link).hostname or "the sign-in page"
    opener = getattr(getattr(app, "screen", None), "open_link", None)
    if oauth.browser_here() and opener is not None and opener(link):
        R.notice_row(
            "Browser",
            f"{host} — finish signing in there",
            t,
            tail="Esc cancels",
            mark="⇢",
        )
        return True
    R.notice_row(
        "Browser",
        "none here — open this link where there is one, then paste the "
        "address it ended on",
        t,
        mark="⇢",
    )
    R.console().print(f"  {render.esc(link)}", soft_wrap=True, highlight=False)
    return False


def _paste_prompt(app):
    """The paste offered while the browser is open, on the in-app masked prompt
    that the callback can close; None where there is no screen, since a prompt
    that parks the terminal cannot be closed."""
    ask = getattr(getattr(app, "screen", None), "ask_secret", None)
    if ask is None:
        return None
    from yvsai.ui.screen import CANCELLED

    def paste(prompt, done):
        value = ask(prompt, done=done)
        if value is CANCELLED:
            return None
        if value is None:
            return "" if done.is_set() else None
        return value

    return paste


def _ask_client(app, issuer: str, redirect: str) -> tuple[str, str]:
    """A client for a server that registers nobody, asked of the user, at both
    doors."""
    from urllib.parse import urlsplit

    from yvsai.mcp import login, oauth

    t, R = app.t, render
    host = urlsplit(issuer).hostname or issuer
    R.notice_row(
        "Client",
        f"{host} needs a client id: register an app there, or give the "
        f"JSON file it made",
        t,
    )
    R.notice_row(
        "Return",
        "register this callback; a desktop app needs none",
        t,
    )
    R.console().print(
        f"  {render.esc(redirect)}", soft_wrap=True, highlight=False
    )
    cid = app.ask_secret(
        "  client id> ",
        f"client id for {host}, or the path to its JSON file",
    )
    if not isinstance(cid, str) or not cid.strip():
        return "", ""
    try:
        got = login.client_file(cid, issuer)
    except oauth.SignInError as e:
        R.error(f"not used — {e}", t)
        return "", ""
    if got is not None:
        R.notice_row("Client", f"read from the file, for {host}", t, mark="✓")
        return got
    secret = app.ask_secret(
        "  client secret> ", f"client secret for {host}, or Enter for none"
    )
    return cid.strip(), secret.strip() if isinstance(secret, str) else ""


def _logout(app, rest: list[str]) -> None:
    t, R = app.t, render
    if not rest:
        R.error("usage: /mcp logout <name>", t)
        return
    from yvsai.mcp import oauth

    name = rest[0]
    if name not in manager.servers:
        R.error(f"no server named {name!r}", t)
        return
    if oauth.load_grant(name) is None:
        R.info(f"{name} is not signed in", t)
        return
    oauth.forget(name)
    manager.stop(name)
    app.refresh_mcp_tools()
    R.ok(
        f"signed out of {name}: its tokens are gone from the keyring; "
        f"/mcp login {name} signs in again",
        t,
    )


def _hand_to_container(spec, var: str) -> None:
    from pathlib import Path

    if Path(spec.command).name != "docker" or spec.args[:1] != ["run"]:
        return
    args = spec.args
    for i, a in enumerate(args):
        if a in ("-e", "--env") and i + 1 < len(args):
            if args[i + 1].split("=", 1)[0] == var:
                return
        if a.startswith("--env=") and a[6:].split("=", 1)[0] == var:
            return
    spec.args = [args[0], "-e", var, *args[1:]]


def _mode(app, rest: list[str]) -> None:
    t, R = app.t, render
    st = manager.stats()
    if not rest:
        R.console().print(
            f"  [{t.accent}]{st['mode']}[/]  "
            f"[{t.muted}]{'deferring' if st['deferring'] else 'all loaded'}"
            f"[/]"
        )
        R.info(
            "auto   — load everything while it fits in "
            f"~{st['threshold']} tokens, defer past that",
            t,
        )
        R.info("direct — always put every tool in the prompt", t)
        R.info("search — always make the model ask for tools first", t)
        return
    want = rest[0].lower()
    if want not in ("auto", "direct", "search"):
        R.error("mcp mode must be auto, direct or search", t)
        return
    from yvsai.core import changes

    was = str(st["mode"])
    if was == want:
        changes.changed(app, "mcp_mode", was, want)
        return
    manager.mode = want
    app.settings["mcp_mode"] = want
    from yvsai.store import settings as store

    store.save_settings(app.settings)
    app.refresh_mcp_tools()
    changes.changed(
        app,
        "mcp_mode",
        was,
        want,
        meaning={
            "auto": "every MCP tool is loaded while they fit, deferred "
            "past that",
            "direct": "every MCP tool is always in the prompt",
            "search": "the model asks for an MCP tool before it has one",
        }[want],
    )
