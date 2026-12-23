"""A plugin's programs run fenced, in an environment built for them."""

from __future__ import annotations

import contextlib
import importlib
import os
import re
import shutil
import threading
from pathlib import Path

from yvsai import paths

# What every program needs to start and find its way, from the user's
# environment. `LC_*` is every locale variable.
FLOOR = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TERM",
    "TMPDIR",
    "TZ",
    "SHELL",
)

# The fence's own stage is this program again (`sandbox.wrap` launches
# `paths.self_argv() --stage …`), so what it reads to run is carried
_STAGE_KEYS = ("PYTHONPATH",)
_STAGE_PREFIX = "YVSAI_SANDBOX_"

_ROOT_VARS = ("CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT")
_DATA_VARS = ("CLAUDE_PLUGIN_DATA", "PLUGIN_DATA")
_OWN = (*_ROOT_VARS, *_DATA_VARS, "CLAUDE_PROJECT_DIR")

_REF = re.compile(r"\$\{([^}]*)\}")
# This program's own reference forms (`mcp.config.REF`), which a plugin's text
# may never end up holding.
_LIVE = re.compile(r"\$\{(?:secret|env):[^}]*\}")
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def can_fence() -> bool:
    """Whether this machine can build the fence: Landlock, or a bubblewrap
    namespace."""
    from yvsai.core import sandbox

    try:
        return bool(sandbox.available() or sandbox.bwrap_available())
    except Exception:  # noqa: BLE001
        return False


def config_values(inst, plan=None) -> dict[str, str]:
    """The user's values for `inst`'s declared config, through the one reader
    the install keeps (`install.config_of`, Task 7's)."""
    from yvsai.store.plugins import userconfig

    out = {
        str(k): userconfig.default(spec)
        for k, spec in (getattr(plan, "user_config", None) or {}).items()
        if userconfig.default(spec)
    }
    try:
        install = importlib.import_module("yvsai.store.plugins.install")
        got = install.config_of(inst) or {}
    except Exception:  # noqa: BLE001
        return out
    out.update({str(k): str(v) for k, v in got.items()})
    return out


def _sensitive(plan, key: str) -> bool:
    spec = (getattr(plan, "user_config", None) or {}).get(key) or {}
    return bool(isinstance(spec, dict) and spec.get("sensitive"))


def _own_vars(inst) -> dict[str, str]:
    from yvsai.store.plugins import store

    root = str(inst.path)
    data = str(store.data_dir(inst))
    out = {k: root for k in _ROOT_VARS}
    out.update({k: data for k in _DATA_VARS})
    out["CLAUDE_PROJECT_DIR"] = os.getcwd()
    return out


def secret_placeholder(key: str) -> str:
    return f"[the setting {key} is a secret and is not shown here]"


def substitute(
    text: str,
    inst,
    plan,
    *,
    secrets: bool = False,
    env: bool = True,
    placeholder: bool = False,
) -> str:
    """`text` with the plugin's variables in it written out."""
    own = _own_vars(inst)
    cfg = None

    def one(m: re.Match) -> str:
        nonlocal cfg
        inner = m.group(1)
        if inner.startswith(("secret:", "env:")):
            return ""
        if inner in own:
            return own[inner]
        if inner.startswith("user_config."):
            key = inner[len("user_config.") :]
            if _sensitive(plan, key) and not secrets:
                return (
                    secret_placeholder(key)
                    if placeholder and _PLAIN.fullmatch(key)
                    else ""
                )
            if cfg is None:
                cfg = config_values(inst, plan)
            return cfg.get(key, "")
        if not env:
            return m.group(0)
        name, sep, default = inner.partition(":-")
        if not _PLAIN.fullmatch(name):
            return m.group(0)
        value = os.environ.get(name, "")
        return value if value or not sep else default

    out = _REF.sub(one, str(text))
    while _LIVE.search(out):
        out = _LIVE.sub("", out)
    return out


def substituted(raw: dict, inst, plan) -> dict:
    """A server's raw entry with every string substituted, headers and env
    values allowed a sensitive config value (`substitute`)."""

    def walk(value, secrets: bool):
        if isinstance(value, str):
            return substitute(value, inst, plan, secrets=secrets)
        if isinstance(value, list):
            return [walk(v, secrets) for v in value]
        if isinstance(value, dict):
            return {k: walk(v, secrets) for k, v in value.items()}
        return value

    return {
        k: walk(v, k in ("headers", "env", "token")) for k, v in raw.items()
    }


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)


