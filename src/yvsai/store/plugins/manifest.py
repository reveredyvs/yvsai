"""One plugin folder, in any of its layouts, read into one `Plan`."""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import shlex
import stat
from dataclasses import dataclass, field
from pathlib import Path

from yvsai.store.skills import SKIP, is_script, scrubbed, unprintable

EVENTS_USED: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "PreCompact",
    "SessionEnd",
    "Notification",
    "PostToolUseFailure",
    "PostToolBatch",
    "SubagentStart",
    "SubagentStop",
    "PostCompact",
    "StopFailure",
    "PreModelSwitch",
    "PostModelSwitch",
    "Elicitation",
    "ElicitationResult",
    "UserPromptExpansion",
    "FileChanged",
    "ConfigChange",
    "InstructionsLoaded",
    "TaskCreated",
    "TaskCompleted",
    "PermissionRequest",
    "PreModelRequest",
    "PostModelRequest",
    "Interrupt",
)

IF_EVENTS = frozenset(
    {"PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest"}
)

HOOK_TIMEOUT = 600.0
PROMPT_TIMEOUT = 30.0
AGENT_TIMEOUT = 60.0
INTERRUPT_TIMEOUT = 1.0
_SHORT_EVENTS = frozenset(
    {"UserPromptSubmit", "PreModelSwitch", "PostModelSwitch"}
)

# The handler types read, and what each runs
HOOK_TYPES = ("command", "http", "mcp_tool", "prompt", "agent")

# `if`: exactly one permission rule, `Tool(pattern)` or a bare tool name.
_IF_RULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\(.*\))?", re.S)


def default_timeout(kind: str, event: str) -> float:
    """The wait a handler of `kind` on `event` is given when it names none, by
    the rule above."""
    if kind == "prompt":
        return PROMPT_TIMEOUT
    if kind == "agent":
        return AGENT_TIMEOUT
    if event == "Interrupt":
        return INTERRUPT_TIMEOUT
    if event in _SHORT_EVENTS:
        return PROMPT_TIMEOUT
    return HOOK_TIMEOUT


# The largest JSON file read: a manifest, a hooks file, an MCP file. Real ones
# are a few kilobytes; figma's, with its tool titles, is under 4.
MAX_JSON = 1_000_000

MAX_NAME = 64
# Plugin names (Global Constraints): kebab-case, which keeps `:`, `/`, `@` and
# every control character out by construction.
_PLUGIN_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
# A component's own name. Plainer than a path and with no `:`, since
# `<plugin>:<name>` is how it is addressed.
_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
# A userConfig key becomes an environment variable's name.
_CONFIG_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SHARED_SCHEMA = re.compile(
    r"https?://(?:www\.)?agent-plugins\.org/schemas/[^/\s]+"
    r"/plugin\.schema\.json"
)

# Caps for what the card draws.
_DESC_CHARS = 1_000
_SHORT_CHARS = 200
_VERSION_CHARS = 64
_SHOWN = 60
_LINE_CHARS = 300

# Manifest keys that describe a plugin and change nothing it does: read, shown
# or ignored, never counted as dropped.
_METADATA = frozenset(
    {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "displayName",
        "interface",
        "category",
        "tags",
        "logo",
        "icon",
        "documentationUrl",
        "supportUrl",
        "privacyPolicyUrl",
        "termsOfServiceUrl",
        "publisher",
    }
)
_READ_KEYS = frozenset(
    {
        "skills",
        "commands",
        "agents",
        "hooks",
        "mcpServers",
        "lspServers",
        "userConfig",
        "extensions",
        "workflows",
        "outputStyles",
        "monitors",
        "experimental",
        "dependencies",
        "defaultEnabled",
        "network",
        "channels",
        "onboardingSkill",
    }
)
# Components with no door here, by the manifest key that declares them.
_NOT_USED_KEYS = {
    "apps": "hosted apps",
}
# And by the file or folder that holds them. A plugin's own instructions file
# is not loaded: the project's instructions are the user's.
_NOT_USED_FILES = (
    (".app.json", "hosted apps"),
    ("CLAUDE.md", "a plugin's own instructions file"),
    ("AGENTS.md", "a plugin's own instructions file"),
)
# The folders whose presence makes a folder with no manifest a plugin.
_COMPONENT_DIRS = (
    "skills",
    "commands",
    "agents",
    "themes",
    "bin",
    "workflows",
    "output-styles",
)
_COMPONENT_FILES = (
    "hooks/hooks.json",
    ".mcp.json",
    "mcp.json",
    ".lsp.json",
    "monitors/monitors.json",
)

_LSP_KEYS = frozenset(
    {
        "command",
        "extensionToLanguage",
        "args",
        "transport",
        "env",
        "initializationOptions",
        "settings",
        "workspaceFolder",
        "startupTimeout",
        "shutdownTimeout",
        "requestTimeout",
        "restartOnCrash",
        "maxRestarts",
        "diagnostics",
    }
)
_LSP_MS = ("startupTimeout", "shutdownTimeout", "requestTimeout")
_LSP_SWITCHES = ("restartOnCrash", "diagnostics")
# An extension is a dot and a plain suffix; a language id is LSP's word.
_LSP_EXT = re.compile(r"\.[A-Za-z0-9_+-]{1,32}")
_LSP_LANG = re.compile(r"[A-Za-z0-9_.+-]{1,64}")

_MONITOR_KEYS = frozenset({"name", "command", "description", "when"})
_MONITOR_WHEN = re.compile(r"always|on-skill-invoke:[A-Za-z0-9_][\w.:/-]*")
_USER_CONFIG_REF = re.compile(r"\$\{\s*user_config\.")

_HOOK_FILE_KEYS = frozenset({"hooks", "description"})
_GROUP_KEYS = frozenset({"matcher", "hooks"})
_HANDLER_KEYS = frozenset(
    {
        "type",
        "command",
        "args",
        "timeout",
        "shell",
        "async",
        "asyncRewake",
        "powershell",
        "if",
        "onFailure",
        "statusMessage",
        # http
        "url",
        "headers",
        # mcp_tool
        "server",
        "tool",
        "input",
        # prompt and agent
        "prompt",
        "model",
    }
)


@dataclass
class Handler:
    """One hook handler: what runs on an event, its matcher a regex over the
    event's subject ("" matches every one)."""

    event: str  # the event's name as the plugin wrote it
    matcher: str = ""
    command: str | list[str] = ""
    shell: str = ""  # the handler's `shell` ("bash"); "" is sh
    timeout: float | None = None
    async_: bool = False
    type: str = "command"
    if_: str = ""  # the `if` rule, `Bash(git *)`
    on_failure: str = ""  # "" | "continue" | "block"
    status: str = ""  # `statusMessage`
    url: str = ""
    headers: dict = field(default_factory=dict)
    server: str = ""
    tool: str = ""
    input: dict = field(default_factory=dict)
    prompt: str = ""
    model: str = ""

    def __post_init__(self):
        # Wherever a handler is made, so no caller can build one that
        # waits not at all or for a NaN.
        t = self.timeout
        ok = isinstance(t, (int, float)) and not isinstance(t, bool)
        if not ok or not math.isfinite(t) or t <= 0:
            self.timeout = default_timeout(self.type, self.event)
        else:
            self.timeout = float(t)


@dataclass(frozen=True)
class Monitor:
    """One monitor: a command run as a background process for the session,
    whose new output the model is told (`core/monitors.py`)."""

    name: str
    command: str
    description: str
    when: str = "always"


