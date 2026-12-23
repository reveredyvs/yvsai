"""Compaction keeps verbatim the rounds nearest the goal and only with the
setting on.
"""

from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())

from yvsai.core import compaction as C  # noqa: E402
from yvsai.core.client import Message  # noqa: E402


def call(i: int) -> Message:
    return Message(
        "assistant",
        "",
        tool_calls=[
            {
                "id": f"c{i}",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }
        ],
    )


def reply(i: int, text: str) -> Message:
    return Message("tool", text, tool_call_id=f"c{i}", name="read_file")


def history() -> list[Message]:
    h = [
        Message("user", "goal: fix the proxy port"),
        Message("assistant", "ok"),
    ]
    for i in range(1, 7):
        topic = "proxy port" if i == 3 else "chimes and colours"
        h.append(Message("user", f"turn {i} about {topic} " + "x" * 800))
        h.append(call(i))
        h.append(reply(i, f"result {i} about {topic} " + "y" * 800))
        h.append(Message("assistant", f"done {i} " + "z" * 100))
    h.append(Message("user", "and now?"))
    h.append(Message("assistant", "next"))
    return h


def salience_for(topic: str):

    def score(m: Message) -> float:
        text = m.content if isinstance(m.content, str) else ""
        if topic not in text:
            return 0.05
        return 0.9 if text.startswith("result") else 0.5

    return score


class Rounds(unittest.TestCase):
    def test_a_call_and_its_replies_are_one_round(self):
        middle = [
            Message("user", "u"),
            call(1),
            reply(1, "r"),
            Message("assistant", "a"),
        ]
        self.assertEqual(C.rounds(middle), [[0], [1, 2], [3]])

    def test_pick_keeps_whole_rounds_within_the_budget(self):
        middle = [
            Message("user", "u about proxy port"),
            call(1),
            reply(1, "about proxy port " + "y" * 200),
            Message("assistant", "about chimes"),
        ]
        picked = C.pick_salient(
            middle, salience_for("proxy port"), budget_tokens=10_000
        )
        self.assertEqual(picked, {0, 1, 2})
        # A budget too small for the round keeps nothing of it.
        self.assertEqual(
            C.pick_salient(
                middle, salience_for("proxy port"), budget_tokens=5
            ),
            set(),
        )


class Compact(unittest.TestCase):
    def compact(self, salience=None):
        return C.compact(
            history(),
            summarize=lambda text: "SUMMARY",
            ctx_limit=16000,
            salience=salience,
        )

    def test_the_salient_round_survives_verbatim_and_the_rest_is_summarised(
        self,
    ):
        new, st = self.compact(salience_for("proxy port"))
        self.assertTrue(st["ok"], st)
        texts = [m.content for m in new if isinstance(m.content, str)]
        self.assertTrue(any("result 3 about proxy port" in t for t in texts))
        self.assertFalse(any("result 1 about chimes" in t for t in texts))
        self.assertGreaterEqual(st.get("salient", 0), 1)

    def test_no_tool_pair_is_split(self):
        new, _st = self.compact(salience_for("proxy port"))
        self.assertEqual(C.sanitize_tool_pairs(new), new)
        ids_called = {
            tc["id"] for m in new if m.tool_calls for tc in m.tool_calls
        }
        ids_replied = {m.tool_call_id for m in new if m.role == "tool"}
        self.assertEqual(ids_called, ids_replied)

    def test_without_a_salience_the_output_is_todays(self):
        base, _ = self.compact(None)
        again, _ = self.compact(None)
        self.assertEqual([m.content for m in base], [m.content for m in again])
        self.assertFalse(
            any(
                "result 3 about proxy port" in (m.content or "")
                for m in base
                if isinstance(m.content, str)
            )
        )


class TheSetting(unittest.TestCase):
    def test_it_exists_and_is_off_by_default(self):
        from yvsai.core.params import ALL

        p = ALL["compaction_salience"]
        self.assertIs(p.type, bool)
        self.assertFalse(p.default)
        self.assertIn("replay", p.help.lower())

    def test_do_compact_passes_a_salience(self):
        import inspect

        from yvsai.core.session import Session

        src = inspect.getsource(Session.do_compact)
        self.assertIn("salience=", src)
        self.assertIn("compaction_salience", src)


if __name__ == "__main__":
    unittest.main()
