"""Skills: the tool the model calls, and whether what it loads survives."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.tools.skill_tools import SKILL_TOOLS  # noqa: E402


class TheVerb(unittest.TestCase):
    def _names(self):
        return {t.name for t in SKILL_TOOLS}

    def test_it_is_named_for_what_it_does(self):
        """`view` invites a peek; the index asks the model to adopt the thing."""
        self.assertIn("skill_load", self._names())
        self.assertNotIn("skill_view", self._names())

    def test_nothing_still_advertises_the_old_name(self):
        src = Path(__file__).resolve().parents[1] / "src"
        stale = [
            str(f.relative_to(src))
            for f in src.rglob("*.py")
            if "skill_view" in f.read_text()
        ]
        self.assertEqual(stale, [])


class LoadedSkillsSurviveCompaction(unittest.TestCase):
    """compact() keeps the head and a token-budgeted tail and summarises the
    middle."""

    BODY = "# deploy\n\n" + "Push the staging branch, then watch health. " * 12

    def _history(self, skill_at: int = 4):
        """A conversation long enough to compact, with one skill load and one
        ordinary tool result buried in the middle."""
        h = [Message("system", "s"), Message("user", "start")]
        for i in range(12):
            h.append(Message("assistant", f"thinking about step {i}. " * 40))
            if i == skill_at:
                h.append(
                    Message(
                        "assistant",
                        "",
                        tool_calls=[
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "skill_load",
                                    "arguments": '{"name": "deploy"}',
                                },
                            }
                        ],
                    )
                )
                h.append(
                    Message(
                        "tool", self.BODY, tool_call_id="c1", name="skill_load"
                    )
                )
                h.append(
                    Message(
                        "assistant",
                        "",
                        tool_calls=[
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {
                                    "name": "bash",
                                    "arguments": '{"command": "ls"}',
                                },
                            }
                        ],
                    )
                )
                h.append(
                    Message(
                        "tool",
                        "ORDINARY-TOOL-OUTPUT " * 20,
                        tool_call_id="c2",
                        name="bash",
                    )
                )
            h.append(Message("user", f"go on {i}. " * 40))
        return h

    def _compact(self):
        return compaction.compact(
            self._history(), summarize=lambda text: "a summary", ctx_limit=4000
        )

    def test_it_actually_compacted(self):
        """Guards the two tests below: if nothing were summarised they would
        pass for the wrong reason."""
        new, stats = self._compact()
        self.assertTrue(stats["ok"], stats.get("reason"))
        self.assertLess(len(new), len(self._history()))

    def test_the_skill_body_is_still_there(self):
        new, _ = self._compact()
        self.assertIn(self.BODY, [m.content for m in new])

    def test_an_ordinary_tool_result_is_not_spared(self):
        """The exemption is for skills, not for tool output in general."""
        new, _ = self._compact()
        self.assertNotIn(
            "ORDINARY-TOOL-OUTPUT", "".join(str(m.content) for m in new)
        )

    def test_the_kept_pair_is_not_left_orphaned(self):
        """A surviving tool result whose assistant tool_calls message was
        summarised away gets stripped by sanitize_tool_pairs, and the API
        rejects the request either way."""
        new, _ = self._compact()
        ids = {m.tool_call_id for m in new if m.role == "tool"}
        called = {tc["id"] for m in new for tc in (m.tool_calls or [])}
        self.assertEqual(ids, called)


if __name__ == "__main__":
    unittest.main()


class LoadingIsTheWholeOfUsingIt(unittest.TestCase):
    """Skills written for other harnesses say "invoke the skill"."""

    def setUp(self):
        import tempfile

        from yvsai.store import skills as skills_mod
        from yvsai.store.skills import SkillIndex

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ix = SkillIndex(Path(self.tmp.name))
        self.ix.create(
            "brainstorming",
            "Use before creative work.",
            "Announce 'Using brainstorming' and invoke the writing-plans skill.",
        )
        self.loaded = self.ix.view("brainstorming")
        self.note = skills_mod.loaded_note()

    def test_the_body_is_there(self):
        self.assertIn("invoke the writing-plans skill", self.loaded)

    def test_it_states_activation_as_a_fact(self):
        self.assertIn("now active", self.note.lower())

    def test_it_does_not_explain_the_design(self):
        """Rationale belongs in the comment above the constant, read once by a
        user, not in the prompt on every load."""
        low = self.note.lower()
        self.assertNotIn("in this program", low)
        self.assertNotIn("whole of using it", low)

    def test_it_says_how_to_reach_a_skill_the_body_names(self):
        self.assertIn("skill_load", self.note)

    def test_it_says_how_to_run_a_bundled_script(self):
        self.assertIn("bash", self.note.lower())

    def test_the_note_is_bracketed_like_every_other_program_aside(self):
        """HARNESS already tells the model that text in [square brackets] comes
        from this program rather than from the tool."""
        tail = self.note.strip().splitlines()[-1]
        self.assertTrue(
            tail.startswith("<system_note_") and tail.endswith(">"), tail
        )

    def test_an_error_carries_no_note(self):
        self.assertNotIn("in effect", self.ix.view("nope").lower())


class TheTranscriptDoesNotRepeatTheBody(unittest.TestCase):
    """A loaded skill is 244 lines written for the model."""

    BODY = (
        "# test-driven-development\n\n"
        "Use when implementing any feature or bugfix.\n\n"
        + "\n".join(f"step {i}" for i in range(240))
        + "\n\n[This skill is in effect from now on — …]"
    )

    def _summary(self):
        from yvsai.tools.skill_tools import SkillLoad

        return SkillLoad().summarize(self.BODY)

    def test_the_body_is_not_shown(self):
        self.assertNotIn("step 7", self._summary())
        self.assertNotIn("Use when implementing", self._summary())

    def test_it_fits_on_one_line(self):
        self.assertEqual(len(self._summary().splitlines()), 1)

    def test_it_says_how_much_was_loaded(self):
        self.assertIn("line", self._summary())

    def test_the_model_still_gets_everything(self):
        """Summarize is the transcript's view only."""
        from yvsai.tools.skill_tools import SkillLoad

        self.assertIn("step 7", self.BODY)
        self.assertNotEqual(SkillLoad().summarize(self.BODY), self.BODY)

    def test_an_error_is_shown_in_full(self):
        """A failure is short and is the one thing worth reading."""
        from yvsai.tools.skill_tools import SkillLoad

        err = "error: no skill named 'nope'. Did you mean: note-taking?"
        self.assertEqual(SkillLoad().summarize(err), err)
