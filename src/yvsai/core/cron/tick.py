"""The in-app clock: the least important of the three, and built last."""

from __future__ import annotations

import subprocess
import threading
import time

from yvsai import paths
from yvsai.core.cron.run import due_now
from yvsai.store import cron as store

# How often to look.
INTERVAL = 60.0


def spawn(name: str, due: float | None = None) -> subprocess.Popen:
    """A fired task is its own process."""
    argv = [*paths.self_argv(), "--cron", name]
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


_default_spawn = spawn


class Ticker:
    """The clock, while a session is open."""

    def __init__(
        self,
        spawn=None,
        announce=None,
        interval: float = INTERVAL,
        started=None,
    ):
        self._spawn = spawn or _default_spawn
        self._announce = announce
        # Whether anybody has typed in this terminal. Unset is yes,
        # which is what every caller before the queue of untold runs
        # assumed.
        self._started = started or (lambda: True)
        self._interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock_fh = None
        self._seen: set[str] = set()
        self._running: dict[str, subprocess.Popen] = {}
        self._pending: list[dict] = []
        self._pending_lock = threading.Lock()
        self._told: set[str] = set()

    # -- election ---------------------------------------------------------

    def _hold(self) -> bool:
        """Whether this session is the one ticker."""
        import fcntl

        if self._lock_fh is not None:
            return True
        path = paths.cron_lock_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self._lock_fh = fh
        return True

    def _release(self) -> None:
        if self._lock_fh is not None:
            self._lock_fh.close()
            self._lock_fh = None

    # -- lifetime ---------------------------------------------------------

    def start(self) -> bool:
        """Start the thread, if there is anything to watch."""
        if self._thread is not None:
            return True
        if not store.all_tasks():
            return False
        self._seed()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="cron-tick", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        th, self._thread = self._thread, None
        if th is not None:
            th.join(timeout=2.0)
        self._release()

    def _seed(self) -> None:
        """Every run already on disk counts as announced."""
        for t in store.all_tasks():
            for row in store.runs(t.name, 50):
                if _what_to_say(row) is not None:
                    self._seen.add(_key(t.name, row))

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.tick(time.time())
            except Exception:  # noqa: BLE001
                continue

    # -- the tick ---------------------------------------------------------

    def tick(self, now: float) -> list[str]:
        """One pass."""
        if not self._hold():
            self._collect()
            return []
        fired = []
        for name in store.sweep_expired(now):
            from yvsai.core import trace

            rows = store.history(name, 1)
            said = rows[0].get("ran", "") if rows else ""
            trace.event("cron_expired", task=name, ran=said)
            if rows and not self._tell_here(rows[0]):
                continue
            self._say(
                "expired",
                name,
                "removed — a task the model makes lasts seven days unless "
                "the user keeps it" + (f"; {said}" if said else ""),
            )
        self._say_unreadable()
        for task in store.all_tasks():
            # One task at a time.
            try:
                if name := self._tick_one(task, now):
                    fired.append(name)
            except Exception as e:  # noqa: BLE001
                self._say_once(
                    "unreadable",
                    task.name,
                    "could not be scheduled — its files hold something the "
                    "clock cannot read",
                    data=f"{type(e).__name__}: {e}",
                )
        self._collect()
        return fired

    def _say_once(
        self, kind: str, name: str, detail: str, data: str = ""
    ) -> None:
        """A standing problem, said once per process and per wording."""
        key = f"{kind}:{name}:{detail}:{data}"
        if key in self._told:
            return
        self._told.add(key)
        self._say(kind, name, detail, data=data)

    def _say_unreadable(self) -> None:
        for name in store.unreadable():
            self._say_once(
                "unreadable",
                name,
                "this folder is not a task this can read, so it is "
                "skipped — a task name is letters, digits, dot, dash and "
                "underscore, and the folder needs task.json and brief.md",
            )

    def _tick_one(self, task, now: float) -> str | None:
        if task.coerced:
            self._say_once(
                "unreadable",
                task.name,
                "task.json was edited by hand, and some values were read "
                "as the nearest strict value",
                data="; ".join(task.coerced),
            )
        if cron_ready(task, now) is not None:
            return None
        at, catchup, dropped = due_now(task, now)
        if dropped:
            store.record(
                task.name,
                {
                    "event": "dropped",
                    "reason": "missed_window",
                    "count": dropped,
                },
                now,
            )
        if at is None:
            return None
        # Claim BEFORE the process starts. The other order is a
        # scheduler that finds the expression still matching on the
        # next tick and fires again, and again.
        store.record(
            task.name,
            {"event": "claimed", "for": at, "catchup": catchup},
            now,
        )
        try:
            self._running[task.name] = self._spawn(
                task.name, at if catchup else None
            )
            return task.name
        except OSError as e:
            store.record(
                task.name,
                {"event": "skipped", "reason": f"spawn failed: {e}"},
                now,
            )
            return None

    def adopt(self, name: str, proc) -> None:
        """Watch a run somebody else started."""
        self._running[name] = proc

    def _collect(self) -> None:
        """Hand each finished run over exactly once."""
        for name in list(self._running):
            proc = self._running[name]
            code = proc.poll()
            if code is None:
                continue
            del self._running[name]
            self._ended(name, code)
        for task in store.all_tasks():
            for row in store.runs(task.name, 10):
                said = _what_to_say(row)
                if said is None:
                    continue
                key = _key(task.name, row)
                if key in self._seen:
                    continue
                self._seen.add(key)
                if not self._tells_me(task, row):
                    continue
                kind, detail, data = said
                if task.on_change and kind == "ok":
                    # Quiet by request: a monitor that
                    # speaks hourly is one you mute within
                    # a day. It is still on disk.
                    continue
                if task.deliver == "file":
                    continue
                if not self._tell_here(row):
                    continue
                self._say(
                    kind, task.name, detail, log=row.get("log", ""), data=data
                )

    def _tells_me(self, task, row: dict | None = None) -> bool:
        """Whether THIS session is the one to tell about a task's run."""
        me = paths.current_session()
        asker = str((row or {}).get("asked_by") or "")
        if asker:
            if asker == me:
                return True
            return self._lock_fh is not None and not _open(asker)
        if task.session and task.session == me:
            return True
        if self._lock_fh is None:
            return False
        return not task.session or not _open(task.session)

    def _tell_here(self, row: dict) -> bool:
        """Whether this terminal tells a run now, taking its queue entry."""
        if row.get("unheard") and not self._started():
            return False
        return store.claim_run(row)

    def _ended(self, name: str, code: int) -> None:
        try:
            rows = store.runs(name, 5)
        except store.CronError:
            return
        top = rows[0] if rows else {}
        if top.get("event") not in ("claimed", "fired"):
            return  # it recorded its own end, or a skip: nothing is owed
        fired = top if top.get("event") == "fired" else {}
        store.record(
            name,
            {
                "event": "concluded",
                "run": fired.get("run") or f"exit-{int(time.time())}",
                "result": "failed",
                "error": (
                    f"the run process ended with exit {code} before it "
                    f"recorded a result"
                    + ("" if fired else " — it never started its turn")
                ),
                "log": fired.get("log", ""),
                "crashed": True,
            },
            time.time(),
        )

    def _say(
        self, kind: str, name: str, detail: str, log: str = "", data: str = ""
    ) -> None:
        """Queue a notice."""
        with self._pending_lock:
            self._pending.append(
                {
                    "kind": kind,
                    "task": name,
                    "detail": detail,
                    "log": log,
                    # Text read off the task's files, never
                    # the program's own: `cron_notice` puts
                    # it in the envelope.
                    "data": data,
                }
            )
        if self._announce is not None:
            try:
                self._announce(kind, name, detail, log)
            except Exception:  # noqa: BLE001
                pass

    def take_finished(self) -> list[dict]:
        """Everything not yet shown, handed over once and forgotten."""
        with self._pending_lock:
            out, self._pending = self._pending, []
        return out


