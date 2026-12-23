from __future__ import annotations

import json
import threading
import time
import unittest
from types import SimpleNamespace as NS

from tests.test_dream_consolidate import _Mem, cand
from tests.test_dream_run import Model, _Pass, candidate
from yvsai import paths
from yvsai.backend import providers as prov
from yvsai.core.client import ChatClient
from yvsai.core.dream import consolidate as C
from yvsai.core.dream import read
from yvsai.core.dream import run
from yvsai.store.pages import PageStore


class Slow:
    """A model that takes a moment and counts how many calls it holds."""

    def __init__(self, model, delay=0.15):
        self.model = model
        self.delay = delay
        self.lock = threading.Lock()
        self.now = 0
        self.most = 0

    def __call__(self, system, user):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            time.sleep(self.delay)
            return self.model(system, user)
        finally:
            with self.lock:
                self.now -= 1


# A hosted provider.
HOSTED = prov.Provider(name="p", base_url="https://x/v1", model="m")


def _batch(*sids):
    return NS(parts=[NS(owed=NS(session_id=s)) for s in sids])


class AWaveNeverHoldsOneConversationTwice(unittest.TestCase):
    def test_a_later_part_waits_for_the_earlier_one(self):
        q = [_batch(1), _batch(2), _batch(1), _batch(3), _batch(4)]
        taken, rest = run._wave(q, 4)
        self.assertEqual(taken, [q[0], q[1], q[3], q[4]])
        self.assertEqual(rest, [q[2]])

    def test_a_shared_batch_waits_behind_any_of_its_sessions(self):
        q = [_batch(1), _batch(2, 1), _batch(3)]
        taken, rest = run._wave(q, 4)
        self.assertEqual(taken, [q[0], q[2]])
        self.assertEqual(rest, [q[1]])

    def test_a_wave_is_at_most_as_wide_as_asked(self):
        q = [_batch(i) for i in range(6)]
        taken, rest = run._wave(q, 4)
        self.assertEqual(taken, q[:4])
        self.assertEqual(rest, q[4:])
        self.assertEqual(run._wave(q, 1), (q[:1], q[1:]))


class TogetherRunsOnThreadsThatDoNotHoldTheExit(unittest.TestCase):
    """Quitting yvsai mid-pass must not wait out the calls in flight, which is
    what a ThreadPoolExecutor's workers do at exit."""

    def test_results_in_order_errors_in_place_and_daemon_threads(self):
        def boom():
            raise ValueError("x")

        got = run._together(
            [
                lambda: 1,
                boom,
                lambda: threading.current_thread().daemon,
            ],
            2,
        )
        self.assertEqual(got[0], (1, None))
        self.assertIsInstance(got[1][1], ValueError)
        self.assertEqual(got[2], (True, None))

    def test_no_more_at_once_than_its_width(self):
        meet = threading.Barrier(3, timeout=10)
        slow = Slow(lambda s, u: meet.wait(), 0.0)
        got = run._together([lambda: slow("", "") for _ in range(6)], 3)
        self.assertTrue(all(e is None for _, e in got), got)
        self.assertEqual(slow.most, 3)


class _Recorder(ChatClient):
    lock = threading.Lock()
    ids: list[int] = []
    now = 0
    most = 0
    meet = None

    def stream_chat(self, msgs, cs, **kw):
        cls = type(self)
        with cls.lock:
            cls.ids.append(id(self))
            cls.now += 1
            cls.most = max(cls.most, cls.now)
        if cls.meet is not None:
            cls.meet.wait()
        else:
            time.sleep(0.05)
        with cls.lock:
            cls.now -= 1
        return '{"op":"none"}', NS(finish="stop"), []


class EachCallHasItsOwnClient(_Pass):
    def setUp(self):
        super().setUp()
        _Recorder.ids, _Recorder.now, _Recorder.most = [], 0, 0
        _Recorder.meet = None
        self.orig = _Recorder("http://127.0.0.1:9/v1", api_key="k")

    def ask_many(self, remote, n=8):
        self.app._reviewer_client = lambda want: (self.orig, remote, "m")
        ask = run.ask_for(self.app)
        ths = [
            threading.Thread(target=ask, args=("sys", "usr")) for _ in range(n)
        ]
        for th in ths:
            th.start()
        for th in ths:
            th.join(10)

    def test_concurrent_calls_never_share_a_client(self):
        self.ask_many(HOSTED, n=3)
        self.assertEqual(len(_Recorder.ids), 3)
        self.assertEqual(len(set(_Recorder.ids)), 3)
        self.assertNotIn(id(self.orig), _Recorder.ids)

    def test_a_hosted_model_holds_at_most_parallel_calls(self):
        _Recorder.meet = threading.Barrier(run.PARALLEL, timeout=10)
        self.ask_many(HOSTED)
        self.assertEqual(_Recorder.most, run.PARALLEL)

    def test_a_local_model_holds_one(self):
        self.ask_many(None, n=3)
        self.assertEqual(_Recorder.most, 1)


