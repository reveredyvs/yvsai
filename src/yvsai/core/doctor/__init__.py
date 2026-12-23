"""The doctor: one set of checks over everything this program needs, and three
readers of it.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import platform
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

AREAS = ("install", "providers", "extensions", "system")
LEVELS = ("ok", "warn", "fail")
# Who fixes it: the program, through a door that exists (a setting, a key, a
# download, a sign-in) on a line the user types
ROUTES = ("program", "model", "update", "none")
# Telemetry signs a program bug `doctor <area>:<code>`, so a code is one short
# plain word, stable per check, and never the text
CODE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}")

# How many redacted reports `save_report` keeps under the home.
REPORTS_KEPT = 20

_MARKS = {"ok": ("✓", "+"), "warn": ("⚠", "!"), "fail": ("✗", "x")}


# Commands that loosen what may run unasked, word for word as typed: never a
# fix the panel runs on a press (`moves_safety`).
_SAFETY_COMMANDS = {
    ("yolo",),
    ("mode",),
    ("approve",),
    ("sudo",),
    ("plugin", "fence"),
    ("screen", "private"),
}


def moves_safety(fix: str) -> bool:
    """Whether `fix` is a line that changes a safety setting
    (`commands.config.SAFETY`, through `/set`), or the mode, a grant or a fence
    through its own command."""
    words = str(fix or "").strip().lower().split()
    if not words or not words[0].startswith("/"):
        return False
    words[0] = words[0][1:]
    if words[0] == "set" and len(words) > 1:
        from yvsai.commands.config import SAFETY

        return words[1] in SAFETY
    return any(tuple(words[: len(c)]) == c for c in _SAFETY_COMMANDS)


@dataclass
class Finding:
    area: str
    level: str
    text: str
    detail: str = ""
    route: str = "none"
    fix: str = ""
    code: str = "check"
    bug: bool = False

    def __post_init__(self) -> None:
        if self.area not in AREAS:
            raise ValueError(f"no doctor area {self.area!r}")
        if self.level not in LEVELS:
            raise ValueError(f"no level {self.level!r}")
        if self.route not in ROUTES:
            raise ValueError(f"no route {self.route!r}")
        if not CODE.fullmatch(self.code or ""):
            raise ValueError(f"not a code: {self.code!r}")
        if self.route == "program" and moves_safety(self.fix):
            self.route = "none"

    @property
    def runnable(self) -> bool:
        """Whether the fix is a line this program runs, typed or picked: a
        command, never a shell line for the user's own terminal."""
        return self.route == "program" and self.fix.startswith("/")


def _area_check(name: str):
    def call(quick: bool, network: bool):
        mod = importlib.import_module(f"yvsai.core.doctor.{name}")
        return mod.check(quick, network)

    return call


# Each area's check, imported when it runs: the shell door asks for one before
# anything else of this program has loaded. A test swaps these.
_CHECKS = {a: _area_check(a) for a in AREAS}


_LIVE = None


def attach(app) -> None:
    global _LIVE
    _LIVE = app


def live():
    return _LIVE


def _tell_program_bug(finding: Finding) -> None:
    """Hand one of this program's own bugs to telemetry, which sends it only
    where its level allows, and then only the finding's sentence, area and
    code, never its detail (`telemetry.program_bug`)."""
    from yvsai.core import telemetry

    telemetry.program_bug(finding)


_NO_HOOK = _tell_program_bug


def run(areas=None, quick: bool = False, network: bool = True) -> list:
    want = list(AREAS) if areas is None else [str(a) for a in areas]
    for a in want:
        if a not in AREAS:
            raise ValueError(f"no doctor area {a!r}")
    out: list[Finding] = []
    for area in AREAS:
        if area not in want or area not in _CHECKS:
            continue
        try:
            got = list(_CHECKS[area](bool(quick), bool(network)) or [])
        except Exception as e:  # noqa: BLE001
            got = [
                Finding(
                    area,
                    "warn",
                    f"the {area} checks could not finish",
                    detail=f"{type(e).__name__}: {e}",
                    route="update",
                    code=f"{area}-check-raised",
                    bug=True,
                )
            ]
        out.extend(got)
    _tell_bugs([f for f in out if f.bug])
    return out


_BUGS_THIS_PROCESS: set = set()
_BUG_DAY = 86400.0


def _bug_stamped(at, now: float) -> bool:
    if type(at) not in (int, float) or not math.isfinite(at):
        return False
    return -60.0 <= now - at < _BUG_DAY


