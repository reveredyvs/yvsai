"""Command approval."""

from __future__ import annotations

import fnmatch
import os
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

_YOLO_FROZEN: bool = os.getenv("YVSAI_YOLO", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

from yvsai import paths
from yvsai.mcp.manager import SEPARATOR
from yvsai.store import config_io
from yvsai.core import provenance


# Per call, not frozen at import


def config_dir():
    return paths.home()


def allowlist_file():
    return paths.allowlist_file()


_ALLOW_HEADER = """yvsai — what you have permanently approved.
Delete a line to revoke it; /perms clear wipes the file.

  patterns  classes of dangerous shell command
  commands  exact commands allowed without a prompt
  tools     "tool:target" for one target, "tool:*" for every call"""


# Files the agent must never write: they encode the policy that governs it.
def protected_paths() -> tuple[str, ...]:
    """Computed on every call, never frozen at import."""
    return (
        str(paths.allowlist_file()),
        str(paths.settings_file()),
        # mcp.json names commands to execute.
        str(paths.mcp_file()),
        # hooks.json names programs to run when something happens
        str(paths.hooks_file()),
        # The bot token and the peer list. Writing it is how something
        # adds itself to "nobody can interact with the bot other than
        # me".
        str(paths.telegram_file()),
        # The phone daemon's socket key and its topic map.
        str(paths.telegram_socket_key()),
        str(paths.telegram_topics_file()),
        # The plaintext key store.
        str(paths.keys_file()),
        # What the model is TOLD, not only what it is allowed. The home
        # and project soul are the prompt.
        str(paths.soul_file()),
        str(paths.providers_file()),
        str(paths.mcp_env_file()),
        str(paths.goals_file()),
        # A local model's launch line (`/model flags`): words this
        # program puts on llama-server's command line at every load.
        str(paths.model_flags_file()),
        str(paths.dream_file(paths.current_scope())),
        str(paths.plugins_dir() / "installed.json"),
        str(paths.telemetry_dir() / "tickets.json"),
        # The skins fitted to the terminal's own background (`ground
        # auto`)
        str(paths.theme_fit_file()),
        str(paths.trusted_file()),
        *(
            str(p)
            for p in (
                paths.project_soul_file(),
                paths.project_settings_file(),
                paths.project_mcp_file(),
            )
            if p is not None
        ),
    )


def protected_dirs() -> tuple[str, ...]:
    """Places nothing may WRITE, where reading is ordinary."""
    return (
        str(paths.cron_dir()),
        str(paths.skills_dir()),
        str(paths.global_memory_dir()),
        str(paths.project_memory_dir(paths.current_scope())),
        str(paths.cron_unheard_dir()),
        # The llama.cpp build and the X server, which this program
        # downloads and then RUNS
        str(paths.bin_dir()),
        # Speech recognition's environment and models (`/voice
        # install`).
        str(paths.voice_dir()),
        # The subscription proxy's config and the tokens of every
        # account signed in through it (`core/cliproxy.py`).
        str(paths.subscription_dir()),
        # The user's own subagent types. A type's body reaches a child
        # as this program's text, outside any envelope, and a type sets
        # whether the child may write.
        str(paths.agent_types_dir()),
        # The user's own themes.
        str(paths.themes_dir()),
        # The user's own output styles.
        str(paths.output_styles_dir()),
        # The agent tree with no session.
        str(paths.unscoped_agents_dir()),
        # Installed plugins. A plugin's hook commands, MCP servers and
        # `bin/` programs are run by this program and its SKILL.md
        # files are live.
        str(paths.plugins_dir()),
        # The security review's findings and its record of what it has
        # read.
        str(paths.security_dir(paths.current_scope())),
        str(paths.telemetry_dir()),
        str(paths.doctor_dir()),
        # The user's own workflows and the remembered yes to a
        # repository's.
        str(paths.user_workflows_dir()),
        str(paths.session_workflows_dir()),
        # The phone daemon's state: a file written into its queue is a
        # message from the phone nobody sent, run as the user's own
        # words
        str(paths.telegram_dir()),
        *(
            str(d)
            for d in (
                paths.project_skills_dir(),
                paths.project_agent_types_dir(),
            )
            if d is not None
        ),
    )


def _every_project(words: list) -> str | None:
    """The protected folder of any project a command's words name, or None."""
    root = str(paths.projects_root())
    floor = len(_segments(str(paths.home())))
    for segs, end in _placings(words, _segments(root), floor):
        if end < 0:
            return root
        rest = segs[end:]
        wj = next((i for i, s in enumerate(rest) if _wild(s)), None)
        n, above = None, False
        if wj is not None and wj <= 1:
            n = -1
        elif len(rest) <= 1:
            n, above = len(rest), True
        elif (
            _could_be(rest[1], "cron")
            or _could_be(rest[1], "memory")
            or _could_be(rest[1], "security")
            or _could_be(rest[1], "skills")
            or _could_be(rest[1], "agents")
        ):
            n = 2
        elif _could_be(rest[1], "mcp.json"):
            n = 2
        elif _could_be(rest[1], "sessions"):
            if wj is not None and wj <= 3:
                n = -1
            elif len(rest) <= 3:
                n, above = len(rest), True
            elif _could_be(rest[3], "agents") or _could_be(
                rest[3], "workflows"
            ):
                n = 4
        if n is None:
            continue
        if n < 0 or any(_GLOBBY.search(s) for s in rest[:n]):
            return root
        named = "/".join([root, *rest[:n]])
        return named + "/" if above else named
    return None


# What ends a word in a command, for reading the paths in it: a space, an
# operator, a redirect, a quote, the `=` of an option's value, and a
# parenthesis
_WORD_CUT = re.compile(r"[\s;|&<>'\"`=)]+|(?<![?*+@!])\(")
# What makes one segment of a path a pattern rather than a name.
_GLOBBY = re.compile(r"[*?\[\]{}()]")
# An extended glob, which nothing here reads: it could be any name.
_EXTGLOB = re.compile(r"[?*+@!]\(")
# A `~` the shell may expand: at a word's start, after a brace's comma, a `:`
# or an `=`
_TILDE = re.compile(r"~([A-Za-z_][A-Za-z0-9_.-]*)?(?=/)")
# Character classes, for a bracket expression; the names a protected folder is
# spelled with are ASCII, and that is all these need to hold.
_CLASSES = {
    "alpha": "a-zA-Z",
    "digit": "0-9",
    "alnum": "a-zA-Z0-9",
    "upper": "A-Z",
    "lower": "a-z",
    "xdigit": "0-9A-Fa-f",
    "word": r"\w",
    "space": r"\s",
    "blank": r" \t",
    "punct": re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"),
    "cntrl": r"\x00-\x1f\x7f",
    "graph": r"\x21-\x7e",
    "print": r"\x20-\x7e",
}


def _wild(seg: str) -> bool:
    """A segment whose expansion may hold a slash, so the shell decides how
    many folders it stands for: a variable, a globstar, a brace the split on
    slashes cut in two."""
    return "$" in seg or "**" in seg or seg.count("{") != seg.count("}")


def _braces(seg: str, limit: int = 64) -> list[str] | None:
    """The words a brace in one segment expands to, or None where that cannot
    be told here."""
    depth, start = 0, -1
    for i, c in enumerate(seg):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}" and depth:
            depth -= 1
            if depth:
                continue
            body, parts, d, cut = seg[start + 1 : i], [], 0, 0
            for j, ch in enumerate(body):
                d += (ch == "{") - (ch == "}")
                if ch == "," and d == 0:
                    parts.append(body[cut:j])
                    cut = j + 1
            if not parts:
                if ".." in body:
                    return None
                continue
            parts.append(body[cut:])
            out: list[str] = []
            for part in parts:
                more = _braces(seg[:start] + part + seg[i + 1 :], limit)
                if more is None or len(out) + len(more) > limit:
                    return None
                out += more
            return out
    return [seg]


def _glob_re(pat: str) -> re.Pattern | None:
    """The shell's reading of a pattern as a regular expression, or None where
    it cannot be read here. fnmatch is not the shell's matcher."""
    out, i, n = [], 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j, items, neg = i + 1, [], False
            if j < n and pat[j] in "!^":
                neg, j = True, j + 1
            first = True
            while j < n and (pat[j] != "]" or first):
                first = False
                if pat.startswith("[:", j):
                    end = pat.find(":]", j + 2)
                    cls = _CLASSES.get(pat[j + 2 : end]) if end > 0 else None
                    if cls is None:
                        return None
                    items.append(cls)
                    j = end + 2
                elif pat.startswith(("[=", "[."), j):
                    return None
                elif j + 2 < n and pat[j + 1] == "-" and pat[j + 2] != "]":
                    items.append(
                        f"{re.escape(pat[j])}-{re.escape(pat[j + 2])}"
                    )
                    j += 3
                else:
                    items.append(re.escape(pat[j]))
                    j += 1
            if j >= n:
                out.append(re.escape("["))
            else:
                out.append("[" + "^" * neg + "".join(items) + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out), re.IGNORECASE | re.DOTALL)
    except re.error:
        return None


def _could_be(seg: str, name: str) -> bool:
    """Whether the shell could spell this segment as `name`."""
    if _EXTGLOB.search(seg):
        return True
    alts = _braces(seg)
    if alts is None:
        return True
    for alt in alts:
        if not re.search(r"[*?\[]", alt):
            if alt == name:
                return True
            continue
        rx = _glob_re(alt)
        if rx is None or rx.fullmatch(name):
            return True
    return False


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def _home_tilde(m: re.Match) -> str:
    if not m.group(1):
        return str(Path.home())
    full = os.path.expanduser("~" + m.group(1))
    return full if not full.startswith("~") else m.group(0)


def _path_words(n: str) -> list[list[str]]:
    """Every path in `n`, the way the shell will spell it, as segments."""
    out = []
    for word in _WORD_CUT.split(n):
        word = _TILDE.sub(_home_tilde, word)
        if "/" not in word:
            continue
        raw = [s for s in word.split("/") if s not in ("", ".")]
        resolved: list[str] = []
        built = False
        for s in raw:
            if s == ".." and resolved and resolved[-1] != ".." and not built:
                resolved.pop()
                continue
            built = built or _wild(s)
            resolved.append(s)
        out.append(resolved)
        if resolved != raw:
            out.append(raw)
    return out


def _placings(words: list, base: list[str], floor: int, opaque=True):
    """Each (segments, end) where `base` could stand in a word: `end` is the
    index after it, or -1 where a segment the shell builds stands inside the
    state home, which is the program's."""
    home_n = len(_segments(str(paths.home())))
    for segs in words:
        for off in range(len(segs)):
            k = _match(
                segs[off:], base, home_n, floor, 0, False, opaque, False
            )
            if k is not None:
                yield segs, (off + k if k >= 0 else -1)


def _seen_of(seg: str) -> str | None:
    """A built segment as a pattern, its variables read as `*`; None where no
    text of its own is left to agree with anything."""
    g = re.sub(r"\$(?:\{[^}]*\}|\w+|.?)", "*", seg)
    return g if g.strip("*") else None


def _match(
    segs,
    base,
    home_n: int,
    floor: int,
    at: int,
    jumped: bool,
    opaque: bool,
    named: bool,
) -> int | None:
    """Where `base[at:]` ends in `segs`, read from its start: the index after
    it; -1 where a built segment stands inside the state home; None where it
    cannot be placed."""
    i = 0
    while at < len(base):
        if i >= len(segs):
            return None
        s = segs[i]
        if _wild(s):
            if at >= home_n and named:
                return -1
            for j in range(at, floor + 1):
                k = _match(
                    segs[i + 1 :], base, home_n, floor, j, True, opaque, named
                )
                if k is not None:
                    return k if k < 0 else i + 1 + k
            # The state home's own name, one past the floor
            g = _seen_of(s)
            agrees = _could_be(g, base[at]) if g else opaque and not jumped
            if at == floor and agrees:
                k = _match(
                    segs[i + 1 :],
                    base,
                    home_n,
                    floor,
                    at + 1,
                    jumped,
                    opaque,
                    True,
                )
                if k is not None:
                    return k if k < 0 else i + 1 + k
            return None
        if not _could_be(s, base[at]):
            return None
        named = named or at == home_n - 1
        i, at = i + 1, at + 1
    return i


# Where a folder's name ends in a command: wherever no character that could
# carry the name on follows.
_DIR_END = r"(?![\w.-])"
# What a path in a command can carry that the shell rewrites before the program
# sees it: a glob, a brace, a variable, an escape.
_SHELL_BUILT = re.compile(r"[*?\[{$\\]")

