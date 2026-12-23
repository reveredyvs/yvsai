"""Esc Esc on an empty composer: the prompts you sent, to rewind to."""

from __future__ import annotations

import io
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output

from tests.test_transcript_find import press
from yvsai.core import rewind, snapshots
from yvsai.core.client import Message
from yvsai.ui import dialog as D
from yvsai.ui import keymap, theme
from yvsai.ui import render as R
from yvsai.ui.screen import Screen, Transcript


def rows3():
    return [
        {"n": 1, "when": "21:12", "text": "read the roster", "files": 5},
        {"n": 2, "when": "21:31", "text": "why does it fail", "files": 5},
        {"n": 3, "when": "21:40", "text": "fix the claim", "files": 3},
    ]


class _Picker(unittest.TestCase):
    def setUp(self):
        self.cols, self.rows = 100, 30
        out = io.StringIO()
        vt = Vt100_Output(
            out, lambda: Size(rows=self.rows, columns=self.cols), term="xterm"
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.sent: list[str] = []
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
            on_submit=self.sent.append,
        )
        self.sc.app.timeoutlen = None
        self.sc.rewind_rows = rows3
        R.set_sink(self.tr)
        self.addCleanup(R.set_sink, None)

    @property
    def dlg(self):
        return self.sc.dialog

    def open(self):
        press(self.sc, "escape", "escape")

    def keys(self) -> list[str]:
        return [r.key for r in self.dlg.rows()]


class EscEscOpensIt(_Picker):
    def test_two_presses_open_the_prompts_newest_first(self):
        self.open()
        self.assertTrue(self.dlg.is_open)
        self.assertEqual(self.dlg.spec.title, "Rewind")
        self.assertEqual(self.keys(), ["3", "2", "1"])
        self.assertIn("fix the claim", self.dlg.rows()[0].label)
        self.assertIn("read the roster", self.dlg.rows()[-1].label)

    def test_each_row_says_when_and_what_changed_since(self):
        self.open()
        first, second = self.dlg.rows()[:2]
        self.assertIn("21:40", first.tail)
        self.assertIn("3 files", first.tail)
        self.assertIn("5 files", second.tail)

    def test_the_composer_is_left_alone(self):
        self.open()
        self.assertEqual(self.sc.input.buffer.text, "")

    def test_it_does_not_open_while_a_turn_runs(self):
        self.sc.busy = True
        self.sc.on_interrupt = lambda: None
        self.open()
        self.assertFalse(self.dlg.is_open)

    def test_nor_with_something_typed(self):
        self.sc.input.buffer.text = "half a question"
        self.open()
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(self.sc.input.buffer.text, "half a question")

    def test_with_nothing_to_rewind_it_says_so_and_opens_nothing(self):
        self.sc.rewind_rows = lambda: []
        self.open()
        self.assertFalse(self.dlg.is_open)
        shown = "".join(t for _s, t in self.tr.formatted())
        self.assertIn("nothing to rewind to yet", shown)


