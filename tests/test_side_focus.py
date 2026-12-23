"""The side column takes the keyboard: Tab in, arrows, Enter, Esc out."""

from __future__ import annotations

import io
import tempfile
import time
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.ui import keymap, render, sidebar, theme
from yvsai.ui.screen import Screen, Transcript


def _snap() -> sidebar.Snapshot:
    now = time.time()
    return sidebar.Snapshot(
        goal=sidebar.Goal("ship it", checks=1),
        todos=[sidebar.Todo("doing", "draw"), sidebar.Todo("pending", "test")],
        me="alpha",
        agents=[sidebar.Agent("scout", "working", now - 9, 1, id="a1")],
        window=sidebar.WindowFacts(used=9000, window=100_000, compact_at=80),
        fog=(9, 9000, 100_000),
        kit=sidebar.Kit(
            servers=[
                sidebar.Server("context7", True),
                sidebar.Server("notes", False, "sign in"),
            ],
            skills_total=3,
            skills_used=["tdd"],
        ),
        unasked=sidebar.Unasked(
            total=2, acts=1, reads=1, by_route=[("yolo", 2)]
        ),
        memory=(["page-a"], []),
        git=(1, 0, 0),
        nxt=[sidebar.Upcoming("nightly", now + 3600)],
    )


class _Col(unittest.TestCase):
    COLS, ROWS = 140, 60

    def setUp(self):
        self.size = Size(rows=self.ROWS, columns=self.COLS)
        vt = Vt100_Output(io.StringIO(), lambda: self.size, term="xterm")
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.tr = Transcript()
        self.interrupted, self.submitted, self.panels = [], [], []
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
            on_interrupt=lambda: self.interrupted.append(1),
            on_submit=self.submitted.append,
        )
        self.sc.width = lambda: self.size.columns
        self.sc.height = lambda: self.size.rows
        prevw = render._width_hook
        render.set_width_hook(self.sc.body_width)
        self.addCleanup(render.set_width_hook, prevw)
        self.side = sidebar.Sidebar()
        self.side.attach(self.sc)
        sc = self.sc

        class App:
            screen = sc
            t = theme.get("fool", "night")

        self.side.app = App()
        self.side.show(_snap())
        # No event loop here: a completion would need one.
        self.asked = []
        self.sc.input.buffer.start_completion = lambda *a, **k: (
            self.asked.append(1)
        )
        real = self.sc.show_aside

        def aside(title, text, *a, **k):
            self.panels.append((title, text))
            return real(title, text, *a, **k)

        self.sc.show_aside = aside

    def press(self, *keys):
        kb = self.sc.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys(keys) if b.filter()]
        self.assertTrue(matches, f"nothing is bound to {keys}")
        sc = self.sc

        class _Event:
            app = sc.app
            current_buffer = sc.input.buffer
            data = ""

        matches[-1].call(_Event())

    def at(self):
        return self.side.cursor

    def go(self, section, key=""):
        """Down until the cursor is on that row."""
        for _ in range(80):
            if self.at() == (section, key):
                return
            self.press("down")
        self.fail(f"never reached {(section, key)}; at {self.at()}")


class GoingIn(_Col):
    def test_tab_on_an_empty_composer_focuses_the_column(self):
        self.press("c-i")
        self.assertTrue(self.side.focused)
        self.assertIs(self.sc.context(), keymap.Ctx.COLUMN)
        self.assertEqual(self.at(), ("goal", ""))

    def test_tab_with_text_completes_as_before(self):
        self.sc.input.buffer.text = "@sr"
        self.press("c-i")
        self.assertFalse(self.side.focused)
        self.assertEqual(self.asked, [1], "completion asked as it always was")

    def test_hidden_column_tab_does_nothing_new(self):
        self.side.choice = "hidden"
        self.press("c-i")
        self.assertFalse(self.side.focused)

    def test_the_footer_says_tab_column(self):
        words = [
            (k.key, k.what)
            for k in self.sc._footer_words(keymap.footer(keymap.Ctx.IDLE))
        ]
        self.assertIn(("tab", "column"), words)

    def test_its_own_keys_in_the_footer(self):
        self.press("c-i")
        words = [
            k.what
            for k in self.sc._footer_words(keymap.footer(keymap.Ctx.COLUMN))
        ]
        for w in ("move", "open", "fold · unfold", "back"):
            self.assertIn(w, words)


class _In(_Col):
    def setUp(self):
        super().setUp()
        self.press("c-i")

    def drawn(self):
        lines = self.side.lines(self.side.width(self.COLS), self.ROWS)
        return ["".join(t for _s, t in ln) for ln in lines]