@dataclass
class Plan:
    """Everything a plugin folder holds, read and not yet installed."""

    name: str
    version: str = ""
    description: str = ""
    author: str = ""
    layout: str = "bare"  # "agent-plugins" | "claude" | "codex" | "bare"
    root: Path = field(default_factory=Path)
    skills: list[tuple[str, Path]] = field(default_factory=list)
    commands: list[tuple[str, Path]] = field(default_factory=list)
    # A manifest's `commands` object map: by full name, the entry's own
    # fields. A command from a file of `commands/` or a path list has none.
    command_meta: dict[str, dict] = field(default_factory=dict)
    agents: list[tuple[str, Path]] = field(default_factory=list)
    themes: list[tuple[str, Path]] = field(default_factory=list)
    # A workflow script, by `<plugin>:<meta.name>`
    # (`plugins/workflows.py`).
    workflows: list[tuple[str, Path]] = field(default_factory=list)
    output_styles: list[tuple[str, Path]] = field(default_factory=list)
    monitors: list[Monitor] = field(default_factory=list)
    hooks: list[Handler] = field(default_factory=list)
    servers: dict[str, dict] = field(default_factory=dict)
    # Language servers by name, each config as written (`lsp_servers`).
    lsp: dict[str, dict] = field(default_factory=dict)
    bin: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    user_config: dict[str, dict] = field(default_factory=dict)
    unused: list[str] = field(default_factory=list)
    skipped_events: list[str] = field(default_factory=list)
    dropped_keys: list[str] = field(default_factory=list)
    unpinned: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # How it installs, read by `extras.py`. (name, marketplace or "",
    # version or "").
    dependencies: list[tuple[str, str, str]] = field(default_factory=list)
    default_enabled: bool = True
    network_hosts: list[str] = field(default_factory=list)
    channels: list[dict] = field(default_factory=list)
    bundles: dict[str, dict] = field(default_factory=dict)
    display_name: str = ""
    category: str = ""
    brand_color: str = ""
    logo: str = ""
    onboarding_skill: str = ""  # the skill's full name, `<plugin>:<name>`
    default_prompts: list[str] = field(default_factory=list)


def _show(value: object, n: int = _SHOWN) -> str:
    """A stranger's string, safe to put in one line of a card: control and
    format characters made `?`, cut at `n`, quoted."""
    text = scrubbed(str(value))
    if len(text) > n:
        text = text[: n - 1] + "…"
    return f'"{text}"'


def _line(text: str, n: int) -> str:
    """Display text: one line, scrubbed, capped."""
    text = scrubbed(" ".join(text.split()))
    return text if len(text) <= n else text[: n - 1] + "…"


def name_refusal(name: str) -> str:
    """Why `name` cannot name a plugin, or "" when it can."""
    if not isinstance(name, str) or not name:
        return "a plugin needs a name"
    if unprintable(name):
        return f"the plugin's name {_show(name)} holds a control character"
    if len(name) > MAX_NAME:
        return (
            f"the plugin's name is {len(name)} characters long; "
            f"the most is {MAX_NAME}"
        )
    if not _PLUGIN_NAME.fullmatch(name):
        return (
            f"the plugin's name {_show(name)} is not kebab-case: lowercase "
            "letters, digits and -, starting with a letter or a digit"
        )
    return ""


_SEPARATORS = frozenset({";", ";;", "&&", "||", "|", "&", "(", ")"})
_NPX = frozenset({"npx", "bunx", "pnpx"})
_EXACT = re.compile(r"v?\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?")
_PY_SPEC = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.\-\[\],]*)(==|@)(.+)")
_PY_VERSION = re.compile(r"[0-9][0-9A-Za-z.!+-]*")
_LATEST = re.compile(r":latest(?![\w.-])")
# The plugin's own folder by its variable, in its two whole spellings only:
# `${CLAUDE_PLUGIN_ROOT}/x.js` or `$PLUGIN_ROOT/x.js`.
_ROOT_VAR = re.compile(
    r"(?:\$\{(?:CLAUDE_)?PLUGIN_ROOT\}|\$(?:CLAUDE_)?PLUGIN_ROOT)(?:/|$)"
)
# A dependency list may be comma-separated, and a comma inside an extra's
# brackets (`pkg[a,b]==1`) is not a separator.
_COMMAS = re.compile(r",(?![^\[]*\])")


@dataclass(frozen=True)
class _Grammar:
    """What a launcher's options are, as far as this reader knows them: `flags`
    take no value, `values` take one, and `specs` take one that is a package it
    installs."""

    flags: frozenset
    values: frozenset = frozenset()
    specs: frozenset = frozenset()


def _set(words: str) -> frozenset:
    return frozenset(words.split())


_NPX_GRAMMAR = _Grammar(
    flags=_set(
        "-y --yes --no --no-install -q --quiet --ignore-existing "
        "--prefer-offline --prefer-online --offline --silent --bun"
    ),
    values=_set("-c --call"),
    specs=_set("-p --package"),
)
_UVX_GRAMMAR = _Grammar(
    flags=_set(
        "-q --quiet -v --verbose -n --no-cache --isolated --offline "
        "--refresh --no-config --no-progress --native-tls"
    ),
    values=_set("-p --python"),
    specs=_set("--from --with --with-editable --with-requirements"),
)
_PIPX_GRAMMAR = _Grammar(
    flags=_set(
        "-q --quiet -v --verbose --no-cache --system-site-packages "
        "--pypackages"
    ),
    values=_set("--python"),
    specs=_set("--spec"),
)
_DOCKER_GRAMMAR = _Grammar(
    flags=_set(
        "-i -t -it -ti -d --rm --init --privileged --interactive --tty "
        "--detach --read-only -P --publish-all --no-healthcheck -q --quiet "
        "--oom-kill-disable"
    ),
    values=_set(
        "-e --env --env-file -v --volume --mount -p --publish --name "
        "--network --net -w --workdir -u --user --entrypoint --platform -l "
        "--label --label-file --add-host --cpus -c --cpu-shares "
        "--cpuset-cpus -m --memory --memory-swap --pull --hostname -h "
        "--device --cap-add --cap-drop --security-opt --tmpfs --ulimit "
        "--restart --log-driver --log-opt --dns --dns-search --expose "
        "--gpus --ipc --pid --shm-size --runtime --stop-signal "
        "--stop-timeout --link --volumes-from --cgroupns --userns --uts "
        "--group-add --ip --ip6 --mac-address --health-cmd "
        "--health-interval --cidfile -a --attach"
    ),
)


# The options a program takes BEFORE its subcommand.
_UV_GLOBALS = _Grammar(
    flags=_set(
        "-q --quiet -v --verbose -n --no-cache --offline --no-progress "
        "--native-tls --no-config --preview"
    )
)
_PIPX_GLOBALS = _Grammar(flags=_set("-q --quiet -v --verbose"))
_NPM_GLOBALS = _Grammar(
    flags=_set("-s --silent -q --quiet -y --yes --no"),
    values=_set("--prefix -C --dir --cwd -w --workspace"),
)
# The subcommands of npm's family that fetch and run a package the way npx
# does, with npx's options.
_NPM_RUNNERS = {
    "npm": frozenset({"exec", "x"}),
    "pnpm": frozenset({"dlx"}),
    "yarn": frozenset({"dlx"}),
}
# A compose file names its images where this reader does not look.
_COMPOSE = frozenset({"docker-compose", "podman-compose"})


