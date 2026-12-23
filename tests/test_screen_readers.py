"""Another conversation reading a marked one."""

from __future__ import annotations

import ast
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from tests import replhooks
from tests import sandbox_home
from yvsai import paths
from yvsai.core.dream import read, run, state
from yvsai.core import provenance as P
from yvsai.core.screen import consent
from yvsai.store import db as dbmod
from yvsai.store.memory_pages import Memory
from yvsai.tools import recall as R

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "yvsai"

SECRET = "hunter2-off-the-screen"
# "Hold text that may have come from", never "looked at"
LEFT_ONE = (
    "1 conversation left out: they hold text that may have come from an "
    "unfenced screen, and this conversation is with a hosted model."
)
LEFT_UNRECORDED = (
    "1 conversation left out: they hold text that may have come from an "
    "unfenced screen, and this session cannot record that it read them."
)
BLOCKED_ONE = "BLOCKED: " + LEFT_ONE
BLOCKED_UNRECORDED = "BLOCKED: " + LEFT_UNRECORDED


class _App:
    """Enough of a Repl for the pass, as test_dream_run builds it."""

    def __init__(self, mem, scope):
        import types

        self.pages_mem = mem
        self._scope = scope
        # A terminal's: the daily pass starts nowhere else (review I5).
        self.screen = types.SimpleNamespace(
            busy=False, invalidate=lambda: None
        )
        self.t = None
        self._dream_thread = None
        self.settings = {"dream": True, "dream_model": ""}

    def _schedule(self, fn):
        fn()

    def effective_ctx(self):
        return 32768

    def _reviewer_client(self, want):
        return None, None, None


# Past the pass's four-hour wait for a conversation to go quiet.
LATER = 5 * 3600


def _age(db, *sids):
    with db._conn():
        for sid in sids:
            db._conn().execute(
                "UPDATE sessions SET updated=? WHERE id=?",
                (time.time() - LATER, sid),
            )


def _owed(raw, held, state_=None):
    owed, _ = read.owed(raw, state_ or {}, time.time(), held=held, retry=False)
    return owed


def _work(sid, title, frm, to):
    return read.Owed(sid, title, frm, to, time.time() - LATER, "m")


