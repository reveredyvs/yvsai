"""When the doctor runs by itself, and how it says what it found."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

from yvsai import paths

ENV_OFF = "YVSAI_NO_DOCTOR"
DAY = 86400.0
# The verb and mark of the rail row and the toast.
VERB = "Doctor"
MARK = "⚠"


def may_run(app) -> bool:
    """Whether an automatic run may happen in this process."""
    if os.environ.get(ENV_OFF) or app is None:
        return False
    if getattr(app, "_is_child", False) or getattr(app, "_print_run", False):
        return False
    if getattr(app, "_phone_session", False):
        return False
    # A scheduled run's task name; "" in every other session.
    return not getattr(app, "_cron_task", "")


# -- the crash marker ------------------------------------------------------


def _running() -> Path:
    return paths.doctor_dir() / "running"


def _started(pid: int) -> str:
    """The kernel's start time of `pid`, which a reused pid does not share; ""
    where it cannot be read."""
    try:
        with open(f"/proc/{int(pid)}/stat") as fh:
            stat = fh.read()
        return stat.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError, ValueError):
        return ""


def _alive(rec: dict) -> bool:
    """Whether the terminal that left `rec` is still running."""
    try:
        pid = rec.get("pid")
        # 2**22 is the kernel's PID_MAX_LIMIT: no pid on Linux reaches
        # it.
        if type(pid) is not int or not 0 < pid < 2**22:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        want = rec.get("start")
        want = want if isinstance(want, str) else ""
        return not want or _started(pid) == want
    except Exception:  # noqa: BLE001
        return False


def _lead() -> dict | None:
    try:
        sid = os.getsid(0)
    except OSError:
        return None
    if sid == os.getpid() or sid <= 1:
        return None
    return {"pid": sid, "start": _started(sid)}


def _window_closed(rec: dict) -> bool:
    """Whether the dead terminal that left `rec` went with its session."""
    lead = rec.get("lead")
    if not isinstance(lead, dict):
        return False
    pid = lead.get("pid")
    if type(pid) is not int or not 1 < pid < 2**22:
        return False
    return not _alive(lead)


def mark_start() -> bool:
    """Never raises, whatever the folder holds; nothing is left where the
    automatic runs are switched off."""
    if os.environ.get(ENV_OFF):
        return False
    crashed = False
    try:
        d = _running()
        d.mkdir(parents=True, exist_ok=True)
        me = os.getpid()
        for p in d.glob("*.json"):
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                rec = {}
            if not isinstance(rec, dict):
                rec = {}
            if rec.get("pid") == me or _alive(rec):
                continue
            crashed = crashed or not _window_closed(rec)
            p.unlink(missing_ok=True)
        mine = {"pid": me, "start": _started(me), "at": time.time()}
        if (lead := _lead()) is not None:
            mine["lead"] = lead
        (d / f"{me}.json").write_text(json.dumps(mine))
    except Exception:  # noqa: BLE001
        return False
    return crashed


def mark_clean() -> None:
    """Take this process's marker away: it ended cleanly."""
    try:
        (_running() / f"{os.getpid()}.json").unlink(missing_ok=True)
    except OSError:
        pass


# -- told once a day -------------------------------------------------------


def _told_file() -> Path:
    return paths.doctor_dir() / "told.json"


def _within_day(at, now: float) -> bool:
    """Whether `at` is a moment of the last day."""
    if type(at) not in (int, float) or not math.isfinite(at):
        return False
    # A minute's grace: two terminals' clocks are the one machine's.
    return -60.0 <= now - at < DAY


def _told(now: float) -> dict:
    """What has been told in the last day, read as nothing where the file is
    any other shape: a file is files on a disk, and the one it could silence is
    the doctor."""
    try:
        told = json.loads(_told_file().read_text())
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(told, dict):
        return {}
    return {
        k: v
        for k, v in told.items()
        if isinstance(k, str) and _within_day(v, now)
    }


