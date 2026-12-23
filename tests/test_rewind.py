"""Going back to a message, and taking the conversation with you."""

from __future__ import annotations

import unittest

from yvsai.core import rewind
from yvsai.core.client import Message


def convo():
    """A conversation with three real prompts and a tool round."""
    return [
        Message("system", "you are a thing"),
        Message("user", "first question"),
        Message("assistant", "first answer"),
        Message("user", "second question"),
        Message("assistant", "", tool_calls=[{"id": "c1", "function": {}}]),
        Message("tool", "tool output", tool_call_id="c1"),
        Message("assistant", "second answer"),
        Message("user", "third question"),
        Message("assistant", "third answer"),
    ]


class FindingThePoints(unittest.TestCase):
    def test_every_user_message_is_a_point(self):
        self.assertEqual(len(rewind.points(convo())), 3)

    def test_they_carry_the_text_that_was_sent(self):
        self.assertEqual(
            [p.text for p in rewind.points(convo())],
            ["first question", "second question", "third question"],
        )

    def test_they_carry_where_to_cut(self):
        h = convo()
        self.assertEqual(
            [h[p.index].content for p in rewind.points(h)],
            ["first question", "second question", "third question"],
        )

    def test_they_are_numbered_from_one_in_conversation_order(self):
        self.assertEqual([p.n for p in rewind.points(convo())], [1, 2, 3])

    def test_a_legacy_harness_note_is_not_a_point(self):
        """4653 [harness: …] user-role messages predate the [System:] rename."""
        h = convo()
        h.insert(1, Message("user", "[harness: the user ran /model here]"))
        self.assertEqual(len(rewind.points(h)), 3)

    def test_a_compaction_summary_is_not_offered(self):
        h = convo()
        h.insert(1, Message("user", rewind.SUMMARY_HEAD + " earlier stuff"))
        self.assertEqual(len(rewind.points(h)), 3)

    def test_an_empty_conversation_has_no_points(self):
        self.assertEqual(rewind.points([]), [])

    def test_a_conversation_with_no_user_turn_has_none_either(self):
        self.assertEqual(rewind.points([Message("system", "x")]), [])

    def test_multipart_content_still_yields_readable_text(self):
        """An image is attached as a list of parts."""
        h = [Message("user", [{"type": "text", "text": "look at this"}])]
        self.assertIn("look at this", rewind.points(h)[0].text)


class MakingTheCut(unittest.TestCase):
    def test_it_keeps_everything_before_the_point(self):
        h = convo()
        kept, _ = rewind.cut(h, 2)
        self.assertEqual(
            [m.content for m in kept],
            ["you are a thing", "first question", "first answer"],
        )

    def test_it_hands_back_the_prompt_so_you_can_re_send_it(self):
        """Losing what you typed in order to go back to before you typed it is
        a strange bargain."""
        _kept, text = rewind.cut(convo(), 2)
        self.assertEqual(text, "second question")

    def test_rewinding_to_the_first_prompt_leaves_the_system_message(self):
        """The prompt prefix is not part of the conversation, and dropping it
        would be `/new` wearing a different name."""
        kept, _ = rewind.cut(convo(), 1)
        self.assertEqual([m.role for m in kept], ["system"])

    def test_it_never_ends_on_a_tool_message(self):
        """A transcript ending on a tool result is its own rejected shape, and
        cutting before a user message is what guarantees it cannot happen."""
        for n in (1, 2, 3):
            kept, _ = rewind.cut(convo(), n)
            if kept:
                self.assertNotEqual(kept[-1].role, "tool", n)

    def test_no_tool_call_is_left_without_its_reply(self):
        """The 400-on-every-request bug."""
        for n in (1, 2, 3):
            kept, _ = rewind.cut(convo(), n)
            open_calls = set()
            for m in kept:
                for tc in m.tool_calls or []:
                    open_calls.add(tc.get("id"))
                if m.tool_call_id:
                    open_calls.discard(m.tool_call_id)
            self.assertEqual(open_calls, set(), n)

    def test_the_original_list_is_not_mutated(self):
        """The caller's history is what you can still scroll."""
        h = convo()
        rewind.cut(h, 2)
        self.assertEqual(len(h), 9)

    def test_an_out_of_range_point_changes_nothing(self):
        h = convo()
        kept, text = rewind.cut(h, 99)
        self.assertEqual(len(kept), len(h))
        self.assertEqual(text, "")

    def test_zero_and_negative_change_nothing(self):
        for n in (0, -1):
            kept, text = rewind.cut(convo(), n)
            self.assertEqual(len(kept), 9, n)
            self.assertEqual(text, "", n)


class TheLabels(unittest.TestCase):
    """What the palette shows."""

    def test_a_label_is_one_line(self):
        p = rewind.points([Message("user", "a\nb\nc")])[0]
        self.assertNotIn("\n", p.label())

    def test_a_long_prompt_is_cut(self):
        p = rewind.points([Message("user", "x" * 500)])[0]
        self.assertLessEqual(len(p.label()), 72)

    def test_the_number_is_in_it(self):
        p = rewind.points([Message("user", "hello")])[0]
        self.assertTrue(p.label().startswith("1"))

    def test_an_empty_prompt_still_labels(self):
        """An image with no caption is a user message with no text."""
        p = rewind.points([Message("user", "")])[0]
        self.assertTrue(p.label().strip())


