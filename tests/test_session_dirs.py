"""Per-session directories, keyed by a session uuid."""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path


class _Home(unittest.TestCase):
    def setUp(self):
        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._prev_home = os.environ.get("YVSAI_HOME")
        self._prev_sess = os.environ.get("YVSAI_SESSION")
        os.environ["YVSAI_HOME"] = self.tmp.name
        os.environ.pop("YVSAI_SESSION", None)

        def _restore():
            if self._prev_home:
                os.environ["YVSAI_HOME"] = self._prev_home
            else:
                os.environ.pop("YVSAI_HOME", None)
            if self._prev_sess:
                os.environ["YVSAI_SESSION"] = self._prev_sess
            else:
                os.environ.pop("YVSAI_SESSION", None)

        self.addCleanup(_restore)
        importlib.reload(paths)
        self.paths = paths


class TheUuidColumn(_Home):
    def _db(self):
        from yvsai.store.db import Database

        return Database(Path(self.tmp.name) / "test.db")

    def test_a_new_session_gets_a_uuid(self):
        d = self._db()
        sid = d.new_session()
        self.assertTrue(d.session_uuid(sid), "no uuid on a new session")

    def test_uuid_and_id_round_trip(self):
        d = self._db()
        sid = d.new_session()
        u = d.session_uuid(sid)
        self.assertEqual(d.id_for_uuid(u), sid)

    def test_two_sessions_get_distinct_uuids(self):
        d = self._db()
        a, b = d.new_session(), d.new_session()
        self.assertNotEqual(d.session_uuid(a), d.session_uuid(b))

    def test_a_bad_id_is_empty_not_a_crash(self):
        self.assertEqual(self._db().session_uuid(9999), "")

    def test_the_integer_id_is_still_the_key(self):
        # The migration is additive: messages still join on the integer
        # id.
        d = self._db()
        sid = d.new_session()
        self.assertIsInstance(sid, int)

    def test_conversations_in_one_process_share_the_dir_uuid(self):
        # The uuid names the session DIRECTORY, which is a property of
        # the PROCESS (fixed at boot).
        d = self._db()
        u = "shared-process-uuid"
        a = d.new_session(uuid=u)
        b = d.new_session(uuid=u)  # a /new in the same process
        self.assertEqual(d.session_uuid(a), d.session_uuid(b))
        self.assertIn(d.id_for_uuid(u), (a, b))  # resolves to one of them

    def test_an_old_database_is_backfilled_on_open(self):
        import sqlite3

        p = Path(self.tmp.name) / "old.db"
        con = sqlite3.connect(p)
        con.executescript(
            "CREATE TABLE sessions (id INTEGER PRIMARY KEY, started REAL, "
            "updated REAL, model TEXT, title TEXT, settings TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id "
            "INTEGER, seq INTEGER, role TEXT, content TEXT);"
            "INSERT INTO sessions (id, started, updated) VALUES (7, 1, 1);"
            "PRAGMA user_version = 3;"
        )
        con.commit()
        con.close()

        from yvsai.store.db import Database

        d = Database(p)
        self.assertIn("uuid", d._columns("sessions"))
        self.assertTrue(d.session_uuid(7), "the old row was not backfilled")


class RootPresenceCrossesTheSessionBoundary(_Home):
    """The agent tree is session-scoped, but a root announces itself in a fixed
    GLOBAL file so another process (the phone) can still find the conversations
    open in a terminal."""

    def test_a_root_registered_in_a_session_is_found_globally(self):
        from yvsai.core import agents
        import os as _os

        # Registered while a session is active…
        self.paths.set_current_session("sess-uuid-1")
        agents.register_root("root-1", "sess-uuid-1", _os.getpid())
        agents.set_root_session("root-1", 42)
        self.paths.set_current_session("some-other-session")
        live = agents.live_roots()
        ids = [r["id"] for r in live]
        self.assertIn("root-1", ids)
        row = next(r for r in live if r["id"] == "root-1")
        self.assertEqual(row["session_id"], 42)

    def test_the_index_is_global_not_session_scoped(self):
        from yvsai.core import agents

        self.paths.set_current_session("whatever")
        self.assertNotIn("whatever", str(agents.roots_file()))
        self.assertEqual(
            agents.roots_file(),
            self.paths.unscoped_agents_dir() / "roots.json",
        )

    def test_a_dead_root_is_pruned(self):
        from yvsai.core import agents

        # pid 2^31-1 is not a running process on any sane machine.
        agents.register_root("ghost", "u", 2_147_483_646)
        agents.set_root_session("ghost", 1)
        self.assertNotIn("ghost", [r["id"] for r in agents.live_roots()])


