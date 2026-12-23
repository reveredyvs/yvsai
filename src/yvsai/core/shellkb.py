"""An offline knowledge base for the shell, and the failure→fix lookup."""

from __future__ import annotations

import functools
import gzip
import json
import os
import re
import signal
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

from yvsai.tools.permissions import normalize

# The shell every command in this program runs under.
SHELL = next(
    (
        p
        for p in ("/bin/bash", "/usr/bin/bash", "/bin/sh")
        if os.path.exists(p)
    ),
    "/bin/sh",
)

DATA_PACKAGE = "yvsai.data"
DATA_NAME = "shell.json.gz"

# One or two lines. Wider than this and it stops being a hint.
MAX_CHARS = 200
MAX_LINES = 2


@functools.lru_cache(maxsize=1)
def _data() -> dict:
    try:
        from importlib import resources

        raw = (resources.files(DATA_PACKAGE) / DATA_NAME).read_bytes()
    except (ImportError, FileNotFoundError, ModuleNotFoundError, OSError):
        local = Path(__file__).resolve().parent.parent / "data" / DATA_NAME
        try:
            raw = local.read_bytes()
        except OSError:
            return {
                "meta": {},
                "path": [],
                "commands": {},
                "builtins": {},
                "keywords": {},
                "conditionals": {},
                "packages": {},
            }
    return json.loads(gzip.decompress(raw))


@dataclass(frozen=True)
class CommandInfo:
    """What we know about one command."""

    name: str
    kind: str  # builtin | keyword | path | syntax | test
    summary: str = ""
    usage: str = ""  # synopsis, for builtins
    path: str = ""  # where it actually is, on this machine
    package: str = ""  # what provides it, when it is missing
    note: str = ""  # the gotcha, when there is one

    def line(self) -> str:
        """One-line rendering, for injection or /config."""
        head = f"{self.name}  {self.summary}".strip()
        return f"{head}\n{self.note}" if self.note else head


# ---------------------------------------------------------------------------
# shell syntax the index cannot describe

SYNTAX: dict[str, str] = {
    # redirection
    "2>&1": "redirect stderr to wherever stdout currently goes (order matters: put it after >file)",
    "&>": "redirect both stdout and stderr to a file (bash); portable form is >file 2>&1",
    ">": "redirect stdout to a file, truncating it",
    ">>": "redirect stdout to a file, appending",
    "<": "read stdin from a file",
    "<<": "here-document: feed the following lines until the delimiter as stdin",
    "<<-": "here-document that strips leading tabs from each line",
    "<<<": "here-string: feed one string as stdin",
    "|&": "pipe both stdout and stderr into the next command (bash)",
    "2>/dev/null": "discard stderr only",
    ">/dev/null 2>&1": "discard all output",
    # expansion
    "$(...)": "command substitution; nests and quotes cleanly, unlike backticks",
    "`...`": "old command substitution; use $(...) instead, it nests and escapes sanely",
    "$((...))": "arithmetic expansion",
    "${var:-word}": "use word if var is unset or empty; var is left unchanged",
    "${var:=word}": "use word if var is unset or empty, and assign it to var",
    "${var:?word}": "error out with word if var is unset or empty",
    "${var:+word}": "use word only if var is set and non-empty",
    "${#var}": "length of var in characters",
    "${var#pat}": "strip the shortest matching prefix",
    "${var##pat}": "strip the longest matching prefix (basename-like)",
    "${var%pat}": "strip the shortest matching suffix",
    "${var%%pat}": "strip the longest matching suffix",
    "${var/a/b}": "replace the first a with b",
    "${var//a/b}": "replace every a with b",
    "${var:off:len}": "substring, zero-based",
    '"$@"': "all positional parameters, each one word, quoting preserved — almost always what you want over $*",
    "$?": "exit status of the last command",
    "$$": "PID of the current shell",
    "$!": "PID of the last background command",
    "$0": "name the shell or script was invoked as",
    # options
    "set -e": "exit on the first command that fails (not applied inside conditions, || or if)",
    "set -u": "error on expanding an unset variable",
    "set -o pipefail": "a pipeline fails if any stage fails, not just the last",
    "set -x": "trace each command to stderr before running it",
    "set -euo pipefail": "the strict-mode trio: exit on error, on unset variables, and on any pipeline failure",
}


# ---------------------------------------------------------------------------
# gotchas, attached to the command they belong to

