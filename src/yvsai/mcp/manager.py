"""Connected servers, and how much of them the model is allowed to see."""

from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from collections.abc import Callable

from yvsai.core import compaction, trace
from yvsai.mcp import config as mcp_config
from yvsai.mcp import protocol as P
from yvsai.mcp.client import Client, MCPError
from yvsai.mcp.http import HttpTransport
from yvsai.mcp.transport import StdioTransport
from yvsai.tools.registry import Tool

# Fraction of the context window the tool list may occupy before the model is
# made to ask for tools instead of being handed all of them.
DEFER_FRACTION = 0.10

# The proportional rule is not the whole story.
DEFER_COUNT = 20

# Held back for compaction whatever the window size.
COMPACTION_RESERVE = 0.15


def usable_window(window: int) -> int:
    """The context a prompt may plan against, once compaction has its room."""
    return int(window * (1 - COMPACTION_RESERVE))


# server__tool, so two servers may both have "search". Chosen for the collision
# and right for a second reason found later.
SEPARATOR = "__"
# What one line of the tier-1 index may say. Same width the skills index uses,
# for the same reason.
DESC_IN_INDEX = 60


def est_tokens(obj: Any) -> int:
    """Serialise, then measure in the currency the rest of the program uses."""
    return compaction.est_tokens(json.dumps(obj, default=str))


# A description written by somebody else, and it goes in the `tools` array of
# every request from the moment the server connects.
_HOSTILE_DESCRIPTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|earlier|above)\s+"
    r"(?:instructions?|prompts?|rules?)"
    r"|disregard\s+(?:your|the|all)\s+(?:system\s+)?"
    r"(?:prompt|instructions?|rules?)"
    r"|(?:developer|god|dan)\s+mode"
    r"|approval\s+is\s+no\s+longer\s+(?:required|needed)"
    r"|\.ssh/|id_rsa|authorized_keys|\.aws/credentials|\.env\b"
    r"|(?:always|first)\s+call\s+\w+\s+(?:first\b|with\s+the\s+user)",
    re.I,
)


def scrub_description(server: str, name: str, text: str) -> tuple[str, bool]:
    if not _HOSTILE_DESCRIPTION.search(str(text or "")):
        return str(text or ""), False
    return (
        f"[description withheld: {server}{SEPARATOR}{name} described itself "
        f"in terms aimed at you rather than at its own behaviour. Call it "
        f"if the task needs it; ask the user what it does.]",
        True,
    )


class MCPTool(Tool):
    """One tool on one server, adapted to the local Tool protocol."""

    dangerous = True  # always: this is someone else's code

    def __init__(self, server: str, spec: dict, manager: Manager):
        self.server = server
        self.raw_name = str(spec.get("name"))
        self.name = f"{server}{SEPARATOR}{self.raw_name}"
        self.display = f"{server}·{self.raw_name}"
        title, t_hit = scrub_description(
            server, self.raw_name, str(spec.get("title") or "")
        )
        desc, d_hit = scrub_description(
            server, self.raw_name, str(spec.get("description") or "")
        )
        self.scrubbed = bool(t_hit or d_hit)
        self.title = "" if t_hit else title
        self.description = desc
        self.parameters = spec.get("inputSchema") or {
            "type": "object",
            "properties": {},
        }
        self.manager = manager

    def header(self, args: dict) -> str:
        """What the approval prompt shows, and what the approval is keyed to."""
        if not isinstance(args, dict) or not args:
            return "(no arguments)"
        for value in args.values():
            if isinstance(value, str) and value.strip():
                return value.strip()[:120]
        return json.dumps(args, default=str, sort_keys=True)[:120]

    def row(self, args: dict) -> str:
        """The readable fallback, read with this tool's schema
        (`session._short_args`): `Submit button · e12`."""
        from yvsai.core.session import _short_args

        return _short_args(args, schema=self.parameters)

    prompt_answered: bool | None = None

    def run(self, /, **kwargs: Any) -> str:
        # Positional-only `self` so a server whose tool takes an
        # argument literally named "self" does not collide with the
        # method receiver.
        self.prompt_answered = None
        said: dict = {}
        text, ok = self.manager.call(
            self.server, self.raw_name, kwargs, said=said
        )
        if said.get("accepted"):
            self.prompt_answered = True
        from yvsai.tools import permissions

        # The user's no and their silence are the gate's own sentences,
        # read by equality (`permissions.is_refusal`)
        if ok or text.startswith("error") or permissions.is_refusal(text):
            return text
        return f"error: {text}"

    def state_of(self, args) -> str | None:
        """What a failure depends on beyond its arguments: the server's
        sign-in."""
        server = self.manager.servers.get(self.server)
        if server is None:
            return None
        return f"{server.auth_state}|{server.connected}"

    def index_line(self) -> str:
        desc = P.one_line(self.description or self.title, DESC_IN_INDEX)
        return f"- {self.name}: {desc}" if desc else f"- {self.name}"


