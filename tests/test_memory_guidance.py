"""What the model is told about memory, and when."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core.params import HARNESS  # noqa: E402


def _section(text: str, head: str) -> str:
    """The body of one `## head` section of HARNESS."""
    start = text.index(head)
    rest = text[start + len(head) :]
    end = rest.find("\n## ")
    return rest if end < 0 else rest[:end]


class HarnessHasAMemorySection(unittest.TestCase):
    """A section reads as a rule; a clause reads as an aside about the advisor."""

    def test_memory_is_its_own_section(self):
        self.assertIn("## Memory", HARNESS)

    def test_it_names_the_three_tools_and_forget(self):
        low = _section(HARNESS, "## Memory").lower()
        for tool in ("memory_write", "memory_read", "memory_search"):
            self.assertIn(tool, low)
        self.assertIn("forget", low)

    def test_it_says_save_in_the_same_turn(self):
        low = _section(HARNESS, "## Memory").lower()
        self.assertIn("same turn", low)
        self.assertIn("remember", low)

    def test_it_says_when_to_read(self):
        low = _section(HARNESS, "## Memory").lower()
        self.assertIn("earlier work", low)
        self.assertIn("before", low)

    def test_it_says_verify_what_a_page_names(self):
        # A memory that names a file or flag is a claim about the past.
        low = _section(HARNESS, "## Memory").lower()
        self.assertIn("still exist", low)

    def test_a_plan_or_todo_is_not_memory(self):
        low = _section(HARNESS, "## Memory").lower()
        self.assertIn("todo", low)

    def test_it_asks_for_a_description_and_updates_by_name(self):
        low = _section(HARNESS, "## Memory").lower()
        self.assertIn("description", low)
        self.assertIn("name", low)

    def test_the_advisor_bullet_no_longer_carries_memory(self):
        # One rule, one place.
        tools = _section(HARNESS, "## The tools").lower()
        self.assertNotIn("save to memory what the next session", tools)


class ToolDescriptionsSayWhen(unittest.TestCase):
    def setUp(self):
        from yvsai.tools.pages_tools import PageRead, PageSearch, PageWrite

        self.write = PageWrite(None)
        self.search = PageSearch(None)
        self.read = PageRead(None)

    def test_search_does_not_claim_the_prompt_carries_the_notes(self):
        low = self.search.description.lower()
        self.assertNotIn("already carries", low)
        self.assertIn("name and one line", low)

    def test_search_names_the_moment(self):
        low = self.search.description.lower()
        self.assertIn("earlier work", low)

    def test_read_says_read_before_acting(self):
        low = self.read.description.lower()
        self.assertIn("before", low)
        self.assertIn("act", low)

    def test_write_says_same_turn(self):
        self.assertIn("same turn", self.write.description.lower())

    def test_the_description_field_says_what_words_to_use(self):
        spec = self.write.parameters["properties"]["description"]
        self.assertIn("search", spec["description"].lower())


class TheInjectionNoteIsAProtocol(unittest.TestCase):
    """Replayed over 192 real user turns of the largest live store, the note
    fires on half of them."""

    def setUp(self):
        from yvsai.store.memory_pages import Memory

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-guid-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.mem.write("project", "durable", "deploy the proxy", name="a")

    def block(self) -> str:
        from yvsai.core.memory_inject import build_injection

        block, *_ = build_injection(self.mem, "deploy proxy", set())
        return block

    def test_it_does_not_open_by_disclaiming_itself(self):
        low = self.block().lower()
        self.assertNotIn("may not be relevant", low)
        self.assertNotIn("otherwise ignore", low)

    def test_it_says_read_the_page_before_acting_on_a_line(self):
        low = self.block().lower()
        self.assertIn("memory_read", low)
        self.assertIn("before", low)

    def test_it_says_a_page_is_a_claim_about_the_past(self):
        self.assertIn("still exist", self.block().lower())

    def test_it_still_says_this_is_the_program_speaking(self):
        self.assertTrue(self.block().startswith("<system_note_"))
        self.assertIn("not the user", self.block().lower())


class TheLearningNudgeNamesTheMoments(unittest.TestCase):
    def test_it_lists_what_counts(self):
        from yvsai.core.harness import learning_note

        low = learning_note(15).lower()
        for word in ("correction", "preference", "decision", "gotcha"):
            self.assertIn(word, low)

    def test_it_says_update_by_name(self):
        from yvsai.core.harness import learning_note

        self.assertIn("name", learning_note(15).lower())


class TheLearningAskComesWhenTheWorkIsDone(unittest.TestCase):
    """Fifteen rounds is a turn most never reach (of the five turns of eight
    calls or more, two did), and the note ended "Skip this if nothing is", the
    exit the set-goal note had offered and its model took."""

    def test_the_cadence_note_offers_no_exit(self):
        from yvsai.core.harness import learning_note

        low = learning_note(15).lower()
        self.assertNotIn("skip", low)
        self.assertNotIn("if nothing is", low)

    def test_a_closed_goal_asks_for_what_the_task_taught(self):
        from yvsai.core.harness import learning_closed_note

        note = learning_closed_note()
        low = provenance_plain(note).lower()
        self.assertIn("goal", low)
        self.assertIn("memory_write", low)
        for word in ("correction", "preference", "decision", "gotcha"):
            self.assertIn(word, low)
        self.assertNotIn("skip", low)
        self.assertIn('kind="learning"', note)

    def test_the_close_out_asks_for_it_too(self):
        from yvsai.core.harness import close_note

        with_learn = close_note(("run the tests",), learn=True)
        self.assertIn("memory_write", with_learn)
        self.assertNotIn("memory_write", close_note(("run the tests",)))


def provenance_plain(note: str) -> str:
    from yvsai.core import provenance

    return provenance.unharness(note)


class ACaptureIsFollowedUp(unittest.TestCase):
    def test_the_note_names_the_page_and_the_tool(self):
        from yvsai.core.harness import memory_capture_note

        note = memory_capture_note("always-run-make-check")
        self.assertTrue(note.strip().startswith("<system_note_"))
        self.assertIn("always-run-make-check", note)
        self.assertIn("memory_write", note)
        self.assertIn("why", note.lower())

    def test_a_restated_page_is_named_rather_than_rewritten(self):
        from yvsai.core.harness import memory_capture_note

        note = memory_capture_note("proxy-rule", restated=True)
        self.assertIn("proxy-rule", note)
        self.assertIn("restate", note.lower())

    def test_no_slug_no_note(self):
        from yvsai.core.harness import memory_capture_note

        self.assertEqual(memory_capture_note(""), "")


class ALegacyPageAsksForItsDescription(unittest.TestCase):
    """241 of the 245 pages on this machine predate the field."""

    def setUp(self):
        from yvsai.store.memory_pages import Memory
        from yvsai.tools.pages_tools import PageRead

        self.dir = Path(tempfile.mkdtemp(prefix="yvsai-legacy-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.mem = Memory(
            global_dir=self.dir / "g",
            project_dir=self.dir / "p",
            index_path=self.dir / "index.db",
            scope="proj",
        )
        self.addCleanup(self.mem.close)
        self.read = PageRead(self.mem)

    def test_a_page_without_one_gets_a_trailer(self):
        self.mem.write("project", "durable", "the body\n\nmore", name="old")
        out = self.read.run(name="old")
        self.assertTrue(out.startswith("the body"))
        self.assertIn("description", out.lower())
        self.assertIn("<system_note_", out)

    def test_a_page_with_one_is_returned_bare(self):
        """Bare of the NOTE."""
        self.mem.write(
            "project", "durable", "the body", name="new", description="a line"
        )
        out = self.read.run(name="new")
        self.assertTrue(out.startswith("the body"))
        self.assertNotIn("<system_note_", out)
        self.assertNotIn("description", out.lower())


class TheQueryIsThePersonsWords(unittest.TestCase):
    """A child's report and a peer's message arrive with role=user inside their
    own envelopes."""

    def test_an_agent_report_is_not_a_turn(self):
        from yvsai.core.memory_inject import query_from_turns

        turns = [
            (
                "user",
                '<agent_message_ab12 from="code-sweep">\nreport about '
                "widgets\n</agent_message_ab12>",
            )
        ]
        self.assertEqual(query_from_turns(turns).strip(), "")

    def test_a_peer_message_is_not_a_turn(self):
        from yvsai.core.memory_inject import query_from_turns

        turns = [
            (
                "user",
                '<peer_message_ab12 from="bravo-vega">\nstay off '
                "theme.py\n</peer_message_ab12>",
            )
        ]
        self.assertEqual(query_from_turns(turns).strip(), "")

    def test_a_container_note_is_not_a_turn(self):
        from yvsai.core.memory_inject import query_from_turns

        turns = [
            (
                "user",
                '<system_note_ab12 kind="send">\nthe world moved\n'
                "</system_note_ab12>",
            )
        ]
        self.assertEqual(query_from_turns(turns).strip(), "")


class RecallIsTracedAndSilent(unittest.TestCase):
    """No trace event recorded an injection and the tail is not stored, so the
    production rate was never measurable."""

    def test_recalled_traces_and_draws_nothing(self):
        from yvsai import app as app_mod
        from yvsai.core import trace

        events = []
        was = trace.event
        trace.event = lambda kind, **kw: events.append((kind, kw))
        self.addCleanup(setattr, trace, "event", was)
        drawn = []
        from yvsai.ui import render

        was_info = render.info
        render.info = lambda text, t: drawn.append(text)
        self.addCleanup(setattr, render, "info", was_info)

        class Stub:
            t = None

        app_mod.Repl._recalled.__get__(Stub())(["b", "a"])
        self.assertEqual(events, [("memory_inject", {"slugs": ["a", "b"]})])
        self.assertEqual(drawn, [])

    def test_nothing_recalled_says_nothing(self):
        from yvsai import app as app_mod
        from yvsai.core import trace

        events = []
        was = trace.event
        trace.event = lambda kind, **kw: events.append((kind, kw))
        self.addCleanup(setattr, trace, "event", was)

        class Stub:
            t = None

        app_mod.Repl._recalled.__get__(Stub())([])
        self.assertEqual(events, [])

    def test_send_commits_through_it(self):
        import inspect

        from yvsai.core import session

        src = inspect.getsource(session.Session._send)
        self.assertIn("self._recalled(", src)
        self.assertIn("memory_capture_note(", src)


if __name__ == "__main__":
    unittest.main()