class ChoosingInIt(_Picker):
    def test_enter_on_a_prompt_rewinds_nothing(self):
        """The list's Enter opens the page that says what going back costs; the
        panel rewound the conversation on it."""
        self.open()
        press(self.sc, "enter")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dlg.page.kind, D.DETAIL)
        self.assertIn("3 files", dict(self.dlg.page.facts)["Files"])
        self.assertEqual(self.keys()[:3], ["msg", "both", "code"])

    def test_the_conversation_is_the_first_act(self):
        self.open()
        press(self.sc, "enter", "enter")
        self.assertEqual(self.sent, ["/rewind 3 msg"])
        self.assertFalse(self.dlg.is_open)

    def test_down_picks_an_older_prompt(self):
        self.open()
        press(self.sc, "down", "enter", "enter")
        self.assertEqual(self.sent, ["/rewind 2 msg"])

    def test_the_files_are_an_act_of_their_own(self):
        """^F was the panel's second answer; the files are a row on the page
        now, saying what they do."""
        self.open()
        press(self.sc, "enter", "down", "enter")
        self.assertEqual(self.sent, ["/rewind 3 both"])

    def test_the_files_alone_are_the_third(self):
        self.open()
        press(self.sc, "enter", "down", "down", "enter")
        self.assertEqual(self.sent, ["/rewind 3 code"])

    def test_ctrl_f_rewinds_nothing(self):
        self.open()
        press(self.sc, "down", "c-f")
        self.assertEqual(self.sent, [])

    def test_escape_keeps_going(self):
        """Back off the page, then off the list: nothing sent."""
        self.open()
        press(self.sc, "enter", "escape")
        self.assertTrue(self.dlg.is_open)
        self.assertEqual(self.dlg.page.kind, D.LIST)
        press(self.sc, "escape")
        self.assertFalse(self.dlg.is_open)
        self.assertEqual(self.sent, [])

    def test_files_that_cannot_be_put_back_are_off_with_the_reason(self):
        self.sc.rewind_rows = lambda: [dict(r, files=None) for r in rows3()]
        self.open()
        self.assertIn("conversation only", self.dlg.spec.subtitle)
        press(self.sc, "enter")
        for row in self.dlg.rows()[1:3]:
            self.assertIn("compaction", row.off)
        press(self.sc, "down", "enter")
        self.assertEqual(self.sent, [])
        self.assertTrue(self.dlg.is_open)


class ItsFooter(_Picker):
    def test_it_is_a_dialogs_footer(self):
        self.open()
        self.assertIs(self.sc.context(), keymap.Ctx.DIALOG)

    def test_escape_survives_a_narrow_status_line(self):
        self.open()
        for cols in (80, 60):
            self.cols = cols
            line = "".join(t for _s, t in self.sc._status_line())
            with self.subTest(cols=cols):
                self.assertIn("Esc to close", line)


class TheRows(unittest.TestCase):
    """`commands.session.rewind_rows`: the prompts, with the files the snapshot
    journal says were written since each."""

    def setUp(self):
        self.sid = 9_000_000 + int(time.time()) % 100_000
        self.addCleanup(snapshots.forget, self.sid)
        self.tmp = Path(tempfile.mkdtemp())
        # Today, so the row shows the clock rather than the date.
        at = time.mktime(time.localtime()[:3] + (21, 0, 0, 0, 0, -1))
        self.history = [
            Message("system", "s"),
            Message("user", "first", at=at),
            Message("assistant", "a"),
            Message("user", "second", at=at + 60),
            Message("assistant", "b"),
            Message("user", "third", at=at + 120),
            Message("assistant", "c"),
        ]
        for point, name in (
            (1, "a.py"),
            (2, "b.py"),
            (2, "c.py"),
            (3, "a.py"),
        ):
            p = self.tmp / name
            p.write_text("x")
            snapshots.at(self.sid, point)
            snapshots.before_write(p)
        snapshots.at(None, 0)

        class App:
            pass

        self.app = App()
        self.app.history = self.history
        self.app._session_id = self.sid

    def rows(self):
        from yvsai.commands.session import rewind_rows

        return rewind_rows(self.app)

    def test_oldest_first_with_the_files_written_since_each(self):
        rows = self.rows()
        self.assertEqual([r["n"] for r in rows], [1, 2, 3])
        self.assertEqual([r["files"] for r in rows], [3, 3, 1])
        self.assertEqual(rows[2]["text"], "third")
        self.assertEqual(rows[0]["when"], "21:00")

    def test_after_a_compaction_files_are_not_offered(self):
        from yvsai.core import compaction

        self.app.history = [
            Message("system", "s"),
            Message("user", compaction.SUMMARY_PREAMBLE + "summary"),
            Message("user", "kept"),
            Message("assistant", "k"),
        ]
        self.assertTrue(rewind.compacted(self.app.history))
        rows = self.rows()
        self.assertEqual([r["files"] for r in rows], [None])

    def test_a_prompt_reloaded_without_its_time_reads_it_off_its_row(self):
        """`shared.sync` reloads the history from the database when the row
        moved, and its loader builds each message without the stored `created`:
        under a pty every prompt but the newest lost its time."""
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        at = time.mktime(time.localtime()[:3] + (9, 30, 0, 0, 0, -1))
        for seq, (role, text) in enumerate(
            [("user", "first"), ("assistant", "a"), ("user", "second")]
        ):
            db().add_message(sid, seq, role, text, created=at + seq * 60)
        self.app._session_id = sid
        self.app.history = [
            Message("user", "first"),
            Message("assistant", "a"),
            Message("user", "second"),
        ]
        self.assertEqual([r["when"] for r in self.rows()], ["09:30", "09:32"])

    def _stored(self, texts):
        from yvsai.store.db import db

        sid = db().new_session("m", {})
        at = time.mktime(time.localtime()[:3] + (9, 30, 0, 0, 0, -1))
        for seq, (role, text) in enumerate(texts):
            db().add_message(sid, seq, role, text, created=at + seq * 60)
        self.app._session_id = sid
        return sid

    def test_a_time_read_off_its_row_survives_a_rewind(self):
        """`rewrite_history` stores each kept message's `at`, and a None there
        is stamped with the clock: one rewind after a reload and every older
        prompt read as sent just now."""
        from yvsai.store.db import db

        texts = [("user", "first"), ("assistant", "a"), ("user", "second")]
        sid = self._stored(texts)
        self.app.history = [Message(r, t) for r, t in texts]
        self.rows()
        db().rewrite_history(sid, self.app.history[:2], reason="rewind")
        self.app.history = [Message(r, t) for r, t in texts[:2]]
        self.assertEqual([r["when"] for r in self.rows()], ["09:30"])

    def test_one_prompt_missing_from_the_rows_blanks_only_itself(self):
        texts = [("user", "first"), ("assistant", "a"), ("user", "third")]
        self._stored(texts)
        self.app.history = [
            Message("user", "first"),
            Message("assistant", "a"),
            Message("user", "never stored"),
            Message("user", "third"),
        ]
        self.assertEqual(
            [r["when"] for r in self.rows()], ["09:30", "", "09:32"]
        )

    def test_with_no_session_nothing_was_written(self):
        self.app._session_id = None
        self.assertEqual([r["files"] for r in self.rows()], [0, 0, 0])


