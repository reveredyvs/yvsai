from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SUMMARY = (
    "## Outstanding\nNone.\n\n## Goal\nship it\n\n"
    "## Constraints & preferences\n- none\n\n## Done\n1. read a.py\n\n"
    "## State\ncwd /work\n\n## Blocked\nnone\n"
)

CTX = 32768


def pct(n: int) -> int:
    return int(CTX * n / 100)


def _call(n: int) -> dict:
    return {
        "id": f"c{n}",
        "type": "function",
        "function": {
            "name": "compute",
            "arguments": json.dumps({"expression": f"{n}+{n}"}),
        },
    }


class Overflow(Exception):
    """What the client raises for a request the window cannot hold."""


OVERFLOW = (
    "HTTP 400 from the provider — request (40000 tokens) exceeds the "
    "available context size (32768 tokens), try increasing it"
)


class _Rig(unittest.TestCase):
    """A Session, builtin tools, a client scripted per request."""

    def setUp(self):
        self._home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tempfile.mkdtemp()
        self.addCleanup(self._restore)
        from yvsai.tools.builtin import BUILTIN_TOOLS
        from yvsai.tools.registry import registry
        from yvsai.ui import render

        for tl in BUILTIN_TOOLS:
            registry.add_tool(tl)
        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)

    def _restore(self):
        if self._home is None:
            os.environ.pop("YVSAI_HOME", None)
        else:
            os.environ["YVSAI_HOME"] = self._home

    def session(self, settings=None, summarise=None, script=()):
        from yvsai.core.client import Message, Stats
        from yvsai.core.session import Session

        s = Session()
        s.settings = {**s.settings, "ctx": CTX, **(settings or {})}
        s.srv.state.running = True
        s._ctx_cache = CTX
        s._session_id = None
        self.seen: list[tuple[str, list, dict, dict]] = []
        it = iter(enumerate(script, 1))
        rig = self

        class Client:
            def stream_chat(inner, messages, settings, **kw):
                kind = kw.get("kind")
                rig.seen.append((kind, list(messages), dict(settings), kw))
                if kind == "compaction":
                    if summarise is not None:
                        return summarise(messages, settings, kw)
                    return SUMMARY, Stats(), []
                if kind != "turn":
                    return "", Stats(), []
                n, step = next(it)
                if step == "overflow":
                    raise Overflow(OVERFLOW)
                tokens, calls = step
                st = Stats(prompt_tokens=tokens)
                if calls:
                    return "", st, [_call(n)]
                return "done", st, []

        s.client = Client()
        h = [Message("user", "start"), Message("assistant", "ok")]
        for i in range(60):
            h.append(Message("user", f"turn {i} " + "x" * 900))
            h.append(Message("assistant", f"reply {i}"))
        s.history = h
        return s

    def anchor(self, s, tokens):
        s._last_prompt_tokens = tokens
        s._measured_at = len(s.history)
        s.invalidate_ctx()

    def kinds(self, kind):
        return [x for x in self.seen if x[0] == kind]

    @staticmethod
    def has_summary(msgs) -> bool:
        from yvsai.core import compaction as comp

        return any(comp.is_summary(m) for m in msgs)

    def said(self) -> str:
        import re

        return re.sub(r"\x1b\[[0-9;]*m", "", self.out.getvalue())


class TheThresholdIsASetting(_Rig):
    """`maybe_autocompact` compacted at a literal 80, and `_autocompact` was
    saved and restored by a list that nothing could write to."""

    def test_the_settings_exist(self):
        from yvsai.core.params import ALL

        self.assertEqual(ALL["compact_at"].default, 80)
        self.assertIs(ALL["autocompact"].default, True)

    def test_it_compacts_where_you_set_it(self):
        s = self.session({"compact_at": 60}, script=[(pct(65), False)])
        s._send("go")
        self.assertTrue(self.kinds("compaction"))

    def test_and_not_before(self):
        # The control: the same 65% under the default 80 compacts
        # nothing.
        s = self.session(script=[(pct(65), False)])
        s._send("go")
        self.assertEqual(self.kinds("compaction"), [])

    def test_off_is_off(self):
        s = self.session({"autocompact": False}, script=[(pct(90), False)])
        s._send("go")
        self.assertEqual(self.kinds("compaction"), [])

    def test_a_loop_compacts_at_the_lower_of_the_two(self):
        from yvsai.core.session import Session

        s = Session.__new__(Session)
        s.settings = {"compact_at": 50, "loop_compact_at": 70}
        s.loop = NS(active=True)
        self.assertEqual(s._compact_threshold(), 50)
        s.settings = {"compact_at": 90, "loop_compact_at": 70}
        self.assertEqual(s._compact_threshold(), 70)