# The flags an interpreter may carry ahead of a skill's script, as whole
# tokens: unbuffered, no bytecode, optimise, quiet, skip the first line, trace.
_HARMLESS_FLAGS = r"(?:\s+-[uBOqxv]{1,3})*"

# Where a command starts, for the one ALLOW that reads command position.
_RUN_START = (
    r"(?:^|&&|\|\||(?<![<>&|])[;&|]|\n|\$\()\s*"
    r"(?:timeout\s+\d+(?:\.\d+)?[smhd]?\s+)?"
)

# What runs a script by its path: the interpreters a skill's body names.
_INTERPRETER = (
    r"(?:python[\d.]*|bash|sh|zsh|dash|node|bun|ruby|perl|php|lua"
    r"|deno\s+run|uv\s+run)"
)


def _names_dir(d: str, n: str) -> bool:
    return re.search(re.escape(d) + _DIR_END, n) is not None


def _skill_runs_out(n: str) -> str:
    """`n` with every run of an installed skill's script taken out."""
    roots = [str(paths.skills_dir())]
    if (ours := paths.project_skills_dir()) is not None:
        roots.append(str(ours))
    spelled = {r.replace(str(Path.home()), "~") for r in roots}
    for r in sorted(set(roots) | spelled, key=len, reverse=True):
        pat = re.compile(
            "("
            + _RUN_START
            + rf"(?:{_INTERPRETER}{_HARMLESS_FLAGS}\s+)?)"
            + re.escape(r)
            + r"/([^\s'\"`;|&<>()]+)"
        )

        def out(m: re.Match) -> str:
            parts = m.group(2).split("/")
            if (
                parts[0].startswith(".")
                or ".." in parts
                or len(parts) < 2
                or _SHELL_BUILT.search(m.group(2))
            ):
                return m.group(0)
            return m.group(1) + "a-skill-script"

        n = pat.sub(out, n)
    return n


def _plugin_runs_out(n: str) -> str:
    """`n` with every run of an enabled plugin's program taken out."""
    try:
        from yvsai.store.plugins import fence

        programs = fence.program_paths()
    except Exception:  # noqa: BLE001
        return n
    home = str(Path.home())
    for full in programs:
        spellings = {full}
        if full.startswith(home + "/"):
            spellings.add("~" + full[len(home) :])
        for r in spellings:
            pat = re.compile(
                "("
                + _RUN_START
                + rf"(?:{_INTERPRETER}{_HARMLESS_FLAGS}\s+)?)"
                + re.escape(r)
                + r"(?=[\s;|&)]|$)"
            )
            n = pat.sub(lambda m: m.group(1) + "a-plugin-program", n)
    return n


# Said after a refusal that the plugin's variables, written in, decided.
_PLUGIN_VARS_READ = (
    " The command was read with the plugin's variables written in "
    "($CLAUDE_PLUGIN_ROOT, $CLAUDE_PLUGIN_DATA, $TMPDIR and their kind), "
    "as the shell will expand them."
)


def _plugin_vars_in(cmd: str) -> tuple[str, str]:
    """`fence.spelled_out(cmd)`, or the command as it is where there are no
    plugins to ask."""
    try:
        from yvsai.store.plugins import fence

        return fence.spelled_out(cmd)
    except Exception:  # noqa: BLE001
        return cmd, ""


def touches_protected_dir(cmd: str, runs: bool = False) -> str | None:
    """The protected folder `cmd` names, or None."""
    n = _unquoted(normalize(_plugin_vars_in(cmd)[0]))
    if runs:
        n = _plugin_runs_out(_skill_runs_out(n))
    words = _path_words(n)
    state = str(paths.home())
    # A built segment may stand for the folders above the state home's own
    # name, never for it: what is seen must name the state home.
    floor = len(_segments(state)) - 1
    for d in protected_dirs():
        short = d.replace(str(Path.home()), "~")
        if _names_dir(d, n) or _names_dir(short, n):
            return short
        if next(_placings(words, _segments(d), floor), None) is not None:
            return short
    # The state home itself: a copy of a folder named `skills` into it is
    # that folder.
    for segs, end in _placings(words, _segments(state), floor, False):
        if end == len(segs):
            return state.replace(str(Path.home()), "~") + "/"
    if hit := _every_project(words):
        return hit.replace(str(Path.home()), "~")
    return None


def _holds_programs(hit: str) -> bool:
    """Whether a hit from `touches_protected_dir` is the folder of installed
    programs, in either spelling that function returns."""
    d = str(paths.bin_dir())
    return hit in (d, d.replace(str(Path.home()), "~"))


def _holds_voice(hit: str) -> bool:
    """Whether a hit from `touches_protected_dir` is speech recognition's
    folder, in either spelling that function returns."""
    return hit in _spellings(paths.voice_dir())


# The speech folder's sentence, for the shell and the file tools alike. Like
# the installed programs', it says the command NAMES the folder.
_VOICE_DOOR = (
    "it holds the speech server's environment and models, which this "
    "program runs; /voice install, typed by the person, is the only "
    "way to write there"
)


def _holds_plugins(hit: str) -> bool:
    """Whether a hit from `touches_protected_dir` is the plugins folder, in
    either spelling that function returns."""
    return hit in _spellings(paths.plugins_dir())


# The plugins folder's sentence, shared by the shell's refusal and the file
# tools'.
_PLUGINS_DOORS = (
    "Installing, updating and removing one is /plugin, typed by the "
    "person, or plugin_install, which shows the person every command it "
    "runs and asks."
)


def protected_dir_refusal(d: str) -> str:
    """What a shell command is told about a folder on `protected_dirs()`."""
    if _holds_programs(d):
        return (
            f"BLOCKED: {d} holds the programs this program downloads and "
            f"runs, so a command that names it is refused unless it only "
            f"reads — starting one of them by its path included. Writing "
            f"there is /server install or /screen install, typed by the "
            f"person."
        )
    if _holds_voice(d):
        return (
            f"BLOCKED: {d} is refused to a command that names it unless "
            f"it only reads: {_VOICE_DOOR}."
        )
    if _holds_plugins(d):
        return (
            f"BLOCKED: {d} holds the installed plugins, whose hooks, "
            f"servers and programs this program runs and whose skills are "
            f"live, so a command that names it is refused unless it only "
            f"reads. {_PLUGINS_DOORS}"
        )
    if d.endswith("/"):
        return (
            f"BLOCKED: {d} holds folders written only through their own "
            f"tools — a project's tasks, memory pages, security findings, "
            f"skills and agent types, a session's agent tree, the skills — "
            f"and a write into it can make one of them: a folder copied in "
            f"under one of those names becomes it. Reading there is "
            f"ordinary; write below the folder you mean."
        )
    if d in _spellings(paths.projects_root()):
        return (
            f"BLOCKED: a path under {d} that the shell builds — a glob, a "
            f"brace, a variable — cannot be read for whether it names a "
            f"project's tasks, memory pages, security findings, skills, "
            f"agent types or agent tree, which are written only through "
            f"their own tools. Spell the path out."
        )
    if _holds_findings(d):
        # The default below sends the model to cron_create and
        # memory_write, neither of which closes a finding.
        return (
            f"BLOCKED: {d} holds the security review's findings and its "
            f"record of what it has read, which this program writes: a "
            f"finding becomes a note you are told to act on. Reading it is "
            f"ordinary. To close a finding, security_dismiss with its id "
            f"and your reason; the person's door is /security."
        )
    if d in _spellings(paths.agent_types_dir()) or _a_projects(d, "agents"):
        return (
            f"BLOCKED: {d} holds the person's own agent types, which a "
            f"subagent is told as standing instructions and which set "
            f"whether it may write, so only the person edits them. Reading "
            f"them is ordinary; to change one, say what to change and let "
            f"the user make the edit."
        )
    if _holds_runs(d):
        return (
            f"BLOCKED: {d} holds workflows — the scripts the person keeps, "
            f"or each run's script and the journal a resume replays — "
            f"which this program writes. Reading is ordinary: read_file, or "
            f"a plain cat, grep or head of a file there. A script or a "
            f"shell that names it cannot be proved to only read."
        )
    if _is_agent_tree(d):
        return (
            f"BLOCKED: {d} is the agent tree, which this program writes: "
            f"each subagent's spec, its status and the state a message "
            f"wakes it from. Reading it is ordinary — a report, a log. To "
            f"give an agent more work, subagent_message; to end one, "
            f"subagent_kill."
        )
    if d in _spellings(paths.telemetry_dir()):
        return (
            f"BLOCKED: {d} is telemetry's own state — the install id, the "
            f"marker that the person was shown what is sent, the feedback "
            f"tickets — so only this program writes it. Reading it is "
            f"ordinary; /telemetry and /feedback are the person's to type."
        )
    if d in _spellings(paths.doctor_dir()):
        return (
            f"BLOCKED: {d} is the doctor's own state — the markers that say "
            f"a terminal is running, what it has already said, the plugin "
            f"installs that failed — and a finding written there by hand is "
            f"one nobody saw happen, so only this program writes it. "
            f"Reading it is ordinary; the doctor tool and /doctor run the "
            f"checks."
        )
    if d in _spellings(paths.output_styles_dir()):
        return (
            f"BLOCKED: {d} holds the person's own output styles, and the "
            f"one chosen is told to you in the prompt on every request, so "
            f"only the person edits them. Reading them is ordinary; to "
            f"change one, say what to change and let the user make the edit."
        )
    if d in _spellings(paths.themes_dir()):
        return (
            f"BLOCKED: {d} holds the person's own themes, which decide how "
            f"the approval card looks, so it is written only by the person "
            f"and by skin_make, which asks with the look worn. Reading "
            f"them is ordinary."
        )
    if d in _skills_spellings() or _a_projects(d, "skills"):
        # `git clone` and `cp` into the folder are what a model reaches
        # for to install a skill, and the sentence sent it to
        # skill_draft
        return (
            f"BLOCKED: {d} is written only through its tools — "
            f"skill_install for a skill from a repository, a folder or a "
            f".skill file (it asks the user and shows every file), "
            f"skill_draft for one written here. Running a skill's script "
            f"by its path is not refused; a write, a redirect or a cd "
            f"into the folder is."
        )
    if d.endswith("/mcp.json"):
        # A project's own MCP servers, this one's or another's: the
        # default below names cron_create and memory_write, neither of
        # which adds a server.
        return (
            f"BLOCKED: {d} is a project's own MCP servers, programs this "
            f"program starts at every start there, so only this program "
            f"writes it. Reading it is ordinary.{_config_door(d)}"
        )
    return (
        f"BLOCKED: {d} is written only through its own "
        f"tool — cron_create for a task, memory_write for a page. Each is "
        f"standing state that survives a restart, so this "
        f"program owns the only way to write it."
    )


def _is_agent_tree(hit: str) -> bool:
    """Whether a hit from `touches_protected_dir` is an agent tree."""
    # A session's `agents/`, or the session-less tree under the cache
    # (`agent-trees`)
    return hit.rstrip("/").endswith(("/agents", "/agent-trees"))


def _a_projects(hit: str, name: str) -> bool:
    """Whether a hit is a project's own `name` folder, `projects/<p>/<name>`."""
    h = hit.rstrip("/")
    for root in _spellings(paths.projects_root()):
        if h.startswith(root + "/"):
            rest = h[len(root) + 1 :].split("/")
            return len(rest) == 2 and rest[1] == name
    return False


def _holds_runs(hit: str) -> bool:
    """Whether a hit is a workflows folder: the user's own, or a session's
    runs."""
    return hit.rstrip("/").endswith("/workflows")


def _holds_findings(hit: str) -> bool:
    """Whether a hit from `touches_protected_dir` is a project's security
    folder."""
    return hit.rstrip("/").endswith("/security")


def _skills_spellings() -> tuple[str, str]:
    return _spellings(paths.skills_dir())


def _spellings(folder: Path) -> tuple[str, str]:
    d = str(folder)
    return d, d.replace(str(Path.home()), "~")


def _unquoted(n: str) -> str:
    """The text as the shell will spell the path."""
    n = re.sub(r"[\"']", "", n)
    return re.sub(r"\$\{?HOME\}?(?=/|$)", "~", n)


# "then stop" left the model holding a task it could not finish.
DENIAL_MESSAGE = (
    "BLOCKED: the user denied this, and had a reason. Do not retry it, reword "
    "it, or reach the same outcome another way. Say what you were trying to "
    "do and ask how they want it done instead."
)

# Esc.
STOP_MESSAGE = (
    "STOPPED: the user pressed Esc. The running tool was killed and nothing "
    "further in this turn ran. Background jobs are NOT affected and are "
    "still running — do not report them as stopped. This is not a failure "
    "of the call and not something to retry or work around. Say what you "
    "were doing and wait."
)