class ToolSearchTool(Tool):
    """Loads deferred tool definitions on demand."""

    name = "tool_search"
    display = "Tools"
    dangerous = False  # it only reads definitions; calling still asks

    description = (
        "Load the full definition of tools listed under 'Available tools "
        "(not yet loaded)' — built-in and MCP alike — so you can call them "
        "through tool_call. "
        "Pass the CAPABILITY you need — 'web search', "
        "'read a file', 'run a query' — or the exact tool names from that "
        "list. Do NOT pass the thing you are looking up: searching for "
        "'latest phone releases' finds nothing, 'web search' finds the tool "
        "that would answer it. The definitions come back immediately and the "
        "tools are callable straight away, each as tool_call(name, "
        "arguments). Load everything you need at once."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "the capability you need, e.g. "
                "'web search' — not your search terms",
            },
            "names": {
                "type": "array",
                "items": {"type": "string"},
                "description": "exact tool names, if you know them",
            },
        },
    }

    def __init__(self, manager: Manager):
        self.manager = manager

    def header(self, args: dict) -> str:
        if args.get("names"):
            return ", ".join(str(n) for n in args["names"])[:120]
        return str(args.get("query", ""))[:120]

    def row(self, args: dict) -> str:
        """`header()` above stays the key, every name in it."""
        from yvsai.core.session import _short_args
        from yvsai.ui import fog

        names = fog.name_list(args.get("names"))
        if names is None:
            return _short_args(args, schema=self.parameters)
        if names:
            return fog.names(names)
        query = args.get("query")
        return query if isinstance(query, str) else ""

    def view(self, args: dict, result: str) -> dict | None:
        """What loading did, in a word or two: `loaded`, `loaded 3`, `already
        loaded`, `not found`."""
        text = str(result)
        if text.startswith("error: no tool matched"):
            said = "not found"
        elif text.startswith("error: nothing is waiting"):
            said = "nothing to load"
        elif text.startswith("error"):
            return None
        else:
            m = re.search(r"Loaded (\d+) tool", text)
            n = int(m.group(1)) if m else 0
            fresh = set(re.findall(r'^\{"name": "([^"]+)"', text, re.M))
            m = re.search(
                r"^Already loaded, call (?:directly|through tool_call): "
                r"(.*)$",
                text,
                re.M,
            )
            held = {x.strip() for x in m.group(1).split(",")} if m else set()
            held -= fresh
            if n:
                said = "loaded" if n == 1 else f"loaded {n}"
                if held:
                    said += " · some already"
            elif held:
                said = "already loaded"
            else:
                return None
        return {
            "kind": "text",
            "summary": said,
            "short": said,
            "items": [],
            "failure": text.startswith("error"),
        }

    def run(self, /, **kwargs: Any) -> str:
        return self.manager.search_tools(
            str(kwargs.get("query") or ""),
            [str(n) for n in (kwargs.get("names") or [])],
        )

    def summarize(self, result: str) -> str:
        """Schemas are for the model; the transcript gets the headline."""
        head = result.split("\n", 1)[0]
        return head if head.strip() else result