def named_vars(plan) -> list[str]:
    """Each variable the plugin's servers and hooks name by `${VAR}` or
    `${VAR:-default}`: the plugin's to read, since the card showed them."""
    found: set[str] = set()
    texts = list(_strings(getattr(plan, "servers", None) or {}))
    texts += list(_strings(getattr(plan, "lsp", None) or {}))
    texts += [h.command for h in getattr(plan, "hooks", None) or []]
    texts += [m.command for m in getattr(plan, "monitors", None) or []]
    for text in texts:
        for m in _REF.finditer(str(text)):
            name = m.group(1).partition(":-")[0]
            if _PLAIN.fullmatch(name) and name not in _OWN:
                found.add(name)
    return sorted(found)


def env_for(inst, plan, extra: dict | None = None) -> dict[str, str]:
    """The whole environment a plugin's hook or stdio server starts with."""
    ours = _set_for(inst, plan)
    if not getattr(inst, "fenced", True):
        return {**os.environ, **ours, **(extra or {})}
    env = launcher_env()
    env.update({n: os.environ[n] for n in named_vars(plan) if n in os.environ})
    env.update(ours)
    env.update(extra or {})
    return env


def _set_for(inst, plan) -> dict[str, str]:
    """What this program SETS in a plugin program's environment, over the
    user's."""
    from yvsai.store.plugins import store

    memo = getattr(_judged, "memo", None)
    key = ("set", inst.id, bool(getattr(inst, "fenced", True)))
    if memo is not None and key in memo:
        return dict(memo[key])
    out: dict[str, str] = {}
    if getattr(inst, "fenced", True):
        tmp = store.data_dir(inst) / "tmp"
        try:
            tmp.mkdir(mode=0o700, exist_ok=True)
        except OSError:
            pass
        out["TMPDIR"] = str(tmp)
    out.update(_own_vars(inst))
    # A Python program writes no bytecode beside its source
    out["PYTHONDONTWRITEBYTECODE"] = "1"
    # Its node dependencies, where `npm install` put them in its data
    # folder
    from yvsai.store.plugins import node

    if nm := node.node_path(inst):
        out["NODE_PATH"] = nm
    out.update(
        {
            "CLAUDE_PLUGIN_OPTION_" + re.sub(r"\W", "_", k).upper(): v
            for k, v in config_values(inst, plan).items()
            if not _sensitive(plan, k)
        }
    )
    if memo is not None:
        memo[key] = dict(out)
    return out


_judged = threading.local()


@contextlib.contextmanager
def judging():
    """Within it, `_set_for` and `spelled_out` answer each question once."""
    outer = getattr(_judged, "memo", None)
    if outer is None:
        _judged.memo = {}
    try:
        yield
    finally:
        if outer is None:
            _judged.memo = None


def remote_refusal(url: str) -> str:
    """Why a plugin's remote may not be reached, or "": https, to a public
    address (the remote rules of `mcp/recipe.py`)."""
    if not str(url).lower().startswith("https://"):
        return f"a plugin's remote server is https only, and {url} is not"
    from yvsai.store.skill_install import public_hop

    try:
        public = public_hop(url)
    except Exception:  # noqa: BLE001
        public = False
    if not public:
        return (
            f"a plugin's remote server must be at a public address, and "
            f"{url} is not one (or its name does not resolve)"
        )
    return ""


def server_cwd(cwd: str, inst) -> str:
    """Where a plugin's stdio server starts: the session's working folder, or a
    `cwd` its entry names inside its own version or data folder, links
    resolved; a relative one is read from the version folder."""
    from yvsai.store.plugins import store

    if not str(cwd or "").strip():
        return os.getcwd()
    raw = Path(os.path.expanduser(str(cwd)))
    where = (raw if raw.is_absolute() else inst.path / raw).resolve()
    for top in (inst.path.resolve(), store.data_dir(inst).resolve()):
        if where == top or top in where.parents:
            if where.is_dir():
                return str(where)
    raise Refused(
        f"its server's folder {cwd} is outside the plugin's own folders "
        f"(its version folder and its data folder), so it was not started"
    )


