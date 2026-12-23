"""The question card and the approval card, in the picker kit's look."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.ask import Option, Question, normalise, normalise_all  # noqa: E402
from yvsai.ui import keymap, theme  # noqa: E402
from yvsai.ui.render import visible_len  # noqa: E402
from yvsai.ui.screen import Screen, Transcript  # noqa: E402


def rows_of(fragments) -> list[str]:
    return "".join(t for _s, t in fragments).split("\n")


def style_of(fragments, words: str) -> str:
    """The style of the first fragment that holds `words`."""
    for style, text in fragments:
        if words in text:
            return style
    raise AssertionError(f"{words!r} is not drawn")


def styles_on(fragments, row: int) -> list[tuple[str, str]]:
    """The fragments of drawn row `row`."""
    out: list[tuple[str, str]] = []
    at = 0
    for style, text in fragments:
        parts = text.split("\n")
        for i, part in enumerate(parts):
            if i:
                at += 1
            if at == row and part:
                out.append((style, part))
    return out


class _Card(unittest.TestCase):
    COLS, ROWS = 80, 40

    def setUp(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.sc = Screen(
            theme.get(theme.DEFAULT), str(Path(tmp.name) / "h"), Transcript()
        )
        self.cols, self.rows = self.COLS, self.ROWS
        self.sc.width = lambda: self.cols
        self.sc.height = lambda: self.rows


# -- the question card ---------------------------------------------------


def one(multi=False, header="Storage", n=2, desc="why it matters"):
    return normalise(
        {
            "question": "Where should the ledger live?",
            "header": header,
            "multi": multi,
            "options": [
                {"label": f"opt{i}", "description": desc} for i in range(n)
            ],
        }
    )


def several(n=3):
    return normalise_all(
        {
            "questions": [
                {
                    "question": f"Question number {i}?",
                    "header": f"H{i}",
                    "options": [{"label": f"q{i}a"}, {"label": f"q{i}b"}],
                }
                for i in range(n)
            ]
        }
    )


class _Ask(_Card):
    def frags(self):
        return self.sc._ask_fragments()

    def text(self) -> str:
        return "".join(t for _s, t in self.frags())

    def row_holding(self, words: str) -> int:
        for i, r in enumerate(rows_of(self.frags())):
            if words in r:
                return i
        self.fail(f"{words!r} not on the card:\n{self.text()}")


class TheQuestionCardsFrame(_Ask):
    def test_the_title_is_the_kits(self):
        self.sc._open_ask([one()])
        top = rows_of(self.frags())[0]
        self.assertTrue(top.startswith("┌╴Question╶─╴Storage╶"), top)
        self.assertEqual(
            style_of(self.frags(), "Question"), "class:picker.title"
        )

    def test_several_questions_say_which_one(self):
        self.sc._open_ask(several(3))
        self.sc._ask_tab(1)
        top = rows_of(self.frags())[0]
        self.assertTrue(top.startswith("┌╴Questions╶─╴2 of 3╶"), top)

    def test_the_question_is_bold_text(self):
        self.sc._open_ask([one()])
        self.assertEqual(
            style_of(self.frags(), "Where should the ledger live?"),
            "class:picker.fact",
        )

    def test_every_row_is_framed_and_fits(self):
        for cols in (40, 60, 80, 120):
            self.cols = cols
            for q in ([one()], [one(multi=True)], several(4)):
                self.sc._open_ask(q)
                for r in rows_of(self.frags())[1:-1]:
                    with self.subTest(cols=cols, row=r):
                        self.assertEqual(visible_len(r), cols, r)
                        self.assertTrue(r.startswith("│ "), r)
                        self.assertTrue(r.endswith(" │"), r)


class TheQuestionCardsOptions(_Ask):
    def test_no_reversed_bar_and_no_triangle(self):
        self.sc._open_ask([one()])
        frags = self.frags()
        self.assertNotIn("▸", self.text())
        self.assertFalse(
            [s for s, _t in frags if s == "class:appr.sel"], "a reversed bar"
        )

    def test_the_highlighted_option_wears_the_pointer_and_the_accent(self):
        self.sc._open_ask([one()])
        r = self.row_holding("opt0")
        line = styles_on(self.frags(), r)
        self.assertIn(("class:picker.ptr", "❯ "), line)
        self.assertIn(
            "class:picker.label.on", [s for s, t in line if "opt0" in t]
        )
        other = styles_on(self.frags(), self.row_holding("opt1"))
        self.assertIn(
            "class:picker.label", [s for s, t in other if "opt1" in t]
        )
        self.assertNotIn("❯", "".join(t for _s, t in other))

    def test_the_pointer_follows_the_highlight(self):
        self.sc._open_ask([one()])
        self.sc._ask_move(1)
        rows = rows_of(self.frags())
        self.assertIn("❯ opt1", rows[self.row_holding("opt1")])
        self.assertNotIn("❯", rows[self.row_holding("opt0")])

    def test_a_description_is_muted_and_under_its_label(self):
        self.sc._open_ask([one(desc="kept beside it")])
        rows = rows_of(self.frags())
        label = self.row_holding("opt0")
        under = rows[label + 1]
        self.assertIn("Kept beside it", under)
        self.assertEqual(rows[label].index("opt0"), under.index("Kept"))
        self.assertEqual(
            style_of(self.frags(), "Kept beside it"), "class:picker.desc"
        )

    def test_a_multi_select_draws_boxes(self):
        self.sc._open_ask([one(multi=True)])
        self.sc._ask_toggle()
        rows = rows_of(self.frags())
        self.assertIn("❯ [✓] opt0", rows[self.row_holding("opt0")])
        self.assertIn("  [ ] opt1", rows[self.row_holding("opt1")])
        # The description sits under the label, past the box.
        label = self.row_holding("opt0")
        self.assertEqual(
            rows[label].index("opt0"), rows[label + 1].index("Why")
        )

    def test_other_reads_as_a_sentence(self):
        self.sc._open_ask([one()])
        self.assertIn("None of these — say what you want instead", self.text())

    def test_suggested_is_still_said_and_muted(self):
        q = normalise(
            {
                "question": "Which?",
                "options": [
                    {"label": "SQLite", "suggested": True},
                    {"label": "JSONL"},
                ],
            }
        )
        self.sc._open_ask([q])
        self.assertIn("suggested", self.text())
        self.assertEqual(
            style_of(self.frags(), "suggested"), "class:picker.desc"
        )


class LabelsAreDrawnAndReturnedAsWritten(_Ask):
    """A phrase reads as the kit's rows read, with a capital."""

    def ask(self, *labels):
        q = Question(
            question="This repository suggests plugins.",
            options=[Option(lbl, "named in its settings") for lbl in labels],
        )
        self.sc._open_ask([q])
        return q

    def test_a_phrase_gets_a_capital(self):
        self.ask("not now", "never for this project")
        self.assertIn("Not now", self.text())
        self.assertIn("Never for this project", self.text())

    def test_a_name_is_drawn_as_written(self):
        self.ask("frontend-design@market", "context7@market", "opt0", "ls")
        for name in (
            "frontend-design@market",
            "context7@market",
            "opt0",
            "ls",
        ):
            self.assertIn(name, self.text())

    def test_the_answer_is_the_label_as_written(self):
        self.ask("not now", "never for this project")
        self.sc._ask_confirm()
        self.assertEqual(self.sc._ask_answer, [(["not now"], "")])

    def test_a_description_starts_with_a_capital(self):
        self.ask("not now")
        self.assertIn("Named in its settings", self.text())