class AFailedCompactionWaits(_Rig):
    """Only a compaction that succeeded and saved under a tenth counted toward
    the brake."""

    def _failing(self, messages, settings, kw):
        raise RuntimeError("the provider is down")

    def test_it_is_asked_once_not_every_round(self):
        s = self.session(
            summarise=self._failing,
            script=[(pct(85), True), (pct(86), True), (pct(87), False)],
        )
        s._send("go")
        self.assertEqual(self.said().count("compaction skipped"), 1)
        # One attempt is two requests: the ask in place, then the first
        # slice, which raises the same.
        self.assertEqual(len(self.kinds("compaction")), 2)

    def test_it_tries_again_once_the_conversation_has_grown(self):
        from yvsai.core.client import Message

        s = self.session()
        calls = []
        s.do_compact = lambda **_k: calls.append(1) or False
        self.anchor(s, pct(85))
        s.maybe_autocompact()
        self.assertEqual(len(calls), 1)
        s.maybe_autocompact()
        self.assertEqual(len(calls), 1)
        s.history.append(Message("user", "y" * (pct(15) * 4)))
        s.invalidate_ctx()
        s.maybe_autocompact()
        self.assertEqual(len(calls), 2)

    def test_a_smaller_conversation_lets_go_of_the_hold(self):
        from yvsai.core.client import Message

        s = self.session()
        calls = []
        s.do_compact = lambda **_k: calls.append(1) or False
        self.anchor(s, pct(85))
        s.maybe_autocompact()
        # /new, a rewind, a resume of a shorter conversation: smaller
        # than the hold, so the hold is about a conversation gone.
        s.history = [Message("user", "z" * (pct(90) * 4))]
        s._last_prompt_tokens = 0
        s._measured_at = 0
        s.invalidate_ctx()
        s._compact_hold = 10**9
        s.maybe_autocompact()
        self.assertEqual(len(calls), 2)

    def test_a_compaction_by_hand_arms_no_hold(self):
        s = self.session(summarise=self._failing)
        s.do_compact(manual=True)
        self.assertIsNone(s._compact_hold)


class AnOverflowInARoundIsOffered(_Rig):
    """The overflow card was reached from a turn's first request only."""

    def test_the_round_is_asked_again_after_the_move(self):
        s = self.session(
            script=[(pct(10), True), "overflow", (pct(20), False)]
        )
        offered = []

        def move(need, limit, saved=""):
            offered.append(limit)
            return s.do_compact(manual=True)

        s._offer_move = move
        s._send("go")
        self.assertEqual(offered, [32768])
        turns = self.kinds("turn")
        self.assertEqual(len(turns), 3)
        self.assertTrue(self.has_summary(turns[2][1]))
        self.assertEqual(s.history[-1].content, "done")

    def test_no_move_ends_the_turn(self):
        s = self.session(
            script=[(pct(10), True), "overflow", (pct(20), False)]
        )
        s._offer_move = lambda need, limit, saved="": False
        s._send("go")
        self.assertEqual(len(self.kinds("turn")), 2)

    def test_a_declined_card_is_still_traced(self):
        """The 400 rendered and never recorded is the hole
        `test_history_repair` pins; a card nobody took is that 400."""
        from unittest import mock

        from yvsai.core import session as sess

        rows = []
        real = sess.trace.event

        def spy(name, **kw):
            rows.append((name, kw))
            return real(name, **kw)

        s = self.session(script=[(pct(10), True), "overflow"])
        s._offer_move = lambda need, limit, saved="": False
        with mock.patch.object(sess.trace, "event", spy):
            s._send("go")
        errs = [kw for n, kw in rows if n == "turn_error"]
        self.assertEqual(len(errs), 1, rows)
        self.assertEqual(errs[0]["where"], "tool_round")

    def test_a_new_conversation_ends_the_turn(self):
        # The card's "new" empties the history and answers no retry:
        # the request in hand is gone, so the round is not asked again.
        s = self.session(
            script=[(pct(10), True), "overflow", (pct(20), False)]
        )

        def new(need, limit, saved=""):
            s.history = []
            return False

        s._offer_move = new
        s._send("go")
        self.assertEqual(len(self.kinds("turn")), 2)
        self.assertNotIn("Traceback", self.said())

    def test_a_provider_move_retries_with_its_note(self):
        from yvsai.core.client import Message

        NOTE = "the endpoint changed between these two requests"
        s = self.session(
            script=[(pct(10), True), "overflow", (pct(20), False)]
        )

        def move(need, limit, saved=""):
            s._remember_turn(Message("user", NOTE))
            return True

        s._offer_move = move
        s._send("go")
        turns = self.kinds("turn")
        self.assertEqual(len(turns), 3)
        self.assertEqual(turns[2][1][-1].content, NOTE)


