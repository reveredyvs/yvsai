"""Finding a conversation in the list of them."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class ARowIsOneRow(unittest.TestCase):
    """Twelve of these are on screen at once."""

    def fit(self, text, hint="31 msgs · 2m ago", pad=26, room=22):
        from yvsai.ui.screen import fit_row

        return fit_row(text, hint, pad, room)

    def test_a_long_title_is_cropped_to_its_column(self):
        text, _hint = self.fit("[I ran the command /model cliproxy in this]")
        self.assertLessEqual(len(text), 26)
        self.assertTrue(text.endswith("…"))

    def test_the_hint_survives_a_long_title(self):
        # Fixing the wrap by shortening the line instead would lose the
        # counts, which are the thing you scan.
        _text, hint = self.fit("a very long title " * 6)
        self.assertIn("2m ago", hint)

    def test_a_short_title_is_left_alone(self):
        text, _hint = self.fit("hello")
        self.assertEqual(text, "hello")

    def test_the_two_columns_fit_the_line(self):
        text, hint = self.fit("a very long title " * 6)
        self.assertLessEqual(len(text.ljust(26)) + len(hint), 26 + 22)

    def test_it_does_not_leave_a_space_before_the_ellipsis(self):
        text, _hint = self.fit("the way the resume list is shown hurts")
        self.assertNotIn(" …", text)


class WhenItHappened(unittest.TestCase):
    def ago(self, seconds):
        import time

        from yvsai.store.settings import when_label

        return when_label(time.time() - seconds)

    def test_minutes(self):
        self.assertIn("m ago", self.ago(120))

    def test_hours(self):
        self.assertIn("h ago", self.ago(3 * 3600))

    def test_yesterday_is_a_word_not_a_number(self):
        self.assertEqual(self.ago(30 * 3600), "yesterday")

    def test_older_than_that_is_a_date(self):
        # Derived from the timestamp rather than a month written down.
        import time

        from yvsai.store.settings import when_label

        when = time.time() - 9 * 86400
        self.assertEqual(
            when_label(when), time.strftime("%d %b", time.localtime(when))
        )

    def test_a_date_is_not_a_relative_time(self):
        # The control, and the thing the test above is actually for:
        # past the relative window the label stops counting and names a
        # day.
        self.assertNotIn("ago", self.ago(9 * 86400))
        self.assertNotEqual(self.ago(9 * 86400), "yesterday")

    def test_just_now_is_not_zero_minutes(self):
        self.assertNotIn("0m", self.ago(5))


class ATitleWorthReading(unittest.TestCase):
    """Stored titles are left alone."""

    def clean(self, text):
        from yvsai.store.settings import title_from_text

        return title_from_text(text)

    def test_a_harness_note_is_not_a_title(self):
        self.assertEqual(
            self.clean("[I ran the command /new in this app myself]"), ""
        )

    def test_a_legacy_harness_note_is_not_a_title(self):
        """The [harness: …] wording predates the [System:] rename; a pre-rename
        session whose first message is one must not be titled after it."""
        self.assertEqual(self.clean("[harness: the user ran /model here]"), "")

    def test_nor_is_what_the_command_printed(self):
        """The note carries the command's own output under it."""
        self.assertEqual(
            self.clean(
                "[I ran the command /model deepseek in this app myself]\n"
                "✓ using deepseek\na local server is still running"
            ),
            "",
        )

    def test_a_shell_note_is_not_one_either(self):
        self.assertEqual(
            self.clean(
                "[the user ran this command themselves and wants your take "
                "on it.]\n$ ls -la\ntotal 48"
            ),
            "",
        )

    def test_the_timestamp_stamp_comes_off(self):
        self.assertEqual(
            self.clean("[2026-08-21 19:28 CEST] hello there"), "hello there"
        )

    def test_ordinary_words_survive(self):
        self.assertEqual(self.clean("fix the fog rule"), "fix the fog rule")

    def test_it_does_not_cut_mid_word(self):
        got = self.clean("the way the resume list is shown is hurting " * 4)
        self.assertLessEqual(len(got), 60)
        self.assertFalse(got.endswith(" "))
        self.assertNotIn("  ", got)


if __name__ == "__main__":
    unittest.main()


class WhenAConversationEarnsAName(unittest.TestCase):
    """Two titles and then it stops."""

    def due(self, n, done):
        from yvsai.store.settings import title_due

        return title_due(n, done)

    def test_not_before_there_is_anything_to_read(self):
        for n in (1, 2, 5):
            with self.subTest(n=n):
                self.assertFalse(self.due(n, 0))

    def test_once_there_is(self):
        self.assertTrue(self.due(6, 0))

    def test_not_twice_for_the_same_reason(self):
        self.assertFalse(self.due(7, 1))
        self.assertFalse(self.due(29, 1))

    def test_again_when_it_has_become_something_else(self):
        self.assertTrue(self.due(30, 1))

    def test_and_then_only_at_its_cadence(self):
        for n in (31, 40, 53):
            with self.subTest(n=n):
                self.assertFalse(self.due(n, 2))


