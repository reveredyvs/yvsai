"""`yvsai --telegram-daemon`: the phone daemon as a process of its own."""

from __future__ import annotations

import logging
import os
import signal
import sys
import threading

from yvsai import paths

log = logging.getLogger("yvsai.telegram.daemon_main")

NO_TOKEN = (
    "no Telegram bot token: get one from @BotFather and give it to "
    "/telegram token, or set YVSAI_TELEGRAM_API_KEY"
)
NO_OWNER = (
    "no owner is paired: answering a pairing code and nothing else until "
    "a phone pairs"
)
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def _log_to_file() -> bool:
    """Send the package's logging to the daemon's log."""
    path = paths.telegram_daemon_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(_FORMAT))
    root = logging.getLogger("yvsai")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        a, b = os.fstat(2), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def main(argv: list[str]) -> int:
    if argv:
        print(
            f"yvsai: --telegram-daemon takes no arguments, not {argv[0]!r}",
            file=sys.stderr,
        )
        return 2
    quiet = _log_to_file()

    def say(text: str) -> None:
        log.warning("%s", text)
        if not quiet:
            print(f"yvsai: {text}", file=sys.stderr)

    from yvsai.store import telegram as store

    token, _source = store.token()
    if not token:
        say(NO_TOKEN)
        return 2
    from yvsai.core.telegram.api import TelegramAPI
    from yvsai.core.telegram.daemon import AlreadyRunning, Daemon

    d = Daemon(TelegramAPI(token))
    try:
        d.start()
    except AlreadyRunning as e:
        say(f"{e}; this one is not needed")
        return 1
    except OSError as e:
        say(f"the phone daemon could not start: {e}")
        return 1
    log.info("started, pid %d", os.getpid())
    if not d.owner:
        log.info("%s", NO_OWNER)

    stopping: list[threading.Thread] = []

    def _end(signum, _frame) -> None:
        if stopping:
            return
        log.info("stopping on %s", signal.Signals(signum).name)
        t = threading.Thread(target=d.stop, name="tg-signal", daemon=True)
        stopping.append(t)
        t.start()

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, _end)
    d.serve_forever()
    log.info("stopped")
    return 0
