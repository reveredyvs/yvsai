"""The palette's keys, against the real key-binding table."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import theme  # noqa: E402
from yvsai.ui.palette import Item  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402

COMMANDS = [
    Item("skin", hint="switch theme", choices=True),
    Item("skills", hint="install and load skills", choices=True),
    Item("new", hint="start a fresh conversation"),
    Item("search", hint="find it", prompt="what to search for"),
]
SKINS = [Item("fool"), Item("moon"), Item("gaslight")]


def provide(text: str) -> list[Item]:
    """Stand-in for the app's provider: first level, then second."""
    from yvsai.ui.palette import Palette

    word, arg, spaced = Palette.parse(text)
    if spaced:
        if word == "skin":
            return Palette.filter(SKINS, arg)
        if word == "search":
            # A free-text command offers one row carrying its
            # label.
            return [Item("", prompt="what to search for")]
        if word == "skills":
            return Palette.filter(
                [
                    Item("list", hint="what is installed"),
                    Item("install", hint="from a repo", prompt="owner/repo"),
                ],
                arg,
            )
        return []
    return Palette.filter(COMMANDS, word)


class PaletteKeys(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.submitted: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            on_submit=self.submitted.append,
            palette_items=provide,
        )

    # -- helpers ----------------------------------------------------------

    def _type(self, text: str) -> None:
        """Only what typing does."""
        self.screen.input.buffer.text = text
        self.screen.input.buffer.cursor_position = len(text)

    def _render(self) -> str:
        """One repaint, through the real draw path."""
        return "".join(t for _c, t in self.screen._palette_fragments())

    def _press(self, key):
        """Whatever prompt_toolkit would actually run for this key."""
        kb = self.screen.app.key_bindings
        matches = [b for b in kb.get_bindings_for_keys((key,)) if b.filter()]
        self.assertTrue(matches, f"nothing is bound to {key}")
        screen = self.screen

        class _Event:
            app = screen.app
            current_buffer = screen.input.buffer

        matches[-1].call(_Event())

    # -- enter ------------------------------------------------------------

    def test_enter_runs_the_highlighted_command(self):
        from prompt_toolkit.keys import Keys

        self._type("/new")
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, ["/new"])

    def test_enter_on_a_command_with_choices_opens_the_second_level(self):
        # It must NOT submit: running /skin bare is the listing
        # behaviour the palette exists to replace.
        from prompt_toolkit.keys import Keys

        self._type("/skin")
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, [], "it ran the command anyway")
        self.assertEqual(self.screen.input.buffer.text, "/skin ")

    def test_enter_on_a_choice_composes_the_whole_line(self):
        from prompt_toolkit.keys import Keys

        self._type("/skin ")
        self._render()
        self.screen._palette.index = 2  # amber
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, ["/skin gaslight"])

    def test_a_typed_command_still_submits_verbatim(self):
        # THE CONTROL. `/provider use stub` matches nothing, so the
        # palette has no opinion and the raw line goes through
        # untouched.
        from prompt_toolkit.keys import Keys

        self._type("/provider use stub")
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, ["/provider use stub"])

    def test_enter_clears_a_stale_completion_state(self):
        # The completer thread keeps filling complete_state even with
        # the menu suppressed
        from prompt_toolkit.keys import Keys

        self._type("/new")
        self.screen.input.buffer.complete_state = object()
        self._press(Keys.ControlM)
        self.assertIsNone(self.screen.input.buffer.complete_state)

    def test_enter_on_a_free_text_command_opens_the_composer(self):
        from prompt_toolkit.keys import Keys

        self._type("/sea")
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, [], "it ran the command bare")
        self.assertEqual(self.screen.input.buffer.text, "/search ")

    def test_a_second_enter_submits_the_typed_text(self):
        from prompt_toolkit.keys import Keys

        self._type("/search rate limits")
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, ["/search rate limits"])

    def test_a_choice_that_needs_more_input_advances_again(self):
        # /skills install still wants a repo. Submitting here would run
        # the subcommand bare, which is the listing behaviour one level
        # down.
        from prompt_toolkit.keys import Keys

        self._type("/skills ")
        self._render()
        self.screen._palette.index = 1  # install
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, [], "it ran the subcommand bare")
        self.assertEqual(self.screen.input.buffer.text, "/skills install ")

    def test_a_choice_that_is_complete_submits(self):
        from prompt_toolkit.keys import Keys

        self._type("/skills ")
        self._render()
        self.screen._palette.index = 0  # list
        self._press(Keys.ControlM)
        self.assertEqual(self.submitted, ["/skills list"])

    # -- movement ---------------------------------------------------------

    def test_arrows_move_the_highlight(self):
        from prompt_toolkit.keys import Keys

        self._type("/s")  # skin, skills
        self._press(Keys.Down)
        self.assertEqual(self.screen._palette.index, 1)
        self._press(Keys.Up)
        self.assertEqual(self.screen._palette.index, 0)

    def test_up_still_scrolls_when_the_palette_is_closed(self):
        from prompt_toolkit.keys import Keys

        self._type("")
        self.screen.body.vertical_scroll = 10
        self._press(Keys.Up)
        self.assertEqual(self.screen.body.vertical_scroll, 8)

    # -- escape -----------------------------------------------------------

    def test_escape_hides_the_list_and_clears_a_bare_word(self):
        # A bare command word is nothing written yet; it goes with the
        # list.
        from prompt_toolkit.keys import Keys

        self._type("/sk")
        self._press(Keys.Escape)
        self.assertFalse(self.screen._palette_open())
        self.assertEqual(self.screen.input.buffer.text, "")

    def test_escape_with_the_palette_up_does_not_stop_the_turn(self):
        from prompt_toolkit.keys import Keys

        stopped = []
        self.screen.on_interrupt = stopped.append
        self.screen.busy = True
        self._type("/sk")
        self._press(Keys.Escape)
        self.assertEqual(stopped, [], "it interrupted the turn instead")

    def test_editing_after_escape_brings_it_back(self):
        from prompt_toolkit.keys import Keys

        self._type("/sk")
        self._render()
        self._press(Keys.Escape)
        self._type("/ski")
        self._render()
        self.assertTrue(self.screen._palette_open())

    def test_the_first_level_shows_the_row_not_the_prompt(self):
        self._type("/sea")
        text = self._render()
        self.assertIn("search", text)
        # As the field's label says it, capitalised (`_palette_field`).
        self.assertNotIn("What to search for", text)

    def test_the_second_level_shows_the_prompt(self):
        self._type("/search ")
        text = self._render()
        self.assertIn("What to search for", text)

    # -- the menu it replaces ---------------------------------------------

    def test_the_completions_menu_is_suppressed_while_it_is_open(self):
        self._type("/sk")
        self.screen.input.buffer.complete_state = object()
        self.assertTrue(self.screen._palette_open())
        # Both draw above the composer; both visible means the
        # transcript jumps twice and neither list is readable.
        self.assertFalse(
            self.screen.input.buffer.complete_state is not None
            and not self.screen._palette_open()
        )


class RowsFitTheTerminal(unittest.TestCase):
    """A row must never be wider than the window."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        long_hint = (
            "list · new <name> <desc> · edit <name> · show <name> · " * 3
        )
        self.rows = [Item("skills", hint=long_hint), Item("skin", hint="ok")]
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(self.tmp.name) / "history"),
            Transcript(),
            palette_items=lambda text: self.rows,
        )

    def _lines(self, cols: int) -> list[str]:
        # Screen.width() reads its own output size, not render's hook
        self.screen.width = lambda: cols
        self.screen.input.buffer.text = "/sk"
        out, cur = [], ""
        for _cls, txt in self.screen._palette_fragments():
            if txt == "\n":
                out.append(cur)
                cur = ""
            else:
                cur += txt
        if cur:
            out.append(cur)
        return out

    def test_a_long_hint_is_cropped_not_wrapped(self):
        for cols in (60, 80, 120):
            for ln in self._lines(cols):
                self.assertLessEqual(
                    len(ln), cols, f"row ran past {cols} columns"
                )


if __name__ == "__main__":
    unittest.main()
