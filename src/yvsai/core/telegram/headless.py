"""A conversation with no terminal open: `yvsai --telegram-session <uuid>`."""

from __future__ import annotations

import os
import queue
import re
import signal
import sys
import threading
import time

IDLE_S = 600.0
# How often the main thread looks at a running turn. Only while one runs: an
# idle session blocks on its queue.
BUSY_POLL_S = 0.5

INSIDE = (
    "yvsai --telegram-session cannot run from inside yvsai: the phone "
    "daemon starts it."
)
USAGE = "usage: yvsai --telegram-session <conversation uuid>"
NO_DAEMON = "the phone bridge did not answer: nothing to do"

NO_MODEL = (
    "No model can answer here: no local model server is running and no "
    "hosted model is chosen. Start yvsai at the terminal, or send /model "
    "or /provider use with a hosted model from here."
)
HELD = "Your message is held until it can be answered. {why}"
NOT_RUN = (
    "Not run: this conversation moved before its turn came. Send it "
    "again and it goes where the conversation is now."
)
NO_LOCAL = (
    "a session with no terminal never starts a local model server: start "
    "yvsai at the terminal for that, or /model a hosted model from here"
)

# A uuid becomes a folder name, so nothing that could climb or nest.
_UUID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def refuse_local(srv) -> None:
    """Make this server object refuse to start or sweep."""

    def start(*_a, **_k) -> bool:
        srv.state.last_error = NO_LOCAL
        return False

    srv.start = start
    srv.kill_orphans = lambda *_a, **_k: 0


def _idle_limit(env) -> float:
    try:
        v = float(env.get("YVSAI_PHONE_IDLE_S") or IDLE_S)
    except (TypeError, ValueError):
        v = IDLE_S
    return v if v > 0 else IDLE_S


def _row_for(uid: str) -> int | None:
    """The newest conversation row in the folder `uid` names."""
    try:
        from yvsai.store.db import db

        for r in db().recent(-1):
            if str(r["uuid"] or "") == uid:
                return int(r["id"])
    except Exception:  # noqa: BLE001
        pass
    return None


def _ready(s) -> bool:
    from yvsai.core.harness import ready_to_send

    try:
        return ready_to_send(s.client, s.remote, s.srv.state.running)
    except Exception:  # noqa: BLE001
        return False


def _resume(s, row: int) -> str:
    """`/resume #row`, the typed path with its window check."""
    from yvsai import commands
    from yvsai.commands.session import cmd_resume

    lines = commands.capture(cmd_resume, s, f"#{row}")
    if getattr(s, "_session_id", None) == row:
        return ""
    said = " ".join(ln.strip() for ln in lines if ln.strip())
    return said or f"conversation #{row} could not be opened"


def _make():
    from yvsai import commands
    from yvsai.app import Repl
    from yvsai.core.telegram import glue

    class PhoneSession(Repl):
        """A Repl whose UI thread is `main`'s loop over a queue."""

        def __init__(self) -> None:
            self._phone_q: queue.Queue = queue.Queue()
            self._ending = ""
            self._held: list[str] = []
            self._owed: list[list] = []
            self._owe_lock = threading.Lock()
            self.held_why = ""
            self.pending_row: int | None = None
            self._last_worker: threading.Thread | None = None
            super().__init__()
            self.screen = None
            self._phone_session = True

        # -- the UI thread ---------------------------------------------

        def _schedule(self, fn) -> None:
            self._phone_q.put(fn)

        def wake(self) -> None:
            self._phone_q.put(None)

        def busy(self) -> bool:
            # The worker THREAD, not `_worker`: the worker clears
            # that before it schedules the next line, and the
            # thread is alive until it has
            w = self._last_worker
            return w is not None and w.is_alive()

        # -- ending ----------------------------------------------------

        def _phone_ending(self, verb: str) -> None:
            """On the client's reader thread (`glue.on_message`)."""
            if not self._ending:
                self._ending = verb
            if verb != "yield":
                self._schedule(self._on_interrupt)
            self.wake()

        def end(self, why: str) -> None:
            if not self._ending:
                self._ending = why
            self.wake()

        # -- lines -----------------------------------------------------

        def _phone_keep(self, text: str, update) -> None:
            """On the client's reader thread (`glue._phone_message`): the
            daemon handed this session `text` as `update`."""
            if isinstance(update, int):
                with self._owe_lock:
                    self._owed.append([text, update, False])

        def _owing(self, text: str, take: bool = False) -> list | None:
            with self._owe_lock:
                for i, e in enumerate(self._owed):
                    if e[0] == text:
                        if take:
                            del self._owed[i]
                        return e
            return None

        def _tell(self, verb: str, update: int) -> None:
            p = glue.phone(self)
            if p is not None:
                p.send({"t": verb, "update": update})

        def _hold(self, text: str) -> None:
            """`held` for the first owed line `text` not yet said held."""
            with self._owe_lock:
                e = next(
                    (e for e in self._owed if e[0] == text and not e[2]),
                    None,
                )
                if e is not None:
                    e[2] = True
            if e is not None:
                self._tell("held", e[1])

        def _submit(self, text, telegram=False, echo=True) -> None:
            if telegram and self._ending:
                # The lease has moved (or is going): a line
                # queued behind the last turn is not run here.
                if self._ending == "yield" and self._owing(text) is None:
                    glue.say(self, NOT_RUN, kind="notice")
                return
            if (
                telegram
                and (self.held_why or self.pending_row is not None)
                and not commands.is_command(text)
            ):
                self._held.append(text)
                self._hold(text)
                glue.say(self, HELD.format(why=self.held_why), kind="notice")
                return
            # Run now, or queued behind the turn running
            # (`_tg_inbox`), whose end submits it here again. Taken
            # only when it runs.
            runs = text.startswith("/qq ") or text == "/qq"
            runs = runs or not (self._worker and self._worker.is_alive())
            super()._submit(text, telegram=telegram, echo=echo)
            self._last_worker = self._worker
            if telegram and runs:
                e = self._owing(text, take=True)
                if e is not None:
                    self._tell("took", e[1])

        def _run_command(self, text, telegram=False) -> bool:
            # `/quit` from the phone ends this session. The
            # terminal's worker answers False with `screen.exit()`,
            # and there is no screen to exit.
            if not super()._run_command(text, telegram=telegram):
                self.end("quit")
            return True

        def unhold(self) -> None:
            """Asked whenever no turn runs and the model may have moved: the
            row resumed at last, and a model that can answer, let the held
            lines go as the turns they would have been."""
            if self.pending_row is not None:
                why = _resume(self, self.pending_row)
                if why:
                    self.held_why = why
                    return
                self.pending_row = None
                glue.sync_conv(self)
            if not _ready(self):
                self.held_why = NO_MODEL
                return
            self.held_why = ""
            lines, self._held = self._held, []
            if lines:
                self._tg_inbox.extend(lines[1:])
                self._submit(lines[0], telegram=True)

    return PhoneSession()


