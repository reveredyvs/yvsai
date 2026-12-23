"""What was actually proved this session, and nothing about what it means."""

from __future__ import annotations

import json
import re
import shlex
import time
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths

KEEP = 500

# Where one command ends and the next begins.
_SPLIT = re.compile(r"&&|\|\||[|;\n]")

# What separates the entries in a `checks` field. It is free text and people
# write lists.
_NAMED_SPLIT = re.compile(r",| or |\n")


@dataclass(frozen=True)
class Run:
    command: str
    exit_code: int
    at: float
    started: float = -1.0

    @property
    def began(self) -> float:
        return self.started if self.started >= 0 else self.at


def path() -> Path:
    return paths.session_dir() / "verification.jsonl"


def record(
    command: str,
    exit_code: int,
    at: float | None = None,
    started: float | None = None,
) -> None:
    """Never raises."""
    row = {
        "cmd": str(command or "")[:2000],
        "exit": int(exit_code),
        "at": float(time.time() if at is None else at),
    }
    if started is not None:
        row["started"] = float(started)
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        rows = _read()
        rows.append(row)
        del rows[:-KEEP]
        tmp = p.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
        tmp.replace(p)
    except (OSError, ValueError):
        # ValueError is `session_dir()` refusing to invent a directory
        # before the session row exists
        pass


def _read() -> list[dict]:
    try:
        text = path().read_text(errors="replace")
    except (OSError, ValueError):
        return []
    out: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            # One malformed line does not wedge the rest, the same
            # rule take_inbox() follows for a corrupt message.
            continue
        if isinstance(row, dict) and isinstance(row.get("cmd"), str):
            out.append(row)
    return out


def runs_since(when: float) -> list[Run]:
    """Everything that STARTED at or after `when`, oldest first."""
    runs = [
        Run(
            str(r.get("cmd", "")),
            int(r.get("exit", 1)),
            float(r.get("at", 0)),
            float(r.get("started", -1.0)),
        )
        for r in _read()
    ]
    return [r for r in runs if r.began >= float(when)]


def _tokens(command: str) -> list[list[str]]:
    """Each stage of a command line, as argument tokens."""
    out: list[list[str]] = []
    for stage in _SPLIT.split(str(command or "")):
        stage = stage.strip()
        if not stage:
            continue
        try:
            out.append(shlex.split(stage))
        except ValueError:
            out.append(stage.split())
    return out


def _arglike(tok: str) -> bool:
    """Does this token look like a flag or a path rather than a word?"""
    return tok.startswith("-") or "/" in tok or "=" in tok


def named_checks(checks: str) -> list[str]:
    """The individual entries in a free-text `checks` field, verbatim."""
    return [
        c.strip() for c in _NAMED_SPLIT.split(str(checks or "")) if c.strip()
    ]


def _looks_runnable(entry: str) -> bool:
    """Does this entry name a command a machine could run, or is it prose?"""
    stages = _tokens(entry)
    if not stages or not stages[0]:
        return False
    if not _program_token(stages[0][0]):
        return False
    return any(
        len(stage) < 4 or any(_arglike(t) for t in stage) for stage in stages
    )


# What a program invocation may start with: a lowercase/digit word or a path
# (`git`, `pytest`, `.venv/bin/python`, `~/x`).
_PROG_FIRST = frozenset("abcdefghijklmnopqrstuvwxyz0123456789._~/")


def _program_token(tok: str) -> bool:
    """Does this leading token read as a program to run, not a word?"""
    if not tok:
        return False
    head, sep, _ = tok.partition("=")
    if sep and head and head.replace("_", "").isalnum() and head.isupper():
        return True
    return tok[0] in _PROG_FIRST


def command_checks(checks: str) -> list[str]:
    """The commands a `checks` field names, prose dropped."""
    from yvsai.store import checklist

    return [i.text for i in checklist.parse(checks) if i.kind == "run"]


# `<<EOF`, `<<-EOF`, `<<'EOF'`, `<<"EOF"`
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_]\w*)\2")

