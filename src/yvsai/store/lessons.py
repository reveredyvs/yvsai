"""What the agent learns from working with you."""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from yvsai.store.db import db

# The switch. "on" learns and pins silently; "ask" learns and shows it but
# needs a yes before pinning; "off" learns nothing at all.
MODES = ("on", "ask", "off")

MAX_LESSONS = 64
MAX_HINT = 200
PROMOTE_AT = 2  # distinct sessions before anything is trusted
PIN_BUDGET = 10  # pinned lines in the system prompt, hard cap


_ERROR_CLASSES: list[tuple[str, re.Pattern]] = [
    (
        "no-such-program",
        re.compile(
            r"command not found|no such program|"
            r"executable file not found"
        ),
    ),
    (
        "enoent",
        re.compile(
            r"no such file or directory|"
            r"cannot find the (?:path|file)"
        ),
    ),
    ("not-a-directory", re.compile(r"not a directory")),
    ("is-a-directory", re.compile(r"is a directory")),
    ("eacces", re.compile(r"permission denied|operation not permitted")),
    ("stale-read", re.compile(r"changed on disk|read it again|stale")),
    ("unread-file", re.compile(r"has not been read|read the file first")),
    (
        "bad-flag",
        re.compile(
            r"unrecognized option|invalid option|"
            r"unknown (?:option|argument|flag)"
        ),
    ),
    ("usage", re.compile(r"^usage:|\busage:")),
    ("binary-refused", re.compile(r"binary file|looks like a binary")),
    ("timeout", re.compile(r"timed out")),
]

_SIG_FEATURES: dict[str, tuple[str, ...]] = {
    "no-such-program": ("argv0",),
    "bad-flag": ("argv0",),
    "usage": ("argv0",),
    "enoent": (),
    "not-a-directory": (),
    "is-a-directory": (),
    "eacces": (),
    "stale-read": (),
    "unread-file": (),
    "binary-refused": (),
}

# Classes we never learn from: nothing about the call caused them.
_NEVER_LEARN = {"timeout"}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", t).strip()


def classify(error: str) -> str | None:
    n = _norm(error)
    if not n:
        return None
    for name, pat in _ERROR_CLASSES:
        if pat.search(n):
            return name
    return None


def _argv0(command: str) -> str:
    """First real word, skipping VAR=val prefixes and a leading sudo."""
    for word in _norm(command).split():
        if "=" in word.split("/")[0]:
            continue
        if word in ("sudo", "command", "exec", "time", "env"):
            continue
        return word.split("/")[-1]
    return ""


def signature(tool: str, error: str, args: dict | None = None) -> str | None:
    """`tool|class|features`: the exact key."""
    cls = classify(error)
    if cls is None or cls in _NEVER_LEARN:
        return None
    feats: list[str] = []
    for feat in _SIG_FEATURES.get(cls, ()):
        if feat == "argv0":
            cmd = (args or {}).get("command", "")
            feats.append(_argv0(cmd) or "?")
    return "|".join([tool, cls, *feats])


@dataclass
class Fix:
    kind: str  # path | flag-drop | rename | wrap | other
    hint: str


def diff_fix(tool: str, cls: str, bad: dict, good: dict) -> Fix | None:
    """Describe mechanically what the successful retry did differently."""
    for key in ("path", "file_path", "command", "pattern"):
        b, g = str(bad.get(key, "")), str(good.get(key, ""))
        if not b or not g or b == g:
            continue

        if key in ("path", "file_path"):
            bp, gp = Path(b), Path(g)
            if bp.name == gp.name and str(bp.parent) != str(gp.parent):
                return Fix("path", f"{b} does not exist here; use {g}")
            return Fix("path", f"use {g}, not {b}")

        if key == "command":
            b0, g0 = _argv0(b), _argv0(g)
            if b0 and g0 and b0 != g0:
                return Fix("rename", f"{b0} is not available here; use {g0}")
            bw, gw = set(_norm(b).split()), set(_norm(g).split())
            dropped = [w for w in bw - gw if w.startswith("-")]
            if dropped and not (gw - bw):
                return Fix(
                    "flag-drop",
                    f"{b0 or 'this command'} does not accept "
                    f"{' '.join(sorted(dropped)[:2])} here",
                )
            added = [w for w in gw - bw if w.startswith("-")]
            if added and not dropped:
                return Fix(
                    "flag-add",
                    f"{b0 or 'this command'} needs "
                    f"{' '.join(sorted(added)[:2])} here",
                )
        if key == "pattern":
            return Fix("other", f"pattern {g!r} matches here, {b!r} does not")
    return None