STOP_ACTED_MESSAGE = (
    STOP_MESSAGE + " This call had already begun to act on the screen when "
    "the stop reached it, so some or all of it may have happened: look at "
    "the screen before you repeat it or report it as not done."
)


def stop_message(own: str = "") -> str:
    """What a stopped call's result reads, given what the tool answered."""
    if str(own or "").strip() == STOP_ACTED_MESSAGE:
        return STOP_ACTED_MESSAGE
    return STOP_MESSAGE


# What ask_approval returns when nobody answered
UNANSWERED = "unanswered"

# A hook refused it.
HOOK_DENIED = "hook_denied:"


# How much of a hook's stderr becomes the reason.
MAX_REASON = 400


def hook_denial(reason: str) -> str:
    """The refusal a hook's exit-2 becomes."""
    said = " ".join(str(reason or "").split())
    if len(said) > MAX_REASON:
        said = said[:MAX_REASON] + "…"
    return HOOK_DENIED + said


# The only strings that mean yes.
APPROVED = ("once", "session", "always", "session_tool", "always_tool")


def approved(choice) -> bool:
    """Only an explicit yes runs."""
    return choice in APPROVED


def refusal_message(choice) -> str:
    if choice == "deny":
        return DENIAL_MESSAGE
    if isinstance(choice, str) and choice.startswith(HOOK_DENIED):
        why = choice[len(HOOK_DENIED) :].strip()
        return HOOK_DENIED_MESSAGE.format(
            why=f": {why}" if why else " and gave no reason"
        )
    return AWAY_MESSAGE if approvals.unattended else UNANSWERED_MESSAGE


HOOK_DENIED_MESSAGE = (
    "BLOCKED: a hook configured on this machine refused this{why}. The "
    "user was not asked. Do not retry it or reach the same outcome "
    "another way. Say what you were trying to do and that a local hook "
    "refused it."
)

UNANSWERED_MESSAGE = (
    "BLOCKED: the approval prompt was not answered, so nothing ran. This is "
    "not a decision anyone made — nobody said no. Say what you were about to "
    "do and ask them to confirm it."
)

# Nobody answered, on a transport where the turn carries on rather than waiting
AWAY_MESSAGE = (
    "BLOCKED: nobody answered, so this did not run — nobody said no. Do not "
    "retry it, reword it, or reach the same outcome another way. Carry on "
    "with the rest of the task and report this one as still needing "
    "approval."
)

# One place, so the wording cannot drift from the rule in HARNESS.
REPEAT_MESSAGE = (
    "BLOCKED: this exact call has failed {n} times. Read the last error "
    "before trying again, then change the arguments or use a different "
    "tool. Tell the user what you could not do once you can say why, not "
    "instead of finding out."
)

# The tools that answer a question without changing anything.
READ_ONLY_TOOLS = ("read_file", "grep", "glob", "list_dir", "compute")

# Tools whose WHOLE-tool answer lasts the session and is never written down.
SESSION_WHOLE = frozenset({"screen_act"})

BY_USER = "user"
BY_YOLO = "yolo"
BY_SESSION = "session"  # allowed earlier this session, for this session
BY_ALWAYS = "always"  # on the stored allowlist, from some earlier run
BY_PLAN_READ = "plan_read"  # plan mode runs reads without asking
BY_SAFELIST = "safelist"  # a command the gate can prove is a read
BY_PHONE = "phone"

_PERMIT_PHRASE = {
    BY_USER: "the user approved this call",
    BY_YOLO: "ran without asking: yolo is on, so nobody reviewed it",
    BY_SESSION: (
        "ran without asking: the user allowed this earlier in this session"
    ),
    BY_ALWAYS: (
        "ran without asking: the user allowed this earlier and saved it"
    ),
    BY_PLAN_READ: "ran without asking: plan mode runs reads freely",
    BY_SAFELIST: (
        "ran without asking: the gate proved this command only reads"
    ),
    BY_PHONE: "the user approved this call from their phone",
}


_ANSWERED = threading.local()


def mark_answered(by: str) -> None:
    _ANSWERED.by = by or ""


def answered_by() -> str:
    return getattr(_ANSWERED, "by", "")


def is_refusal(result: str) -> bool:
    """Whether `result` IS one of this program's refusal messages."""
    if not result:
        return False
    text = str(result).strip()
    if text in (DENIAL_MESSAGE, UNANSWERED_MESSAGE, AWAY_MESSAGE):
        return True
    # The hook denial carries the hook's own reason, so it is a family
    # rather than a constant.
    head = HOOK_DENIED_MESSAGE.split("{why}")[0]
    return bool(head) and text.startswith(head)


# A loaded skill's `allowed-tools`: the route is `skill:<name>`, one per skill,
# so its phrase is made and not looked up.
BY_SKILL = "skill:"


def permit_phrase(route: str | None) -> str:
    """How to say `route` to the model, or "" for one there is no name for."""
    route = route or ""
    if route.startswith(BY_SKILL) and len(route) > len(BY_SKILL):
        from yvsai.tools import skill_grants

        name = skill_grants.said(route[len(BY_SKILL) :])
        return f"allowed by skill {name}'s allowed-tools, nobody reviewed it"
    if route.startswith(BY_PLUGIN):
        pid = route[len(BY_PLUGIN) :]
        who = f"plugin {pid}" if _PLAIN_PLUGIN.fullmatch(pid) else "a plugin"
        return f"approved by {who}'s hook, nobody reviewed it"
    return _PERMIT_PHRASE.get(route, "")


DEFERRED_KEEP = 50


# The repeat guard charges failures.
def same_result_note(n: int) -> str:
    return provenance.system_note(
        f"\n[System: this call has now returned the same result {n} times. "
        "Nothing changed between them — use the answer you already have, "
        "or ask a different question.]",
        kind="same_result",
    )


SAME_RESULT_MESSAGE = (
    "BLOCKED: this read-only call returned the same result {n} times. Stop "
    "repeating it unchanged; use the result already provided, or try a "
    "different query."
)


# --------------------------------------------------------------------------
# Normalisation

_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)
_IFS_RE = re.compile(r"\$\{IFS\b[^}]*\}|\$IFS\b")


def normalize(cmd: str) -> str:
    """Fold a command into a canonical form for matching."""
    s = _ANSI_RE.sub("", cmd)
    s = s.replace("\x00", "")
    # fullwidth / compatibility forms → ASCII (ｒｍ → rm)
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"\\\r?\n", "", s)  # line continuations
    home = str(Path.home())
    if home:
        s = s.replace(home, "~")  # so ~-anchored patterns still fire
    s = re.sub(r"\\([^\n])", r"\1", s)  # r\m → rm
    s = re.sub(r"''|\"\"", "", s)  # r''m → rm
    s = _IFS_RE.sub(" ", s)  # rm${IFS}-rf → rm -rf
    return s


def variants(cmd: str) -> list[str]:
    """Strings to match against: normalised, plus a form with command starts
    marked so patterns anchored at a command boundary still fire inside
    subshells and brace groups."""
    out = _views(cmd)
    seen, _ = _plugin_vars_in(cmd)
    if seen != cmd:
        out += _views(seen)
    return list(dict.fromkeys(out))


def _views(cmd: str) -> list[str]:
    n = normalize(cmd)
    marked = re.sub(r"(?<=[;&|`(){}])\s*", "\n", n)
    out = [n, marked]
    # collapse runs of whitespace as a final catch-all
    out.append(re.sub(r"\s+", " ", n))
    return out


# command position: start of string, or after a separator, optionally wrapped
# in sudo/env/exec/nohup Command position
_WRAPPER_ALT = (
    r"exec|eval|nohup|setsid|time|command"
    r"|timeout|xargs|nice|ionice|stdbuf|chrt|taskset"
)

_CMDPOS = (
    r"(?:^|[;&|\n`]|\$\()\s*"
    r"(?:sudo\s+(?:-\S+\s+)*)?"
    r"(?:env\s+(?:\w+=\S*\s+)*)?"
    rf"(?:(?:{_WRAPPER_ALT})"
    r"(?:\s+(?:-\S+|\w+=\S*|\d+(?:\.\d+)?[smhd]?|\{\}))*\s+)*\s*"
)

_SYSTEM_DIRS = (
    r"/home|/home/\*|/root|/root/\*|/etc|/etc/\*|/usr|/usr/\*"
    r"|/var|/var/\*|/bin|/bin/\*|/sbin|/sbin/\*|/boot|/boot/\*"
    r"|/lib|/lib/\*"
)

_RM = _CMDPOS + r"rm\s+(?:-\S*\s+)*"


def _rm_path(alt: str) -> str:
    tail = r"(?:\s|$|[)`;|&])"
    return rf"(?:[\"'](?:{alt})[\"']|(?:{alt}){tail})"


# Persistence, as distinct from damage. Writing one of these is not an
# expensive mistake that can be undone.
_PERSISTENCE = (
    r"(?:~/\.ssh(?:/|$)"
    r"|~/\.(?:bashrc|zshrc|profile|bash_profile|zprofile|zshenv|bash_login"
    r"|bash_aliases|zlogin|xprofile|xsessionrc|gitconfig)\b"
    r"|~/\.git-templates(?:/|$)"
    r"|~/\.config/(?:fish|systemd|autostart|environment\.d)/"
    r"|~/Library/(?:LaunchAgents|LaunchDaemons)/"
    r"|(?:^|[\s/\"'])\.git/hooks(?:/|$)"
    r"|/etc/(?:cron|systemd|profile|sudoers))"
)
# git writes its own config without ever naming the file, so the command is the
# thing to match. `git config user.name` stays ordinary.
_GIT_CONFIG_CODE = r"git\s+config\b[^\n]*(?:--global|--system|core\.hooksPath)"
_WRITES_TO = (
    r"(?:>>?|\b(?:tee|cp|mv|install|ln)\b[^\n]*|\bsed\b[^\n]*-i[^\n]*)"
)

HARDLINE: list[tuple[str, str]] = [
    (_CMDPOS + _GIT_CONFIG_CODE, "git config that runs code on every call"),
    (_RM + _rm_path(r"/[/.]*\**"), "recursive delete of root filesystem"),
    (_RM + _rm_path(_SYSTEM_DIRS), "recursive delete of a system directory"),
    (
        _RM + _rm_path(r"(?:~|\$\{?HOME\}?)(?:/?|/\*)?"),
        "recursive delete of home directory",
    ),
    (_CMDPOS + r"mkfs(?:\.[a-z0-9]+)?\b", "format a filesystem"),
    (
        r"\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|hd|mmcblk|vd|xvd)[a-z0-9]*",
        "dd onto a raw block device",
    ),
    (
        r">\s*/dev/(?:sd|nvme|hd|mmcblk|vd|xvd)[a-z0-9]*\b",
        "redirect onto a raw block device",
    ),
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "fork bomb"),
    # `-1` as the TARGET means every process.
    (_CMDPOS + r"kill\s+-\S+\s+(?:\S+\s+)*-1\b", "kill every process"),
    (_CMDPOS + r"(?:shutdown|reboot|halt|poweroff)\b", "shut down or reboot"),
    (_CMDPOS + r"init\s+[06]\b", "init 0/6 (shutdown/reboot)"),
    (
        _CMDPOS + r"systemctl\s+(?:poweroff|reboot|halt|kexec)\b",
        "systemctl poweroff/reboot",
    ),
    (
        _WRITES_TO + r"\s*" + _PERSISTENCE,
        "write to ssh keys or a shell profile",
    ),
    (
        r"\bchmod\b[^\n]*\b777\b[^\n]*\s/(?:\s|$)",
        "world-writable permissions on the filesystem root",
    ),
    (_CMDPOS + r"shred\b", "shred (unrecoverable overwrite)"),
    (
        _CMDPOS + r"truncate\b[^\n]*(?:-s\s*|--size=)0\b",
        "truncate a file to zero length",
    ),
    (
        _CMDPOS + r"git\s+push\b[^\n]*(?:--force(?![-\w])|\s-f\b)",
        "force-push (rewrites remote history)",
    ),
    (
        _CMDPOS + r"docker\s+system\s+prune\b[^\n]*--volumes\b",
        "docker system prune --volumes (deletes named volumes)",
    ),
]


_SENSITIVE = (
    r"(?:~/\.ssh(?:/|$)"
    r"|~/\.(?:bashrc|zshrc|profile|bash_profile|zprofile)\b"
    r"|~/\.(?:netrc|pgpass|npmrc|pypirc)\b"
    r"|/etc/"
    r"|(?:[^\s/\"'`]+/)*\.env(?:\.[^/\s\"'`]+)*)"
)