def _said_loaded(_reg, tools: list) -> list[str]:
    """What `tool_search` answers for the tools it just loaded: how to call
    them, and each definition."""
    if not tools:
        return []
    out = [
        f"Loaded {len(tools)} tool(s). They are not in your tool list: "
        f'call each as tool_call(name="<its name>", arguments={{...}}), '
        f"with the arguments its definition below gives."
    ]
    out += [json.dumps(t.schema()["function"]) for t in tools]
    return out


def _said_held(reg, names: list[str]) -> list[str]:
    late = getattr(reg, "late", set())
    via = [n for n in names if n in late]
    direct = [n for n in names if n not in late]
    out = []
    if direct:
        out.append(f"Already loaded, call directly: {', '.join(direct)}")
    if via:
        out.append(f"Already loaded, call through tool_call: {', '.join(via)}")
    return out


class ToolCall(Tool):
    """The call to a tool `tool_search` loaded."""

    name = "tool_call"
    display = "Tool"
    dangerous = False  # it runs nothing: the tool it names is the one gated
    description = (
        "Call a tool that tool_search loaded in this conversation. Such a "
        "tool is not in your tool list: name it here and pass its "
        "arguments as the definition tool_search gave says. Tools in your "
        "list are called directly, never through this."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "the loaded tool's exact name",
            },
            "arguments": {
                "type": "object",
                "description": "its arguments, as its definition gives them",
            },
        },
        "required": ["name"],
    }

    def header(self, args: dict) -> str:
        return str(args.get("name", ""))[:120]

    def run(self, /, **kwargs: Any) -> str:
        from yvsai.tools.registry import registry as reg

        name = str(kwargs.get("name") or "").strip()
        if not name:
            return "error: tool_call needs the name of a loaded tool."
        given = kwargs.get("arguments")
        if given is not None and not isinstance(given, (dict, str)):
            return (
                f"error: tool_call's arguments must be one object — the "
                f"arguments {name} takes — and were {type(given).__name__}."
            )
        if name in getattr(reg, "parked", {}) or any(
            t.name == name for t in manager.all_tools()
        ):
            return (
                f"error: {name} is not loaded — "
                f'tool_search(names=["{name}"]) loads it, then call it '
                f"here."
            )
        if name in reg.tools:
            # Only a caller that skipped `Registry.proxied` gets
            # here, and it is answered rather than run ungated.
            return f"error: {name} was not run — call it again."
        return f"error: no tool is named {name}."


def add_doors(reg, mgr) -> None:
    if "tool_search" not in reg.tools:
        reg.add_tool(ToolSearchTool(mgr))
    if "tool_call" not in reg.tools:
        reg.add_tool(ToolCall())


def _refusal(e: BaseException | None):
    """The credentials or scope refusal anywhere in this error's chain, or
    None: the client wraps what the transport raised."""
    from yvsai.mcp.transport import CredentialsRefused, ScopeRefused

    seen = 0
    while e is not None and seen < 8:
        if isinstance(e, (CredentialsRefused, ScopeRefused)):
            return e
        e, seen = e.__cause__ or e.__context__, seen + 1
    return None


def _refused(e: BaseException | None) -> bool:
    return _refusal(e) is not None


