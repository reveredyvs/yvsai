"""The mark, and what was agreed."""

from __future__ import annotations

import ast
import io
import re
import subprocess
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import replhooks
from tests import screenrig
from yvsai import paths
from yvsai.core import backend
from yvsai.core.client import Message
from yvsai.core.screen import consent, private
from yvsai.core.session import Session
from yvsai.store import settings as store

# The module, not the class: `test_compaction_persist` reloads
# `yvsai.store.db`. `db_mod.Database` is whichever is live.
from yvsai.store import db as db_mod
from yvsai.store.db import db
from yvsai.tools.screen import ScreenLook, _ScreenTool
from yvsai.ui import render, theme

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"


def _restore_hooks(test: unittest.TestCase) -> None:
    """The hooks are class-level and process-wide: put each back."""
    for name in ("picture_hook", "hosted_hook", "mark_hook", "secret_hook"):
        test.addCleanup(setattr, _ScreenTool, name, _ScreenTool.__dict__[name])


def _restore_agreements(test: unittest.TestCase) -> None:
    test.addCleanup(setattr, consent, "carded", consent.carded)
    test.addCleanup(setattr, consent, "shared", consent.shared)


def _quiet(test: unittest.TestCase) -> None:
    test.addCleanup(render.set_sink, render._sink)
    render.set_sink(io.StringIO())


def _session() -> Session:
    """A Session with no __init__, the way the resume tests build one, with
    only what `_remember_turn` reads when it creates the row."""
    s = object.__new__(Session)
    s.history = []
    s.model = None
    s.settings = {}
    s._session_id = None
    s._session_uuid = ""
    s._titled = lambda _t: None
    return s


def _a_row(text: str = "hello there") -> int:
    d = db()
    sid = d.new_session("", {})
    d.add_message(sid, 0, "user", text, None, None, None)
    d.add_message(sid, 1, "assistant", "hi", None, None, None)
    d.set_title(sid, text)
    return sid


class _App:
    """What `/new` and `/resume` touch on the app, as the resume tests build
    it."""

    t = theme.get(theme.DEFAULT)
    screen = None
    model = None
    _pct_cache = None
    _ctx_warned = False
    _ctx_cache = None
    _last_prompt_tokens = 0
    _measured_at = 0
    _titles_written = 0

    def __init__(self, history=(), screened=False, sid=None):
        self.transcript = SimpleNamespace(clear=lambda: None)
        self.history = list(history)
        self.settings = {}
        self._session_id = sid
        self._screened = screened

    def effective_ctx(self):
        return 0  # no window check; that path has its own tests

    def _replay(self, msgs, turns=0):
        pass


def _unsaved(text: str) -> list[Message]:
    """A conversation with no row and no title, which `/new` autosaves."""
    return [Message("user", text), Message("assistant", "ok")]


# -- the row -----------------------------------------------------------------


class TheRow(unittest.TestCase):
    def test_a_row_starts_unmarked_and_is_marked_on_request(self):
        sid = _a_row()
        self.assertFalse(db().screened(sid))
        db().mark_screened(sid)
        self.assertTrue(db().screened(sid))

    def test_a_row_that_does_not_exist_is_unmarked_and_marking_it_is_a_no_op(
        self,
    ):
        db().mark_screened(10**9)  # does not raise
        self.assertFalse(db().screened(10**9))

    def test_an_index_from_before_the_column_gains_it(self):
        """A database written by a version without the column: the open adds
        it, and an old row reads unmarked rather than failing."""
        import shutil
        import sqlite3
        import tempfile

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        path = tmp / "old.db"
        c = sqlite3.connect(path)
        c.execute(
            "CREATE TABLE sessions (id INTEGER PRIMARY KEY, "
            "started REAL NOT NULL, updated REAL NOT NULL, "
            "model TEXT DEFAULT '', title TEXT DEFAULT '')"
        )
        c.execute(
            "INSERT INTO sessions (started, updated) VALUES (?, ?)",
            (time.time(), time.time()),
        )
        c.commit()
        c.close()
        old = db_mod.Database(path)
        # Runs before the directory goes (cleanups are last in, first
        # out), so no open handle outlives the file.
        self.addCleanup(lambda: old._conn().close())
        self.assertIn("screened", old._columns("sessions"))
        self.assertFalse(old.screened(1))
        old.mark_screened(1)
        self.assertTrue(old.screened(1))


# -- consent -----------------------------------------------------------------


