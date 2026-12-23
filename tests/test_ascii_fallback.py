"""Every mark has an ASCII form, one cell wide, and the fallback reaches all."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.ui import caps, render, theme  # noqa: E402

T = theme.get("fool")


def _ascii(s: str) -> bool:
    return all(ord(c) < 128 for c in s)


class TheTable(unittest.TestCase):
    def test_every_mark_has_a_one_cell_ascii_form(self):
        for name, (uni, asc) in caps.MARKS.items():
            with self.subTest(mark=name):
                self.assertEqual(len(asc), 1, f"{name}: {asc!r}")
                self.assertTrue(_ascii(asc) and asc.isprintable())
                self.assertFalse(_ascii(uni), f"{name} is already ASCII")
                self.assertEqual(render.visible_len(asc), 1)

    def test_the_marks_this_program_draws_are_all_in_it(self):
        have = {u for u, _a in caps.MARKS.values()}
        for ch in "◍⧫◆✗✓⚠✵⋯⤷⧗⟐❯⛨⌾┆│━─═║⠄⠆⠖⠶⠿▸▪▫◤◥◣◢↑↓→←…·—":
            with self.subTest(glyph=ch):
                self.assertIn(ch, have)

    def test_asciify_is_a_no_op_when_off_and_total_when_on(self):
        text = "┆ ⧫ bash  ls   ✓ 3 lines ⋯"
        caps.set_ascii(False)
        self.addCleanup(caps.set_ascii, False)
        self.assertEqual(caps.asciify(text), text)
        caps.set_ascii(True)
        out = caps.asciify(text)
        self.assertTrue(_ascii(out), out)
        self.assertEqual(len(out), len(text))
        self.assertEqual(caps.asciify("plain ascii"), "plain ascii")


class TheRichSink(unittest.TestCase):
    def setUp(self):
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        self.addCleanup(caps.set_ascii, False)

    def _draw(self):
        render.set_sink(self.buf)
        render.tool_block("bash", "ls", "3 lines", T)
        render.ok("done", T)
        render.warn("careful", T)
        render.error("no", T)
        return self.buf.getvalue()

    def test_marks_reach_the_screen_in_unicode_by_default(self):
        caps.set_ascii(False)
        out = self._draw()
        self.assertFalse(_ascii(out))

    def test_nothing_non_ascii_reaches_the_screen_under_the_fallback(self):
        caps.set_ascii(True)
        render.set_sink(None)  # rebuild the console against the new mode
        out = self._draw()
        bad = sorted({c for c in out if ord(c) >= 128})
        self.assertEqual(bad, [], f"leaked: {bad}")
        self.assertIn("ls", out)

    def test_the_banner_too(self):
        from yvsai.ui import banner

        caps.set_ascii(True)
        render.set_sink(None)
        render.set_sink(self.buf)
        render.set_width_hook(lambda: 120)
        self.addCleanup(render.set_width_hook, None)
        del banner
        render.banner(T, [("model", "m"), ("ctx", "32k")])
        out = self.buf.getvalue()
        bad = sorted({c for c in out if ord(c) >= 128})
        self.assertEqual(bad, [], f"leaked: {bad}")


class ThePromptToolkitOutput(unittest.TestCase):
    def test_the_wrapper_translates_both_write_paths(self):
        from prompt_toolkit.output import DummyOutput

        seen: list[str] = []

        class _Out(DummyOutput):
            def write(self, data):
                seen.append(data)

            def write_raw(self, data):
                seen.append(data)

        caps.set_ascii(True)
        self.addCleanup(caps.set_ascii, False)
        w = caps.mark_output(_Out())
        w.write("┆ ⧫ done")
        w.write_raw("\x1b[0m✗")
        self.assertTrue(all(_ascii(s) for s in seen), seen)
        self.assertEqual(w.get_size(), _Out().get_size())

    def test_a_real_vt100_output_writes_only_ascii_under_the_fallback(self):
        """Against the class the program installs, not a DummyOutput subclass."""
        from prompt_toolkit.data_structures import Size
        from prompt_toolkit.output.vt100 import Vt100_Output

        def draw(on: bool) -> str:
            raw = io.BytesIO()
            stdout = io.TextIOWrapper(raw, encoding="utf-8", newline="")
            caps.set_ascii(on)
            out = caps.mark_output(
                Vt100_Output(
                    stdout,
                    lambda: Size(rows=24, columns=80),
                    term="xterm-256color",
                )
            )
            out.write("┆ ⧫ bash  ls   ✓ 3 lines ⋯")
            out.write_raw("\x1b[0m✗ ⠶")
            out.flush()
            stdout.flush()
            return raw.getvalue().decode("utf-8")

        self.addCleanup(caps.set_ascii, False)
        self.assertFalse(_ascii(draw(False)), "the control did not leak")
        text = draw(True)
        self.assertTrue(_ascii(text), text)
        self.assertIn("bash", text)

    def test_the_screen_writes_ascii_only_under_the_fallback(self):
        """The door is installed whatever the fallback says as the screen is
        built: a skin's icon map is worn after that, and it has to reach this
        screen too."""
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui.screen import Screen, Transcript

        import os

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(caps.set_ascii, False)
        # The Screen probes the environment itself at construction, so
        # the switch is the variable, not the setter.
        had = os.environ.pop("YVSAI_ASCII", None)
        if had is not None:
            self.addCleanup(os.environ.__setitem__, "YVSAI_ASCII", had)

        seen: list[str] = []

        class _Out(DummyOutput):
            def write(self, data):
                seen.append(data)

        for on in (False, True):
            if on:
                os.environ["YVSAI_ASCII"] = "1"
                self.addCleanup(os.environ.pop, "YVSAI_ASCII", None)
            seen.clear()
            with create_pipe_input() as pipe:
                with create_app_session(input=pipe, output=_Out()):
                    s = Screen(T, str(Path(tmp.name) / "h"), Transcript())
                    self.assertIsInstance(s.app.output, caps.MarkOutput)
                    s.app.output.write("┆ ⧫ done ✓")
                    self.assertEqual(_ascii("".join(seen)), on, seen)


if __name__ == "__main__":
    unittest.main()
