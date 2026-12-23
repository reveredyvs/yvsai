"""Nothing irreversible happens because a question went unanswered quickly."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import compaction as comp  # noqa: E402
from yvsai.core.client import Message  # noqa: E402
from yvsai.core.fitting import STOP, candidates, overflow_question  # noqa: E402


def _history(n=300, chars=3000):
    out = [Message("user", "start"), Message("assistant", "ok")]
    for i in range(n):
        out.append(Message("assistant", f"a{i} " + "x" * chars))
        out.append(Message("user", f"b{i} " + "y" * chars))
    return out + [Message("user", "now?"), Message("assistant", "here")]


class ThereIsAlwaysAWayToSayNo(unittest.TestCase):
    def _q(self):
        return overflow_question(190000, 32768, candidates(190000, {}), "")

    def test_leaving_it_alone_is_on_the_card(self):
        _h, opts, _a = self._q()
        self.assertIn(STOP, [o.label for o in opts])

    def test_it_maps_to_doing_nothing(self):
        _h, _o, actions = self._q()
        self.assertEqual(actions[STOP], "stop")

    def test_it_survives_a_full_card(self):
        """Four options is the ceiling."""
        from yvsai.backend.providers import Provider

        cat = {
            "p": Provider(
                name="p",
                base_url="https://p/v1",
                models=["a", "b", "c"],
                info={k: {"ctx": 9_000_000} for k in ("a", "b", "c")},
            )
        }
        _h, opts, _a = overflow_question(
            190000, 32768, candidates(190000, cat), "p:a"
        )
        self.assertIn(STOP, [o.label for o in opts])


class AnInterruptedCompactionChangesNothing(unittest.TestCase):
    def test_a_stop_mid_summary_leaves_the_history_alone(self):
        """`should_stop` ends the stream and hands back whatever arrived."""
        h = _history()
        new, st = comp.compact(
            h,
            summarize=lambda _p: "half a summ",
            ctx_limit=32768,
            should_stop=lambda: True,
        )
        self.assertFalse(st["ok"])
        self.assertIs(new, h, "it committed a partial summary")

    def test_it_says_it_was_stopped_rather_than_that_it_failed(self):
        _new, st = comp.compact(
            _history(),
            summarize=lambda _p: "x",
            ctx_limit=32768,
            should_stop=lambda: True,
        )
        self.assertIn("stop", str(st.get("reason", "")).lower())

    def test_without_a_stop_it_still_compacts(self):
        new, st = comp.compact(
            _history(), summarize=lambda _p: "a real summary", ctx_limit=32768
        )
        self.assertTrue(st["ok"], st.get("reason"))
        self.assertLess(len(new), len(_history()))

    def test_a_stop_that_arrives_late_still_prevents_the_swap(self):
        calls = {"n": 0}

        def stopping():
            calls["n"] += 1
            return calls["n"] > 1  # false at entry, true afterwards

        h = _history()
        new, st = comp.compact(
            h,
            summarize=lambda _p: "s",
            ctx_limit=32768,
            should_stop=stopping,
        )
        self.assertIs(new, h)


if __name__ == "__main__":
    unittest.main()
