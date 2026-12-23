"""What is typed during a turn stays in sight, and a big paste is a token."""

from __future__ import annotations

import asyncio
import re
import unittest
from types import SimpleNamespace as NS

from prompt_toolkit.application.current import set_app
from prompt_toolkit.document import Document
from prompt_toolkit.key_binding.key_processor import KeyPress
from prompt_toolkit.keys import Keys

from tests.test_shell_mode import _Composer, press
from yvsai.ui import pastes

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")


def text_of(n: int, width: int = 20) -> str:
    return "\n".join(f"line {i:03d} " + "x" * width for i in range(1, n + 1))


def feed(sc, *presses: KeyPress) -> None:
    kp = sc.app.key_processor

    async def go():
        with set_app(sc.app):
            for p in presses:
                kp.feed(p)
            kp.process_keys()
            await asyncio.sleep(0)

    asyncio.run(go())


def paste(sc, text: str) -> None:
    feed(sc, KeyPress(Keys.BracketedPaste, text))


class _Queue(_Composer):
    def setUp(self):
        super().setUp()
        pastes.reset()
        self.addCleanup(pastes.reset)
        self.items: list[tuple[str, bool]] = []
        self.taken: list[str] = []
        self.sc.queued = lambda: list(self.items)

        def unqueue():
            self.taken.append("x")
            text = "\n".join(t for t, _w in self.items if not _w)
            self.items = [i for i in self.items if i[1]]
            return text

        self.sc.on_unqueue = unqueue
        self.sc.busy = True

    def above_rule(self) -> list[str]:
        """The rows between the transcript and the opening rule."""
        rows = self.grid()
        top = next(i for i, r in enumerate(rows) if r.lstrip().startswith("◤"))
        return [r.rstrip() for r in rows[:top]]


class TheQueueStaysInSight(_Queue):
    def test_nothing_queued_draws_nothing(self):
        self.assertFalse(any("◷" in r for r in self.above_rule()))

    def test_each_queued_message_is_a_row_above_the_composer(self):
        self.items = [
            ("also run the lint step before you commit", False),
            ("and keep the old flag as an alias", False),
        ]
        rows = self.above_rule()
        self.assertIn("◷ also run the lint step before you commit", rows[-3])
        self.assertIn("◷ and keep the old flag as an alias", rows[-2])
        self.assertIn("↑ to edit · Esc to stop and send now", rows[-1])

    def test_past_three_rows_it_counts_the_rest(self):
        self.items = [(f"message {i}", False) for i in range(5)]
        rows = self.above_rule()
        self.assertEqual(sum("◷" in r for r in rows), 3)
        self.assertTrue(any("+2 more" in r for r in rows))

    def test_a_command_says_it_waits_for_the_turn(self):
        self.items = [("fix the test", False), ("/compact", True)]
        rows = self.above_rule()
        row = next(r for r in rows if "/compact" in r)
        self.assertIn("after this turn", row)

    def test_a_long_message_is_one_row_cut(self):
        self.items = [("word " * 60 + "\nsecond line", False)]
        rows = self.above_rule()
        row = next(r for r in rows if "◷" in r)
        self.assertLessEqual(len(row), self.cols)
        self.assertIn("…", row)
        self.assertFalse(any("second line" in r for r in rows))

    def test_a_queued_paste_shows_its_token(self):
        body = text_of(40)
        n = pastes.add(body)
        self.items = [(f"look {body}", False)]
        rows = self.above_rule()
        self.assertTrue(any(pastes.token(n) in r for r in rows), rows)
        self.assertFalse(any("line 001" in r for r in rows))

    def test_the_block_fits_a_short_window(self):
        self.rows = 14
        self.items = [(f"message {i}", False) for i in range(5)]
        rows = self.grid()
        self.assertFalse(any("too small" in r for r in rows))


class UpTakesItBack(_Queue):
    def test_up_on_an_empty_composer_takes_the_queue_back(self):
        self.items = [("fix x", False), ("also y", False)]
        press(self.sc, "up")
        self.assertEqual(self.text, "fix x\nalso y")
        self.assertEqual(self.taken, ["x"])
        self.assertFalse(any("◷" in r for r in self.above_rule()))

    def test_a_paste_comes_back_as_its_token(self):
        body = text_of(40)
        n = pastes.add(body)
        self.items = [(f"look {body}", False)]
        press(self.sc, "up")
        self.assertEqual(self.text, f"look {pastes.token(n)}")

    def test_with_nothing_queued_up_still_scrolls(self):
        self.sc.body.vertical_scroll = 10
        press(self.sc, "up")
        self.assertEqual(self.taken, [])
        self.assertEqual(self.text, "")
        self.assertEqual(self.sc.body.vertical_scroll, 8)

    def test_with_text_typed_up_is_the_history_not_the_queue(self):
        self.items = [("fix x", False)]
        press(self.sc, "draft")
        press(self.sc, "up")
        self.assertEqual(self.taken, [])


