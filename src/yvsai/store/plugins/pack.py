"""One plugin, three readers. A folder made here has a root `plugin.json`
naming the shared Agent Plugins schema.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths
from yvsai.core import hooks as person_hooks
from yvsai.core import trace
from yvsai.core.dream import read as dream_read
from yvsai.mcp import config as mcp_config
from yvsai.store import agent_types
from yvsai.store.plugins import manifest as _m
from yvsai.store.plugins.manifest import Plan, name_refusal, read_plugin
from yvsai.store.skill_install import MAX_FILE, read_folder
from yvsai.store.skills import SkillIndex, is_script, unprintable

SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
VERSION = "0.1.0"
KINDS = ("skill", "agent", "server", "hook", "theme")

_EVENT = {
    "session_start": ("SessionStart", "startup"),
    "session_end": ("SessionEnd", ""),
    "turn_end": ("Stop", ""),
    "ask": ("Notification", ""),
    "approval": ("Notification", ""),
}


@dataclass
class Pick:
    """One of the user's own things, as `available` offers it and `pack` takes
    it."""

    kind: str  # "skill" | "agent" | "server" | "hook" | "theme"
    name: str


_KEY_PREFIX = re.compile(
    "(?:"
    + trace._SECRET_VALUE.pattern
    + r"|AIza[0-9A-Za-z_-]{30,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|gh[ousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{20,}"
    r"|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{16,}|hf_[A-Za-z0-9]{30,}"
    r"|xai-[A-Za-z0-9]{20,})"
)
# Words that make a name a secret's beyond the reader's own list
_MORE_WORDS = frozenset(
    {"auth", "pass", "pat", "cookie", "cookies", "authorization"}
)
# Query parameters that carry a credential by convention.
_QUERY_KEYS = frozenset(
    {"key", "apikey", "api_key", "token", "access_token", "auth", "secret"}
)
_PLACEHOLDER = re.compile(r"\$\{[^}]*\}")
_SCHEME = re.compile(r"(?i)^(bearer|basic|token)\s+")
_FLAG = re.compile(r"--?[A-Za-z][\w-]*")
_FLAG_VALUE = re.compile(r"(--?[A-Za-z][\w-]*=)(.*)", re.S)
_ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*=)(.*)", re.S)
_HEADER = re.compile(r"([A-Za-z][\w-]*:\s*)(.*)", re.S)
_PARAM = re.compile(r"(^|&)([^=&]+)=([^&]*)")
# An address in its parts: scheme, authority (userinfo@host), path, query,
# fragment. `_URL_IN` finds one inside a command line.
_URL = re.compile(
    r"([A-Za-z][A-Za-z0-9+.-]*://)([^/?#]*)([^?#]*)(\?[^#]*)?(#.*)?", re.S
)
_URL_IN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>`]+")
_HOST_PATH = re.compile(
    r"(?<![\w./:@%+-])((?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,}\.?(?::\d+)?/[^\s'\"<>`]*)"
)
_WEBHOOK_TEXT = re.compile(
    r"(?i)hooks\.slack\.com|discord(?:app)?\.com\.?/api/(?:v\d+/)?webhooks"
    r"|webhook\.office\.com|outlook\.office\.com\.?/webhook"
    r"|api\.telegram\.org\.?/bot"
)
# A slash as JSON or a shell may escape it, inside a value that is itself text:
# `https:\/\/host\/path` is an address all the same.
_ESCAPED_SLASH = re.compile(r"(?i)\\+/|\\u002f")
# What reads as an option name and not as a value, after a secret-named flag.
# Anything else there is the secret, a dash in front or not.
_OPTION = re.compile(r"--[a-z][a-z0-9-]*|-[a-zA-Z]")
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{20,}")
_KINDS = (re.compile("[a-z]"), re.compile("[A-Z]"), re.compile("[0-9]"))


def _secret_named(name: str) -> bool:
    if dream_read._secret_name(name):
        return True
    return bool(set(dream_read._segments(name)) & _MORE_WORDS)


def _prefixed(text: str) -> bool:
    return bool(_KEY_PREFIX.search(text))


def _value_shaped(text: str) -> bool:
    """A value that looks like a key by itself: a known prefix, or anything the
    memory pass's redaction would take out."""
    return _prefixed(text) or dream_read.redact(text) != text