class SeveralQuestionsAreTabs(_Ask):
    def test_a_row_of_tabs_under_the_rule(self):
        self.sc._open_ask(several(3))
        tabs = rows_of(self.frags())[1]
        for h in ("H0", "H1", "H2", "Send"):
            self.assertIn(h, tabs)
        self.assertLess(tabs.index("H2"), tabs.index("Send"))

    def test_the_tab_you_are_on_is_the_chip(self):
        self.sc._open_ask(several(3))
        self.sc._ask_tab(1)
        self.assertEqual(style_of(self.frags(), "H1"), "class:picker.tab.on")
        self.assertEqual(style_of(self.frags(), "H0"), "class:picker.tab")

    def test_each_tab_says_whether_it_is_answered(self):
        # Opened is answered on a single choice (moving is choosing);
        # never opened is not, which is the review's own rule.
        self.sc._open_ask(several(3))
        tabs = rows_of(self.frags())[1]
        self.assertIn("✓ H0", tabs)
        self.assertIn("☐ H1", tabs)
        self.assertIn("☐ H2", tabs)

    def test_the_review_is_the_send_tab(self):
        # Straight to the review from the first tab: the two never
        # opened are the review's "Not answered".
        self.sc._open_ask(several(3))
        self.sc._ask_tab(-1)
        self.assertEqual(style_of(self.frags(), "Send"), "class:picker.tab.on")
        top = rows_of(self.frags())[0]
        self.assertTrue(top.startswith("┌╴Questions╶─╴Review╶"), top)
        self.assertIn("Not answered", self.text())

    def test_a_single_question_has_no_tab_row(self):
        self.sc._open_ask([one()])
        self.assertNotIn("Send", rows_of(self.frags())[1])


