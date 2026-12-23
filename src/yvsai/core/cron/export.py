"""Handing the clock to the operating system, which has been doing this since
1975.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from yvsai import paths
from yvsai.core.cron import schedule as sched

KINDS = ("systemd", "launchd", "crontab")


def _x(text: str) -> str:
    """XML text: a scope or a path with `&` or `<` in it is otherwise a plist
    launchd will not load."""
    from xml.sax.saxutils import escape

    return escape(str(text))


def _env() -> dict[str, str]:
    """What a unit has to carry to find the right state and the right project."""
    import os

    out = {"YVSAI_SCOPE": paths.current_scope()}
    if os.environ.get("YVSAI_HOME", "").strip():
        out["YVSAI_HOME"] = str(paths.home())
    return out


_DOW = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def _values(field, star: bool, width: int = 2) -> str:
    """A parsed field as an explicit list, or `*`."""
    if star:
        return "*"
    return ",".join(f"{v:0{width}d}" for v in sorted(field))


def _oncalendar(s: sched.Schedule, anchor: float | None = None) -> str:
    """A parsed schedule as systemd's own calendar syntax, or ""."""
    if s.kind == "every":
        return _interval(s, anchor)
    if s.when is not None:
        # An `at` moment, year and all. The zone goes after it, as for
        # every calendar.
        from datetime import datetime
        from zoneinfo import ZoneInfo

        at = datetime.fromtimestamp(s.when, ZoneInfo(s.zone))
        return f"{at:%Y-%m-%d %H:%M}:00"
    if s.kind == "once":
        if anchor is None or not s.seconds:
            return ""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        at = datetime.fromtimestamp(anchor + s.seconds, ZoneInfo(s.zone))
        return f"{at:%Y-%m-%d %H:%M:%S}"
    if s.kind != "cron":
        return ""
    dom_star, dow_star = s.stars[2], s.stars[4]
    if not dom_star and not dow_star:
        return ""
    mi = _values(s.fields[0], s.stars[0])
    ho = _values(s.fields[1], s.stars[1])
    day = _values(s.fields[2], dom_star)
    mon = _values(s.fields[3], s.stars[3])
    wd = (
        ""
        if dow_star
        else ",".join(_DOW[v] for v in sorted(s.fields[4]) if 0 <= v <= 6)
    )
    head = f"{wd} " if wd else ""
    return f"{head}*-{mon}-{day} {ho}:{mi}:00"


def _no_calendar(said: str, s: sched.Schedule) -> str:
    """Why `_oncalendar` had nothing, in the words of that schedule."""
    if s.kind == "every":
        return (
            f"{said!r} has no clean OnCalendar form — a calendar step "
            f"restarts each hour and each day, so an interval has to "
            f"divide an hour or a day to be one. Use five cron fields, or "
            f"the crontab export, which speaks the expression as written"
        )
    if s.kind == "cron":
        return (
            f"{said!r} names a day of the month AND a day of the week, "
            f"which cron reads as either and systemd's calendar only as "
            f"both. Name one of the two, or use the crontab export, which "
            f"speaks the expression as written"
        )
    return (
        f"{said!r} is a delay with no moment to count from — give the task "
        f"an exact time (at YYYY-MM-DD HH:MM)"
    )


