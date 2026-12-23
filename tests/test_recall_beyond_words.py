"""Recall on more than the user's words, by meaning, and silently."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import memory_inject as M  # noqa: E402
from yvsai.core import provenance as P  # noqa: E402
from yvsai.store import memory_pages as MP  # noqa: E402
from yvsai.store.memory_pages import Memory  # noqa: E402
from yvsai.store.vectors import VectorIndex  # noqa: E402


def _person(text):
    return P.user_message(text)


class TheEnvelopesOwnWordsAreNotTheQuery(unittest.TestCase):
    """What an envelope says about itself is this program's wording, the same
    on every message of its tier."""

    TASK = "Sweep src/yvsai/tools for limits not read from a constant."

    def assertOnlyTheTask(self, message):
        basis, text = M.turn_basis([("user", message)])
        self.assertEqual(basis, "other")
        self.assertEqual(text, self.TASK)

    def test_a_childs_brief(self):
        self.assertOnlyTheTask(
            P.agent_brief(self.TASK, source="agent code-sweep")
        )

    def test_a_report(self):
        self.assertOnlyTheTask(
            P.agent_message(
                self.TASK, source="agent code-sweep", status="done", calls=3
            )
        )

    def test_a_peers_message(self):
        self.assertOnlyTheTask(
            P.peer_message(
                self.TASK, source="bravo-vega", did="moved theme.py"
            )
        )

    def test_a_finished_jobs_output(self):
        from yvsai.core.harness import job_notice

        self.assertOnlyTheTask(
            job_notice(
                job_id=3,
                command="make sweep",
                exit=0,
                elapsed=4,
                log="/tmp/job-3.log",
                output=self.TASK,
            )
        )


class OneMessageDecides(unittest.TestCase):
    def test_the_persons_turn_is_read_as_theirs(self):
        turns = [("user", _person("why is the cached price stale"))]
        self.assertEqual(
            M.turn_basis(turns), ("person", "why is the cached price stale")
        )

    def test_a_report_after_the_persons_turn_is_what_is_read(self):
        report = P.agent_message(
            "Found the calendar proxy bug in booking.py", "code-sweep"
        )
        turns = [
            ("user", _person("why is the cached price stale")),
            ("assistant", "spawning an agent"),
            ("user", report),
        ]
        basis, text = M.turn_basis(turns)
        self.assertEqual(basis, "other")
        self.assertEqual(text, "Found the calendar proxy bug in booking.py")
        # Never the user's previous words: that is the bug.
        self.assertNotIn("cached", text)

    def test_a_job_note_reads_its_output_not_its_boilerplate(self):
        from yvsai.core import harness

        note = harness.job_notice(
            job_id=3,
            command="make test",
            exit=1,
            elapsed=3,
            log="/tmp/x.log",
            output="FAILED test_cached_price",
        )
        basis, text = M.turn_basis([("user", note)])
        self.assertEqual(basis, "other")
        self.assertEqual(text, "FAILED test_cached_price")

    def test_a_peer_message_reads_the_message(self):
        from yvsai.core import roster

        note = roster.message_note(
            [{"from": "bravo-vega", "did": "x", "text": "stay off theme.py"}]
        )
        self.assertEqual(
            M.turn_basis([("user", note)])[1], "stay off theme.py"
        )

    def test_a_bare_note_is_read_as_its_sentence(self):
        note = P.system_note("[System: continue the loop on the cache]")
        basis, text = M.turn_basis([("user", note)])
        self.assertEqual(basis, "other")
        self.assertEqual(text, "continue the loop on the cache")

    def test_no_user_message_reads_nothing(self):
        self.assertEqual(M.turn_basis([("assistant", "hi")]), ("", ""))

    def test_a_long_other_text_is_cut_to_the_query_budget(self):
        from yvsai.backend import embedder as E

        report = P.agent_message("word " * 2000, "code-sweep")
        self.assertLessEqual(
            len(M.turn_basis([("user", report)])[1]), E.QUERY_CHARS
        )


def _store(test):
    d = Path(tempfile.mkdtemp(prefix="yvsai-meaning-"))
    test.addCleanup(shutil.rmtree, d, ignore_errors=True)
    mem = Memory(
        global_dir=d / "g",
        project_dir=d / "p",
        index_path=d / "index.db",
        scope="proj",
    )
    test.addCleanup(mem.close)
    mem.vectors = VectorIndex(d / "index.db")
    mem.vector_model = "fake"
    mem.test_global = d / "g"
    return mem


def _page(mem, slug, vec, scope="project", pin=False):
    if scope == "global":
        # A `project` page in the global store: the shape the fold of
        # the old `global` bucket left, which never reaches the tail.
        g = mem.test_global / "pages"
        g.mkdir(parents=True, exist_ok=True)
        (g / f"{slug}.md").write_text(
            "---\nkind: project\ntier: durable\nversion: 1\n"
            f"description: about {slug}\n---\n{slug} is a page\n"
        )
        mem.live_slugs()
    else:
        mem.write(
            "project",
            "durable",
            f"{slug.replace('-', ' ')} is a page",
            name=slug,
            pinned=pin,
            description=f"about {slug}",
        )
    mem.vectors.put(slug, "1", "fake", vec)


Q = [1.0, 0.0, 0.0]


class APageMustStandOut(unittest.TestCase):
    def setUp(self):
        self.mem = _store(self)

    def slugs(self, qvec=Q, exclude=()):
        return [
            h.slug for h in self.mem.recall_by_meaning(qvec, exclude=exclude)
        ]

    def test_a_page_that_leads_the_store_is_recalled(self):
        _page(self.mem, "near", [0.8, 0.6, 0.0])  # 0.8
        _page(self.mem, "middle", [0.5, 0.0, 0.866])  # 0.5
        _page(self.mem, "far", [0.1, 0.995, 0.0])  # 0.1
        self.assertEqual(self.slugs(), ["near"])
        self.assertAlmostEqual(self.mem.last_scores["near"], 0.8, places=3)

    def test_a_close_runner_up_means_no_page_stands_out(self):
        _page(self.mem, "near", [0.8, 0.6, 0.0])  # 0.8
        _page(self.mem, "also-near", [0.75, 0.0, 0.661])  # 0.75
        self.assertEqual(self.slugs(), [])

    def test_below_the_floor_nothing_is_recalled_however_it_leads(self):
        lo = MP.MEANING_FLOOR - 0.05
        _page(self.mem, "near", [lo, (1 - lo * lo) ** 0.5, 0.0])
        _page(self.mem, "far", [0.0, 0.0, 1.0])
        self.assertEqual(self.slugs(), [])

    def test_a_shown_page_gives_way_and_the_next_must_stand_out_too(self):
        _page(self.mem, "near", [0.9, 0.436, 0.0])  # 0.9
        _page(self.mem, "middle", [0.6, 0.0, 0.8])  # 0.6
        _page(self.mem, "far", [0.1, 0.995, 0.0])  # 0.1
        self.assertEqual(self.slugs(exclude={"near"}), ["middle"])

    def test_a_pinned_page_is_in_the_prompt_already(self):
        _page(self.mem, "near", [0.9, 0.436, 0.0], pin=True)
        _page(self.mem, "middle", [0.6, 0.0, 0.8])
        _page(self.mem, "far", [0.1, 0.995, 0.0])
        self.assertEqual(self.slugs(), ["middle"])

    def test_a_global_page_not_about_the_person_never_rides(self):
        _page(self.mem, "near", [0.9, 0.436, 0.0], scope="global")
        _page(self.mem, "far", [0.1, 0.995, 0.0])
        self.assertEqual(self.slugs(), [])

    def test_no_vector_no_recall(self):
        _page(self.mem, "near", [0.9, 0.436, 0.0])
        self.assertEqual(self.slugs(qvec=None), [])


class TheBlockSaysWhatItWasRecalledOn(unittest.TestCase):
    def setUp(self):
        self.mem = _store(self)
        _page(self.mem, "near", [0.8, 0.6, 0.0])
        _page(self.mem, "far", [0.1, 0.995, 0.0])
        # A page the WORDS reach and the meaning does not.
        self.mem.write(
            "project",
            "durable",
            "found calendar proxy bug booking words",
            name="wordy",
        )
        self.mem.vectors.put("wordy", "1", "fake", [0.0, 0.0, 1.0])

    def test_other_text_is_recalled_by_meaning_alone(self):
        block, _seen, shown = M.build_injection(
            self.mem,
            "found calendar proxy bug booking",
            self.mem.live_marks(),
            qvec=Q,
            basis="other",
        )
        self.assertEqual(shown, {"near"})
        self.assertIn("by meaning", block)
        self.assertNotIn("words of this message", block)

    def test_without_a_vector_other_text_recalls_nothing(self):
        block, _seen, shown = M.build_injection(
            self.mem,
            "found calendar proxy bug booking",
            self.mem.live_marks(),
            qvec=None,
            basis="other",
        )
        self.assertEqual(shown, set())
        self.assertEqual(block, "")

    def test_the_persons_words_keep_the_gate(self):
        block, _seen, shown = M.build_injection(
            self.mem,
            "found calendar proxy bug booking",
            self.mem.live_marks(),
            qvec=None,
        )
        self.assertIn("wordy", shown)
        self.assertIn("words of this message", block)


# -- through a real `_send` -------------------------------------------------


class FakeEmbeddings:
    """What the session asks of the service, over a word table: a text holding
    `cue` lands on the `near` page, anything else nowhere."""

    def __init__(self, mem, cue):
        self.cue = cue
        self.active = True
        self.queried: list[str] = []
        self._corpora: dict = {}
        mem.embed_text = None

        class _E:
            running = True

        self.embedder = _E()

    def _vec(self, text):
        self.queried.append(text)
        return list(Q) if self.cue in text else [0.0, 0.0, 1.0]

    def turn_vector(self, text):
        return self._vec(text) if text else None

    def work_vector(self, text):
        return self._vec(text) if text else None

    def take_notice(self):
        return ""

    def rank_corpus(self, *a, **kw):
        return []

    def want(self, *a, **kw):
        pass


class _Home(unittest.TestCase):
    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def session(self, replies):
        from yvsai.core.memory_boot import open_memory
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "pages_memory": True, "embeddings": False}
        s.srv.state.running = True
        s._session_id = None
        s.pages_mem = open_memory("proj")
        self.addCleanup(s.pages_mem.close)
        s.pages_mem.vectors = VectorIndex(s.pages_mem.index.path)
        s.pages_mem.vector_model = "fake"
        s.embeddings = None
        self.sent: list[list] = []
        script = list(replies)
        sent = self.sent

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                if kw.get("kind") != "turn":
                    from yvsai.core.client import Stats

                    return "", Stats(), []
                sent.append(list(messages))
                return script.pop(0) if script else _done()

        s.client = Client()
        return s

    @staticmethod
    def texts(request):
        out = []
        for m in request:
            c = m.content
            if isinstance(c, list):
                c = " ".join(
                    p.get("text", "") for p in c if isinstance(p, dict)
                )
            out.append(str(c or ""))
        return out


def _done():
    from yvsai.core.client import Stats

    return "done", Stats(), []


def _fill(mem):
    _page(mem, "near", [0.8, 0.6, 0.0])
    _page(mem, "far", [0.1, 0.995, 0.0])
    for i in range(6):  # an idf for bm25
        mem.write("project", "durable", "unrelated filler words", name=f"f{i}")
        mem.vectors.put(f"f{i}", "1", "fake", [0.0, 1.0, 0.0])


class AWakeTurnReadsWhatWokeIt(_Home):
    def test_stale_words_are_not_matched_without_the_vector(self):
        from yvsai.core.session import Message

        s = self.session([_done(), _done()])
        _fill(s.pages_mem)
        # A page the user's words reach through the keyword gate.
        s.pages_mem.write(
            "project",
            "durable",
            "the cached price stale booking rule",
            name="cached-price",
        )
        s.pages_mem.vectors.put("cached-price", "1", "fake", [0, 0, 1.0])
        s._memory_seen = s.pages_mem.live_marks()
        s._send("hi")
        s._remember_turn(
            Message("user", _person("why is the cached price stale booking"))
        )
        s._remember_turn(Message("assistant", "an agent is on it"))
        s._remember_turn(
            Message("user", P.agent_message("all finished", "code-sweep"))
        )
        s._send("", append=False)
        last = " ".join(self.texts(self.sent[-1]))
        self.assertNotIn("cached-price:", last)

    def test_a_report_recalls_the_page_it_stands_near(self):
        from yvsai.core.session import Message

        s = self.session([_done()])
        _fill(s.pages_mem)
        s._memory_seen = s.pages_mem.live_marks()
        s.embeddings = FakeEmbeddings(s.pages_mem, cue="proxy")
        s._remember_turn(
            Message(
                "user", P.agent_message("the proxy port is wrong", "sweep")
            )
        )
        s._send("", append=False)
        last = " ".join(self.texts(self.sent[-1]))
        self.assertIn("- near:", last)
        self.assertIn("by meaning", last)
        self.assertIn("near", s._retrieval_shown)


class TheModelsWorkRecallsMidTurn(_Home):
    def call(self):
        from yvsai.core.client import Stats

        return (
            "Checking the proxy port configuration before I change it.",
            Stats(),
            [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "todo", "arguments": "{}"},
                }
            ],
        )

    def test_the_page_rides_the_next_rounds_request(self):
        s = self.session([self.call(), _done()])
        _fill(s.pages_mem)
        s._memory_seen = s.pages_mem.live_marks()
        s.embeddings = FakeEmbeddings(s.pages_mem, cue="proxy")
        s._send("go ahead")
        self.assertEqual(len(self.sent), 2)
        first = " ".join(self.texts(self.sent[0]))
        second = " ".join(self.texts(self.sent[1]))
        self.assertNotIn("- near:", first)
        self.assertIn("- near:", second)
        self.assertIn("what you are doing", second)
        self.assertIn("near", s._retrieval_shown)
        # Asked of the model's prose, not of the user's words.
        self.assertTrue(
            any("proxy port configuration" in q for q in s.embeddings.queried)
        )

    def test_a_round_whose_prose_stands_near_nothing_recalls_nothing(self):
        s = self.session([self.call(), _done()])
        _fill(s.pages_mem)
        s._memory_seen = s.pages_mem.live_marks()
        s.embeddings = FakeEmbeddings(s.pages_mem, cue="no-such-cue")
        s._send("go ahead")
        second = " ".join(self.texts(self.sent[1]))
        self.assertNotIn("- near:", second)

    def test_without_the_embedder_the_round_says_nothing(self):
        s = self.session([self.call(), _done()])
        _fill(s.pages_mem)
        s._memory_seen = s.pages_mem.live_marks()
        s._send("go ahead")
        second = " ".join(self.texts(self.sent[1]))
        self.assertNotIn("- near:", second)


class TheModelsOwnSaveIsNotRecalledToIt(_Home):
    def test_a_page_this_session_wrote_is_in_the_window(self):
        s = self.session([])
        s._page_written("wrote near", staged=False, slug="near")
        self.assertIn("near", s._retrieval_shown)


if __name__ == "__main__":
    unittest.main()
