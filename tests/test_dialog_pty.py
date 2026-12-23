"""Bare `/set` in the real program, read off the screen."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from pty_screen import HAVE_PYTE, Driver, FeedHandler  # noqa: E402

RIGHT = b"\x1b[C"
ESC = b"\x1b"


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class TheSettingsDialogUnderAPty(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Driver(cols=80, rows=24) as d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("opened", b"/set\r", 8.0, "safety"),
                    ("filtered", b"hooks", 4.0, "1 of"),
                    # A claim of absence on the transcript:
                    # a fixed wait.
                    ("changed", RIGHT, 2.5),
                    ("unsearched", ESC, 1.5, "⌕ Search settings…"),
                    ("closed", ESC, 8.0, "⚙ Set"),
                    ("typing", b"back here", 3.0, "back here"),
                    ("cleared", b"\x15", 0.8),
                    # A view's bare form, through Repl.cmd
                    # and the listing capture, which `/set`
                    # (not a view) skips.
                    ("think", b"/think\r", 8.0, "Smarter"),
                    # An absence: nothing applied by an
                    # arrow.
                    ("think_moved", RIGHT, 1.5),
                    ("think_set", b"\r", 3.0),
                    ("think_again", b"/think\r", 8.0, "Smarter"),
                    ("think_closed", ESC, 1.5),
                ]
            )

    def screen(self, name: str) -> str:
        return "\n".join(self.frames[name])

    def test_bare_set_opens_the_dialog_on_its_tabs(self):
        text = self.screen("opened")
        self.assertIn("┌╴Settings╶", text)
        tabs = next(r for r in self.frames["opened"] if "sampling" in r)
        self.assertIn("safety", tabs)
        self.assertNotIn("┌", tabs)
        self.assertIn("⌕ Search settings…", text)
        self.assertIn("Permission mode", text)

    def test_it_leaves_no_card_for_the_bare_form(self):
        self.assertNotIn("❯ /set", self.screen("opened"))

    def test_typing_filters_across_every_tab(self):
        text = self.screen("filtered")
        self.assertRegex(text, r"⌕ hooks\s+1 of \d+")
        self.assertIn("hooks", text)

    def test_a_step_prints_nothing_and_the_close_draws_its_row(self):
        self.assertNotIn("⚙ Set", self.screen("changed"))
        self.assertNotRegex(self.screen("changed"), r"hooks (on|off) → ")
        self.assertRegex(
            self.screen("closed"), r"⚙ Set\s+hooks\s+(on|off) → (on|off)"
        )

    def test_esc_clears_the_search_first_and_keeps_the_row(self):
        text = self.screen("unsearched")
        self.assertIn("┌╴Settings╶", text)
        self.assertIn("❯ Hooks", text)
        self.assertNotIn("⚙ Set", text)

    def test_esc_closes_it_and_the_composer_has_the_keys(self):
        self.assertNotIn("┌╴Settings╶", self.screen("closed"))
        self.assertIn("❯ back here", self.screen("typing"))

    def test_bare_think_is_the_effort_slider(self):
        text = self.screen("think")
        self.assertIn("┌╴Effort╶", text)
        self.assertRegex(text, r"Faster ─*▲─* Smarter")
        for level in ("none", "minimal", "high", "max"):
            self.assertIn(level, text)
        self.assertIn("Enter to use and save", text)
        self.assertNotIn("❯ /think", text)
        self.assertNotIn("┌╴Effort╶", self.screen("think_closed"))

    def test_an_arrow_moves_the_mark_and_applies_nothing(self):
        before = self.screen("think").count("⚙ Set")
        moved = self.screen("think_moved")
        self.assertIn("┌╴Effort╶", moved)
        self.assertEqual(moved.count("⚙ Set"), before)
        rule = next(r for r in self.frames["think"] if "Smarter" in r)
        after = next(r for r in self.frames["think_moved"] if "Smarter" in r)
        self.assertGreater(after.index("▲"), rule.index("▲"))

    def test_enter_applies_through_think_and_draws_its_row(self):
        text = self.screen("think_set")
        self.assertNotIn("┌╴Effort╶", text)
        self.assertRegex(text, r"⚙ Set\s+think\s+\S+ → \S+")

    def test_nothing_is_too_small(self):
        for name, rows in self.frames.items():
            self.assertNotIn("window too small", "\n".join(rows), name)
            for r in rows:
                self.assertLessEqual(len(r), 80, name)


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class AtSixtyColumns(unittest.TestCase):
    def test_the_dialog_fits_and_crops(self):
        with Driver(cols=60, rows=24) as d:
            frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("opened", b"/set\r", 8.0, "safety"),
                ]
            )
        rows = frames["opened"]
        text = "\n".join(rows)
        self.assertNotIn("window too small", text)
        # From the dialog's own top rule, which carries its tabs, down
        top = next(i for i, r in enumerate(rows) if "safety" in r)
        frame = [
            r
            for r in rows[top:]
            if r.startswith("│") and r.rstrip().endswith("│")
        ]
        self.assertTrue(frame, text)
        for r in frame:
            self.assertEqual(len(r.rstrip()), 60, r)

    def test_the_effort_slider_fits_and_shortens(self):
        with Driver(cols=60, rows=24) as d:
            frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("think", b"/think\r", 8.0, "Smarter"),
                ]
            )
        rows = frames["think"]
        text = "\n".join(rows)
        self.assertNotIn("window too small", text)
        self.assertIn("┌╴Effort╶", text)
        rule = next(r for r in rows if "Smarter" in r)
        self.assertIn("▲", rule)
        self.assertIn("med", text)
        for r in rows:
            self.assertLessEqual(len(r.rstrip()), 60, r)


class _Models(FeedHandler):
    """The feed stub with a model list: two of one family and one of another,
    so `/model` has a family heading to draw."""

    IDS = ("stub-opus-2", "stub-opus-1", "stub-haiku-1")

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/").endswith("/models"):
            body = json.dumps(
                {"data": [{"id": m, "object": "model"} for m in self.IDS]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


class _OnARealScreen:
    COLS = 80

    @classmethod
    def setUpClass(cls):
        with Driver(cols=cls.COLS, rows=30, handler=_Models) as d:
            cls.frames = d.run(
                [
                    ("provider", b"/provider use stub\r", 3.0),
                    ("refreshed", b"/provider refresh\r", 4.0),
                    ("opened", b"/set\r", 8.0, "safety"),
                    ("found", b"sandbox", 3.0, "1 of"),
                    ("values", b"\r", 3.0, "workspace"),
                    ("back", ESC, 2.0, "Sandbox"),
                    ("unsearched", ESC, 1.5, "Search"),
                    ("closed", ESC, 3.0),
                    ("model", b"/model\r", 8.0, "stub-opus-2"),
                    ("model_closed", ESC, 3.0),
                ]
            )

    def screen(self, name: str) -> str:
        return "\n".join(self.frames[name])

    def test_set_says_its_rows_in_words(self):
        text = self.screen("opened")
        self.assertIn("┌╴Settings╶", text)
        self.assertIn("Permission mode", text)
        self.assertNotIn("permission_mode", text)
        self.assertRegex(text, r"↑/↓ to (navigate|move)")

    def test_enter_opens_the_values_with_the_current_checked(self):
        text = self.screen("values")
        for v in ("off", "workspace", "readonly"):
            self.assertIn(v, text)
        # The transcript above carries its own ✓ ("✓ using stub"): the
        # check that matters is inside the frame.
        line = next(
            r for r in self.frames["values"] if r.startswith("│") and "✓" in r
        )
        self.assertIn("off", line)

    def test_esc_comes_back_to_the_row(self):
        text = self.screen("back")
        self.assertIn("┌╴Settings╶", text)
        self.assertIn("❯ Sandbox", text)

    def test_esc_closes_it(self):
        self.assertNotIn("┌╴Settings╶", self.screen("closed"))

    def test_model_groups_and_checks_the_one_in_use(self):
        text = self.screen("model")
        self.assertIn("┌╴Model╶", text)
        self.assertIn("Opus", text)
        self.assertIn("✓", text)
        self.assertNotIn("┌╴Model╶", self.screen("model_closed"))

    def test_nothing_is_too_small_or_too_wide(self):
        for name, rows in self.frames.items():
            self.assertNotIn("window too small", "\n".join(rows), name)
            for r in rows:
                self.assertLessEqual(len(r.rstrip()), self.COLS, name)


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class OnARealScreenAt80(_OnARealScreen, unittest.TestCase):
    COLS = 80


@unittest.skipUnless(HAVE_PYTE, "pyte is a dev dependency")
class OnARealScreenAt120(_OnARealScreen, unittest.TestCase):
    COLS = 120


if __name__ == "__main__":
    unittest.main()
