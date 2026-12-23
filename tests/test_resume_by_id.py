"""Reopening a conversation works whether or not it has a name yet."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import settings as store  # noqa: E402
from yvsai.store.db import Database  # noqa: E402


class WithSessionsOnDisk(unittest.TestCase):
    def setUp(self):
        import yvsai.store.db as dbm

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "t.db")
        old = dbm._db
        dbm._db = self.db
        self.addCleanup(lambda: setattr(dbm, "_db", old))

    def make(self, title: str | None, n: int = 3) -> int:
        sid = self.db.new_session("m", {})
        if title:
            self.db.set_title(sid, title)
        for i in range(n):
            self.db.add_message(sid, i, "user", f"{title or sid} line {i}")
        return sid


class AnUntitledSession(WithSessionsOnDisk):
    def test_its_listing_label_resolves(self):
        sid = self.make(None)
        label = store.list_conversations()[0][0]
        self.assertEqual(label, f"session {sid}", "the fixture is wrong")
        self.assertEqual(store.session_id_for(label), sid)

    def test_it_can_be_loaded_by_that_label(self):
        sid = self.make(None)
        msgs, _, _ = store.load_conversation(f"session {sid}")
        self.assertEqual(len(msgs), 3)

    def test_a_titled_one_still_resolves_by_name(self):
        # The control: the ordinary path must keep working.
        self.make("about the parser")
        self.assertIsNotNone(store.session_id_for("about the"))
        msgs, _, _ = store.load_conversation("about the")
        self.assertEqual(len(msgs), 3)

    def test_a_name_that_matches_nothing_still_fails(self):
        self.make("real one")
        self.assertIsNone(store.session_id_for("no such thing"))
        with self.assertRaises(KeyError):
            store.load_conversation("no such thing")

    def test_a_session_that_is_gone_is_not_invented(self):
        """`session 999` is a label shape, not a promise that it exists."""
        self.make("real one")
        with self.assertRaises(KeyError):
            store.load_conversation("session 999")


class OneListOneLimit(WithSessionsOnDisk):
    def test_every_surface_counts_the_same_rows(self):
        for i in range(40):
            self.make(f"conversation {i}")
        from yvsai.commands.session import _saved

        palette = len(_saved(None))
        listing = len(store.list_conversations())
        self.assertEqual(
            palette,
            listing,
            f"the palette offers {palette} rows and /resume resolves "
            f"against {listing} — a row number means two things",
        )

    def test_the_last_row_the_palette_offers_can_be_opened(self):
        for i in range(40):
            self.make(f"conversation {i}")
        from yvsai.commands.session import _saved

        rows = _saved(None)
        last = len(rows) - 1
        name = store.list_conversations()[last][0]
        self.assertIsNotNone(
            store.session_id_for(name),
            f"row {last} is on offer and does not resolve",
        )


if __name__ == "__main__":
    unittest.main()


class LoadIsRetired(unittest.TestCase):
    """/load did three things less than /resume, each a way to lose work."""

    def test_the_command_is_gone(self):
        import yvsai.commands as C

        C.load()
        self.assertIsNone(C.get("load"))

    def test_resume_is_not(self):
        # The control. Retiring both would also pass the test above.
        import yvsai.commands as C

        C.load()
        self.assertIsNotNone(C.get("resume"))

    def test_the_plumbing_survives(self):
        # _saved is /resume's palette and load_conversation is what
        # /resume calls: deleting either with the command would take
        # /resume out with it.
        from yvsai.commands.session import _saved
        from yvsai.store import settings as store

        self.assertTrue(callable(_saved))
        self.assertTrue(callable(store.load_conversation))

    def test_convs_is_gone_too(self):
        import yvsai.commands as C

        C.load()
        self.assertIsNone(C.get("convs"))

    def test_sessions_the_store_call_survives(self):
        from yvsai.store import settings as store

        self.assertTrue(callable(store.sessions))

    def test_save_points_at_resume(self):
        import inspect

        from yvsai.commands import session as S

        src = inspect.getsource(S.cmd_save)
        self.assertIn("/resume", src)
        self.assertNotIn("/load", src)