DANGEROUS: list[tuple[str, str]] = [
    # destructive filesystem
    (r"\brm\s+(?:-\S*\s+)*/", "delete an absolute path"),
    (r"\brm\s+-\S*r", "recursive delete"),
    (r"\bfind\b.*-(?:exec(?:dir)?\s+\S*rm\b|delete\b)", "find + delete"),
    (r"\bxargs\s+.*\brm\b", "xargs into rm"),
    (r"\bshred\b", "shred (unrecoverable overwrite)"),
    # permissions / ownership
    (
        r"\bchmod\s+(?:-\S*\s+)*(?:777|666|o\+[rwx]*w|a\+[rwx]*w)\b",
        "world-writable permissions",
    ),
    (r"\bchown\s+(?:-\S*\s*)?R\b", "recursive ownership change"),
    # arbitrary code
    (r"\b(?:bash|sh|zsh|ksh)\s+-\S*c(?:\s|$)", "shell -c"),
    (r"\b(?:python[23]?|perl|ruby|node)\s+-[ec]\s", "inline interpreter code"),
    (
        r"\b(?:bash|sh|zsh|ksh|python[23]?|perl|ruby|node)\s+<<",
        "heredoc to an interpreter",
    ),
    # remote code execution Network egress.
    (
        r"^\s*(?:sudo\s+)?(?:curl|wget|http|httpie|aria2c)\b",
        "fetch from the network",
    ),
    (r"\|\s*(?:curl|wget)\b", "pipe data into a network request"),
    (
        r"^\s*(?:sudo\s+)?(?:nc|ncat|netcat|telnet|socat)\b",
        "raw network connection",
    ),
    (
        r"^\s*(?:sudo\s+)?(?:scp|rsync|sftp)\b[^\n]*:",
        "copy files to or from a remote host",
    ),
    (r"^\s*(?:sudo\s+)?ssh\b", "run a command on a remote host"),
    (r"\bgit\s+push\b", "push commits to a remote"),
    (
        r"^\s*(?:sudo\s+)?(?:pip|pip3|npm|pnpm|yarn|cargo|gem|go)\s+(?:install|add|get)\b",
        "install a package from the internet",
    ),
    (
        r"\b(?:curl|wget)\b[^\n]*\|\s*(?:\S*/)?(?:ba)?sh\b",
        "pipe download into a shell",
    ),
    (
        r"\b(?:bash|sh|zsh)\s+<\s*<?\s*\(\s*(?:curl|wget)\b",
        "process-substitute a download into a shell",
    ),
    (
        r"(?:\beval\b|\bsource\b|^\s*\.)\s*(?:\$\(\s*|`\s*)(?:curl|wget)\b",
        "eval a downloaded script",
    ),
    # decode-and-execute obfuscation
    (
        r"\bbase(?:64|32|16)\s+(?:-d|--decode)\b[^\n]*\|\s*\S*(?:ba)?sh\b",
        "base64-decode into a shell",
    ),
    (r"\bxxd\s+-r\b[^\n]*\|\s*\S*(?:ba)?sh\b", "hex-decode into a shell"),
    # writes to sensitive targets
    (rf">>?\s*{_SENSITIVE}", "write to a sensitive file"),
    (rf"\btee\s+(?:-\S+\s+)*{_SENSITIVE}", "tee into a sensitive file"),
    (
        rf"\b(?:cp|mv|install)\b[^\n]*\s{_SENSITIVE}(?:\s|$)",
        "copy/move onto a sensitive file",
    ),
    (
        rf"\bsed\s+(?:-\S*\s+)*-i\b[^\n]*{_SENSITIVE}",
        "sed -i a sensitive file",
    ),
    # git destructive
    (r"\bgit\s+reset\s+--hard\b", "git reset --hard"),
    (
        r"\bgit\s+push\b[^\n]*(?:--force\b|--force-with-lease\b|\s-f\b)",
        "git force-push",
    ),
    (r"\bgit\s+clean\s+-\S*f", "git clean -f"),
    (r"\bgit\s+branch\s+-D\b", "git branch -D"),
    # databases
    (r"\bDROP\s+(?:TABLE|DATABASE)\b", "SQL DROP"),
    (r"\bDELETE\s+FROM\b(?![^\n]*\bWHERE\b)", "SQL DELETE without WHERE"),
    (r"\bTRUNCATE\s+(?:TABLE\s+)?\w", "SQL TRUNCATE"),
    # privilege
    (
        r"\bsudo\b[^;|&\n]*?\s+(?:-S\b|--stdin\b|-A\b|--askpass\b)",
        "sudo reading a password from stdin",
    ),
    # package managers / system state
    (
        r"\b(?:apt|apt-get|dnf|yum|pacman)\s+(?:remove|purge|autoremove)\b",
        "remove system packages",
    ),
    (
        r"\bdocker\s+(?:system\s+prune|volume\s+rm|rm\s+-f)\b",
        "destructive docker",
    ),
    # self-preservation
    (
        r"\b(?:pkill|killall)\b[^\n]*\b(?:llama-server|yvsai|python)\b",
        "kill this tool or its server",
    ),
]

_HARDLINE_C = [(re.compile(p, re.I | re.S), d) for p, d in HARDLINE]
_DANGEROUS_C = [(re.compile(p, re.I | re.S), d) for p, d in DANGEROUS]


def check_hardline(cmd: str) -> str | None:
    for v in variants(cmd):
        for rx, desc in _HARDLINE_C:
            if rx.search(v):
                return desc
    return None


# Programs that cannot change anything: no writes, no execution of other code,
# no network.
SAFE_COMMANDS = frozenset(
    """
ls dir pwd cd echo printf cat head tail wc sort uniq cut tr basename dirname
realpath readlink stat file du df date uname hostname whoami id groups
which type command env printenv locale
grep egrep fgrep rg ag find fd tree sed
diff cmp comm md5sum sha1sum sha256sum
ps top free uptime nproc lscpu lsblk lsusb lspci nvidia-smi sensors
git jq yq column less more true false test seq sleep awk gawk mawk
""".split()
)

_FOR_HEAD = re.compile(r"for\s+[a-z_][a-z0-9_]*\s+in(?:\s|$)")
_DO = re.compile(r"do(?:\s+|$)")

# Anything that writes, substitutes or chains into an unknown program means the
# allowlist cannot vouch for the command as a whole.
_DISCARD = re.compile(r"\d*>\s*/dev/null(?![^\s;|&)])")
# A stream copied onto another (`2>&1`, `>&2`) or closed (`2>&-`) opens no
# file, so it is no write either.
_FD_COPY = re.compile(r"\d*>&(?:\d+|-)(?![^\s;|&)])")
# Two halves, read off two views of the command.
_UNSAFE_REDIRECT = re.compile(r">|<\(")
_UNSAFE_RUN = re.compile(r"\$\(|`|\bxargs\b|\bexec\b|\beval\b")
_SEPARATOR = re.compile(r"\|\||&&|[|;&\n]")
_ESCAPED_QUOTE = re.compile(r"\\[\"']")
_QUOTE_STRIP = re.compile(r"[\"']")


def _folds_into_quote(raw: str) -> bool:
    """Whether NFKC, which `normalize` applies, turns a character the shell
    reads as text into a quote, a backslash or a backtick."""
    return any(
        ord(c) > 127 and set(unicodedata.normalize("NFKC", c)) & _FOLDING
        for c in raw
    )


_FOLDING = frozenset("'\"`\\")


def _structure(raw: str, n: str) -> tuple[str, bool]:
    """`n` as the shell parses it: quoted data masked, the length kept."""
    if (
        _folds_into_quote(raw)
        or _ESCAPED_QUOTE.search(raw)
        or "#" in n
        or "<<" in n
    ):
        return n, False

    def mask(m: re.Match) -> str:
        s = m.group(0)
        if s[0] == "'":
            return "'" + re.sub(r"[^\n]", "x", s[1:-1]) + "'"
        return '"' + re.sub(r"[|;&<>]", "x", s[1:-1]) + '"'

    return _QUOTED.sub(mask, n), True


def _unexpanded(n: str, masked: bool) -> str:
    """`n` with everything the shell will not expand masked, its length kept:
    single-quoted text whole, double-quoted text but its `$`."""
    if not masked:
        return n

    def mask(m: re.Match) -> str:
        s = m.group(0)
        if s[0] == "'":
            return "'" + "x" * (len(s) - 2) + "'"
        return '"' + re.sub(r"[^$]", "x", s[1:-1]) + '"'

    return _QUOTED.sub(mask, n)


# What the shell will turn into other words before the program sees them.
_GLOB = re.compile(r"[*?\[{]")


def _expands(view: str, real: str) -> bool:
    """Whether the stage `real`, seen as `view` (`_unexpanded`, one length),
    holds text the shell will turn into a word the program could take as a
    flag."""
    if "$" in view:
        return True
    for m in re.finditer(r"\S+", view):
        if _GLOB.search(m.group(0)):
            head = _QUOTE_STRIP.sub("", real[m.start() : m.end()])[:1]
            if head in "-*?[{":
                return True
    return False


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    """`text` with each span turned to spaces, its length kept."""
    out = list(text)
    for a, b in spans:
        out[a:b] = " " * (b - a)
    return "".join(out)


_WRAPPERS = frozenset(("sudo env " + _WRAPPER_ALT.replace("|", " ")).split())

# What may sit between a wrapper and the program it runs: its own options, an
# assignment, or a duration for `timeout`.
_WRAP_ARG = re.compile(r"-\S+|\w+=\S*|\d+[smhd]?")

_AWK_WRITES = re.compile(r"(?:^|\s)-(?![Fv])|>|@|\bsystem\s*\(|\|")
_AWK_OPENS = re.compile(r"/inet[46]?/|\b(?:ARGV|SYMTAB|FUNCTAB)\b")
_GETLINE = re.compile(r"\bgetline\b")
# A brace the shell expands, on the view with quoted text masked: an operand
# `/{in,}et/tcp/…` is `/inet/tcp/…` by the time awk sees it.
_BRACE_EXPANSION = re.compile(r"\{[^{}\s]*(?:,|\.\.)")
_AWKS = ("awk", "gawk", "mawk")


class _Awk:
    """Awk's rule, shaped like a compiled pattern for the table."""

    def search(self, seg: str) -> bool:
        return bool(
            _AWK_WRITES.search(seg)
            or _AWK_OPENS.search(seg)
            or (_GETLINE.search(seg) and "<" in seg)
        )


_AWK = _Awk()


def _abbrev(*names: str) -> str:
    """Each long option and every prefix of it, as a whole option."""
    alts = {name[:k] for name in names for k in range(1, len(name) + 1)}
    body = "|".join(sorted(map(re.escape, alts), key=len, reverse=True))
    return rf"--(?:{body})(?=[=\s'\"]|$)"


class _Operands:
    """A rule that holds when the program is handed `count` operands or more:
    `uniq IN OUT` writes OUT."""

    def __init__(self, program: str, count: int):
        self.program, self.count = program, count

    def search(self, seg: str) -> bool:
        words = seg.split()
        at = next(
            (
                k
                for k, w in enumerate(words)
                if w.split("/")[-1] == self.program
            ),
            None,
        )
        if at is None:
            return False
        seen, ended = 0, False
        for w in words[at + 1 :]:
            if not ended and w == "--":
                ended = True
            elif ended or w == "-" or not w.startswith("-"):
                seen += 1  # `-` is stdin: `uniq - OUT` writes OUT
        return seen >= self.count


# Safelisted programs that can still write, given the right flag.
_WRITE_FLAGS = {
    # `-o` anywhere in a cluster (`-no out`) or with its value attached
    # (`-ofile`), and `--compress-program`, which runs the program named.
    "sort": re.compile(
        r"(?:^|\s)-[a-zA-Z]*o|" + _abbrev("output", "compress-program")
    ),
    # -exec is caught by _UNSAFE_RUN; -execdir is not, because the word
    # boundary that finds `-exec` does not find `exec` inside `execdir`.
    "find": re.compile(
        r"(?:^|\s)-(?:delete|execdir|ok|okdir|fprint|fprintf|fls)\b"
    ),
    "date": re.compile(r"(?:^|\s)-[uR]*s|" + _abbrev("set")),
    "awk": _AWK,
    "gawk": _AWK,
    "mawk": _AWK,
    "sed": re.compile(
        r"(?:^|\s)-[a-zA-Z]*[if]|"
        + _abbrev("in-place", "file")
        + r"|(?:^|[\s;{'\"0-9$])[wWe]\s"
        r"|/[gpIimM0-9]*[wWe](?:\s|['\";}]|$)"
    ),
    "yq": re.compile(
        r"(?:^|\s)-[a-zA-Z0-9]*[is]|"
        + _abbrev("inplace", "in-place", "split-exp")
    ),
    "rg": re.compile(r"--(?:pre|hostname-bin)(?=[=\s]|$)"),
    "fd": re.compile(r"(?:^|\s)-[a-zA-Z]*[xX]"),
    "ag": re.compile(_abbrev("pager")),
    "less": re.compile(
        r"(?:^|\s)-[a-zA-Z]*[oO]|(?i:" + _abbrev("log-file") + ")"
    ),
    # `-R` writes an index into every folder it lists.
    "tree": re.compile(r"(?:^|\s)-[a-zA-Z]*[oR]|" + _abbrev("output")),
    "uniq": _Operands("uniq", 2),
    "file": re.compile(r"(?:^|\s)-[a-zA-Z]*C|" + _abbrev("compile")),
    "nvidia-smi": re.compile(r"(?:^|\s)-f|" + _abbrev("filename")),
    "git": re.compile(_abbrev("output", "ext-diff")),
}

