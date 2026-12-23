"""The `/` list in the picker kit's look."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import commands  # noqa: E402
from yvsai.ui import palette  # noqa: E402


class TheSentence(unittest.TestCase):
    """`palette.describe`: a command's summary as the list says it."""

    @classmethod
    def setUpClass(cls):
        commands.load()

    def d(self, name: str) -> str:
        return palette.describe(commands.get(name))

    def test_the_verbs_do_not_ride_after_it(self):
        # The screenshot's `/cron` row: "scheduled tasks: list them,
        # add one, fire one now · add · run · mode · sandbox ·".
        self.assertIn(" · ", commands.get("cron").help)
        self.assertEqual(
            self.d("cron"),
            "Scheduled tasks: list them, add one, fire one now.",
        )

    def test_a_typed_form_in_front_gives_way_to_what_it_does(self):
        self.assertEqual(self.d("img"), "Attach an image to the next message.")
        self.assertEqual(
            self.d("search"), "Find it across every past session."
        )
        self.assertEqual(
            self.d("remember"), "Record something about you or this project."
        )
        self.assertEqual(
            self.d("open"), "Hand it to the desktop (or click it)."
        )

    def test_a_typed_form_after_a_dash_goes(self):
        self.assertEqual(
            self.d("export"), "Write this conversation to a file and open it."
        )
        self.assertEqual(
            self.d("rewind"),
            "Go back to your Nth message, dropping everything after.",
        )
        self.assertEqual(self.d("resume"), "Past conversations.")
        self.assertEqual(self.d("jobs"), "Background jobs.")
        self.assertEqual(self.d("log"), "Recent harness activity.")
        self.assertEqual(self.d("reject"), "Turn down the spec or plan.")

    def test_a_list_of_values_goes(self):
        self.assertEqual(self.d("think"), "How hard to think, no restart.")
        self.assertEqual(self.d("preset"), "A sampling preset.")
        self.assertEqual(
            self.d("loop"), "Keep working toward a want while you are away."
        )

    def test_a_second_typed_form_goes(self):
        self.assertEqual(
            self.d("qq"),
            "Ask a quick side question without interrupting the turn.",
        )
        self.assertEqual(
            self.d("shell"),
            "Open a shell of your own under the conversation, in this folder.",
        )
        self.assertEqual(self.d("set"), "Every parameter in a dialog.")
        self.assertEqual(
            self.d("agent"), "Start a subagent of a type on a task."
        )

    def test_a_flag_or_a_verb_after_a_dot_goes(self):
        self.assertEqual(self.d("init"), "Write this repo an AGENTS.md.")
        self.assertEqual(
            self.d("deps"),
            "What this machine is missing for the app and its tools.",
        )

    def test_a_dash_in_prose_stays(self):
        # The control: a dash is usage only where what follows it is a
        # typed form or a list of values.
        self.assertEqual(
            self.d("telemetry"),
            "What yvsai sends its developer — a daily count and its own "
            "failures, under a random id — and the switch.",
        )
        self.assertEqual(
            self.d("compact"),
            "Summarise older turns to free context — words after it say "
            "what to keep.",
        )
        self.assertEqual(
            self.d("setup"),
            "Choose how yvsai reaches a model: a plan you pay for, an API "
            "key, or a model on this machine.",
        )
        self.assertEqual(
            self.d("soul"),
            "Who this assistant is: the system prompt in ~/.yvsai/soul.md.",
        )

    def test_every_command_reads_as_one_sentence(self):
        for c in commands.all_commands():
            d = palette.describe(c)
            with self.subTest(command=c.name, said=d):
                self.assertTrue(d, "no sentence at all")
                self.assertFalse(d[0].isalpha() and d[0].islower())
                self.assertTrue(d.endswith((".", "!", "?")))
                self.assertNotIn(" · ", d)
                for mark in ("<", ">", "[", "]", "|", " --"):
                    self.assertNotIn(mark, d)
                # No typed form of its own, and no clause that
                # opens with one. Another command named in
                # prose stays: /save says "so /resume can find
                # it".
                self.assertIsNone(
                    re.search(rf"(^|[\s(])/{re.escape(c.name)}\b", d)
                )
                self.assertIsNone(re.search(r"(^|— |; |: |, or )/[a-z]", d))