@dataclass
class _Parsed:
    specs: list[tuple[str, str]] = field(default_factory=list)
    positional: str | None = None
    at: int = -1  # where the positional word is
    unknown: bool = False


def _parse(args: list[str], g: _Grammar) -> _Parsed:
    """A launcher's options read up to the first word that is not one or to a
    separator."""
    out = _Parsed()
    i = 0
    while i < len(args):
        a = args[i]
        if a in _SEPARATORS:
            break
        if a == "--":
            if i + 1 < len(args) and args[i + 1] not in _SEPARATORS:
                out.positional, out.at = args[i + 1], i + 1
            break
        if not a.startswith("-") or a == "-":
            out.positional, out.at = a, i
            break
        opt, eq, value = a.partition("=")
        if eq and opt in g.specs:
            out.specs.append((opt, value))
            i += 1
        elif eq and opt in g.values:
            i += 1
        elif a in g.flags:
            i += 1
        elif a in g.specs or a in g.values:
            if i + 1 >= len(args) or args[i + 1] in _SEPARATORS:
                out.unknown = True
                break
            if a in g.specs:
                out.specs.append((a, args[i + 1]))
            i += 2
        else:
            out.unknown = True
            break
    return out


def _words(command: str) -> list[str]:
    """A command line cut the way a shell would cut it, near enough to find a
    launcher and its package: words, with `;`, `&&` and `|` their own."""
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return command.split()


def _dynamic(spec: str) -> bool:
    """Whether a word is made when the shell runs it past a leading spelling of
    the plugin's own folder."""
    m = _ROOT_VAR.match(spec)
    rest = spec[m.end() :] if m else spec
    return "$" in rest or "`" in rest


def _local(spec: str) -> bool:
    """A path, or the plugin's own folder by its variable: the plugin's bytes,
    pinned by the plugin's own pin."""
    if _dynamic(spec):
        return False
    return spec.startswith(("./", "../", "/")) or bool(_ROOT_VAR.match(spec))


def _npm_pinned(spec: str) -> bool:
    if _dynamic(spec):
        return False
    if _local(spec):
        return True
    # A scope's `@` is not a version: `@scope/pkg` names no version.
    body = spec[1:] if spec.startswith("@") else spec
    name, sep, version = body.rpartition("@")
    return bool(sep and name and _EXACT.fullmatch(version))


def _py_pinned(spec: str) -> bool:
    if _dynamic(spec):
        return False
    if _local(spec):
        return True
    m = _PY_SPEC.fullmatch(spec)
    if not m:
        return False
    op, version = m.group(2), m.group(3)
    if op == "@":
        return bool(_EXACT.fullmatch(version))
    return bool(_PY_VERSION.fullmatch(version))


def _image_pinned(image: str) -> bool:
    if "$" in image or "`" in image:
        return False  # a variable's tag or digest is whatever it holds
    if "@sha256:" in image:
        return True
    # The tag is after the last `/`: `host:5000/img` is a port and no tag.
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return False
    tag = last.rsplit(":", 1)[1]
    return bool(tag) and tag != "latest"


def _npx_unpinned(args: list[str]) -> bool:
    p = _parse(args, _NPX_GRAMMAR)
    if p.unknown:
        return True
    if p.specs:
        # `-p` names what is installed; the word after the options is
        # the command it provides, not a package.
        return not all(_npm_pinned(v) for _, v in p.specs)
    return p.positional is None or not _npm_pinned(p.positional)


def _uvx_unpinned(args: list[str], runs_a_package: bool = True) -> bool:
    """`uvx`'s options and package."""
    p = _parse(args, _UVX_GRAMMAR)
    if p.unknown:
        return True
    froms = not runs_a_package
    for opt, value in p.specs:
        if opt == "--with-requirements":
            return True  # a file of specifications this reader cannot see
        if opt == "--with-editable":
            if not _local(value):
                return True
            continue
        if opt == "--from":
            froms = True
        if not all(_py_pinned(v) for v in _COMMAS.split(value) if v):
            return True
    if froms:
        return False  # the word after the options is the entry point
    return p.positional is None or not _py_pinned(p.positional)


def _pipx_unpinned(args: list[str]) -> bool:
    p = _parse(args, _PIPX_GRAMMAR)
    if p.unknown:
        return True
    if p.specs:
        return not all(_py_pinned(v) for _, v in p.specs)
    return p.positional is None or not _py_pinned(p.positional)


def _after_globals(rest: list[str], g: _Grammar) -> list[str] | None:
    """The words from a program's subcommand on, past the global options `g`
    knows; None when an option it does not know stands before it."""
    p = _parse(rest, g)
    if p.unknown:
        return None
    return rest[p.at :] if p.positional is not None else []


def _docker_unpinned(rest: list[str]) -> bool | None:
    """Whether a `docker`/`podman` line runs an image with no version; None
    when it runs none (`docker ps`)."""
    if rest[:1] == ["compose"]:
        return True
    if rest[:1] == ["run"]:
        args = rest[1:]
    elif rest[:2] == ["container", "run"]:
        args = rest[2:]
    elif rest and rest[0].startswith("-"):
        # A global option before the subcommand: which one runs is not
        # known from here, so the line is named.
        return True
    else:
        return None
    p = _parse(args, _DOCKER_GRAMMAR)
    if p.unknown or p.positional is None:
        return True
    return not _image_pinned(p.positional)


def _unpinned(words: list[str], depth: int = 0) -> bool:
    """Whether a command runs a registry's package or image with no version."""
    for i, tok in enumerate(words):
        if depth < 2 and any(c.isspace() for c in tok):
            # `bash -c "npx -y pkg"`: the quoted command is a
            # command.
            if _unpinned(_words(tok), depth + 1):
                return True
        if _LATEST.search(tok):
            return True
        base = tok.rsplit("/", 1)[-1]
        rest = words[i + 1 :]
        if base in _NPX:
            if _npx_unpinned(rest):
                return True
        elif base == "uvx":
            if _uvx_unpinned(rest):
                return True
        elif base == "uv":
            sub = _after_globals(rest, _UV_GLOBALS)
            if sub is None:
                return True
            if sub[:2] == ["tool", "run"] and _uvx_unpinned(sub[2:]):
                return True
            if sub[:1] == ["run"] and _uvx_unpinned(sub[1:], False):
                return True
        elif base == "pipx":
            sub = _after_globals(rest, _PIPX_GLOBALS)
            if sub is None:
                return True
            if sub[:1] == ["run"] and _pipx_unpinned(sub[1:]):
                return True
        elif base in _NPM_RUNNERS:
            sub = _after_globals(rest, _NPM_GLOBALS)
            if sub is None:
                return True
            if sub[:1] and sub[0] in _NPM_RUNNERS[base]:
                if _npx_unpinned(sub[1:]):
                    return True
        elif base in _COMPOSE:
            return True
        elif base in ("docker", "podman"):
            if _docker_unpinned(rest):
                return True
    return False


