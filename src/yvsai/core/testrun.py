"""A test run, read off the summary its runner printed."""

from __future__ import annotations

import re

KEEP = 24

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_UT_RAN = re.compile(r"^Ran (\d+) tests? in ([\d.]+)s\s*$", re.M)
_UT_VERDICT = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$")
_UT_HEAD = re.compile(
    r"^(FAIL|ERROR|UNEXPECTED SUCCESS): (\w+) \(([\w.]+)\)(.*)$"
)
_UT_VERBOSE = re.compile(
    r"^(\w+) \(([\w.]+)\)(?:\n[^\n]*?)? \.\.\. (ok|FAIL|ERROR|skipped|expected"
    r" failure|unexpected success)",
    re.M,
)
_UT_DURATION = re.compile(r"^([\d.]+)s\s+(\w+) \(([\w.]+)\)\s*$", re.M)

# pytest's own words for what a count is, so "3 packages in 1.2s" from an
# installer on the way to the tests is not a run.
_PY_WORD = r"(?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?|deselected|rerun)"
_PY_SUMMARY = re.compile(
    rf"^=*[ \t]*((?:\d+ {_PY_WORD}(?:, )?)+) in ([\d.]+)s\b[^\n]*?=*[ \t]*$",
    re.M,
)
_PY_SHORT = re.compile(r"^(FAILED|ERROR) (\S+?)(?: - (.*))?\s*$", re.M)
_PY_VERBOSE = re.compile(r"^(\S+::\S+) (PASSED|FAILED|ERROR)\b", re.M)
_PY_DURATION = re.compile(
    r"^([\d.]+)s (?:call|setup|teardown)\s+(\S+)\s*$", re.M
)


def parse(output: str) -> dict | None:
    """The run `output` reports, or None when it reports exactly no one."""
    text = _ANSI.sub("", str(output or "")).replace("\r", "")
    ut = list(_UT_RAN.finditer(text))
    py = list(_PY_SUMMARY.finditer(text))
    if len(ut) + len(py) != 1:
        return None
    if ut:
        return _unittest(text, ut[0])
    return _pytest(text, py[0])


def _seconds(s: str) -> str:
    try:
        secs = float(s)
    except ValueError:
        return ""
    if secs >= 60:
        m, r = divmod(int(round(secs)), 60)
        return f"{m}m {r:02d}s"
    return f"{secs:.1f}s" if secs >= 1 else f"{secs:.2f}s"


def _short_id(test_id: str, method: str = "") -> str:
    """`tests.test_roster.TheClaim.test_two` → `TheClaim.test_two`."""
    parts = test_id.split(".")
    if method and parts[-1] != method:
        parts.append(method)
    return ".".join(parts[-2:])


def _unittest(text: str, ran: re.Match) -> dict | None:
    after = text[ran.end() :].lstrip("\n").splitlines()[:3]
    verdict = next(
        (m for ln in after if (m := _UT_VERDICT.match(ln.strip()))), None
    )
    if verdict is None:
        return None
    counts = dict.fromkeys(
        (
            "failures",
            "errors",
            "skipped",
            "expected failures",
            "unexpected successes",
        ),
        0,
    )
    for part in (verdict.group(2) or "").split(","):
        name, _, n = part.strip().partition("=")
        if name in counts and n.strip().isdigit():
            counts[name] = int(n)
    total = int(ran.group(1))
    failed = (
        counts["failures"] + counts["errors"] + counts["unexpected successes"]
    )
    passed = total - failed - counts["skipped"] - counts["expected failures"]
    times = {
        _short_id(m.group(3), m.group(2)): _seconds(m.group(1))
        for m in _UT_DURATION.finditer(text)
    }
    failures = []
    lines = text[: ran.start()].splitlines()
    for i, ln in enumerate(lines):
        m = _UT_HEAD.match(ln)
        if not m:
            continue
        name = _short_id(m.group(3), m.group(2))
        if extra := m.group(4).strip():
            name = f"{name} {extra}"
        failures.append((name, _reason(lines, i + 1)))
    passes = [
        (n, times.get(n, ""))
        for n in _dedupe(
            _short_id(m.group(2), m.group(1))
            for m in _UT_VERBOSE.finditer(text)
            if m.group(3) == "ok"
        )
    ]
    return _run(
        "unittest",
        passed,
        failed,
        counts["skipped"],
        ran.group(2),
        failures,
        passes,
    )


def _reason(lines: list[str], start: int) -> str:
    """The exception line that ends a unittest failure's traceback: the last
    line before the block's blank line or the next rule."""
    last = ""
    for ln in lines[start:]:
        if ln.startswith(("=====", "-----")) and last:
            break
        if not ln.strip():
            if last:
                break
            continue
        if not ln.startswith(("-----", "Traceback", "  ")):
            last = ln.strip()
    return last


def _dedupe(names):
    seen: set[str] = set()
    for n in names:
        if n not in seen:
            seen.add(n)
            yield n


def _pytest(text: str, summary: re.Match) -> dict | None:
    counts: dict[str, int] = {}
    for part in summary.group(1).split(","):
        n, _, word = part.strip().partition(" ")
        if n.isdigit():
            counts[word] = counts.get(word, 0) + int(n)
    if not {"passed", "failed", "error", "errors"} & set(counts):
        return None  # warnings alone, or only deselected: no verdict
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0) + counts.get("error", 0)
    failed += counts.get("errors", 0)
    skipped = counts.get("skipped", 0)
    times = {
        _pytest_name(m.group(2)): _seconds(m.group(1))
        for m in _PY_DURATION.finditer(text)
    }
    head = text[: summary.start()]
    failures = [
        (_pytest_name(m.group(2)), (m.group(3) or "").strip())
        for m in _PY_SHORT.finditer(head)
    ]
    if not failures:
        failures = [
            (_pytest_name(m.group(1)), "")
            for m in _PY_VERBOSE.finditer(head)
            if m.group(2) != "PASSED"
        ]
    passes = [
        (n, times.get(n, ""))
        for n in _dedupe(
            _pytest_name(m.group(1))
            for m in _PY_VERBOSE.finditer(head)
            if m.group(2) == "PASSED"
        )
    ]
    return _run(
        "pytest", passed, failed, skipped, summary.group(2), failures, passes
    )


def _pytest_name(node: str) -> str:
    """`tests/test_a.py::test_two` → `test_a.py::test_two`."""
    path, sep, rest = node.partition("::")
    return path.rsplit("/", 1)[-1] + sep + rest


def _run(runner, passed, failed, skipped, secs, failures, passes) -> dict:
    return {
        "runner": runner,
        "passed": max(0, passed),
        "failed": failed,
        "skipped": skipped,
        "time": _seconds(secs),
        "failures": failures[:KEEP],
        "passes": passes[:KEEP],
    }


def summaries(run: dict, code: int = 0) -> list[str]:
    """The result column's forms, widest first, for the caller to fit."""
    p, f, secs = run["passed"], run["failed"], run["time"]
    if code and not f:
        return [f"{p} passed · exit {code}", f"exit {code}"]
    forms = [f"{p} passed · {f} failed"]
    if secs:
        forms.insert(0, f"{forms[0]} · {secs}")
    forms.append(f"{f} failed" if f else f"{p} passed")
    return forms


def headline(run: dict) -> str:
    """Everything the runner said, for the fold's first row."""
    bits = [f"{run['passed']} passed", f"{run['failed']} failed"]
    if run["skipped"]:
        bits.append(f"{run['skipped']} skipped")
    if run["time"]:
        bits.append(run["time"])
    return " · ".join(bits)
