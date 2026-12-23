"""A skin's icon map, applied where text leaves for the terminal."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from prompt_toolkit.application.current import create_app_session  # noqa: E402
from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.output.vt100 import Vt100_Output  # noqa: E402
from rich.cells import cell_len  # noqa: E402

from yvsai import app as A  # noqa: E402
from yvsai import commands  # noqa: E402
from yvsai.ui import caps, links, render, theme  # noqa: E402

commands.load()


def _clean(case: unittest.TestCase) -> None:
    """The map and the fallback are module state: every test leaves both as it
    found them, the defaults."""
    case.addCleanup(caps.set_marks, {})
    case.addCleanup(caps.set_ascii, False)
    caps.set_ascii(False)
    caps.set_marks({})


def marked(base: theme.Theme, marks: dict, name: str = "kelp") -> theme.Theme:
    """`base` under another name, carrying an icon map as a theme file with
    `marks` does."""
    return dataclasses.replace(base, name=name, marks=marks)


class _Out(io.StringIO):
    encoding = "utf-8"

    def isatty(self) -> bool:
        return True


class TheGlyph(unittest.TestCase):
    """What a chosen glyph has to be before it can stand for a mark."""

    def test_one_neutral_cell_is_a_glyph(self):
        for g in ("✔", "✘", "✱", "*", "⬡"):
            with self.subTest(g=g):
                self.assertIsNone(caps.glyph_problem(g))

    def test_refused(self):
        cases = {
            "": "empty",
            "✔✔": "2 characters",
            "🔑": "2 cells",
            "中": "2 cells",
            "◇": "ambiguous",
            "\x07": "control",
            "​": "control",
            "‮": "control",
            " ": "space",
            " ": "space",
            "́": "cells",
            "": "printable",
            5: "not text",
            None: "not text",
        }
        for g, why in cases.items():
            with self.subTest(g=repr(g)):
                said = caps.glyph_problem(g)
                self.assertIsNotNone(said, f"{g!r} was taken")
                self.assertIn(why, said)


class TheMap(unittest.TestCase):
    def setUp(self):
        _clean(self)

    def test_a_valid_map_is_taken_whole(self):
        said = caps.set_marks({"ok": "✔", "failed": "✘"})
        self.assertEqual(said, [])
        self.assertEqual(caps.marks(), {"ok": "✔", "failed": "✘"})
        self.assertEqual(caps.glyph_now("ok"), "✔")
        self.assertEqual(caps.glyph_now("warn"), "⚠")

    def test_an_unknown_name_is_refused_and_the_rest_applies(self):
        said = caps.set_marks({"okay": "✔", "failed": "✘"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("okay", said[0])
        # The near miss is named: a typo is the likeliest unknown name.
        self.assertIn("ok", said[0].replace("okay", ""))
        self.assertEqual(caps.marks(), {"failed": "✘"})

    def test_a_writing_character_is_not_an_icon(self):
        # An em dash, a middle dot, an arrow or a times sign is in
        # every answer and formula the door draws
        writing = (
            "bullet up down right left angle_l angle_r guillemet "
            "ellipsis dot dash en_dash minus times degree sup1"
        ).split()
        for name in writing:
            with self.subTest(name=name):
                self.assertEqual(caps.FIXED.get(name), "writing")
                self.assertNotIn(name, caps.ICONS)
        said = caps.set_marks({"dash": "✢", "ok": "✔"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("dash", said[0])
        self.assertIn("prose", said[0])
        self.assertEqual(caps.marks(), {"ok": "✔"})

    def test_a_bad_glyph_is_refused_by_name(self):
        said = caps.set_marks({"ok": "◇", "failed": "✘"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("ok", said[0])
        self.assertIn("ambiguous", said[0])
        self.assertEqual(caps.marks(), {"failed": "✘"})

    def test_two_names_on_one_glyph_is_refused(self):
        said = caps.set_marks({"ok": "✔", "done": "✔"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("done", said[0])
        self.assertIn("ok", said[0])
        self.assertEqual(caps.marks(), {"ok": "✔"})

    def test_another_marks_default_is_refused(self):
        # ✗ for ok would put success and failure on one glyph.
        said = caps.set_marks({"ok": "✗"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("failed", said[0])
        self.assertEqual(caps.marks(), {})
        # Any mark's default, not only a neighbour's.
        self.assertTrue(caps.set_marks({"ok": "⚙"}))
        self.assertEqual(caps.marks(), {})

    def test_another_marks_ascii_form_is_refused(self):
        # + for failed reads as the fallback's ok, and x for ok as its
        # failure.
        for name, glyph, other in (
            ("failed", "+", "ok"),
            ("ok", "x", "failed"),
        ):
            with self.subTest(name=name):
                said = caps.set_marks({name: glyph})
                self.assertEqual(len(said), 1, said)
                self.assertIn(other, said[0])
                self.assertEqual(caps.marks(), {})
        # A letter that is nobody's form is a glyph like any other.
        self.assertEqual(caps.set_marks({"ok": "y"}), [])

    def test_its_own_default_is_nothing_to_do(self):
        self.assertEqual(caps.set_marks({"ok": "✓"}), [])
        self.assertEqual(caps.marks(), {})

    def test_the_drawing_material_is_not_in_the_map(self):
        for name in (
            "rail",
            "gutter",
            "corner_tl",
            "block",
            "half_left",
            "spark_4",
            "ctx_4",
            "spin_0",
        ):
            with self.subTest(name=name):
                said = caps.set_marks({name: "✱"})
                self.assertEqual(len(said), 1, said)
                self.assertIn(name, said[0])
                self.assertEqual(caps.marks(), {})
        # The four caps of a rule are marks and may be changed.
        self.assertEqual(caps.set_marks({"cap_tl": "✱"}), [])

    def test_a_two_cell_default_is_not_in_the_map(self):
        for name in ("todo", "key"):
            with self.subTest(name=name):
                self.assertEqual(len(caps.set_marks({name: "✱"})), 1)

    def test_names_that_share_a_character_are_one_slot(self):
        # waiting and clock are both ◷ on screen: one glyph for both is
        # one choice; two would be a choice the door cannot keep.
        self.assertEqual(caps.set_marks({"waiting": "✱", "clock": "✱"}), [])
        self.assertEqual(caps.glyph_now("clock"), "✱")
        said = caps.set_marks({"waiting": "✱", "clock": "⬡"})
        self.assertEqual(len(said), 1, said)
        self.assertIn("clock", said[0])
        self.assertEqual(caps.marks(), {"waiting": "✱"})
        # Named alone, the other follows, since it is the same
        # character.
        caps.set_marks({"waiting": "✱"})
        self.assertEqual(caps.glyph_now("clock"), "✱")

    def test_an_empty_map_restores_every_default(self):
        caps.set_marks({"ok": "✔", "failed": "✘"})
        self.assertEqual(caps.set_marks({}), [])
        self.assertEqual(caps.marks(), {})
        self.assertEqual(caps.door("✓ ✗"), "✓ ✗")

    def test_a_map_that_is_not_a_table_restores_and_says_so(self):
        caps.set_marks({"ok": "✔"})
        for bad in (["ok", "✔"], "ok=✔", 3):
            with self.subTest(bad=bad):
                said = caps.set_marks(bad)
                self.assertEqual(len(said), 1, said)
                self.assertEqual(caps.marks(), {})

    def test_a_sentence_carries_no_control(self):
        # A plugin's theme is a stranger's file, and its keys and
        # glyphs reach the screen inside a warning.
        said = caps.set_marks(
            {"[bold red]x[/]": "✔", "ok": "\x1b]0;pwn\x07", 7: "✔"}
        )
        self.assertEqual(len(said), 3, said)
        for line in said:
            with self.subTest(line=line):
                self.assertNotIn("\x1b", line)
                self.assertNotIn("\x07", line)
        self.assertTrue(any("U+001B" in s for s in said), said)


class TheDoor(unittest.TestCase):
    """The screen's own output proxy, built before the map was set."""

    def setUp(self):
        _clean(self)
        self.out = _Out()
        vt = Vt100_Output(
            self.out, lambda: Size(rows=24, columns=80), term="xterm"
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        from yvsai.ui.screen import Screen, Transcript

        self.tr = Transcript()
        self.sc = Screen(
            theme.get("fool", "night"),
            str(Path(tempfile.mkdtemp()) / "h"),
            self.tr,
        )
        # The screen probes the environment for the fallback as it is
        # built; these tests set it themselves.
        caps.set_ascii(False)

    def written(self, text: str) -> str:
        self.out.seek(0)
        self.out.truncate()
        o = self.sc.app.output
        o.write(text)
        o.flush()
        return self.out.getvalue()

    def test_a_map_set_after_the_screen_reaches_it(self):
        self.assertIn("✓", self.written("✓ done"))
        caps.set_marks({"ok": "✔"})
        got = self.written("✓ done")
        self.assertIn("✔ done", got)
        self.assertNotIn("✓", got)

    def test_the_fallback_wins_over_the_map(self):
        caps.set_marks({"ok": "✔"})
        caps.set_ascii(True)
        got = self.written("✓ ⚠")
        self.assertIn("+ !", got)
        self.assertNotIn("✔", got)
        # And the map is still there when the fallback goes.
        caps.set_ascii(False)
        self.assertIn("✔ ⚠", self.written("✓ ⚠"))

    def test_an_empty_map_puts_the_defaults_back(self):
        caps.set_marks({"ok": "✔"})
        caps.set_marks({})
        self.assertIn("✓", self.written("✓"))

    def test_a_link_token_passes_the_door_untouched(self):
        # The guard sits inside the door: a cell's token has to reach
        # it as issued, and the glyph after it is still translated.
        caps.set_marks({"ok": "✔"})
        # What the renderer hands `write_raw` for a cell: the token's
        # id, the `\x01…\x02` taken off by prompt_toolkit's ANSI
        # parser.
        tok = links.mark("✓", "https://example.org/")
        raw, glyph = links.TOKEN.match(tok).group(1), tok[-1]
        self.out.seek(0)
        self.out.truncate()
        o = self.sc.app.output
        o.write_raw(raw)
        o.write(glyph)
        o.flush()
        got = self.out.getvalue()
        self.assertIn("\x1b]8;id=", got)
        self.assertIn("https://example.org/", got)
        self.assertIn("✔", got)

    def test_nothing_stored_changes(self):
        # The transcript keeps the character written; only the door
        # draws it otherwise.
        render.set_sink(self.tr)
        self.addCleanup(render.set_sink, None)
        caps.set_marks({"ok": "✔"})
        render.console().print("✓ stored")
        text = "".join(t for _s, t in self.tr.formatted())
        self.assertIn("✓ stored", text)
        self.assertNotIn("✔", text)

    def test_a_frame_drawn_again_after_a_wear_shows_the_new_glyph(self):
        """Through the renderer itself: prompt_toolkit writes only the cells
        that changed, and a stored ✓ does not change when the map does."""
        from yvsai.commands.system import _wear

        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        self.addCleanup(render.set_sink, None)
        self.addCleanup(render.set_transcript, None)
        render.console().print("✓ on screen")
        r = self.sc.app.renderer

        def draw() -> str:
            self.out.seek(0)
            self.out.truncate()

            async def go():
                r.render(self.sc.app, self.sc.app.layout)

            asyncio.run(go())
            return self.out.getvalue()

        first = draw()
        self.assertIn("✓", first)
        # The control: the map alone repaints nothing.
        caps.set_marks({"ok": "✔"})
        self.assertNotIn("✔", draw(), "the diff wrote an unchanged cell")
        caps.set_marks({})
        draw()
        app = NS(theme=theme.get("fool", "night"), settings={})
        app.restyle = lambda: self.sc.restyle(app.theme)
        _wear(app, marked(theme.get("fool", "night"), {"ok": "✔"}), keep=False)
        second = draw()
        self.assertIn("✔", second)
        self.assertNotIn("✓", second)
        _wear(app, theme.get("fool", "night"), keep=False)
        third = draw()
        self.assertIn("✓", third)
        self.assertNotIn("✔", third)


class WithNoScreen(unittest.TestCase):
    """Rich's side: a line that leaves for a terminal with no screen in front
    of it is translated; nothing written into a sink is."""

    def setUp(self):
        _clean(self)
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(None)

    def test_stdout_takes_the_map(self):
        caps.set_marks({"ok": "✔"})
        buf = _Out()
        with mock.patch.object(sys, "stdout", buf):
            render.w("✓ plain\n")
            render.console().print("✓ rich")
        got = buf.getvalue()
        self.assertIn("✔ plain", got)
        self.assertIn("✔ rich", got)

    def test_a_capture_is_stored_and_keeps_the_character(self):
        caps.set_marks({"ok": "✔"})
        rows = commands.capture(lambda: render.console().print("✓ kept"))
        self.assertIn("✓ kept", "\n".join(rows))

    def test_a_preview_move_does_not_rebuild_the_console(self):
        con = render.console()
        caps.set_marks({})
        caps.set_marks({})
        self.assertIs(render.console(), con)


class Wearing(unittest.TestCase):
    def setUp(self):
        _clean(self)
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)

    def app(self):
        return NS(
            theme=theme.get("fool"),
            t=theme.get("fool"),
            settings={},
            restyle=lambda: None,
        )

    def test_a_theme_with_marks_wears_them_and_a_shipped_one_restores(self):
        from yvsai.commands.system import _wear

        app = self.app()
        _wear(app, marked(theme.get("fool"), {"ok": "✔"}), keep=True)
        self.assertEqual(caps.marks(), {"ok": "✔"})
        _wear(app, theme.get("ledger"), keep=True)
        self.assertEqual(caps.marks(), {})

    def test_a_problem_is_said_once_for_its_theme(self):
        from yvsai.commands.system import _wear

        app = self.app()
        bad = marked(theme.get("fool"), {"ok": "✗", "failed": "✘"})
        _wear(app, bad, keep=True)
        once = self.buf.getvalue()
        self.assertIn("kelp", once)
        self.assertIn("failed", once)
        _wear(app, theme.get("fool"), keep=True)
        _wear(app, bad, keep=True)
        self.assertEqual(self.buf.getvalue().count("already"), 1)
        self.assertEqual(caps.marks(), {"failed": "✘"})

    def test_a_problem_is_drawn_as_written(self):
        from yvsai.commands.system import _wear

        app = self.app()
        _wear(app, marked(theme.get("fool"), {"[bold]x": "✔"}), keep=True)
        drawn = self.buf.getvalue()
        self.assertIn("[bold]x", drawn)
        self.assertNotIn("\\", drawn)

    def test_a_preview_says_nothing(self):
        # The /skin panel wears a theme on every arrow, on the UI
        # thread.
        from yvsai.commands.system import _wear

        app = self.app()
        bad = marked(theme.get("fool"), {"ok": "✗"})
        _wear(app, bad, keep=False)
        self.assertEqual(self.buf.getvalue(), "")
        _wear(app, bad, keep=True)
        self.assertIn("already", self.buf.getvalue())

    def test_boot_holds_the_problems_for_under_the_banner(self):
        from yvsai.commands.system import wear_marks

        app = self.app()
        bad = marked(theme.get("fool"), {"ok": "✗"})
        lines = wear_marks(app, bad)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("kelp", lines[0])
        self.assertEqual(wear_marks(app, bad), [], "said twice")

    def test_the_terminal_wears_them_at_boot(self):
        import inspect

        src = inspect.getsource(A.Repl.run)
        at = src.index("self.theme = theme_for(")
        self.assertRegex(
            src[at : at + 700], r"wear_marks\(\s*self,\s*self\.theme\s*\)"
        )