NOTES: dict[str, str] = {
    "cd": "cd inside $(...) or (...) changes only that subshell; the parent directory is unchanged. Chain instead: cd dir && cmd",
    "set": "set -e does not fire inside if/while conditions, || and && chains, or any function called in one. Add -o pipefail or a pipeline's failure is invisible.",
    "xargs": "xargs splits on whitespace, so filenames with spaces break. Use: find … -print0 | xargs -0 …, or find … -exec cmd {} +",
    "find": "-exec must be terminated by \\; (one run per file) or + (batched). Use -print0 with xargs -0 for names with spaces.",
    "cp": "copying a directory needs -r. -a preserves mode, ownership and timestamps.",
    "mv": "across filesystems mv copies then deletes, so it is not atomic and a partial move can be left behind if it is interrupted.",
    "grep": "searching a directory needs -r. grep exits 1 when there were no matches, which is not an error; 2 means a real failure.",
    "sed": "-i edits in place with no backup unless you pass a suffix. Single-quote the script or the shell eats $ and \\.",
    "awk": "single-quote the program or the shell expands $1 before awk sees it. Pass shell values with -v var=value.",
    "rm": "rm has no undo and no trash. -r for directories, -f suppresses the errors that would have warned you.",
    "echo": "echo's handling of -e and backslashes varies between shells; use printf for anything but a plain string.",
    "read": "use read -r or backslashes in the input are eaten; set IFS= to keep leading and trailing whitespace.",
    "test": "quote both sides: [ $x = y ] with an empty x is a syntax error. [[ ]] does not word-split, so prefer it in bash.",
    "tar": "-f must come last among the bundled flags, and its argument is the archive. Modern tar detects compression itself.",
    "chmod": "777 makes a file world-writable; it is almost never the fix. For a script that will not run, 755 is what you want.",
    "kill": "kill asks politely (SIGTERM); -9 cannot be caught, so it skips cleanup and can leave lock files behind.",
    "ln": "ln -s target linkname — target first. A relative target is resolved from the link's directory, not yours.",
    "curl": "-f to fail on HTTP errors, -L to follow redirects, -sS to stay quiet but still show errors.",
    "docker": "docker run publishes nothing unless you pass -p, and a container's filesystem is discarded unless you mount -v.",
    "git": "git checkout/switch discards uncommitted changes in the files it touches. git stash first if you are unsure.",
}


_SKIP_PREFIX = {
    "sudo",
    "env",
    "exec",
    "nohup",
    "setsid",
    "time",
    "command",
    "builtin",
    "doas",
}


_SPLIT = re.compile(r"&&|\|\||[;&|\n]")


def _argv0(command: str) -> str:
    """The program the first stage of a command line runs."""
    st = _stages(command)
    return st[0] if st else ""


def _stages(command: str) -> list[str]:
    """The program each stage runs, in order."""
    s = normalize(command).strip()
    if not s:
        return []
    return [p for p in (_argv0_of(seg) for seg in _SPLIT.split(s)) if p]


def _argv0_of(segment: str) -> str:
    """The program one stage runs."""
    s = segment.strip()
    if not s:
        return ""
    cands: list[str] = []
    for tok in s.split():
        if "=" in tok and re.match(r"^\w+=", tok):
            continue  # VAR=value prefix
        if tok.startswith("-"):
            continue  # a wrapper's own flag
        base = tok.rsplit("/", 1)[-1].strip("'\"")
        if base and base not in _SKIP_PREFIX:
            cands.append(base)
    if not cands:
        return ""
    # `sudo -u someuser git status` leaves `someuser` as the first
    # candidate
    for c in cands:
        if _known(c):
            return c
    return cands[0]


def _known(name: str) -> bool:
    d = _data()
    return (
        name in d.get("builtins", {})
        or name in d.get("keywords", {})
        or bool(_which(name))
        or name in _path_index()
    )


def lookup(command: str) -> CommandInfo | None:
    """What is this command?"""
    if not command or not command.strip():
        return None
    d = _data()

    raw = command.strip()
    if raw in SYNTAX:
        return CommandInfo(raw, "syntax", SYNTAX[raw])
    if raw in d.get("conditionals", {}):
        return CommandInfo(raw, "test", d["conditionals"][raw])

    name = _argv0(command)
    if not name:
        return None

    note = NOTES.get(name, "")
    if name in d.get("builtins", {}):
        e = d["builtins"][name]
        return CommandInfo(
            name, "builtin", e.get("s", ""), e.get("u", ""), note=note
        )
    if name in d.get("keywords", {}):
        return CommandInfo(name, "keyword", d["keywords"][name], note=note)

    where = _which(name)
    if where or name in _path_index():
        return CommandInfo(
            name,
            "path",
            d.get("commands", {}).get(name, ""),
            path=where,
            note=note,
        )

    # Not here: but we may still know what would provide it.
    if pkg := package_for(name):
        return CommandInfo(
            name,
            "path",
            d.get("commands", {}).get(name, ""),
            package=pkg,
            note=note,
        )
    return None


@functools.lru_cache(maxsize=1)
def _path_index() -> frozenset[str]:
    """Names the KB was built with."""
    return frozenset(_data().get("path", ()))


@functools.lru_cache(maxsize=512)
def _which(name: str) -> str:
    """Resolve on the live PATH."""
    if not name or "/" in name:
        return ""
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return ""


@functools.lru_cache(maxsize=1)
def _live_commands() -> tuple[str, ...]:
    """Every command that exists *on this machine* right now."""
    seen: set[str] = set(_data().get("builtins", {}))
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name not in seen:
                        try:
                            if e.is_file() and os.access(e.path, os.X_OK):
                                seen.add(e.name)
                        except OSError:
                            continue
        except OSError:
            continue
    return tuple(sorted(seen))


