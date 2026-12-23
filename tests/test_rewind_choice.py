"""Rewinding the conversation, the files, or both."""

from __future__ import annotations

import unittest

from yvsai.core import rewind


class WhatTheMenuOffers(unittest.TestCase):
    def test_with_file_changes_all_three_are_offered(self):
        """Named by what they restore rather than by "both"/"only", so the row
        says what will happen without the other rows for context."""
        opts = rewind.choices(has_files=True)
        self.assertEqual(len(opts), 3)
        labels = [o.label for o in opts]
        self.assertIn(rewind.BOTH, labels)
        self.assertIn(rewind.TALK, labels)
        self.assertIn(rewind.FILES, labels)

    def test_with_no_file_changes_only_the_conversation_is_offered(self):
        """A menu whose two extra rows describe no action is a question with
        two identical answers."""
        opts = rewind.choices(has_files=False)
        self.assertEqual(len(opts), 1)
        self.assertIn("conversation", opts[0].label.lower())

    def test_one_option_is_marked_as_the_suggestion(self):
        """A field rather than "(recommended)" in a label, because the modal
        cannot render what it cannot see."""
        opts = rewind.choices(has_files=True)
        self.assertEqual(sum(1 for o in opts if o.suggested), 1)

    def test_every_option_says_what_it_will_do(self):
        for o in rewind.choices(has_files=True):
            self.assertTrue(o.description.strip(), o.label)


class ReadingTheAnswer(unittest.TestCase):
    """The label comes back from the modal as text, and free text through Other
    is a user saying none of these."""

    def test_both_means_both(self):
        self.assertEqual(rewind.plan_for(rewind.BOTH), (True, True))

    def test_conversation_only_leaves_files_alone(self):
        self.assertEqual(rewind.plan_for(rewind.TALK), (True, False))

    def test_files_only_leaves_the_conversation_alone(self):
        self.assertEqual(rewind.plan_for(rewind.FILES), (False, True))

    def test_anything_else_does_nothing_at_all(self):
        """Silence, a dismissed card, or free text is not a mandate to delete
        files."""
        for answer in ("", "something else", "yes", None):
            self.assertEqual(rewind.plan_for(answer), (False, False), answer)


class TypingItDirectly(unittest.TestCase):
    """`/rewind 4 code` skips the modal."""

    def test_a_bare_number_asks(self):
        self.assertEqual(rewind.parse_arg("4"), (4, ""))

    def test_a_number_and_a_word_does_not(self):
        self.assertEqual(rewind.parse_arg("4 code"), (4, rewind.FILES))
        self.assertEqual(rewind.parse_arg("4 msg"), (4, rewind.TALK))
        self.assertEqual(rewind.parse_arg("4 both"), (4, rewind.BOTH))

    def test_the_words_are_forgiving(self):
        for word in ("code", "files", "file"):
            self.assertEqual(rewind.parse_arg(f"2 {word}")[1], rewind.FILES)
        for word in ("msg", "message", "conversation", "talk"):
            self.assertEqual(rewind.parse_arg(f"2 {word}")[1], rewind.TALK)

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(rewind.parse_arg("  7   BOTH "), (7, rewind.BOTH))

    def test_a_word_it_does_not_know_is_not_silently_a_number(self):
        self.assertEqual(rewind.parse_arg("4 everything"), (4, "?"))

    def test_no_number_at_all(self):
        self.assertEqual(rewind.parse_arg(""), (0, ""))
        self.assertEqual(rewind.parse_arg("banana"), (0, ""))


class ARewindDoesNotRecordItself(unittest.TestCase):
    def test_rewind_is_quiet(self):
        from yvsai.app import Repl

        self.assertIn("rewind", Repl._QUIET_COMMANDS)

    def test_resume_is_quiet_too(self):
        from yvsai.app import Repl

        self.assertIn("resume", Repl._QUIET_COMMANDS)

    def test_a_command_that_changes_nothing_is_still_recorded(self):
        """The control."""
        from yvsai.app import Repl

        for word in ("model", "compact", "provider"):
            self.assertNotIn(word, Repl._QUIET_COMMANDS, word)