class _Home(unittest.TestCase):
    """A throwaway home and a database of its own for each test."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-readers-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        dbmod._db = None
        self.addCleanup(setattr, dbmod, "_db", None)
        self.db = dbmod.db()

    def _convo(self, scope, title, said, mark=False, uid=""):
        sid = self.db.new_session(model="m", scope=scope, uuid=uid)
        self.db.set_title(sid, title)
        self.db.add_message(sid, 0, "user", P.user_message(said))
        self.db.add_message(sid, 1, "assistant", f"noted: {said}")
        if mark:
            self.db.mark_screened(sid)
        return sid


class TheNightlyPass(_Home):
    """The pass skips a marked session whatever model is in use."""

    def setUp(self):
        super().setUp()
        self.raw = "github.com/someone/screened"
        self.scope = paths._safe_scope(self.raw)
        self.mem = Memory(
            global_dir=self.home / "g",
            project_dir=self.home / "p",
            index_path=self.home / "index.db",
            scope=self.raw,
        )
        self.addCleanup(self.mem.close)
        self.marked = self._convo(
            self.scope, "bank", f"the password is {SECRET}", mark=True
        )
        self.plain = self._convo(
            self.scope, "parser", "the parser recompiles its regex"
        )
        _age(self.db, self.marked, self.plain)
        self.asked: list[str] = []
        self.traced: list[tuple[str, dict]] = []
        real = run.trace.event
        run.trace.event = lambda k, **f: self.traced.append((k, f))
        self.addCleanup(setattr, run.trace, "event", real)

    def _ask(self, system, user):
        if system == read.reader_system():
            self.asked.append(user)
        return '{"op": "none"}', "stop"

    def _run(self, work=None, by_hand=True, skipped=()):
        app = _App(self.mem, self.raw)
        if work is None:
            return run.run_pass(
                app,
                self.raw,
                self.mem,
                self._ask,
                by_hand=by_hand,
                send_local=True,
            )
        chosen = (work, list(skipped))
        with mock.patch.object(read, "owed", return_value=chosen):
            return run.run_pass(
                app,
                self.raw,
                self.mem,
                self._ask,
                by_hand=by_hand,
                send_local=True,
            )

    def _marks(self):
        return state.load(self.raw).get("read") or {}

    def test_the_nightly_pass_does_not_read_a_marked_session(self):
        owed = _owed(self.raw, frozenset())
        self.assertNotIn(self.marked, [o.session_id for o in owed])
        self._run(owed)
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn(SECRET, self.asked[0])
        self.assertNotIn(f"session {self.marked},", self.asked[0])

    def test_and_its_watermark_stays_where_it_was(self):
        state.save(
            self.raw,
            {"read": {str(self.marked): 1}, state.UNWRITTEN_CHECKED: True},
        )
        work = [
            _work(self.marked, "bank", 1, 2),
            _work(self.plain, "parser", 0, 2),
        ]
        self._run(work)
        self.assertNotIn(SECRET, self.asked[0])
        self.assertEqual(self._marks()[str(self.marked)], 1)
        self.assertEqual(self._marks()[str(self.plain)], 2)

    def test_an_unmarked_session_is_still_read(self):
        work = [_work(self.plain, "parser", 0, 2)]
        self.assertIn(
            self.plain,
            [o.session_id for o in _owed(self.raw, frozenset())],
        )
        self._run(work)
        self.assertIn("recompiles its regex", self.asked[0])
        self.assertEqual(self._marks()[str(self.plain)], 2)

    def test_one_marked_between_choosing_and_reading_is_not_read(self):
        work = _owed(self.raw, frozenset())
        self.db.mark_screened(self.plain)
        self._run(work)
        self.assertEqual(self.asked, [])
        self.assertNotIn(str(self.plain), self._marks())

    def test_one_marked_while_its_rows_are_read_keeps_its_mark(self):
        """The reader refuses a marked session by returning nothing, and
        "nothing to read" otherwise moves the mark: one marked after the pass's
        own check must not read as empty and be passed over."""
        work = _owed(self.raw, frozenset())
        real = read.material

        def mark_then_read(o):
            self.db.mark_screened(o.session_id)
            return real(o)

        with mock.patch.object(read, "material", mark_then_read):
            self._run(work)
        self.assertEqual(self.asked, [])
        self.assertNotIn(str(self.plain), self._marks())

    def test_the_reader_itself_refuses_a_marked_session(self):
        lines = read.material(_work(self.marked, "bank", 0, 2))
        self.assertEqual(lines, [])
        # Control: the same reader, a plain session, reads its words
        plain = read.material(_work(self.plain, "parser", 0, 2))
        self.assertIn("recompiles its regex", "\n".join(t for _, t in plain))

    def test_a_row_whose_mark_cannot_be_read_counts_as_marked(self):
        with mock.patch.object(
            type(self.db), "screened", side_effect=RuntimeError("locked")
        ):
            self.assertEqual(_owed(self.raw, frozenset()), [])
            self._run([_work(self.plain, "parser", 0, 2)])
        self.assertEqual(self.asked, [])

    def test_a_pass_left_with_nothing_asks_nothing_and_does_not_fail(self):
        self._run([_work(self.marked, "bank", 0, 2)])
        self.assertEqual(self.asked, [])
        st = state.load(self.raw)
        self.assertNotIn("retry_after", st)
        self.assertNotIn(str(self.marked), st.get("read") or {})

    def test_the_trace_row_counts_what_it_skipped(self):
        self._run(
            [
                _work(self.marked, "bank", 0, 2),
                _work(self.plain, "parser", 0, 2),
            ],
            skipped=[901, 902],
        )
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(rows[-1].get("skipped"), 3)
        self.assertEqual(rows[-1].get("read"), 1)

    def test_one_marked_while_read_is_counted_as_skipped(self):
        work = _owed(self.raw, frozenset())
        real = read.material

        def mark_then_read(o):
            self.db.mark_screened(o.session_id)
            return real(o)

        with mock.patch.object(read, "material", mark_then_read):
            self._run(work)
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(rows[-1].get("skipped"), 1)
        self.assertEqual(rows[-1].get("read"), 0)

    def test_the_times_for_a_source_line_ask_the_gate(self):
        """`_row_times` reads another conversation's rows; a marked one gives
        nothing, and the control gives its times."""
        self.assertEqual(run._row_times(self.marked), {})
        self.assertTrue(run._row_times(self.plain))

    def test_a_day_with_only_marked_sessions_is_traced_as_such(self):
        self.db.mark_screened(self.plain)
        state.save(self.raw, {"caught_up": True})
        app = _App(self.mem, self.raw)
        with mock.patch.object(run, "ask_for", lambda _app: self._ask):
            run.maybe_dream(app)
            app._dream_thread.join(10)
        self.assertEqual(self.asked, [])
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["skipped"], 2)
        self.assertEqual(rows[0]["read"], 0)
        self.assertEqual(rows[0]["acts"], 0)

    def _dream_by_hand(self):
        from yvsai.commands.memory import cmd_dream
        from yvsai.ui import render

        lines: list[str] = []
        for kind in ("info", "error", "warn"):
            orig = getattr(render, kind)
            setattr(
                render,
                kind,
                lambda text, _t=None, _k=kind: lines.append(f"{_k}: {text}"),
            )
            self.addCleanup(setattr, render, kind, orig)
        app = _App(self.mem, self.raw)
        with mock.patch.object(run, "ask_for", lambda _app: self._ask):
            cmd_dream(app)
            if app._dream_thread is not None:
                app._dream_thread.join(10)
        return lines

    def test_dream_by_hand_with_only_marked_sessions_says_so(self):
        self.db.mark_screened(self.plain)
        lines = self._dream_by_hand()
        self.assertFalse(any("folded in" in ln for ln in lines), lines)
        self.assertTrue(
            any("2 conversations left out" in ln for ln in lines), lines
        )
        self.assertEqual(self.asked, [])
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(rows[-1].get("skipped"), 2)

    def test_dream_by_hand_reads_the_rest_and_counts_the_skip(self):
        lines = self._dream_by_hand()
        self.assertTrue(
            any("1 conversation left out" in ln for ln in lines), lines
        )
        # A session marked by reading another is skipped too, and never
        # opened a screen: the line says what may be in it.
        left = next(ln for ln in lines if "left out" in ln)
        self.assertIn("hold text that may have come from", left)
        self.assertNotIn("looked at", left)
        self.assertEqual(len(self.asked), 1)
        self.assertNotIn(SECRET, self.asked[0])
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(rows[-1].get("skipped"), 1)
        self.assertEqual(rows[-1].get("read"), 1)

    def test_dream_by_hand_with_nothing_marked_says_what_it_said(self):
        """Control: the old line where nothing was left out."""
        self.db._conn().execute(
            "UPDATE sessions SET screened=0 WHERE id=?", (self.marked,)
        )
        state.save(
            self.raw,
            {
                "read": {str(self.plain): 2, str(self.marked): 2},
                state.UNWRITTEN_CHECKED: True,
            },
        )
        lines = self._dream_by_hand()
        self.assertTrue(any("folded in" in ln for ln in lines), lines)
        self.assertFalse(any("left out" in ln for ln in lines), lines)

    def test_an_unmarked_pass_traces_as_before(self):
        """Control: the field appears only when something was skipped."""
        self._run([_work(self.plain, "parser", 0, 2)])
        rows = [f for k, f in self.traced if k == "dream"]
        self.assertEqual(len(rows), 1)
        self.assertNotIn("skipped", rows[0])
        self.assertEqual(rows[0]["read"], 1)


class _Search(_Home):
    """`session_search` in a project with one marked conversation."""

    def setUp(self):
        super().setUp()
        self.scope = f"sr-{uuid.uuid4().hex[:8]}"
        real_here = R._here
        R._here = lambda: self.scope
        self.addCleanup(setattr, R, "_here", real_here)
        for name in (
            "rank",
            "query_vector",
            "mark_hook",
            "hosted_hook",
            "here_hook",
        ):
            self.addCleanup(
                setattr,
                R.SessionSearch,
                name,
                R.SessionSearch.__dict__.get(name),
            )
        self.addCleanup(setattr, consent, "shared", consent.shared)
        consent.shared = False
        prev = paths.current_session()
        self.addCleanup(paths.set_current_session, prev)
        paths.set_current_session("")
        self.marked = self._convo(
            self.scope, "bank login", f"the parser saw {SECRET}", mark=True
        )
        self.plain = self._convo(
            self.scope, "parser work", "the parser recompiles its regex"
        )
        self.marks: list[str] = []
        self.tool = R.SessionSearch()

    def _hooks(self, hosted, mark=True):
        R.SessionSearch.hosted_hook = staticmethod(lambda: hosted)
        R.SessionSearch.mark_hook = (
            staticmethod(lambda: self.marks.append("mark")) if mark else None
        )

    def assertLeftOut(self, out, n=1, reason="hosted"):
        self.assertNotIn(SECRET, out)
        self.assertNotIn("bank login", out)
        self.assertNotIn(f"#{self.marked}", out)
        self.assertTrue(out.endswith(R.left_out(n, reason)), out)
        self.assertEqual(self.marks, [])

    def _last(self, out):
        return out.splitlines()[-1]


class SessionSearchUnderAProvider(_Search):
    def test_session_search_under_a_provider_leaves_a_marked_one_out_and_says_so(
        self,
    ):
        self._hooks(hosted=True)
        out = self.tool.run(query="parser")
        self.assertLeftOut(out)
        self.assertIn("parser work", out)
        self.assertEqual(R.left_out(1), LEFT_ONE)

    def test_the_bare_listing_leaves_its_title_out_too(self):
        self._hooks(hosted=True)
        out = self.tool.run()
        self.assertLeftOut(out)
        self.assertIn("parser work", out)

    def test_a_drill_down_by_id_into_a_marked_one_is_refused_the_same_way(
        self,
    ):
        self._hooks(hosted=True)
        for args in (
            {},
            {"query": "parser"},
            {"around": 0},
        ):
            out = self.tool.run(session_id=self.marked, **args)
            self.assertEqual(out, BLOCKED_ONE, args)
        self.assertEqual(self.marks, [])

    def test_the_by_meaning_listing_leaves_it_out(self):
        self._hooks(hosted=True)
        R.SessionSearch.query_vector = staticmethod(lambda _t: [1.0])
        R.SessionSearch.rank = staticmethod(
            lambda _ns, _q, limit=10: [
                mock.Mock(slug=str(self.marked), score=0.9)
            ]
        )
        out = self.tool.run(query="nothing-says-this")
        self.assertLeftOut(out)

    def test_no_hook_at_all_says_it_cannot_record_not_hosted(self):
        """A child sets no hook."""
        R.SessionSearch.hosted_hook = None
        R.SessionSearch.mark_hook = None
        out = self.tool.run(query="parser")
        self.assertLeftOut(out, reason="unrecorded")
        self.assertEqual(self._last(out), LEFT_UNRECORDED)
        self.assertNotIn("hosted", out)

    def test_a_model_it_cannot_ask_about_is_not_called_hosted(self):
        R.SessionSearch.hosted_hook = None
        R.SessionSearch.mark_hook = staticmethod(lambda: None)
        out = self.tool.run(query="parser")
        self.assertNotIn(SECRET, out)
        self.assertNotIn("hosted model", out)
        self.assertIn("left out", self._last(out))

    def test_a_match_and_a_miss_end_in_the_same_line(self):
        """What a search says about marked sessions must not depend on the
        query, or N going 0 → 1 is a substring oracle over the very text the
        gate protects."""
        self._hooks(hosted=True)
        hit = self.tool.run(query=SECRET)
        miss = self.tool.run(query="zebra-nothing-says-this")
        self.assertEqual(self._last(hit), self._last(miss))
        self.assertEqual(self._last(hit), LEFT_ONE)
        self.assertEqual(
            hit.replace(SECRET, "Q"),
            miss.replace("zebra-nothing-says-this", "Q"),
        )

    def test_n_is_how_many_the_scope_holds_whatever_matched(self):
        self._hooks(hosted=True)
        self._convo(self.scope, "other", "nothing alike", mark=True)
        for args in ({"query": "parser"}, {"query": "nothing-at-all"}, {}):
            out = self.tool.run(**args)
            self.assertEqual(self._last(out), R.left_out(2), args)
        self.assertEqual(self.tool.run(session_id=self.marked), BLOCKED_ONE)

    def test_the_by_meaning_path_says_the_same_near_or_far(self):
        self._hooks(hosted=True)
        R.SessionSearch.query_vector = staticmethod(lambda _t: [1.0])
        for score in (0.9, 0.0):
            R.SessionSearch.rank = staticmethod(
                lambda _ns, _q, limit=10, s=score: [
                    mock.Mock(slug=str(self.marked), score=s)
                ]
            )
            out = self.tool.run(query="nothing-says-this")
            self.assertLeftOut(out)
            self.assertNotIn("by meaning", out)

    def test_a_marked_session_cannot_crowd_out_an_unmarked_candidate(self):
        """Left out before matching: a crowd of marked candidates taking the
        slots would itself say something about their text."""
        self._hooks(hosted=True)
        # Newest first, so the marked one would take the one slot.
        self.db.add_message(self.marked, 2, "user", P.user_message("parser"))
        with mock.patch.object(R, "CANDIDATES", 1):
            out = self.tool.run(query="parser")
        self.assertIn("parser work", out)

    def test_a_scope_with_no_marked_session_has_no_line(self):
        """Control."""
        self.scope = f"clean-{uuid.uuid4().hex[:8]}"
        self._convo(self.scope, "clean work", "the parser is fine")
        self._hooks(hosted=True)
        for args in ({"query": "parser"}, {"query": "nothing"}, {}):
            self.assertNotIn("left out", self.tool.run(**args), args)

    def test_a_view_of_the_line_alone_is_not_an_error(self):
        self._hooks(hosted=True)
        args = {"session_id": self.marked}
        out = self.tool.run(**args)
        view = self.tool.view(args, out)
        self.assertEqual(view["summary"], "left out")


class SessionSearchWhereItMayRead(_Search):
    def test_reading_a_marked_one_with_the_local_server_marks_this_conversation(
        self,
    ):
        self._hooks(hosted=False)
        out = self.tool.run(query="parser")
        self.assertIn(SECRET, out)
        self.assertEqual(self.marks, ["mark"])
        self.assertNotIn("left out", out)

    def test_the_mark_is_made_before_a_drill_down_reads(self):
        order: list[str] = []
        R.SessionSearch.hosted_hook = staticmethod(lambda: False)
        R.SessionSearch.mark_hook = staticmethod(lambda: order.append("mark"))
        real = type(self.db).record_rows

        def reading(db_self, sid):
            order.append(f"read {sid}")
            return real(db_self, sid)

        with mock.patch.object(type(self.db), "record_rows", reading):
            out = self.tool.run(session_id=self.marked)
        self.assertIn(SECRET, out)
        self.assertEqual(order[0], "mark")

    def test_an_agreement_lets_a_hosted_one_read_and_still_marks(self):
        self._hooks(hosted=True)
        consent.shared = True
        out = self.tool.run(query="parser")
        self.assertIn(SECRET, out)
        self.assertEqual(self.marks, ["mark"])

    def test_with_no_mark_hook_it_is_not_read(self):
        """No hook, no look: a tool that cannot record the mark must not hand
        over the text."""
        self._hooks(hosted=False, mark=False)
        out = self.tool.run(query="parser")
        self.assertLeftOut(out, reason="unrecorded")
        self.assertEqual(
            self.tool.run(session_id=self.marked), BLOCKED_UNRECORDED
        )

    def test_a_mark_that_fails_hands_nothing_over(self):
        def broken():
            raise RuntimeError("disk full")

        R.SessionSearch.hosted_hook = staticmethod(lambda: False)
        R.SessionSearch.mark_hook = staticmethod(broken)
        for args in ({"query": "parser"}, {"session_id": self.marked}):
            out = self.tool.run(**args)
            self.assertNotIn(SECRET, out)
            self.assertNotIn("bank login", out)
            self.assertTrue(out.endswith(LEFT_UNRECORDED), out)
            self.assertEqual(
                out.startswith("BLOCKED: "), "session_id" in args, out
            )

    def test_an_unmarked_hit_changes_nothing(self):
        """Control: where it may read, a hit on an unmarked session marks
        nobody and says nothing about marked ones; a marked hit marks."""
        self._hooks(hosted=False)
        before = self.tool.run(query="recompiles")
        self.assertIn("parser work", before)
        self.assertNotIn("left out", before)
        self.assertEqual(self.marks, [])
        self.db.mark_screened(self.plain)
        self.assertIn("recompiles", self.tool.run(query="recompiles"))
        self.assertEqual(self.marks, ["mark"])

    def test_the_conversation_you_are_in_is_not_gated_by_its_own_mark(self):
        R.SessionSearch.here_hook = staticmethod(lambda: self.marked)
        self._hooks(hosted=True)
        out = self.tool.run()
        self.assertIn("bank login", out)
        self.assertIn("(the conversation you are in)", out)
        self.assertNotIn("left out", out)
        self.assertEqual(self.marks, [])


class SessionSearchFixRound1(_Search):
    def test_the_by_meaning_headroom_keeps_an_unmarked_row_at_the_boundary(
        self,
    ):
        """A marked session ranked above an unmarked one must not push it out
        at the MAX_SESSIONS boundary: whether an unmarked row shows would then
        say how near the marked ones are to the query."""
        self._hooks(hosted=True)
        third = self._convo(self.scope, "third work", "nothing alike")
        R.SessionSearch.query_vector = staticmethod(lambda _t: [1.0])

        def ranking(ids):
            def rank(_ns, _q, limit=10):
                hits = [mock.Mock(slug=str(i), score=0.9) for i in ids]
                return hits[:limit]

            return staticmethod(rank)

        with mock.patch.object(R, "MAX_SESSIONS", 2):
            R.SessionSearch.rank = ranking([self.plain, third])
            alone = self.tool.run(query="zebra-nothing-says-this")
            R.SessionSearch.rank = ranking([self.marked, self.plain, third])
            crowded = self.tool.run(query="zebra-nothing-says-this")
        self.assertIn("third work", alone)
        self.assertIn("third work", crowded)
        self.assertEqual(alone, crowded)
        self.assertNotIn(SECRET, crowded)

    def test_a_candidate_whose_mark_cannot_be_read_is_not_shown(self):
        """The query filters on the column; the re-check is what holds when the
        column cannot be asked of one row."""
        self._hooks(hosted=True)
        with mock.patch.object(
            type(self.db), "screened", side_effect=RuntimeError("locked")
        ):
            out = self.tool.run(query="recompiles")
        self.assertNotIn("parser work", out)
        self.assertNotIn("noted:", out)

    def test_a_drill_down_that_returns_no_text_marks_nothing(self):
        self._hooks(hosted=False)
        out = self.tool.run(session_id=self.marked, around="x")
        self.assertTrue(out.startswith("error:"), out)
        out = self.tool.run(session_id=self.marked, around=1, page="y")
        self.assertTrue(out.startswith("error:"), out)
        self.assertEqual(self.marks, [])

    def test_keep_stops_at_the_current_session(self):
        other = self._convo(
            self.scope,
            "other screen",
            "the parser saw a second secret",
            mark=True,
        )
        R.SessionSearch.here_hook = staticmethod(lambda: self.marked)
        self._hooks(hosted=True)
        out = self.tool.run(query="parser")
        self.assertIn("bank login", out)
        self.assertNotIn("other screen", out)
        self.assertNotIn("second secret", out)
        self.assertNotIn(f"#{other}", out)
        self.assertEqual(self._last(out), LEFT_ONE)
        self.assertEqual(self.marks, [])


class TheLiveConversation(_Search):
    """The conversation you are in is the row the session is on now, never the
    row the process's session directory first made."""

    def setUp(self):
        super().setUp()
        self.uid = uuid.uuid4().hex
        paths.set_current_session(self.uid)
        # The process's first conversation, which looked at a screen.
        self.first = self._convo(
            self.scope,
            "screen errand",
            f"the form showed {SECRET}",
            mark=True,
            uid=self.uid,
        )
        # The conversation after `/new`: same directory, a row of its
        # own.
        self.live = self._convo(
            self.scope, "after new", "the parser again", uid=self.uid
        )
        self.assertEqual(self.db.id_for_uuid(self.uid), self.first)
        R.SessionSearch.here_hook = staticmethod(lambda: self.live)

    def assertFirstLeftOut(self, out, n=2):
        # Two marked in the scope: `_Search`'s own and the first row
        # here.
        self.assertNotIn(SECRET, out)
        self.assertNotIn("screen errand", out)
        self.assertNotIn(f"#{self.first}", out)
        self.assertTrue(out.endswith(R.left_out(n)), out)
        self.assertEqual(self.marks, [])

    def test_hosted_and_unagreed_reads_nothing_of_the_first(self):
        self._hooks(hosted=True)
        self.assertFirstLeftOut(self.tool.run())
        self.assertFirstLeftOut(self.tool.run(query="form showed"))
        self.assertFirstLeftOut(self.tool.run(query="parser"))
        for args in ({}, {"query": "form"}, {"around": 0}):
            out = self.tool.run(session_id=self.first, **args)
            self.assertEqual(out, BLOCKED_ONE, args)
            self.assertTrue(out.startswith("BLOCKED: "), args)
        self.assertEqual(self.marks, [])

    def test_local_reading_the_first_marks_the_reader_before_the_text(self):
        order: list[str] = []
        R.SessionSearch.hosted_hook = staticmethod(lambda: False)
        R.SessionSearch.mark_hook = staticmethod(lambda: order.append("mark"))
        out = self.tool.run(query="form showed")
        self.assertIn(SECRET, out)
        self.assertEqual(order, ["mark"])
        order.clear()
        real = type(self.db).record_rows

        def reading(db_self, sid):
            order.append(f"read {sid}")
            return real(db_self, sid)

        with mock.patch.object(type(self.db), "record_rows", reading):
            out = self.tool.run(session_id=self.first)
        self.assertIn(SECRET, out)
        self.assertEqual(order[0], "mark")

    def test_the_label_names_the_live_row_not_the_first(self):
        self._hooks(hosted=False)
        out = self.tool.run()
        lines = {ln.split()[0]: ln for ln in out.splitlines() if ln[:1] == "#"}
        self.assertIn("(the conversation you are in)", lines[f"#{self.live}"])
        self.assertNotIn(
            "(the conversation you are in)", lines[f"#{self.first}"]
        )

    def _resumed(self, older):
        """`/resume X`: the live row is another process's, under its own uuid,
        and older or newer than this process's first row."""
        if older:
            # `_Search`'s unmarked row, made before `first` under a
            # uuid of its own: another process's conversation,
            # resumed here.
            x = self.plain
            self.assertLess(x, self.first)
        else:
            x = self._convo(self.scope, "resumed", "old talk")
            self.assertGreater(x, self.first)
        R.SessionSearch.here_hook = staticmethod(lambda: x)
        return x

    def test_the_resume_shape_with_an_older_and_a_newer_live_row(self):
        for older in (True, False):
            self.marks.clear()
            x = self._resumed(older)
            self._hooks(hosted=True)
            out = self.tool.run()
            self.assertFirstLeftOut(out)
            you = [ln for ln in out.splitlines() if "you are in" in ln]
            self.assertEqual(len(you), 1, out)
            self.assertTrue(you[0].startswith(f"#{x} "), out)
            self.assertFirstLeftOut(self.tool.run(query="form showed"))
            self.assertEqual(
                self.tool.run(session_id=self.first), BLOCKED_ONE, older
            )

    def test_a_hook_answering_none_exempts_nobody(self):
        """Before the first row exists, and in a child: no live row."""
        for hook in (staticmethod(lambda: None), None):
            R.SessionSearch.here_hook = hook
            self._hooks(hosted=True)
            out = self.tool.run(query="form showed")
            self.assertFirstLeftOut(out)
            self.assertNotIn("you are in", out)
            self.assertEqual(self.tool.run(session_id=self.first), BLOCKED_ONE)

    def test_a_hook_that_raises_exempts_nobody(self):
        def broken():
            raise RuntimeError("no row")

        R.SessionSearch.here_hook = staticmethod(broken)
        self._hooks(hosted=True)
        self.assertFirstLeftOut(self.tool.run(query="form showed"))
        self.assertEqual(self.tool.run(session_id=self.first), BLOCKED_ONE)

    def test_the_live_row_itself_is_still_exempt(self):
        """Control: the hook naming the marked row exempts that row."""
        R.SessionSearch.here_hook = staticmethod(lambda: self.first)
        self._hooks(hosted=True)
        out = self.tool.run()
        self.assertIn("screen errand", out)
        self.assertIn("(the conversation you are in)", out)
        self.assertEqual(self.marks, [])