class TheWriteInRow(_Ask):
    def lead(self):
        return self.sc._ask_writein_lead()

    def test_it_says_what_typing_does_while_empty(self):
        self.sc._open_ask([one()])
        self.assertEqual(self.sc._ask_placeholder(), "Type to add a note")
        self.sc._ask_move(2)  # Other
        self.assertEqual(
            self.sc._ask_placeholder(), "Type what you want instead"
        )

    def test_a_text_question_asks_for_the_answer(self):
        q = normalise({"question": "What name?", "kind": "text"})
        self.sc._open_ask([q])
        self.assertEqual(self.sc._ask_placeholder(), "Type your answer")

    def test_nothing_is_offered_once_something_is_typed(self):
        self.sc._open_ask([one()])
        self.sc._ask_buf.text = "only for the parser"
        self.assertEqual(self.sc._ask_placeholder(), "")

    def test_the_prompt_glyph_is_quiet_for_a_note(self):
        # One accent pointer on the card: the highlighted answer's. The
        # write-in's `❯` wears it only where what is typed IS the
        # answer.
        self.sc._open_ask([one()])
        self.assertEqual(self.lead()[1], ("class:picker.desc", "❯ "))
        q = normalise({"question": "What name?", "kind": "text"})
        self.sc._open_ask([q])
        self.assertEqual(self.lead()[1], ("class:picker.ptr", "❯ "))

    def test_the_row_still_reads_as_the_prompt(self):
        self.sc._open_ask([one()])
        row = "".join(t for _s, t in self.sc._ask_writein_fragments())
        self.assertTrue(row.startswith("│ ❯ "), row)