class ReadingRunsInWaves(_Pass):
    def setUp(self):
        super().setUp()
        real = run.READ_SESSIONS
        run.READ_SESSIONS = 1
        self.addCleanup(setattr, run, "READ_SESSIONS", real)

    def test_several_reader_calls_at_once_when_hosted(self):
        self.app.remote = object()
        sids = [self.convo(said=(f"topic {i} words",)) for i in range(6)]
        meet = threading.Barrier(2, timeout=10)
        model = Model()

        def paired(system, user):
            if system == read.reader_system():
                meet.wait()
            return model(system, user)

        slow = Slow(paired, 0.0)
        self.go(slow)
        self.assertGreater(slow.most, 1)
        self.assertLessEqual(slow.most, run.PARALLEL)
        for sid in sids:
            self.assertIn(str(sid), self.st()["read"])

    def test_a_local_model_reads_one_at_a_time(self):
        for i in range(4):
            self.convo(said=(f"topic {i} words",))
        slow = Slow(Model())
        self.go(slow)
        self.assertEqual(slow.most, 1)

    def test_one_failed_call_keeps_what_the_rest_of_its_wave_read(self):
        self.app.remote = object()
        sids = [self.convo(said=(f"topic {i} words",)) for i in range(4)]

        def model(system, user):
            if system == read.reader_system() and "topic 1 words" in user:
                raise RuntimeError("HTTP 500")
            return '{"op":"none"}', "stop"

        self.go(Slow(model))
        marks = self.st()["read"]
        self.assertNotIn(str(sids[1]), marks)
        for sid in (sids[0], sids[2], sids[3]):
            self.assertIn(str(sid), marks)
        self.assertIn("HTTP 500", self.st()["last_error"])

    def test_the_label_counts_the_calls_sent(self):
        self.app.remote = object()
        for i in range(6):
            self.convo(said=(f"topic {i} words",))
        self.go(Slow(Model(), 0.02))
        self.assertIn("dreaming · reading 4/6", self.app.labels)
        self.assertIn("dreaming · reading 6/6", self.app.labels)


class _Walk(_Pass):
    """Three projects with a conversation each, and the terminal's own with
    none, walked by `/dream all` against a slow stub."""

    SCOPES = ("p-one", "p-two", "p-three")

    def setUp(self):
        super().setUp()
        self.model = Model(
            reader=[
                candidate(
                    None,
                    name="fact",
                    source="model",
                    about="project",
                    kind="project",
                    body="a fact",
                )
            ],
            consolidator=[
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
            ],
        )
        self.slow = Slow(self.model)
        real = run.ask_for
        run.ask_for = lambda app: self.slow
        self.addCleanup(setattr, run, "ask_for", real)
        real_say = run._sayer
        run._sayer = lambda app: app.said.append
        self.addCleanup(setattr, run, "_sayer", real_say)
        # The walk's closing row, its projects' lines behind it.
        real_row = run._row_sayer

        def row(app):
            def say(text, lines=(), mark="⧫"):
                app.said.append(text)
                app.folded = list(lines)

            return say

        run._row_sayer = row
        self.addCleanup(setattr, run, "_row_sayer", real_row)
        for scope in self.SCOPES:
            self.convo(scope=scope)

    def walk(self):
        run.dream_now(self.app, all_projects=True, send_local=True)
        self.app._dream_thread.join(20)
        self.assertFalse(self.app._dream_thread.is_alive())


