"""The pattern note: risky calls in what a file write just wrote."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from yvsai.core import provenance

# Which rules a file is read with, by its extension; a name with no extension
# that is a shell script by convention is one here.
_LANG_BY_EXT = {
    ".py": "python",
    ".pyi": "python",
    ".js": "js",
    ".jsx": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".ts": "js",
    ".tsx": "js",
    ".vue": "js",
    ".svelte": "js",
    ".html": "js",
    ".htm": "js",
    ".php": "php",
    ".rb": "ruby",
    ".go": "go",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
}
_LANG_BY_NAME = {
    "dockerfile": "shell",
    "containerfile": "shell",
    "makefile": "shell",
}
# Every language this table reads: a rule for all of them.
CODE = frozenset(set(_LANG_BY_EXT.values()) | set(_LANG_BY_NAME.values()))


@dataclass(frozen=True)
class Pattern:
    rule: str
    langs: frozenset[str]
    rx: re.Pattern
    says: str
    # For a rule that needs a second word nearby: matched on the line and
    # on the line either side of it.
    near: re.Pattern | None = None
    # For a rule whose second half sits further along the same line
    then: re.Pattern | None = None
    unless: re.Pattern | None = None


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern)


_PY = frozenset({"python"})
_JS = frozenset({"js"})

PATTERNS: tuple[Pattern, ...] = (
    Pattern(
        "eval",
        frozenset({"python", "js", "php", "ruby"}),
        _rx(r"(?<![\w.$])(?:eval|exec)\s*\("),
        "runs a string as code",
    ),
    Pattern(
        "eval",
        _JS,
        _rx(r"\bnew\s+Function\s*\("),
        "runs a string as code",
    ),
    Pattern(
        "pickle",
        _PY,
        _rx(r"\b(?:c?[Pp]ickle|dill|cloudpickle)\.loads?\s*\("),
        "runs code from the bytes it unpickles",
    ),
    Pattern(
        "yaml.load",
        _PY,
        # Safe only with the safe loader named after it on the same
        # line.
        _rx(r"\byaml\.(?:load|load_all)\s*\("),
        "builds any Python object a document names; yaml.safe_load does not",
        unless=_rx(r"Loader\s*=\s*(?:yaml\.)?C?SafeLoader"),
    ),
    Pattern(
        "shell=True",
        _PY,
        _rx(r"\bshell\s*=\s*True\b"),
        "hands the command to a shell, so a value in it can add commands",
    ),
    Pattern(
        "os.system",
        _PY,
        _rx(r"\bos\.(?:system|popen)\s*\("),
        "runs the string through a shell",
    ),
    Pattern(
        "innerHTML",
        _JS,
        _rx(r"\.(?:inner|outer)HTML\s*\+?=(?!=)|\binsertAdjacentHTML\s*\("),
        "parses the value as HTML, scripts and all",
    ),
    Pattern(
        "document.write",
        _JS,
        _rx(r"\bdocument\.write(?:ln)?\s*\("),
        "writes the value into the page as HTML",
    ),
    Pattern(
        "dangerouslySetInnerHTML",
        _JS,
        _rx(r"\bdangerouslySetInnerHTML\b"),
        "puts the value into the page as HTML",
    ),
    Pattern(
        "SQL from strings",
        _PY,
        _rx(
            r"\.execute(?:many|script)?\s*\(\s*(?:"
            r"(?i:[rb]?f[rb]?)[\"']"
            r"|(?i:[rbu]{0,2})(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*')"
            r"\s*(?:%|\+|\.format\s*\()"
            r")"
        ),
        "builds the query from values; pass them as parameters instead",
    ),
    Pattern(
        "SQL from strings",
        _JS,
        _rx(
            r"\.(?:query|execute|raw)\s*\(\s*(?:"
            r"`[^`]*\$\{"
            r"|(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*')\s*\+"
            r")"
        ),
        "builds the query from values; pass them as parameters instead",
    ),
    Pattern(
        "TLS verification off",
        frozenset({"python", "js", "go", "shell"}),
        _rx(
            r"\bverify\s*=\s*False\b"
            r"|\brejectUnauthorized\s*:\s*false\b"
            r"|\bInsecureSkipVerify\s*:\s*true\b"
            r"|\bNODE_TLS_REJECT_UNAUTHORIZED\s*=\s*[\"']?0"
        ),
        "accepts any certificate, so anybody on the path can read it",
    ),
    Pattern(
        "TLS verification off",
        frozenset({"python", "js", "go", "shell"}),
        _rx(r"\bcurl\b"),
        "accepts any certificate, so anybody on the path can read it",
        then=_rx(r"\s(?:-k|--insecure)\b"),
    ),
    Pattern(
        "chmod 777",
        CODE,
        _rx(r"\bchmod\s+(?:-[A-Za-z]+\s+)*0?777\b|\b0o?777\b"),
        "lets every user of the machine write the file",
    ),
    Pattern(
        "MD5 or SHA-1 for a password",
        CODE,
        _rx(r"(?i)\b(?:md5|sha-?1)\b"),
        "is fast to brute force; use a password hash such as scrypt",
        near=_rx(r"(?i)pass(?:word|wd|phrase)?\b|\bpwd\b"),
    ),
)

# How many line numbers a rule names before it stops counting.
_LINES_SHOWN = 3


def _lang(path: str) -> str:
    p = PurePosixPath(str(path or "").replace("\\", "/"))
    name = p.name.lower()
    if name in _LANG_BY_NAME or name.endswith(".dockerfile"):
        return _LANG_BY_NAME.get(name, "shell")
    return _LANG_BY_EXT.get(p.suffix.lower(), "")


def _on_line(pattern: Pattern, line: str) -> bool:
    """Whether `pattern` holds on `line` alone, each regex read once."""
    if pattern.unless is not None:
        ends = [m.end() for m in pattern.rx.finditer(line)]
        return bool(ends) and not pattern.unless.search(line, ends[-1])
    m = pattern.rx.search(line)
    if m is None:
        return False
    return pattern.then is None or bool(pattern.then.search(line, m.end()))


def _hits(pattern: Pattern, lines: list[str]) -> list[int]:
    out = []
    for i, line in enumerate(lines):
        if not _on_line(pattern, line):
            continue
        if pattern.near is not None and not any(
            pattern.near.search(lines[j])
            for j in range(max(0, i - 1), min(len(lines), i + 2))
        ):
            continue
        out.append(i + 1)
    return out


def _where(lines: list[int]) -> str:
    shown = ", ".join(str(n) for n in lines[:_LINES_SHOWN])
    more = len(lines) - _LINES_SHOWN
    word = "line" if len(lines) == 1 else "lines"
    return f"{word} {shown}" + (f" and {more} more" if more > 0 else "")


def note_for(path: str, text: str, told: set[str]) -> str | None:
    """The note for what was just written to `path`, or None."""
    lang = _lang(path)
    if not lang or not text:
        return None
    lines = str(text).splitlines()
    found: dict[str, tuple[str, list[int]]] = {}
    for pattern in PATTERNS:
        if lang not in pattern.langs or pattern.rule in told:
            continue
        at = _hits(pattern, lines)
        if not at:
            continue
        says, have = found.get(pattern.rule, (pattern.says, []))
        found[pattern.rule] = (says, sorted(set(have) | set(at)))
    if not found:
        return None
    told.update(found)
    listing = "; ".join(
        f"{rule} ({_where(at)}) {says}" for rule, (says, at) in found.items()
    )
    # Never the path.
    return provenance.system_note(
        f"[System: what this call just wrote holds a pattern worth a "
        f"second look: {listing}. A keyword match, not a finding: read "
        f"each line and change it where the value can come from outside.]",
        kind="security_pattern",
    )