class TheCommandAfterACompaction(unittest.TestCase):
    def test_both_puts_back_no_file_and_says_why(self):
        from yvsai import commands
        from yvsai.core import compaction

        commands.load()
        tr = Transcript()
        R.set_sink(tr)
        self.addCleanup(R.set_sink, None)
        sid = 8_000_000 + int(time.time()) % 100_000
        self.addCleanup(snapshots.forget, sid)
        f = Path(tempfile.mkdtemp()) / "kept.py"
        f.write_text("before")
        snapshots.at(sid, 1)
        snapshots.before_write(f)
        snapshots.at(None, 0)
        f.write_text("after")

        class App:
            screen = None
            _pct_cache = _ctx_cache = None
            _ctx_warned = False
            _last_prompt_tokens = _measured_at = 0
            _last_tool = _last_tool_view = ""

            def __init__(self):
                self.theme = theme.get("fool")
                self.transcript = tr
                self._session_id = None
                self.history = [
                    Message("system", "s"),
                    Message("user", compaction.SUMMARY_PREAMBLE + "sum"),
                    Message("user", "kept"),
                    Message("assistant", "k"),
                ]

            @property
            def t(self):
                return self.theme

            def _replay(self, msgs, turns=0):
                pass

        app = App()
        app._session_id = sid
        import yvsai.commands.session as S

        rewritten = []

        class DB:
            def rewrite_history(self, *a, **k):
                rewritten.append(1)

        orig = S.db
        S.db = lambda: DB()
        self.addCleanup(setattr, S, "db", orig)
        commands.get("rewind").handler(app, "1 both")
        self.assertEqual(f.read_text(), "after")
        shown = "".join(t for _s, t in tr.formatted())
        self.assertIn("compaction", shown)


if __name__ == "__main__":
    unittest.main()