class _Reader:
    """One read of one folder."""

    def __init__(self, root: Path, name_hint: str):
        self.given = root
        self.hint = name_hint
        self.root = root
        self.manifest: dict = {}
        self.manifest_label = ""
        self.plan = Plan(name="", root=root)
        self._unused: set[str] = set()
        self._skipped: set[str] = set()
        self._dropped: set[str] = set()

    # -- recording ------------------------------------------------------

    def problem(self, text: str) -> None:
        text = _line(text, 2 * _LINE_CHARS)
        if text not in self.plan.problems:
            self.plan.problems.append(text)

    def unused(self, text: str) -> None:
        self._unused.add(_line(text, _LINE_CHARS))

    def dropped(self, key: str) -> None:
        self._dropped.add(_line(key, _LINE_CHARS))

    def rel(self, p: Path) -> str:
        try:
            return p.relative_to(self.root).as_posix()
        except ValueError:
            return p.as_posix()

    # -- containment ----------------------------------------------------

    def contained(self, p: Path) -> Path | None:
        """`p` as the kernel resolves it, when that is inside the plugin; None
        when it leads out or cannot be resolved (a link loop)."""
        try:
            r = p.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if r == self.root or self.root in r.parents:
            return r
        return None

    def manifest_path(self, key: str, value: object) -> Path | None:
        """A path the manifest gives for `key`, checked before anything is read
        through it."""
        if not isinstance(value, str) or not value.strip():
            self.problem(f"the manifest's {key} holds a path that is not text")
            return None
        if unprintable(value):
            self.problem(
                f"the manifest's {key} path {_show(value)} holds a control "
                "character"
            )
            return None
        if (
            value.startswith(("/", "\\"))
            or os.path.isabs(value)
            or re.match(r"[A-Za-z]:", value)
        ):
            self.problem(
                f"the manifest's {key} path {_show(value)} is absolute; a "
                "plugin is read only inside its own folder"
            )
            return None
        norm = posixpath.normpath(value.replace("\\", "/"))
        if norm == ".." or norm.startswith("../"):
            self.problem(
                f"the manifest's {key} path {_show(value)} leaves the plugin "
                "folder"
            )
            return None
        p = self.root / norm if norm != "." else self.root
        if self.contained(p) is None:
            self.problem(
                f"the manifest's {key} path {_show(value)} leads out of the "
                "plugin folder through a link"
            )
            return None
        if not os.path.lexists(p):
            self.unused(f"the manifest's {key} path {_show(value)}: not there")
            return None
        return p

    def manifest_paths(self, key: str, value: object) -> list[Path]:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list):
            self.problem(
                f"the manifest's {key} is not a path or a list of paths"
            )
            return []
        out = []
        for v in value:
            p = self.manifest_path(key, v)
            if p is not None:
                out.append(p)
        return out

    def read_json(self, p: Path, label: str):
        """A JSON file inside the plugin, or None with the reason recorded."""
        r = self.contained(p)
        if r is None:
            self.problem(
                f"{label}: a link that leads out of the plugin folder"
            )
            return None
        try:
            fd = os.open(r, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            self.problem(f"{label}: could not be opened ({e.strerror})")
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                self.problem(f"{label}: not a regular file")
                return None
            if st.st_size > MAX_JSON:
                self.problem(
                    f"{label}: larger than {MAX_JSON:,} bytes, which no "
                    "plugin file of its kind is"
                )
                return None
            with os.fdopen(fd, "rb", closefd=False) as fh:
                raw = fh.read(MAX_JSON + 1)
        except OSError as e:
            self.problem(f"{label}: could not be read ({e.strerror})")
            return None
        finally:
            os.close(fd)
        if len(raw) > MAX_JSON:
            self.problem(f"{label}: larger than {MAX_JSON:,} bytes")
            return None
        try:
            text = raw.decode("utf-8").lstrip("﻿")
        except UnicodeDecodeError:
            self.problem(f"{label}: not UTF-8 text")
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            self.problem(f"{label}: does not parse as JSON (line {e.lineno})")
        except (ValueError, RecursionError):
            self.problem(f"{label}: does not parse as JSON")
        return None

    # -- the walk -------------------------------------------------------

    def walk(self) -> None:
        """Every entry in the folder, once: a link that leads out is refused
        wherever it sits and so is a name holding a control character, which
        the card would draw as a line of its own."""
        from yvsai.store.plugins import fetch as pf
        from yvsai.store.plugins.walk import tree

        cap = pf.MAX_ENTRIES
        seen = 0
        for dirpath, dirnames, filenames, links in tree(str(self.root)):
            dirnames.sort()
            for name in dirnames + sorted(filenames):
                seen += 1
                if cap is not None and seen > cap:
                    self.problem(
                        f"the plugin holds more than {cap:,} files and folders"
                    )
                    return
                bad_name = unprintable(name)
                link = name in links
                if not bad_name and not link:
                    continue
                full = os.path.join(dirpath, name)
                rel = self.rel(Path(full))
                if bad_name:
                    self.problem(
                        f"{_show(rel)}: a file name holding a control "
                        "character"
                    )
                if link and self.contained(Path(full)) is None:
                    self.problem(
                        f"{_show(rel)}: a link that leads out of the plugin "
                        "folder"
                    )

    # -- the manifest ---------------------------------------------------

    def find_manifest(self) -> bool:
        """The layout and its manifest, in the design's order."""
        shared = self.root / "plugin.json"
        if os.path.lexists(shared):
            data = self.read_json(shared, "plugin.json")
            if data is None:
                return True  # its problem is recorded
            if (
                isinstance(data, dict)
                and isinstance(data.get("$schema"), str)
                and _SHARED_SCHEMA.fullmatch(data["$schema"].strip())
            ):
                return self.take(data, "agent-plugins", "plugin.json")
        for layout, rel in (
            ("claude", ".claude-plugin/plugin.json"),
            ("codex", ".codex-plugin/plugin.json"),
        ):
            p = self.root / rel
            if os.path.lexists(p):
                data = self.read_json(p, rel)
                if data is None:
                    return True
                return self.take(data, layout, rel)
        self.plan.layout = "bare"
        if not any((self.root / d).is_dir() for d in _COMPONENT_DIRS) and (
            not any(os.path.lexists(self.root / f) for f in _COMPONENT_FILES)
        ):
            self.problem(
                "no plugin manifest and no component folder (skills/, "
                "commands/, agents/, hooks/, themes/, bin/, "
                "output-styles/, monitors/, workflows/, an MCP file or a "
                "language server file)"
            )
            return False
        return True

    def take(self, data, layout: str, label: str) -> bool:
        self.plan.layout = layout
        self.manifest_label = label
        if not isinstance(data, dict):
            self.problem(f"{label}: the manifest is not a JSON object")
            return True
        self.manifest = data
        return True

    def name(self) -> None:
        m = self.manifest
        if "name" in m:
            raw = m["name"]
            if not isinstance(raw, str):
                self.problem(f"{self.manifest_label}: the name is not text")
                self.plan.name = scrubbed(str(raw))[:MAX_NAME]
                return
            name = raw
        else:
            name = self.hint or self.root.name
        why = name_refusal(name)
        if why:
            label = self.manifest_label
            self.problem(f"{label}: {why}" if label else why)
            name = scrubbed(name)[:MAX_NAME]
        self.plan.name = name

    def metadata(self) -> None:
        m = self.manifest
        desc = m.get("description")
        self.plan.description = (
            _line(desc, _DESC_CHARS) if isinstance(desc, str) else ""
        )
        version = m.get("version")
        if isinstance(version, (str, int, float)) and not isinstance(
            version, bool
        ):
            self.plan.version = _line(str(version), _VERSION_CHARS)
        author = m.get("author")
        if isinstance(author, dict):
            author = author.get("name")
        elif isinstance(author, list):
            author = ", ".join(
                str(a.get("name") or "") if isinstance(a, dict) else str(a)
                for a in author
                if a
            )
        self.plan.author = (
            _line(author, _SHORT_CHARS) if isinstance(author, str) else ""
        )
        for key in m:
            if key in _METADATA or key in _READ_KEYS:
                continue
            if key in _NOT_USED_KEYS:
                self.unused(f"{key}: {_NOT_USED_KEYS[key]}, not used here")
            else:
                self.dropped(key)

    # -- components -----------------------------------------------------

    def component_name(self, kind: str, name: str, where: Path) -> bool:
        if len(name) <= MAX_NAME and _COMPONENT.fullmatch(name):
            return True
        self.problem(
            f"{_show(self.rel(where))}: the {kind} name {_show(name)} is not "
            "a plain name (letters, digits, _, . and -, at most "
            f"{MAX_NAME})"
        )
        return False

    def full(self, name: str) -> str:
        return f"{self.plan.name}:{name}"

    def skills(self) -> None:
        sources: list[tuple[Path, bool]] = []
        if (self.root / "skills").is_dir():
            sources.append((self.root / "skills", False))
        if "skills" in self.manifest:
            for p in self.manifest_paths("skills", self.manifest["skills"]):
                sources.append((p, True))
        found: dict[str, Path] = {}
        seen: set[Path] = set()
        # A folder reached twice is one skill, not a second one
        # clashing with itself.
        held: set[Path] = set()
        for src, named in sources:
            key = self.contained(src)
            if key is None or key in seen:
                continue
            seen.add(key)
            if not src.is_dir():
                self.unused(
                    f"{self.rel(src)}: a skills path that is not a folder"
                )
                continue
            if named and (src / "SKILL.md").exists():
                folders = [src]
            else:
                folders = list(self.skill_folders(src))
            for folder in folders:
                where = self.contained(folder)
                if where is None or where in held:
                    continue
                held.add(where)
                if not (folder / "SKILL.md").is_file():
                    self.problem(
                        f"{_show(self.rel(folder / 'SKILL.md'))}: not a "
                        "regular file"
                    )
                    continue
                if not self.component_name("skill", folder.name, folder):
                    continue
                full = self.full(folder.name)
                if full in found:
                    self.unused(
                        f"{self.rel(folder)}: a second skill named {full}, "
                        "not read"
                    )
                    continue
                found[full] = folder
        self.plan.skills = sorted(
            (n, f / "SKILL.md") for n, f in found.items()
        )
        scripts: set[str] = set()
        for folder in found.values():
            scripts.update(self.scripts_under(folder))
        self.plan.scripts = sorted(scripts)

    def skill_folders(self, top: Path):
        """Each skill under `top`, as the skills index walks for them: a
        SKILL.md ends the walk, so a bundle is one skill with its parts inside
        it, and a folder with none is a container walked through."""
        for dirpath, dirnames, filenames in os.walk(
            top, followlinks=False, onerror=lambda e: None
        ):
            if "SKILL.md" in filenames and Path(dirpath) != top:
                dirnames[:] = []
                yield Path(dirpath)
                continue
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP and not d.startswith(".")
            )

    def scripts_under(self, folder: Path) -> list[str]:
        """A skill's executable files, relative to the plugin: what runs when
        its body says to run it, and so part of what runs."""
        out = []
        for dirpath, dirnames, filenames in os.walk(
            folder, followlinks=False, onerror=lambda e: None
        ):
            dirnames.sort()
            for f in filenames:
                p = Path(dirpath) / f
                if self.contained(p) is None:
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                rel = self.rel(p)
                if is_script(rel, st.st_mode):
                    out.append(rel)
        return out

    def files(self, kind: str, key: str, folder: str, suffix: str):
        """(<plugin>:<stem>, path) for each file of a kind: the manifest's list
        where it gives one, which REPLACES the folder, else every `*suffix`
        directly in the folder."""
        if key and key in self.manifest:
            paths = self.manifest_paths(key, self.manifest[key])
        else:
            paths = (
                [self.root / folder] if (self.root / folder).is_dir() else []
            )
        chosen: list[Path] = []
        for p in paths:
            if p.is_dir():
                chosen.extend(
                    sorted(
                        q
                        for q in p.iterdir()
                        if q.name.endswith(suffix)
                        and not q.name.startswith(".")
                    )
                )
            else:
                chosen.append(p)
        found: dict[str, Path] = {}
        held: set[Path] = set()  # a folder and a file in it, named both
        for p in chosen:
            where = self.contained(p)
            if where is None or where in held:
                continue
            held.add(where)
            if not p.is_file():
                self.problem(f"{_show(self.rel(p))}: not a regular file")
                continue
            stem = (
                p.name[: -len(suffix)] if p.name.endswith(suffix) else p.stem
            )
            if not self.component_name(kind, stem, p):
                continue
            full = self.full(stem)
            if full in found:
                self.unused(
                    f"{self.rel(p)}: a second {kind} named {full}, not read"
                )
                continue
            found[full] = p
        return sorted(found.items())

    _COMMAND_TEXT = ("description", "argumentHint", "model")

    def command_map(self, value: dict) -> list[tuple[str, Path]]:
        """A key that is not a plain name, a value that is not an object, both
        or neither, a field that is not text, or `allowedTools` that is not a
        list of text is a problem."""
        out: dict[str, Path] = {}
        label = self.manifest_label or "the manifest"
        for key, entry in value.items():
            if not isinstance(entry, dict):
                self.problem(f"{label}: command {_show(key)} is not an object")
                continue
            here = self.root / ".claude-plugin"
            if not self.component_name("command", str(key), here):
                continue
            has_src, has_text = "source" in entry, "content" in entry
            if has_src == has_text:
                self.problem(
                    f"{label}: command {key} must set exactly one of source "
                    "or content"
                )
                continue
            bad = [
                k
                for k in self._COMMAND_TEXT
                if k in entry and not isinstance(entry[k], str)
            ]
            tools = entry.get("allowedTools")
            if tools is not None and not (
                isinstance(tools, list)
                and all(isinstance(t, str) for t in tools)
            ):
                bad.append("allowedTools")
            if has_text and not isinstance(entry["content"], str):
                bad.append("content")
            if bad:
                self.problem(
                    f"{label}: command {key}'s {', '.join(bad)} is not the "
                    "text it must be"
                )
                continue
            meta = {
                k: _line(entry[k], _LINE_CHARS)
                for k in self._COMMAND_TEXT
                if k in entry
            }
            if tools:
                meta["allowedTools"] = [_line(t, _SHOWN) for t in tools]
            full = self.full(str(key))
            if has_src:
                p = self.manifest_path(
                    f"commands {key} source", entry["source"]
                )
                if p is None:
                    continue
                if not p.is_file():
                    self.problem(f"{_show(self.rel(p))}: not a regular file")
                    continue
                out[full] = p
            else:
                meta["content"] = entry["content"]
                out[full] = self.root / (
                    self.manifest_label or ".claude-plugin/plugin.json"
                )
            self.plan.command_meta[full] = meta
        return sorted(out.items())

    def workflows(self) -> None:
        """`workflows/*.js`, or what the `workflows` key names in its place,
        each named by its `meta.name` where that is a plain name and by its
        file otherwise."""
        from yvsai.store.plugins import workflows as wf

        out: dict[str, Path] = {}
        for full, p in self.files("workflow", "workflows", "workflows", ".js"):
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    meta = wf.read_meta(f.read(wf.META_CHARS))
            except OSError:
                meta = None
            name = (meta or {}).get("name")
            if (
                isinstance(name, str)
                and len(name) <= MAX_NAME
                and _COMPONENT.fullmatch(name)
            ):
                full = self.full(name)
            if full in out:
                self.unused(
                    f"{self.rel(p)}: a second workflow named {full}, not read"
                )
                continue
            out[full] = p
        self.plan.workflows = sorted(out.items())

    def programs(self) -> None:
        """`bin/`'s programs, by name: what goes on the shell's PATH."""
        top = self.root / "bin"
        if not top.is_dir() or self.contained(top) is None:
            return
        out = []
        for p in sorted(top.iterdir()):
            if self.contained(p) is None:
                continue  # the walk has named it
            if p.is_file():
                out.append(f"bin/{p.name}")
        self.plan.bin = out

    # -- hooks ----------------------------------------------------------

    def hooks(self) -> None:
        tables: list[tuple[object, str]] = []
        seen: set[Path] = set()

        def from_file(p: Path) -> None:
            key = self.contained(p)
            if key is not None and key in seen:
                return
            if key is not None:
                seen.add(key)
            label = self.rel(p)
            data = self.read_json(p, label)
            if data is not None:
                tables.append((data, label))

        def from_value(value: object, label: str, key: str) -> None:
            if isinstance(value, dict):
                tables.append((value, label))
            else:
                for p in self.manifest_paths(key, value):
                    from_file(p)

        default = self.root / "hooks" / "hooks.json"
        if os.path.lexists(default):
            from_file(default)
        if "hooks" in self.manifest:
            from_value(self.manifest["hooks"], "the manifest's hooks", "hooks")
        ext = self.manifest.get("extensions")
        if "extensions" in self.manifest and not isinstance(ext, dict):
            self.dropped("extensions")
        elif isinstance(ext, dict):
            vendor = ext.get("com.openai")
            if isinstance(vendor, dict) and "hooks" in vendor:
                from_value(
                    vendor["hooks"],
                    "the manifest's extensions hooks",
                    "extensions hooks",
                )
        handlers: list[Handler] = []
        for data, label in tables:
            for h in self.handlers(data, label):
                if h not in handlers:
                    handlers.append(h)
        self.plan.hooks = handlers

    def handlers(self, data: object, label: str) -> list[Handler]:
        if not isinstance(data, dict):
            self.problem(f"{label}: the hooks are not an object")
            return []
        if "hooks" in data:
            table = data["hooks"]
            if not isinstance(table, dict):
                self.problem(f"{label}: its hooks are not an object")
                return []
            for k in data:
                if k not in _HOOK_FILE_KEYS:
                    self.dropped(f"hooks file key {k}")
        else:
            # The inline form, events at the top.
            table = {k: v for k, v in data.items() if k != "description"}
        out: list[Handler] = []
        for event, groups in table.items():
            if event not in EVENTS_USED:
                self._skipped.add(_line(str(event), _SHOWN))
                continue
            if not isinstance(groups, list):
                self.problem(f"{label}: {event} is not a list of hook groups")
                continue
            for group in groups:
                out.extend(self.group(group, event, label))
        return out

    def group(self, group: object, event: str, label: str) -> list[Handler]:
        if not isinstance(group, dict):
            self.problem(f"{label}: a {event} hook group is not an object")
            return []
        for k in group:
            if k not in _GROUP_KEYS:
                self.dropped(f"hooks.{event}.{k}")
        matcher = group.get("matcher", "")
        if not isinstance(matcher, str):
            self.problem(f"{label}: a {event} hook matcher is not text")
            return []
        if matcher.strip() == "*":
            matcher = ""
        try:
            re.compile(matcher)
        except (re.error, RecursionError, OverflowError):
            self.problem(
                f"{label}: the {event} hook matcher {_show(matcher)} is not "
                "a regular expression"
            )
            return []
        entries = group.get("hooks")
        if not isinstance(entries, list):
            self.problem(f"{label}: a {event} hook group has no list of hooks")
            return []
        out: list[Handler] = []
        for entry in entries:
            h = self.handler(entry, event, matcher, label)
            if h is not None:
                out.append(h)
        return out

    def handler(self, entry, event, matcher, label) -> Handler | None:
        if not isinstance(entry, dict):
            self.problem(f"{label}: a {event} hook is not an object")
            return None
        kind = entry.get("type", "command")
        if not isinstance(kind, str):
            self.problem(f"{label}: a {event} hook's type is not text")
            return None
        if kind not in HOOK_TYPES:
            self.unused(
                f"a {event} hook of type {_show(kind, 30)}: not run here"
            )
            return None
        for k in entry:
            if k not in _HANDLER_KEYS:
                self.dropped(f"hooks.{event}.{k}")
        common = self.handler_common(entry, event, label)
        if common is None:
            return None
        if kind == "command":
            return self.command_handler(entry, event, matcher, label, common)
        if kind == "http":
            url = entry.get("url")
            # An address the event is POSTed to. Only http and
            # https: a `file:` address would read this machine, not
            # send to one.
            if not isinstance(url, str) or not re.match(
                r"https?://[^\s/]+", url, re.I
            ):
                self.problem(
                    f"{label}: a {event} http hook has no http(s) address"
                )
                return None
            headers = entry.get("headers", {})
            if not isinstance(headers, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in headers.items()
            ):
                self.problem(
                    f"{label}: a {event} http hook's headers are not text"
                )
                return None
            return Handler(
                event=event,
                matcher=matcher,
                type="http",
                url=url.strip(),
                headers=dict(headers),
                **common,
            )
        if kind == "mcp_tool":
            server, tool = entry.get("server"), entry.get("tool")
            given = entry.get("input", {})
            if not (
                isinstance(server, str)
                and server.strip()
                and isinstance(tool, str)
                and tool.strip()
                and isinstance(given, dict)
            ):
                self.problem(
                    f"{label}: a {event} mcp_tool hook needs a server, a "
                    "tool and an object of input"
                )
                return None
            return Handler(
                event=event,
                matcher=matcher,
                type="mcp_tool",
                server=server.strip(),
                tool=tool.strip(),
                input=dict(given),
                **common,
            )
        # prompt and agent: text a model is asked, with the event's
        # JSON.
        prompt, model = entry.get("prompt"), entry.get("model", "")
        if not isinstance(prompt, str) or not prompt.strip():
            self.problem(f"{label}: a {event} {kind} hook has no prompt")
            return None
        if not isinstance(model, str):
            self.problem(f"{label}: a {event} {kind} hook's model is not text")
            return None
        return Handler(
            event=event,
            matcher=matcher,
            type=kind,
            prompt=prompt,
            model=model.strip(),
            **common,
        )

    def handler_common(self, entry, event, label) -> dict | None:
        """The fields every handler type reads: its timeout, whether it is
        waited for, `if`, `onFailure` and `statusMessage`."""
        rule = entry.get("if", "")
        if not isinstance(rule, str) or (
            rule.strip() and not _IF_RULE.fullmatch(rule.strip())
        ):
            self.problem(
                f"{label}: a {event} hook's `if` {_show(rule)} is not one "
                "permission rule, such as Bash(git *)"
            )
            return None
        fail = entry.get("onFailure", "")
        if fail not in ("", "continue", "block"):
            self.problem(
                f"{label}: a {event} hook's onFailure is {_show(fail, 30)}, "
                "not continue or block"
            )
            return None
        status = entry.get("statusMessage", "")
        if not isinstance(status, str):
            status = ""
        return {
            "timeout": entry.get("timeout"),
            "async_": entry.get("async") is True
            or entry.get("asyncRewake") is True,
            "if_": rule.strip(),
            "on_failure": fail,
            "status": _line(status, _SHORT_CHARS) if status else "",
        }

    def command_handler(self, entry, event, matcher, label, common):
        command = entry.get("command")
        args = entry.get("args")
        if args is not None:
            if not (
                isinstance(command, str)
                and command.strip()
                and isinstance(args, list)
                and all(isinstance(a, str) for a in args)
            ):
                self.problem(
                    f"{label}: a {event} hook's args are not a list of text "
                    "after one program"
                )
                return None
            command = [command, *args]
        ok = (isinstance(command, str) and command.strip()) or (
            isinstance(command, list)
            and command
            and all(isinstance(c, str) for c in command)
            and command[0].strip()
        )
        if not ok:
            self.problem(f"{label}: a {event} hook handler has no command")
            return None
        shell = entry.get("shell", "")
        if shell not in ("", "bash", "sh"):
            self.unused(
                f"a {event} hook run by {_show(shell, 30)}: not run here"
            )
            return None
        return Handler(
            event=event,
            matcher=matcher,
            command=list(command) if isinstance(command, list) else command,
            shell=shell,
            **common,
        )

    def own_servers(self) -> None:
        keep = []
        prefix = f"plugin:{self.plan.name}:"
        for h in self.plan.hooks:
            if h.type == "mcp_tool":
                key = h.server
                if key.startswith(prefix):
                    key = key[len(prefix) :]
                if key not in self.plan.servers:
                    self.unused(
                        f"a {h.event} hook calling {_show(h.server, 40)}, "
                        "which is not one of the plugin's own servers: not "
                        "run here"
                    )
                    continue
                h.server = key
            keep.append(h)
        self.plan.hooks = keep

    # -- servers --------------------------------------------------------

    def servers(self) -> None:
        # Each layout's own file first: the shared format's is
        # `mcp.json`, the others' `.mcp.json`. figma, expo and vercel
        # ship both with the same server
        names = (
            ("mcp.json", ".mcp.json")
            if self.plan.layout == "agent-plugins"
            else (".mcp.json", "mcp.json")
        )
        out: dict[str, dict] = {}
        seen: set[Path] = set()

        def from_file(p: Path) -> None:
            key = self.contained(p)
            if key is not None and key in seen:
                return
            if key is not None:
                seen.add(key)
            label = self.rel(p)
            data = self.read_json(p, label)
            if data is not None:
                out.update(self.server_table(data, label))

        for n in names:
            if os.path.lexists(self.root / n):
                from_file(self.root / n)
                break
        if "mcpServers" in self.manifest:
            from yvsai.store.plugins import extras

            # A bundle is a server of its own, never JSON to parse.
            value = extras.take_bundles(self, self.manifest["mcpServers"])
            if isinstance(value, dict):
                out.update(
                    self.server_table(
                        {"mcpServers": value}, "the manifest's mcpServers"
                    )
                )
            else:
                for p in self.manifest_paths("mcpServers", value):
                    from_file(p)
        out.update(getattr(self, "bundle_servers", {}))
        self.plan.servers = out

    def server_table(self, data: object, label: str) -> dict[str, dict]:
        if isinstance(data, dict) and "mcpServers" in data:
            table = data["mcpServers"]
        elif isinstance(data, dict):
            # The flat form, a server per key: github's file is
            # one.
            table = {
                k: v
                for k, v in data.items()
                if not k.startswith("$") and k != "description"
            }
        else:
            table = data
        if not isinstance(table, dict):
            self.problem(f"{label}: the servers are not an object")
            return {}
        out: dict[str, dict] = {}
        for key, spec in table.items():
            if not (len(key) <= MAX_NAME and _COMPONENT.fullmatch(key)):
                self.problem(
                    f"{label}: the server name {_show(key)} is not a plain "
                    "name (letters, digits, _, . and -)"
                )
                continue
            if not isinstance(spec, dict):
                self.problem(f"{label}: server {_show(key)} is not an object")
                continue
            out[key] = spec
        return out

    # -- language servers -----------------------------------------------

    def lsp_servers(self) -> None:
        """A file may hold the map itself or wrap it in `lspServers`."""
        out: dict[str, dict] = {}
        if os.path.lexists(self.root / ".lsp.json"):
            data = self.read_json(self.root / ".lsp.json", ".lsp.json")
            if data is not None:
                out.update(self.lsp_table(data, ".lsp.json"))
        if "lspServers" in self.manifest:
            value = self.manifest["lspServers"]
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict):
                    out.update(
                        self.lsp_table(item, "the manifest's lspServers")
                    )
                    continue
                p = self.manifest_path("lspServers", item)
                if p is None:
                    continue
                label = self.rel(p)
                data = self.read_json(p, label)
                if data is not None:
                    out.update(self.lsp_table(data, label))
        self.plan.lsp = out

    def lsp_table(self, data: object, label: str) -> dict[str, dict]:
        if isinstance(data, dict) and isinstance(data.get("lspServers"), dict):
            data = data["lspServers"]
        if not isinstance(data, dict):
            self.problem(f"{label}: the language servers are not an object")
            return {}
        out: dict[str, dict] = {}
        for key, spec in data.items():
            if key.startswith("$"):
                continue
            if not (len(key) <= MAX_NAME and _COMPONENT.fullmatch(key)):
                self.problem(
                    f"{label}: the language server name {_show(key)} is not "
                    "a plain name (letters, digits, _, . and -)"
                )
                continue
            if why := _lsp_refusal(spec):
                self.problem(f"{label}: language server {key}: {why}")
                continue
            out[key] = spec
        return out

    # -- monitors -------------------------------------------------------

    def monitors(self) -> None:
        """A key in the manifest REPLACES the default file, as the format says."""
        m = self.manifest
        exp = m.get("experimental")
        value: object = None
        label = ""
        if "experimental" in m and not isinstance(exp, dict):
            self.dropped("experimental")
        elif isinstance(exp, dict):
            for k in exp:
                if k != "monitors":
                    self.dropped(f"experimental.{k}")
            if "monitors" in exp:
                value, label = exp["monitors"], "experimental.monitors"
        if label == "" and "monitors" in m:
            value, label = m["monitors"], "monitors"
        if label:
            if isinstance(value, list):
                entries, where = value, f"the manifest's {label}"
            else:
                found = self.manifest_paths(label, value)
                if not found:
                    return
                where = self.rel(found[0])
                entries = self.read_json(found[0], where)
        else:
            default = self.root / "monitors" / "monitors.json"
            if not os.path.lexists(default):
                return
            where = self.rel(default)
            entries = self.read_json(default, where)
        if entries is None:
            return
        if isinstance(entries, dict) and isinstance(
            entries.get("monitors"), list
        ):
            entries = entries["monitors"]
        if not isinstance(entries, list):
            self.problem(f"{where}: the monitors are not a list")
            return
        out: dict[str, Monitor] = {}
        for entry in entries:
            mon = self.monitor(entry, where)
            if mon is None:
                continue
            if mon.name in out:
                self.unused(
                    f"{where}: a second monitor named {mon.name}, not read"
                )
                continue
            out[mon.name] = mon
        self.plan.monitors = sorted(out.values(), key=lambda x: x.name)

    def monitor(self, entry: object, where: str) -> Monitor | None:
        if not isinstance(entry, dict):
            self.problem(f"{where}: a monitor is not an object")
            return None
        for k in entry:
            if k not in _MONITOR_KEYS:
                self.problem(
                    f"{where}: a monitor has the key {_show(k, 30)}, which "
                    "a monitor does not take"
                )
                return None
        name = entry.get("name")
        if not isinstance(name, str) or not (
            len(name) <= MAX_NAME and _COMPONENT.fullmatch(name)
        ):
            self.problem(
                f"{where}: the monitor name {_show(name)} is not a plain "
                f"name (letters, digits, _, . and -, at most {MAX_NAME})"
            )
            return None
        command = entry.get("command")
        if not isinstance(command, str) or not command.strip():
            self.problem(f"{where}: monitor {name} has no command")
            return None
        if _USER_CONFIG_REF.search(command):
            self.problem(
                f"{where}: monitor {name}'s command names a "
                "${user_config.…} value, which a monitor's command may not: "
                "it runs through a shell that would read the value as code"
            )
            return None
        desc = entry.get("description")
        if not isinstance(desc, str) or not desc.strip():
            self.problem(f"{where}: monitor {name} has no description")
            return None
        when = entry.get("when", "always")
        if not isinstance(when, str) or not _MONITOR_WHEN.fullmatch(when):
            self.problem(
                f"{where}: monitor {name}'s when {_show(when, 60)} is not "
                '"always" or "on-skill-invoke:<skill>"'
            )
            return None
        return Monitor(
            name=name,
            command=command,
            description=_line(desc, _SHORT_CHARS),
            when=when,
        )

    # -- the rest -------------------------------------------------------

    def user_config(self) -> None:
        if "userConfig" not in self.manifest:
            return
        cfg = self.manifest["userConfig"]
        if not isinstance(cfg, dict):
            self.problem("the manifest's userConfig is not an object")
            return
        out: dict[str, dict] = {}
        for key, spec in cfg.items():
            if not _CONFIG_KEY.fullmatch(key):
                self.problem(
                    f"the manifest's userConfig key {_show(key)} is not a "
                    "variable name (letters, digits and _)"
                )
                continue
            if not isinstance(spec, dict):
                self.problem(
                    f"the manifest's userConfig {key} is not an object"
                )
                continue
            from yvsai.store.plugins import userconfig

            bad = userconfig.problems(key, spec)
            for why in bad:
                self.problem(f"the manifest's {why}")
            if bad:
                continue
            out[key] = spec
        self.plan.user_config = out

    def not_used(self) -> None:
        for rel, what in _NOT_USED_FILES:
            p = self.root / rel.rstrip("/")
            there = p.is_dir() if rel.endswith("/") else os.path.lexists(p)
            if there:
                self.unused(f"{rel}: {what}, not used here")

    def launchers(self) -> None:
        out: list[str] = []
        for h in self.plan.hooks:
            words = list(h.command) if isinstance(h.command, list) else None
            text = " ".join(words) if words is not None else h.command
            if _unpinned(words if words is not None else _words(h.command)):
                out.append(_line(f"hook {h.event}: {text}", _LINE_CHARS))
        for key, spec in self.plan.servers.items():
            command = spec.get("command")
            if not isinstance(command, str):
                continue  # a remote server launches nothing here
            args = spec.get("args")
            args = [
                str(a)
                for a in (args if isinstance(args, list) else [])
                if isinstance(a, (str, int, float))
            ]
            words = _words(command) + args
            if _unpinned(words):
                text = " ".join([command, *args])
                out.append(_line(f"server {key}: {text}", _LINE_CHARS))
        self.plan.unpinned = out

    def read(self) -> Plan:
        try:
            self.root = self.given.resolve()
        except (OSError, RuntimeError):
            self.root = self.given
        self.plan.root = self.root
        if not self.root.is_dir():
            self.plan.name = scrubbed(self.hint or self.given.name)[:MAX_NAME]
            self.problem(f"{_show(str(self.given))} is not a folder")
            return self.plan
        if not self.find_manifest():
            self.plan.name = scrubbed(self.hint or self.root.name)[:MAX_NAME]
            return self.plan
        self.name()
        self.metadata()
        self.walk()
        self.skills()
        if isinstance(self.manifest.get("commands"), dict):
            self.plan.commands = self.command_map(self.manifest["commands"])
        else:
            self.plan.commands = self.files(
                "command", "commands", "commands", ".md"
            )
        self.plan.agents = self.files("agent", "agents", "agents", ".md")
        self.plan.themes = self.files("theme", "", "themes", ".json")
        self.workflows()
        self.plan.output_styles = self.files(
            "output style", "outputStyles", "output-styles", ".md"
        )
        self.programs()
        self.hooks()
        self.servers()
        self.lsp_servers()
        self.own_servers()
        self.monitors()
        self.user_config()
        from yvsai.store.plugins import extras

        extras.read(self)
        self.not_used()
        self.launchers()
        return self.plan

    def finish(self) -> Plan:
        self.plan.unused = sorted(self._unused)
        self.plan.skipped_events = sorted(self._skipped)
        self.plan.dropped_keys = sorted(self._dropped)
        return self.plan


