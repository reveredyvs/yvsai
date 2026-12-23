from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


class EscapeGoesToTheThingInFront(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.interrupted = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.interrupted.append(1),
        )
        self.screen.busy = True

    def _press_escape(self):
        """Whatever prompt_toolkit would actually run for a lone Escape."""
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]
        self.assertTrue(matches, "nothing is bound to escape")

        class _Event:
            # binding.call() invalidates the app, then runs the
            # handler.
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())  # matches[-1]: the rule behind this

    def test_an_approval_prompt_is_answered_not_bypassed(self):
        self.screen._appr = {"command": "Write(x)", "description": "d"}
        self.screen._appr_index = len(self.screen.APPR_CHOICES) - 1
        self._press_escape()
        self.assertIsNone(self.screen._appr, "the modal stayed up")

    def test_a_secret_prompt_is_answered_not_bypassed(self):
        self.screen._secret = {"label": "key"}
        self._press_escape()
        self.assertIsNone(self.screen._secret)

    def test_with_nothing_in_front_it_stops_the_turn(self):
        self._press_escape()
        self.assertEqual(self.interrupted, [1])

    def test_it_does_nothing_when_not_busy(self):
        self.screen.busy = False
        self._press_escape()
        self.assertEqual(self.interrupted, [])


if __name__ == "__main__":
    unittest.main()


class EscOnADecisionCardStopsTheTurn(unittest.TestCase):
    """Answering what is in front of you is not the same as not stopping."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.interrupted = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.interrupted.append(1),
        )
        self.screen.busy = True

    def _press_escape(self):
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]
        self.assertTrue(matches, "nothing is bound to escape")

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())

    def _card(self):
        self.screen._appr = {"command": "Write(x)", "description": "d"}
        self.screen._appr_index = len(self.screen.APPR_CHOICES) - 1

    def test_an_approval_card_stops_the_turn(self):
        self._card()
        self._press_escape()
        self.assertEqual(
            self.interrupted, [1], "the stop key answered a card and no more"
        )

    def test_it_is_not_recorded_as_a_denial(self):
        from yvsai.tools.permissions import UNANSWERED

        self._card()
        self._press_escape()
        self.assertEqual(
            self.screen._appr_choice,
            UNANSWERED,
            "pressing Esc told the model the user refused the command",
        )

    def test_a_question_card_stops_the_turn(self):
        from yvsai.core.ask import normalise

        self.screen._open_ask(
            [
                normalise(
                    {
                        "question": "Where should it go?",
                        "header": "Storage",
                        "multi": False,
                        "options": [
                            {"label": f"opt{i}", "description": f"why {i}"}
                            for i in range(2)
                        ],
                    }
                )
            ]
        )
        self._press_escape()
        self.assertIsNone(self.screen._ask, "the card stayed up")
        self.assertEqual(self.interrupted, [1])

    def test_a_secret_prompt_stops_the_turn(self):
        self.screen._secret = {"label": "key"}
        self._press_escape()
        self.assertIsNone(self.screen._secret)
        self.assertEqual(self.interrupted, [1])

    def test_a_panel_you_are_reading_does_not(self):
        self.screen._aside = {"title": "t", "rows": ["r"]}
        self._press_escape()
        self.assertIsNone(self.screen._aside, "the panel stayed open")
        self.assertEqual(
            self.interrupted, [], "closing a panel killed the turn"
        )

    def test_ctrl_c_on_a_card_still_refuses_and_still_does_not_stop(self):
        """The other control."""
        from prompt_toolkit.keys import Keys

        self._card()
        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.ControlC,)) if b.filter()
        ]

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())
        self.assertEqual(self.screen._appr_choice, "deny")
        self.assertEqual(self.interrupted, [])


class ControlCHasTheSameShape(unittest.TestCase):
    """Registered last, so it shadowed the secret modal's own c-c the same way."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.interrupted = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.interrupted.append(1),
        )
        self.screen.busy = True

    def _press(self):
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        matches = [
            b for b in kb.get_bindings_for_keys((Keys.ControlC,)) if b.filter()
        ]
        self.assertTrue(matches)

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())

    def test_an_approval_prompt_is_answered(self):
        self.screen._appr = {"command": "Write(x)", "description": "d"}
        self.screen._appr_index = len(self.screen.APPR_CHOICES) - 1
        self._press()
        self.assertIsNone(self.screen._appr)
        self.assertEqual(self.interrupted, [])

    def test_a_secret_prompt_is_answered(self):
        self.screen._secret = {"label": "key"}
        self._press()
        self.assertIsNone(self.screen._secret)

    def test_with_nothing_in_front_it_stops_the_turn(self):
        self._press()
        self.assertEqual(self.interrupted, [1])


