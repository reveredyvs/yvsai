"""A fixed window measures cells, and the question card fits the terminal."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.ask import Option, Question  # noqa: E402
from yvsai.ui import theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402

WIDE = "日本語のラベル"  # every glyph two cells


def rows_of(fragments) -> list[str]:
    text = "".join(t for _c, t in fragments)
    return text.split("\n")


class _Screen(unittest.TestCase):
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
        self.screen.width = lambda: 60
        self.screen.height = lambda: 40

    def assertFits(self, fragments, cols):
        for r in rows_of(fragments):
            with self.subTest(row=r):
                self.assertLessEqual(visible_len(r), cols, repr(r))


class TheQuestionCard(_Screen):
    def ask(self, n=3, desc="a short description", question="Which?"):
        self.screen._ask = [
            Question(
                question=question,
                options=[Option(f"{WIDE} {i}", desc) for i in range(n)],
                header=WIDE,
            )
        ]
        self.screen._ask_index = 0

    def test_wide_labels_do_not_run_past_the_frame(self):
        self.ask()
        self.assertFits(self.screen._ask_fragments(), 60)

    def test_a_wide_question_wraps_by_cells(self):
        self.ask(question=" ".join([WIDE] * 12))
        self.assertFits(self.screen._ask_fragments(), 60)
        self.assertLessEqual(
            len(self.screen._wrapped(" ".join([WIDE] * 12), 4)), 4
        )

    def test_the_card_never_claims_more_rows_than_the_terminal_has(self):
        self.screen.height = lambda: 24
        self.ask(n=9, desc="one two three four five six seven eight nine ten")
        h = self.screen._ask_height()
        self.assertLessEqual(h, 24 - 6)
        drawn = len(rows_of(self.screen._ask_fragments())) - 1  # trailing \n
        # The write-in row, the key line where it has room and the
        # floor are windows of their own, inside the height the card
        # claims.
        self.assertEqual(drawn + self.screen._ask_tail_rows(), h)

    def test_a_tall_terminal_keeps_the_descriptions(self):
        self.screen.height = lambda: 60
        self.ask(n=3, desc="kept in view")
        text = "".join(t for _c, t in self.screen._ask_fragments())
        self.assertIn("Kept in view", text)


class TheApprovalCard(_Screen):
    def test_a_wide_command_is_chunked_by_cells(self):
        self.screen._appr = {
            "command": " ".join([WIDE] * 20),
            "description": "",
            "asker": None,
        }
        self.assertFits(self.screen._approval_fragments(), 60)


class TheApprovalCardKeepsItsLetters(_Screen):
    """The choices wrap onto a second row instead, every letter beside its
    answer, the highlighted one with the kit's `❯`."""

    def _open(self, cols):
        self.screen.width = lambda: cols
        self.screen._appr = {"command": "ls", "description": "", "asker": None}
        self.screen._appr_index = len(self.screen.APPR_CHOICES) - 1

    def _rows(self):
        return [r for r in rows_of(self.screen._approval_fragments())]

    def test_every_letter_is_on_the_card_at_sixty(self):
        self._open(60)
        text = "\n".join(self._rows())
        for bit in ("o ", "s ", "a ", "e ", "d "):
            self.assertIn(bit, text)
        for label in (
            "o Once",
            "s This session",
            "a Always, this target",
            "e Always, every call",
            "❯ d Deny",
        ):
            self.assertIn(label, text)
        self.assertNotIn("‹", text)
        self.assertFits(self.screen._approval_fragments(), 60)

    def test_the_choices_take_two_rows_when_they_must(self):
        self._open(60)
        rows = self.screen._appr_choice_rows(56)
        self.assertEqual(len(rows), 2, rows)
        self._open(120)
        self.assertEqual(len(self.screen._appr_choice_rows(116)), 1)

    def test_the_height_counts_the_second_row(self):
        self._open(60)
        drawn = len(self._rows()) - 1  # the spare row of air
        self.assertEqual(drawn, self.screen._approval_height() - 1)


class ThePlanStrip(_Screen):
    def test_a_wide_item_pads_to_the_column(self):
        self.screen._plan = lambda: NS(
            items=[{"text": " ".join([WIDE] * 8), "state": "doing"}]
        )
        self.screen._plan_open = True
        self.assertFits(self.screen._plan_fragments(), 60)


class AChildsCardDoesNotHoldTheRow(_Screen):
    """`waiting` on the live row is about this conversation's own call."""

    def _held_while_asking(self, asker):
        import threading
        import time

        from yvsai.ui import render

        render.hold_live("")
        self.addCleanup(render.hold_live, "")
        th = threading.Thread(
            target=self.screen._ask_approval_locked,
            args=("ls", "", 2.0, asker),
            daemon=True,
        )
        th.start()
        for _ in range(200):
            if self.screen._appr is not None:
                break
            time.sleep(0.01)
        time.sleep(0.05)  # the hold is set just after the card is
        held = render._live_hold
        self.screen._resolve_approval("deny")
        th.join(2.0)
        return held

    def test_this_conversations_call_holds_it(self):
        self.assertEqual(self._held_while_asking(None), "waiting")

    def test_a_childs_request_does_not(self):
        self.assertEqual(self._held_while_asking("code-sweep"), "")


class TheKeysOverlay(_Screen):
    """The seventh fixed window, and the one the cell pass left on `len()`."""

    def wide(self):
        from unittest import mock

        from yvsai.ui import keymap

        extra = keymap.Key(WIDE[:2], WIDE * 2, "session", keymap._ALL)
        self.enterContext(
            mock.patch.object(keymap, "BINDINGS", keymap.BINDINGS + (extra,))
        )

    def chunks(self) -> list[list[str]]:
        """The drawn rows, one list per band of columns."""
        out, cur = [], []
        for r in rows_of(self.screen._help_fragments()):
            if r.strip() and "esc close" not in r:
                cur.append(r)
            elif cur:
                out.append(cur)
                cur = []
        if cur:
            out.append(cur)
        return out

    def test_a_wide_description_does_not_run_past_the_frame(self):
        self.wide()
        self.screen.height = lambda: 80
        for cols in (60, 100):
            self.screen.width = lambda c=cols: c
            with self.subTest(cols=cols):
                self.assertFits(self.screen._help_fragments(), cols)

    def test_the_columns_stay_aligned_under_a_wide_label(self):
        # Every row of a band is its cells padded to one column width,
        # so the rows are one width or the columns do not line up.
        self.wide()
        self.screen.width = lambda: 120
        self.screen.height = lambda: 80
        for band in self.chunks():
            widths = {visible_len(r) for r in band}
            self.assertEqual(len(widths), 1, band)

    def test_the_wide_description_is_drawn_whole(self):
        self.wide()
        self.screen.width = lambda: 120
        self.screen.height = lambda: 80
        text = "".join(t for _c, t in self.screen._help_fragments())
        self.assertIn(WIDE * 2, text)

    def test_the_shipped_overlay_is_one_width_a_band_too(self):
        # The control: the alignment test must hold of the real keymap,
        # or it is measuring the fixture rather than the window.
        self.screen.width = lambda: 120
        self.screen.height = lambda: 80
        bands = self.chunks()
        self.assertTrue(bands)
        for band in bands:
            self.assertEqual(len({visible_len(r) for r in band}), 1, band)


if __name__ == "__main__":
    unittest.main()