class TheTitleTheModelWrites(unittest.TestCase):
    def clean(self, raw):
        from yvsai.store.settings import clean_written_title

        return clean_written_title(raw)

    def test_quotes_come_off(self):
        self.assertEqual(self.clean('"the ask modal"'), "the ask modal")

    def test_a_trailing_stop_comes_off(self):
        self.assertEqual(self.clean("the ask modal."), "the ask modal")

    def test_a_preamble_is_refused_rather_than_kept(self):
        # A small model answers "Sure! Here's a title:" and means well.
        # Keeping that names every conversation "Sure".
        self.assertEqual(
            self.clean("Sure! Here's a title: the ask modal"), "the ask modal"
        )

    def test_something_far_too_long_is_not_a_title(self):
        self.assertEqual(self.clean("word " * 60), "")

    def test_an_empty_answer_is_not_a_title(self):
        self.assertEqual(self.clean("   "), "")

    def test_a_refusal_is_not_a_title(self):
        self.assertEqual(self.clean("I cannot summarise that."), "")


class ResumingDoesNotRelaunchTheOldServer(unittest.TestCase):
    """A saved session restored all 55 settings, launch flags included."""

    def restored(self, saved):
        from yvsai.store.settings import resumable

        return resumable(saved)

    def test_how_it_was_talking_comes_back(self):
        got = self.restored({"temperature": 0.2, "top_p": 0.9, "think": True})
        self.assertEqual(got["temperature"], 0.2)
        self.assertEqual(got["top_p"], 0.9)
        self.assertIs(got["think"], True)

    def test_how_it_was_launched_does_not(self):
        for flag in ("ctx", "mmproj", "n_gpu_layers", "threads", "port"):
            with self.subTest(flag=flag):
                self.assertNotIn(flag, self.restored({flag: 999}))

    def test_ctx_above_all(self):
        # The one that moves the window, and so the one that moves MCP.
        self.assertNotIn("ctx", self.restored({"ctx": 1_000_000}))

    def test_private_keys_are_still_skipped(self):
        self.assertNotIn("_model_id", self.restored({"_model_id": "x"}))

    def test_something_nobody_declared_is_left_out(self):
        # An old session carrying a setting this version no longer has
        # is not a reason to put it back into a live settings dict.
        self.assertNotIn("nonesuch", self.restored({"nonesuch": 1}))


class DeferringFollowsTheWindow(unittest.TestCase):
    """The mechanism, driven rather than asserted."""

    def manager(self, window, n_tools=26):
        from yvsai.mcp.manager import Manager

        class _Tool:
            """cost() sums est_tokens(t.schema()) over the real tools."""

            def __init__(self, i):
                self.i = i

            def schema(self):
                return {
                    "name": f"tool_{self.i}",
                    "description": "d" * 600,
                    "parameters": {"type": "object", "properties": {}},
                }

        m = Manager.__new__(Manager)
        m.mode = "auto"
        m.window = lambda: window
        m.all_tools = lambda: [_Tool(i) for i in range(n_tools)]
        return m

    STRADDLES = 20

    def test_a_large_window_keeps_them_direct(self):
        m = self.manager(1_000_000, n_tools=self.STRADDLES)
        self.assertFalse(m.deferring())

    def test_a_small_one_defers_them(self):
        m = self.manager(32_768, n_tools=self.STRADDLES)
        self.assertTrue(m.deferring())

    def test_the_only_thing_that_changed_was_the_window(self):
        # The proof.
        big = self.manager(1_000_000, n_tools=self.STRADDLES)
        small = self.manager(32_768, n_tools=self.STRADDLES)
        self.assertEqual(big.cost(), small.cost())
        self.assertNotEqual(big.deferring(), small.deferring())

    def test_too_many_tools_defers_at_any_window(self):
        # The count ceiling is about the model rather than the window
        # so a big window is not a fix for a long list.
        self.assertTrue(self.manager(1_000_000, n_tools=26).deferring())