# Steps that check nothing: they only arrange for the real one to run, or only
# say something. A named check `cd /repo && pytest -q` is a pytest check.
_SETUP = frozenset(
    {
        "cd",
        "pushd",
        "popd",
        "source",
        ".",
        "export",
        "set",
        "unset",
        "alias",
        "true",
        ":",
        "shopt",
        "ulimit",
        "umask",
        "declare",
        "echo",
        "printf",
        "sleep",
        "clear",
    }
)

# Programs that run their argument and hand back its exit code.
_WRAPPERS = frozenset(
    {"time", "command", "nohup", "exec", "noglob", "builtin", "stdbuf"}
)
_RUNNERS = frozenset({"uv", "poetry", "pipenv", "pdm", "rye", "hatch"})
_PKG = frozenset({"npm", "pnpm", "yarn", "bun"})
_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
_PYTHON = re.compile(r"python[0-9.]*")


def _mask_quotes(line: str) -> str:
    """The line with everything inside quotes blanked, for finding operators
    that are really operators."""
    out, quote = [], None
    for c in line:
        if quote:
            out.append(c if c == quote else " ")
            if c == quote:
                quote = None
            continue
        if c in "'\"":
            quote = c
        out.append(c)
    return "".join(out)


def _strip_heredocs(command: str) -> str:
    """The command with every heredoc BODY removed."""
    out: list[str] = []
    pending: list[tuple[str, bool]] = []
    for line in str(command or "").split("\n"):
        if pending:
            delim, dash = pending[0]
            probe = line.lstrip("\t") if dash else line
            if probe.rstrip() == delim:
                pending.pop(0)
            continue
        out.append(line)
        # Matched on the line itself, since `<<'EOF'` quotes its own
        # delimiter; the mask only says whether the `<<` is outside
        # quotes.
        masked = _mask_quotes(line)
        for m in _HEREDOC.finditer(line):
            if masked[m.start() : m.start() + 2] == "<<":
                pending.append((m.group(3), m.group(1) == "-"))
    return "\n".join(out)


def _split_ops(text: str) -> list[tuple[str, str]]:
    """`(stage, operator after it)` pairs, quote-aware."""
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    i, n, quote = 0, len(text), None
    while i < n:
        c = text[i]
        if quote:
            buf.append(c)
            if c == "\\" and quote == '"' and i + 1 < n:
                buf.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if text[i + 1] != "\n":  # a continued line is one line
                buf.extend((c, text[i + 1]))
            i += 2
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        prev = buf[-1] if buf else ""
        if c == "#" and (not prev or prev in " \t"):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        two = text[i : i + 2]
        if two in ("&&", "||", "|&"):
            out.append(("".join(buf), "|" if two == "|&" else two))
            buf, i = [], i + 2
            continue
        if c == "&":
            if (prev and prev in "<>") or text[i + 1 : i + 2] == ">":
                buf.append(c)
            else:
                out.append(("".join(buf), "&"))
                buf = []
            i += 1
            continue
        if c == "|":
            if prev == ">":  # `>|`, a clobbering redirect
                buf.append(c)
            else:
                out.append(("".join(buf), "|"))
                buf = []
            i += 1
            continue
        if c in ";\n":
            out.append(("".join(buf), ";"))
            buf, i = [], i + 1
            continue
        if c in "()":
            buf.append(" ")
            i += 1
            continue
        buf.append(c)
        i += 1
    out.append(("".join(buf), ""))
    return out


@dataclass(frozen=True)
class Step:
    """One stage of a command line, normalised, and how it sits."""

    tokens: tuple[str, ...]  # normalised; () when it names nothing
    before: str  # the operator ahead of it ("" for the first)
    after: str  # the operator after it ("" for the last)
    proved: bool  # would a zero exit of the whole line prove it?
    negated: bool = False  # `! cmd`: a zero exit means it FAILED


def _assign(tok: str) -> bool:
    head, sep, _ = tok.partition("=")
    return bool(sep) and bool(head) and head.replace("_", "a").isalnum()


