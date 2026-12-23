"""Every class here drives the real `compact()` with a scripted summariser,
because each fault lived in the shape of a history the old tests never built.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.core import provenance  # noqa: E402
from yvsai.core.client import Message  # noqa: E402

WHOLE = (
    "## Outstanding\nNone.\n## Goal\ng\n## Constraints & preferences\n"
    "c\n## Done\n1. x\n## State\ns\n## Blocked\nNone."
)


class Recorder:
    """A summariser that answers WHOLE and keeps every prompt."""

    def __init__(self, answer: str = WHOLE):
        self.answer = answer
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answer


def _call(i: int) -> list[dict]:
    return [
        {
            "id": f"c{i}",
            "type": "function",
            "function": {
                "name": "bash",
                "arguments": json.dumps({"command": f"ls {i}"}),
            },
        }
    ]


def chat(n: int, size: int = 800) -> list[Message]:
    h = [Message("user", "first ask"), Message("assistant", "first reply")]
    for i in range(n):
        h.append(Message("user", f"turn {i} " + "u" * size))
        h.append(Message("assistant", f"answer {i} " + "v" * size))
    return h


def one_long_turn(rounds: int = 80, earlier: int = 0) -> list[Message]:
    """One request and the tool rounds answering it: the shape the
    between-rounds check exists for."""
    h = chat(earlier, size=2000)
    h.append(Message("user", provenance.user_message("port the parser")))
    for i in range(rounds):
        h.append(Message("assistant", "", tool_calls=_call(i)))
        h.append(
            Message(
                "tool",
                f"result {i} " + "r" * 1400,
                tool_call_id=f"c{i}",
                name="bash",
            )
        )
    return h


def paired(msgs: list[Message]) -> bool:
    calls = {tc["id"] for m in msgs for tc in (m.tool_calls or [])}
    results = {m.tool_call_id for m in msgs if m.role == "tool"}
    return calls == results


class ALongTurnFolds(unittest.TestCase):
    """The tail was pinned at the last user message, so one long turn of tool
    rounds kept every round: "nothing in the middle" with no earlier turns, 8%
    saved with three."""

    def test_a_turn_with_nothing_before_it_is_folded(self):
        h = one_long_turn()
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        self.assertTrue(st["ok"], st)
        self.assertGreaterEqual(st["saved_pct"], 50)

    def test_the_request_rides_in_the_summary_word_for_word(self):
        h = one_long_turn()
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        block = next(m for m in new if comp.is_summary(m))
        self.assertIn("port the parser", block.content)

    def test_the_summary_says_the_work_continues_below(self):
        h = one_long_turn()
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        block = next(m for m in new if comp.is_summary(m))
        self.assertIn("continue", block.content.lower())
        self.assertIn("do not start it over", block.content)

    def test_the_tail_starts_on_a_round_and_every_call_has_its_answer(self):
        h = one_long_turn()
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        at = next(i for i, m in enumerate(new) if comp.is_summary(m))
        self.assertEqual(new[at + 1].role, "assistant")
        self.assertTrue(new[at + 1].tool_calls)
        self.assertTrue(paired(new))

    def test_with_earlier_turns_it_frees_the_turn_too(self):
        h = one_long_turn(earlier=3)
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        self.assertGreaterEqual(st["saved_pct"], 50, st)

    def test_a_short_turn_keeps_its_request_in_the_tail(self):
        # The control: a request whose work fits the tail stays where
        # it is, verbatim, and is not quoted into the summary as well.
        h = chat(60)
        h.append(Message("user", provenance.user_message("rename it")))
        h.append(Message("assistant", "renamed"))
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=8000)
        self.assertTrue(st["ok"])
        block = next(m for m in new if comp.is_summary(m))
        self.assertNotIn("rename it", block.content)
        self.assertIn("rename it", new[-2].content)

    def test_a_note_after_the_request_is_not_the_request(self):
        h = one_long_turn(rounds=40)
        h.append(
            Message(
                "user",
                provenance.system_note(
                    "[System: the conversation was just compacted]",
                    kind="compacted",
                ),
            )
        )
        for i in range(40, 80):
            h.append(Message("assistant", "", tool_calls=_call(i)))
            h.append(
                Message("tool", "r" * 1400, tool_call_id=f"c{i}", name="bash")
            )
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=32768)
        self.assertTrue(st["ok"])
        block = next(m for m in new if comp.is_summary(m))
        self.assertIn("port the parser", block.content)


class AnEmptyReplyOverACarriedSummary(unittest.TestCase):
    """With an earlier summary in the middle and a summariser that returned
    nothing, the merge handed the old summary back, so the middle was dropped
    with no salvage and reported as a summary."""

    def _history(self) -> list[Message]:
        h = chat(0)
        h.append(comp._summary_block("user", WHOLE))
        h.append(
            Message("user", provenance.user_message("never touch vendor/"))
        )
        h.append(Message("assistant", "ok"))
        h += chat(60)[2:]
        h.append(Message("user", "latest"))
        return h

    def test_it_reads_as_dropped_not_summarised(self):
        new, st = comp.compact(
            self._history(), summarize=Recorder(""), ctx_limit=8000
        )
        self.assertTrue(st["ok"])
        self.assertTrue(st["truncated"])

    def test_the_persons_words_are_salvaged(self):
        new, st = comp.compact(
            self._history(), summarize=Recorder(""), ctx_limit=8000
        )
        block = next(m for m in new if comp.is_summary(m))
        self.assertIn("never touch vendor/", block.content)

    def test_and_the_carried_summary_still_stands(self):
        new, st = comp.compact(
            self._history(), summarize=Recorder(""), ctx_limit=8000
        )
        block = next(m for m in new if comp.is_summary(m))
        self.assertIn("## Goal", block.content)


class TheSalvageQuotesWordsNotEnvelopes(unittest.TestCase):
    """The salvage quoted a stored turn as stored: the `<user_message_…>` tag
    and its attributes inside the quote, which the defang of the summary body
    then mangled."""

    def test_the_tag_is_not_quoted(self):
        msgs = [
            Message("user", provenance.user_message("never touch vendor/"))
        ]
        got = comp._user_quotes(msgs, 1200)
        self.assertIn("never touch vendor/", got)
        self.assertNotIn("user_message", got)

    def test_an_agents_report_is_not_the_person(self):
        msgs = [
            Message(
                "user",
                provenance.agent_message("Research complete.", "reviewer"),
            )
        ]
        self.assertEqual(comp._user_quotes(msgs, 1200), "")


class AManualCompactionAlwaysHasAMiddle(unittest.TestCase):
    """Under 15% of the window was "fits comfortably" for a hand-typed
    `/compact` too: on a million-token window a 103k-token history could not be
    compacted at all."""

    def test_by_hand_it_compacts_on_a_big_window(self):
        h = chat(28, size=6000)
        new, st = comp.compact(
            h, summarize=Recorder(), ctx_limit=1_000_000, force=True
        )
        self.assertTrue(st["ok"], st)
        self.assertGreaterEqual(st["saved_pct"], 50)

    def test_automatically_it_still_waits(self):
        h = chat(28, size=6000)
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=1_000_000)
        self.assertFalse(st["ok"])
        self.assertEqual(st["reason"], "fits comfortably")


class TheSummaryIsThePersonsSide(unittest.TestCase):
    """The summary went in as `assistant` whenever the tail opened on a user
    message, which is the usual case."""

    def _check(self, h):
        new, st = comp.compact(h, summarize=Recorder(), ctx_limit=8000)
        block = next(m for m in new if comp.is_summary(m))
        self.assertEqual(block.role, "user")
        roles = [m.role for m in new]
        for a, b in zip(roles, roles[1:], strict=False):
            self.assertFalse(a == b == "assistant", roles)

    def test_when_the_tail_opens_on_the_person(self):
        h = chat(60)
        h.append(Message("user", "latest question"))
        self._check(h)

    def test_when_the_tail_opens_on_a_reply(self):
        self._check(chat(60))


class ConstraintsAccumulate(unittest.TestCase):
    """Constraints went through the Done trimmer, oldest first past 2,400
    characters: of sixty rules thirty-three were kept and the first one stated
    was gone, under a docstring saying they accumulate."""

    OLD = "## Constraints & preferences\n" + "\n".join(
        f"- rule {i} " + "x" * 60 for i in range(60)
    )

    def test_a_big_window_keeps_every_rule(self):
        merged = comp.merge_summaries(
            self.OLD, WHOLE, budget=comp.carry_budget(200_000)
        )
        self.assertEqual(merged.count("- rule"), 60)

    def test_a_small_window_says_what_it_dropped(self):
        merged = comp.merge_summaries(
            self.OLD, WHOLE, budget=comp.carry_budget(8000)
        )
        self.assertLess(merged.count("- rule"), 60)
        self.assertIn("older lines dropped to fit", merged)

    def test_the_budget_grows_with_the_window(self):
        self.assertEqual(comp.carry_budget(8000), comp.DONE_BUDGET)
        self.assertGreater(comp.carry_budget(1_000_000), 20_000)


class TheReportCountsThePrefix(unittest.TestCase):
    """The after-figure scaled the history by a factor that included the system
    prompt and the tools: 17,074 reported against about 43,227 left, with a 30k
    prefix."""

    def test_the_after_figure_includes_the_prefix(self):
        st = {"before": 100_000, "after": 10_000, "saved_pct": 90}
        comp.calibrate_report(st, 130_000, prefix=30_000)
        self.assertEqual(st["before"], 130_000)
        self.assertEqual(st["after"], 30_000 + 10_000)
        self.assertEqual(st["saved_pct"], round(100 * 90_000 / 130_000))

    def test_without_a_prefix_it_is_unchanged(self):
        st = {"before": 100_000, "after": 10_000, "saved_pct": 90}
        comp.calibrate_report(st, 120_000)
        self.assertEqual(st["after"], 12_000)


class AnImageTurnIsRead(unittest.TestCase):
    """A user turn with a picture reached the summariser as the literal
    `[content parts]`, and the salvage skipped it: the words beside a
    screenshot were the one thing compaction could not keep."""

    def _turn(self):
        return Message(
            "user",
            [
                {"type": "text", "text": "never touch vendor/ and fix it"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AAAA"},
                },
            ],
        )

    def test_the_summariser_reads_the_words(self):
        h = chat(60)
        h[10] = self._turn()
        rec = Recorder()
        comp.compact(h, summarize=rec, ctx_limit=8000)
        sent = "\n".join(rec.prompts)
        self.assertIn("never touch vendor/", sent)
        self.assertNotIn("[content parts]", sent)
        self.assertIn("[image]", sent)

    def test_the_salvage_quotes_them(self):
        self.assertIn(
            "never touch vendor/", comp._user_quotes([self._turn()], 1200)
        )


class TheSummaryGrowsWithTheWindow(unittest.TestCase):
    """1,200 tokens whatever the window: a million-token conversation and a 32k
    one handed off in the same few paragraphs."""

    def test_a_small_window_keeps_the_floor(self):
        self.assertEqual(comp.summary_tokens(32_768), comp.SUMMARY_BUDGET)

    def test_a_large_one_gets_more_and_a_ceiling(self):
        self.assertEqual(comp.summary_tokens(200_000), 4000)
        self.assertEqual(comp.summary_tokens(1_000_000), comp.SUMMARY_MAX)


class YourInstructionsReachEveryAsk(unittest.TestCase):
    """`/compact focus on the auth work` ran a plain compaction and the words
    went nowhere."""

    WORDS = "keep every detail of the auth work"

    def test_one_call_carries_them_as_the_persons_words(self):
        rec = Recorder()
        comp.compact(
            chat(20), summarize=rec, ctx_limit=32768, instructions=self.WORDS
        )
        self.assertEqual(len(rec.prompts), 1)
        p = rec.prompts[0]
        self.assertIn(self.WORDS, p)
        self.assertRegex(p, r"<user_message_[0-9a-f]+[^>]*>\s*" + self.WORDS)
        # Beside the sections, never in place of them.
        self.assertIn("## Constraints & preferences", p)

    def test_every_slice_and_the_fold_carry_them(self):
        rec = Recorder()
        comp.compact(
            chat(400, size=1500),
            summarize=rec,
            ctx_limit=8000,
            instructions=self.WORDS,
        )
        self.assertGreater(len(rec.prompts), 2)
        for p in rec.prompts:
            self.assertIn(self.WORDS, p)

    def test_no_instructions_no_person_container(self):
        rec = Recorder()
        comp.compact(chat(60), summarize=rec, ctx_limit=8000)
        head = rec.prompts[0].split("</system_note_", 1)[0]
        self.assertNotIn("user_message_", head)


class TheConversationAsItWasSent(unittest.TestCase):
    """The summariser re-read the middle as a fresh prompt."""

    def test_the_whole_ask_is_tried_first(self):
        asked, rec = [], Recorder()

        def whole(ask):
            asked.append(ask)
            return WHOLE

        new, st = comp.compact(
            chat(60), summarize=rec, ctx_limit=8000, whole=whole
        )
        self.assertTrue(st["ok"])
        self.assertEqual(len(asked), 1)
        self.assertEqual(rec.prompts, [])
        self.assertTrue(st["in_place"])

    def test_an_empty_answer_falls_back_to_the_slices(self):
        rec = Recorder()
        new, st = comp.compact(
            chat(20), summarize=rec, ctx_limit=32768, whole=lambda ask: ""
        )
        self.assertTrue(st["ok"])
        self.assertEqual(len(rec.prompts), 1)
        self.assertFalse(st["in_place"])

    def test_a_carried_summary_is_named_as_carried(self):
        asked = []
        h = chat(30)
        h.insert(2, comp._summary_block("user", WHOLE))
        comp.compact(
            h,
            summarize=Recorder(),
            ctx_limit=8000,
            whole=lambda ask: (asked.append(ask), WHOLE)[1],
        )
        self.assertIn("carried forward", asked[0])

    def test_the_instructions_ride_the_whole_ask_too(self):
        asked = []
        comp.compact(
            chat(60),
            summarize=Recorder(),
            ctx_limit=8000,
            whole=lambda ask: (asked.append(ask), WHOLE)[1],
            instructions="keep the auth work",
        )
        self.assertIn("keep the auth work", asked[0])


if __name__ == "__main__":
    unittest.main()