TOOL_FOR: dict[str, tuple[str, str]] = {
    "cat": ("read_file", "reads with line numbers and a size cap"),
    "head": ("read_file", "takes offset/limit without truncating mid-line"),
    "tail": ("read_file", "takes offset/limit without truncating mid-line"),
    "less": ("read_file", "does not need a pager"),
    "more": ("read_file", "does not need a pager"),
    "grep": ("grep", "skips vendor directories and caps the output"),
    "egrep": ("grep", "skips vendor directories and caps the output"),
    "rg": ("grep", "always available here"),
    "ag": ("grep", "always available here"),
    "ls": ("list_dir", "sorted, and marks directories"),
    "find": ("glob", "prunes node_modules and .git instead of walking them"),
    "fd": ("glob", "always available here"),
    "tree": ("list_dir", "bounded output"),
}


# Flags the dedicated tool can genuinely express. Anything else means the shell
# form is doing something extra and the suggestion would be wrong.
_OK_FLAGS: dict[str, frozenset] = {
    "cat": frozenset({"-n"}),
    "head": frozenset({"-n"}),
    "tail": frozenset({"-n"}),
    "grep": frozenset({"-r", "-R", "-n", "-i", "-l", "--include"}),
    "egrep": frozenset({"-r", "-R", "-n", "-i", "-l"}),
    "rg": frozenset({"-n", "-i", "-l"}),
    "ls": frozenset({"-a", "-l", "-la", "-al", "-1"}),
    "find": frozenset({"-name", "-iname", "-type"}),
    "fd": frozenset({"-e", "-t"}),
}


def _is_file(arg: str) -> bool:
    try:
        return Path(arg).expanduser().is_file()
    except (OSError, ValueError):
        return False


def better_tool(command: str, available: set) -> tuple[str, str] | None:
    """Is there a dedicated tool for what this shell command is doing?"""
    n = _norm(command).strip()
    if not n or re.search(r"[|;&><`]|\$\(", n):
        return None
    argv0 = _argv0(n)
    hit = TOOL_FOR.get(argv0)
    if hit is None or hit[0] not in available:
        return None
    # Flags are judged per command, not globally. A blanket rule missed the
    # valuable half.
    ok_flags = _OK_FLAGS.get(argv0, frozenset())
    for a in n.split()[1:]:
        if not a.startswith("-"):
            # `ls -l notes.md` is a stat of one file, and list_dir
            # lists a directory: a hint naming it there sends the
            # model to a tool that cannot do the thing.
            if hit[0] == "list_dir" and _is_file(a):
                return None
            continue
        if a in ok_flags:
            continue
        if argv0 in ("head", "tail") and re.fullmatch(r"-\d+", a):
            continue  # -20 is a line count, which read_file takes
        # Short flags bundle: -rn is -r plus -n, and people write it
        # that way far more often than they write them apart.
        if re.fullmatch(r"-[A-Za-z]{2,}", a) and all(
            f"-{c}" in ok_flags for c in a[1:]
        ):
            continue
        return None
    return hit


# Deliberately narrow.

# Softeners and pleasantries that begin with a negative word but are not
# corrections: "no worries", "actually that worked well".
_NOT_A_CORRECTION = re.compile(
    r"^\s*(?:no\s+(?:worries|problem|rush|need|idea)"
    r"|not\s+(?:sure|really|quite|bad)"
    r"|actually\s+(?:that|it|this)?\s*(?:works?|worked|is|was|looks?)\b"
    r"|don'?t\s+(?:worry|forget|bother))",
    re.I,
)

# An actual correction: a negative, then an instruction.
_CORRECTION = re.compile(
    r"^\s*(?:no|nope|wrong|incorrect|don'?t|do not|stop|never|"
    r"that'?s wrong|not like that|wrong again)\b",
    re.I,
)

