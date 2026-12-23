"""A screen card's "every call" lasts the session, and says so."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import replhooks
from tests.test_screen_act import _Faked
from tests.test_telegram_approval import _App as _PhoneApp
from tests.test_telegram_approval import _Case as _PhoneCase
from yvsai.tools import permissions
from yvsai.tools.permissions import approvals
from yvsai.tools.screen import ScreenAct

WHOLE = "screen_act:*"


def setUpModule():  # noqa: N802
    """The session hooks and the screen's stop flag as they are at import,
    whatever sorted before this module (`tests/replhooks.py`)."""
    replhooks.pristine()


class EveryCallIsForTheSession(_Faked):
    def press(self, el="e2"):
        return self.act.run(act="press", element=el)

    def test_the_key_under_test_is_the_whole_tool(self):
        self.assertEqual(approvals.tool_key("screen_act", "*"), WHOLE)

    def test_the_answer_writes_nothing_permanent(self):
        self.hook.answer = "always_tool"
        self.press()
        self.assertEqual(self.t.pressed, ["e2"])
        self.assertEqual(approvals._tool_permanent, set())

    def test_and_the_rest_of_the_session_is_not_asked(self):
        self.hook.answer = "always_tool"
        self.press()
        self.press()
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn(WHOLE, approvals._tool_session)

    def test_the_stamp_says_this_session_and_not_for_ever(self):
        self.hook.answer = "always_tool"
        self.press()
        route, coming = self.act.permit_probe(
            {"act": "press", "element": "e2"}
        )
        self.assertEqual(route, permissions.BY_SESSION)
        self.assertFalse(coming)

    def test_a_whole_tool_always_from_before_is_not_honoured(self):
        approvals._tool_permanent.add(WHOLE)
        self.press()
        self.assertEqual(len(self.hook.asked), 1)
        route, coming = self.act.permit_probe(
            {"act": "press", "element": "e2"}
        )
        self.assertEqual(route, "")
        self.assertTrue(coming)

    def test_nor_is_one_recorded_by_any_other_door(self):
        """`record_tool` is the one place a grant is written, so the rule is
        there and not in the screen tool's own wording of it."""
        approvals.record_tool("screen_act", "private:rig", "always_tool")
        self.assertNotIn(WHOLE, approvals._tool_permanent)
        self.assertIn(WHOLE, approvals._tool_session)

    def test_the_control_always_for_one_application_is_still_kept(self):
        self.hook.answer = "always"
        self.press()
        self.press()
        self.assertEqual(len(self.hook.asked), 1)
        self.assertIn(
            approvals.tool_key("screen_act", "private:rig"),
            approvals._tool_permanent,
        )

    def test_the_control_another_tool_keeps_its_whole_always(self):
        """`bash`'s "always, every call" is the answer it always was."""
        approvals.record_tool("write_file", "/x", "always_tool")
        self.assertIn(
            approvals.tool_key("write_file", "*"), approvals._tool_permanent
        )
        self.assertEqual(
            approvals.permit_reason("write_file", "/y"), permissions.BY_ALWAYS
        )

    def test_a_send_button_still_asks_after_it(self):
        self.hook.answer = "always_tool"
        self.press()
        self.press("e1")
        self.assertEqual(len(self.hook.asked), 2)


