"""Enter runs a command whose bare form is a view; Escape clears a bare word."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.ui import palette, theme  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402

commands.load()


class ViewsSubmitOnEnter(unittest.TestCase):
    def rows(self, text):
        return {r.value: r for r in palette.rows_for(None, text)}

    def test_a_view_command_is_marked_as_a_destination(self):
        rows = self.rows("/")
        for name in (
            "perms",
            "resume",
            "rewind",
            "provider",
            "sudo",
            "deferred",
            "mode",
        ):
            with self.subTest(command=name):
                self.assertTrue(
                    rows[name].panel, f"/{name} must submit on Enter"
                )

    def test_a_switch_still_opens_the_picker(self):
        rows = self.rows("/")
        self.assertFalse(
            rows["yolo"].panel, "bare /yolo acts, so Enter must pick"
        )


class EscapeClearsABareWord(unittest.TestCase):
    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.screen = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )

    def escape(self):
        from prompt_toolkit.keys import Keys

        kb = self.screen.app.key_bindings
        live = [
            b for b in kb.get_bindings_for_keys((Keys.Escape,)) if b.filter()
        ]

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        live[-1].call(_Event())

    def test_a_bare_word_is_cleared(self):
        self.screen.input.buffer.text = "/m"
        self.assertTrue(self.screen._palette_open())
        self.escape()
        self.assertEqual(self.screen.input.buffer.text, "")

    def test_an_argument_in_progress_survives(self):
        self.screen.input.buffer.text = "/search half a sente"
        self.assertTrue(self.screen._palette_open())
        self.escape()
        self.assertEqual(self.screen.input.buffer.text, "/search half a sente")
        self.assertFalse(self.screen._palette_open())


class ABareActionIsARow(unittest.TestCase):
    """`/dream⏎ ⏎` ran `/dream status`, and `/dream ⏎` did too."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sent: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            on_submit=self.sent.append,
            palette_items=lambda text: palette.rows_for(None, text),
        )
        self.screen.width = lambda: 90

    def press_enter(self, typed: str) -> str:
        from prompt_toolkit.keys import Keys

        b = self.screen.input.buffer
        b.text = typed
        b.cursor_position = len(typed)
        "".join(t for _c, t in self.screen._palette_fragments())

        class _Event:
            app = self.screen.app
            current_buffer = b

        kb = self.screen.app.key_bindings
        live = [
            x for x in kb.get_bindings_for_keys((Keys.ControlM,)) if x.filter()
        ]
        live[-1].call(_Event())
        return b.text

    def test_the_bare_form_leads_the_picker(self):
        rows = palette.rows_for(None, "/dream ")
        self.assertEqual(rows[0].value, "", "the bare form is the first row")
        self.assertEqual(rows[0].label, "/dream")
        self.assertEqual(rows[0].hint, commands.get("dream").summary)
        self.assertIn("status", [r.value for r in rows[1:]])

    def test_enter_on_the_open_picker_runs_it_bare(self):
        left = self.press_enter("/dream ")
        self.assertEqual(self.sent, ["/dream"])
        self.assertEqual(left, "", "the composer kept the text")

    def test_typing_a_verb_filters_the_bare_row_out(self):
        rows = palette.rows_for(None, "/dream st")
        values = [r.value for r in rows]
        # The bare row is gone and the verb typed leads; a hint that
        # holds the letters (`off`: "stop the daily pass") may follow
        # it.
        self.assertNotIn("", values)
        self.assertEqual(values[0], "status")

    def test_a_third_level_row_keeps_its_second_level(self):
        """Enter with the palette up composes the highlighted row as `/word
        value`, and at the third level `value` is only the last word: the
        parameter it belongs to was dropped."""
        # A real app: with none, /set's choices raise and the palette
        # has "no opinion", which submits the line as typed and proves
        # nothing.
        from types import SimpleNamespace

        from yvsai.core.params import defaults

        app = SimpleNamespace(settings=dict(defaults()))
        self.screen._palette_items = lambda text: palette.rows_for(app, text)
        rows = palette.rows_for(app, "/set sandbox workspace")
        self.assertEqual([r.value for r in rows], ["workspace"])
        left = self.press_enter("/set sandbox workspace")
        self.assertEqual(self.sent, ["/set sandbox workspace"])
        self.assertEqual(left, "")

    def test_a_view_gets_no_bare_row(self):
        # /mcp's bare form submits on Enter already (Command.view)
        rows = palette.rows_for(None, "/mcp ")
        self.assertNotIn("", [r.value for r in rows])