def suggest(name: str, n: int = 3) -> list[str]:
    """Nearest real commands to a name that does not exist."""
    import difflib

    if not name:
        return []
    name = name.rsplit("/", 1)[-1]
    cands = _live_commands()
    cutoff = 0.45 if len(name) <= 2 else 0.6 if len(name) <= 4 else 0.72
    close = difflib.get_close_matches(name, cands, n=n * 4, cutoff=cutoff)
    # Prefix matches catch truncations (pyth → python3) that edit distance
    # ranks poorly, but they crowd out the answer for a transposition
    pref = [c for c in cands if c.startswith(name) and c != name][:n]
    letters = sorted(name)
    anas = [c for c in cands if sorted(c) == letters and c != name][:n]

    def rank(c: str) -> tuple:
        return (
            0 if sorted(c) == letters else 1,  # transposition first
            -difflib.SequenceMatcher(None, name, c).ratio(),
            0 if c.startswith(name[:2]) else 1,
            len(c),
            c,
        )

    pool = (set(close) | set(pref) | set(anas)) - {name}
    return sorted(pool, key=rank)[:n]


CNF_DB = "/var/lib/command-not-found/commands.db"


@functools.lru_cache(maxsize=1)
def _apt_based() -> bool:
    """Only offer `apt install` where apt is what installs things."""
    return os.path.exists("/usr/bin/apt-get") or os.path.exists("/usr/bin/apt")


@functools.lru_cache(maxsize=1)
def _shipped_packages() -> dict[str, str]:
    out: dict[str, str] = {}
    for pkg, cmds in _data().get("packages", {}).items():
        for c in cmds:
            out.setdefault(c, pkg)
    return out


@functools.lru_cache(maxsize=256)
def package_for(name: str) -> str:
    if not name or not _apt_based():
        return ""
    if os.path.exists(CNF_DB):
        try:
            con = sqlite3.connect(f"file:{CNF_DB}?mode=ro", uri=True)
            rows = con.execute(
                "SELECT p.name, p.priority, p.component FROM commands cm "
                "JOIN packages p ON p.pkgID = cm.pkgID WHERE cm.command = ?",
                (name,),
            ).fetchall()
            con.close()
            if rows:
                # Same deterministic tie-break as the
                # generator.
                rows.sort(key=lambda r: (-(r[1] or 0), len(r[0]), r[0]))
                return rows[0][0]
        except sqlite3.Error:
            pass
    return _shipped_packages().get(name, "")


# Only codes with a meaning of their own.
_EXIT_SPECIAL = {
    1: "general failure (or, for grep/diff, simply 'no match' / 'files differ')",
    2: "misuse of the command — usually a bad flag or a missing argument",
    124: "timed out (the `timeout` command's convention)",
    125: "the `timeout` command itself failed",
    126: "found but not executable — needs chmod +x, or it is a directory",
    127: "command not found — not installed, or not on PATH",
    255: "out-of-range exit status (ssh uses it for its own failures)",
}


def exit_meaning(code: int) -> str | None:
    """What an exit status means, or None for a plain success/failure."""
    try:
        code = int(code)
    except (TypeError, ValueError):
        return None
    if code == 0:
        return None

    if code < 0:  # subprocess convention
        return _signal_meaning(-code, code)
    if code in _EXIT_SPECIAL:
        return _EXIT_SPECIAL[code]
    if 128 < code < 128 + signal.NSIG:  # bash convention
        return _signal_meaning(code - 128, code)
    if 0 < code < 126:
        return f"exit {code} — the command's own failure code"
    return None


def _signal_meaning(sig: int, code: int) -> str:
    try:
        name = signal.Signals(sig).name
    except ValueError:
        return f"killed by signal {sig}"
    why = {
        "SIGINT": " (Ctrl-C)",
        "SIGKILL": " — often the OOM killer",
        "SIGSEGV": " — the program crashed",
        "SIGPIPE": " — its output was closed early, e.g. by `head`",
        "SIGTERM": " (asked to stop)",
        "SIGABRT": " — the program aborted itself",
    }.get(name, "")
    return f"killed by {name}{why}"


@dataclass
class _Ctx:
    """Everything a rule is allowed to look at."""

    command: str  # normalised
    raw: str
    argv0: str  # first stage's program
    stages: tuple[str, ...]  # every stage's program, in order
    error: str
    body: str  # error with the 'error: exit N' line removed
    low: str  # body, lowercased
    code: int


def _fit(text: str) -> str:
    """Hold every hint to the budget."""
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    text = "\n".join(lines[:MAX_LINES])
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1].rstrip() + "…"
    return text


Rule = Callable[[_Ctx], str | None]
RULES: list[tuple[str, Rule]] = []


def rule(name: str) -> Callable[[Rule], Rule]:
    """Register a rule."""

    def deco(fn: Rule) -> Rule:
        RULES.append((name, fn))
        return fn

    return deco


def _has(c: _Ctx, *needles: str) -> bool:
    return any(n.lower() in c.low for n in needles)


# -- syntax the shell rejected before running anything ----------------------


