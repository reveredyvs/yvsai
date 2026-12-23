"""A settings change is one rail row, and its values are words."""

from __future__ import annotations

import io
import re
import unittest

from yvsai.core.params import ALL
from yvsai.ui import caps, fog, render, setrow, theme
from yvsai.ui.screen import Transcript

T = theme.get("fool", "night")
_SGR = re.compile(r"\x1b\[[0-9;]*m")


def plain(name, old, new, cols, tail=""):
    return setrow.plain(setrow.Set(name, old, new, tail), cols)


class TheGrid(unittest.TestCase):
    def test_the_chosen_shape(self):
        row = plain("think", "high", "low", 100)
        self.assertTrue(row.startswith(f"{fog.GUTTER}⚙ Set     think  "), row)
        self.assertIn("think  high → low", row)
        self.assertEqual(render.visible_len(row), 100)

    def test_the_restart_note_is_the_result_column(self):
        row = plain(
            "ctx", "32,768 tokens", "16,384 tokens", 100, "restart to apply"
        )
        self.assertTrue(row.rstrip().endswith("restart to apply"), row)
        self.assertEqual(render.visible_len(row), 100)
        # The same column a tool's result is drawn in.
        _arg, res_w = fog.fields(100)
        self.assertEqual(row[-res_w:].strip(), "restart to apply")

    def test_it_is_exactly_its_width_at_every_width(self):
        for cols in (40, 60, 80, 100, 120, 200):
            row = plain("sandbox_read", "/opt", "/etc 経路 /srv", cols, "x")
            self.assertEqual(render.visible_len(row), cols, cols)

    def test_the_name_and_the_arrow_survive_a_long_new_value(self):
        new = "openrouter:deepseek/deepseek-v4-pro-preview-2026"
        row = plain("advisor_model", "default", new, 80)
        self.assertIn("advisor_model  default → ", row)
        # An identifier keeps both its ends: the provider and the tail
        # that tells two models of one family apart.
        self.assertIn("openrouter", row)
        self.assertIn("2026", row)
        self.assertIn("…", row)

    def test_three_paths_keep_the_one_added(self):
        row = plain(
            "sandbox_read",
            "/opt/data /srv/www",
            "/opt/data /srv/www /home/sam/work/very-long-folder-name",
            80,
        )
        self.assertIn("sandbox_read  ", row)
        self.assertIn("→", row)
        self.assertIn("folder-name", row)

    def test_a_long_old_value_is_bounded_so_the_new_one_shows(self):
        old = "/a/really/long/path/that/was/there/before /and/another/one"
        row = plain("sandbox_write", old, "/tmp", 100)
        self.assertIn("→ /tmp", row)
        self.assertIn("…", row.split("→")[0])

    def test_a_control_byte_or_an_escape_never_reaches_the_terminal(self):
        row = setrow.Set("x", "a\x1b]0;owned\x07b", "c\nd\te\x1b[31mf")
        for cols in (60, 100):
            for text in (setrow.plain(row, cols), setrow.markup(row, T, cols)):
                self.assertNotIn("\x1b]", text)
                self.assertNotIn("\x07", text)
                self.assertNotIn("\n", text)
                self.assertNotIn("\t", text)
            self.assertNotIn("\x1b[31m", setrow.plain(row, cols))

    def test_markup_is_escaped(self):
        row = setrow.Set("x", "[bold]a[/]", "[/]")
        out = io.StringIO()
        prev = render._sink
        render.set_sink(out)
        self.addCleanup(render.set_sink, prev)
        render.console().print(setrow.markup(row, T, 80))
        self.assertIn("[bold]a[/]", _SGR.sub("", out.getvalue()))

    def test_the_mark_says_it_without_colour(self):
        """NO_COLOR: the gear, the verb and the arrow carry it."""
        from rich.text import Text

        text = Text.from_markup(
            setrow.markup(setrow.Set("a", "on", "off"), T, 80)
        ).plain
        self.assertIn("⚙ Set", text)
        self.assertIn("on → off", text)

    def test_the_gear_has_an_ascii_form(self):
        have = {u: a for u, a in caps.MARKS.values()}
        self.assertIn("⚙", have)
        self.assertEqual(render.visible_len("⚙"), 1)


