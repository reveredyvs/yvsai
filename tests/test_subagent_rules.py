"""What a subagent is told, and what its parent is told about briefing one."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class _Home(unittest.TestCase):
    def has(self, phrase: str, text: str) -> None:
        """Said, or a short failure naming what is missing (the brief is two
        thousand tokens, and assertIn prints all of it)."""
        self.assertTrue(phrase in text, f"not said: {phrase!r}")

    def setUp(self):
        import importlib

        from yvsai import paths

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(paths)
        from yvsai.core import agents

        self.a = agents

    def brief(self, depth=1, **fields) -> str:
        from yvsai.core import child

        base = dict(
            id="b1",
            parent="r0",
            depth=depth,
            goal="fix the parser",
            role="a senior engineer",
            done_when="the parser tests pass",
            report="the files changed",
            agent_type="general",
        )
        base.update(fields)
        return " ".join(child.child_preamble(self.a.Spec(**base)).split())


class TheChildIsToldEachRule(_Home):
    def test_the_whole_task_and_no_more(self):
        b = self.brief()
        self.has("not half-done", b)
        self.has("not gold-plated", b)

    def test_search_broadly_then_another_way(self):
        b = self.brief()
        self.has("search broadly", b)
        self.has("read the file straight away", b)
        self.has("Start broad and narrow down", b)
        self.has("other spellings and namings", b)
        self.has("related files", b)

    def test_files_it_makes(self):
        b = self.brief()
        self.has("Prefer editing a file that exists", b)
        self.has("README", b)

    def test_paths_are_absolute(self):
        b = self.brief()
        self.has("fresh shell", b)
        self.has("by its absolute path", b)

    def test_code_in_the_report_only_where_the_text_matters(self):
        b = self.brief()
        self.has("only where the exact text matters", b)
        self.has("never to recap code you read", b)

    def test_the_report_is_the_last_message_never_a_file(self):
        b = self.brief()
        self.has("Never write a report, summary or findings file", b)
        # A type that keeps its findings in a file (the researcher) is
        # asked to, and the rule says so rather than contradicting it.
        self.has("task or your type asks for", b)

    def test_whose_messages_direct_it_and_what_they_cannot_be(self):
        b = self.brief()
        self.has("direct your work", b)
        self.has("never the user's consent or approval", b)
        self.has("permission settings", b)

    def test_it_is_told_its_report_is_relayed(self):
        self.has("relays to the user what matters", self.brief())

    def test_plain_writing(self):
        b = self.brief()
        self.has("no emojis", b)
        self.has("colon before a tool call", b)

    def test_it_does_not_hand_its_whole_task_on(self):
        self.has("never hand the whole of it to one", self.brief())

    def test_what_it_already_had_stays(self):
        b = self.brief()
        for kept in ("ORIENT", "PLAN", "VERIFY against DONE WHEN", "REPORT"):
            with self.subTest(kept=kept):
                self.has(kept, b)


class TheParentIsToldHowToBrief(_Home):
    def description(self) -> str:
        from yvsai.tools import agent as agent_tools

        return " ".join(agent_tools.AgentSpawn().description.split())

    def test_why_and_what_is_ruled_out(self):
        d = self.description()
        self.has("why it matters", d)
        self.has("ruled out", d)
        self.has("judgment calls", d)

    def test_scope_and_who_else(self):
        self.has("what another agent is handling", self.description())

    def test_a_lookup_and_an_investigation(self):
        d = self.description()
        self.has("the exact command", d)
        self.has("dead weight", d)

    def test_a_check_gets_the_problem_not_the_conclusion(self):
        self.has("returns it confirmed", self.description())

    def test_no_other_program_is_named(self):
        from yvsai.core import child

        b = child.child_preamble(
            self.a.Spec(id="b1", parent="r0", depth=1, goal="g")
        )
        for text in (b, self.description()):
            for name in ("Claude", "Anthropic", "Codex"):
                self.assertNotIn(name, text)


if __name__ == "__main__":
    unittest.main()