# A durable rule rather than a one-off request. "always"/"never"/"from now on"
# are the words people use when they mean it to stick.
_PREFER = re.compile(
    r"\b(?:always|never|from now on|in future|going forward"
    r"|(?:i )?prefer(?:s|red)?"
    r"|should (?:always|never)"
    r"|make sure (?:you|to) always)\b",
    re.I,
)

# A one-off instruction wearing a preference's clothes.
_ONE_OFF = re.compile(
    r"^\s*(?:i want you to|please|can you|could you|now )", re.I
)


# A question asks; it lays down nothing, whatever words it uses to ask.
_QUESTION = re.compile(
    r"\?\s*$"
    r"|^\s*(?:why|what|how|when|where|who|which|is|are|was|were|does|did"
    r"|can|could|will|would|has|have|do(?!\s+not\b)|don'?t you"
    r"|isn'?t|aren'?t|doesn'?t|didn'?t|wasn'?t)\b",
    re.I,
)


def looks_like_question(text: str) -> bool:
    """You are asking, not instructing."""
    return bool(text) and bool(_QUESTION.search(text))


def looks_like_correction(text: str) -> bool:
    """You are telling it that what it just did was wrong."""
    if not text or _NOT_A_CORRECTION.match(text) or looks_like_question(text):
        return False
    return bool(_CORRECTION.match(text))


def looks_like_preference(text: str) -> bool:
    """You are stating a rule meant to outlive this turn."""
    if not text or len(text) >= 400 or _NOT_A_CORRECTION.match(text):
        return False
    if looks_like_question(text):
        return False
    if _ONE_OFF.match(text) and not _PREFER.search(text):
        return False
    return bool(_PREFER.search(text))