class BeforeTheFirstRequest(_Rig):
    """The threshold was asked after a turn's first request and between rounds,
    never before the first: a turn that began past the line sent its whole
    prompt once and compacted afterwards."""

    def test_a_turn_that_starts_past_the_line_compacts_first(self):
        s = self.session(script=[(pct(30), False)])
        self.anchor(s, pct(85))
        s._send("go")
        turns = self.kinds("turn")
        self.assertTrue(self.has_summary(turns[0][1]))


class YourWordsAfterCompact(_Rig):
    """`/compact focus on the auth work` ran a plain compaction: the handler
    took the argument and passed nothing on."""

    WORDS = "keep every detail of the auth work"

    def test_the_summariser_is_given_them(self):
        from yvsai.commands.session import cmd_compact

        s = self.session()
        cmd_compact(s, self.WORDS)
        asks = self.kinds("compaction")
        self.assertTrue(asks)
        sent = json.dumps(
            [str(m.content) for _k, msgs, _s, _kw in asks for m in msgs]
        )
        self.assertIn(self.WORDS, sent)

    def test_bare_compact_still_compacts(self):
        from yvsai.commands.session import cmd_compact

        s = self.session()
        cmd_compact(s, "")
        self.assertTrue(self.has_summary(s.history))


class TheConversationAsItWasSent(_Rig):
    """The summariser read the middle as a new prompt: on the three longest
    stored conversations about two thirds of the folded turns' size, none of it
    from a cache, each row cut at 4,000 characters."""

    def test_the_ask_ends_the_conversation_as_sent(self):
        s = self.session()
        s.do_compact(manual=True)
        first = self.kinds("compaction")[0]
        _k, msgs, settings, kw = first
        self.assertEqual(msgs[0].role, "system")
        self.assertIn('kind="compact_ask"', msgs[-1].content)
        body = [m for m in msgs[1:-1]]
        self.assertTrue(any("turn 3 " in str(m.content) for m in body))
        from yvsai.tools.registry import registry

        self.assertEqual(kw.get("tools"), registry.tool_schemas())

    def test_a_local_server_is_told_no_calls(self):
        s = self.session()
        s.do_compact(manual=True)
        _k, _m, settings, _kw = self.kinds("compaction")[0]
        self.assertEqual(settings.get("_tool_choice"), "none")

    def test_a_conversation_past_its_window_goes_to_the_slices(self):
        s = self.session()
        self.anchor(s, pct(99))
        s.do_compact(manual=True)
        _k, msgs, _s, kw = self.kinds("compaction")[0]
        self.assertEqual(len(msgs), 1)
        self.assertIn('kind="summary_ask"', msgs[0].content)

    def test_a_call_instead_of_a_summary_falls_back(self):
        from yvsai.core.client import Stats

        def answer(messages, settings, kw):
            if 'kind="compact_ask"' in str(messages[-1].content):
                return "", Stats(), [_call(9)]
            return SUMMARY, Stats(), []

        s = self.session(summarise=answer)
        self.assertTrue(s.do_compact(manual=True))
        asks = self.kinds("compaction")
        self.assertIn('kind="compact_ask"', str(asks[0][1][-1].content))
        self.assertIn('kind="summary_ask"', str(asks[1][1][0].content))
        self.assertTrue(self.has_summary(s.history))