class TheAgreements(unittest.TestCase):
    def setUp(self):
        _restore_agreements(self)

    def test_the_mark_survives_a_restart_and_the_agreement_does_not(self):
        sid = _a_row()
        db().mark_screened(sid)
        consent.shared = True
        consent.carded = True
        consent.reset()
        self.assertTrue(db().screened(sid))
        self.assertFalse(consent.shared)
        self.assertFalse(consent.carded)

    def test_may_send(self):
        for marked, hosted, shared, ok in (
            (0, 0, 0, True),
            (0, 1, 0, True),
            (1, 0, 0, True),
            (1, 1, 0, False),
            (1, 1, 1, True),
        ):
            with self.subTest(marked=marked, hosted=hosted, shared=shared):
                consent.shared = bool(shared)
                self.assertIs(consent.may_send(bool(marked), bool(hosted)), ok)

    def test_protected_is_the_screen_not_being_fully_fenced(self):
        for fenced in (True, False):
            with mock.patch.object(
                private, "fully_fenced", lambda f=fenced: f
            ):
                self.assertIs(consent.protected(), not fenced)

    def test_nothing_that_stores_names_an_agreement(self):
        """Per process and never stored: no module that writes to disk names
        either flag or the module that holds them."""
        files = sorted((SRC / "store").rglob("*.py")) + [SRC / "paths.py"]
        word = re.compile(r"\b(carded|consent)\b")
        hits = [
            f"{f.relative_to(ROOT)}:{n}"
            for f in files
            for n, line in enumerate(f.read_text().splitlines(), 1)
            if word.search(line)
        ]
        self.assertEqual(hits, [])


# -- the session -------------------------------------------------------------


class TheSession(unittest.TestCase):
    def test_a_mark_made_before_the_first_message_reaches_the_row(self):
        s = _session()
        s._mark_screened()
        self.assertTrue(s._screened)
        self.assertIsNone(s._session_id)
        s._remember_turn(Message("user", "what is on the screen"))
        self.assertIsNotNone(s._session_id)
        self.assertTrue(db().screened(s._session_id))

    def test_the_control_a_session_that_never_looked_makes_a_clean_row(self):
        s = _session()
        s._remember_turn(Message("user", "nothing to see"))
        self.assertIsNotNone(s._session_id)
        self.assertFalse(db().screened(s._session_id))

    def test_a_mark_on_a_conversation_with_a_row_is_written_at_once(self):
        s = _session()
        s._remember_turn(Message("user", "first"))
        self.assertFalse(db().screened(s._session_id))
        s._mark_screened()
        self.assertTrue(db().screened(s._session_id))

    def test_a_write_that_fails_leaves_the_mark_standing_in_this_process(
        self,
    ):
        s = _session()
        s._remember_turn(Message("user", "first"))
        with mock.patch.object(
            db_mod.Database, "mark_screened", side_effect=OSError("disk full")
        ):
            s._mark_screened()  # does not raise
        self.assertTrue(s._screened)

    def test_a_row_write_that_fails_does_not_cost_the_message(self):
        """The mark's own write fails while the row is created: the row still
        exists and the flag still stands."""
        s = _session()
        s._mark_screened()
        with mock.patch.object(
            db_mod.Database, "mark_screened", side_effect=OSError("disk full")
        ):
            s._remember_turn(Message("user", "first"))
        self.assertIsNotNone(s._session_id)
        self.assertTrue(s._screened)
        self.assertEqual(len(db().load_messages(s._session_id)), 1)

    def test_every_session_starts_unmarked(self):
        src = _function_src(Session, "__init__")
        self.assertTrue("self._screened = False" in src)

    def test_hosted_is_anything_but_the_server_this_program_runs(self):
        s = _session()
        s.remote = None
        self.assertFalse(s._hosted())
        s.remote = object()
        self.assertTrue(s._hosted())


def _function_src(cls, name: str) -> str:
    import inspect

    return inspect.getsource(getattr(cls, name))


class _Flaky:
    """`Database.mark_screened` failing its first `n` calls, then real; records
    every call, and every message stored, in one log."""

    def __init__(self, test: unittest.TestCase, n: int):
        self.n, self.log = n, []
        # On the object `db()` hands out, not on its class
        d = db()
        real_mark, real_add = d.mark_screened, d.add_message

        def mark(sid):
            self.log.append("mark")
            if self.n > 0:
                self.n -= 1
                raise OSError("disk full")
            return real_mark(sid)

        def add(*a, **k):
            self.log.append("add")
            return real_add(*a, **k)

        for name, fn in (("mark_screened", mark), ("add_message", add)):
            p = mock.patch.object(d, name, fn)
            p.start()
            test.addCleanup(p.stop)


