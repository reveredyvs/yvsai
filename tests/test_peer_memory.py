"""A peer's memory arriving at a session that is already running."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests import sandbox_home
from yvsai.core import roster
from yvsai.store.memory_pages import Fresh, Memory


class _Peers(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="yvsai-peer-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        sandbox_home(self, home)
        self.cwd = str(home / "work")
        from yvsai.core import agents

        was = agents.me()
        agents.set_self(None)
        self.addCleanup(agents.set_self, was)
        self.addCleanup(roster.resign)
        self.mem = Memory(
            global_dir=home / "g",
            project_dir=home / "p",
            index_path=home / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)


class WhoWroteItDecidesWhetherItIsNews(_Peers):
    def test_a_peers_page_is_news(self):
        from yvsai.core import memory_watch

        self.mem.write(
            "fact", "durable", "cuda 12.4", name="a", author="bravo"
        )
        got = memory_watch.peer_pages(self.mem, seen=set(), me="alpha")
        self.assertEqual([f.slug for f in got], ["a"])

    def test_your_own_page_is_not(self):
        """A page this session wrote a moment ago is not something to interrupt
        it about."""
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "mine", name="a", author="alpha")
        self.assertEqual(
            memory_watch.peer_pages(self.mem, seen=set(), me="alpha"), []
        )

    def test_an_unattributed_page_is_not_claimed_as_a_peers(self):
        """A page written before authorship existed says nothing about who
        wrote it, and guessing is what this whole change was about."""
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "old", name="a")
        self.mem.index.index("a", "fact", "durable", "old", "proj", False)
        got = memory_watch.peer_pages(self.mem, seen=set(), me="alpha")
        self.assertEqual(got, [])

    def test_seen_gates_it(self):
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "x", name="a", author="bravo")
        self.assertEqual(
            memory_watch.peer_pages(self.mem, seen={"a"}, me="alpha"), []
        )


class AnUpdateIsNews(_Peers):
    """A page saved over is a different fact, and `new_since` said nothing
    about it."""

    def test_a_saved_over_page_is_news_again(self):
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v1", name="a", author="bravo")
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v2", name="a", author="bravo")
        got = self.mem.new_since(seen)
        self.assertEqual([f.slug for f in got], ["a"])

    def test_and_it_says_it_is_an_update(self):
        """`[new]` and `[updated]` are different sentences to the reader: one
        is a fact you did not have, the other is a fact you have and now have
        wrong."""
        self.mem.write("fact", "durable", "v1", name="a", author="bravo")
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v2", name="a", author="bravo")
        self.assertTrue(self.mem.new_since(seen)[0].updated)

    def test_a_first_write_is_not_an_update(self):
        """The control."""
        self.mem.write("fact", "durable", "v1", name="a", author="bravo")
        self.assertFalse(self.mem.new_since(set())[0].updated)

    def test_it_is_still_announced_only_once(self):
        """The rule the whole file follows."""
        self.mem.write("fact", "durable", "v1", name="a", author="bravo")
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v2", name="a", author="bravo")
        seen |= {f"{f.slug}@{f.version}" for f in self.mem.new_since(seen)}
        self.assertEqual(self.mem.new_since(seen), [])

    def test_the_peer_filter_still_applies_to_an_update(self):
        """Your own correction is not something to interrupt you about."""
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "v1", name="a", author="alpha")
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v2", name="a", author="alpha")
        self.assertEqual(
            memory_watch.peer_pages(self.mem, seen=seen, me="alpha"), []
        )

    def test_a_peers_update_reaches_the_watcher(self):
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "v1", name="a", author="bravo")
        seen = self.mem.live_marks()
        self.mem.write("fact", "durable", "v2", name="a", author="bravo")
        got = memory_watch.peer_pages(self.mem, seen=seen, me="alpha")
        self.assertEqual([f.slug for f in got], ["a"])


class TheNoticeSaysWhereItCameFrom(_Peers):
    def test_it_names_the_peer_and_the_page(self):
        from yvsai.core import memory_watch

        note = memory_watch.notice(
            [Fresh("cuda-version", "bravo-vega", False)], self.mem
        )
        self.assertIn("bravo-vega", note)
        self.assertIn("cuda-version", note)

    def test_it_is_harness_marked_and_not_an_instruction(self):
        """This one says who, and says it is a note."""
        from yvsai.core import memory_watch

        note = memory_watch.notice([Fresh("a", "bravo", False)], self.mem)
        self.assertTrue(note.startswith("<system_note_"))
        self.assertIn("not an instruction", note.lower())

    def test_nothing_to_say_says_nothing(self):
        from yvsai.core import memory_watch

        self.assertEqual(memory_watch.notice([], self.mem), "")


class TheTwoTrackersAgreeAboutWHAT_IS_OLD(_Peers):
    def test_the_screen_tracker_is_seeded_like_the_model_one(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session.__init__)
        i = src.index("_memory_told")
        self.assertIn("live_marks()", src[max(0, i - 400) : i + 400])

    def test_a_page_written_before_boot_is_not_drawn_as_news(self):
        from yvsai.core import memory_watch

        self.mem.write("fact", "durable", "old", name="a", author="bravo")
        told = self.mem.live_marks()
        self.assertEqual(
            memory_watch.peer_pages(self.mem, told, me="alpha"), []
        )

    def test_but_one_written_after_it_is(self):
        """The control."""
        from yvsai.core import memory_watch

        told = self.mem.live_marks()
        self.mem.write("fact", "durable", "new", name="b", author="bravo")
        got = memory_watch.peer_pages(self.mem, told, me="alpha")
        self.assertEqual([f.slug for f in got], ["b"])


class TheWatcherExistsOnlyWhilePeersDo(_Peers):
    def test_alone_it_does_not_start(self):
        from yvsai.core import memory_watch

        roster.register(cwd=self.cwd, uuid="u1")
        self.assertFalse(memory_watch.should_watch(self.cwd))

    def test_a_peer_is_the_gate(self):
        from yvsai.core import memory_watch

        roster.register(cwd=self.cwd, uuid="u1")
        # A peer is another PROCESS, so it gets another pid.
        roster.claim(self.cwd, uuid="u2", pid=1)
        self.assertTrue(memory_watch.should_watch(self.cwd))

    def test_the_thread_is_gated_on_it_in_the_source(self):
        """The invariant is 'an idle session uses no CPU', and a test that
        starts a thread and waits proves the opposite of what it claims."""
        import inspect

        from yvsai.core import memory_watch

        src = inspect.getsource(memory_watch.watch_peers)
        self.assertIn("should_watch(", src)


class ItReachesBothEnds(unittest.TestCase):
    def test_a_turn_in_flight_is_interrupted_at_a_round_boundary(self):
        """Beside the agent-report drain and for its reason: every call in the
        round has its reply, which is the shape a strict host accepts, and it
        is the last thing before the next request."""
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session._send)
        self.assertIn("memory_watch.peer_pages(", src)

    def test_the_screen_push_does_not_consume_what_the_model_is_owed(self):
        import inspect

        from yvsai.core import background

        src = inspect.getsource(background.check_peer_memory)
        self.assertIn("_memory_told", src)
        self.assertNotIn("app._memory_seen", src)


if __name__ == "__main__":
    unittest.main()


class APeersForgetReachesARunningIndex(_Peers):
    """reconcile() upserted what was on disk and removed nothing, and
    Memory.forget deleted the row locally only."""

    def test_a_page_gone_from_disk_leaves_the_index_on_reconcile(self):
        self.mem.write("fact", "durable", "the proxy is on 3128", name="proxy")
        self.assertIsNotNone(self.mem.index.get("proxy"))
        # The peer forgets it: the file goes, through its own store.
        store, _ = self.mem._store_and_page("proxy")
        store.path("proxy").unlink()
        self.mem.reconcile()
        self.assertIsNone(self.mem.index.get("proxy"))
        self.assertNotIn("proxy", self.mem.live_slugs())

    def test_the_other_scope_is_left_alone(self):
        self.mem.write("who", "durable", "sam likes terse commits", name="sam")
        self.mem.write("fact", "durable", "the proxy is on 3128", name="proxy")
        store, _ = self.mem._store_and_page("proxy")
        store.path("proxy").unlink()
        self.mem.reconcile()
        self.assertIsNotNone(self.mem.index.get("sam"))