class TheLiveFlag(_Home):
    """A mark can be held in this process before it reaches the row: a failed
    write is retried on the next message."""

    def setUp(self):
        super().setUp()
        self.raw = "github.com/someone/live"
        self.mem = Memory(
            global_dir=self.home / "g",
            project_dir=self.home / "p",
            index_path=self.home / "index.db",
            scope=self.raw,
        )
        self.addCleanup(self.mem.close)
        scope = paths._safe_scope(self.raw)
        self.live = self._convo(scope, "live", f"on screen {SECRET}")
        _age(self.db, self.live)
        self.asked: list[str] = []
        self.app = _App(self.mem, self.raw)
        self.app._session_id = self.live
        self.app._screened = False

    def _ask(self, system, user):
        if system == read.reader_system():
            self.asked.append(user)
        return '{"op": "none"}', "stop"

    def _pass(self, work=None):
        if work is None:
            return run.run_pass(
                self.app,
                self.raw,
                self.mem,
                self._ask,
                by_hand=False,
                send_local=True,
            )
        with mock.patch.object(read, "owed", return_value=(work, [])):
            return run.run_pass(
                self.app,
                self.raw,
                self.mem,
                self._ask,
                by_hand=False,
                send_local=True,
            )

    def _mark_in_memory_only(self):
        import types

        from yvsai.core.session import Session

        # The real two steps with the row's write failing, as a busy
        # database makes it on a live machine.
        self.app._put_mark_on_row = types.MethodType(
            Session._put_mark_on_row, self.app
        )
        with mock.patch.object(
            type(self.db), "mark_screened", side_effect=RuntimeError("busy")
        ):
            Session._mark_screened(self.app)
        self.assertTrue(self.app._screened)
        self.assertFalse(self.db.screened(self.live))

    def test_the_chooser_asks_the_live_flag(self):
        self._mark_in_memory_only()
        owed = _owed(self.raw, run._held_here(self.app))
        self.assertNotIn(self.live, [o.session_id for o in owed])

    def test_the_reader_asks_it_too(self):
        self._mark_in_memory_only()
        self._pass([_work(self.live, "live", 0, 2)])
        self.assertEqual(self.asked, [])
        st = state.load(self.raw)
        self.assertNotIn(str(self.live), st.get("read") or {})

    def test_a_timed_pass_does_not_read_it(self):
        self._mark_in_memory_only()
        state.save(self.raw, {"caught_up": True})
        with mock.patch.object(run, "ask_for", lambda _app: self._ask):
            run.maybe_dream(self.app)
            self.assertIsNotNone(self.app._dream_thread)
            self.app._dream_thread.join(10)
        self.assertFalse(self.app._dream_thread.is_alive())
        self.assertIsNotNone(state.load(self.raw).get("last_run"))
        self.assertEqual(self.asked, [])

    def test_a_chooser_call_without_held_is_a_type_error(self):
        now = time.time()
        with self.assertRaises(TypeError):
            read.owed(self.raw, {}, now)
        with self.assertRaises(TypeError):
            read.owed(self.raw, {}, now, retry=False)
        # Nor passed by position, where a forgotten one cannot be seen.
        with self.assertRaises(TypeError):
            read.owed(self.raw, {}, now, frozenset(), False)
        self.assertFalse(hasattr(read, "_dream_skipped"))

    def test_unmarked_in_memory_and_on_the_row_is_read(self):
        """Control."""
        self.assertIn(
            self.live,
            [o.session_id for o in _owed(self.raw, run._held_here(self.app))],
        )
        self._pass()
        self.assertEqual(len(self.asked), 1)
        self.assertIn(SECRET, self.asked[0])