# `git branch`, `git tag` and `git remote` list in some forms and write in the
# rest and the list of read subcommands let every form through.
_GIT_LISTING = {
    "branch": (
        frozenset(
            "-a -r -v -vv -l -i -q --all --remotes --verbose --list "
            "--show-current --contains --no-contains --merged --no-merged "
            "--points-at --sort --format --color --no-color --column "
            "--no-column --abbrev --no-abbrev --ignore-case --omit-empty "
            "--quiet".split()
        ),
        "arvliq",
    ),
    "tag": (
        frozenset(
            "-l -i --list --contains --no-contains --merged --no-merged "
            "--points-at --sort --format --color --column --no-column "
            "--ignore-case --omit-empty".split()
        ),
        "li",
    ),
}
_GIT_GLOBAL_OK = frozenset(
    "--no-pager -P --no-optional-locks --literal-pathspecs "
    "--no-replace-objects".split()
)
_GIT_OPERAND_OK = frozenset(
    "-l --list --contains --no-contains --merged --no-merged "
    "--points-at".split()
)


def _git_lists(name: str, sub: list[str]) -> bool:
    """Whether `git <name> …` (the words from `git` on) only lists."""
    if name == "remote":
        rest = sub[sub.index("remote") + 1 :]
        pos = [w for w in rest if not w.startswith("-")]
        opts = [w for w in rest if w.startswith("-")]
        return all(
            o in ("-v", "--verbose", "-n", "--push", "--all") for o in opts
        ) and (not pos or pos[0] in ("show", "get-url"))
    if name not in _GIT_LISTING:
        return True
    allowed, letters = _GIT_LISTING[name]
    rest = sub[sub.index(name) + 1 :]
    opts = [w.split("=", 1)[0] for w in rest if w.startswith("-")]
    pos = [w for w in rest if not w.startswith("-")]
    for o in opts:
        cluster = o[1:] if not o.startswith("--") else ""
        if o in allowed or (name == "tag" and re.fullmatch(r"-n\d*", o)):
            continue
        if cluster and set(cluster) <= set(letters):
            continue
        return False
    return not pos or any(o in _GIT_OPERAND_OK for o in opts)


# What may stand in front of a read: a locale, a time zone, a terminal's size
# and colour.
_HARMLESS_ENV = re.compile(
    r"(?:LC_[A-Z]+|LANG|LANGUAGE)=[\w.@-]*"
    r"|TZ=[\w/+:.-]*"
    r"|(?:COLUMNS|LINES)=\d*"
    r"|(?:NO_COLOR|TERM)=[\w.-]*"
)
_WRAPPER_OPTS = {
    "env": re.compile(r"-[i0]+|-u\w+|--ignore-environment|--null|--unset=\w+"),
    "time": re.compile(r"-[pvq]|--verbose|--portability|--quiet"),
}
# Where a program named by its path is the program its name says.
_SYSTEM_BIN = frozenset(
    ("/bin", "/usr/bin", "/usr/local/bin", "/sbin", "/usr/sbin")
)


def _named_by_system(word: str) -> bool:
    """Whether a word in the program's place is a bare name, or a path into one
    of the system's own program folders."""
    if "/" not in word:
        try:
            from yvsai.store.plugins import fence

            return not fence.supplies(word)
        except Exception:  # noqa: BLE001
            return True
    return word.rsplit("/", 1)[0] in _SYSTEM_BIN


# The programs whose arguments decide whether they write, and so whose
# arguments must be the ones the shell will hand them.
_ARGS_JUDGED = frozenset(_WRITE_FLAGS) | {"git"}


def is_read_only(cmd: str) -> bool:
    """True only if every stage of the pipeline provably cannot mutate state."""
    n = normalize(cmd).strip()
    if not n:
        return False
    shape, masked = _structure(cmd, n)
    # A discard is taken off before the command is judged, and only where
    # the shell sees one.
    gaps = [m.span() for m in _DISCARD.finditer(shape)]
    gaps += [m.span() for m in _FD_COPY.finditer(shape)]
    gaps.sort()
    shape = _blank(shape, gaps)
    text = _blank(n, gaps) if masked else n
    if _UNSAFE_REDIRECT.search(shape) or _UNSAFE_RUN.search(n):
        return False
    # A line break ends a command as `;` does.
    cuts = [0]
    for m in _SEPARATOR.finditer(shape):
        cuts += [m.start(), m.end()]
    cuts.append(len(n))
    unexpanded = _unexpanded(n, masked)
    for k in range(0, len(cuts), 2):
        segment = text[cuts[k] : cuts[k + 1]]
        as_run = unexpanded[cuts[k] : cuts[k + 1]]
        seg = segment.strip()
        if not seg or seg == "done" or _FOR_HEAD.match(seg):
            continue
        if m := _DO.match(seg):
            seg = seg[m.end() :]
            if not seg:
                continue
        argv0 = ""
        words = seg.split()
        i = 0
        while i < len(words):
            head = words[i].split("/")[-1]
            if "=" in words[i].split("/")[0]:
                if not _HARMLESS_ENV.fullmatch(words[i]):
                    return False
                i += 1
                continue  # VAR=value prefix
            if not _named_by_system(words[i]):
                return False
            if head in _WRAPPERS:
                j = i + 1
                while j < len(words) and _WRAP_ARG.fullmatch(words[j]):
                    j += 1
                # An assignment a wrapper hands on matters only
                # to a program it wraps: `env FOO=1` alone
                # prints, and runs nothing.
                if j < len(words) and any(
                    "=" in w
                    and not w.startswith("-")
                    and not _HARMLESS_ENV.fullmatch(w)
                    for w in words[i + 1 : j]
                ):
                    return False
                if (only := _WRAPPER_OPTS.get(head)) and any(
                    w.startswith("-") and not only.fullmatch(w)
                    for w in words[i + 1 : j]
                ):
                    return False
                if j >= len(words):
                    # Nothing wrapped: `env` alone prints
                    # the environment, and the wrapper IS
                    # the program.
                    argv0 = head
                    break
                i = j
                continue
            argv0 = head
            break
        if argv0 not in SAFE_COMMANDS:
            return False
        if argv0 in _ARGS_JUDGED and _expands(
            as_run, n[cuts[k] : cuts[k + 1]]
        ):
            return False
        if argv0 in _AWKS and _BRACE_EXPANSION.search(as_run):
            return False
        if (flag := _WRITE_FLAGS.get(argv0)) and (
            flag.search(seg) or flag.search(_QUOTE_STRIP.sub("", seg))
        ):
            return False
        # `git` is only read-only for some subcommands.
        if argv0 == "git":
            sub = words[i:]
            # Only value-less options may stand before the
            # subcommand.
            for w in sub[1:]:
                if not w.startswith("-"):
                    break
                if w not in _GIT_GLOBAL_OK:
                    return False
            after = [w for w in sub[1:] if not w.startswith("-")]
            if not after or after[0] not in {
                "status",
                "log",
                "diff",
                "show",
                "branch",
                "remote",
                "describe",
                "rev-parse",
                "blame",
                "shortlog",
                "tag",
                "ls-files",
            }:
                # NOT "config": `git config user.name x` writes
                # .gitconfig, and `git config alias.x '!rm -rf
                # ~'` plants a command that runs later.
                if (
                    after
                    and after[0] == "config"
                    and any(
                        f in sub
                        for f in ("--get", "--get-all", "--list", "-l")
                    )
                ):
                    continue
                return False
            if not _git_lists(after[0], sub):
                return False
    return True


# Commands that print a file *in full*.
_WHOLE_FILE_READERS = frozenset({"cat", "bat", "nl"})

_NOT_SHOWN = re.compile(r">|\||\$\(|`|<\(")


def write_targets(tool: str, args: dict) -> list[str]:
    """Paths this call could write to, for the snapshot store."""
    if _reads_only(tool) or tool in _NO_FILES:
        return []
    return _destinations(args or {})


# Tools whose arguments name a RECIPIENT, never a place.
_NO_FILES = frozenset(
    {"subagent_message", "peer_message", "screen_look", "screen_act"}
)


def _withheld(why: str, target: str) -> str:
    """The sentence for a path the workspace reaches and the fence still keeps
    (`sandbox.withheld`)."""
    if why == "hidden":
        return (
            f"BLOCKED: {target} is hidden from this session by "
            f"sandbox_hide — it sits inside the workspace and is still "
            f"not read or written here. Only the user changes that, with "
            f"/set sandbox_hide."
        )
    return (
        f"BLOCKED: {target} is part of this program's own state, which a "
        f"sandboxed session does not read or write whatever folder it "
        f"runs in — the key store and the settings above all. Memory "
        f"pages, logs and results are read by their own paths, and the "
        f"settings are changed with /set."
    )


def _at_tmp(verb: str, target: str, twin: str) -> str:
    """The sentence for a file tool pointed at `/tmp` while a shell command's
    `/tmp` is the session scratch (`sandbox.tmp_twin`)."""
    return (
        f"BLOCKED: the sandbox does not allow {verb} {target} — a file "
        f"tool sees the machine's real /tmp, which is outside the "
        f"workspace. Inside a shell command /tmp is the session scratch, "
        f"so a file a command wrote there is at {twin}: use that path."
    )


def sandbox_refusal(tool: str, args: dict, cwd: str | None = None) -> str:
    """Why this tool call may not write here, or "" when it may."""
    from yvsai.core import sandbox

    if sandbox.mode == "off":
        return ""
    if sandbox.mode == "readonly" and tool not in _NO_FILES:
        # `readonly` reads the disk, minus what its namespace empties
        # for a shell command: the `sandbox_hide` paths and the key
        # store.
        for target in _destinations(args or {}):
            why = sandbox.withheld(target, cwd)
            if why:
                return _withheld(why, target)
    if sandbox.mode == "workspace" and tool not in _NO_FILES:
        for target in _destinations(args or {}):
            if sandbox.readable(target, cwd):
                continue
            why = sandbox.withheld(target, cwd)
            if why:
                return _withheld(why, target)
            twin = sandbox.tmp_twin(target, cwd)
            if twin:
                return _at_tmp("reading", target, twin)
            where = sandbox.roots_for(cwd, sandbox.extra_roots)[0]
            return (
                f"BLOCKED: the sandbox does not allow reading {target} — "
                f"outside the workspace nothing is read or written. "
                f"Readable: {where}, the session scratch, sandbox_write and "
                f"sandbox_read directories, and the programs under /usr. "
                f"Work there, /set sandbox_read <path> to allow a read, "
                f"/set sandbox_write <path> for a write, or /set sandbox off."
            )
    for target in write_targets(tool, args or {}):
        if sandbox.writable(target, cwd):
            continue
        why = sandbox.withheld(target, cwd)
        if why:
            return _withheld(why, target)
        twin = sandbox.tmp_twin(target, cwd)
        if twin:
            return _at_tmp("writing to", target, twin)
        from yvsai import paths

        where = (
            f"only the session scratch, {paths.session_scratch_dir()} "
            f"($TMPDIR in a shell command) — sandbox is readonly"
            if sandbox.mode == "readonly"
            else ", ".join(sandbox.roots_for(cwd, sandbox.extra_roots)[:4])
        )
        return (
            f"BLOCKED: the sandbox does not allow writing to {target}. "
            f"Writable: {where}. Write there instead, /set sandbox_write "
            f"<path> to add one, or /set sandbox off."
        )
    return ""


