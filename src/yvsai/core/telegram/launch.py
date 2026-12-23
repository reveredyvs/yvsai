"""Whether the phone daemon is up, starting it, stopping it, and the unit that
starts it at login.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import threading
import time

from yvsai import paths
from yvsai.core.telegram import proto

# How often `ensure_running` looks for the socket while a daemon it started is
# coming up. A start is a short burst, never an idle timer.
_POLL_S = 0.1


def _ask(
    msg: dict, role: str, want: str | None, timeout: float
) -> dict | None:
    """One short connection: hello, the daemon's welcome, `msg`, and the first
    message of verb `want` carrying `msg`'s id back, or None."""
    try:
        sock = proto.connect(timeout)
    except OSError:
        return None
    try:
        reader = proto.Reader()
        end = time.monotonic() + timeout

        def take():
            sock.settimeout(max(0.01, end - time.monotonic()))
            data = sock.recv(65536)
            if not data:
                raise OSError("closed")
            return reader.feed(data)

        sock.settimeout(timeout)
        sock.sendall(proto.encode(proto.hello(role, None)))
        after: list[dict] = []
        welcomed = False
        while not welcomed:
            if time.monotonic() >= end:
                return None
            for m in take():
                if welcomed:
                    after.append(m)
                elif m.get("t") == "refused":
                    return None
                elif m.get("t") == "welcome":
                    welcomed = True
        sock.sendall(proto.encode(msg))
        if want is None:
            return {}
        while True:
            for m in after:
                if m.get("t") == "refused":
                    return None
                if m.get("t") == want and m.get("id") == msg.get("id"):
                    return m
            if time.monotonic() >= end:
                return None
            after = take()
    except (OSError, proto.ProtoError):
        return None
    finally:
        sock.close()


def running(timeout: float = 1.0) -> bool:
    """A daemon answers on the socket: `ping` comes back `pong`."""
    rid = secrets.token_hex(4)
    return _ask({"t": "ping", "id": rid}, "cron", "pong", timeout) is not None


def _child_env() -> dict:
    """The terminal's environment less what makes a process one of its
    session's."""
    env = dict(os.environ)
    for name in ("YVSAI_SESSION", "YVSAI_SCOPE"):
        env.pop(name, None)
    return env