class SessionScopedDirs(_Home):
    def test_unset_is_the_legacy_layout(self):
        # No YVSAI_SESSION → exactly the pre-session paths.
        self.assertEqual(self.paths.images_dir(), self.paths.home() / "images")
        self.assertEqual(
            self.paths.checkpoints_dir(), self.paths.home() / "checkpoints"
        )

    def test_a_session_scopes_images_and_artifacts(self):
        self.paths.set_current_session("abc123")
        self.assertIn("sessions", str(self.paths.images_dir()))
        self.assertIn("abc123", str(self.paths.images_dir()))
        self.assertIn("abc123", str(self.paths.artifacts_dir()))

    def test_agents_are_scoped_to_the_session(self):
        # Boot picks the uuid before start_team lays down the root, so
        # the whole tree lives under one session dir. Global only when
        # no session is set.
        self.assertEqual(
            self.paths.agents_dir(),
            self.paths.home() / "cache" / "agent-trees",
        )
        self.paths.set_current_session("abc123")
        self.assertIn("abc123", str(self.paths.agents_dir()))
        self.assertIn("agents", str(self.paths.agents_dir()))

    def test_session_dir_is_under_sessions_root(self):
        d = self.paths.session_dir("xyz")
        self.assertEqual(d.parent, self.paths.sessions_root())
        self.assertTrue(d.is_dir())

    def test_the_session_dir_is_owner_only(self):
        import stat as _stat

        d = self.paths.session_dir("private1")
        mode = _stat.S_IMODE(d.stat().st_mode)
        self.assertEqual(mode & 0o077, 0, f"group/other bits set: {oct(mode)}")

    def test_checkpoints_stay_put_even_in_a_session(self):
        # Reverted routing: snapshots are already namespaced by the
        # integer session id under here. Must NOT move under the
        # session dir.
        self.paths.set_current_session("abc123")
        self.assertEqual(
            self.paths.checkpoints_dir(), self.paths.home() / "checkpoints"
        )

    def test_the_log_writers_scope_too(self):
        # trace, jobs and results follow the session; unset → legacy
        # logs dir.
        self.assertEqual(
            self.paths.session_trace_file(),
            self.paths.logs_dir() / "trace.jsonl",
        )
        self.paths.set_current_session("abc123")
        for got in (
            self.paths.session_trace_file(),
            self.paths.session_jobs_dir(),
            self.paths.session_results_dir(),
        ):
            self.assertIn("abc123", str(got))

    def test_current_session_reads_the_env(self):
        self.assertEqual(self.paths.current_session(), "")
        self.paths.set_current_session("s1")
        self.assertEqual(self.paths.current_session(), "s1")
        self.paths.set_current_session("")
        self.assertEqual(self.paths.current_session(), "")


if __name__ == "__main__":
    unittest.main()


class CleanSparesALivePeer(unittest.TestCase):
    """/sessions clean --days N keyed liveness on a directory's mtime, which
    moves only when an entry is added or removed."""

    def test_a_roster_live_session_is_never_a_victim(self):
        import os
        import tempfile
        import time
        from types import SimpleNamespace as NS

        home = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = home
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        from yvsai import paths
        from yvsai.commands.session import _sessions_clean
        from yvsai.core import roster
        from yvsai.ui import theme

        root = paths.sessions_root()
        live, dead = root / "live-uuid", root / "dead-uuid"
        for d in (live, dead):
            d.mkdir(parents=True)
            old = time.time() - 30 * 86400
            os.utime(d, (old, old))
        roster.claim(os.getcwd(), uuid="live-uuid", pid=os.getpid())
        self.addCleanup(roster.resign)
        _sessions_clean(NS(t=theme.get("fool"), screen=None), days=7)
        self.assertTrue(live.is_dir(), "a live peer's session dir was removed")
        self.assertFalse(dead.is_dir())
