"""Compacting a conversation that no longer fits in the window."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.core.client import Message  # noqa: E402


class _Recorder:
    def __init__(self):
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return f"SUMMARY-{len(self.prompts)}"

    @property
    def biggest(self) -> int:
        return max((len(p) for p in self.prompts), default=0)


def _history(n_msgs: int, chars: int = 3000) -> list[Message]:
    out = [Message("user", "start"), Message("assistant", "ok")]
    for i in range(n_msgs):
        out.append(Message("assistant", f"turn {i} " + "x" * chars))
        out.append(Message("user", f"reply {i} " + "y" * chars))
    out.append(Message("user", "and now?"))
    out.append(Message("assistant", "here"))
    return out


class NoPromptExceedsTheWindow(unittest.TestCase):
    def test_a_conversation_far_bigger_than_the_window(self):
        rec = _Recorder()
        new, st = comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertTrue(st["ok"], st.get("reason"))
        self.assertTrue(rec.prompts, "it never asked the model anything")
        self.assertLessEqual(
            rec.biggest,
            comp.summary_budget(32768),
            "a prompt was sent that the window cannot hold",
        )

    def test_it_actually_frees_room(self):
        rec = _Recorder()
        new, st = comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertLess(comp.messages_tokens(new), st["before"])

    def test_the_result_still_fits_the_window(self):
        rec = _Recorder()
        new, _st = comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertLess(comp.messages_tokens(new), 32768)


class OneSliceIsStillOneCall(unittest.TestCase):
    def test_a_conversation_that_fits_one_slice_makes_one_call(self):
        # Big enough to compact at all and small enough that the middle
        # serialises under one budget.
        rec = _Recorder()
        _new, st = comp.compact(_history(40), summarize=rec, ctx_limit=200000)
        self.assertTrue(st["ok"], st.get("reason"))
        self.assertEqual(len(rec.prompts), 1, "it folded when it need not")


class ManySlicesAreFoldedIntoOne(unittest.TestCase):
    def test_more_than_one_slice_means_more_than_one_call(self):
        rec = _Recorder()
        comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertGreater(len(rec.prompts), 1)

    def test_the_last_call_is_over_the_summaries(self):
        rec = _Recorder()
        comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertIn("SUMMARY-1", rec.prompts[-1])

    def test_the_conversation_keeps_one_summary_not_a_pile(self):
        rec = _Recorder()
        new, _st = comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        blocks = [
            m
            for m in new
            if isinstance(m.content, str)
            and "EARLIER CONVERSATION" in m.content
        ]
        self.assertEqual(len(blocks), 1)


class ASliceIsNeverEmptyOrEndless(unittest.TestCase):
    def test_one_enormous_message_still_gets_its_own_slice(self):
        """A single message over budget cannot be split into two, and must not
        become a slice of nothing that loops forever."""
        rec = _Recorder()
        big = [Message("user", "start"), Message("assistant", "ok")]
        big += [Message("assistant", "z" * 400000) for _ in range(6)]
        big += [Message("user", "now?"), Message("assistant", "here")]
        new, st = comp.compact(big, summarize=rec, ctx_limit=32768)
        self.assertTrue(st["ok"], st.get("reason"))
        self.assertLessEqual(rec.biggest, comp.summary_budget(32768))


class ItStillFailsSafely(unittest.TestCase):
    def test_a_model_that_raises_leaves_the_history_alone(self):
        def boom(_p):
            raise RuntimeError("no")

        h = _history(300)
        new, st = comp.compact(h, summarize=boom, ctx_limit=32768)
        self.assertFalse(st["ok"])
        self.assertIs(new, h)

    def test_a_model_that_says_nothing_truncates_rather_than_giving_up(self):
        h = _history(300)
        new, st = comp.compact(h, summarize=lambda _p: "  ", ctx_limit=32768)
        self.assertTrue(st["ok"], st.get("reason"))
        self.assertTrue(st["truncated"])
        self.assertLess(len(new), len(h))  # the middle is gone
        self.assertLess(st["after"], st["before"])

    def test_a_truncation_still_keeps_the_users_words(self):
        h = _history(300)
        new, st = comp.compact(h, summarize=lambda _p: "", ctx_limit=32768)
        self.assertTrue(st["truncated"])
        joined = " ".join(m.content for m in new if isinstance(m.content, str))
        self.assertIn("could not be summarised", joined)
        self.assertIn("reply", joined)  # a salvaged user line from the middle

    def test_a_real_summary_is_not_flagged_as_truncated(self):
        rec = _Recorder()
        _new, st = comp.compact(_history(300), summarize=rec, ctx_limit=32768)
        self.assertTrue(st["ok"])
        self.assertFalse(st["truncated"])


if __name__ == "__main__":
    unittest.main()