class TheMarkReachesTheRow(unittest.TestCase):
    """A mark whose write failed is written again before the next message is
    stored, until one write lands; the flag alone is not enough, since after
    /new or an exit `/resume` reads the ROW."""

    def test_a_failed_write_is_retried_until_it_lands(self):
        s = _session()
        s._remember_turn(Message("user", "first"))
        sid = s._session_id
        flaky = _Flaky(self, 2)
        s._mark_screened()  # fails: the first
        self.assertTrue(s._screened)
        self.assertFalse(db().screened(sid))
        s._remember_turn(Message("assistant", "second"))  # fails again
        self.assertFalse(db().screened(sid))
        self.assertEqual(len(db().load_messages(sid)), 2, "message lost")
        s._remember_turn(Message("user", "third"))  # lands
        self.assertTrue(db().screened(sid))
        self.assertEqual(len(db().load_messages(sid)), 3)
        # Before the message, so the row never holds the text unmarked
        # for longer than a failed write makes it.
        self.assertEqual(flaky.log[-2:], ["mark", "add"])

    def test_a_failed_write_at_row_creation_lands_on_the_next_turn(self):
        s = _session()
        s._mark_screened()  # no row yet: nothing to write
        flaky = _Flaky(self, 1)
        s._remember_turn(Message("user", "first"))
        sid = s._session_id
        self.assertIsNotNone(sid)
        self.assertFalse(db().screened(sid))
        self.assertEqual(len(db().load_messages(sid)), 1)
        s._remember_turn(Message("assistant", "second"))
        self.assertTrue(db().screened(sid))
        self.assertEqual(flaky.log, ["mark", "add", "mark", "add"])

    def test_once_on_the_row_it_is_not_written_again(self):
        s = _session()
        s._remember_turn(Message("user", "first"))
        flaky = _Flaky(self, 0)
        s._mark_screened()
        for text in ("a", "b", "c"):
            s._remember_turn(Message("user", text))
        self.assertEqual(flaky.log.count("mark"), 1)

    def test_the_control_an_unmarked_conversation_never_marks(self):
        """No new database call on the path of a conversation that never
        touched a screen."""
        s = _session()
        flaky = _Flaky(self, 0)
        for text in ("a", "b", "c"):
            s._remember_turn(Message("user", text))
        self.assertNotIn("mark", flaky.log)
        self.assertEqual(flaky.log.count("add"), 3)

    def test_a_loaded_marked_row_already_carries_it(self):
        """Resume and attach of a marked row start with the mark on the row;
        /new starts with none."""
        from yvsai.commands.session import cmd_resume, reset_for_new
        from yvsai.core import shared

        _quiet(self)
        sid = _a_row("loaded, marked")
        db().mark_screened(sid)
        app = _App()
        cmd_resume(app, f"#{sid}")
        self.assertTrue(app._screened_on_row)
        reset_for_new(app)
        self.assertFalse(app._screened_on_row)
        self.addCleanup(shared.set_current, shared.current())
        shared.set_current(sid)
        repl = SimpleNamespace(history=[])
        shared.attach(repl)
        self.assertTrue(repl._screened_on_row)


def _unreadable(test: unittest.TestCase):
    """`Database.screened` raising until the returned function is called (or
    the test ends)."""
    p = mock.patch.object(
        db_mod.Database, "screened", side_effect=OSError("database locked")
    )
    p.start()
    live = [True]

    def lift():
        if live[0]:
            live[0] = False
            p.stop()

    test.addCleanup(lift)
    return lift


class _LiveApp(_App):
    """The command stub with the session's own row writing, so a message stored
    after a resume goes through `_remember_turn`."""

    _remember_turn = Session._remember_turn
    _put_mark_on_row = Session._put_mark_on_row