def _model_key(s) -> tuple:
    return (
        id(s.client),
        getattr(s.remote, "name", None),
        bool(getattr(s.srv.state, "running", False)),
        getattr(s, "_session_id", None),
    )


def _serve(s, idle_s: float) -> str:
    """The UI thread: run what is scheduled, notice a turn ending, end when
    asked or when idle."""
    from yvsai.core import trace

    last = time.monotonic()
    key = _model_key(s)
    while True:
        if s.busy():
            last = time.monotonic()
            wait = BUSY_POLL_S
        else:
            if s._ending:
                return s._ending
            now = _model_key(s)
            held = s._held or s.held_why or s.pending_row is not None
            if now != key and held:
                s.unhold()
            key = now
            if s.busy():
                continue
            wait = idle_s - (time.monotonic() - last)
            if wait <= 0:
                # Ending: a line that arrives from here on is
                # not run, and goes back to the daemon untaken
                # when the connection closes.
                s._ending = "idle"
                return "idle"
        try:
            fn = s._phone_q.get(timeout=wait)
        except queue.Empty:
            continue
        if fn is None:
            continue
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            trace.event(
                "error", where="phone_session", exc=f"{type(e).__name__}: {e}"
            )
        last = time.monotonic()


def main(argv, env=None) -> int:
    """0 ended as it should, 1 it could not start, 2 bad usage or run from
    inside yvsai."""
    env = os.environ if env is None else env
    if env.get("YVSAI_SESSION"):
        print(INSIDE, file=sys.stderr)
        return 2
    if len(argv) != 1 or not _UUID.fullmatch(str(argv[0])):
        print(USAGE, file=sys.stderr)
        return 2
    uid = str(argv[0])
    token = env.get("YVSAI_TELEGRAM_LAUNCH") or None
    idle_s = _idle_limit(env)

    from yvsai.ui import render

    # Nothing reaches a terminal: there is none, and stdout is /dev/null.
    render.set_sink(render.Kept())
    row = _row_for(uid)
    s = _make()
    render.set_sink(s.transcript)

    def _term(signum, frame):
        s.end("term")
        try:
            s._on_interrupt()
        except Exception:  # noqa: BLE001
            pass

    signal.signal(signal.SIGTERM, _term)
    s._boot_uuid = uid
    try:
        s.boot()
    except Exception as e:  # noqa: BLE001
        print(f"boot failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    refuse_local(s.srv)
    if row is not None:
        s.pending_row = row
        why = _resume(s, row)
        if why:
            s.held_why = why
        else:
            s.pending_row = None

    from yvsai.core.telegram import glue

    if glue.attach(s, role="headless", token=token) is None:
        print(NO_DAEMON, file=sys.stderr)
        return 1
    if not s.held_why and not _ready(s):
        s.held_why = NO_MODEL
    if s.held_why:
        glue.say(s, s.held_why, kind="notice")
    try:
        why = _serve(s, idle_s)
    finally:
        _finish(s)
    from yvsai.core import trace

    trace.event("phone_session_end", why=why)
    return 0


def _finish(s) -> None:
    """Let the conversation go and end what it started."""
    from yvsai.core.telegram import glue

    w = s._last_worker
    if w is not None and w.is_alive():
        w.join(30)
    for text in list(getattr(s, "_tg_inbox", ())):
        try:
            s._hold(text)
        except Exception:  # noqa: BLE001
            pass
    try:
        glue.detach(s)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import agents as _ag

        me = _ag.me()
        if me is not None:
            _ag.kill_children(me.id)
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core.screen import private

        private.stop_current()
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import roster

        roster.resign()
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.tools.registry import registry

        registry.shutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        from yvsai.core import subscription as _sub

        _sub.stop()
    except Exception:  # noqa: BLE001
        pass
