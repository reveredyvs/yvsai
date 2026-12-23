"""The command palette state machine."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.ui.palette import Item, Palette  # noqa: E402


def items(*names: str) -> list[Item]:
    return [Item(value=n, hint=f"the {n} command") for n in names]


class Visibility(unittest.TestCase):
    def test_a_slash_opens_it(self):
        p = Palette()
        self.assertTrue(p.open_for("/"))
        self.assertTrue(p.open_for("/sk"))

    def test_ordinary_prose_does_not(self):
        p = Palette()
        self.assertFalse(p.open_for(""))
        self.assertFalse(p.open_for("what does /skin do"))

    def test_a_pasted_block_does_not(self):
        p = Palette()
        self.assertFalse(p.open_for("/usr/bin/env python\nprint(1)"))
        self.assertFalse(p.open_for("/tmp/x", multiline=True))

    def test_escape_hides_it_without_eating_the_line(self):
        # Escape closes the view.
        p = Palette()
        self.assertTrue(p.open_for("/sk"))
        p.dismissed = True
        self.assertFalse(p.open_for("/sk"))

    def test_editing_brings_it_back(self):
        # Otherwise Escape would be sticky for the rest of the line and
        # the only way back would be to delete everything.
        p = Palette()
        p.dismissed = True
        p.sync("/ski")
        self.assertFalse(p.dismissed)
        self.assertTrue(p.open_for("/ski"))

    def test_filtering_resets_the_cursor(self):
        # A narrowing list with a stale index highlights a row that has
        # scrolled out from under the user.
        p = Palette()
        p.sync("/")
        p.index = 7
        p.sync("/sk")
        self.assertEqual(p.index, 0)


class Parsing(unittest.TestCase):
    def test_naming_the_command(self):
        self.assertEqual(Palette.parse("/skin"), ("skin", "", False))

    def test_the_space_is_the_state_change(self):
        # "/skin" is still choosing a command; "/skin " is choosing its
        # argument.
        self.assertEqual(Palette.parse("/skin "), ("skin", "", True))
        self.assertEqual(Palette.parse("/skin amb"), ("skin", "amb", True))

    def test_an_argument_may_contain_spaces(self):
        word, rest, had = Palette.parse("/provider use stub")
        self.assertEqual((word, rest, had), ("provider", "use stub", True))


class Filtering(unittest.TestCase):
    def test_prefix_beats_substring(self):
        got = Palette.filter(
            items("reconfigure", "config", "unrelated"), "conf"
        )
        self.assertEqual([i.value for i in got], ["config", "reconfigure"])

    def test_it_searches_the_hint_too(self):
        got = Palette.filter([Item("skin", hint="switch theme")], "theme")
        self.assertEqual(len(got), 1)

    def test_an_empty_query_keeps_everything(self):
        src = items("a", "b", "c")
        self.assertEqual(len(Palette.filter(src, "")), 3)

    def test_no_match_is_empty_not_everything(self):
        # This is what lets Enter fall through and submit the raw line:
        # an empty list means the palette has no opinion.
        self.assertEqual(Palette.filter(items("a", "b"), "zzz"), [])


class Movement(unittest.TestCase):
    def test_it_clamps_rather_than_wraps(self):
        p = Palette()
        p.move(-1, 5)
        self.assertEqual(p.index, 0)
        p.move(99, 5)
        self.assertEqual(p.index, 4)

    def test_an_empty_list_pins_the_cursor(self):
        p = Palette()
        p.index = 3
        p.move(1, 0)
        self.assertEqual(p.index, 0)


class Compose(unittest.TestCase):
    def test_compose_is_what_a_person_would_type(self):
        # The control. The palette does not dispatch. If these two ever
        # differ, /skin means one thing typed and another picked.
        self.assertEqual(Palette.compose("skin", "gaslight"), "/skin gaslight")
        self.assertEqual(Palette.compose("new"), "/new")

    def test_it_round_trips_through_the_real_parser(self):
        commands.load()
        for name, value in (("skin", "gaslight"), ("model", "2"), ("new", "")):
            line = Palette.compose(name, value)
            word, arg, _ = Palette.parse(line)
            self.assertEqual(word, name)
            self.assertEqual(arg, value)
            self.assertIsNotNone(
                commands.get(word), f"/{word} is not a real command"
            )


class RegistryFields(unittest.TestCase):
    def test_a_command_that_takes_no_argument_needs_no_annotation(self):
        # The scheme must not require touching every handler, or it
        # does not get applied to every handler.
        commands.load()
        for name in ("new", "quit", "help", "params", "context"):
            c = commands.get(name)
            self.assertIsNotNone(c, f"/{name} is gone")
            self.assertIsNone(c.choices, f"/{name} grew a choice list")
            self.assertEqual(c.prompt, "", f"/{name} grew a prompt")

    def test_a_command_can_declare_choices(self):
        # Built directly rather than registered
        c = commands.Command(
            name="probe",
            help="test only",
            handler=lambda app, arg="": True,
            choices=lambda app: items("x", "y"),
        )
        self.assertEqual([i.value for i in c.choices(None)], ["x", "y"])
        self.assertEqual(c.prompt, "")

    def test_a_command_can_ask_for_free_text(self):
        c = commands.Command(
            name="probe",
            help="test only",
            handler=lambda app, arg="": True,
            prompt="what should I remember?",
        )
        self.assertTrue(c.prompt)
        self.assertIsNone(c.choices)


if __name__ == "__main__":
    unittest.main()


class RowsForBuffer(unittest.TestCase):
    """The provider the app installs: buffer text in, rows out."""

    class FakeApp:
        """Only what `choices` providers actually touch."""

        class _M:
            name = "a-model"
            size_gb = 4.0
            profile: dict = {}

        def __init__(self):
            from yvsai.ui import theme

            self.theme = theme.get("fool")
            self.models = [self._M()]
            self.model = self.models[0]
            # Whatever a `choices` provider reaches for.
            self.settings = {
                "think": "medium",
                "temperature": 0.7,
                "ctx": 8192,
                "_private": "hidden",
            }

    def setUp(self):
        commands.load()
        self.app = self.FakeApp()

    def test_a_bare_slash_lists_every_command(self):
        from yvsai.ui.palette import WORKFLOWS, rows_for

        rows = rows_for(self.app, "/")
        rows = [r for r in rows if r.group != WORKFLOWS]
        self.assertEqual(len(rows), len(commands.all_commands()))

    def test_typing_narrows_the_list(self):
        from yvsai.ui.palette import rows_for

        rows = rows_for(self.app, "/ski")
        self.assertTrue(rows)
        self.assertTrue(all("ski" in r.value or "ski" in r.hint for r in rows))

    def test_a_command_with_choices_is_marked_as_having_a_second_level(self):
        # Enter on such a row must open the choices, not run the
        # command bare
        from yvsai.ui.palette import rows_for

        row = next(r for r in rows_for(self.app, "/skin") if r.value == "skin")
        self.assertTrue(row.choices)

    def test_a_command_without_choices_is_not(self):
        from yvsai.ui.palette import rows_for

        row = next(r for r in rows_for(self.app, "/new") if r.value == "new")
        self.assertFalse(row.choices)

    def test_the_space_switches_to_the_second_level(self):
        from yvsai.ui.palette import rows_for

        from yvsai.ui import theme

        from yvsai.commands.system import _SKIN_VERBS

        rows = rows_for(self.app, "/skin ")
        values = [r.value for r in rows]
        self.assertEqual(set(values), set(theme.SKINS) | set(_SKIN_VERBS))
        # The skins lead; the times and the ground follow them.
        self.assertEqual(set(values[: len(theme.SKINS)]), set(theme.SKINS))

    def test_a_command_with_no_second_level_offers_nothing(self):
        # Empty means "no opinion", which is what lets Enter submit the
        # raw line
        from yvsai.ui.palette import rows_for

        self.assertEqual(rows_for(self.app, "/new anything"), [])

    def test_an_unknown_command_offers_nothing(self):
        from yvsai.ui.palette import rows_for

        self.assertEqual(rows_for(self.app, "/nosuchcommand x"), [])

    def test_a_broken_choices_provider_does_not_raise(self):
        # A command list that can crash the composer is worse than one
        # that is briefly empty.
        from yvsai.ui.palette import rows_for

        def boom(app):
            raise RuntimeError("provider exploded")

        c = commands.Command(
            name="probe",
            help="x",
            handler=lambda a, arg="": True,
            choices=boom,
        )
        self.assertEqual(rows_for(self.app, "/probe ", lookup=lambda w: c), [])


class HintMatching(unittest.TestCase):
    """Hints are searchable, but not as raw substrings."""

    def test_a_hint_matches_on_a_word_start(self):
        rows = Palette.filter([Item("skin", hint="switch theme")], "the")
        self.assertEqual(len(rows), 1)

    def test_a_hint_does_not_match_mid_word(self):
        # "asking" must not answer "sk".
        rows = Palette.filter(
            [Item("config", hint="what runs without asking")], "sk"
        )
        self.assertEqual(rows, [])

    def test_the_value_still_matches_mid_word(self):
        rows = Palette.filter([Item("skills", hint="")], "kill")
        self.assertEqual(len(rows), 1)


class AnnotatedCommandsAreCoherent(unittest.TestCase):
    """Whatever a command offers must be something it can be given."""

    def setUp(self):
        commands.load()
        self.app = RowsForBuffer.FakeApp()

    def annotated(self):
        return [c for c in commands.all_commands() if c.choices]

    def test_there_is_at_least_one(self):
        self.assertTrue(self.annotated())

    def test_every_choice_composes_a_line_the_parser_accepts(self):
        from yvsai.ui.palette import Palette

        for c in self.annotated():
            for item in c.choices(self.app):
                if not item.value:
                    # The bare form's row, which an acting
                    # command's picker leads with.
                    self.assertEqual(
                        item.label,
                        f"/{c.name}",
                        f"/{c.name} offered an empty value",
                    )
                line = Palette.compose(c.name, item.value)
                word, arg, _ = Palette.parse(line)
                self.assertEqual(word, c.name)
                self.assertEqual(arg, item.value)
                self.assertIsNotNone(commands.get(word))

    def test_no_choice_value_contains_a_newline(self):
        # A newline would make the composed line multi-line, which
        # closes the palette and submits something the user never saw.
        for c in self.annotated():
            for item in c.choices(self.app):
                self.assertNotIn("\n", item.value)


class FreeTextCommands(unittest.TestCase):
    """A command that wants prose, not a pick."""

    def setUp(self):
        commands.load()
        self.app = RowsForBuffer.FakeApp()

    def test_the_first_level_row_carries_the_prompt(self):
        from yvsai.ui.palette import rows_for

        row = next(
            r for r in rows_for(self.app, "/search") if r.value == "search"
        )
        self.assertTrue(row.prompt, "/search does not ask for anything")
        self.assertFalse(row.choices)

    def test_the_second_level_offers_the_label_not_an_empty_list(self):
        from yvsai.ui.palette import rows_for

        rows = rows_for(self.app, "/search ")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].prompt)

    def test_it_keeps_offering_the_label_while_you_type(self):
        # Filtering must not eat the row: there is nothing to filter,
        # and losing it mid-word turns Enter back into a bare submit.
        from yvsai.ui.palette import rows_for

        rows = rows_for(self.app, "/search rate limits")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].prompt)


class TheLegendAppearsOnce(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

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
        # Screen does not know what a command is. Without one the
        # palette renders "no match for /" and every assertion below
        # would pass against an empty list.
        self.screen._palette_items = lambda text: Palette.filter(
            items("new", "resume", "compact", "model", "skin", "skills"),
            Palette.parse(text)[0],
        )

    def palette_text(self, typed: str) -> str:
        self.screen.input.buffer.text = typed
        return "".join(t for _c, t in self.screen._palette_fragments())

    def test_the_palette_does_not_advertise_keys(self):
        body = self.palette_text("/")
        for hint in ("choose", "enter run", "esc close"):
            with self.subTest(hint=hint):
                self.assertNotIn(hint, body)

    def test_the_match_count_moved_to_the_rule(self):
        top = self.palette_text("/sk").split("\n")[0]
        self.assertIn("2 of 6", top)
        label, extra = self.screen._slate_top()
        self.assertNotIn("match", f"{label} {extra}")
        self.assertNotIn("of 6", f"{label} {extra}")

    def test_the_status_line_still_carries_them(self):
        # Where the legend actually lives now. If this goes quiet the
        # keys are advertised nowhere and the palette is unlearnable.
        line = "".join(t for _c, t in self.screen._status_line())
        self.assertTrue(
            any(w in line for w in ("choose", "run", "close", "keys")),
            f"the status line advertises nothing: {line!r}",
        )


class TheSelectedRowReadsInFull(unittest.TestCase):
    """Cropping is right for the rows you scroll past, wrong for the one you
    stopped on."""

    LONG = (
        "Copy this conversation into a new background session and keep "
        "working here without waiting for it to finish"
    )

    def setUp(self):
        import tempfile
        from pathlib import Path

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
        self.screen.width = lambda: 80
        self.screen._palette_items = lambda _t: [
            Item(value="fork", hint=self.LONG),
            Item(value="goal", hint=self.LONG),
        ]

    def lines(self, typed="/") -> list[str]:
        self.screen.input.buffer.text = typed
        body = "".join(t for _c, t in self.screen._palette_fragments())
        return body.split("\n")

    def test_the_selected_row_wraps(self):
        rows = self.lines()
        self.assertTrue(
            any("without waiting" in ln for ln in rows),
            "the selected row's help is still cropped",
        )

    def test_the_others_are_still_cropped(self):
        # The control. Wrapping every row turns a list into a paragraph
        # and the labels stop lining up as a column.
        self.assertIn("…", "\n".join(self.lines()))

    def test_no_line_exceeds_the_terminal(self):
        for ln in self.lines():
            self.assertLessEqual(len(ln), 80, repr(ln))

    def test_continuations_hang_under_the_hint(self):
        # Not under the label: text starting in the label column reads
        # as a command that does not exist.
        rows = [ln for ln in self.lines() if "without waiting" in ln]
        self.assertTrue(rows)
        inside = rows[0].removeprefix("│ ")
        indent = len(inside) - len(inside.lstrip())
        self.assertGreater(indent, len("❯ fork"))

    def test_the_box_is_tall_enough_for_the_wrap(self):
        # The height is computed before the content is drawn, so a hint
        # that wraps to three lines in a box sized for one is a list
        # with its bottom cut off.
        self.screen.input.buffer.text = "/"
        drawn = len([x for x in self.lines() if x.strip()])
        self.assertGreaterEqual(self.screen._palette_height(), drawn)


class BareIsADestination(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        import yvsai.commands as C
        from yvsai.ui import palette as P
        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        C.load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sent: list[str] = []
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            palette_items=lambda text: P.rows_for(None, text),
            on_submit=self.sent.append,
        )
        self.screen.width = lambda: 90

    def press_enter(self, typed: str):
        from prompt_toolkit.keys import Keys

        b = self.screen.input.buffer
        b.text = typed
        b.cursor_position = len(typed)

        class Event:
            current_buffer = b

        kb = self.screen.app.key_bindings
        matches = [
            x
            for x in kb.bindings
            if [str(k) for k in x.keys] in (["enter"], [str(Keys.ControlM)])
            and x.filter()
        ]
        self.assertTrue(matches, "no enter binding matched")
        matches[-1].handler(Event())
        return b.text

    def test_a_panel_command_submits(self):
        left = self.press_enter("/mcp")
        self.assertEqual(self.sent, ["/mcp"])
        self.assertEqual(left, "", "the composer kept the text")

    def test_a_command_with_a_second_level_still_opens_it(self):
        # The control. /yolo has choices and its bare form ACTS, so
        # Enter must fill in the separator and stop
        left = self.press_enter("/yolo")
        self.assertEqual(self.sent, [])
        self.assertEqual(left, "/yolo ")

    def test_a_space_still_reaches_the_actions(self):
        rows = [r.value for r in self.screen._palette_items("/mcp ")]
        self.assertIn("on", rows)
        self.assertIn("reload", rows)

    def test_the_views_are_not_offered_twice(self):
        # list, tools and logs are tabs in the panel now. Offering them
        # here as well would be two ways to one view, and this copy is
        # the worse one.
        rows = [r.value for r in self.screen._palette_items("/mcp ")]
        for gone in ("list", "tools", "logs"):
            self.assertNotIn(gone, rows)