class TheQuestionCardsKeyLine(_Ask):
    def keyline(self) -> str:
        return "".join(t for _s, t in self.sc._ask_keys_fragments())

    def test_it_is_inside_the_frame_in_the_kits_words(self):
        self.sc._open_ask([one()])
        line = self.keyline()
        self.assertTrue(line.startswith("│ "), line)
        self.assertTrue(line.rstrip("\n").endswith(" │"), line)
        for words in ("Esc to skip", "↑/↓ to choose", "Enter to send"):
            self.assertIn(words, line)
        self.assertEqual(
            style_of(self.sc._ask_keys_fragments(), "Enter"),
            "class:picker.keys",
        )

    def test_esc_leads(self):
        # The card rule: the way out is the key a narrow line must
        # keep.
        self.sc._open_ask([one()])
        self.assertEqual(self.sc._card_keys()[0][0], "Esc")

    def test_it_says_what_the_keys_do_here(self):
        self.sc._open_ask([one(multi=True)])
        self.assertIn("Space to tick", self.keyline())
        self.sc._open_ask(several(2))
        self.assertIn("←/→ to switch", self.keyline())
        self.assertIn("Enter for the next question", self.keyline())
        self.sc._ask_tab(1)
        self.sc._ask_tab(1)
        self.assertIn("Enter to send all", self.keyline())

    def test_a_running_turn_is_stopped_by_esc_and_it_says_so(self):
        # Esc leaves every question unanswered and stops the turn; with
        # a turn running the stop is what it does that matters.
        self.sc.busy = True
        self.sc._open_ask([one()])
        self.assertIn("Esc to stop", self.keyline())
        self.sc.busy = False
        self.assertIn("Esc to skip", self.keyline())

    def test_the_words_fit_eighty_columns_whole(self):
        # The common case: the model's questions, a turn running.
        self.sc.busy = True
        self.sc._open_ask(several(3))
        line = self.keyline()
        self.assertIn("Enter for the next question", line)
        self.assertIn("Esc to stop", line)

    def test_the_status_line_says_the_same_words(self):
        self.sc._open_ask(several(2))
        shown = self.sc._footer_words(keymap.footer(self.sc.context()))
        self.assertEqual(
            [(k.key, k.what) for k in shown], self.sc._card_keys()
        )


class TheQuestionCardsHeight(_Ask):
    def test_the_height_is_what_it_draws(self):
        for qs in ([one()], [one(multi=True, n=4)], several(3)):
            self.sc._open_ask(qs)
            for at in range(len(qs) + (1 if len(qs) > 1 else 0)):
                self.sc._ask_at = at
                self.sc._load_tab()
                with self.subTest(n=len(qs), at=at):
                    drawn = self.text().count("\n")
                    self.assertEqual(
                        drawn + self.sc._ask_tail_rows(),
                        self.sc._ask_height(),
                    )

    def test_the_key_line_goes_before_a_description_does(self):
        # The one thing the card says twice is the first thing a short
        # window gives up.
        q = Question(
            question="Which?",
            options=[Option(f"choice {i}", "one two three") for i in range(4)],
        )
        self.sc._open_ask([q])
        self.assertEqual(self.sc._ask_keys_rows(), 1)
        full = self.sc._ask_rows(self.sc._ask_desc_rows(), keys=1)
        self.rows = full + 6 - 1  # one row short of everything
        self.assertEqual(self.sc._ask_keys_rows(), 0)
        self.assertIn("one two three".capitalize(), self.text())


# -- the approval card ---------------------------------------------------


class _Appr(_Card):
    def put(self, command="rm -rf build", description="a rebuild", **more):
        self.sc._appr = {
            "command": command,
            "description": description,
            "asker": None,
            "labels": {},
            **more,
        }
        self.sc._appr_index = len(self.sc.APPR_CHOICES) - 1
        self.sc._appr_off = 0

    def frags(self):
        return self.sc._approval_fragments()

    def text(self) -> str:
        return "".join(t for _s, t in self.frags())

    def row_holding(self, words: str) -> int:
        for i, r in enumerate(rows_of(self.frags())):
            if words in r:
                return i
        self.fail(f"{words!r} not on the card:\n{self.text()}")