class TheAppsQueue(unittest.TestCase):
    """`Repl`'s side: what the block shows, what ↑ takes, what the end of a
    turn sends next."""

    def app(self, queued):
        steps = NS(waiting=lambda text: text.startswith("/set "))
        return NS(_queued=list(queued), _steps=steps)

    def test_the_block_shows_plain_lines_and_marks_what_waits(self):
        from yvsai.app import Repl

        app = self.app(["fix x", "also y", "/compact", "and z"])
        self.assertEqual(
            Repl._queue_view(app),
            [
                ("fix x", False),
                ("also y", False),
                ("/compact", True),
                ("and z", True),
            ],
        )

    def test_a_dialogs_step_is_not_in_the_block(self):
        from yvsai.app import Repl

        app = self.app(["fix x", "/set motion off"])
        self.assertEqual(Repl._queue_view(app), [("fix x", False)])

    def test_up_takes_the_plain_messages_and_leaves_the_commands(self):
        from yvsai.app import Repl

        app = self.app(["fix x", "/compact", "also y"])
        self.assertEqual(Repl._unqueue(app), "fix x\nalso y")
        self.assertEqual(app._queued, ["/compact"])

    def test_with_only_commands_up_takes_the_last(self):
        from yvsai.app import Repl

        app = self.app(["/compact", "!ls"])
        self.assertEqual(Repl._unqueue(app), "!ls")
        self.assertEqual(app._queued, ["/compact"])

    def test_a_dialogs_step_stays_queued(self):
        from yvsai.app import Repl

        app = self.app(["/set motion off", "fix x"])
        self.assertEqual(Repl._unqueue(app), "fix x")
        self.assertEqual(app._queued, ["/set motion off"])

    def test_the_turns_end_sends_the_plain_messages_as_one(self):
        # What the block shows as two rows goes as one message, as a
        # step's delivery already joins them; a command after them
        # waits its own turn.
        from yvsai.app import Repl

        app = self.app(["fix x", "also y", "/compact"])
        self.assertEqual(Repl._queue_next(app), "fix x\nalso y")
        self.assertEqual(app._queued, ["/compact"])
        self.assertEqual(Repl._queue_next(app), "/compact")
        self.assertIsNone(Repl._queue_next(app))

    def test_esc_sends_it_rather_than_handing_it_back(self):
        # The worker's end no longer puts the queue back in the
        # composer on a stop: Esc is "stop and send now".
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl._submit)
        self.assertNotIn("restore_input(back)", src)
        self.assertIn("_queue_next()", src)


class APasteIsAToken(_Queue):
    def setUp(self):
        super().setUp()
        self.sc.busy = False

    def test_a_big_paste_is_one_token(self):
        body = text_of(240, 30)
        paste(self.sc, body)
        self.assertEqual(self.text, pastes.token(1))
        self.assertIn("text 1 · 240 lines", self.text)

    def test_a_small_paste_is_text(self):
        paste(self.sc, "!!ls -la")
        self.assertEqual(self.text, "!!ls -la")

    def test_enter_sends_the_text_whole(self):
        body = text_of(240, 30)
        press(self.sc, "why? ")
        paste(self.sc, body)
        press(self.sc, " on CI", "enter")
        self.assertEqual(self.sent, [f"why? {body} on CI"])

    def test_a_carriage_return_is_a_line_break_as_before(self):
        body = text_of(30).replace("\n", "\r\n")
        paste(self.sc, body)
        press(self.sc, "enter")
        self.assertEqual(self.sent, [body.replace("\r\n", "\n")])

    def test_backspace_deletes_the_token_whole(self):
        press(self.sc, "see ")
        paste(self.sc, text_of(40))
        press(self.sc, "bs")
        self.assertEqual(self.text, "see ")

    def test_a_recalled_line_comes_back_as_its_token(self):
        body = text_of(40)
        paste(self.sc, body)
        press(self.sc, "enter")
        self.sc.input.buffer.document = Document(f"again {body}")
        self.assertEqual(self.text, f"again {pastes.token(1)}")

    def test_the_paste_is_kept_for_a_resume(self):
        body = text_of(40)
        press(self.sc, "look ")
        paste(self.sc, body)
        press(self.sc, "enter")
        pastes.reset(forget_disk=False)
        sent = self.sent[0]
        self.assertEqual(pastes.spans(sent), [(5, len(sent))])

    def test_ctrl_v_of_big_text_is_a_token(self):
        from unittest import mock

        body = text_of(60)
        with mock.patch(
            "yvsai.ui.screen._clipboard_contents",
            return_value=("text", body),
        ):
            feed(self.sc, KeyPress(Keys.ControlV, "\x16"))
        self.assertEqual(self.text, pastes.token(1))