class Lessons:
    """Observation in, hints out."""

    def __init__(self, mode: str = "on", session: str = ""):
        self.mode = mode if mode in MODES else "on"
        self.session = session or f"s{int(time.time())}"
        # tool -> (args, signature) of the last failure, for recovery
        # detection
        self._recent_failures: dict[str, tuple[dict, str, float]] = {}
        self._injected: dict[str, int] = {}  # signature -> lesson id
        self.on_learn = None  # set by the app: (kind, text)
        self._pinned: str | None = None  # frozen snapshot
        self._pinned_scope = ""

    # -- observation ------------------------------------------------------

    def note_failure(
        self, tool: str, args: dict, error: str, blocked: bool = False
    ) -> None:
        """Remember a failure so a later success can be recognised as a fix."""
        if self.mode == "off" or blocked:
            return
        sig = signature(tool, error, args)
        if sig is None:
            return
        if (lid := self._injected.pop(sig, None)) is not None:
            db().lesson_regress(lid)
        self._recent_failures[tool] = (dict(args), sig, time.time())

    def note_success(self, tool: str, args: dict) -> dict | None:
        """A tool succeeded."""
        if self.mode == "off":
            return None
        prev = self._recent_failures.pop(tool, None)
        if prev is None:
            return None
        bad, sig, when = prev
        if time.time() - when > 300:  # a bounded window, not the session
            return None
        cls = sig.split("|")[1]
        fix = diff_fix(tool, cls, bad, args)
        if fix is None:
            return None
        return self._record(
            "failure",
            sig,
            fix.hint[:MAX_HINT],
            evidence=f"{tool} failed then succeeded ({fix.kind})",
        )

    def note_correction(
        self, text: str, scope: str = "", after: str = ""
    ) -> dict | None:
        """You pushed back, or stated a rule."""
        if self.mode == "off":
            return None
        t = (text or "").strip()
        if looks_like_preference(t):
            return self._record(
                "preference",
                _norm(t)[:120],
                t[:MAX_HINT],
                scope="",
                evidence="you stated a rule",
            )
        if looks_like_correction(t):
            key = (
                f"after|{after}|{_norm(t)[:100]}" if after else _norm(t)[:120]
            )
            return self._record(
                "style",
                key,
                t[:MAX_HINT],
                scope=scope,
                evidence=(
                    f"you corrected me after {after}"
                    if after
                    else "you corrected me"
                ),
            )
        return None

    def note_revert(self, path: str, scope: str = "") -> dict | None:
        """You rewrote a file the agent had just written."""
        if self.mode == "off":
            return None
        return self._record(
            "style",
            f"revert|{Path(path).suffix or Path(path).name}",
            f"my edits to {Path(path).suffix or 'this kind of'} files were "
            f"rewritten — check the surrounding style before editing",
            scope=scope,
            evidence=f"you rewrote {path} after I edited it",
        )

    def note_command(self, command: str, scope: str) -> dict | None:
        """A shell command that worked, scoped to this project."""
        if self.mode == "off" or not scope:
            return None
        n = _norm(command).strip()
        verb = _argv0(n)
        # Only commands that describe how a project is operated.
        # Everything else is noise that would fill the store.
        if verb not in {
            "make",
            "npm",
            "pnpm",
            "yarn",
            "cargo",
            "go",
            "mvn",
            "gradle",
            "pytest",
            "tox",
            "nox",
            "just",
            "task",
            "docker",
            "docker-compose",
            "poetry",
            "uv",
            "pip",
            "python",
            "python3",
            "node",
            "deno",
            "bun",
            "ruff",
            "black",
            "mypy",
            "eslint",
            "prettier",
        }:
            return None
        return self._record(
            "project",
            f"cmd|{verb}",
            n[:MAX_HINT],
            scope=scope,
            evidence=f"{verb} succeeded in this project",
        )

    def remember(
        self, text: str, kind: str = "user", scope: str = ""
    ) -> dict | None:
        t = (text or "").strip()
        if not t:
            return None
        d = db()
        res = d.lesson_upsert(
            kind=kind,
            trigger=_norm(t)[:120],
            lesson=t[:MAX_HINT],
            scope=scope,
            session=self.session,
            evidence="you asked me to",
            promote_at=1,
            auto_pin=True,
        )
        d.lesson_evict(MAX_LESSONS)
        self._announce(res)
        return res

    def _record(
        self,
        kind: str,
        trigger: str,
        hint: str,
        scope: str = "",
        evidence: str = "",
    ) -> dict | None:
        d = db()
        res = d.lesson_upsert(
            kind=kind,
            trigger=trigger,
            lesson=hint,
            scope=scope,
            session=self.session,
            evidence=evidence,
            promote_at=PROMOTE_AT,
            # "on" pins as soon as it qualifies; "ask" parks it for
            # your yes.
            auto_pin=(self.mode == "on"),
        )
        d.lesson_evict(MAX_LESSONS)
        self._announce(res)
        return res

    def _announce(self, res: dict | None) -> None:
        if res:
            from yvsai.core import trace

            trace.event(
                "lesson",
                kind=res.get("kind"),
                status=res.get("status"),
                text=res.get("lesson"),
                confirms=res.get("confirms"),
            )
        """You always see what was learned — in every mode except off."""
        if not res or self.on_learn is None:
            return
        if res["status"] == "quarantined":
            return
        self.on_learn(res)

    # -- retrieval --------------------------------------------------------

    def hint_for(
        self, tool: str, args: dict, error: str, scope: str = ""
    ) -> str | None:
        """The reactive route: a hint to append to a failing tool result."""
        if self.mode == "off":
            return None
        sig = signature(tool, error, args)
        if sig is None:
            return None
        row = db().lesson_find("failure", sig, scope)
        if row is None:
            return None
        self._injected[sig] = row["id"]
        return f"hint (learned): {row['lesson']}"

    def _build_pinned(self, scope: str = "") -> str:
        if self.mode == "off":
            return ""
        rows = [
            r
            for r in db().lessons(status="active", scope=scope)
            if r["kind"] != "failure"
        ]
        if not rows:
            return ""
        lines = ["## Learned about this user and their work"]
        for r in rows[:PIN_BUDGET]:
            lines.append(f"- {r['lesson']}")
        return "\n".join(lines)

    def refresh_pinned(self, scope: str = "") -> str:
        """Re-take the snapshot."""
        self._pinned = self._build_pinned(scope)
        self._pinned_scope = scope
        return self._pinned

    def pinned_block(self, scope: str = "") -> str:
        """The proactive route: what goes into the system prompt."""
        if self.mode == "off":
            return ""
        if self._pinned is None or scope != self._pinned_scope:
            return self.refresh_pinned(scope)
        return self._pinned

    def stats(self) -> dict:
        rows = db().lessons(limit=500)
        by = {}
        for r in rows:
            by[r["status"]] = by.get(r["status"], 0) + 1
        return {"total": len(rows), "by_status": by, "mode": self.mode}


store = Lessons()