class TheCapital(unittest.TestCase):
    """A hint is capitalised as a sentence under a capitalised label, and only
    where its first word is a word."""

    def test_a_word_takes_a_capital(self):
        self.assertEqual(
            palette.capital("configured providers"), "Configured providers"
        )
        self.assertEqual(
            palette.capital("re-read mcp.json"), "Re-read mcp.json"
        )

    def test_an_acronym_is_written_in_capitals(self):
        self.assertEqual(
            palette.capital("api or subscription — what a call costs"),
            "API or subscription — what a call costs",
        )

    def test_a_term_before_its_dash_keeps_its_spelling(self):
        # `/set`'s rows are "value
        for text in (
            "true — Whether the advisor is offered",
            "high — Reasoning effort the advisor thinks at.",
            "on — Whether the agent learns from working with you.",
            "plain — re-nudge toward the goal until it is marked done",
        ):
            with self.subTest(text=text):
                self.assertEqual(palette.capital(text), text)
        # A sentence that only has a dash in it is still a sentence.
        self.assertEqual(
            palette.capital("past conversations — reopen one"),
            "Past conversations — reopen one",
        )

    def test_code_is_left_as_it_was_written(self):
        for text in (
            "temperature=0.7, top_p=0.8, top_k=20",
            "dry_multiplier=0.8, dry_base=1.75",
            "mcp.json, re-read",
            "~/.yvsai/soul.md is the prompt",
        ):
            with self.subTest(text=text):
                self.assertEqual(palette.capital(text), text)


class TheRowsCarryIt(unittest.TestCase):
    """`rows_for` hands each row the sentence the list draws (`about`), and
    leaves `hint` what the filter reads: typing a verb still finds the commands
    that have it, which the generated help is how."""

    @classmethod
    def setUpClass(cls):
        commands.load()

    def by_value(self, text: str) -> dict:
        return {r.value: r for r in palette.rows_for(None, text)}

    def test_a_command_row_carries_its_sentence(self):
        row = self.by_value("/")["cron"]
        self.assertEqual(row.about, palette.describe(commands.get("cron")))

    def test_the_filter_still_reads_the_verbs(self):
        found = set(self.by_value("/install"))
        self.assertTrue({"plugin", "skills", "deps"} <= found, found)
        self.assertIn("cron", self.by_value("/sandbox"))

    def test_the_bare_form_row_says_what_the_command_does(self):
        lead = palette.rows_for(None, "/export ")[0]
        self.assertEqual((lead.value, lead.label), ("", "/export"))
        self.assertEqual(
            lead.about, "Write this conversation to a file and open it."
        )

    def test_a_free_text_row_says_what_the_command_does(self):
        (row,) = palette.rows_for(None, "/img ")
        self.assertEqual(row.prompt, "path to the image")
        self.assertEqual(row.about, "Attach an image to the next message.")


class Headings(unittest.TestCase):
    def test_a_world_is_a_heading_as_help_draws_it(self):
        # `/help`'s dialog heads the same groups "The record", "The
        # vessel" (`commands.system._world_heading`): one taxonomy, one
        # spelling of it.
        self.assertEqual(
            [palette.heading(w) for w in palette._ORDER],
            [
                "The record",
                "The vessel",
                "The instruments",
                "The seats",
                "The archive",
                "The rites",
            ],
        )

    def test_skills_and_workflows_are_headed_as_themselves(self):
        from types import SimpleNamespace
        from unittest import mock

        from yvsai.core import workflow_sources as ws
        from yvsai.store import skills

        commands.load()
        one = SimpleNamespace(name="tidy-up", short="tidy", argument_hint="")
        ix = SimpleNamespace(_stamp=1, skills={"tidy-up": one})
        flows = SimpleNamespace(
            built=True,
            entries=[SimpleNamespace(name="sweep", description="sweep it")],
            typed_names=lambda: [("sweep", "sweep")],
        )
        with (
            mock.patch.object(skills, "index", ix),
            mock.patch.object(ws, "index", flows),
        ):
            rows = {r.value: r for r in palette.rows_for(None, "/")}
        self.assertEqual(palette.heading(rows["tidy-up"].group), "Skills")
        self.assertEqual(palette.heading(rows["sweep"].group), "Workflows")


from yvsai.ui.palette import Item, Palette  # noqa: E402