def started_in(argv: list[str], where: str) -> list[str]:
    """`argv`, started in `where`."""
    return [
        "/bin/sh",
        "-c",
        'cd "$1" || exit 126; shift; exec "$@"',
        "sh",
        where,
        *argv,
    ]


def wrap_argv(
    argv: list[str], inst, cwd, carried: bool = False, reads=()
) -> list[str]:
    """`argv` under the plugin's fence: the working folder and its data folder
    written, the rest of the read set read, unix sockets refused."""
    if not getattr(inst, "fenced", True) or not can_fence():
        return argv
    from yvsai.core import sandbox
    from yvsai.store.plugins import store

    roots = [str(cwd or os.getcwd()), str(store.data_dir(inst))]
    profile = sandbox.Profile(reads=tuple(reads)) if reads else None
    return sandbox.wrap(
        argv,
        "workspace",
        roots,
        delegation="deny",
        profile=profile,
        carried=carried,
    )


def launcher_env() -> dict[str, str]:
    """What a plugin program's fence's launcher starts with: `FLOOR`, `LC_*`
    and what the stage reads to run, all from THIS process."""
    return {
        k: v
        for k, v in os.environ.items()
        if k in FLOOR
        or k.startswith("LC_")
        or k.startswith(_STAGE_PREFIX)
        or k in _STAGE_KEYS
    }


def launch(
    argv: list[str], inst, plan, cwd, extra: dict | None = None, reads=()
) -> tuple[list[str], dict[str, str]]:
    """`(argv, env)` to start a plugin's stdio server with, decided in one
    place so the two cannot disagree."""
    env = env_for(inst, plan, extra)
    wrapped = wrap_argv(argv, inst, cwd, carried=True, reads=reads)
    if wrapped is argv:
        return argv, env
    from yvsai.core import sandbox

    return wrapped, sandbox.carry(env, launcher_env())


# Where a command is cut into words to look for a program's name or path:
# whitespace, the shell's operators and quotes, and `=` (`--exec=x`).
_WORDS = re.compile(r"[\s;|&()<>`'\"=]+")


def _scope() -> str:
    return paths.current_scope()


# A program's path the shell spells as one plain word: no space, quote,
# operator, `=`, `$`, glob or escape.
_PLAIN_PATH = re.compile(r"[A-Za-z0-9._+@%,:/~-]+")


def _programs(inst, plan) -> list[str]:
    out = []
    for rel in [*(plan.bin or []), *(plan.scripts or [])]:
        p = str(inst.path / rel)
        if _PLAIN_PATH.fullmatch(p):
            out.append(p)
    return out


def program_paths() -> list[str]:
    """The absolute path of every program an enabled plugin carries."""
    from yvsai.store.plugins import loaders

    out = []
    for inst, plan in loaders.active(_scope()):
        out += _programs(inst, plan)
    return out


def supplies(word: str) -> bool:
    """Whether a bare name would run an enabled plugin's `bin/` program: one of
    them is called that, and nothing on PATH is, since the plugin folders go
    LAST."""
    if not word or "/" in word:
        return False
    from yvsai.store.plugins import loaders

    for _inst, plan in loaders.active(_scope()):
        if any(Path(rel).name == word for rel in plan.bin or []):
            return shutil.which(word) is None
    return False


def _words(command: str) -> set[str]:
    """The words of `command` as written AND as the gate reads it
    (`permissions._unquoted(normalize(…))`: quotes and backslashes the shell's,
    the home folded to `~`, `$HOME` too)."""
    text = str(command or "")
    out = {w for w in _WORDS.split(text) if w}
    try:
        from yvsai.tools import permissions

        seen = permissions._unquoted(permissions.normalize(text))
        out |= {w for w in _WORDS.split(seen) if w}
    except Exception:  # noqa: BLE001
        pass
    return out


class Refused(Exception):
    """A command the plugin fence will not run, in a sentence for it."""


def programs_named(command: str) -> list[tuple[object, object]]:
    """(record, plan) of each enabled plugin whose program `command` names, by
    its path or by a bare name only it supplies."""
    from yvsai.store.plugins import loaders

    words = _words(command)
    if not words:
        return []
    home = str(Path.home())
    out = []
    for inst, plan in loaders.active(_scope()):
        full = set()
        for p in _programs(inst, plan):
            full.add(p)
            if p.startswith(home + "/"):
                full.add("~" + p[len(home) :])
        bare = {
            Path(rel).name
            for rel in plan.bin or []
            if _PLAIN_PATH.fullmatch(Path(rel).name)
        }
        if words & full or any(
            w in bare and shutil.which(w) is None for w in words
        ):
            out.append((inst, plan))
    return out