# Every caller of the two readers that return a whole conversation, and what it
# does with one.
LIVE = "reads the live conversation, or becomes it"
GATED = "reads another conversation, and asks recall.marked first"
# Classified as in the Task 15 report's table. SCREEN: shown to the user and to
# no model.
SCREEN = "shown to the person, never sent to a model"
LOCAL = "stays on this machine; the listing that exposes it is gated"
READERS = {
    ("record_rows", "core/dream/read.py", "material"): GATED,
    # Only the rows' times, for a page's source line, of a session the pass
    # already chose; asks the gate itself all the same.
    ("record_rows", "core/dream/run.py", "_row_times"): GATED,
    ("record_rows", "tools/recall.py", "_messages"): GATED,
    ("search_terms", "tools/recall.py", "_across"): GATED,
    # The same conversation, joined from another process (the phone, a
    # second terminal): not another conversation's text arriving here.
    ("load_messages", "core/shared.py", "_messages"): LIVE,
    # /resume: the stored conversation BECOMES the live one, and what it
    # may then send is the live conversation's own gate.
    ("load_messages", "store/settings.py", "load_conversation"): LIVE,
    # The rewind picker's times: this conversation's own rows
    # (`app._session_id`), read for `created` alone, on Esc Esc.
    ("load_messages", "commands/session.py", "_sent_at"): LIVE,
    # A smart loop's judge is given what the user typed in THIS
    # conversation (`app._session_id`)
    ("record_rows", "core/loopdriver.py", "person_words"): LIVE,
    # The whole record, for the screen to redraw on /resume.
    ("full_record", "store/settings.py", "full_record"): SCREEN,
    ("full_record", "commands/session.py", "cmd_resume"): SCREEN,
    # The /resume picker's page: a conversation's first and last message
    # and last reply, drawn for the user in the dialog
    ("load_messages", "commands/session.py", "_conversation_page"): SCREEN,
    # Titles and first turns, embedded by the CPU embedder on 127.0.0.1;
    # the by-meaning listing that reads the vectors asks the gate.
    ("first_user_content", "tools/recall.py", "session_texts"): LOCAL,
}
_READ_ALL = frozenset(k[0] for k in READERS)