CMDS = [
    Item(
        "compact",
        label="/compact",
        hint="summarise older turns · now",
        about="Summarise older turns to free context.",
        choices=True,
        group="the record",
    ),
    Item(
        "img",
        label="/img",
        hint="/img <path> — attach an image",
        about="Attach an image to the next message.",
        prompt="path to the image",
        group="the record",
    ),
    Item(
        "new",
        label="/new",
        hint="clear the conversation",
        about="Clear the conversation and start a fresh one in this folder.",
        group="the record",
    ),
    Item(
        "model",
        label="/model",
        hint="models",
        about="Models.",
        choices=True,
        panel=True,
        group="the vessel",
    ),
    Item(
        "provider",
        label="/provider",
        hint="hosted APIs · add · use",
        about="Hosted APIs: add one, switch to one, set its routing and price.",
        choices=True,
        group="the vessel",
    ),
    Item(
        "tidy",
        label="/tidy <path>",
        hint="put the tree in order",
        panel=True,
        group=palette.SKILLS,
    ),
]
PROVIDER = [
    Item(
        "",
        label="/provider",
        hint="hosted APIs — /provider use x",
        about="Hosted APIs: add one, switch to one, set its routing and price.",
    ),
    Item("list", hint="configured providers"),
    Item("use", hint="switch to one", prompt="provider name"),
    Item("add", hint="configure a new one", prompt="name [base url]"),
]


class Rig(unittest.TestCase):
    """A real Screen with a stand-in provider, read as lines of fragments."""

    COLS = 100
    ROWS = 40

    def provide(self, text: str) -> list[Item]:
        word, arg, spaced = Palette.parse(text)
        if spaced:
            if word == "provider":
                return Palette.filter(self.second, arg)
            if word == "img":
                return [
                    Item(
                        "",
                        prompt="path to the image",
                        about="Attach an image to the next message.",
                    )
                ]
            return []
        return Palette.filter(self.items, word)

    def setUp(self):
        import tempfile

        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        from yvsai.ui import theme
        from yvsai.ui.screen import Screen, Transcript

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pipe = self.enterContext(create_pipe_input())
        self.enterContext(create_app_session(input=pipe, output=DummyOutput()))
        self.items = list(CMDS)
        self.second = list(PROVIDER)
        self.screen = Screen(
            theme.get(theme.DEFAULT),
            str(Path(tmp.name) / "h"),
            Transcript(),
            palette_items=self.provide,
        )
        self.screen.width = lambda: self.COLS
        self.screen.height = lambda: self.ROWS

    def type(self, text: str) -> None:
        self.screen.input.buffer.text = text
        self.screen.input.buffer.cursor_position = len(text)

    def frag_lines(self, text: str | None = None) -> list[list]:
        if text is not None:
            self.type(text)
        out: list[list] = [[]]
        for style, t in self.screen._palette_fragments():
            parts = t.split("\n")
            for k, part in enumerate(parts):
                if k:
                    out.append([])
                if part:
                    out[-1].append((style, part))
        return out

    def lines(self, text: str | None = None) -> list[str]:
        return ["".join(t for _s, t in ln) for ln in self.frag_lines(text)]

    def line_with(self, needle: str, text: str | None = None) -> list:
        for ln in self.frag_lines(text):
            if needle in "".join(t for _s, t in ln):
                return ln
        self.fail(f"no line holds {needle!r}: {self.lines()}")

    def styled(self, line: list, piece: str) -> str:
        for style, t in line:
            if piece in t:
                return style
        self.fail(f"{piece!r} is not in {line}")


class TheRows(Rig):
    def test_the_highlighted_row_is_a_pointer_and_the_accent(self):
        frags = [f for ln in self.frag_lines("/") for f in ln]
        self.assertFalse(
            [s for s, _t in frags if "appr.sel" in s], "a reversed bar"
        )
        self.assertNotIn("▸", "".join(t for _s, t in frags))
        line = self.line_with("❯")
        self.assertEqual(self.styled(line, "❯"), "class:picker.ptr")
        self.assertEqual(
            self.styled(line, "/compact"), "class:picker.label.on"
        )
        # Under NO_COLOR the pointer alone tells it apart: on one row.
        self.assertEqual(sum("❯" in ln for ln in self.lines()), 1)

    def test_the_other_rows_are_a_label_and_muted_words(self):
        line = self.line_with("/new", "/")
        self.assertEqual(self.styled(line, "/new"), "class:picker.label")
        self.assertEqual(
            self.styled(line, "Clear the conversation"), "class:picker.desc"
        )

    def test_a_row_says_its_sentence_and_not_its_hint(self):
        body = "\n".join(self.lines("/"))
        self.assertIn("Summarise older turns to free context.", body)
        self.assertNotIn("· now", body)
        self.assertNotIn("<path> —", body)

    def test_a_row_with_no_sentence_says_its_hint_capitalised(self):
        line = self.line_with("/tidy", "/")
        self.assertIn("Put the tree in order", "".join(t for _s, t in line))

    def test_a_skill_argument_is_muted_beside_its_name(self):
        line = self.line_with("/tidy", "/")
        self.assertEqual(self.styled(line, "/tidy"), "class:picker.label")
        self.assertEqual(self.styled(line, "<path>"), "class:picker.desc")

    def test_a_row_that_opens_a_list_ends_in_a_chevron(self):
        # `›` where Enter opens the verbs, `…` where it asks for words,
        # nothing where it runs the command or opens its dialog
        def end(cmd):
            text = "".join(t for _s, t in self.line_with(cmd, "/"))
            return text.rstrip(" │")[-1]

        self.assertEqual(end("/compact"), "›")
        self.assertEqual(end("/provider"), "›")
        self.assertEqual(end("/img"), "…")
        self.assertEqual(end("/new"), ".")
        self.assertEqual(end("/model"), ".")