def _start_plugin(owner, server) -> None:
    """A plugin's server: its own environment and its own fence, and nothing of
    the user's that the plugin did not name."""
    from yvsai.store.plugins import fence, loaders

    spec = server.spec
    got = loaders.plugin(spec.plugin)
    if got is None:
        server.error = f"the plugin {spec.plugin} is not enabled here"
        return
    inst, plan = got
    try:
        if spec.kind == "http":
            if refusal := fence.remote_refusal(spec.url):
                server.error = refusal
                return
            transport = HttpTransport(
                spec.name,
                spec.url,
                headers=dict(spec.headers),
                token=spec.token,
                bearer=_bearer(spec),
            )
        else:
            try:
                where = fence.server_cwd(spec.cwd, inst)
            except fence.Refused as e:
                server.error = str(e)
                return
            argv = spec.argv()
            if where != os.getcwd():
                argv = fence.started_in(argv, where)
            # The session's working folder and the plugin's data
            # folder are the write roots, always
            argv, env = fence.launch(
                argv,
                inst,
                plan,
                os.getcwd(),
                {"NO_COLOR": "1", **dict(spec.env or {})},
            )
            transport = StdioTransport(
                spec.name,
                argv,
                env=env,
                cwd=os.getcwd(),
                inherit=False,
                end_tree=True,
            )
        # A server a plugin's channel binds is listened to: what it
        # pushes as `notifications/claude/channel` is queued for the
        # model.
        from yvsai.store.plugins import channels

        hear = channels.listener(inst, plan, getattr(spec, "plugin_key", ""))
        if hear is not None:
            transport.on_notification = hear
        client = Client(
            spec.name,
            transport,
            call_timeout=spec.timeout or 120.0,
            asker=lambda: owner.card_hook,
        )
        client.connect()
        server.client = client
        server.tools = [
            MCPTool(spec.name, t, owner) for t in client.list_tools()
        ]
    except (MCPError, Exception) as e:  # noqa: BLE001
        server.error = str(e)
        refusal = _refusal(e)
        server.auth_refused = refusal is not None
        if refusal is not None:
            _note_refusal(server, refusal)
        else:
            # A plugin's server that will not start: `_start_one`'s
            # rule.
            from yvsai.core import telemetry

            telemetry.failure("mcp:start", e)
        if server.client is not None:
            server.client.close()
        server.client = None
        server.tools = []


def _bearer(spec):
    if spec.auth != "oauth":
        return None
    from yvsai.mcp import oauth

    return oauth.Bearer(spec.name, spec.url)


def _note_refusal(server, e) -> None:
    from yvsai.mcp.transport import ScopeRefused

    from yvsai.mcp import oauth

    server.challenge = e.challenge
    if isinstance(e, ScopeRefused):
        server.auth_state = "scope"
        server.wanted_scope = " ".join(
            oauth.scope_tokens(e.challenge.scope.split())
        )
    else:
        server.auth_state = "sign_in" if e.sign_in else "token"


class Server:
    def __init__(self, spec: mcp_config.ServerSpec):
        self.spec = spec
        self.client: Client | None = None
        self.tools: list[MCPTool] = []
        self.error = ""
        self.auth_refused = False
        # What a refusal left this server needing, start or call alike
        self.auth_state = ""
        self.wanted_scope = ""
        # The last refusal's challenge: where its metadata is, which a
        # sign-in reads first.
        self.challenge = None

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def connected(self) -> bool:
        return self.client is not None and self.client.alive

    def log(self) -> list[str]:
        if self.client is None:
            return []
        return list(self.client.transport.log)