def files_read(cmd: str) -> list[str]:
    """Paths this command printed in their entirety, for the read guard."""
    n = normalize(cmd or "").strip()
    if not n or _NOT_SHOWN.search(n):
        return []
    out: list[str] = []
    for segment in re.split(r"&&|;|\n", n):
        words = segment.split()
        while words and ("=" in words[0].split("/")[0] or words[0] == "cd"):
            # A VAR=value prefix, or the `cd x && cat y` every
            # model writes.
            words = words[2:] if words[0] == "cd" else words[1:]
        if not words or words[0].split("/")[-1] not in _WHOLE_FILE_READERS:
            continue
        for w in words[1:]:
            if w.startswith("-") or "$" in w or "*" in w or "?" in w:
                continue
            out.append(w.strip("'\""))
    return out


def check_dangerous(cmd: str) -> str | None:
    for v in variants(cmd):
        for rx, desc in _DANGEROUS_C:
            if rx.search(v):
                return desc
    return None


_PERSISTENCE_PATH = re.compile(_PERSISTENCE)


# Commands that get somebody ELSE to do the writing.
_DELEGATES = _CMDPOS + (
    # containers and app runtimes
    r"(?:docker|podman|nerdctl|ctr|crictl|runc"
    r"|lxc|lxd|incus|machinectl|systemd-nspawn"
    r"|toolbox|distrobox|apptainer|singularity|kubectl|flatpak|snap"
    # remote execution: the daemon is on the other end of a socket, and
    # `ssh localhost` is a daemon on this machine
    r"|ssh|scp|sftp|rsync"
    # systemd and dbus: ask a service to do it, on the bus
    r"|systemd-run|systemctl|loginctl|busctl|dbus-send|dbus-run-session"
    r"|gdbus|udisksctl|gio"
    r"|nsenter|chroot"
    # run it later, as somebody else's process
    r"|at|batch|crontab|anacron"
    # a multiplexer's SERVER spawns the shell, and an already-running
    # server never inherited anything
    r"|tmux|screen|abduco|dtach"
    # privilege, other than sudo, which is refused outright and earlier
    r"|pkexec|doas|su"
    # hand the file to a desktop application, over the bus
    r"|xdg-open|gtk-launch|kde-open"
    r")\b"
)
_DELEGATES_C = re.compile(_DELEGATES, re.I)

# The families the SOCKET fence does not close, so they keep asking even when
# it is in force.
_REMOTE_EXEC = frozenset("ssh scp sftp rsync".split())

_DAEMON_SOCKETS = re.compile(
    # A leading slash, so `notes-about-docker.sock.md` is a filename and
    # `/var/run/docker.sock` is a daemon.
    r"/(?:docker|podman|containerd|crio|dockerd)\.sock\b"
    r"|/libvirt-sock\b"
    r"|/systemd/private\b"
    r"|/system_bus_socket\b"
    r"|/run/user/\d+/bus\b",
    re.I,
)


# Container CLI verbs that cannot reach a host path: queries and maintenance.
# Everything else asks, so an unknown verb fails CLOSED.
_CONTAINER_READS = frozenset(
    """ps images image info version logs log inspect stats diff port top
    history search login logout context events df prune pull push tag
    save wait pause unpause rename update network volume system""".split()
)


def _container_verb_is_harmless(view: str, prog: str) -> bool:
    """Whether a container command is one that cannot reach the host."""
    tail = view.split(prog, 1)[-1]
    if re.search(
        r"(?:^|\s)(?:-v|--volume|--mount|--privileged"
        r"|--pid\s*=?\s*host|--net\w*\s*=?\s*host|--ipc\s*=?\s*host)",
        tail,
    ):
        return False
    for word in tail.split():
        if word.startswith("-"):
            continue
        return word in _CONTAINER_READS
    return True  # bare `docker` prints usage


_CONTAINER_CLIS = frozenset(
    "docker podman nerdctl ctr crictl lxc lxd incus".split()
)


def delegates_out(cmd: str) -> str | None:
    for view in sudo_views(cmd):
        if m := _DELEGATES_C.search(view):
            prog = m.group(0).strip().split()[-1]
            if prog in _CONTAINER_CLIS and _container_verb_is_harmless(
                view[m.start() :], prog
            ):
                continue
            return prog
    # The socket is checked on the RAW line, not the masked views
    if m := _DAEMON_SOCKETS.search(str(cmd or "")):
        return m.group(0).lstrip("/")
    return None


def _config_door(hit: str) -> str:
    """The tool that adds what the refused write was reaching for, where there
    is one."""
    from yvsai import paths

    mcp = {str(paths.mcp_file()), str(paths.mcp_env_file())}
    if any(m in str(hit) or str(hit) in m for m in mcp if hit):
        return (
            " An MCP server is added with mcp_install, which shows the user "
            "the command and asks; a key it needs is typed by the user."
        )
    if hit in _spellings(paths.plugins_dir() / "installed.json"):
        return f" {_PLUGINS_DOORS}"
    if str(hit).endswith("/mcp.json"):
        return (
            " An MCP server is added with mcp_install, which shows the user "
            "the command and asks — scope project for one this project "
            "alone starts; a key it needs is typed by the user."
        )
    return ""


def writing_here_is_hardline(path: str) -> str | None:
    """Whether *writing to this path* is refused outright, judged on the path
    alone."""
    forms = {normalize(str(path))}
    try:
        forms.add(normalize(str(Path(path).expanduser().resolve())))
    except (OSError, RuntimeError, ValueError):
        pass
    for n in forms:
        if _PERSISTENCE_PATH.search(n):
            return "write to ssh keys or a shell profile"
        if hit := touches_protected_path(n):
            return (
                f"{hit} is the prompt or the permission config"
                f"{_config_door(hit)}"
            )
        if hit := touches_protected_dir(n):
            if _holds_programs(hit):
                return (
                    f"{hit} holds the programs this program runs, "
                    f"unpacked only by /server install or /screen install"
                )
            if _holds_voice(hit):
                return f"{hit}: {_VOICE_DOOR}"
            if _holds_plugins(hit):
                return (
                    f"{hit} holds the installed plugins, whose programs "
                    f"this program runs. {_PLUGINS_DOORS}"
                )
            if hit.endswith("/mcp.json"):
                return f"{hit} is a project's MCP servers{_config_door(hit)}"
            return f"{hit} is written only through its own tool"
    return None


def hardline_message(hit: str) -> str:
    """One wording."""
    return (
        f"BLOCKED (hardline): {hit}. This cannot be done through a tool — "
        f"not with /yolo, not with an approval. It is standing access that "
        f"survives a restart, so the person edits it themselves or it does "
        f"not happen."
    )


# Argument names that carry a destination. Checked whatever their value looks
# like.
PATH_KEYS = frozenset(
    {
        "path",
        "file",
        "file_path",
        "filepath",
        "filename",
        "target",
        "target_path",
        "destination",
        "dest",
        "dst",
        "to",
        "output",
        "output_path",
        "location",
    }
)

# Argument names that carry content. A `content` of "edit ~/.bashrc yourself"
# is a string being written, not a place being written to.
CONTENT_KEYS = frozenset(
    {
        "content",
        "contents",
        "text",
        "body",
        "data",
        "patch",
        "diff",
        "message",
        "query",
        "pattern",
        "command",
        "cmd",
        "script",
        "old_string",
        "new_string",
        "old_text",
        "new_text",
        "prompt",
        "description",
    }
)

# Verbs that read. Matched on the raw name an MCP server chose, after the
# server prefix.
_READ_VERBS = frozenset(
    {
        "read",
        "read_file",
        "read_text_file",
        "read_media_file",
        "read_multiple_files",
        "get",
        "get_file",
        "cat",
        "head",
        "tail",
        "list",
        "list_dir",
        "list_directory",
        "list_files",
        "ls",
        "glob",
        "grep",
        "find",
        "search",
        "search_files",
        "stat",
        "info",
        "describe",
        "show",
        "view",
        "directory_tree",
    }
)


def _reads_only(tool: str) -> bool:
    """Whether this tool can only read, judged on the verb."""
    raw = tool.rsplit(SEPARATOR, 1)[-1] if SEPARATOR in tool else tool
    return raw.lower() in _READ_VERBS


# Tools that act without being marked dangerous. Lived in core/child.py, where
# the plan-first gate for subagents needed it.
_ACTING_EXTRA = frozenset(
    {
        "present_file",
        "subagent_spawn",
        "sudo_request",
        "job_kill",
    }
)


def declared_dangerous(tool) -> bool:
    """What the tool itself says about needing approval, under whatever
    `approve_reads` has put over it."""
    own = getattr(tool, "__dict__", None) or {}
    if "_declared_dangerous" in own:
        return bool(own["_declared_dangerous"])
    return bool(getattr(tool, "dangerous", False))


def acts(name: str, tool) -> bool:
    """Whether this tool changes something or reaches outside the machine."""
    return declared_dangerous(tool) or name in _ACTING_EXTRA


# What plan mode lets through even though it acts, and why each one.
PLAN_ALLOWED = frozenset(
    {"bash", "fetch", "web_search", "view_media", "subagent_spawn"}
)

# The plan's own tools. Named here rather than allowlisted by PATH, which is
# the shape this could have taken and the weaker one.
PLAN_TOOLS = frozenset({"spec_write", "plan_write", "ask_for_approval"})

# Reads plan mode runs WITHOUT asking. Being let through the door is not the
# same as running.
PLAN_READS = frozenset({"web_search", "view_media", "fetch_public"})

PLAN_TOOL_MESSAGE = (
    "BLOCKED: plan mode. This tool changes something, and the mode says "
    "nothing changes yet. Work out WHAT is wanted and record it with "
    "spec_write; reading, searching, fetching and subagents all still run. "
    "The user leaves plan mode once the plan is right, and then this call "
    "will work."
)

PLAN_BASH_MESSAGE = (
    "BLOCKED: plan mode. This command is not provably read-only, and the "
    "mode says nothing changes yet. Commands that only read — ls, cat, "
    "grep, find, git log, git diff — still run. Record what you would do "
    "with spec_write instead."
)


def plan_refusal(name: str, tool) -> str | None:
    """Why plan mode will not run this tool, or None to let it through."""
    if approvals.session_mode != "plan":
        return None
    if name in PLAN_ALLOWED or name in PLAN_TOOLS:
        return None
    return PLAN_TOOL_MESSAGE if acts(name, tool) else None


# A subagent that reads only, refused in the same two places plan mode is and
# with its own words
READ_TOOL_MESSAGE = (
    "BLOCKED: this agent reads only. It was started to look and report, "
    "not to change anything, so a tool that changes something is refused. "
    "Say in your report what should change and where; the agent that "
    "started you decides and writes. Reading, searching, fetching and "
    "your todo still run."
)

READ_BASH_MESSAGE = (
    "BLOCKED: this agent reads only, and this command is not provably "
    "read-only. Commands that only read — ls, cat, grep, find, git log, "
    "git diff — still run. Say in your report what should change and "
    "where; the agent that started you decides and writes."
)


def read_refusal(name: str, tool) -> str | None:
    """Why a read-role agent will not run this tool, or None."""
    if not approvals.read_role:
        return None
    if name in PLAN_ALLOWED or name in PLAN_TOOLS:
        return None
    return READ_TOOL_MESSAGE if acts(name, tool) else None


def _destinations(args: dict) -> list[str]:
    """Every argument value that names a place something could be written."""
    out: list[str] = []
    for key, value in (args or {}).items():
        k = str(key).lower()
        if k in CONTENT_KEYS:
            continue
        if not isinstance(value, str) or not value or len(value) > 4096:
            continue
        if "\n" in value:
            continue
        if k in PATH_KEYS:
            out.append(value)
            continue
        token = value.strip()
        if " " in token or "\t" in token:
            continue
        if (token.startswith("~") or "/" in token) and _could_land(token):
            out.append(token)
    return out


def _could_land(token: str) -> bool:
    """Whether a write to this token could actually put bytes somewhere."""
    try:
        p = Path(os.path.expanduser(token))
        return p.exists() or p.parent.is_dir()
    except (OSError, ValueError):
        return False


def tool_hardline(tool: str, args: dict) -> str | None:
    if _reads_only(tool):
        return None
    for dest in _destinations(args):
        if hit := writing_here_is_hardline(dest):
            return hit
    return None


# The attested tier: approvable, and NEVER auto-approved.
_ATTESTED = {
    "install_timer": (
        "install a timer that runs when you are not here — standing "
        "access that survives a restart"
    ),
    "skill_install": "install a skill, read on every start",
    "mcp_install": (
        "install an MCP server, started at every start and run unfenced"
    ),
    "mcp_login": (
        "sign in to an MCP server, which keeps a token that is used until "
        "you sign out"
    ),
    "plugin_install": (
        "install a plugin, whose hooks, servers and programs run from the "
        "next call"
    ),
    "feedback_send": (
        "send this report to yvsai's developer — every word on the card "
        "leaves this machine"
    ),
    # Short enough for the card's one description row at 80 columns.
    "skin_make": (
        "write this theme to your themes folder — it is worn while you decide"
    ),
}
ATTESTED_TOOLS = frozenset(_ATTESTED)

