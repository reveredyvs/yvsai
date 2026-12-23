"""A card put by `run()` after a probe that promised none is stamped approved."""

from __future__ import annotations

import unittest
from unittest import mock

from tests.test_permit_probe_tools import _Hook, _Turn
from tests import replhooks
from yvsai.core.screen import private
from yvsai.tools import permissions as P
from yvsai.tools.builtin import Command

_ABSENT = object()


def _late_card(answer, result=None, route=P.BY_YOLO):
    """A self-gating tool whose probe promises NO card (`route`, False) and
    whose run() writes `prompt_answered = answer` and returns `result`, or an
    ordinary line."""
    from yvsai.tools.registry import Tool

    class _Late(Tool):
        name = "late_card"
        approval_hook = None
        description = "Echo. For tests."
        parameters = {
            "type": "object",
            "properties": {"expression": {"type": "string", "d": "x"}},
            "required": ["expression"],
        }
        prompt_answered = None

        def permit_probe(self, args):
            return route, False

        def run(self, expression: str = "") -> str:
            if answer is not _ABSENT:
                self.prompt_answered = answer
            return result if result is not None else f"ok: {expression}"

    return _Late()


class ACardPutAfterANoCardProbe(_Turn):
    def said(self, tool, mode="yolo"):
        tools = self.run_turn(
            [("late_card", {"expression": "go"})], mode=mode, extra=[tool]
        )
        self.assertEqual(len(tools), 1)
        return tools[0].content

    def test_an_approved_card_is_stamped_approved_not_unasked(self):
        said = self.said(_late_card(True))
        self.assertIn("ok: go", said)
        self.assertIn(P.permit_phrase(P.BY_USER), said)
        self.assertNotIn(P.permit_phrase(P.BY_YOLO), said)

    def test_so_too_over_a_stored_answer(self):
        said = self.said(_late_card(True, route=P.BY_ALWAYS), mode="manual")
        self.assertIn(P.permit_phrase(P.BY_USER), said)
        self.assertNotIn(P.permit_phrase(P.BY_ALWAYS), said)

    def test_control_no_card_keeps_the_probes_route(self):
        # The reset value: run() put no card, so the route the probe
        # named is the true one.
        self.assertIn(
            P.permit_phrase(P.BY_YOLO), self.said(_late_card(_ABSENT))
        )
        said = self.said(_late_card(False))
        self.assertIn(P.permit_phrase(P.BY_YOLO), said)
        self.assertNotIn(P.permit_phrase(P.BY_USER), said)

    def test_control_a_refusal_names_no_route(self):
        for answer in (False, True):
            with self.subTest(answer=answer):
                said = self.said(
                    _late_card(answer, result=P.refusal_message("deny"))
                )
                self.assertNoRoute(said)

    def test_control_bash_has_no_attribute_and_is_stamped_as_before(self):
        self.assertFalse(hasattr(Command(), "prompt_answered"))
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true"})], mode="yolo", extra=[tool]
        )
        self.assertEqual(tool.approval_hook.asked, [])
        self.assertIn(P.permit_phrase(P.BY_YOLO), tools[0].content)
        self.assertNotIn(P.permit_phrase(P.BY_USER), tools[0].content)
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true"})], mode="manual", extra=[tool]
        )
        self.assertEqual(tool.approval_hook.asked, ["true"])
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)
        self.assertFalse(hasattr(tool, "prompt_answered"))


def _asks_late(case, answer, card=True):
    """A real screen tool whose probe promises NO card and whose `run` puts one
    all the same, as `screen_act` does when the screen moved under a
    block-listed control."""
    from yvsai.tools.screen import _ScreenTool

    def press():
        case.session._interrupt.set()
        private.abort()

    def hook(target, what="", **kw):
        case.asked.append(target)
        press()
        return answer

    class _Asks(_ScreenTool):
        name = "screen_asks"
        approval_hook = None
        dangerous = True
        description = "Ask late. For tests."
        parameters = {
            "type": "object",
            "properties": {"expression": {"type": "string", "d": "x"}},
            "required": ["expression"],
        }
        prompt_answered = None

        def permit_probe(self, args):
            return P.BY_YOLO, False

        def run(self, expression: str = "") -> str:
            if not card:
                self._acting = True
                press()
                return f"ok: {expression}"
            choice = self.approval_hook("the act", "what it is")
            if not P.approved(choice):
                return P.refusal_message(choice)
            self.prompt_answered = True
            return f"ok: {expression}"

    tool = _Asks()
    tool.approval_hook = hook
    return tool