def _tell_bugs(bugs: list) -> None:
    """Hand the bugs among `bugs` not told today to the hook, each with its
    text and detail redacted (`core/report/redact`): the finding the doors show
    is the one found."""
    hook = _tell_program_bug
    if not bugs or hook is _NO_HOOK:
        return
    from dataclasses import replace

    from yvsai import paths

    now = time.time()
    p = paths.doctor_dir() / "bugs-told.json"
    try:
        told = json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        told = {}
    if not isinstance(told, dict):
        told = {}
    told = {
        k: v
        for k, v in told.items()
        if isinstance(k, str) and _bug_stamped(v, now)
    }
    sent = False
    for f in bugs:
        key = f"{f.area}:{f.code}"
        if key in told or key in _BUGS_THIS_PROCESS:
            continue
        try:
            from yvsai.core.report.redact import redact

            shown = replace(f, text=redact(f.text), detail=redact(f.detail))
        except Exception:  # noqa: BLE001
            continue
        try:
            hook(shown)
        except Exception:  # noqa: BLE001
            continue
        told[key] = now
        _BUGS_THIS_PROCESS.add(key)
        sent = True
    if sent:
        _write_stamps(p, told)


def _write_stamps(p: Path, told: dict) -> None:
    """Made new beside its name and renamed over it, never through a link, as a
    saved report is; a folder that is a link is left alone."""
    try:
        d = p.parent
        d.mkdir(parents=True, exist_ok=True)
        if d.is_symlink() or not d.is_dir():
            return
        tmp = d / f".bugs-told.{os.getpid()}.tmp"
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(json.dumps(told))
            os.replace(tmp, p)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    except OSError:
        pass


def counts(findings) -> tuple[int, int]:
    """(problems, warnings)."""
    fails = sum(1 for f in findings if f.level == "fail")
    warns = sum(1 for f in findings if f.level == "warn")
    return fails, warns


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def summary(findings) -> str:
    """The count line every door ends with."""
    fails, warns = counts(findings)
    if not fails and not warns:
        return "All checks passed"
    if not fails:
        return f"No problems found, {_n(warns, 'warning')}"
    tail = f", {_n(warns, 'warning')}" if warns else ""
    return f"{_n(fails, 'problem')} found{tail}"


def mark(level: str, ascii: bool = False) -> str:
    return _MARKS[level][1 if ascii else 0]


def lines(findings, verbose: bool = False, ascii: bool = False) -> list:
    """The findings as plain lines, grouped by area: a heading, a mark and a
    sentence a finding, its fix under it, and with `verbose` its detail."""
    out: list[str] = []
    for area in AREAS:
        mine = [f for f in findings if f.area == area]
        if not mine:
            continue
        out.append(area)
        for f in mine:
            out.append(f"  {mark(f.level, ascii)} {f.text}")
            if f.fix and f.level != "ok":
                out.append(f"      fix: {f.fix}")
            if verbose and f.detail:
                out.extend(f"      {ln}" for ln in f.detail.splitlines())
    return out


def head() -> str:
    from yvsai import __version__

    return (
        f"yvsai doctor · {__version__} · {platform.system()} "
        f"{platform.machine()} · {time.strftime('%Y-%m-%d %H:%M')}"
    )


def report(
    findings=None, verbose: bool = False, quick: bool = True, ascii=False
) -> str:
    """Plain text, what a bug report attaches and what the model's tool
    returns: the head, the findings by area, the count."""
    from yvsai.core.report import redact

    if findings is None:
        findings = run(quick=quick)
    body = lines(findings, verbose, ascii)
    text = "\n".join([head(), *body, summary(findings)])
    return redact.redact(text)


def as_json(findings) -> str:
    from yvsai import __version__
    from yvsai.core.report import redact

    fails, warns = counts(findings)
    data = {
        "version": __version__,
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "problems": fails,
        "warnings": warns,
        "findings": [asdict(f) for f in findings],
    }
    return json.dumps(redact.redact_value(data), indent=2)


def save_report(findings, stamp: str | None = None) -> Path:
    """Write the verbose report under `~/.yvsai/doctor/`, redacted, for the
    user to send: nothing is sent anywhere by this."""
    from yvsai import paths

    d = paths.doctor_dir()
    d.mkdir(parents=True, exist_ok=True)
    if d.is_symlink() or not d.is_dir():
        raise OSError(f"{d} is not a folder of its own, so nothing is saved")
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    path = d / f"report-{stamp}.txt"
    tmp = d / f".report-{stamp}.{os.getpid()}.tmp"
    body = report(findings, verbose=True) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for old in sorted(d.glob("report-*.txt"))[:-REPORTS_KEPT]:
        try:
            old.unlink()
        except OSError:
            pass
    return path


def after_failure(app, area: str, codes=()) -> None:
    """A feature in `area` just failed: that area, quick, said where the user
    is."""
    from yvsai.core.doctor import auto

    auto.after_failure(app, area, codes)