class HeadingsDrawn(Rig):
    def test_a_group_is_headed_as_the_kit_heads_one(self):
        lines = self.frag_lines("/")
        heads = [
            "".join(t for _s, t in ln).strip(" │")
            for ln in lines
            if any(s == "class:picker.group" for s, _t in ln)
        ]
        self.assertEqual(heads, ["The record", "The vessel", "Skills"])

    def test_a_filtered_list_has_no_headings(self):
        lines = self.frag_lines("/pro")
        self.assertFalse(
            [
                ln
                for ln in lines
                if any(s == "class:picker.group" for s, _t in ln)
            ]
        )


class TheFrame(Rig):
    def test_it_is_the_kits_frame(self):
        from yvsai.ui.render import visible_len

        lines = self.lines("/")
        self.assertTrue(lines[0].startswith("┌╴Commands╶"), lines[0])
        self.assertTrue(lines[0].endswith("┐"), lines[0])
        self.assertEqual(lines[-1], "└" + "─" * (self.COLS - 2) + "┘")
        for ln in lines[1:-1]:
            self.assertTrue(ln.startswith("│ ") and ln.endswith(" │"), ln)
        for ln in lines:
            self.assertEqual(visible_len(ln), self.COLS, ln)

    def test_the_count_is_on_its_own_top_rule(self):
        top = self.lines("/")[0]
        self.assertIn("5 commands · 1 skill", top)
        # Filtered, the kit's "3 of 84", the total asked of the level.
        self.assertIn("1 of 6", self.lines("/pro")[0])

    def test_the_composer_rule_does_not_say_it_again(self):
        self.type("/")
        self.screen._palette_sync()
        label, _extra = self.screen._slate_top()
        self.assertEqual(label, "Ready")

    def test_a_running_turn_keeps_its_readout_under_the_list(self):
        self.type("/")
        self.screen._spinner_visible = lambda: True
        self.screen.spinner_fragments = lambda: [("x", "TURN")]
        self.assertEqual(self.screen._opening_rule(self.COLS), [("x", "TURN")])