def _literal(text: str) -> str:
    """What is left of `text` once every `${…}` is taken out."""
    return _PLACEHOLDER.sub("", text).strip()


def _opaque(text: str) -> bool:
    """A long run of letters and digits that is no word: a token in a path or a
    fragment, where nothing names it."""
    if not _OPAQUE.fullmatch(text):
        return False
    return any(
        sum(bool(k.search(piece)) for k in _KINDS) >= 2
        for piece in re.split(r"[-_]", text)
    )


def _part_shaped(text: str) -> bool:
    return _value_shaped(text) or _opaque(text)


# A commit or a digest pinned at the end of a path segment: `repo@<sha>`, the
# way a git source names its revision. A pin, not a key.
_PIN = re.compile(r"@(?:[0-9a-f]{40}|[0-9a-f]{64})")


def _secret_part(text: str) -> bool:
    lit = _literal(text)
    if lit and (m := _PIN.search(lit)) and m.end() == len(lit):
        lit = lit[: m.start()]
    return bool(lit) and _part_shaped(lit)


def _named_param(name: str) -> bool:
    return _secret_named(name) or name.lower() in _QUERY_KEYS


def _url_holds_key(url: str) -> bool:
    """An address read part by part: any userinfo at all (a token is a user
    name as often as a password), a path segment or a fragment that looks like
    a key."""
    if _prefixed(_PLACEHOLDER.sub("", url)):
        return True
    m = _URL.fullmatch(url)
    if m is None:
        return False
    _, authority, path, query, frag = m.groups()
    userinfo, at, _ = authority.rpartition("@")
    if at and _literal(userinfo):
        return True
    if any(_secret_part(seg) for seg in path.split("/")):
        return True
    for part in ((query or "")[1:], (frag or "")[1:]):
        for p in _PARAM.finditer(part):
            lit = _literal(p.group(3))
            if lit and (_named_param(p.group(2)) or _part_shaped(lit)):
                return True
        if _secret_part(_PARAM.sub("", part).strip("&")):
            return True
    return False


def _unescaped(text: str) -> str:
    return _ESCAPED_SLASH.sub("/", text)


def _names_webhook(text: str) -> bool:
    return bool(_WEBHOOK_TEXT.search(_unescaped(text)))


def _urls_in(text: str) -> list[str]:
    """Every address in `text`, one written with no scheme read as https,
    escaped slashes read as slashes."""
    text = _unescaped(text)
    return _URL_IN.findall(text) + [
        "https://" + u for u in _HOST_PATH.findall(text)
    ]


def _webhook(url: str) -> bool:
    """An address that is itself the credential: whoever holds a chat service's
    incoming-webhook address can post as it."""
    m = _URL.fullmatch(url)
    if m is None:
        return False
    host = m.group(2).rpartition("@")[2].rsplit(":", 1)[0]
    host, path = host.lower().rstrip("."), m.group(3)
    discord = host in ("discord.com", "discordapp.com") or host.endswith(
        (".discord.com", ".discordapp.com")
    )
    return (
        host == "hooks.slack.com"
        or (discord and bool(re.match(r"/api/(?:v\d+/)?webhooks\b", path)))
        or (host == "outlook.office.com" and path.startswith("/webhook"))
        or host.endswith(".webhook.office.com")
        or (host == "api.telegram.org" and path.startswith("/bot"))
    )


def _words_hold_key(words: list[str]) -> bool:
    """A command's words, read the way a server's arguments are."""
    after = False
    for w in words:
        literal = _literal(w)
        # The word after a secret-named flag is its value, unless it is
        # an option name of its own
        if after:
            after = False
            if not _OPTION.fullmatch(w):
                if literal:
                    return True
                continue
        if _prefixed(w):
            return True
        for form in (_FLAG_VALUE, _ASSIGN, _HEADER):
            m = form.fullmatch(w)
            if m:
                label = m.group(1).rstrip("=: \t").lstrip("-")
                rest = _SCHEME.sub("", _PLACEHOLDER.sub("", m.group(2)))
                if _secret_named(label) and rest.strip():
                    return True
                break
        else:
            if _FLAG.fullmatch(w) and _secret_named(w.lstrip("-")):
                after = True
    return False