class ProjectsRunSideBySide(_Walk):
    def test_hosted_projects_overlap_and_each_lands_in_its_own_store(self):
        self.app.remote = object()
        self.walk()
        self.assertGreater(self.slow.most, 1)
        for scope in self.SCOPES:
            self.assertIsNotNone(
                PageStore(paths.project_memory_dir(scope)).read("fact"), scope
            )
            self.assertTrue(self.st(scope)["caught_up"], scope)
        self.assertTrue(
            any("projects at once" in lab for lab in self.app.labels),
            self.app.labels,
        )
        self.assertEqual(self.app._background_label, "")

    def test_a_local_model_walks_one_project_at_a_time(self):
        self.walk()
        self.assertEqual(self.slow.most, 1)

    def test_each_line_names_its_project_and_one_line_ends_the_walk(self):
        self.app.remote = object()
        self.walk()
        said = self.app.said
        # Each project's line is behind the closing row, not a row of
        # its own.
        for scope in self.SCOPES:
            self.assertIn(f"{scope}: 1 change", self.app.folded)
        self.assertFalse(any("dreaming done" in ln for ln in said), said)
        self.assertFalse(any("nothing new" in ln for ln in said), said)
        self.assertEqual(said[-1], "finished: 4 projects, 3 changes")


class AProviderErrorEndsTheWalk(_Walk):
    """A 429 or a 402 is the provider's, not a project's: every project after
    it would stop on its first call, each with a line of its own."""

    def setUp(self):
        super().setUp()
        self.model.reader = [RuntimeError("HTTP 429: rate limited")]

    def test_no_project_is_started_after_one_stops(self):
        self.walk()
        self.assertEqual(len(self.model.reads), 1)
        stopped = [ln for ln in self.app.said if "429" in ln]
        self.assertEqual(len(stopped), 1, self.app.said)
        self.assertEqual(
            self.app.said[-1],
            "stopped: 2 of 4 projects looked at, 0 changes "
            "— /dream all again carries on",
        )


