from __future__ import annotations

import threading
import time
import unittest

from tests.fake_daemon import FakeDaemon
from tests.test_telegram_approval import _App, _Case
from yvsai.app import Repl
from yvsai.core.ask import Option, Question
from yvsai.core.telegram import glue, proto


class FakeAskScreen:
    """The real `Screen.ask_question`'s order: the questions put up as a new
    list of the same objects, then the event cleared, then the wait."""

    def __init__(self, returns=None, timeout=5.0):
        self._ask = None
        self._ask_event = threading.Event()
        self._ask_lock = threading.Lock()
        self._ask_answer: list = []
        self.returns = returns
        self.timeout = timeout
        self.up = threading.Event()

    def ask_question(self, q, timeout=600.0):
        with self._ask_lock:
            questions = q if isinstance(q, list) else [q]
            self._ask = list(questions)
            self._ask_answer = [([], "") for _ in questions]
            self._ask_event.clear()
            self.up.set()
            if self.returns is not None:
                self._resolve_ask(self.returns)
            if not self._ask_event.wait(self.timeout):
                self._ask = None
                return [([], "") for _ in questions]
            return self._ask_answer

    def _resolve_ask(self, answers):
        self._ask_answer = list(answers)
        self._ask = None
        self._ask_event.set()


class _AskApp(_App):
    ask_questions = Repl.ask_questions


def _qs():
    return [
        Question(
            question="which colour?",
            options=[Option("Red"), Option("Blue", "the calm one")],
            header="Colour",
        )
    ]


def _answers(choice):
    """The daemon answers every question card with `choice`."""
    return lambda m: (
        [{"t": "answer", "id": m["id"], "choice": choice, "at": 1.0}]
        if m.get("kind") == "question"
        else []
    )


class _Ask(_Case):
    def asking(self, screen=None, **kw):
        fake = FakeDaemon(**kw).start()
        self.addCleanup(fake.stop)
        app = _AskApp(screen)
        # The tool and its hook outlive a detach (`drop_tool` is the
        # cold point's call), so the next module would meet them
        # installed.
        self.addCleanup(glue.drop_tool)
        self.assertIsNotNone(glue.attach(app))
        self.addCleanup(lambda: glue.detach(app))
        return app, fake


class AQuestionRaces(_Ask):
    def test_the_phones_answer_resolves_the_terminals_question(self):
        screen = FakeAskScreen()
        app, fake = self.asking(screen)
        fake.answers["card"] = _answers([[["Blue"], ""]])
        t0 = time.monotonic()
        got = app.ask_questions(_qs(), 5)
        self.assertEqual(got, [(["Blue"], "")])
        self.assertLess(time.monotonic() - t0, 3)
        card = fake.wait_for(lambda m: m["t"] == "card")
        self.assertEqual(card["kind"], "question")
        self.assertEqual(card["questions"][0]["question"], "which colour?")
        self.assertEqual(
            [o["label"] for o in card["questions"][0]["options"]],
            ["Red", "Blue"],
        )
        self.assertIsNone(proto.check(card, proto.IN))
        close = self.closed(fake)
        self.assertEqual(close["by"], "phone")
        self.assertEqual(close["choice"], [[["Blue"], ""]])
        self.assertIsNone(proto.check(close, proto.IN))

    def test_the_terminal_wins_when_it_answers_first(self):
        screen = FakeAskScreen(returns=[(["Red"], "")])
        app, fake = self.asking(screen)
        self.assertEqual(app.ask_questions(_qs(), 5), [(["Red"], "")])
        close = self.closed(fake)
        self.assertEqual(close["by"], "terminal")
        self.assertEqual(close["choice"], [[["Red"], ""]])

    def test_an_empty_phone_answer_never_closes_the_question(self):
        screen = FakeAskScreen()
        app, fake = self.asking(screen)
        fake.answers["card"] = _answers([[[], ""]])

        def key():
            screen.up.wait(3)
            time.sleep(0.4)
            screen._resolve_ask([(["Red"], "")])

        threading.Thread(target=key, daemon=True).start()
        self.assertEqual(app.ask_questions(_qs(), 5), [(["Red"], "")])
        self.assertEqual(self.closed(fake)["by"], "terminal")

    def test_a_label_the_card_never_offered_is_no_answer(self):
        screen = FakeAskScreen(timeout=0.6)
        app, fake = self.asking(screen)
        fake.answers["card"] = _answers([[["Green"], ""]])
        self.assertEqual(app.ask_questions(_qs(), 5), [([], "")])
        close = self.closed(fake)
        self.assertIsNone(close["choice"])
        self.assertEqual(close["by"], "none")

    def test_a_single_choice_keeps_one_label(self):
        screen = FakeAskScreen()
        app, fake = self.asking(screen)
        fake.answers["card"] = _answers([{"labels": ["Red", "Blue"]}])
        self.assertEqual(app.ask_questions(_qs(), 5), [(["Red"], "")])

    def test_typed_words_answer(self):
        screen = FakeAskScreen()
        app, fake = self.asking(screen)
        fake.answers["card"] = _answers([[[], "purple, actually"]])
        self.assertEqual(
            app.ask_questions(_qs(), 5), [([], "purple, actually")]
        )

    def test_a_stop_from_the_phone_closes_it_unanswered(self):
        screen = FakeAskScreen()
        app, fake = self.asking(screen)

        def stop():
            screen.up.wait(3)
            fake.push({"t": "stop"})

        threading.Thread(target=stop, daemon=True).start()
        t0 = time.monotonic()
        self.assertEqual(app.ask_questions(_qs(), 5), [([], "")])
        self.assertLess(time.monotonic() - t0, 3)
        self.assertTrue(app._interrupt.is_set())