def _skip_flags(t: list[str], valued: frozenset[str] = frozenset()) -> None:
    while t and t[0].startswith("-") and t[0] != "-":
        flag = t.pop(0)
        if flag in valued and t:
            t.pop(0)


# A redirection at the start of a token: `>`, `2>`, `>>`, `2>&1`, `&>`, `<`,
# `<<<`. Where the token is ONLY the operator, its target is the next.
_REDIR = re.compile(r"^(?:\d+|&)?(?:>>|>\||>&|<&|<<<|>|<)")


def _without_redirects(tokens: list[str]) -> list[str]:
    """Where output goes is not what ran: `make test 2>&1 > out.log` is `make
    test`."""
    out: list[str] = []
    skip = False
    for tok in tokens:
        if skip:
            skip = False
            continue
        m = _REDIR.match(tok)
        if m:
            skip = m.end() == len(tok)
            continue
        out.append(tok)
    return out


def normalise(tokens: list[str]) -> tuple[str, ...]:
    t = _without_redirects([x for x in tokens if x not in ("{", "}")])
    while t:
        head = t[0]
        if _assign(head):
            t.pop(0)
        elif head == "env":
            t.pop(0)
            _skip_flags(t, frozenset({"-u", "--unset", "-C", "--chdir"}))
        elif head in _WRAPPERS:
            t.pop(0)
            _skip_flags(t)
        elif head == "timeout":
            t.pop(0)
            _skip_flags(t, frozenset({"-s", "--signal", "-k", "--kill-after"}))
            if t:
                t.pop(0)  # the duration
        elif head == "nice":
            t.pop(0)
            _skip_flags(t, frozenset({"-n", "--adjustment"}))
        elif head in _RUNNERS and len(t) > 1 and t[1] == "run":
            del t[:2]
            _skip_flags(t, frozenset({"--with", "--python", "-p"}))
        elif head in ("npx", "bunx"):
            t.pop(0)
            _skip_flags(t)
        else:
            break
    if not t:
        return ()
    prog = t[0]
    if "/" in prog:
        parent, _, name = prog.rpartition("/")
        if parent.rpartition("/")[2] == "bin":
            prog = name
        elif prog.startswith("./"):
            prog = prog[2:]
    if _PYTHON.fullmatch(prog):
        prog = "python"
    t[0] = prog
    if prog == "python" and len(t) >= 3 and t[1] == "-m":
        t = t[2:]
    elif prog in _SHELLS and len(t) >= 2 and not t[1].startswith("-"):
        script = t[1][2:] if t[1].startswith("./") else t[1]
        t = [script, *t[2:]]
    elif prog in _PKG and len(t) >= 3 and t[1] == "run":
        t = [prog, *t[2:]]
    return tuple(t)


def _flags_of(tokens: tuple[str, ...]) -> tuple[bool, bool]:
    """(errexit, pipefail) as a `set` stage switches them on."""
    if not tokens or tokens[0] != "set":
        return False, False
    errexit = pipefail = False
    rest = list(tokens[1:])
    for k, tok in enumerate(rest):
        if tok.startswith("-") and not tok.startswith("--"):
            if "e" in tok[1:]:
                errexit = True
            if "o" in tok[1:] and k + 1 < len(rest):
                errexit = errexit or rest[k + 1] == "errexit"
                pipefail = pipefail or rest[k + 1] == "pipefail"
    return errexit, pipefail