def _lsp_refusal(spec: object) -> str:
    """Why one language server config is not one, or ""."""
    if not isinstance(spec, dict):
        return "not an object"
    unknown = sorted(str(k) for k in spec if k not in _LSP_KEYS)
    if unknown:
        return "unknown key " + ", ".join(_show(k) for k in unknown)
    command = spec.get("command")
    if not isinstance(command, str) or not command.strip():
        return "command is missing or not text"
    if unprintable(command):
        return "command holds a control character"
    if " " in command and not command.startswith("/"):
        return (
            "command holds a space and is not an absolute path; its "
            "arguments go in args"
        )
    ext = spec.get("extensionToLanguage")
    if not isinstance(ext, dict) or not ext:
        return "extensionToLanguage is missing or empty"
    for k, v in ext.items():
        if not _LSP_EXT.fullmatch(str(k)) or not (
            isinstance(v, str) and _LSP_LANG.fullmatch(v)
        ):
            return (
                f"extensionToLanguage {_show(k)}: an extension is a dot and "
                "a suffix (.go), its language a plain id"
            )
    args = spec.get("args", [])
    if not isinstance(args, list) or not all(
        isinstance(a, str) and not unprintable(a) for a in args
    ):
        return "args is not a list of text"
    if spec.get("transport", "stdio") not in ("stdio", "socket"):
        return "transport is stdio or socket"
    env = spec.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env.items()
    ):
        return "env is not a map of names to text"
    folder = spec.get("workspaceFolder", "")
    if not isinstance(folder, str) or unprintable(folder):
        return "workspaceFolder is not text"
    for key in _LSP_MS:
        v = spec.get(key, 1)
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            return f"{key} is not a positive whole number of milliseconds"
    for key in _LSP_SWITCHES:
        if not isinstance(spec.get(key, True), bool):
            return f"{key} is not true or false"
    n = spec.get("maxRestarts", 0)
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        return "maxRestarts is not zero or more"
    return ""


def read_plugin(root: Path, name_hint: str = "") -> Plan:
    """The plan of the plugin folder at `root`."""
    reader = _Reader(Path(root), name_hint)
    try:
        reader.read()
    except Exception as e:  # noqa: BLE001
        reader.problem(
            f"the plugin could not be read ({type(e).__name__}); nothing in "
            "it was used"
        )
    return reader.finish()