def _command_why(command: str) -> str:
    """Why a hook's command may not travel, or ""."""
    if _names_webhook(command):
        return "it posts to a webhook address, which is a key itself"
    for url in _urls_in(command):
        if _webhook(url):
            return "it posts to a webhook address, which is a key itself"
        if _url_holds_key(url):
            return "an address in its command looks like it holds a key"
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    if _words_hold_key(words) or _prefixed(command):
        return "its command looks like it holds a key"
    return ""


def _text_holds_key(data: bytes) -> bool:
    """A copied file, read for key prefixes and webhook hosts only: prose and
    scripts are full of `token:` and `key =` that are nobody's credential, and
    a webhook address is one whatever surrounds it."""
    text = data.decode("utf-8", errors="ignore")
    return _prefixed(text) or _names_webhook(text)


def _strings(value):
    """Every string in a decoded value, keys included, however deep."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _server_holds_key(spec: dict) -> bool:
    for s in _strings(spec):
        text = _unescaped(_PLACEHOLDER.sub("", s))
        if _prefixed(text) or _names_webhook(text):
            return True
        if any(_webhook(u) or _url_holds_key(u) for u in _urls_in(text)):
            return True
    return False


def _ident(label: str) -> str:
    """A userConfig key from what a value sat under: an env variable's name is
    already one, a header's or a flag's is made one."""
    key = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").upper()
    if not key:
        return "VALUE"
    return key if not key[0].isdigit() else f"V_{key}"


class _Secrets:
    """The userConfig a pack builds, one key per keyring name and one per
    literal moved, and the sentence each is said in."""

    def __init__(self, notes: list[str]):
        self.config: dict[str, dict] = {}
        self._keys: dict[tuple, str] = {}
        self.notes = notes

    def key(self, server: str, label: str, origin: tuple) -> str:
        if origin in self._keys:
            return self._keys[origin]
        k = _ident(label)
        if k in self.config:
            k = _ident(f"{server}_{label}")
        if k in self.config:
            n = 2
            while f"{k}_{n}" in self.config:
                n += 1
            k = f"{k}_{n}"
        self._keys[origin] = k
        self.config[k] = {
            "type": "string",
            "title": f"{server}: {label}",
            "description": (
                "Asked when the plugin is installed and kept in the "
                "keyring, never in a file."
            ),
            "sensitive": True,
        }
        return k

    def refs(self, text: str, server: str, label: str) -> str:
        """Each reference in the plugin's own form: a keyring name as a
        userConfig key, the terminal's environment as `${VAR}`."""

        def sub(m: re.Match) -> str:
            kind, name = m.group(1), m.group(2)
            if kind == "env":
                return "${" + name + "}"
            fresh = ("secret", name) not in self._keys
            k = self.key(server, label, ("secret", name))
            if fresh:
                self.notes.append(
                    f"secret → userConfig {k} ({server} {label}), asked at "
                    "install and kept out of every file"
                )
            return "${user_config." + k + "}"

        return mcp_config.REF.sub(sub, text)

    def mark(self) -> tuple:
        return dict(self.config), dict(self._keys), len(self.notes)

    def undo(self, mark: tuple) -> None:
        """Back to `mark`: a server left out asks for nothing."""
        config, keys, n = mark
        self.config.clear()
        self.config.update(config)
        self._keys.clear()
        self._keys.update(keys)
        del self.notes[n:]

    def moved(self, server: str, label: str) -> str:
        # Each literal is its own key, even two under one label (a flag
        # given twice): two values sharing a key would install as one.
        k = self.key(server, label, ("literal", len(self._keys)))
        self.notes.append(
            f"{server} {label} looked like a key → userConfig {k}; the value "
            "was not written"
        )
        return "${user_config." + k + "}"

    def carry(
        self, value: str, server: str, label: str, named: bool, shaped
    ) -> str:
        """`value` as the plugin writes it."""
        bare = value.strip()
        if not named and _URL.fullmatch(bare):
            return self.url(value, server)
        if not named and _HOST_PATH.fullmatch(bare):
            if _webhook("https://" + bare):
                return self.moved(server, "webhook address")
        scheme, body = "", value
        if named and (m := _SCHEME.match(value)):
            scheme, body = m.group(0), value[m.end() :]
        literal = _PLACEHOLDER.sub("", body).strip()
        if literal and (named or shaped(literal)):
            return scheme + self.moved(server, label)
        return self.refs(value, server, label)

    def args(self, args: list[str], server: str) -> list[str]:
        out: list[str] = []
        after = ""
        for i, a in enumerate(str(x) for x in args):
            # Not when the next word is an option name of its own
            # (`--no-auth --port`); `--token -AbC…` is still the
            # token.
            if after and not _OPTION.fullmatch(a):
                out.append(self.carry(a, server, after, True, _prefixed))
                after = ""
                continue
            after = ""
            if _URL.fullmatch(a):
                out.append(self.url(a, server))
                continue
            # A flag's value, a docker-style assignment, a header
            # given as an argument (`--header "Authorization:
            # Bearer …"`).
            for form in (_FLAG_VALUE, _ASSIGN, _HEADER):
                m = form.fullmatch(a)
                if m:
                    label = m.group(1).rstrip("=: \t").lstrip("-")
                    out.append(
                        m.group(1)
                        + self.carry(
                            m.group(2),
                            server,
                            label,
                            _secret_named(label),
                            _prefixed,
                        )
                    )
                    break
            else:
                if _FLAG.fullmatch(a) and _secret_named(a.lstrip("-")):
                    after = a.lstrip("-")
                out.append(
                    self.carry(
                        a, server, f"argument {i + 1}", False, _prefixed
                    )
                )
        return out

    def url(self, url: str, server: str) -> str:
        """An address with each part that looks like a key moved: any userinfo,
        a path segment, a query or fragment parameter, the rest of a fragment;
        and a webhook's whole address, which is one."""
        m = _URL.fullmatch(url)
        if m is None:
            return self.carry(url, server, "url", False, _value_shaped)
        if _webhook(url):
            return self.moved(server, "webhook address")
        scheme, authority, path, query, frag = m.groups()
        userinfo, at, host = authority.rpartition("@")
        if at and _literal(userinfo):
            authority = self.moved(server, "url userinfo") + "@" + host
        path = "/".join(
            self.moved(server, "url path") if _secret_part(seg) else seg
            for seg in path.split("/")
        )

        def params(part: str, where: str) -> str:
            def param(p: re.Match) -> str:
                name, val = p.group(2), p.group(3)
                carried = self.carry(
                    val, server, name, _named_param(name), _part_shaped
                )
                return p.group(1) + name + "=" + carried

            part = _PARAM.sub(param, part)
            if _secret_part(_PARAM.sub("", part).strip("&")):
                return self.moved(server, f"url {where}")
            return part

        query = "?" + params(query[1:], "query") if query else ""
        frag = "#" + params(frag[1:], "fragment") if frag else ""
        return self.refs(
            scheme + authority + path + query + frag, server, "url"
        )