if __name__ == "__main__":
    unittest.main()


class AThirdLevelPickKeepsItsLine(unittest.TestCase):
    """The pick under a second-level row is sent whole, filtered or not."""

    setUp = ABareActionIsARow.setUp
    press_enter = ABareActionIsARow.press_enter

    def _app_with(self, models):
        from types import SimpleNamespace
        from unittest import mock

        from yvsai.core.params import defaults

        p = SimpleNamespace(models=list(models), model=models[0])
        patch = mock.patch("yvsai.backend.providers.providers")
        P = patch.start()
        self.addCleanup(patch.stop)
        P.items = {"groq": p}
        P.current.return_value = None
        app = SimpleNamespace(settings=dict(defaults()))
        self.screen._palette_items = lambda text: palette.rows_for(app, text)
        return app

    def test_an_unfiltered_enum_pick_keeps_its_parameter(self):
        app = self._app_with(["opus"])
        first = palette.rows_for(app, "/set sandbox ")[0].value
        self.press_enter("/set sandbox ")
        self.assertEqual(self.sent, [f"/set sandbox {first}"])

    def test_the_checker_default_is_sent_once(self):
        self._app_with(["opus", "haiku"])
        self.press_enter("/loop checker ")
        self.assertEqual(self.sent, ["/loop checker default"])

    def test_a_filtered_checker_pick_is_not_doubled(self):
        self._app_with(["opus", "haiku"])
        self.press_enter("/loop checker def")
        self.assertEqual(self.sent, ["/loop checker default"])

    def test_a_filtered_checker_model_is_sent_as_its_pair(self):
        self._app_with(["opus", "haiku"])
        self.press_enter("/loop checker hai")
        self.assertEqual(self.sent, ["/loop checker groq:haiku"])

    def test_the_advisor_model_pick_is_not_doubled(self):
        self._app_with(["opus", "haiku"])
        self.press_enter("/advisor model hai")
        self.assertEqual(self.sent, ["/advisor model groq:haiku"])
        self.sent.clear()
        self.press_enter("/advisor model ")
        self.assertEqual(self.sent, ["/advisor model default"])

    def test_the_screen_switches_are_not_doubled(self):
        self._app_with(["opus"])
        self.press_enter("/screen private of")
        self.assertEqual(self.sent, ["/screen private off"])
        self.sent.clear()
        self.press_enter("/screen watch ")
        self.assertEqual(self.sent, ["/screen watch on"])


class AnExactNameWins(unittest.TestCase):
    """`/mode⏎` ran /model under a pty: the palette submitted its highlighted
    row, and the fuzzy list had /model above /mode."""

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sent: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            on_submit=self.sent.append,
            palette_items=lambda text: palette.rows_for(None, text),
        )

    def test_mode_typed_in_full_runs_mode(self):
        from prompt_toolkit.keys import Keys

        self.screen.input.buffer.text = "/mode"
        self.screen.input.buffer.cursor_position = 5
        "".join(t for _c, t in self.screen._palette_fragments())
        kb = self.screen.app.key_bindings
        live = [
            b for b in kb.get_bindings_for_keys((Keys.ControlM,)) if b.filter()
        ]

        class _Event:
            app = self.screen.app
            current_buffer = self.screen.input.buffer

        live[-1].call(_Event())
        self.assertEqual(self.sent, ["/mode"])
