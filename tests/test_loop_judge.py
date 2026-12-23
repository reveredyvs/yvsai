"""A smart loop's checker is a judge: your words, the worker's account, and the
work itself, read with fresh eyes.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_loop_gate import _Gate  # noqa: E402
from tests.envelopes import tier_at

ACCOUNT = {
    "asked": "a parser that reads the config, and tests for it",
    "did": "wrote parser.py and test_parser.py; the tests pass",
    "not_done": "nothing",
}


class _Judge(_Gate):
    def done_with(self, **kw):
        from yvsai.tools.registry import registry

        args = {"done": True, "evidence": "parser.py written and read back"}
        args.update(kw)
        return registry.dispatch("goal", args)


class TheAccountIsAskedInASmartLoop(_Judge):
    def test_a_done_without_it_is_refused_naming_what_is_missing(self):
        s = self.session(row=7)
        scope = self.start(s, "smart :ship the parser")
        out = self.done_with(asked=ACCOUNT["asked"])
        self.assertTrue(out.startswith("error: not done"), out)
        self.assertIn("did", out)
        self.assertIn("not_done", out)
        self.assertEqual(self.prompts, [], "the checker was asked anyway")
        self.assertIsNotNone(self.goals.current(scope))

    def test_the_refusal_does_not_count_toward_handing_it_over(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.done_with()
        self.done_with()
        self.done_with()
        self.verdicts = ["MET every path reads right"]
        out = self.done_with(**ACCOUNT)
        self.assertIn("every path reads right", out)

    def test_nothing_left_is_an_answer(self):
        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        self.verdicts = ["GAP no"]
        self.done_with(**ACCOUNT)
        self.assertEqual(len(self.prompts), 1)

    def test_a_plain_loop_does_not_ask_for_it(self):
        s = self.session(row=7)
        scope = self.start(s, ":ship the parser")
        self.done_with()
        self.assertIsNotNone(self.goals.last_done(scope))

    def test_no_loop_does_not_ask_for_it(self):
        s = self.session(row=7)
        scope = s._goal_scope()
        self.goals.set_goal(scope, "ship the parser", by="model")
        self.goals.set_plan(
            scope, route="w", proof="r", checks="review: it reads", by="model"
        )
        self.done_with()
        self.assertIsNotNone(self.goals.last_done(scope))


class TheJudgeIsGivenTheCase(_Judge):
    def _case(self) -> str:
        from yvsai.core.client import Message

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        s._remember_turn(Message("user", "make the parser read the config"))
        s._remember_turn(Message("assistant", "PRIVATE-REASONING-MARK"))
        s._remember_turn(Message("user", "and keep it simple, no classes"))
        s._remember_turn(
            Message("tool", "TOOL-RESULT-MARK", tool_call_id="c1")
        )
        self.verdicts = ["GAP no"]
        self.done_with(**ACCOUNT)
        self.assertEqual(len(self.prompts), 1)
        return self.prompts[0]

    def test_every_message_the_person_typed_is_there(self):
        p = self._case()
        self.assertIn("make the parser read the config", p)
        self.assertIn("and keep it simple, no classes", p)
        self.assertLess(
            p.index("read the config"), p.index("keep it simple"), "order"
        )

    def test_the_loops_want_is_there(self):
        self.assertIn("ship the parser", self._case())

    def test_their_words_ride_the_persons_envelope(self):
        p = self._case()
        at = p.index("keep it simple, no classes")
        self.assertEqual(tier_at(p, at), "user_message")
        self.assertLess(at, p.find("</user_message_", at))

    def test_the_account_rides_another_agents_envelope(self):
        p = self._case()
        for v in ACCOUNT.values():
            if v == "nothing":
                continue
            at = p.index(v)
            self.assertEqual(tier_at(p, at), "agent_message", v)

    def test_fresh_eyes_nothing_of_the_workers_turn(self):
        p = self._case()
        self.assertNotIn("PRIVATE-REASONING-MARK", p)
        self.assertNotIn("TOOL-RESULT-MARK", p)


class TheJudgesCallsAskTheWorkersGate(_Judge):
    """One gate for the worker's calls and the judge's: the turn loop's own,
    lifted out so it has one answer (`Session._call_permitted`)."""

    def _gated(self, answer):
        from unittest import mock

        from yvsai.tools import permissions

        s = self.session(row=7)
        asked: list[str] = []
        s.approval_prompt = lambda title, desc, asker=None, tool="": (
            asked.append(asker) or answer
        )
        from types import SimpleNamespace

        from yvsai.tools.registry import registry

        with (
            mock.patch.object(
                permissions.approvals, "permit_reason", return_value=None
            ),
            mock.patch.dict(
                registry.tools, {"write_file": SimpleNamespace(dangerous=True)}
            ),
            mock.patch.object(permissions.approvals, "record_tool"),
        ):
            out = s._call_permitted(
                "write_file", "/w/a.py", asker="the loop's checker"
            )
        return out, asked

    def test_a_card_names_the_checker(self):
        (ok, _refused, _route), asked = self._gated("deny")
        self.assertFalse(ok)
        self.assertEqual(asked, ["the loop's checker"])

    def test_a_no_is_the_refusal_the_loop_gives(self):
        from yvsai.tools import permissions

        (ok, refused, _r), _a = self._gated("deny")
        self.assertEqual(refused, permissions.refusal_message("deny"))

    def test_a_yes_says_the_user_approved_it(self):
        from yvsai.tools import permissions

        (ok, _refused, route), _a = self._gated("once")
        self.assertTrue(ok)
        self.assertEqual(route, permissions.BY_USER)

    def test_an_ungated_tool_is_not_asked(self):
        s = self.session(row=7)
        self.assertEqual(
            s._call_permitted("read_file", "/w/a.py"), (True, "", None)
        )


class ACardTheJudgePutsNamesTheJudge(_Judge):
    """`bash` and `fetch` put their own card inside `run()`, so the loop's gate
    never sees them and a label given there reached only the two file tools."""

    def _ask_bash(self, mode="manual"):
        from unittest import mock

        from yvsai.core import loopdriver
        from yvsai.tools import permissions
        from yvsai.tools.registry import registry

        from yvsai.tools.builtin import Command

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        bash = Command()
        p = mock.patch.dict(registry.tools, {"bash": bash})
        p.start()
        self.addCleanup(p.stop)
        cards: list = []

        def card(command, description, asker=None, tool="", labels=None):
            cards.append((command, asker))
            return "deny"

        s.approval_prompt = card
        s.gate_tool(bash)
        with (
            mock.patch.object(permissions.approvals, "session_mode", mode),
            mock.patch.object(
                permissions.approvals, "session_yolo", mode == "yolo"
            ),
        ):
            out = loopdriver._judge_call(
                s, "bash", '{"command": "echo judged > /dev/null"}'
            )
        return out, cards, s

    def test_the_card_names_the_checker(self):
        out, cards, _s = self._ask_bash()
        self.assertEqual(len(cards), 1, out)
        self.assertIn("checker", str(cards[0][1]).lower(), cards)

    def test_the_workers_own_card_does_not(self):
        """Control: the asker is the judge's only while it calls."""
        from unittest import mock

        from yvsai.tools import permissions
        from yvsai.tools.registry import registry

        _out, _cards, s = self._ask_bash()
        seen: list = []
        s.approval_prompt = (
            lambda command, description, asker=None, tool="", labels=None: (
                seen.append(asker) or "deny"
            )
        )
        s.gate_tool(registry.tools["bash"])
        with mock.patch.object(
            permissions.approvals, "session_mode", "manual"
        ):
            registry.dispatch("bash", '{"command": "echo worker > /dev/null"}')
        self.assertEqual(seen, [None])