class TheIconsPanel(unittest.TestCase):
    """`/skin icons` through the real dispatch."""

    class _Screen:
        def __init__(self):
            self.panels: list[tuple[str, str, dict]] = []
            self._aside = None

        def show_aside(self, title, text, **kw):
            self.panels.append((title, text, kw))
            self._aside = {"title": title}

    def setUp(self):
        _clean(self)
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.screen = self._Screen()

    def panel(self) -> tuple[str, list[str], dict]:
        app = NS(
            t=theme.get("fool"),
            theme=theme.get("fool"),
            screen=self.screen,
            settings={"permission_mode": "yolo", "think": "off"},
            _scope="test-scope",
        )
        A.Repl.cmd(app, "/skin icons")
        self.assertEqual(len(self.screen.panels), 1, self.buf.getvalue())
        title, text, kw = self.screen.panels[0]
        return title, text.splitlines(), kw

    def row(self, rows: list[str], name: str) -> str:
        for r in rows:
            if r.split()[:1] == [name]:
                return r
        self.fail(f"no row for {name}")

    def test_every_name_with_its_glyph_default_and_ascii(self):
        title, rows, kw = self.panel()
        self.assertIn("icons", title)
        self.assertIs(kw.get("wrap"), False)
        for name, (uni, asc) in caps.MARKS.items():
            with self.subTest(name=name):
                r = self.row(rows, name)
                self.assertIn(f"U+{ord(uni):04X}", r)
                self.assertEqual(
                    r.split()[-1 if name in caps.ICONS else -2], asc
                )

    def test_the_glyph_now_is_the_chosen_one(self):
        caps.set_marks({"ok": "✔"})
        _t, rows, _kw = self.panel()
        r = self.row(rows, "ok")
        # The default is a code point: drawn as a glyph, the door would
        # show it as the chosen one too.
        self.assertIn("✔", r)
        self.assertNotIn("✓", r)
        self.assertIn("U+2713", r)

    def test_the_columns_line_up_in_cells(self):
        _t, rows, _kw = self.panel()
        starts = {cell_len(r[: r.index("U+")]) for r in rows if "U+" in r}
        self.assertEqual(len(starts), 1, starts)

    def test_the_fixed_marks_say_why(self):
        _t, rows, _kw = self.panel()
        self.assertIn("lines", self.row(rows, "rail"))
        self.assertIn("cells", self.row(rows, "block"))
        self.assertIn("dots", self.row(rows, "ctx_4"))

    def test_it_is_a_verb_of_skin(self):
        cmd = commands.named("/skin")
        self.assertIn("icons", cmd.verbs)
        self.assertIn("icons", cmd.lists)


if __name__ == "__main__":
    unittest.main()