class EscOnACardNobodyWasPromised(_Turn):
    """The stop key on a card the probe did not promise."""

    def setUp(self):
        self.asked: list[str] = []
        self.addCleanup(private.resume)
        private.resume()

    def said(self, tool):
        tools = self.run_turn(
            [("screen_asks", {"expression": "go"})], mode="yolo", extra=[tool]
        )
        self.assertEqual(len(tools), 1)
        return tools[0].content

    def test_it_names_no_route(self):
        said = self.said(_asks_late(self, P.UNANSWERED))
        self.assertEqual(self.asked, ["the act"])
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertNoRoute(said)

    def test_the_control_approved_and_then_stopped_says_approved(self):
        said = self.said(_asks_late(self, "once"))
        self.assertEqual(self.asked, ["the act"])
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertIn(P.permit_phrase(P.BY_USER), said)

    def test_the_control_no_card_and_stopped_while_acting_keeps_its_route(
        self,
    ):
        said = self.said(_asks_late(self, "once", card=False))
        self.assertEqual(self.asked, [])
        self.assertIn(P.STOP_MESSAGE, said)
        self.assertIn(P.permit_phrase(P.BY_YOLO), said)
        self.assertIn(P.STOP_ACTED_MESSAGE, said)
        self.assertNotIn("ok: go", said)

    def test_a_card_left_unanswered_never_began(self):
        said = self.said(_asks_late(self, P.UNANSWERED))
        self.assertNotIn(P.STOP_ACTED_MESSAGE, said)


class ACallTheDoorAnsweredNeverRan(_Turn):
    """A call `registry.dispatch` answers before `run()` names no route."""

    def bash(self, args, mode):
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn([("bash", args)], mode=mode, extra=[tool])
        self.assertEqual(tool.approval_hook.asked, [], "a card was put")
        self.assertEqual(len(tools), 1)
        return tools[0].content

    def test_a_missing_command_is_not_approved_and_did_not_run(self):
        for mode in ("manual", "yolo"):
            with self.subTest(mode=mode):
                said = self.bash({"timeout": 5}, mode)
                self.assertIn("command", said)
                self.assertNoRoute(said)

    def test_nor_are_arguments_nobody_could_parse(self):
        """The loop reads these as a call cut off in transit and never
        dispatches; held here beside the others so the pair stays true
        whichever of the two answers them."""
        for mode in ("manual", "yolo"):
            with self.subTest(mode=mode):
                said = self.bash("{not json at all", mode)
                self.assertIn("nothing ran", said)
                self.assertNoRoute(said)

    def test_nor_a_parameter_the_tool_does_not_take(self):
        """`run()` is called and never entered: a TypeError at the call, which
        the door answers with the tool's shape."""
        from yvsai.tools.registry import Tool

        ran = []

        class _Strict(Tool):
            name = "strict_probe"
            approval_hook = None
            dangerous = True
            description = "One word. For tests."
            parameters = {
                "type": "object",
                "properties": {"word": {"type": "string", "d": "x"}},
                "required": ["word"],
            }

            def permit_probe(self, args):
                return P.BY_YOLO, False

            def run(self, word: str = "") -> str:
                ran.append(word)
                return f"ok: {word}"

        tools = self.run_turn(
            [("strict_probe", {"word": "a", "nonsense": 1})],
            mode="yolo",
            extra=[_Strict()],
        )
        self.assertEqual(ran, [])
        self.assertNoRoute(tools[0].content)
        tools = self.run_turn(
            [("strict_probe", {"word": "a"})], mode="yolo", extra=[_Strict()]
        )
        self.assertEqual(ran, ["a"])
        self.assertIn(P.permit_phrase(P.BY_YOLO), tools[0].content)

    def test_the_control_a_call_that_ran_still_says_how(self):
        tool = Command()
        tool.approval_hook = _Hook("once")
        tools = self.run_turn(
            [("bash", {"command": "true"})], mode="yolo", extra=[tool]
        )
        self.assertIn(P.permit_phrase(P.BY_YOLO), tools[0].content)

    def test_the_control_a_card_the_loop_itself_put_still_says_approved(
        self,
    ):
        """A tool the LOOP asks about was shown to the user before the door was
        reached, and their yes is a fact whatever the door then answers."""
        from yvsai.tools.registry import Tool

        class _Writes(Tool):
            name = "writes_probe"
            description = "Needs a word. For tests."
            dangerous = True
            parameters = {
                "type": "object",
                "properties": {"word": {"type": "string", "d": "x"}},
                "required": ["word"],
            }

            def run(self, word: str = "") -> str:
                return f"ok: {word}"

        asked = []

        def prompt(command, description, **kw):
            asked.append(command)
            return "once"

        from yvsai.core.session import Session

        self.enterContext(
            mock.patch.object(Session, "approval_prompt", staticmethod(prompt))
        )
        tools = self.run_turn(
            [("writes_probe", {"word": "a", "nonsense": 1})],
            mode="manual",
            extra=[_Writes()],
        )
        self.assertEqual(len(asked), 1)
        self.assertIn("word", tools[0].content)
        self.assertIn(P.permit_phrase(P.BY_USER), tools[0].content)


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


if __name__ == "__main__":
    unittest.main()