class ThroughTheCommand(unittest.TestCase):
    """The wiring."""

    def setUp(self):
        from yvsai import commands
        from yvsai.ui import render as R
        from yvsai.ui import theme
        from yvsai.ui.screen import Transcript

        commands.load()
        self.tr = Transcript()
        R.set_sink(self.tr)
        R.set_transcript(self.tr)
        self.addCleanup(R.set_sink, None)
        self.addCleanup(R.set_transcript, None)
        self.restored = []
        tests = self

        class FakeScreen:
            # Records the panel rather than ignoring it.
            def __init__(self):
                self.aside = None

            def show_aside(self, title, text, **kw):
                self.aside = (title, text)

            def restore_input(self, text):
                tests.restored.append(text)

            def invalidate(self):
                pass

        class FakeApp:
            theme = None
            history = convo()
            _session_id = None
            _pct_cache = None
            _ctx_cache = None
            _ctx_warned = False
            _last_prompt_tokens = 7
            _measured_at = 3
            _last_tool = "x"
            _last_tool_view = "y"
            screen = FakeScreen()

            def __init__(self):
                self.theme = theme.get("fool")
                self.replayed = []
                self.transcript = tests.tr

            @property
            def t(self):
                return self.theme

            def _replay(self, msgs, turns=0):
                self.replayed.append(list(msgs))

        self.app = FakeApp()
        self.run_cmd = lambda arg: commands.get("rewind").handler(
            self.app, arg
        )

    def shown(self):
        return "".join(txt for _s, txt in self.tr.formatted())

    def test_it_shortens_the_history(self):
        self.run_cmd("2 msg")
        self.assertEqual(len(self.app.history), 3)

    def test_it_redraws_from_what_is_left(self):
        self.run_cmd("2 msg")
        self.assertEqual(len(self.app.replayed), 1)
        self.assertEqual(len(self.app.replayed[0]), 3)

    def test_it_hands_the_prompt_back(self):
        self.run_cmd("2 msg")
        self.assertEqual(self.restored, ["second question"])

    def test_it_clears_what_was_derived_from_the_old_length(self):
        self.run_cmd("2 msg")
        self.assertEqual(self.app._last_prompt_tokens, 0)
        self.assertEqual(self.app._measured_at, 0)

    def test_it_says_what_it_did(self):
        self.run_cmd("2 msg")
        self.assertIn("rewound", self.shown())

    def test_the_bash_caveat_rides_with_the_file_restore(self):
        self.run_cmd("2 msg")
        self.assertNotIn("bash", self.shown())

    def test_a_bad_number_changes_nothing(self):
        self.run_cmd("99 msg")
        self.assertEqual(len(self.app.history), 9)
        self.assertEqual(self.app.replayed, [])
        self.assertEqual(self.restored, [])

    def test_words_instead_of_a_number_change_nothing(self):
        self.run_cmd("banana msg")
        self.assertEqual(len(self.app.history), 9)

    def test_no_argument_lists_without_changing_anything(self):
        # In the panel, not the conversation.
        self.run_cmd("")
        self.assertEqual(len(self.app.history), 9)
        title, body = self.app.screen.aside
        self.assertEqual(title, "rewind points")
        self.assertIn("second question", body)

    def test_the_list_cannot_rewind_by_itself(self):
        # No pick: it drops every message after the one chosen and can
        # rewrite files with it
        import inspect

        from yvsai.commands import session

        self.assertNotIn("pick=", inspect.getsource(session.cmd_rewind))


class HarnessMessagesAreNotPoints(unittest.TestCase):
    """A rewind point is a message the PERSON typed."""

    def _history(self):
        from yvsai.core import provenance

        return [
            Message(
                "user",
                "[2026-08-24 21:00 CEST]\n"
                + provenance.user_message("my real question"),
            ),
            Message("assistant", "an answer"),
            Message("user", "[System: the user ran /model 0 here]"),
            Message(
                "user", provenance.agent_message("child report", "agent x")
            ),
            Message("user", "[System: a file changed on disk]"),
            Message(
                "user",
                "[2026-08-24 21:05 CEST]\n"
                + provenance.user_message("my second question"),
            ),
        ]

    def test_only_the_two_typed_messages_are_points(self):
        pts = rewind.points(self._history())
        self.assertEqual(len(pts), 2)

    def test_the_point_text_is_what_the_person_typed(self):
        texts = [p.text for p in rewind.points(self._history())]
        self.assertEqual(texts, ["my real question", "my second question"])

    def test_bare_string_prompts_still_count(self):
        # the existing tests build user messages as bare strings; those
        # are still the user's, so they remain points.
        h = [Message("user", "plain typed question")]
        self.assertEqual(len(rewind.points(h)), 1)


class TheDatabaseIsWrittenBeforeTheFilesAreRestored(unittest.TestCase):
    """cmd_rewind restored files first and rewrote the database after; if the
    rewrite failed the files were at message N and the conversation was not."""

    def test_rewrite_precedes_restore_in_the_source(self):
        import inspect

        from yvsai.commands.session import cmd_rewind

        src = inspect.getsource(cmd_rewind)
        self.assertLess(
            src.index("rewrite_history("), src.index("snapshots.restore(")
        )
