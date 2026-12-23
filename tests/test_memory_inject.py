"""Auto-injection: the tail block that surfaces memory alongside a user turn."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from yvsai.core.memory_inject import build_injection, query_from_turns
from yvsai.store.memory_pages import Memory


class QueryFromTurns(unittest.TestCase):
    def test_the_query_is_what_the_person_said(self):
        """The model's own text is NOT pooled in."""
        turns = [
            ("assistant", "you run the widget script"),
            ("user", "how do I deploy the proxy?"),
        ]
        q = query_from_turns(turns)
        self.assertIn("deploy", q)
        self.assertNotIn("widget", q)

    def test_a_harness_note_is_not_a_turn(self):
        turns = [
            ("user", "[System: the permission mode is now yolo — shell ok]"),
        ]
        self.assertEqual(query_from_turns(turns).strip(), "")

    def test_a_phone_turn_is_the_persons_words_behind_the_note(self):
        """The Telegram note rides IN FRONT of what the user typed, in the same
        role=user message: `[System: sent from Telegram …]
        <user_message_…>check the cached price</…>`."""
        from yvsai.core.memory_inject import person_said

        text = (
            "[2026-08-28 21:14 CEST] [System: sent from Telegram. To "
            "answer, use remote_message_user — write for a phone: short.] "
            "<user_message_ac54>\ncheck the cached price again\n"
            "</user_message_ac54>"
        )
        self.assertEqual(person_said(text), "check the cached price again")
        q = query_from_turns([("user", text)])
        self.assertIn("cached", q)
        self.assertNotIn("telegram", q)
        # A note with nothing behind it is still not a turn.
        self.assertEqual(person_said("[System: the mode is now yolo]"), "")

    def test_the_envelope_decides_whose_words_these_are(self):
        """Read off the STORED shape, because the stripped one cannot tell a
        phone turn from a command receipt: both open with a note and carry text
        under it."""
        from yvsai.core.memory_inject import person_said

        receipt = (
            "[System: the user ran /compact here]\n"
            "conversation is too short to compact"
        )
        self.assertEqual(person_said(receipt), "")
        mid_turn = (
            "[System: sent mid-turn, about the work in progress.]\n"
            "<user_message_6c22>\n[2026-08-29 15:06 CEST] if all clean "
            "merge to main\n</user_message_6c22>"
        )
        self.assertEqual(person_said(mid_turn), "if all clean merge to main")
        relayed = (
            '<user_message_9a1b from="agent alpha">\nrun the tests\n'
            "</user_message_9a1b>"
        )
        self.assertEqual(person_said(relayed), "")
        report = (
            '<agent_message_85cc from="agent fa0bca86">\nThis is a '
            "report from another agent.\n\nResearch delivered.\n"
            "</agent_message_85cc>"
        )
        self.assertEqual(person_said(report), "")
        plain = "[2026-08-23 19:50 CEST] how do I deploy the proxy?"
        self.assertEqual(person_said(plain), "how do I deploy the proxy?")
        self.assertEqual(person_said("hi there"), "hi there")

    def test_the_sentence_for_the_embedder_is_the_last_messages(self):
        """The vector reads the sentence and the query its content words, and
        both read the LAST user-role message."""
        from yvsai.core.memory_inject import turn_basis

        turns = [
            ("user", "how do I deploy the proxy?"),
            ("assistant", "like this"),
            ("user", "[System: the user ran /compact here]\ntoo short"),
        ]
        basis, text = turn_basis(turns)
        self.assertEqual(basis, "other")
        self.assertNotIn("deploy", text)
        self.assertEqual(
            turn_basis(turns[:2]), ("person", "how do I deploy the proxy?")
        )

    def test_drops_stopwords(self):
        q = query_from_turns([("user", "the a of and to")])
        self.assertEqual(q.strip(), "")

    def test_limited_to_last_n_turns(self):
        turns = [("user", f"topic{i}") for i in range(10)]
        q = query_from_turns(turns, n=3)
        self.assertIn("topic9", q)
        self.assertNotIn("topic0", q)


class TheGate(unittest.TestCase):
    """Injection is quiet unless a page genuinely matches."""

    def setUp(self):
        from tests import memstore

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-gate-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        memstore.fill(self.mem)
        # Everything is "seen" so only the relevance half speaks.
        self.seen = self.mem.live_marks()

    def block(self, said: str) -> str:
        q = query_from_turns([("user", said)])
        block, *_ = build_injection(self.mem, q, self.seen)
        return block

    def test_small_talk_injects_nothing(self):
        for said in (
            "hi",
            "ok",
            "u should know by now",
            "check where we stopped",
            "what was my last request",
        ):
            self.assertEqual(self.block(said), "", said)

    def test_a_question_about_the_project_injects_its_page(self):
        # Exact words: FTS5 does not stem, so "fields" is not "field".
        self.assertIn(
            "pydantic-aliased-fields",
            self.block("adding a field to a pydantic v2 model"),
        )
        self.assertIn(
            "ordersmcp-deploy-facts", self.block("deploy facts http transport")
        )

    def test_a_pinned_page_is_never_injected(self):
        # The profile's own words, so it matches as strongly as a page
        # can and the only thing keeping it out is the pin.
        said = "use Europe/Oslo for today, scheduling and cron times"
        hits = self.mem.retrieve(query_from_turns([("user", said)]), k=2)
        self.assertIn("user-profile", [h.slug for h in hits])  # control
        self.assertNotIn("user-profile", self.block(said))


