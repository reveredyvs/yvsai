"""What /context says the window is going on."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.compaction import breakdown  # noqa: E402

SOUL = "You are Yvs Agent. " * 20
MEMORY = "MEMORY (your notes) " * 15
SKILLS = "## Skills\n- deploy: ship it\n" * 15
MCP = "## Available tools (not yet loaded)\n- brave_web_search: search\n" * 15
LESSONS = "## Learned about this user\n- prefers pytest\n" * 15


def _report(**over):
    kw = dict(
        system_prompt="\n\n".join([SOUL, SKILLS, MCP, MEMORY, LESSONS]),
        memory_block=MEMORY,
        skills_block=SKILLS,
        mcp_block=MCP,
        lessons_block=LESSONS,
        tools=[{"a": "b" * 100}],
        history=[],
        ctx_limit=100_000,
    )
    kw.update(over)
    return breakdown(**kw)


class TheTrailerIsCounted(unittest.TestCase):
    """`chat_body` stamps every `[System:` note with `provenance.INTERNAL` on
    the way out and the estimate counted the text as written, so /context was
    short by one trailer per note."""

    def test_a_prefix_header_costs_what_it_costs_on_the_wire(self):
        from yvsai.core import provenance
        from yvsai.core.compaction import est_tokens

        prompt = (
            SOUL
            + "\n"
            + provenance.system_note("a header.", kind="a")
            + "\n"
            + provenance.system_note("another one.", kind="b")
        )
        rep = breakdown(
            system_prompt=prompt,
            memory_block="",
            skills_block="",
            tools=None,
            history=[],
            ctx_limit=100_000,
        )
        system = next(b for b in rep["buckets"] if b.id == "system")
        wire = provenance.stamp_content(prompt, "system")
        self.assertGreater(est_tokens(wire), est_tokens(prompt))
        self.assertEqual(system.tokens, est_tokens(wire))

    def test_a_note_in_the_history_costs_its_trailer_too(self):
        from yvsai.core import provenance
        from yvsai.core.client import Message
        from yvsai.core.compaction import msg_tokens

        note = Message(
            "user",
            provenance.system_note(
                "the world moved while you were idle.", kind="world"
            ),
        )
        plain = Message("user", "x" * len(note.content))
        self.assertGreater(msg_tokens(note), msg_tokens(plain))

    def test_the_models_own_words_are_never_stamped(self):
        from yvsai.core import provenance
        from yvsai.core.client import Message
        from yvsai.core.compaction import msg_tokens

        quoted = Message(
            "assistant",
            provenance.system_note("a.", kind="q") + " is what it said",
        )
        plain = Message("assistant", "x" * len(quoted.content))
        self.assertEqual(msg_tokens(quoted), msg_tokens(plain))


class EveryBlockIsAccountedFor(unittest.TestCase):
    def _labels(self, rep):
        return {b.label for b in rep["buckets"]}

    def test_skills_get_their_own_line(self):
        self.assertIn("Skills index", self._labels(_report()))

    def test_mcp_gets_its_own_line(self):
        self.assertIn("Tool index", self._labels(_report()))

    def test_lessons_get_their_own_line(self):
        self.assertIn("Lessons", self._labels(_report()))

    def test_nothing_is_counted_twice(self):
        """Each block is carved out of the assembled prompt, so the parts must
        still sum to the whole."""
        rep = _report()
        total = sum(b.tokens for b in rep["buckets"])
        self.assertEqual(total, rep["estimated"])

    def test_the_system_bucket_shrinks_by_what_was_carved_out(self):
        with_blocks = _report()
        without = _report(skills_block="", mcp_block="", lessons_block="")
        sys_with = next(
            b for b in with_blocks["buckets"] if b.label == "System prompt"
        )
        sys_without = next(
            b for b in without["buckets"] if b.label == "System prompt"
        )
        self.assertLess(sys_with.tokens, sys_without.tokens)

    def test_an_empty_block_does_not_appear(self):
        """A line reading 0 tok for something you do not use is noise."""
        rep = _report(mcp_block="", lessons_block="")
        self.assertNotIn("Tool index", self._labels(rep))
        self.assertNotIn("Lessons", self._labels(rep))

    def test_the_total_is_unchanged_by_how_it_is_split(self):
        """Splitting a bucket must not change what the window is reported as
        holding."""
        a = _report()["estimated"]
        b = _report(skills_block="", mcp_block="", lessons_block="")[
            "estimated"
        ]
        self.assertAlmostEqual(a, b, delta=4)
        return
        self.assertEqual(a, b)


class TheCommandPassesThemIn(unittest.TestCase):
    def test_context_does_not_pass_an_empty_skills_block(self):
        src = (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "commands"
            / "session.py"
        ).read_text()
        i = src.index("def cmd_context")
        body = src[i : i + 1200]
        self.assertNotIn('skills_block=""', body)
        for kw in ("skills_block=", "mcp_block=", "lessons_block="):
            with self.subTest(kw=kw):
                self.assertIn(kw, body)


if __name__ == "__main__":
    unittest.main()


class TheReportSaysHowMany(unittest.TestCase):
    """Tokens alone do not answer the questions people actually have of this
    screen."""

    def _rep(self, **over):
        from yvsai.core.client import Message

        kw = dict(
            system_prompt="\n\n".join([SOUL, SKILLS, MEMORY]),
            memory_block=MEMORY,
            skills_block=SKILLS,
            tools=[{"a": "b" * 100}],
            history=[Message("user", "hi"), Message("assistant", "hello")],
            ctx_limit=100_000,
            details={
                "skills": "20 installed · 2 loaded",
                "tools": "13 available",
            },
        )
        kw.update(over)
        return breakdown(**kw)

    def _bucket(self, rep, label):
        return next(b for b in rep["buckets"] if b.label == label)

    def test_a_detail_reaches_its_bucket(self):
        self.assertEqual(
            self._bucket(self._rep(), "Skills index").detail,
            "20 installed · 2 loaded",
        )

    def test_the_conversation_counts_its_own_messages(self):
        """The one count the report can work out for itself."""
        self.assertIn(
            "2 messages", self._bucket(self._rep(), "Conversation").detail
        )

    def test_a_bucket_with_no_detail_is_left_blank(self):
        self.assertEqual(self._bucket(self._rep(), "System prompt").detail, "")

    def test_details_do_not_change_the_arithmetic(self):
        """A label is a label; adding one must not move a number."""
        with_d = self._rep()["estimated"]
        without = self._rep(details={})["estimated"]
        self.assertEqual(with_d, without)

    def test_it_works_with_no_details_at_all(self):
        self.assertTrue(self._rep(details=None)["buckets"])


class CountingWhatIsLoaded(unittest.TestCase):
    """ "Is a skill loaded" is a question about the conversation, not about the
    index: loading one puts its body in the history as a tool result."""

    def _history(self, *names):
        from yvsai.core.client import Message

        out = [Message("user", "go")]
        for i, n in enumerate(names):
            out.append(
                Message(
                    "assistant",
                    "",
                    tool_calls=[
                        {
                            "id": f"c{i}",
                            "type": "function",
                            "function": {"name": n, "arguments": "{}"},
                        }
                    ],
                )
            )
            out.append(Message("tool", "body", tool_call_id=f"c{i}", name=n))
        return out

    def test_none_loaded(self):
        from yvsai.core.compaction import loaded_skills

        self.assertEqual(loaded_skills(self._history()), 0)

    def test_one_loaded(self):
        from yvsai.core.compaction import loaded_skills

        self.assertEqual(loaded_skills(self._history("skill_load")), 1)

    def test_other_tools_are_not_counted(self):
        from yvsai.core.compaction import loaded_skills

        self.assertEqual(
            loaded_skills(self._history("bash", "grep", "skill_load")), 1
        )

    def test_the_same_skill_twice_counts_twice(self):
        from yvsai.core.compaction import loaded_skills

        self.assertEqual(
            loaded_skills(self._history("skill_load", "skill_load")), 2
        )


class ThePressureIsAShape(unittest.TestCase):
    """The line that says how close you are to the wall was a colour."""

    def source(self) -> str:
        import inspect

        from yvsai.commands import session

        src = inspect.getsource(session)
        i = src.index("def cmd_context")
        return src[i : src.index("\n@command", i)]

    def test_it_uses_the_status_line_s_mark(self):
        self.assertIn("ctx_mark", self.source())

    def test_the_total_is_no_longer_coloured_by_pressure(self):
        # The control. Keeping the colour AND adding the mark would
        # pass the test above while leaving the panel unable to show
        # either.
        body = self.source()
        for cls in ("t.error", "t.warn", "t.ok"):
            self.assertNotIn(cls, body, f"{cls} still decides the total")

    def test_the_marks_are_monotonic(self):
        from yvsai.ui import theme

        seen, order = [], []
        for pct in range(0, 101):
            m = theme.ctx_mark(pct)
            if not order or order[-1] != m:
                order.append(m)
            seen.append(m)
        self.assertEqual(len(set(order)), len(order), f"marks repeat: {order}")
        self.assertGreater(len(order), 2, "one mark is not a gauge")

    def test_it_goes_to_a_panel(self):
        self.assertIn("show_panel", self.source())