def _plain(name: str) -> bool:
    """A name the reader takes for a component (its own rule)."""
    return (
        isinstance(name, str)
        and len(name) <= _m.MAX_NAME
        and bool(_m._COMPONENT.fullmatch(name))
    )


def _regular(p: Path) -> bool:
    try:
        return stat.S_ISREG(p.lstat().st_mode)
    except OSError:
        return False


def _skills() -> SkillIndex:
    return SkillIndex(paths.skills_dir()).refresh(force=True)


def _agent_files() -> dict[str, Path]:
    """The user's agent types that read as types, by name."""
    out: dict[str, Path] = {}
    try:
        files = sorted(paths.agent_types_dir().glob("*.md"))
    except OSError:
        return out
    for f in files:
        if not _regular(f):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if isinstance(agent_types._parse(f.stem, text, str(f)), str):
            continue
        out[f.stem] = f
    return out


def _theme_files() -> dict[str, Path]:
    try:
        files = sorted(paths.themes_dir().glob("*.json"))
    except OSError:
        return {}
    return {f.stem: f for f in files if _regular(f) and _plain(f.stem)}


def _hook_name(event: str, h: dict) -> str:
    if h.get("type") == "sound":
        return f"{event}: sound {h.get('name', '')}"
    return f"{event}: {_command_text(h.get('command'))}"