class WithBothCardsUp(unittest.TestCase):
    """A question and an approval can be on screen together, and were answered
    by different keys."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.core.ask import normalise

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.interrupted = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_interrupt=lambda: self.interrupted.append(1),
        )
        self.screen.busy = True
        # The parent's question first, then a child's approval over it
        self.screen._open_ask(
            [
                normalise(
                    {
                        "question": "Where should it go?",
                        "header": "Storage",
                        "options": [
                            {"label": "here", "description": "a"},
                            {"label": "there", "description": "b"},
                        ],
                    }
                )
            ]
        )
        self.screen._appr = {
            "command": "rm -rf build",
            "description": "d",
            "asker": "code-sweep",
        }
        self.screen._appr_index = 0
        self.screen._appr_choice = ""

    def press(self, key):
        """What prompt_toolkit would run: the last eager match if there is one,
        the last match otherwise."""
        kb = self.screen.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(matches, f"nothing bound to {key!r}")
        matches = [b for b in matches if b.eager()] or matches

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        matches[-1].call(_Event())

    def test_enter_answers_the_approval(self):
        # The control, and the premise: if Enter reached the question
        # the two tests below would be asking for the wrong card.
        from prompt_toolkit.keys import Keys

        self.press(Keys.ControlM)
        self.assertIsNone(self.screen._appr, "enter went somewhere else")
        self.assertEqual(self.screen._appr_choice, "once")
        self.assertIsNotNone(self.screen._ask, "the question was answered")

    def test_the_footer_names_the_card_the_keys_reach(self):
        from yvsai.ui import keymap

        self.assertEqual(self.screen.context(), keymap.Ctx.APPROVAL)

    def test_escape_leaves_the_approval_unanswered(self):
        from prompt_toolkit.keys import Keys

        from yvsai.tools.permissions import UNANSWERED

        self.press(Keys.Escape)
        self.assertIsNone(self.screen._appr, "the approval stayed up")
        self.assertEqual(self.screen._appr_choice, UNANSWERED)

    def test_escape_stops_the_turn_once(self):
        # Two cards cleared is still one press of the stop key.
        from prompt_toolkit.keys import Keys

        self.press(Keys.Escape)
        self.assertEqual(self.interrupted, [1])

    def test_escape_releases_the_turn_parked_on_the_question(self):
        # The stop key has to STOP, and the turn is not running: its
        # worker is parked inside `ask_question`, on an event the
        # interrupt does not touch.
        import threading

        from prompt_toolkit.keys import Keys

        from yvsai.core.ask import normalise

        self.screen._resolve_ask([([], "")])  # the fixture's own card
        q = normalise(
            {
                "question": "Where should it go?",
                "header": "Storage",
                "options": [
                    {"label": "here", "description": "a"},
                    {"label": "there", "description": "b"},
                ],
            }
        )
        got = []
        worker = threading.Thread(
            target=lambda: got.append(self.screen.ask_question([q], 5.0)),
            daemon=True,
        )
        worker.start()
        for _ in range(200):
            if self.screen._ask is not None:
                break
            threading.Event().wait(0.01)
        self.assertIsNotNone(self.screen._ask, "the question never opened")
        self.press(Keys.Escape)
        worker.join(1.0)
        self.assertFalse(worker.is_alive(), "the turn is still parked")
        self.assertEqual(got, [[([], "")]], "skipped, never answered")

    def test_control_c_denies_the_approval_first(self):
        from prompt_toolkit.keys import Keys

        self.press(Keys.ControlC)
        self.assertIsNone(self.screen._appr, "the approval stayed up")
        self.assertEqual(self.screen._appr_choice, "deny")
        self.assertIsNotNone(self.screen._ask, "the question was skipped")
        self.assertEqual(self.interrupted, [], "ctrl-c does not stop")

    def test_after_control_c_the_question_is_the_card_in_front(self):
        from prompt_toolkit.keys import Keys

        from yvsai.ui import keymap

        self.press(Keys.ControlC)
        self.assertEqual(self.screen.context(), keymap.Ctx.QUESTION)
        self.press(Keys.ControlC)
        self.assertIsNone(self.screen._ask)