class AnUnreadableRowCountsAsMarked(unittest.TestCase):
    """The three doors that read a row's mark take a failed read as marked: the
    other answer sends a private screen's text on unasked."""

    def setUp(self):
        _quiet(self)
        from yvsai.core import shared

        self.shared = shared
        self.addCleanup(shared.set_current, shared.current())

    def test_resume(self):
        from yvsai.commands.session import cmd_resume

        sid = _a_row("resumed, unreadable")
        lift = _unreadable(self)
        app = _LiveApp()
        cmd_resume(app, f"#{sid}")
        self.assertEqual(app._session_id, sid)
        self.assertTrue(app._screened)
        # An ASSUMED mark is not on the row, so it is written by the
        # next message
        self.assertFalse(app._screened_on_row)
        lift()
        app._remember_turn(Message("user", "after the resume"))
        self.assertTrue(db().screened(sid))

    def test_sync(self):
        sid = _a_row("synced, unreadable")
        repl = SimpleNamespace(_session_id=sid, history=[], _screened=False)
        self.shared.sync(repl)
        db().add_message(sid, db().next_seq(sid), "user", "from the phone")
        _unreadable(self)
        self.assertEqual(self.shared.sync(repl), 3)
        self.assertTrue(repl._screened)

    def test_attach(self):
        sid = _a_row("attached, unreadable")
        self.shared.set_current(sid)
        lift = _unreadable(self)
        repl = _session()
        self.assertTrue(self.shared.attach(repl))
        self.assertTrue(repl._screened)
        self.assertFalse(repl._screened_on_row)
        lift()
        repl._remember_turn(Message("user", "after the attach"))
        self.assertTrue(db().screened(sid))


class TheFlagDescribesTheLiveRow(unittest.TestCase):
    """Follow-ups from the second review: each a way the mark could be lost for
    good."""

    def setUp(self):
        _quiet(self)
        from yvsai.core import shared

        self.shared = shared
        self.addCleanup(shared.set_current, shared.current())

    def test_a_resume_that_fails_part_way_leaves_the_old_rows_flag(self):
        """Between the history and `_session_id = sid` the live row is still
        the OLD one; a mark counted as on the row there would leave the old row
        receiving text and never marked."""
        from yvsai.commands.session import cmd_resume
        from yvsai.store import settings as S

        old = _a_row("the old one, clean")
        new = _a_row("the new one, marked")
        db().mark_screened(new)
        app = _App(sid=old)
        with mock.patch.object(
            S, "resumable", side_effect=RuntimeError("part way")
        ):
            with self.assertRaises(RuntimeError):
                cmd_resume(app, f"#{new}")
        self.assertEqual(app._session_id, old)
        self.assertFalse(getattr(app, "_screened_on_row", False))

    def test_a_failed_mark_write_is_traced_once(self):
        from yvsai.core import trace

        rows = []
        p = mock.patch.object(
            trace, "event", lambda kind, **f: rows.append((kind, f))
        )
        p.start()
        self.addCleanup(p.stop)
        s = _session()
        s._remember_turn(Message("user", "first"))
        _Flaky(self, 2)
        s._mark_screened()
        s._remember_turn(Message("user", "second"))
        failed = [r for r in rows if r[0] == "screen_mark_failed"]
        self.assertEqual(len(failed), 1, rows)
        self.assertEqual(failed[0][1]["session"], s._session_id)

    def test_a_mark_that_raises_never_costs_the_message(self):
        """`_put_mark_on_row` catches a failed write; anything ELSE it raised
        reached `_remember_turn`'s broad `except` with the message still
        unstored."""
        from yvsai.core import trace

        rows = []
        p = mock.patch.object(
            trace, "event", lambda kind, **f: rows.append((kind, f))
        )
        p.start()
        self.addCleanup(p.stop)
        s = _session()
        s._remember_turn(Message("user", "first"))
        sid = s._session_id

        def broken():
            raise AttributeError("no such thing")

        s._put_mark_on_row = broken
        s._remember_turn(Message("user", "second"))
        s._remember_turn(Message("user", "third"))
        stored = [m["content"] for m in db().load_messages(sid)]
        self.assertEqual(stored, ["first", "second", "third"])
        failed = [r for r in rows if r[0] == "screen_mark_failed"]
        self.assertEqual(len(failed), 1, rows)
        self.assertEqual(failed[0][1]["session"], sid)

    def test_reattaching_the_same_conversation_never_lowers_the_mark(self):
        s = _session()
        s._remember_turn(Message("user", "first"))
        sid = s._session_id
        # Marked here; the write failed, so the row is not.
        s._screened, s._screened_on_row = True, False
        self.shared.set_current(sid)
        self.assertTrue(self.shared.attach(s))
        self.assertEqual(s._session_id, sid)
        self.assertTrue(s._screened)
        self.assertFalse(s._screened_on_row)
        s._remember_turn(Message("user", "second"))
        self.assertTrue(db().screened(sid))


# -- the doors ---------------------------------------------------------------


