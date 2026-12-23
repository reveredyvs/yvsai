"""The dreamer's pass: read, store, consolidate."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai import paths
from yvsai.core import provenance as P
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import read
from yvsai.core.dream import run
from yvsai.core.dream import state
from yvsai.store import db as dbmod
from yvsai.store.memory_pages import Memory
from yvsai.store.pages import PageStore

OLD = time.time() - 5 * 3600  # past the four-hour idle wait
SCOPE = "proj"


class _Screen:
    def __init__(self, app):
        self.app = app
        self.busy = False

    def invalidate(self):
        self.app.labels.append(self.app._background_label)


class _App:
    """Enough of a Repl for the pass: a store, a scope, settings, a bar."""

    def __init__(self, mem, scope=SCOPE):
        self.pages_mem = mem
        self._scope = scope
        self._background_label = ""
        self.labels: list[str] = []
        self.screen = _Screen(self)
        self.settings = {"dream": True, "dream_model": ""}
        self._dream_thread = None
        self.t = None
        self.window = 32768
        self.remote = None
        self.said: list[str] = []

    def _schedule(self, fn):
        fn()

    def effective_ctx(self):
        return self.window

    def _reviewer_client(self, want):
        return None, self.remote, None


class Model:
    """The model, by role: the reader and the consolidator each a list of
    replies, the last one repeated."""

    def __init__(
        self, reader=('{"op":"none"}',), consolidator=('{"op":"none"}',)
    ):
        self.reader = list(reader)
        self.consolidator = list(consolidator)
        self.reads: list[str] = []
        self.sorts: list[str] = []

    def __call__(self, system, user):
        if system == read.reader_system():
            self.reads.append(user)
            got = self.reader[min(len(self.reads), len(self.reader)) - 1]
        else:
            self.assertion = system == C.consolidator_system()
            self.sorts.append(user)
            got = self.consolidator[
                min(len(self.sorts), len(self.consolidator)) - 1
            ]
        if isinstance(got, Exception):
            raise got
        return got if isinstance(got, tuple) else (got, "stop")


def candidate(sid, **kw):
    c = {
        "op": "candidate",
        "session": sid,
        "about": "person",
        "kind": "feedback",
        "name": "uv-not-pip",
        "description": "which package tool to use",
        "body": "Use uv, never pip.",
        "source": "you",
        "seq": 0,
        "said": "always use uv here, never pip",
    }
    c.update(kw)
    return json.dumps(c)


class _Pass(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-drun-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)
        dbmod._db = None
        self.addCleanup(setattr, dbmod, "_db", None)
        self.db = dbmod.db()
        self.mem = self.memory(SCOPE)
        self.app = _App(self.mem)
        real = run.WAIT_S
        run.WAIT_S = 0.01
        self.addCleanup(setattr, run, "WAIT_S", real)

    def memory(self, scope):
        mem = Memory(
            global_dir=paths.global_memory_dir(),
            project_dir=paths.project_memory_dir(scope),
            index_path=paths.memory_index_file(scope),
            scope=scope,
        )
        self.addCleanup(mem.close)
        return mem

    def convo(
        self,
        said=("always use uv here, never pip",),
        scope=SCOPE,
        model="",
        pad=0,
    ):
        sid = self.db.new_session(model=model, scope=scope)
        self.db.set_title(sid, "t")
        seq = 0
        for words in said:
            self.db.add_message(
                sid, seq, "user", P.user_message(words + " x" * pad)
            )
            self.db.add_message(sid, seq + 1, "assistant", f"ok: {words}")
            seq += 2
        with self.db._conn():
            self.db._conn().execute(
                "UPDATE sessions SET updated=? WHERE id=?", (OLD, sid)
            )
        return sid

    def go(
        self, model, *, by_hand=True, send_local=True, scope=SCOPE, mem=None
    ):
        return run.run_pass(
            self.app,
            scope,
            mem or self.mem,
            model,
            by_hand=by_hand,
            send_local=send_local,
            say=self.app.said.append,
        )

    def st(self, scope=SCOPE):
        return state.load(scope)


class AFullPass(_Pass):
    def test_a_full_pass_reads_stores_and_consolidates(self):
        sid = self.convo()
        model = Model(
            reader=[candidate(sid)],
            consolidator=[
                json.dumps(
                    {
                        "op": "write",
                        "name": "uv-not-pip",
                        "kind": "feedback",
                        "about": "person",
                        "description": "which package tool",
                        "body": "Use uv, never pip.\n\nThe person said so.",
                        "from": ["c1"],
                    }
                )
            ],
        )
        said = self.go(model)
        self.assertEqual(said, ["wrote uv-not-pip"])
        page = self.mem.global_store.read("uv-not-pip")
        self.assertIsNotNone(page)
        self.assertTrue(page.meta["sources"].startswith(f"you {sid}/0 "))
        self.assertEqual(page.meta["author"], C.AUTHOR)
        st = self.st()
        self.assertEqual(st["read"][str(sid)], self.db.next_seq(sid))
        self.assertTrue(st["caught_up"])
        self.assertGreater(st["last_run"], OLD)
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertEqual(
            len(list((state.dream_dir(SCOPE) / "done").iterdir())), 1
        )
        self.assertIsNone(state.lock_holder(SCOPE))
        # The candidate the consolidator saw carries its time, for the
        # newer-wins rule and the source line.
        self.assertIn(f"session {sid} message 0, 20", model.sorts[0])

    def test_marks_move_per_session_when_its_call_is_read(self):
        # A small window, so every session is its own call.
        self.app.window = 12_000
        a, b, c = (self.convo(pad=900) for _ in range(3))
        model = Model(reader=['{"op":"none"}', RuntimeError("HTTP 502")])
        self.go(model)
        self.assertEqual(len(model.reads), 2)
        marks = self.st()["read"]
        self.assertEqual(marks.get(str(a)), self.db.next_seq(a))
        self.assertNotIn(str(b), marks)
        self.assertNotIn(str(c), marks)
        self.assertEqual(model.sorts, [], "a failed read stops the pass")

    def test_a_reply_naming_no_session_lands_with_the_one_it_read(self):
        sid = self.convo()
        self.go(Model(reader=[candidate(None)]))
        done = list((state.dream_dir(SCOPE) / "done").iterdir())
        self.assertEqual(len(done), 1)
        record = json.loads(done[0].read_text())
        self.assertEqual(record["cands"][0]["session"], sid)
        self.assertEqual(record["cands"][0]["source"], "you")


class WhatAReadMayMove(_Pass):
    def test_a_candidate_naming_no_session_of_a_shared_call_is_dropped(self):
        """Never guessed onto one of them; and since it answers for none of
        them, each is read again on its own."""
        a, b = self.convo(), self.convo()
        model = Model(
            reader=[candidate(None, source="model"), '{"op":"none"}']
        )
        self.go(model)
        self.assertEqual(len(model.reads), 3)
        self.assertEqual(list((state.dream_dir(SCOPE) / "done").glob("*")), [])
        self.assertEqual(state.inbox(SCOPE), [])
        marks = self.st()["read"]
        self.assertIn(str(a), marks)
        self.assertIn(str(b), marks)

    def test_a_later_part_does_not_move_the_mark_past_a_failed_one(self):
        self.app.window = 12_000
        sid = self.convo(said=("one", "two", "three", "four"), pad=900)
        model = Model(reader=["prose", '{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 1, "its later parts wait")
        self.assertNotIn(str(sid), self.st().get("read") or {})
        self.assertEqual(self.st()["strikes"], {f"{sid}:0": 1})

    def test_a_cut_shared_read_is_read_again_alone(self):
        a, b = self.convo(), self.convo()
        model = Model(reader=[('{"op":"none"}', "length"), '{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 3)
        self.assertEqual(model.reads[1].count('kind="dream_session"'), 1)
        self.assertFalse(self.st().get("strikes"))
        self.assertIn(str(a), self.st()["read"])
        self.assertIn(str(b), self.st()["read"])


class Failures(_Pass):
    def test_a_provider_error_is_not_a_strike(self):
        self.convo()
        why = "HTTP 402: payment required " + "x" * 400
        self.go(Model(reader=[RuntimeError(why)]))
        st = self.st()
        self.assertFalse(st.get("strikes"))
        self.assertGreater(
            st["retry_after"], time.time() + state.RETRY_AFTER - 60
        )
        self.assertIn(why, st["last_error"])
        self.assertFalse(st.get("caught_up"))
        self.assertIsNone(state.lock_holder(SCOPE))

    def test_three_unreadable_replies_set_a_range_aside(self):
        sid = self.convo()
        to = self.db.next_seq(sid)
        prose = Model(reader=["I found nothing worth keeping."])
        for _ in range(run.STRIKES):
            self.go(prose, by_hand=False)
            self.assertNotIn(str(sid), self.st().get("read") or {})
        st = self.st()
        self.assertEqual(st["aside"], [f"{sid}:0-{to}"])
        self.assertFalse(st.get("strikes"))
        self.go(prose, by_hand=False)
        self.assertEqual(
            len(prose.reads), run.STRIKES, "an automatic pass skips it"
        )
        ok = Model()
        self.go(ok, by_hand=True)
        self.assertEqual(len(ok.reads), 1, "a typed pass reads it again")
        self.assertEqual(self.st()["aside"], [])
        self.assertEqual(self.st()["read"][str(sid)], to)

    def test_a_struck_session_is_read_alone(self):
        a, b = self.convo(), self.convo()
        self.go(Model(reader=["prose"]), by_hand=False)
        self.assertEqual(
            sorted(self.st()["strikes"]), sorted([f"{a}:0", f"{b}:0"])
        )
        again = Model()
        self.go(again, by_hand=False)
        self.assertEqual(len(again.reads), 2)
        for user in again.reads:
            self.assertEqual(user.count('kind="dream_session"'), 1)
        self.assertFalse(self.st().get("strikes"))

    def test_a_cut_consolidation_keeps_its_uncited_candidates(self):
        sid = self.convo()
        model = Model(
            reader=[
                "\n".join(
                    [
                        candidate(
                            sid,
                            name="one",
                            source="model",
                            about="project",
                            kind="project",
                        ),
                        candidate(
                            sid,
                            name="two",
                            source="model",
                            about="project",
                            kind="project",
                        ),
                        candidate(
                            sid,
                            name="three",
                            source="model",
                            about="project",
                            kind="project",
                        ),
                    ]
                )
            ],
            consolidator=[
                (
                    json.dumps(
                        {
                            "op": "write",
                            "name": "one",
                            "kind": "project",
                            "body": "the first",
                            "from": ["c1"],
                        }
                    ),
                    "length",
                ),
                ('{"op":"none"}', "length"),
            ],
        )
        self.go(model)
        self.assertIsNotNone(self.mem.read("one"))
        files = state.inbox(SCOPE)
        self.assertEqual(len(files), 1)
        self.assertEqual(
            [c["name"] for c in files[0][1]["cands"]], ["two", "three"]
        )
        # And the next round showed only those, numbered from c1.
        self.assertEqual(len(model.sorts), 2)
        self.assertNotIn("name one", model.sorts[1])
        self.assertIn("c1 · ", model.sorts[1])

    def test_a_held_lock_runs_nothing(self):
        self.convo()
        self.assertTrue(state.take_lock(SCOPE, "bravo-vega"))
        self.addCleanup(state.release_lock, SCOPE)
        model = Model()
        self.assertEqual(self.go(model), [])
        self.assertEqual(model.reads, [])
        self.assertEqual(state.lock_holder(SCOPE)["name"], "bravo-vega")


class WhenItRuns(_Pass):
    def setUp(self):
        super().setUp()
        self.model = Model()
        real = run.ask_for
        run.ask_for = lambda app: self.model
        self.addCleanup(setattr, run, "ask_for", real)

    def wait(self):
        th = self.app._dream_thread
        if th is not None:
            th.join(10)

    def test_the_first_automatic_pass_waits_for_a_typed_one(self):
        self.convo()
        run.maybe_dream(self.app)
        self.wait()
        self.assertEqual(self.model.reads, [])
        run.dream_now(self.app, all_projects=False, send_local=True)
        self.wait()
        self.assertEqual(len(self.model.reads), 1)
        st = self.st()
        st["last_run"] = time.time() - state.DUE_AFTER - 60
        state.save(SCOPE, st)
        self.convo()
        run.maybe_dream(self.app)
        self.wait()
        self.assertEqual(len(self.model.reads), 2)

    def test_off_stops_the_automatic_pass_not_the_typed_one(self):
        self.convo()
        state.save(SCOPE, {"caught_up": True})
        self.app.settings["dream"] = False
        run.maybe_dream(self.app)
        self.wait()
        self.assertEqual(self.model.reads, [])
        run.dream_now(self.app, all_projects=False, send_local=True)
        self.wait()
        self.assertEqual(len(self.model.reads), 1)

    def test_the_automatic_pass_never_sends_local_sessions(self):
        self.app.remote = object()
        self.convo(model="Local-4B-Q4_K_M")
        state.save(SCOPE, {"caught_up": True})
        run.maybe_dream(self.app)
        self.wait()
        self.assertEqual(self.model.reads, [])

    def test_all_walks_every_project_into_its_own_store(self):
        for scope in ("p-one", "p-two"):
            self.convo(scope=scope)
        self.model.reader = [
            candidate(
                None,
                name="fact",
                source="model",
                about="project",
                kind="project",
                body="a fact",
            )
        ]
        self.model.consolidator = [
            json.dumps(
                {
                    "op": "write",
                    "name": "fact",
                    "kind": "project",
                    "about": "project",
                    "body": "a fact",
                    "from": ["c1"],
                }
            )
        ]
        run.dream_now(self.app, all_projects=True, send_local=True)
        self.wait()
        for scope in ("p-one", "p-two"):
            self.assertIsNotNone(
                PageStore(paths.project_memory_dir(scope)).read("fact"), scope
            )
            self.assertTrue(self.st(scope)["caught_up"], scope)
        self.assertIsNone(self.mem.project_store.read("fact"))
        self.assertTrue(any("p-one" in lab for lab in self.app.labels))


class LocalOnly(_Pass):
    def test_local_only_sessions_wait_when_the_model_is_hosted(self):
        self.app.remote = object()
        local = self.convo(model="Local-4B-Q4_K_M")
        hosted = self.convo(model="")
        model = Model()
        self.go(model, send_local=False)
        self.assertEqual(len(model.reads), 1)
        self.assertIn(f"session {hosted},", model.reads[0])
        st = self.st()
        self.assertEqual(st["held_local"], [local])
        self.assertNotIn(str(local), st["read"])
        self.go(model, send_local=True)
        self.assertIn(str(local), self.st()["read"])
        self.assertEqual(self.st()["held_local"], [])

    def test_a_local_dream_model_reads_them_all(self):
        self.convo(model="Local-4B-Q4_K_M")
        model = Model()
        self.go(model, send_local=False)
        self.assertEqual(len(model.reads), 1)

    def test_local_only_is_the_recorded_model(self):
        a = self.convo(model="Local-4B-Q4_K_M")
        self.convo(model="")
        owed, _ = read.owed(
            SCOPE, {}, time.time(), held=frozenset(), retry=False
        )
        self.assertEqual(run.local_only(owed), [a])


class YieldingAndShowing(_Pass):
    def test_it_waits_while_a_turn_runs(self):
        calls = []

        class Client:
            def stream_chat(self, msgs, cs, **kw):
                calls.append((msgs, cs, kw))
                stats = type("S", (), {"finish": "stop"})()
                return '{"op":"none"}', stats, []

        self.app._reviewer_client = lambda want: (Client(), None, "m-id")
        self.app.settings["dream_model"] = "x:m-id"
        ask = run.ask_for(self.app)
        self.app.screen.busy = True
        out = []
        th = threading.Thread(target=lambda: out.append(ask("sys", "usr")))
        th.start()
        time.sleep(0.2)
        self.assertEqual(calls, [])
        self.app.screen.busy = False
        th.join(5)
        self.assertEqual(out, [('{"op":"none"}', "stop")])
        msgs, cs, kw = calls[0]
        self.assertEqual(
            [(m.role, m.content) for m in msgs],
            [("system", "sys"), ("user", "usr")],
        )
        self.assertEqual(kw["kind"], "memory")
        self.assertTrue(cs["_bare_notes"])
        self.assertEqual(cs["_model_id"], "m-id")
        self.assertEqual(cs["temperature"], 0.2)

    def test_the_label_says_the_stage_and_clears(self):
        sid = self.convo()
        self.go(
            Model(
                reader=[
                    candidate(
                        sid, source="model", about="project", kind="project"
                    )
                ],
            )
        )
        self.assertIn("dreaming · reading 1/1", self.app.labels)
        self.assertIn("dreaming · sorting 1/1", self.app.labels)
        self.assertEqual(self.app.labels[-1], "")
        self.assertEqual(self.app._background_label, "")
        self.convo()
        self.go(Model(reader=[RuntimeError("down")]))
        self.assertEqual(self.app._background_label, "")

    def test_another_terminal_dreaming_here_is_named(self):
        import os

        self.assertEqual(run.elsewhere(self.app), "")
        f = state.dream_dir(SCOPE) / "lock"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"pid": os.getppid(), "name": "bravo-vega"}))
        self.assertEqual(run.elsewhere(self.app), "dreaming in bravo-vega")
        f.write_text(json.dumps({"pid": os.getpid(), "name": "alpha-vega"}))
        self.assertEqual(run.elsewhere(self.app), "")


class NoTrailer(unittest.TestCase):
    def test_dream_calls_carry_no_chat_trailer(self):
        from yvsai.core.client import ChatClient, Message

        c = ChatClient(base_url="http://x/v1", api_key="k")
        note = P.system_note("[System: read these.]", kind="dream_read")
        msgs = [Message("system", "s"), Message("user", note)]

        def user(settings):
            body = c.chat_body(msgs, settings)
            return body["messages"][-1]["content"]

        bare = user({"_bare_notes": True})
        for trailer in (P.INTERNAL.strip(), P.INTERNAL_BRIEF.strip()):
            self.assertNotIn(trailer, bare)
        # The control: an ordinary request is still stamped.
        stamped = user({})
        self.assertTrue(
            P.INTERNAL.strip() in stamped
            or P.INTERNAL_BRIEF.strip() in stamped
        )


class TheTurnStartsIt(unittest.TestCase):
    """The pass and the bar's word are started from the turn loop, once a turn;
    read off the source as `test_agent_wake` reads the bar's, since driving a
    whole `_send` for two lines would test the stub."""

    def test_send_asks_for_the_pass_and_the_other_terminal(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("_dream.maybe_dream(self)", src)
        self.assertIn("self._dream_elsewhere = _dream.elsewhere(self)", src)
        self.assertIn("from yvsai.core.dream import run as _dream", src)


class TheOldPassIsGone(unittest.TestCase):
    """The names the single-call pass had, anywhere in the tree but here."""

    OLD = (
        r"\bdreamer\.[A-Za-z_]",
        r"\brun_dream\b",
        r"\b_dream_material\b",
        r"\b_dream_rows\b",
        r"\b_dream_choice\b",
        r"\b_dream_budget\b",
        r"\bDREAM_CHARS\b",
        r"\bload_dream_state\b",
        r"\bsave_dream_state\b",
        r"\bbackground\.maybe_dream\b",
        r"\b_partial_ask\b",
        r"\b_dream_known\b",
        r"\b_report_dream\b",
        r"\bdream_due\b",
        r"core/dreamer\.py",
        r"from yvsai\.core import [^\n]*\bdreamer\b",
    )

    def test_no_old_name_is_left(self):
        import re

        root = Path(__file__).resolve().parents[1]
        me = Path(__file__).resolve()
        found = []
        for top in ("src", "tests"):
            for f in sorted((root / top).rglob("*.py")):
                if f.resolve() == me:
                    continue
                text = f.read_text()
                for pat in self.OLD:
                    for m in re.finditer(pat, text):
                        line = text.count("\n", 0, m.start()) + 1
                        found.append(
                            f"{f.relative_to(root)}:{line}: {m.group()}"
                        )
        self.assertEqual(found, [], "\n".join(found))

    def test_the_old_files_are_gone(self):
        root = Path(__file__).resolve().parents[1]
        for rel in (
            "src/yvsai/core/dreamer.py",
            "tests/test_dreamer.py",
            "tests/test_dreamer_wiring.py",
        ):
            self.assertFalse((root / rel).exists(), rel)


class OneCallFitsTheWindow(_Pass):
    """The reader stays under `CALL_CHARS`, the sorter under `SORT_CALL_CHARS`."""

    class _Remote:
        name = "cliproxy"
        model = "m"

        def __init__(self, w):
            self.w = w

        def window(self, model, catalogue=None):
            return self.w

    def budgets(self, window, dream_model="", declared=0):
        self.app.window = window
        self.app.settings["dream_model"] = dream_model
        if dream_model:
            self.app.remote = self._Remote(declared)
        return run._budgets(self.app)

    def test_what_is_sent_and_what_comes_back_fit_the_window(self):
        from yvsai.core import reasoning
        from yvsai.core.dream import consolidate as C
        from yvsai.core.dream import read
        from yvsai.core.compaction import est_tokens

        brief = max(
            est_tokens(read.reader_system()),
            est_tokens(C.consolidator_system()),
        )
        for w in (16_384, 32_768, 131_072):
            b = self.budgets(w)
            sent = b.sort // run.CHARS_PER_TOKEN + brief
            self.assertLessEqual(
                sent + b.answer + reasoning.SIDE_HEADROOM, w, w
            )

    def test_the_answer_room_grows_with_the_window_to_its_cap(self):
        self.assertEqual(self.budgets(16_384).answer, 4_096)
        self.assertEqual(self.budgets(32_768).answer, 8_192)
        self.assertEqual(self.budgets(1_000_000).answer, 16_000)

    def test_a_larger_window_reads_more_up_to_each_ceiling(self):
        self.assertLess(self.budgets(32_768).read, self.budgets(65_536).read)
        big = self.budgets(1_000_000)
        self.assertEqual(big.read, run.CALL_CHARS)
        self.assertEqual(big.sort, run.SORT_CALL_CHARS)
        self.assertEqual(run.CALL_CHARS, 100_000)

    def test_an_unknown_window_is_read_as_a_small_one(self):
        self.assertEqual(self.budgets(0), self.budgets(32_768))

    def test_a_named_dream_model_has_its_declared_window(self):
        self.assertEqual(
            self.budgets(32_768, "cliproxy:m", declared=200_000),
            self.budgets(200_000),
        )

    def test_a_real_provider_says_its_window(self):
        """The stub above answers any call; this asks a real `Provider`, so a
        signature that drifted would fall into `_window`'s `except` and the
        dream model would quietly get 32k again."""
        from yvsai.backend.providers import Provider

        real = Provider(
            name="cliproxy",
            base_url="http://127.0.0.1:1/v1",
            model="m",
            info={"m": {"ctx": 200_000}},
        )
        self.app.settings["dream_model"] = "cliproxy:m"
        self.app.remote = real
        self.app._reviewer_client = lambda want: (object(), real, "m")
        self.assertEqual(run._window(self.app), 200_000)

    def test_a_named_model_that_declares_none_is_read_as_small(self):
        self.assertEqual(
            self.budgets(1_000_000, "cliproxy:m", declared=0),
            self.budgets(32_768),
        )

    def test_it_never_reads_nothing(self):
        self.assertGreaterEqual(self.budgets(4_096).read, run.MIN_BUDGET)


class AfterAFailure(_Pass):
    def test_a_success_clears_the_error_and_the_retry(self):
        state.save(
            SCOPE,
            {"caught_up": True, "retry_after": 1.0, "last_error": "502"},
        )
        self.convo()
        self.go(Model())
        st = self.st()
        self.assertNotIn("retry_after", st)
        self.assertNotIn("last_error", st)
        self.assertIn("last_run", st)

    def test_a_typed_pass_that_fails_says_so(self):
        """`/dream` told a failure from nothing by `last_error`; the line on
        screen is the first place it is read."""
        self.convo()
        self.go(Model(reader=[RuntimeError("HTTP 402 payment required")]))
        self.assertTrue(
            any(
                "dreaming stopped" in ln and "402" in ln
                for ln in self.app.said
            ),
            self.app.said,
        )
        self.assertNotIn("last_run", self.st())

    def test_no_memory_starts_no_pass(self):
        state.save(SCOPE, {"caught_up": True})
        self.app.pages_mem = None
        run.maybe_dream(self.app)
        self.assertIsNone(self.app._dream_thread)


class TheAskIsAnExtraction(_Pass):
    """Think low, the answer's room on top of the thinking's, a low
    temperature, the memory ledger, no trailer."""

    def test_the_settings_it_sends(self):
        from types import SimpleNamespace as NS

        from yvsai.core import reasoning

        seen = {}

        class _Client:
            def stream_chat(self, msgs, settings, tools=None, **kw):
                seen.update(settings)
                seen["kind"] = kw.get("kind")
                seen["roles"] = [m.role for m in msgs]
                return '{"op":"none"}', NS(finish="stop"), []

        self.app.settings.update({"think": "high", "max_tokens": 64000})
        self.app._reviewer_client = lambda want: (_Client(), None, "m-id")
        text, finish = run.ask_for(self.app)("sys", "user")
        self.assertEqual((text, finish), ('{"op":"none"}', "stop"))
        self.assertEqual(seen["think"], reasoning.SIDE_THINK)
        self.assertEqual(
            seen["max_tokens"],
            run._budgets(self.app).answer + reasoning.SIDE_HEADROOM,
        )
        self.assertEqual(seen["temperature"], 0.2)
        self.assertEqual(seen["kind"], "memory")
        self.assertIs(seen["_bare_notes"], True)
        self.assertEqual(seen["_model_id"], "m-id")
        self.assertEqual(seen["roles"], ["system", "user"])

    def test_no_endpoint_is_a_provider_error_not_a_strike(self):
        ask = run.ask_for(self.app)
        with self.assertRaises(RuntimeError):
            ask("sys", "user")


class AQuietPassSaysNothing(_Pass):
    def test_an_automatic_pass_that_did_nothing_says_nothing(self):
        """A report that says "0 notes" every morning stops being read, and
        then it is not read on the morning it forgot something."""
        sid = self.convo()
        self.go(Model(reader=[candidate(sid)]), by_hand=False)
        self.assertEqual(self.app.said, [])
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertEqual(self.st()["read"][str(sid)], 2)


class APageNotShownIsNotForgotten(_Pass):
    def test_a_page_only_in_the_index_survives_a_forget(self):
        """Review C2: the run hands `apply` the pages it showed in full, so a
        page the call saw as an index line alone cannot go."""
        self.mem.write(
            "project",
            "durable",
            "quantum widget calibration steps",
            name="zzz-widget",
        )
        sid = self.convo()
        forget = json.dumps(
            {
                "op": "forget",
                "name": "zzz-widget",
                "why": "stale",
                "from": ["c1"],
            }
        )
        self.go(
            Model(
                reader=[candidate(sid, source="model")], consolidator=[forget]
            )
        )
        self.assertIsNotNone(self.mem.read("zzz-widget"))
        # Listed by `/dream status`, no longer printed as it happens.
        refused = state.load(SCOPE)["last_pass"]["refused"]
        self.assertTrue(any("not shown" in ln for ln in refused), refused)


class OnlyWhereSomebodyIsThere(_Pass):
    """Review I5: a cron run and a subagent are this program with no terminal
    (`screen` None, `_is_child` set), and the first turn after a day is often a
    scheduled one overnight."""

    def setUp(self):
        super().setUp()
        self.model = Model()
        real = run.ask_for
        run.ask_for = lambda app: self.model
        self.addCleanup(setattr, run, "ask_for", real)
        self.convo()
        state.save(SCOPE, {"caught_up": True})

    def wait(self):
        if self.app._dream_thread is not None:
            self.app._dream_thread.join(10)

    def test_no_screen_starts_nothing(self):
        self.app.screen = None
        run.maybe_dream(self.app)
        self.assertIsNone(self.app._dream_thread)

    def test_a_child_starts_nothing(self):
        self.app._is_child = True
        run.maybe_dream(self.app)
        self.assertIsNone(self.app._dream_thread)

    def test_a_terminal_does(self):
        """Control."""
        run.maybe_dream(self.app)
        self.assertIsNotNone(self.app._dream_thread)
        self.wait()


def _inbox_cand(i, body):
    return {
        "session": 700 + i,
        "seq": 0,
        "at": "2026-11-20 09:00",
        "about": "project",
        "kind": "project",
        "name": f"fact-{i}",
        "description": "d",
        "body": body,
        "source": "model",
        "said": "",
        "from": "",
    }


class OneStrikeAPass(_Pass):
    """Review I6: while another file kept moving, ROUNDS sent a failing batch
    again in the same pass, so one bad night struck a file three times and
    dropped its candidates for good."""

    def setUp(self):
        super().setUp()
        self.app.window = 4096  # the floor: one file a call
        self.a = state.write_inbox(
            SCOPE, 801, 0, 2, {"cands": [_inbox_cand(1, "a " * 1300)]}
        )
        time.sleep(0.01)
        self.b = state.write_inbox(
            SCOPE, 802, 0, 2, {"cands": [_inbox_cand(2, "b " * 1300)]}
        )
        self.write_b = json.dumps(
            {
                "op": "write",
                "name": "fact-2",
                "body": "b " * 1300,
                "from": ["c1"],
            }
        )

    def test_a_file_is_struck_once_a_pass(self):
        model = Model(consolidator=["prose", self.write_b, "prose"])
        self.go(model)
        record = json.loads(self.a.read_text())
        self.assertEqual(record["strikes"], 1)
        self.assertEqual(len(model.sorts), 2)

    def test_a_typed_pass_offers_an_unjudged_file_again(self):
        state.to_done(
            self.a,
            {
                "cands": [_inbox_cand(1, "a " * 1300)],
                "strikes": 3,
                "unjudged": True,
            },
        )
        self.b.unlink()
        write_a = json.dumps(
            {
                "op": "write",
                "name": "fact-1",
                "body": "a " * 1300,
                "from": ["c1"],
            }
        )
        self.go(Model(consolidator=[write_a]), by_hand=False)
        self.assertIsNone(self.mem.read("fact-1"), "the daily pass does not")
        self.go(Model(consolidator=[write_a]), by_hand=True)
        self.assertIsNotNone(self.mem.read("fact-1"))


class DoneSaysWhatWasDecided(_Pass):
    """Review I7: `done/` kept `judged_at` alone and the trace counts, so an
    unattended forget left no record of what went or why beyond a line on a
    screen."""

    def test_the_decisions_their_outcomes_and_the_forgotten_text(self):
        self.mem.write(
            "project",
            "durable",
            "the old build used make and cmake",
            name="build-make",
        )
        state.write_inbox(
            SCOPE,
            901,
            0,
            2,
            {
                "cands": [
                    _inbox_cand(1, "the build uses make and cmake, now ninja")
                    | {"name": "build-make", "at": "2099-01-01 09:00"}
                ]
            },
        )
        traced = []
        real = run.trace.event
        run.trace.event = lambda k, **f: traced.append((k, f))
        self.addCleanup(setattr, run.trace, "event", real)
        forget = json.dumps(
            {
                "op": "forget",
                "name": "build-make",
                "why": "ninja now",
                "from": ["c1"],
            }
        )
        self.go(Model(consolidator=[forget]))
        self.assertIsNone(self.mem.read("build-make"))
        done = list((state.dream_dir(SCOPE) / "done").glob("901-*.json"))
        record = json.loads(done[0].read_text())
        (d,) = record["decisions"]
        self.assertEqual(
            (d["op"], d["name"], d["why"]),
            ("forget", "build-make", "ninja now"),
        )
        self.assertIn("forgot", " ".join(d["result"]))
        self.assertIn("used make and cmake", d["text"])
        acts = [f for k, f in traced if k == "dream_act"]
        self.assertEqual(
            [(a["op"], a["name"]) for a in acts], [("forget", "build-make")]
        )

    def test_a_cut_file_keeps_what_was_decided_on_it(self):
        state.write_inbox(
            SCOPE,
            902,
            0,
            2,
            {
                "cands": [
                    _inbox_cand(1, "first fact"),
                    _inbox_cand(2, "second"),
                ]
            },
        )
        write1 = json.dumps(
            {
                "op": "write",
                "name": "fact-1",
                "body": "first fact",
                "from": ["c1"],
            }
        )
        self.go(Model(consolidator=[(write1, "length"), '{"op":"none"}']))
        done = list((state.dream_dir(SCOPE) / "done").glob("902-*.json"))
        record = json.loads(done[0].read_text())
        self.assertEqual([d["name"] for d in record["decisions"]], ["fact-1"])


class ASessionThatRanHereSaysSo(_Pass):
    """The first local turn records it."""

    def stub(self, sid, remote=None, model=None):
        from types import SimpleNamespace as NS

        return NS(_session_id=sid, remote=remote, model=model)

    def owed_local(self):
        owed, _ = read.owed(
            SCOPE, {}, time.time(), held=frozenset(), retry=False
        )
        return run.local_only(owed)

    def test_a_hosted_session_that_moved_here_is_held(self):
        from types import SimpleNamespace as NS

        from yvsai.core.session import Session

        sid = self.convo(model="")
        self.assertEqual(self.owed_local(), [])
        Session._note_ran_here(self.stub(sid, model=NS(name="Local-4B")))
        self.assertEqual(self.owed_local(), [sid])

    def test_an_adopted_server_with_no_model_counts_too(self):
        from yvsai.core.session import Session

        sid = self.convo(model="")
        Session._note_ran_here(self.stub(sid, model=None))
        self.assertEqual(self.owed_local(), [sid])

    def test_a_hosted_turn_records_nothing(self):
        """Control."""
        from yvsai.core.session import Session

        sid = self.convo(model="")
        Session._note_ran_here(self.stub(sid, remote=object()))
        self.assertEqual(self.owed_local(), [])

    def test_a_local_model_already_recorded_is_kept(self):
        from types import SimpleNamespace as NS

        from yvsai.core.session import Session

        sid = self.convo(model="First-Local")
        Session._note_ran_here(self.stub(sid, model=NS(name="Other")))
        got = (
            self.db._conn()
            .execute("SELECT model FROM sessions WHERE id=?", (sid,))
            .fetchone()[0]
        )
        self.assertEqual(got, "First-Local")

    def test_every_remembered_turn_asks_it(self):
        import inspect

        from yvsai.core.session import Session

        self.assertIn(
            "self._note_ran_here()", inspect.getsource(Session._remember_turn)
        )


def _overflow():
    from yvsai.core.apierr import ApiError, from_http

    return ApiError(
        from_http(
            400,
            json.dumps(
                {
                    "error": {
                        "message": "request (40000 tokens) exceeds the "
                        "available context size (32768 tokens), try "
                        "increasing it"
                    }
                }
            ),
        )
    )


class AnOverflowIsHalvedNotAFailure(_Pass):
    """Files refused together are sorted apart, a file refused alone is sent
    again with half the room beside it, and one too big for any room is struck
    like an unreadable reply, never retried for ever."""

    def sorting(self, refuse):
        calls: list[str] = []

        def ask(system, user):
            if system != C.consolidator_system():
                return ('{"op":"none"}', "stop")
            calls.append(user)
            if refuse(user, calls):
                raise _overflow()
            return ('{"op":"none","from":["c1","c2"],"why":"kept"}', "stop")

        return ask, calls

    def file(self, i):
        state.write_inbox(
            SCOPE,
            910 + i,
            0,
            2,
            {"cands": [_inbox_cand(i, f"fact number {i}")]},
        )

    def rooms(self):
        got: list[int] = []
        real = C.fit
        C.fit = lambda c, r, i, b, *e: (got.append(b), real(c, r, i, b, *e))[1]
        self.addCleanup(setattr, C, "fit", real)
        return got

    def test_files_refused_together_are_sorted_apart(self):
        self.file(1)
        self.file(2)
        ask, calls = self.sorting(
            lambda u, _c: "fact number 1" in u and "fact number 2" in u
        )
        self.go(ask)
        self.assertEqual(len(calls), 3)
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertNotIn("last_error", self.st())

    def test_a_file_refused_alone_gets_half_the_room(self):
        self.file(1)
        rooms = self.rooms()
        ask, calls = self.sorting(lambda _u, c: len(c) == 1)
        self.go(ask)
        self.assertEqual(len(calls), 2)
        self.assertEqual(rooms[1], rooms[0] // 2)
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertNotIn("last_error", self.st())

    def test_a_file_too_big_for_any_room_is_struck(self):
        self.file(1)
        ask, calls = self.sorting(lambda _u, _c: True)
        self.go(ask)
        self.assertLessEqual(len(calls), 8)
        ((_path, record),) = state.inbox(SCOPE)
        self.assertEqual(record["strikes"], 1)
        self.assertNotIn("last_error", self.st())

    def test_any_other_error_still_stops_the_pass(self):
        """Control."""
        self.file(1)

        def ask(system, user):
            if system == C.consolidator_system():
                raise RuntimeError("HTTP 402 payment required")
            return ('{"op":"none"}', "stop")

        self.go(ask)
        self.assertIn("402", self.st()["last_error"])
        ((_path, record),) = state.inbox(SCOPE)
        self.assertFalse(record.get("strikes"))


if __name__ == "__main__":
    unittest.main()


def episode(sid, **kw):
    e = {
        "op": "episode",
        "session": sid,
        "title": "uv over pip",
        "goal": "set the project up",
        "happened": "The assistant set up the environment with uv.",
        "outcome": "done",
    }
    e.update(kw)
    return json.dumps(e)


class EveryConversationKeepsItsEpisode(_Pass):
    def test_an_episode_with_no_items_is_kept_and_the_mark_moves(self):
        sid = self.convo()
        self.go(Model(reader=[episode(sid)]))
        eps = state.episodes(SCOPE, sid)
        self.assertEqual(len(eps["parts"]), 1)
        part = eps["parts"][0]
        self.assertEqual(part["title"], "uv over pip")
        self.assertEqual(part["outcome"], "done")
        self.assertIn("read_at", part)
        self.assertEqual(state.inbox(SCOPE), [])
        self.assertIn(str(sid), self.st()["read"])

    def test_the_inbox_record_carries_its_episode(self):
        sid = self.convo()
        model = Model(
            reader=[episode(sid) + "\n" + candidate(sid)],
            consolidator=["(prose)"],
        )
        self.go(model)
        self.assertTrue(model.sorts)
        self.assertIn("uv over pip", model.sorts[0])

    def test_a_reread_of_the_same_range_replaces_its_part(self):
        sid = self.convo()
        self.go(Model(reader=[episode(sid, title="first reading")]))
        st = self.st()
        st["read"] = {}
        state.save(SCOPE, st)
        self.go(Model(reader=[episode(sid, title="second reading")]))
        parts = state.episodes(SCOPE, sid)["parts"]
        self.assertEqual([p["title"] for p in parts], ["second reading"])

    def test_an_episode_is_redacted_before_it_is_kept(self):
        secret = "sk-ant-api03-" + "Z" * 40
        sid = self.convo()
        self.go(Model(reader=[episode(sid, happened=f"used {secret} there")]))
        self.assertNotIn(secret, json.dumps(state.episodes(SCOPE, sid)))

    def test_one_naming_no_session_of_a_shared_call_is_dropped(self):
        a, b = self.convo(), self.convo()
        model = Model(reader=[episode(a + b + 99), '{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 3, "each is read again alone")
        self.assertEqual(state.episodes(SCOPE, a), {})
        self.assertEqual(state.episodes(SCOPE, b), {})

    def test_in_a_call_of_one_part_it_lands_on_that_part(self):
        sid = self.convo()
        self.go(Model(reader=[episode(sid + 99)]))
        self.assertEqual(len(state.episodes(SCOPE, sid)["parts"]), 1)


def none_for(sid):
    return json.dumps({"op": "none", "session": sid})


class AConversationTheReplyLeavesOutIsNotRead(_Pass):
    """Sent again to the same model with the same bytes, the same thirteen
    tokens came back."""

    def test_one_left_out_of_a_shared_call_is_read_again_alone(self):
        a, b = self.convo(), self.convo()
        model = Model(reader=[episode(a), episode(b)])
        self.go(model)
        self.assertEqual(len(model.reads), 2)
        self.assertEqual(model.reads[1].count('kind="dream_session"'), 1)
        self.assertIn(f"session {b},", model.reads[1])
        self.assertTrue(state.episodes(SCOPE, a))
        self.assertTrue(state.episodes(SCOPE, b))
        self.assertIn(str(a), self.st()["read"])
        self.assertIn(str(b), self.st()["read"])
        self.assertFalse(self.st().get("strikes"))

    def test_a_none_naming_one_conversation_answers_for_it_alone(self):
        a, b = self.convo(), self.convo()
        model = Model(reader=[none_for(b), episode(a)])
        self.go(model)
        self.assertEqual(len(model.reads), 2)
        self.assertIn(f"session {a},", model.reads[1])
        self.assertNotIn(f"session {b},", model.reads[1])
        self.assertIn(str(b), self.st()["read"])
        self.assertEqual(state.episodes(SCOPE, b), {})
        self.assertTrue(state.episodes(SCOPE, a))

    def test_a_bare_none_in_a_shared_call_answers_for_nobody(self):
        a, b = self.convo(), self.convo()
        model = Model(reader=['{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 3)
        self.assertIn(str(a), self.st()["read"])
        self.assertIn(str(b), self.st()["read"])
        self.assertFalse(self.st().get("strikes"))

    def test_read_alone_a_bare_none_is_a_reading(self):
        """The rule that ends it: a call of one conversation is about that one,
        so its `none` is its answer and it is not asked again."""
        sid = self.convo()
        model = Model(reader=['{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 1)
        self.assertIn(str(sid), self.st()["read"])

    def test_an_item_answers_for_its_conversation(self):
        a, b = self.convo(), self.convo()
        model = Model(
            reader=[candidate(a, source="model"), episode(b)],
            consolidator=["(prose)"],
        )
        self.go(model)
        self.assertEqual(len(model.reads), 2)
        self.assertIn(f"session {b},", model.reads[1])
        self.assertNotIn(f"session {a},", model.reads[1])

    def test_the_trace_counts_who_was_left_out(self):
        traced: list = []
        real = run.trace.event
        run.trace.event = lambda k, **f: traced.append((k, f))
        self.addCleanup(setattr, run.trace, "event", real)
        a, b = self.convo(), self.convo()
        self.go(Model(reader=[episode(a), episode(b)]))
        rows = [f for k, f in traced if k == "dream_read"]
        self.assertEqual([r.get("left_out") for r in rows], [1, 0])


class AMarkNothingWasWrittenForIsMovedBack(_Pass):
    """The repair for the marks that pass left behind: a mark no episode,
    waiting read or record reaches was moved over a conversation nobody wrote
    down."""

    def mark(self, sid, to):
        st = self.st()
        st.setdefault("read", {})[str(sid)] = to
        state.save(SCOPE, st)

    def test_a_mark_with_nothing_written_is_read_again(self):
        sid = self.convo()
        self.mark(sid, self.db.next_seq(sid))
        model = Model(reader=[episode(sid)])
        self.go(model)
        self.assertEqual(len(model.reads), 1)
        self.assertTrue(state.episodes(SCOPE, sid))

    def test_it_is_done_once(self):
        sid = self.convo()
        self.mark(sid, self.db.next_seq(sid))
        self.go(Model(reader=['{"op":"none"}']))
        model = Model(reader=[episode(sid)])
        self.go(model)
        self.assertEqual(model.reads, [])

    def test_a_mark_an_episode_reaches_is_left(self):
        sid = self.convo()
        to = self.db.next_seq(sid)
        state.write_episode(SCOPE, sid, 0, to, {"title": "t"})
        self.mark(sid, to)
        model = Model()
        self.go(model)
        self.assertEqual(model.reads, [])

    def test_a_gap_moves_it_back_to_where_the_writing_stops(self):
        sid = self.convo(said=("a", "b", "c"))
        state.write_episode(SCOPE, sid, 0, 2, {"title": "t"})
        state.write_episode(SCOPE, sid, 4, 6, {"title": "t2"})
        self.mark(sid, 6)
        self.assertEqual(state.reoffer_unwritten(SCOPE), 1)
        self.assertEqual(self.st()["read"][str(sid)], 2)

    def test_nothing_written_at_all_takes_the_mark_away(self):
        sid = self.convo()
        self.mark(sid, 2)
        self.assertEqual(state.reoffer_unwritten(SCOPE), 1)
        self.assertNotIn(str(sid), self.st().get("read") or {})

    def test_a_waiting_read_counts_as_written(self):
        sid = self.convo()
        state.write_inbox(SCOPE, sid, 0, 2, {"cands": []})
        self.mark(sid, 2)
        self.assertEqual(state.reoffer_unwritten(SCOPE), 0)
        self.assertEqual(self.st()["read"][str(sid)], 2)

    def test_a_record_counts_as_written(self):
        sid = self.convo()
        done = state.dream_dir(SCOPE) / "done"
        done.mkdir(parents=True, exist_ok=True)
        (done / f"{sid}-0-2.1795757100.json").write_text("{}")
        self.mark(sid, 2)
        self.assertEqual(state.reoffer_unwritten(SCOPE), 0)
        self.assertEqual(self.st()["read"][str(sid)], 2)

    def test_a_record_of_another_session_does_not(self):
        sid = self.convo()
        state.write_inbox(SCOPE, sid + 1, 0, 2, {"cands": []})
        self.mark(sid, 2)
        self.assertEqual(state.reoffer_unwritten(SCOPE), 1)


class ANoneIsNoAnswerForAPartOfALongConversation(_Pass):
    """The brief keeps `none` for a conversation with nothing in it, a greeting
    or a single command, and a part of one too long for a call is never that.
    """

    def test_a_none_for_one_part_is_struck_and_moves_nothing(self):
        self.app.window = 12_000
        sid = self.convo(said=("one", "two", "three", "four"), pad=900)
        model = Model(reader=['{"op":"none"}'])
        self.go(model)
        self.assertEqual(len(model.reads), 1, "its later parts wait")
        self.assertIn("part 1 of", model.reads[0])
        self.assertNotIn(str(sid), self.st().get("read") or {})
        self.assertEqual(self.st()["strikes"], {f"{sid}:0": 1})

    def test_an_episode_for_the_part_is_its_reading(self):
        self.app.window = 12_000
        sid = self.convo(said=("one", "two", "three", "four"), pad=900)
        model = Model(reader=[episode(sid)])
        self.go(model)
        self.assertGreater(len(model.reads), 1)
        self.assertIn(str(sid), self.st()["read"])
        self.assertFalse(self.st().get("strikes"))

    def test_an_item_for_the_part_is_its_reading_too(self):
        self.app.window = 12_000
        sid = self.convo(said=("one", "two", "three", "four"), pad=900)
        model = Model(reader=[candidate(sid, source="model")])
        self.go(model)
        self.assertGreater(len(model.reads), 1)
        self.assertIn(str(sid), self.st()["read"])
        self.assertFalse(self.st().get("strikes"))


class TheRepairWaitsForATypedPass(_Pass):
    """The repair runs where somebody typed `/dream`."""

    def test_the_daily_pass_moves_no_mark(self):
        sid = self.convo()
        st = self.st()
        st["read"] = {str(sid): self.db.next_seq(sid)}
        state.save(SCOPE, st)
        model = Model(reader=[episode(sid)])
        self.go(model, by_hand=False)
        self.assertEqual(model.reads, [])
        self.assertFalse(self.st().get(state.UNWRITTEN_CHECKED))
        self.assertIn(str(sid), self.st()["read"])