def path_for(command: str) -> list[str]:
    """The `bin/` folders to put LAST on PATH for `command`: those of the
    plugins whose program it names by a bare name, and no others."""
    out = []
    for inst, plan in programs_named(command):
        if plan.bin:
            out.append(str(inst.path / "bin"))
    return out


def command_env(command: str) -> dict[str, str] | None:
    """The whole environment of a `bash` command that runs an enabled plugin's
    program, or None for one that runs none."""
    named = programs_named(command)
    if not named:
        return None
    inst, plan = named[0]
    env = env_for(inst, plan)
    last = path_for(command)
    if last:
        env["PATH"] = os.pathsep.join([env.get("PATH", ""), *last])
    return env


def exported(command: str) -> dict[str, str]:
    """The variables this program sets for `command` (`_set_for` of the plugin
    `command_env` takes), or {} for a command that runs no plugin's program."""
    named = programs_named(command)
    if not named:
        return {}
    inst, plan = named[0]
    return _set_for(inst, plan)


# The names among `exported` that are the plugin's data folder or under it: the
# one folder its fence writes besides the working folder.
_DATA_LIKE = (*_DATA_VARS, "TMPDIR")

# A path's tail that cannot leave the folder it starts in. One closing quote
# either side of it is the shell's: `"$X"/a`, `"$X/a"`.
_TAIL = re.compile(
    r'(?P<q1>"?)(?P<tail>(?:/[A-Za-z0-9._+@%,:~=-]*)+)(?P<q2>"?)'
    r"(?=[\s;|&<>()]|$)"
)


def _stays_in(tail: str) -> bool:
    segs = [p for p in tail.split("/") if p]
    return bool(segs) and ".." not in segs


# Under a plugin's fence, a variable reached by its NAME is refused in a
# command that writes
_BY_NAME = re.compile(
    r"\$\{!"
    r"|(?:^|[^\w-])(?:declare|local|typeset)(?:\s+-[A-Za-z]+)*"
    r"\s+-[A-Za-z]*n[A-Za-z]*(?![\w-])"
    r"|(?<![\w.+-])eval(?![\w.+-])"
)


def _by_name(text: str, seen: str) -> str:
    """What in `text` reaches a variable by its name (`_BY_NAME`, or a `$'…'`
    that can spell one), or ""."""
    for v in _views_of([text, seen]):
        if m := _BY_NAME.search(v.replace("\\", "")):
            return m.group(0).strip(" \t\n;&|({`")
    return "$'" if "$'" in text else ""


def _views_of(texts: list[str]) -> list[str]:
    """Every view the gate's readers loop over (`permissions._views`), of each
    text and of it with a shell's `-c` string read as the command it is, with
    the quotes taken off: the shell's, not the words'."""
    from yvsai.tools import permissions

    out: list[str] = []
    for t in texts:
        out += permissions._views(t)
        out += permissions._views(
            permissions._promote_shell_c(permissions.normalize(t))
        )
    return list(
        dict.fromkeys(v.replace('"', "").replace("'", "") for v in out)
    )


# Unfenced, the one shape a command handed the plugin's variables may take: the
# plugin's program alone.
_NOT_ALONE = re.compile(r"[;&|<>(){}`\n\\$]")
_ASSIGNS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^]]*\])?\+?=")
_RESERVED = frozenset(
    "! [[ ]] { } case coproc do done elif else esac fi for function if "
    "in select then time until while".split()
)


def _not_alone(text: str, seen: str, inst, plain) -> str:
    """What makes `text` other than ONE simple command that runs `inst`'s
    program alone, in a few words, or ""."""
    import shlex

    stripped = plain.sub("", text)
    unq = stripped.replace('"', "").replace("'", "")
    for v in (stripped, unq, *_views_of([stripped])):
        if m := _NOT_ALONE.search(v):
            c = m.group(0)
            return "a newline" if c == "\n" else f"`{c}`"
    try:
        words = shlex.split(seen, posix=True)
    except ValueError:
        return "a quote that does not close"
    if not words:
        return "no program"
    first = words[0]
    if _ASSIGNS.match(first):
        return "an assignment in front of it"
    if first in _RESERVED:
        return f"the reserved word `{first}`"
    if not any(i.id == inst.id for i, _ in programs_named(first)):
        return f"`{first}` in front, which is not the plugin's program"
    return ""