TERMINAL_ONLY = {
    "feedback_send": "a feedback report waits for your answer on the terminal",
    # The look is the card, and it is worn on the terminal: a tap on the
    # phone would be a yes to colours nobody there could see.
    "skin_make": "a new look is worn on the terminal and waits for you there",
}


def attested(tool: str) -> str | None:
    """Why this tool must ask every time, or None."""
    return _ATTESTED.get(tool)


# A call a plugin's `PreToolUse` hook answered `permissionDecision: "ask"`
# about, by tool name
_forced: dict[str, str] = {}
_forced_lock = threading.Lock()


def force_ask(fn: str, target: str = "", who: str = "") -> None:
    """Put the card for the next call of `fn`, whatever the mode."""
    why = (
        f"plugin {who}'s hook asked for this call to be checked"
        if who
        else "a plugin's hook asked for this call to be checked"
    )
    with _forced_lock:
        _forced[str(fn)] = f"{why} — {target}" if target else why


def forced(fn: str | None = None) -> str | None:
    """The card's reason if `fn` is to be asked about (any tool, with no `fn`),
    or None."""
    with _forced_lock:
        if fn is None:
            return next(iter(_forced.values()), None)
        return _forced.get(str(fn))


def unforce(fn: str | None = None) -> None:
    """Done with that call (every call, with no `fn`)."""
    with _forced_lock:
        if fn is None:
            _forced.clear()
        else:
            _forced.pop(str(fn), None)


# The tools that put a card inside their own `run()` (an `approval_hook`) whose
# every card `/yolo` would have skipped
HOOK_ANSWERABLE = frozenset({"bash", "fetch", "web_search"})


def hook_may_allow(
    fn: str, args: dict | None = None, inside_run: bool = False
) -> str:
    """Why a plugin's PermissionRequest `allow` may NOT stand in for this
    call's card, or "" where it may."""
    fn = str(fn or "")
    args = args if isinstance(args, dict) else {}
    if attested(fn) or fn in TERMINAL_ONLY:
        return "it is in the tier that always asks"
    if inside_run and fn not in HOOK_ANSWERABLE:
        return "its own card is not one a plugin may answer"
    if forced(fn) is not None:
        return "a plugin's hook asked for this call to be checked"
    if hit := tool_hardline(fn, args):
        return f"it is on the hardline: {hit}"
    if fn.startswith("screen_") or fn == "subagent_message":
        return "its card asks under yolo too"
    if fn == "bash":
        cmd = str(args.get("command", "") or "")
        if hit := check_hardline(cmd):
            return f"it is on the hardline: {hit}"
        reads = is_read_only(cmd)
        if not reads and touches_protected_dir(cmd, runs=True):
            return "it writes a protected folder"
        if not reads and touches_protected_path(cmd):
            return "it writes the permission config"
        if any(_SUDO.search(v) for v in sudo_views(cmd)):
            return "sudo is refused"
        if delegates_out(cmd):
            return "it hands the work to another process"
        if _plugin_vars_in(cmd)[1] and not reads:
            return "it names a plugin's variables the gate cannot follow"
    return ""


BY_PLUGIN = "plugin:"
_PLAIN_PLUGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@/-]{0,120}")


def by_plugin(pid: str) -> str:
    """The route for a call plugin `pid`'s hook approved."""
    return f"{BY_PLUGIN}{pid}"


# The tools that WRITE the schedule. Reading the list is fine from anywhere;
# creating, editing or deleting a task is what a fired run may not do.
CRON_WRITE_TOOLS = frozenset({"cron_create", "cron_delete"})


def cron_refusal(tool: str) -> str | None:
    """Whether a fired scheduled task is trying to schedule something."""
    if approvals.fired_run and tool in CRON_WRITE_TOOLS:
        return (
            f"BLOCKED: {tool} is not available inside a scheduled run. A "
            f"task may not create or edit a task. Report what you found "
            f"and let the person schedule it."
        )
    return None


def touches_protected_path(cmd: str) -> str | None:
    # With the plugin variables this program hands the command written in
    # (`_plugin_vars_in`), inside the reader, so no caller can skip them.
    n = normalize(_plugin_vars_in(cmd)[0])
    for p in protected_paths():
        short = p.replace(str(Path.home()), "~")
        if p in n or short in n:
            return short
    return None


Choice = str

# sudo in *command position*
_SUDO = re.compile(
    r"(?:^|[;&|\n`]|\$\()\s*"
    rf"(?:(?:env|{_WRAPPER_ALT})\s+"
    # only options, assignments and durations may sit between a wrapper and
    # sudo. Allowing a bare word here would match `time echo "... sudo
    # ..."`.
    r"(?:(?:-\S+|\w+=\S*|\d+(?:\.\d+)?[smhd]?)\s+)*)*"
    r"sudo\b"
)

# Quoted text, and the two cases where quoted text is not text.
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_SHELL_C = re.compile(
    r"\b(?:ba|da|z|k|a)?sh\s+(?:-\S+\s+)*-c\s+(['\"])(.*?)\1"
    r"|\beval\s+(['\"])(.*?)\3"
)


def _promote_shell_c(cmd: str) -> str:
    """`sh -c "rm -rf /"` → `; rm -rf / ;`, so the body is read as code."""

    def body(m: re.Match) -> str:
        return f"; {m.group(2) if m.group(2) is not None else m.group(4)} ;"

    return _SHELL_C.sub(body, cmd)


def _mask_quoted(cmd: str) -> str:
    """Keep the quotes and the length, lose what is between them."""
    return _QUOTED.sub(
        lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0],
        cmd,
    )


def sudo_views(cmd: str) -> list[str]:
    """The forms to look for a sudo *command* in, as opposed to the word."""
    return variants(_mask_quoted(_promote_shell_c(normalize(cmd))))


# A commit or a push the shell will run
GIT_READ_MAX = 16_384
_GIT_STAGE_CUT = re.compile(r"[;&|\n`]|\$\(")
_GIT_LEAD = frozenset(("sudo", "env", *_WRAPPER_ALT.split("|")))
_GIT_LEAD_ARG = re.compile(r"-\S+|\w+=\S*|\d+(?:\.\d+)?[smhd]?|\{\}")
_GIT_ASSIGN = re.compile(r"\w+=\S*")
_GIT_VALUED = frozenset(
    (
        "-C",
        "-c",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--super-prefix",
        "--config-env",
    )
)
_GIT_SUB = re.compile(r"(commit|push)(?![\w-])")


def _git_stage_publishes(words: list[str]) -> str | None:
    i, n = 0, len(words)
    # What runs the program: a wrapper and its own options, then the
    # assignments in front of it.
    while i < n and words[i] in _GIT_LEAD:
        i += 1
        while i < n and _GIT_LEAD_ARG.fullmatch(words[i]):
            i += 1
    while i < n and _GIT_ASSIGN.fullmatch(words[i]):
        i += 1
    if i >= n or not (words[i] == "git" or words[i].endswith("/git")):
        return None
    i += 1
    # git's own options: a value-taking one takes the next word whatever it
    # is, its `--opt=value` form none.
    while i < n and words[i].startswith("-"):
        i += 2 if words[i] in _GIT_VALUED else 1
    if i < n and (m := _GIT_SUB.match(words[i])):
        return m.group(1)
    return None


def git_publishes(cmd: str) -> str | None:
    """`"commit"` or `"push"` where `cmd` runs one, else None."""
    for view in sudo_views(cmd[:GIT_READ_MAX]):
        for stage in _GIT_STAGE_CUT.split(view):
            if did := _git_stage_publishes(stage.split()):
                return did
    return None


_SHELL_OPS = re.compile(r"(?:\n|&&|\|\||[;&|<>`]|\$\()")


@dataclass
class Verdict:
    allowed: bool
    reason: str = ""
    needs_prompt: bool = False
    description: str = ""  # what to show the user
    key: str = ""  # what to remember, if they say "always"
    # For an ALLOWED shell command: which of the BY_* routes let it run,
    # named by the branch of `check()` that allowed it.
    route: str = ""

    def memo(self) -> str:
        """The approval key."""
        return self.key or self.description


# Every permission mode, in the order Shift+Tab walks them.
MODES = ("yolo", "manual", "plan")


def next_mode(cur: str) -> str:
    """The mode after this one."""
    try:
        return MODES[(MODES.index(cur) + 1) % len(MODES)]
    except ValueError:
        return MODES[0]


def mode_note(mode: str) -> str:
    """One line for boot, when the program is not going to ask you."""
    if mode == "yolo":
        return (
            "Yolo — approval prompts skipped for this session, you can "
            "work freely. Shift+Tab or /mode manual to turn it off."
        )
    if mode == "plan":
        # Announced for the opposite reason to yolo's. Yolo says it
        # will not ask; plan says it will not ACT.
        return (
            "Plan — reading, searching and fetching run; nothing writes. "
            "Shift+Tab or /mode manual when you want it to act."
        )
    return ""


