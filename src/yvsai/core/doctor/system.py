"""The system: the fence this kernel can build, the private screen, and this
program's own failures of the last few days.
"""

from __future__ import annotations

import json
import os
import sys
import time

from yvsai.core.doctor import Finding
from yvsai.core.doctor._text import plain

CODES = {
    "sandbox-off": "the sandbox is off",
    "sandbox-ok": "the chosen fence is in force",
    "sandbox-missing": "the chosen fence cannot be built here",
    "screen-fenced": "a private screen would run fenced",
    "screen-unsealed": "a private screen would not be sealed",
    "screen-no-namespace": "a private screen would run with no fence",
    "screen-missing": "a program a private screen needs is missing",
    "bug-worker": "a turn ended on this program's own exception",
    "bug-boot": "a start failed on this program's own exception",
    "bug-command": "a slash command failed on this program's own exception",
    "bug-render": "an answer the writer could not draw",
    "bug-embedder": "the embedder died twice and was given up on",
    "bug-none": "no failures of this program in the last few days",
}

# How far back a failure is still worth an update.
DAYS = 3
# Bounds on the sweep: the newest traces, read from their end.
FILES, FILES_QUICK = 40, 12
TAIL, TAIL_QUICK = 512 * 1024, 64 * 1024

# trace kind (and `where`) -> (code, level, sentence for N times).
_BUGS = {
    ("error", "worker"): (
        "bug-worker",
        "fail",
        "a turn ended on an internal error of yvsai's",
    ),
    ("error", "boot"): (
        "bug-boot",
        "fail",
        "yvsai failed to start on an internal error",
    ),
    ("error", "command"): (
        "bug-command",
        "fail",
        "a command failed on an internal error of yvsai's",
    ),
    ("render_fault", ""): (
        "bug-render",
        "warn",
        "an answer could not be drawn and was shown as plain text",
    ),
    ("embedder_failed", ""): (
        "bug-embedder",
        "warn",
        "the embedding server kept dying and was switched off",
    ),
}


def _f(level, text, code, **kw) -> Finding:
    return Finding("system", level, text, code=code, **kw)


def check(quick: bool, network: bool) -> list:
    out = _sandbox()
    out += _screen()
    out += failures(quick)
    return out


def _settings() -> dict:
    try:
        from yvsai.store import settings

        return settings.load_settings()
    except Exception:  # noqa: BLE001
        return {}


def _sandbox() -> list:
    from yvsai.core import sandbox

    s = _settings()
    mode = str(s.get("sandbox", "off") or "off")
    delegate = str(s.get("sandbox_delegation", "deny") or "deny")
    abi = sandbox.abi()
    has_bwrap = sandbox.bwrap_available()
    can = (
        f"Landlock ABI {abi}" if abi else "no Landlock",
        "bubblewrap works" if has_bwrap else "no working bubblewrap",
    )
    detail = ", ".join(can)
    if mode not in ("workspace", "readonly"):
        return [
            _f(
                "ok",
                f"the sandbox is off; this machine has {detail}",
                "sandbox-off",
            )
        ]
    gaps = sandbox.missing(mode, delegate)
    if not gaps:
        return [
            _f(
                "ok",
                f"the sandbox ({mode}) is in force",
                "sandbox-ok",
                detail=detail,
            )
        ]
    return [
        _f(
            "fail",
            f"the sandbox is set to {mode}, and this machine has {what}",
            "sandbox-missing",
            detail=detail,
            # The line to type, never one press: each remedy moves
            # the fence (`/set sandbox off`, `/set
            # sandbox_delegation allow`)
            route="none",
            fix=remedy,
        )
        for what, remedy in gaps
    ]


def _screen() -> list:
    if not sys.platform.startswith("linux"):
        return []
    try:
        from yvsai.core.screen import bundle, private
    except Exception:  # noqa: BLE001
        return []
    out = []
    lacks = private.missing()
    for prog, cmd in lacks:
        fix, route = cmd, "none"
        if prog == "Xvfb" and bundle.offered():
            fix, route = "/screen install", "program"
        out.append(
            _f(
                "warn",
                f"a private screen cannot start: {prog} is not installed",
                "screen-missing",
                route=route,
                fix=fix,
            )
        )
    if lacks:
        return out
    st = private.state()
    if st == "fenced":
        out.append(
            _f("ok", "a private screen would run fenced", "screen-fenced")
        )
    elif st == "unsealed":
        causes = "; ".join(
            " ".join(x for x in c if x) for c in private.causes()
        )
        out.append(
            _f(
                "warn",
                "a private screen would run fenced for files but not sealed",
                "screen-unsealed",
                detail=plain(causes, 400),
                route="program",
                fix="/screen status",
            )
        )
    else:
        out.append(
            _f(
                "warn",
                "a private screen would run with no fence on this machine",
                "screen-no-namespace",
                route="program",
                fix="/screen status",
            )
        )
    return out


def _traces(limit: int) -> list:
    from yvsai import paths

    found = []
    roots = [
        (paths.projects_root(), "*/sessions/*/trace.jsonl*"),
        (paths.logs_dir(), "trace.jsonl*"),
    ]
    since = time.time() - DAYS * 86400
    for root, pattern in roots:
        try:
            for p in root.glob(pattern):
                try:
                    m = p.stat().st_mtime
                except OSError:
                    continue
                if m >= since:
                    found.append((m, p))
        except OSError:
            continue
    found.sort(reverse=True)
    return [p for _, p in found[:limit]]


def _rows(path, tail: int):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - tail))
            data = fh.read()
    except OSError:
        return
    lines = data.split(b"\n")
    if size > tail:
        lines = lines[1:]  # the first is cut mid-row
    for raw in lines:
        if b'"kind"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def _key(row: dict):
    kind = row.get("kind")
    if kind == "error":
        where = str(row.get("where") or "")
        return ("error", "command" if where.startswith("/") else where)
    if kind in ("render_fault", "embedder_failed"):
        return (kind, "")
    return None


def failures(quick: bool = False) -> list:
    """This program's own failures of the last `DAYS` days, one finding a kind,
    newest example in `detail`."""
    since = time.time() - DAYS * 86400
    seen: dict[tuple, list] = {}
    limit = FILES_QUICK if quick else FILES
    tail = TAIL_QUICK if quick else TAIL
    for path in _traces(limit):
        for row in _rows(path, tail):
            key = _key(row)
            if key not in _BUGS:
                continue
            try:
                t = float(row.get("t") or 0)
            except (TypeError, ValueError):
                continue
            if t < since:
                continue
            seen.setdefault(key, []).append((t, row))
    if not seen:
        return [
            _f(
                "ok",
                f"no failures of yvsai's own in the last {DAYS} days",
                "bug-none",
            )
        ]
    out = []
    for key, (code, level, sentence) in _BUGS.items():
        rows = seen.get(key)
        if not rows:
            continue
        rows.sort(key=lambda r: r[0])
        n = len(rows)
        first = time.strftime("%m-%d %H:%M", time.localtime(rows[0][0]))
        last_t, last = rows[-1]
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last_t))
        what = plain(
            last.get("exc") or last.get("error") or last.get("reason") or "",
            300,
        )
        detail = f"last at {when}" + (f": {what}" if what else "")
        times = "once" if n == 1 else f"{n} times since {first}"
        out.append(
            _f(
                level,
                f"{sentence} ({times})",
                code,
                detail=detail,
                route="update",
                fix="/doctor save",
            )
        )
    return out