def _fresh(found: list, now: float | None = None) -> list:
    """The findings not told in the last day, marked told."""
    now = time.time() if now is None else now
    p = _told_file()
    told = _told(now)
    out = []
    for f in found:
        if f.code in told:
            continue
        told[f.code] = now
        out.append(f)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(told))
    except OSError:
        pass
    return out


def problems(found: list, codes=()) -> list:
    """The failures in `found`, and the warnings whose code begins with one of
    `codes`: the call site's own news, which the area rates a warning (the
    embedder giving up, a screen that cannot start)."""
    codes = tuple(codes or ())
    return [
        f
        for f in found
        if f.level == "fail"
        or (f.level == "warn" and codes and f.code.startswith(codes))
    ]


def line(f) -> str:
    return f"{f.text} — {f.fix}" if f.fix else f.text


# -- saying it -------------------------------------------------------------


def say(app, found: list) -> None:
    """Say `found`: under the banner while booting, otherwise a row at the next
    typed line and a toast now."""
    if not found:
        return
    from yvsai.ui import render

    booting = getattr(app, "_booting", False)
    if booting and hasattr(app, "_boot_say"):
        for f in found:
            app._boot_say(
                lambda _said, t, f=f: render.notice_row(
                    VERB, f.text, t, tail=f.fix, mark=MARK
                ),
                f"doctor: {line(f)}",
                held=True,
            )
        return
    rows = getattr(app, "_doctor_rows", None)
    if rows is None:
        rows = app._doctor_rows = []
    for f in found:
        rows.append((f.text, f.fix))
    _toast(app, [f.text for f in found])


def _toast(app, texts: list) -> None:
    loop = getattr(
        getattr(getattr(app, "screen", None), "app", None), "loop", None
    )
    if loop is None:
        return
    from yvsai.ui import toasts

    try:
        loop.call_soon_threadsafe(
            lambda: toasts.say(app, MARK, "doctor", texts[:3], tone="warn")
        )
    except RuntimeError:
        pass


def drain(app) -> None:
    from yvsai.ui import render

    rows = getattr(app, "_doctor_rows", None) or []
    while rows:
        text, fix = rows.pop(0)
        render.notice_row(VERB, text, app.t, tail=fix, mark=MARK)


# -- the four moments ------------------------------------------------------


def _scan(areas=None) -> list:
    from yvsai.core import doctor

    return doctor.run(areas=areas, quick=True, network=False)


def at_start(app, crashed: bool) -> None:
    """Run on this thread, ahead of the banner, so it is said under it."""
    if not crashed or not may_run(app):
        return
    try:
        found = _fresh(problems(_scan()))
    except Exception:  # noqa: BLE001
        return
    say(app, found)


def after_failure(app, area: str, codes=()) -> None:
    from yvsai.core import doctor

    if area not in doctor.AREAS or not may_run(app):
        return

    def work() -> None:
        try:
            found = _fresh(problems(_scan([area]), codes))
        except Exception:  # noqa: BLE001
            return
        say(app, found)

    threading.Thread(target=work, daemon=True, name="doctor-after").start()


def _stamp_file() -> Path:
    return paths.doctor_dir() / "daily.json"


def due(now: float | None = None) -> bool:
    """Whether a day has passed since the last daily run, stamped before it
    runs so a failure waits for tomorrow too."""
    now = time.time() if now is None else now
    p = _stamp_file()
    first = not p.exists()
    try:
        last = float(json.loads(p.read_text()).get("at", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        last = 0.0
    if not first and now - last < DAY:
        return False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"at": now}))
    except OSError:
        return False
    return not first


def daily(app, updated: bool = False) -> None:
    """Once a day, and at the first start after an update, quietly: every area
    on a thread, said only where something failed."""
    if not may_run(app):
        return
    if not (updated or due()):
        return

    def work() -> None:
        try:
            found = _fresh(problems(_scan()))
        except Exception:  # noqa: BLE001
            return
        say(app, found)

    threading.Thread(target=work, daemon=True, name="doctor-daily").start()
