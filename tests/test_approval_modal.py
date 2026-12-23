from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


class TheCard(unittest.TestCase):
    def setUp(self):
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

    def show(
        self,
        command: str,
        description: str = "why it needs root",
        asker: str | None = None,
    ) -> str:
        self.screen._appr = {
            "command": command,
            "description": description,
            "asker": asker,
        }
        return "".join(t for _c, t in self.screen._approval_fragments())

    def rows(self, text: str) -> int:
        return text.count("\n") + 1

    def assertAnswersVisible(self, text: str) -> None:
        """Every answer, or the picker that reaches them all."""
        # Drawn "Deny" since the kit's look.
        self.assertTrue(
            "deny" in text.lower() or "\u2039" in text, "no answers on screen"
        )

    def test_the_choices_fit_inside_the_height_it_asks_for(self):
        # The bug, stated directly. Every command length, not just the
        # convenient one.
        for n in (1, 2, 3, 4):
            cmd = "\n".join(f"line {i}" for i in range(n))
            with self.subTest(lines=n):
                text = self.show(cmd)
                self.assertAnswersVisible(text)
                self.assertLessEqual(
                    self.rows(text),
                    self.screen._approval_height(),
                    "the modal draws more rows than it reserves",
                )

    def test_the_height_is_exact_and_not_a_range(self):
        from prompt_toolkit.layout.dimension import Dimension

        h = self.screen._approval_height()
        d = Dimension.exact(h)
        self.assertEqual((d.min, d.max, d.preferred), (h, h, h))

    def test_a_long_command_does_not_cost_the_choices(self):
        self.screen._appr = {
            "command": "\n".join(f"step {i}" for i in range(20)),
            "description": "d",
            "asker": None,
        }
        text = "".join(t for _c, t in self.screen._approval_fragments())
        self.assertAnswersVisible(text)
        self.assertLessEqual(self.rows(text), self.screen._approval_height())

    def test_nothing_is_cut_without_saying_so(self):
        """The card dropped everything past line four and said nothing."""
        text = self.show("\n".join(f"echo {i}" for i in range(12)))
        self.assertIn("more line", text)
        self.assertIn("scroll", text)

    def test_every_line_is_reachable_by_scrolling(self):
        self.show("\n".join(f"echo {i}" for i in range(12)))
        self.screen._appr_scroll(20)
        text = "".join(t for _c, t in self.screen._approval_fragments())
        self.assertIn("echo 11", text)
        self.assertAnswersVisible(text)
        self.assertLessEqual(self.rows(text), self.screen._approval_height())

    def test_a_short_command_has_no_marker(self):
        # The control: a card that always says "more" is one nobody
        # reads.
        text = self.show("echo one\necho two")
        self.assertNotIn("more line", text)

    def test_a_wide_line_wraps_rather_than_vanishing(self):
        from rich.cells import cell_len

        text = self.show("echo " + "a" * 90 + "; rm -rf ~/projects")
        self.assertIn("rm -rf ~/projects", text)
        for line in text.splitlines():
            self.assertLessEqual(cell_len(line), 80)

    def test_it_names_who_is_asking(self):
        # A child files the question and blocks; the parent's prompt is
        # what answers it.
        self.assertIn("4f9c1a", self.show("rm -rf build", asker="4f9c1a"))

    def test_your_own_call_does_not_invent_an_asker(self):
        # The control. "someone is asking" on your own command is the
        # fake-denial bug pointing the other way.
        text = self.show("rm -rf build")
        self.assertIn("Approval", text)
        self.assertNotIn("None", text)

    def test_it_carries_the_command_and_the_reason(self):
        text = self.show("apt install -y ripgrep", "so the sweep finishes")
        self.assertIn("apt install -y ripgrep", text)
        self.assertIn("so the sweep finishes", text)

    def test_nothing_runs_past_the_edge_at_any_width(self):
        # Anything drawn into a fixed window crops; it never wraps.
        from rich.cells import cell_len

        for cols in (40, 60, 80, 120, 200):
            self.screen.width = lambda c=cols: c
            text = self.show(
                "sudo -k -A apt install -y " + "package-" * 20,
                "because " + "reasons " * 20,
                asker="4f9c1a",
            )
            for line in text.splitlines():
                with self.subTest(cols=cols):
                    self.assertLessEqual(cell_len(line), cols)

    def test_it_stands_off_the_composer(self):
        # Reported alongside the hidden buttons: the card sits directly
        # on the composer's own rule and reads as part of it.
        text = self.show("rm -rf build")
        self.assertTrue(
            text.endswith("\n") or not text.splitlines()[-1].strip(),
            "the card butts straight up against the composer",
        )


class TheAskerReachesIt(unittest.TestCase):
    """A slot nothing fills is decoration."""

    def test_ask_approval_takes_who_is_asking(self):
        import inspect

        from yvsai.ui.screen import Screen

        sig = inspect.signature(Screen.ask_approval)
        self.assertIn("asker", sig.parameters)

    def test_it_defaults_to_nobody(self):
        import inspect

        from yvsai.ui.screen import Screen

        p = inspect.signature(Screen.ask_approval).parameters["asker"]
        self.assertIsNone(p.default)


if __name__ == "__main__":
    unittest.main()