@rule("crlf")
def _crlf(c: _Ctx) -> str | None:
    # Captured verbatim: a script with CRLF endings passes the \r on as
    # part of the last argument.
    if re.search(r"invalid option -- '[\r\n]'", c.error) or re.search(
        r"unexpected argument '-?[^'\s]*[\r\n]'", c.error
    ):
        return (
            "The script has CRLF (Windows) line endings, so \\r is being "
            "passed as an argument.\nFix: sed -i 's/\\r$//' FILE"
        )
    return None


@rule("bad-shebang")
def _bad_shebang(c: _Ctx) -> str | None:
    if _has(c, "cannot execute: required file not found"):
        return (
            "The interpreter on the #! line does not exist (or the file "
            "has CRLF endings).\nCheck: head -1 FILE — then fix the path, "
            "or: sed -i 's/\\r$//' FILE"
        )
    return None


@rule("exec-format")
def _exec_format(c: _Ctx) -> str | None:
    if _has(c, "exec format error", "cannot execute binary file"):
        return (
            "Not runnable on this architecture, and it has no #! line. If "
            "it is a script, add one: #!/usr/bin/env bash"
        )
    return None


@rule("unexpected-eof")
def _unexpected_eof(c: _Ctx) -> str | None:
    m = re.search(r"unexpected EOF while looking for matching `(.)'", c.error)
    if m:
        return (
            f"Unbalanced {m.group(1)} — the command ended with one still "
            f"open. Close it, or escape it if it was meant literally."
        )
    if _has(c, "syntax error: unexpected end of file"):
        return (
            "The command ended mid-construct — an unclosed quote, $( , "
            "if/fi or do/done."
        )
    return None


@rule("syntax-token")
def _syntax_token(c: _Ctx) -> str | None:
    m = re.search(r"syntax error near unexpected token `([^']+)'", c.error)
    if m:
        return (
            f"Syntax error at `{m.group(1)}` — a keyword is missing before "
            f"it (if…then, while…do, case…in) or a quote is unbalanced."
        )
    return None


@rule("ambiguous-redirect")
def _ambiguous_redirect(c: _Ctx) -> str | None:
    if _has(c, "ambiguous redirect"):
        return (
            "The redirect target is unset or contains spaces. Quote it: "
            '> "$file"  — and check the variable is actually set.'
        )
    return None


@rule("test-operator")
def _test_operator(c: _Ctx) -> str | None:
    if re.search(r"\[:? .*unary operator expected", c.error):
        return (
            "An operand was empty, so [ saw a missing argument. Quote it: "
            '[ "$var" = value ], or use [[ ]] which does not word-split.'
        )
    if re.search(r"\[:? .*binary operator expected", c.error):
        return (
            "An unquoted value word-split into several arguments. Quote "
            'it: [ "$var" = value ], or use [[ ]].'
        )
    return None


@rule("arithmetic")
def _arithmetic(c: _Ctx) -> str | None:
    if _has(c, "division by 0"):
        return "Division by zero in $(( )). Guard the divisor before dividing."
    return None


@rule("unbound-variable")
def _unbound(c: _Ctx) -> str | None:
    # 127 here, which is *not* command-not-found
    m = re.search(r"([\w]+): unbound variable", c.error)
    if m:
        return (
            f"set -u is on and ${m.group(1)} is not set. Set it, or use a "
            f'default: "${{{m.group(1)}:-}}"'
        )
    return None


# -- the command itself -----------------------------------------------------


@rule("not-found")
def _not_found(c: _Ctx) -> str | None:
    m = re.search(r"(?:^|: )([^:\s]+): command not found", c.error, re.M)
    if m is None:
        # dash/ash/busybox say "<sh>: <line>: <name>: not found"
        # instead of bash's "command not found".
        m = re.search(r"(?:^|: )([^:\s]+): not found\s*$", c.error, re.M)
    name = m.group(1) if m else ""
    if not name and _has(c, "no such program"):
        name = c.argv0
    if not name:
        return None
    near = suggest(name, 3)
    if near:
        return f"{name} is not installed. Did you mean: {', '.join(near)}?"
    if pkg := package_for(name):
        return (
            f"{name} is not installed. It is provided by the {pkg} "
            f"package: sudo apt install {pkg}"
        )
    return (
        f"{name} is not installed and nothing on PATH is close to it. "
        f"Do not retry — tell the user what is missing."
    )


@rule("apt-root")
def _apt_root(c: _Ctx) -> str | None:
    # Ahead of the generic permission rule: apt's lock failure *is* a
    # permission error, and "you are not root" is the less useful half of
    # it.
    if _has(c, "could not open lock file", "unable to acquire the dpkg"):
        return (
            "Installing packages needs root. Do not run sudo here — ask "
            "the user to run it themselves."
        )
    if _has(c, "a password is required", "no tty present and no askpass"):
        return (
            "sudo needs a password and there is no terminal to type it "
            "into. Ask the user to run this command themselves."
        )
    return None


@rule("permission-exec")
def _permission_exec(c: _Ctx) -> str | None:
    if c.code == 126 and _has(c, "permission denied"):
        m = re.search(r"([^\s:]+): Permission denied", c.error)
        f = m.group(1) if m else "the file"
        return (
            f"{f} is not executable. Run it as: bash {f} — or make it "
            f"executable: chmod +x {f}\nIf you meant to read it: cat {f}"
        )
    return None