class TheDoors(unittest.TestCase):
    """Every place a conversation is copied into a new row, or a stored one
    becomes the live one."""

    def setUp(self):
        _quiet(self)

    def test_resume_carries_the_mark_into_the_live_session_and_new_drops_it(
        self,
    ):
        from yvsai.commands.session import cmd_new, cmd_resume

        sid = _a_row("a marked conversation")
        db().mark_screened(sid)
        app = _App()
        cmd_resume(app, f"#{sid}")
        self.assertEqual(app._session_id, sid)
        self.assertTrue(app._screened)
        cmd_new(app)
        self.assertFalse(app._screened)
        self.assertIsNone(app._session_id)
        # The row itself keeps it: /new starts a new conversation, it
        # does not clean the old one.
        self.assertTrue(db().screened(sid))

    def test_resuming_a_clean_conversation_from_a_marked_one(self):
        """The live mark goes with the autosave of the conversation being left,
        and the one arriving brings its own."""
        from yvsai.commands.session import cmd_resume

        clean = _a_row("a clean conversation")
        app = _App(_unsaved("left behind, marked"), screened=True)
        cmd_resume(app, f"#{clean}")
        self.assertFalse(app._screened)
        left = _newest_titled("left behind, marked")
        self.assertTrue(db().screened(left))

    def test_a_marked_conversation_autosaved_by_new_is_a_marked_row(self):
        from yvsai.commands.session import cmd_new, cmd_resume

        app = _App(_unsaved("autosaved and marked"), screened=True)
        cmd_new(app)
        sid = _newest_titled("autosaved and marked")
        self.assertTrue(db().screened(sid))
        again = _App()
        cmd_resume(again, f"#{sid}")
        self.assertTrue(again._screened)

    def test_the_control_an_unmarked_one_stays_unmarked(self):
        from yvsai.commands.session import cmd_new, cmd_resume

        app = _App(_unsaved("autosaved and clean"), screened=False)
        cmd_new(app)
        sid = _newest_titled("autosaved and clean")
        self.assertFalse(db().screened(sid))
        again = _App()
        cmd_resume(again, f"#{sid}")
        self.assertFalse(again._screened)

    def test_save_with_no_row_copies_the_mark(self):
        from yvsai.commands.session import cmd_save

        app = _App(_unsaved("saved by name"), screened=True)
        cmd_save(app, "a marked save")
        self.assertTrue(db().screened(_newest_titled("a marked save")))

    def test_save_conversation_and_autosave_mark_only_when_told(self):
        a = store.save_conversation(
            "copy-a", _unsaved("a"), {}, "", screened=False
        )
        b = store.save_conversation(
            "copy-b", _unsaved("b"), {}, "", screened=True
        )
        self.assertFalse(db().screened(a))
        self.assertTrue(db().screened(b))
        store.autosave(_unsaved("autosave marked"), {}, "", screened=True)
        self.assertTrue(db().screened(_newest_titled("autosave marked")))

    def test_the_overflow_cards_new_drops_it_too(self):
        """`/new` offered by the overflow card resets through the same
        function, not through the command."""
        from yvsai.commands.session import reset_for_new

        app = SimpleNamespace(
            history=[],
            transcript=SimpleNamespace(clear=lambda: None),
            screen=None,
            _session_id=None,
            _screened=True,
        )
        reset_for_new(app)
        self.assertFalse(app._screened)


class TheSharedConversation(unittest.TestCase):
    """The phone and the terminal in one conversation (`core/shared.py`)."""

    def setUp(self):
        from yvsai.core import shared

        self.shared = shared
        before = shared.current()
        self.addCleanup(shared.set_current, before)

    def test_attaching_a_marked_row_makes_the_live_session_marked(self):
        for marked in (True, False):
            with self.subTest(marked=marked):
                sid = _a_row(f"attached, marked={marked}")
                if marked:
                    db().mark_screened(sid)
                self.shared.set_current(sid)
                repl = SimpleNamespace(history=[], _screened=not marked)
                self.assertTrue(self.shared.attach(repl))
                self.assertEqual(repl._session_id, sid)
                self.assertIs(repl._screened, marked)

    def test_a_mark_made_by_the_other_process_reaches_this_one(self):
        sid = _a_row("shared, marked over there")
        repl = SimpleNamespace(_session_id=sid, history=[], _screened=False)
        self.shared.sync(repl)  # the first look records the watermark
        db().mark_screened(sid)
        db().add_message(sid, db().next_seq(sid), "user", "from the phone")
        self.assertEqual(self.shared.sync(repl), 3)
        self.assertTrue(repl._screened)

    def test_the_control_sync_of_an_unmarked_row_never_lowers_the_mark(self):
        sid = _a_row("shared, clean over there")
        repl = SimpleNamespace(_session_id=sid, history=[], _screened=True)
        self.shared.sync(repl)
        db().add_message(sid, db().next_seq(sid), "user", "from the phone")
        self.assertEqual(self.shared.sync(repl), 3)
        self.assertTrue(repl._screened)


