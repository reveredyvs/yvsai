"""Switching skin restyles; it does not redraw."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402

from yvsai import commands  # noqa: E402
from yvsai.ui import render, theme  # noqa: E402


class FakeApp:
    def __init__(self):
        self.theme = theme.get("fool")
        self.settings = {}
        self.restyled = []
        self.repainted = []

    @property
    def t(self):
        return self.theme

    def restyle(self):
        self.restyled.append(self.theme.name)

    def repaint_banner(self):
        # The emblem is transcript text and holds baked ANSI, so
        # restyle() cannot reach it.
        self.repainted.append(self.theme.name)
        return True


class SwitchingSkin(unittest.TestCase):
    def setUp(self):
        commands.load()
        self.app = FakeApp()
        self._prev = render.console()
        self.addCleanup(setattr, render, "_console", self._prev)
        import yvsai.store.settings as store

        self._save = store.save_settings
        store.save_settings = lambda *a, **k: None
        self.addCleanup(setattr, store, "save_settings", self._save)

    def run_skin(self, arg: str) -> str:
        buf = io.StringIO()
        render._console = Console(file=buf, width=100, force_terminal=False)
        commands.get("skin").handler(self.app, arg)
        return buf.getvalue()

    def test_it_applies_the_skin(self):
        self.run_skin("mist")
        self.assertEqual(self.app.theme.name, "mist")
        self.assertEqual(self.app.restyled, ["mist"])

    def test_it_does_not_reprint_the_banner(self):
        # The sigil is braille; the wordmark is box drawing. Neither
        # belongs in the middle of a conversation because a colour
        # changed.
        out = self.run_skin("mist")
        self.assertNotIn("█", out)
        for ch in out:
            self.assertFalse(
                0x2800 <= ord(ch) <= 0x28FF, "the sigil was reprinted"
            )

    def test_it_confirms_in_one_line(self):
        # Silence would be worse: a command that appears to do nothing
        # gets typed twice.
        out = self.run_skin("gaslight").strip()
        self.assertTrue(out)
        self.assertEqual(len(out.splitlines()), 1)

    def test_the_confirmation_names_the_skin(self):
        self.assertIn("gaslight", self.run_skin("gaslight"))

    def test_an_unknown_name_still_lists_them(self):
        # The control: the listing branch is what makes the command
        # discoverable, and it must survive this change.
        out = self.run_skin("")
        for n in theme.SKINS:
            self.assertIn(n, out)

    def test_listing_does_not_restyle_anything(self):
        self.run_skin("")
        self.assertEqual(self.app.restyled, [])


if __name__ == "__main__":
    unittest.main()


class TheBannerFollowsTheSkin(unittest.TestCase):
    """restyle() cannot reach the emblem, so cmd_skin has to ask."""

    def setUp(self):
        commands.load()
        self.app = FakeApp()
        self._prev = render.console()
        self.addCleanup(setattr, render, "_console", self._prev)
        import yvsai.store.settings as store

        self._save = store.save_settings
        store.save_settings = lambda *a, **k: None
        self.addCleanup(setattr, store, "save_settings", self._save)

    def _skin(self, arg):
        buf = io.StringIO()
        render._console = Console(file=buf, width=100, force_terminal=False)
        commands.get("skin").handler(self.app, arg)
        return buf.getvalue()

    def test_switching_repaints_it(self):
        self._skin("verdigris")
        self.assertEqual(self.app.repainted, ["verdigris"])

    def test_listing_does_not(self):
        # The control. Asking what the skins ARE changes nothing, and a
        # repaint on the list path would rewrite the emblem for a
        # question.
        self._skin("")
        self.assertEqual(self.app.repainted, [])

    def test_an_unknown_name_does_not(self):
        self._skin("not-a-skin")
        self.assertEqual(self.app.repainted, [])