@rule("permission")
def _permission(c: _Ctx) -> str | None:
    if _has(c, "permission denied"):
        return (
            "Permission denied — this runs as your user, not root. Ask the "
            "user to run it themselves rather than adding sudo."
        )
    return None


# -- files and paths --------------------------------------------------------


@rule("xargs-split")
def _xargs_split(c: _Ctx) -> str | None:
    if c.code == 123 and "xargs" in c.command:
        return (
            "xargs split the input on whitespace, so names with spaces "
            "broke apart.\nUse: find … -print0 | xargs -0 …   or   "
            "find … -exec cmd {} +"
        )
    return None


@rule("word-splitting")
def _word_splitting(c: _Ctx) -> str | None:
    frags = re.findall(
        r"^\S+: ([^:]+): No such file or directory$", c.body, re.M
    )
    if len(frags) >= 3 and re.search(r"\$\(|`|\$\{?\w", c.command):
        return (
            "An unquoted expansion word-split on spaces into "
            f'{len(frags)} arguments.\nQuote it: "$var" — and iterate with '
            "find … -print0 | while IFS= read -r -d '' f; do …"
        )
    return None


@rule("glob-no-match")
def _glob_no_match(c: _Ctx) -> str | None:
    if re.search(
        r"['\"]?[^'\"\s]*[*?\[][^'\"\s]*['\"]?: No such file", c.body
    ) and re.search(r"[*?]", c.command):
        return (
            "The glob matched nothing, so the shell passed the pattern "
            "through literally. Check the directory first with ls, or "
            "handle the empty case."
        )
    return None


@rule("cp-recursive")
def _cp_recursive(c: _Ctx) -> str | None:
    if _has(c, "-r not specified; omitting directory"):
        return "Copying a directory needs -r: cp -r SOURCE DEST"
    return None


@rule("rm-directory")
def _rm_directory(c: _Ctx) -> str | None:
    if re.search(r"rm: cannot remove '.*': Is a directory", c.error):
        return "Removing a directory needs -r: rm -r DIR  (or rmdir if it is empty)"
    if _has(c, "directory not empty"):
        return "rmdir only removes empty directories. Use: rm -r DIR"
    return None


@rule("grep-directory")
def _grep_directory(c: _Ctx) -> str | None:
    if re.search(r"grep: .*: Is a directory", c.error):
        return "Searching a directory needs -r: grep -r PATTERN DIR"
    return None


@rule("is-a-directory")
def _is_a_directory(c: _Ctx) -> str | None:
    if _has(c, "is a directory"):
        return (
            "That path is a directory, not a file. List it with ls, or "
            "name a file inside it."
        )
    return None


@rule("not-a-directory")
def _not_a_directory(c: _Ctx) -> str | None:
    if _has(c, "not a directory"):
        return (
            "A component of that path is a file, not a directory. Check "
            "the path with: ls -la $(dirname PATH)"
        )
    return None


@rule("mkdir-parent")
def _mkdir_parent(c: _Ctx) -> str | None:
    if re.search(
        r"mkdir: cannot create directory .*: No such file", c.error
    ) or re.search(r"^mkdir: No such file or directory\s*$", c.error, re.M):
        return "The parent directory does not exist. Use: mkdir -p PATH"
    if re.search(
        r"mkdir: cannot create directory .*: File exists", c.error
    ) or re.search(r"^mkdir: .*: File exists\s*$", c.error, re.M):
        return "It already exists. mkdir -p succeeds instead of failing here."
    return None


@rule("cd-subshell")
def _cd_subshell(c: _Ctx) -> str | None:
    if re.search(r"\bcd: ", c.body):
        return None
    if re.search(r"\(\s*cd\s", c.command) and _has(c, "no such file"):
        return (
            "cd inside ( … ) only changed that subshell; the commands "
            "after it ran in the original directory. Chain instead: "
            "cd DIR && cmd"
        )
    return None


@rule("symlink-loop")
def _symlink_loop(c: _Ctx) -> str | None:
    if _has(c, "too many levels of symbolic links"):
        return "That symlink points at itself, directly or in a cycle. Inspect it: ls -l PATH"
    return None


@rule("file-exists")
def _file_exists(c: _Ctx) -> str | None:
    if re.search(
        r"ln: failed to create symbolic link .*: File exists", c.error
    ):
        return "The link name is already taken. Replace it atomically: ln -sfn TARGET LINK"
    if _has(c, "text file busy"):
        return "The file is currently executing. Stop the process, or write to a new name and mv it over."
    return None


@rule("read-only-fs")
def _read_only(c: _Ctx) -> str | None:
    if _has(c, "read-only file system", "read only file system") or re.search(
        r"\berofs\b", c.low
    ):
        from yvsai.core import sandbox

        if sandbox.mode == "workspace":
            if sandbox.tmp_in_force():
                return (
                    "The sandbox fence, not the disk. Writable: this "
                    "command's working directory, and /tmp, which here is "
                    "the session scratch ($TMPDIR). Write under one of "
                    "those."
                )
            return (
                "The sandbox fence, not the disk. Writable: this command's "
                "working directory, and $TMPDIR — /tmp is not, on purpose. "
                "Write under one of those."
            )
        if sandbox.mode == "readonly":
            return (
                "The sandbox is set to readonly: a command writes only the "
                "session scratch, which $TMPDIR names. Write under it, or "
                "ask the user for /set sandbox workspace if writing here is "
                "part of the task."
            )
        return "That filesystem is mounted read-only. Write somewhere else, e.g. under /tmp."
    if _has(c, "no space left on device"):
        return "The disk is full. Check with: df -h — this will keep failing until space is freed."
    return None