class Inside(_In):
    def test_arrows_move_across_heads_and_rows(self):
        self.press("down")
        self.assertEqual(self.at()[0], "todo")
        self.press("up")
        self.assertEqual(self.at(), ("goal", ""))
        self.press("up")
        self.assertEqual(self.at(), ("goal", ""), "it stops at the top")

    def test_left_folds_and_right_unfolds(self):
        self.go("todo")
        rows = "\n".join(self.drawn())
        self.assertIn("draw", rows)
        self.press("left")
        self.assertNotIn("▸ draw", "\n".join(self.drawn()))
        self.assertIn("Todo", "\n".join(self.drawn()), "the head stays")
        self.press("right")
        self.assertIn("draw", "\n".join(self.drawn()))

    def test_tab_and_shift_tab_jump_sections(self):
        self.press("c-i")
        self.assertEqual(self.at(), ("todo", ""))
        self.press("s-tab")
        self.assertEqual(self.at(), ("goal", ""))

    def test_typing_goes_to_the_composer_and_leaves(self):
        self.sc.input.buffer.text = "a"
        self.assertFalse(self.side.focused)
        self.assertEqual(self.sc.input.buffer.text, "a")

    def test_esc_leaves_and_never_stops_a_turn(self):
        self.sc.busy = True
        self.press("escape")
        self.assertFalse(self.side.focused)
        self.assertEqual(self.interrupted, [])

    def test_ctrl_c_leaves(self):
        self.press("c-c")
        self.assertFalse(self.side.focused)

    def test_hiding_the_column_gives_the_keyboard_back(self):
        self.press("c-\\")
        self.assertFalse(self.side.focused)

    def test_a_card_takes_enter_and_esc(self):
        self.sc._appr = {"cmd": "rm", "choice": 0}
        self.assertIsNot(self.sc.context(), keymap.Ctx.COLUMN)
        kb = self.sc.app.key_bindings
        m = [b for b in kb.get_bindings_for_keys(("c-m",)) if b.filter()]
        names = [getattr(b.handler, "__qualname__", "") for b in m]
        self.assertFalse(any("column" in n for n in names[-1:]), names)
        self.sc._appr = None


class Enter(_In):
    def test_a_server_wanting_sign_in_types_the_line(self):
        self.go("kit", "server:notes")
        self.press("c-m")
        self.assertEqual(self.submitted, ["/mcp login notes"])

    def test_the_todo_opens_a_panel(self):
        self.go("todo")
        self.press("c-m")
        self.assertTrue(self.panels)
        self.assertIn("draw", self.panels[-1][1])

    def test_unasked_lists_what_ran(self):
        self.go("unasked")
        self.press("c-m")
        self.assertEqual(self.panels[-1][0].split()[0], "Unasked")

    def test_window_is_context_and_next_is_cron(self):
        self.go("window")
        self.press("c-m")
        self.go("next")
        self.press("c-m")
        self.assertEqual(self.submitted, ["/context", "/cron"])

    def test_a_memory_page(self):
        self.go("memory", "page:page-a")
        self.press("c-m")
        self.assertEqual(self.submitted, ["/memory view page-a"])

    def test_enter_on_a_folded_head_unfolds(self):
        self.go("todo")
        self.press("left")
        self.press("c-m")
        self.assertNotIn("todo", self.side.folded)
        self.assertEqual(self.panels, [])


class Watching(_In):
    def test_enter_on_an_agent_widens_into_its_view_and_esc_comes_back(self):
        narrow = self.side.width(self.COLS)
        self.go("agents", "agent:a1")
        self.press("c-m")
        self.assertIsNotNone(self.side.watch)
        self.assertGreater(self.side.width(self.COLS), narrow)
        self.assertGreaterEqual(self.COLS - self.side.width(self.COLS), 48)
        self.assertEqual(self.submitted, [], "nothing is typed for it")
        self.press("escape")
        self.assertIsNone(self.side.watch)
        self.assertTrue(self.side.focused, "one step back: the column")
        self.assertEqual(self.side.width(self.COLS), narrow)
        self.press("escape")
        self.assertFalse(self.side.focused)


class TheView(_In):
    COLS, ROWS = 140, 14

    def test_the_cursor_row_stays_in_view(self):
        for _ in range(40):
            self.press("down")
        rows = self.drawn()
        self.assertEqual(len(rows), self.ROWS)
        self.assertTrue(any("Next" in r or "nightly" in r for r in rows), rows)


class Clicking(_Col):
    def test_a_click_moves_the_cursor_and_acts(self):
        from prompt_toolkit.mouse_events import (
            MouseButton,
            MouseEvent,
            MouseEventType,
        )
        from prompt_toolkit.data_structures import Point

        w = self.side.width(self.COLS)
        rows = [
            "".join(t for _s, t in ln) for ln in self.side.lines(w, self.ROWS)
        ]
        y = next(i for i, r in enumerate(rows) if "notes" in r)
        ctl = self.side.container.content.content
        ev = MouseEvent(
            Point(3, y), MouseEventType.MOUSE_UP, MouseButton.LEFT, frozenset()
        )
        ctl.mouse_handler(ev)
        self.assertEqual(self.side.cursor, ("kit", "server:notes"))
        self.assertEqual(self.submitted, ["/mcp login notes"])


if __name__ == "__main__":
    unittest.main()