class TheReadersArePinned(unittest.TestCase):
    def _callers(self):
        """Every reference to a reader in `_READ_ALL`, called or not, named by
        the innermost function round it."""
        found = set()

        def walk(node, rel, where):
            for child in ast.iter_child_nodes(node):
                here = where
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    here = child.name
                if (
                    isinstance(child, ast.Attribute)
                    and child.attr in _READ_ALL
                ):
                    found.add((child.attr, rel, here))
                walk(child, rel, here)

        for path in sorted(SRC.rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            if rel == "store/db.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            walk(tree, rel, "<module>")
        return found

    def test_the_wiring_sets_both_hooks(self):
        """Every test above sets the hooks by hand, so the two lines in `Repl`
        that set them for real are what nothing else would miss."""
        src = (SRC / "app.py").read_text(encoding="utf-8")
        self.assertIn("SessionSearch.mark_hook = self._mark_screened", src)
        self.assertIn("SessionSearch.hosted_hook = self._hosted", src)
        self.assertIn(
            "SessionSearch.here_hook = staticmethod(lambda: self._session_id)",
            src,
        )

    def test_the_callers_are_exactly_the_known_ones(self):
        self.assertEqual(self._callers(), set(READERS))

    def test_every_gated_reader_asks_the_one_question(self):
        for (_how, rel, name), kind in READERS.items():
            if kind != GATED:
                continue
            tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
            mod = {
                n.name: n
                for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef)
            }
            # `_messages` is gated by every caller in its module;
            # the pass's reader checks inside itself.
            scope = (
                [mod[name]]
                if rel.endswith("background.py")
                else list(mod.values())
            )
            asks = any(
                isinstance(n, ast.Name | ast.Attribute)
                and getattr(n, "id", getattr(n, "attr", "")) in ("marked",)
                for f in scope
                for n in ast.walk(f)
            )
            self.assertTrue(asks, (rel, name))