def ensure_running(timeout: float = 5.0) -> bool:
    """Up when this returns True."""
    if running():
        return True
    log = paths.telegram_daemon_log()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        home = paths.home()
        home.mkdir(parents=True, exist_ok=True)
        out = open(log, "ab")
    except OSError:
        return False
    try:
        proc = subprocess.Popen(
            paths.self_argv() + ["--telegram-daemon"],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=str(home),
            env=_child_env(),
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return False
    finally:
        out.close()
    # Reaped by a thread of its own, or a daemon that exits leaves a zombie
    # under the terminal that started it.
    threading.Thread(target=proc.wait, daemon=True).start()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if running(timeout=0.5):
            return True
        if proc.poll() is not None:
            return running(timeout=0.5)
        time.sleep(_POLL_S)
    return running(timeout=0.5)


def stop(timeout: float = 25.0) -> bool:
    """Asks the daemon to end, as a terminal (the only role it takes a
    `shutdown` from), and waits for the socket to stop answering."""
    if not running():
        return True
    _ask({"t": "shutdown"}, "terminal", None, 2.0)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not running(timeout=0.5):
            return True
        time.sleep(_POLL_S)
    return not running(timeout=0.5)


def status(timeout: float = 2.0) -> dict | None:
    """The daemon's own account of itself (`status`), or None where none
    answers."""
    rid = secrets.token_hex(4)
    return _ask({"t": "status", "id": rid}, "cron", "status", timeout)


# -- the boot unit ---------------------------------------------------------


class UnitError(ValueError):
    """The unit cannot be written as asked; the sentence says why."""


def _plain(text: str, what: str) -> str:
    """`text`, or refused where a control character is in it: a unit file is
    one directive per line, and a PATH holding a newline would write a second
    directive into the service."""
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise UnitError(
            f"{what} has a control character in it, and a unit file is "
            f"one directive per line"
        )
    return text


def unit_env() -> dict[str, str]:
    """What the unit carries from this terminal: PATH, since a user unit's own
    is systemd's and a version manager's node or a venv's tools are not on it.
    """
    out = {"PATH": os.environ.get("PATH", "")}
    if os.environ.get("YVSAI_HOME", "").strip():
        out["YVSAI_HOME"] = str(paths.home())
    return out


def unit_text() -> str:
    """The systemd user unit `/telegram boot on` writes, whole, so the card
    shows what a yes writes."""
    from yvsai.core.cron import export as cronexport

    argv = [_plain(a, "this program's path") for a in paths.self_argv()]
    env = {k: _plain(v, k) for k, v in unit_env().items()}
    home = _plain(str(paths.home()), "the state home")
    if home.endswith("\\"):
        raise UnitError(
            "the state home ends in a backslash, which a unit file reads "
            "as the line going on"
        )
    start = " ".join(
        [cronexport._sd_quote(argv[0])]
        + [cronexport._sd_arg(a) for a in argv[1:]]
        + [cronexport._sd_arg("--telegram-daemon")]
    )
    lines = [
        "# Written by /telegram boot on: yvsai's phone daemon, started",
        "# at login. /telegram boot off removes it.",
        "[Unit]",
        "Description=yvsai phone daemon",
        "",
        "[Service]",
        "Type=simple",
        "WorkingDirectory=" + home.replace("%", "%%"),
        *(
            "Environment=" + cronexport._sd_quote(f"{k}={v}")
            for k, v in env.items()
        ),
        "ExecStart=" + start,
        "Restart=on-abnormal",
        "RestartSec=10",
        "",
        "[Install]",
        "WantedBy=default.target",
    ]
    return "\n".join(lines) + "\n"


def _systemctl(*args: str) -> tuple[int, str] | None:
    """`systemctl --user …`: (exit code, what it printed), or None where it
    could not be run."""
    from yvsai.core.cron import export as cronexport

    return cronexport._systemctl(*args)


def _said(r: tuple[int, str] | None, args: tuple) -> str | None:
    """None where the call worked, else what went wrong, in a phrase."""
    if r is None:
        return "systemctl --user could not be run here"
    if r[0] != 0:
        said = r[1].strip()[:300] or f"exit {r[0]}"
        return f"`systemctl --user {' '.join(args)}` said: {said}"
    return None


def boot_on(text: str) -> tuple[bool, str]:
    """Write `text`, what the card showed, to the unit file and enable it: (on,
    the sentence to say)."""
    unit = paths.telegram_unit_file()
    try:
        unit.parent.mkdir(parents=True, exist_ok=True)
        tmp = unit.with_name(f".{unit.name}.{os.getpid()}.tmp")
        tmp.write_text(text)
        os.replace(tmp, unit)
    except OSError as e:
        return False, f"could not write {unit}: {e.strerror or e}"
    now = not running()
    steps = [
        ("daemon-reload",),
        ("enable", "--now", unit.name) if now else ("enable", unit.name),
    ]
    for args in steps:
        bad = _said(_systemctl(*args), args)
        if bad:
            how = " && ".join("systemctl --user " + " ".join(a) for a in steps)
            return False, f"wrote {unit}, but {bad}. Run `{how}`"
    if now:
        return True, "started now, and at every login"
    return True, "starts at the next login; the daemon running now stays"


def boot_off() -> tuple[bool, str]:
    """Disable the unit and remove its file: (off, the sentence to say)."""
    unit = paths.telegram_unit_file()
    args = ("disable", unit.name)
    bad = _said(_systemctl(*args), args)
    try:
        unit.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        return False, f"could not remove {unit}: {e.strerror or e}"
    _systemctl("daemon-reload")
    if bad:
        return True, f"removed {unit}; {bad}"
    return True, "no longer started at login"


def boot_is_on() -> bool:
    return paths.telegram_unit_file().exists()