class APageChangedAfterItWasShown(_Mem):
    """Refused, and sent back, since next round shows the page as it is."""

    def edit(self, seen):
        return C.apply(
            self.mem,
            [
                {
                    "op": "edit",
                    "name": "p",
                    "body": "the first text, and a correction",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
            shown={"p"},
            seen=seen,
        )

    def setUp(self):
        super().setUp()
        self.mem.write("project", "durable", "the first text", name="p")
        self.seen = {"p": C.mark(self.mem.read("p"))}

    def test_an_edit_from_a_stale_text_is_refused_and_sent_back(self):
        self.mem.write(
            "project", "durable", "the text another sorter wrote", name="p"
        )
        out = self.edit(self.seen)
        self.assertEqual(out.lines, [])
        self.assertIn("changed after it was shown", out.refused[0])
        self.assertIn("c1", out.again)
        self.assertIn("c1", out.raced)
        self.assertIn("another sorter", self.mem.read("p").body)

    def test_unchanged_it_is_edited(self):
        out = self.edit(self.seen)
        self.assertEqual(out.refused, [])
        self.assertIn("a correction", self.mem.read("p").body)

    def test_its_own_edit_does_not_stale_its_next_op(self):
        out = C.apply(
            self.mem,
            [
                {
                    "op": "edit",
                    "name": "p",
                    "body": "the first text, and a correction",
                    "from": ["c1"],
                },
                {
                    "op": "forget",
                    "name": "p",
                    "why": "c2 says it is wrong now",
                    "from": ["c2"],
                },
            ],
            [cand(1), cand(2, at="2099-01-01 09:00")],
            shown={"p"},
            seen=self.seen,
        )
        self.assertFalse(
            any("changed after" in r for r in out.refused), out.refused
        )


class TheSortingAppliesUnderOneLock(_Pass):
    """The check above and the write after it are one step: two projects'
    sorters apply one at a time in this process."""

    def test_apply_holds_the_lock(self):
        held = []
        real = C.apply

        def spy(*a, **kw):
            held.append(run._APPLY_LOCK.locked())
            return real(*a, **kw)

        C.apply = spy
        self.addCleanup(setattr, C, "apply", real)
        sid = self.convo()
        self.go(
            Model(
                reader=[
                    candidate(
                        sid, source="model", about="project", kind="project"
                    )
                ]
            )
        )
        # Once a round: the stub's bare "none" cites nothing, so the
        # item goes back and is sorted again.
        self.assertTrue(held)
        self.assertTrue(all(held), held)

    def test_the_marks_of_what_was_shown_reach_apply(self):
        got, persons = [], []
        real = C.apply

        def spy(*a, **kw):
            got.append(kw.get("seen"))
            persons.append(kw.get("person_pages"))
            return real(*a, **kw)

        C.apply = spy
        self.addCleanup(setattr, C, "apply", real)
        self.mem.write("project", "durable", "use uv, never pip", name="uv")
        sid = self.convo()
        self.go(
            Model(
                reader=[
                    candidate(
                        sid,
                        name="uv",
                        source="model",
                        about="project",
                        kind="project",
                    )
                ]
            )
        )
        self.assertEqual(got[0], {"uv": C.mark(self.mem.read("uv"))})
        # The global store as the call found it: empty here, and never
        # None, which would switch the user-page guard off.
        self.assertEqual(persons[0], frozenset())


if __name__ == "__main__":
    unittest.main()


class TwoSortersOverOneGlobalStore(unittest.TestCase):
    """Two projects' `Memory`, as `run._open` builds them: one global folder,
    two project folders, two indexes."""

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from tests import sandbox_home
        from yvsai.store.memory_pages import Memory

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-dpar-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        sandbox_home(self, self.home)

        def opened(name):
            mem = Memory(
                global_dir=self.home / "g",
                project_dir=self.home / name,
                index_path=self.home / f"{name}.db",
                scope=name,
            )
            self.addCleanup(mem.close)
            return mem

        self.a = opened("a")
        self.b = opened("b")

    def a_writes(self):
        self.a.write(
            "feedback",
            "durable",
            "Reply in English, whatever language the question is in.",
            name="english-only-replies",
            store="global",
        )

    def b_writes(self, person, **d):
        said = "always reply to me in english please"
        return C.apply(
            self.b,
            [
                {
                    "op": "write",
                    "name": "reply-in-english",
                    "type": "preference",
                    "rule": said,
                    "meaning": "English replies",
                    "from": ["c1"],
                    **d,
                }
            ],
            [
                cand(
                    1,
                    about="person",
                    kind="feedback",
                    type="preference",
                    source="you",
                    said=said,
                )
            ],
            shown=set(),
            person_pages=person,
        )

    def test_one_reads_what_the_other_wrote(self):
        self.a_writes()
        self.assertIsNotNone(self.b.read("english-only-replies"))
        hits = [h.slug for h in self.b.search("reply in english")]
        self.assertIn("english-only-replies", hits)

    def test_a_new_page_about_the_person_waits_for_the_next_round(self):
        before = C.person_pages(self.b)
        self.a_writes()
        out = self.b_writes(before)
        self.assertEqual(out.lines, [])
        self.assertIn("english-only-replies", out.refused[0])
        self.assertIn("c1", out.again)
        self.assertIn("c1", out.raced)
        self.assertIsNone(self.b.read("reply-in-english"))

    def test_with_nothing_added_meanwhile_it_is_written(self):
        out = self.b_writes(C.person_pages(self.b))
        self.assertEqual(out.refused, [])
        self.assertIsNotNone(self.b.read("reply-in-english"))

    def test_a_project_page_is_not_held_by_the_global_store(self):
        before = C.person_pages(self.b)
        self.a_writes()
        out = C.apply(
            self.b,
            [
                {
                    "op": "write",
                    "name": "build-needs-cuda",
                    "type": "fact",
                    "what": "the build needs CUDA 12.4",
                    "from": ["c1"],
                }
            ],
            [cand(1)],
            shown=set(),
            person_pages=before,
        )
        self.assertEqual(out.refused, [])
        self.assertIsNotNone(self.b.read("build-needs-cuda"))


class ARaceSpendsNoTry(unittest.TestCase):
    """A candidate gets `run.PASSES` tries before it is set down passed over."""

    def sort(self, raced):
        out = C.Outcome(again={"c1": "the page changed"})
        if raced:
            out.raced.add("c1")
        return run._sorted([{"name": "x"}], [{"id": "c1"}], out, True)

    def test_a_race_is_sent_back_with_its_tries_untouched(self):
        judged, left = self.sort(raced=True)
        self.assertEqual(judged, [])
        self.assertEqual(left[0].get("passes", 0), 0)
        self.assertEqual(left[0]["refused"], "the page changed")

    def test_any_other_recoverable_refusal_spends_one(self):
        _, left = self.sort(raced=False)
        self.assertEqual(left[0]["passes"], 1)