def steps(command: str) -> list[Step]:
    """Every stage of a command line, normalised, with what a zero exit of the
    whole line says about it."""
    staged: list[tuple[tuple[str, ...], str, bool]] = []
    for stage, op in _split_ops(_strip_heredocs(command)):
        stage = stage.strip()
        if not stage:
            continue
        try:
            toks = shlex.split(stage)
        except ValueError:
            toks = stage.split()
        neg = bool(toks) and toks[0] == "!"
        staged.append((normalise(toks[1:] if neg else toks), op, neg))
    if staged:
        toks, _, neg = staged[-1]
        staged[-1] = (toks, "", neg)
    strong: list[bool] = []
    errexit = pipefail = False
    for toks, op, _ in staged:
        e, p = _flags_of(toks)
        errexit, pipefail = errexit or e, pipefail or p
        strong.append(
            op == "&&" or (op == "|" and pipefail) or (op == ";" and errexit)
        )
    out: list[Step] = []
    tail_ok = True  # every operator after this stage is strong
    for k in range(len(staged) - 1, -1, -1):
        toks, op, neg = staged[k]
        if k < len(staged) - 1:
            tail_ok = tail_ok and strong[k]
        before = staged[k - 1][1] if k else ""
        out.append(
            Step(
                tokens=toks,
                before=before,
                after=op,
                proved=tail_ok and before != "||" and not neg,
                negated=neg,
            )
        )
    out.reverse()
    return out


def real_steps(check: str) -> list[tuple[str, ...]]:
    """The steps of a named check that are the check."""
    return [
        s.tokens
        for s in steps(check)
        if s.tokens and s.tokens[0] not in _SETUP
    ]


def unproved(check: str) -> list[str]:
    """One sentence per real step a zero exit of this line would NOT prove,
    saying why."""
    sts = steps(check)
    out = []
    for k, s in enumerate(sts):
        if s.tokens and s.tokens[0] not in _SETUP and not s.proved:
            out.append(f"`{' '.join(s.tokens)}` {_why(s, _next(sts, k))}")
    return out


def _next(sts: list[Step], k: int) -> str:
    if k + 1 < len(sts) and sts[k + 1].tokens:
        return sts[k + 1].tokens[0]
    return ""


def _why(s: Step, nxt: str = "") -> str:
    if s.negated:
        return "is negated with `!`, so a zero exit means it failed"
    if s.before == "||":
        return "comes after `||`, so it may not have run at all"
    if s.after == "|":
        who = f"{nxt}'s" if nxt else "the next program's"
        return f"is piped on, so the exit code was {who}"
    if s.after == "||":
        return "is followed by `||`, which hides a failure"
    if s.after == "&":
        return "was sent to the background, so its exit code was never seen"
    if s.after == ";":
        return "is followed by `;`, so the exit code was the next command's"
    return "is followed by something whose exit code was the line's"


@dataclass(frozen=True)
class Verdict:
    """The newest run that says something about one step of a check."""

    run: Run
    passed: bool
    why: str = ""


def _verdict(step: tuple[str, ...], runs: list[Run]) -> Verdict | None:
    """The newest run that decides `step`; failing that, the newest that only
    mentions it (passed=False, saying why); None when nothing ran it."""
    mention: Verdict | None = None
    for run in reversed(runs):
        sts = steps(run.command)
        for k, s in enumerate(sts):
            if not s.tokens or s.tokens != step:
                continue
            if run.exit_code == 0 and s.proved:
                return Verdict(run, True)
            last = k == len(sts) - 1
            if run.exit_code and last and not s.negated and s.before != "||":
                return Verdict(run, False, f"exited {run.exit_code}")
            if mention is None:
                why = (
                    f"exited {run.exit_code}"
                    if run.exit_code and s.proved
                    else _why(s, _next(sts, k))
                )
                mention = Verdict(run, False, why)
    return mention


def proven_pass(check: str, since: float = 0.0) -> Run | None:
    """The run that proves `check` passed at or after `since`, or None."""
    wanted = real_steps(check)
    if not wanted:
        return None
    runs = runs_since(since)
    newest: Run | None = None
    for step in wanted:
        v = _verdict(step, runs)
        if v is None or not v.passed:
            return None
        if newest is None or v.run.at > newest.at:
            newest = v.run
    return newest


def last_seen(check: str, since: float = 0.0) -> Verdict | None:
    """What the record says about the first step of `check` it cannot prove."""
    runs = runs_since(since)
    for step in real_steps(check):
        v = _verdict(step, runs)
        if v is None or not v.passed:
            return v
    return None
