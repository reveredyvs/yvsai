"""What colour this terminal can actually show."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui.colours import Depth, detect  # noqa: E402


class NoColour(unittest.TestCase):
    """NO_COLOR wins over everything. https://no-color.org."""

    def test_no_color_set_to_anything_silences_colour(self):
        # The standard is explicit: presence matters, value does not.
        for value in ("1", "", "0", "false", "yes"):
            with self.subTest(value=value):
                self.assertIs(
                    detect({"NO_COLOR": value, "COLORTERM": "truecolor"}),
                    Depth.NONE,
                )

    def test_a_dumb_terminal_gets_no_colour(self):
        self.assertIs(detect({"TERM": "dumb"}), Depth.NONE)

    def test_an_explicit_flag_silences_it(self):
        # The flag has to win over a capable terminal, or it is
        # decoration.
        self.assertIs(
            detect({"COLORTERM": "truecolor"}, no_color=True), Depth.NONE
        )


class Capability(unittest.TestCase):
    def test_colorterm_truecolor(self):
        self.assertIs(detect({"COLORTERM": "truecolor"}), Depth.TRUE)

    def test_colorterm_24bit(self):
        self.assertIs(detect({"COLORTERM": "24bit"}), Depth.TRUE)

    def test_a_256_colour_term(self):
        self.assertIs(detect({"TERM": "xterm-256color"}), Depth.C256)

    def test_a_plain_term_falls_back_to_sixteen(self):
        # Not to none. Sixteen colours still carry a hierarchy, and
        # this is the floor the skins have to remain legible at.
        self.assertIs(detect({"TERM": "xterm"}), Depth.C16)

    def test_an_empty_environment_falls_back_to_sixteen(self):
        # Assume little rather than nothing: a terminal that reports no
        # TERM at all is far more often a stripped env than a teletype.
        self.assertIs(detect({}), Depth.C16)

    def test_truecolor_wins_over_a_256_term(self):
        # Both are routinely set together; COLORTERM is the more
        # specific.
        self.assertIs(
            detect({"TERM": "xterm-256color", "COLORTERM": "truecolor"}),
            Depth.TRUE,
        )


class RichAndPromptToolkit(unittest.TestCase):
    """Each depth has to name itself to both renderers, or the two disagree and
    the transcript is a different colour from the composer."""

    def test_every_depth_maps_to_a_rich_colour_system(self):
        for d in Depth:
            with self.subTest(depth=d):
                self.assertIn(d.rich, (None, "standard", "256", "truecolor"))

    def test_none_tells_rich_to_emit_nothing(self):
        self.assertIsNone(Depth.NONE.rich)

    def test_every_depth_maps_to_a_prompt_toolkit_depth(self):
        from prompt_toolkit.output import ColorDepth

        for d in Depth:
            with self.subTest(depth=d):
                self.assertIsInstance(d.ptk, ColorDepth)

    def test_the_two_agree_about_true_colour(self):
        from prompt_toolkit.output import ColorDepth

        self.assertEqual(Depth.TRUE.rich, "truecolor")
        self.assertIs(Depth.TRUE.ptk, ColorDepth.TRUE_COLOR)


if __name__ == "__main__":
    unittest.main()