def _command_text(cmd) -> str:
    if isinstance(cmd, list):
        return shlex.join(str(c) for c in cmd)
    return str(cmd or "")


def _hooks() -> list[tuple[str, str, dict]]:
    """(pick name, event, handler) for every handler hooks.json puts in force,
    in its own order of events."""
    config, _ = person_hooks.load(paths.hooks_file())
    out = []
    for event in person_hooks.EVENTS:
        for h in config.get(event, []):
            out.append((_hook_name(event, h), event, h))
    return out


def available() -> list[Pick]:
    """What the user has that a plugin can carry: their skills, agent types,
    `mcp.json` servers, hooks.json's command handlers and themes."""
    out = [Pick("skill", n) for n in _skills().names()]
    out += [Pick("agent", n) for n in sorted(_agent_files())]
    servers, _ = mcp_config.load()
    out += [Pick("server", n) for n in sorted(servers)]
    out += [
        Pick("hook", name)
        for name, _, h in _hooks()
        if h.get("type") == "command"
    ]
    out += [Pick("theme", n) for n in sorted(_theme_files())]
    return out


def _folder(folder) -> tuple[Path, bool]:
    p = Path(folder).expanduser()
    if os.path.lexists(p) and not p.is_dir():
        raise ValueError(f"{p} is not a folder")
    if p.is_dir() and any(p.iterdir()):
        raise ValueError(
            f"{p} is not empty; a plugin is made in an empty folder or one "
            "that is not there yet"
        )
    here = p.resolve()
    home = paths.home().resolve()
    if here == home or home in here.parents:
        raise ValueError(
            f"{p} is inside yvsai's own folder, {home}; name a folder of "
            "your own"
        )
    made = not p.exists()
    p.mkdir(parents=True, exist_ok=True)
    return p, made