# Inside the tool, per function: who reads a session's rows or its row, and how
# each is reached.
LISTING = frozenset({"_across", "_by_meaning", "_by_episode"})
DRILL = frozenset({"_within", "_outline", "_around", "_session_head"})


def _reach_violations(src: str) -> list[str]:
    """What is wrong with how `tools/recall.py` reaches a session's text, as
    sentences; [] when nothing is."""
    tree = ast.parse(src)
    fns: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            # The nested `answer` in `run` is part of `run`.
            fns.setdefault(node.name, node)

    def refs(fn, attr=None, name=None):
        return [
            n.lineno
            for n in ast.walk(fn)
            if (attr and isinstance(n, ast.Attribute) and n.attr == attr)
            or (name and isinstance(n, ast.Name) and n.id == name)
        ]

    bad = []
    readers = {
        f
        for f, fn in fns.items()
        if f not in ("_messages", "session_row")
        and (refs(fn, name="_messages") or refs(fn, attr="session_row"))
        and f != "session_texts"
    }
    if readers != LISTING | DRILL:
        bad.append(f"readers are {sorted(readers)}")
    for f in LISTING & readers:
        if not refs(fns[f], attr="allows"):
            bad.append(f"{f} reads without asking the gate")
    run = fns.get("run")
    # Exactly one of each, so the gate's line is unambiguous
    for attr in ("allows", "_mark"):
        if len(refs(run, attr=attr)) != 1:
            bad.append(f"run() has {len(refs(run, attr=attr))} .{attr}")
    gate_at = max(
        min(refs(run, attr="allows") or [10**9]),
        min(refs(run, attr="_mark") or [10**9]),
    )
    for f in DRILL:
        for caller, fn in fns.items():
            if caller == f or caller in DRILL:
                continue
            for line in refs(fn, attr=f):
                if caller != "run":
                    bad.append(f"{f} reached from {caller}")
                elif line < gate_at:
                    bad.append(f"{f} reached from run before the gate")
    return bad