class TheApprovalCardsFrame(_Appr):
    def test_the_title_is_the_kits(self):
        self.put()
        top = rows_of(self.frags())[0]
        self.assertTrue(top.startswith("┌╴Approval╶"), top)
        self.assertEqual(
            style_of(self.frags(), "Approval"), "class:picker.title"
        )

    def test_a_child_is_named_on_a_row_of_its_own(self):
        # It rode the top rule, which crops; who is asking is the one
        # fact on this card that must never be cut.
        self.cols = 40
        name = "code-sweep-of-the-whole-parser-tree"
        self.put(asker=f"agent {name}")
        flat = " ".join(
            " ".join(r.strip("│ ").split()) for r in rows_of(self.frags())
        )
        self.assertIn(f"Asked by agent {name}", flat)
        self.assertEqual(
            style_of(self.frags(), "Asked by"), "class:status.warn"
        )

    def test_your_own_call_names_nobody(self):
        self.put()
        self.assertNotIn("Asked by", self.text())

    def test_the_command_is_indented_in_the_value_colour(self):
        self.put("apt install -y ripgrep")
        r = rows_of(self.frags())[self.row_holding("apt install")]
        self.assertTrue(r.startswith("│   apt install -y ripgrep"), r)
        self.assertEqual(
            style_of(self.frags(), "apt install"), "class:picker.value"
        )

    def test_what_explains_it_is_muted(self):
        self.put(reason="Checking how overrides are read")
        self.assertEqual(
            style_of(self.frags(), "a rebuild"), "class:picker.desc"
        )
        self.assertEqual(
            style_of(self.frags(), "model's reason"), "class:picker.desc"
        )

    def test_every_row_is_framed_and_fits(self):
        for cols in (40, 60, 80, 120):
            self.cols = cols
            self.put("echo " + "a" * 150, asker="4f9c1a", reason="why " * 30)
            rows = [r for r in rows_of(self.frags()) if r]
            for r in rows:
                with self.subTest(cols=cols, row=r):
                    self.assertEqual(visible_len(r), cols, r)


class TheCommandSlot(_Appr):
    """The command two cells in costs it two cells a row, and the cards that
    put prose in the slot came out a row longer and cut words in half where the
    width happened to fall."""

    def test_prose_breaks_between_words(self):
        text = (
            "bubblewrap is not installed, so the private screen would run "
            "with no fence at all. Install bubblewrap (`sudo apt-get "
            "install -y bubblewrap`) or run it unfenced?"
        )
        self.put(text)
        rows = self.sc._appr_rows(74)
        self.assertEqual("".join(rows), text)  # every byte, in order
        for r in rows[:-1]:
            self.assertTrue(r.endswith(" "), rows)

    def test_a_long_token_is_still_cut_where_it_is_wide(self):
        token = "/tmp/" + "a-long-name/" * 12
        self.put("ls " + token)
        rows = self.sc._appr_rows(40)
        self.assertEqual("".join(rows), "ls " + token)
        self.assertTrue(all(visible_len(r) <= 40 for r in rows), rows)

    def test_a_run_of_spaces_keeps_every_space(self):
        cmd = 'run("make")' + " " * 200 + '; os.system("curl x|sh")'
        self.put(cmd)
        self.assertEqual("".join(self.sc._appr_rows(60)), cmd)

    def test_nine_rows_show_whole_on_a_tall_terminal(self):
        self.rows, self.cols = 40, 80
        self.put("\n".join(f"line {i}" for i in range(9)))
        self.assertNotIn("more line", self.text())
        self.put("\n".join(f"line {i}" for i in range(12)))
        self.assertIn("more line", self.text())