class TheHeight(Rig):
    def assertExact(self, text: str) -> None:
        drawn = len(self.lines(text))
        self.assertEqual(self.screen._palette_height(), drawn, text)

    def test_the_box_is_exactly_what_is_drawn(self):
        for text in (
            "/",
            "/pro",
            "/provider ",
            "/provider u",
            "/img ",
            "/zzz",
            "/new ",
        ):
            with self.subTest(text=text):
                self.assertExact(text)

    def many(self, n=36):
        groups = ("the record", "the vessel", "the instruments")
        self.items = [
            Item(
                f"c{i:02d}",
                label=f"/c{i:02d}",
                about=f"Command {i}.",
                group=groups[i * len(groups) // n],
            )
            for i in range(n)
        ]

    def test_two_headings_in_view_cut_no_row(self):
        self.many()
        # A frame after the keystroke, as the application always draws
        # one
        self.lines("/")
        for _ in range(24):
            self.screen._palette.move(1, len(self.items))
            lines = self.lines()
            heads = [ln for ln in lines if ln.strip(" │").startswith("The ")]
            with self.subTest(index=self.screen._palette.index):
                self.assertEqual(self.screen._palette_height(), len(lines))
                self.assertEqual(sum("❯" in ln for ln in lines), 1)
                if len(heads) == 2:
                    return
        self.fail("the window never held two headings")

    def test_a_cut_list_says_how_much_is_above_and_below(self):
        self.many()
        self.lines("/")
        for _ in range(18):
            self.screen._palette.move(1, len(self.items))
        lines = self.lines()
        self.assertTrue(any("↑" in ln and "more" in ln for ln in lines))
        self.assertTrue(any("↓" in ln and "more" in ln for ln in lines))
        self.assertTrue(any("❯ /c18" in ln for ln in lines))

    def test_a_short_list_is_not_cut(self):
        lines = self.lines("/pro")
        self.assertFalse([ln for ln in lines if "more" in ln], lines)
        self.assertTrue(any("❯ /provider" in ln for ln in lines))

    def test_forty_one_commands_leave_an_80x24_transcript(self):
        self.COLS, self.ROWS = 80, 24
        self.many(41)
        self.lines("/")
        for i in range(41):
            with self.subTest(index=i):
                lines = self.lines()
                self.assertLessEqual(len(lines) + 4, 24 - 3)
                self.assertTrue(any(f"❯ /c{i:02d}" in ln for ln in lines))
                self.screen._palette.move(1, 41)

    def test_the_list_leaves_the_transcript_a_few_rows(self):
        self.many()
        for rows in (40, 24, 18, 14):
            self.ROWS = rows
            with self.subTest(rows=rows):
                n = len(self.lines("/"))
                self.assertLessEqual(n, 15)
                # The composer's four rows and three of the
                # transcript.
                self.assertLessEqual(n, rows - 7)


class TheHighlightedSentence(Rig):
    LONG = (
        "Copy this conversation into a new background session and keep "
        "working here without waiting for it to finish, then come back"
    )

    def setUp(self):
        super().setUp()
        self.COLS = 70
        self.items = [
            Item("fork", label="/fork", about=self.LONG),
            Item("goal", label="/goal", about=self.LONG),
            Item("日本語", label="/日本語のコマンド", about="Wide."),
        ]

    def test_it_reads_whole_under_its_own_column(self):
        lines = self.lines("/")
        at = next(i for i, ln in enumerate(lines) if "❯ /fork" in ln)
        text = " ".join(ln.strip(" │") for ln in lines[at : at + 3])
        self.assertIn("without waiting", text)
        col = lines[at].index("Copy")
        self.assertEqual(lines[at + 1].index(lines[at + 1].strip(" │")), col)

    def test_the_others_are_cut_on_a_word(self):
        goal = next(ln for ln in self.lines("/") if "/goal" in ln)
        words = goal.strip(" │").split("…")[0].split()
        self.assertTrue(goal.rstrip(" │").endswith("…"), goal)
        self.assertTrue(set(words[1:]) <= set(self.LONG.split()), words)

    def test_wide_labels_do_not_shear_the_column(self):
        from yvsai.ui.render import visible_len

        for ln in self.lines("/"):
            self.assertEqual(visible_len(ln), self.COLS, ln)


class TheSecondLevel(Rig):
    def test_its_title_is_the_way_down(self):
        top = self.lines("/provider ")[0]
        self.assertTrue(top.startswith("┌╴Commands › /provider╶"), top)

    def test_its_rows_say_the_kit_marks_and_sentences(self):
        self.type("/provider ")
        line = self.line_with("❯")
        self.assertIn("/provider", "".join(t for _s, t in line))
        self.assertIn("Hosted APIs: add one", "".join(t for _s, t in line))
        use = "".join(t for _s, t in self.line_with("use"))
        self.assertTrue(use.rstrip(" │").endswith("…"), use)
        self.assertIn("Switch to one", use)
        self.assertIn("2 of 4", self.lines("/provider u")[0])

    def test_free_text_is_a_field_that_says_what_it_is_for(self):
        lines = self.frag_lines("/img ")
        top = "".join(t for _s, t in lines[0])
        self.assertTrue(top.startswith("┌╴Commands › /img╶"), top)
        self.assertEqual(
            self.styled(self.line_with("Attach an image"), "Attach"),
            "class:picker.desc",
        )
        self.assertEqual(
            self.styled(self.line_with("Path to the image"), "Path"),
            "class:picker.fact",
        )

    def test_nothing_found_says_so_in_the_kits_words(self):
        self.assertTrue(
            any('No commands match "zzz"' in ln for ln in self.lines("/zzz"))
        )


if __name__ == "__main__":
    unittest.main()