def _open(session: str) -> bool:
    """Whether a session with this id is a live terminal here."""
    import os

    from yvsai.core import roster

    try:
        return any(r.uuid == session for r in roster.live(os.getcwd()))
    except Exception:  # noqa: BLE001
        return False


def _key(name: str, row: dict) -> str:
    if row.get("event") == "concluded" and row.get("run"):
        return f"{name}:{row['run']}"
    return f"{name}:{row.get('event')}:{row.get('at')}"


def _what_to_say(row: dict) -> tuple[str, str, str] | None:
    """`(kind, the program's sentence, text read off disk)`, or None."""
    event = row.get("event")
    if event == "concluded" and row.get("run"):
        result = str(row.get("result") or "changed")
        return result, str(row.get("summary", "")), ""
    if event == "skipped" and row.get("alert"):
        reason = str(row.get("reason", ""))
        said = _REASONS.get(reason)
        if said:
            return "skipped", said, ""
        # Free text is not this program's to vouch for, so it rides the
        # envelope.
        return (
            "skipped",
            "did not run, and will not until this is fixed",
            reason,
        )
    if event == "dropped":
        n = int(row.get("count") or 0)
        reason = str(row.get("reason", ""))
        said = _REASONS.get(reason)
        return (
            "dropped",
            f"{n} scheduled fire{'s' if n != 1 else ''} passed while nothing "
            f"was running and {'were' if n != 1 else 'was'} not run"
            + (f" — {said}" if said else ""),
            "" if said else reason,
        )
    return None


# The reason codes this program writes, as the sentences they stand for.
_REASONS = {
    "timer_stale": (
        "did not run from its OS timer: the task has changed since the "
        "timer was approved. The user can approve this version with "
        "install_timer, or leave it to the in-app clock"
    ),
    "no_model": (
        "did not run: no model is set for it to run on, and it will not "
        "run until one is"
    ),
    "model_gone": (
        "did not run: the model it is pinned to is no longer offered by "
        "the provider, and it will not run until it is pinned to another"
    ),
    "missed_window": (
        "too long ago to catch up, or the task is set not to catch up"
    ),
}


def cron_ready(task, now: float) -> str | None:
    """The executor's own check, asked cheaply before spawning a process."""
    from yvsai.core.cron.run import ready

    return ready(task, now)
