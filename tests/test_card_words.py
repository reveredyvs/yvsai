"""Words on a card are drawn in a colour fitted for words on glass."""

from __future__ import annotations

import io
import re
import tempfile
import unittest
from pathlib import Path

from prompt_toolkit.application.current import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.vt100 import Vt100_Output

from yvsai.core.ask import Option, Question
from yvsai.ui import colourmath as cm
from yvsai.ui import dialog as D
from yvsai.ui import theme
from yvsai.ui.screen import Screen, Transcript

FLOOR = 3.5
DESC = "what this answer does"
HELP = "run the commands hooks.json binds"


def every_theme():
    for skin in theme.SKINS:
        for time in theme.TIMES:
            yield theme.get(skin, time)


class _OnGlass(unittest.TestCase):
    def setUp(self):
        vt = Vt100_Output(
            io.StringIO(), lambda: Size(rows=40, columns=100), term="xterm"
        )
        ctx = create_app_session(output=vt)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.sc = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tempfile.mkdtemp()) / "h"),
            Transcript(),
        )
        self.sc.width = lambda: 100
        self.sc.height = lambda: 40

    def colour_of(self, fragments, words: str) -> str:
        """The foreground the screen's own style gives the fragment that holds
        `words`."""
        for cls, text in fragments:
            if words in text:
                styles = self.sc._styles()
                spec = " ".join(
                    styles.get(c, "")
                    for c in cls.replace("class:", "").split(",")
                )
                hexes = re.findall(r"(?<!bg:)#[0-9A-Fa-f]{6}", spec)
                self.assertTrue(hexes, f"{cls!r} draws {words!r} in no colour")
                return hexes[0]
        raise AssertionError(f"{words!r} is not drawn")

    def assertReads(self, fragments, words: str) -> None:
        for th in every_theme():
            self.sc.theme = th
            fg = self.colour_of(fragments(), words)
            with self.subTest(skin=th.name, time=th.light, words=words):
                self.assertGreaterEqual(
                    cm.contrast(fg, th.status_bg), FLOOR, fg
                )


class TheQuestionCard(_OnGlass):
    def test_an_options_description_reads_on_the_glass(self):
        self.sc._ask = [
            Question(
                question="How should yvsai reach a model?",
                options=[Option("Subscription", DESC), Option("Later", DESC)],
                header="Setup",
            )
        ]
        self.sc._ask_index = 0
        # Drawn as a sentence, with a capital, since the kit's look.
        self.assertReads(self.sc._ask_fragments, DESC.capitalize())


class TheCommandDialog(_OnGlass):
    def open(self, rows):
        self.sc.dialog.open(D.Spec("set", [("main", rows)]))

    def row(self):
        return D.Row(
            "hooks",
            "hooks",
            D.TOGGLE,
            help=HELP,
            get=lambda: True,
            default=True,
            line=lambda v: f"/set hooks {v}",
        )

    def test_the_highlighted_rows_description_reads_on_the_glass(self):
        self.open([self.row()])
        self.assertReads(self.sc.dialog._body, HELP)

    def test_the_filter_count_reads_on_the_glass(self):
        self.open([self.row()])
        self.sc.dialog.filter.text = "hoo"
        self.assertReads(self.sc.dialog._tail, "1 of 1")

    def test_nothing_matches_reads_on_the_glass(self):
        self.open([self.row()])
        self.sc.dialog.filter.text = "zzzz"
        self.assertReads(self.sc.dialog._body, "Nothing matches")


if __name__ == "__main__":
    unittest.main()