class TheCardSaysWhatItStores(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.screen.width = lambda: 100
        self.screen.height = lambda: 40

    def card(self, **more):
        self.screen._appr = {
            "command": "press Cancel",
            "description": "",
            "asker": None,
            **more,
        }
        return "".join(t for _c, t in self.screen._approval_fragments())

    def test_the_tool_declares_its_own_wording(self):
        self.assertEqual(
            ScreenAct.approval_labels,
            {"always_tool": "this session, every call"},
        )

    def test_a_card_given_that_wording_draws_it(self):
        # Drawn with a capital since the kit's look; the words are the
        # tool's.
        text = self.card(labels=ScreenAct.approval_labels).lower()
        self.assertIn("this session, every call", text)
        self.assertNotIn("always, every call", text)
        # The other four are the card's own.
        self.assertIn("always, this target", text)

    def test_the_longer_wording_fits_the_card_at_every_width(self):
        """The label is five cells longer than the one it replaces, and this
        card has broken at 60 and at 80 before: every row the card's own width,
        and all five answers on it."""
        from yvsai.ui.screen import _vlen

        for cols in (40, 60, 80, 100):
            with self.subTest(cols=cols):
                self.screen.width = lambda c=cols: c
                text = self.card(labels=ScreenAct.approval_labels)
                rows = [ln for ln in text.split("\n") if ln]
                self.assertEqual({_vlen(ln) for ln in rows}, {cols}, rows)
                body = " ".join(rows).lower()
                self.assertIn("this session, every call", body)
                for letter, label in (
                    ("o", "once"),
                    ("s", "this session"),
                    ("a", "always, this target"),
                    ("d", "deny"),
                ):
                    self.assertRegex(
                        body, rf"\b{letter}\s+\[?{label}\]?", letter
                    )
                self.assertRegex(body, r"\be\s+\[?this session, every call")

    def test_the_control_any_other_card_reads_as_it_did(self):
        text = self.card().lower()
        self.assertIn("always, every call", text)
        self.assertNotIn("this session, every call", text)

    def test_the_installed_hook_carries_it_to_the_card(self):
        """The tool calls its hook with two words, as every tool does; what is
        installed on it is what knows the card's wording."""
        from yvsai.core.session import Session

        seen = {}

        class App:
            settings = {}
            screen = None
            t = None

            def approval_prompt(self, command, description, **kw):
                seen.update(kw, command=command)
                return "once"

        hook = Session.hook_for(App(), ScreenAct())
        self.assertEqual(hook("press Cancel", "why"), "once")
        self.assertEqual(seen["labels"], ScreenAct.approval_labels)
        self.assertEqual(seen["command"], "press Cancel")

    def test_a_session_whose_prompt_takes_no_wording_keeps_the_plain_hook(
        self,
    ):
        """The web runtime draws its own card and its `approval_prompt` has no
        `labels`; a hook that passed one would raise on the first screen card
        there."""
        from yvsai.core.session import Session

        class App:
            def approval_prompt(self, command, description, asker=None):
                return "once"

        app = App()
        hook = Session.hook_for(app, ScreenAct())
        self.assertEqual(hook, app.approval_prompt)
        self.assertEqual(hook("x", "y"), "once")

    def test_the_headless_session_takes_the_wording_and_asks_nobody(self):
        from yvsai.core.session import Session

        self.assertEqual(
            Session.approval_prompt(
                mock.Mock(), "x", "y", labels=ScreenAct.approval_labels
            ),
            permissions.UNANSWERED,
        )

    def test_a_tool_with_no_wording_gets_the_plain_hook(self):
        from yvsai.core.session import Session
        from yvsai.tools.builtin import Command

        class App:
            def approval_prompt(self, command, description, **kw):
                return "once"

        app = App()
        self.assertEqual(Session.hook_for(app, Command()), app.approval_prompt)


class TheWordingReachesTheTerminalsCard(_PhoneCase):
    """Through `Repl.approval_prompt`, by both ways it opens the card:
    straight, and raced against the phone."""

    def setUp(self):
        super().setUp()
        self.asked: list[dict] = []
        case = self

        class Card:
            def _resolve_approval(self, choice):
                """A tap from the phone; none arrives here."""

            def ask_approval(self, command, description, **kw):
                case.asked.append(kw)
                return "deny"

        self.card = Card()

    def test_a_card_with_wording_is_handed_it(self):
        own = dict(ScreenAct.approval_labels)
        _PhoneApp(self.card).approval_prompt("press Cancel", "", labels=own)
        self.assertEqual(self.asked, [{"asker": None, "labels": own}])

    def test_and_so_is_one_raced_against_the_phone(self):
        app, fake = self.attached(self.card)
        own = dict(ScreenAct.approval_labels)
        app.approval_prompt("press Cancel", "", labels=own)
        self.assertIsNotNone(
            fake.wait_for(lambda m: m["t"] == "card"), "no phone card"
        )
        self.assertEqual(self.asked, [{"asker": None, "labels": own}])

    def test_every_other_card_is_asked_as_it_always_was(self):
        """No keyword at all, so whatever stands in for a screen and never
        heard of wording is still asked."""
        _PhoneApp(self.card).approval_prompt("ls", "list")
        app, _ = self.attached(self.card)
        app.approval_prompt("ls", "list")
        self.assertEqual(self.asked, [{"asker": None}, {"asker": None}])


if __name__ == "__main__":
    unittest.main()
