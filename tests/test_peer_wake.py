"""A session nobody has typed in is not woken, and the sender is told."""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from tests import sandbox_home
from yvsai.core import roster


class _Two(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-wake-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.cwd = str(home / "proj")
        os.makedirs(self.cwd)
        here = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, here)
        self.addCleanup(roster.resign)
        roster.register(cwd=self.cwd, uuid="me")
        # The parent process stands in for the peer. A real poke would
        # SIGUSR1 it, so `poke` is recorded and never sent.
        self.peer = roster.claim(
            cwd=self.cwd, uuid="peer", pid=os.getppid(), wake="usr1"
        )
        self.pokes = []
        patcher = mock.patch.object(
            roster, "poke", lambda row: self.pokes.append(row) or True
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _send(self):
        from yvsai.tools.roster_tool import PeerMessage

        return PeerMessage().run(
            to=self.peer.name, text="stay off theme.py", did="read it"
        )


class ASessionNobodyHasTypedInIsNotWoken(_Two):
    def test_it_is_not_poked_and_the_sender_is_told(self):
        out = self._send()
        self.assertEqual(self.pokes, [])
        self.assertIn("has not started", out)
        self.assertIn("first turn", out)

    def test_the_message_still_waits_in_its_box(self):
        self._send()
        box = roster.peek_messages(self.peer.name, self.cwd)
        self.assertEqual([m["text"] for m in box], ["stay off theme.py"])

    def test_a_session_that_has_had_a_turn_is_woken_as_before(self):
        roster.update(self.peer.name, self.cwd, idle_since=time.time())
        out = self._send()
        self.assertEqual(len(self.pokes), 1)
        self.assertIn("woken", out)

    def test_a_working_peer_reads_it_at_its_next_step(self):
        roster.update(self.peer.name, self.cwd, busy_since=time.time())
        self.assertIn("mid-turn", self._send())


class TheWatcherAsksToo(_Two):
    """The recipient's own watcher reads the box and starts the turn by itself;
    not sending the signal alone would change nothing."""

    def _check(self):
        from yvsai.core import background
        from yvsai.ui import render, theme

        mine = roster.mine()
        msg = {
            "id": "m1",
            "from": "x",
            "did": "d",
            "text": "t",
            "at": time.time(),
        }
        with open(roster.inbox_file(mine.name, self.cwd), "a") as fh:
            fh.write(json.dumps(msg) + "\n")
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(io.StringIO())
        submits = []
        app = NS(
            t=theme.get("fool"),
            _worker=None,
            _schedule=lambda fn: fn(),
            _submit=submits.append,
        )
        background.check_peer_messages(app)
        return submits

    def test_a_session_that_has_not_started_draws_it_and_waits(self):
        self.assertEqual(self._check(), [])

    def test_one_that_has_had_a_turn_is_woken(self):
        roster.turn(lambda: None)()
        self.assertEqual(self._check(), ["\x00peer"])


class TheOfferWaitsForAnEdit(unittest.TestCase):
    def _note(self, later):
        mine = roster.Row(
            name="alpha-x", pid=0, started=200.0 if later else 100.0
        )
        peer = roster.Row(
            name="bravo-y", pid=0, started=100.0 if later else 200.0
        )
        tmp = tempfile.mkdtemp(prefix="yvsai-offer-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return roster.collision_note(peer, mine, tmp)

    def test_the_later_session_is_not_told_to_propose_now(self):
        n = self._note(later=True).lower()
        self.assertNotIn("propose the split now", n)
        self.assertIn("before your first edit", n)

    def test_a_turn_that_edits_nothing_says_nothing(self):
        for later in (True, False):
            n = self._note(later).lower()
            self.assertIn("edits nothing", n)


if __name__ == "__main__":
    unittest.main()


class AScheduledResultWakesTheSessionToo(_Two):
    """A finished job wakes the session; a finished scheduled run now does too,
    on the same rule a peer's message keeps: not a session nobody has typed in.
    """

    kind = "changed"

    def _check(self):
        from yvsai.core import background
        from yvsai.ui import render, theme

        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(io.StringIO())
        submits, history = [], []
        row = {
            "kind": self.kind,
            "task": "t",
            "detail": "found two",
            "log": "",
        }
        app = NS(
            t=theme.get("fool"),
            _worker=None,
            _schedule=lambda fn: fn(),
            _submit=submits.append,
            _remember_turn=history.append,
            cron=NS(take_finished=lambda: [row]),
        )
        background.check_cron(app)
        return submits, history

    def test_a_started_idle_session_is_woken(self):
        roster.turn(lambda: None)()
        submits, history = self._check()
        self.assertEqual(len(history), 1)
        self.assertEqual(submits, ["\x00jobs"])

    def test_one_nobody_has_typed_in_is_told_and_not_woken(self):
        submits, history = self._check()
        self.assertEqual(len(history), 1)
        self.assertEqual(submits, [])


class OnlyAResultWakesIt(AScheduledResultWakesTheSessionToo):
    kind = "expired"

    def test_a_started_idle_session_is_woken(self):
        roster.turn(lambda: None)()
        submits, history = self._check()
        self.assertEqual(len(history), 1)
        self.assertEqual(submits, [])