class TheToolIsPinnedPerFunction(unittest.TestCase):
    def setUp(self):
        self.src = (SRC / "tools/recall.py").read_text(encoding="utf-8")

    def test_the_tool_reaches_text_only_through_the_gate(self):
        self.assertEqual(_reach_violations(self.src), [])

    def test_a_listing_helper_that_reads_rows_is_caught(self):
        """The mutation the module-wide pin let through: `_recent` peeks at a
        session's rows."""
        bad = self.src.replace(
            "        rows = db().recent(limit=MAX_SESSIONS, scope=_here())\n",
            "        rows = db().recent(limit=MAX_SESSIONS, scope=_here())\n"
            "        _peek = [_messages(int(r['id'])) for r in rows]\n",
            1,
        )
        self.assertNotEqual(bad, self.src)
        self.assertTrue(_reach_violations(bad))

    def test_a_drill_down_reached_from_a_listing_is_caught(self):
        bad = self.src.replace(
            "        out = [self._line(r, here) for r in rows]\n",
            "        out = [self._outline(int(r['id'])) for r in rows]\n",
            1,
        )
        self.assertNotEqual(bad, self.src)
        self.assertTrue(_reach_violations(bad))

    def test_a_second_allows_above_the_gate_cannot_move_it(self):
        """With the gate's line taken from the FIRST `.allows` and `._mark` in
        `run()`, a pair added above the real one would move the gate up and let
        a drill-down reader placed between pass."""
        start = self.src.index("        if not gate.allows(sid):")
        bad = (
            self.src[:start]
            + "        if gate.allows(0) and self._mark():\n"
            + "            pass\n"
            + "        if kw.get('peek'):\n"
            + "            return self._outline(sid)\n"
            + self.src[start:]
        )
        self.assertTrue(_reach_violations(bad))

    def test_a_drill_down_moved_above_the_gate_is_caught(self):
        start = self.src.index("        if not gate.allows(sid):")
        bad = (
            self.src[:start]
            + "        if kw.get('peek'):\n"
            + "            return self._outline(sid)\n"
            + self.src[start:]
        )
        self.assertTrue(_reach_violations(bad))


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
