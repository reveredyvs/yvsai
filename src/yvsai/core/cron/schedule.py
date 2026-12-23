"""When a scheduled task fires."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from yvsai.core.loop import LoopError, parse_duration


class CronError(ValueError):
    """A schedule that cannot be parsed, or a zone nobody has."""


# Up to a minute and a half of stagger, derived from the task name so a job
# never wanders. Not to be kind to the endpoint.
MAX_JITTER = 90

# Below this, an offset is not a stagger, it is a rewrite of the schedule.
_JITTER_FLOOR = 3600

# How far the walk looks before giving up. 29 February is normally within four
# years, but a non-leap century (2100) puts eight between two of them.
_MAX_DAYS = 366 * 9

# minute hour dom month dow
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day-of-month", "month", "day-of-week")


@dataclass(frozen=True)
class Schedule:
    """A parsed schedule."""

    kind: str
    raw: str
    zone: str
    seconds: int = 0
    # An `at` one-shot's instant. None for a delay, which is counted from
    # the anchor instead.
    when: float | None = None
    fields: tuple[frozenset[int], ...] = ()
    stars: tuple[bool, ...] = ()


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as e:
        raise CronError(f"unknown timezone: {name!r}") from e


def _field(part: str, idx: int) -> tuple[frozenset[int], bool]:
    """One cron field to the set of values it matches."""
    lo, hi = _RANGES[idx]
    out: set[int] = set()
    star = part.strip() == "*"
    for chunk in part.split(","):
        chunk = chunk.strip()
        if not chunk:
            raise CronError(f"empty {_NAMES[idx]} field in {part!r}")
        step = 1
        if "/" in chunk:
            chunk, _, s = chunk.partition("/")
            try:
                step = int(s)
            except ValueError as e:
                raise CronError(f"{_NAMES[idx]}: {s!r} is not a step") from e
            if step < 1:
                raise CronError(f"{_NAMES[idx]}: step must be 1 or more")
        if chunk == "*":
            a, b = lo, hi
        elif "-" in chunk.lstrip("-"):
            first, _, second = chunk.partition("-")
            a, b = _num(first, idx), _num(second, idx)
        else:
            a = b = _num(chunk, idx)
        if a > b:
            raise CronError(f"{_NAMES[idx]}: {chunk!r} counts backwards")
        out.update(range(a, b + 1, step))
    if idx == 4:
        # Sunday is 0 and 7 in every cron there is
        if 7 in out:
            out.discard(7)
            out.add(0)
    return frozenset(out), star


def _num(text: str, idx: int) -> int:
    lo, hi = _RANGES[idx]
    try:
        v = int(text)
    except ValueError as e:
        raise CronError(
            f"{_NAMES[idx]}: {text!r} is not a number. Names like MON and "
            f"JAN, and the extended syntax L, W and ?, are not supported"
        ) from e
    if not lo <= v <= hi:
        raise CronError(f"{_NAMES[idx]}: {v} is outside {lo}-{hi}")
    return v


_AT_FULL = re.compile(
    r"^at\s+(\d{4})-(\d{1,2})-(\d{1,2})[ T]+(\d{1,2}):(\d{2})$", re.I
)
_AT_TIME = re.compile(r"^at\s+(\d{1,2}):(\d{2})$", re.I)


def _parse_at(said: str, zone: str) -> Schedule:
    """`at YYYY-MM-DD HH:MM` as one instant in `zone`, or `CronError`."""
    m = _AT_FULL.match(said)
    if m is None:
        if _AT_TIME.match(said):
            raise CronError(
                f"{said!r} has no date. Saved through /cron add or "
                f"cron_create it is given the next one; here, write it in "
                f"full: `at 2026-11-26 14:30`"
            )
        raise CronError(
            f"not a moment: {said!r}. Write `at 2026-11-26 14:30`, in the "
            f"task's zone, or `at 14:30` for the next one"
        )
    y, mo, d, h, mi = (int(g) for g in m.groups())
    try:
        naive = datetime(y, mo, d, h, mi)
    except ValueError as e:
        raise CronError(f"not a moment: {said!r} ({e})") from e
    ts = _instant(naive, _zone(zone))
    if ts is None:
        raise CronError(
            f"{naive:%Y-%m-%d %H:%M} does not exist in {zone}: the clocks "
            f"go forward over it that night. Pick a time outside the gap"
        )
    return Schedule("once", f"at {naive:%Y-%m-%d %H:%M}", zone, when=float(ts))


def resolve(text: str, zone: str, now: float) -> str:
    """The schedule as it is stored: `at 14:30` given its next date."""
    said = (text or "").strip()
    m = _AT_TIME.match(said)
    if m is not None:
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            return said
        tz = _zone(zone)
        day = datetime.fromtimestamp(now, tz).date()
        for step in range(3):
            d = day + timedelta(days=step)
            naive = datetime(d.year, d.month, d.day, h, mi)
            ts = _instant(naive, tz)
            if ts is not None and ts > now:
                return f"at {naive:%Y-%m-%d %H:%M}"
        return said
    if _AT_FULL.match(said):
        try:
            return _parse_at(said, zone).raw
        except CronError:
            return said
    return said


def happens_twice(sched: Schedule) -> bool:
    """Whether an `at` moment falls in the hour the clocks go back over, so it
    reads two ways and the first was taken."""
    if sched.when is None:
        return False
    tz = _zone(sched.zone)
    naive = datetime.fromtimestamp(sched.when, tz).replace(tzinfo=None)
    first = naive.replace(tzinfo=tz, fold=0).timestamp()
    second = naive.replace(tzinfo=tz, fold=1).timestamp()
    return first != second


def parse_schedule(text: str, zone: str) -> Schedule:
    """The four grammars, or `CronError`."""
    said = (text or "").strip()
    if not said:
        raise CronError("no schedule")
    _zone(zone)

    low = said.lower()
    if low.startswith("at "):
        return _parse_at(said, zone)
    if low.startswith("every "):
        rest = said[len("every ") :].strip()
        try:
            secs = parse_duration(rest)
        except LoopError as e:
            raise CronError(f"not an interval: {rest!r}") from e
        return Schedule("every", said, zone, seconds=secs)

    parts = said.split()
    if len(parts) == 5:
        fields, stars = [], []
        for i, p in enumerate(parts):
            f, s = _field(p, i)
            if not f:
                raise CronError(f"{_NAMES[i]}: {p!r} matches nothing")
            fields.append(f)
            stars.append(s)
        return Schedule(
            "cron", said, zone, fields=tuple(fields), stars=tuple(stars)
        )

    if len(parts) == 1:
        try:
            secs = parse_duration(said)
        except LoopError as e:
            raise CronError(
                f"not a schedule: {said!r}. Use a duration (30m), an "
                f"exact time (at 2026-11-26 14:30), an interval "
                f"(every 2h), or five cron fields (0 9 * * 1-5)"
            ) from e
        return Schedule("once", said, zone, seconds=secs)

    raise CronError(
        f"not a schedule: {said!r}. A cron expression has five fields; "
        f"this has {len(parts)}"
    )


def _instant(naive: datetime, tz: ZoneInfo) -> float | None:
    """A local wall-clock time to an epoch, or None if it never happens."""
    aware = naive.replace(tzinfo=tz)
    ts = aware.timestamp()
    if datetime.fromtimestamp(ts, tz).replace(tzinfo=None) != naive:
        return None
    return ts


def _repeats(day, hour: int, tz: ZoneInfo) -> bool:
    """Whether any of this local hour happens twice."""
    for minute in (0, 59):
        at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
        if at.utcoffset() != at.replace(fold=1).utcoffset():
            return True
    return False


def _date_matches(day, sched: Schedule) -> bool:
    """Vixie's rule: month must match, and when day-of-month and day-of-week
    are BOTH constrained a date matches if either does."""
    if day.month not in sched.fields[3]:
        return False
    dom_star, dow_star = sched.stars[2], sched.stars[4]
    dom_ok = day.day in sched.fields[2]
    # Python's Monday=0; cron's Sunday=0.
    dow_ok = ((day.weekday() + 1) % 7) in sched.fields[4]
    if dom_star and dow_star:
        return True
    if dom_star:
        return dow_ok
    if dow_star:
        return dom_ok
    return dom_ok or dow_ok


def next_fire(
    sched: Schedule, after: float, anchor: float | None = None
) -> float | None:
    """The first fire strictly after `after`, or None if there is none."""
    if sched.when is not None:
        return sched.when if sched.when > after else None
    if sched.kind in ("once", "every"):
        base = after if anchor is None else anchor
        if sched.kind == "once":
            fire = base + sched.seconds
            return fire if fire > after else None
        n = int((after - base) // sched.seconds) + 1
        return base + max(n, 1) * sched.seconds

    tz = _zone(sched.zone)
    hours = sorted(sched.fields[1])
    minutes = sorted(sched.fields[0])
    # Vixie's rule, which cronie keeps: an hour field of `*` is a wildcard
    # job
    both = sched.stars[1]
    day = datetime.fromtimestamp(after, tz).date()
    for _ in range(_MAX_DAYS):
        if _date_matches(day, sched):
            # In the repeated hour, its instants sorted
            for h in hours:
                if not (both and _repeats(day, h, tz)):
                    for m in minutes:
                        ts = _instant(
                            datetime(day.year, day.month, day.day, h, m), tz
                        )
                        if ts is not None and ts > after:
                            return ts
                    continue
                found = []
                for m in minutes:
                    naive = datetime(day.year, day.month, day.day, h, m)
                    ts = _instant(naive, tz)
                    if ts is None:
                        continue
                    found.append(ts)
                    if both:
                        again = naive.replace(tzinfo=tz, fold=1).timestamp()
                        if again != ts:
                            found.append(again)
                for ts in sorted(found):
                    if ts > after:
                        return ts
        day = day + timedelta(days=1)
    return None


# How many fires `missed` walks one at a time before it stops walking and does
# arithmetic instead.
_WALK = 64


def missed(
    sched: Schedule, start: float, end: float, anchor: float | None = None
) -> tuple[float | None, int]:
    if sched.when is not None:
        hit = start < sched.when <= end
        return (sched.when, 1) if hit else (None, 0)
    if sched.kind in ("once", "every"):
        base = start if anchor is None else anchor
        secs = sched.seconds
        if sched.kind == "once":
            fire = base + secs
            return (fire, 1) if start < fire <= end else (None, 0)
        first = max(int((start - base) // secs) + 1, 1)
        last = int((end - base) // secs)
        if last < first:
            return None, 0
        return base + last * secs, last - first + 1
    latest, n, at = None, 0, start
    for _ in range(_WALK):
        nxt = next_fire(sched, at)
        if nxt is None or nxt > end:
            return latest, n
        latest, n, at = nxt, n + 1, nxt
    return _latest(sched, start, end), _count(sched, start, end)


def _latest(sched: Schedule, start: float, end: float) -> float | None:
    first = next_fire(sched, start)
    if first is None or first > end:
        return None
    lo, hi = start, end
    while hi - lo > 1.0:
        mid = (lo + hi) / 2
        nxt = next_fire(sched, mid)
        if nxt is not None and nxt <= end:
            lo = mid
        else:
            hi = mid
    return next_fire(sched, lo)


def _count(sched: Schedule, start: float, end: float) -> int:
    tz = _zone(sched.zone)
    per_day = len(sched.fields[0]) * len(sched.fields[1])
    day = datetime.fromtimestamp(start, tz).date()
    final = datetime.fromtimestamp(end, tz).date()
    n = 0
    while day <= final:
        nxt = day + timedelta(days=1)
        if _date_matches(day, sched):
            lo = datetime(day.year, day.month, day.day, tzinfo=tz)
            hi = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
            if (
                start < lo.timestamp()
                and hi.timestamp() <= end
                and lo.utcoffset() == hi.utcoffset()
            ):
                n += per_day
            else:
                n += _count_day(sched, day, tz, start, end)
        day = nxt
    return n


def _count_day(sched: Schedule, day, tz: ZoneInfo, start, end) -> int:
    n = 0
    for h in sched.fields[1]:
        twice = sched.stars[1] and _repeats(day, h, tz)
        for m in sched.fields[0]:
            naive = datetime(day.year, day.month, day.day, h, m)
            ts = _instant(naive, tz)
            if ts is None:
                continue
            n += start < ts <= end
            if twice:
                again = naive.replace(tzinfo=tz, fold=1).timestamp()
                n += again != ts and start < again <= end
    return n


def next_fires(
    sched: Schedule, after: float, count: int = 3, anchor: float | None = None
) -> list[float]:
    """The next few, for the preview `/cron add` prints before it saves."""
    out: list[float] = []
    at = after
    for _ in range(max(0, count)):
        nxt = next_fire(sched, at, anchor)
        if nxt is None:
            break
        out.append(nxt)
        at = nxt
    return out


def _period(sched: Schedule) -> int:
    """Roughly how often this fires, in seconds."""
    if sched.kind in ("once", "every"):
        return sched.seconds
    if len(sched.fields[0]) > 1:
        return 0
    if len(sched.fields[1]) > 1:
        return 3600
    return 86400


def jitter(name: str, sched: Schedule) -> int:
    """A stable 0–MAX_JITTER offset, derived from the task's name."""
    if sched.when is not None:
        return 0
    if _period(sched) < _JITTER_FLOOR:
        return 0
    digest = hashlib.sha256(name.encode("utf-8", "replace")).digest()
    return int.from_bytes(digest[:4], "big") % (MAX_JITTER + 1)
