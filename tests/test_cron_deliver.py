from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.fake_daemon import FakeDaemon
from yvsai import paths
from yvsai.core.cron import run as cron_run
from yvsai.core.telegram import proto
from yvsai.store import cron as store

NOW = 1_756_200_000.0


class _Case(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="tg-cron-")
        self.addCleanup(lambda: shutil.rmtree(d, True))
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": d})
        p.start()
        self.addCleanup(p.stop)
        old = paths.current_scope()
        paths.set_current_scope("test-project")
        self.addCleanup(paths.set_current_scope, old)
        proto.make_key()
        from yvsai.core.telegram import client as client_mod

        r = mock.patch.object(
            client_mod.launch, "ensure_running", lambda timeout=5.0: False
        )
        r.start()
        self.addCleanup(r.stop)
        self.task = store.save(
            "dep-audit",
            "0 9 * * 1-5",
            "check every dependency for a newer release",
            by="user",
            now=NOW,
        )

    def daemon(self, answer=None) -> FakeDaemon:
        fake = FakeDaemon().start()
        self.addCleanup(fake.stop)
        if answer is not None:
            fake.answers["cron"] = answer
        return fake

    def deliver(self, **kw):
        return cron_run.deliver_telegram(
            self.task, "changed", "two are behind", **kw
        )


class CronSaysTheTruth(_Case):
    def test_no_daemon_is_not_sent(self):
        self.assertEqual(self.deliver(), "not sent: the bridge is off")

    def test_said_ok_is_sent(self):
        self.daemon(lambda m: [{"t": "said", "id": m["id"], "ok": True}])
        self.assertEqual(self.deliver(), "sent")

    def test_a_refusal_is_said_as_the_daemon_said_it(self):
        self.daemon(
            lambda m: [
                {
                    "t": "said",
                    "id": m["id"],
                    "ok": False,
                    "why": "no phone is paired",
                }
            ]
        )
        self.assertEqual(self.deliver(), "not sent: no phone is paired")

    def test_a_daemon_that_has_it_and_has_not_said_is_queued(self):
        self.daemon(lambda m: [])
        with mock.patch.object(cron_run, "CRON_SAID_S", 0.3):
            self.assertEqual(self.deliver(), "queued for the bridge")

    def test_a_daemon_that_dies_first_is_not_confirmed(self):
        fake = self.daemon()

        def die(m):
            import threading

            threading.Timer(0.05, fake.stop).start()
            return []

        fake.answers["cron"] = die
        got = self.deliver()
        self.assertTrue(got.startswith("not confirmed"), got)

    def test_a_refused_hello_says_why(self):
        fake = FakeDaemon(welcome=False).start()
        self.addCleanup(fake.stop)
        fake.answers["hello"] = lambda m: [
            {"t": "refused", "why": "the protocol moved"}
        ]
        got = self.deliver()
        self.assertTrue(got.startswith("not sent"), got)


class WhatTheDaemonIsSent(_Case):
    def test_the_task_the_verdict_the_folder_and_the_log(self):
        fake = self.daemon(
            lambda m: [{"t": "said", "id": m["id"], "ok": True}]
        )
        self.deliver(log="/logs/run.log", folder="/work/proj")
        msg = fake.wait_for(lambda m: m["t"] == "cron")
        self.assertEqual(msg["task"], "dep-audit")
        self.assertEqual(msg["verdict"], "changed")
        self.assertEqual(msg["folder"], "/work/proj")
        self.assertEqual(msg["log"], "/logs/run.log")
        self.assertIn("two are behind", msg["text"])
        self.assertIn("nobody asked", msg["text"])

    def test_it_says_hello_as_a_cron_client_and_lets_go(self):
        fake = self.daemon(
            lambda m: [{"t": "said", "id": m["id"], "ok": True}]
        )
        self.deliver()
        hello = fake.wait_for(lambda m: m["t"] == "hello")
        self.assertEqual(hello["role"], "cron")
        self.assertIsNone(fake.wait_for(lambda m: m["t"] == "claim", 0.2))

    def test_deliver_passes_the_log_through(self):
        fake = self.daemon(
            lambda m: [{"t": "said", "id": m["id"], "ok": True}]
        )
        self.assertEqual(
            cron_run._deliver(self.task, "changed", "x", log="/l.log"), "sent"
        )
        self.assertEqual(
            fake.wait_for(lambda m: m["t"] == "cron")["log"], "/l.log"
        )

    def test_a_session_only_task_never_asks_the_daemon(self):
        fake = self.daemon()
        t = store.save(
            "quiet", "0 9 * * *", "x", by="user", now=NOW, deliver="session"
        )
        self.assertEqual(cron_run._deliver(t, "changed", "x"), "recorded")
        self.assertIsNone(fake.wait_for(lambda m: m["t"] == "hello", 0.2))

    def test_there_is_no_token_path_left(self):
        """A second poster would be a second owner of the token."""
        import inspect

        src = inspect.getsource(cron_run.deliver_telegram)
        self.assertNotIn("TelegramAPI", src)
        self.assertNotIn("owner_chat_id", src)


if __name__ == "__main__":
    unittest.main()