class WithNoTerminal(_Ask):
    def test_the_phone_is_asked_alone(self):
        app, fake = self.asking(None)
        fake.answers["card"] = _answers([[["Red"], ""]])
        self.assertEqual(glue.ask_hook(app, _qs(), 5), [(["Red"], "")])
        self.assertEqual(self.closed(fake)["by"], "phone")

    def test_a_loss_is_unanswered_at_once(self):
        app, fake = self.asking(None)
        threading.Thread(
            target=lambda: (
                fake.wait_for(lambda m: m["t"] == "card"),
                fake.stop(),
            ),
            daemon=True,
        ).start()
        t0 = time.monotonic()
        self.assertEqual(glue.ask_hook(app, _qs(), 60), [([], "")])
        self.assertLess(time.monotonic() - t0, 5)

    def test_with_neither_nobody_is_asked(self):
        self.assertEqual(glue.ask_hook(_AskApp(None), _qs(), 5), [([], "")])


class WithNoPhone(_Case):
    def test_the_terminal_alone(self):
        screen = FakeAskScreen(returns=[(["Blue"], "")])
        self.assertEqual(
            _AskApp(screen).ask_questions(_qs(), 5), [(["Blue"], "")]
        )


class AskCardRendering(unittest.TestCase):
    """The card itself, pure."""

    def _state(self, idx=0, ans=None):
        qs = [
            Question(question="one?", options=[Option("A")], header="H1"),
            Question(question="two?", options=[Option("B")]),
        ]
        return {
            "qs": qs,
            "ans": ans or [None, None],
            "idx": idx,
            "token": "tok12345",
        }

    def _datas(self, kb):
        return [
            b["callback_data"] for row in kb["inline_keyboard"] for b in row
        ]

    def test_it_shows_where_you_are(self):
        from yvsai.core.telegram import ui as tgui

        text, _ = tgui.ask_card(self._state(idx=1))
        self.assertIn("2/2", text)
        self.assertIn("two?", text)

    def test_the_first_has_no_back_and_the_last_no_next(self):
        from yvsai.core.telegram import ui as tgui

        _t1, kb1 = tgui.ask_card(self._state(idx=0))
        d1 = self._datas(kb1)
        self.assertFalse([d for d in d1 if "askmv" in d and d.endswith(":-1")])
        self.assertIn("act:askmv:tok12345:1", d1)  # next
        _t2, kb2 = tgui.ask_card(self._state(idx=1))
        self.assertIn("act:askmv:tok12345:0", self._datas(kb2))  # back

    def test_an_answer_is_marked_when_you_come_back(self):
        from yvsai.core.telegram import ui as tgui

        st = self._state(idx=0, ans=[(["A"], ""), None])
        _text, kb = tgui.ask_card(st)
        labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
        self.assertTrue(any(l.startswith("◆") for l in labels), labels)

    def test_send_says_how_many_are_left(self):
        from yvsai.core.telegram import ui as tgui

        _text, kb = tgui.ask_card(self._state())
        labels = [b["text"] for row in kb["inline_keyboard"] for b in row]
        self.assertTrue(any("2 unanswered" in l for l in labels), labels)

    def test_a_single_question_has_no_navigation(self):
        from yvsai.core.telegram import ui as tgui

        st = {
            "qs": [Question(question="only?", options=[Option("A")])],
            "ans": [None],
            "idx": 0,
            "token": "t",
        }
        _text, kb = tgui.ask_card(st)
        self.assertFalse([d for d in self._datas(kb) if "askmv" in d])

    def test_the_summary_records_what_was_chosen(self):
        from yvsai.core.telegram import ui as tgui

        st = self._state(ans=[(["A"], ""), ([], "typed")])
        out = tgui.ask_summary(st)
        self.assertIn("A", out)
        self.assertIn("typed", out)

    def test_a_hostile_question_is_escaped(self):
        from yvsai.core.telegram import ui as tgui

        st = {
            "qs": [Question(question="<b>x</b>", options=[Option("A")])],
            "ans": [None],
            "idx": 0,
            "token": "t",
        }
        text, _ = tgui.ask_card(st)
        self.assertNotIn("<b>x</b>", text)
        self.assertIn("&lt;b&gt;", text)


if __name__ == "__main__":
    unittest.main()