def _put(root: Path, rel: str, data: bytes, mode: int) -> None:
    """One file under `root`, made fresh: never over one that is there and
    never through a link, and never outside `root`."""
    norm = posixpath.normpath(rel)
    if norm.startswith(("/", "../")) or norm == "..":
        raise ValueError(f"{rel} is not a path inside the plugin")
    target = root / norm
    target.parent.mkdir(parents=True, exist_ok=True)
    top, parent = root.resolve(), target.parent.resolve()
    if parent != top and top not in parent.parents:
        raise ValueError(f"{rel} leads out of the plugin folder")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(target, flags, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(target, mode)


def _write(folder: Path, made: bool, files: dict[str, tuple[bytes, int]]):
    tops = {rel.split("/", 1)[0] for rel in files} | {"skills"}
    try:
        for rel, (data, mode) in files.items():
            _put(folder, rel, data, mode)
        (folder / "skills").mkdir(exist_ok=True)
    except BaseException:
        if made:
            shutil.rmtree(folder, ignore_errors=True)
        else:
            for top in tops:
                p = folder / top
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.lexists(p):
                    p.unlink()
        raise


def _json(data) -> tuple[bytes, int]:
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return text.encode("utf-8"), 0o644


def _manifests(name: str, description: str, config: dict) -> dict:
    core = {"name": name, "version": VERSION, "description": description}
    if config:
        core["userConfig"] = config
    return {
        "plugin.json": _json({"$schema": SCHEMA, **core}),
        ".claude-plugin/plugin.json": _json(core),
    }


_README = """\
# {name}

{description}

## What is in it

- `plugin.json`: the plugin's manifest, in the shared Agent Plugins form.
- `.claude-plugin/plugin.json`: the same manifest, for runners that look in
  that folder. Keep the two alike.
{parts}
## Trying it

In yvsai, `/plugin validate <this folder>` reads it the way an install would
and says what it found, and `/plugin install <this folder>` installs it.

## Sharing it

Push the folder to a repository of its own; `/plugin install owner/repo`
installs it from there.{market}
"""

_NEW_PARTS = """\
- `skills/`: one folder per skill, each with a `SKILL.md`.

Other parts go beside them: `agents/<name>.md`, `hooks/hooks.json`, the
same MCP servers in `mcp.json` and `.mcp.json`, `themes/<name>.json` and
programs in `bin/`.
"""

_MARKET = """

`.claude-plugin/marketplace.json` lists this one plugin, so the repository
also works as a marketplace."""


def new(name: str, folder: Path) -> Path:
    """An empty plugin named `name` in `folder`, which must be empty or not
    there yet."""
    why = name_refusal(name)
    if why:
        raise ValueError(why)
    folder, made = _folder(folder)
    description = f"What {name} does, in one sentence."
    files = _manifests(name, description, {})
    readme = _README.format(
        name=name, description=description, parts=_NEW_PARTS, market=""
    )
    files["README.md"] = (readme.encode("utf-8"), 0o644)
    _write(folder, made, files)
    return folder


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class _Pack:
    def __init__(self, name: str):
        self.name = name
        self.notes: list[str] = []
        self.secrets = _Secrets(self.notes)
        self.files: dict[str, tuple[bytes, int]] = {}
        self.skills: list[str] = []
        self.agents: list[str] = []
        self.themes: list[str] = []
        self.servers: dict[str, dict] = {}
        self.groups: dict[tuple[str, str], list[dict]] = {}
        self.hooks: list[str] = []
        self._index: SkillIndex | None = None
        self._agents: dict[str, Path] | None = None
        self._themes: dict[str, Path] | None = None
        self._servers: dict | None = None
        self._handlers: list | None = None

    def left(self, what: str, why: str) -> None:
        self.notes.append(f"left out: {what} — {why}")

    # -- skills ---------------------------------------------------------

    def skill(self, name: str) -> None:
        if self._index is None:
            self._index = _skills()
        sk = self._index.skills.get(name)
        if sk is None:
            self.left(f"skill {name}", "there is no such skill here")
            return
        src = sk.path.parent
        comp = next((n for n in (name, src.name) if _plain(n)), None)
        if comp is None:
            self.left(f"skill {name}", "its name is not a plain name")
            return
        if comp in self.skills:
            self.left(f"skill {name}", f"a second skill named {comp}")
            return
        try:
            entries = read_folder(src)
        except (OSError, ValueError) as e:
            self.left(f"skill {name}", str(e))
            return
        files: dict[str, tuple[bytes, int]] = {}
        for e in entries:
            rest = e.path.split("/", 1)[1] if "/" in e.path else e.path
            base = rest.rsplit("/", 1)[-1]
            if e.mode == -1:
                self.left(
                    f"skill {name}", f"{rest} is over {MAX_FILE:,} bytes"
                )
                return
            if unprintable(rest):
                self.left(
                    f"skill {name}", "a file name holds a control character"
                )
                return
            if base.startswith(".env"):
                self.notes.append(
                    f"skill {name}: {rest} not packed — an environment file"
                )
                continue
            if _text_holds_key(e.data):
                self.left(
                    f"skill {name}", f"{rest} holds what looks like a key"
                )
                return
            mode = (
                0o755 if e.mode & 0o111 and is_script(rest, e.mode) else 0o644
            )
            files[f"skills/{comp}/{rest}"] = (e.data, mode)
        self.files.update(files)
        self.skills.append(comp)

    # -- agents and themes ----------------------------------------------

    def agent(self, name: str) -> None:
        if self._agents is None:
            self._agents = _agent_files()
        f = self._agents.get(name)
        if f is None or not _plain(name):
            self.left(f"agent {name}", "there is no such agent type here")
            return
        data = f.read_bytes()
        if _text_holds_key(data):
            self.left(f"agent {name}", "its file holds what looks like a key")
            return
        got = agent_types._parse(f.stem, data.decode("utf-8"), str(f))
        if not isinstance(got, str) and got.access == "read":
            self.notes.append(
                f"agent {name}: its read access is the `access: read` line, "
                "which a runner that reads only a tools list does not know "
                "and runs as write"
            )
        self.files[f"agents/{name}.md"] = (data, 0o644)
        self.agents.append(name)

    def theme(self, name: str) -> None:
        if self._themes is None:
            self._themes = _theme_files()
        f = self._themes.get(name)
        if f is None:
            self.left(f"theme {name}", "there is no such theme here")
            return
        data = f.read_bytes()
        if _text_holds_key(data):
            self.left(f"theme {name}", "its file holds what looks like a key")
            return
        self.files[f"themes/{name}.json"] = (data, 0o644)
        self.themes.append(name)

    # -- servers --------------------------------------------------------

    def server(self, name: str) -> None:
        if self._servers is None:
            self._servers, _ = mcp_config.load()
        spec = self._servers.get(name)
        if spec is None:
            self.left(f"server {name}", "there is no such server in mcp.json")
            return
        if not _plain(name):
            self.left(
                f"server {name}",
                "a plugin's server name is letters, digits, _, . and -",
            )
            return
        s, out = self.secrets, {}
        mark = s.mark()
        if spec.url:
            out["type"] = "http"
            out["url"] = s.url(spec.url, name)
            headers = {
                k: s.carry(v, name, k, _secret_named(k), _value_shaped)
                for k, v in spec.headers.items()
            }
            if spec.token and not any(
                k.lower() == "authorization" for k in headers
            ):
                token = s.carry(spec.token, name, "token", True, _value_shaped)
                headers["Authorization"] = "Bearer " + token
            if headers:
                out["headers"] = headers
        else:
            out["command"] = s.carry(
                spec.command, name, "command", False, _prefixed
            )
            # The env first, so its names are the keys, and an
            # argument's moved value takes the second.
            env = {
                k: s.carry(v, name, k, _secret_named(k), _value_shaped)
                for k, v in spec.env.items()
            }
            if spec.args:
                out["args"] = s.args(spec.args, name)
            if env:
                out["env"] = env
            if spec.cwd:
                out["cwd"] = s.carry(spec.cwd, name, "cwd", False, _prefixed)
        if _server_holds_key(out):
            # Something that looks like a key is still in it,
            # somewhere it cannot be moved from (a host name)
            s.undo(mark)
            self.left(
                f"server {name}",
                "something in it still looks like a key, in a place it "
                "cannot be moved out of",
            )
            return
        if spec.disabled:
            self.notes.append(f"server {name} is off here; it is packed on")
        if spec.disabled_tools:
            self.notes.append(
                f"server {name}: the tools switched off here are not carried"
            )
        self.servers[name] = out

    # -- hooks ----------------------------------------------------------

    def hook(self, name: str) -> None:
        if self._handlers is None:
            self._handlers = _hooks()
        found = next(((e, h) for n, e, h in self._handlers if n == name), None)
        if found is None:
            event = name.split(":", 1)[0]
            self.left(
                f"a {event} hook" if event in _EVENT else "a hook",
                "it is no longer in hooks.json",
            )
            return
        event, h = found
        if h.get("type") != "command":
            self.left(name, "a sound handler, and sounds are not packed")
            return
        text = _command_text(h.get("command"))
        if not text.strip():
            self.left(f"a {event} hook", "it has no command")
            return
        why = _command_why(text)
        if why:
            # Named by its event alone: the pick's name is its
            # command.
            self.left(f"a {event} hook", f"{why}, and a key never travels")
            return
        plugin_event, matcher = _EVENT[event]
        entry: dict = {"type": "command", "command": text, "async": True}
        t = h.get("timeout")
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0:
            entry["timeout"] = t
        self.groups.setdefault((plugin_event, matcher), []).append(entry)
        self.hooks.append(name)
        if event == "approval" and h.get("blocking"):
            self.notes.append(
                f"{name}: as a plugin's Notification hook it observes and "
                "cannot refuse, so its refusal does not travel"
            )

    # -- the whole ------------------------------------------------------

    def take(self, picks: list[Pick]) -> None:
        seen: set[tuple[str, str]] = set()
        for p in picks:
            key = (p.kind, p.name)
            if key in seen:
                continue
            seen.add(key)
            do = {
                "skill": self.skill,
                "agent": self.agent,
                "server": self.server,
                "hook": self.hook,
                "theme": self.theme,
            }.get(p.kind)
            if do is None:
                self.left(f"{p.kind} {p.name}", "not a kind that packs")
                continue
            do(p.name)
        if self.hooks:
            self.notes.append(
                "packed hooks read a plugin event's input on stdin, where "
                'hooks.json gave {"event": …}'
            )
        if self.servers:
            held = sorted(mcp_config.load_env_file())
            if held:
                shown = ", ".join(held[:6])
                more = f" and {len(held) - 6} more" if len(held) > 6 else ""
                self.notes.append(
                    f"mcp.env's values are not packed ({shown}{more}); a "
                    "server that reads one has to be given it"
                )

    def description(self) -> str:
        parts = [
            _count(len(self.skills), "skill", "skills"),
            _count(len(self.agents), "agent type", "agent types"),
            _count(len(self.servers), "MCP server", "MCP servers"),
            _count(len(self.hooks), "hook", "hooks"),
            _count(len(self.themes), "theme", "themes"),
        ]
        parts = [p for p in parts if not p.startswith("0 ")]
        if not parts:
            return "An empty plugin."
        if len(parts) == 1:
            return parts[0][0].upper() + parts[0][1:] + "."
        text = ", ".join(parts[:-1]) + " and " + parts[-1]
        return text[0].upper() + text[1:] + "."

    def readme(self, description: str) -> str:
        lines = []
        for title, names in (
            ("skills/", self.skills),
            ("agents/", self.agents),
            ("themes/", self.themes),
            ("mcp.json", sorted(self.servers)),
        ):
            if names:
                lines.append(f"- `{title}`: " + ", ".join(names) + ".")
        if self.servers:
            lines[-1] = lines[-1][:-1] + ", the same in `.mcp.json`."
        if self.groups:
            events = sorted({e for e, _ in self.groups})
            lines.append("- `hooks/hooks.json`: " + ", ".join(events) + ".")
        if self.secrets.config:
            lines.append(
                "\nAsked at install and kept in the installer's keyring: "
                + ", ".join(sorted(self.secrets.config))
                + "."
            )
        parts = "\n".join(lines) + "\n" if lines else ""
        return _README.format(
            name=self.name,
            description=description,
            parts=parts,
            market=_MARKET,
        )

    def manifest_files(self) -> dict[str, tuple[bytes, int]]:
        description = self.description()
        files = _manifests(self.name, description, self.secrets.config)
        files["README.md"] = (self.readme(description).encode(), 0o644)
        files[".claude-plugin/marketplace.json"] = _json(
            {
                "name": self.name,
                "owner": {"name": self.name},
                "plugins": [
                    {
                        "name": self.name,
                        "source": "./",
                        "description": description,
                        "version": VERSION,
                    }
                ],
            }
        )
        if self.servers:
            servers = _json({"mcpServers": self.servers})
            files["mcp.json"] = servers
            files[".mcp.json"] = servers
        if self.groups:
            table: dict[str, list] = {}
            for (event, matcher), entries in self.groups.items():
                group: dict = {"hooks": entries}
                if matcher:
                    group = {"matcher": matcher, **group}
                table.setdefault(event, []).append(group)
            files["hooks/hooks.json"] = _json({"hooks": table})
        return files


def pack(name: str, folder: Path, picks: list[Pick]) -> tuple[Path, list[str]]:
    """A plugin named `name` in `folder` holding the user's own things `picks`
    names, with a one-entry marketplace beside it."""
    why = name_refusal(name)
    if why:
        raise ValueError(why)
    folder, made = _folder(folder)
    try:
        job = _Pack(name)
        job.take(list(picks))
        files = job.manifest_files()
        files.update(job.files)
    except BaseException:
        if made:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    _write(folder, made, files)
    plan = read_plugin(folder, name)
    for problem in plan.problems:
        job.notes.append(f"the reader finds: {problem}")
    return folder, job.notes


def validate(folder: Path) -> Plan:
    """`folder` read as an install reads it, problems and all, with nothing
    installed: the authoring loop."""
    return read_plugin(Path(folder).expanduser())