# -- tool-specific ----------------------------------------------------------


@rule("find-exec")
def _find_exec(c: _Ctx) -> str | None:
    m = re.search(r"find: missing argument to `(-\w+)'", c.error)
    if m:
        if m.group(1) == "-exec":
            return (
                "find -exec must be terminated: \\; runs once per file, + "
                "batches them. e.g. find . -name '*.py' -exec grep X {} +"
            )
        return f"find's {m.group(1)} needs an argument after it."
    if _has(c, "find: paths must precede expression"):
        return (
            "find takes the path first, then the tests: find PATH -name "
            "'PATTERN' — and the pattern must be quoted."
        )
    return None


@rule("sed-script")
def _sed_script(c: _Ctx) -> str | None:
    if re.search(r"sed: .*unterminated `(\w)' command", c.error):
        return (
            "The sed script is missing its closing delimiter — s/a/b/ "
            "needs the final /. Single-quote the whole script."
        )
    if _has(c, "sed: -e expression", "unknown option to `s'"):
        if _has(c, "unknown option to `s'"):
            return (
                "The replacement contains an unescaped / — use a different "
                "delimiter: sed 's|a|b|'"
            )
        return (
            "sed rejected the script. Single-quote it so the shell does "
            "not touch $ and \\, and check the delimiters."
        )
    return None


@rule("awk-script")
def _awk_script(c: _Ctx) -> str | None:
    if re.search(r"awk: (?:cmd\. line|line) \d+:", c.error) or _has(
        c, "awk: syntax error"
    ):
        return (
            "The awk program is malformed — usually an unclosed { } or a "
            "quote the shell ate. Single-quote the program."
        )
    return None


@rule("tar-archive")
def _tar(c: _Ctx) -> str | None:
    if _has(c, "does not look like a tar archive"):
        return (
            "Not a tar archive, or the wrong decompression flag. Check "
            "what it is with: file ARCHIVE"
        )
    if re.search(r"tar: .*: Cannot open: No such file", c.error):
        return "The archive path is wrong. tar's -f flag must come last and take the archive name."
    return None


@rule("make")
def _make(c: _Ctx) -> str | None:
    if _has(c, "missing separator"):
        return (
            "Makefile recipe lines must start with a TAB, not spaces. "
            "Fix: sed -i 's/^    /\\t/' Makefile"
        )
    if _has(c, "no rule to make target"):
        return "No such target. List them with: make -qp | grep '^[a-z].*:' — or read the Makefile."
    if _has(c, "no targets specified and no makefile found"):
        return "There is no Makefile here. Check the directory, or the build uses something else."
    return None


@rule("git")
def _git(c: _Ctx) -> str | None:
    if "git" not in c.stages:
        return None
    # git's own "The most similar command is …" is better than anything we
    # could add, so stay out of the way.
    if _has(c, "is not a git command"):
        return None
    if _has(c, "not a git repository"):
        return "Not inside a git repository. cd to the repo, or start one with: git init"
    if _has(c, "unmerged files", "fix them up in the work tree"):
        return (
            "A merge is unresolved. Edit the conflicted files, then: git "
            "add FILE && git commit  — or abandon it with: git merge --abort"
        )
    if _has(c, "automatic merge failed", "conflict (content)"):
        return (
            "Merge conflicts. Find them with: git diff --name-only "
            "--diff-filter=U — resolve, git add, then git commit."
        )
    if _has(c, "no configured push destination"):
        return "No remote is configured. Add one: git remote add origin URL"
    if _has(c, "has no upstream branch"):
        return (
            "This branch has no upstream. Push with: git push -u origin HEAD"
        )
    if re.search(r"pathspec '.*' did not match any file", c.error):
        return (
            "git does not know that path or branch. For a new branch use "
            "git checkout -b NAME; for a file, check it exists and is tracked."
        )
    if _has(c, "no stash entries found"):
        return "The stash is empty — there is nothing to pop."
    if _has(c, "please tell me who you are"):
        return (
            "git needs an identity: git config user.email you@example.com "
            "&& git config user.name 'Your Name'"
        )
    if _has(c, "updates were rejected"):
        return (
            "The remote has commits you do not. Integrate them first: git "
            "pull --rebase — then push."
        )
    return None


@rule("python")
def _python(c: _Ctx) -> str | None:
    m = re.search(r"ModuleNotFoundError: No module named '([^']+)'", c.error)
    if m:
        return (
            f"The {m.group(1)} module is not installed in this "
            f"interpreter. Check which one is running: python3 -c "
            f"'import sys; print(sys.executable)'"
        )
    if _has(c, "externally-managed-environment"):
        return (
            "This Python is managed by the distro. Use a virtualenv: "
            "python3 -m venv .venv && .venv/bin/pip install PKG"
        )
    if re.search(r"^SyntaxError: ", c.error, re.M):
        return None  # the traceback already points at the line
    return None