class BuildInjection(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-inj-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def test_relevant_page_is_surfaced(self):
        self.mem.write(
            "fact", "durable", "deploy the proxy with care", name="a"
        )
        block, *_ = build_injection(self.mem, "deploy proxy", set())
        self.assertIn("deploy the proxy", block)

    def test_relevance_fires_even_when_page_already_seen(self):
        # The bug this pins: a page present at boot is in
        # `seen_for_new` (so it is not "new")
        self.mem.write(
            "fact", "durable", "deploy the proxy with care", name="a"
        )
        block, *_ = build_injection(
            self.mem, "deploy proxy", seen_for_new={"a"}, recently_shown=set()
        )
        self.assertIn("- a:", block)
        self.assertIn("deploy the proxy", block)

    def test_the_block_is_harness_marked_and_names_the_next_step(self):
        self.mem.write("fact", "durable", "deploy the proxy", name="a")
        block, *_ = build_injection(self.mem, "deploy proxy", set())
        self.assertTrue(block.startswith("<system_note_"))
        self.assertIn("memory_read", block)

    def test_recently_shown_page_is_skipped(self):
        self.mem.write("fact", "durable", "deploy the proxy", name="a")
        block, *_ = build_injection(
            self.mem, "deploy proxy", seen_for_new={"a"}, recently_shown={"a"}
        )
        self.assertEqual(block, "")

    def test_nothing_relevant_is_quiet(self):
        self.mem.write("fact", "durable", "deploy the proxy", name="a")
        block, *_ = build_injection(self.mem, "zxcvbnm", {"a"})
        self.assertEqual(block, "")

    def test_new_page_is_surfaced_with_author(self):
        self.mem.write(
            "fact", "durable", "child finding", name="a", author="sub-agent r1"
        )
        block, seen, _shown = build_injection(self.mem, "", set())
        self.assertIn("sub-agent r1", block)
        # `slug@version`, because a set of bare slugs cannot say "seen
        # at version 2" and a page saved over is news the reader needs
        # most.
        self.assertIn("a@1", seen)

    def test_new_page_not_surfaced_twice(self):
        self.mem.write("fact", "durable", "child finding", name="a")
        _b, seen, _shown = build_injection(self.mem, "", set())
        block2, *_ = build_injection(self.mem, "", seen)
        self.assertEqual(block2, "")

    def test_shown_set_is_returned(self):
        self.mem.write("fact", "durable", "deploy the proxy", name="a")
        _b, _seen, shown = build_injection(self.mem, "deploy proxy", {"a"})
        self.assertIn("a", shown)

    def test_block_is_harness_marked(self):
        self.mem.write("fact", "durable", "deploy the proxy", name="a")
        block, *_ = build_injection(self.mem, "deploy proxy", set())
        self.assertIn("[", block)  # a bracketed harness marker
        self.assertRegex(block.lower(), r"memory")

    def test_interpolated_text_is_escaped(self):
        # rich markup in a page body must not reach the renderer live
        self.mem.write("fact", "durable", "deploy [/] the proxy tag", name="a")
        block, *_ = build_injection(self.mem, "deploy proxy tag", set())
        self.assertIn("\\[/]", block)


class SurfaceOncePerSession(unittest.TestCase):
    """A relevant page surfaces at most once a session (the model then has it
    in context); the shown set accumulates, unlike the old rolling window."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-once-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.mem.write(
            "fact", "durable", "deploy the proxy carefully", name="a"
        )

    def test_the_same_page_is_not_surfaced_twice(self):
        seen = self.mem.live_slugs()
        shown_set: set = set()
        b1, _s, shown = build_injection(
            self.mem, "deploy proxy", seen, shown_set
        )
        self.assertIn("- a:", b1)
        shown_set |= shown  # what the app accumulates
        b2, *_ = build_injection(self.mem, "deploy proxy", seen, shown_set)
        self.assertEqual(b2, "")  # already shown this session

    def test_clearing_the_set_lets_it_surface_again(self):
        seen = self.mem.live_slugs()
        shown_set: set = set()
        _b, _s, shown = build_injection(
            self.mem, "deploy proxy", seen, shown_set
        )
        shown_set |= shown
        shown_set.clear()  # what compaction does
        b, *_ = build_injection(self.mem, "deploy proxy", seen, shown_set)
        self.assertIn("- a:", b)


class APeerIsNotYou(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-peer-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def test_this_process_has_a_name_to_write_under(self):
        from yvsai.core import identity

        who = identity.whoami()
        self.assertTrue(who.strip(), "a write has to be attributable")
        self.assertNotEqual(who, "you", "'you' names whoever is reading")

    def test_it_is_stable_within_a_process(self):
        from yvsai.core import identity

        self.assertEqual(identity.whoami(), identity.whoami())

    def test_my_own_page_is_not_announced_as_somebody_elses(self):
        from yvsai.core import identity

        self.mem.write(
            "fact", "durable", "mine", name="a", author=identity.whoami()
        )
        block, *_ = build_injection(self.mem, "", set())
        self.assertIn("a:", block)
        self.assertNotIn("from ", block.split("\n", 1)[1])

    def test_a_peer_page_names_the_peer(self):
        self.mem.write(
            "fact", "durable", "theirs", name="b", author="session 9f2c1a04"
        )
        block, *_ = build_injection(self.mem, "", set())
        self.assertIn("session 9f2c1a04", block)

    def test_the_header_does_not_claim_a_peer_page_as_yours(self):
        """'memory from your own store' is false the moment a peer writes into
        it, and the header is the sentence the model reasons from."""
        self.mem.write(
            "fact", "durable", "theirs", name="b", author="session 9f2c1a04"
        )
        block, *_ = build_injection(self.mem, "", set())
        head = block.split("\n", 1)[0]
        self.assertNotIn("your own store", head)


if __name__ == "__main__":
    unittest.main()


class TheGateReadsTheWholePage(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-gate-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)

    def test_a_page_matched_by_its_description_injects(self):
        self.mem.write(
            "project",
            "durable",
            "the body says something else entirely",
            name="serial-suite",
            description="the playwright suite runs serially",
        )
        # Seen already, so the line is retrieval and not the one-time
        # "new" announcement, which would surface it whatever the
        # query.
        block, *_ = build_injection(
            self.mem,
            "why does playwright run serially",
            self.mem.live_marks(),
        )
        self.assertIn("- serial-suite:", block)

    def test_a_page_matched_by_its_name_injects(self):
        self.mem.write(
            "project",
            "durable",
            "give the app a callback so the subcommand dispatches",
            name="typer-command-flattening",
            description="a line",
        )
        block, *_ = build_injection(
            self.mem, "the typer flattening bug again", self.mem.live_marks()
        )
        self.assertIn("- typer-command-flattening:", block)


class TheVetoRunsOnTheFirstTurn(unittest.TestCase):
    """A page with no vector was "unmeasured is kept"."""

    def setUp(self):
        from yvsai.store.vectors import VectorIndex

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-veto-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.mem.vectors = VectorIndex(self.dir / "index.db")
        self.mem.vector_model = "fake"
        self.embedded: list[str] = []

        def embed(text: str):
            self.embedded.append(text)
            # Orthogonal to the query for the widget page and for
            # the fillers, which are embedded on their write and
            # must not come back by the vector-alone route.
            off = "widget" in text or "proxy" in text
            return [0.0, 1.0] if off else [1.0, 0.0]

        self.mem.embed_text = embed
        self.mem.write(
            "project",
            "durable",
            "the cached price of a booking is kept for an hour",
            name="cached-price-booking",
            description="cached price rule",
        )
        self.mem.write(
            "project",
            "durable",
            "the cached price of the widget is never right",
            name="cached-price-widget",
            description="a widget gotcha",
        )
        for _ in range(6):  # fillers, so bm25 has an idf to work with
            self.mem.write(
                "project",
                "durable",
                "the proxy port for the calendar tests",
                name=f"filler-{_}",
            )
        # Nothing embedded yet: the page pass has not run.
        self.mem.vectors.remove("cached-price-booking")
        self.mem.vectors.remove("cached-price-widget")
        self.embedded.clear()

    def slugs(self, qvec=None):
        return [
            h.slug
            for h in self.mem.retrieve(
                "cached price", k=2, gated=True, qvec=qvec
            )
        ]

    def test_without_a_vector_both_keyword_hits_come_back(self):
        self.assertEqual(
            sorted(self.slugs()),
            ["cached-price-booking", "cached-price-widget"],
        )

    def test_an_unmeasured_hit_is_measured_now_and_vetoed(self):
        self.assertEqual(self.slugs(qvec=[1.0, 0.0]), ["cached-price-booking"])
        self.assertEqual(len(self.embedded), 2)
        for slug in ("cached-price-booking", "cached-price-widget"):
            self.assertIsNotNone(self.mem.vectors.get(slug), slug)
        self.assertEqual(self.slugs(qvec=[1.0, 0.0]), ["cached-price-booking"])
        self.assertEqual(len(self.embedded), 2)

    def test_a_hook_that_fails_keeps_the_page(self):
        def broken(text):
            raise RuntimeError("server gone")

        self.mem.embed_text = broken
        self.assertEqual(
            sorted(self.slugs(qvec=[1.0, 0.0])),
            ["cached-price-booking", "cached-price-widget"],
        )
