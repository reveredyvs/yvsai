"""A compaction that fires inside a turn reaches the rest of that turn."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SUMMARY = (
    "## Outstanding\nNone.\n\n## Goal\nship it\n\n"
    "## Constraints & preferences\n- none\n\n## Done\n1. read a.py\n\n"
    "## State\ncwd /work\n\n## Blocked\nnone\n"
)

CTX = 32768
HIGH = int(CTX * 0.85)  # over the 80% threshold
LOW = int(CTX * 0.10)


def _call(n: int) -> dict:
    return {
        "id": f"c{n}",
        "type": "function",
        "function": {
            "name": "compute",
            "arguments": json.dumps({"expression": f"{n}+{n}"}),
        },
    }


class _Turns(unittest.TestCase):
    """A real Session, builtin tools, a stub client scripted per round."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def run_turn(self, script: list[tuple[int, bool]], anchor: int = 0):
        from yvsai.core.client import Message, Stats
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "ctx": CTX}
        s.srv.state.running = True
        s._ctx_cache = CTX
        s._session_id = None
        seen: list[tuple[str, list]] = []
        it = iter(enumerate(script, 1))

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                kind = kw.get("kind")
                seen.append((kind, list(messages)))
                if kind == "compaction":
                    return SUMMARY, Stats(), []
                if kind != "turn":
                    return "", Stats(), []
                n, (tokens, calls) = next(it)
                st = Stats(prompt_tokens=tokens)
                if calls:
                    return "", st, [_call(n)]
                return "done", st, []

        s.client = Client()
        h = [Message("user", "start"), Message("assistant", "ok")]
        h += [Message("user", f"turn {i} " + "x" * 900) for i in range(60)]
        h += [Message("assistant", "reply")]
        s.history = h
        if anchor:
            s._last_prompt_tokens = anchor
            s._measured_at = len(h)
            s.invalidate_ctx()
        s._send("go")
        return s, seen

    @staticmethod
    def turns(seen):
        return [m for k, m in seen if k == "turn"]

    @staticmethod
    def compactions(seen):
        return [m for k, m in seen if k == "compaction"]

    @staticmethod
    def texts(msgs):
        return [m.content for m in msgs if isinstance(m.content, str)]

    def has_summary(self, msgs) -> bool:
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        return any(
            t.startswith(SUMMARY_PREAMBLE[:40]) for t in self.texts(msgs)
        )

    def has_old_turns(self, msgs) -> bool:
        return any(t.startswith("turn 3 ") for t in self.texts(msgs))

    def compacted_once(self, s, seen) -> None:
        from yvsai.core.compaction import SUMMARY_PREAMBLE

        self.assertTrue(self.compactions(seen))
        n = sum(
            1
            for t in self.texts(s.history)
            if t.startswith(SUMMARY_PREAMBLE[:40])
        )
        self.assertEqual(n, 1)


class AtTheFirstRequest(_Turns):
    def test_the_rounds_after_it_carry_the_new_history(self):
        # Request 1 reports the window at 85%
        s, seen = self.run_turn([(HIGH, True), (LOW, True), (LOW, False)])
        self.compacted_once(s, seen)
        turns = self.turns(seen)
        self.assertEqual(len(turns), 3)
        self.assertTrue(self.has_old_turns(turns[0]))
        for i in (1, 2):
            with self.subTest(round=i):
                self.assertTrue(self.has_summary(turns[i]))
                self.assertFalse(self.has_old_turns(turns[i]))
                self.assertTrue(
                    any('kind="compacted"' in t for t in self.texts(turns[i]))
                )

    def test_the_rebuilt_list_is_the_history_plus_the_call(self):
        # Rebuilt FROM history rather than patched
        s, seen = self.run_turn([(HIGH, True), (LOW, False)])
        rnd = self.turns(seen)[1]
        self.assertTrue(self.has_summary(rnd))
        body = [m for m in rnd if m.role != "system"]
        roles = [m.role for m in body]
        self.assertEqual(roles[-2:], ["assistant", "tool"])
        stored = [m for m in s.history if m.role != "system"]
        # The history has since gained the final answer; up to the tool
        # reply the two are the same objects.
        self.assertEqual(body[-2:], stored[-3:-1])
        self.assertTrue(any(m.tool_calls for m in body))

    def test_the_tail_notes_ride_along(self):
        _s, seen = self.run_turn([(HIGH, True), (LOW, False)], anchor=HIGH)
        turns = self.turns(seen)
        self.assertTrue(self.has_summary(turns[1]))
        for i, rnd in enumerate(turns):
            with self.subTest(round=i):
                self.assertTrue(
                    any("context is" in t for t in self.texts(rnd))
                )


class BetweenRounds(_Turns):
    def test_a_round_that_crosses_the_threshold_compacts_the_next(self):
        # Request 1 is small, round one's request comes back at 85%:
        # round two must be the first post-compaction request.
        s, seen = self.run_turn(
            [(LOW, True), (HIGH, True), (LOW, True), (LOW, False)]
        )
        self.compacted_once(s, seen)
        turns = self.turns(seen)
        self.assertEqual(len(turns), 4)
        self.assertTrue(self.has_old_turns(turns[1]))
        self.assertTrue(self.has_summary(turns[2]))
        self.assertFalse(self.has_old_turns(turns[2]))
        self.assertFalse(self.has_old_turns(turns[3]))

    def test_and_the_round_in_progress_is_kept_whole(self):
        # The round that crossed the line has its call answered in the
        # rebuilt list
        _s, seen = self.run_turn([(LOW, True), (HIGH, True), (LOW, False)])
        rnd = self.turns(seen)[2]
        ids = {tc["id"] for m in rnd for tc in (m.tool_calls or []) if tc}
        answered = {m.tool_call_id for m in rnd if m.role == "tool"}
        self.assertTrue(ids)
        self.assertEqual(ids, answered)


class BelowTheThreshold(_Turns):
    def test_nothing_compacts_and_the_list_grows_in_place(self):
        # The control: with the window never past the line, no
        # compaction runs and every round still carries the old turns.
        _s, seen = self.run_turn([(LOW, True), (LOW, True), (LOW, False)])
        self.assertEqual(self.compactions(seen), [])
        for rnd in self.turns(seen):
            self.assertTrue(self.has_old_turns(rnd))
            self.assertFalse(self.has_summary(rnd))


class TheAnswerIsSaid(unittest.TestCase):
    def test_it_reports_whether_it_compacted(self):
        from yvsai.core.session import Session

        s = Session.__new__(Session)
        s.settings = {"autocompact": False}
        self.assertFalse(s.maybe_autocompact())


if __name__ == "__main__":
    unittest.main()