@rule("node")
def _node(c: _Ctx) -> str | None:
    if re.search(r"Cannot find module '([^']+)'", c.error):
        return (
            "That module is not installed here. Install it: npm install NAME"
        )
    if _has(c, "could not read package.json", "enoent"):
        if "npm" in c.command:
            return "There is no package.json in this directory. cd to the project root first."
    return None


@rule("jq")
def _jq(c: _Ctx) -> str | None:
    if _has(c, "jq: parse error"):
        return (
            "The input is not valid JSON. Look at it first: head -c 200 FILE"
        )
    if _has(c, "jq: error", "compile error"):
        return (
            "The jq filter is malformed. Single-quote it so the shell "
            "leaves it alone: jq '.a.b' FILE"
        )
    return None


@rule("network")
def _network(c: _Ctx) -> str | None:
    if _has(
        c,
        "could not resolve host",
        "name or service not known",
        "temporary failure in name resolution",
    ):
        return (
            "DNS could not resolve that host. Check the spelling, and "
            "whether this machine has network access at all."
        )
    if _has(c, "connection refused", "failed to connect"):
        return (
            "Nothing is listening there. Check the port and that the "
            "service is running: ss -ltnp | grep PORT"
        )
    if _has(c, "connection timed out", "operation timed out"):
        return (
            "The host did not answer — firewalled, or not reachable from here."
        )
    if _has(c, "certificate verify failed", "ssl certificate problem"):
        return "TLS verification failed. Do not disable it; find out why the certificate is untrusted."
    return None


@rule("systemctl")
def _systemctl(c: _Ctx) -> str | None:
    if _has(c, "could not be found") and "systemctl" in c.command:
        return "No such unit. List what exists: systemctl list-units --type=service"
    return None


@rule("invalid-option")
def _invalid_option(c: _Ctx) -> str | None:
    m = re.search(
        r"(?:invalid|unrecognized) (?:option|argument)\s*--\s*'?([^'\s]+)'?",
        c.error,
        re.I,
    ) or re.search(
        r"(?:invalid|unrecognized) (?:option|argument)\s*:?\s*'?(--?[\w-]+)'?",
        c.error,
        re.I,
    )
    # uutils coreutils (Ubuntu's own since 25.10) parses with clap: "error
    clap = re.search(r"unexpected argument '(--?[\w-]+)' found", c.error)
    m = m or clap
    usage = re.search(r"^Usage: ([a-zA-Z][\w.+-]*) ", c.body, re.M)
    # The program that complained names itself in its own message. Taking
    # it from the command instead blamed `echo` for `echo a | xargs
    # --nosuchflag`.
    prog = (
        (usage.group(1) if clap and usage else "")
        or _complainer(c)
        or (c.stages[-1] if c.stages else "")
        or "the command"
    )
    if not m:
        if _has(c, "unknown gnu long option"):
            return f"{prog} rejected one of those flags. Check the real ones: {prog} --help"
        return None
    flag = m.group(1)
    if not flag.startswith("-"):
        flag = f"-{flag}"
    return (
        f"{prog} does not accept {flag}. Check the real flags: {prog} --help"
    )


def _complainer(c: _Ctx) -> str:
    for line in c.body.splitlines():
        m = re.match(r"^([a-zA-Z][\w.+-]*): ", line.strip())
        if m and m.group(1) not in (
            "error",
            "Try",
            "bash",
            "sh",
            "usage",
            "Usage",
            "hint",
            "fatal",
            "warning",
        ):
            return m.group(1)
    return ""


# -- the ones that are only visible in the exit status ----------------------


@rule("grep-no-match")
def _grep_no_match(c: _Ctx) -> str | None:
    # grep exits 1 with no output when it simply found nothing. A model
    # that reads "exit 1" as breakage will retry a command that worked
    # perfectly.
    last = c.stages[-1] if c.stages else ""
    if (
        c.code == 1
        and not c.body.strip()
        and last in ("grep", "egrep", "fgrep", "rg", "ag")
    ):
        return (
            f"{last} found no matches. That is exit 1, not a failure — the "
            f"search simply came up empty."
        )
    return None


@rule("timeout")
def _timeout(c: _Ctx) -> str | None:
    if c.code == 124 and "timeout" in c.command:
        return "The command hit its timeout and was killed. It needs longer, or it is stuck."
    if _has(c, "timed out after"):
        return (
            "It exceeded the timeout. If this is genuinely long-running, "
            "say so rather than re-running the same command."
        )
    return None


@rule("sigpipe")
def _sigpipe(c: _Ctx) -> str | None:
    if c.code in (141, -13) or _has(c, "broken pipe"):
        return (
            "The reader closed the pipe first — normal when piping into "
            "head. Not a failure unless the output was incomplete."
        )
    return None