class WhatTheJudgeReadsIsNotTheWorkersReading(_Judge):
    def test_the_record_is_as_the_worker_left_it(self):
        import json
        from unittest import mock

        from yvsai.core import loopdriver
        from yvsai.tools import builtin
        from yvsai.tools.registry import registry

        s = self.session(row=7)
        path = Path(self.tmp.name) / "parser.py"
        path.write_text("def parse(t):\n    return t\n")
        before = dict(builtin.state.seen)
        with mock.patch.dict(
            registry.tools, {"read_file": builtin.ReadFile()}
        ):
            out = loopdriver._judge_call(
                s, "read_file", json.dumps({"path": str(path)})
            )
        self.assertIn("def parse", out)
        self.assertEqual(builtin.state.seen, before)
        self.assertIsNotNone(builtin.state.check(path))  # still unread


class TheWorkOnDiskIsWhatTheRuntimeSaw(_Judge):
    def test_files_the_tools_wrote_are_handed_to_the_reading_rule(self):
        from yvsai.core import loopdriver

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        path = Path(self.tmp.name) / "parser.py"
        path.write_text("def parse(t):\n    return t\n")
        s._written[str(path)] = (0, 0)
        s._written[str(Path(self.tmp.name) / "gone.py")] = (0, 0)
        seen: list = []
        with __import__("unittest.mock").mock.patch.object(
            loopdriver,
            "check",
            lambda app, system, prompt, **kw: seen.append(kw) or "GAP no",
        ):
            self.done_with(
                **{**ACCOUNT, "did": "wrote parser.py and /etc/claimed.py"}
            )
        self.assertEqual(seen[0]["must_read"], [str(path)])


class WhatItReadIsSaid(_Judge):
    def test_the_count_is_on_the_screen_and_in_the_answer(self):
        from unittest import mock

        from yvsai.core import loopdriver

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")

        def check(app, system, prompt, **kw):
            app.loop.reads = 3
            return "MET the parser reads right"

        rows: list[str] = []
        with (
            mock.patch.object(loopdriver, "check", check),
            mock.patch.object(
                loopdriver.render,
                "loop_check",
                lambda text, t, tone="note": rows.append(text),
            ),
        ):
            out = self.done_with(**ACCOUNT)
        self.assertTrue(any("read 3 files" in r for r in rows), rows)
        self.assertIn("read 3 files", out)


class TheirWordsAreKeptWhole(_Judge):
    def test_a_long_conversation_keeps_the_first_and_the_latest(self):
        from yvsai.core import loopdriver
        from yvsai.core.client import Message

        s = self.session(row=7)
        self.start(s, "smart :ship the parser")
        s._remember_turn(Message("user", "FIRST ask: the parser"))
        for i in range(12):
            s._remember_turn(Message("user", f"middle {i} " + "x" * 3000))
        s._remember_turn(Message("user", "LATEST: also a README"))
        said, left_out = loopdriver.person_words(s)
        self.assertEqual(said[0], "FIRST ask: the parser")
        self.assertEqual(said[-1], "LATEST: also a README")
        self.assertGreater(left_out, 0)
        self.assertLessEqual(
            sum(len(w) for w in said), loopdriver.PERSON_CHARS
        )


if __name__ == "__main__":
    unittest.main()
