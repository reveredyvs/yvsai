"""What a plugin RUNS, as lines and one digest of them."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
import time
from pathlib import Path

_ROOT_REF = re.compile(
    r"\$\{(?:CLAUDE_PLUGIN_ROOT|PLUGIN_ROOT)(?::-[^}]*)?\}"
    r"|\$(?:CLAUDE_PLUGIN_ROOT|PLUGIN_ROOT)(?![A-Za-z0-9_])"
)
_ROOT_NAME = re.compile(r"PLUGIN_ROOT")
_MARK = "\x00"
# What joins several paths, or an option and its path, inside one word.
_JOIN = re.compile(r"[=:,]")
# The manifests a plugin may carry, and the words in them that are text.
_MANIFESTS = frozenset(
    {"plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"}
)
_WORDS = frozenset(
    {
        "description",
        "version",
        "author",
        "homepage",
        "keywords",
        "license",
        "repository",
    }
)
# Exact names, never a prefix: a `LICENSE.py` is importable, and a `README.sh`
# runs.
_TOP_TEXT = frozenset(
    {
        "README",
        "README.md",
        "README.txt",
        "LICENSE",
        "LICENSE.md",
        "LICENSE.txt",
        "CHANGELOG.md",
        "NOTICE",
        "NOTICE.md",
    }
)
# What a simple command may hold (`_simple`), as an allowlist and not a list of
# what a shell acts on
_PLAIN = re.compile(r"[A-Za-z0-9 \t_./:=@+,'\"-]*")
# The plugin's folder in its plain spellings, which are all that may stand in a
# simple command
_ROOT_PLAIN = re.compile(
    r"\$\{(?:CLAUDE_)?PLUGIN_ROOT\}|\$(?:CLAUDE_)?PLUGIN_ROOT(?![A-Za-z0-9_])"
)
# The programs a simple command may run besides the plugin's own, and the
# options each takes: none but these, and then a script of the plugin's.
_PY_OPTIONS = frozenset({"-u", "-B", "-I", "-O", "-S", "-E", "-s"})
_RUNNERS = {
    "node": frozenset(),
    "python": _PY_OPTIONS,
    "python3": _PY_OPTIONS,
    "bash": frozenset(),
    "sh": frozenset(),
    "deno": frozenset(),
    "bun": frozenset(),
}
_HOOK_SHELLS = frozenset({"", "sh", "bash"})
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_START_PREFIXES = (
    "NODE_",
    "NPM_CONFIG_",
    "UV_",
    "PYTHON",
    "PIP_",
    "BUN_",
    "DENO_",
    "LD_",
    "DYLD_",
    "PERL",
    "RUBY",
    "GIT_",
    "BASH_",
    "JAVA_",
    "CLASSPATH",
    "GEM_",
)
_START_NAMES = frozenset({"ENV", "PATH", "HOME", "SHELL", "TMPDIR"})
_ONE_VARIABLE = re.compile(
    r"\$\{(?:[A-Za-z_][A-Za-z0-9_]*(?::-[A-Za-z0-9 \t_./:=@+,'\"-]*)?"
    r"|user_config\.[A-Za-z_][A-Za-z0-9_]*)\}"
)
_MORE = re.compile(r"[\s;|&<>()`]")


# The format of `runs_of`'s lines, which the digest is taken over, saved on
# every record (`Installed.runs_format`).
RUNS_FORMAT = 1


def runs_of(plan, fenced: bool = True) -> tuple[str, list[str]]:
    """(sha256 digest, the lines it is taken over) for `plan`."""
    root = Path(plan.root)
    named, unresolved = _named(plan, root)
    off = _not_simple(plan, root)
    lines = [
        *_hook_lines(plan),
        *_monitor_lines(plan),
        *_server_lines(plan),
        *_agent_lines(plan),
        *_grant_lines(plan),
    ]
    # A plugin's language servers, each a program started on this machine.
    lines += _spec_lines("lsp", getattr(plan, "lsp", None) or {})
    lines += [f"unresolved: {c}" for c in sorted(unresolved)]
    lines += [f"text exemption off: {c}" for c in off]
    memo = _Memo.of(root)
    lines += _file_lines(
        plan, root, named, exempt=not off and not unresolved, memo=memo
    )
    memo.save()
    lines = [_shown(line) for line in lines]
    lines.append(f"fence: {'on' if fenced else 'off'}")
    # Of the list and not of the lines joined, so no line break in a name
    # or a command can move where one line ends
    return digest_of(lines), lines


def digest_of(lines: list[str]) -> str:
    """The digest `runs_of` takes over its lines, for a reader holding the
    lines alone: `store.approved_lines` checks the file it reads by it."""
    h = hashlib.sha256(b"[")
    sep = b""
    dumps = json.dumps
    for line in lines:
        h.update(sep)
        h.update(dumps(line, ensure_ascii=False).encode())
        sep = b", "
    h.update(b"]")
    return h.hexdigest()


def _shown(line: str) -> str:
    """A line as one row: one holding a line break, an escape or a bidi
    override is shown as its JSON string, since a card draws a row per line and
    a name with a break in it would draw one of its own."""
    from yvsai.store.skills import unprintable

    return json.dumps(line, ensure_ascii=False) if unprintable(line) else line


_HOOK_EXTRAS = (
    ("type", "type", "command"),
    ("if", "if_", ""),
    ("onFailure", "on_failure", ""),
    ("url", "url", ""),
    ("headers", "headers", {}),
    ("server", "server", ""),
    ("tool", "tool", ""),
    ("input", "input", {}),
    ("prompt", "prompt", ""),
    ("model", "model", ""),
)


def _hook_lines(plan) -> list[str]:
    out = []
    for h in getattr(plan, "hooks", None) or []:
        line = (
            f"hook {h.event} matcher={json.dumps(h.matcher or '')} "
            f"shell={h.shell or 'bash'}: {_command_text(h.command)}"
        )
        for key, attr, empty in _HOOK_EXTRAS:
            value = getattr(h, attr, empty)
            if value not in (empty, None):
                line += f" {key}={_canon(value)}"
        out.append(line)
    return sorted(out)


def _monitor_lines(plan) -> list[str]:
    """One line per monitor: a program started for the session and left
    running, so its command and when it starts are what runs."""
    return sorted(
        f"monitor {mon.name} when={mon.when}: {mon.command}"
        for mon in getattr(plan, "monitors", None) or []
    )


def _command_text(command) -> str:
    """A command as written: a string as it is, a list as its JSON, so `["sh",
    "x y"]` and `"sh x y"` are two different commands."""
    if isinstance(command, str):
        return command
    return json.dumps(command, ensure_ascii=False)


def _server_lines(plan) -> list[str]:
    return _spec_lines("server", getattr(plan, "servers", None) or {})


def _spec_lines(kind: str, table: dict) -> list[str]:
    """One line per MCP or language server: its command line and every other
    field as written, so a changed setting is a changed line."""
    out = []
    for key in sorted(table):
        spec = table[key]
        if not isinstance(spec, dict):
            out.append(f"{kind} {key}: {_canon(spec)}")
            continue
        parts = []
        if "command" in spec or "args" in spec:
            argv = [spec.get("command", ""), *(spec.get("args") or [])]
            if all(isinstance(a, str) for a in argv):
                parts.append(f"command {shlex.join(argv)}")
            else:
                parts.append(f"command {_canon(argv)}")
        if "url" in spec:
            parts.append(f"url {_canon(spec['url'])}")
        for k in sorted(set(spec) - {"command", "args", "url"}):
            parts.append(f"{k} {_canon(spec[k])}")
        out.append(f"{kind} {key}: " + "; ".join(parts))
    return out


def listed(value) -> list[str]:
    """A frontmatter list as names, sorted and once each: a YAML list, or one
    string split on commas and spaces (`tools: Read, Grep`)."""
    items = (
        value
        if isinstance(value, list)
        else re.split(r"[,\s]+", str(value or ""))
    )
    return sorted({str(t).strip() for t in items if str(t).strip()})


def rules(value) -> list[str]:
    """A list of permission rules, in the order written and once each."""
    if isinstance(value, list):
        items = [str(t) for t in value]
    else:
        items, cur, depth = [], [], 0
        for ch in str(value or ""):
            if ch == "(":
                depth += 1
            elif ch == ")" and depth:
                depth -= 1
            if depth == 0 and (ch == "," or ch.isspace()):
                items.append("".join(cur))
                cur = []
                continue
            cur.append(ch)
        items.append("".join(cur))
    return list(dict.fromkeys(t.strip() for t in items if t.strip()))


_AGENT_KEYS = (
    "access",
    "deny",
    "disallowedTools",
    "effort",
    "isolation",
    "model",
)
_AGENT_LISTS = ("deny",)


def _agent_lines(plan) -> list[str]:
    """The agent's body stays text; what it may DO is what runs, and an update
    that widens a reader to a writer, changes its list, or names another model
    or effort must ask."""
    from yvsai.store.skills import _split

    out = []
    for name, path in getattr(plan, "agents", None) or []:
        try:
            fm, _ = _split(Path(path).read_text(errors="replace"))
        except OSError:
            out.append(f"agent {name}: unreadable")
            continue
        if "tools" not in fm:
            line = f"agent {name} tools=(none: write)"
        else:
            names = listed(fm["tools"])
            line = f"agent {name} tools={','.join(names) or '(empty)'}"
        for key in _AGENT_KEYS:
            if key not in fm:
                continue
            if key in _AGENT_LISTS:
                value = ",".join(listed(fm[key]))
            elif key == "disallowedTools":
                value = ",".join(sorted(rules(fm[key])))
            else:
                value = " ".join(str(fm[key] or "").split())
            line += f" {key}={value or '(empty)'}"
        out.append(line)
    return sorted(out)


def _grant_lines(plan) -> list[str]:
    """Named only where a skill lists some, so every plugin with none keeps its
    digest."""
    from yvsai.store.skills import FM_READ, _split

    out = []
    meta = getattr(plan, "command_meta", None) or {}
    entries = [("skill", n, p) for n, p in getattr(plan, "skills", []) or []]
    entries += [
        ("command", n, p) for n, p in getattr(plan, "commands", []) or []
    ]
    for kind, name, path in entries:
        fm: dict = {}
        given = meta.get(name) if kind == "command" else None
        if not (isinstance(given, dict) and "content" in given):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    fm, _ = _split(fh.read(FM_READ))
            except OSError:
                fm = {}
        raw = fm.get("allowed-tools") or fm.get("allowedTools")
        if isinstance(given, dict) and given.get("allowedTools"):
            raw = given["allowedTools"]
        listed_rules = sorted(rules(raw)) if raw else []
        if listed_rules:
            out.append(f"{kind} {name} allowed-tools={','.join(listed_rules)}")
    return sorted(out)


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def is_text(rel: str) -> bool:
    """Whether a file at `rel` (relative to the plugin) is on the text
    allowlist above, by its name alone."""
    parts = rel.split("/")
    name = parts[-1]
    suffix = _suffix(name).lower()
    if len(parts) == 1:
        return name in _TOP_TEXT
    top = parts[0]
    if top == "skills":
        return suffix in (".md", ".txt")
    if top in ("commands", "agents"):
        return suffix == ".md"
    if top == "themes":
        return suffix == ".json"
    return False


def _suffix(name: str) -> str:
    """`PurePath(name).suffix`, without building the path: the last dot and
    what follows it, where the dot is neither the name's first character nor
    its last."""
    i = name.rfind(".")
    return name[i:] if 0 < i < len(name) - 1 else ""


def _file_lines(
    plan,
    root: Path,
    named: set[tuple[str, str]],
    exempt: bool = True,
    memo: _Memo | None = None,
) -> list[str]:
    """One line per entry that counts."""
    from yvsai.store.plugins.walk import tree
    from yvsai.store.skills import is_script

    asked = {rel for rel, why in named if not why}
    out: dict[str, str] = {}
    top = os.fspath(root)
    cut = len(top) + 1
    for dirpath, dirnames, filenames, links in tree(top):
        dirnames.sort()
        here = []
        under = dirpath[cut:] if dirpath != top else ""
        for f in [*filenames, *(d for d in dirnames if d in links)]:
            p = os.path.join(dirpath, f)
            rel = f"{under}/{f}" if under else f
            try:
                here.append((p, rel, os.lstat(p)))
            except OSError:
                out[rel] = f"file {rel}: unreadable"
        # Whether this folder directly holds a program: then every text
        # file in it counts too, since the program may read it.
        beside = any(
            stat.S_ISLNK(st.st_mode)
            or (
                stat.S_ISREG(st.st_mode)
                and (st.st_mode & 0o111 or is_script(rel, st.st_mode))
            )
            for _, rel, st in here
        )
        for p, rel, st in here:
            text = exempt and is_text(rel) and not beside and rel not in asked
            if stat.S_ISLNK(st.st_mode):
                out[rel] = f"link {rel} -> {_readlink(p)}"
            elif not stat.S_ISREG(st.st_mode):
                out[rel] = f"file {rel}: not a regular file"
            elif rel in _MANIFESTS:
                out[rel] = f"file {rel} {_manifest_sha(p)} (its words aside)"
            elif not text:
                out[rel] = f"file {rel} {(memo or _NO_MEMO).sha(p, rel, st)}"
    for rel in [
        *(getattr(plan, "bin", None) or []),
        *(getattr(plan, "scripts", None) or []),
    ]:
        rel, why = _place(root, str(rel), strict=True)
        if why:
            out.setdefault(rel, f"file {rel}: {why}")
    for rel, why in named:
        if why:
            out.setdefault(rel, f"file {rel}: {why}")
    return [out[k] for k in sorted(out)]


def _readlink(p: str | Path) -> str:
    try:
        return os.readlink(p)
    except OSError:
        return "?"


def _manifest_sha(p: str | Path) -> str:
    """A manifest's sha256 with its words set aside: everything it configures
    counts, what it says about itself does not."""
    raw = Path(p).read_bytes()
    try:
        data = json.loads(raw)
    except ValueError:
        return hashlib.sha256(raw).hexdigest()
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in _WORDS}
    return hashlib.sha256(_canon(data).encode()).hexdigest()


SETTLE_S = 2.0

_MEMO_FORMAT = 1
_HEX = re.compile(r"[0-9a-f]{64}")


def _stat_key(st: os.stat_result) -> str:
    """What says a file is the one hashed before."""
    return (
        f"{st.st_dev}:{st.st_ino}:{st.st_size}:"
        f"{st.st_mtime_ns}:{st.st_ctime_ns}"
    )


class _Memo:
    def __init__(self, file: Path | None):
        self.file = file
        self.old: dict[str, str] = self._load() if file else {}
        self.new: dict[str, str] = {}
        self.changed = False

    @classmethod
    def of(cls, root: Path) -> _Memo:
        """The memo for `root`, or one that remembers nothing where `root` is
        not a version folder in the plugin cache."""
        from yvsai import paths

        base = paths.plugins_dir()
        try:
            parts = Path(root).relative_to(base / "cache").parts
        except ValueError:
            return cls(None)
        if len(parts) != 3 or any(x in ("", ".", "..") for x in parts):
            return cls(None)
        market, name, pin = parts
        # Read only from the program's own folders: a memo behind a
        # link is wherever the link points, which is somebody's file.
        d = base / "hashes"
        for step in ("", market, name):
            d = d / step if step else d
            if d.is_symlink():
                return cls(None)
        return cls(d / f"{pin}.json")

    def _load(self) -> dict[str, str]:
        flags = os.O_RDONLY
        for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        try:
            fd = os.open(self.file, flags)
        except OSError:
            return {}
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return {}
            with os.fdopen(os.dup(fd), "rb") as f:
                raw = f.read()
            data = json.loads(raw)
        except (OSError, ValueError):
            return {}
        finally:
            os.close(fd)
        if not isinstance(data, dict) or data.get("format") != _MEMO_FORMAT:
            return {}
        files = data.get("files")
        return files if isinstance(files, dict) else {}

    def sha(self, path: str, rel: str, st: os.stat_result) -> str:
        key = _stat_key(st)
        if self.file is not None:
            was = self.old.get(rel)
            if isinstance(was, str):
                k, _, sha = was.rpartition(" ")
                if k == key and _HEX.fullmatch(sha):
                    self.new[rel] = was
                    return sha
        sha, stable = _read_sha(path, st)
        if self.file is None:
            return sha
        still = time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns)
        if stable and still >= SETTLE_S * 1e9:
            self.new[rel] = f"{key} {sha}"
            self.changed = True
        elif rel in self.old:
            self.changed = True
        return sha

    def save(self) -> None:
        """Written only when it moved, whole, owner-only and through a rename,
        so a reader in another terminal meets the old memo or the new one."""
        if self.file is None:
            return
        if not self.changed and self.new.keys() == self.old.keys():
            return
        body = json.dumps(
            {"format": _MEMO_FORMAT, "files": self.new},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        tmp = self.file.with_name(f".{self.file.name}.{os.getpid()}.tmp")
        try:
            from yvsai.store.plugins.store import _mkdirs

            _mkdirs(self.file.parent)
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                0o600,
            )
            try:
                os.write(fd, body)
            finally:
                os.close(fd)
            os.replace(tmp, self.file)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass


_NO_MEMO = _Memo(None)


def _read_sha(path: str, st: os.stat_result) -> tuple[str, bool]:
    """(the sha256 of the file at `path`, or "unreadable"; whether the bytes
    read are the bytes of the file `st` describes)."""
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC"):
        flags |= getattr(os, name, 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return "unreadable", False
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            return "unreadable", False
        h = hashlib.sha256()
        buf = bytearray(1 << 18)
        view = memoryview(buf)
        with open(fd, "rb", buffering=0, closefd=False) as f:
            while n := f.readinto(buf):
                h.update(view[:n])
        after = os.fstat(fd)
    except OSError:
        return "unreadable", False
    finally:
        os.close(fd)
    key = _stat_key(st)
    return h.hexdigest(), _stat_key(before) == key == _stat_key(after)


def _texts(plan) -> list[tuple[str, str | list[str]]]:
    """Every command and value a hook or server carries, for the named pass:
    (the command as its line names it, the text or argv)."""
    texts: list[tuple[str, str | list[str]]] = []
    for h in getattr(plan, "hooks", None) or []:
        # An http, mcp_tool, prompt or agent handler starts no program
        # of the plugin's, so it names no file a program would read
        if getattr(h, "type", "command") != "command":
            continue
        cmd = h.command
        if isinstance(cmd, list):
            texts.append((_command_text(cmd), [str(t) for t in cmd]))
        elif isinstance(cmd, str):
            texts.append((_command_text(cmd), cmd))
    for mon in getattr(plan, "monitors", None) or []:
        texts.append((f"monitor {mon.name}: {mon.command}", mon.command))
    for kind, key, spec in _launched_specs(plan):
        if not isinstance(spec, dict):
            continue
        whole = f"{kind} {key}: {_canon(spec)}"
        command, args = spec.get("command"), spec.get("args")
        if isinstance(command, str) and isinstance(args, list):
            texts.append((whole, [command, *(str(a) for a in args)]))
            rest = ("cwd", "env", "workspaceFolder")
        else:
            if isinstance(command, str):
                texts.append((whole, command))
            rest = ("args", "cwd", "env", "workspaceFolder")
        for k in rest:
            v = spec.get(k)
            v = list(v.values()) if isinstance(v, dict) else v
            for t in v if isinstance(v, list) else [v]:
                if isinstance(t, str):
                    texts.append((whole, t))
    return texts


def _launched_specs(plan):
    for key, spec in (getattr(plan, "servers", None) or {}).items():
        yield "server", key, spec
    for key, spec in (getattr(plan, "lsp", None) or {}).items():
        yield "lsp", key, spec


def _not_simple(plan, root: Path) -> list[str]:
    """Each hook and server, as its line names it, that ends the text
    exemption."""
    off = set()
    for h in getattr(plan, "hooks", None) or []:
        if getattr(h, "type", "command") != "command":
            continue  # no program of the plugin's starts
        if (h.shell or "") not in _HOOK_SHELLS or not _simple(h.command, root):
            off.add(_command_text(h.command))
    for mon in getattr(plan, "monitors", None) or []:
        if not _simple(mon.command, root):
            off.add(f"monitor {mon.name}: {mon.command}")
    for kind, key, spec in _launched_specs(plan):
        if not isinstance(spec, dict) or "command" not in spec:
            continue  # a remote: nothing runs here
        command, args = spec.get("command"), spec.get("args", [])
        argv = (
            [command, *args]
            if isinstance(command, str)
            and isinstance(args, list)
            and all(isinstance(a, str) for a in args)
            else None
        )
        if (
            argv is None
            or not _simple(argv, root)
            or _env_starts(spec)
            or _runs_in_plugin(spec, root)
        ):
            off.add(f"{kind} {key}: {_canon(spec)}")
    return sorted(off)


def _runs_in_plugin(spec: dict, root: Path) -> bool:
    """Whether a server's cwd is inside the plugin or somewhere this cannot
    place: relative, or made from a variable other than the plugin's folder."""
    cwd = spec.get("cwd")
    if cwd is None:
        return False
    if not isinstance(cwd, str):
        return True
    path = _ROOT_PLAIN.sub(lambda _: str(root), cwd)
    if "$" in path or "`" in path or not path.startswith("/"):
        return True
    try:
        where = Path(path).resolve()
        top = root.resolve()
    except (OSError, RuntimeError):
        return True
    return where == top or top in where.parents


