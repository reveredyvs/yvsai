"""What a loaded skill's `allowed-tools` lets run without a card."""

from __future__ import annotations

import re

# What makes a command more than one simple command, or lets the shell build
# part of it: never covered by a rule with a specifier.
_NOT_SIMPLE = re.compile(r"[;&|\n\r`$<>()\\{}]")
_SPECIFIED = re.compile(r"^([A-Za-z0-9_]+)\((.*)\)$", re.S)
_NATIVE = re.compile(r"[a-z][a-z0-9_]*")


def expand(rule: str, folder: str = "", extra: dict | None = None) -> str:
    """`rule` with the skill's own folder written in where it names
    `${CLAUDE_SKILL_DIR}`, and the plugin's variables (`extra`) too."""
    values = dict(extra or {})
    if folder:
        values["CLAUDE_SKILL_DIR"] = folder
    for k, v in values.items():
        rule = rule.replace("${" + k + "}", str(v))
    return rule


def _tools_of(name: str) -> tuple[str, ...]:
    """The tools here a bare rule names."""
    from yvsai.store.plugins import loaders

    if name.startswith("mcp__") and name.count("__") >= 2:
        return (name[len("mcp__") :],)
    if name in loaders._TOOLS:
        return loaders._TOOLS[name]
    if _NATIVE.fullmatch(name):
        return (name,)
    return ()


def tool_allowed(rules, tool: str) -> bool:
    """Whether a bare rule among `rules` names `tool`."""
    for r in rules:
        r = str(r).strip()
        if _SPECIFIED.match(r):
            continue
        if tool in _tools_of(r):
            return True
    return False


def _one_line(cmd: str) -> str:
    return " ".join(str(cmd).split())


def _spec_matches(spec: str, cmd: str) -> bool:
    spec = _one_line(spec)
    if not spec:
        return False
    if spec.endswith(":*"):
        head = spec[:-2].rstrip()
        return cmd == head or cmd.startswith(head + " ")
    pattern = "".join(".*" if ch == "*" else re.escape(ch) for ch in spec)
    if re.fullmatch(pattern, cmd, re.S):
        return True
    return spec.endswith(" *") and cmd == spec[:-2].rstrip()


def command_allowed(rules, cmd: str) -> bool:
    """Whether `rules` let the shell command `cmd` run."""
    text = _one_line(cmd)
    if not text:
        return False
    simple = _NOT_SIMPLE.search(str(cmd)) is None
    for r in rules:
        r = str(r).strip()
        if r == "Bash":
            return True
        m = _SPECIFIED.match(r)
        if not m or m.group(1) != "Bash" or not simple:
            continue
        if _spec_matches(m.group(2), text):
            return True
    return False


def said(name: str) -> str:
    """A skill's name as one printable line, for the route's sentence."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(name))
    return " ".join(text.split())[:80]
