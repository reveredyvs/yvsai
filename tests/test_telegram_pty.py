from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

from tests.fake_telegram import OWNER, TOKEN, FakeTelegram  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _wait(what, timeout=60.0, step=0.05):
    end = time.monotonic() + timeout
    while True:
        got = what()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(
                f"waited {timeout}s for {what.__doc__ or what}"
            )
        time.sleep(step)


class OneCommand(FeedHandler):
    """One shell command that writes a file, then the answer."""

    target = ""

    def rounds(self):
        return [
            (
                "The command the phone asked for.",
                "bash",
                {
                    "command": f"echo pty-ran > {self.target}",
                    "doing": "write the file that shows the tap ran it",
                },
            )
        ]

    def final(self):
        return "Wrote the file from the phone."


@unittest.skipUnless(HAVE_PYTE, "pyte is the dev extra that reads screens")
class ATapOnThePhoneAnswersTheTerminalsCard(unittest.TestCase):
    cols, rows = 80, 30

    def setUp(self):
        self.driver = Driver(
            cols=self.cols, rows=self.rows, handler=OneCommand, env={}
        )
        home = Path(self.driver.home)
        self.addCleanup(self._close)
        self.out = home / "ran.txt"
        OneCommand.target = str(self.out)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        free = sock.getsockname()[1]
        sock.close()
        (home / "settings.json").write_text(
            json.dumps(
                {
                    "port": free,
                    "permission_mode": "manual",
                    "embeddings": False,
                }
            )
        )
        with mock.patch.dict(os.environ, {"YVSAI_HOME": str(home)}):
            from yvsai import paths
            from yvsai.store import telegram as store

            cfg = store.load()
            cfg.update(
                {"token": TOKEN, "owner_chat_id": OWNER, "home": str(home)}
            )
            store.save(cfg)
            self.log_file = paths.telegram_daemon_log()
        self.fake = FakeTelegram()
        self.root, _ = self.fake.start()
        env = dict(os.environ)
        for k in ("YVSAI_SESSION", "YVSAI_SCOPE", "DISPLAY"):
            env.pop(k, None)
        env.update(
            {
                "YVSAI_HOME": str(home),
                "HOME": str(home),
                "YVSAI_STUB_API_KEY": "sk-stub-key",
                "PYTHONPATH": str(SRC),
                "YVSAI_TELEGRAM_ROOT": self.root,
            }
        )
        self.daemon = subprocess.Popen(
            [sys.executable, "-m", "yvsai", "--telegram-daemon"],
            cwd=home,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.fake.wait_for("getUpdates", timeout=60)
        # The terminal: nothing it does reaches Telegram but through
        # the daemon, and nothing could reach the network if it tried.
        self.driver.env["YVSAI_TELEGRAM_ROOT"] = self.root
        self.driver.__enter__()

    def _close(self):
        try:
            self.driver.__exit__(None, None, None)
        finally:
            if self.daemon.poll() is None:
                self.daemon.send_signal(signal.SIGTERM)
                try:
                    self.daemon.wait(15)
                except subprocess.TimeoutExpired:
                    self.daemon.kill()
                    self.daemon.wait(5)
            self.fake.stop()

    # -- reading both sides ------------------------------------------------

    def log(self) -> str:
        try:
            return self.log_file.read_text(errors="replace")[-3000:]
        except OSError:
            return "(no daemon log)"

    def answered(self, method, pred):
        for m, p, r in list(self.fake.answered):
            if m == method and pred(p):
                return p, r
        return None

    def wait_answered(self, method, pred=lambda p: True, timeout=60.0):
        try:
            return _wait(lambda: self.answered(method, pred), timeout)
        except AssertionError:
            came = [m for m, _ in list(self.fake.calls) if m != "getUpdates"]
            raise AssertionError(
                f"no {method} came; calls: {came}\n{self.log()}"
            ) from None

    def grid(self) -> str:
        return "\n".join(self.driver.snap())

    def screen_until(self, text: str, secs: float = 40.0) -> str:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.driver._pump(0.3)
            if text in self.grid():
                return self.grid()
        self.fail(f"{text!r} never on the terminal:\n{self.grid()}")

    def screen_without(self, text: str, secs: float = 20.0) -> str:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.driver._pump(0.3)
            if text not in self.grid():
                return self.grid()
        self.fail(f"{text!r} still on the terminal:\n{self.grid()}")

    # -- the test ------------------------------------------------------------

    def open_the_terminal(self) -> int:
        """The Terminals page from the phone, then its "open" button, which
        makes the terminal's topic."""

        def page():
            sent = len(self.fake.calls)
            self.fake.text("⧉ Terminals")
            end = time.monotonic() + 10
            while time.monotonic() < end:
                for m, p, r in list(self.fake.answered)[sent:]:
                    if m == "sendMessage" and "t:open:" in json.dumps(
                        p.get("reply_markup") or {}
                    ):
                        return p, r
                time.sleep(0.1)
            return None

        p, r = _wait(page, timeout=60)
        button = next(
            b
            for row in p["reply_markup"]["inline_keyboard"]
            for b in row
            if b["callback_data"].startswith("t:open:")
        )
        self.fake.tap(button["callback_data"], r["result"]["message_id"])
        _made, answer = self.wait_answered("createForumTopic")
        return int(answer["result"]["message_thread_id"])

    def test_the_card_is_on_both_and_the_phones_once_runs_it(self):
        thread = self.open_the_terminal()
        self.fake.text("do the task", thread=thread)

        # The terminal draws the approval card for the command. Waited
        # for by its rule: the call's own row names the command a
        # moment before the card goes up.
        before = self.screen_until("approve · Bash")
        self.assertIn("echo pty-ran", before)

        # The phone has the same card, in the terminal's topic, with
        # the three answers it may give.
        card, answer = self.wait_answered(
            "sendRichMessage",
            lambda p: '"a:' in json.dumps(p.get("reply_markup") or {}),
        )
        self.assertEqual(card.get("message_thread_id"), thread)
        buttons = [
            b for row in card["reply_markup"]["inline_keyboard"] for b in row
        ]
        self.assertEqual(len(buttons), 3, buttons)
        once = next(b for b in buttons if b["callback_data"].endswith(":once"))
        self.assertFalse(self.out.exists())

        # Once on the phone: the command runs and the terminal's card
        # goes.
        self.fake.tap(
            once["callback_data"], answer["result"]["message_id"], thread
        )
        _wait(self.out.exists, timeout=30)
        self.assertEqual(self.out.read_text().strip(), "pty-ran")
        after = self.screen_until("Wrote the file from the phone.")
        self.assertNotIn("approve ·", after)
        # Every row of the grid is the terminal's own width.
        for row in self.driver.snap():
            self.assertLessEqual(len(row), self.cols, row)

        # The phone's card is edited into a record of who answered.
        mid = answer["result"]["message_id"]
        self.wait_answered(
            "editMessageText", lambda p: p.get("message_id") == mid
        )
        self.wait_answered(
            "sendRichMessage",
            lambda p: (
                "Wrote the file from the phone."
                in p.get("rich_message", {}).get("markdown", "")
            ),
        )


if __name__ == "__main__":
    unittest.main()
