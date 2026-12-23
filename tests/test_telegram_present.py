from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.test_telegram_approval import _Case
from yvsai.core.telegram import glue
from yvsai.tools.present import PresentFile


class _Hooked(_Case):
    def setUp(self):
        super().setUp()
        was = PresentFile.present_hook
        self.addCleanup(setattr, PresentFile, "present_hook", was)
        PresentFile.present_hook = None
        d = tempfile.mkdtemp(prefix="tg-pr-")
        self.addCleanup(lambda: shutil.rmtree(d, True))
        self.file = os.path.join(d, "chart.png")
        with open(self.file, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\0" * 32)


class APresentedFileGoes(_Hooked):
    def test_presenting_sends_the_file(self):
        app, fake = self.attached()
        out = PresentFile().run(path=self.file)
        self.assertIn("presented", out)
        msg = fake.wait_for(lambda m: m["t"] == "file")
        self.assertIsNotNone(msg, "no file sent")
        self.assertEqual(msg["path"], self.file)
        self.assertIn("away", msg)

    def test_it_never_waits_on_the_daemon(self):
        """A daemon that reads nothing costs the call nothing."""
        app, _ = self.attached(read=False)
        t0 = time.monotonic()
        PresentFile().run(path=self.file)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_with_no_phone_it_is_only_shown(self):
        PresentFile.present_hook = None
        from tests.test_telegram_approval import _App

        self.assertIsNone(glue.attach(_App()))
        self.assertIsNone(PresentFile.present_hook)
        self.assertIn("presented", PresentFile().run(path=self.file))

    def test_letting_go_takes_the_hook_away(self):
        app, _ = self.attached()
        self.assertIsNotNone(PresentFile.present_hook)
        glue.detach(app)
        glue.drop_tool()
        self.assertIsNone(PresentFile.present_hook)

    def test_another_transports_hook_is_left_alone(self):
        """The web runtime has its own; letting the phone go must not take a
        hook the phone never put there."""
        app, _ = self.attached()

        def theirs(path):
            return None

        PresentFile.present_hook = theirs
        glue.detach(app)
        glue.drop_tool()
        self.assertIs(PresentFile.present_hook, theirs)

    def test_away_is_what_the_terminal_says(self):
        app, fake = self.attached()
        app._last_activity = time.time() - 3600
        PresentFile().run(path=self.file)
        msg = fake.wait_for(lambda m: m["t"] == "file")
        self.assertTrue(msg["away"])


class AJobGoesOnlyIfReachable(_Case):
    """`away` is computed and sent; whether it goes is the daemon's."""

    def said(self, app, **kw):
        base = dict(
            job_id=4,
            command="make test",
            exit=1,
            elapsed=73.0,
            output="ok 1\nFAIL test_x\n",
        )
        base.update(kw)
        glue.job_said(app, **base)

    def test_a_finished_job_is_said_with_away(self):
        app, fake = self.attached()
        app._last_activity = time.time() - 3600
        self.said(app)
        msg = fake.wait_for(lambda m: m["t"] == "say")
        self.assertEqual(msg["kind"], "job")
        self.assertTrue(msg["away"])
        self.assertIn("job 4", msg["text"])
        self.assertIn("make test", msg["text"])
        self.assertIn("exit 1", msg["text"])
        self.assertIn("FAIL test_x", msg["text"])

    def test_at_the_keyboard_it_says_so_too(self):
        app, fake = self.attached()
        app._last_activity = time.time()
        self.said(app)
        msg = fake.wait_for(lambda m: m["t"] == "say")
        self.assertFalse(msg["away"])

    def test_the_tail_is_a_block_no_backtick_run_can_close(self):
        app, fake = self.attached()
        self.said(app, output="a ``` b\n```\nend\n")
        msg = fake.wait_for(lambda m: m["t"] == "say")
        text = msg["text"]
        fence = text[text.index("`") :].split("\n", 1)[0]
        self.assertGreaterEqual(len(fence), 4)
        self.assertTrue(text.rstrip().endswith(fence))

    def test_only_the_tail_goes(self):
        app, fake = self.attached()
        out = "\n".join(f"line {i}" for i in range(500))
        self.said(app, output=out)
        msg = fake.wait_for(lambda m: m["t"] == "say")
        self.assertIn("line 499", msg["text"])
        self.assertNotIn("line 0\n", msg["text"])
        self.assertLess(len(msg["text"]), 2000)

    def test_with_no_phone_nothing_happens(self):
        from tests.test_telegram_approval import _App

        glue.job_said(
            _App(), job_id=1, command="x", exit=0, elapsed=1.0, output=""
        )

    def test_the_watcher_says_it(self):
        """`check_jobs` is the one place a job is announced; the phone's line
        rides there, so it is said exactly once."""
        from yvsai.core import background

        app, fake = self.attached()
        app._remember_turn = lambda m: None
        app._worker = threading.current_thread()
        job = mock.Mock(id=7, command="sleep 1")
        from yvsai.tools import jobs as jobs_mod

        with (
            mock.patch.object(jobs_mod, "take_finished", lambda: [job]),
            mock.patch.object(
                jobs_mod,
                "status",
                lambda i: {"exit": 0, "elapsed": 2.0, "log": "/x.log"},
            ),
            mock.patch.object(jobs_mod, "output", lambda i: "done\n"),
            mock.patch("yvsai.ui.render.tool_block"),
            mock.patch("yvsai.ui.toasts.say"),
        ):
            background.check_jobs(app)
        msg = fake.wait_for(lambda m: m["t"] == "say" and m["kind"] == "job")
        self.assertIsNotNone(msg)
        self.assertIn("job 7", msg["text"])


if __name__ == "__main__":
    unittest.main()