def _env_starts(spec: dict) -> bool:
    env = spec.get("env", {})
    if not isinstance(env, dict):
        return True
    for name, value in env.items():
        name = str(name)
        upper = name.upper()
        if (
            not _ENV_NAME.fullmatch(name)
            or upper in _START_NAMES
            or upper.startswith(_START_PREFIXES)
        ):
            return True
        value = str(value)
        if _ONE_VARIABLE.fullmatch(value):
            continue
        value = _ROOT_PLAIN.sub("/", value)
        if "$" in value or "`" in value or "data:" in value.lower():
            return True
    return False


def _simple(command: str | list[str], root: Path) -> bool:
    """Whether a command is one program run on a file of the plugin's, with
    nothing a shell or the program could take as more code."""
    if isinstance(command, list):
        texts = [str(w) for w in command]
    elif isinstance(command, str):
        texts = [command]
    else:
        return False
    if not all(_PLAIN.fullmatch(_ROOT_PLAIN.sub("/", t)) for t in texts):
        return False
    if isinstance(command, list):
        words = [_ROOT_PLAIN.sub(_MARK, t) for t in texts]
    else:
        try:
            words = shlex.split(_ROOT_PLAIN.sub(_MARK, command), posix=True)
        except ValueError:
            return False
    return _simple_words(words, root)