class TheTurnInFlightIsWhatIsCached(_Rig):
    """Mid-turn the in-place ask was built from the stored history, which does
    not hold the notes `_send` splices in above the user's message."""

    def test_the_ask_extends_the_last_request(self):
        from unittest import mock

        from yvsai.tools.registry import registry

        s = self.session(
            settings={"compact_at": 60},
            script=[(pct(50), True), (pct(65), True), (pct(20), False)],
        )
        with mock.patch.object(
            registry, "context_for", lambda text: "the parser is p.py"
        ):
            s._send("go")
        asks = [
            x
            for x in self.kinds("compaction")
            if 'kind="compact_ask"' in str(x[1][-1].content)
        ]
        self.assertEqual(len(asks), 1)
        _k, sent, _st, kw = asks[0]
        turns = self.kinds("turn")
        last = turns[1]
        self.assertTrue(
            any("the parser is p.py" in str(m.content) for m in last[1])
        )

        def shape(msgs):
            return [(m.role, str(m.content)) for m in msgs]

        body = sent[:-1]
        self.assertEqual(shape(body[: len(last[1])]), shape(last[1]))
        self.assertEqual(kw.get("tools"), last[3].get("tools"))


class ACutSummaryIsNotTakenForWhole(_Rig):
    """`finish_reason` was never read on the summary: one cut at its cap was
    committed as complete, and the missing-section check covers only the first
    three sections, which come first."""

    def test_it_is_asked_again_with_more_room(self):
        from yvsai.core.client import Stats

        got = []

        def answer(messages, settings, kw):
            got.append((settings.get("max_tokens"), messages[-1].content))
            if len(got) == 1:
                return SUMMARY[:40], Stats(finish="length"), []
            return SUMMARY, Stats(finish="stop"), []

        s = self.session(summarise=answer)
        # Past its window, so the slices are what is asked.
        self.anchor(s, pct(99))
        self.assertTrue(s.do_compact(manual=True))
        self.assertGreaterEqual(len(got), 2)
        self.assertEqual(got[1][1], got[0][1])
        self.assertGreater(got[1][0], got[0][0])

    def test_one_cut_twice_says_so(self):
        from yvsai.core.client import Stats

        def answer(messages, settings, kw):
            return SUMMARY[:60], Stats(finish="length"), []

        s = self.session(summarise=answer)
        self.anchor(s, pct(99))
        s.do_compact(manual=True)
        block = next(m for m in s.history if self.has_summary([m]))
        self.assertIn("cut at its length limit", block.content)


class TheReportCountsThePrefix(_Rig):
    def test_the_prefix_reaches_the_report(self):
        from yvsai.core import compaction as comp

        s = self.session()
        seen = []
        real = comp.calibrate_report

        def spy(st, before, prefix=0):
            seen.append(prefix)
            return real(st, before, prefix=prefix)

        comp.calibrate_report = spy
        self.addCleanup(setattr, comp, "calibrate_report", real)
        s._prefix_tokens = 5000
        s.do_compact(manual=True)
        self.assertEqual(seen, [5000])


class TheWarningFollowsTheSetting(_Rig):
    """ "context 80%."""

    def test_silent_while_autocompaction_will_do_it(self):
        s = self.session()
        self.anchor(s, pct(85))
        s.warn_context()
        self.assertNotIn("/compact", self.said())

    def test_said_at_the_setting_when_it_is_off(self):
        s = self.session({"autocompact": False, "compact_at": 60})
        self.anchor(s, pct(65))
        s.warn_context()
        self.assertIn("/compact", self.said())


class TheOverflowCardReadsTheAnswer(unittest.TestCase):
    def test_a_compaction_of_the_same_length_counts(self):
        from yvsai.app import Repl

        app = NS(
            t=None,
            history=[1, 2, 3],
            do_compact=lambda manual=False, **k: True,
        )
        self.assertTrue(Repl._apply_move(app, "compact"))


if __name__ == "__main__":
    unittest.main()
