"""One declaration of the keys, for the footer and the ? overlay."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.keymap import BINDINGS, Ctx, footer, groups  # noqa: E402


class TheDeclaration(unittest.TestCase):
    def test_it_is_not_empty(self):
        # The control: every test below iterates this.
        self.assertGreater(len(BINDINGS), 10)

    def test_every_binding_names_a_key_and_says_what_it_does(self):
        for b in BINDINGS:
            with self.subTest(key=b.key):
                self.assertTrue(b.key.strip())
                self.assertTrue(b.what.strip())
                self.assertFalse(
                    b.what.endswith("."), "footer text is not a sentence"
                )

    def test_no_key_is_declared_twice_in_one_context(self):
        # Two rows for one key in the same state is a contradiction on
        # screen
        for ctx in Ctx:
            seen = [b.key for b in BINDINGS if ctx in b.contexts]
            self.assertEqual(
                len(seen), len(set(seen)), f"duplicate key in {ctx}"
            )


class TheFooter(unittest.TestCase):
    def test_it_is_short_enough_to_read(self):
        # Five is the documented ceiling: a footer nobody scans is a
        # footer nobody reads.
        for ctx in Ctx:
            with self.subTest(ctx=ctx):
                self.assertLessEqual(len(footer(ctx)), 5)

    def test_every_context_offers_something(self):
        for ctx in Ctx:
            with self.subTest(ctx=ctx):
                self.assertTrue(footer(ctx), f"{ctx} advertises nothing")

    def test_a_streaming_turn_offers_the_key_that_stops_it(self):
        keys = [b.key for b in footer(Ctx.BUSY)]
        self.assertIn("esc", keys)

    def test_an_idle_session_does_not_offer_the_interrupt(self):
        # Offering a key that does nothing in the current mode is how a
        # footer stops being trusted.
        self.assertNotIn("esc", [b.key for b in footer(Ctx.IDLE)])

    def test_the_palette_offers_its_own_keys_not_the_sessions(self):
        keys = [b.key for b in footer(Ctx.PALETTE)]
        self.assertIn("↑↓", keys)
        self.assertIn("enter", keys)
        self.assertNotIn("^P", keys)

    def test_an_approval_offers_only_how_to_answer_it(self):
        keys = [b.key for b in footer(Ctx.APPROVAL)]
        self.assertIn("←→", keys)
        self.assertNotIn("^K", keys)


class TheQuestionCardsKeys(unittest.TestCase):
    """The card's own hint row is gone (it repeated the status line in other
    words, outside the frame, and at 80 columns the status line cropped `esc`
    away)."""

    def test_esc_leads_so_it_survives_cropping(self):
        self.assertEqual(footer(Ctx.QUESTION)[0].key, "esc")

    def test_esc_leads_the_approval_and_secret_cards_too(self):
        self.assertEqual(footer(Ctx.APPROVAL)[0].key, "esc")
        self.assertEqual(footer(Ctx.SECRET)[0].key, "esc")

    def test_left_and_right_switch_questions(self):
        rows = [b for b in BINDINGS if Ctx.QUESTION in b.contexts]
        arrows = [b for b in rows if b.key == "←→"]
        self.assertEqual(len(arrows), 1, rows)
        self.assertIn("question", arrows[0].what)
        self.assertIn(arrows[0], footer(Ctx.QUESTION))


class TheOverlay(unittest.TestCase):
    def test_it_groups_the_keys(self):
        g = groups()
        self.assertGreater(len(g), 2, "one long list is not a help screen")
        for name, rows in g.items():
            with self.subTest(group=name):
                self.assertTrue(name.strip())
                self.assertTrue(rows)

    def test_every_key_appears_somewhere_in_it(self):
        # The footer shows five. The overlay is the tier that must be
        # complete, or it is just a second, longer footer.
        shown = {b.key for rows in groups().values() for b in rows}
        self.assertEqual(shown, {b.key for b in BINDINGS})


class TheyAreRealKeys(unittest.TestCase):
    """The point of the whole file: documented and dead must fail here."""

    def setUp(self):
        import tempfile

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

    def test_every_declared_key_is_actually_bound(self):
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        bound = set()
        for b in kb.bindings:
            for k in b.keys:
                bound.add(k.value if isinstance(k, Keys) else k)

        for b in BINDINGS:
            if not b.ptk:
                continue  # a composite label like ↑↓, covered by its parts
            with self.subTest(key=b.key):
                for name in b.ptk:
                    self.assertIn(
                        name, bound, f"{b.key} is documented but not bound"
                    )


class ItFitsTheWindow(unittest.TestCase):
    def setUp(self):
        import tempfile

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
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            status=lambda: [("", "qwen3-8b  ⠶ 32k 48%  ·  80°C▵")],
        )

    def line(self, cols: int) -> str:
        self.screen.width = lambda: cols
        return "".join(t for _c, t in self.screen._status_line())

    def test_the_status_line_never_runs_past_the_edge(self):
        for cols in (60, 80, 100, 140):
            for busy in (False, True):
                self.screen.busy = busy
                with self.subTest(cols=cols, busy=busy):
                    self.assertLessEqual(len(self.line(cols)), cols)

    def test_a_narrow_window_still_shows_the_most_important_key(self):
        # Dropping keys to fit must drop the least useful first. While
        # a turn is streaming, Escape is the one worth the space.
        self.screen.busy = True
        self.assertIn("esc", self.line(60))

    # The composer, its two rules, the status line and a row of transcript.
    CHROME = 6

    def test_the_overlay_leaves_room_for_the_rest_of_the_screen(self):
        for rows in (16, 24, 42, 60):
            self.screen.width = lambda: 100
            self.screen.height = lambda r=rows: r
            with self.subTest(rows=rows):
                self.assertLessEqual(
                    self.screen._help_height(), rows - self.CHROME
                )

    def test_the_overlay_is_not_taller_than_it_says(self):
        for rows in (24, 42, 60):
            self.screen.width = lambda: 100
            self.screen.height = lambda r=rows: r
            with self.subTest(rows=rows):
                drawn = "".join(
                    t for _c, t in self.screen._help_fragments()
                ).count("\n")
                self.assertLessEqual(
                    drawn + 1, self.screen._help_height(), "the tail is cut"
                )

    def test_a_window_too_short_for_everything_admits_it(self):
        # Never silently. A help screen missing its end is worse than
        # none, because nothing on screen says it is missing.
        self.screen.width = lambda: 100
        self.screen.height = lambda: 16
        text = "".join(t for _c, t in self.screen._help_fragments())
        self.assertIn("more keys", text)

    def test_a_tall_window_shows_everything_without_saying_that(self):
        self.screen.width = lambda: 120
        self.screen.height = lambda: 60
        text = "".join(t for _c, t in self.screen._help_fragments())
        self.assertNotIn("more keys", text)
        for name in ("SESSION", "TURN", "MOVING", "BLOCKS", "PALETTE"):
            self.assertIn(name, text)

    def test_it_prefers_the_shortest_shape_that_fits(self):
        # One column is always the tallest arrangement. Choosing the
        # first that fits, counting up from one, picks the worst every
        # time.
        self.screen.width = lambda: 120
        self.screen.height = lambda: 60
        tall = self.screen._help_height()
        self.screen.width = lambda: 40
        narrow = self.screen._help_height()
        self.assertLess(tall, narrow, "extra width bought no extra columns")

    def test_the_overlay_says_how_to_close_itself(self):
        self.screen.width = lambda: 100
        self.screen.height = lambda: 24
        text = "".join(t for _c, t in self.screen._help_fragments())
        self.assertIn("esc close", text)


if __name__ == "__main__":
    unittest.main()


class ThinkingIsAKeyNotACommand(unittest.TestCase):
    """/thinking was a second name for ^R."""

    def test_the_command_is_gone(self):
        import yvsai.commands as C

        C.load()
        self.assertIsNone(C.get("thinking"))

    def test_think_is_not(self):
        # The control. /think sets the effort and is a different
        # command.
        import yvsai.commands as C

        C.load()
        self.assertIsNotNone(C.get("think"))

    def test_the_key_is_still_declared(self):
        keys = [b for b in BINDINGS if b.key == "^R"]
        self.assertEqual(len(keys), 1)
        self.assertIn("reason", keys[0].what.lower())

    def test_the_key_actually_toggles_reasoning(self):
        import inspect

        from yvsai.ui import screen as S

        src = inspect.getsource(S.Screen)
        i = src.index('@kb.add("c-r"')
        body = src[i : i + 400]
        self.assertIn('toggle_folds("reasoning")', body)


class TheMouseIsNotAnEvent(unittest.TestCase):
    """Every pointer movement was written to trace.jsonl."""

    def body(self) -> str:
        import inspect

        from yvsai.ui import screen as S

        src = inspect.getsource(S.Screen)
        i = src.index("def _on_mouse")
        return src[i : src.index("\n    def ", i + 10)]

    def test_nothing_is_traced_for_arriving(self):
        head = self.body().split("if event.event_type")[0]
        self.assertNotIn('trace.event(\n            "mouse"', head)
        self.assertNotIn('"mouse",', head)

    def test_a_click_that_folds_still_traces(self):
        # The control. Removing the noise must not remove the signal:
        # this is the record that says why a block collapsed.
        self.assertIn("fold_toggle", self.body())

    def test_a_click_that_opens_a_link_still_traces(self):
        self.assertIn("mouse_link", self.body())


class ParamsIsWhatCtrlPMeans(unittest.TestCase):
    """/panel was /params with a dead boolean attached."""

    def test_the_command_is_gone(self):
        import yvsai.commands as C

        C.load()
        self.assertIsNone(C.get("panel"))

    def test_params_is_not(self):
        # The control, and the thing the key now depends on.
        import yvsai.commands as C

        C.load()
        self.assertIsNotNone(C.get("params"))

    def test_the_key_sends_params(self):
        import inspect

        from yvsai.ui import screen as S

        src = inspect.getsource(S.Screen)
        i = src.index('@kb.add("c-p")')
        body = src[i : i + 700]
        self.assertIn('on_submit("/params")', body)
        self.assertNotIn('on_submit("/panel")', body)

    def test_the_footer_says_params(self):
        keys = [b for b in BINDINGS if b.key == "^P"]
        self.assertEqual(len(keys), 1)
        self.assertEqual(keys[0].what, "params")

    def test_the_dead_flag_is_gone(self):
        # Write-only state is worse than none: it reads as a feature.
        import inspect

        from yvsai import app as A

        self.assertNotIn("self.show_panel", inspect.getsource(A.Repl))

    def test_the_message_with_no_sender_is_gone(self):
        import inspect

        from yvsai import app as A

        self.assertNotIn("\\x00panel", inspect.getsource(A))