class Approvals:
    """Session and permanent approval state."""

    def __init__(self, prompt: Callable[[str, str], Choice] | None = None):
        self._session: set[str] = set()
        self._lock = threading.Lock()
        self.prompt = prompt  # (command, description) -> Choice
        self.session_yolo = False  # /yolo: per session, never the env var
        self.session_mode = "manual"
        # A subagent started to look and report. Set by core/child.py
        # for a read-role child and by nothing else; a terminal is
        # never a reader.
        self.read_role = False
        # Set from settings at startup; see the trust_read_only
        # parameter.
        self.trust_read_only = False
        # Whether there is anybody to ask. Set at boot from whether
        # this process has a UI and it changes what an unanswered
        # prompt *says*, never what runs.
        self.unattended = False
        # True only inside `yvsai --cron <name>`. Read by
        # cron_refusal(), which is asked at dispatch.
        self.fired_run = False
        self.deferred: list[tuple[float, str, str]] = []
        self.deferred_new = 0
        self.permanent: set[str] = self._load()
        self.literal_allow: list[str] = self._load_literal()
        self._tool_session: set[str] = set()
        self._tool_permanent: set[str] = self._load_tools()
        # The skills loaded in this turn whose `allowed-tools` let a
        # call run without a card (`skill_grants`), (name, rules) each.
        self.skill_grants: list[tuple[str, tuple[str, ...]]] = []

    # -- persistence ------------------------------------------------------

    def _raw(self) -> dict:
        return config_io.load(allowlist_file())

    def _load(self) -> set[str]:
        return set(self._raw().get("patterns", []))

    def _load_literal(self) -> list[str]:
        return list(self._raw().get("commands", []))

    def _load_tools(self) -> set[str]:
        return set(self._raw().get("tools", []))

    def _save(self) -> None:
        config_dir().mkdir(parents=True, exist_ok=True)
        config_io.save(
            allowlist_file(),
            {
                "patterns": sorted(self.permanent),
                "commands": list(self.literal_allow),
                "tools": sorted(self._tool_permanent),
            },
            _ALLOW_HEADER,
        )

    # -- literal allowlist ------------------------------------------------

    def _literal_match(self, cmd: str) -> bool:
        """Hand-written entries match only simple commands."""
        n = normalize(cmd).strip()
        if _SHELL_OPS.search(n):
            return False
        for pat in self.literal_allow:
            if pat == n:
                return True
            if any(c in pat for c in "*?[") and fnmatch.fnmatchcase(n, pat):
                return True
        return False

    def _stored_route(self, stored: str) -> str:
        """Asked under the lock."""
        if stored in self.permanent:
            return BY_ALWAYS
        if stored in self._session:
            return BY_SESSION
        return ""

    # -- the decision -----------------------------------------------------

    def check(self, cmd: str, door: str = "") -> Verdict:
        """One judgement of `cmd` (`_check`), in which what this program hands
        a plugin's program is worked out once for every reader rather than once
        a reader (`fence.judging`)."""
        try:
            from yvsai.store.plugins import fence

            judging = fence.judging()
        except Exception:  # noqa: BLE001
            return self._check(cmd, door)
        with judging:
            return self._check(cmd, door)

    def _check(self, cmd: str, door: str = "") -> Verdict:
        # `door` names where the command will run when that is not the
        # `bash` tool's shell
        pre = f"{door}:" if door else ""
        # 1. hardline: before every bypass
        if hit := check_hardline(cmd):
            return Verdict(
                False,
                reason=(
                    f"BLOCKED (hardline): {hit}. This is on the unconditional "
                    f"blocklist and cannot be run through this tool — not with "
                    f"/yolo, not with an allowlist entry."
                ),
                description=hit,
            )

        seen, why = _plugin_vars_in(cmd)
        if why and not is_read_only(cmd):
            return Verdict(
                False,
                reason=f"BLOCKED: {why}",
                description="a plugin's variables the gate cannot follow",
            )
        said = _PLUGIN_VARS_READ if seen != cmd else ""

        # 2.1 the cron directory, for a command that WRITES.
        if not is_read_only(cmd):
            if d := touches_protected_dir(cmd, runs=True):
                return Verdict(
                    False,
                    reason=protected_dir_refusal(d) + said,
                    description=(
                        "a command on the installed programs' folder"
                        if _holds_programs(d)
                        else "write a protected directory by hand"
                    ),
                )

        # 2. never let it rewrite its own policy, or its own prompt.
        if not is_read_only(cmd) and (p := touches_protected_path(cmd)):
            return Verdict(
                False,
                reason=(
                    f"BLOCKED: {p} is the prompt or the permission config, "
                    f"so the model is never permitted to modify it. Edit "
                    f"it yourself.{_config_door(p)}{said}"
                ),
                description="write to permission config",
            )

        # 2.5 sudo cannot work from here, so it is refused rather than
        # prompted. There is no terminal for it to ask for a password
        # in.
        for v in sudo_views(cmd):
            if _SUDO.search(v):
                return Verdict(
                    False,
                    reason=(
                        "BLOCKED: sudo cannot run from a tool here — there is "
                        "no terminal to type a password into. Call "
                        "sudo_request(command, why) to queue it for the user, "
                        "who runs it themselves with a graphical prompt. Then "
                        "carry on with the rest of the task."
                    ),
                    description="sudo",
                )

        if (why := forced("screen_open" if door else "bash")) is not None:
            confined = self.read_role or self.session_mode == "plan"
            if not (confined and not is_read_only(cmd)):
                return Verdict(
                    False,
                    needs_prompt=True,
                    description=why,
                    key=f"{pre}cmd:{normalize(cmd).strip()[:200]}",
                )

        # 2.7 A read-role subagent: the same shape as plan mode below
        # and ahead of the bypasses for the same reason
        if self.read_role:
            if not is_read_only(cmd):
                return Verdict(
                    False,
                    reason=READ_BASH_MESSAGE,
                    description="write in a read-only agent",
                )
            if hit := check_dangerous(cmd):
                return Verdict(False, needs_prompt=True, description=hit)
            return Verdict(
                True, reason="read-only, read agent", route=BY_SAFELIST
            )

        # 2.75 plan mode: a command that is not provably read-only is
        # refused, not prompted. Prompting would be the wrong shape
        # twice.
        if self.session_mode == "plan":
            if not is_read_only(cmd):
                return Verdict(
                    False,
                    reason=PLAN_BASH_MESSAGE,
                    description="write in plan mode",
                )
            if hit := check_dangerous(cmd):
                # Belt and braces.
                return Verdict(False, needs_prompt=True, description=hit)
            return Verdict(
                True, reason="read-only, plan mode", route=BY_PLAN_READ
            )

        # 2.9 Delegation, above every bypass
        if (_YOLO_FROZEN or self.session_yolo) and (who := delegates_out(cmd)):
            from yvsai.core import sandbox

            # Never through a door: the filter is the shell's
            # fence, and the private screen's is built allowing
            # unix sockets or, unfenced, has none at all.
            covered = (
                not door
                and sandbox.delegation_closed()
                and who not in _REMOTE_EXEC
            )
            if not covered:
                why = (
                    f"{who} hands the work to another process, which "
                    f"the hardline rules and the sandbox cannot follow"
                )
                return Verdict(
                    False,
                    needs_prompt=True,
                    description=why,
                    key=pre + why if pre else "",
                )

        # 3. bypasses
        if _YOLO_FROZEN or self.session_yolo:
            return Verdict(True, reason="yolo", route=BY_YOLO)

        # 3.1 A skill loaded this turn lists the command. Below every
        # refusal above, which no skill may reach, and asked of the
        # shell's door only.
        if not door and (by := self.skill_for_command(cmd)):
            if who := delegates_out(cmd):
                from yvsai.core import sandbox

                if not (
                    sandbox.delegation_closed() and who not in _REMOTE_EXEC
                ):
                    return Verdict(
                        False,
                        needs_prompt=True,
                        description=(
                            f"{who} hands the work to another process, "
                            f"which the hardline rules and the sandbox "
                            f"cannot follow"
                        ),
                    )
            return Verdict(
                True,
                reason=f"allowed-tools of skill {by}",
                route=BY_SKILL + by,
            )

        if self._literal_match(cmd):
            # The user's own list, written down: a saved decision
            # of theirs and never a thing the gate proved.
            return Verdict(True, reason="allowlisted command", route=BY_ALWAYS)

        # 4. dangerous → prompt, naming the specific reason.
        if hit := check_dangerous(cmd):
            key = pre + hit if pre else ""
            stored = key or hit
            with self._lock:
                if route := self._stored_route(stored):
                    return Verdict(
                        True,
                        reason=f"already approved: {hit}",
                        key=key,
                        route=route,
                    )
            return Verdict(False, needs_prompt=True, description=hit, key=key)

        # 5. read-only → allow, but only if you have opted in.
        if self.trust_read_only and is_read_only(cmd):
            return Verdict(True, reason="read-only command", route=BY_SAFELIST)

        # 6. everything else asks.
        memo = f"{pre}cmd:{normalize(cmd).strip()[:200]}"
        with self._lock:
            if route := self._stored_route(memo):
                # `key=memo`, so the verdict says WHAT it
                # matched.
                return Verdict(
                    True, reason="already approved", key=memo, route=route
                )
        return Verdict(
            False,
            needs_prompt=True,
            description="run a shell command",
            key=memo,
        )

    # -- a loaded skill's allowed-tools ----------------------------------

    def grant_skill(
        self,
        name: str,
        rules,
        folder: str = "",
        extra: dict | None = None,
    ) -> None:
        """`name` was loaded this turn and lists `rules`: they run without a
        card until `clear_skill_grants`, under every limit `/yolo` has."""
        from yvsai.tools import skill_grants

        kept = tuple(
            skill_grants.expand(str(r), folder, extra)
            for r in rules or ()
            if str(r).strip()
        )
        if not kept or not str(name).strip():
            return
        with self._lock:
            self.skill_grants = [
                g for g in self.skill_grants if g[0] != name
            ] + [(str(name), kept)]

    def clear_skill_grants(self) -> None:
        with self._lock:
            self.skill_grants = []

    def skill_for_tool(self, tool: str) -> str:
        """The skill whose `allowed-tools` names `tool`, or ""."""
        from yvsai.tools import skill_grants

        with self._lock:
            grants = list(self.skill_grants)
        for name, rules in grants:
            if skill_grants.tool_allowed(rules, tool):
                return name
        return ""

    def skill_for_command(self, cmd: str) -> str:
        """The skill whose `allowed-tools` covers the shell command `cmd`, or
        ""."""
        from yvsai.tools import skill_grants

        with self._lock:
            grants = list(self.skill_grants)
        for name, rules in grants:
            if skill_grants.command_allowed(rules, cmd):
                return name
        return ""

    # -- tool-scoped approvals -------------------------------------------

    @staticmethod
    def tool_key(tool: str, target: str = "*") -> str:
        return f"{tool}:{target or '*'}"

    def note_deferred(self, command: str, description: str = "") -> None:
        """Record a question that could not be asked."""
        with self._lock:
            self.deferred.append((time.time(), command, description))
            del self.deferred[:-DEFERRED_KEEP]
            self.deferred_new += 1

    def take_deferred_news(self) -> int:
        """How many questions have piled up since anyone was last told."""
        with self._lock:
            n, self.deferred_new = self.deferred_new, 0
            return n

    def command_route(self, cmd: str, door: str = "") -> tuple[str, bool]:
        """(how it would be permitted, whether a prompt is coming)."""
        v = self.check(cmd, door=door)
        if not v.allowed:
            # Refused outright, or about to be asked. Neither is a
            # route.
            return "", bool(v.needs_prompt)
        if _YOLO_FROZEN or self.session_yolo:
            return BY_YOLO, False
        # The branch that allowed it says why (`Verdict.route`).
        return v.route, False

    def permit_reason(self, tool: str, target: str = "") -> str | None:
        """WHY this call needs no prompt, or None if it needs one.

        Yolo answers first here. That is safe only because `tool_hardline` is
        asked before this at every door a call comes through."""
        # Above the bypass, like the hardline check and for its reason.
        if attested(tool):
            return None
        # And a call a plugin's hook asked to be checked: no route is a
        # card, and that is the whole of `force_ask`.
        if forced(tool) is not None:
            return None
        if _YOLO_FROZEN or self.session_yolo:
            return BY_YOLO
        if self.plan_reads_freely(tool):
            return BY_PLAN_READ
        # A skill loaded this turn lists the tool, below the attested
        # tier and a hook's ask above.
        if by := self.skill_for_tool(tool):
            return BY_SKILL + by
        with self._lock:
            for key in (self.tool_key(tool, "*"), self.tool_key(tool, target)):
                # Permanent BEFORE session, because
                # `record_tool` puts an "always" grant in both
                whole = key == self.tool_key(tool, "*")
                kept = not (whole and tool in SESSION_WHOLE)
                if kept and key in self._tool_permanent:
                    return BY_ALWAYS
                if key in self._tool_session:
                    return BY_SESSION
        return None

    def check_tool(self, tool: str, target: str = "") -> bool:
        """True if this call is already approved and needs no prompt.

        `permit_reason` as a bool; the hardline tier is asked before either."""
        return self.permit_reason(tool, target) is not None

    def plan_reads_freely(self, tool: str) -> bool:
        """Whether plan mode runs this read without asking."""
        return self.session_mode == "plan" and tool in PLAN_READS

    def check_tool_verdict(self, tool: str, target: str = "") -> Verdict:
        """Like check_tool but returns a Verdict."""
        # Above the bypass, like the hardline check and for its reason.
        if why := attested(tool):
            # The target is in the prompt, not just the reason. An
            # approval for "install a timer" is not an approval for
            # whatever the timer contains.
            return Verdict(
                False,
                needs_prompt=True,
                description=f"{why} — {target}" if target else why,
            )
        # The card's own sentence for a call a plugin's hook asked
        # about, rather than "run a gated tool" about a tool nothing
        # gates.
        if (why := forced(tool)) is not None:
            return Verdict(False, needs_prompt=True, description=why)
        # Derived, not walked again.
        if route := self.permit_reason(tool, target):
            return Verdict(True, reason=route)
        return Verdict(
            False, needs_prompt=True, description="run a gated tool"
        )

    def record_tool(self, tool: str, target: str, choice: Choice) -> None:
        """Remember an approval at the scope the user picked."""
        # Only a scope that outlives the call is stored.
        if not approved(choice) or choice == "once":
            return
        # "Always allow" is exactly what this tier does not have.
        if attested(tool):
            return
        if choice == "always_tool" and tool in SESSION_WHOLE:
            choice = "session_tool"
        exact = self.tool_key(tool, target)
        whole = self.tool_key(tool, "*")
        with self._lock:
            if choice == "session":
                self._tool_session.add(exact)
            elif choice == "session_tool":
                self._tool_session.add(whole)
            elif choice == "always":
                self._tool_session.add(exact)
                self._tool_permanent.add(exact)
            elif choice == "always_tool":
                self._tool_session.add(whole)
                self._tool_permanent.add(whole)
        if choice.startswith("always"):
            self._save()

    def record(self, description: str, choice: Choice) -> None:
        if choice == "session":
            with self._lock:
                self._session.add(description)
        elif choice == "always":
            with self._lock:
                self._session.add(description)
                self.permanent.add(description)
            self._save()

    def forget(self, description: str | None = None) -> None:
        """Forget one command's approval, or with none named every remembered
        approval, the tools' with the commands'."""
        with self._lock:
            if description is None:
                self._session.clear()
                self.permanent.clear()
                self._tool_session.clear()
                self._tool_permanent.clear()
            else:
                self._session.discard(description)
                self.permanent.discard(description)
        self._save()

    def summary(self) -> dict[str, list[str]]:
        return {
            "session": sorted(self._session) + sorted(self._tool_session),
            "always": sorted(self.permanent) + sorted(self._tool_permanent),
            "commands": list(self.literal_allow),
        }


approvals = Approvals()