class ResumingContinuesTheSameConversation(unittest.TestCase):
    """The data loss, and whether the fix actually closes it."""

    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def a_conversation(self, n=40):
        from yvsai.core.client import Message
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("local", "{}")
        msgs = []
        for i in range(n):
            msgs.append(Message("user", f"question {i} " * 40))
            msgs.append(Message("assistant", f"answer {i} " * 200))
        for i, m in enumerate(msgs):
            d.add_message(sid, i, m.role, m.content)
        return sid, msgs

    def test_what_was_loaded_is_still_there_after_saying_more(self):
        from yvsai.app import Repl
        from yvsai.core.client import Message
        from yvsai.store import settings as store
        from yvsai.store.db import db

        sid, msgs = self.a_conversation()
        before = sum(len(str(m.content)) for m in msgs)

        r = object.__new__(Repl)
        r.history = list(msgs)
        r._session_id = sid  # what cmd_resume assigns
        r._remember_turn(Message("user", "[I ran the command /resume 0]"))
        r._remember_turn(Message("user", "and now the other half"))

        back, _s, _m = store.load_conversation(sid)
        after = sum(len(str(m.content)) for m in back)
        self.assertGreaterEqual(after, before, "the loaded history was lost")
        self.assertIn("and now the other half", str(back[-1].content))
        self.assertEqual(len(db().load_messages(sid)), len(msgs) + 2)

    def test_without_the_id_it_mints_an_orphan(self):
        # The bug itself, pinned so it cannot come back: with no
        # session id, the first remembered message creates a session of
        # its own
        from yvsai.app import Repl
        from yvsai.core.client import Message
        from yvsai.store.db import db

        sid, msgs = self.a_conversation()
        r = object.__new__(Repl)
        r.history = list(msgs)
        r._session_id = None
        r.model = None
        r.settings = {}
        r._remember_turn(Message("user", "[I ran the command /resume 0]"))
        self.assertIsNotNone(r._session_id)
        self.assertNotEqual(r._session_id, sid)
        self.assertEqual(
            len(db().load_messages(r._session_id)),
            1,
            "an orphan with one message",
        )
        self.assertEqual(
            len(db().load_messages(sid)),
            len(msgs),
            "the original untouched",
        )


class SeqIsTheOrderNotTheCount(unittest.TestCase):
    """New messages were being sorted into the middle of the conversation."""

    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def test_a_message_after_a_compaction_goes_last(self):
        from yvsai.app import Repl
        from yvsai.core.client import Message
        from yvsai.store import settings as store
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("local", "{}")
        old = [Message("user", f"turn {i}") for i in range(40)]
        for i, m in enumerate(old):
            d.add_message(sid, i, m.role, m.content)
        # Compaction: the forty are superseded, a summary replaces
        # them, and it is numbered from one past the highest ever used.
        kept = [Message("user", "SUMMARY"), Message("assistant", "ok")]
        d.rewrite_history(sid, kept)

        r = object.__new__(Repl)
        r.history = list(kept)
        r._session_id = sid
        r._pct_cache = None
        r._remember_turn(Message("user", "the newest thing I said"))

        back, _s, _m = store.load_conversation(sid)
        self.assertEqual(
            str(back[-1].content),
            "the newest thing I said",
            "a new message was sorted into the middle",
        )

    def test_ordinary_appends_are_still_in_order(self):
        from yvsai.app import Repl
        from yvsai.core.client import Message
        from yvsai.store import settings as store
        from yvsai.store.db import db

        sid = db().new_session("local", "{}")
        r = object.__new__(Repl)
        r.history = []
        r._session_id = sid
        r._pct_cache = None
        for i in range(5):
            r._remember_turn(Message("user", f"said {i}"))
        back, _s, _m = store.load_conversation(sid)
        self.assertEqual(
            [str(m.content) for m in back],
            [f"said {i}" for i in range(5)],
        )


class EveryMessageKnowsWhenItWasSaid(unittest.TestCase):
    """The stamp was only ever inside the text, and only on your half."""

    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name

        def restore():
            if self.prev is None:
                os.environ.pop("YVSAI_HOME", None)
            else:
                os.environ["YVSAI_HOME"] = self.prev

        self.addCleanup(restore)

    def stored(self):
        from yvsai.store.db import db

        d = db()
        sid = d.new_session("local", "{}")
        d.add_message(sid, 0, "user", "what time is it")
        d.add_message(sid, 1, "assistant", "half past nine")
        return d, sid

    def test_both_halves_are_stamped(self):
        import time

        d, sid = self.stored()
        rows = (
            d._conn()
            .execute(
                "SELECT role, created FROM messages WHERE session_id=? "
                "ORDER BY id",
                (sid,),
            )
            .fetchall()
        )
        for r in rows:
            with self.subTest(role=r["role"]):
                self.assertGreater(r["created"], time.time() - 60)

    def test_it_can_be_asked_when(self):
        d, sid = self.stored()
        first, last = d.spans(sid)
        self.assertLessEqual(first, last)
        self.assertGreater(first, 0)

    def test_an_old_row_is_not_pretended_to_be_new(self):
        # Migration puts 0 on rows written before the column existed.
        d, sid = self.stored()
        d._conn().execute(
            "UPDATE messages SET created=0 WHERE session_id=?", (sid,)
        )
        first, last = d.spans(sid)
        self.assertEqual((first, last), (0.0, 0.0))