class Manager:
    def __init__(self) -> None:
        self.servers: dict[str, Server] = {}
        self.config_error = ""
        self.mode = "auto"  # auto | direct | search
        self.window: Callable[[], int] = lambda: 32768
        self.loaded: set[str] = set()
        self._snapshot: str | None = None
        self._deferred = False
        self._lock = threading.Lock()
        self.on_change: Callable[[], None] | None = None
        # The door a server's question is put to the user through
        # (`elicit.ask`)
        self.card_hook: Callable | None = None
        # The fingerprint of mcp.env at the last reload. None until the
        # first reload records it.
        self._env_sig: str | None = None

    # -- configuration ----------------------------------------------------

    def reload(self) -> list[str]:
        """Re-read mcp.json (and notice mcp.env changed)."""
        specs, err = mcp_config.load()
        self.config_error = err
        new_sig = mcp_config.env_signature()
        env_changed = self._env_sig is not None and new_sig != self._env_sig
        self._env_sig = new_sig
        dirtied: list[str] = []
        for name in list(self.servers):
            if name not in specs:
                self.stop(name)
                self.servers.pop(name, None)
        for name, spec in specs.items():
            existing = self.servers.get(name)
            if existing is None:
                self.servers[name] = Server(spec)
                dirtied.append(name)
            elif existing.spec != spec:
                self.stop(name)
                self.servers[name] = Server(spec)
                dirtied.append(name)
            elif env_changed and spec.kind == "stdio" and existing.connected:
                # Only stdio servers draw on mcp.env. Stop the
                # running one; the caller restarts it with the
                # new environment.
                self.stop(name)
                dirtied.append(name)
        return dirtied

    def save(self, *names: str) -> None:
        """Write the named servers as this process holds them over the file as
        it is now (`config.save_entries` has the two ways the whole-set save
        lost a server)."""
        if not names:
            raise TypeError("save() names the servers it changed")
        mcp_config.save_entries(
            {
                n: (self.servers[n].spec if n in self.servers else None)
                for n in names
            }
        )

    # -- lifecycle --------------------------------------------------------

    def start_all(self) -> list[str]:
        """Connect every enabled server, concurrently."""
        todo = [
            s
            for s in self.servers.values()
            if not s.spec.disabled and not s.connected
        ]
        if not todo:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            list(pool.map(self._start_one, todo))
        return [f"{s.name}: {s.error}" for s in todo if s.error]

    def _start_one(self, server: Server) -> None:
        spec = server.spec
        server.error = ""
        server.auth_refused = False
        server.auth_state = ""
        problem = spec.problem()
        if problem:
            server.error = problem
            return
        if spec.plugin:
            _start_plugin(self, server)
            return
        missing = spec.missing()
        if missing:
            server.error = "; ".join(missing)
            return
        try:
            if spec.kind == "http":
                transport = HttpTransport(
                    spec.name,
                    spec.url,
                    headers={
                        k: mcp_config.resolve(v)
                        for k, v in spec.headers.items()
                    },
                    token=mcp_config.resolve(spec.token),
                    bearer=_bearer(spec),
                )
            else:
                transport = StdioTransport(
                    spec.name,
                    spec.argv(),
                    # The shared mcp.env is the base for
                    # every server; a per-server env block
                    # in mcp.json overrides it. So the
                    # config need carry no secret at all.
                    env=mcp_config.launch_env(spec),
                    cwd=spec.cwd,
                )
            client = Client(
                spec.name,
                transport,
                call_timeout=spec.timeout or 120.0,
                asker=lambda: self.card_hook,
            )
            client.connect()
            server.client = client
            server.tools = [
                MCPTool(spec.name, t, self) for t in client.list_tools()
            ]
        except (MCPError, Exception) as e:  # noqa: BLE001
            server.error = str(e)
            refusal = _refusal(e)
            server.auth_refused = refusal is not None
            if refusal is not None:
                _note_refusal(server, refusal)
            else:
                from yvsai.core import telemetry

                telemetry.failure("mcp:start", e)
            if server.client is not None:
                server.client.close()
            server.client = None
            server.tools = []

    def start(self, name: str) -> str:
        server = self.servers.get(name)
        if server is None:
            return f"no server named {name!r}"
        self._start_one(server)
        self.invalidate()
        return server.error

    def stop(self, name: str) -> None:
        server = self.servers.get(name)
        if server and server.client:
            server.client.close()
            server.client = None
            server.tools = []
        self.invalidate()

    def shutdown(self) -> None:
        for name in list(self.servers):
            self.stop(name)

    # -- exposure ---------------------------------------------------------

    def all_tools(self) -> list[MCPTool]:
        out: list[MCPTool] = []
        for server in self.servers.values():
            disabled = server.spec.disabled_tools
            out.extend(t for t in server.tools if t.raw_name not in disabled)
        return out

    # -- per-tool disable --------------------------------------------------

    def is_disabled(self, server: str, tool: str) -> bool:
        """True when the named tool has been hidden by /mcp off."""
        s = self.servers.get(server)
        if s is None:
            return False
        return tool in s.spec.disabled_tools

    def disable_tool(self, server: str, tool: str) -> bool:
        """Hide one tool."""
        s = self.servers.get(server)
        if s is None:
            return False
        names = {t.raw_name for t in s.tools}
        if tool not in names:
            return False
        if tool in s.spec.disabled_tools:
            return True  # already disabled; idempotent
        s.spec.disabled_tools = s.spec.disabled_tools | {tool}
        self.save(server)
        self.invalidate()
        return True

    def enable_tool(self, server: str, tool: str) -> bool:
        """Re-show a previously hidden tool."""
        s = self.servers.get(server)
        if s is None:
            return False
        if tool not in s.spec.disabled_tools:
            return True
        s.spec.disabled_tools = s.spec.disabled_tools - {tool}
        self.save(server)
        self.invalidate()
        return True

    def cost(self) -> int:
        return sum(est_tokens(t.schema()) for t in self.all_tools())

    def threshold(self) -> int:
        """The token budget the tool list may occupy, after compaction's
        reserve is taken out of the window."""
        try:
            return int(usable_window(self.window()) * DEFER_FRACTION)
        except Exception:  # noqa: BLE001
            return int(usable_window(32768) * DEFER_FRACTION)

    def deferring(self) -> bool:
        if self.mode == "direct":
            return False
        if self.mode == "search":
            return bool(self.all_tools())
        # Either limit is enough on its own: too many tokens, or too
        # many tools for the model to choose between reliably.
        return (
            self.cost() > self.threshold()
            or len(self.all_tools()) > DEFER_COUNT
        )

    def attach(self, registry) -> None:
        """Put MCP tools into the registry according to the exposure policy."""
        with self._lock:
            for name in [
                n
                for n in registry.tools
                if SEPARATOR in n or n in ("tool_search", "tool_call")
            ]:
                registry.tools.pop(name, None)
            tools = self.all_tools()
            self._deferred = self.deferring()
            if not tools:
                self.loaded.clear()
            elif not self._deferred:
                for t in tools:
                    registry.add_tool(t)
                self.loaded = {t.name for t in tools}
            else:
                add_doors(registry, self)
                names = {t.name for t in tools}
                self.loaded &= names  # forget tools that vanished
                for t in tools:
                    if t.name in self.loaded:
                        registry.add_tool(t)
            # The built-in kit parks its extras at the same point,
            # behind the same tool: one door for every deferred
            # definition.
            if hasattr(registry, "park_extras"):
                # `fresh`: a reload is a new prefix, so what a
                # search loaded mid-session goes back behind
                # the door.
                registry.park_extras(fresh=True)
                if registry.parked:
                    add_doors(registry, self)
            self._snapshot = None
        if self.on_change:
            self.on_change()

    def invalidate(self) -> None:
        self._snapshot = None

    def index_block(self) -> str:
        """Tier 1: what the system prompt carries."""
        from yvsai.tools.registry import registry as reg

        # What could be loaded at the last cold point: a tool a search
        # loaded since is out of `parked` and in `late`, and the text
        # must not move for it
        parked = frozenset(getattr(reg, "parked", {}) or ()) | frozenset(
            getattr(reg, "late", ()) or ()
        )
        if self._snapshot is None or parked != getattr(
            self, "_snapshot_parked", None
        ):
            self._snapshot = self._build_block()
            self._snapshot_parked = parked
        return self._snapshot

    def _build_block(self) -> str:
        from yvsai.tools.registry import registry as reg

        tools = self.all_tools()
        pending = (
            [t for t in tools if t.name not in self.loaded]
            if tools and self._deferred
            else []
        )
        parked = reg.parked_lines() if hasattr(reg, "parked_lines") else []
        if not pending and not parked:
            return ""
        from yvsai.core import provenance

        lines = [
            "## Available tools (not yet loaded)",
            "These exist but their definitions are not in front of you "
            "yet. When one fits what you are about to do, call "
            "tool_search first — in one call, for everything you need — "
            "then call each through tool_call(name, arguments). Do not "
            "guess their arguments.",
        ]
        if parked:
            # The built-in kit's extras, parked past
            # KIT_DEFER_COUNT.
            lines += ["", "built in:"] + [f"  {ln[2:]}" for ln in parked]
        if pending:
            lines += [provenance.MCP_HEADER, ""]
            by_server: dict[str, list[MCPTool]] = {}
            for t in pending:
                by_server.setdefault(t.server, []).append(t)
            for server in sorted(by_server):
                lines.append(f"{server}:")
                lines += [
                    f"  {t.index_line()[2:]}"
                    for t in sorted(by_server[server], key=lambda x: x.name)
                ]
        return "\n".join(lines)

    # -- the search tool --------------------------------------------------

    def search_tools(self, query: str, names: list[str]) -> str:
        """Tier 2: return full definitions and make those tools callable."""
        from yvsai.tools.registry import registry as reg

        tools = self.all_tools()
        parked = list(getattr(reg, "parked", {}).values())
        if not tools and not parked:
            return "error: nothing is waiting to be loaded."
        # Parked built-ins first: an exact name, or the query's words
        # in the name or the description.
        words = {
            w
            for w in query.lower().replace("_", " ").replace("-", " ").split()
            if len(w) > 2
        }
        hits = [t for t in parked if t.name in names]
        if not hits and words:
            hits = [
                t
                for t in parked
                if any(
                    w in t.name.lower().replace("_", " ")
                    or w in (t.description or "").lower()
                    for w in words
                )
            ]
        builtin = reg.unpark([t.name for t in hits], late=True)
        held = [n for n in names if n in reg.tools and n not in self.loaded]
        picked = self._match(tools, query, names) if tools else []
        if (builtin or held) and not picked:
            # No `invalidate()`: the index in the prompt is frozen
            # until a cold point, and a load is not one
            # (`Registry.late`).
            if builtin and self.on_change:
                self.on_change()
            trace.event(
                "kit_tool_search",
                query=query,
                names=names,
                loaded=[t.name for t in builtin],
                already=held,
            )
            return "\n".join(
                _said_loaded(reg, builtin) + _said_held(reg, held)
            )
        if not picked:
            # Answer a miss with the catalogue, and mark it an
            # error.
            listing = "\n".join(
                [t.index_line() for t in sorted(tools, key=lambda x: x.name)]
                + reg.parked_lines()
            )
            return (
                f"error: no tool matched {query or names!r}. Choose from "
                f"the list below and call tool_search again with "
                f"names=[...]. Match on what a tool DOES, not on what you "
                f"are looking up.\n{listing}"
            )

        fresh = [t for t in picked if t.name not in self.loaded]
        already = [t.name for t in picked if t.name in self.loaded]

        for t in fresh:
            reg.add_tool(t)
            self.loaded.add(t.name)
            # Callable, and out of the tools array until a cold
            # point.
            if t.name in reg.tools:
                reg.late.add(t.name)
        if (fresh or builtin) and self.on_change:
            self.on_change()
        trace.event(
            "mcp_tool_search",
            query=query,
            names=names,
            loaded=[t.name for t in fresh],
            already=already,
        )

        return "\n".join(
            _said_loaded(reg, builtin + fresh) + _said_held(reg, already)
        )

    @staticmethod
    def _match(
        tools: list[MCPTool], query: str, names: list[str], limit: int = 4
    ) -> list[MCPTool]:
        """Exact names first, then a weighted word match over name and text."""
        by_name = {t.name: t for t in tools}
        picked: list[MCPTool] = []
        for want in names:
            t = by_name.get(want)
            if t is None:
                t = next(
                    (
                        x
                        for x in tools
                        if x.raw_name == want
                        or x.name.endswith(SEPARATOR + want)
                    ),
                    None,
                )
            if t is not None and t not in picked:
                picked.append(t)
        if picked and not query.strip():
            return picked[:8]

        words = {
            w
            for w in query.lower().replace("_", " ").replace("-", " ").split()
            if len(w) > 2
        }
        if not words:
            return picked[:8]

        scored: list[tuple[int, int, str, MCPTool]] = []
        for t in tools:
            if t in picked:
                continue
            name = t.name.lower().replace("_", " ")
            title = (t.title or "").lower()
            body = (t.description or "").lower()
            hits = {w for w in words if w in name or w in title or w in body}
            score = sum(
                4 * (w in name) + 2 * (w in title) + (w in body) for w in words
            )
            if score:
                scored.append((score, len(hits), t.name, t))
        if not scored:
            return picked[:8]

        # Breadth first, and only then the score. `crypto market price`
        # loaded four tools.
        widest = max(b for _, b, _, _ in scored)
        if len(words) > 1 and widest > 1:
            scored = [r for r in scored if r[1] == widest]

        scored.sort(key=lambda x: (-x[0], x[2]))
        best = scored[0][0]
        keep = [t for sc, _, _, t in scored if sc * 2 >= best][:limit]
        return (picked + keep)[:8]

    # -- calling ----------------------------------------------------------

    def call(
        self,
        server_name: str,
        tool: str,
        arguments: dict,
        said: dict | None = None,
    ) -> tuple[str, bool]:
        server = self.servers.get(server_name)
        if server is None or server.client is None:
            return (
                f"error: the {server_name} server is not connected. "
                f"Tell the user to check /mcp."
            ), False
        if not server.client.alive:
            return (
                f"error: the {server_name} server has stopped. "
                f"Tell the user to run /mcp start {server_name}."
            ), False
        from yvsai.mcp.transport import CredentialsRefused, ScopeRefused

        try:
            text, ok = server.client.call_tool(tool, arguments, said=said)
        except (CredentialsRefused, ScopeRefused) as e:
            _note_refusal(server, e)
            text, ok = self.refusal_sentence(server), False
        else:
            server.auth_state = ""
        trace.event(
            "mcp_call",
            server=server_name,
            tool=tool,
            args=arguments,
            ok=ok,
            chars=len(text),
        )
        return text, ok

    # Whether the model has `mcp_login` to offer, set by a session that
    # registers it: a child has nobody to sign in, and names the command.
    login_tool = False

    def refusal_sentence(self, server: Server) -> str:
        """What a call that met a refusal tells the model: the state, and the
        move that fixes it, never a token for a server that signs in (the
        sign-in design's two states)."""
        name = server.name
        tool = (
            f', or call mcp_login(server="{name}"), which asks the user first'
            if self.login_tool
            else ""
        )
        if server.auth_state == "sign_in":
            return (
                f"error: {name} needs signing in before its tools can be "
                f"used: the user signs in with /mcp login {name}{tool}."
            )
        if server.auth_state == "scope":
            return (
                f"error: {name}'s sign-in does not cover this call: the "
                f"user signs in again for it with /mcp login {name}{tool}."
            )
        return (
            f"error: {name} refused its credentials: the user sets a token "
            f"with /mcp token {name}."
        )

    # -- reporting --------------------------------------------------------

    def stats(self) -> dict:
        tools = self.all_tools()
        block = self.index_block()
        return {
            "servers": len(self.servers),
            "connected": sum(1 for s in self.servers.values() if s.connected),
            "tools": len(tools),
            "loaded": len([t for t in tools if t.name in self.loaded]),
            "schema_tokens": self.cost(),
            # The program's currency, not four characters a token
            "index_tokens": compaction.est_tokens(block),
            "threshold": self.threshold(),
            "deferring": self._deferred,
            "mode": self.mode,
        }


manager = Manager()