def _newest_titled(title: str) -> int:
    rows = [
        r
        for r in db()
        ._conn()
        .execute("SELECT id, title FROM sessions ORDER BY id DESC")
        if r["title"] == title
    ]
    assert rows, f"no row titled {title!r}"
    return int(rows[0]["id"])


# -- the pins ----------------------------------------------------------------


def _calls(attr: str) -> list[tuple[str, str]]:
    out = []

    def walk(node, rel: str, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            here = fn
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = child.name
            if isinstance(child, ast.Call):
                fun = child.func
                name = (
                    fun.attr
                    if isinstance(fun, ast.Attribute)
                    else getattr(fun, "id", None)
                )
                if name == attr:
                    out.append((rel, here))
            walk(child, rel, here)

    for f in sorted(SRC.rglob("*.py")):
        walk(ast.parse(f.read_text()), str(f.relative_to(SRC)), "<module>")
    return sorted(out)


def _assigned(attr: str) -> list[tuple[str, str]]:
    """(file, enclosing function) once for EVERY assignment to `x.attr` under
    src/yvsai read from the syntax tree, walking tuple and list targets and
    counting `setattr(x, "attr", ...)`."""
    out = []

    def targets(node) -> list:
        if isinstance(node, ast.Assign):
            return list(node.targets)
        if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            return [node.target]
        return []

    def leaves(t) -> list:
        if isinstance(t, (ast.Tuple, ast.List)):
            return [x for e in t.elts for x in leaves(e)]
        if isinstance(t, ast.Starred):
            return leaves(t.value)
        return [t]

    def walk(node, rel: str, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            here = fn
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = child.name
            for t in targets(child):
                for leaf in leaves(t):
                    if isinstance(leaf, ast.Attribute) and leaf.attr == attr:
                        out.append((rel, here))
            if (
                isinstance(child, ast.Call)
                and getattr(child.func, "id", None) == "setattr"
                and len(child.args) >= 2
                and isinstance(child.args[1], ast.Constant)
                and child.args[1].value == attr
            ):
                out.append((rel, here))
            walk(child, rel, here)

    for f in sorted(SRC.rglob("*.py")):
        walk(ast.parse(f.read_text()), str(f.relative_to(SRC)), "<module>")
    return sorted(out)


class ThePins(unittest.TestCase):
    def test_one_function_loads_a_stored_conversation_and_one_command_calls_it(
        self,
    ):
        hits = subprocess.run(
            ["grep", "-rln", "load_conversation(", "src/yvsai"],
            capture_output=True,
            text=True,
            cwd=ROOT,
        ).stdout.split()
        self.assertEqual(
            sorted(hits),
            ["src/yvsai/commands/session.py", "src/yvsai/store/settings.py"],
        )
        self.assertEqual(
            _calls("load_conversation"),
            [("commands/session.py", "cmd_resume")],
        )

    def test_every_new_row_is_made_at_a_known_door(self):
        """A fourth way to make a row would make copies nobody marks."""
        inserts = [
            f"{f.relative_to(SRC)}"
            for f in sorted(SRC.rglob("*.py"))
            for line in f.read_text().splitlines()
            if re.search(r"INTO\s+sessions\b", line)
        ]
        self.assertEqual(inserts, ["store/db.py"])
        self.assertEqual(
            _calls("new_session"),
            sorted(
                [
                    ("core/session.py", "_remember_turn"),
                    ("store/settings.py", "save_conversation"),
                    ("store/settings.py", "import_legacy_conversations"),
                ]
            ),
        )

    def test_every_copy_is_told_the_live_mark(self):
        """Every caller under src that copies a conversation into a new row
        passes the live mark by name; one that forgets copies it clean."""
        import inspect

        for fn in (store.save_conversation, store.autosave):
            p = inspect.signature(fn).parameters["screened"]
            self.assertIs(p.kind, p.KEYWORD_ONLY, fn.__name__)
            self.assertIs(p.default, p.empty, fn.__name__)
        copies = []
        for f in sorted(SRC.rglob("*.py")):
            for n in ast.walk(ast.parse(f.read_text())):
                if isinstance(n, ast.Call) and getattr(
                    n.func, "attr", getattr(n.func, "id", None)
                ) in ("autosave", "save_conversation"):
                    copies.append((str(f.relative_to(SRC)), n))
        self.assertEqual(
            sorted(f for f, _ in copies),
            ["commands/session.py"] * 3 + ["store/settings.py"],
        )
        for f, call in copies:
            kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
            self.assertIn("screened", kw, f"{f}: {ast.unparse(call)}")
            if f == "commands/session.py":
                self.assertIn("_screened", kw["screened"])

    def test_nothing_clears_the_mark_but_a_different_conversation(self):
        """Compaction and /rewind keep the row and so keep the flag: a summary
        of screen text is still screen text."""
        self.assertEqual(
            _assigned("_screened"),
            sorted(
                [
                    # the row's mark, and the unreadable
                    # row's
                    ("commands/session.py", "cmd_resume"),
                    ("commands/session.py", "cmd_resume"),
                    ("commands/session.py", "reset_for_new"),
                    ("core/session.py", "__init__"),
                    ("core/session.py", "_mark_screened"),
                    ("core/shared.py", "attach"),
                    ("core/shared.py", "attach"),
                    ("core/shared.py", "sync"),
                ]
            ),
        )

    def test_whether_the_mark_is_on_the_row_is_set_at_known_places(self):
        """`_screened_on_row` true with the row unmarked is a mark that is
        never written; every place that sets it is listed, once."""
        self.assertEqual(
            _assigned("_screened_on_row"),
            sorted(
                [
                    ("commands/session.py", "cmd_resume"),
                    ("commands/session.py", "reset_for_new"),
                    ("core/session.py", "__init__"),
                    ("core/session.py", "_put_mark_on_row"),
                    ("core/shared.py", "attach"),
                    ("core/shared.py", "sync"),
                ]
            ),
        )

    def test_every_way_a_row_becomes_live_is_known(self):
        """Each place that points the live conversation at a row also sets its
        mark; a new one would load a marked row unmarked."""
        # The property behind `_session_id` on the Repl
        self.assertEqual(
            _assigned("_session_row"), [("app.py", "_session_id")]
        )
        self.assertEqual(
            _assigned("_session_id"),
            sorted(
                [
                    ("commands/session.py", "cmd_resume"),
                    ("commands/session.py", "reset_for_new"),
                    ("core/session.py", "__init__"),
                    ("core/session.py", "_remember_turn"),
                    ("core/shared.py", "attach"),
                ]
            ),
        )

    def test_the_repl_wires_the_mark_hook(self):
        src = (SRC / "app.py").read_text()
        at = src.index("_ScreenTool.picture_hook = self._screen_picture")
        self.assertIn(
            "_ScreenTool.mark_hook = self._mark_screened",
            src[at - 400 : at + 600],
        )


# -- the tool ----------------------------------------------------------------


class _Reads:
    """A stand-in screen that records the moment it is read."""

    def __init__(self, log: list):
        self.log = log
        self.alive = True
        self.started_once = True
        self.display = self

    def windows(self):
        self.log.append("read")
        raise AssertionError("the screen was read")


class TheTool(unittest.TestCase):
    """The order inside a look, against a stand-in: no screen needed to know
    what is asked before what."""

    def setUp(self):
        _restore_hooks(self)
        self.log: list = []
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        p1 = mock.patch.object(backend, "is_local", return_value=True)
        p2 = mock.patch.object(consent, "refusal", return_value=None)
        p3 = mock.patch.object(private, "_current", _Reads(self.log))
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def protected(self, answer: bool):
        def asked():
            self.log.append("protected")
            return answer

        p = mock.patch.object(consent, "protected", asked)
        p.start()
        self.addCleanup(p.stop)

    def test_no_hook_no_look(self):
        """A tool registered somewhere that forgot the hook is loud, not
        unmarked: refused, and the screen is never read."""
        self.protected(True)
        _ScreenTool.mark_hook = None
        out = ScreenLook().run()
        self.assertEqual(
            out,
            "BLOCKED: this session cannot record that it looked at a "
            "screen that is not fully fenced.",
        )
        self.assertNotIn("read", self.log)

    def test_protected_is_asked_then_marked_then_the_screen_is_read(self):
        self.protected(True)
        _ScreenTool.mark_hook = staticmethod(lambda: self.log.append("mark"))
        with self.assertRaises(AssertionError):
            ScreenLook().run()
        self.assertEqual(self.log, ["protected", "mark", "read"])

    def test_a_mark_that_fails_is_never_followed_by_a_read(self):
        self.protected(True)

        def boom():
            raise OSError("cannot mark")

        _ScreenTool.mark_hook = staticmethod(boom)
        with self.assertRaises(OSError):
            ScreenLook().run()
        self.assertNotIn("read", self.log)

    def test_the_control_a_fenced_screen_is_read_unmarked_and_needs_no_hook(
        self,
    ):
        self.protected(False)
        _ScreenTool.mark_hook = None
        with self.assertRaises(AssertionError):
            ScreenLook().run()
        self.assertEqual(self.log, ["protected", "read"])

    def test_mark_is_ready_for_the_act(self):
        """`_mark` lives on the shared base, for `screen_act` to call."""
        calls = []
        _ScreenTool.mark_hook = staticmethod(lambda: calls.append(1))
        _ScreenTool._mark(ScreenLook())
        self.assertEqual(calls, [1])


# -- a live screen -----------------------------------------------------------


class _Live(unittest.TestCase):
    """A real screen in one state, installed as the process's one screen,
    stopped however the test ends, and checked for leftovers by session id with
    a mark taken before it started."""

    STATE = ""

    def setUp(self):
        screenrig.need("Xvfb", "dbus-daemon")
        if self.STATE not in screenrig.buildable():
            self.skipTest(f"this machine cannot build a {self.STATE} screen")
        _restore_hooks(self)
        _ScreenTool.hosted_hook = staticmethod(lambda: False)
        _ScreenTool.picture_hook = staticmethod(
            lambda p, k: f"read image {Path(p).name}"
        )
        cm = screenrig.force(self.STATE)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        p = mock.patch.object(backend, "is_local", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.s = private.Private()
        p = mock.patch.object(private, "_current", self.s)
        p.start()
        self.addCleanup(p.stop)
        self.marks: list = []
        self.sid = None
        _ScreenTool.mark_hook = staticmethod(lambda: self.marks.append(1))

    def start(self) -> private.Private:
        s = self.s
        since = screenrig.boot_ticks()
        run = paths.screen_run_dir()
        # Last registered runs first: the stop, then the checks.
        self.addCleanup(self.assert_nothing_left, run, since)
        self.addCleanup(s.stop)
        s.start()
        self.sid = s._proc.pid  # its own session: start_new_session
        return s

    def assert_nothing_left(self, run, since):
        # A start that raised has no supervisor to ask about, and must
        # not bury its own error under an AttributeError here.
        if self.sid is not None:
            sids = [self.sid]
            gone = screenrig.wait_for(
                lambda: not screenrig.in_sessions(sids, since=since),
                timeout=3,
            )
            left = screenrig.end_sessions(sids, since=since)
            self.assertTrue(gone, f"left running in its session: {left}")
        # Inside a namespace a program may be in a session of its own;
        # anything naming the run directory is this test's. Read, never
        # signalled by name.
        self.assertTrue(
            screenrig.wait_for(
                lambda: not screenrig.processes_naming(run), timeout=3
            ),
            f"left running: {screenrig.processes_naming(run)}",
        )


class AFencedScreen(_Live):
    STATE = "fenced"

    def test_a_look_at_a_fenced_screen_marks_nothing(self):
        self.start()
        out = ScreenLook().run()
        self.assertFalse(out.startswith(("BLOCKED", "error")), out)
        self.assertEqual(self.marks, [])
        # And needs no hook: a fenced look is not refused for the want
        # of a mark it would never make.
        _ScreenTool.mark_hook = None
        out = ScreenLook().run()
        self.assertFalse(out.startswith(("BLOCKED", "error")), out)


class AnUnsealedScreen(_Live):
    STATE = "unsealed"

    def test_a_look_at_an_unprotected_screen_marks_the_conversation(self):
        # `refusal` wants the card in this state, which is the user's
        # to answer and is pinned in `test_screen_command`
        p = mock.patch.object(consent, "refusal", return_value=None)
        p.start()
        self.addCleanup(p.stop)
        self.start()
        self.assertTrue(consent.protected())
        out = ScreenLook().run()
        self.assertFalse(out.startswith(("BLOCKED", "error")), out)
        self.assertEqual(self.marks, [1])
        s = _session()
        _ScreenTool.mark_hook = s._mark_screened
        ScreenLook().run()
        self.assertTrue(s._screened)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