@rule("signal")
def _signal(c: _Ctx) -> str | None:
    if c.code < 0 or 128 < c.code < 128 + signal.NSIG:
        m = exit_meaning(c.code)
        if m and "killed by" in m:
            return f"The command was {m}."
    return None


@rule("no-such-file")
def _no_such_file(c: _Ctx) -> str | None:
    if not _has(c, "no such file or directory"):
        return None
    # The path is whatever sits immediately before the complaint.
    m = (
        re.search(r"to '([^']+)': No such file or directory", c.body)
        or re.search(r"['\"]([^'\"]+)['\"]: No such file or directory", c.body)
        or re.search(r"([^:\s]+): No such file or directory", c.body)
    )
    if not m:
        return "That path does not exist. Check the parent directory with ls before retrying."
    path = m.group(1).strip()
    # Some programs put a phrase where the path goes so keep the last word.
    if " " in path:
        path = path.rsplit(" ", 1)[-1]
    parent = path.rsplit("/", 1)[0] if "/" in path else "."
    return (
        f"{path} does not exist. List what is actually there: "
        f"ls -la {parent or '/'}"
    )


@rule("kill-no-process")
def _kill_no_process(c: _Ctx) -> str | None:
    if _has(c, "no such process"):
        return "That PID is not running any more. Find the real one: pgrep -a NAME"
    return None


@rule("heredoc")
def _heredoc(c: _Ctx) -> str | None:
    m = re.search(
        r"here-document at line \d+ delimited by end-of-file "
        r"\(wanted `([^']+)'\)",
        c.error,
    )
    if m:
        return (
            f"The here-doc was never closed: {m.group(1)} must sit alone at "
            f"the start of a line, with no leading or trailing spaces."
        )
    return None


@rule("exit-code")
def _exit_code(c: _Ctx) -> str | None:
    """Last resort, and only when the command said nothing at all."""
    if c.body.strip():
        return None
    # 1 and 2 mean "it failed" and "you used it wrong"; every other code
    # below 126 means only "the program's own convention".
    if c.code in (1, 2) or 0 <= c.code < 126:
        return None
    m = exit_meaning(c.code)
    return f"exit {c.code}: {m}" if m else None


_EXIT_LINE = re.compile(r"^\s*error: exit (-?\d+)\s*$", re.M)


# -- the second tier: what a failure RESEMBLES ------------------------------
RESEMBLE_FLOOR = 0.50


def rule_texts() -> dict[str, str]:
    """Rule name → its own words: the strings inside its function."""
    import ast
    import inspect
    import textwrap

    out: dict[str, str] = {}
    for name, fn in RULES:
        words = [name.replace("-", " ")]
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        except (OSError, SyntaxError, TypeError):
            out[name] = words[0]
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = " ".join(node.value.split())
                if len(text) > 3:
                    words.append(text)
        out[name] = " ".join(words)[:1200]
    return out


def hint_line(name: str) -> str:
    """The first sentence of a rule's hint: its longest string constant's first
    line, which is how every rule here is written."""
    import ast
    import inspect
    import textwrap

    fn = next((f for n, f in RULES if n == name), None)
    if fn is None:
        return ""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, SyntaxError, TypeError):
        return ""
    best = ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if len(node.value) > len(best):
                best = node.value
    return best.strip().split("\n")[0].strip()


def resembles(hits) -> str | None:
    for h in hits or []:
        if float(getattr(h, "score", 0.0)) < RESEMBLE_FLOOR:
            break
        name = str(getattr(h, "slug", ""))
        line = hint_line(name)
        if not line:
            continue
        return f"this resembles: {name} — {line}"
    return None


def diagnose(command: str, error: str, exit_code: int = 0) -> str | None:
    """The hook: a failed command in, the fix out."""
    if not error or not error.strip():
        return None

    code = int(exit_code or 0)
    if not code and (m := _EXIT_LINE.search(error)):
        code = int(m.group(1))

    body = _EXIT_LINE.sub("", error).strip()
    stages = _stages(command or "")
    ctx = _Ctx(
        command=normalize(command or ""),
        raw=command or "",
        argv0=stages[0] if stages else "",
        stages=tuple(stages),
        error=error,
        body=body,
        low=body.lower(),
        code=code,
    )

    for _name, fn in RULES:
        try:
            hit = fn(ctx)
        except Exception:  # noqa: BLE001
            continue
        if hit:
            return _fit(hit)
    return None


# ---------------------------------------------------------------------------


def stats() -> dict:
    """Counts, for /config."""
    d = _data()
    commands = d.get("commands", {})
    path = d.get("path", [])
    pkgs = d.get("packages", {})
    return {
        "commands": len(path),
        "described": len(commands),
        "coverage": f"{100 * len(commands) // max(1, len(path))}%",
        "builtins": len(d.get("builtins", {})),
        "keywords": len(d.get("keywords", {})),
        "test_primaries": len(d.get("conditionals", {})),
        "syntax": len(SYNTAX),
        "notes": len(NOTES),
        "rules": len(RULES),
        "packages": len(pkgs),
        "package_commands": sum(len(v) for v in pkgs.values()),
        "generated": d.get("meta", {}).get("generated", ""),
        "built_on": d.get("meta", {}).get("os", ""),
    }