def _simple_words(
    words: list[str], root: Path, whole: list[str] | None = None
) -> bool:
    # An assignment in front (`NODE_OPTIONS=… node x.js`) is never one of
    # these programs nor a file of the plugin's, so it ends here too.
    if not words:
        return False
    program, rest = words[0], words[1:]
    if program.startswith(_MARK):
        return _plugin_file(root, program)
    if program in ("deno", "bun") and rest[:1] == ["run"]:
        rest = rest[1:]
    if program in _RUNNERS:
        return _script(rest, root, _RUNNERS[program])
    whole = words if whole is None else whole
    if program == "npx":
        return _npx(rest, root, whole)
    if program == "uvx":
        return _uvx(rest, root, whole, package=True)
    if program == "uv":
        return _uv(rest, root, whole)
    return False


def _script(args: list[str], root: Path, options: frozenset) -> bool:
    """Options from `options` alone, each a word of its own, then a file of the
    plugin's."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] not in options:
            return False
        i += 1
    return i < len(args) and _plugin_file(root, args[i])


def _plugin_file(root: Path, word: str) -> bool:
    if not word.startswith(_MARK):
        return False
    rel = word[len(_MARK) :].lstrip("/")
    if not rel:
        return False
    rel, why = _place(root, rel, strict=True)
    return not why and (root / rel).is_file()


def _launched(
    words: list[str], root: Path, whole: list[str], name: str, provided: bool
) -> bool:
    """A package's program reads what it is handed, so it keeps the exemption
    only handed no option and nothing of the plugin's, anywhere in the command.
    """
    if not provided:
        if words[0].startswith(_MARK):
            return _plugin_file(root, words[0])
        if name in _RUNNERS:
            return _simple_words([name, *words[1:]], root, whole)
    if any(_MARK in w for w in whole):
        return False
    return not any(w.startswith("-") for w in words[1:])


def _npx(args: list[str], root: Path, whole: list[str]) -> bool:
    from yvsai.store.plugins import manifest

    p = manifest._parse(args, manifest._NPX_GRAMMAR)
    if p.unknown or p.positional is None:
        return False
    # Known to the grammar, and a line of shell all the same.
    if any(a.partition("=")[0] in ("-c", "--call") for a in args[: p.at]):
        return False
    word = args[p.at]
    body = word[1:] if word.startswith("@") else word
    name = (body.rpartition("@")[0] or body).rsplit("/", 1)[-1]
    # `-p pkg cmd`: the word is a command the package provides.
    return _launched(args[p.at :], root, whole, name, bool(p.specs))


def _uvx(args: list[str], root: Path, whole: list[str], package: bool) -> bool:
    """`uvx` and `uv tool run` run a package, or with `--from` a program it
    provides; `uv run` runs a script or a command (`package=False`)."""
    from yvsai.store.plugins import manifest

    p = manifest._parse(args, manifest._UVX_GRAMMAR)
    if p.unknown or p.positional is None:
        return False
    word = args[p.at]
    froms = any(opt == "--from" for opt, _ in p.specs)
    name = re.split(r"[=@\[<>!~]", word, maxsplit=1)[0] if package else word
    return _launched(args[p.at :], root, whole, name, package and froms)


def _uv(args: list[str], root: Path, whole: list[str]) -> bool:
    from yvsai.store.plugins import manifest

    sub = manifest._after_globals(args, manifest._UV_GLOBALS)
    if not sub:
        return False
    if sub[:2] == ["tool", "run"]:
        return _uvx(sub[2:], root, whole, package=True)
    if sub[0] == "run":
        return _uvx(sub[1:], root, whole, package=False)
    return False


def _named(plan, root: Path) -> tuple[set[tuple[str, str]], set[str]]:
    """What hooks and servers name inside the plugin, and the commands whose
    spelling of its folder this cannot follow."""
    texts = _texts(plan)
    out: set[tuple[str, str]] = set()
    unresolved: set[str] = set()
    for whole, text in texts:
        if not isinstance(text, (str, list)):
            continue
        words, lost = _words(text)
        if lost:
            unresolved.add(whole)
        for word, rooted, loose in words:
            rel, why = _place(root, word, strict=rooted and not loose)
            if why:
                # Spelled through the plugin's folder and
                # reading nothing there: what it names is
                # whatever is put there later.
                unresolved.add(whole)
            if not rel:
                continue
            if why or (root / rel).is_file():
                out.add((rel, why))
            elif rooted:
                out |= _under(root, rel)
    return out, unresolved


def _words(
    text: str | list[str],
) -> tuple[list[tuple[str, bool, bool]], bool]:
    """A list is an argv."""
    if isinstance(text, list):
        words = [_ROOT_REF.sub(_MARK, w) for w in text]
        return _scan(words, _lost(" ".join(words)))
    return _split(_ROOT_REF.sub(_MARK, text))


def _lost(marked: str) -> bool:
    """A spelling of the folder this cannot follow: its name left after the
    substitution, or the folder beside a command substitution."""
    return bool(_ROOT_NAME.search(marked)) or (
        _MARK in marked and ("$(" in marked or "`" in marked)
    )


def _split(marked: str) -> tuple[list[tuple[str, bool, bool]], bool]:
    lost = _lost(marked)
    try:
        lex = shlex.shlex(marked, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        # A quote left open: the shell would refuse it too, but the
        # words are still worth a look
        lost = True
        words = re.split(r"[\s\"'`;|&<>()]+", marked)
    return _scan(words, lost)


def _scan(
    words: list[str], lost: bool
) -> tuple[list[tuple[str, bool, bool]], bool]:
    out = []
    for word in words:
        loose = _MARK in word and bool(_MORE.search(word))
        lost = lost or loose
        for piece in _JOIN.split(word):
            if _MARK in piece:
                rel = piece.rsplit(_MARK, 1)[-1].lstrip("/")
                out.append((rel or ".", True, loose))
            elif piece and not piece.startswith(("-", "/", "~", "$")):
                out.append((piece, False, loose))
    return out, lost


def _place(root: Path, rel: str, strict: bool) -> tuple[str, str]:
    """(relative path, "") for a regular file or folder inside `root`;
    otherwise (`rel`, why) when `strict`, and ("", "") when not."""
    if not rel:
        return ("", "")
    top = root.resolve()
    try:
        target = (root / rel).resolve()
    except (OSError, RuntimeError):
        return (rel, "unreadable") if strict else ("", "")
    if target == top:
        return ("", "")
    if top not in target.parents:
        return (rel, "outside the plugin") if strict else ("", "")
    try:
        st = (root / rel).lstat()
    except OSError:
        return (rel, "missing") if strict else ("", "")
    if stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode):
        return (target.relative_to(top).as_posix(), "")
    return (rel, "not a regular file") if strict else ("", "")


def _under(root: Path, rel: str) -> set[tuple[str, str]]:
    out = set()
    for dirpath, dirnames, filenames in os.walk(root / rel, followlinks=False):
        dirnames.sort()
        for f in filenames:
            p = Path(dirpath) / f
            try:
                if stat.S_ISREG(p.lstat().st_mode):
                    out.add((p.relative_to(root).as_posix(), ""))
            except OSError:
                continue
    return out