def _interval(s: sched.Schedule, anchor: float | None) -> str:
    """An interval as a calendar time, or "" where a calendar cannot say it."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    secs = int(s.seconds)
    if secs < 60 or secs % 60:
        return ""
    mins = secs // 60
    at = None
    if anchor is not None:
        try:
            at = datetime.fromtimestamp(anchor, ZoneInfo(s.zone))
        except Exception:  # noqa: BLE001
            at = None
    if mins < 60:
        if 60 % mins:
            return ""
        if at is None:
            return f"*:0/{mins}"
        return f"*:{at.minute % mins:02d}/{mins}:00"
    if mins % 60:
        return ""
    hours = mins // 60
    if hours == 24:
        return (
            f"*-*-* {at.hour:02d}:{at.minute:02d}:00"
            if at
            else ("*-*-* 00:00:00")
        )
    if hours > 24 or 24 % hours:
        return ""
    if at is None:
        return f"*-*-* 0/{hours}:00:00"
    return f"*-*-* {at.hour % hours:02d}/{hours}:{at.minute:02d}:00"


def _sd_quote(value: str) -> str:
    """A systemd unit value in double quotes, its specifiers escaped."""
    v = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{v}"'


def _sd_arg(arg: str) -> str:
    """One ExecStart argument after the first, as systemd parses a command
    line: double quotes, `%` doubled, and `$` doubled too, because systemd
    expands `$NAME` in the arguments."""
    return _sd_quote(arg).replace("$", "$$")


def _plain(text: str, what: str) -> str:
    """`text`, or refused if a control character is in it."""
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise sched.CronError(
            f"{what} has a control character in it ({text!r}) — a unit "
            f"file is one directive per line and cannot carry it. Rename "
            f"it, or use the in-app clock"
        )
    return text


def _check_calendar(cal: str) -> None:
    """Ask systemd itself, where it is here."""
    import shutil
    import subprocess

    if not shutil.which("systemd-analyze"):
        return
    try:
        out = subprocess.run(
            ["systemd-analyze", "calendar", cal],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return
    if out.returncode != 0:
        raise sched.CronError(
            f"systemd refuses the calendar {cal!r}: "
            f"{(out.stderr or out.stdout).strip()[:200]}"
        )


# Above this many trigger dicts, a launchd plist is a wall of XML nobody will
# read and every one of them is a fire.
_MAX_CALENDAR = 60


def _calendar_intervals(s: sched.Schedule) -> list[dict] | None:
    """`StartCalendarInterval` entries, or None if launchd cannot say it."""
    if s.kind != "cron":
        return None
    dom_star, dow_star = s.stars[2], s.stars[4]
    base = []
    for h in sorted(s.fields[1]) if not s.stars[1] else [None]:
        for m in sorted(s.fields[0]) if not s.stars[0] else [None]:
            slot = {}
            if h is not None:
                slot["Hour"] = h
            if m is not None:
                slot["Minute"] = m
            base.append(slot)
    months = sorted(s.fields[3]) if not s.stars[3] else [None]
    out = []
    for mon in months:
        for slot in base:
            head = dict(slot)
            if mon is not None:
                head["Month"] = mon
            if dom_star and dow_star:
                out.append(head)
                continue
            if not dom_star:
                for d in sorted(s.fields[2]):
                    out.append({**head, "Day": d})
            if not dow_star:
                for w in sorted(s.fields[4]):
                    out.append({**head, "Weekday": w})
    if not out or len(out) > _MAX_CALENDAR:
        return None
    return out


def unit_text(task, kind: str) -> tuple[str, Path]:
    """The unit and where it goes."""
    if kind not in KINDS:
        raise sched.CronError(f"unknown export format: {kind!r}")
    cwd = _plain(os.getcwd(), "the working directory")
    env = {k: _plain(v, k) for k, v in _env().items()}
    argv = [_plain(a, "this program's path") for a in paths.self_argv()]
    s = sched.parse_schedule(task.schedule, task.zone)

    if kind == "crontab":
        if s.kind != "cron":
            raise sched.CronError(
                f"{task.schedule!r} is not a cron expression — crontab "
                f"cannot express it. Use the systemd export, or give the "
                f"task a five-field schedule"
            )
        # In the project, as the units are; and `%` escaped
        words = (
            f"cd {shlex.quote(cwd)} && "
            + " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
            + " "
            + " ".join(shlex.quote(a) for a in argv)
            + f" --cron {task.name}"
        )
        line = f"{task.schedule} {words.replace('%', chr(92) + '%')}\n"
        return line, Path("(paste into `crontab -e`)")

    if kind == "launchd":
        label = f"dev.yvsai.cron.{task.name}"
        if s.kind == "once":
            raise sched.CronError(
                "launchd has no one-shot trigger, and an agent that fires "
                "forever is not what a `30m` task asked for. Use the "
                "in-app clock for one-shots, or give it a recurring "
                "schedule"
            )
        if s.kind == "every":
            when = (
                f"  <key>StartInterval</key>"
                f"<integer>{int(s.seconds)}</integer>\n"
            )
        else:
            slots = _calendar_intervals(s)
            if slots is None:
                raise sched.CronError(
                    f"{task.schedule!r} does not fit a launchd calendar — "
                    f"use the crontab export, which speaks the expression "
                    f"as written"
                )
            when = (
                "  <key>StartCalendarInterval</key>\n  <array>\n"
                + "".join(
                    "    <dict>"
                    + "".join(
                        f"<key>{k}</key><integer>{v}</integer>"
                        for k, v in sorted(slot.items())
                    )
                    + "</dict>\n"
                    for slot in slots
                )
                + "  </array>\n"
            )
        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n'
            "<dict>\n"
            f"  <key>Label</key><string>{label}</string>\n"
            "  <key>ProgramArguments</key>\n"
            "  <array>\n"
            + "".join(f"    <string>{_x(a)}</string>\n" for a in argv)
            + f"    <string>--cron</string><string>{task.name}</string>\n"
            "  </array>\n"
            f"  <key>WorkingDirectory</key><string>{_x(cwd)}</string>\n"
            "  <key>EnvironmentVariables</key>\n"
            "  <dict>"
            + "".join(
                f"<key>{k}</key><string>{_x(v)}</string>"
                for k, v in env.items()
            )
            + "</dict>\n"
            + when
            + "  <key>RunAtLoad</key><false/>\n"
            "</dict>\n"
            "</plist>\n"
        )
        return plist, Path.home() / "Library/LaunchAgents" / f"{label}.plist"

    cal = _oncalendar(s, task.created_at)
    if not cal:
        raise sched.CronError(_no_calendar(task.schedule, s))
    # In the task's own zone. Dropped, `0 9 * * *` made in Tokyo fired at
    # this machine's nine.
    cal = f"{cal} {task.zone}"
    _check_calendar(cal)
    if cwd.endswith("\\"):
        # Unquotable there, and a backslash ending a unit-file line
        # joins the next line onto it.
        raise sched.CronError(
            f"the working directory ends in a backslash ({cwd!r}) — a unit "
            f"file reads that as the line going on, so it cannot name it"
        )
    workdir = cwd.replace("%", "%%")
    start = " ".join([_sd_quote(argv[0])] + [_sd_arg(a) for a in argv[1:]]) + (
        f" --cron {task.name}"
    )
    stem = f"yvsai-cron-{task.name}"
    unit = (
        f"# Written by yvsai for scheduled task {task.name!r}.\n"
        f"# Persistent=true starts the task at boot after a fire missed\n"
        f"# while the machine was off; the task itself decides whether a\n"
        f"# late run happens (once, within a week, if it allows catch-up).\n"
        "[Unit]\n"
        f"Description=yvsai scheduled task {task.name}\n\n"
        "[Timer]\n"
        f"OnCalendar={cal}\n"
        "AccuracySec=30s\n"
        "Persistent=true\n"
        "Unit=%s.service\n\n" % stem + "[Install]\nWantedBy=timers.target\n"
    )
    service = (
        "[Unit]\n"
        f"Description=yvsai scheduled task {task.name}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        # The project, not the home directory a user unit starts in:
        # there the run read the wrong tree, and `workspace` fenced all
        # of home.
        f"WorkingDirectory={workdir}\n"
        + "".join(
            f"Environment={_sd_quote(f'{k}={v}')}\n" for k, v in env.items()
        )
        + f"ExecStart={start}\n"
    )
    where = Path.home() / ".config/systemd/user"
    both = (
        f"# --- {where / (stem + '.service')}\n{service}\n"
        f"# --- {where / (stem + '.timer')}\n{unit}"
    )
    return both, where / f"{stem}.timer"


def _run(argv: list[str]) -> tuple[int, str] | None:
    """`(exit code, what it printed)`, or None where it could not run."""
    import shutil
    import subprocess

    if not shutil.which(argv[0]):
        return None
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _systemctl(*args: str) -> tuple[int, str] | None:
    """`systemctl --user …`, best effort: no systemd, no error."""
    return _run(["systemctl", "--user", *args])


def _launchctl(*args: str) -> tuple[int, str] | None:
    return _run(["launchctl", *args])


def turn_on(kind: str, where: Path) -> tuple[bool, str]:
    """Start a timer `install_timer` just wrote: `(on, what to say)`."""
    if kind == "launchd":
        how = f"launchctl load {where}"
        r = _launchctl("load", str(where))
        if r is None or r[0] != 0:
            said = (r[1].strip()[:300] if r else "") or "launchctl is not here"
            return False, f"could not turn it on ({said}). Run `{how}`."
        return True, "turned on (launchctl load)"
    unit = where.name
    how = (
        f"systemctl --user daemon-reload && systemctl --user enable --now "
        f"{unit}"
    )
    for args in (("daemon-reload",), ("enable", "--now", unit)):
        r = _systemctl(*args)
        if r is None:
            return False, (
                f"could not turn it on: systemctl --user could not be run "
                f"here. Run `{how}`."
            )
        if r[0] != 0:
            said = r[1].strip()[:300] or f"exit {r[0]}"
            return False, (
                f"could not turn it on: `systemctl --user {' '.join(args)}` "
                f"said: {said}. Run `{how}`."
            )
    r = _systemctl("show", unit, "-p", "NextElapseUSecRealtime", "--value")
    nxt = r[1].strip() if r and r[0] == 0 else ""
    return True, "turned on" + (
        f"; systemd says it next fires {nxt}" if nxt else ""
    )


def uninstall(name: str, bound: dict) -> list[str]:
    """Take down the units `install_timer` wrote for a task, and say which."""
    stem = f"yvsai-cron-{name}"
    sd = Path.home() / ".config/systemd/user"
    la = Path.home() / "Library/LaunchAgents"
    ours = {
        sd / f"{stem}.timer",
        sd / f"{stem}.service",
        la / f"dev.yvsai.cron.{name}.plist",
    }
    files = [Path(f) for f in bound.get("files", []) if isinstance(f, str)]
    if bound.get("kind") == "systemd":
        _systemctl("disable", "--now", f"{stem}.timer")
    if bound.get("kind") == "launchd":
        for f in files:
            if f in ours:
                _launchctl("unload", str(f))
    gone = []
    for f in files:
        if f in ours and f.exists():
            try:
                f.unlink()
                gone.append(str(f))
            except OSError:
                pass
    if bound.get("kind") == "systemd" and gone:
        _systemctl("daemon-reload")
    return gone


def health_line() -> str:
    """The crontab entry for the watchdog."""
    env = " ".join(
        f"{k}={shlex.quote(_plain(v, k))}" for k, v in _env().items()
    )
    argv = [_plain(a, "this program's path") for a in paths.self_argv()]
    words = f"{env} {' '.join(shlex.quote(a) for a in argv)} --cron-health"
    # `%` escaped for the reason `unit_text`'s crontab line gives.
    return f"*/10 * * * * {words.replace('%', chr(92) + '%')}\n"