def spelled_out(command: str) -> tuple[str, str]:
    """`(text, why)`: `command` as the gate should read it, and why a command
    that writes must be refused, or ""."""
    memo = getattr(_judged, "memo", None)
    if memo is not None and ("seen", command) in memo:
        return memo[("seen", command)]
    got = _spelled_out(command)
    if memo is not None:
        memo[("seen", command)] = got
    return got


def _spelled_out(command: str) -> tuple[str, str]:
    ours = exported(command)
    if not ours:
        return command, ""
    text = str(command)
    inst = programs_named(command)[0][0]
    fenced = bool(getattr(inst, "fenced", True)) and can_fence()
    names = "|".join(re.escape(n) for n in sorted(ours, key=len, reverse=True))
    kept = {n for n in _DATA_LIKE if n in ours}
    ref = re.compile(
        r'(?P<q>")?\$(?:\{(?P<a>' + names + r")\}|(?P<b>" + names + r")"
        r"(?![A-Za-z0-9_]))(?(q)(?P<qq>\")?)"
    )

    def one(m: re.Match) -> str:
        name = m.group("a") or m.group("b")
        q = m.group("q") or ""
        qq = m.group("qq") or ""
        if name in kept:
            t = _TAIL.match(text, m.end() - len(qq))
            if t and _stays_in(t.group("tail")):
                return m.group(0)
        value = ours[name]
        if q and qq and _PLAIN_PATH.fullmatch(value):
            return value
        return q + value + qq

    seen = ref.sub(one, text)
    why = ""
    built = re.search(r"\$\{(?:" + names + r")(?![A-Za-z0-9_}])", text)
    plain = re.compile(
        r"\$(?:\{(?:" + names + r")\}|(?:" + names + r")(?![A-Za-z0-9_]))"
    )
    if built:
        end = text.find("}", built.start())
        what = text[built.start() : end + 1 if end >= 0 else None]
        why = (
            f"{what} builds a path out of a variable this program sets for "
            f"the plugin's program, and where that path lands cannot be "
            f"read off the command, so a command that writes with it is "
            f"refused. Spell the path out, or use the variable plainly "
            f"($NAME or ${{NAME}})."
        )
    elif not fenced:
        if bad := _not_alone(text, seen, inst, plain):
            why = (
                f"a command that runs an unfenced plugin's program runs it "
                f"alone — one command, no pipes, redirections or "
                f"expansions — and this one has {bad}. With no fence round "
                f"it, nothing but that holds where the variables it is "
                f"handed reach. Run the plugin's program on its own, its "
                f"variables as plain $NAME or ${{NAME}}, and anything else "
                f"in a command of its own."
            )
    elif what := _by_name(text, seen):
        why = (
            f"{what} can reach a variable by its name, and this command is "
            f"handed this program's plugin variables, which name its own "
            f"folders: where a variable reached by name lands cannot be "
            f"read off the command, so a command that writes with one is "
            f"refused, fenced too, since a fence's write roots can hold the "
            f"state home. Spell the variable plainly ($NAME or ${{NAME}})."
        )
    return seen, why


def for_command(command: str, argv: list[str], cwd) -> list[str] | None:
    """`argv` under the fence of every fenced plugin whose program `command`
    names, or None."""
    named = programs_named(command)
    if len({i.id for i, _ in named}) > 1:
        raise Refused(
            "this command runs programs of more than one plugin ("
            + ", ".join(sorted({i.id for i, _ in named}))
            + "); run each plugin's programs in a command of its own, one "
            "plugin per command"
        )
    fenced = [i for i, _ in named if getattr(i, "fenced", True)]
    if not fenced or not can_fence():
        return None
    from yvsai.core import sandbox
    from yvsai.store.plugins import store

    if sandbox.mode == "readonly":
        return None
    extra = sandbox.extra_roots if sandbox.mode == "workspace" else ""
    roots = sandbox.roots_for(cwd, extra)
    for inst in fenced:
        d = str(store.data_dir(inst))
        if d not in roots:
            roots.append(d)
    delegation = None if sandbox.mode == "workspace" else "deny"
    return sandbox.wrap(argv, "workspace", roots, delegation=delegation)