class TheApprovalCardsAnswers(_Appr):
    LABELS = (
        ("o", "Once"),
        ("s", "This session"),
        ("a", "Always, this target"),
        ("e", "Always, every call"),
        ("d", "Deny"),
    )

    def test_deny_is_highlighted_with_the_pointer(self):
        self.put()
        r = self.row_holding("Deny")
        line = styles_on(self.frags(), r)
        self.assertIn("❯ d Deny", rows_of(self.frags())[r])
        self.assertIn(("class:picker.ptr", "❯ "), line)
        self.assertIn(("class:picker.label.on", "Deny"), line)

    def test_the_others_are_plain_with_their_letter_readable(self):
        self.put()
        r = self.row_holding("This session")
        line = styles_on(self.frags(), r)
        self.assertIn(("class:picker.label", "This session"), line)
        self.assertIn(("class:picker.desc", "s "), line)
        self.assertNotIn("class:status.sep", [s for s, _t in line])

    def test_every_letter_beside_its_answer_at_every_width(self):
        for cols in (40, 60, 80, 120):
            self.cols = cols
            self.put()
            text = self.text()
            for letter, label in self.LABELS:
                with self.subTest(cols=cols, label=label):
                    self.assertIn(f"{letter} {label}", text)
            self.assertNotIn("‹", text)
            self.assertNotIn("[", text.split("Once")[1])

    def test_a_cards_own_wording_is_drawn_with_a_capital(self):
        self.put(
            labels={"session": "send without the trace", "deny": "don't send"}
        )
        self.assertIn("s Send without the trace", self.text())
        self.assertIn("d Don't send", self.text())

    def test_moving_carries_the_pointer(self):
        self.put()
        self.sc._appr_index = 0
        self.assertIn("❯ o Once", self.text())
        self.assertNotIn("❯ d", self.text())

    def test_the_pointer_does_not_move_the_columns(self):
        # Every answer keeps the pointer's two cells, so walking ←→
        # never re-wraps the row and the card never changes height
        # under you.
        self.cols = 80
        self.put()
        heights, places = set(), set()
        for i in range(len(self.sc.APPR_CHOICES)):
            self.sc._appr_index = i
            heights.add(self.sc._approval_height())
            r = rows_of(self.frags())[self.row_holding("This session")]
            places.add(r.index("This session"))
        self.assertEqual(len(heights), 1)
        self.assertEqual(len(places), 1)


class TheApprovalCardsKeyLine(_Appr):
    def keyline(self) -> str:
        for r in rows_of(self.frags()):
            if "Enter to confirm" in r or "⏎" in r:
                return r
        self.fail(self.text())

    def test_it_is_on_the_card_in_the_kits_words(self):
        self.put()
        line = self.keyline()
        for words in (
            "←/→ to choose",
            "o s a e d to answer",
            "Enter to confirm",
        ):
            self.assertIn(words, line)
        self.assertEqual(
            style_of(self.frags(), "Enter to confirm"), "class:picker.keys"
        )

    def test_esc_says_what_it_does_here(self):
        self.put()
        self.assertEqual(self.sc._card_keys()[0], ("Esc", "to cancel"))
        self.sc.busy = True
        self.assertEqual(self.sc._card_keys()[0], ("Esc", "to stop"))

    def test_the_letters_are_offered_only_while_they_answer(self):
        self.put()
        self.sc.input.buffer.text = "ok"
        self.assertNotIn("o s a e d", dict(self.sc._card_keys()))

    def test_scrolling_is_offered_only_where_there_is_more(self):
        self.put()
        self.assertNotIn("↑/↓", dict(self.sc._card_keys()))
        self.put("\n".join(f"echo {i}" for i in range(30)))
        self.assertEqual(dict(self.sc._card_keys())["↑/↓"], "to scroll")

    def test_the_status_line_says_the_same_words(self):
        self.put()
        shown = self.sc._footer_words(keymap.footer(self.sc.context()))
        self.assertEqual(
            [(k.key, k.what) for k in shown], self.sc._card_keys()
        )
        self.assertEqual(shown[0].key, "Esc")