class TheWords(unittest.TestCase):
    def test_a_switch_is_on_or_off(self):
        self.assertEqual(setrow.word(True), "on")
        self.assertEqual(setrow.word(False), "off")

    def test_a_number_carries_its_unit(self):
        self.assertEqual(setrow.word(32768, "tokens"), "32,768 tokens")
        self.assertEqual(setrow.word(180.0, "s"), "180s")
        self.assertEqual(setrow.word(80, "%"), "80%")
        self.assertEqual(setrow.word(8, "rounds"), "8 rounds")
        self.assertEqual(setrow.word(0.6), "0.6")
        self.assertEqual(setrow.word(1.75), "1.75")

    def test_a_sentinel_is_its_meaning_and_never_a_unit(self):
        self.assertEqual(setrow.word(-1, "tokens", {-1: "no cap"}), "no cap")

    def test_empty_text_is_a_word(self):
        self.assertEqual(setrow.word(""), "empty")
        self.assertEqual(setrow.word(None), "empty")

    def test_the_table_names_the_units_it_has(self):
        """The parameters whose help says what the number counts carry that
        unit, so `/set ctx 16384` says tokens and not a bare figure."""
        self.assertEqual(ALL["ctx"].unit, "tokens")
        self.assertEqual(ALL["max_tokens"].words, {-1: "no cap"})
        self.assertEqual(ALL["compact_at"].unit, "%")
        self.assertEqual(ALL["idle_after"].unit, "s")
        for p in ALL.values():
            if p.type in (int, float) and p.help.startswith("Seconds"):
                self.assertEqual(p.unit, "s", p.name)
            if p.type in (int, float) and p.help.startswith("Percent"):
                self.assertEqual(p.unit, "%", p.name)


class OnTheTranscript(unittest.TestCase):
    def setUp(self):
        self.tr = Transcript()
        prev = (render._sink, render._transcript)
        render.set_sink(self.tr)
        render.set_transcript(self.tr)
        self.cols = 100
        render.set_width_hook(lambda: self.cols)
        self.addCleanup(render.set_width_hook, None)
        self.addCleanup(render.set_transcript, prev[1])
        self.addCleanup(render.set_sink, prev[0])
        self.addCleanup(setattr, render, "_live", render._live)
        self.addCleanup(
            setattr, render, "_after_call", list(render._after_call)
        )

    def rows(self):
        plain = [_SGR.sub("", ln) for ln in self.tr.lines]
        return [ln for ln in plain if "⚙ Set" in ln]

    def test_a_drawn_row_is_one_line_and_redraws_at_a_new_width(self):
        setrow.draw("think", "high", "low", T)
        self.assertEqual(len(self.rows()), 1)
        # Drawn at the band's width, two cells in from the window's.
        self.assertEqual(render.visible_len(self.rows()[0]), render.width())
        self.cols = 70
        self.tr.rebake(70, lambda row, w: render.rebake_row(row, T, w))
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(render.visible_len(self.rows()[0]), 70)

    def test_it_waits_under_a_call_in_flight(self):
        """A switch typed mid-turn runs beside the turn."""
        render.tool_start("Bash", "sleep 1", T)
        setrow.draw("think", "high", "low", T)
        self.assertEqual(self.rows(), [])
        render.tool_block("Bash", "sleep 1", "exit 0", T)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        # Under the call's row, not inside its fold.
        last = [
            i
            for i, ln in enumerate(self.tr.lines)
            if "⚙ Set" in _SGR.sub("", ln)
        ][0]
        self.assertNotIn(last, self.tr.blocks)


if __name__ == "__main__":
    unittest.main()
