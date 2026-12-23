"""Picking a conversation reopens the one you picked."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.store import settings as store  # noqa: E402
from yvsai.store.db import Database  # noqa: E402


class WithAListing(unittest.TestCase):
    def setUp(self):
        import yvsai.store.db as dbm

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "t.db")
        old = dbm._db
        dbm._db = self.db
        self.addCleanup(lambda: setattr(dbm, "_db", old))
        self.ids = {}
        for name in ("alpha", "bravo", "charlie", "delta"):
            sid = self.db.new_session("m", {})
            self.db.set_title(sid, name)
            self.db.add_message(sid, 0, "user", f"{name} one")
            self.ids[name] = sid

    def titles(self) -> list[str]:
        return [t for t, _m, _n in store.list_conversations()]


class TheListingMoves(WithAListing):
    """The control: this is the mechanism the fix is written against."""

    def test_a_write_lifts_its_session_to_the_top(self):
        before = self.titles()
        self.assertEqual(before[0], "delta")
        self.db.add_message(self.ids["alpha"], 1, "user", "another")
        after = self.titles()
        self.assertEqual(after[0], "alpha")
        self.assertNotEqual(before, after)

    def test_so_a_row_number_names_a_different_conversation(self):
        # Row 1 is `charlie` when the list is drawn…
        self.assertEqual(self.titles()[1], "charlie")
        self.db.add_message(self.ids["alpha"], 1, "user", "another")
        # …and `delta` by the time it is resolved. Nothing is wrong
        # with either list; the number is what does not survive between
        # them.
        self.assertEqual(self.titles()[1], "delta")


class APickedRow(WithAListing):
    """What the palette and the panel put in the composer."""

    def test_it_carries_the_session_id_not_the_row_number(self):
        from yvsai.commands.session import _saved

        rows = _saved(None)
        # One row per conversation, newest first, and each one names
        # its session rather than its position.
        self.assertEqual([r.label for r in rows][0], "delta")
        self.assertEqual(rows[0].value, f"#{self.ids['delta']}")

    def test_the_reference_survives_the_listing_moving(self):
        from yvsai.commands.session import _saved

        picked = _saved(None)[1]  # charlie, as drawn
        self.assertEqual(picked.label, "charlie")
        self.db.add_message(self.ids["alpha"], 1, "user", "another")
        # The row number would now be delta's. The reference is not.
        self.assertEqual(
            store.session_id_for(picked.value), self.ids["charlie"]
        )


class ResumingByThatReference(WithAListing):
    """The whole path, driven the way the panel drives it."""

    def resume(self, ref: str):
        from yvsai.commands import session as CS
        from yvsai.ui import theme

        replayed = []

        class App:
            t = theme.get(theme.DEFAULT)
            screen = None
            history: list = []
            settings: dict = {}
            model = None
            _pct_cache = None
            _ctx_warned = False
            _ctx_cache = None
            _last_prompt_tokens = 0
            _measured_at = 0
            _session_id = None
            _titles_written = 0

            def effective_ctx(self):
                return 0  # no window check; that path has its own tests

            def _replay(self, msgs, turns=0):
                replayed.append(list(msgs))

        app = App()
        CS.cmd_resume(app, ref)
        return app, replayed

    def test_it_reopens_the_session_the_reference_names(self):
        app, _ = self.resume(f"#{self.ids['charlie']}")
        self.assertEqual(app._session_id, self.ids["charlie"])
        self.assertIn("charlie", str(app.history[0].content))

    def test_it_still_reopens_it_after_the_listing_has_moved(self):
        ref = f"#{self.ids['charlie']}"
        self.db.add_message(self.ids["alpha"], 1, "user", "another")
        app, _ = self.resume(ref)
        self.assertEqual(app._session_id, self.ids["charlie"])

    def test_the_screen_gets_the_whole_record(self):
        # The other half of the report
        sid = self.ids["bravo"]
        for i in range(1, 6):
            self.db.add_message(sid, i, "user", f"bravo line {i}")
        _app, replayed = self.resume(f"#{sid}")
        self.assertEqual(len(replayed), 1, "the resume did not repaint")
        self.assertEqual(len(replayed[0]), 6)


class AReferenceToASession(WithAListing):
    def test_a_hash_and_an_id_resolve_to_that_session(self):
        sid = self.ids["bravo"]
        self.assertEqual(store.session_id_for(f"#{sid}"), sid)

    def test_a_hash_naming_no_session_resolves_to_nothing(self):
        # Recognised, not trusted
        self.assertIsNone(store.session_id_for("#99999"))

    def test_a_title_that_starts_with_a_hash_is_still_a_title(self):
        sid = self.db.new_session("m", {})
        self.db.set_title(sid, "#hashtag thoughts")
        self.db.add_message(sid, 0, "user", "hi")
        self.assertEqual(store.session_id_for("#hashtag thoughts"), sid)


if __name__ == "__main__":
    unittest.main()