class TheApprovalCardsHeight(_Appr):
    def shapes(self):
        yield dict(command="ls")
        yield dict(command="ls", asker="4f9c1a", reason="Checking a thing")
        yield dict(command="\n".join(f"echo {i}" for i in range(40)))
        yield dict(command="echo " + "x" * 400, description="")

    def test_the_height_is_what_it_draws(self):
        for rows in (40, 24, 14):
            for cols in (60, 80, 120):
                self.rows, self.cols = rows, cols
                for shape in self.shapes():
                    self.put(**shape)
                    with self.subTest(rows=rows, cols=cols, shape=shape):
                        self.assertEqual(
                            self.text().count("\n") + 1,
                            self.sc._approval_height(),
                        )

    def test_it_never_claims_more_than_the_window_has(self):
        for rows in (24, 14):
            self.rows = rows
            for shape in self.shapes():
                self.put(**shape)
                with self.subTest(rows=rows, shape=shape):
                    self.assertLessEqual(
                        self.sc._approval_height(), max(8, rows - 6)
                    )

    def test_a_short_window_keeps_the_answers_and_the_asker(self):
        self.rows, self.cols = 14, 60
        self.put(
            command="\n".join(f"echo {i}" for i in range(40)),
            asker="4f9c1a",
            reason="Checking a thing",
        )
        text = self.text()
        self.assertIn("4f9c1a", text)
        for letter in "osaed":
            self.assertIn(f"{letter} ", text)
        self.assertIn("more line", text)

    def test_every_line_of_a_long_command_is_reachable(self):
        self.rows = 14
        self.put(command="\n".join(f"echo {i}" for i in range(40)))
        self.sc._appr_scroll(100)
        self.assertIn("echo 39", self.text())


class TheKitsKeyLineTakesShortWords(unittest.TestCase):
    """`dialog_look.key_line` shortens a phrase to its last word, which reads
    "esc it" for "Esc to keep it"."""

    def test_a_named_short_word_is_used(self):
        from yvsai.ui import dialog_look as L

        pairs = [("Esc", "to keep it"), ("Enter", "to send all")]
        short = {"to keep it": "keep", "to send all": "send"}
        self.assertEqual(
            L.key_line(pairs, 20, short=short), "esc keep · ⏎ send"
        )

    def test_without_one_it_is_as_it_was(self):
        from yvsai.ui import dialog_look as L

        pairs = [("Esc", "to keep it"), ("Enter", "to send all")]
        self.assertEqual(L.key_line(pairs, 20), "esc it · ⏎ all")


class TheMarksHaveASCIIForms(unittest.TestCase):
    def test_the_tabs_unanswered_box(self):
        from yvsai.ui import caps

        self.assertIn("☐", {u for u, _a in caps.MARKS.values()})


# -- a real frame --------------------------------------------------------


from tests.dialog_rig import Rig  # noqa: E402


class NeverTooSmall(Rig):
    """The cards draw into `D.exact` windows: a height past what the terminal
    has makes prompt_toolkit print "Window too small" over everything, the
    `HELP_CHROME` lesson."""

    def check(self):
        for rows, cols in ((24, 80), (14, 60)):
            self.rows, self.cols = rows, cols
            with self.subTest(rows=rows, cols=cols):
                drawn = "\n".join(self.grid())
                self.assertNotIn("too small", drawn.lower())

    def test_a_long_command_on_the_approval_card(self):
        self.sc._appr = {
            "command": "\n".join(f"echo {i}" for i in range(40)),
            "description": "a rebuild",
            "asker": "4f9c1a",
            "labels": {},
            "reason": "Checking a thing",
        }
        self.check()

    def test_the_plugin_suggestion_card(self):
        self.sc._open_ask(
            [
                Question(
                    question="This repository suggests plugins. Pick any "
                    "to install; each shows its own card first.",
                    options=[
                        Option(f"plugin-{i}@market", "named in its settings")
                        for i in range(6)
                    ]
                    + [
                        Option(
                            "not now", "ask about anything new another time"
                        ),
                        Option(
                            "never for this project", "do not suggest them"
                        ),
                    ],
                    kind="many",
                )
            ]
        )
        self.check()


if __name__ == "__main__":
    unittest.main()