class TheSentCard(unittest.TestCase):
    """The message as sent: the paste's first four lines and last two, the
    middle counted on a row that opens it."""

    COLS = 100

    def setUp(self):
        from yvsai.ui import render, theme
        from yvsai.ui.screen import Transcript

        pastes.reset()
        self.addCleanup(pastes.reset)
        self.render = render
        prev = render._width_hook, render._transcript, render._sink
        self.addCleanup(self._restore, prev)
        self.tr = Transcript()
        render.set_width_hook(lambda: self.COLS)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        render.end_batch()
        self.T = theme.get("fool")

    def _restore(self, prev):
        hook, tr, sink = prev
        self.render.set_width_hook(hook)
        self.render.set_transcript(tr)
        self.render.set_sink(sink)
        self.render.end_batch()

    def shown(self) -> list[str]:
        return [
            ln.rstrip()
            for ln in ANSI.sub("", self.tr._compose()).split("\n")
            if ln.strip()
        ]

    def send(self, typed_before: str, body: str, typed_after: str = ""):
        pastes.add(body)
        text = f"{typed_before}{body}{typed_after}"
        self.render.user_line(text, self.T)
        return text

    def test_head_and_tail_with_the_middle_counted(self):
        self.send("why does this fail? ", text_of(240), " and only on CI")
        rows = self.shown()
        joined = "\n".join(rows)
        self.assertIn("why does this fail?", joined)
        self.assertIn("and only on CI", joined)
        for i in (1, 2, 3, 4, 239, 240):
            self.assertIn(f"line {i:03d}", joined)
        for i in (5, 100, 238):
            self.assertNotIn(f"line {i:03d}", joined)
        self.assertIn("⋯ 234 lines hidden ⋯", joined)
        # Behind a rule of its own, so it reads apart from the words.
        row = next(r for r in rows if "line 001" in r)
        self.assertIn("│", row)

    def test_the_hidden_row_opens_the_whole_paste(self):
        self.send("", text_of(240))
        blk = next(b for b in self.tr.blocks.values() if b.kind == "paste")
        self.tr.toggle(blk)
        joined = "\n".join(self.shown())
        for i in range(1, 241):
            self.assertIn(f"line {i:03d}", joined)
        self.assertNotIn("hidden", joined)

    def test_a_short_paste_shows_whole(self):
        self.send("x ", "y" * 1500)
        joined = "\n".join(self.shown())
        self.assertNotIn("hidden", joined)

    def test_typed_words_alone_are_drawn_as_before(self):
        self.render.user_line("just a question", self.T)
        rows = self.shown()
        self.assertTrue(any(r.strip() == "just a question" for r in rows))
        self.assertFalse(any("│" in r for r in rows))

    def test_a_long_pasted_line_is_cut_to_the_width(self):
        body = "\n".join(["z" * 300] + [f"l{i}" for i in range(20)])
        self.send("", body)
        for r in self.shown():
            self.assertLessEqual(len(r), self.COLS, r)

    def test_markup_and_escapes_in_the_paste_are_text(self):
        body = "[bold]not bold[/bold] \x1b]0;title\x07 end\n" + text_of(30)
        self.send("", body)
        joined = "\n".join(self.shown())
        self.assertIn("[bold]not bold[/bold]", joined)
        # The pasted OSC (a window title) never reaches the terminal;
        # the card's own colours are SGR and stay.
        self.assertNotIn("\x1b]", self.tr._compose())
        self.assertNotIn("\x07", self.tr._compose())

    def test_a_resumed_message_is_compacted_too(self):
        body = text_of(240)
        sent = f"look {body}"
        pastes.add(body)
        pastes.note(sent)
        pastes.reset(forget_disk=False)
        self.render.user_line(sent, self.T)
        self.assertIn("⋯ 234 lines hidden ⋯", "\n".join(self.shown()))


class CtrlOFoldsAPaste(_Composer):
    def test_ctrl_o_opens_and_folds_it(self):
        from yvsai.ui import render, theme

        pastes.reset()
        self.addCleanup(pastes.reset)
        prev = render._width_hook, render._transcript, render._sink
        self.addCleanup(
            lambda: (
                render.set_width_hook(prev[0]),
                render.set_transcript(prev[1]),
                render.set_sink(prev[2]),
                render.end_batch(),
            )
        )
        render.set_width_hook(lambda: 78)
        render.set_transcript(self.tr)
        render.set_sink(self.tr)
        body = text_of(60)
        pastes.add(body)
        render.user_line(body, theme.get("fool"))
        blk = next(b for b in self.tr.blocks.values() if b.kind == "paste")
        self.assertTrue(blk.collapsed)
        feed(self.sc, KeyPress(Keys.ControlO, "\x0f"))
        self.assertFalse(blk.collapsed)
        feed(self.sc, KeyPress(Keys.ControlO, "\x0f"))
        self.assertTrue(blk.collapsed)


if __name__ == "__main__":
    unittest.main()
