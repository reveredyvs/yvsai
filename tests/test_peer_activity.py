"""A peer's row says whether it is working now, and what it last wrote."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.core import roster


class _Dir(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-activity-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.cwd = str(home / "proj")
        os.makedirs(self.cwd)
        here = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, here)
        self.addCleanup(roster.resign)

    def _mine_on_disk(self):
        me = roster.mine()
        return next(r for r in roster.live(self.cwd) if r.name == me.name)


class ATurnMarksTheRow(_Dir):
    def test_the_row_is_working_during_a_turn_and_idle_after(self):
        roster.register(cwd=self.cwd, uuid="u1")
        during = {}

        @roster.turn
        def body():
            during["row"] = self._mine_on_disk()

        before = time.time()
        body()
        self.assertGreaterEqual(during["row"].busy_since, before)
        self.assertEqual(during["row"].idle_since, 0)
        after = self._mine_on_disk()
        self.assertEqual(after.busy_since, 0)
        self.assertGreaterEqual(after.idle_since, before)

    def test_a_turn_that_raises_still_ends(self):
        roster.register(cwd=self.cwd, uuid="u1")

        @roster.turn
        def body():
            raise RuntimeError("the provider fell over")

        with self.assertRaises(RuntimeError):
            body()
        self.assertEqual(self._mine_on_disk().busy_since, 0)
        self.assertGreater(self._mine_on_disk().idle_since, 0)

    def test_a_nested_turn_stays_working_until_the_outer_one_ends(self):
        roster.register(cwd=self.cwd, uuid="u1")
        seen = {}

        @roster.turn
        def inner():
            pass

        @roster.turn
        def outer():
            inner()
            seen["row"] = self._mine_on_disk()

        outer()
        self.assertGreater(seen["row"].busy_since, 0)
        self.assertEqual(self._mine_on_disk().busy_since, 0)

    def test_without_a_row_a_turn_writes_nothing(self):
        ran = []

        @roster.turn
        def body():
            ran.append(1)

        body()
        self.assertEqual(ran, [1])
        self.assertEqual(roster.live(self.cwd), [])

    def test_send_is_the_turn(self):
        """The wiring."""
        from yvsai.core.session import Session

        self.assertTrue(getattr(Session._send, "roster_turn", False))


class AgentsHereSaysWhatAPeerIsDoing(_Dir):
    def setUp(self):
        super().setUp()
        roster.register(cwd=self.cwd, uuid="u1")
        # A peer is a live pid that is not this process: the parent is.
        self.peer = roster.claim(cwd=self.cwd, uuid="u2", pid=os.getppid())
        # An hour in, so an edit minutes ago is this holder's own.
        roster.update(self.peer.name, self.cwd, started=time.time() - 3600)

    def _line(self):
        from yvsai.tools.roster_tool import AgentsHere

        out = AgentsHere().run()
        return next(
            ln
            for ln in out.splitlines()
            if ln.strip().startswith(self.peer.name)
        )

    def test_a_working_peer_says_for_how_long(self):
        roster.update(self.peer.name, self.cwd, busy_since=time.time() - 80)
        self.assertRegex(self._line(), r"working for 1m")

    def test_an_idle_peer_says_how_long_and_since_when(self):
        ended = time.time() - 200
        roster.update(self.peer.name, self.cwd, busy_since=0, idle_since=ended)
        clock = roster.stamp(ended)
        self.assertRegex(
            self._line(), rf"idle for 3m \(last turn ended {clock}\)"
        )

    def test_a_row_from_an_older_version_claims_neither(self):
        line = self._line()
        self.assertNotIn("working", line)
        self.assertNotIn("idle", line)

    def test_the_last_edit_is_named(self):
        rec = {
            "id": "x1",
            "who": self.peer.name,
            "owner": self.peer.name,
            "path": os.path.join(self.cwd, "src", "a.py"),
            "verb": "edited",
            "at": time.time() - 130,
        }
        with open(roster.edits_file(self.cwd), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
        self.assertRegex(self._line(), r"last edit 2m ago: src/a\.py")

    def test_another_writers_edit_is_not_this_peers(self):
        rec = {
            "id": "x2",
            "who": "somebody-else",
            "owner": "somebody-else",
            "path": os.path.join(self.cwd, "b.py"),
            "verb": "edited",
            "at": time.time(),
        }
        with open(roster.edits_file(self.cwd), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
        self.assertNotIn("last edit", self._line())


class TheBlockSaysItToo(unittest.TestCase):
    """The roster block rides the tail of every turn while a peer is here, so
    the model sees a peer start and stop working without asking."""

    def _rows(self, **peer):
        return [
            roster.Row(
                name="alpha-polaris",
                pid=1,
                cwd="/w",
                started=1.0,
                busy_since=time.time(),
            ),
            roster.Row(
                name="bravo-vega", pid=2, cwd="/w", started=2.0, **peer
            ),
        ]

    def _peer_line(self, out):
        return next(ln for ln in out.splitlines() if "bravo-vega" in ln)

    def test_a_working_peer(self):
        out = roster.block(
            self._rows(busy_since=time.time() - 80), me="alpha-polaris"
        )
        self.assertIn("working for 1m", self._peer_line(out))

    def test_an_idle_peer(self):
        ended = time.time() - 200
        clock = roster.stamp(ended)
        out = roster.block(self._rows(idle_since=ended), me="alpha-polaris")
        self.assertIn(
            f"idle for 3m (last turn ended {clock})", self._peer_line(out)
        )

    def test_an_older_row_claims_neither(self):
        out = roster.block(self._rows(), me="alpha-polaris")
        line = self._peer_line(out)
        self.assertNotIn("working", line)
        self.assertNotIn("idle", line)

    def test_your_own_row_carries_no_state(self):
        out = roster.block(
            self._rows(busy_since=time.time() - 80), me="alpha-polaris"
        )
        mine = next(ln for ln in out.splitlines() if "alpha-polaris" in ln)
        self.assertNotIn("working", mine)


class AnotherDaySaysWhichDay(unittest.TestCase):
    """Every time on a roster row was `%H:%M`, so a peer idle since yesterday
    read exactly like one idle since this morning."""

    def test_a_time_from_today_is_the_clock(self):
        now = time.time()
        self.assertEqual(
            roster.stamp(now), time.strftime("%H:%M", time.localtime(now))
        )

    def test_a_time_from_another_day_carries_its_date(self):
        then = time.time() - 2 * 86400
        self.assertEqual(
            roster.stamp(then),
            time.strftime("%Y-%m-%d %H:%M", time.localtime(then)),
        )

    def test_an_idle_peer_from_another_day_names_the_day(self):
        ended = time.time() - 2 * 86400
        row = roster.Row(name="bravo-vega", pid=2, idle_since=ended)
        day = time.strftime("%Y-%m-%d", time.localtime(ended))
        self.assertIn(f"last turn ended {day} ", roster.state(row))

    def test_a_row_started_another_day_names_the_day(self):
        started = time.time() - 2 * 86400
        rows = [
            roster.Row(name="alpha-polaris", pid=1, started=time.time()),
            roster.Row(name="bravo-vega", pid=2, started=started),
        ]
        out = roster.block(rows, me="alpha-polaris")
        line = next(ln for ln in out.splitlines() if "bravo-vega" in ln)
        day = time.strftime("%Y-%m-%d", time.localtime(started))
        self.assertIn(f"since {day} ", line)


class ANameIsASlotNotAnIdentity(_Dir):
    """Names are reused when a session exits, because the name was never the
    identity, and `last_edit` matched on the name alone."""

    def setUp(self):
        super().setUp()
        roster.register(cwd=self.cwd, uuid="u1")
        self.peer = roster.claim(cwd=self.cwd, uuid="u2", pid=os.getppid())

    def _edit(self, at):
        rec = {
            "id": "y1",
            "who": self.peer.name,
            "owner": self.peer.name,
            "path": os.path.join(self.cwd, "ideas.txt"),
            "verb": "wrote",
            "at": at,
        }
        with open(roster.edits_file(self.cwd), "a") as fh:
            fh.write(json.dumps(rec) + "\n")

    def test_an_edit_by_the_slots_previous_holder_is_not_this_peers(self):
        self._edit(self.peer.started - 900)
        self.assertIsNone(roster.last_edit(self.cwd, self.peer))

    def test_an_edit_by_this_holder_is(self):
        self._edit(time.time())
        self.assertEqual(
            roster.last_edit(self.cwd, self.peer)["path"],
            os.path.join(self.cwd, "ideas.txt"),
        )


if __name__ == "__main__":
    unittest.main()