class ItReachesTheRenderers(unittest.TestCase):
    """Detection nobody consults is decoration."""

    def setUp(self):
        import os

        from yvsai.ui import render

        self.prev = {
            k: os.environ.get(k) for k in ("NO_COLOR", "TERM", "COLORTERM")
        }

        def restore():
            for k, v in self.prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            render._console = None

        self.addCleanup(restore)
        render._console = None

    def set_env(self, **kw):
        import os

        for k in ("NO_COLOR", "TERM", "COLORTERM"):
            os.environ.pop(k, None)
        os.environ.update(kw)

    def test_no_color_produces_output_with_no_escape_codes(self):
        # The end-to-end property, asserted on bytes rather than on a
        # config value: a setting that is read and then ignored looks
        # exactly like one that works.
        import io

        from yvsai.ui import render, theme

        self.set_env(NO_COLOR="1", TERM="xterm-256color")
        render._console = None
        buf = io.StringIO()
        c = render.console_for(buf, force_terminal=True)
        c.print(f"[{theme.get('cobalt').accent}]hello[/]")
        self.assertNotIn("\x1b", buf.getvalue())
        self.assertIn("hello", buf.getvalue())

    def test_a_capable_terminal_still_gets_colour(self):
        # The control. Without it the test above passes on a renderer
        # that never emits colour under any circumstances.
        import io

        from yvsai.ui import render, theme

        self.set_env(TERM="xterm-256color", COLORTERM="truecolor")
        render._console = None
        buf = io.StringIO()
        c = render.console_for(buf, force_terminal=True)
        c.print(f"[{theme.get('cobalt').accent}]hello[/]")
        self.assertIn("\x1b", buf.getvalue())

    def test_the_screen_is_told_the_same_depth(self):
        # rich draws the transcript and prompt_toolkit the composer.
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        self.set_env(TERM="xterm-256color", COLORTERM="truecolor")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with create_pipe_input() as pipe:
            with create_app_session(input=pipe, output=DummyOutput()):
                s = Screen(
                    theme.get("fool"),
                    str(Path(tmp.name) / "h"),
                    Transcript(),
                )
                self.assertIs(s.app.color_depth, Depth.TRUE.ptk)


class MeaningSurvivesWithoutColour(unittest.TestCase):
    """Nothing may be legible only because of its hue."""

    def test_the_two_alarm_states_are_distinct_and_visible(self):
        from yvsai.ui import theme

        t = theme.get("fool")
        warm, hot = t.temp_mark(80), t.temp_mark(90)
        self.assertTrue(warm and hot, "an alarm state shows nothing")
        self.assertNotEqual(warm, hot, "warm and throttling look alike")

    def test_a_machine_that_is_fine_says_nothing(self):
        # Absence is the signal. A mark on every reading spends the
        # column the bar has to spare on a non-event, and reads as a
        # typo stuck to the number.
        from yvsai.ui import theme

        t = theme.get("fool")
        self.assertEqual(t.temp_mark(40), "")
        self.assertEqual(t.temp_mark(None), "")

    def test_the_marks_are_shapes_not_letters(self):
        from yvsai.ui import theme

        t = theme.get("fool")
        for c in (80.0, 90.0):
            with self.subTest(c=c):
                self.assertFalse(t.temp_mark(c).strip().isalnum())

    def test_context_pressure_has_a_shape_per_band(self):
        # ⠄ ⠆ ⠖ ⠶ ⠿: readable at a glance, colour-blind safe, and the
        # same under NO_COLOR as in truecolor.
        from yvsai.ui import theme

        marks = [theme.ctx_mark(p) for p in (0, 20, 45, 70, 95)]
        self.assertEqual(len(set(marks)), 5, "two pressures look alike")
        for m in marks:
            self.assertEqual(len(m), 1)

    def test_context_pressure_is_monotonic(self):
        from yvsai.ui import theme

        order = "⠄⠆⠖⠶⠿"
        seen = [order.index(theme.ctx_mark(p)) for p in range(0, 101, 5)]
        self.assertEqual(seen, sorted(seen))


class TheStatusBarUsesTheMarks(unittest.TestCase):
    """Helpers nothing calls are decoration."""

    def bar(self, **kw) -> str:
        from yvsai.core.harness import status_fields

        args = dict(
            model="m",
            ctx_label="32k",
            ctx_pct=10,
            temp_c=None,
            jobs=[],
            yolo=False,
            rag=False,
        )
        args.update(kw)
        return "".join(t for _c, t in status_fields(**args))

    def test_context_pressure_shows_its_phase(self):
        from yvsai.ui import theme

        for pct in (5, 45, 95):
            with self.subTest(pct=pct):
                self.assertIn(theme.ctx_mark(pct), self.bar(ctx_pct=pct))

    def test_a_full_window_and_an_empty_one_differ_without_colour(self):
        self.assertNotEqual(self.bar(ctx_pct=5), self.bar(ctx_pct=95))

    def test_temperature_shows_its_mark(self):
        self.assertIn("▴", self.bar(temp_c=90.0))
        self.assertIn("▵", self.bar(temp_c=80.0))

    def test_a_cool_machine_and_a_throttling_one_differ_without_colour(self):
        cool = self.bar(temp_c=40.0)
        hot = self.bar(temp_c=90.0)
        self.assertNotEqual(cool.replace("40", ""), hot.replace("90", ""))
